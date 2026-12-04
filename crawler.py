#!/usr/bin/env python3
"""Polite public-job listing crawler with robots.txt enforcement."""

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
from urllib.parse import parse_qs, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_LIST_URL = "http://job.mohrss.gov.cn/cjobs/jobinfolist/listJobinfolistIndex"
USER_AGENT = "StudentResearchCrawler/1.0 (educational use; low request rate)"
FIELDS = [
    "job_title", "employer", "region", "salary", "publish_date",
    "education", "employment_type", "description", "detail_url", "crawl_time",
]
LABELS = {
    "employer": ("用人单位", "单位名称", "招聘单位", "企业名称", "公司名称"),
    "region": ("工作地点", "工作地区", "工作地址", "招聘地点", "地区"),
    "salary": ("薪酬", "薪资", "工资待遇", "月薪", "待遇"),
    "publish_date": ("发布日期", "发布时间", "发布日", "更新时间"),
    "education": ("学历要求", "学历"),
    "employment_type": ("用工类型", "工作性质", "职位类型", "招聘类型"),
}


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


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def normalized_url(url: str) -> str:
    parsed = urlparse(url)
    # Remove fragments, which do not identify a distinct resource.
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, parsed.query, ""))


def same_host(url: str, host: str) -> bool:
    return (urlparse(url).hostname or "").lower() == host.lower()


class JobCrawler:
    def __init__(self, list_url: str, pages: int, delay: float, timeout: int, output: Path):
        self.list_url = normalized_url(list_url)
        self.host = urlparse(self.list_url).hostname or ""
        self.pages_limit = max(1, pages)
        self.delay = max(1.0, delay)
        self.timeout = timeout
        self.output = output
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
            "Connection": "keep-alive",
        })
        retry = Retry(
            total=3, connect=3, read=2, status=3,
            backoff_factor=1.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset(("GET",)),
            respect_retry_after_header=True,
        )
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.robots: Optional[RobotFileParser] = None
        self.mongo_collection = None

    def check_robots(self) -> None:
        robots_url = urljoin(self.list_url, "/robots.txt")
        response = self.session.get(robots_url, timeout=self.timeout)
        response.raise_for_status()
        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(response.text.splitlines())
        self.robots = parser
        if not parser.can_fetch(USER_AGENT, self.list_url):
            raise PermissionError(f"robots.txt disallows the list URL: {self.list_url}")
        print(f"robots.txt checked: {robots_url}; list URL is allowed for this User-Agent")

    def allowed_by_robots(self, url: str) -> bool:
        if self.robots is None:
            return False
        return self.robots.can_fetch(USER_AGENT, url)

    def get(self, url: str) -> Optional[requests.Response]:
        if not self.allowed_by_robots(url):
            print(f"Skip (disallowed by robots.txt): {url}")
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

    @staticmethod
    def _anchor_is_pagination(anchor) -> bool:
        text = clean_text(anchor.get_text(" ", strip=True)).lower()
        rel = " ".join(anchor.get("rel", [])).lower()
        if "next" in rel or "下一页" in text or "下页" in text or text in {">", ">>", "›", "»"}:
            return True
        parent = anchor
        for _ in range(4):
            if parent is None:
                break
            marker = " ".join(parent.get("class", [])).lower() + " " + str(parent.get("id", "")).lower()
            if any(word in marker for word in ("page", "pagination", "pager", "分页")):
                return True
            parent = parent.parent
        href = anchor.get("href", "")
        query_keys = {key.lower() for key in parse_qs(urlparse(href).query)}
        return bool(query_keys.intersection({"page", "p", "pageno", "pagenum", "currentpage"})) and (text.isdigit() or text.lower() == "next")

    def parse_list(self, html: str, current_url: str) -> Tuple[List[Tuple[str, str]], List[str]]:
        soup = BeautifulSoup(html, "html.parser")
        details: Dict[str, str] = {}
        pages: List[str] = []
        current_path = urlparse(current_url).path.rstrip("/")

        for anchor in soup.select("a[href]"):
            href = anchor.get("href", "").strip()
            if not href or href.lower().startswith(("javascript:", "mailto:", "tel:")):
                continue
            absolute = normalized_url(urljoin(current_url, href))
            if not same_host(absolute, self.host):
                continue
            title = clean_text(anchor.get_text(" ", strip=True))
            if self._anchor_is_pagination(anchor):
                if absolute != normalized_url(current_url):
                    pages.append(absolute)
                continue
            parsed = urlparse(absolute)
            if parsed.path.rstrip("/") == current_path:
                continue
            if len(title) < 2 or title.lower() in {"详情", "查看", "查看详情", "更多", "more"}:
                continue
            # Ignore obvious site-wide navigation; accept linked job-like records.
            if any(x in (" ".join(anchor.get("class", []))).lower() for x in ("nav", "menu", "logo")):
                continue
            details.setdefault(absolute, title)
        return list(details.items()), list(dict.fromkeys(pages))

    @staticmethod
    def parse_detail(html: str, url: str, fallback_title: str) -> JobRecord:
        soup = BeautifulSoup(html, "html.parser")
        for node in soup.select("script, style, noscript, nav, footer"):
            node.decompose()

        title = ""
        for selector in ("h1", ".job-title", ".title", "title"):
            node = soup.select_one(selector)
            if node:
                title = clean_text(node.get_text(" ", strip=True))
                if title:
                    break
        title = title or fallback_title

        found: Dict[str, str] = {}
        # Label/value tables and definition lists are the least ambiguous source.
        for row in soup.select("tr"):
            cells = row.find_all(["th", "td"], recursive=False)
            if len(cells) >= 2:
                label = clean_text(cells[0].get_text(" ", strip=True)).rstrip(":：")
                value = clean_text(" ".join(c.get_text(" ", strip=True) for c in cells[1:]))
                for field, names in LABELS.items():
                    if label in names and value:
                        found.setdefault(field, value)
        for term in soup.select("dt"):
            value_node = term.find_next_sibling("dd")
            label = clean_text(term.get_text(" ", strip=True)).rstrip(":：")
            value = clean_text(value_node.get_text(" ", strip=True)) if value_node else ""
            for field, names in LABELS.items():
                if label in names and value:
                    found.setdefault(field, value)

        full_text = clean_text(soup.get_text(" ", strip=True))
        for field, names in LABELS.items():
            if field in found:
                continue
            for label in names:
                match = re.search(re.escape(label) + r"\s*[：:]\s*([^|]{1,100})", full_text)
                if match:
                    found[field] = clean_text(match.group(1))
                    break

        content = ""
        for selector in (".job-content", ".job-detail", ".content", "article", "main"):
            node = soup.select_one(selector)
            if node:
                content = clean_text(node.get_text(" ", strip=True))
                if len(content) > 30:
                    break
        if not content:
            content = full_text
        return JobRecord(
            job_title=title,
            employer=found.get("employer", ""),
            region=found.get("region", ""),
            salary=found.get("salary", ""),
            publish_date=found.get("publish_date", ""),
            education=found.get("education", ""),
            employment_type=found.get("employment_type", ""),
            description=content[:8000],
            detail_url=url,
            crawl_time=datetime.now().astimezone().isoformat(timespec="seconds"),
        )

    def connect_mongodb(self) -> None:
        uri = os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017/")
        try:
            from pymongo import MongoClient
            client = MongoClient(uri, serverSelectionTimeoutMS=2500)
            client.admin.command("ping")
            self.mongo_collection = client["job_project"]["public_recruitment"]
            print("MongoDB connected: job_project.public_recruitment")
        except Exception as exc:
            print(f"MongoDB unavailable; will save CSV/JSON only ({exc})")

    def store(self, records: Iterable[JobRecord]) -> None:
        self.output.mkdir(parents=True, exist_ok=True)
        rows = [asdict(record) for record in records]
        csv_path = self.output / "job_records.csv"
        json_path = self.output / "job_records.json"
        with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        json_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        if self.mongo_collection is not None and rows:
            try:
                from pymongo import UpdateOne
                operations = [UpdateOne({"detail_url": row["detail_url"]}, {"$set": row}, upsert=True) for row in rows]
                self.mongo_collection.bulk_write(operations, ordered=False)
            except Exception as exc:
                print(f"MongoDB write failed; CSV/JSON are available ({exc})", file=sys.stderr)
        print(f"Saved {len(rows)} records to {csv_path} and {json_path}")
        if rows:
            count = sum(bool(row[field]) for row in rows for field in FIELDS)
            possible = len(rows) * len(FIELDS)
            print(f"Overall field completeness: {count / possible:.1%} ({count}/{possible})")

    def run(self) -> List[JobRecord]:
        self.check_robots()
        self.connect_mongodb()
        queue = [self.list_url]
        seen_pages: Set[str] = set()
        seen_details: Dict[str, str] = {}
        while queue and len(seen_pages) < self.pages_limit:
            page_url = queue.pop(0)
            if page_url in seen_pages:
                continue
            seen_pages.add(page_url)
            print(f"[{len(seen_pages)}/{self.pages_limit}] List page: {page_url}")
            response = self.get(page_url)
            if response is None:
                continue
            details, next_pages = self.parse_list(response.text, response.url)
            print(f"  Found {len(details)} candidate detail links and {len(next_pages)} pagination links")
            for detail_url, title in details:
                seen_details.setdefault(detail_url, title)
            for next_url in next_pages:
                if next_url not in seen_pages and next_url not in queue and self.allowed_by_robots(next_url):
                    queue.append(next_url)
            time.sleep(random.uniform(self.delay, self.delay + 0.8))
        if len(seen_pages) < self.pages_limit and not queue:
            print("Pagination links ended before the requested page count; no page URL was fabricated.")

        records: List[JobRecord] = []
        for index, (detail_url, fallback_title) in enumerate(seen_details.items(), start=1):
            if not self.allowed_by_robots(detail_url):
                print(f"Skip disallowed detail URL: {detail_url}")
                continue
            print(f"Detail {index}/{len(seen_details)}: {detail_url}")
            response = self.get(detail_url)
            if response is not None:
                records.append(self.parse_detail(response.text, response.url, fallback_title))
            time.sleep(random.uniform(self.delay, self.delay + 0.8))
        self.store(records)
        return records


def main() -> int:
    parser = argparse.ArgumentParser(description="Polite crawler for public recruitment listings")
    parser.add_argument("--list-url", default=DEFAULT_LIST_URL, help="verified public listing page URL")
    parser.add_argument("--pages", type=int, default=5, help="maximum number of listing pages (default: 5)")
    parser.add_argument("--delay", type=float, default=2.0, help="minimum delay between requests, seconds (minimum 1)")
    parser.add_argument("--timeout", type=int, default=20, help="request timeout in seconds")
    parser.add_argument("--output", type=Path, default=Path("data"), help="output directory")
    args = parser.parse_args()
    if args.pages < 1:
        parser.error("--pages must be at least 1")
    if not urlparse(args.list_url).scheme.startswith("http"):
        parser.error("--list-url must be an HTTP(S) URL")
    try:
        JobCrawler(args.list_url, args.pages, args.delay, args.timeout, args.output).run()
    except (PermissionError, requests.RequestException) as exc:
        print(f"Crawl stopped safely: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
