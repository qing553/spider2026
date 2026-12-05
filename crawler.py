#!/usr/bin/env python3
"""Polite public-job crawler with pagination checks and robots.txt enforcement."""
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
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DEFAULT_LIST_URL = "http://job.mohrss.gov.cn/cjobs/lkysudiZ?pageNO=1&GJ=&job="
USER_AGENT = "StudentResearchCrawler/1.0 (educational use; low request rate)"
FIELDS = ["job_title", "employer", "region", "salary", "publish_date", "education", "employment_type", "description", "detail_url", "crawl_time"]
# Required fields are those displayed in the public job detail template. Date and
# employment type are optional because the observed pages do not always provide them.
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


def make_page_url(seed_url: str, page_number: int) -> str:
    p = urlparse(seed_url)
    params = parse_qsl(p.query, keep_blank_values=True)
    updated, found = [], False
    for key, value in params:
        if key.lower() == "pageno":
            updated.append((key, str(page_number)))
            found = True
        else:
            updated.append((key, value))
    if not found:
        updated.append(("pageNO", str(page_number)))
    return urlunparse((p.scheme, p.netloc, p.path, p.params, urlencode(updated), ""))


def extract_value(text: str, labels: Tuple[str, ...]) -> str:
    """Extract a label's value up to the next metadata/section label."""
    all_labels = sorted(set(STOP_LABELS + tuple(x for values in LABELS.values() for x in values)), key=len, reverse=True)
    stop = "|".join(re.escape(x) for x in all_labels)
    for label in sorted(labels, key=len, reverse=True):
        pattern = re.compile(r"(?:^|\s)" + re.escape(label) + r"\s*[：:]\s*(.*?)(?=\s*(?:" + stop + r")\s*[：:]|\s*(?:岗位描述|单位简介|联系方式|联\s*系\s*人|温馨提示)|$)")
        match = pattern.search(text)
        if match:
            result = clean_text(match.group(1)).strip(" ：:，,")
            if result:
                return result
    return ""


def find_salary(text: str) -> str:
    labeled = extract_value(text, LABELS["salary"])
    if labeled:
        return labeled
    match = re.search(r"(\d+(?:\.\d+)?\s*(?:元|千|万)(?:以上|以下|左右)?\s*(?:/月|/天|/年|每月|每天)?|面议)\s*(?=举报|招聘单位|学历要求)", text[:1500])
    return clean_text(match.group(1)) if match else ""


class JobCrawler:
    def __init__(self, list_url: str, pages: int, delay: float, timeout: int, output: Path):
        self.list_url = normalized_url(list_url)
        self.host = urlparse(list_url).hostname or ""
        self.pages_limit = pages
        self.delay = max(1.0, delay)
        self.timeout = timeout
        self.output = output
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml", "Accept-Language": "zh-CN,zh;q=0.9"})
        retry = Retry(total=3, connect=3, read=2, status=3, backoff_factor=1.5,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=frozenset(("GET",)), respect_retry_after_header=True)
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.robots: Optional[RobotFileParser] = None
        self.mongo_collection = None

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
            # Keep only observed job-detail routes, avoiding site-wide navigation links.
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

        description = ""
        match = re.search(r"岗位描述\s*(.*?)(?=\s*单位简介|\s*联系方式|\s*联\s*系\s*人|$)", text)
        if match:
            description = clean_text(match.group(1))

        title = ""
        breadcrumb = re.search(r"招聘岗位\s*[>＞]\s*(.*?)\s*温馨提示", text)
        if breadcrumb:
            crumb = clean_text(breadcrumb.group(1))
            employer = values.get("employer", "")
            if employer and crumb.startswith(employer):
                crumb = clean_text(crumb[len(employer):])
            # Breadcrumb may contain employer + job + surrounding labels; prefer job title before salary/report labels.
            crumb = re.split(r"\s*(?:\d+(?:\.\d+)?\s*(?:元|千|万)|面议|举报)\s*", crumb)[0].strip()
            title = crumb
        if not title:
            for selector in ("h1", ".job-name", ".job-title", ".position-name"):
                node = soup.select_one(selector)
                candidate = clean_text(node.get_text(" ", strip=True)) if node else ""
                if candidate and candidate not in ("中国公共招聘网", "招聘岗位"):
                    title = candidate
                    break
        title = title or clean_text(fallback_title)

        return JobRecord(
            job_title=title,
            employer=values.get("employer", ""),
            region=values.get("region", ""),
            salary=find_salary(text),
            publish_date=values.get("publish_date", ""),
            education=values.get("education", ""),
            employment_type=values.get("employment_type", ""),
            description=description[:8000],
            detail_url=url,
            crawl_time=datetime.now().astimezone().isoformat(timespec="seconds"),
        )

    def connect_mongodb(self) -> None:
        try:
            from pymongo import MongoClient
            client = MongoClient(os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017/"), serverSelectionTimeoutMS=2500)
            client.admin.command("ping")
            self.mongo_collection = client["job_project"]["public_recruitment"]
            print("MongoDB connected: job_project.public_recruitment")
        except Exception as exc:
            print(f"MongoDB unavailable; CSV/JSON only ({exc})")

    def store(self, records: Iterable[JobRecord]) -> None:
        self.output.mkdir(parents=True, exist_ok=True)
        rows = [asdict(x) for x in records]
        with (self.output / "job_records.csv").open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        (self.output / "job_records.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        if self.mongo_collection is not None and rows:
            try:
                from pymongo import UpdateOne
                self.mongo_collection.bulk_write([UpdateOne({"detail_url": r["detail_url"]}, {"$set": r}, upsert=True) for r in rows], ordered=False)
            except Exception as exc:
                print(f"MongoDB write failed ({exc})", file=sys.stderr)
        print(f"Saved {len(rows)} unique records to {self.output / 'job_records.csv'} and job_records.json")
        if rows:
            total = len(rows) * len(REQUIRED_FIELDS)
            present = sum(bool(str(r.get(f, "")).strip()) for r in rows for f in REQUIRED_FIELDS)
            rate = present / total
            print(f"Required-field completeness: {rate:.1%} ({present}/{total}); target >= 90%: {'PASS' if rate >= .9 else 'NOT MET'}")
            for f in REQUIRED_FIELDS:
                n = sum(bool(str(r.get(f, "")).strip()) for r in rows)
                print(f"  {f}: {n}/{len(rows)} ({n/len(rows):.1%})")
            print("Optional fields (publish_date, employment_type) are reported separately and are not fabricated when absent.")

    def run(self) -> List[JobRecord]:
        self.check_robots()
        self.connect_mongodb()
        page_no = 1
        query = dict(parse_qsl(urlparse(self.list_url).query, keep_blank_values=True))
        try:
            page_no = int(next((v for k, v in parse_qsl(urlparse(self.list_url).query, keep_blank_values=True) if k.lower() == "pageno"), "1"))
        except ValueError:
            page_no = 1
        seed_page = page_no
        seen_details: Dict[str, str] = {}
        page_fingerprints: List[Set[str]] = []
        for index in range(self.pages_limit):
            requested_page = seed_page + index
            page_url = make_page_url(self.list_url, requested_page)
            print(f"[{index+1}/{self.pages_limit}] List page requested pageNO={requested_page}: {page_url}")
            response = self.get(page_url)
            if response is None:
                continue
            current_url = response.url
            links = self.parse_list(response.text, current_url)
            keys = {urlparse(u).query or urlparse(u).path for u, _ in links}
            prior = set().union(*page_fingerprints) if page_fingerprints else set()
            new_count = len(keys - prior)
            page_fingerprints.append(keys)
            print(f"  Candidate details: {len(links)}; new vs earlier pages: {new_count}")
            if index and keys and keys == page_fingerprints[index - 1]:
                print("  WARNING: this page has the same detail-link set as the previous page; pageNO may be ignored by the server.")
            for url, title in links:
                seen_details.setdefault(url, title)
            time.sleep(random.uniform(self.delay, self.delay + 0.6))

        records: List[JobRecord] = []
        for idx, (url, title) in enumerate(seen_details.items(), 1):
            if not self.allowed(url):
                print(f"Skip disallowed detail URL: {url}")
                continue
            print(f"Detail {idx}/{len(seen_details)}: {url}")
            response = self.get(url)
            if response is not None:
                records.append(self.parse_detail(response.text, response.url, title))
            time.sleep(random.uniform(self.delay, self.delay + 0.6))
        self.store(records)
        unique_pages = len({frozenset(x) for x in page_fingerprints if x})
        print(f"Listing pages requested: {self.pages_limit}; distinct non-empty page link sets: {unique_pages}; unique details: {len(records)}")
        if self.pages_limit >= 5 and len(records) < 100:
            print("NOTE: five pages were requested, but repeated page content means this is fewer than 100 unique records. Do not report 100 records.")
        return records


def main() -> int:
    parser = argparse.ArgumentParser(description="Polite crawler for public recruitment listings")
    parser.add_argument("--list-url", default=DEFAULT_LIST_URL, help="verified public listing URL with pageNO parameter")
    parser.add_argument("--pages", type=int, default=5, help="maximum sequential pages to inspect (default 5)")
    parser.add_argument("--delay", type=float, default=2.0, help="minimum delay in seconds (minimum 1)")
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--output", type=Path, default=Path("data"))
    args = parser.parse_args()
    if args.pages < 1 or args.pages > 100:
        parser.error("--pages must be between 1 and 100")
    if urlparse(args.list_url).scheme not in ("http", "https"):
        parser.error("--list-url must use HTTP or HTTPS")
    try:
        JobCrawler(args.list_url, args.pages, args.delay, args.timeout, args.output).run()
    except (PermissionError, requests.RequestException, ValueError) as exc:
        print(f"Crawl stopped safely: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
