#!/usr/bin/env python3
"""Analyze crawler CSV, report required-field quality, and save readable charts."""
import argparse
import csv
import re
from collections import Counter
from pathlib import Path

FIELDS = ["job_title", "employer", "region", "salary", "publish_date", "education", "employment_type", "description", "detail_url", "crawl_time"]
REQUIRED = ["job_title", "employer", "region", "salary", "education", "description", "detail_url"]


def read_rows(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def configure_chinese_font(matplotlib):
    """Use an installed CJK font when available (Windows, macOS, or Linux)."""
    from matplotlib import font_manager
    candidates = [
        ("C:/Windows/Fonts/msyh.ttc", "Microsoft YaHei"),
        ("C:/Windows/Fonts/simhei.ttf", "SimHei"),
        ("/System/Library/Fonts/PingFang.ttc", "PingFang SC"),
        ("/System/Library/Fonts/STHeiti Light.ttc", "STHeiti"),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "Noto Sans CJK SC"),
        ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "WenQuanYi Zen Hei"),
    ]
    for path, name in candidates:
        if Path(path).exists():
            try:
                font_manager.fontManager.addfont(path)
                matplotlib.rcParams["font.family"] = font_manager.FontProperties(fname=path).get_name()
                matplotlib.rcParams["axes.unicode_minus"] = False
                return True
            except (OSError, RuntimeError):
                pass
        try:
            font_manager.findfont(name, fallback_to_default=False)
            matplotlib.rcParams["font.sans-serif"] = [name]
            matplotlib.rcParams["axes.unicode_minus"] = False
            return True
        except Exception:
            continue
    matplotlib.rcParams["axes.unicode_minus"] = False
    return False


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

    print("\nRequired-field completeness (target >= 90%):")
    present = 0
    for field in REQUIRED:
        count = sum(bool((row.get(field) or "").strip()) for row in rows)
        present += count
        print(f"  {field}: {count}/{len(rows)} ({count/len(rows):.1%})")
    rate = present / (len(rows) * len(REQUIRED))
    print(f"Overall required-field completeness: {rate:.1%} — {'PASS' if rate >= .9 else 'NOT MET'}")
    print("Optional fields are not treated as missing when a source page does not display them:")
    for field in ("publish_date", "employment_type"):
        count = sum(bool((row.get(field) or "").strip()) for row in rows)
        print(f"  {field}: {count}/{len(rows)} ({count/len(rows):.1%})")

    for field in ("region", "education", "employment_type"):
        counts = Counter((row.get(field) or "未填写").strip() or "未填写" for row in rows)
        print(f"\nTop values for {field}:")
        for value, count in counts.most_common(10):
            print(f"  {value}: {count}")

    months = Counter()
    for row in rows:
        match = re.search(r"(20\d{2})[-/.年](\d{1,2})", (row.get("publish_date") or "").strip())
        if match:
            months[f"{match.group(1)}-{int(match.group(2)):02d}"] += 1
    if months:
        print("\nPublication counts by month:")
        for month, count in sorted(months.items()):
            print(f"  {month}: {count}")

    try:
        # Force a non-interactive renderer before importing pyplot. This avoids
        # Tkinter/Tcl initialization on Windows and is sufficient for saving PNGs.
        import matplotlib
        matplotlib.use("Agg", force=True)
        import matplotlib.pyplot as plt

        has_cjk = configure_chinese_font(matplotlib)
        if not has_cjk:
            print("WARNING: no Chinese font found; install Microsoft YaHei/SimHei or Noto Sans CJK to render Chinese chart labels.")
        args.output.mkdir(parents=True, exist_ok=True)
        for field, filename, title in (("region", "region_counts.png", "招聘岗位地区分布"), ("education", "education_counts.png", "岗位学历要求分布")):
            counts = Counter((row.get(field) or "未填写").strip() or "未填写" for row in rows)
            top = counts.most_common(12)
            if top:
                labels, values = zip(*top)
                fig, ax = plt.subplots(figsize=(12, max(5, len(labels) * 0.42)))
                ax.barh(list(labels)[::-1], list(values)[::-1], color="#3977b8")
                ax.set_title(title)
                ax.set_xlabel("岗位数量")
                ax.grid(axis="x", alpha=0.2)
                fig.tight_layout()
                path = args.output / filename
                fig.savefig(path, dpi=160, bbox_inches="tight")
                plt.close(fig)
                print(f"Chart saved: {path}")
    except ImportError:
        print("matplotlib is not installed; skipped chart generation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
