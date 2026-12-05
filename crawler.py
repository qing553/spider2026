#!/usr/bin/env python3
"""Polite public-job crawler with observed-filter discovery and deduplicated pagination."""
from __future__ import annotations

import argparse
import csv
import itertools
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
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_LIST_URL = "http://job.mohrss.gov.cn/cjobs/lkysudiZ?pageNO=1&GJ=&job="
USER_AGENT = "StudentResearchCrawler/1.0 (educational use; low request rate)"
FIELDS = ["job_title", "employer", "region", "salary", "publish_date", "education", "employment_type", "description", "detail_url", "crawl_time"]
REQUIRED_FIELDS = ["job_title", "employer", "region", "salary", "education", "description", "detail_url"]
LABELS = {
    "employer": ("招聘单位", "用人单位", "单位名称", "招聘企业", "企业名称", "公司名称"),
    "region": ("工作地点", "工作地区", "工作地址", "招聘地点", "地区"),
    "salary": ("薪酬待遇", "薪酬", "薪资", "工资待遇", "月薪", "待遇"),
    "publish_date": ("发布日期", "发布时间", "发布日", "更新时间"),
    "education": ("学历要求", "学历"),
    "employment_type": ("工作性质", "用工类型", "职位类型", "招聘类型"),
}
STOP_LABELS = ("提供住宿", "发布机构", "岗位描述", "单位简介", "联系方式", "联 系 人", "温馨提示", "工作地点", "学历要求", "招聘单位", "工作性质", "薪酬", "工资待遇", "发布日期", "发布时间")
FILTER_NAMES = {"gj", "job"}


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
    value = (value or "").replace("x5c;n", " ").replace("\\n", " ")
    value = value.replace("xff0c;", "，").replace("rarr;", "→").replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", value).strip()


def normalized_url(url: str) -> str:
    p = urlparse(url)
    return urlunparse((p.scheme, p.netloc, p.path, p.params, p.query, ""))


def build_list_url(seed_url: str, page_number: int, filters: Dict[str, str]) -> str:
    p = urlparse(seed_url)
    params = parse_qsl(p.query, keep_blank_values=True)
    result: List[Tuple[str, str]] = []
    seen_page = False
    existing_filter_keys = set()
    for key, value in params:
        lower = key.lower()
        if lower == "pageno":
            result.append((key, str(page_number)))
            seen_page = True
        elif lower in FILTER_NAMES:
            existing_filter_keys.add(lower)
            replacement = next((v for k, v in filters.items() if k.lower() == lower), "")
            result.append((key, replacement))
        else:
            result.append((key, value))
    if not seen_page:
        result.append(("pageNO", str(page_number)))
    for key, value in filters.items():
        if key.lower() not in existing_filter_keys:
            result.append((key, value))
    return urlunparse((p.scheme, p.netloc, p.path, p.params, urlencode(result), ""))


def extract_value(text: str, labels: Tuple[str, ...]) -> str:
    boundaries = sorted(set(STOP_LABELS + tuple(x for values in LABELS.values() for x in values)), key=len, reverse=True)
    stop = "|".join(re.escape(x) for x in boundaries)
    for label in sorted(labels, key=len, reverse=True):
        pattern = re.compile(r"(?:^|\s)" + re.escape(label) + r"\s*[：:]\s*(.*?)(?=\s*(?:" + stop + r")\s*[：:]|\s*(?:岗位描述|单位简介|联系方式|联\s*系\s*人|温馨提示)|$)")
        match = pattern.search(text)
        if match:
            value = clean_text(match.group(1)).strip(" ：:，,")
            if value:
                return value
    return ""


def find_salary(text: str) -> str:
    value = extract_value(text, LABELS["salary"])
    if value:
        return value
    match = re.search(r"(\d+(?:\.\d+)?\s*(?:元|千|万)(?:以上|以下|左右)?\s*(?:/月|/天|/年|每月|每天)?|面议)\s*(?=举报|招聘单位|学历要求)", text[:1500])
    return clean_text(match.group(1)) if match else ""


class JobCrawler:
    def __init__(self, list_url: str, pages: int, delay: float, timeout: int, output: Path, target: int, max_filters: int):
        self.list_url = normalized_url(list_url)
        self.host = urlparse(list_url).hostname or ""
        self.pages_limit = pages
        self.delay = max(1.0, delay)
        self.timeout = timeout
        self.output = output
        self.target = max(1, target)
        self.max_filters = max(1, max_filters)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml", "Accept-Language": "zh-CN,zh;q=0.9"})
        retry = Retry(total=3, connect=3, read=2, status=3, backoff_factor=1.5,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=frozenset(("GET",)), respect_retry_after_header=True)
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.robots: Optional[RobotFileParser] = None
        self.mongo_collection = None
        self.listing_pages: List[Dict[str, object]] = []

    def check_robots(self) -> None:
        robots_url = urljoin(self.list_url, "/robots.txt")
        response = self.session.get(robots_url, timeout=self.timeout)
        response.raise_for_status()
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        self.robots = parser
        if not parser.can_fetch(USER_AGENT, self.list_url):
            raise PermissionError(f"robots.txt disallows list URL: {self.list_url}")
        print(f"robots.txt checked: {robots_url}; list URL is allowed")

    def allowed(self, url: str) -> bool:
        return self.robots is not None and self.robots.can_fetch(USER_AGENT, url)

    def get(self, url: str) -> Optional[requests.Response]:
        if not self.allowed(url):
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

    def discover_filter_variants(self, html: str) -> List[Dict[str, str]]:
        """Use only actual option values exposed in public GET forms; never guess codes."""
        soup = BeautifulSoup(html, "html.parser")
        values: Dict[str, List[str]] = {"GJ": [], "job": []}
        for form in soup.find_all("form"):
            method = (form.get("method") or "get").strip().lower()
            if method != "get":
                if any((el.get("name") or "").lower() in FILTER_NAMES for el in form.select("select,input")):
                    print("Filter form uses POST; skipping automatic filter submission and keeping to public GET requests.")
                continue
            for element in form.select("select[name], input[name]" ):
                name = (element.get("name") or "").strip()
                if name.lower() not in FILTER_NAMES:
                    continue
                if element.name == "select":
                    for option in element.select("option[value]"):
                        value = option.get("value", "").strip()
                        label = clean_text(option.get_text(" ", strip=True))
                        if value and value not in values[name] and label not in {"全部", "请选择", "不限"}:
                            values[name].append(value)
                elif (element.get("type") or "").lower() in {"radio", "checkbox"}:
                    value = element.get("value", "").strip()
                    if value and value not in values[name]:
                        values[name].append(value)
        # Generate individual observed filters first, then paired values. The cap
        # bounds requests and avoids turning discovery into a broad high-volume crawl.
        variants: List[Dict[str, str]] = [{}]
        for key, options in values.items():
            for value in options:
                variants.append({key: value})
                if len(variants) >= self.max_filters:
                    break
            if len(variants) >= self.max_filters:
                break
        if len(variants) < self.max_filters and values["GJ"] and values["job"]:
            for gj, job in itertools.product(values["GJ"], values["job"]):
                variants.append({"GJ": gj, "job": job})
                if len(variants) >= self.max_filters:
                    break
        deduped: List[Dict[str, str]] = []
        seen = set()
        for variant in variants:
            token = tuple(sorted(variant.items()))
            if token not in seen:
                seen.add(token)
                deduped.append(variant)
        print(f"Discovered public GET filter variants from page controls: {len(deduped)-1} (request cap {self.max_filters-1}); values are not guessed.")
        return deduped[:self.max_filters]

    def parse_list(self, html: str, current_url: str) -> List[Tuple[str, str]]:
        soup = BeautifulSoup(html, "html.parser")
        found: Dict[str, str] = {}
        for a in soup.select("a[href]"):
            href = a.get("href", "").strip()
            if not href or href.lower().startswith(("javascript:", "mailto:", "tel:")):
                continue
            url = normalized_url(urljoin(current_url, href))
            if (urlparse(url).hostname or "").lower() != self.host.lower():
                continue
            path = urlparse(url).path.lower()
            if "showwlzpgw" not in path and "/htmls/cb21gwpages/" not in path:
                continue
            title = clean_text(a.get_text(" ", strip=True))
            if len(title) > 1:
                found.setdefault(url, title)
        return list(found.items())

    @staticmethod
    def parse_detail(html: str, url: str, fallback_title: str) -> JobRecord:
        soup = BeautifulSoup(html, "html.parser")
        for node in soup.select("script, style, noscript, nav, footer"):
            node.decompose()
        text = clean_text(soup.get_text(" ", strip=True))
        values = {field: extract_value(text, labels) for field, labels in LABELS.items()}
        description_match = re.search(r"岗位描述\s*(.*?)(?=\s*单位简介|\s*联系方式|\s*联\s*系\s*人|$)", text)
        description = clean_text(description_match.group(1)) if description_match else ""
        title = ""
        breadcrumb = re.search(r"招聘岗位\s*[>＞]\s*(.*?)\s*温馨提示", text)
        if breadcrumb:
            crumb = clean_text(breadcrumb.group(1))
            employer = values.get("employer", "")
            if employer and crumb.startswith(employer):
                crumb = clean_text(crumb[len(employer):])
            crumb = re.split(r"\s*(?:\d+(?:\.\d+)?\s*(?:元|千|万)|面议|举报)\s*", crumb)[0].strip()
            title = crumb
        if not title:
            for selector in ("h1", ".job-name", ".job-title", ".position-name"):
                node = soup.select_one(selector)
                candidate = clean_text(node.get_text(" ", strip=True)) if node else ""
                if candidate and candidate not in ("中国公共招聘网", "招聘岗位"):
                    title = candidate
                    break
        return JobRecord(job_title=title or clean_text(fallback_title), employer=values.get("employer", ""),
                         region=values.get("region", ""), salary=find_salary(text),
                         publish_date=values.get("publish_date", ""), education=values.get("education", ""),
                         employment_type=values.get("employment_type", ""), description=description[:8000],
                         detail_url=url, crawl_time=datetime.now().astimezone().isoformat(timespec="seconds"))

    def connect_mongodb(self) -> None:
        try:
            from pymongo import MongoClient
            client = MongoClient(os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017/"), serverSelectionTimeoutMS=2500)
            client.admin.command("ping")
            self.mongo_collection = client["job_project"]["public_recruitment"]
            print("MongoDB connected: job_project.public_recruitment")
        except Exception as exc:
            print(f"MongoDB unavailable; CSV/JSON only ({exc})")

    def store(self, records: Iterable[JobRecord], summary: Dict[str, object]) -> None:
        self.output.mkdir(parents=True, exist_ok=True)
        rows = [asdict(item) for item in records]
        with (self.output / "job_records.csv").open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        (self.output / "job_records.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        (self.output / "crawl_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        if self.mongo_collection is not None and rows:
            try:
                from pymongo import UpdateOne
                self.mongo_collection.bulk_write([UpdateOne({"detail_url": row["detail_url"]}, {"$set": row}, upsert=True) for row in rows], ordered=False)
            except Exception as exc:
                print(f"MongoDB write failed ({exc})", file=sys.stderr)
        print(f"Saved {len(rows)} unique records to {self.output / 'job_records.csv'} and job_records.json")
        if rows:
            total = len(rows) * len(REQUIRED_FIELDS)
            present = sum(bool(str(row.get(field, "")).strip()) for row in rows for field in REQUIRED_FIELDS)
            rate = present / total
            print(f"Required-field completeness: {rate:.1%} ({present}/{total}); target >= 90%: {'PASS' if rate >= .9 else 'NOT MET'}")
            for field in REQUIRED_FIELDS:
                count = sum(bool(str(row.get(field, "")).strip()) for row in rows)
                print(f"  {field}: {count}/{len(rows)} ({count/len(rows):.1%})")

    def run(self) -> List[JobRecord]:
        self.check_robots()
        self.connect_mongodb()
        # Fetch the supplied base listing once; inspect its actual GET controls.
        first_url = build_list_url(self.list_url, 1, {})
        first_response = self.get(first_url)
        if first_response is None:
            raise RuntimeError("Could not fetch the starting public listing page")
        variants = self.discover_filter_variants(first_response.text)
        seen_details: Dict[str, str] = {}
        global_page_sets: Set[frozenset] = set()
        distinct_page_count = 0

        for variant_index, filters in enumerate(variants, start=1):
            if len(seen_details) >= self.target:
                break
            print(f"Filter set {variant_index}/{len(variants)}: {filters or 'unfiltered'}")
            local_page_sets: Set[frozenset] = set()
            repeated = False
            for page_no in range(1, self.pages_limit + 1):
                list_url = build_list_url(self.list_url, page_no, filters)
                # Reuse fetched first page for the unfiltered first variant.
                response = first_response if variant_index == 1 and page_no == 1 else self.get(list_url)
                if response is None:
                    break
                links = self.parse_list(response.text, response.url)
                link_set = frozenset(url for url, _ in links)
                new_in_page = sum(url not in seen_details for url, _ in links)
                print(f"  pageNO={page_no}: {len(links)} candidates; {new_in_page} not seen in earlier filter/page results")
                if not links:
                    print("  Empty page; stop this filter variant.")
                    break
                if link_set in local_page_sets:
                    print("  Repeated page link set for this filter; stop paginating this variant.")
                    repeated = True
                    break
                local_page_sets.add(link_set)
                if link_set not in global_page_sets:
                    global_page_sets.add(link_set)
                    distinct_page_count += 1
                for url, title in links:
                    seen_details.setdefault(url, title)
                self.listing_pages.append({"url": list_url, "filters": filters, "pageNO": page_no, "candidate_count": len(links), "new_detail_count": new_in_page, "link_set_repeated": False})
                if len(seen_details) >= self.target:
                    break
                time.sleep(random.uniform(self.delay, self.delay + 0.6))
            if not repeated and self.pages_limit > 1:
                print(f"  Finished up to {self.pages_limit} pages for this filter or reached the data target.")

        records: List[JobRecord] = []
        for index, (url, fallback) in enumerate(seen_details.items(), start=1):
            if not self.allowed(url):
                print(f"Skip disallowed detail URL: {url}")
                continue
            print(f"Detail {index}/{len(seen_details)}: {url}")
            response = self.get(url)
            if response is not None:
                records.append(self.parse_detail(response.text, response.url, fallback))
            time.sleep(random.uniform(self.delay, self.delay + 0.6))
        summary = {
            "source_list_url": self.list_url,
            "crawl_time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "requested_pages_per_filter_max": self.pages_limit,
            "filter_variants_discovered": len(variants),
            "listing_pages_fetched": len(self.listing_pages),
            "distinct_nonempty_link_sets": distinct_page_count,
            "unique_detail_links": len(seen_details),
            "detail_records_saved": len(records),
            "target_unique_records": self.target,
            "target_reached": len(records) >= self.target,
            "pages": self.listing_pages,
        }
        self.store(records, summary)
        print(f"Listing pages fetched: {len(self.listing_pages)}; distinct non-empty page link sets: {distinct_page_count}; unique details saved: {len(records)}")
        print(f"Target {self.target} unique records: {'REACHED' if len(records) >= self.target else 'NOT REACHED'}; see data/crawl_summary.json")
        return records


def main() -> int:
    parser = argparse.ArgumentParser(description="Polite crawler for public recruitment listings")
    parser.add_argument("--list-url", default=DEFAULT_LIST_URL, help="verified public listing URL")
    parser.add_argument("--pages", type=int, default=5, help="max sequential pages per observed filter (1-100)")
    parser.add_argument("--target", type=int, default=100, help="stop discovering pages after this many unique detail links")
    parser.add_argument("--max-filter-variants", type=int, default=20, help="cap observed GET filter variants including unfiltered")
    parser.add_argument("--delay", type=float, default=2.0, help="minimum delay between requests; minimum 1 second")
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--output", type=Path, default=Path("data"))
    args = parser.parse_args()
    if not 1 <= args.pages <= 100:
        parser.error("--pages must be between 1 and 100")
    if not 1 <= args.max_filter_variants <= 50:
        parser.error("--max-filter-variants must be between 1 and 50")
    if urlparse(args.list_url).scheme not in ("http", "https"):
        parser.error("--list-url must use HTTP or HTTPS")
    try:
        JobCrawler(args.list_url, args.pages, args.delay, args.timeout, args.output, args.target, args.max_filter_variants).run()
    except (PermissionError, requests.RequestException, ValueError, RuntimeError) as exc:
        print(f"Crawl stopped safely: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
