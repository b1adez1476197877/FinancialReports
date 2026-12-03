# 国际支付报告监测 V1

系统定时监测国际支付报告。报告库支持按机构筛选，展示中文摘要、官方原文、附件及关联版本。通知采用本地预览。 [V1 详细设计](./international_payments_monitor_v1_design.md)

## 使用 Docker Compose 启动

从项目根目录复制 `.env.example` 为 `.env`。采集和网页可直接启动。配置 `LLM_API_KEY` 后启用中文标题、摘要和通知预览。需要其他兼容服务时，设置 `LLM_BASE_URL` 和 `LLM_MODEL`。

```sh
docker compose up -d --build
```

打开 [报告库](http://127.0.0.1:8080)。服务启动后会进行首次采集，默认轮询间隔为 60 分钟。通过下列命令查看运行状态和日志。

```sh
docker compose ps
docker compose logs -f backend
```

手动采集可在定时任务空闲时运行。后台和手动命令共用采集锁。一次任务默认最多处理四份待生成的摘要。

```sh
docker compose exec backend python -m payments_monitor collect
docker compose exec backend python -m payments_monitor summarize
docker compose exec backend python -m payments_monitor previews
```

可以单独采集一个机构。IMF 的定向采集接收该报告的 DOI 链接。

```sh
docker compose exec backend python -m payments_monitor collect --source fsb
docker compose exec backend python -m payments_monitor collect --source imf
docker compose exec backend python -m payments_monitor summarize --source fsb
```

需要验证历史版本时，可以定向采集两个官方发布页。重复运行使用已有版本记录。

```sh
docker compose exec backend python -m payments_monitor collect --url "https://www.bis.org/publications/harmonised-iso-20022-data-requirements-enhancing-cross-border-payments-original-report" --url "https://www.bis.org/publications/harmonised-iso-20022-data-requirements-enhancing-cross-border-payments-updated-report"
```

## 报告来源

| 机构 | 发现入口 | 来源处理 |
| --- | --- | --- |
| BIS CPMI | [官方出版物目录](https://www.bis.org/committees/cpmi/publications) | 采集报告、附件及显式版本关系。 |
| FSB | [跨境支付专题](https://www.fsb.org/work-of-the-fsb/financial-innovation-and-structural-change/cross-border-payments/) | 按出版物类别和支付主题筛选。根据官方发布页关联咨询稿与正式版，年度进展报告按各期登记。 |
| IMF | [IMF 在 Crossref 登记的出版物](https://api.crossref.org/prefixes/10.5089/works) | 筛选与国际支付相关的研究、政策文件及技术简报，以 DOI 去重。尝试从 IMF 发布页提取官方 PDF。正文不可访问时使用 IMF 登记的摘要，引用指向摘要出处。 |
| 欧洲央行 | [支付与市场基础设施出版物](https://www.ecb.europa.eu/press/intro/publications/html/index.en.html)、[工作论文](https://www.ecb.europa.eu/press/research-publications/working-papers/html/index.en.html) | 提取支付专题报告和工作论文 PDF，使用稳定的 PDF 地址去除链接上的缓存参数。 |
| 美联储 | [FEDS Notes 年度研究档案](https://www.federalreserve.gov/econres/notes/feds-notes/default.htm) | 筛选跨境支付研究，使用官方文章正文引用。 |
| 日本银行 | [支付与结算系统报告](https://www.boj.or.jp/en/research/brp/psr/index.htm) | 优先提取报告的跨境支付章节，页码引用指向该章节 PDF。 |
| 英国支付系统监管局 | [跨境银行卡交换费专题](https://www.psr.org.uk/our-work/market-reviews/market-review-into-cross-border-interchange-fees/) | 收录市场审查、研究与咨询文件，使用发布页的正式地址去重，关联同一审查的阶段报告。 |
| 美国快速支付委员会 | [跨境支付研究资料](https://fasterpaymentscouncil.org/Guides-Research?category=652) | 收录报告与白皮书，提取官方 PDF，以报告页面的出版编号去重。 |
| 大西洋理事会 | [研究报告和简报](https://www.atlanticcouncil.org/in-depth-research-reports/) | 按机构公开接口的正式出版类别查找相关研究报告，优先引用发布时提供的正文。 |
| The Paypers | [公开站点地图](https://thepaypers.com/sitemap_index.xml) | 从报告栏目筛选跨境支付资料，引用公开发布页的报告简介。 |
| PYMNTS Intelligence | [Global Money Movement 研究系列](https://www.pymnts.com/report/study/global-money-movement-cross-border-payments/) | 收录跨境数字钱包研究及地区版，引用发布页公开的摘要和主要发现。 |

有正文 PDF 的报告使用该文件页码。只取得机构摘要的报告标注「基于官方摘要」。只知道出版月份或年份的 IMF 报告按原有日期精度展示。默认首次回溯 FSB 900 天、IMF 550 天，各机构分别记录最近一次成功采集。IMF 的正文重新可访问后，可按 DOI 定向重采，补齐页码引用。

## 单台云服务器部署

服务器安装 Docker Engine 和 Compose 后，在项目根目录使用相同命令启动。默认监听服务器的 `127.0.0.1:8080`。个人访问可以通过 SSH 转发。已有 HTTPS 反向代理时，可以将其指向该本地端口。

```sh
ssh -N -L 8080:127.0.0.1:8080 user@your-server
```

前端负责同域 `/api/` 转发，后端运行一个实例。Compose 的 `monitor-data` 卷保存 SQLite，以及来源配置允许留存的 PDF。重建容器时继续挂载同一卷。迁移服务器前备份该卷。目录、定时、主题规则及 PDF 处理上限见 [后端配置](./backend/config.yaml)。

## 本地调试和测试

以下为 Windows PowerShell 命令，从项目根目录开始。调试入口将同一套静态前端挂在本地 FastAPI 进程上。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\backend\requirements.txt
Set-Location .\backend
$env:PAYMENTS_DEV_FRONTEND = '1'
..\.venv\Scripts\python.exe -m uvicorn payments_monitor.api:app --host 127.0.0.1 --port 8000
```

在 `backend/` 目录运行测试，使用临时数据库及模拟模型和通知结果。

```powershell
..\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

验证单个来源的目录、正文提取和入库流程时，可以用 `collect --source ecb --dry-run`。命令使用临时数据库并跳过模型调用。

## 处理边界

- 报告页可从数据库即时读取。中文摘要由后台生成，缺少模型配置时显示原题及处理状态。
- 长 PDF 按页提取，再挑选重点段落供模型生成可追溯摘要。扫描件或不可提取的正文会使用官方摘要，页面标注摘要依据。
- 达到摘要重试上限后保留待核对状态。修正模型配置或核对来源后，可用 `summarize --retry-reviewed` 重新处理。
- 本地预览保存在数据库中。外部渠道确定后，再配置和验收真实投递。
