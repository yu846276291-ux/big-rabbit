"""Daily schema v2. All percentages are percentage values and amounts are 亿元."""
import math
from copy import deepcopy

SW_CODES = dict(item.split("=") for item in (
    "农林牧渔=801010 基础化工=801030 钢铁=801040 有色金属=801050 电子=801080 家用电器=801110 "
    "食品饮料=801120 纺织服饰=801130 轻工制造=801140 医药生物=801150 公用事业=801160 交通运输=801170 "
    "房地产=801180 商贸零售=801200 社会服务=801210 综合=801230 建筑材料=801710 建筑装饰=801720 "
    "电力设备=801730 国防军工=801740 计算机=801750 传媒=801760 通信=801770 银行=801780 "
    "非银金融=801790 汽车=801880 机械设备=801890 煤炭=801950 石油石化=801960 环保=801970 美容护理=801980"
).split())

MODULES = {"market": "沪深行情", "limits": "涨跌停家数", "up": "连板高度及梯队",
           "prior": "昨日涨停表现", "selloff": "放量大跌股", "industry": "申万一级行业", "concept": "有效概念"}


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def count(value):
    return type(value) is int and value >= 0


def ranked(rows, field, reverse):
    return sorted((r for r in rows if number(r.get(field))),
                  key=lambda r: ((-1 if reverse else 1) * r[field], r["name"]))


def board(rows):
    return {key: [{"name": r["name"], "pct": r["pct"]} for r in ranked(rows, "pct", descending)[:5]]
            for key, descending in (("top", True), ("bottom", False))}


def industry_board(rows):
    result = board(rows)
    by_name = {r["name"]: r for r in rows}
    for side, picks in result.items():
        for r in picks:
            sector = by_name[r["name"]]
            r.update(amount_yi=sector.get("amount_yi"), leader=sector.get("leader" if side == "top" else "laggard"))
    return result


def valid_core(m):
    return (isinstance(m, dict) and number(m.get("turnover_trillion")) and m["turnover_trillion"] > 0
            and all(count(m.get(k)) for k in ("rising", "falling", "traded"))
            and m["traded"] > 0 and m["rising"] + m["falling"] <= m["traded"])


def valid_concept(row):
    if (not all(row.get(k) for k in ("code", "name", "source")) or row.get("status") != "ok"
            or not number(row.get("pct")) or row.get("close_check") == "pending"):
        return False
    if "close" in row or "previous_close" in row or row.get("close_check") == "verified":
        return (all(number(row.get(k)) and row[k] > 0 for k in ("close", "previous_close"))
                and row["pct"] == round(100 * (row["close"] / row["previous_close"] - 1), 4))
    return True


def quality(day):
    m = day.get("market") or {}
    rows = day.get("industry_rows") or []
    concepts = day.get("concept_rows") or []
    industry_ok = (valid_core(m) and len(rows) == len(SW_CODES) and {r.get("name") for r in rows} == set(SW_CODES)
                   and all(r.get("code") == SW_CODES[r["name"]] and r.get("status") == "ok"
                           and all(number(r.get(k)) for k in ("pct", "amount_yi", "share_pct", "pct_rank", "amount_rank"))
                           and r["amount_yi"] >= 0 and 0 <= r["share_pct"] <= 100
                           and abs(r["share_pct"] - r["amount_yi"] / (100 * m["turnover_trillion"])) < .00001
                           and r.get("leader") and r.get("laggard") for r in rows)
                   and all(r[dest] == i for field, dest in (("pct", "pct_rank"), ("amount_yi", "amount_rank"))
                           for i, r in enumerate(ranked(rows, field, True), 1))
                   and industry_board(rows) == day.get("industry"))
    concept_ok = (bool(concepts) and day.get("concept_directory_verified") is True
                  and len(concepts) == day.get("concept_universe_count")
                  and len({r.get("code") for r in concepts}) == len({r.get("name") for r in concepts}) == len(concepts)
                  and all(valid_concept(r) for r in concepts)
                  and day.get("concept_count") == len(concepts) and day.get("concept_missing") == []
                  and day.get("concept") == board(concepts))
    ladder, sell = day.get("limit_ladder"), day.get("selloff")
    return {"market": valid_core(m) and bool(day.get("quote_source")),
            "limits": all(count(m.get(k)) for k in ("limit_up", "limit_down")),
            "up": count(m.get("max_streak")) and isinstance(ladder, list)
                  and all(r.get("code") and r.get("name") and r.get("industry")
                          and all(number(r.get(k)) for k in ("streak", "amount_yi", "sealed_yi")) for r in ladder),
            "prior": number(m.get("previous_limit_avg_pct")) or day.get("previous_pool_empty") is True,
            "selloff": isinstance(sell, list) and all(r.get("code") and r.get("name") and r.get("industry")
                           and number(r.get("pct")) and number(r.get("amount_yi")) for r in sell),
            "industry": bool(industry_ok), "concept": bool(concept_ok)}


def fill_rows(old, fresh, key):
    """Merge individual observations without allowing a missing field to erase one."""
    rows = {r[key]: deepcopy(r) for r in old if r.get(key)}
    for r in fresh:
        if r.get(key):
            record = rows.setdefault(r[key], {})
            record.update({k: v for k, v in r.items() if v is not None or k not in record})
    return list(rows.values())


def finish_industries(day, old, fresh):
    rows = fill_rows(old, fresh, "code")
    if not rows:
        return
    total = day["market"]["turnover_trillion"] * 10000
    for r in rows:
        r["share_pct"] = round(100 * r["amount_yi"] / total, 6) if number(r.get("amount_yi")) else None
        r["status"] = "ok" if all(r.get(k) is not None for k in ("pct", "share_pct", "leader", "laggard")) else "partial"
    for field, dest in (("pct", "pct_rank"), ("amount_yi", "amount_rank")):
        for r in rows:
            r[dest] = None
        for i, r in enumerate(ranked(rows, field, True), 1):
            r[dest] = i
    day["industry_rows"] = sorted(rows, key=lambda r: r["code"])
    if len(ranked(rows, "pct", True)) == len(SW_CODES) or not day.get("industry"):
        day["industry"] = industry_board(rows) if ranked(rows, "pct", True) else None


def finish_concepts(day, old, fresh):
    # Keep dated observations across retries, even if today's directory lost an entry.
    by_name = {r["name"]: r for r in old}
    rows = {r["code"]: dict(r) for r in old}
    for item in fresh:
        previous = rows.get(item["code"]) or by_name.get(item["name"])
        r = dict(item)
        if previous and valid_concept(previous):
            if previous.get("close_check") == "verified" and r.get("close_check") != "verified":
                r = dict(previous, code=r["code"], name=r["name"])
            elif not number(r.get("pct")):
                if r.get("close_check") == "pending":
                    r["last_observation"] = {"pct": previous["pct"], "source": previous["source"]}
                else:
                    r = dict(previous, code=r["code"], name=r["name"])
        elif previous and previous.get("last_observation") and not number(r.get("pct")):
            r["last_observation"] = previous["last_observation"]
        if previous and previous["code"] != r["code"]:
            rows.pop(previous["code"], None)
        rows[r["code"]] = r
    if not rows:
        return
    values = sorted(rows.values(), key=lambda r: r["code"])
    had_detail = bool(day.get("concept_rows"))
    day["concept_rows"] = values
    missing = sorted(r["name"] for r in values if not number(r.get("pct")))
    count_ok = len(values) - len(missing)
    # v1 retained only the extremes. Keep the better legacy board until reconstructed.
    if had_detail or count_ok >= day.get("concept_count", 0) or not day.get("concept"):
        day.update(concept=board(values) if count_ok else None, concept_count=count_ok,
                   concept_missing=missing, concept_source="同花顺概念指数相邻交易日收盘价")
