"""One close per transition. State contains only facts known at that close."""

from math import isfinite
from .data import RULES, UNIVERSE
from .indicators import NAN

T, A, B, C, P, E, F = (RULES[k] for k in ("tracking", "A", "B", "C", "pivot", "E", "F"))
DONE = {"expired", "invalid", "target", "released"}
LIVE = {"confirmed", "active"}
SNAP = (
    "Open",
    "High",
    "Low",
    "Close",
    "ma20",
    "ma50",
    "slope20",
    "slope50",
    "A",
    "rvol",
    "rsi",
    "dif",
    "hist_delta",
    "QQQ20",
    "sector20",
    "sector5",
    "QQQ5",
    "outdays",
    "upper",
    "lower",
    "width",
    "width_cut",
    "hi20",
    "hi55",
    "lo20",
)


def snapshot(x):
    return {k: x[k] for k in SNAP}


def platform(h, n, line, atr):
    if len(h) < n or any(x is None for x in h[-n:]):
        return False
    recent = h[-B["box"] :]
    if max(x["High"] for x in recent) - min(x["Low"] for x in recent) > B["span"] * atr:
        return False
    hits = []
    for i, x in enumerate(h[-n:]):
        if abs(x["High"] - line) <= B["near"] * atr and (not hits or i - hits[-1] >= B["separation"]):
            hits.append(i)
    return len(hits) >= B["tests"]


def pivots(h, side):
    wing = P["wing"]
    window = h[-(2 * wing + 1) :]
    if len(window) < 2 * wing + 1 or not all(window):
        return None
    key = "Low" if side > 0 else "High"
    pivot = window[wing]
    return pivot if all((x[key] - pivot[key]) * side > 0 for i, x in enumerate(window) if i != wing) else None


def strength(x):
    return (
        x
        and x["Close"] > x["ma50"]
        and x["ma20"] > x["ma50"]
        and x["slope20"] > 0
        and min(x["QQQ20"], x["sector20"]) > 0
        and x["sector20"] > 0
    )


def divergence(h, prior, side):
    p = pivots(h, side)
    if not p or not prior:
        return None
    gap = p["i"] - prior["i"]
    if not P["min_gap"] <= gap <= P["max_gap"]:
        return None
    key, opp = ("Low", "High") if side > 0 else ("High", "Low")
    between = h[-P["wing"] - gap : -P["wing"] - 1]
    if not all(between) or (prior[key] - p[key]) * side <= 0:
        return None
    rsi = (p["rsi"] - prior["rsi"]) * side
    dif = (p["dif"] - prior["dif"]) * side
    if not (rsi >= P["rsi"] or dif > 0):
        return None
    line = max(side * x[opp] for x in between) * side
    return dict(
        pivot_day=p["date"], first=prior["date"], line=line, extreme=p[key], rsi_gain=rsi, dif_gain=dif
    )


def levels(x, e, swings):
    side = e["direction"] or 1
    ref = e["ref"]
    line = ref["line"]
    a = ref["atr"]
    c = x["Close"]
    anchors = {k: x[k] for k in ("ma20", "ma50", "hi20", "lo20", "hi55", "lo55", "hi252", "lo252")}
    anchors.update(frozen=line, **swings)
    below = [(v, k) for k, v in anchors.items() if v <= c]
    above = [(v, k) for k, v in anchors.items() if v > c]
    support, sk = max(below) if below else (None, None)
    resistance, rk = min(above) if above else (None, None)
    zone = [line - a * T["zone"], line + a * T["zone"]]
    stop = ref["stop"] if e["direction"] else None
    ratio = (
        (resistance - c) / (c - stop) if e["direction"] > 0 and resistance and resistance > c > stop else None
    )
    values = {
        "support": support,
        "resistance": resistance,
        "reference": c,
        "invalid": stop,
        "lower": zone[0],
        "upper": zone[1],
    }
    return dict(
        **values,
        support_source=sk,
        resistance_source=rk,
        zone_source=ref["source"],
        atr=a,
        ratio=ratio,
        distance={k: v - c if v is not None else None for k, v in values.items()},
        away=bool(e["direction"]) and side * (c - line) > a * (T["zone"] + T["away"]),
        ma20_today=x["ma20"],
    )


class Tracker:
    def __init__(self, symbol, state=None):
        self.symbol = symbol
        self.state = state or dict(i=-1, h=[], events={}, quiet={}, swings={}, broken={}, count=None)

    def step(self, day, x, peer, regime):
        st = self.state
        st["i"] += 1
        i = st["i"]
        h = st["h"]
        prev = h[-1] if h else None
        ev = st["events"]
        quiet = st["quiet"]
        today = []
        for k, e in list(ev.items()):
            if e["state"] in DONE:
                quiet[k] = [0, e["ref"]["line"]]
                del ev[k]
        if not x or not isfinite(x["Close"]) or not x["A"] > 0 or not isfinite(x["rvol"]):
            h.append(None)
            del h[: -max(max(B["cycles"]), P["max_gap"] + 2 * P["wing"] + 1)]
            for e in ev.values():
                e["history"].append([day, "pending"])
                today.append(dict(e, state="pending", history=e["history"].copy(), next="缺数据，待核验"))
            return today
        y = dict(snapshot(x), date=day, i=i)
        c, low, hi, a, v, ma = x["Close"], x["Low"], x["High"], x["A"], x["rvol"], x["ma20"]
        before = prev["Close"] if prev else NAN
        entered = set()
        triggers = set()

        def open_event(k, sub, state, line, source, side=1, stop=None, window=None, extra=None, new=False):
            triggers.add(k)
            if k in ev or (k in quiet and not new):
                return
            if stop is None:
                stop = line - (side or 1) * a * T["stop"]
            ref = dict(day=day, atr=a, line=line, source=source, stop=stop, volume=v, **(extra or {}))
            identity = UNIVERSE["stocks"].get(self.symbol, {}).get("id", "US-" + self.symbol)
            ev[k] = dict(
                id=f"{identity}/{k}/{side}/{day}/{RULES['version']}",
                symbol=self.symbol,
                key=k,
                family=k[0],
                direction=side,
                known=day,
                start=i,
                price=c,
                ref=ref,
                trigger=snapshot(x),
                subtype=sub,
                state=state,
                history=[],
                window=window or T["candidate"],
                next="",
                reason=sub,
                confirm_day=None,
                invalid_day=None,
                peer_gap=peer.get("gap"),
            )
            entered.add(k)
            quiet.pop(k, None)

        def confirm(e, sub=None):
            if e["confirm_day"]:
                return
            e.update(
                state="confirmed",
                confirmed=i,
                confirm_day=day,
                confirm_price=c,
                confirm_volume=v,
                confirm_snapshot=snapshot(x),
                window=T["confirmed"],
                next="跟踪失效线及观察目标",
            )
            if sub:
                e["subtype"] = sub
                e["reason"] = sub

        def end(e, state, reason):
            e.update(state=state, reason=reason, next="结束跟踪", end_day=day)
            if state == "invalid":
                e["invalid_day"] = day

        # Risk first. Broken lines remain fixed across the retest window.
        heavy = v >= F["volume"]
        risk = {}
        for label, key in (("50", "ma50"), ("20", "lo20")):
            line = x[key]
            prior = prev["ma50"] if prev and label == "50" else line
            crossed = before >= prior and c < line - T["stop"] * a
            if crossed:
                st["broken"][label] = (i, line, a)
            risk["break" + label] = (crossed and heavy, line)
            j, b, atr = st["broken"].get(label, (-100, NAN, NAN))
            risk["rebound" + label] = (
                0 < i - j <= F["rebound"]
                and low <= b + F["reject"] * atr
                and hi >= b - F["reject"] * atr
                and c < b
                and c < before,
                b,
            )
        risk.update(
            drop=(heavy and before - c >= F["drop"] * a, before),
            reject=(
                x["slope20"] < 0
                and hi >= ma - F["reject"] * a
                and low <= ma + F["reject"] * a
                and c < ma
                and c < before,
                ma,
            ),
            decay=(c < ma < x["ma50"] and x["slope20"] < 0 and x["slope50"] < 0, ma),
            stall=(
                hi >= x["hi20"] - F["near_high"] * a and heavy and abs(c - before) <= F["stall_return"] * a,
                x["hi20"],
            ),
            hot=(x["rsi"] >= F["hot_rsi"] and c - ma >= F["hot_atr"] * a, ma),
            middle=(
                v >= A["heavy"] and x["Open"] - c >= A["bear_body"] * a and c < ma and before >= prev["ma20"]
                if prev
                else False,
                ma,
            ),
        )
        severe = any(risk["break" + n][0] for n in ("20", "50"))
        for sub, (hit, line) in risk.items():
            if hit:
                open_event("F:" + sub, sub, "confirmed", line, sub, -1)
        # Existing signals are checked for failure before upgrade.
        for k, e in list(ev.items()):
            ref = e["ref"]
            side = e["direction"]
            if k.startswith("F:") and k != "F:top":
                hit = risk[e["subtype"]][0]
                e["clear"] = 0 if hit else e.get("clear", 0) + 1
                if e["clear"] >= F["release"] or (not hit and c > ref["stop"]):
                    end(e, "released", "收复冻结线或连续解除")
                elif k not in entered:
                    e["state"] = "active"
                e["next"] = "反弹观察冻结线，收复失效线或连续解除后结束"
                continue
            if side and (
                (c - ref["stop"]) * side < 0 or (k == "A" and heavy and c < x["ma50"] - T["stop"] * a)
            ):
                end(e, "invalid", "收盘越过失效线")
            elif e["confirm_day"]:
                if (c - e["confirm_price"]) * side >= T["target_atr"] * ref["atr"]:
                    end(e, "target", "达到观察目标")
                elif i - e["confirmed"] > e["window"]:
                    end(e, "expired", "跟踪期结束")
                else:
                    e["state"] = "active"
            elif i - e.get("touched", e["start"]) > e["window"]:
                end(e, "expired", "等待超期")

        prior_strong = bool(strength(prev))
        touch = hi >= ma - A["touch"] * a and low <= ma + A["touch"] * a
        approach = (
            ma <= c <= ma + A["approach"] * a
            and len(h) >= A["pullback"]
            and all(h[-A["pullback"] :])
            and c < max(r["High"] for r in h[-A["pullback"] :])
        )
        if prior_strong and (touch or approach):
            open_event("A", "near", "near", ma, "MA20", extra={"strength": dict(prev)})
        e = ev.get("A")
        if e and e["state"] not in DONE and not e["confirm_day"]:
            if "touched" not in e and touch:
                if st["count"] is not None:
                    st["count"] += 1
                e.update(state="candidate", subtype="pullback", touched=i, window=A["confirm"])
                e["ref"].update(
                    day=day,
                    atr=a,
                    line=ma,
                    high=hi,
                    low=low,
                    volume=v,
                    dry=v <= A["dry"],
                    stop=low - T["stop"] * a,
                    number=st["count"],
                )
            r = e["ref"]
            e["next"] = "等触及 MA20 带"
            if "touched" in e:
                e["next"] = f"收回 MA20 且收盘超过 {r['high']:.2f}"
                if c > ma and (
                    (e["touched"] == i and hi > low and (c - low) / (hi - low) >= A["close_fraction"])
                    or (e["touched"] < i and c > r["high"])
                ):
                    confirm(e, "pullback")
        if c > x["hi20"]:
            st["count"] = 0

        for n in B["cycles"]:
            k = f"B{n}"
            line = x[f"hi{n}"]
            if not isfinite(line):
                continue
            if c >= line - B["near"] * a or hi > line:
                sub = "low_volume" if c > line else "intraday" if hi > line else "near"
                open_event(
                    k,
                    sub,
                    "near",
                    line,
                    k,
                    new=k in quiet and abs(quiet[k][1] - line) > B["near"] * a,
                    extra=dict(platform=platform(h, n, line, a), cycle=n),
                )
            e = ev.get(k)
            if not e or e["state"] in DONE:
                continue
            if not e["confirm_day"]:
                # Daily breakout test uses the current prior-N high. Freeze only the trigger.
                if c > line and v >= B["volume"]:
                    e["ref"].update(
                        line=line,
                        atr=a,
                        day=day,
                        volume=v,
                        stop=line - T["stop"] * a,
                        platform=platform(h, n, line, a),
                    )
                    confirm(e, "platform" if e["ref"]["platform"] else "breakout")
                else:
                    e["subtype"] = "low_volume" if c > line else "intraday" if hi > line else "near"
                    e["next"] = f"收盘严格突破 {line:.2f} 且量比 ≥ {B['volume']}"
            elif 0 < i - e["confirmed"] <= B["retest"]:
                b = e["ref"]["line"]
                pad = e["ref"]["atr"] * B["near"]
                if low <= b + pad and hi >= b - pad and c >= b and not e.get("retest_day"):
                    e.update(subtype="retest", retest_day=day, retest_volume=v)
        if x["squeeze"] == 1:
            open_event("C", "squeeze", "candidate", ma, "布林中轨", 0)
        e = ev.get("C")
        if e and e["state"] == "candidate":
            e["window"] = C["window"]
            e["next"] = f"带宽扩大且收盘越外轨，量比 ≥ {C['volume']}"
            if (
                prev
                and i > e["start"]
                and x["width"] > prev["width"]
                and v >= C["volume"]
                and (c > x["upper"] or c < x["lower"])
            ):
                side = 1 if c > x["upper"] else -1
                e["direction"] = side
                line = x["upper" if side > 0 else "lower"]
                e["ref"].update(
                    day=day, line=line, source="布林外轨", atr=a, stop=line - side * T["stop"] * a
                )
                confirm(e, "expand_up" if side > 0 else "expand_down")
        for k, side in (("D", 1), ("F:top", -1)):
            window = h + [y]
            pivot = pivots(window, side)
            if pivot:
                div = divergence(window, st["swings"].get(k), side)
                st["swings"][k] = pivot
                if div:
                    open_event(
                        k,
                        "divergence",
                        "candidate",
                        div.pop("line"),
                        "颈线",
                        side,
                        div["extreme"] - side * T["stop"] * a,
                        P["window"],
                        div,
                        new=True,
                    )
            e = ev.get(k)
            if e and e["state"] == "candidate":
                r = e["ref"]
                e["next"] = f"收盘{'突破' if side > 0 else '跌破'}颈线 {r['line']:.2f}"
                if (c - r["stop"]) * side < 0:
                    end(e, "invalid", "二次拐点失守")
                elif i > e["start"] and (c - r["line"]) * side > 0:
                    confirm(e, "reversal")
        strong = (
            all(x[k] > 0 for k in ("QQQ5", "QQQ20", "sector5", "sector20")) and x["outdays"] >= E["beats"]
        )
        if strong:
            subtype = (
                "defensive"
                if x["trend20"] < 0
                else "repair"
                if prev and before <= prev["ma20"] and c > ma
                else "leader"
                if peer.get("rank") == 1 and peer["n"] >= 3
                else "resilient"
                if regime == "down"
                else "relative"
            )
            open_event("E", subtype, "confirmed", ma, "MA20")
            if ev.get("E") and ev["E"]["state"] not in DONE:
                ev["E"]["subtype"] = subtype
        elif (
            ev.get("E")
            and ev["E"]["state"] not in DONE
            and all(isfinite(x[k]) for k in ("QQQ5", "QQQ20", "sector5", "sector20", "outdays"))
        ):
            end(ev["E"], "released", "超额条件解除")
        for k in list(quiet):
            quiet[k][0] = 0 if k in triggers else quiet[k][0] + 1
            if quiet[k][0] >= T["rearm"]:
                del quiet[k]
        h.append(y)
        del h[: -max(max(B["cycles"]), P["max_gap"] + 2 * P["wing"] + 1)]
        swings = {key: p[key] for k, key in (("D", "Low"), ("F:top", "High")) if (p := st["swings"].get(k))}
        for k, e in ev.items():
            if e["state"] == "confirmed" and not e["confirm_day"]:
                confirm(e)
            e["history"].append([day, e["state"]])
            e["remaining"] = e["window"] - (i - e.get("confirmed", e.get("touched", e["start"])))
            e["conflict"] = bool(e["direction"] == 1 and (severe or risk["middle"][0]))
            e["levels"] = levels(x, e, swings)
            if e["state"] in LIVE:
                if k.startswith("F:") and k != "F:top":
                    e["next"] = f"观察反弹至 {e['ref']['line']:.2f}，收复失效线或连续 {F['release']} 日解除"
                else:
                    target = e["confirm_price"] + e["direction"] * T["target_atr"] * e["ref"]["atr"]
                    e["next"] = f"观察目标 {target:.2f}，剩余跟踪 {e['remaining']} 日"
            if not e["direction"]:
                e["levels"]["invalid"] = None
            today.append(dict(e, ref=e["ref"].copy(), history=e["history"].copy()))
        return today
