# 美股技术面雷达 V1.1

## 边界和审计

2026-12-14 从远端 main 7299bb26de5e53794154f334bac4cee35302e24b 新建 feature/us-technical-radar。独立克隆保留旧工作区。仓库无 AGENTS.md。先检查 README、两市场入口、测试、配置、归档及五个工作流。两套依赖下执行 `python -m unittest discover -s tests -v`，Windows 受限环境拦截临时 Git 库及 Bash，普通环境重跑 85/85 通过。原有 A 股工作流发现 tests，全美股匹配 test_us*.py，雷达使用独立 tests_technical。原美股 V2 验收还会匹配 us_*.json 和 us_*.yml，保留其只读检查。

复用 src_us.collector 的时区、日历、行情客户端、五个市场基准，settings 的启用配置和 archive.write 的单文件原子替换。旧 split_batch 会丢弃开高低和公司行动。旧 main 负责邮件预留，publish.sh 固定暂存日报路径，均不直接调用。独立保存数据、事件与报告。没有经纪账户、邮件或模型调用。

开启的 27 链 core 去重为 54，另加 36 只，行业 11、主题 24、市场 5，分组集合及重复核验无差异。每日 audit 记录上游漂移，研究名单锁定。主链计限额，行业按自定义资料或原指数快照，主题为事先指定的解释性比较，空值表示没有贴切品种。GILD、REGN、MRK、XOM、CVX、NEE、JPM、GS、WMT、COST、CAT 未收入原自定义表，采用 src_us/universe_fallback.json 行业，名称和上市地按 [Nasdaq 官方目录](https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt) 2026-12-14 文件核查，Q 为 Nasdaq，N 为 NYSE。[Everpure](https://www.everpuredata.com/company/newsroom/press-releases/everpure-to-change-ticker-symbol.html) 2026-04-17 PSTG 改 P，[Nebius](https://nebius.com/newsroom/nebius-group-n-v-announces-official-name-change-and-new-ticker-symbol) 2024-08-21 YNDX 改 NBIS，[复牌](https://www.nasdaq.com/press-release/nasdaq-resumes-trading-nebius-group-nv-2024-10-18) 为 10-21。使用现代码连续历史与稳定 ID，长停牌不填补。

## 原始数据

纽约日期，NYSE 实际收盘加 20 分钟。Yahoo 原始 OHLC 和股数沿用供应商已拆股调整的日线，图和回测用 Close 价格收益，分红不再累加。保留 Adj Close 及 Adj Close/Close 供独立计算含分红收益，禁止把该比率再乘入图或重复拆股。以同一供应商版本进行截断测试，供应商追溯修订无法还原历史当天实际看到的价格。更新默认核验最近十个旧交易日及缺失区间。公司行动、改码、重叠漂移扩至五年复查，保留修订前数据。单根异常与大幅跳变重试，重复或非法行隔离，复查仍合法的大跳空留存。停牌仅按已确认区间，未核实缺口不推断为停牌。详见本地 source.json。

## 因果计算约定

[参数及单位](../config/us_technical_rules.json) 与 [名单](../config/us_technical_universe.json) 共同做 SHA256。更改规则时同步升 version，周期名称 20/50/200 等是契约固定字段，变更这些窗口时要同步迁移字段和依赖。上市界限及出处在 data.listing，包括预发行、SPAC 旧主体的剔除。交易日按 NYSE 网格同步，缺行阻断滚动，EMA 和 Wilder 在缺口后重新预热。对外缺值为 null，分母零不计算。原始完整精度用于比较，展示才舍入。

* MA5/10/20/50/200 为当日及之前 N 根算术均值，斜率为相对 5 个交易日前的百分比变化。价格在均线上且斜率正记 +1，反之 -1，其余 0。stack 为五线严格多头、空头、其他。周线只纳入交易日历上已结束且无缺口的一周，按首开、最高、最低、末收及量合计，比较 10 周线。
* MACD 快慢 EMA 以最初 12/26 个值均值启动，后续系数 2/(N+1)，DIF 为快减慢，DEA 为 9 期 DIF 的 EMA，柱体 DIF−DEA 从第 34 根起。Wilder 系数 1/14，首个 14 项算术平均。RSI 从第 15 根起，为 100×平均涨幅/(平均涨幅+平均跌幅绝对值)，全平为空。ATR 首根 TR 取高低差，此后也考虑相对前收跳空，从第 14 根起。所有 A 距离用昨日 ATR。
* 布林中轨 MA20，半宽为 2 倍总体标准差，带宽为全宽除以中轨。量、估算美元额 Close×Volume 的均值排除当日，RVOL20 从第 21 根起。前 20/55/252 日高低、盘中和收盘越线严格排除 T，创高需严格大于，跌破需严格小于。比较同一完整 5/20/60 日收盘收益差，单位百分点。行业、主题按预设值，ETF 的行业替代比较用 SPY。同行按相对 QQQ 的 20 日超额降序，少于 3 只不做分位。
* 市场先检查两个基准及至少 9 个行业 ETF。SPY 和 QQQ 同时收盘高于 MA20 高于 MA50，两线斜率正且至少 60% 行业站上 MA20 为上涨。镜像下降且行业宽度至多 40% 为下跌。两者收复 MA20 且短斜率正、宽度至少 50%，但至少一个仍未形成多头或长斜率不正为修复，其余震荡。90 股内部宽度独立。

## 事件与评分

A 用前一日的强势快照，接近后保留资格，首次触及冻结均线、高低价和量，触及日收回且收于振幅上半区或后 3 日内收复并突破触及高。收低于触及低点减 0.5A 或放量有效破 MA50 退出。上次 20 日收盘突破不可知时回踩次序为 null。B 在每次检测时重算前高，确认后冻结。10 日振幅不超 4A、至少两次触顶间隔 3 日才标平台。两周期共用股票名额，研究各自计数。5 日内回踩收回另记 retest，低于冻结线减 0.5A 为失败。

C 连续三日各自低于或等于此前 120 日带宽的 20% 分位，10 日内带宽扩大、收盘越外轨且量比至少 1.2 才定向。D 和 F 顶背离要求严格左右各 2 根，最近两已确认极值相隔 5–40 日，RSI 改善至少 3 点或 DIF 改善。次根确认日后 10 日内突破两点之间的颈线才确认，第二极值外 0.5A 失效。E 同期 5 和 20 日均强于 QQQ 和行业，5 日至少 3 日跑赢行业，绝对下降仅抗跌。E 条件消失解除，不独占重点。

F 各项收盘成立即确认，顶背离按镜像 D。前收在 MA50 上或等于，收盘下穿当日线减 0.5A，或同样跌破前 20 日低点，量比至少 1.5 为严重破位。放量跌至少 1.5A 为大跌，放量阴线实体至少 1A 跌穿中轨另记，重叠只计大跌。破位后 5 日内反抽至原支撑 ±0.5A 仍低于支撑和前收为反抽失败。下降 MA20 同带冲高回落且低于前收为受阻。收盘低于 MA20 低于 MA50 且双斜率负为恶化。高点距前高不低于 −0.5A、量比至少 1.5 且收盘变动绝对值至多 0.3A 为滞涨。RSI≥75 且高于 MA20 至少 2.5A 为过热。风险条件消失且收复冻结线加 0.5A 或连续 3 日不再触发解除。

默认候选 5 日、确认后跟踪 10 日，收盘沿方向达到确认价外 3A 结束。终止后连续 3 日解除才重新武装，新平台偏移超 0.5A 或新拐点例外。缺价保留待核验。冻结线 ±0.5A 为观察区，越上沿超过 1A 不再主动筛选。支撑压力选最近的已确认拐点、均线、冻结线或历史区间边界，盈亏比只在压力大于当前参考收盘大于失效位时给出。

趋势五项各 20。机会按各项布尔命中比例线性给分，结构 25（普通形态为站上 MA20、20 高于 50、50 高于 200、20 与 50 斜率分别为正，D 改为站上 5/10/20、5 日斜率正、柱体改善），相对 20（两基准两窗口及 E），形态 20（成立、确认），量 15（A 缩量、B/C 确认放量、D 不低于均量），动量 10（柱体改善、RSI≥50），位置 10（未远离且未失效、风险低于 60）。多形态单列。风险按配置加总封顶 100，严重否决，缺项不得进主动榜。分数仅指规则匹配程度。

## 独立评估

预热 252 个交易日后冻结事件和当日决策，再单独添加后验标签。每个 ID 的候选、触及、确认、回测平台、首次入选分队列。中性 C 只观察标的价格，不作方向收益。A–D 正向确认、确认当天入选、首次进入重点三种口径分列。空头按正股收益取负，无实际借券费用或可借性数据，不能解释成反向 ETF。固定 1/3/5/10 日以 T 收至 T+h 收为理论值，T+1 开至 T+h 收为可执行毛值，扣 2×(佣金+滑点)/100 个百分点。隔夜缺口按标的原方向。冻结失效退出单独以次日开盘实现。MFE 为区间高低相对入场价的最大方向收益，MAE 为最小值。无盘中止损假设。SPY、QQQ、行业同期毛超额，同股票同市场的其他交易日为描述性对照，跨期对照不输入决策和训练。

24 个月训练、3 个月测试、3 个月滚动，不拟合参数。训练标签必须在测试期前成熟，测试标签不越折，最后完整折留出。少于 30 个成熟样本标小样本，95% 区间按均值 ±1.96 个标准误，仅作描述。多周期和跨股票重叠导致相关，禁止直接复利或把区间视作独立抽样保证。固定今日股票池重建有选择和幸存者偏差。各折均无法去除。


## 安装与部署

使用 Python 3.12。从仓库根目录运行。生产雷达只依赖 requirements-us-technical.txt（继承美股依赖，固定 yfinance 1.8.0、pandas 3.1.1、NYSE 日历 5.7.0）。附加安装 A 股依赖可做双市场回归。Windows 可将下面的激活命令替换为 `.\.venv\Scripts\Activate.ps1`。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-us-technical.txt -r requirements.txt
python -m unittest discover -s tests -v
python -m unittest discover -s tests_technical -v
python -m src_us_technical.main --date 2026-12-11 --dry-run
python -m src_us_technical.main --date 2026-12-11 --dry-run --offline
python -m src_us_technical.main --date 2026-11-13 --dry-run --offline --recompute
python -m src_us_technical.main --start 2026-12-01 --end 2026-12-11 --dry-run --offline
python -m src_us_technical.main --backtest --date 2026-12-11 --offline
python -m src_us_technical.main --backtest --date 2026-12-11 --refresh --store output/rebuild
```

* 预演写入 output/us_technical，打开其中 us_technical_latest.html 即可，无需联网或网站。指定旧日会保留较新的入口，旧日见私有 daily/日期/运行号/。指定 --date 或 --start 和 --end 只做重建；--refresh 重采，--recompute 重新计算，--offline 仅读本地源。日期支持 YYYY-MM-DD 与 YYYYMMDD。回放指定历史窗口前要备好覆盖该窗口的行情。需完全独立地重建历史时传空的 --store。日常省略 --date，按美东当天执行。非预演写入根目录同名前缀的 md、json 和 html。PR 内只提交生成程序及衍生验收统计，不替生产流程写入口。
* 本机默认 data/us_technical，或指定 US_TECHNICAL_STORE / --store 到持久化私有磁盘。prices 按证券压缩，sources 保存源清单，revisions 保留修订，daily 保存每版完整指标、价格、事件、分数、榜单、变更、质量和三种视图，versions 保存规则和名单，state.json.gz 保存续算位置。errors 记录错误，forward 区分上线原始事件和到期标签，research 独立保存冻结决策、标签、分组、折和汇总。未配置任何邮件、API 密钥或私有远端。不要提交自定义存储目录。
* 输入指纹按日递增，覆盖原始 OHLCV、拆股、分红、代码集合、数据源与双配置版本。保留但不参与决策的 Adj Close 和调整因子只进入源档校验，避免相同报价因供应商浮点尾差重复推送。相同输入保持 run_id。校验后同一次 Git 提交发布全部入口，在本机以 JSON 为完成标志。旧日不能倒退入口。同日降质失败，补齐成功可替换。
* 每次用连续历史重算指标，检查点匹配时只推进新增交易日的事件与到期标签。历史或版本变化则顺序重建。初始取五年，固定最早预热日，避免窗口平移改变递推初值。无私有存储时 GitHub 临时运行器每次从源重建窗口及事件，保留公开的三份衍生入口与 Git 版本；原始数据、诊断和真实前瞻队列不跨作业保留，不能把重建当真实前瞻。若要持久化，请在获授权的持久运行器上挂载上述私有目录。未启用公共缓存保存原始行情。
* 历史摘要带截止日。优先加载私有同版本回测，冷启动读取 [验收统计](us-technical-evidence.json)，不读取比报告日期晚的研究结果。重新验证后可在开发分支运行 `python -m src_us_technical.main --backtest --date 2026-12-11 --offline --export-evidence` 更新这份脱敏统计，单独评审。日常不自动重跑全量或修改版本基线。

### 自动化与恢复

[独立工作流](../.github/workflows/us_technical_radar.yml) 每周一至五 UTC 21:35、22:45 运行，即北京次日 05:35、06:45。只读 PR 验收无生产权限。合并后先手动 dry_run，检查目标日、覆盖和散列，再从默认 main 运行同日取消 dry_run 初始化。只有显式生产任务可推送，首次完整后补采自动跳过。可手动填 date 或 start/end；recompute 同时重新抓取。并发组沿用美股日报，仅串行化写入，不改变原调度。

首次线上检查需要确认 Actions 的 contents 写权限和分支规则，查看两次计划触发、节假日跳过、目标行情延迟补采、同一 run_id 的三份入口及原日报和邮件状态。失败时看日志和本地 errors，修复后同日补采。若遇未解冲突，重取最新 main 重新执行，不强推。回滚时暂停此独立工作流，另建分支从最后有效提交恢复三份入口并提 PR；代码回滚同样经 PR。私有源修订可从 revisions 恢复，保留旧 daily 与 forward，使用独立 --store 重建并校验后再切换。开发阶段未执行生产发布。

### ChatGPT 契约

[JSON Schema](us-technical.schema.json) · [可复制提示词](us-technical-ai-prompt.md) · [实测记录](us-technical-verification.md)。名单字段是有序代码数组，按代码读取 securities，优先 ai_candidates，完整历史单独归档。价格为美元，收益为百分数，benchmark 为超额百分点，win_rate 及宽度为 0–1 比率，A 是前日 ATR。状态包括 complete、partial 和禁止发布的 blocked，市场包括 up、down、range、repair、unknown。日报闭市和等待仅在日志中出现。可从实际样例提取子集。

```python
import json
from pathlib import Path
d = json.loads(Path("output/us_technical/us_technical_latest.json").read_bytes())
for code in d["ai_candidates"]:
    row = d["securities"][code]
    print(code, row["reason"], row["next"], row["levels"], row["history"])
```
