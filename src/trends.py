"""Calendar-aligned SW2021 industry metrics. Missing observations never become zero returns."""
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean

from archive import SW_CODES, number

CONFIG = Path(__file__).resolve().parents[1] / "config/trends.json"
PERIODS = (2, 3, 5, 10)


def compound(values):
    return 100 * (math.prod(1 + value / 100 for value in values) - 1)


def window(values, n, fn):
    sample = [v for v in values[-n:] if number(v)]
    return (fn(sample) if len(sample) == n else None), len(sample)


def change(a, b):
    return 100 * (a / b - 1) if number(a) and number(b) and b > 0 else None


def delta(a, b):
    return a - b if number(a) and number(b) else None


def state(r, cfg):
    strong, weak = cfg["strong_rank"], cfg["weak_rank"]
    today, r3, r5, prior = (r.get(k) for k in ("pct_rank", "rank3", "rank5", "prior_rank"))
    pct, att = r["pct"], r["attention"]
    tol = cfg["attention_tolerance_pp"]
    if not number(today) or not number(pct):
        return "样本不足"
    if number(r["prior3"]) and r["prior3"] <= cfg["rebound_prior_pct"] and pct >= cfg["rebound_today_pct"] and today <= strong:
        return "超跌反弹"
    if number(prior) and prior <= strong and (today >= weak or (number(att) and att < -tol and pct < 0)):
        return "高位分歧"
    if all(number(x) for x in (r3, r5, att)):
        if max(r3, r5) <= strong and att >= -tol and r["positive5"] >= cfg["min_direction_days"]:
            return "持续强势主线" + (" / 当日分歧" if pct < 0 else "")
        if (min(r3, r5) >= weak and r["ret3"] < 0 and r["ret5"] < 0 and att < -tol
                and r["negative5"] >= cfg["min_direction_days"]):
            return "持续退潮"
    if number(prior) and prior > strong and today <= strong and pct >= cfg["new_today_pct"]:
        return "新启动方向"
    return "震荡或轮动" if number(r3) and number(prior) else "样本不足"


def percentile(rows, key, dest):
    ordered = sorted((r for r in rows if number(r.get(key))), key=lambda r: -r[key])
    n = len(ordered)
    groups = defaultdict(list)
    for idx, r in enumerate(ordered, 1):
        groups[r[key]].append(idx)
    for r in ordered:
        positions = groups[r[key]]
        r[dest] = positions[0]
        # Suppress score components when the cross section itself is incomplete.
        if n == len(SW_CODES):
            r[key + "_percentile"] = 100 * (n - mean(positions)) / (n - 1)


def calculate(history, calendar, cfg=None):
    cfg = cfg or json.loads(CONFIG.read_text(encoding="utf-8"))
    by_day = {d["date"]: d for d in history}
    first, last = min(by_day), max(by_day)
    dates = [str(d) for d in calendar if first <= str(d) <= last]
    if not dates:
        return [], []
    sections = [{r["code"]: r for r in by_day.get(d, {}).get("industry_rows", [])} for d in dates]
    top_sets = []
    for d in dates:
        entry = by_day.get(d, {})
        sector = entry.get("industry")
        full_prices = (entry.get("schema_version") == 1 or
                       sum(number(r.get("pct")) for r in entry.get("industry_rows", [])) == len(SW_CODES))
        top_sets.append({r["name"] for r in sector["top"]} if full_prices and sector and len(sector["top"]) == 5 else None)
    rows = []
    for name, code in SW_CODES.items():
        records = [section.get(code, {}) for section in sections]
        r = dict(records[-1], name=name, code=code)
        returns, shares, amounts = ([x.get(k) for x in records] for k in ("pct", "share_pct", "amount_yi"))
        r.update(pct=returns[-1], share_pct=shares[-1], amount_yi=amounts[-1])
        for n in PERIODS:
            r[f"ret{n}"], r[f"n{n}"] = window(returns, n, compound)
        r["positive5"] = sum(number(v) and v > 0 for v in returns[-5:])
        r["negative5"] = sum(number(v) and v < 0 for v in returns[-5:])
        r["prior3"], _ = window(returns[:-1], 3, compound)
        for n in (3, 5):
            r[f"share{n}"], r[f"share_n{n}"] = window(shares, n, mean)
        prior_share, r["attention_n"] = window(shares[:-1], 3, mean)
        r["attention"] = delta(shares[-1], prior_share)
        r["previous_share"] = shares[-2] if len(shares) > 1 else None
        r["share_change"] = delta(shares[-1], r["previous_share"])
        r["amount_change"] = change(amounts[-1], amounts[-2] if len(amounts) > 1 else None)
        valid_prior = [v for v in amounts[:-1] if number(v)][-5:]
        r["amount_baseline_n"] = len(valid_prior)
        r["amount_vs5"] = change(amounts[-1], mean(valid_prior)) if len(valid_prior) == 5 else None
        r["frequency"], r["frequency_n"] = window([int(name in s) if s is not None else None for s in top_sets], 5, mean)
        for label, sign in (("up", 1), ("down", -1)):
            streak = 0
            for v in reversed(returns):
                if not number(v) or v * sign <= 0:
                    break
                streak += 1
            r[label] = streak if number(returns[-1]) else None
            r[label + "_open"] = streak > 0 and (streak == len(returns) or not number(returns[-streak-1]))
        rows.append(r)
    for n in PERIODS:
        percentile(rows, f"ret{n}", f"rank{n}")
    percentile(rows, "prior3", "prior_rank")
    percentile(rows, "attention", "attention_rank")
    weights = cfg["weights"]
    if set(weights) != {"return3", "return5", "attention", "frequency"} or min(weights.values()) < 0 or sum(weights.values()) != 100:
        raise ValueError("趋势评分权重须合计 100")
    for r in rows:
        components = {"return3": r.get("ret3_percentile"), "return5": r.get("ret5_percentile"),
                      "attention": r.get("attention_percentile"),
                      "frequency": 100 * r["frequency"] if number(r["frequency"]) else None}
        r["components"] = {k: v for k, v in components.items() if number(v) and weights[k]}
        weight = sum(weights[k] for k in r["components"])
        r["weight"] = weight
        r["score"] = sum(weights[k] * v for k, v in r["components"].items()) / weight if weight else None
        r["state"] = state(r, cfg)
    return rows, [d for d in dates if d not in by_day]


def display(v, digits=2):
    return f"{round(v, digits) or 0:.{digits}f}" if number(v) else "—"


def trend_blocks(history, calendar):
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    rows, gaps = calculate(history, calendar, cfg)
    blocks = [("h2", "6. 行业趋势与资金关注度"),
              ("p", "累计涨幅按交易日复利。缺档或缺字段时保留空缺；括号内为窗口内实际样本数。"
                    "成交额为亿元，占比为行业成交额除以沪深 A 股成交额，占比变化为百分点。"
                    "成交额及其占比衡量交易参与度，无法据此推算净流入。")]
    if gaps:
        blocks.append(("p", "归档区间内缺少交易日：" + "、".join(gaps)))
    if not rows:
        return blocks
    def table(title, headers, lines):
        blocks.append(("h3", title))
        blocks.append(("table", (headers, lines)) if lines else ("p", "当前没有满足条件的可比样本。"))
    def ret(r, n):
        return f"{display(r[f'ret{n}'])}（{r[f'n{n}']}/{n}）"
    def ranking(r, n):
        return f"{ret(r,n)} / {r.get(f'rank{n}', '—')}"
    ordered = sorted(rows, key=lambda r: (r.get("rank3", 99), r.get("pct_rank") or 99, r["code"]))
    table("全部行业多周期累计涨幅及排名", ["行业", "2日 % / 名次", "3日 % / 名次", "5日 % / 名次", "10日 % / 名次", "连涨天数", "连跌天数"],
          [[r["name"], *[ranking(r,n) for n in PERIODS],
            *[("≥" if r[k+"_open"] else "") + display(r[k],0) for k in ("up","down")]] for r in ordered])
    blocks.append(("p", "连涨、连跌遇缺档即停止，≥ 表示可核验的下限。"))
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r["components"])].append(r)
    labels = {"return3": "3日涨幅", "return5": "5日涨幅", "attention": "占比变化", "frequency": "前五频率"}
    blocks.append(("p", "评分权重为" + "、".join(f"{labels[k]} {v}%" for k,v in cfg["weights"].items()) + "。"))
    score_rows = []
    for mask, group in sorted(groups.items(), key=lambda item: -item[1][0]["weight"]):
        if not mask:
            continue
        metrics = "、".join(labels[k] for k in mask)
        leaders = sorted(group, key=lambda r: (-r["score"], r["code"]))[:10]
        for position, r in enumerate(leaders, 1):
            score_rows.append([
                metrics, f"{r['weight']}%", position, r["name"], display(r["pct"]),
                ret(r, 2), ret(r, 3), ret(r, 5), display(r["amount_yi"]), display(r["share_pct"]),
                display(r["share_change"]), display(r["score"]), r["state"],
            ])
    table("行业趋势与资金关注度综合排名（同等完整性组内前10）",
          ["评分可用项", "权重覆盖", "组内名次", "行业", "今日 %", "2日 %", "3日 %", "5日 %", "成交额", "占比 %", "占比日变动", "趋势评分", "趋势状态"],
          score_rows)
    blocks.append(("p", "评分为可配置、未经回测的启发式规则。3日与5日累计涨幅以及相对前三日平均占比的变化取31行业百分位，同值取平均名次；前五频率按次数/5换算百分制。仅在相同可用项组内按有效权重折算。"))
    availability = sorted({(r["n3"], r["n5"], r["attention_n"], r["frequency_n"]) for r in rows})
    blocks.append(("p", "各行业实际窗口样本（3日涨幅、5日涨幅、前三日平均占比、近5日前五频率）：" +
                   "；".join(f"{a}/3、{b}/5、{c}/3、{d}/5" for a,b,c,d in availability) + "。"))
    for direction,title in ((1,"成交额占比提升前5"),(-1,"成交额占比下降前5")):
        picks = sorted((r for r in rows if number(r["share_change"]) and direction*r["share_change"]>0), key=lambda r:-direction*r["share_change"])[:5]
        table(title, ["行业", "上一交易日占比 %", "当日占比 %", "变化（百分点）"],
              [[r["name"],display(r["previous_share"]),display(r["share_pct"]),display(r["share_change"])] for r in picks])
    table("全部行业成交额及参与度变化", ["行业","今日亿元","环比 %","较此前5个有效日均额 %（样本）","昨日占比 %","今日占比 %","变化（百分点）","3日均占比 %（样本）","5日均占比 %（样本）","趋势状态"],
          [[r["name"],display(r["amount_yi"]),display(r["amount_change"]),f"{display(r['amount_vs5'])}（{r['amount_baseline_n']}/5）",
            display(r["previous_share"]),display(r["share_pct"]),display(r["share_change"]),
            *[f"{display(r[f'share{n}'])}（{r[f'share_n{n}']}/{n}）" for n in (3,5)],r["state"]] for r in ordered])
    for names in (("持续强势主线",),("新启动方向",),("超跌反弹",),("高位分歧","持续退潮")):
        table("及".join(names), ["行业","趋势状态","今日涨幅 %","此前3日累计 %","较此前3日均占比变化（百分点）"],
              [[r["name"],r["state"],display(r["pct"]),display(r["prior3"]),display(r["attention"])] for r in ordered if r["state"].split(" / ")[0] in names])
    return blocks
