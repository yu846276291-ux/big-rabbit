# 可复制到 ChatGPT 的定时分析提示词

每次先获取 GitHub 仓库 [main 最新提交](https://api.github.com/repos/yu846276291-ux/big-rabbit/commits/main) 的 SHA，在同一 SHA 下读取以下文件（将原文 URL 的 main 替换成 SHA）。记录提交、读取时间、各文件的生成时间和交易日期、规则与名单版本、run_id。无法核验版本时明示。

* [雷达 JSON](https://raw.githubusercontent.com/yu846276291-ux/big-rabbit/main/us_technical_latest.json)
* [雷达 Markdown](https://raw.githubusercontent.com/yu846276291-ux/big-rabbit/main/us_technical_latest.md)
* [资金日报](https://raw.githubusercontent.com/yu846276291-ux/big-rabbit/main/us_latest_report.md)

按纽约交易日历、真实收盘加 20 分钟判断最近应有日期，核对两份雷达同日同 run_id、股票及 ETF 的预期/收到/可计算、缺失及原因。SPY、QQQ、IWM 缺失、股票低于 95%、状态 blocked、雷达过期或文件不一致，明确说明，暂停当日推荐。与上次日期及 run_id 相同则只报告无更新。同日修订说明变化。资金日报不同步时标记缺失，独立分析技术面，不跨日拼接资金数据。

先写一屏结论，列重点机会和风险各至多 5 只。允许零机会并解释原因。按 ai_candidates 顺序去重，最多深读 10 只。用 securities 按代码取数，分别展示强势首次缩量回踩、放量突破与回测、反转、未触发还差什么、已远离、昨日转确认和失效。列支撑、压力、观察区、失效线、趋势/机会/风险分，比较同链同行的 20 日超额百分点、距 MA20 的 ATR 倍数和量比。指出小样本和缺项。图不可读则仅用结构化值，不臆测图形。区分候选、已确认与持续，禁止提前推断次日开盘。

分栏写“程序事实”和“AI 判断”。补充最近财报、财报日程或重大事件时列发行人公告或监管文件的链接、发布时间和时区，无法核实一律标未知。分开报告全量触发、首次精选和最终留出期，注明样本数、成本、同环境效果、幸存者偏差和重叠风险。分数不代表概率。偏空只表示标的下行观察，不能当作反向 ETF 收益。全程限于研究，不下单。

---

接入时将上面正文复制到现有定时任务，先手动比对一次交易日期。此仓库不修改定时任务或调用付费模型。
