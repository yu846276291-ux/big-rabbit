"""Compare archived Yahoo observations with independently dated Nasdaq daily bars."""

import argparse
import logging
from datetime import date, datetime, timedelta
from statistics import fmean

from . import collector
from .archive import load
from .main import ROOT, parse_date

SAMPLES = "COHR LITE AAOI FN AXTI GLW CRDO ALAB MU SNDK WDC STX CRWV NBIS IREN GEV CCJ RKLB FTNT".split()


def nasdaq_rows(symbol, day):
    url = f"https://api.nasdaq.com/api/quote/{symbol}/historical?assetclass=stocks&fromdate={day - timedelta(days=48)}&todate={day}&limit=50"
    rows = collector.get(url).json()["data"]["tradesTable"]["rows"]
    if not rows:
        raise ValueError("Nasdaq 日线缺失")
    return rows


def compare(row, raw, dates):
    quotes = {datetime.strptime(r["date"], "%m/%d/%Y").date(): r for r in raw}
    if row["data_date"] != str(dates[-1]) or not row["chains"] or not all(d in quotes for d in dates):
        raise ValueError("交易日期、样本窗口或产业链缺失")

    def number(s):
        return float(str(s).replace("$", "").replace(",", ""))

    close = [number(quotes[d]["close"]) for d in dates]
    vol = [number(quotes[d]["volume"]) for d in dates]
    diffs = [abs(row[f"pct{n}"] - (close[-1] / close[-1 - n] - 1) * 100) for n in (1, 3, 5, 10, 20)]
    return {
        "close_usd": abs(row["close"] - close[-1]),
        "max_return_pp": max(diffs),
        "volume_pct": abs(row["volume"] / vol[-1] - 1) * 100,
        "rvol": abs(row["rvol20"] - vol[-1] / fmean(vol[-21:-1])),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=parse_date)
    args = parser.parse_args()
    folder = ROOT / "data/us_daily"
    path = folder / f"{args.date}.json" if args.date else max(folder.glob("????-??-??.json"))
    day = date.fromisoformat(path.stem)
    archive = load(path)
    dates = collector.sessions_for(day, datetime.now(collector.ET))[-21:]
    failures = []
    for s in SAMPLES:
        try:
            row = archive["stocks"][s]
            values = compare(row, collector.retry("Nasdaq " + s, lambda: nasdaq_rows(s, day)), dates)
            print(s, " ".join(f"{k}={v:.6f}" for k, v in values.items()))
            if any(
                values[k] > limit
                for k, limit in (
                    ("close_usd", 0.01),
                    ("max_return_pp", 0.02),
                    ("volume_pct", 2),
                    ("rvol", 0.05),
                )
            ):
                failures.append(s)
        except (
            collector.requests.RequestException,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            ZeroDivisionError,
        ) as exc:
            logging.error("%s 核验缺失或口径异常 %s", s, type(exc).__name__)
            failures.append(s)
    if failures:
        raise SystemExit("需复核 " + ", ".join(failures))


if __name__ == "__main__":
    main()
