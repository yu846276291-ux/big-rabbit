"""Only fill past NYSE sessions. A current quote must come from the live feed."""
import json
import logging
from math import isclose, isfinite
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def archived(day, root=ROOT):
    path = root / "data/us_daily" / f"{day}.json"
    if not path.is_file():
        return {}
    doc = json.loads(path.read_bytes())
    if doc.get("date") != str(day) or doc.get("schema_version") != 2:
        return {}
    rows = [*doc["stocks"].values(), *doc["benchmarks"], *doc["sectors"], *doc["themes"]]
    return {r["symbol"]: (r["close"], r["volume"]) for r in rows
            if r.get("data_date") == str(day) and positive(r.get("close")) and positive(r.get("volume"))}


def positive(x):
    return isinstance(x, (int, float)) and isfinite(x) and x > 0


def agrees(price, other):
    return positive(price) and positive(other) and isclose(price, other, abs_tol=.0051, rel_tol=1e-6)


class History:
    def __init__(self, sessions, root=ROOT):
        self.days = sessions
        self.root = root
        self.cache = {}
        self.used = {}

    def row(self, day, symbol):
        if day not in self.cache:
            self.cache[day] = archived(day, self.root)
        return self.cache[day].get(symbol)

    def restore(self, symbol, bars):
        # Compare a live close before the gap with its original archive.
        # A later split would put the archived bar on a different price scale.
        if bars.empty or not bars.index.is_unique:
            return bars
        aligned = bars.reindex(self.days)
        gaps = aligned.Close.isna() | aligned.Volume.isna() | aligned.Volume.eq(0)
        if not gaps.iloc[1:-1].any():
            return bars
        anchor = None
        for day, missing in gaps.iloc[:-1].items():
            if not missing:
                anchor = day if pd.notna(aligned.at[day, "Close"]) else None
                continue
            if anchor is None:
                continue
            base, saved = self.row(anchor, symbol), self.row(day, symbol)
            if not base or not saved or not agrees(float(aligned.at[anchor, "Close"]), base[0]):
                continue
            close, vol = aligned.loc[day, ["Close", "Volume"]]
            if (pd.isna(close) or agrees(float(close), saved[0])) and (pd.isna(vol) or vol in (0, saved[1])):
                bars.loc[day, ["Close", "Volume"]] = [saved[0] if pd.isna(close) else close, saved[1]]
                self.used.setdefault(str(day), set()).add(symbol)
        return bars.sort_index()

    def summary(self):
        for day, names in self.used.items():
            logging.info("Yahoo 历史日线缺失 %s，按同日归档恢复 %d 只，样例 %s",
                         day, len(names), sorted(names)[:5])
