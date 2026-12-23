# 美股期权自动采集 V1.1

独立的 [GitHub Actions 工作流](../.github/workflows/options_pilot.yml) 使用 Python 3.12 标准库和 Alpaca Paper 密钥。在 Ubuntu 临时环境中读取正股日线、期权合约、快照和成交量。只公开质量统计，原始行情和计算出的 ATM IV、跨式成本只在内存中使用。工作流不提交仓库、不发邮件，不下单、不购买订阅、不切换至 OPRA。

**先读运行摘要中的全量和 ±5% 两行。** 全量用于沿用 V1.0 验收，±5% 用于判断靠近平值的合约质量。展开各标的可看每个到期日的可计算性，在运行页下载 `options-quality.json` 可查所有分层、方向、权重分母与价差分布。

首批标的为 SPY、QQQ、NVDA、MU、AVGO、AMD、NBIS、CRWV、IREN、AAOI。使用 [Basic 免费数据](https://docs.alpaca.markets/us/docs/about-market-data-api) 的 [indicative 参考行情](https://docs.alpaca.markets/us/docs/historical-option-data)。报价经处理，成交信息延迟 15 分钟，不保证可按该报价成交。缺少 IV 或 Gamma 有多种原因，见 [Alpaca FAQ](https://docs.alpaca.markets/us/docs/market-data-faq)。

## 配置与运行

在 [Repository Secrets](https://github.com/yu846276291-ux/big-rabbit/settings/secrets/actions) 设置 Paper 专用的 `APCA_API_KEY_ID` 和 `APCA_API_SECRET_KEY`。只向采集步骤传入这两个值。缺少任一项即失败并报告 `missing_paper_keys`。不要将密钥写入代码、变量、PR 或日志。

在 [美股期权采集与质量检查](https://github.com/yu846276291-ux/big-rabbit/actions/workflows/options_pilot.yml) 查看每次运行的 Summary。PR 只执行离线测试和模拟。定时与手动采集仅限 `main`，参见 [GitHub 调度说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)。

外部触发器继续向 `POST /repos/yu846276291-ux/big-rabbit/actions/workflows/options_pilot.yml/dispatches` 发送原请求。保留 `{"ref":"main"}`、空 `inputs` 和可选布尔输入 `verify_latest`。无需新增参数、密钥或修改外部频率。

| 运行方式 | 操作 | 范围 |
|---|---|---|
| 每日自动 | 不设置 `OPTIONS_PILOT_START` | 每天 22:30 UTC，即北京时间次日 06:30。按美东当日交易日历判断，休市跳过 |
| 连续五日 | 在 [Actions Variables](https://github.com/yu846276291-ux/big-rabbit/settings/variables/actions) 新建 `OPTIONS_PILOT_START`，格式为美东日期 `YYYY-MM-DD` | 从指定日期起第 1–5 个美股交易日各采集一次。第 6 日起停止请求期权数据，移除变量即恢复每日采集 |
| 单次手动 | 在 main 选择 Run workflow，保持 `verify_latest` 关闭 | 检查美东当天。忽略五日起始变量，不改变调度。休市、未收盘或收盘未满 35 分钟时跳过 |
| 最近收盘日核验 | 手动勾选 `verify_latest` | 使用最新快照对照最近已收盘交易日。可在次日开盘前补测，开盘至收盘后 35 分钟内跳过。核验不计入准时试采 |

例如将起始日设为 `2026-12-22`，首次计划触发在北京时间 12 月 23 日 06:30。假日不计入五日窗口。GitHub 调度可能延迟或漏跑。用美东交易日期 `us_date` 去重，漏跑或失败要单独标记，窗口不会自动顺延。起始日超过 30 个自然日后直接跳过。要暂停所有定时运行，在 Actions 中禁用这个工作流。

最新快照无法还原已错过的收盘行情。补测的合约名单是查询时的活跃名单，可能与收盘时不同。报告使用报价时间检查是否属于目标日，单独标出北京时间的采集时间与截止时间结果。补测成功仅表示采集和字段质量通过初检。

### 同日去重与状态

内置定时和外部触发在同一分支串行执行。解析交易日历后，先通过只读 [GitHub Actions 工件接口](https://docs.github.com/en/rest/actions/artifacts) 查询本仓库本分支的 `options-v11-ok-YYYY-MM-DD`。命中后标记 `skipped / already_collected`，只查询日历，不再请求行情。所有模式使用实际美东目标日，跨午夜核验也不能绕过。查询失败时停止并报错，避免盲目重采。

质量汇总保留 14 天。成功上传的合格报告同时充当去重标记，迟到但质量合格的报告也会阻止重复采集。质量未通过的报告名含 `partial`，允许后续重试。过期、删除、上传失败或早期版本未生成标记时，重跑可能重新请求行情。

| 字段 | 判定 |
|---|---|
| `quality_status` | 所有标的通过 V1.0 初检且正股均严格同日才为 `ok`，否则为 `partial` 并以非零退出码报错 |
| `timing_status` | 在目标交易日对应的北京时间次日 07:30 前完成为 `on_time`，否则为 `late`。仅迟到时常规任务发警告，质量结果保持独立 |
| `accepted` | 仅常规采集同时通过质量和时效检查时为真。补测、迟到和数据不合格均不计为通过。跳过的任务不参与验收 |

## 官方接口与口径

Alpaca 请求仅用 HTTPS GET，拒绝重定向。每次请求至少间隔 0.4 秒，遇到 429、5xx、网络或 JSON 解析失败最多重试两次。429 优先读取秒数形式的 `Retry-After` 或 `X-RateLimit-Reset`。按 `next_page_token` 翻页，拒绝循环令牌。401 停止后续请求，其他接口错误按标的隔离。快照或日线接口失败时保留可用的其他统计，对应不可测项显示为破折号。

| 来源 | 校验与处理 |
|---|---|
| [交易日历](https://docs.alpaca.markets/us/reference/legacycalendar) | 按美东时区校验交易日期和实际收盘时刻，适配夏令时和提前收盘。收盘 35 分钟后才允许采集，留出延迟时间 |
| [正股历史日线](https://docs.alpaca.markets/us/reference/stockbars) | 用 `feed=sip`、`adjustment=raw` 和 `1Day` 批量读取，结束时间限定到已过去至少 35 分钟的收盘时刻，满足[免费历史查询规则](https://docs.alpaca.markets/us/docs/market-data-faq)。只接受一条时间戳为目标日美东午夜、收盘价为有限正数的日线。拒绝错日、重复、缺失、无时区或价格无效的日线，不借用前收盘或实时价 |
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
| `limited`、`retries`、`calls`、`seconds` | 每个标的的 HTTP 429 次数、重试次数、实际请求总数和耗时。全局请求统计还包括日历和批量正股日线，整体耗时为 `elapsed_s` |

V1.0 全量初检仍要求每个标的快照覆盖率至少 90%，收盘附近报价、合格 IV、合格 Gamma、有日期的 OI 和目标日成交量各至少一份。五天复核时逐日检查是否准时、覆盖率与缺失率的中位数和最差值、OI 日期及异常次数。参考行情精度仍需独立数据源对照。

## 分层质量

单标的见 `results.<标的>.layers.bands`，合并结果见 `pooled.bands`。按合约合并，合约多的标的占比更大。每层包含 `both`、`call` 和 `put` 三组。合并范围以 `pooled_symbols` 为准。接口出错时该标的不进入合并层，缺正股时仍保留全量和 DTE 层，缺少同日价格的合约数记入 `without_aligned_spot_n`。

| 分层 | 范围 |
|---|---|
| `all` | 全部合格标准合约，含缺快照合约 |
| `within_5`、`within_10`、`within_20` | 行权价与正股收盘价之差的绝对值除以正股收盘价，分别不超过 5%、10%、20%。包含边界，三组重叠，不可相加 |
| `dte_1_7` 到 `dte_22_35` | 到期日减美东交易日的自然日数，依次为 1–7、8–14、15–21、22–35，互不重叠 |
| `core_1_7` 到 `core_22_35` | 各 DTE 组与 ±5% 组的交集 |

分层的 `n` 为该层合约数。覆盖率均以 `n` 为分母，空组返回 `null`。分层的 `iv` 和 `gamma` 衡量字段存在且有效，`near_iv` 和 `near_gamma` 另要求存在收盘附近有效双边报价。外层 V1.0 的同名字段仍沿用原收盘附近口径。有效双边需美东同日、买价和卖价为正且卖价不低于买价。价差按买卖价差除以中间价计算，在有效双边中统计样本数、中位数、最近秩 P90 及 ≤5%、(5%,10%]、(10%,20%]、>20% 四档计数。

### 权重

- `volume_weighted_iv` 以当日成交量为权重，`oi_weighted_gamma` 以有实际日期且日期不晚于目标日的 OI 为权重。OI 可以滞后，需一起查看 `oi_asof_counts`。这里衡量有多少已知权重对应有效字段，不估计未知部分的规模。
- `denominator` 是本组全部已知正权重之和，缺少 IV、Gamma 或快照也保留权重。`pct` 的分子仅累加对应字段有效的权重。`near_close_pct` 进一步要求有效双边报价在收盘前后 15 分钟内。分母为零时两项均为 `null`。
- `positive_n`、`zero_n`、`missing_n` 分别报告正权重、已知零权重、未知权重的合约数，三项相加等于 `n`。只有一份正权重时隐藏权重金额，避免暴露一份合约的量或 OI。

## 平值合约的可行性检查

各标的 `atm.by_expiry` 按自然日 DTE 标识到期日，可由 `us_date` 加 DTE 还原。每个到期日同时报告 ±5% 合约总数、收盘附近可用 IV 和 Gamma 的数量、完整合约数。完整合约要求收盘附近有效双边报价、IV、Gamma、同日成交量及带日期 OI 齐全。

1. 从当日全部标准合约选最早到期日及最接近 30 天的到期日。后者限 25–35 天，等距取较早日期，缺档记缺失，不插值。不会因为缺数据而换到另一到期日。
2. 在每个到期日按行权价与正股收盘价的绝对差选最近档，等距取较低行权价。要求在 ±5% 内、同到期同档 Call 与 Put 成对且都有收盘附近有效双边报价。缺腿时不跨档配对。
3. 跨式成本比例为两腿中间价之和除以同日正股收盘价再乘 100。两腿 IV 均为有效正数时才计算两者的算术平均作为 ATM IV。两项数值仅用于内存验证，对外只报告能否计算、检查结果和原因。
4. 另用试采规则筛查可靠性。最近档距离超过 2%、单腿相对价差超过 20% 或报价相差超过 60 秒，均不通过。IV 还要求两腿 IV 相差不超过 5 个波动率百分点。这些规则只用于筛选，未验证可成交性、模型时刻、历史预测能力或报价准确度。

## 一次真实核验的结果和局限

[2026-12-22 美东交易日核验](https://github.com/yu846276291-ux/big-rabbit/actions/runs/51250318833) 于北京时间次日 12:49 启动，10 个标的的正股日期均对齐，质量初检通过，时效为迟到。本次为开发分支验证，不计入按时试采。[同日第二次运行](https://github.com/yu846276291-ux/big-rabbit/actions/runs/51250886707) 仅请求一次交易日历，随后识别已完成的交易日。

| 样本 | 合约数 | 有效双边 | IV 覆盖 | Gamma 覆盖 | 成交量加权 IV | OI 加权 Gamma |
|---|---:|---:|---:|---:|---:|---:|
| 全量 | 20,784 | 83.11% | 51.36% | 51.36% | 91.49% | 68.30% |
| ±20% | 11,506 | 95.05% | 78.08% | 78.08% | 94.98% | 92.53% |
| ±10% | 7,682 | 98.18% | 85.55% | 85.55% | 96.54% | 95.83% |
| ±5% | 4,148 | 99.45% | 88.93% | 88.93% | 97.70% | 97.13% |

±5% 中有 403 份缺成交量，1,061 份缺带日期 OI。已知成交量和 OI 的权重总和分别为 6,047,297 和 5,128,315。已知 OI 的实际日期均为 12 月 18 日。82 组标的与到期日中，ATM IV 可算 80 组，通过筛查 16 组。跨式成本可算 81 组，通过 49 组。最常见的警示是两腿 IV 差超过 5 个百分点，涉及 62 组。

| 用途 | 这次样本支持的判断 |
|---|---|
| IV 分析 | 可筛选核心合约研究可用性。最近到期 ATM IV 通过 0/10，近 30 天通过 4/10。不能据单日结果推断 IV 曲线或历史分位的准确性 |
| 财报预期波动 | 最近和近 30 天的 ATM 跨式成本各通过 6/10。可作粗略参考。需另对齐公告时刻、挑选跨越公告的到期日并区分其他波动来源。参见 [OIC 对财报期权的说明](https://www.optionseducation.org/news/july-office-hours-faqs-implied-volatility-position-greeks-and-market-maker-order-flow) |
| Put/Call | 可对有数据的同日、同范围样本统计相对活跃度。±5% 的 Call 与 Put 成交量覆盖率分别为 93.54%、87.03%。分侧缺失不对称，且比值无法直接识别交易动机，参见 [Cboe 说明](https://www.cboe.com/insights/posts/how-early-exercise-order-flow-impacts-equity-option-put-call-ratios) |
| 持仓 | 仅适合同一实际 OI 日期的滞后截面，不能将滞后值当成当日持仓。参见 [OIC 对未平仓量的解释](https://www.optionseducation.org/news/open-interest-why-it-matters) |
| GEX | 可对有对应 Gamma 和 OI 的合约做无方向敏感度试算。未知持仓方向、滞后 OI 和未覆盖合约都限制净敞口估算。参见 [Cboe 对净 Gamma 风险的讨论](https://www.cboe.com/insights/posts/volatility-insights-evaluating-the-market-impact-of-spx-0-dte-options) |

## 离线验收

在 Python 3.12 且具备 IANA 时区库的环境中运行以下命令。模拟使用合成的五个交易日，含半日市、周末和假日，并注入一次限流。模拟耗时不包含网络或退避，不代表真实行情质量。

```sh
python -m unittest discover -s tests_us_options -v
python -m tests_us_options.simulate
```
