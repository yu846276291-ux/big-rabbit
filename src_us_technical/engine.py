"""The single path for daily decisions and for historical reconstruction."""

import math
import pandas as pd
from .data import coverage
from .indicators import market, prepare, peers
from .signals import Tracker
from .scoring import score, select


def clean(x, missing=None):
    if isinstance(x, float):
        return x if math.isfinite(x) else missing
    if isinstance(x, dict):
        return {k: clean(v, missing) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v, missing) for v in x]
    if x is pd.NA or x is pd.NaT:
        return missing
    return x


def restore(x):
    if isinstance(x, dict):
        return {k: restore(v) for k, v in x.items()}
    if isinstance(x, list):
        return [restore(v) for v in x]
    return float("nan") if x == "__nan__" else x


def observations(frames, offset):
    cols = {s: list(f) for s, f in frames.items()}
    streams = {s: f.iloc[offset:].itertuples(index=False, name=None) for s, f in frames.items()}
    for _ in range(len(next(iter(frames.values()))) - offset):
        yield {s: dict(zip(cols[s], next(it))) for s, it in streams.items()}


def transitions(events, day):
    for e in events:
        hist = e["history"]
        now = e["state"]
        before = hist[-2][1] if len(hist) > 1 else None
        if before != now or e.get("retest_day") == day:
            yield dict(
                symbol=e["symbol"],
                id=e["id"],
                key=e["key"],
                before=before,
                state=now,
                subtype=e["subtype"],
                reason=e["reason"],
            )


class Scanner:
    def __init__(self, prices, days, state=None):
        self.days = days
        self.frames = prepare(prices, days)
        state = state or {}
        self.last = state.get("last")
        self.trackers = {s: Tracker(s, state.get("symbols", {}).get(s)) for s in sorted(self.frames)}

    def state(self):
        return dict(last=self.last, symbols={s: t.state for s, t in self.trackers.items()})

    def run(self):
        start = self.days.index(self.last) + 1 if self.last else 0
        for day, all_rows in zip(self.days[start:], observations(self.frames, start)):
            current = {s: x for s, x in all_rows.items() if math.isfinite(x["Close"])}
            quality = coverage(
                current,
                computable=[
                    s for s, x in current.items() if math.isfinite(x["hi252"]) and math.isfinite(x["rvol"])
                ],
            )
            regime = market(current)
            peer = peers(current)
            results = {}
            changes = []
            for s, t in self.trackers.items():
                x = current.get(s)
                p = peer.get(s, {})
                events = t.step(day, x, p, regime["state"])
                changes.extend(transitions(events, day))
                if x or events:
                    results[s] = score(s, all_rows[s], events, p)
            lists = select(results, quality["status"] == "blocked")
            self.last = day
            yield dict(
                date=day,
                coverage=quality,
                market=regime,
                rows=all_rows,
                results=results,
                lists=lists,
                changes=changes,
            )
