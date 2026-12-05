# 中国公共招聘网名企招聘公告采集与分析

## 采集范围与数据口径

本项目采集中国公共招聘网“名企招聘信息”公开列表中的招聘公告链接。页面列表位于 `.zp-newsmain`，分页 URL 为 `index_1.jhtml`、`index_2.jhtml` 等；列表中的公告链接主要指向微信公众号文章。每一条记录代表一则招聘公告，不等同于单个职位。

必填字段按可从公告列表稳定取得的公告标题、发布日期、详情链接、列表来源页、采集时间计算完整率。用人单位、地点、薪酬、学历、工作性质和正文为可选信息：详情文章可能没有标准化字段，未取到时留空，不推测、不伪造。运行后需人工抽查数据与原页面。

## 运行

```powershell
python -m pip install -r requirements.txt
python crawler.py --list-url "http://www.job.mohrss.gov.cn/zdqyzpxx/index.jhtml" --pages 5 --target 100
python analyze.py
```

脚本只从 `.zp-newsmain li` 解析公告，不扫描导航或侧栏；按 URL 去重；首页到第 5 页使用静态 `index_N.jhtml` 规则。默认尝试读取 robots.txt 后再请求链接详情；若外部站点 robots.txt 不可核验或禁止访问，记录状态并跳过正文抓取，不绕过限制。最低请求间隔 2 秒，包含超时和 429/5xx 重试。空采集时不会覆盖先前的 CSV/JSON。

核对 `data/crawl_summary.json`：`distinct_nonempty_page_link_sets` 至少为 5，或唯一公告记录达到 100；老师的数量要求是“100 条或 5 页”。只能按实际成功解析的不同页面和唯一链接报告。字段完整率另需达到 90%。CSV、JSON、汇总文件和图表位于 `data/`；MongoDB 默认写入 `job_project.public_recruitment`。

## 合规

仅采集公开列表和公开链接，不提交登录凭据，不绕过验证码、访问控制、限流或 robots 限制。若文章平台拒绝自动访问，则保留列表页已有的标题、发布日期、URL，并如实注明详情正文未能自动获取。课程报告需说明数据粒度是招聘公告、请求方式为 GET、分页规律、真实采集量和数据使用限制。避免公开个人联系方式。
