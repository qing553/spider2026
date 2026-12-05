# 中国公共招聘网招聘信息采集与分析

Python 3.9+ 项目，可在 PyCharm 中运行。遵守 robots.txt，使用 requests（GET）、低频访问、超时和重试，从公开列表页进入招聘详情页，解析后保存 CSV/JSON 与本地 MongoDB。

## 运行

```powershell
python -m pip install -r requirements.txt
python crawler.py --list-url "http://job.mohrss.gov.cn/cjobs/lkysudiZ?pageNO=1&GJ=&job=" --pages 5 --target 100
python analyze.py
```

脚本只从起始列表页实际公开的 GET 表单控件中发现 `GJ`、`job` 的选项值，不猜测编码，不自动提交 POST 表单；最多尝试 20 个过滤组合，每个组合最多检查 5 页，每次请求至少间隔 2 秒。通过详情 URL 去重；发现相同页链接集合会停止该过滤条件的分页。请检查 `data/crawl_summary.json`：其中记录了实际请求页、筛选组合、不同页面链接集合数、唯一详情链接数和目标是否达到。站点可能没有足够公开岗位，脚本不会生成或重复填充数据；如果实际唯一记录不足 100，报告中须如实说明。

## 字段

岗位名称、用人单位、地点、薪酬、发布日期、学历、工作性质、岗位描述、详情链接、采集时间。必填完整率按岗位名称、用人单位、地点、薪酬、学历、岗位描述、详情链接计算，逐字段报告；发布日期和工作性质单独报告，因为详情页面可能没有提供。空值保留为空，不编造。需人工抽查 CSV 与原详情页，确认字段语义与边界。

## 存储与统计

CSV/JSON 保存于 `data/`；MongoDB 默认写入 `job_project.public_recruitment`，可用 MongoDB Compass 查看。运行 `python analyze.py` 查看字段完整率、地区/学历统计和中文图表（PNG）。

## 合规与网页分析

本项目针对公开招聘岗位信息。列表及详情请求采用 HTTP GET；列表 URL 的 `pageNO` 作为已观察分页参数。运行时读取并遵守目标站 robots.txt，无法核验或 robots 禁止时停止/跳过；设置明确 User-Agent、至少 2 秒间隔、连接超时、状态异常重试。仅处理页面公开的 GET 筛选选项，不绕过验证码、登录、限流或访问控制。采集数据仅用于课程学习，避免在报告或截图中暴露联系人电话/邮箱。页面 HTML 若显示静态服务端内容，可用 requests 解析；如页面实际由 XHR 动态装载，应以浏览器 Network 面板核验并在报告中说明，当前脚本不声称分析了未观察到的接口。
