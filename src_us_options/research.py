"""Private V1.2 calculations. Volatility is an annual fraction, spreads and moves are %."""
import itertools
from collections import Counter
from datetime import date, datetime, timedelta
from math import erf, fsum, isfinite, log, sqrt
from statistics import stdev

from src_us_options import analysis as a

TENORS = (7, 14, 21, 30)
BUCKETS = ((1, 7), (8, 14), (15, 21), (22, 35))
SIDES = ("call", "put")


def metric(value=None, status=None, **extra):
    if value is not None and not a.number(value):
        value, status = None, "invalid_number"
    return {"value": value, "status": status or ("ok" if value is not None else "missing"), **extra}


def realized(prices, sessions, spot):
    """Only consecutive scheduled dates can contribute. Duplicate bars are already removed."""
    aligned = bool(sessions and spot and prices.get(sessions[-1]) == spot)
    values = []
    if aligned:
        for d in reversed(sessions[-61:]):
            if d not in prices or prices[d] <= 0:
                break
            values.append(float(prices[d]))
    returns = [log(x) - log(y) for x, y in itertools.pairwise(values)]
    result = {}
    for n in (5, 10, 20, 60):
        value = stdev(returns[:n]) * sqrt(252) if len(returns) >= n else None
        result[str(n)] = metric(value, "ok" if value is not None else
                                "short_history" if aligned else "unaligned_end",
                                n=min(n, len(returns)), required=n)
    result["return_1d"] = metric(values[0] / values[1] - 1 if returns else None)
    return result


def model_iv(kind, s, k, days, mid):
    """European, zero rates and yield, ACT/365. Diagnostic only, never fills missing IV."""
    if kind == "put":
        s, k = k, s
    if not max(s - k, 0) < mid < s:
        return None
    lo, hi = 0., 10.
    for _ in range(50):
        sigma = (lo + hi) / 2
        vol = sigma * sqrt(days / 365)
        d1 = log(s / k) / vol + vol / 2
        price = (s * (1 + erf(d1 / sqrt(2))) - k * (1 + erf((d1 - vol) / sqrt(2)))) / 2
        if price > mid:
            hi = sigma
        else:
            lo = sigma
    return sigma if abs(price - mid) < 1e-7 else None


def diagnosis(call, put, spot, dte, flags):
    out = {"flags": list(flags), "short_dte": dte <= 7, "feed": "indicative",
           "model": "european_zero_carry_diagnostic", "model_gap": None,
           "provider_minus_model_gap": None, "outside_spread_parity": None,
           "gap_seconds": None, "call_spread_pct": None, "put_spread_pct": None}
    for leg in (call, put):
        if leg:
            out[leg.kind + "_spread_pct"] = leg.spread
    if not call or not put or not call.quote_time or not put.quote_time:
        return out
    out["gap_seconds"] = abs((call.quote_time - put.quote_time).total_seconds())
    if not call.near or not put.near:
        return out
    s, k = float(spot), float(call.strike)
    residual = (call.mid - put.mid) - (s - k)
    half_width = (call.mid * call.spread + put.mid * put.spread) / 200
    out["outside_spread_parity"] = abs(residual) > half_width + 1e-10
    c, p = (model_iv(x.kind, s, k, dte, x.mid) for x in (call, put))
    if c is not None and p is not None:
        out["model_gap"] = c - p
        if call.iv and put.iv:
            out["provider_minus_model_gap"] = (call.iv - put.iv) - (c - p)
    return out


def covers_event(close, expiry, event=None):
    """Reserved for a verified source supplying aware timestamps and actual expiry close."""
    if not event or event.get("verified") is not True or not event.get("source"):
        return False
    known, released, end = (event.get(k) for k in ("known_at", "release_at", "expiry_close"))
    if any(not isinstance(x, datetime) or x.utcoffset() is None for x in (known, released, end)):
        return False
    return known <= close < released <= end and end.astimezone(close.tzinfo).date() == expiry


def term(rows, spot, close, event=None):
    screen = a.atm_expiry(rows, spot)
    closest, _, pair = a.atm_pair(rows)
    c, p = pair.get("call"), pair.get("put")
    iv, cost = a.pair_values(c, p, spot)
    days = closest.dte
    expiry = close.date() + timedelta(days=days)
    ok, usable = screen["atm_iv_pass"], screen["straddle_pass"]
    change = float(spot) * cost / 100 if usable else None
    interval = [float(spot) - change, float(spot) + change] if usable else None
    # The raw leg IVs are diagnostic, including where the pair is rejected.
    def leg(x):
        return metric(x.iv, "ok" if ok else "diagnostic_only") if x and x.iv else metric()
    return {
        "dte": days, "expiry": str(expiry),
        "iv": metric(iv) if ok else metric(None, "rejected"),
        "call_iv": leg(c), "put_iv": leg(p),
        "call_minus_put": metric(c.iv - p.iv, "ok" if ok else "diagnostic_only")
        if c and p and c.iv and p.iv else metric(),
        "move_pct": metric(cost if usable else None, "ok" if usable else "rejected",
                           price_range=interval, earnings=usable and covers_event(close, expiry, event)),
        "diagnosis": diagnosis(c, p, spot, days, screen["flags"]),
    }


def fixed(curve, target):
    """Strict bracketing, no extrapolation, no crossing a rejected exact tenor."""
    if target in curve:
        return {**curve[target]["iv"], "method": "exact", "sources": [target], "dte": target}
    lo = max((d for d in curve if d < target), default=None)
    hi = min((d for d in curve if d > target), default=None)
    if not lo or not hi:
        return metric(None, "unbracketed", dte=target, method="none", sources=[])
    info = {"sources": [lo, hi], "dte": target, "method": "total_variance"}
    x, y = curve[lo]["iv"]["value"], curve[hi]["iv"]["value"]
    if x is None or y is None:
        return metric(None, "rejected_anchor", **info)
    w1, w2 = x * x * lo, y * y * hi
    if w2 < w1 or not isfinite(w2):
        return metric(None, "invalid_variance", **info)
    return metric(sqrt((w1 + (w2 - w1) * (target - lo) / (hi - lo)) / target), **info)


def surface(rows, spot, close, events=None):
    curve = {}
    if spot:
        for d in sorted({r.dte for r in rows}):
            event = (events or {}).get(str(close.date() + timedelta(days=d)))
            curve[d] = term([r for r in rows if r.dte == d], spot, close, event)
    targets = {"nearest": min(curve, default=None)}
    for d in TENORS:
        k = min(curve, key=lambda x: (abs(x - d), x), default=None)
        targets[str(d)] = k if k and abs(k - d) <= 5 else None
    actual = {label: curve.get(d) for label, d in targets.items()}
    selection = {k: {"status": "selected" if t else "unaligned_spot" if not spot else "no_expiry",
                     "iv": t["iv"]["status"] if t else "missing",
                     "straddle": t["move_pct"]["status"] if t else "missing"}
                 for k, t in actual.items()}
    interp = {str(d): fixed(curve, d) for d in TENORS}
    def slope(x, y):
        return metric(x - y if x is not None and y is not None else None)
    short, medium = actual["7"], actual["30"]
    return {"actual": actual, "selection": selection, "fixed": interp,
            "short_minus_medium": slope(short["iv"]["value"] if short else None,
                                        medium["iv"]["value"] if medium else None),
            "fixed_7_minus_30": slope(interp["7"]["value"], interp["30"]["value"]),
            "expiries": list(curve.values())}


def weighted_iv(rows, field, asof=None):
    rows = [r for r in rows if r.distance is not None and r.distance <= 5]
    known = [(r, getattr(r, field)) for r in rows if getattr(r, field) is not None
             and (field != "oi" or asof and r.oi_date == asof)]
    usable = [(r.iv, w) for r, w in known if w > 0 and r.near and r.iv and r.spread <= 20]
    denom = sum(w for _, w in usable)
    total = sum(w for _, w in known)
    value = fsum(iv * (w / denom) for iv, w in usable) if denom else None
    return metric(value, "no_usable_weight" if not denom else
                  "partial" if denom < total or len(rows) > len(known) else "ok",
                  denominator=denom, known_weight=total, coverage_pct=a.pct(denom, total),
                  missing_n=len(rows) - len(known), zero_n=sum(w == 0 for _, w in known),
                  eligible_n=len(usable), asof=asof)


def ratio(rows, field, asof=None):
    sides = {}
    for side in SIDES:
        part = [r for r in rows if r.kind == side]
        known = [getattr(r, field) for r in part if getattr(r, field) is not None
                 and (field != "oi" or asof and r.oi_date == asof)]
        sides[side] = {"sum": sum(known) if known else None, "n": len(part),
                       "known_n": len(known), "missing_n": len(part) - len(known),
                       "coverage_pct": a.pct(len(known), len(part))}
    call, put = (sides[k]["sum"] for k in SIDES)
    gap = (round(sides["put"]["coverage_pct"] - sides["call"]["coverage_pct"], 2)
           if all(x["n"] for x in sides.values()) else None)
    status = ("missing_side" if call is None or put is None else "zero_calls" if not call else
              "partial" if any(v["missing_n"] for v in sides.values()) else "ok")
    value = put / call if put is not None and call else None
    return metric(value, status, **sides, asof=asof, coverage_gap_pp=gap,
                  asymmetric=gap != 0 if gap is not None else None)


def groups(rows):
    yield "all", rows
    yield "core", [r for r in rows if r.distance is not None and r.distance <= 5]
    for lo, hi in BUCKETS:
        yield f"{lo}_{hi}", [r for r in rows if lo <= r.dte <= hi]


def positions(rows, spot, day, sessions, asof):
    lag = (day - date.fromisoformat(asof)).days
    counts = ratio(rows, "oi", asof)
    result = {"asof": asof, "lag_days": lag, "lag_sessions": sessions[::-1].index(asof)
              if asof in sessions else None, "stale": lag > 0, "sides": {}}
    for side in SIDES:
        part = [r for r in rows if r.kind == side and r.oi_date == asof and r.oi is not None]
        size = counts[side]
        total = size["sum"]
        by_strike, by_expiry = Counter(), Counter()
        for r in part:
            by_strike[r.strike] += r.oi
            by_expiry[str(day + timedelta(days=r.dte))] += r.oi
        top = [{"strike": float(k), "oi": by_strike[k],
                "distance": float(k - spot) if spot else None,
                "distance_pct": float((k - spot) * 100 / spot) if spot else None}
               for k in sorted(by_strike, key=lambda k: (-by_strike[k], k))[:5] if by_strike[k]]
        concentration, distribution = {}, {}
        for width in (5, 10):
            band = [r for r in part if r.distance is not None and r.distance <= width]
            concentration[str(width)] = a.pct(sum(r.oi for r in band), total) if spot else None
            distribution[str(width)] = {
                "below_pct": a.pct(sum(r.oi for r in band if r.strike < spot), total),
                "at_pct": a.pct(sum(r.oi for r in band if r.strike == spot), total),
                "above_pct": a.pct(sum(r.oi for r in band if r.strike > spot), total),
            } if spot and total else None
        state = ("missing" if total is None else "zero_total" if total == 0 else
                 "partial" if size["missing_n"] else "ok")
        result["sides"][side] = {**size, "status": state, "top": top, "within_pct": concentration,
                                 "around_spot": distribution,
                                 "expiry_pct": {d: a.pct(v, total) for d, v in sorted(by_expiry.items())}}
    return result


def compute(rows, spot, close, sessions, prices, *, events=None):
    day = close.date()
    dates = sorted({r.oi_date for r in rows if r.oi_date and r.oi is not None
                    and r.oi_date <= str(day)})
    asof = dates[-1] if dates else None
    rv = realized(prices, sessions, spot)
    iv = surface(rows, spot, close, events)
    near = iv["actual"]["30"]
    x, y = near["iv"]["value"] if near else None, rv["20"]["value"]
    comparable = x is not None and y is not None
    ratio_set = {k: {"volume": ratio(part, "volume", str(day)), "oi": ratio(part, "oi", asof)}
                 for k, part in groups(rows)}
    return {
        "status": "ok" if rows and spot else "incomplete_inputs", "iv": iv, "rv": rv,
        "iv30_minus_rv20": metric(x - y if comparable else None),
        "iv30_over_rv20": metric(x / y if comparable and y else None,
                                  "zero_rv" if y == 0 else None),
        "weighted_iv": {"volume": weighted_iv(rows, "volume"), "oi": weighted_iv(rows, "oi", asof)},
        "pcr": ratio_set, "oi_asof": asof,
        "oi_status": "missing" if not asof else "lagged" if asof < str(day) else "current",
        "oi_dates": len(dates),
        "positions": {d: positions(rows, spot, day, sessions, d) for d in dates},
    }
