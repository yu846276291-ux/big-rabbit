# A股每日收盘资金与板块趋势

每个交易日保存一份精简 JSON，并在仓库根目录发布 [最新收盘复盘](latest_report.md)。报告包含市场温度计、行业和概念涨跌榜、核心涨停梯队、放量大跌股，以及最近 5 / 10 个已归档交易日的板块上榜记录。

## 本地运行

使用 64 位 Python 3.11.5 或更高版本。GitHub Actions 使用 Ubuntu 和 Python 3.12。首次安装与试跑可用以下命令。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python src/main.py --dry-run --date 20261126
```

Windows PowerShell 可直接用 `.\.venv\Scripts\python.exe` 代替激活后的 `python`。日常运行用 `python src/main.py`。省略日期时取北京时间当天。休市或当天未收盘时正常退出，保留全部已有文件。

| 文件 | 用途 |
| --- | --- |
| `data/daily/YYYY-MM-DD.json` | 对应交易日的市场指标、四份板块榜、两份个股榜、数据来源及概念覆盖数 |
| `latest_report.md` | 截至最新已归档交易日的完整 Markdown 报告，适合固定地址抓取 |
| `output/preview.html` | dry-run 对应日期的邮件预览，手机窄屏下多列表格会转为逐条展示 |

## GitHub Actions 与邮件

1. 将项目放到 GitHub 仓库的默认分支，启用 Actions，并允许此工作流写入报告所在分支。工作流已声明 `contents: write`。
2. 打开 **Actions → A股收盘复盘 → Run workflow**。可填 `YYYYMMDD` 补跑，也可留空。定时表达式为 `5 9 * * 1-5`，即北京时间周一至周五 17:05。实际启动时间取决于 runner 排队。[GitHub 定时触发说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
3. 如需邮件，在仓库 **Settings → Secrets and variables → Actions** 中添加下表五个 Secrets。本地执行时将同名变量导出到进程环境即可。

| 变量 | 内容 |
| --- | --- |
| `SMTP_HOST` | SMTP 服务器主机名 |
| `SMTP_PORT` | 隐式 TLS 端口，常用 465 |
| `SMTP_USER` | 登录账户及发件人邮箱 |
| `SMTP_PASS` | SMTP 密码或授权码 |
| `MAIL_TO` | 收件人邮箱，多个地址用英文逗号分隔 |

任一变量为空时日志会显示「未配置 SMTP 环境变量，跳过邮件发送」。dry-run 始终跳过发送。配置完整时，同一封邮件包含纯文本与 HTML 两个版本。SMTP 报错会体现在任务状态中，工作流仍会提交已完整生成的报告。

只有每日 JSON 或根目录报告有实际改动时，工作流才会提交和推送。同日重跑如果数据和报告正文完全相同，会沿用已有报告的生成时间。补跑旧日期会更新该日 JSON，并重算最新一期的趋势。补跑产生的预览和邮件以所选日期为截止日。

给 ChatGPT 定时任务使用时，可从默认分支打开 `latest_report.md` 并复制 **Raw** 地址。公开仓库的地址形如 `https://raw.githubusercontent.com/OWNER/REPO/main/latest_report.md`。私有仓库需要抓取方具有读取权限。

## 数据来源与口径

| 项目 | 采集与计算 |
| --- | --- |
| 交易日历 | AKShare 的新浪交易日历。旧名为 `tool_trade_date_hist_sina`，实测版本已更名为 `calendar_trade_date_hist_sina`。日期、收盘判断与报告时间统一采用 `ZoneInfo("Asia/Shanghai")`。 |
| 两市行情 | 当天收盘用 AKShare 腾讯全市场行情，并用沪深各一只股票的时间戳、价格、涨幅和成交额核对。历史补跑及当天快照失败时读取通达信目标日期的盘后包，校验沪深两组文件后提取 A 股。按证券代码去重。 |
| 市场温度 | 总成交额及涨跌家数覆盖有成交的沪深 A 股，含风险警示股。平盘单列在总样本中。涨跌停家数以过滤后的股票为范围，核对收盘价是否等于该证券当日的涨跌停价。当日限价按每批 80 个代码从腾讯报价读取，补跑从目标日通达信行情记录读取。最高连板和昨日涨停股今日平均涨幅来自对应东财股池，最高连板在流动性筛选前计算。 |
| 行业 | 排名按申万一级行业指数日涨跌幅。当日日报尚未发布时，核对上一交易日收盘点位后可用当日指数快照。汇总成交额使用分类变动表中目标日生效的行业归属和沪深个股成交额。行业领涨、领跌从过滤后的成分中按当日涨跌幅选取。 |
| 概念 | 使用同花顺可查询概念目录。子串过滤先于排序，统一大小写、空白及全半角。当天优先使用经收盘个股涨幅核对的概念快照。历史日用当日和上一交易日指数收盘点位计算涨跌幅。部分概念缺报价时，报告标注覆盖数并将该日概念榜排除出持续性统计。历史补跑的目录覆盖范围受供应方当前可查板块限制。 |
| 两份个股榜 | 剔除北交所、ST、退市整理及名称以 N/C 开头的标的。连板数至少 2 且成交额至少 3 亿元，或首板且成交额至少 10 亿元，按高度、金额降序取 10 只。放量大跌股按涨跌幅 ≤ −7%、成交额 ≥ 5 亿元筛选，再按金额降序取 10 只。 |
| 所属行业 | 涨停梯队保留东财股池的原始行业简称。大跌榜仅对入选股票关联已批量取得的申万行业归属，全流程无需逐股轮询全市场。 |
| 跨日统计 | 按文件日期从早到晚取最近 5 / 10 个已归档交易日。同日同类同名板块只计一次，至少上榜两日才列出。持续吸金和退潮是涨跌榜频次指标。报告列出窗口起止、实际样本数和可用榜单天数。 |

当天快照不可核实时，通达信盘后包可能仍待发布，可在发布后按日期补跑。东财涨跌停池仅提供近期历史。上游无法区分缺失与零值的无列空表会显示为「今日接口暂缺」。独立模块失败后保留其他已取得的数据，同日已有的完整结果优先于重跑时缺失的结果。交易日历或整个沪深行情无法取得时，命令返回非零并保留已有报告。

## 字段与单位核验

2026-11-27 在 Python 3.12 环境中实测 AKShare 1.20.70。以下为正式映射所用的返回字段。

| 接口 | 现场核对 |
| --- | --- |
| `stock_zt_pool_em` | `代码、名称、涨跌幅、成交额、封板资金、连板数、所属行业`。2026-11-26 东易日盛成交额 282,541,072 元，封板资金 16,337,552 元，同日通达信成交额 282,541,074.79 元。按亿元展示均除以 100,000,000。 |
| `stock_zt_pool_previous_em` / `stock_zt_pool_dtgc_em` | 前者传入报告日期，`涨跌幅` 已为百分数。后者返回 `代码、名称`，当日样例中含 `920593`，需过滤。 |
| 涨跌停价 | 2026-11-27 青岛食品的收盘价和跌停价均为 17.39 元。腾讯行情和通达信盘后包独立核对得到 426 家涨停、1 家跌停。东财跌停专题池该日返回空表。 |
| `stock_zh_a_spot_tx` | `code、name、zdf、turnover、zxj`。腾讯排行的 turnover 为万元，用于核对快照。实际筛选和汇总使用同批限价报价中的元级成交额，避免取整影响门槛。实测青岛食品 880,409,653 元对应排行 88,041 万元。 |
| `index_analysis_daily_sw` / `stock_industry_clf_hist_sw` | 前者返回 `发布日期、指数名称、收盘指数、涨跌幅`。后者返回 `symbol、start_date、industry_code、update_time`。成交额使用个股元值汇总。 |
| `stock_board_concept_index_ths` / `stock_fund_flow_concept_ths` | 历史日线用 `日期、收盘价`，当日榜用 `行业、行业-涨跌幅、领涨股、领涨股-涨跌幅`。接口将概念名称列标为「行业」。 |

单个上游调用失败时最多重试 3 次，重试前随机等候 3～5 秒。JSON 使用 `null` 表示缺失，`amount_yi`、`sealed_yi` 为亿元，`turnover_trillion` 为万亿元，`pct` 和 `previous_limit_avg_pct` 为百分数。数据源可参考 [AKShare 股票数据目录](https://akshare.akfamily.xyz/data/stock/stock.html)、[通达信盘后数据](https://www.tdx.com.cn/article/vipdata.html)及[申万行业代码对照](https://tushare.pro/document/2?doc_id=181)。

## 验证

```bash
python -m unittest discover -s tests -v
```

离线用例覆盖阈值等号、黑名单、补跑日期、缺失接口、滚动计数、休市跳过，以及 SMTP 多收件人和 HTML 转义。用真实交易日期执行 dry-run 可再次核验上游服务和三份产物。

## big-rabbit

very big
