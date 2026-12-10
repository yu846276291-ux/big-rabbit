"""Append report blocks using the same archive date and Markdown/HTML renderer as the legacy report."""

import json
from equity_quality import SINA, verification_gate

from equity_sources import INDEX
from equity_store import quality_path


def fmt(value, digits=2):
    return "暂缺" if value is None else f"{value:.{digits}f}"


def blocks(root, day, *, issue=None, on_problem=None, unavailable=False):
    path = root / "data/a_share_analysis" / f"{day}.json"
    quality = quality_path(root, day)
    if not path.exists() and not quality.exists() and not issue and not on_problem:
        return []

    issues = [issue] if issue else []

    def problem(message):
        issues.append(message)
        if on_problem:
            on_problem(message)

    def load(p, label):
        if unavailable:
            return {}
        try:
            value = json.loads(p.read_bytes())
            if value["date"] != day:
                raise ValueError("日期不符")
            return value
        except (KeyError, ValueError, OSError) as exc:
            problem(f"{day} {label}待补采（{type(exc).__name__}）")
            return {}

    d, q = load(path, "产业链分析"), load(quality, "逐股质量记录")
    if q.get("status") == "failed":
        problem("；".join(q["failures"]))
        q = {}
    if d and q and d["source_window"].get(day) != q["archive_sha256"]:
        problem("数据质量与产业链分析的行情版本不符，待重算")
        d = {}
    if on_problem and d and (not d.get("chains") or any(not r["complete"] for r in d["chains"])):
        problem("产业链成分或行情样本不完整")
    issue = "；".join(issues)
    out = []

    def heading(s):
        out.append(("h2", s))

    def table(headers, rows):
        out.append(("table", (headers, rows)))

    heading("7. 市场广度与风格")
    if issue:
        out.append(("p", "逐股附录待补采 · " + issue))
    s = d.get("style", {})
    if s:
        table(
            ["客观行情 · 指数", "代码", "收盘", "涨跌幅 %"],
            [
                [
                    name,
                    k,
                    fmt((s["indices"].get(k) or {}).get("close")),
                    fmt((s["indices"].get(k) or {}).get("pct_chg")),
                ]
                for k, name in INDEX.items()
            ],
        )
        table(
            ["计算指标", "数值", "有效样本"],
            [
                ["上涨占比 %", fmt(s["advancing_pct"]), s["active"]],
                ["收益中位数 %", fmt(s["median_pct"]), s["active"]],
                ["收益总体标准差 %", fmt(s["dispersion_pct"]), s["active"]],
            ]
            + [
                [f"站上 {n} 日均线 %", fmt(s[f"above_ma{n}"]["pct"]), s[f"above_ma{n}"]["n"]]
                for n in (20, 60)
            ]
            + [
                [f"{n} 日新{label}", fmt(s[f"{key}{n}"]["count"], 0), s[f"{key}{n}"]["n"]]
                for key, label in (("high", "高"), ("low", "低"))
                for n in (20, 60)
            ],
        )
        table(
            ["指数相对表现", "收益差 pp"],
            [[INDEX[p[:6]] + " − " + INDEX[p[-6:]], fmt(v)] for p, v in s["spreads_pp"].items()],
        )
        out.append(("p", "规则判断 · " + "；".join(s["signals"]) + "。指数收益差仅衡量相对表现。"))
    else:
        out.append(("p", "逐股分析待补采。"))
    heading("8. 自定义产业链排名")
    chains = d.get("chains", [])
    ordered = sorted(chains, key=lambda r: (not r["complete"], -(r["return_pct"] or 0), r["id"]))
    table(
        [
            "产业链（按日收益）",
            "有效/预期",
            "日收益 %",
            "核心 %",
            "扩展 %",
            "上涨占比 %",
            "成交额 亿元",
            "较前5日均额 %",
            "较前20日均额 %",
            "相对沪深300 pp",
            "相对中证1000 pp",
        ],
        [
            [
                r["name"],
                f"{r['valid']}/{r['expected']}",
                fmt(r["return_pct"]),
                fmt(r["core"]),
                fmt(r["extended"]),
                fmt(r["breadth"]),
                fmt(r["amount"] / 1e8 if r["amount"] is not None else None),
                fmt(r["amount_change5"]),
                fmt(r["amount_change20"]),
                fmt(r["excess_hs300"]),
                fmt(r["excess_zz1000"]),
            ]
            for r in ordered
        ],
    )
    heading("9. 产业链持续性")
    out.append(
        (
            "p",
            "模型推断 · 同因子组内使用并列平均百分位。成交额衡量参与规模；评分和状态为固定权重的研究指标。",
        )
    )
    for group in sorted({r["factor_group"] for r in chains}):
        subset = sorted(
            (r for r in chains if r["factor_group"] == group),
            key=lambda r: (r["score"] is None, -(r["score"] or 0), r["id"]),
        )
        out.append(("h3", "可比因子组 · " + (group or "暂无因子")))
        table(
            ["产业链", "5日领先频率", "10日领先频率", "组内评分", "评分资格", "趋势状态"],
            [
                [
                    r["name"],
                    fmt(r["lead5"]),
                    fmt(r["lead10"]),
                    fmt(r["score"]),
                    r["score_status"],
                    r["state"],
                ]
                for r in subset
            ],
        )
    heading("10. 个股异动")
    table(
        ["条件", "数量 / 可检验样本", "成交额前十（涨跌幅 % / RVOL）"],
        [
            [
                name,
                fmt(x["count"], 0) + " / " + fmt(x.get("eligible"), 0),
                "、".join(
                    f"{r['code']} {r['name']}（{fmt(r['pct'])} / {fmt(r['rvol'])}）" for r in x["top"]
                )
                or "—",
            ]
            for name, x in d.get("alerts", {}).items()
        ],
    )
    heading("11. 数据质量")
    if q:
        v = q["verification"]
        gate = verification_gate(v)

        def pct(x):
            return fmt(100 * x if x is not None else None)

        table(
            ["项目", "结果"],
            [
                [
                    "沪深北有成交报价 / 应有报价",
                    f"{q['active']}/{q['expected_active']}（{pct(q['quote_coverage'])}%）",
                ],
                ["有成交 / 当日全名录", f"{q['active']}/{q['universe_count']}"],
                ["无成交记录", str(len(q["no_trade"]))],
                ["指数 / 预期", f"{q['indices_known']}/{len(INDEX)}"],
                ["申万行业覆盖", pct(q["industry_coverage"]) + "%"],
                ["同花顺概念覆盖", pct(q["concept_coverage"]) + "%"],
                [
                    "自定义产业链有效成员（含重叠）",
                    f"{sum(r['valid'] for r in chains)}/{sum(r['expected'] for r in chains)}",
                ],
                ["独立核验来源", v["source"]],
                ["独立读取股票数 / 计划", f"{gate['observed']}/{gate['target']}"],
                ["可比股票通过数 / 可比股票数", f"{gate['passed']}/{gate['compared']}"],
                ["可比字段通过数 / 可比字段数", f"{gate['passed_fields']}/{gate['fields']}"],
                ["四字段完整通过数 / 计划", f"{gate['full']}/{gate['target']}"],
                ["换手率有值", str(q.get("turnover_known", "暂缺"))],
                ["核验时间", v["collected_at"]],
                ["原始归档 SHA256", q["archive_sha256"]],
            ],
        )
        pending = [INDEX[k] for k in INDEX if not s.get("indices", {}).get(k)]
        if SINA in v["source"]:
            out.append(("p", "新浪历史日线不提供成交额，该字段不参与新浪可比字段统计。"))
        if gate["details"]:
            table(["实际超差明细（独立读数减主行情）"], [[s] for s in gate["details"]])
        pending += list(dict.fromkeys(q["failures"] + gate["reasons"]))
        if gate["observed"] < gate["target"]:
            pending.append(f"独立读数缺少 {gate['target'] - gate['observed']} 只")
        if q["concept_coverage"] is None:
            pending.append("当日旧版概念归档暂缺")
        elif q["concept_coverage"] < 1:
            missing = q["concept_expected"] - round(q["concept_coverage"] * q["concept_expected"])
            pending.append(f"概念缺失 {missing}/{q['concept_expected']}")
        if q["industry_known"] < q["universe_count"]:
            pending.append(f"行业未匹配 {q['universe_count'] - q['industry_known']} 只")
        if issue:
            pending.append(issue)
        out.append(("p", "待补与差异 · " + ("；".join(pending) or ("见实际超差明细" if gate["details"] else "无"))))
    else:
        out.append(("p", issue or "独立质量记录待补采。"))
    return out
