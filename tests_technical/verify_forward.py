"""Replay the final twelve available sessions only inside a disposable test directory.

No production paths, reports or observations are published. Supply an isolated
price cache from a dry run. The simulated clock is local to this test harness.
"""

import argparse
from collections import Counter
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from src_us_technical.data import ET, CONFIG_HASH, digest, encode, get_prices, sessions
from src_us_technical.engine import Scanner
from src_us_technical.forward_log import Journal, verify_head
from src_us_technical.main import fingerprints
from src_us_technical.research import evaluate


def simulate(store):
    prices = get_prices(store)
    if not prices:
        raise ValueError("dry-run price cache required")
    days = sessions(min(f.index[0] for f in prices.values()), max(f.index[-1] for f in prices.values()))
    if len(days) < 264:
        raise ValueError("insufficient history")
    fp = fingerprints(prices, days)
    report = {}
    size = events = 0
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for i, d in enumerate(Scanner(prices, days).run()):
            if i < len(days) - 12:
                continue
            day = d["date"]
            journal = Journal(root, days[: i + 1], report)
            run = digest(["simulation", day, fp[day]])[:24]
            stamp = datetime.fromisoformat(day).replace(hour=17, tzinfo=ET).isoformat()
            link = journal.append(d, prices, run, stamp)
            report = dict(
                forward=link,
                origin="forward",
                generated_at_bj=stamp,
                config_hash=CONFIG_HASH,
                as_of_et=day,
                run_id=run,
            )
            size += (root / verify_head(root, report)).stat().st_size
            events += link["new_events"]

        journal = Journal(root, days, report)
        bars = {s: f.reindex(days).to_dict("records") for s, f in prices.items()}
        for (key, h), out in journal.labels.items():
            first, e = journal.events[key]
            end = journal.ends.get(e["id"], {})
            invalid = journal.pos[end["date"]] if end.get("state") == "invalid" else None
            ref = evaluate(bars, e["symbol"], journal.pos[first], h, e["direction"] or 1, invalid=invalid)
            if out["status"] != ref["status"]:
                raise ValueError((key, h, "status"))
            for field in ("gross", "mfe", "mae", "net", "exit_net"):
                if not e["direction"] and field not in ("mfe", "mae"):
                    continue
                if out[field] != (round(ref[field], 8) if ref.get(field) is not None else None):
                    raise ValueError((key, h, field))
        if not all(any(h == n for _, h in journal.labels) for n in (1, 3, 5, 10)):
            raise ValueError("not all horizons exercised")
        return dict(
            origin="simulation",
            start=days[-12],
            end=days[-1],
            bytes=size,
            snapshots=events,
            phases=len(journal.events),
            picks=len(journal.picks),
            labels=len(journal.labels),
            horizons=Counter(h for _, h in journal.labels),
            endings=Counter(e["state"] for e in journal.ends.values()),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    print(encode(simulate(parser.parse_args().store)))
