# Chinese font support

Run `python analyze.py` on Windows. The chart renderer now looks for Microsoft YaHei, Microsoft YaHei Bold, SimHei, or SimSun before falling back to DejaVu Sans. No need to replace Chinese chart labels with English.

For a portable assignment environment, install a CJK font and keep the existing font fallback in `analyze.py`; for clean English-only screenshots, the chart labels can also be changed to English.
