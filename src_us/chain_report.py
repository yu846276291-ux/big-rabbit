"""V2 blocks shared by the Markdown report and HTML email."""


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
    blocks.append(
        (
            "p",
            "日收益为有效成员等权均值。多日按每日再平衡复利，固定当前名单。完整篮子才参与排名。评分按相同可用因子组内比较，0–100 分，属于未经回测的启发式指标。",
        )
    )
    groups = sorted({r["score_group"] for r in chains})
    for group in groups:
        rows = sorted(
            (r for r in chains if r["score_group"] == group),
            key=lambda r: (r["score"] is None, -(r["score"] or 0), r["id"]),
        )
        table(
            "同组综合排名 · " + (group or "无指标"),
            [
                "产业链",
                "有效/全数",
                "日 %",
                "3日 %",
                "5日 %",
                "10日 %",
                "20日 %",
                "上涨占比 %",
                "成交额 亿美元",
                "成交活跃倍数",
                "评分",
                "状态",
            ],
            [
                [
                    r["name"],
                    f"{r['valid']}/{r['expected']}",
                    *[fmt(r[f"pct{n}"]) for n in (1, 3, 5, 10, 20)],
                    fmt(r["breadth"]),
                    fmt(r["amount"]),
                    fmt(r["activity"]),
                    fmt(r["score"], 1),
                    r["state"] + ("（暂定）" if r["provisional"] else ""),
                ]
                for r in rows
            ],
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
        names = [r["name"] for r in chains if r["state"] == state]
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
