#!/usr/bin/env python3
"""Analyze announcement CSV output and save charts using Matplotlib Agg."""
import argparse
import csv
import re
from collections import Counter
from pathlib import Path

REQUIRED = ["job_title", "publish_date", "detail_url", "source_page", "crawl_time"]
OPTIONAL = ["employer", "region", "salary", "education", "employment_type", "description"]


def read_rows(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def configure_chinese_font(matplotlib):
    """Configure a local Windows CJK font without changing chart text."""
    from matplotlib import font_manager

    candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ]
    for font_path in candidates:
        if not Path(font_path).exists():
            continue
        try:
            font_manager.fontManager.addfont(font_path)
            font_name = font_manager.FontProperties(fname=font_path).get_name()
            matplotlib.rcParams["font.family"] = [font_name]
            matplotlib.rcParams["axes.unicode_minus"] = False
            return font_name
        except (OSError, RuntimeError, KeyError):
            continue
    matplotlib.rcParams["font.family"] = ["DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze public recruitment announcement CSV")
    parser.add_argument("--input", type=Path, default=Path("data/job_records.csv"))
    parser.add_argument("--output", type=Path, default=Path("data"))
    args = parser.parse_args()
    if not args.input.exists():
        parser.error(f"CSV not found: {args.input}; run crawler.py first")
    rows = read_rows(args.input)
    print(f"Unique announcement records: {len(rows)}")
    if not rows:
        print("No records available for analysis.")
        return 0

    print("\nRequired announcement-field completeness:")
    total_present = 0
    for field in REQUIRED:
        count = sum(bool((row.get(field) or "").strip()) for row in rows)
        total_present += count
        print(f"  {field}: {count}/{len(rows)} ({count / len(rows):.1%})")
    rate = total_present / (len(rows) * len(REQUIRED))
    print(f"Overall completeness: {rate:.1%} — {'PASS' if rate >= .9 else 'NOT MET'}")

    print("\nOptional fields (may not be present on linked public posts):")
    for field in OPTIONAL:
        count = sum(bool((row.get(field) or "").strip()) for row in rows)
        print(f"  {field}: {count}/{len(rows)} ({count / len(rows):.1%})")

    months = Counter()
    for row in rows:
        match = re.search(r"(20\d{2})[-/.年](\d{1,2})", (row.get("publish_date") or "").strip())
        if match:
            months[f"{match.group(1)}-{int(match.group(2)):02d}"] += 1
    if months:
        print("\nAnnouncements by publication month:")
        for month, count in sorted(months.items()):
            print(f"  {month}: {count}")

    try:
        import matplotlib
        matplotlib.use("Agg", force=True)
        font_name = configure_chinese_font(matplotlib)
        if font_name:
            print(f"Chinese chart font configured: {font_name}")
        else:
            print("WARNING: no CJK font found; Chinese chart labels may not render.")
        import matplotlib.pyplot as plt

        args.output.mkdir(parents=True, exist_ok=True)
        counts = Counter((row.get("publish_date") or "未填写")[:7] for row in rows)
        labels, values = zip(*counts.most_common())
        fig, ax = plt.subplots(figsize=(10, 5))
        ax.bar(list(labels), list(values), color="#3977b8")
        ax.set_title("招聘公告发布日期分布")
        ax.set_xlabel("月份/日期")
        ax.set_ylabel("公告数量")
        ax.tick_params(axis="x", labelrotation=45)
        fig.tight_layout()
        chart = args.output / "announcement_date_counts.png"
        fig.savefig(chart, dpi=160, bbox_inches="tight")
        plt.close(fig)
        print(f"Chart saved: {chart}")
    except ImportError:
        print("matplotlib is not installed; skipped chart generation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
