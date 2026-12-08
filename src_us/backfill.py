"""Backfill completed NYSE sessions with one warmed download per 60 target sessions."""

import argparse
import logging
from datetime import datetime, timedelta

import pandas as pd

from . import collector
from .analytics import Tape, build_paths
from .archive import load, old_scoring, preserve, recalculate, serialize, write
from .main import ROOT, parse_date, publish_report
from .settings import archived_plan, collection_plan, settings
from .snapshot import build


def backfill(start=None, end=None, refresh=False, root=ROOT, now=None, download=None, universe=None):
    now = now or datetime.now(collector.ET)
    end = end or now.astimezone(collector.ET).date()
    if start and start > end:
        raise ValueError("起始日期晚于结束日期")
    first = start or end - timedelta(days=110)
    schedule = collector.calendars.get_calendar("NYSE").schedule(first - timedelta(days=48), end)
    days = list(schedule.index[schedule.market_close + pd.Timedelta(minutes=20) <= now].date)
    targets = [d for d in days if d >= first]
    if start is None:
        targets = targets[-60:]
    folder = root / "data/us_daily"

    def needed(d):
        p = folder / f"{d}.json"
        if refresh or not p.exists():
            return True
        old = load(p)
        return (
            old["schema_version"] != 2
            or not old.get("stocks")
            or not old.get("industry_chains")
            or not old.get("quality_checks")
        )

    pending = [d for d in targets if needed(d)]
    if not pending:
        if targets:
            publish_report(root)
        logging.info("回补跳过 %d 个已有交易日", len(targets))
        return 0
    cfg = settings()
    online_plan = None
    collector.configure_cache(root)
    errors = []
    for offset in range(0, len(targets), 60):
        batch = [d for d in targets[offset : offset + 60] if d in pending]
        if not batch:
            continue
        sessions = days[max(0, days.index(batch[0]) - 25) : days.index(batch[-1]) + 1]
        plans = {}
        for d in batch:
            path = folder / f"{d}.json"
            old = load(path) if path.exists() else None
            if old and old_scoring(old):
                try:
                    recalculate(path, cfg)
                except ValueError as exc:
                    errors.append(str(d))
                    logging.error("%s", exc)
                continue
            if old and old["schema_version"] == 2:
                plans[d] = archived_plan(old, cfg)
            else:
                if online_plan is None:
                    indexes, sources = (universe or collector.universe)(now.astimezone(collector.ET).date())
                    online_plan = (cfg, *collection_plan(indexes, cfg), sources)
                plans[d] = online_plan
        if not plans:
            continue
        symbols = sorted({s for _, _, _, tickers, _ in plans.values() for s in tickers})
        bars = (download or collector.download)(symbols, sessions, historical=True)
        tape = Tape(bars, sessions)
        paths_by_members = {}
        for d in plans:
            path = folder / f"{d}.json"
            try:
                day_cfg, stocks, themes, _, sources = plans[d]
                key = tuple((r["id"], tuple(r["symbols"])) for r in day_cfg["chains"])
                if key not in paths_by_members:
                    paths_by_members[key] = build_paths(tape, day_cfg)
                data = build(
                    tape, paths_by_members[key], sessions.index(d), stocks, sources, themes, day_cfg
                )
                if path.exists():
                    data = preserve(load(path), data)
                write(path, serialize(data))
                logging.info("%s · 报价 %s/%s", d, data["stock_count"], data["universe_size"])
            except ValueError as exc:
                errors.append(str(d))
                logging.error("%s", exc)
    if folder.exists() and any(folder.glob("????-??-??.json")):
        publish_report(root)
    if errors:
        raise ValueError("待补交易日 " + ", ".join(errors))
    return len(pending)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=parse_date)
    parser.add_argument("--end", type=parse_date)
    parser.add_argument("--refresh", action="store_true", help="重新检查已有 V2 日期并拒绝降质覆盖")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    backfill(args.start, args.end, args.refresh)


if __name__ == "__main__":
    main()
