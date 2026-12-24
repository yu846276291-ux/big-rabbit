"""Date-aligned Yahoo bars, distinct from the daily report close-only feed."""

from datetime import datetime, timedelta, timezone
import gzip
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import tempfile
import time

import numpy as np
import pandas as pd

from src_us.collector import ET, BENCHMARKS, calendars, yf
from src_us.settings import settings, active_etfs
from src_us.archive import write
from src_us.recovery import archived, agrees

ROOT = Path(__file__).resolve().parents[1]
UNIVERSE = json.loads((ROOT / "config/us_technical_universe.json").read_bytes())
RULES = json.loads((ROOT / "config/us_technical_rules.json").read_bytes())
D = RULES["data"]
CAL = calendars.get_calendar("NYSE")
FIELDS = ["Open", "High", "Low", "Close", "Volume", "Adj Close", "Dividends", "Stock Splits"]
CLOSES = ["Close", "Adj Close"]
ACTIONS = ["Dividends", "Stock Splits"]
SOURCE = "Yahoo/yfinance-" + yf.__version__ + "/1d-v1"


def encode(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"), allow_nan=False, sort_keys=True)


def digest(x):
    return sha256(encode(x).encode()).hexdigest()


CONFIG_HASH = digest([RULES, UNIVERSE])


def archive(path, x):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(gzip.compress(encode(x).encode(), compresslevel=2, mtime=0))
    os.replace(f.name, path)


def read(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def symbols():
    return (
        list(UNIVERSE["stocks"])
        + list(UNIVERSE["markets"])
        + list(UNIVERSE["sectors"])
        + list(UNIVERSE["themes"])
    )


def audit():
    c = settings()
    expected = UNIVERSE
    groups = {
        "core": set().union(*(set(x["core"]) for x in c["chains"])),
        "markets": set(BENCHMARKS),
        **{k: set(active_etfs(c[k])) for k in ("sectors", "themes")},
    }
    diff = {}
    for k, actual in groups.items():
        diff[k + "+"] = sorted(actual - set(expected[k]))
        diff[k + "-"] = sorted(set(expected[k]) - actual)
    ids = expected["core"] + expected["added"]
    if (
        len(set(ids)) != len(ids)
        or set(ids) != set(expected["stocks"])
        or len(set(symbols())) != 130
        or [len(expected[k]) for k in ("core", "added", "markets", "sectors", "themes")]
        != [54, 36, 5, 11, 24]
    ):
        raise ValueError("duplicate or invalid pinned universe")
    return diff


def sessions(start, end):
    return CAL.valid_days(start, end).strftime("%Y-%m-%d").tolist()


def ready(day, now):
    schedule = CAL.schedule(day, day)
    if schedule.empty:
        return "closed"
    return (
        "ready" if now >= schedule.market_close.iloc[0] + timedelta(minutes=D["wait_minutes"]) else "waiting"
    )


def split(frame, names):
    out = {}
    for name in names:
        if isinstance(frame.columns, pd.MultiIndex):
            if name not in frame.columns.get_level_values("Ticker"):
                continue
            f = frame.xs(name, level="Ticker", axis=1)
        elif len(names) == 1:
            f = frame
        else:
            continue
        if not f.columns.is_unique or not set(FIELDS) <= set(f):
            continue
        f = f.dropna(subset=FIELDS[:4], how="all").copy()
        idx = pd.DatetimeIndex(f.index)
        f.index = (idx.tz_convert(ET) if idx.tz else idx).strftime("%Y-%m-%d")
        out[name] = f
    return out


def _download(names, start, end, serial):
    f = yf.download(
        names,
        start=start,
        end=(pd.Timestamp(end) + timedelta(days=1)).date(),
        interval="1d",
        actions=True,
        auto_adjust=False,
        back_adjust=False,
        repair=False,
        keepna=True,
        prepost=False,
        group_by="ticker",
        multi_level_index=True,
        ignore_tz=True,
        progress=False,
        threads=False if serial or len(names) == 1 else D["threads"],
        timeout=D["timeout"],
    )
    return split(f, names)


def yahoo(names, start, end, *, serial=False):
    bars = _download(names, start, end, serial)
    if start == end:
        return bars

    # Yahoo can return null closes on the last daily bar of a multi-day request.
    # Request exactly that session, never infer a close or adjustment factor.
    pending = {}
    for name, frame in bars.items():
        target = frame.loc[frame.index == end, FIELDS]
        if len(target) == 1 and target[CLOSES].isna().any(axis=None):
            pending[name] = target.iloc[0]
    if not pending:
        return bars
    try:
        single = _download(list(pending), end, end, serial)
    except Exception as exc:
        # Keep unaffected symbols. collect() retries only the invalid ones.
        logging.warning("Yahoo single-day %s: %s", end, type(exc).__name__)
        return bars
    recovered = 0
    for name, original in pending.items():
        candidate = single.get(name)
        if candidate is None or list(candidate.index) != [end]:
            continue
        row = candidate.iloc[0][FIELDS]
        missing = original[CLOSES].isna()
        fields = missing.index[missing].tolist()
        # Both responses must agree on the same bar, including any real actions.
        no_action = dict.fromkeys(ACTIONS, 0.0)
        known = original.drop(fields).fillna(no_action)
        same = row[known.index].fillna(no_action).eq(known)
        if not same.fillna(False).all() or row[fields].isna().any():
            continue
        bars[name].loc[end, fields] = row[fields].to_numpy()
        bars[name].attrs["single_day_fields"] = fields
        recovered += 1
    print("Yahoo", end, "single-day closes before validation", recovered, "/", len(pending), flush=True)
    return bars


def validate(f, days, meta):
    x = f[FIELDS].apply(pd.to_numeric, errors="coerce").astype(float)
    # Only original nulls in present, sparse event columns denote no action.
    # Conversion errors, infinities and negative amounts must still fail.
    x[ACTIONS] = x[ACTIONS].mask(f[ACTIONS].isna(), 0.0)
    bad = {d: "duplicate" for d in x.index[x.index.duplicated()]}
    x = x.loc[~x.index.duplicated(keep=False)]
    ok = (
        np.isfinite(x).all(axis=1)
        & (x[FIELDS[:6]] > 0).all(axis=1)
        & (x.High >= x[["Open", "Close"]].max(axis=1))
        & (x.Low <= x[["Open", "Close"]].min(axis=1))
        & (x[FIELDS[6:]] >= 0).all(axis=1)
    )
    bad.update({d: "invalid_ohlcv" for d in x.index[~ok]})
    g = x.loc[ok & x.index.isin(days)].sort_index().astype(float)
    g["factor"] = g["Adj Close"] / g.Close
    for d in set(days) - set(g.index) - bad.keys():
        issue = "pending_verification"
        if d < meta.get("listed", ""):
            issue = "pre_listing"
        elif any(a <= d <= b for a, b in meta.get("halted", [])):
            issue = "suspended"
        elif d in meta.get("missing", []):
            issue = "missing"
        bad[d] = issue
    return g, bad


def coverage(valid, reasons=None, computable=None):
    valid = set(valid)
    stock = set(UNIVERSE["stocks"])
    etf = set(symbols()) - stock
    counts = {}
    for name, group in [("stocks", stock), ("etfs", etf)]:
        counts[name] = dict(
            expected=len(group),
            received=len(valid & group),
            computable=None if computable is None else len(set(computable) & group),
            ratio=len(valid & group) / len(group),
        )
    missing = {s: (reasons or {}).get(s, "pending_verification") for s in sorted((stock | etf) - valid)}
    blocked = bool(set(D["required"]) - valid) or counts["stocks"]["ratio"] < D["min_stocks"]
    return dict(
        **counts, missing=missing, status="blocked" if blocked else "partial" if missing else "complete"
    )


def get_prices(root):
    return {
        p.name.split(".")[0]: pd.DataFrame.from_dict(read(p), orient="index").sort_index()
        for p in sorted((root / "prices").glob("*.json.gz"))
    }


def revision(old, new, meta):
    if old.empty:
        return False
    common = old.index.intersection(new.index)
    if not len(common):
        return True
    if any(old.index[-1] < d <= new.index[-1] for d in meta.get("aliases", {})):
        return True
    delta = (new.loc[common] - old.loc[common]).abs()
    if (delta > old.loc[common].abs() * D["drift"]).any().any():
        return True
    return bool(new.loc[new.index > old.index[-1], FIELDS[6:]].ne(0).any().any())


def session_backups(root, grid):
    """Read only sessions earlier than the requested close, including on fresh runners."""
    sources = {}
    for path in (root / "data/us_recovery").glob("????-??-??.json"):
        item = json.loads(path.read_bytes())
        if item["date"] != path.stem or item["fields"] != FIELDS:
            raise ValueError(f"invalid backup {path.name}")
        sources[path.stem] = item
    latest = root / "us_technical_latest.json"
    if latest.exists():
        doc = json.loads(latest.read_bytes())
        for day, item in doc.get("session_bars", {}).items():
            if day <= doc["as_of_et"] and item["date"] == day and item["fields"] == FIELDS:
                sources.setdefault(day, item)
    result = {}
    for prev, day in zip(grid, grid[1:-1]):
        if day in sources:
            result[day] = (sources[day], archived(day, root), prev, archived(prev, root))
    return result


def recover_history(symbol, raw, backups):
    """Never replace conflicting quotes, infer adjustments, or supply today's prices."""
    used = {}
    if raw.empty or not raw.index.is_unique:
        return raw, used
    for day, (item, quotes, prev, base) in backups.items():
        if symbol not in item["bars"] or prev not in raw.index or day >= raw.index.max():
            continue
        row = dict(zip(FIELDS, item["bars"][symbol], strict=True))
        if symbol not in quotes or not agrees(row["Close"], quotes[symbol][0]):
            continue
        if symbol not in base or not agrees(float(raw.at[prev, "Close"]), base[symbol][0]):
            continue
        if day in raw.index:
            observed = raw.loc[day, FIELDS]
            if not observed[FIELDS[:6]].isna().any():
                continue
            if any(pd.notna(v) and v != row[k] for k, v in observed.items()):
                continue
        raw = raw.astype({k: float for k in FIELDS if pd.api.types.is_integer_dtype(raw[k])})
        raw.loc[day, FIELDS] = [row[k] for k in FIELDS]
        used[day] = item["source"]
    return (raw.sort_index() if used else raw), used


def session_cache(prices, days, source):
    """Keep latest validated bars and previously needed repairs with the published report."""
    result = {}
    for s, info in source.get("details", {}).items():
        if info.get("error") or s not in prices:
            continue
        for day, provider in {**info.get("recovered", {}), days[-1]: SOURCE}.items():
            if day not in prices[s].index or day > days[-1]:
                continue
            item = result.setdefault(day, dict(date=day, source=provider, fields=FIELDS, bars={}))
            item["bars"][s] = prices[s].loc[day, FIELDS].tolist()
    return result


def collect(root, end, names=None, *, fetch=yahoo, sleep=time.sleep, refresh=False, anchor=None):
    names = names or symbols()
    root.mkdir(parents=True, exist_ok=True)
    yf.set_tz_cache_location(str((root / "yf").resolve()))
    cached = get_prices(root)
    beginning = (pd.Timestamp(end) - pd.DateOffset(years=D["years"])).date().isoformat()
    if anchor:
        beginning = min(beginning, anchor)
    grid = sessions(beginning, end)
    if not grid or grid[-1] != end:
        raise ValueError("non-session")
    stamp = datetime.now(timezone.utc).isoformat()
    manifest = dict(
        as_of=end,
        source=SOURCE,
        collected=stamp,
        config=CONFIG_HASH,
        universe=UNIVERSE["version"],
        effective=UNIVERSE["effective_et"],
        audit=audit(),
        details={},
    )
    previous = json.loads((root / "source.json").read_bytes()) if (root / "source.json").exists() else {}
    pending = {}
    for s in names:
        old = cached.get(s)
        start = grid[0]
        if old is not None and not refresh and old.index[-1] <= end and previous.get("source") == SOURCE:
            start = old.index[max(0, len(old) - D["recheck"])]
            if previous.get("details", {}).get(s, {}).get("retry_full"):
                start = grid[0]
        pending.setdefault(start, []).append(s)

    backups = session_backups(ROOT, grid) if fetch is yahoo else {}

    def store(s, raw, start, attempt):
        meta = UNIVERSE["stocks"].get(s, {}) | D["listing"].get(s, {})
        days = grid if start <= grid[0] else grid[grid.index(start) :]
        raw, recovered = recover_history(s, raw, backups)
        clean, issues = validate(raw, days, meta)
        old = cached.get(s, pd.DataFrame())
        if not old.empty and start > grid[0] and revision(old, clean, meta):
            return "expand"
        jump = clean.Close.pct_change(fill_method=None).abs() > D["jump"]
        uncertain = [d for d, v in issues.items() if v not in ("pre_listing", "suspended", "missing")]
        if (uncertain or jump.any() or clean.empty) and attempt + 1 < D["attempts"]:
            return "retry"
        info = dict(
            start=start,
            issues=issues,
            jumps=list(clean.index[jump]),
            attempts=attempt + 1,
            received=len(clean),
        )
        if recovered:
            info["recovered"] = {d: v for d, v in recovered.items() if d in clean.index}
        if raw.attrs.get("single_day_fields"):
            info["single_day_fields"] = raw.attrs["single_day_fields"]
        if clean.empty or (not old.empty and len(old.index.intersection(days).difference(clean.index))):
            info.update(retry_full=True, error="collection_failed" if clean.empty else "regression")
        else:
            # Historical runs cannot splice a newly adjusted window into a newer cache.
            if not old.empty and old.index[-1] > end:
                raise ValueError("use an isolated root for historical refresh")
            combined = (
                pd.concat([old.loc[old.index < start], clean]) if not old.empty and start > grid[0] else clean
            )
            rows = combined.to_dict(orient="index")
            info.update(first=combined.index[0], last=combined.index[-1], sha=digest(rows))
            path = root / "prices" / f"{s}.json.gz"
            if path.exists() and digest(read(path)) != info["sha"]:
                previous_rows = read(path)
                if start == grid[0] or (
                    not old.empty
                    and not old.loc[old.index.intersection(clean.index)].equals(
                        clean.loc[old.index.intersection(clean.index)]
                    )
                ):
                    archive(root / "revisions" / s / (digest(previous_rows) + ".json.gz"), previous_rows)
            archive(path, rows)
            cached[s] = combined
        manifest["details"][s] = info
        return "done"

    while pending:
        start, batch = pending.popitem()
        groups = [batch[i : i + D["batch"]] for i in range(0, len(batch), D["batch"])]
        if fetch is yahoo and not manifest["details"] and len(groups[0]) > 1:
            # Initialise yfinance's timezone and cookie SQLite stores on one thread.
            groups[:1] = [groups[0][:1], groups[0][1:]]
        for group in groups:
            for a in range(D["attempts"]):
                try:
                    # yfinance also reports worker errors (including SQLite locks)
                    # as empty ticker frames. Retry the remaining tickers serially.
                    options = {"serial": a > 0} if fetch is yahoo else {}
                    raw = fetch(group, start, end, **options)
                except Exception as exc:
                    reason = "database is locked" if "database is locked" in str(exc) else type(exc).__name__
                    logging.warning("Yahoo %s %s", reason, group)
                    raw = {}
                again = []
                for s in group:
                    result = store(s, raw.get(s, pd.DataFrame(columns=FIELDS)), start, a)
                    if result == "expand":
                        pending.setdefault(grid[0], []).append(s)
                    if result == "retry":
                        again.append(s)
                group = again
                if not group:
                    break
                if a + 1 < D["attempts"]:
                    sleep(2**a)
            print("Yahoo", len(manifest["details"]), "/", len(names), flush=True)
    valid = [
        s for s in names if s in cached and end in cached[s].index and not manifest["details"][s].get("error")
    ]
    for day in grid[-5:]:
        recovered = [s for s, r in manifest["details"].items() if day in r.get("recovered", {})]
        missing = [s for s, r in manifest["details"].items() if day in r["issues"]]
        if recovered or missing:
            print("Yahoo", day, "recovered", len(recovered), "missing", len(missing), missing[:5], flush=True)
    manifest["coverage"] = coverage(
        valid,
        {
            s: r.get("error", r["issues"].get(end, "pending_verification"))
            for s, r in manifest["details"].items()
        },
    )
    archive(root / "sources" / end / (digest(manifest) + ".json.gz"), manifest)
    write(root / "source.json", encode(manifest))
    return manifest
