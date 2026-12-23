"""Calendar-indexed private history. Never shift a window to fill a missing day."""
import itertools
from statistics import median

from src_us_options.analysis import number, pct
from src_us_options.research import SIDES, metric

WINDOWS = (20, 60, 120, 252)
IV_SERIES = ("weighted_volume", "iv30", "fixed30")
LOOKBACK = 60
MINIMUM = 20
Z = 3.5


def frame(item):
    """Compact inputs for future windows. Keep quality with each observed series."""
    iv = item["iv"]
    f = {"asof": item["oi_asof"], "poor": [], "return": item["rv"]["return_1d"]["value"],
         "slope": iv["short_minus_medium"]["value"]}
    for label, t in iv["actual"].items():
        for key, field in (("iv", "iv"), ("move", "move_pct")):
            f[key + label] = t[field]["value"] if t else None
        for side in SIDES:
            f["iv_" + side + "_" + label] = (t[side + "_iv"]["value"] if t
                                                and t["iv"]["status"] == "ok" else None)
    for k, m in iv["fixed"].items():
        f["fixed" + k] = m["value"]
    for k, m in item["weighted_iv"].items():
        f["weighted_" + k] = m["value"]
        if ((m["coverage_pct"] or 0) < 80 or
                m["missing_n"] > m["eligible_n"] + m["zero_n"]):
            f["poor"].append("weighted_" + k)
    for group, ratios in item["pcr"].items():
        for field, m in ratios.items():
            name = field + "_" + group
            f[name] = m["value"]
            if (min(m[s]["coverage_pct"] or 0 for s in SIDES) < 50
                    or abs(m["coverage_gap_pp"] or 0) > 10):
                f["poor"].append(name)
    vol = item["pcr"]["all"]["volume"]
    units = [vol[s]["sum"] for s in SIDES]
    f["contracts"] = sum(units) if None not in units else None
    if "volume_all" in f["poor"]:
        f["poor"].append("contracts")
    pos = item["positions"].get(f["asof"])
    for side in SIDES:
        s = pos["sides"][side] if pos else None
        f["oi_" + side] = s["sum"] if s else None
        if not s or (s["coverage_pct"] or 0) < 50:
            f["poor"].append("oi_" + side)
        for width in ("5", "10"):
            key = "oi_" + side + width
            f[key] = s["within_pct"][width] if s else None
            if not s or (s["coverage_pct"] or 0) < 50:
                f["poor"].append(key)
    return f


def changes(series, key, horizons):
    cur = series[-1]
    out = {}
    for n in horizons:
        prev = series[-n - 1] if len(series) > n else {}
        x, y = cur.get(key), prev.get(key)
        valid = x is not None and y is not None
        poor = any(key in row.get("poor", ()) for row in (cur, prev))
        out[str(n)] = metric(x - y if valid else None,
                             "missing_endpoint" if not valid else "low_coverage" if poor else "ok",
                             base_date=prev.get("date"))
    return out


def oi_history(series, sessions):
    """Map observations to actual OI sessions, with no change on repeated or regressing dates."""
    asof = series[-1].get("asof")
    if not asof or asof not in sessions:
        return [{}], "unknown_oi_date"
    old = {}
    for row in series[:-1]:
        d = row.get("asof")
        if d and d <= row["date"]:
            old[d] = dict(row, date=d)
    if old and max(old) >= asof:
        return [{}], "repeated_or_older"
    end = sessions.index(asof)
    result = [dict(series[-1], date=asof)]
    for d in reversed(sessions[:end]):
        if d not in old:
            break
        result.append(old[d])
    return result[::-1], "ok" if len(result) > 1 else "not_consecutive"


def location(series, field, window, *, research=False):
    """The denominator is the fixed calendar window, including today's session."""
    def valid(row):
        return number(row.get(field)) and row[field] > 0 and field not in row.get("poor", ())
    subset = [r[field] for r in series[-window:] if valid(r)]
    n = len(subset)
    threshold = 80 if research else 100
    minimum = (window * threshold + 99) // 100
    out = {"n": n, "required": window, "minimum_n": minimum, "minimum_pct": threshold,
           "missing_n": window - n, "missing_pct": pct(window - n, window),
           "coverage_pct": pct(n, window), "reliability": "insufficient",
           "percentile": None, "rank": None}
    if n < minimum:
        return dict(out, status="short_history")
    if not valid(series[-1]):
        return dict(out, status="missing_today")
    x = series[-1][field]
    out["reliability"] = "full" if n == window else "partial"
    lower, upper = min(subset), max(subset)
    out["percentile"] = 100 * sum(v < x for v in subset) / n
    if upper == lower:
        return dict(out, status="flat_range")
    return dict(out, rank=100 * (x - lower) / (upper - lower), status="ok")


def detect(series, key, delta=True, up_only=False):
    """Causal robust score. Prior observations only, no artificial scale on constant data."""
    def read(row):
        return row.get(key) if key not in row.get("poor", []) else None
    values = [read(row) for row in series[-(LOOKBACK + 2):]]
    if delta:
        values = [b - a if a is not None and b is not None else None
                  for a, b in itertools.pairwise(values)]
    prior = [v for v in values[:-1][-LOOKBACK:] if v is not None]
    x = values[-1] if values else None
    out = {"basis": key, "operation": "difference" if delta else "level",
           "n": len(prior), "minimum": MINIMUM, "window": LOOKBACK, "threshold": Z,
           "observed": x, "median": None, "mad": None, "score": None, "direction": None,
           "quality": "low_coverage" if key in series[-1].get("poor", ()) else
                      "missing" if x is None else "screened"}
    if x is None or len(prior) < MINIMUM:
        return dict(out, status="unavailable" if x is None else "short_history")
    center = median(prior)
    mad = median(abs(v - center) for v in prior)
    out.update(median=center, mad=mad)
    if not mad:
        return dict(out, status="flat_history")
    score = (x - center) / (1.4826 * mad)
    if score >= Z and x > 0:
        out["direction"] = "up"
    elif not up_only and score <= -Z and x < 0:
        out["direction"] = "down"
    return dict(out, status="ok", score=score)


def enrich(item, current, earlier, sessions):
    day = sessions[-1]
    prior = [dict(earlier.get(d, {}), date=d) for d in sessions[:-1] if d < day]
    series = prior + [dict(current, date=day)]
    oi, state = oi_history(series, sessions)
    item["oi_change_status"] = state
    trends = item["changes"] = {}
    for k in current:
        if k.startswith(("iv", "fixed", "weighted")):
            trends[k] = changes(series, k, (1, 5, 10))
        elif k.startswith("volume_"):
            trends[k] = changes(series, k, (1, 5, 10, 20))
        elif k.startswith("oi_"):
            trends[k] = changes(oi, k, (1, 5, 10, 20))
    for name in ("history", "research_history"):
        item[name] = {k: {str(w): location(series, k, w, research=name == "research_history")
                          for w in WINDOWS} for k in IV_SERIES}
    checks = {
        "iv_change": detect(series, "iv30"),
        "term_inversion": detect(series, "slope", delta=False, up_only=True),
        "volume_pcr": detect(series, "volume_all"),
        "core_pcr": detect(series, "volume_core"),
        "oi_pcr": detect(oi, "oi_all"),
        "volume_surge": detect(series, "contracts", delta=False, up_only=True),
        "move_expansion": detect(series, "move30", up_only=True),
        "call_concentration": detect(oi, "oi_call5"),
        "put_concentration": detect(oi, "oi_put5"),
    }
    ret, change = current.get("return"), checks["iv_change"]
    together = (ret is not None and ((ret > 0 and change["direction"] == "up")
                                     or (ret < 0 and change["direction"] == "down")))
    checks["spot_iv_same_direction"] = {
        **change, "stock_return": ret, "direction": change["direction"] if together else None,
        "status": change["status"] if ret is not None else "missing_return",
    }
    item["monitor"] = checks
