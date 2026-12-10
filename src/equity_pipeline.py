"""Collect/check a trading date or backfill a range. Legacy market archives are read-only."""

import argparse
from datetime import datetime, time
import json
from pathlib import Path

from collector import SHANGHAI, classification_history, trade_dates
from equity_sources import acquire, cs2000
from equity_quality import compare, fill_turnover, quality, quality_gate, reference_origin, retain_checks, sample, verify, verification_gate
from equity_store import day_path, quality_path, read_day, save_json, write_day

ROOT = Path(__file__).resolve().parents[1]


def collect_range(root, days, today, *, refresh=False, raw_only=False, calendar=None, diagnostics=None):
    days = list(map(str, days))
    if not days:
        return []
    dates = list(map(str, calendar or ([] if raw_only else trade_dates())))
    previous = dict(zip(dates[1:], dates))
    failures = []
    needed = refresh or any(not day_path(root, d).exists() for d in days)
    history = index = None
    if needed:
        try:
            history = classification_history()
        except Exception as exc:
            failures.append("申万分类 " + type(exc).__name__)
        try:
            index = cs2000(days[0], days[-1])
        except Exception as exc:
            failures.append("中证2000 " + type(exc).__name__)
    cfg = json.loads((ROOT / "config/a_share_chains.json").read_bytes())
    failed = []
    index_attempted = needed
    for day in days:
        try:
            path = day_path(root, day)
            if path.exists() and not refresh:
                meta, rows, sha = read_day(root, day)
            else:
                meta, rows = acquire(root, day, history, index or {})
                meta, rows, sha = write_day(root, meta, rows)
            day_failures = list(failures)
            # An index published after the first collection can be filled without another stock download.
            if meta["indices"]["932000"] is None and not index_attempted:
                try:
                    index = cs2000(days[0], days[-1])
                except Exception as exc:
                    day_failures.append("中证2000 " + type(exc).__name__)
                index_attempted = True
            enriched = False
            candidate = (index or {}).get(day.replace("-", ""))
            if meta["indices"]["932000"] is None and candidate:
                meta["indices"]["932000"] = candidate
                enriched = True
            if (
                day == str(today)
                and not raw_only
                and any(r["turnover_rate"] is None and r["status"] == "traded" for r in rows)
            ):
                day_failures.extend(fill_turnover(rows, day))
                enriched = True
            if enriched:
                meta, rows, sha = write_day(root, meta, rows)
            if raw_only:
                continue
            qpath = quality_path(root, day)
            old = json.loads(qpath.read_bytes()) if qpath.exists() else {}
            prior = old.get("verification", {})
            core = {
                m["code"]
                for c in cfg["chains"]
                for m in c["members"]
                if m["role"] == "core"
                and m["effective_from"] <= day
                and (not m["effective_to"] or day < m["effective_to"])
                and m["review"] == "documented"
            }
            if prior and old.get("archive_sha256") != sha:
                # An index or classification revision need not discard a dated Tencent observation.
                # Reuse only when the sample and every measured difference still agree.
                selected = {r["code"]: r for r in sample(rows, day, core)}
                checks = prior["checks"]
                if set(selected) != {c["code"] for c in checks} or any(
                    compare(selected[c["code"]], c["reference"])["delta"] != c["delta"] for c in checks
                ):
                    prior = {}
            legacy = root / "data/daily" / (day + ".json")
            old_day = json.loads(legacy.read_bytes()) if legacy.exists() else {}
            if (
                not refresh
                and prior.get("check_version") == 2
                and prior.get("observed")
                and prior["observed"] == prior["target"]
                and (day != str(today) or prior["full"] == prior["target"])
                and quality_gate(old)["ok"]
            ):
                verification = prior
            else:
                verification = verify(root, rows, day, str(today), core, previous.get(day))
                if prior:
                    if diagnostics is not None:
                        fresh_gate = verification_gate(verification)
                        diagnostics.extend(fresh_gate["reasons"])
                    verification = retain_checks(prior, verification)
            record = quality(meta, rows, sha, reference_origin(verification), old_day, day_failures)
            if prior == verification and old.get("failures") and not needed:
                record["failures"] = old["failures"]
            save_json(qpath, record)
            print(
                day,
                len(rows),
                record["active"],
                "核验",
                verification["observed"],
                "/",
                verification["target"],
                flush=True,
            )
        except Exception as exc:
            failed.append(day)
            if diagnostics is not None:
                diagnostics.append(f"{day} 逐股归档失败（{type(exc).__name__}）")
            # A failed retry cannot replace a successful quality observation.
            failure_path = quality_path(root, day)
            if not failure_path.exists():
                save_json(
                    failure_path,
                    dict(
                        date=day,
                        status="failed",
                        equity_schema_version=1,
                        failures=[type(exc).__name__ + " " + str(exc)[:180]],
                    ),
                )
            print(f"{day} 未完成 {type(exc).__name__}: {exc}", flush=True)
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", type=lambda v: datetime.strptime(v, "%Y-%m-%d").date())
    parser.add_argument("--sessions", type=int, default=1)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--raw-only", action="store_true")
    parser.add_argument("--analyse", action="store_true", help="从本地归档计算研究结果及回测")
    parser.add_argument("--export-indicators", type=Path, help="导出指定日全市场技术指标 CSV")
    args = parser.parse_args()
    now = datetime.now(SHANGHAI)
    target = args.end or now.date()
    if args.sessions < 1 or target > now.date():
        parser.error("日期或交易日数无效")
    calendar = trade_dates()
    if target not in calendar or (target == now.date() and now.time() < time(15, 0)):
        print("非已收盘交易日，跳过")
        return
    from main import archive_lock

    days = [d for d in calendar if d <= target][-args.sessions :]
    with archive_lock(ROOT):
        if args.analyse or args.export_indicators:
            from equity_research import analyse

            analyse(
                ROOT, calendar, target, daily=bool(args.export_indicators), export=args.export_indicators
            )
        elif collect_range(
            ROOT, days, now.date(), refresh=args.refresh, raw_only=args.raw_only, calendar=calendar
        ):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
