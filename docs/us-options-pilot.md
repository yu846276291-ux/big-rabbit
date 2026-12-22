# 美股期权免费数据试采

面向个人研究。只测试覆盖率、数据日期、延迟和稳定性。该任务使用 Python 3.12 标准库和 Alpaca Paper 账号，发出只读 GET 请求。仓库按公开处理，代码和统计可见，密钥、每笔报价、行权价、合约持仓量、响应原文都不上传。没有订阅升级、券商交易、邮件、仓库写入或对现有日报的依赖。

## 部署

1. 在新分支应用补丁并审阅四个新增文件。运行 `python -m unittest discover -s tests_us_options -v`。PR 仅运行离线测试，不需要密钥。审阅完成后由仓库所有者决定何时合并。新增工作流进入默认分支后才可手动调度和定时运行。
2. 在 [Alpaca](https://app.alpaca.markets/) 的 Paper 模式生成专用密钥。在 [GitHub Actions Secrets](https://github.com/yu846276291-ux/big-rabbit/settings/secrets/actions) 新建两个 Repository secrets，名称分别是 `APCA_API_KEY_ID` 和 `APCA_API_SECRET_KEY`。只在 GitHub 后台输入值，不发到聊天、日志、PR、代码或截图。
3. 合并后可先保持变量为空，在美东交易日收盘至少 35 分钟后、北京时间次日 07:30 前，打开 [试采工作流](https://github.com/yu846276291-ux/big-rabbit/actions/workflows/us_options_pilot.yml)，在 main 点 Run workflow。没有设置起始日时，手动运行检查美东当天。若当天已过截止时间，仍可检查字段，但时效标为未通过。开盘前或休市运行会得到 skipped。
4. 要启用连续试采，在 [Actions Variables](https://github.com/yu846276291-ux/big-rabbit/settings/variables/actions) 新建 Repository variable `OPTIONS_PILOT_START`，值为首个计划采集的**美东日期**，例如 `2026-12-22` 对应北京时间 12 月 23 日早晨。配置应早于首个计划触发时间。周一至周五 22:30 UTC 触发，对应北京时间周二至周六 06:30，平台调度可能延迟。休市按日历跳过，半日市按实际收盘时间取样。交易日以日历为准，覆盖起始日及之后前五个交易日。漏跑、迟到、请求失败均计入该观察窗口。已错过的快照无法用当前快照重建。
5. 每天查看 Actions 的 Summary，按 us_date 去重。第 5 个交易日后停止请求期权链，仍可能触发工作流并查询日历。删掉变量即可停止定时试采。彻底关闭可在 Actions 禁用该独立工作流。要重新测试，请设置新的起始日期。

## 统计范围

SPY、QQQ、NVDA、MU、AVGO、AMD、NBIS、CRWV、IREN、AAOI。仅查询到期还有 1 至 35 个自然日且标称合约大小为 100 的活跃合约。计入看涨和看跌，按合约代码去重，不含当日到期。报价来自免费 indicative 参考源，不提供可成交价验证。

每项覆盖率的分母均为合约接口返回的上述去重合约数。字段是百分数。单次探测耗时见 elapsed_s，详情见 results。统计只用于判断采集质量。

| 字段 | 定义 |
|---|---|
| snapshot / same_day_quote | 有快照 / 有美东当日报价时间 |
| two_sided / near_close | 当日正数双边、卖价不低于买价 / 其中时间在股票收盘前后各 15 分钟内 |
| spread_le_20pct | 上述收盘附近双边价差占中间价的比例至多 20% |
| iv / gamma | 上述收盘附近样本中，快照同时有正数 IV 或非负 Gamma，各自单独计数。未独立验证模型计算时刻 |
| dated_oi / oi_asof_counts | 有非负持仓量及有效日期的比例 / 按实际日期分组的合约计数，保留前日日期，未填报当日持仓时不推算 |
| daily_volume_bar | 有对应美东日期成交量日线的合约比例。无日线可能代表无成交，按缺失保留。接口错误时记录 volume_error |
| calls / retries / limited | HTTP 请求次数、重试次数、收到 429 的次数 |
| before_deadline | 采集完成时间早于交易日对应的北京时间次日 07:30 |

## 判读与后续

- 仅当 status 为 ok、10 个标的接口检查均成功且按时，才计为当日初检通过。skipped 只说明跳过。任何缺失日都应报告。任务失败不影响现有美股复盘、技术雷达或 A 股报告。
- 单标的初检要求快照覆盖至少 90%，且存在收盘附近有效报价、IV、Gamma、带日期 OI 和当日成交量日线。这些为试采门槛。深度虚值和不活跃合约可能拉低覆盖率，分别查看各标的每日覆盖率并分析原因。
- 401 优先检查 Paper 密钥是否配对，403 区分合约、快照与日线访问权限，429 检查限流。每请求最多重试两次。未开启任何付费回退。接口不开放时记录真实限制。
- 第五日汇总实际采集日数、按时天数、各标的覆盖率中位数与最差值、OI 日期分布和请求错误。5 天都按时才考虑扩展。精度需要有权限的同合约、同时刻独立对照报价，缺乏对照时标记为未验证。该补丁不发布交易信号，不存储完整期权链，也不接入生产日报。

## 接口资料

[免费数据权限](https://docs.alpaca.markets/us/docs/about-market-data-api) · [交易日历](https://docs.alpaca.markets/us/reference/legacycalendar) · [合约和 OI](https://docs.alpaca.markets/us/reference/get-options-contracts) · [期权快照](https://docs.alpaca.markets/us/reference/optionchain) · [历史日线](https://docs.alpaca.markets/us/reference/optionbars) · [IV 和 Greeks 缺失](https://docs.alpaca.markets/us/docs/market-data-faq)
