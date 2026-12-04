#!/usr/bin/env python3
"""Basic quality checks, descriptive statistics and optional charts for crawler CSV."""

import argparse
import csv
from collections import Counter
from pathlib import Path

FIELDS = ["job_title", "employer", "region", "salary", "publish_date", "education", "employment_type", "description", "detail_url", "crawl_time"]


def read_rows(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze job_records.csv")
    parser.add_argument("--input", type=Path, default=Path("data/job_records.csv"))
    parser.add_argument("--output", type=Path, default=Path("data"))
    args = parser.parse_args()
    if not args.input.exists():
        parser.error(f"CSV not found: {args.input}; run crawler.py first")
    rows = read_rows(args.input)
    print(f"Records: {len(rows)}")
    if not rows:
        print("No records available for analysis.")
        return 0

    for field in FIELDS:
        populated = sum(bool((row.get(field) or "").strip()) for row in rows)
        print(f"{field}: {populated}/{len(rows)} ({populated / len(rows):.1%})")

    for field in ("region", "education", "employment_type"):
        counts = Counter((row.get(field) or "未填写").strip() or "未填写" for row in rows)
        print(f"\nTop values for {field}:")
        for value, count in counts.most_common(10):
            print(f"  {value}: {count}")

    # Parse date prefixes where possible; preserve source values in CSV.
    dates = Counter()
    for row in rows:
        raw = (row.get("publish_date") or "").strip()
        match = __import__("re").search(r"(20\d{2})[-/.年](\d{1,2})", raw)
        if match:
            dates[f"{match.group(1)}-{int(match.group(2)):02d}"] += 1
    if dates:
        print("\nPublication counts by month:")
        for month, count in sorted(dates.items()):
            print(f"  {month}: {count}")

    try:
        import matplotlib.pyplot as plt
        args.output.mkdir(parents=True, exist_ok=True)
        for field, filename, title in (
            ("region", "region_counts.png", "Recruitment records by region"),
            ("education", "education_counts.png", "Recruitment records by education"),
        ):
            counts = Counter((row.get(field) or "未填写").strip() or "未填写" for row in rows)
            top = counts.most_common(10)
            if top:
                labels, values = zip(*top)
                plt.figure(figsize=(10, 5))
                plt.bar(labels, values)
                plt.title(title)
                plt.ylabel("Records")
                plt.xticks(rotation=35, ha="right")
                plt.tight_layout()
                path = args.output / filename
                plt.savefig(path, dpi=150)
                plt.close()
                print(f"Chart saved: {path}")
    except ImportError:
        print("matplotlib is not installed; skipped chart generation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
