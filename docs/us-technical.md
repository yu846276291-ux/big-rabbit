# 美股技术面雷达 V1.1

## 边界和审计

2026-12-14 从远端 main 7299bb26de5e53794154f334bac4cee35302e24b 新建 feature/us-technical-radar。独立克隆保留旧工作区。仓库无 AGENTS.md。先检查 README、两市场入口、测试、配置、归档及五个工作流。两套依赖下执行 `python -m unittest discover -s tests -v`，Windows 受限环境拦截临时 Git 库及 Bash，普通环境重跑 85/85 通过。原有 A 股工作流发现 tests，全美股匹配 test_us*.py，雷达使用独立 tests_technical。原美股 V2 验收还会匹配 us_*.json 和 us_*.yml，保留其只读检查。

复用 src_us.collector 的时区、日历、行情客户端、五个市场基准，settings 的启用配置和 archive.write 的单文件原子替换。旧 split_batch 会丢弃开高低和公司行动。旧 main 负责邮件预留，publish.sh 固定暂存日报路径，均不直接调用。独立保存数据、事件与报告。没有经纪账户、邮件或模型调用。

开启的 27 链 core 去重为 54，另加 36 只，行业 11、主题 24、市场 5，分组集合及重复核验无差异。每日 audit 记录上游漂移，研究名单锁定。主链计限额，行业按自定义资料或原指数快照，主题为事先指定的解释性比较，空值表示没有贴切品种。GILD、REGN、MRK、XOM、CVX、NEE、JPM、GS、WMT、COST、CAT 未收入原自定义表，采用 src_us/universe_fallback.json 行业，名称和上市地按 [Nasdaq 官方目录](https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt) 2026-12-14 文件核查，Q 为 Nasdaq，N 为 NYSE。[Everpure](https://www.everpuredata.com/company/newsroom/press-releases/everpure-to-change-ticker-symbol.html) 2026-04-17 PSTG 改 P，[Nebius](https://nebius.com/newsroom/nebius-group-n-v-announces-official-name-change-and-new-ticker-symbol) 2024-08-21 YNDX 改 NBIS，[复牌](https://www.nasdaq.com/press-release/nasdaq-resumes-trading-nebius-group-nv-2024-10-18) 为 10-21。使用现代码连续历史与稳定 ID，长停牌不填补。

## 原始数据

纽约日期，NYSE 实际收盘加 20 分钟。Yahoo 原始 OHLC 和股数沿用供应商已拆股调整的日线，图和回测用 Close 价格收益，分红不再累加。保留 Adj Close 及 Adj Close/Close 供独立计算含分红收益，禁止把该比率再乘入图或重复拆股。以同一供应商版本进行截断测试，供应商追溯修订无法还原历史当天实际看到的价格。更新默认核验最近十个旧交易日及缺失区间。公司行动、改码、重叠漂移扩至五年复查，保留修订前数据。单根异常与大幅跳变重试，重复或非法行隔离，复查仍合法的大跳空留存。停牌仅按已确认区间，未核实缺口不推断为停牌。详见本地 source.json。
