#!/usr/bin/env python3
"""Polite crawler for the public enterprise recruitment archive."""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_LIST_URL = "http://www.job.mohrss.gov.cn/zdqyzpxx/index.jhtml"
USER_AGENT = "StudentResearchCrawler/1.0 (educational use; low request rate)"
FIELDS = [
    "job_title", "employer", "region", "salary", "publish_date",
    "education", "employment_type", "description", "detail_url",
    "crawl_time", "source_page", "detail_status",
]
# Announcement-level fields that are directly available from the source listing.
# Position-specific details (salary, region, education) remain optional and blank
# unless explicitly available on the public detail page.
REQUIRED_FIELDS = ["job_title", "publish_date", "detail_url", "source_page", "crawl_time"]
OPTIONAL_FIELDS = ["employer", "region", "salary", "education", "employment_type", "description"]


@dataclass
class JobRecord:
    job_title: str = ""
    employer: str = ""
    region: str = ""
    salary: str = ""
    publish_date: str = ""
    education: str = ""
    employment_type: str = ""
    description: str = ""
    detail_url: str = ""
    crawl_time: str = ""
    source_page: str = ""
    detail_status: str = "not_attempted"


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").replace("\xa0", " ")).strip()


def normalize_url(url: str) -> str:
    p = urlparse(url)
    host = (p.hostname or "").lower()
    netloc = host
    if p.port and not ((p.scheme == "http" and p.port == 80) or (p.scheme == "https" and p.port == 443)):
        netloc = f"{host}:{p.port}"
    return urlunparse((p.scheme.lower(), netloc, p.path, p.params, p.query, ""))


def list_page_url(seed_url: str, page: int) -> str:
    """The observed archive uses index_1.jhtml ... index_N.jhtml."""
    parsed = urlparse(seed_url)
    if re.search(r"index(?:_\d+)?\.jhtml$", parsed.path, re.IGNORECASE):
        path = re.sub(r"index(?:_\d+)?\.jhtml$", f"index_{page}.jhtml", parsed.path, flags=re.IGNORECASE)
        return urlunparse((parsed.scheme, parsed.netloc, path, parsed.params, parsed.query, ""))
    raise ValueError("This archive mode expects a URL ending in index.jhtml or index_N.jhtml")


def parse_listing(html: str, page_url: str) -> List[Tuple[str, str, str]]:
    """Read only actual rows under .zp-newsmain, not navigation/sidebar links."""
    soup = BeautifulSoup(html, "html.parser")
    listing = soup.select_one(".zp-newsmain")
    if listing is None:
        return []
    found: Dict[str, Tuple[str, str, str]] = {}
    for li in listing.select("li"):
        anchor = li.select_one("a[href]")
        if anchor is None:
            continue
        title = clean_text(anchor.get_text(" ", strip=True))
        href = anchor.get("href", "").strip()
        if len(title) < 2 or not href or href.lower().startswith(("javascript:", "mailto:", "tel:")):
            continue
        detail_url = normalize_url(urljoin(page_url, href))
        # Avoid accidental non-article links while allowing the linked public
        # article host (e.g. mp.weixin.qq.com).
        host = (urlparse(detail_url).hostname or "").lower()
        if host not in {"job.mohrss.gov.cn", "www.job.mohrss.gov.cn", "mp.weixin.qq.com"}:
            continue
        date_node = li.select_one("span.floatright")
        if date_node is None:
            date_node = li.select_one("span")
        date_text = clean_text(date_node.get_text(" ", strip=True)) if date_node else ""
        date_match = re.search(r"20\d{2}[-/.年]\d{1,2}(?:[-/.月]\d{1,2}日?)?", date_text)
        publish_date = date_match.group(0) if date_match else date_text
        found.setdefault(detail_url, (title, publish_date, detail_url))
    return list(found.values())


def robots_parser_for(url: str, session: requests.Session, timeout: int) -> Optional[RobotFileParser]:
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    robots_url = urljoin(origin, "/robots.txt")
    try:
        response = session.get(robots_url, timeout=timeout)
        response.raise_for_status()
        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(response.text.splitlines())
        return parser
    except requests.RequestException as exc:
        print(f"Cannot verify robots.txt for {origin}; skip detail fetch ({exc})", file=sys.stderr)
        return None


def parse_detail(html: str) -> Tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    title = ""
    og_title = soup.select_one('meta[property="og:title"]')
    if og_title and og_title.get("content"):
        title = clean_text(og_title["content"])
    if not title:
        for selector in ("#activity-name", "h1", ".rich_media_title", ".article-title", "title"):
            node = soup.select_one(selector)
            if node:
                title = clean_text(node.get("content") or node.get_text(" ", strip=True))
                if title:
                    break
    body_node = soup.select_one("#js_content, .rich_media_content, article, .article-content, main")
    body = clean_text(body_node.get_text(" ", strip=True)) if body_node else ""
    return title, body[:12000]


class Crawler:
    def __init__(self, base_url: str, pages: int, delay: float, timeout: int, output: Path, target: int, fetch_details: bool):
        self.base_url = normalize_url(base_url)
        self.pages = pages
        self.delay = max(1.0, delay)
        self.timeout = timeout
        self.output = output
        self.target = target
        self.fetch_details = fetch_details
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        })
        retry = Retry(total=3, connect=3, read=2, status=3, backoff_factor=1.5,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=frozenset(("GET",)), respect_retry_after_header=True)
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.robots_cache: Dict[str, Optional[RobotFileParser]] = {}
        self.page_results: List[Dict[str, object]] = []

    def get(self, url: str, require_robots: bool = True) -> Optional[requests.Response]:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if require_robots:
            if origin not in self.robots_cache:
                self.robots_cache[origin] = robots_parser_for(url, self.session, self.timeout)
            robots = self.robots_cache[origin]
            if robots is None or not robots.can_fetch(USER_AGENT, url):
                print(f"Skip (robots unavailable or disallows URL): {url}")
                return None
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
            if not response.encoding or response.encoding.lower() == "iso-8859-1":
                response.encoding = response.apparent_encoding or "utf-8"
            return response
        except requests.RequestException as exc:
            print(f"Request failed: {url}: {exc}", file=sys.stderr)
            return None

    def check_listing_robots(self) -> None:
        response = self.session.get(urljoin(self.base_url, "/robots.txt"), timeout=self.timeout)
        response.raise_for_status()
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch(USER_AGENT, self.base_url):
            raise PermissionError(f"robots.txt disallows listing URL: {self.base_url}")
        origin = f"{urlparse(self.base_url).scheme}://{urlparse(self.base_url).netloc}"
        self.robots_cache[origin] = parser
        print(f"robots.txt checked: {origin}/robots.txt; listing URL is allowed")

    def connect_mongodb(self):
        try:
            from pymongo import MongoClient
            client = MongoClient(os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017/"), serverSelectionTimeoutMS=2500)
            client.admin.command("ping")
            return client["job_project"]["public_recruitment"]
        except Exception as exc:
            print(f"MongoDB unavailable; CSV/JSON only ({exc})")
            return None

    def save(self, records: List[JobRecord], summary: Dict[str, object], collection) -> None:
        # Never truncate a previously useful CSV when parsing found no records.
        if not records:
            print("No valid listing rows extracted; existing job_records.csv/json were left unchanged.")
            self.output.mkdir(parents=True, exist_ok=True)
            (self.output / "crawl_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            return
        self.output.mkdir(parents=True, exist_ok=True)
        rows = [asdict(record) for record in records]
        with (self.output / "job_records.csv").open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        (self.output / "job_records.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        (self.output / "crawl_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        if collection is not None:
            try:
                from pymongo import UpdateOne
                collection.bulk_write([UpdateOne({"detail_url": row["detail_url"]}, {"$set": row}, upsert=True) for row in rows], ordered=False)
            except Exception as exc:
                print(f"MongoDB write failed: {exc}", file=sys.stderr)
        print(f"Saved {len(rows)} unique announcement records to {self.output / 'job_records.csv'}")
        total = len(rows) * len(REQUIRED_FIELDS)
        present = sum(bool(str(row.get(field, "")).strip()) for row in rows for field in REQUIRED_FIELDS)
        rate = present / total
        print(f"Required announcement-field completeness: {rate:.1%} ({present}/{total}); target >= 90%: {'PASS' if rate >= .9 else 'NOT MET'}")
        for field in REQUIRED_FIELDS:
            count = sum(bool(str(row.get(field, "")).strip()) for row in rows)
            print(f"  {field}: {count}/{len(rows)} ({count/len(rows):.1%})")

    def run(self) -> List[JobRecord]:
        self.check_listing_robots()
        collection = self.connect_mongodb()
        seen: Dict[str, Tuple[str, str, str]] = {}
        page_fingerprints: Set[frozenset] = set()

        for page in range(1, self.pages + 1):
            page_url = list_page_url(self.base_url, page)
            print(f"[{page}/{self.pages}] List page: {page_url}")
            response = self.get(page_url)
            if response is None:
                break
            items = parse_listing(response.text, response.url)
            if not items:
                self.output.mkdir(parents=True, exist_ok=True)
                (self.output / "list_page_debug.html").write_text(response.text, encoding="utf-8")
                print("  No rows found inside .zp-newsmain; saved data/list_page_debug.html and stopped.")
                break
            fingerprint = frozenset(item[2] for item in items)
            if fingerprint in page_fingerprints:
                print("  Repeated announcement link set; stopping pagination.")
                break
            page_fingerprints.add(fingerprint)
            new_count = 0
            for item in items:
                if item[2] not in seen:
                    seen[item[2]] = item
                    new_count += 1
            print(f"  Announcement links: {len(items)}; new unique links: {new_count}")
            self.page_results.append({"page": page, "url": page_url, "announcement_count": len(items), "new_unique_count": new_count})
            if len(seen) >= self.target:
                print(f"Unique announcement target reached: {len(seen)}")
                break
            time.sleep(random.uniform(self.delay, self.delay + 0.5))

        records: List[JobRecord] = []
        crawled_at = datetime.now().astimezone().isoformat(timespec="seconds")
        for index, (detail_url, (title, date, _)) in enumerate(seen.items(), 1):
            record = JobRecord(job_title=title, publish_date=date, detail_url=detail_url,
                               crawl_time=crawled_at, source_page=self.base_url)
            if self.fetch_details:
                parsed = urlparse(detail_url)
                origin = f"{parsed.scheme}://{parsed.netloc}"
                if origin not in self.robots_cache:
                    self.robots_cache[origin] = robots_parser_for(detail_url, self.session, self.timeout)
                robots = self.robots_cache[origin]
                if robots is None or not robots.can_fetch(USER_AGENT, detail_url):
                    record.detail_status = "skipped_robots_unavailable_or_disallowed"
                else:
                    print(f"Detail {index}/{len(seen)}: {detail_url}")
                    detail_response = self.get(detail_url)
                    if detail_response is not None:
                        detail_title, body = parse_detail(detail_response.text)
                        if detail_title and (not record.job_title or len(detail_title) > len(record.job_title)):
                            record.job_title = detail_title
                        record.description = body
                        record.detail_status = "fetched" if body else "fetched_no_article_body_found"
                    else:
                        record.detail_status = "request_failed"
                time.sleep(random.uniform(self.delay, self.delay + 0.5))
            records.append(record)

        summary = {
            "source_list_url": self.base_url,
            "crawl_time": crawled_at,
            "listing_pages_fetched": len(self.page_results),
            "distinct_nonempty_page_link_sets": len(page_fingerprints),
            "unique_announcement_links": len(seen),
            "records_saved": len(records),
            "requested_page_coverage_target": 5,
            "five_distinct_pages_reached": len(page_fingerprints) >= 5,
            "record_target": self.target,
            "record_target_reached": len(records) >= self.target,
            "required_fields": REQUIRED_FIELDS,
            "pages": self.page_results,
        }
        self.save(records, summary, collection)
        print(f"Distinct listing pages: {len(page_fingerprints)}; unique announcements: {len(records)}")
        print(f"5-page requirement: {'REACHED' if len(page_fingerprints) >= 5 else 'NOT REACHED'}; 100-record alternative: {'REACHED' if len(records) >= 100 else 'NOT REACHED'}")
        return records


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect public enterprise recruitment announcements")
    parser.add_argument("--list-url", default=DEFAULT_LIST_URL)
    parser.add_argument("--pages", type=int, default=5)
    parser.add_argument("--target", type=int, default=100)
    parser.add_argument("--delay", type=float, default=2.0)
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--output", type=Path, default=Path("data"))
    parser.add_argument("--skip-detail-fetch", action="store_true", help="save list metadata only; do not request external article pages")
    args = parser.parse_args()
    if not 1 <= args.pages <= 100:
        parser.error("--pages must be between 1 and 100")
    try:
        Crawler(args.list_url, args.pages, args.delay, args.timeout, args.output, args.target,
                fetch_details=not args.skip_detail_fetch).run()
    except (PermissionError, requests.RequestException, ValueError) as exc:
        print(f"Crawl stopped safely: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
