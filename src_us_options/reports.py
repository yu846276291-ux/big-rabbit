"""Private reader-facing report. Public Actions output is built independently."""
from collections import Counter

from src_us_options.analysis import table_line
from src_us_options.archive import VERSION

LABELS = {"iv_change": "近30天 IV 变化", "term_inversion": "短期 IV 高于中期",
          "volume_pcr": "成交量 P/C 变化", "core_pcr": "核心 P/C 变化",
          "oi_pcr": "持仓 P/C 变化", "volume_surge": "成交量放大",
          "move_expansion": "跨式成本扩大", "call_concentration": "Call 持仓集中度变化",
          "put_concentration": "Put 持仓集中度变化", "spot_iv_same_direction": "正股与 IV 同向变化"}


def number(x, scale=1, suffix=""):
    return "—" if x is None else f"{x * scale:,.2f}{suffix}"


def vol(x):
    return number(x, 100, "%")


def value(entry, field):
    return entry.get(field, {}).get("value") if entry else None


def temperature(item):
    """A historical position, with no sentiment or direction implied."""
    w = item.get("history", {}).get("iv30", {}).get("60", {})
    p = w.get("percentile")
    level = ("样本不足" if not w or w.get("status") != "ok" else
             "偏高" if p >= 80 else "偏低" if p <= 20 else "中段")
    if w.get("status") == "flat_range":
        level = "区间无变化"
    return {"level": level, **w}


def private_report(quality, items, *, research_status=None, archive_status="unconfigured", errors=None):
    if research_status is None:
        research_status = "ok" if items and all(m.get("status") == "ok" for m in items.values()) else "partial"
    complete = quality["quality_status"] == research_status == "ok"
    ranked = [{"symbol": symbol, "kind": k, **test}
              for symbol, item in items.items() for k, test in item.get("monitor", {}).items()
              if test["direction"]]
    ranked.sort(key=lambda x: -abs(x["score"]))
    return {"schema": VERSION, "us_date": quality["us_date"], "generated_cn": quality["finished_cn"],
            "source": "Alpaca indicative / split SIP", "status": "ok" if complete else "partial",
            "quality_status": quality["quality_status"], "research_status": research_status,
            "archive_status": archive_status, "complete": complete,
            "archive_complete": complete and archive_status == "saved", "errors": errors or {},
            "timing": quality["timing_status"], "mode": quality["session"],
            "units": {"iv_rv": "annual_fraction", "move_pct": "percent", "distance": "USD",
                      "changes": "absolute_difference", "dte": "calendar_days", "zone": "America/New_York"},
            "temperature": {s: temperature(items.get(s, {})) for s in ("SPY", "QQQ")},
            "symbols": items, "alerts": ranked}


def markdown(report):
    state = "完整" if report["complete"] else "不完整 · 仅作失败诊断"
    lines = [f"# 美股期权研究日报 · {report['us_date']} · {state}", "",
             (f"美东交易日，生成于北京时间 {report['generated_cn']}。采集质量 {report['quality_status']}，"
             f"计算 {report['research_status']}，归档 {report['archive_status']}，"
             f"时效 {report['timing']}，模式 {report['mode']}。仅限个人研究。"), "",
             "## SPY 与 QQQ 风险温度", "",
             "温度取近30天平值 IV 在最近60个交易日的位置。前20%为偏高，后20%为偏低。"]
    for s, m in report["temperature"].items():
        lines.append(f"- {s}　{m['level']}，分位 {number(m.get('percentile'))}，样本 {m.get('n', 0)}/60。")
    symbols = report["symbols"]
    valid = {s: m for s, m in symbols.items() if "changes" in m}

    def section(title, headers):
        lines.extend(["", "## " + title, "", table_line(headers.split()), "|"+ "---|" * len(headers.split())])

    def add(*cells):
        lines.append(table_line(cells))

    section("平值 IV 与核心加权 IV", "标的 最近 近7天 近14天 近21天 近30天 量加权 OI加权 7减30天")
    for s, item in symbols.items():
        if s not in valid:
            add(s, *([None] * 8))
            continue
        curve = item["iv"]
        add(s, *(vol(value(curve["actual"][k], "iv")) for k in ("nearest", "7", "14", "21", "30")),
            *(vol(value(item["weighted_iv"], k)) for k in ("volume", "oi")),
            vol(value(curve, "short_minus_medium")))
    lines.extend(["", "加权 IV 使用 ±5% 内通过单腿报价检查且有有效权重的样本。缺失项以 — 显示。",
                  "短减中为近7天减近30天 IV。各档实际剩余天数见下表及 JSON。"])
    section("固定期限 IV 与历史位置", "标的 7天 14天 21天 30天 近30天IV变化1/5/10日 20日分位/Rank 样本20/60/120/252")
    for s, item in valid.items():
        h = item["history"]["iv30"]
        fixed = item["iv"]["fixed"]
        add(s, *(vol(value(fixed, k)) + ("*" if fixed[k]["method"] == "total_variance"
                                         and value(fixed, k) is not None else "")
                 for k in ("7", "14", "21", "30")),
            " / ".join(vol(value(item["changes"]["iv30"], k)) for k in ("1", "5", "10")),
            " / ".join(number(h["20"][k]) for k in ("percentile", "rank")),
            " / ".join(str(w["n"]) for w in h.values()))
    lines.extend(["", "星号表示总方差插值。变化为绝对差，历史窗口内样本不足时不计算排名。"])
    section("研究窗口与缺失情况", "标的 指标 20日 60日 120日 252日")
    def window_text(w):
        level = {"full": "完整", "partial": "部分", "insufficient": "不足"}[w["reliability"]]
        if w["status"] == "missing_today":
            level = "当日缺失"
        if w["status"] == "flat_range":
            level += "·极差为零"
        return (f"{number(w['percentile'])}/{number(w['rank'])} · {w['n']}/{w['required']}"
                f" · 缺{w['missing_pct']:g}% · {level}")
    for s, item in valid.items():
        for k, label in (("weighted_volume", "核心量加权"), ("iv30", "近30天"), ("fixed30", "固定30天")):
            windows = item["research_history"][k]
            add(s, label, *(window_text(windows[d]) for d in ("20", "60", "120", "252")))
    lines.extend(["", ("各栏显示分位/Rank、有效数/交易日数、缺失率和可靠性。研究窗口要求至少80%有效且当日有效。"
                  "风险温度仍使用严格窗口，研究分位不替补严格分位。")])
    section("隐含与实际波动率", "标的 RV5 RV10 RV20 RV60 近30天IV减RV20 IV/RV20")
    for s, item in valid.items():
        add(s, *(vol(value(item["rv"], k)) for k in ("5", "10", "20", "60")),
            vol(value(item, "iv30_minus_rv20")), number(value(item, "iv30_over_rv20")))
    section("Put/Call 活跃度", "标的 全量 核心 持仓 全量变化1/5/10/20日 成交量覆盖Call/Put")
    for s, item in valid.items():
        r = item["pcr"]
        v = r["all"]["volume"]
        add(s, number(v["value"]), number(value(r["core"], "volume")), number(value(r["all"], "oi")),
            " / ".join(number(value(item["changes"]["volume_all"], k)) for k in ("1", "5", "10", "20")),
            " / ".join(number(v[k]["coverage_pct"], 1, "%") for k in ("call", "put"))
            + ("（不对称）" if v["asymmetric"] else ""))
    lines.extend(["", "比值限已知样本，分母为 Call 合计。覆盖不对称会影响比较，无法单独推断多空。"])
    section("平值跨式成本及近似区间", "标的 期限 到期日 天数 成本/收盘价 价格区间 报价时差秒 价差%看涨/看跌")
    for s, item in valid.items():
        for k in ("nearest", "7", "14", "30"):
            t = item["iv"]["actual"][k]
            label = "最近" if k == "nearest" else "近" + k + "天"
            if not t:
                add(s, label, *([None] * 6))
                continue
            diag, move = t["diagnosis"], t["move_pct"]
            add(s, label, t["expiry"], t["dte"], number(move["value"], 1, "%"),
                " – ".join(map(number, move["price_range"])) if move["price_range"] else None,
                number(diag["gap_seconds"]), " / ".join(number(diag[k + "_spread_pct"]) for k in ("call", "put")))
    lines.extend(["", ("区间按收盘价上下各一个跨式成本估算。跨式成本、统计标准差和未来实际波动含义不同。"
                  "未经确认的财报事件不标注。")])
    section("主要持仓区域", "标的 OI日期 滞后自然日 方向 合计 覆盖% 前五行权价 最大区域距现价 ±5%/±10%")
    for s, item in valid.items():
        pos = item["positions"].get(item["oi_asof"])
        if not pos:
            add(s, *([None] * 8))
            continue
        for side, q in pos["sides"].items():
            add(s, pos["asof"], pos["lag_days"], side, q["sum"], number(q["coverage_pct"]),
                "、".join(number(row["strike"]) for row in q["top"]) or None,
                number(q["top"][0]["distance"]) if q["top"] else None,
                " / ".join(number(q["within_pct"][w]) for w in ("5", "10")))
    lines.extend(["", "表内采用最新可用 OI 截面，数量仅涵盖当日所查合约。滞后和日期变化会影响比较。"])
    section("异常变化排名", "标的 依据 方向 观测值 中位数 MAD 稳健分数 阈值 样本 质量")
    for row in report["alerts"]:
        add(row["symbol"], LABELS[row["kind"]], "上升" if row["direction"] == "up" else "下降",
            *(f"{row[k]:.5g}" for k in ("observed", "median", "mad", "score", "threshold")),
            row["n"], row["quality"])
    if not report["alerts"]:
        lines.extend(["", "暂无达到阈值且样本充足的异常。历史不足时跳过判定。"])
    section("合约池与历史纳入", "标的 美东合约查询起始 名单 快照 同日报价 收盘附近双边 成交量日线 纳入历史")
    for s, item in valid.items():
        u = item.get("universe", {})
        add(s, u.get("contracts_start_et"), u.get("contracts_n"), u.get("snapshot_n"),
            u.get("same_day_quote_n"), u.get("near_close_n"), u.get("volume_n"),
            "是" if report["complete"] and item.get("history_eligible") else "否")
    lines.extend(["", "跨美东日期的查询与不完整日报不进入月度序列。快照数量不代表可成交报价。"])
    lines.extend(["", "## 缺失、可信度与滞后", "",
                  ("采用免费参考行情，价差、报价时间和模型输入均可能影响结果。IV 变化与价差分别按年化小数及百分比存储。"
                  "异常检测至少需要20个先前有效样本。下列统计仅描述可用性。")])
    for s, item in symbols.items():
        if s not in valid:
            lines.append(f"- {s}　{item['status']}，个股计算未完成。")
            continue
        tests = Counter(m["status"] for m in item["monitor"].values())
        nearest = item["iv"]["actual"]["nearest"]
        flags = nearest["diagnosis"]["flags"] if nearest else ["no_expiry"]
        lines.append(f"- {s}　采集 {item['collection']}，最近到期检查 {', '.join(flags) or '通过'}，"
                     f"OI 变化 {item['oi_change_status']}，异常检查 "
                     + "、".join(f"{code} {n}" for code, n in tests.items()) + "。")
    return "\n".join(lines) + "\n"
