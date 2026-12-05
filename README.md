# 中国公共招聘网招聘信息采集与分析

Python 3.9+ 项目，可在 PyCharm 中运行。抓取公开列表页和详情页，检查 robots.txt、设置请求间隔与重试，输出 CSV/JSON 并可选存入本机 MongoDB；`analyze.py` 输出字段质量统计和中文图表。

## 运行

```powershell
python -m pip install -r requirements.txt
python crawler.py --list-url "http://job.mohrss.gov.cn/cjobs/lkysudiZ?pageNO=1&GJ=&job=" --pages 5
python analyze.py
```

每页抓取之间至少等待 2 秒。`--pages` 是最多检查的页数（1–100）。脚本逐页递增已观察到的 `pageNO`，打印每页候选详情链接数、新增详情链接数，并检测连续页是否返回完全相同的岗位链接集合。只对唯一详情 URL 请求详情页，避免重复请求。**访问了五个页码不代表五页内容不同**；以输出的 unique detail 数及 distinct page link sets 为准。如网站忽略 `pageNO` 或不同页重复，程序会明确提示，不会虚报记录数。若页面没有更多公开岗位，可在报告中如实说明站点当次数据和限制，不应编造记录或绕过访问限制。

输出位于 `data/job_records.csv`、`data/job_records.json`，图表位于 `data/region_counts.png`、`data/education_counts.png`。如 CSV 被 Excel 打开导致 Permission denied，请关闭 Excel 后重跑，或使用 `--output data_run2`。

## 字段与完整率

字段：岗位名称、用人单位、地点、薪酬、发布日期、学历、工作性质、岗位描述、详情链接、采集时间。根据当前详情页模板，将岗位名称、用人单位、地点、薪酬、学历、岗位描述、详情链接设为必填统计字段；发布日期及工作性质可能未在每条公开页展示，作为可选字段单独统计。缺失信息保留为空，不编造。程序逐字段输出必填字段完整率并标记是否达到 90%；如果未达标，请如实报告并检查源页面，不要声称满足要求。

字段值通过字段标签和下一字段/章节边界解析；岗位描述截止于“单位简介”或“联系方式”，避免把联系信息混入描述。网站 DOM 变化时应抽查 CSV 与详情页并调整标签边界。

## MongoDB

需运行 MongoDB Community Server。本机默认连接 `mongodb://127.0.0.1:27017/`，写入 `job_project.public_recruitment`，以 `detail_url` upsert。未连接时 CSV/JSON 仍可保存。可设置 `MONGO_URI` 环境变量。

## 合规

每次抓取先检查目标站点 robots.txt；不能读取规则时程序停止。仅采集允许访问的公开页面，低频访问，不绕过验证码、登录、限流或其他访问控制。数据仅用于课程学习；注意保护详情页中的联系人和联系方式，报告/截图避免公开个人信息。抓取时间、页数和真实唯一记录数应在报告中记录。
