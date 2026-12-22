# 美股期权自动采集 V1.0

独立的 [GitHub Actions 工作流](../.github/workflows/options_pilot.yml) 使用 Python 3.12 标准库和 Alpaca Paper 密钥。每次在 Ubuntu 临时运行环境中读取期权合约、快照和成交量，只将各标的的质量统计写入任务摘要和 JSON 日志。不保存原始行情、导出明细、上传工件、写入仓库或发邮件。没有订单、账户修改、付费订阅或切换至 OPRA 的代码。

首批标的为 SPY、QQQ、NVDA、MU、AVGO、AMD、NBIS、CRWV、IREN、AAOI。使用 [Basic 免费数据](https://docs.alpaca.markets/us/docs/about-market-data-api) 的 [indicative 参考行情](https://docs.alpaca.markets/us/docs/historical-option-data)。报价经处理，成交信息延迟 15 分钟，不保证可按该报价成交。缺少 IV 或 Gamma 有多种原因，见 [Alpaca FAQ](https://docs.alpaca.markets/us/docs/market-data-faq)。

## 配置与运行

在 [Repository Secrets](https://github.com/yu846276291-ux/big-rabbit/settings/secrets/actions) 设置 Paper 专用的 `APCA_API_KEY_ID` 和 `APCA_API_SECRET_KEY`。只向采集步骤传入这两个值。缺少任一项即失败并报告 `missing_paper_keys`。不要将密钥写入代码、变量、PR 或日志。

工作流进入默认分支后，打开 [美股期权采集与质量检查](https://github.com/yu846276291-ux/big-rabbit/actions/workflows/options_pilot.yml) 查看每次运行的 Summary。PR 只执行离线测试和模拟。定时与手动采集仅限 `main`，参见 [GitHub 调度说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)。

| 运行方式 | 操作 | 范围 |
|---|---|---|
| 每日自动 | 不设置 `OPTIONS_PILOT_START` | 每天 22:30 UTC，即北京时间次日 06:30。按美东当日交易日历判断，休市跳过 |
| 连续五日 | 在 [Actions Variables](https://github.com/yu846276291-ux/big-rabbit/settings/variables/actions) 新建 `OPTIONS_PILOT_START`，格式为美东日期 `YYYY-MM-DD` | 从指定日期起第 1–5 个美股交易日各采集一次。第 6 日起停止请求期权数据，移除变量即恢复每日采集 |
| 单次手动 | 在 main 选择 Run workflow，保持 `verify_latest` 关闭 | 检查美东当天。忽略五日起始变量，不改变调度。休市、未收盘或收盘未满 35 分钟时跳过 |
| 最近收盘日核验 | 手动勾选 `verify_latest` | 使用最新快照对照最近已收盘交易日。可在次日开盘前补测，开盘至收盘后 35 分钟内跳过。核验不计入准时试采 |

例如将起始日设为 `2026-12-22`，首次计划触发在北京时间 12 月 23 日 06:30。假日不计入五日窗口。GitHub 调度可能延迟或漏跑。用美东交易日期 `us_date` 去重，漏跑或失败要单独标记，窗口不会自动顺延。起始日超过 30 个自然日后直接跳过。要暂停所有定时运行，在 Actions 中禁用这个工作流。

最新快照无法还原已错过的收盘行情。补测的合约名单是查询时的活跃名单，可能与收盘时不同。报告使用报价时间检查是否属于目标日，单独标出北京时间的采集时间与截止时间结果。补测成功仅表示采集和字段质量通过初检。

## 官方接口与口径

所有请求为 HTTPS GET，拒绝重定向。仅允许以下接口。每次请求至少间隔 0.4 秒，遇到 429、5xx、网络或 JSON 解析失败最多重试两次。429 优先读取秒数形式的 `Retry-After` 或 `X-RateLimit-Reset`。按 `next_page_token` 翻页，拒绝循环令牌。401 停止后续请求，其他接口错误按标的隔离。快照或日线接口失败时保留可用的其他统计，对应不可测项显示为破折号。

| 来源 | 校验与处理 |
|---|---|
| [交易日历](https://docs.alpaca.markets/us/reference/legacycalendar) | 按美东时区校验交易日期和实际收盘时刻，适配夏令时和提前收盘。收盘 35 分钟后才允许采集，留出延迟时间 |
| [合约与 OI](https://docs.alpaca.markets/us/reference/get-options-contracts) | 显式指定美东交易日后第 1–35 个自然日，含两端。请求活跃合约及交割明细。核对 Call / Put、行权价、到期日、代码、乘数、合约大小及单一标的 100 股交割，排除调整合约、异常和重复记录 |
| [期权链](https://docs.alpaca.markets/us/reference/optionchain) | 强制 `feed=indicative`，每页最多 1,000 份快照。检查 Bid、Ask、报价时间、`impliedVolatility` 和 `greeks.gamma` |
| [按合约复查快照](https://docs.alpaca.markets/us/reference/optionsnapshots) | 对期权链中缺快照的合约，每批最多 100 份，仍强制使用 `indicative`。只补缺，不改动已获取的快照或分母 |
| [日线成交量](https://docs.alpaca.markets/us/reference/optionbars) | 每批最多 100 个合约，按 `1Day` 请求美东零点到收盘后 15 分钟的日线。用返回时间戳的美东日期核对成交量，不向该接口传快照的 feed 参数 |

每个标的的百分比分母均为符合条件的去重标准合约数，含缺少快照的合约。完整统计位于 JSON 的 `results`。以下字段用于阅读任务摘要。

| 指标 | 含义 |
|---|---|
| `contracts`、`by_type`、`excluded_rows` | 选中合约总数、看涨与看跌数量、筛除的记录数 |
| `coverage_pct.snapshot`、`same_day_quote` | 有非空快照、报价时间属于目标日的比例 |
| `snapshot_recheck` | 首次缺失数 `requested`、复查补回数 `recovered`。仍缺快照时，另统计其中也没有当日日线和有效 OI 的数量 `also_missing_bar_and_oi`，不据此推断未交易或上市时间 |
| `two_sided`、`near_close`、`spread_le_20pct` | 当日正数且未倒挂的双边报价、其中在收盘前后各 15 分钟内的报价、进一步满足价差不超过中间价 20% 的报价 |
| `missing_pct.iv`、`missing_pct.gamma` | 全部标准合约中没有有效 IV、Gamma 的比例。IV 要求正数，Gamma 允许零。缺失率独立于报价新鲜度，未验证模型计算时刻 |
| `coverage_pct.iv`、`coverage_pct.gamma` | 兼具收盘附近有效双边报价和相应字段的合约比例 |
| `dated_oi`、`oi_asof_counts` | 存在非负整数 OI 和有效日期的比例、各 `open_interest_date` 的合约数量。保留前日日期，拒绝晚于目标日的日期 |
| `daily_volume_bar`、`volume_asof_counts` | 具有目标日有效成交量日线的比例和日期分布。零成交量按有效值统计，缺失日线不补零 |
| `limited`、`retries`、`calls`、`seconds` | 每个标的的 HTTP 429 次数、重试次数、实际请求总数和耗时。全局请求统计还包括日历，整体耗时为 `elapsed_s` |

初检要求每个标的快照覆盖率至少 90%，收盘附近报价、合格 IV、合格 Gamma、有日期的 OI 和目标日成交量各至少一份。常规采集还要求在交易日对应的北京时间次日 07:30 前完成。仅 `ok` 和主动跳过的 `skipped` 返回零退出码。五天复核时逐日检查是否准时、覆盖率与缺失率的中位数和最差值、OI 日期及异常次数。参考行情精度仍需独立数据源对照。

## 离线验收

在 Python 3.12 且具备 IANA 时区库的环境中运行以下命令。模拟使用合成的五个交易日，含半日市、周末和假日，并注入一次限流。模拟耗时不包含网络或退避，不代表真实行情质量。

```sh
python -m unittest discover -s tests_us_options -v
python -m tests_us_options.simulate
```
