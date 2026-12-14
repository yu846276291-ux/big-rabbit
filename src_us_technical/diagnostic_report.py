"""Render the reviewed PR #3 interpretation only for its exact diagnostic dataset."""

import argparse
import json
from pathlib import Path
from .data import ROOT, digest, write
from .diagnostics import BANDS, FAMILIES, GROUPS, H

REVIEWED = "0e793a0c3f74e03524ea61e44982c8c0409dd9d8400c68ec8515770c30ad8e4d"
PERIOD = {"full": "全史", "holdout": "末折"}
REGIME = {
    "up": "上升",
    "range": "震荡",
    "down": "下降",
    "repair": "修复",
    "high": "高波",
    "normal": "常态",
    "low": "低波",
}
NAMES = {
    "A": "A 回踩",
    "B": "B 突破",
    "C+": "C 向上",
    "C-": "C 向下",
    "D": "D 反转",
    "E": "E 强势",
    "F": "F 风险",
}


def f(v):
    return "—" if v is None else f"{v:.3f}"


def ci(v):
    return "—" if v is None else f"[{v[0]:.2f}, {v[1]:.2f}]"


def table(header, rows):
    names = header.split()

    def line(values):
        if len(values) != len(names):
            raise ValueError(header)
        return "| " + " | ".join(map(str, values)) + " |"

    return "\n".join([line(names), line(["---"] * len(names)), *(line(r) for r in rows)])


def core(x):
    return [x["n"], f(x["mean"]), f(x["median"]), f(x["win"]), f(x["ratio"]), f(x["mfe"]), f(x["mae"])]


def vector(seq, key="mean"):
    return " / ".join(str(x[key]) if key == "n" else f(x[key]) for x in seq)


def render(data):
    if digest(data) != REVIEWED:
        raise ValueError("Diagnostics changed. Review conclusions before regenerating this dated report.")
    results = {h: data["horizons"][str(h)] for h in H}

    def periods():
        for p, title in PERIOD.items():
            for h, r in results.items():
                yield title, h, r[p]

    sections = []
    add = sections.append
    add("""# 美股技术面雷达 1.1 · 历史回测归因与稳定性诊断

2026-12-15 ｜ [原验收记录](us-technical-verification.md) ｜ [完整统计 JSON](../data/us_technical/backtest_diagnostics.json) ｜ [计算代码](../src_us_technical/diagnostics.py)

## 结论

**保留为候选雷达，现有证据不足以支持按分数直接短线交易。** 最后一个窗口的恶化既有市场因素，也有选中标的相对表现下降。固定名单、重叠持仓与少数季度对均值的影响，使全史正均值难以直接外推。

- 末折与此前不跨界样本相比，10 日收益下降 **6.85 个百分点**。按每笔交易同期 SPY 分解，市场回报下降 1.76 点，相对表现下降 5.09 点。换成行业 ETF 后仍有 4.31 点相对损失扩大。这里的超额未做贝塔或因子中性化。
- 光通信和半导体分别贡献这次下降中的 3.11 和 1.74 点。按信号拆分，B 突破贡献下降 4.22 点。两种归因有交集，**不能相加**。末折仅 5 笔光通信 B 类事件的 10 日均值就达到 −25.23%，占 78 笔总体均值约 −1.62 点。
- 全史 5 日均值 +0.261%，排除净收益总和最大的两个自然季度后变为 −0.250%。末折在三个波动分组中均亏损。高分组缺乏稳定优势，延长持有期加重了末折损失。
- 末折已被用于诊断，后续改进需另留未观察时间段。下文所有剔除仅为事后敏感性核算，未删除原事件、训练模型或改动生产程序。

## 口径与核对

使用 PR #3 原提交 `a5348e3` 的版本 `a6b3cad6d48bc9fe`。Yahoo 日线从 2021-12-13 至 2026-12-11，252 日预热后覆盖 2022-12-13 起 1,003 个交易日。主样本为每个股票事件首次进入重点名单的日期（`first_pick`），共 1,175 个 ID。不同 ID 可同股重叠。全史含末折和前两年，样本外合并只含八个窗口内独立到期的记录。

T 日收盘形成信号，T+1 开盘成交，T+h 收盘退出。沿用原始固定期限收益，不触发提前退出。每边佣金 1 bp、滑点 5 bp，往返扣 0.12 个百分点。收益、胜率和波动用 %，差值和超额用百分点。胜率为净收益严格大于零的比例，盈亏比为平均盈利除以平均亏损绝对值。MFE、MAE 是逐笔相对入场价的最有利和最不利盘中变动再取均值。按原定义，超额为同方向同区间毛收益差，假定两边交易成本相同。空白用 — 表示，少于 30 笔只供描述。

## 1. 八折滚动验证

沿用 24 个月历史、3 个月测试、每 3 个月前滚。表中为原日历边界，非交易日顺延取实际信号。事件和到期都须在本折，跨界不带入下一折。末折 2026-09-13 为周日，实际从 09-14 开始。每行已核对原折的成熟数、均值、中位数和胜率。""")
    add(
        table(
            "折 起始 结束 日 N 净均 中位 胜率 盈亏比 MFE MAE 超SPY 超QQQ 超行业",
            (
                [
                    i + 1,
                    w["start"],
                    w["end"],
                    h,
                    *core(w["stats"]),
                    *[f(w["stats"]["excess"][b]) for b in ("SPY", "QQQ", "sector")],
                ]
                for i in range(8)
                for h, r in results.items()
                for w in [r["folds"][i]]
            ),
        )
    )
    add(
        """第 1、8 折的 3、5、10 日均值均为负，中间六折均为正。10 日从第 5 折的 +6.60% 依次回落到 +3.45%、+0.96%、−4.83%。5 日在第 6 折接近零，第 7 折又回升，不能概括成全部期限持续衰退。

下表用事件收益总和选出贡献最大的时期，再算其余事件均值。最高两折按贡献排名，编号见表。全史的两个最高贡献自然季度都是 2025Q2 和 2025Q3。5 日去掉这两季、前五个信号日或前五只股票，符号均反转。10 日仍为正，但幅度明显减小。"""
    )
    add(
        table(
            "日 全史 样本外N 样本外均值 最高两折 去两折后 去两季后 去五日后 去五股后",
            (
                [
                    h,
                    f(r["full"]["picks"]["mean"]),
                    r["oos"]["n"],
                    f(r["oos"]["mean"]),
                    "/".join(r["top_folds"]["top_sum"]),
                    f(r["top_folds"]["without"]),
                    *[f(r["full"][k]["without"]) for k in ("top_quarters", "top_dates", "top_symbols")],
                ]
                for h, r in results.items()
            ),
        )
    )
    add("""### 把末折变化分成市场与相对表现

此前样本要求退出日早于 2026-09-13，按 1、3、5、10 日依次清除 2、8、12、21 笔跨界事件。末折减此前得到差值，分别用 SPY、QQQ、原配置行业 ETF 做匹配。每组两列之和等于差值。每个基准按相同的信号日期及频次加权。""")
    add(
        table(
            "日 此前N 此前均值 末折N 末折均值 差值 差值95%区间 SPY 相对SPY QQQ 相对QQQ 行业 相对行业",
            (
                [
                    h,
                    r["pre"]["picks"]["n"],
                    f(r["pre"]["picks"]["mean"]),
                    r["holdout"]["picks"]["n"],
                    f(r["holdout"]["picks"]["mean"]),
                    f(a["change"]["delta"]),
                    ci(a["change"]["ci95"]),
                    *[
                        f(a["benchmarks"][b][k])
                        for b in ("SPY", "QQQ", "sector")
                        for k in ("matched_change", "excess_change")
                    ],
                ]
                for h, r in results.items()
                for a in [r["attribution"]]
            ),
        )
    )
    add("""## 2. 市场环境

沿用信号日收盘已知的 `indicators.market`。SPY 和 QQQ 同时满足收盘、MA20、MA50 多头排列，双均线斜率为正且行业站上 MA20 比例至少 60% 时判为上升。反向排列、斜率均负且广度至多 40% 判为下降。双指数收复 MA20、短均线上行但长期结构未完全修复且广度至少 50% 的原修复类单列，其余有效日为震荡。行业至少 9 个有效。全史上升、震荡、下降、修复分别为 281、555、69、98 日。

另取 SPY、QQQ 日简单收益等权平均的过去 20 日样本标准差乘 √252，当日数值与截至昨日的 252 日滚动分布比较（至少 200 个有效值）。高于 75 分位为高波，低于 25 分位为低波，其余常态，分别为 240、408、355 日。两轴各自互斥，跨轴不能合计。没有用未来回撤或全期分位数分类。

**下文斜线分隔的四项均依次代表 1、3、5、10 日。**""")
    for key, keys in [("market", ("up", "range", "down", "repair")), ("vol", ("high", "normal", "low"))]:
        add(
            table(
                "时期 环境 成熟数 净均 胜率 盈亏比 超SPY",
                (
                    [
                        title,
                        REGIME[k],
                        *[vector(series, m) for m in ("n", "mean", "win", "ratio")],
                        vector([x["excess"] for x in series], "SPY"),
                    ]
                    for p, title in PERIOD.items()
                    for k in keys
                    for series in [[r[p][key][k] for r in results.values()]]
                ),
            )
        )
    add("""全史修复期 5 日均值 +0.895%、胜率 58.21%，上升期 10 日均值 +2.32%。下降期仅 39 笔，5 日表现较弱。末折 5 日震荡样本 78/85，前折为 63/89，修复从 21 笔降至 0。末折震荡组 10 日均值 −5.58%，低波组 −6.76%。环境依赖有迹可循，但相同标签下也会反转。

下表对每个维度单独分解。结构项为权重变化乘两期均值的中点，组内项为均值变化乘两期权重中点。仅一期存在时将贡献差全归结构项。两项相加还原末折减此前，不跨维度相加。5 日趋势分布变化本身贡献约 +0.50 点，组内表现恶化约 −2.88 点。10 日各维度同样以组内变化为主。""")
    add(
        table(
            "维度 1日结构 1日组内 3日结构 3日组内 5日结构 5日组内 10日结构 10日组内",
            (
                [title, *[f(r["attribution"][k][m]) for r in results.values() for m in ("mix", "within")]]
                for k, title in (
                    ("market", "趋势"),
                    ("vol", "波动"),
                    ("industry", "行业"),
                    ("signal", "信号"),
                    ("bucket", "评分"),
                )
            ),
        )
    )
    add("""## 3. 行业及产业链

以股票配置的唯一主链 `chain` 映射下表，多个主题标签不复制样本。原行业基准仍逐股读取 `sector`，例如光通信对照 XLK，无法隔离全部细分行业敞口。量子计算、数字资产和数字广告留在其他组。归类是诊断口径，未修改配置。""")
    add(table("分组 现有主链", GROUPS.items()))
    add(
        table(
            "行业 时期 成熟数 净均 中位 胜率 超行业",
            (
                [
                    g,
                    title,
                    *[vector(series, m) for m in ("n", "mean", "median", "win")],
                    vector([x["excess"] for x in series], "sector"),
                ]
                for g in GROUPS
                for p, title in PERIOD.items()
                for series in [[r[p]["industry"][g] for r in results.values()]]
            ),
        )
    )
    add("""### 每组对总体净均值的贡献

贡献等于该组事件净收益总和除以该期全部重点事件数。差值以不跨界此前为基准。全史 5 日半导体、其他和云计算及 AI 基础设施贡献较多，软件、能源与电力、工业拖累。10 日全史光通信和半导体贡献突出，末折均反向，软件、航天军工也拖累。网络安全和医药有抵消作用，但末折 10 日分别仅 7 和 12 笔。""")

    def contributions(key, group):
        row = [group]
        for h in (5, 10):
            r = results[h]
            g = r["full"]["industry" if key == "industry" else "pick_signal"][group]
            x = r["attribution"][key]["groups"][group]
            row.extend(
                map(
                    f,
                    [
                        g["mean"] * g["n"] / r["full"]["picks"]["n"],
                        x["before"]["contribution"],
                        x["after"]["contribution"],
                        x["delta"],
                    ],
                )
            )
        return row

    add(
        table(
            "分组 5日全史 5日此前 5日末折 5日差 10日全史 10日此前 10日末折 10日差",
            (
                contributions(key, g)
                for key, keys in (("industry", GROUPS), ("signal", ("A", "B", "C+", "D")))
                for g in keys
            ),
        )
    )

    add("""## 4. 六类信号的方向与有效性

改用全部个股确认日事件，独立于是否入榜。A 强势股回踩，B 普通或平台突破，C 收口后向上或向下扩张，D 动量反转，E 相对强势，F 含破位在内的风险族。C− 和 F 沿用方向 −1，收益为标的毛收益取反再扣费，正值表示跌势验证，不代表可借券。C 中性收口单独展示标的路径，无方向，不进入交易统计。B 突破后回踩的 retest 单列，未重复加入 B 确认。E 可参与评分但不能独立入重点。不同形态可同股同日并存，不能相加作为主样本。""")
    add(
        table(
            "信号 时期 成熟数 净均 胜率 盈亏比 MFE MAE",
            (
                [NAMES[k], title, *[vector(series, m) for m in ("n", "mean", "win", "ratio", "mfe", "mae")]]
                for k in FAMILIES
                for p, title in PERIOD.items()
                for series in [[r[p]["signals"][k] for r in results.values()]]
            ),
        )
    )
    add(
        table(
            "子类 时期 成熟数 净均 胜率",
            (
                [k, title, *[vector(series, m) for m in ("n", "mean", "win")]]
                for k in ("B/platform", "B/breakout", "B/retest", "C/squeeze", "F/break20", "F/break50")
                for p, title in PERIOD.items()
                for series in [[r[p]["subtypes"][k] for r in results.values()]]
            ),
        )
    )
    add("""C/squeeze 一行展示收口时观察标的扣模拟费用后的路径。JSON 按家族加子类区分 D/reversal 和 F/reversal，提供全部子类与各折确认统计。

### 全史各环境确认信号净均值

以下只列 5、10 日。各期限的样本数、胜率、盈亏比、MFE、MAE、成本与末折交叉表见 JSON 的 `signals_by_market` 和 `signals_by_vol`。""")
    add(
        table(
            "环境 日 A B C+ C− D E F",
            (
                [title, h, *[f(results[h]["full"][axis][k][s]["mean"]) for s in FAMILIES]]
                for k, title in REGIME.items()
                for axis in [
                    "signals_by_market" if k in ("up", "range", "down", "repair") else "signals_by_vol"
                ]
                for h in (5, 10)
            ),
        )
    )
    add("""A、E 在四种趋势下 5 日和 10 日全史均值均正，跨环境相对稳定，但两者末折均亏损。A 的 5 日仅 4 折为正，E 的 10 日为 6 折。B 全史表现较好，下降期偏弱，末折普通突破弱于平台突破，突破后回踩也没有提供保护。C+ 末折仅 15 笔成熟 10 日事件，D 在震荡期偏弱。F 的 10 日仅末折为正，C− 全史与末折均偏弱。

原重点名单的 B 类 10 日从此前 +2.64% 变为 −6.38%，占比从 57.4% 降至 42.3%。其拖累来自同组收益下降。A 的 5 日全确认均值 +0.97%，首次重点仅 +0.14%。入榜日期可能迟于确认日期，且有名单约束，二者差异不能视为评分的单独因果效果。

## 5. 评分筛选力与追涨

使用 A、B、C+、D 确认当日各形态原始机会分 `points`。原重点门槛为 80，仅用重点会截去低分组，因此低于 60 分也保留。区间以原始值左闭右开，最高档含 100。""")
    add(
        table(
            "时期 分段 成熟数 净均 胜率",
            (
                [title, k, *[vector(series, m) for m in ("n", "mean", "win")]]
                for p, title in PERIOD.items()
                for k in BANDS
                for series in [[r[p]["scores"]["bins"][k] for r in results.values()]]
            ),
        )
    )
    add(
        """下表为 ≥80 分减 <80 分的平均净收益差，方括号为按信号日聚类并考虑序列相关的 95% 区间。分组区间未做多重校正。"""
    )

    def contrasts():
        for title, h, x in periods():
            s = x["scores"]
            yield [
                title,
                h,
                s["high"]["n"],
                f(s["high"]["mean"]),
                s["ordinary"]["n"],
                f(s["ordinary"]["mean"]),
                f(s["contrast"]["delta"]),
                ci(s["contrast"]["ci95"]),
            ]

    add(table("时期 日 高分N 高分均值 普通N 普通均值 差值 区间", contrasts()))
    add(
        table(
            "全史环境 1日差 3日差 5日差 10日差 5日区间 10日区间",
            (
                [title, *[f(x["delta"]) for x in contrasts], *[ci(x["ci95"]) for x in contrasts[2:]]]
                for k, title in REGIME.items()
                for axis in [
                    "scores_by_market" if k in ("up", "range", "down", "repair") else "scores_by_vol"
                ]
                for contrasts in [[r["full"][axis][k]["contrast"] for r in results.values()]]
            ),
        )
    )
    add("""收益不随分数单调上升。全史 5 日 70 档好于 90 档，10 日 70 档好于 80 和 90 档。高分与普通组的全史差值四个区间均跨零。上升时 5 日差为正，震荡、修复和高波时为负。下降时 10 日差虽大，普通组只有 26 笔。单独看末折首次重点，90 档 10 日 −5.58%，80 档 −3.40%，高分没有防住损失。

以确认日收盘相对 MA20 的偏离和原远离规则（高出冻结线超过 1.5 倍冻结 ATR）检查延伸。以下均为 5 日成熟样本，跳空是次日开盘相对信号日收盘。""")
    add(
        table(
            "时期 分数 N 偏离MA20 远离数 远离均值 未远离均值 跳空 MAE",
            (
                [
                    title,
                    k,
                    x["n"],
                    f(x["above_ma20"]),
                    x["away_n"],
                    *[f(x[v]) for v in ("away_mean", "near_mean", "gap", "mae")],
                ]
                for p, title in PERIOD.items()
                for k in BANDS[1:]
                for x in [results[5][p]["scores"]["bins"][k]]
            ),
        )
    )
    add("""全史 90 档平均高于 MA20 约 13.23%，但触发原远离条件的只有 95/2,054 笔，低于 80 档的 486/1,230。评分本身奖励位置合适，距均线较远和距触发线较远不能混用。末折 90 档远离组只有 5 笔，未远离组也为负。现有数据无法把高分失效单独归因于追涨。

## 6. 持有期限、隔夜跳空与成本

收盘起算一列仅用于拆分，不假设能在信号形成前成交。入场差为次开毛收益减收盘起算毛收益，与开盘跳空因分母不同略有差别。同批均值只保留四个期限均成熟的相同 ID（全史 1,165，末折 78）。""")
    add(
        table(
            "时期 日 N 净均 中位 胜率 盈亏比 MFE MAE 同批均值 收盘起算 跳空 入场差 次开毛",
            (
                [
                    title,
                    h,
                    *core(s),
                    f(x["common"]["mean"]),
                    *[f(s[k]) for k in ("raw", "gap", "gap_impact", "gross")],
                ]
                for title, h, x in periods()
                for s in [x["picks"]]
            ),
        )
    )
    add("""全史 10 日的净均值、胜率和盈亏比最高，但 MAE 也最大。末折 1 日均值与胜率最高，3 日盈亏比最高。固定同批 78 笔后，均值仍由 +0.218% 逐步降至 −4.826%。全史 5 日次开入场比信号收盘少 0.181 点，末折次开反而多 0.080 点，隔夜跳空解释不了末折亏损。

### 每边滑点敏感性

每格按 **5 / 10 / 20 bp** 排列，佣金每边 1 bp 固定。假设统一线性成本，往返合计 12、22、42 bp。全史 1 日提高到 10 bp 即转负，3、5 日在 20 bp 转负。末折 5、10 日未扣费已为负。""")
    add(
        table(
            "时期 组别 1日 3日 5日 10日",
            (
                [title, label, *[" / ".join(f(s["slip"][k]) for k in ("5", "10", "20")) for s in series]]
                for p, title in PERIOD.items()
                for k, label in {"picks": "首次重点", **NAMES}.items()
                for series in [
                    [r[p]["picks"] if k == "picks" else r[p]["signals"][k] for r in results.values()]
                ]
            ),
        )
    )
    add("""### 受资金约束的模拟组合

各期各期限独立从现金 1 开始，盘前只使用已冻结的首次重点和榜单次序。次日开盘按当时净值的 10% 为单次上限，允许碎股，现金不足缩单，最多 10 只，无杠杆，同股不加仓。先开盘下单，后到期收盘卖出，不预用当晚回款。事先固定截止日，按交易日历跳过到期越界的订单，不按未来回报选股。无可用开盘价不成交，持仓缺价中止。按买卖实际金额各收 6 bp，空闲现金收益为零，使用率按每日开盘交易后市值占比平均，回撤按日终净值计算。""")
    add(
        table(
            "时期 日 成交 同股跳过 容量跳过 越界 峰值只数 使用率 累计净收益 最大回撤",
            (
                [
                    title,
                    h,
                    *[s["orders"].get(k, 0) for k in ("filled", "duplicate", "capacity", "boundary")],
                    s["peak_positions"],
                    *[f(s[k]) for k in ("utilization", "total", "drawdown")],
                ]
                for title, h, x in periods()
                for s in [x["portfolio"]]
            ),
        )
    )
    add(
        """全史 10 日组合仅成交 597 笔，最大回撤 32.87%。末折 50 笔组合累计 −21.67%，最大回撤 30.97%。区间长短不同，以上均为非年化模拟，不能把逐笔均值相加当作组合回报。未模拟部分成交、冲击随成交额变化、税费和融资融券约束。"""
    )

    add("""## 7. 统计可靠性与数据审计

把同日全部事件的净收益减总均值后求和，再除以总笔数，得到日影响序列。无信号交易日保留零值。使用 Bartlett 权重的 Newey–West 协方差，滞后 20 个交易日，区间为估计值 ±1.96 个标准误。差值使用两个日影响序列之差。另在各自期间内以 10 个交易日为一个循环移动区块，有放回抽取并截至原期长，保留同日所有事件，按总收益除以总笔数重新估计。固定种子 20261215，5,000 次，取 2.5% 和 97.5% 分位。

持有交集定义为至少共用一个交易日，重叠相关为每对事件按两种顺序对称展开后的净收益 Pearson 相关，仅用于描述。""")
    add(
        table(
            "时期 日 笔数 信号日 股票 单股最多 重叠对 同股重叠对 重叠相关 HAC95% 区块95%",
            (
                [
                    title,
                    h,
                    x["picks"]["n"],
                    x["picks"]["dates"],
                    *[
                        z[k]
                        for k in ("symbols", "max_per_symbol", "overlapping_pairs", "same_symbol_overlap")
                    ],
                    f(z["pair_correlation"]),
                    ci(x["picks"]["ci95"]),
                    ci(x["bootstrap"]["ci95"]),
                ]
                for title, h, x in periods()
                for z in [x["dependence"]]
            ),
        )
    )
    add("""- **均值与差值有别。** 全史各期限 HAC 区间均跨零。末折 5 日 HAC 区间约 [−4.20, +0.35]，10 日约 [−8.57, −1.08]。后者区块区间 [−9.13, +0.48] 跨零，全史 10 日的区块下界又略高于零。10 日末折减此前的 HAC 区间 [−10.96, −2.74] 显示明显下降，但仅 40 个末折信号日，方法敏感，不能断言长期期望已转负。JSON 另列 10、20、40 日滞后敏感性。
- **重复检验。** 行业、信号、打分、波动和多个期限同时比较，单项 95% 区间不保证整体覆盖率。重叠对也不独立，长期同股相关未必在 20 日内消失。所有切片只作探索，下一轮应预先登记主指标和检验族，控制错误发现率并用新样本验证。即使均值显著，仍需考虑容量、回撤与成交成本。
- **固定池。** 90 股、40 ETF 使用事后固定名单和现有标签。缺少历史退市和当时未入选证券，存在幸存者偏差与主题选择偏差，不能估计全市场可交易收益。按上市日屏蔽旧主体可阻止错接，无法消除选池偏差。
- **行情与复权。** 原回测沿用 Yahoo 拆股调整 OHLC，不二次乘拆股比例，不计现金红利再投资，基准同口径。159,016 条缓存中屏蔽 930 条旧主体记录，余 158,086 条，29 条拆股、1,611 条分红。拆股当日收盘相对前收最大绝对变幅约 16.05%，调整因子非正或非有限为零。该检查无法证明供应商无历史修订。分红密集行业对价格收益口径较敏感。
- **缺失与停牌。** 对齐 1,255 日后，3,417 个缺口为上市前。合并股票池停牌元数据复核 NBIS 的 717 个空档，665 个在登记停牌期，52 个早期缺口仍待核，未前填或拼接 YNDX。缓存零量记录为零。首次重点无缺失或无法成交，1、3、5 日各 3 笔未到期，10 日 10 笔未到期。其余事件状态见 JSON 的 `status`，全期口径不将待到期标作亏损。

## 8. 保留范围与下一版优先级

保留 A 作回踩跟踪、E 作相对强势背景，B 平台与普通突破分开观察。C 收口只作候选，方向确认后再评估。对普通突破、突破后回踩、C 方向交易与 D 反转尤其谨慎。F 保留为风险提醒，末折的正向验证不足以建立独立做空策略。修复期 5 日和上升期 10 日表现相对较好，震荡状态内部差异大。当前版本适合研究和人工复核，不宜直接作为短线下单系统。

1. **优先核查集中风险。** 预登记行业、相关股票簇与同期持仓上限的对照实验，单独跟踪光通信与半导体内 B 的共同回撤，用组合回撤与资金使用率验收。
2. **跟踪确认到入榜的损耗。** 同一 ID 配对记录首次确认、首次入榜、位置偏离、开盘跳空及随后路径，分环境检验评分增量，保留当前规则作固定对照。
3. **建立下一批独立验证。** 保存逐日历史成分、退市和公司行动版本，前向记录开盘成交与可实现成本。预先确定主期限、区块和多重检验方法，封存新窗口后再评估。

## 9. 复现与验收

在仓库根目录使用 Python 3.12。原始价格和事件档案保留在研究机。已提交的统计 JSON 可独立重建报告并运行离线测试。文本解读与本次 JSON 指纹绑定，数据变化时要求重新审阅。""")
    add("""```bash
python -m pip install -r requirements-us-technical.txt -r requirements.txt
python -m unittest discover -s tests -v
python -m unittest discover -s tests_technical -v
python -m src_us_technical.diagnostic_report
```

持有原始归档时执行下列离线复算。脚本校验原配置、价格指纹、决策日期和名单，使用原 `research.evaluate` 从冻结事件和行情重算路径，核对四期限原全史、留出与八折统计。不会覆盖原始回测。

```bash
python -m src_us_technical.diagnostics --store data/us_technical
python -m src_us_technical.diagnostic_report
git diff --exit-code -- data/us_technical/backtest_diagnostics.json docs/us-technical-backtest-diagnostics.md
```

无旧归档时可在隔离目录重新采集，供应商修订或缺失可能导致价格版本不同。此时脚本拒绝把新版当作原结果，须使用原缓存。只重建报告不等于从原始行情重算。

```bash
python -m src_us_technical.main --backtest --date 2026-12-11 --refresh --store output/rebuild
python -m src_us_technical.diagnostics --store output/rebuild --output output/rebuilt.json
python -m src_us_technical.diagnostic_report --input output/rebuilt.json --output output/rebuilt.md
```

原 85 项资金复盘及 45 项雷达测试保留，新增 13 项诊断测试，涵盖未来追加不变性、边界清除、费用、方向、分组、贡献守恒、相关性、置信区间、组合现金与归档一致性。合计 143 项。测试结果和运行记录见 [PR #3](https://github.com/yu846276291-ux/big-rabbit/pull/3)。""")
    return "\n\n".join(sections) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "data/us_technical/backtest_diagnostics.json")
    parser.add_argument("--output", type=Path, default=ROOT / "docs/us-technical-backtest-diagnostics.md")
    args = parser.parse_args()
    write(args.output, render(json.loads(args.input.read_bytes())))
