"""Local durable store and guarded scan, replay and recovery commands."""

import argparse
from datetime import datetime, date, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time
import pandas as pd
from src_us.collector import BEIJING
from .data import (
    ET,
    ROOT,
    CONFIG_HASH,
    UNIVERSE,
    SOURCE,
    D,
    RULES,
    collect,
    ready,
    sessions,
    get_prices,
    write,
    read,
    encode,
    digest,
    archive,
)
from .engine import Scanner, clean, restore
from .research import R, replay, triggers, evaluate
from .report import render, build, brief, validate_bundle
from .publish import FILES

EVIDENCE = ROOT / "docs/us-technical-evidence.json"


def target_date(now, scheduled):
    et = now.astimezone(ET)
    day = et.date()
    if scheduled and et.hour < 12:
        # A delayed Friday run may actually start early on Saturday ET.
        return sessions(day - timedelta(days=14), day - timedelta(days=1))[-1]
    return day.isoformat()


def latest(dest):
    path = dest / FILES["json"]
    if not path.exists():
        return {}
    return json.loads(path.read_bytes())


def safe_replace(dest, files):
    new = validate_bundle(files)
    prev = latest(dest)
    if new["status"] == "blocked":
        raise ValueError("blocked")
    if prev:
        if prev["as_of_et"] > new["as_of_et"]:
            return False
        if prev["as_of_et"] == new["as_of_et"]:
            if set(new["coverage"]["missing"]) - set(prev["coverage"]["missing"]):
                raise ValueError("coverage regression")
            if prev["run_id"] == new["run_id"] and all((dest / name).exists() for name in FILES.values()):
                validate_bundle({k: (dest / name).read_text(encoding="utf8") for k, name in FILES.items()})
                return False
    # JSON is the local commit marker. Git publishes all three together.
    for k in ("md", "html", "json"):
        write(dest / FILES[k], files[k])
    return True


def summaries(root, day):
    path = root / "research/latest.json"
    for file in (path, EVIDENCE):
        if not file.exists():
            continue
        m = json.loads(file.read_bytes())
        if m["config"] != CONFIG_HASH or m["last"] > day:
            continue
        if file == EVIDENCE:
            groups = m.pop("groups")
        else:
            groups = read(root / "research" / m["version"] / f"groups-{R['summary_h']}.json.gz")
        return m, groups
    return {}, {}


def export_evidence(root):
    study, g = summaries(root, "9999-12-31")
    if not study:
        raise ValueError("run the backtest first")
    fields = ("mature", "mean", "small", "win_rate", "ci95")
    groups = {
        k: {x: v[x] for x in fields}
        for k, v in g.items()
        if k.startswith("stock/")
        and len(k.split("/")) == 5
        and k.split("/")[-1] in ("up", "down", "repair", "range")
    }
    data = brief(study) | dict(groups=groups)
    data.pop("seconds", None)
    write(EVIDENCE, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False, sort_keys=True) + "\n")


def forward(root, prices, days, today, invalid):
    """Only live closes feed these queues. Never rewrite a frozen trigger."""
    folder = root / "forward"
    queue = folder / "queue.json.gz"
    target = folder / "labels.json.gz"
    q = read(queue) if queue.exists() else {}
    labels = read(target) if target.exists() else {}
    positions = {d: i for i, d in enumerate(days)}
    for t in today:
        key = t["id"] + "/" + t["phase"]
        q.setdefault(key, t)
    for key, t in list(q.items()):
        if t["id"] in invalid:
            t["invalid"] = invalid[t["id"]]
        if t["date"] not in positions:
            continue
        i = positions[t["date"]]
        pending = False
        for h in R["horizons"]:
            label = key + "/" + str(h)
            if label in labels:
                continue
            if i + h >= len(days):
                pending = True
                continue
            s = t["symbol"]
            names = {s, "SPY", "QQQ", UNIVERSE["stocks"].get(s, {}).get("sector")}
            bars = {
                n: prices[n].reindex(days[i : i + h + 1]).to_dict("records") for n in names if n in prices
            }
            exit_at = positions.get(t.get("invalid"))
            if s not in bars:
                result = dict(status="missing")
            else:
                result = evaluate(
                    bars, s, 0, h, t["direction"] or 1, invalid=None if exit_at is None else exit_at - i
                )
            labels[label] = dict(matured=days[i + h], **result)
        if not pending:
            del q[key]
    archive(target, labels)
    archive(queue, q)


def fingerprints(prices, days):
    # Incremental digest of prefixes, never of the suffix or current wall clock.
    h = sha256(encode([SOURCE, CONFIG_HASH, sorted(prices)]).encode())
    vectors = []
    for s in sorted(prices):
        # Yahoo can round Adj Close differently on two identical requests.
        # These fields are not decision inputs. Retain them in the source archive only.
        f = prices[s].drop(columns=["Adj Close", "factor"], errors="ignore").reindex(days)
        vectors.append(pd.util.hash_pandas_object(f[sorted(f.columns)].astype(float), index=False).to_numpy())
    out = {}
    for d, row in zip(days, zip(*vectors)):
        h.update(d.encode())
        for v in row:
            h.update(v.tobytes())
        out[d] = h.hexdigest()
    return out


def diagnostic(root, day, details):
    write(root / "errors" / f"{day}-{digest(details)[:12]}.json", encode(details))
    raise ValueError(f"{day} quality gate failed, last good report retained: {details.get('missing', {})}")


def process(root, dest, prices, days, start, *, recompute=False, live=False, source=None):
    end = days[-1]
    if not prices:
        diagnostic(root, end, {"missing": "all"})
    fp = fingerprints(prices, days)
    prev = latest(dest)
    cp = root / "state.json.gz"
    saved = read(cp) if cp.exists() else {}
    state = None
    last = saved.get("last")
    if (
        not recompute
        and last
        and "event_order" in saved["state"]
        and last < start
        and fp.get(last) == saved["fingerprint"]
    ):
        state = restore(saved["state"])
    study, groups = summaries(root, end)

    def identity(day, study):
        return digest([day, fp[day], study.get("version"), "report-1.1"])[:24]

    if not recompute and start == end and prev.get("run_id") == identity(end, study) and cp.exists():
        return validate_bundle({k: (dest / path).read_text(encoding="utf8") for k, path in FILES.items()})
    scanner = Scanner(prices, days, state)
    doc = None
    picks_path = root / "forward" / "picked.json.gz"
    live_picks = set(read(picks_path)) if live and picks_path.exists() else set()
    for d in scanner.run():
        day = d["date"]
        if day < start:
            continue
        if source and day == source.get("as_of"):
            d["coverage"]["missing"].update(source["coverage"]["missing"])
        if d["coverage"]["status"] == "blocked":
            diagnostic(root, day, d["coverage"])
        current, g = (study, groups) if day == end else summaries(root, day)
        run = identity(day, current)
        folder = root / "daily" / day
        snapshot = folder / (run + ".json.gz")
        marker = folder / "current.json"
        generated = datetime.now(BEIJING).isoformat(timespec="seconds")
        if snapshot.exists():
            generated = read(snapshot)["generated"]
        info = dict(
            as_of_et=day,
            run_id=run,
            generated=generated,
            config=CONFIG_HASH,
            universe=UNIVERSE["version"],
            effective=UNIVERSE["effective_et"],
            fingerprint=fp[day],
            history_start=days[0],
            source=SOURCE,
            coverage=d["coverage"],
        )
        if not snapshot.exists():
            archive(
                snapshot,
                clean(
                    info
                    | dict(
                        data=d,
                        origin="forward" if live and day == end else "reconstruction",
                        collected=source.get("collected") if source else None,
                    )
                ),
            )
        if marker.exists():
            old = json.loads(marker.read_bytes())
            if set(d["coverage"]["missing"]) - set(old["coverage"]["missing"]):
                diagnostic(root, day, d["coverage"])
        write(marker, encode(info))
        if live:
            items = list(triggers(d, live_picks)) if day == end else []
            frozen = root / "forward" / "events" / (day + ".json.gz")
            if day == end and not frozen.exists():
                archive(frozen, clean(items))
            if frozen.exists():
                items = read(frozen)
                live_picks.update(t["id"] for t in items if t["phase"] == "first_pick")
                archive(picks_path, sorted(live_picks))
            forward(
                root,
                prices,
                days[: days.index(day) + 1],
                items,
                {v["id"]: day for v in d["changes"] if v["state"] == "invalid"},
            )
        if day == end:
            doc = build(d, run, generated, current, g)
            doc.update(history_start=days[0], fingerprint=fp[day], source=SOURCE)
            files = render(doc, scanner.frames)
            for k, text in files.items():
                write(folder / run / FILES[k], text)
            safe_replace(dest, files)
    if not doc:
        raise ValueError("no selected sessions")
    if not last or last <= end:
        archive(cp, dict(last=end, fingerprint=fp[end], state=clean(scanner.state(), "__nan__")))
    archive(root / "versions" / (CONFIG_HASH + ".json.gz"), dict(rules=RULES, universe=UNIVERSE))
    return doc


def iso(s):
    return date.fromisoformat(s).isoformat()


def main(argv=None):
    p = argparse.ArgumentParser()
    for field in ("date", "start", "end"):
        p.add_argument("--" + field, type=iso)
    for flag in ("refresh", "recompute", "dry-run", "offline", "backtest", "scheduled", "export-evidence"):
        p.add_argument("--" + flag, action="store_true")
    p.add_argument(
        "--store", type=Path, default=Path(os.getenv("US_TECHNICAL_STORE", ROOT / "data/us_technical"))
    )
    args = p.parse_args(argv)
    if args.date and (args.start or args.end):
        p.error("choose --date or --start/--end")
    root = args.store
    dest = ROOT / "output/us_technical" if args.dry_run else ROOT
    prev = latest(dest)
    now = datetime.now(ET)
    t = time.monotonic()
    end = args.date or args.end or target_date(now, args.scheduled)
    status = ready(end, now)
    if status != "ready":
        print(end, status)
        return 0
    if args.start and args.start > end:
        p.error("invalid range")
    auto = not (args.date or args.start or args.end or args.backtest)
    if (
        auto
        and prev.get("as_of_et") == end
        and prev.get("status") == "complete"
        and prev.get("config_hash") == CONFIG_HASH
        and not (args.refresh or args.recompute)
    ):
        validate_bundle({k: (dest / path).read_text(encoding="utf8") for k, path in FILES.items()})
        print(end, "already complete")
        return 0
    start = args.start or end
    if auto and prev and prev["as_of_et"] < end:
        start = sessions(prev["as_of_et"], end)[int(prev["status"] == "complete")]
    beginning = (pd.Timestamp(start) - pd.DateOffset(years=D["years"])).date().isoformat()
    if prev.get("history_start") and not args.backtest:
        beginning = min(beginning, prev["history_start"])
    saved = root / "source.json"
    meta = json.loads(saved.read_bytes()) if saved.exists() else {}
    if not args.offline:
        # Backfills that predate the cache never overwrite the live source.
        if meta.get("as_of", "") > end and (
            args.refresh
            or not meta.get("details")
            or (start < min((r.get("first", start) for r in meta.get("details", {}).values()), default=start))
        ):
            root = root / "backfill" / end
            meta = {}
        if meta.get("as_of", "") <= end:
            meta = collect(root, end, refresh=args.refresh, anchor=beginning)
            if meta["coverage"]["status"] == "blocked":
                diagnostic(root, end, meta["coverage"])
    prices = get_prices(root)
    if meta.get("as_of") == end:
        for s, info in meta.get("details", {}).items():
            if info.get("error") and s in prices:
                prices[s] = prices[s].drop(index=end, errors="ignore")
    days = sessions(beginning, end)
    if args.backtest:
        if not prices or not any(end in f.index for f in prices.values()):
            diagnostic(root, end, {"missing": "empty replay"})
        study = replay(root, prices, days)
        if args.export_evidence:
            export_evidence(root)
        print(study["version"], study["horizons"][str(R["summary_h"])]["first_pick"])
    else:
        doc = process(
            root,
            dest,
            prices,
            days,
            start,
            recompute=args.recompute,
            live=auto and not (args.dry_run or args.offline),
            source=meta,
        )
        print(doc["as_of_et"], doc["run_id"], doc["status"], doc["coverage"], doc["opportunities"])
    print("elapsed seconds", round(time.monotonic() - t, 2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
