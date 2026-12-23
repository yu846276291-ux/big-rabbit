"""Normalize private observations once. Only statistics leave the collector."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from math import ceil, isfinite
from statistics import median
from sys import float_info


@dataclass(frozen=True, slots=True)
class Observation:
    kind: str
    strike: Decimal
    dte: int
    distance: Decimal | None
    snapshot: bool
    quote_time: datetime | None  # target day only
    spread: float | None        # same-day valid two-sided quotes, percent of mid
    mid: float | None
    near: bool
    iv: float | None
    gamma: float | None
    volume: int | None
    oi: int | None
    oi_date: str | None = None


def number(x):
    return type(x) in (float, int) and -float_info.max <= x <= float_info.max


def observe(contract, snap, volume, close, spot, stamp):
    has_snapshot = isinstance(snap, dict) and bool(snap)
    snap = snap if has_snapshot else {}
    q = snap.get("latestQuote")
    q = q if isinstance(q, dict) else {}
    t = stamp(q.get("t"))
    if t and t.date() != close.date():
        t = None
    bid, ask = q.get("bp"), q.get("ap")
    mid = spread = None
    near = False
    if t and number(bid) and number(ask) and 0 < bid <= ask:
        mid = bid + (ask - bid) / 2
        # Decimal API quotes can straddle a histogram edge due to float conversion.
        spread = round((ask - bid) / mid * 100, 10)
        near = abs(t - close) <= timedelta(minutes=15)
    iv = snap.get("impliedVolatility")
    greeks = snap.get("greeks")
    gamma = greeks.get("gamma") if isinstance(greeks, dict) else None
    return Observation(
        contract.kind, contract.strike, (contract.expiration - close.date()).days,
        abs(contract.strike - spot) * 100 / spot if spot is not None else None,
        has_snapshot, t, spread, mid, near,
        iv if number(iv) and iv > 0 else None,
        gamma if number(gamma) and gamma >= 0 else None,
        volume, contract.open_interest, contract.oi_date,
    )


def pct(value, total):
    return round(100 * value / total, 2) if total else None


def weighted(rows, field, weight):
    """Known positive weights stay in the denominator even without Greeks."""
    total = covered = near = missing = zero = 0
    for row in rows:
        w = getattr(row, weight)
        if w is None:
            missing += 1
        elif w == 0:
            zero += 1
        else:
            total += w
            if getattr(row, field) is not None:
                covered += w
                if row.near:
                    near += w
    positive = len(rows) - missing - zero
    # Avoid disclosing a single contract's volume or open interest.
    return {"pct": pct(covered, total), "near_close_pct": pct(near, total),
            "denominator": total if positive != 1 else None,
            "positive_n": positive, "zero_n": zero, "missing_n": missing}


def metrics(rows):
    n = len(rows)
    counts = {
        "snapshot": sum(r.snapshot for r in rows),
        "two_sided": sum(r.mid is not None for r in rows),
        "near_close": sum(r.near for r in rows),
        "iv": sum(r.iv is not None for r in rows),
        "gamma": sum(r.gamma is not None for r in rows),
        "near_iv": sum(r.near and r.iv is not None for r in rows),
        "near_gamma": sum(r.near and r.gamma is not None for r in rows),
        "oi": sum(r.oi is not None for r in rows),
        "volume": sum(r.volume is not None for r in rows),
    }
    spreads = sorted(r.spread for r in rows if r.spread is not None)
    size = len(spreads)
    return {
        "n": n, "coverage_pct": {k: pct(v, n) for k, v in counts.items()},
        "spread_pct": {
            "n": size,
            "p50": round(median(spreads), 2) if size else None,
            "p90": round(spreads[ceil(size * .9) - 1], 2) if size else None,
            "le_5_n": sum(x <= 5 for x in spreads),
            "gt_5_le_10_n": sum(5 < x <= 10 for x in spreads),
            "gt_10_le_20_n": sum(10 < x <= 20 for x in spreads),
            "gt_20_n": sum(x > 20 for x in spreads),
        },
        "volume_weighted_iv": weighted(rows, "iv", "volume"),
        "oi_weighted_gamma": weighted(rows, "gamma", "oi"),
    }


def sides(rows):
    return {"both": metrics(rows), "call": metrics([r for r in rows if r.kind == "call"]),
            "put": metrics([r for r in rows if r.kind == "put"])}


def layers(rows):
    # The distance bands are cumulative, the DTE buckets are disjoint.
    bands = {"all": sides(rows)}
    aligned = [r for r in rows if r.distance is not None]
    for width in (5, 10, 20):
        bands[f"within_{width}"] = sides([r for r in aligned if r.distance <= width])
    for lo, hi in ((1, 7), (8, 14), (15, 21), (22, 35)):
        group = [r for r in rows if lo <= r.dte <= hi]
        bands[f"dte_{lo}_{hi}"] = sides(group)
        bands[f"core_{lo}_{hi}"] = sides([r for r in group
                                         if r.distance is not None and r.distance <= 5])
    return {"without_aligned_spot_n": len(rows) - len(aligned), "bands": bands}


def pair_values(call, put, spot):
    """Private arithmetic. Requires a fresh same-date pair at the very same strike."""
    if (not call or not put or not spot or spot <= 0 or call.kind != "call" or put.kind != "put"
            or call.strike != put.strike or call.dte != put.dte or not call.near or not put.near
            or call.quote_time.date() != put.quote_time.date()):
        return None, None
    comb = (call.mid + put.mid) / float(spot) * 100
    iv = (call.iv + put.iv) / 2 if call.iv is not None and put.iv is not None else None
    return (iv if iv is not None and isfinite(iv) else None,
            comb if isfinite(comb) and comb > 0 else None)


def atm_pair(rows):
    """Select by geometry first. Never move the strike to hide a missing leg."""
    closest = min(rows, key=lambda r: (r.distance, r.strike))
    core = [r for r in rows if r.distance <= 5]
    pair = {r.kind: r for r in core if r.strike == closest.strike}
    return closest, core, pair


def atm_expiry(rows, spot):
    closest, core, pair = atm_pair(rows)
    call, put = pair.get("call"), pair.get("put")
    iv, cost = pair_values(call, put, spot)
    flags = []
    if closest.distance > 2:
        flags.append("far_strike")
    if not call or not put:
        flags.append("incomplete_pair")
    elif cost is None:
        flags.append("invalid_or_stale_quote")
    else:
        if abs(call.quote_time - put.quote_time) > timedelta(seconds=60):
            flags.append("asynchronous")
        if max(call.spread, put.spread) > 20:
            flags.append("wide_spread")
    cost_ok = cost is not None and not flags
    if iv is None:
        flags.append("iv_unavailable")
    elif abs(Decimal(str(call.iv)) - Decimal(str(put.iv))) > Decimal("0.05"):
        flags.append("iv_disagreement")
    return {"dte": closest.dte, "core_n": len(core),
            "core_near_iv_n": sum(r.near and r.iv is not None for r in core),
            "core_near_gamma_n": sum(r.near and r.gamma is not None for r in core),
            "core_complete_n": sum(r.near and all(x is not None for x in
                                    (r.iv, r.gamma, r.volume, r.oi)) for r in core),
            "pair_legs": len(pair),
            "atm_iv_computable": iv is not None, "straddle_computable": cost is not None,
            "atm_iv_pass": iv is not None and not flags, "straddle_pass": cost_ok,
            "flags": flags}


def atm(rows, spot):
    if spot is None or not rows:
        return None
    expiries = [atm_expiry([r for r in rows if r.dte == dte], spot)
                for dte in sorted({r.dte for r in rows})]
    close_to_30 = min(expiries, key=lambda x: (abs(x["dte"] - 30), x["dte"]))
    return {"by_expiry": expiries, "nearest_dte": expiries[0]["dte"],
            "near_30_dte": close_to_30["dte"] if abs(close_to_30["dte"] - 30) <= 5 else None}


def atm_summary(atm_data):
    if not atm_data:
        return None
    by_dte = {item["dte"]: item for item in atm_data["by_expiry"]}
    return {"n": len(by_dte),
            "nearest": by_dte[atm_data["nearest_dte"]],
            "near_30": by_dte.get(atm_data["near_30_dte"]),
            **{field: sum(r[field] for r in by_dte.values())
               for field in ("atm_iv_pass", "straddle_pass", "atm_iv_computable",
                             "straddle_computable")}}


def brief(report):
    """Limit log size. The quality-only JSON artifact has the complete breakdown."""
    if "results" not in report:
        return report
    result = dict(report, results={})
    for symbol, item in report["results"].items():
        row = {k: v for k, v in item.items() if k not in ("layers", "atm")}
        if "layers" in item:
            row["core"] = item["layers"]["bands"]["within_5"]["both"]
            row["atm"] = atm_summary(item["atm"])
        result["results"][symbol] = row
    return result


def table_line(values):
    return "| " + " | ".join("—" if value is None else str(value) for value in values) + " |"


def layer_table(bands):
    lines = [
        ("| 分组 | 方向 | 合约 | 快照 | 双边 | IV | Gamma | OI | 量 | 价差 P50 / P90 "
         "| 量加权 IV | OI 加权 Gamma |"),
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for key, group in bands.items():
        label = key.replace("within_", "±").replace("dte_", "DTE ").replace("core_", "±5% DTE ")
        label = label.replace("_", "–") + ("%" if key.startswith("within_") else "")
        for side, m in group.items():
            if side != "both" and key not in ("all", "within_5"):
                continue
            spread = m["spread_pct"]
            lines.append(table_line([
                label, side, m["n"],
                *(m["coverage_pct"][f] for f in ("snapshot", "two_sided", "iv", "gamma", "oi", "volume")),
                f"{spread['p50']} / {spread['p90']}" if spread["n"] else None,
                m["volume_weighted_iv"]["pct"], m["oi_weighted_gamma"]["pct"],
            ]))
    return lines


def summary(report):
    lines = [
        "", "### 核心合约与可用性", "",
        (f"质量 {report['quality_status']} · 时效 {report['timing_status']} · "
         f"正股日期对齐 {report['aligned_symbols']}/{len(report['results'])} · "
         f"纳入分层 {len(report['pooled_symbols'])} 个标的"),
        "", "按合约合并，覆盖率和相对价差单位均为 %。距离分层累积，双边报价要求美东同日。",
        "", *layer_table(report["pooled"]["bands"]), "",
        "#### ATM 质量检查", "",
        "最近与近 30 日依次列出 DTE、IV 和跨式成本的检查结果。通过仅表示满足试采规则。",
        "", "| 标的 | 最近 | 近 30 日 | 到期日数 | IV 可算 / 通过 | 跨式可算 / 通过 |",
        "|---|---|---|---:|---:|---:|",
    ]

    def describe(row):
        if not row:
            return None
        def mark(field):
            if row[field + "_pass"]:
                return "通过"
            return "存疑" if row[field + "_computable"] else "缺失"
        return f"{row['dte']} / {mark('atm_iv')} / {mark('straddle')}"

    details = []
    for name, item in report["results"].items():
        a = atm_summary(item.get("atm"))
        if not a:
            lines.append(table_line([name] + [None] * 5))
            continue
        lines.append(table_line([name, describe(a["nearest"]), describe(a["near_30"]),
                                 a["n"], f"{a['atm_iv_computable']} / {a['atm_iv_pass']}",
                                 f"{a['straddle_computable']} / {a['straddle_pass']}"]))
        details.extend(["", f"<details><summary>{name} 分层与各到期日完整度</summary>", "",
                        *layer_table(item["layers"]["bands"]), "",
                        "| DTE | ±5% 合约 | 收盘附近 IV | 收盘附近 Gamma | 完整合约 | ATM 检查 |",
                        "|---:|---:|---:|---:|---:|---|"])
        for r in item["atm"]["by_expiry"]:
            details.append(table_line([r["dte"], r["core_n"], r["core_near_iv_n"],
                                       r["core_near_gamma_n"], r["core_complete_n"],
                                       ", ".join(r["flags"]) or "通过"]))
        details.extend(["", "</details>"])
    return "\n".join(lines + details)
