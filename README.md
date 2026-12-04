# 中国公共招聘网招聘信息采集与分析

面向 Python 3.9+、可在 PyCharm 中运行的课程项目。程序从招聘岗位列表页发现详情链接与分页链接，低频抓取公开页面，解析字段并导出 CSV/JSON；配置 MongoDB 后同步入库。`analyze.py` 可对 CSV 做基础统计，并在安装 matplotlib 后生成图表。

> **合规与可复现说明**：首次运行会读取网站当前 `robots.txt`，无法读取时采取失败关闭（不继续抓取）；不绕过登录、验证码、访问控制或限流。请先核对网站 robots 规则及服务条款，仅采集公开且允许访问的信息。设置较低页数并遵守访问间隔。网站 HTML、分页方式可能变化，本项目会从实际列表页链接识别分页，不硬编码未经验证的页码参数；运行前需确认列表页和解析字段适用于当日页面。仅用于课程学习，不收集个人敏感信息，不将结果用于商业用途。

## 项目结构

```text
crawler.py           抓取列表页、详情页，解析并保存数据
analyze.py           CSV 数据统计与可视化
requirements.txt     Python 依赖
.env.example         MongoDB 配置示例
 data/               运行后生成 CSV、JSON 和图表
```

## PyCharm 运行

1. 克隆或下载仓库，在 PyCharm 中打开项目目录。
2. 配置 Python 3.9 或以上解释器。
3. 在 PyCharm Terminal 安装依赖：

   ```bash
   python -m pip install -r requirements.txt
   ```

4. 先小规模验证网站当前页面和 robots 规则：

   ```bash
   python crawler.py --pages 1
   ```

   成功后可增加页数（默认 5）：

   ```bash
   python crawler.py --pages 5
   ```

5. 统计和绘图：

   ```bash
   python analyze.py
   ```

也可在 PyCharm 的 Run/Debug Configurations 中将上述命令参数填入 **Parameters**。

## MongoDB（可选配置）

需要 MongoDB Community Server 在本机运行，默认连接 `mongodb://127.0.0.1:27017/`，写入 `job_project.public_recruitment` 集合，按 `detail_url` 去重更新。未安装/未启动 MongoDB 时程序会明确提示并继续保存 CSV、JSON。可通过环境变量更改连接地址：

- Windows PowerShell：`$env:MONGO_URI="mongodb://127.0.0.1:27017/"`
- macOS/Linux：`export MONGO_URI="mongodb://127.0.0.1:27017/"`

## 输出字段

`job_title`（岗位名称）、`employer`（用人单位）、`region`（工作地点）、`salary`（薪酬）、`publish_date`（发布日期）、`education`（学历要求）、`employment_type`（用工类型）、`description`（岗位正文）、`detail_url`、`crawl_time`。具体字段取决于网站页面实际公开内容；缺失字段留空，程序不会臆造数据。列表页和详情页的 DOM 变更可能需要调整 `crawler.py` 中的解析规则。

默认列表地址：`http://job.mohrss.gov.cn/cjobs/jobinfolist/listJobinfolistIndex`。如网站调整入口，可通过 `--list-url` 指定经人工确认的公开列表页。

## 数据质量与报告

抓取完成后查看终端中的记录数、字段完整率与 CSV。`analyze.py` 输出岗��地区/发布日期统计和字段完整率；如果数据条数不足 100，应在报告中如实说明实际访问页数、站点当前分页情况、失败原因及解析字段适用性，不要伪报采集量。数据为特定日期的公开页面快照，报告中应注明采集日期、运行参数和 robots 检查结果。
