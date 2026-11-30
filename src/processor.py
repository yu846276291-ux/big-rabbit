"""Filters, daily aggregates and shared report content."""
import json
from copy import deepcopy
import math
import os
import re
import tempfile
import unicodedata
from collections import defaultdict
from datetime import date
from pathlib import Path

import pandas as pd
from archive import MODULES, SW_CODES, finish_concepts, finish_industries, number, quality, valid_core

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


def industry_rows(changes, all_stocks, valid, members):
    amounts = {}
    leaders, laggards = {}, {}
    if members is not None:
        amounts = all_stocks.groupby(all_stocks["代码"].map(members))["成交额"].sum().to_dict()
        groups = valid.assign(sector=valid["代码"].map(members))
        for name, group in groups.groupby("sector"):
            def extreme(ascending):
                row = group.sort_values(["涨跌幅", "代码"], ascending=[ascending, True]).iloc[0]
                return f"{row['名称']}（{row['代码']}）"
            leaders[name], laggards[name] = extreme(False), extreme(True)
    return [dict(name=name, code=code, pct=rounded(changes.get(name)) if changes is not None else None,
                 amount_yi=rounded(amounts[name] / 1e8) if name in amounts else None,
                 leader=leaders.get(name), laggard=laggards.get(name)) for name, code in SW_CODES.items()]


def build_snapshot(day, raw, old=None, needed=None):
    needed = set(MODULES) if needed is None else needed
    snapshot = deepcopy(old or {})
    quotes = raw["quotes"]
    blank = pd.DataFrame(columns=["代码", "名称", "涨跌幅", "成交额"])
    all_stocks = stocks(blank if quotes is None else quotes, clean=False)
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
        market["previous_limit_avg_pct"] = rounded(pct.mean()) if len(pct) and pct.notna().all() else None

    picks = valid.loc[(valid["涨跌幅"] <= -7) & (valid["成交额"] >= 5e8)].sort_values(
        ["成交额", "代码"], ascending=[False, True]).head(10)
    members = raw["members"]
    warnings = []
    for _, r in picks.iterrows():
        industry = members.get(r["代码"]) if members is not None else None
        warnings.append({"code": r["代码"], "name": r["名称"], "pct": rounded(r["涨跌幅"]),
                         "amount_yi": rounded(r["成交额"] / 1e8), "industry": industry if pd.notna(industry) else None})
    snapshot.update(schema_version=2, date=day.isoformat())
    saved = snapshot.setdefault("market", {})
    for key in market:
        saved.setdefault(key, None)
    weaker_quotes = valid_core(saved) and quotes is not None and market["traded"] < saved["traded"]
    if "market" in needed:
        if not valid_core(market):
            raise ValueError("沪深核心行情缺失")
        if not valid_core(saved) or market["traded"] >= saved["traded"]:
            for key in ("traded", "rising", "falling", "turnover_trillion"):
                saved[key] = market[key]
            snapshot["quote_source"] = raw["source"]
    if not valid_core(saved):
        raise ValueError("没有可用的核心市场归档")
    if "limits" in needed and market["limit_up"] is not None and not weaker_quotes:
        saved.update(limit_up=market["limit_up"], limit_down=market["limit_down"])
        snapshot["limit_count_basis"] = "exchange_prices"
    snapshot.setdefault("limit_ladder", None)
    if "up" in needed and ladder is not None and not up[["连板数", "成交额", "封板资金"]].isna().any().any():
        if len(ladder) >= len(snapshot["limit_ladder"] or []):
            prior_rows = {r["code"]: r for r in snapshot["limit_ladder"] or []}
            for row in ladder:
                row["industry"] = row["industry"] or prior_rows.get(row["code"], {}).get("industry")
            if not (quality(snapshot)["up"] and any(not r["industry"] for r in ladder)):
                snapshot["limit_ladder"] = ladder
                saved["max_streak"] = market["max_streak"]
    if "prior" in needed and raw["prior"] is not None:
        if number(market["previous_limit_avg_pct"]):
            saved["previous_limit_avg_pct"] = market["previous_limit_avg_pct"]
            snapshot["previous_pool_empty"] = False
        elif pct.empty and saved["previous_limit_avg_pct"] is None:
            snapshot["previous_pool_empty"] = True
    snapshot.setdefault("selloff", None)
    if "selloff" in needed and quotes is not None and not weaker_quotes:
        prior_rows = {r["code"]: r for r in snapshot.get("selloff") or []}
        for row in warnings:
            row["industry"] = row["industry"] or prior_rows.get(row["code"], {}).get("industry")
        if len(warnings) >= len(prior_rows) and not (quality(snapshot)["selloff"] and any(not r["industry"] for r in warnings)):
            snapshot["selloff"] = warnings
    snapshot.setdefault("industry", None)
    if "industry" in needed:
        fresh = industry_rows(raw["industries"], all_stocks, valid, None if weaker_quotes else members)
        base = snapshot.get("industry_rows") or []
        if not base and snapshot["industry"]:
            for side, picks in snapshot["industry"].items():
                for r in picks:
                    if r["name"] in SW_CODES:
                        base.append(dict(code=SW_CODES[r["name"]], name=r["name"], pct=r.get("pct"),
                                         amount_yi=r.get("amount_yi"), **{("leader" if side=="top" else "laggard"): r.get("leader")}))
        if members is not None and not weaker_quotes:
            matched = all_stocks["代码"].map(members).notna()
            coverage = round(100 * all_stocks.loc[matched, "成交额"].sum() / all_stocks["成交额"].sum(), 6)
            if coverage >= snapshot.get("classification_coverage_pct", 0):
                snapshot["classification_coverage_pct"] = coverage
            else:
                for r in fresh:
                    r.update(amount_yi=None, leader=None, laggard=None)
        finish_industries(snapshot, base, fresh)
    for key, default in (("concept", None), ("concept_source", None), ("concept_count", 0), ("concept_missing", [])):
        snapshot.setdefault(key, default)
    if "concept" in needed and raw["concepts"] is not None:
        fresh = [r for r in raw["concepts"] if allowed_concept(r["name"])]
        old_total = max(snapshot.get("concept_universe_count", 0),
                        snapshot["concept_count"] + len(snapshot["concept_missing"]))
        previous = snapshot.get("concept_rows") or []
        if not previous and snapshot["concept_source"] == "同花顺概念目录及相邻交易日收盘价" and snapshot.get("concept"):
            extremes = {r["name"]: r["pct"] for side in ("top", "bottom") for r in snapshot["concept"][side]}
            previous = [dict(r, pct=extremes[r["name"]], source="同花顺指数日线（旧版归档）", status="ok")
                        for r in fresh if r["name"] in extremes]
        known = len({r["code"] for r in [*fresh, *previous]})
        snapshot["concept_universe_count"] = max(old_total, known)
        snapshot["concept_directory_verified"] = known >= old_total
        finish_concepts(snapshot, previous, fresh)
    return snapshot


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
    if not isinstance(obj, dict) or obj.get("date") != path.stem:
        raise ValueError(f"归档日期不符：{path.name}")
    if obj.get("schema_version") is None:
        raise ValueError(f"归档缺少版本：{path.name}")
    if obj.get("schema_version") not in (1, 2):
        raise RuntimeError(f"不支持的归档版本：{path.name}")
    if not isinstance(obj.get("market"), dict):
        obj["market"] = {}
    for key in ("turnover_trillion", "rising", "falling", "traded", "limit_up", "limit_down", "max_streak", "previous_limit_avg_pct"):
        if not number(obj["market"].get(key)):
            obj["market"][key] = None
    obj.setdefault("quote_source", None)
    obj.setdefault("concept_source", None)
    for key in ("industry", "concept"):
        value = obj.get(key)
        if not (isinstance(value, dict) and all(isinstance(value.get(k), list)
                and all(isinstance(r, dict) and r.get("name") and number(r.get("pct")) for r in value[k])
                for k in ("top", "bottom"))):
            obj[key] = None
    for key in ("industry_rows", "concept_rows"):
        if key in obj:
            obj[key] = [r for r in (obj[key] if isinstance(obj[key], list) else [])
                        if isinstance(r,dict) and r.get("code") and r.get("name")]
    for key in ("limit_ladder", "selloff"):
        if not isinstance(obj.get(key), list) or not all(isinstance(r, dict) and r.get("code") for r in obj[key]):
            obj[key] = None
        for r in obj[key] or []:
            for field in ("name", "amount_yi", "industry", *(("streak", "sealed_yi") if key == "limit_ladder" else ("pct",))):
                r.setdefault(field, None)
    if not isinstance(obj.get("concept_missing"), list):
        obj["concept_missing"] = []
    if not isinstance(obj.get("concept_count"), int):
        obj["concept_count"] = 0
    return obj


def usable_board(day, key):
    if not day.get(key):
        return False
    if key == "industry":
        rows = day.get("industry_rows")
        return not rows or sum(number(r.get("pct")) for r in rows) == 31
    if day.get("concept_missing"):
        return False
    if day.get("schema_version") == 1:
        return True
    return quality(day)["concept"]


def coverage_text(day):
    rows = day.get("concept_rows") or []
    valid = sum(number(r.get("pct")) for r in rows)
    total = max(len(rows), day.get("concept_universe_count", 0))
    if not rows:
        valid = day.get("concept_count", 0)
        total = valid + len(day.get("concept_missing") or [])
    if not total:
        return "概念目录或报价暂缺，覆盖率未知"
    return f"有效概念 {valid}/{total}，缺失 {total-valid}，覆盖率 {100*valid/total:.2f}%"


def hits(window, direction):
    found = defaultdict(list)
    for day in window:
        for key, kind in (("industry", "行业"), ("concept", "概念")):
            if not usable_board(day, key):
                continue
            for name in {item["name"] for item in day[key][direction]}:
                found[(kind, name)].append(day["date"])
    rows = [(kind, name, len(days), days[-1]) for (kind, name), days in found.items() if len(days) >= 2]
    return sorted(rows, key=lambda r: (-r[2], -date.fromisoformat(r[3]).toordinal(), r[0], r[1]))


def fmt(value, digits=None):
    if value is None:
        return MISSING
    return str(value) if digits is None else f"{value:.{digits}f}"


def report(history, total, generated, calendar=None):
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
    checks = quality(day)
    sector_rows = day.get("industry_rows") or []
    line("p", f"申万一级行业完整 {sum(r.get('status') == 'ok' for r in sector_rows)}/31；{coverage_text(day)}。")
    line("p", "模块状态：" + "，".join(f"{MODULES[k]}{'完整' if ok else '待补采'}" for k, ok in checks.items()))
    if day.get("classification_coverage_pct") is not None:
        line("p", f"已匹配申万行业的股票成交额占全市场 {day['classification_coverage_pct']:.4f}%，未匹配的成交额不分摊。")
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
          [(r["code"], r["name"], fmt(r["pct"], 2), fmt(r["amount_yi"], 2), fmt(r["industry"])) for r in (day["selloff"] or [])], MISSING if day["selloff"] is None else "无符合条件的记录")
    line("h2", "5. 近 5 日 / 10 日资金趋势对比")
    line("p", "吸金与退潮按涨跌幅榜的重复上榜次数衡量。每个交易日、每类板块、每个方向最多计一次。")
    for size in (5, 10):
        window = history[-size:]
        line("h3", f"近 {size} 个交易日（{window[0]['date']} 至 {day['date']}）")
        if len(window) < size:
            line("p", f"历史样本积累中（当前第 {len(window)}/{size} 个交易日）")
        complete = sum(usable_board(x, "concept") for x in window)
        line("p", f"有效榜单天数：行业 {sum(usable_board(x, 'industry') for x in window)}/{len(window)}，概念 {complete}/{len(window)}。")
        for direction, title in (("top", "持续吸金主线"), ("bottom", "持续失血退潮")):
            line("h4", title)
            table(["类型", "板块", "上榜次数", "最近上榜日期"], hits(window, direction), "暂无上榜至少两次的板块。")
    recent = history[-5:]
    line("h3", "近 5 日连板高度与成交额（由早到晚）")
    table(["序列", "变化"], [
        ("交易日", " -> ".join(x["date"] for x in recent)),
        ("最高连板数", " -> ".join(fmt(x["market"]["max_streak"]) for x in recent)),
        ("两市成交额（万亿元）", " -> ".join(fmt(x["market"]["turnover_trillion"], 4) for x in recent))])
    if calendar is not None:
        from trends import trend_blocks
        blocks.extend(trend_blocks(history, calendar))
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
