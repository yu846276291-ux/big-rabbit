# 美股期权自动研究 V1.2

独立的 [GitHub Actions 工作流](../.github/workflows/options_pilot.yml) 使用 Python 3.12 标准库和 Alpaca Paper 密钥。在 Ubuntu 临时环境中读取正股日线、期权合约、快照和成交量。只公开运行与质量统计。未配置私库时，研究报告只在内存中生成。启用归档后仅向专用私库写研究结果。工作流不提交公开仓库、不发邮件、不下单、不购买订阅、不切换至 OPRA。

先查看 GitHub Actions 的采集、时效和归档状态。质量通过与私有历史写入分开判断。

首批标的为 SPY、QQQ、NVDA、MU、AVGO、AMD、NBIS、CRWV、IREN、AAOI。使用 [Basic 免费数据](https://docs.alpaca.markets/us/docs/about-market-data-api) 的 [indicative 参考行情](https://docs.alpaca.markets/us/docs/historical-option-data)。报价经处理，成交信息延迟 15 分钟，不保证可按该报价成交。缺少 IV 或 Gamma 有多种原因，见 [Alpaca FAQ](https://docs.alpaca.markets/us/docs/market-data-faq)。

## 配置与运行

在 [Repository Secrets](https://github.com/yu846276291-ux/big-rabbit/settings/secrets/actions) 设置 Paper 专用的 `APCA_API_KEY_ID` 和 `APCA_API_SECRET_KEY`。密钥只传入受信任的采集步骤。缺少任一项即失败并报告 `missing_paper_keys`。不要将密钥写入代码、变量、PR 或日志。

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

质量汇总保留 14 天。成功上传的合格报告同时充当去重标记，迟到但质量合格的报告也会阻止重复采集。采集质量未通过、研究计算出错或已配置的私库写入失败时，报告名含 `partial`，允许后续重试。过期、删除、上传失败或早期版本未生成标记时，重跑可能重新请求行情。

| 字段 | 判定 |
|---|---|
| `quality_status` | 所有标的通过 V1.0 初检且正股均严格同日才为 `ok`，否则为 `partial` 并以非零退出码报错 |
| `timing_status` | 在目标交易日对应的北京时间次日 07:30 前完成为 `on_time`，否则为 `late`。仅迟到时常规任务发警告，质量结果保持独立 |
| `accepted` | 仅常规采集同时通过质量和时效检查时为真。补测、迟到和数据不合格均不计为通过。跳过的任务不参与验收 |

## 授权和私有归档

[Alpaca 使用条款](https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf)列出个人非商业用途，另有限制复制、发布和分发的规定。[关于再分发的官方答复](https://alpaca.markets/support/redistribute-alpaca-api)明确禁止再分发 API 数据。账户实际接受的协议和交易所要求仍适用。免费权限本身无法证明所有可逆衍生指标都可长期放在第三方云端，也无法证明允许转交给模型服务。平值两腿 IV、关键行权价和区间可能反推部分输入。启用私存前请向 Alpaca 确认个人专用云端长期保存这些字段的许可，授权连接器前单独确认处理范围。未经确认保持禁用。严禁对外开放归档、共享访问链接或公开报告。

### 一次配置

1. [创建独立仓库](https://github.com/new)，所有者 `yu846276291-ux`，命名 `big-rabbit-options-private`。选择 **Private**，初始化 README，确保默认分支为 `main`。仅限账户所有人访问，不设协作者、公开 Pages 和其他工作流，建议禁用该私库的 Actions。归档写入通过公开项目中的既有工作流完成。[GitHub Free 支持私有仓库](https://docs.github.com/en/get-started/learning-about-github/githubs-plans)。
2. 创建[细粒度个人令牌](https://github.com/settings/personal-access-tokens/new)，Resource owner 选择上述账户，Only select repositories 只选择该私库。仅需 Contents 读写和自动附带的 Metadata 只读，无需 Actions、Workflows、管理权限或对公开仓库的写权限。建议设置到期提醒并及时轮换。
3. 在 [big-rabbit 的 Actions repository secrets](https://github.com/yu846276291-ux/big-rabbit/settings/secrets/actions) 新增 `OPTIONS_ARCHIVE_TOKEN`。请勿放到 Variables、评论、聊天、代码或本地配置。沿用 Paper 密钥，不新增工作流输入。审查所有能接触 Secrets 的可信分支和工作流改动。
4. 合并后下一个有效交易日查看运行摘要。`saved` 表示私库已写入。`unconfigured` 表示仅完成内存计算和报告渲染，任务给出警告，不积累历史。未配置时质量合格也会去重，设置后从下一次未采集的交易日开始。`unavailable`、`failed` 或 `saved_partial` 会使工作流失败并允许重试。V1.1 已生成的同日合格标记也继续生效。
5. 如获相应许可，可在 [ChatGPT 的 GitHub 连接设置](https://help.openai.com/en/articles/11145903-connecting-github-to-chatgpt) 选择该私库，按需读取 `us_options_latest.md` 和 `us_options_latest.json`。按日期回查 `data/us_options/YYYY-MM-DD.json`。建议先核对 `schema`、`us_date`、`generated_cn`、质量与 OI 日期，所有推理只用当时已生成的版本。不要把写入令牌交给连接器。仓库检索可能有索引延迟。

### 持久性、重试和完整性

- 通过固定 GitHub API 地址读取私库元数据和 `main` 的提交树。核对专用仓库、私有可见性、默认分支，排除 fork、归档状态、Pages 与工作流文件。写入前再次确认身份。拒绝重定向，不把远端异常正文写入公开输出。所有者仍需负责访问控制和私有可见性。
- [Git Trees](https://docs.github.com/en/rest/git/trees) 以原树为基准创建新树，在一次提交内写入以上三份文件、`data/us_options/index.json` 和 `data/us_options/series/YYYY-MM.json`。更新分支时使用[非强制快进](https://docs.github.com/en/rest/git/refs)。竞争写入或中断不会发布半套文件。重新运行前会检查已提交的日期索引。部分成功版本可以由该日重试更新。完整日期禁止重复写入，历史版本可从 Git 提交记录恢复。
- 日期索引包含 SHA-256、Git 对象 ID 和完成状态。读取时比对目录、日文件 ID、最新报告和涉及月份的校验值。只加载所需月份的精简数列，按交易日提取上一段历史。云端保留全部日文件，不按公开 Artifact 的 14 天期限清理。至少按两年约 500 个交易日设计，仓库体积需持续关注。
- 网络和 429、5xx 有限重试。检查失败时不盲写、不重置索引。先恢复令牌或检查上一次可信提交，必要时从同一提交恢复索引、月文件和对应日报，再在下个开盘前用 `verify_latest` 重试。跨日后不使用当前快照填补旧日。若分支更新成功但响应丢失，下次由私库完成标记去重。请勿在公开 issue 中粘贴归档内容。
- 公开 `options-quality.json` 仅有原全量覆盖率、计数、日期、运行状态，以及 `research.availability` 和 `research.recomputed` 核验计数。完整分层、持仓、价差、模型诊断和研究值只进入私有报告。未保存原始链、逐合约代码、Bid/Ask、原始行情响应或正股历史序列。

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

每个标的的百分比分母均为符合条件的去重标准合约数，含缺少快照的合约。全量统计位于公开质量 JSON 的 `results`。以下字段用于阅读任务摘要。

| 指标 | 含义 |
|---|---|
| `contracts`、`by_type`、`excluded_rows` | 选中合约总数、看涨与看跌数量、筛除的记录数 |
| `coverage_pct.snapshot`、`same_day_quote` | 有非空快照、报价时间属于目标日的比例 |
| `two_sided`、`near_close`、`spread_le_20pct` | 当日正数且未倒挂的双边报价、其中在收盘前后各 15 分钟内的报价、进一步满足价差不超过中间价 20% 的报价 |
| `missing_pct.iv`、`missing_pct.gamma` | 全部标准合约中没有有效 IV、Gamma 的比例。IV 要求正数，Gamma 允许零。缺失率独立于报价新鲜度，未验证模型计算时刻 |
| `coverage_pct.iv`、`coverage_pct.gamma` | 兼具收盘附近有效双边报价和相应字段的合约比例 |
| `dated_oi`、`oi_asof_counts` | 存在非负整数 OI 和有效日期的比例、各 `open_interest_date` 的合约数量。保留前日日期，拒绝晚于目标日的日期 |
| `daily_volume_bar`、`volume_asof_counts` | 具有目标日有效成交量日线的比例和日期分布。零成交量按有效值统计，缺失日线不补零 |
| `limited`、`retries`、`calls`、`seconds` | 每个标的的 HTTP 429 次数、重试次数、实际请求总数和耗时。全局请求统计还包括日历和批量正股日线，整体耗时为 `elapsed_s` |

V1.0 全量初检仍要求每个标的快照覆盖率至少 90%，收盘附近报价、合格 IV、合格 Gamma、有日期的 OI 和目标日成交量各至少一份。五天复核时逐日检查是否准时、覆盖率与缺失率的中位数和最差值、OI 日期及异常次数。参考行情精度仍需独立数据源对照。

## 分层质量

私有报告的 `symbols.<标的>.layers.bands` 保存各层 both、call、put 三组质量统计。接口失败时对应层留空，缺正股时保留全量和 DTE 层，缺少同日价格的合约数记入 `without_aligned_spot_n`。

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
- `positive_n`、`zero_n`、`missing_n` 分别报告正权重、已知零权重、未知权重的合约数，三项相加等于 `n`。V1.1 分层质量中，只有一份正权重时隐藏金额。V1.2 私有研究字段另见下文。

## 平值组合的质量规则

按美东交易日和实际到期日计算自然日 DTE。核心合约以正股收盘价为中心，取 ±5% 范围。

1. 从当日全部标准合约选最早到期日及最接近 30 天的到期日。后者限 25–35 天，等距取较早日期，缺档记缺失，不插值。不会因为缺数据而换到另一到期日。
2. 在每个到期日按行权价与正股收盘价的绝对差选最近档，等距取较低行权价。要求在 ±5% 内、同到期同档 Call 与 Put 成对且都有收盘附近有效双边报价。缺腿时不跨档配对。
3. 跨式成本比例为两腿中间价之和除以同日正股收盘价再乘 100。两腿 IV 均为有效正数时才计算两者的算术平均作为 ATM IV。筛查后的结果只用于私有研究。
4. 另用试采规则筛查可靠性。最近档距离超过 2%、单腿相对价差超过 20% 或报价相差超过 60 秒，均不通过。IV 还要求两腿 IV 相差不超过 5 个波动率百分点。这些规则只用于筛选，未验证可成交性、模型时刻、历史预测能力或报价准确度。

## 研究计算与回测口径

私有 JSON 中 `symbols.<标的>` 为独立记录。`value` 缺失用 `null`，旁边保留 `status` 或对应的原因和计数。IV 与 RV 用年化小数，如 0.30 表示 30%。`move_pct`、持仓占比、相对价差、分位及 Rank 用百分数。变化是绝对差，序列标签为美东交易日，期限为自然日。面向回测应以报告实际生成时间为最早可用时间，禁止把盘后数据作为盘中已知输入。日志与公开附件不提供研究数值。

### 隐含波动率、跨式与诊断

- `iv.actual` 的 `nearest`、`7`、`14`、`21`、`30` 选择最近或最接近目标的实际到期日。目标档容忍前后 5 个自然日，等距取较早日期。缺档留空，部分目标可能共用一个实际到期日。`iv.expiries` 保留全部实际到期检查。先选日期与行权价再检查质量，沿用 V1.1 全部条件。两腿 IV 与 Call 减 Put 的差即使可读也可能仅为 `diagnostic_only`，不进入 ATM 序列。
- `iv.fixed` 记录 `method`、目标天数、来源实际 DTE 及状态。有精确期限就要求该档合格；否则要求相邻的左右实际到期日均通过。按自然日线性插值总方差 `D × IV²`，再除目标天数开方。任一相邻档不合格、总方差递减或无双侧锚点均不填，不外推。短中期结构用近7天减近30天，以及固定7天减固定30天。该方法使用 ATM 两腿，不复制 VIX 的全行权价算法。[Cboe 关于期限插值误差的研究](https://cdn.cboe.com/resources/education/research_publications/VIXInterpolationWhitepaper.pdf)
- `weighted_iv` 的范围是 ±5%。成交量采用同日值，持仓采用单一最新 OI 日期。分子为有效 IV 乘以权重之和，实际均值分母 `denominator` 仅纳入正权重、近收盘有效双边、单腿价差不超过20%、IV有效的样本。`known_weight` 包括缺 IV 等未通过筛查的已知权重。覆盖和均值分母不同。单腿加权用于截面描述，不要求平值配对。
- `diagnosis` 分别记录报价不同步、价差过宽、短到期、两腿 IV 差异和参考源。用 ACT/365、零利率零股息欧式模型在相同收盘价上反解两腿中间价 IV，比较模型差与供应商差。另检查零持有成本的平价残差是否超出两腿半价差之和。模型值只作诊断。利率、分红、美式行权、模型时点和参考源报价处理都可能改变结果，无法单独归因。[Alpaca 对缺失 Greeks 的解释](https://docs.alpaca.markets/us/docs/market-data-faq)
- `move_pct` 为跨式中间价成本百分比。近似区间为收盘价上下各一个跨式成本，不能解释为置信区间、标准差或对未来收益的保证。`covers_event` 预留事件来源、核实状态、获知时间、公布时间和实际到期收盘时间。信息必须在观测时已知，事件在观测之后且不晚于到期收盘。本版未接入财报源，默认不标注。

### 实际波动、样本和异常

- 正股当日收盘复用 V1.1 的原始 SIP 收盘，另批量取相同来源的最近61个交易日拆股调整收盘。美股复盘历史来自 Yahoo，历史文件的当时价格基准可能跨越拆股，故不混拼本序列。以交易日历逐日核对，重复、缺失、错日或无效价格中断序列，末日必须等于原始收盘。日对数收益率的样本标准差乘 √252，RV5/10/20/60 分别需要 6/11/21/61 个连续收盘。近30天 IV 与 RV20 输出差和比，零 RV 不作除数。
- [免费历史数据说明](https://docs.alpaca.markets/us/docs/historical-option-data)涵盖自2024年2月起的部分历史数据。[期权链](https://docs.alpaca.markets/us/reference/optionchain)返回最新快照。未核实有免费接口能按旧交易日同时还原当时合约池、收盘 IV、时间筛查及 OI 截面。V1.1 公开覆盖率也无法还原指标。期权序列只逐日积累，不合成回补。
- `changes` 以日历定位准确的 1/5/10 日前 IV 及 1/5/10/20 日前 P/C，缺端点留空。`history` 分别提供实际近30天、固定30天和量加权 IV 的 20/60/120/252 交易日窗口，含当日。严格低于当日值的样本比例为百分位。Rank 为当日值减窗口最小值后除以极差再乘100。有效样本不足整窗只显示数量与状态，极差为零时 Rank 为空。风险温度只描述 SPY、QQQ 近30天 IV 在60日窗口的位置。
- `pcr` 为可观测 Put 合计除以 Call 合计，分全量、核心与四个 DTE 桶。Call 合计为零、任一侧完全未知均不出比值。报告两侧覆盖、有效份数、合计、缺失份数和覆盖差。带偏差的截面需谨慎解读。[Cboe 对 P/C 的解释](https://www.cboe.com/insights/posts/how-early-exercise-order-flow-impacts-equity-option-put-call-ratios)
- `positions` 按 OI 实际日期拆分，滞后按自然日和交易日记录。每侧跨到期日按行权价聚合取前五，距离为行权价减收盘价，集中度分母为该侧该日期的已知总量。到期日占比在同一口径下计算。最新日期供摘要和持仓比值使用。`around_spot` 进一步拆分收盘价下方、正好等于和上方的比例。仅相邻且递增的有效 OI 交易日可计算持仓变化，重复、断档、倒序均不推算。每日滚动合约范围与覆盖变化也会影响合计。
- `monitor` 用过去60个交易日内至少20个有效先前样本，剔除当前观测。稳健分数为偏离中位数的差除以 1.4826 倍 MAD，绝对阈值 3.5。零 MAD、历史不足或无有效值不报警。比较近30天 IV 与跨式成本的日变化、短中期 IV 差、P/C 变化、成交量水平及持仓集中度变化。正股同向变化要求当日收益与 IV 异常变化同号。P/C 或成交量任一侧覆盖低于 50% 或差超过 10 个百分点时抑制该项异常，集中度要求该侧覆盖至少 50%。加权 IV 的权重覆盖低于80%或缺权重合约数超过可用和零权重合约数之和时，历史质量会标记不足。以上是研究筛查参数，未经过预测回测。`alerts` 按分数绝对值排序，记录依据、样本、阈值和质量，不提供交易方向建议。

## V1.2 开发验收

[GitHub Actions 真实采集](https://github.com/yu846276291-ux/big-rabbit/actions/runs/51275657656)在开发分支使用既有 Paper Secrets 和免费参考源。目标美东交易日为 2026-12-22，北京时间 2026-12-23 15:25:09 至 15:27:39。10 个标的收盘日期全部一致。共 22,068 份标准合约，Alpaca 请求 293 次，含日历和正股数据的 4 次公共请求。限流与重试均为 0，采集耗时 149.43 秒。`quality_status=ok`，`timing_status=late`，`accepted=false`。这是 `verify_latest` 的盘前核验，未通过生产外部调度器触发，不计为准时样本。[同日重复触发](https://github.com/yu846276291-ux/big-rabbit/actions/runs/51276779570)只查询日历一次，随后标记 `already_collected` 并跳过。

| 标的 | 合约 | 成交量覆盖 % | 带日期 OI 覆盖 % | IV 缺失 % | 请求 | 429 | 秒 |
|---|---:|---:|---:|---:|---:|---:|---:|
| SPY | 4656 | 51.18 | 61.66 | 37.46 | 61 | 0 | 30.98 |
| QQQ | 4598 | 48.43 | 59.7 | 39.58 | 60 | 0 | 30.88 |
| NVDA | 1788 | 67.34 | 72.2 | 60.46 | 23 | 0 | 11.85 |
| MU | 3920 | 46.68 | 60.82 | 63.72 | 51 | 0 | 25.54 |
| AVGO | 1798 | 45.83 | 62.12 | 58.23 | 23 | 0 | 11.47 |
| AMD | 2788 | 53.08 | 63.63 | 57.17 | 36 | 0 | 18.39 |
| NBIS | 732 | 64.48 | 84.15 | 57.65 | 10 | 0 | 5.48 |
| CRWV | 678 | 61.06 | 86.73 | 55.46 | 9 | 0 | 4.54 |
| IREN | 468 | 67.52 | 89.1 | 75 | 7 | 0 | 3.69 |
| AAOI | 642 | 52.49 | 77.57 | 57.48 | 9 | 0 | 4.49 |

### 回查 V1.1 最近到期 0/10

核对[原 V1.1 质量报告](https://github.com/yu846276291-ux/big-rabbit/actions/runs/51250318833)的最近到期标记。10 组均只剩 1 或 2 个自然日，1 组缺有效 IV，另外 9 组两腿 IV 差均超出 5 个百分点。其中 2 组同时有明显时差，1 组同时有较宽价差，6 组只触发两腿差异这一项。近到期的期权价格对波动率的敏感度可能降低，参考报价的微小处理差异可能放大反解结果。V1.1 没有保存原始两腿与模型输入，无法事后分离定价偏差、参考报价处理与临近到期的贡献。下列 V1.2 结果来自另一次采样，保留原门槛。

### 实际可用性

| 指标 | 最近 | 近7天 | 近14天 | 近21天 | 近30天 |
|---|---:|---:|---:|---:|---:|
| 实际期限 ATM IV 通过数 | 1 | 4 | 2 | 7 | 5 |
| 固定期限 IV 可用数 | — | 3 | 1 | 5 | 4 |
| 其中总方差插值 | — | 1 | 1 | 5 | 4 |
| 跨式成本与区间通过数 | 6 | 5 | 3 | 8 | 6 |

- 分母均为 10。核心成交量加权 IV、持仓加权 IV、四档 RV、全量和核心与各 DTE 桶两类 P/C、按日持仓结构均可算 10/10。近30天 IV 对比 RV20 可算 5/10。可算并不保证覆盖完整或可成交。当前历史不足，IV 分位、Rank、连续 OI 变化与异常检测未做真实多日验收。
- 84 组标的与到期日中，35 组 ATM IV 与 47 组跨式成本通过。21 组两腿 IV 差超过 5 个百分点，其中 6 组报价不同步、5 组价差过宽、9 组在 7 天内到期、5 组超出零持有成本平价的买卖区间，14 组供应商差与简化模型差相差超过 5 个百分点。原因允许重叠。只看最近到期，6 组缺有效配对 IV，3 组差异超限。后 3 组均在 7 天内，均未超出 60 秒，1 组价差超限，3 组均存在较大模型差异。不同步不足以单独解释现象。未取得同一时点未处理的行情、供应商模型输入和行权模型，因此不能把差异归因于特定模型或参考源。
- 各标的已知 OI 实际日期均为 12 月 21 日。与同一美东交易日更早的 V1.1 核验相比，合约数、OI 可用日期及筛查结果发生变化。最新快照、活跃合约池和 OI 会刷新。两次采样不构成连续两日，亦不能据此认定 IV 可靠性改善。
- `audit.py` 在运行器内用同一批已标准化输入独立复算 240 项。包含 RV 40、两种加权 IV 20、两种 P/C 20、分侧 OI 合计 20、合格 ATM IV 35、总方差插值 11、跨式成本 47 和区间上界 47。未发现算式不一致。该检查不能验证行情源本身的准确性。实采后补充了冲突日线剔除、两腿历史变化、事件参数传递、上下方集中度和缺失状态测试。
- 本次未启用私有归档。结构化 JSON 及中文报告仅在运行器内存生成。已比对质量附件 SHA-256 和日志，只有一个质量 JSON。私库写入、竞争更新、版本检查、重复与恢复用内存 Git API 模型验证。模拟的 731 个自然日使用工作日索引，未扣交易所假日，未用作真实指标样本。
- 建议下一步在授权和权限落实后跟踪准时样本，按实际到期日、Call/Put 覆盖和 OI 时滞复查筛查率。积累后再标定异常阈值，并接入可追溯公告时刻。暂不提供有方向的 GEX、Gamma Wall、Max Pain 或交易信号。

## V1.1 的历史验证基线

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

本次本地验收通过 93 项期权测试、85 项原有仓库测试、83 项技术面测试和 Ruff。两年工作日索引、重复写入、冲突回滚、校验值损坏、未启用私库、已配置但写入失败均使用离线替身验证。真实私库访问和生产外部调度仍需在配置和合并后核验。

在 Python 3.12 且具备 IANA 时区库的环境中运行以下命令。模拟使用合成的五个交易日，含半日市、周末和假日，并注入一次限流。模拟耗时不包含网络或退避，不代表真实行情质量。

```sh
python -m unittest discover -s tests_us_options -v
python -m tests_us_options.simulate
```
