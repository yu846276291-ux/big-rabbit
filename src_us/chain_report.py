"""V2 blocks shared by the Markdown report and HTML email."""

from copy import deepcopy
from datetime import date

from .analytics import apply_rank_window, score_composites
from .archive import frequency_sessions
from .settings import settings

FACTOR_NAMES = {
    "excess3": "3日相对 QQQ 收益",
    "excess5": "5日相对 QQQ 收益",
    "excess10": "10日相对 QQQ 收益",
    "excess20": "20日相对 QQQ 收益",
    "breadth": "成分股上涨占比",
    "activity": "成交额活跃度",
    "core_return": "核心代表股平均日收益",
    "lead_frequency": "近5日前四/后四净频率",
}


def sample_name(row):
    labels = []
    if row["expected"] == 1:
        labels.append("单股代理")
    if row["valid"] < 3:
        labels.append("小样本观察")
    if row["quality_status"] != "complete":
        labels.append("样本不完整")
    return row["name"] + ("（" + "、".join(labels) + "）" if labels else "")


def sections(history, fmt):
    d = history[-1]
    chains = d["industry_chains"]
    by_id = {r["id"]: r["name"] for r in chains}
    blocks = []

    def table(title, headers, rows):
        rows = list(rows)
        blocks.append(("h3", title))
        blocks.append(("table", (headers, rows)) if rows else ("p", "无符合条件的记录。"))

    def heading(title):
        blocks.append(("h2", title))

    heading("风险与跨市场相对表现")
    risk = d["risk"]
    units = {
        "UST2": ("财政部 2 年收益率", "%"),
        "UST10": ("财政部 10 年收益率", "%"),
        "10y_2y_bp": ("财政部 10Y−2Y", "bp"),
        "vix_5d_points": ("VIX 五日变化", "点"),
        "GC=F": ("COMEX 黄金连续期货", "美元/盎司"),
        "CL=F": ("WTI 原油连续期货", "美元/桶"),
        "GC=F_pct1": ("黄金期货日涨跌", "%"),
        "CL=F_pct1": ("WTI 期货日涨跌", "%"),
    }
    table(
        "同日观测",
        ["指标", "值", "单位"],
        [(units.get(k, (k, "百分点"))[0], fmt(v), units.get(k, (k, "百分点"))[1]) for k, v in risk.items()],
    )
    heading("自定义产业链趋势")
    weights = d.get("score_weights")
    if weights is None:
        # Direct callers may still supply a legacy in-memory snapshot.
        cfg = settings()
        weights = cfg["weights"]
        chains = deepcopy(chains)
        if any("score_eligible" not in r for r in chains):
            past = {v["date"]: v.get("industry_chains", []) for v in history}
            sessions = frequency_sessions(date.fromisoformat(d["date"]))
            apply_rank_window(chains, [past.get(str(day), []) for day in sessions])
        score_composites(chains, weights)
    if "source_archive_sha256_lf" in d:
        blocks.append(("p", f"本期评分取自 data/us_recalculated/{d['date']}.json，行情取自同日原始归档。"))
    blocks.append(
        (
            "p",
            "前四/后四净频率只比较当天成分完整且有效股至少 3 只的产业链。"
            "合格产业链至少 8 条时，按日涨幅取前四和后四，边界含并列。"
            "前四记 +1、后四记 −1，同时入两榜则相抵。连续五个交易日信号齐全才取均值。",
        )
    )
    if d.get("lead_frequency_window"):
        table(
            "五个交易日的产业链日排名",
            ["交易日", "合格数", "涨幅前四（含并列）", "涨幅后四（含并列）"],
            [
                [
                    v["date"],
                    v["eligible_count"],
                    "、".join(by_id.get(k, k) for k in v["top"]) or "暂缺",
                    "、".join(by_id.get(k, k) for k in v["bottom"]) or "暂缺",
                ]
                for v in d["lead_frequency_window"]
            ],
        )
    blocks.append(
        (
            "p",
            "日收益取有效成员等权均值，多日收益按每日再平衡复利。综合评分要求当日成分完整且至少有 3 只有效股票。",
        )
    )
    blocks.append(
        (
            "p",
            "只在可用因子集合完全相同的合格产业链之间计算各因子的百分位。"
            "同值取平均并列名次（mid-rank）。百分位 = 100 ×（平均名次 − 1）÷（同组数量 − 1），名次从低到高计。"
            "综合评分为各百分位按配置权重的加权均值，范围 0–100。缺失因子时，仅使用可用因子，"
            "实际权重 = 配置权重 ÷ 可用权重之和，标注暂定评分。不同组的分数不直接比较。",
        )
    )
    table(
        "评分因子与配置权重",
        ["因子", "权重"],
        [[name, f"{weights[k]:g}%"] for k, name in FACTOR_NAMES.items()],
    )
    excess_weight = sum(weights[f"excess{n}"] for n in (3, 5, 10, 20))
    blocks.append(
        (
            "p",
            f"相对 QQQ 的多周期收益合计权重 {excess_weight:g}%。评分是未经历史回测验证的启发式相对强弱指标，不代表上涨概率，也不代表未来预期收益率。",
        )
    )
    headers = [
        "产业链",
        "有效/全数",
        "日 %",
        "3日 %",
        "5日 %",
        "10日 %",
        "20日 %",
        "5日相对 QQQ pp",
        "上涨占比 %",
        "成交额 亿美元",
        "成交活跃倍数",
        "5日净频率",
        "评分",
        "状态",
    ]

    def market_row(r, score_text):
        return [
            sample_name(r),
            f"{r['valid']}/{r['expected']}",
            *[fmt(r[f"pct{n}"]) for n in (1, 3, 5, 10, 20)],
            fmt(r["relative_qqq_5d"]),
            fmt(r["breadth"]),
            fmt(r["amount"]),
            fmt(r["activity"]),
            fmt(r["lead_frequency"]) if r["lead_frequency"] is not None else "—",
            score_text,
            r["state"],
        ]

    ranked = [r for r in chains if r["score"] is not None]
    for group in sorted({r["score_group"] for r in ranked}):
        rows = sorted(
            (r for r in ranked if r["score_group"] == group), key=lambda r: (-r["score"], r["id"])
        )
        keys = [k for k in FACTOR_NAMES if k in rows[0]["score_inputs"]]
        weight = sum(weights[k] for k in keys)
        title = "正式综合排名"
        if rows[0]["provisional"]:
            title += "（暂定评分）"
        table(
            title + " · " + "、".join(FACTOR_NAMES[k] for k in keys),
            headers,
            [market_row(r, fmt(r["score"], 1)) for r in rows],
        )
        if rows[0]["provisional"]:
            effective = "、".join(f"{FACTOR_NAMES[k]} {100 * weights[k] / weight:.2f}%" for k in keys)
            blocks.append(("p", f"该组可用配置权重合计 {weight:g}%，归一化后为{effective}。"))
    observed = [r for r in chains if r["score"] is None]
    if observed:
        reasons = {
            "small_sample": "暂不评分",
            "incomplete_sample": "暂不评分",
            "no_factors": "无可用因子",
            "insufficient_peer_group": "同组不足两条，暂不评分",
        }
        table(
            "观察区 · 小样本、不完整或缺少可比同组",
            headers,
            [market_row(r, reasons[r["score_exclusion_reason"]]) for r in observed],
        )
    for state in (
        "持续强势主线",
        "趋势加速",
        "新启动方向",
        "高位分歧",
        "缩量调整",
        "超跌反弹",
        "持续退潮",
        "震荡或轮动",
        "样本不足",
    ):
        names = [sample_name(r) for r in chains if r["state"] == state]
        if names:
            blocks.append(("p", state + " · " + "、".join(names)))
    heading("核心代表股")
    core = {s for r in chains for s in r["core"]}
    rows = []
    for s in sorted(core):
        r = d["stocks"].get(s, {})
        memberships = [c["name"] for c in chains if s in c["core"]]
        rows.append(
            [
                s,
                "、".join(memberships),
                fmt(r.get("close")),
                *[fmt(r.get(f"pct{n}")) for n in (1, 3, 5, 10, 20)],
                fmt(r.get("amount")),
                fmt(r.get("rvol20")),
            ]
        )
    table(
        "核心股逐只行情",
        [
            "代码",
            "核心归属",
            "收盘 $",
            "日 %",
            "3日 %",
            "5日 %",
            "10日 %",
            "20日 %",
            "成交额 亿美元",
            "RVOL20",
        ],
        rows,
    )
    heading("产业链内部强弱对比")
    table(
        "左侧减右侧",
        [
            "产业链对",
            "日 pp",
            "5日 pp",
            "10日 pp",
            "20日 pp",
            "相对QQQ日差 pp",
            "活跃倍数差",
            "较前日排序反转",
        ],
        [
            [
                by_id[r["left"]] + " / " + by_id[r["right"]],
                *[fmt(r[f"spread{n}"]) for n in (1, 5, 10, 20)],
                fmt(r["excess_spread1"]),
                fmt(r["activity_gap"]),
                {True: "是", False: "否", None: "暂缺或持平"}[r["reversal"]],
            ]
            for r in d["comparisons"]
        ],
    )
    heading("价格与量能异动")
    for k, title in (
        ("volume_up", "放量强势股"),
        ("volume_down", "放量大跌警示股"),
        ("turnover_down", "高成交额大跌股"),
        ("contrarian", "逆势强势"),
        ("distribution", "高位分歧警示"),
    ):
        for kind in ("stock", "chain") if k in ("contrarian", "distribution") else ("stock",):
            picks = [r for r in d["alerts"][k] if r["type"] == kind]
            table(
                f"{title} · {'产业链' if kind == 'chain' else '个股'}（{len(picks)} 项，最多列 10 项）",
                ["标的", "日涨跌 %", "成交额 亿美元", "活跃倍数", "达到放量阈值"],
                [
                    [
                        by_id.get(r["symbol"], r["symbol"]),
                        fmt(r["pct1"]),
                        fmt(r["amount"]),
                        fmt(r["rvol"]),
                        {True: "是", False: "否", None: "暂缺"}[r["amplified"]],
                    ]
                    for r in picks[:10]
                ],
            )
    heading("市场宽度与成交活跃度历史")
    rows = []
    for day in history[-5:]:
        stocks = list(day.get("stocks", {}).values())
        changes = [r["pct1"] for r in stocks if r["pct1"] is not None]
        amount = sum(r["amount"] for r in stocks) if stocks else None
        rows.append(
            [
                day["date"],
                fmt(day["breadth_pp"]),
                len(changes),
                fmt(sum(x > 0 for x in changes) * 100 / len(changes) if changes else None),
                fmt(amount),
            ]
        )
    table(
        "近五个归档交易日",
        ["日期", "RSP−SPY pp", "有效涨跌样本", "上涨占比 %", "去重股票成交额 亿美元"],
        rows,
    )
    q = d["quality_checks"]
    heading("数据缺失与计算口径")
    table(
        "待补及样本限制",
        ["项目", "数量", "标识"],
        [
            (k, len(v), "、".join(v) or "—")
            for k, v in [
                ("缺当日股票报价", d["stock_missing"]),
                ("缺前收盘", q["no_prior_close"]),
                ("历史不足", q["short_history"]),
                ("GICS 待核", q["unverified_gics"]),
                ("缺主题ETF", q["theme_missing"]),
                ("缺宏观", q["macro_missing"]),
                ("缺风险字段", q["risk_missing"]),
                ("不完整产业链", q["partial_chains"]),
            ]
        ],
    )
    blocks.append(
        (
            "p",
            "成交额以收盘价乘成交量估计，衡量参与规模。产业链有重叠，各链成交额不能跨链相加。个股 RVOL 为当日股数除以前 20 个交易日均量；产业链活跃度为同篮子成交额与此前 20 日均值之比。美债曲线两端均取美国财政部同日值，缺测保留空值。历史使用采集时成分，存在幸存者偏差。",
        )
    )
    return blocks
