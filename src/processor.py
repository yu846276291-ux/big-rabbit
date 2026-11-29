"""Filters, daily aggregates and shared report content."""
import json
import math
import os
import re
import tempfile
import unicodedata
from collections import defaultdict
from datetime import date
from pathlib import Path

import pandas as pd

MISSING = "今日接口暂缺"
BLACKLIST = (
    "昨日涨停 昨日连板 昨日触板 百元股 ST股 融资融券 深股通 沪股通 富时罗素 标普 MSCI 转融券 "
    "机构重仓 基金重仓 HS300 上证50 中证500 创业板综 次新股 破净股 亏损股 微利股 预盈预增 "
    "预亏预减 送转预期 股权转让 ST板块 沪深300 昨日首板 高股息精选 同花顺漂亮 同花顺出海50 "
    "同花顺中特估 同花顺新质50 同花顺果指数 中国AI50 季报预增 中报预增 年报预增 证金持股 大基金持股 中字头股票 摘帽"
).split()


def allowed_concept(name):
    if not isinstance(name, str) or not name.strip():
        return False
    normalized = "".join(unicodedata.normalize("NFKC", name).upper().split())
    return not any(term in normalized for term in BLACKLIST)


def stocks(frame, *, clean=True):
    frame = frame.copy()
    codes = frame["代码"].astype("string").str.strip().str.lower()
    codes = codes.str.replace(r"^(sh|sz)", "", regex=True).str.zfill(6)
    names = frame["名称"].astype("string").str.normalize("NFKC").str.strip()
    mask = codes.str.fullmatch(r"[036]\d{5}") & names.notna() & names.ne("")
    if clean:
        mask &= ~names.str.upper().str.contains(r"ST|退|^[NC]")
    frame["代码"], frame["名称"] = codes, names
    return frame.loc[mask.fillna(False)].drop_duplicates("代码")


def rounded(value, places=4):
    return round(float(value), places) if pd.notna(value) and math.isfinite(float(value)) else None


def rank(frame):
    def side(ascending):
        ordered = frame.sort_values(["pct", "name"], ascending=[ascending, True])
        return ordered.head(5).to_dict("records")
    return {"top": side(False), "bottom": side(True)}


def industry_ranking(changes, all_stocks, valid_stocks, members):
    if changes is None:
        return None
    frame = changes.rename("pct").rename_axis("name").reset_index()
    if frame.pct.isna().any():
        return None
    result = rank(frame)
    totals = all_stocks.groupby(all_stocks["代码"].map(members))["成交额"].sum() if members is not None else {}
    groups = valid_stocks.assign(行业=valid_stocks["代码"].map(members)) if members is not None else None
    for direction, rows in result.items():
        for row in rows:
            name = row["name"]
            row["pct"] = rounded(row["pct"])
            row["amount_yi"] = rounded(totals[name] / 1e8) if name in totals else None
            row["leader"] = None
            if groups is not None:
                subset = groups.loc[groups["行业"].eq(name)].sort_values(
                    ["涨跌幅", "代码"], ascending=[direction == "bottom", True])
                if not subset.empty:
                    stock = subset.iloc[0]
                    row["leader"] = f"{stock['名称']}（{stock['代码']}）"
    return result


def build_snapshot(day, raw):
    all_stocks = stocks(raw["quotes"], clean=False)
    valid = stocks(all_stocks)
    market = {
        "turnover_trillion": rounded(all_stocks["成交额"].sum() / 1e12, 8),
        "rising": int((all_stocks["涨跌幅"] > 0).sum()),
        "falling": int((all_stocks["涨跌幅"] < 0).sum()),
        "traded": len(all_stocks),
        "limit_up": None, "limit_down": None, "max_streak": None, "previous_limit_avg_pct": None,
    }
    if {"收盘价", "涨停价", "跌停价"}.issubset(valid.columns):
        prices = valid[["收盘价", "涨停价", "跌停价"]].apply(pd.to_numeric, errors="coerce")
        close, upper, lower = (prices[c] for c in prices.columns)
        # Compare the exchange's prices at cent precision. A zero limit denotes no cap.
        sensible = ((upper == 0) | (upper >= close)) & ((lower == 0) | (lower <= close))
        if prices.notna().all().all() and sensible.all() and (upper > 0).any() and (lower > 0).any():
            market["limit_up"] = int(((upper > 0) & ((upper - close).abs() < 0.005)).sum())
            market["limit_down"] = int(((lower > 0) & ((lower - close).abs() < 0.005)).sum())
    ladder = None
    if raw["up"] is not None:
        up = stocks(raw["up"])
        for col in ["连板数", "成交额", "封板资金"]:
            up[col] = pd.to_numeric(up[col], errors="coerce")
        market["max_streak"] = (int(up["连板数"].max()) if up["连板数"].notna().any()
                                 else (0 if up.empty else None))
        mask = ((up["连板数"] >= 2) & (up["成交额"] >= 3e8)) | ((up["连板数"] == 1) & (up["成交额"] >= 1e9))
        picks = up.loc[mask].sort_values(["连板数", "成交额", "代码"], ascending=[False, False, True]).head(10)
        ladder = [{"code": r["代码"], "name": r["名称"], "streak": int(r["连板数"]),
                   "amount_yi": rounded(r["成交额"] / 1e8), "sealed_yi": rounded(r["封板资金"] / 1e8),
                   "industry": r["所属行业"] if pd.notna(r["所属行业"]) else None} for _, r in picks.iterrows()]
    if raw["prior"] is not None:
        pct = pd.to_numeric(stocks(raw["prior"])["涨跌幅"], errors="coerce")
        market["previous_limit_avg_pct"] = rounded(pct.mean())

    picks = valid.loc[(valid["涨跌幅"] <= -7) & (valid["成交额"] >= 5e8)].sort_values(
        ["成交额", "代码"], ascending=[False, True]).head(10)
    members = raw["members"]
    warnings = []
    for _, r in picks.iterrows():
        industry = members.get(r["代码"]) if members is not None else None
        warnings.append({"code": r["代码"], "name": r["名称"], "pct": rounded(r["涨跌幅"]),
                         "amount_yi": rounded(r["成交额"] / 1e8), "industry": industry if pd.notna(industry) else None})
    concepts = None
    concept_source = None
    missing = []
    count = 0
    if raw["concepts"] is not None:
        frame, concept_source, missing = raw["concepts"]
        frame = frame.rename(columns={"名称": "name", "涨跌幅": "pct"})
        frame = frame.loc[frame.name.map(allowed_concept)].drop_duplicates("name").copy()
        frame["pct"] = pd.to_numeric(frame.pct, errors="coerce")
        missing = sorted(set(missing) | set(frame.loc[frame.pct.isna(), "name"]))
        frame = frame.dropna()
        count = len(frame)
        if count:
            concepts = rank(frame)
            for side in concepts.values():
                for row in side:
                    row["pct"] = rounded(row["pct"])
    return {
        "schema_version": 1, "date": day.isoformat(), "quote_source": raw["source"],
        "limit_count_basis": "exchange_prices", "market": market,
        "industry": industry_ranking(raw["industries"], all_stocks, valid, members),
        "concept": concepts, "concept_source": concept_source, "concept_count": count, "concept_missing": missing,
        "limit_ladder": ladder, "selloff": warnings,
    }


def preserve_available(new, old):
    """A failed optional request on a rerun must not erase good data for that day."""
    if old is None:
        return
    if new["market"]["limit_up"] is None:
        new["limit_count_basis"] = old.get("limit_count_basis", "eastmoney_pool")
    for key in new["market"]:
        if new["market"][key] is None:
            new["market"][key] = old["market"].get(key)
    if new["limit_ladder"] is None:
        new["limit_ladder"] = old["limit_ladder"]
    if new["industry"] is None:
        new["industry"] = old["industry"]
    elif old["industry"]:
        previous = {(d, r["name"]): r for d, rows in old["industry"].items() for r in rows}
        for d, rows in new["industry"].items():
            for r in rows:
                for key in ("leader", "amount_yi"):
                    if r[key] is None:
                        r[key] = previous.get((d, r["name"]), {}).get(key)
    if old["concept"] and (new["concept"] is None or len(new["concept_missing"]) > len(old["concept_missing"])):
        for key in ("concept", "concept_source", "concept_count", "concept_missing"):
            new[key] = old[key]
    old_labels = {row["code"]: row["industry"] for row in old["selloff"]}
    for row in new["selloff"]:
        if row["industry"] is None:
            row["industry"] = old_labels.get(row["code"])


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() == content.encode("utf-8"):
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8", newline="\n") as f:
        tmp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def history_files(folder):
    return sorted(p for p in folder.glob("*.json") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem))


def read_day(path):
    obj = json.loads(path.read_text(encoding="utf-8"))
    if obj["date"] != path.stem or obj.get("schema_version") != 1:
        raise ValueError(f"历史文件日期或版本异常：{path.name}")
    return obj


def hits(window, direction):
    found = defaultdict(list)
    for day in window:
        for key, kind in (("industry", "行业"), ("concept", "概念")):
            if day[key] is None or (key == "concept" and day["concept_missing"]):
                continue
            for name in {item["name"] for item in day[key][direction]}:
                found[(kind, name)].append(day["date"])
    rows = [(kind, name, len(days), days[-1]) for (kind, name), days in found.items() if len(days) >= 2]
    return sorted(rows, key=lambda r: (-r[2], -date.fromisoformat(r[3]).toordinal(), r[0], r[1]))


def fmt(value, digits=None):
    if value is None:
        return MISSING
    return str(value) if digits is None else f"{value:.{digits}f}"


def report(history, total, generated):
    day = history[-1]
    m = day["market"]
    blocks = []
    def line(kind, value):
        blocks.append((kind, value))
    def table(headers, rows, empty="无符合条件的记录"):
        rows = list(rows)
        if rows:
            line("table", (headers, rows))
        else:
            line("p", empty)

    line("h1", "A股每日收盘资金与板块趋势")
    line("p", f"数据日期：{day['date']}")
    line("p", f"生成时间（北京时间）：{generated}")
    line("p", f"历史样本数：已积累 {total} 个交易日")
    line("h2", "1. 市场温度计")
    table(["指标", "收盘数据"], [
        ("沪深 A 股总成交额（万亿元）", fmt(m["turnover_trillion"], 4)),
        ("上涨家数", fmt(m["rising"])), ("下跌家数", fmt(m["falling"])),
        ("涨停家数", fmt(m["limit_up"])), ("跌停家数", fmt(m["limit_down"])),
        ("当日最高连板数", fmt(m["max_streak"])), ("昨日涨停股今日平均涨跌幅（%）", fmt(m["previous_limit_avg_pct"], 2))])
    basis = ("涨跌停家数按过滤后个股的收盘价与当日涨跌停价统计。" if day.get("limit_count_basis") == "exchange_prices"
             else "本期归档的涨跌停家数为东财专题池过滤后的数量。")
    line("p", f"成交额及涨跌家数覆盖沪深 A 股，来源为{day['quote_source']}。{basis}连板高度及昨日涨停股表现取自东财股池。")
    line("h2", "2. 行业与有效概念涨跌 Top 5")
    line("p", "跌幅榜取涨跌幅最低的五个板块，普涨日可能包含正收益。")
    for key, kind in (("industry", "行业"), ("concept", "有效概念")):
        if key == "industry":
            line("p", "行业采用申万一级指数涨跌幅。成交额汇总该行业沪深 A 股，领涨及领跌股从过滤后的成分中选取。")
        elif day[key]:
            line("p", f"概念来源为{day['concept_source']}，本期有 {day['concept_count']} 个有效概念参与排名。")
            if day["concept_missing"]:
                line("p", f"今日接口暂缺：另有 {len(day['concept_missing'])} 个概念缺少可比报价。以下为已取得样本排名，本日概念榜跳过持续性统计。")
        for direction, title, leader in (("top", "涨幅", "领涨股"), ("bottom", "跌幅", "领跌股")):
            line("h3", f"{kind}{title} Top 5")
            if day[key] is None:
                line("p", MISSING)
                continue
            rows = day[key][direction]
            if key == "industry":
                table(["行业", "涨跌幅（%）", "成交额（亿元）", leader],
                      [(r["name"], fmt(r["pct"], 2), fmt(r["amount_yi"], 2), fmt(r["leader"])) for r in rows])
            else:
                table(["概念", "涨跌幅（%）"], [(r["name"], fmt(r["pct"], 2)) for r in rows])
    line("h2", "3. 核心涨停梯队（已滤小票）")
    if day["limit_ladder"] is None:
        line("p", MISSING)
    else:
        table(["代码", "名称", "连板数", "成交额（亿元）", "封板资金（亿元）", "所属行业"],
              [(r["code"], r["name"], r["streak"], fmt(r["amount_yi"], 2), fmt(r["sealed_yi"], 2),
                fmt(r["industry"])) for r in day["limit_ladder"]])
    line("h2", "4. 放量大跌警示股")
    table(["代码", "名称", "涨跌幅（%）", "成交额（亿元）", "申万一级行业"],
          [(r["code"], r["name"], fmt(r["pct"], 2), fmt(r["amount_yi"], 2), fmt(r["industry"])) for r in day["selloff"]])
    line("h2", "5. 近 5 日 / 10 日资金趋势对比")
    line("p", "吸金与退潮按涨跌幅榜的重复上榜次数衡量。每个交易日、每类板块、每个方向最多计一次。")
    for size in (5, 10):
        window = history[-size:]
        line("h3", f"近 {size} 个交易日（{window[0]['date']} 至 {day['date']}）")
        if len(window) < size:
            line("p", f"历史样本积累中（当前第 {len(window)}/{size} 个交易日）")
        complete = sum(x["concept"] is not None and not x["concept_missing"] for x in window)
        line("p", f"有效榜单天数：行业 {sum(x['industry'] is not None for x in window)}/{len(window)}，概念 {complete}/{len(window)}。")
        for direction, title in (("top", "持续吸金主线"), ("bottom", "持续失血退潮")):
            line("h4", title)
            table(["类型", "板块", "上榜次数", "最近上榜日期"], hits(window, direction), "暂无上榜至少两次的板块。")
    recent = history[-5:]
    line("h3", "近 5 日连板高度与成交额（由早到晚）")
    table(["序列", "变化"], [
        ("交易日", " -> ".join(x["date"] for x in recent)),
        ("最高连板数", " -> ".join(fmt(x["market"]["max_streak"]) for x in recent)),
        ("两市成交额（万亿元）", " -> ".join(fmt(x["market"]["turnover_trillion"], 4) for x in recent))])
    return blocks


def markdown(blocks):
    def cell(value):
        return str(value).replace("\\", "\\\\").replace("|", r"\|").replace("\n", " ")
    def row(cells):
        return "| " + " | ".join(map(cell, cells)) + " |"
    parts = []
    for kind, data in blocks:
        if kind == "table":
            headers, rows = data
            parts.append("\n".join([row(headers), row(["---"] * len(headers)), *map(row, rows)]))
        elif kind.startswith("h"):
            parts.append("#" * int(kind[1]) + " " + data)
        else:
            parts.append(data)
    return "\n\n".join(parts) + "\n"
