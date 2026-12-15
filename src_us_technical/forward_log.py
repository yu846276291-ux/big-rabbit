"""Append-only derived observations. Only the head referenced by a published report counts."""

from datetime import datetime, timedelta
import math
from pathlib import Path
import re

from .data import CAL, CONFIG_HASH, RULES, UNIVERSE, archive, digest, read, ready, sessions, symbols
from .engine import clean
from .research import R, evaluate, triggers
from .signals import DONE

DIRECTORY = Path("data/us_technical_forward")
PHASES = {"candidate", "touch", "confirm", "retest", "first_pick"}
LEVELS = ("line", "support", "resistance", "lower", "upper", "invalid", "target")
SCORES = ("trend", "opportunity", "risk")
NAMES = set(symbols())
STOCKS = UNIVERSE["stocks"]
EVENT_FIELDS = {
    "id",
    "symbol",
    "key",
    "known",
    "subtype",
    "direction",
    "state",
    "confirm_day",
    "first_pick_day",
    "phases",
    "points",
    "sector",
    "chain",
    "levels",
    "failure",
    "dry_first",
    "platform",
}
OUTCOME_FIELDS = {
    "status",
    "gross",
    "net",
    "exit_net",
    "mfe",
    "mae",
    "underlying",
    "key",
    "h",
    "maturity",
    "revision",
}
BATCH_FIELDS = {
    "version",
    "origin",
    "previous",
    "date",
    "generated",
    "run_id",
    "rules",
    "config",
    "universe",
    "market",
    "sectors",
    "scores",
    "signals",
    "changes",
    "outcomes",
    "gaps",
    "missing",
    "cost_bp",
}


def live_window(day, now):
    """Never timestamp a reconstructed close as a pre-entry forecast."""
    if now.tzinfo is None or ready(day, now) != "ready":
        return False
    start = datetime.fromisoformat(day).date() + timedelta(days=1)
    next_open = CAL.schedule(start, start + timedelta(days=14)).market_open.iloc[0]
    return now < next_open


def path_for(head):
    if not isinstance(head, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{64}", head):
        raise ValueError("invalid forward pointer")
    return DIRECTORY / (head + ".json.gz")


def record_id(batch):
    return batch["date"] + "-" + digest(batch)


def load(root, head):
    path = root / path_for(head)
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ValueError("missing or unsafe forward file")
    batch = read(path)
    if record_id(batch) != head:
        raise ValueError("forward digest mismatch")
    return batch


def failure(e):
    if not e["direction"]:
        return "undirected"
    if e["family"] == "F" and e["key"] != "F:top":
        return "release"
    if e["key"] == "A":
        return "below_stop_or_heavy_ma50_break"
    if e["key"] == "E":
        return "below_stop_or_relative_release"
    return "below_stop" if e["direction"] > 0 else "above_stop"


def compact_event(e, phases, points, pick):
    s = e["symbol"]
    meta = STOCKS.get(s, {})
    ref = e["ref"]
    levels = e["levels"]
    target = None
    if e["confirm_day"] and failure(e) != "release":
        target = e["confirm_price"] + e["direction"] * RULES["tracking"]["target_atr"] * ref["atr"]
    prices = dict(line=ref["line"], target=target, **{k: levels.get(k) for k in LEVELS[1:-1]})
    return dict(
        **{k: e[k] for k in ("id", "symbol", "key", "known", "subtype", "direction", "state", "confirm_day")},
        first_pick_day=pick,
        phases=sorted(phases),
        points=points,
        sector=meta.get("sector"),
        chain=meta.get("chain"),
        levels={k: round(v, 4) if v is not None else None for k, v in prices.items()},
        failure=failure(e),
        dry_first=e["key"] == "A" and bool(ref.get("dry")) and ref.get("number") == 1,
        platform=ref.get("platform"),
    )


def finite(x):
    return x is None or (type(x) in (int, float) and math.isfinite(x))


def require(valid):
    if not valid:
        raise ValueError("invalid forward record or non-causal date")


def validate_fields(b):
    # No scanner dictionaries, quote bars, arbitrary attachments or free-form messages.
    require(set(b) == BATCH_FIELDS and b["version"] == 1 and b["origin"] == "forward")
    require(re.fullmatch("[0-9a-f]{24}", b["run_id"]) and b["config"] == CONFIG_HASH)
    require(b["rules"] == RULES["version"] and b["universe"] == UNIVERSE["version"])
    require(b["cost_bp"] == [R["commission"], R["slippage"]])
    require(b["market"] in ("up", "down", "range", "repair", "unknown"))
    require(set(b["scores"]) <= NAMES and set(b["missing"]) <= NAMES)
    require(set(b["sectors"]) <= set(UNIVERSE["sectors"]))
    for values in b["scores"].values():
        require(
            set(values) == set(SCORES)
            and all(finite(v) and (v is None or 0 <= v <= 100) for v in values.values())
        )
    for values in b["sectors"].values():
        require(set(values) == {"trend20", "trend50"} and all(v in (-1, 0, 1, None) for v in values.values()))
    for e in b["signals"]:
        require(
            set(e) == EVENT_FIELDS
            and set(e["levels"]) == set(LEVELS)
            and all(finite(v) for v in e["levels"].values())
        )
        s = e["symbol"]
        require(
            s in b["scores"]
            and e["sector"] == STOCKS.get(s, {}).get("sector")
            and e["chain"] == STOCKS.get(s, {}).get("chain")
        )
        require(e["direction"] in (-1, 0, 1) and finite(e["points"]))
        require(e["phases"] and sorted(set(e["phases"])) == e["phases"] and set(e["phases"]) <= PHASES)
        require(e["state"] in DONE | {"near", "candidate", "confirmed", "active"})
        require(e["failure"] == failure(dict(e, family=e["key"][0])))
        require(e["platform"] in (True, False, None) and type(e["dry_first"]) is bool)
        require(
            re.fullmatch("[a-z0-9_]+", e["subtype"]) and re.fullmatch("A|B20|B55|C|D|E|F:[a-z0-9]+", e["key"])
        )
        entity = STOCKS.get(s, {}).get("id", "US-" + s)
        require(e["id"] in {f"{entity}/{e['key']}/{side}/{e['known']}/{b['rules']}" for side in (-1, 0, 1)})
    for change in b["changes"]:
        require(set(change) == {"id", "state", "date", "origin"} and change["state"] in DONE)
    for item in b["outcomes"]:
        require(set(item) == OUTCOME_FIELDS)
        require(item["status"] in ("ok", "missing", "unfilled"))
        require(all(finite(item[k]) for k in ("gross", "net", "exit_net", "mfe", "mae", "underlying")))
        require((item["status"] == "ok") == (item["underlying"] is not None))


class Journal:
    """Index the chain by event ID, phase and horizon. Previous versions remain immutable."""

    def __init__(self, root, days, previous):
        require(days and days == sessions(days[0], days[-1]))
        self.root = root
        self.days = days
        self.pos = {d: i for i, d in enumerate(days)}
        self.head = None
        self.last = None
        self.run = None
        self.stamp = None
        self.picks = {}
        self.events = {}
        self.ends = {}
        self.labels = {}
        self.gap_changes = []
        head = previous.get("forward", {}).get("head")
        if bool(head) != (previous.get("origin") == "forward"):
            raise ValueError("missing forward pointer")
        chain = []
        while head:
            batch = load(root, head)
            chain.append(batch)
            head = batch["previous"]
        for b in reversed(chain):
            self.accept(b)
        if chain:
            require(self.last == previous["as_of_et"] and self.run == previous["run_id"])

    def accept(self, b):
        validate_fields(b)
        day = b["date"]
        require(b["previous"] == self.head and day in self.pos and (not self.last or day >= self.last))
        stamp = datetime.fromisoformat(b["generated"])
        require(stamp.tzinfo is not None and (not self.stamp or stamp >= self.stamp))
        require(b["gaps"] == self.gaps(day))
        require(not (self.last == day and self.run == b["run_id"]))
        for e in b["signals"]:
            identity = e["id"]
            require(e["known"] in self.pos and e["known"] <= day)
            confirm = e["confirm_day"]
            require(confirm is None or (confirm in self.pos and e["known"] <= confirm <= day))
            if "confirm" in e["phases"]:
                require(confirm == day)
            if "first_pick" in e["phases"]:
                require(confirm and e["direction"] == 1 and e["symbol"] in STOCKS)
                self.picks[identity] = day
            require(e["first_pick_day"] == self.picks.get(identity))
            for phase in e["phases"]:
                key = identity + "/" + phase
                require(key not in self.events)
                self.events[key] = (day, e)
        for change in b["changes"]:
            identity = change["id"]
            d = change["date"]
            require(identity not in self.ends and d in self.pos and d <= day)
            require(change["origin"] == ("forward" if d == day else "reconstruction"))
            require(
                any(
                    identity + "/" + p in self.events and self.events[identity + "/" + p][0] <= d
                    for p in PHASES
                )
            )
            self.ends[identity] = change
        seen = set()
        for item in b["outcomes"]:
            key, h = item["key"], item["h"]
            require(key in self.events and h in R["horizons"] and (key, h) not in seen)
            seen.add((key, h))
            start, event = self.events[key]
            if not event["direction"]:
                require(item["gross"] is None and item["net"] is None and item["exit_net"] is None)
            due = self.pos[start] + h
            require(due <= self.pos[day] and self.days[due] == item["maturity"])
            old = self.labels.get((key, h))
            require(item["revision"] == (old["revision"] + 1 if old else 0))
            if old and old["status"] == "ok":
                require(item["status"] == "ok")
            self.labels[key, h] = item
        self.stamp = stamp
        self.last = day
        self.run = b["run_id"]
        self.head = record_id(b)

    def gaps(self, day):
        return self.days[self.pos[self.last] + 1 : self.pos[day]] if self.last else []

    def observe_end(self, d):
        for x in d["changes"]:
            if (
                x["state"] in DONE
                and x["id"] not in self.ends
                and any(x["id"] + "/" + p in self.events for p in PHASES)
            ):
                self.gap_changes.append(
                    dict(id=x["id"], state=x["state"], date=d["date"], origin="reconstruction")
                )

    def snapshots(self, d):
        picked = set(self.picks)
        by_id = {}
        for trigger in triggers(d, picked):
            key = trigger["id"]
            if key not in self.ends and key + "/" + trigger["phase"] not in self.events:
                by_id.setdefault(key, []).append(trigger["phase"])
        for r in d["results"].values():
            for e in r["events"]:
                phases = by_id.get(e["id"])
                if not phases:
                    continue
                points = r["patterns"].get(e["key"], {}).get("total")
                pick = d["date"] if "first_pick" in phases else self.picks.get(e["id"])
                yield compact_event(e, phases, points, pick)

    def outcomes(self, prices, ends):
        """Missing results remain retryable. A revision never replaces a valid label with a gap."""
        frames = {}
        for key, (start, e) in self.events.items():
            i = self.pos[start]
            s = e["symbol"]
            end = ends.get(e["id"], {})
            invalid = self.pos[end["date"]] if end.get("state") == "invalid" else None
            for h in R["horizons"]:
                due = i + h
                if due >= len(self.days):
                    continue
                old = self.labels.get((key, h))
                if s in prices and s not in frames:
                    frames[s] = prices[s].reindex(self.days).to_dict("records")
                # A cold vendor refresh can drop a previously observed signal-day bar.
                if s not in frames or not frames[s][i]["Close"] > 0:
                    result = dict(status="missing")
                else:
                    result = evaluate(frames, s, i, h, e["direction"] or 1, invalid=invalid)
                if old and result["status"] != "ok" and old["status"] == "ok":
                    continue
                side = e["direction"]
                values = {k: result.get(k) for k in ("gross", "net", "exit_net", "mfe", "mae")}
                values["underlying"] = values["gross"] * (side or 1) if result["status"] == "ok" else None
                if not side:
                    values.update(gross=None, net=None, exit_net=None)
                item = dict(
                    key=key,
                    h=h,
                    maturity=self.days[due],
                    status=result["status"],
                    revision=old["revision"] if old else 0,
                    **{k: round(v, 8) if v is not None else None for k, v in values.items()},
                )
                if old == item:
                    continue
                if old:
                    item["revision"] += 1
                yield item

    def append(self, d, prices, run, generated):
        day = d["date"]
        require(day == self.days[-1] and d["coverage"]["status"] != "blocked")
        require(live_window(day, datetime.fromisoformat(generated)))
        signals = list(self.snapshots(d))
        ids = {e["id"] for e in signals}
        changes = {}
        for x in self.gap_changes:
            changes.setdefault(x["id"], x)
        for x in d["changes"]:
            identity = x["id"]
            if (
                x["state"] in DONE
                and identity not in self.ends
                and (identity in ids or any(identity + "/" + p in self.events for p in PHASES))
            ):
                changes.setdefault(identity, dict(id=identity, state=x["state"], date=day, origin="forward"))
        outcomes = list(self.outcomes(prices, self.ends | changes))
        batch = clean(
            dict(
                version=1,
                origin="forward",
                previous=self.head,
                date=day,
                generated=generated,
                rules=RULES["version"],
                config=CONFIG_HASH,
                universe=UNIVERSE["version"],
                run_id=run,
                market=d["market"]["state"],
                gaps=self.gaps(day),
                missing=sorted(d["coverage"]["missing"]),
                cost_bp=[R["commission"], R["slippage"]],
                sectors={
                    s: {k: d["rows"][s][k] for k in ("trend20", "trend50")}
                    for s in UNIVERSE["sectors"]
                    if s in d["rows"]
                },
                scores={s: {k: r["raw"][k] for k in SCORES} for s, r in d["results"].items()},
                signals=signals,
                changes=list(changes.values()),
                outcomes=outcomes,
            )
        )
        self.accept(batch)
        path = self.root / path_for(self.head)
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError("unsafe journal path")
        if not path.exists():
            archive(path, batch)
        load(self.root, self.head)
        return dict(
            head=self.head,
            previous=batch["previous"],
            new_events=len(signals),
            outcomes=len(outcomes),
            revisions=sum(x["revision"] > 0 for x in outcomes),
            gaps=batch["gaps"],
            tracked_phases=len(self.events),
        )


def verify_head(root, doc):
    if doc.get("origin") != "forward":
        raise ValueError("reconstruction cannot enter production")
    record = doc["forward"]
    batch = load(root, record["head"])
    validate_fields(batch)
    require(live_window(batch["date"], datetime.fromisoformat(batch["generated"])))
    require(
        batch["previous"] == record["previous"]
        and batch["run_id"] == doc["run_id"]
        and batch["date"] == doc["as_of_et"]
        and batch["generated"] == doc["generated_at_bj"]
        and batch["config"] == doc["config_hash"]
        and record["new_events"] == len(batch["signals"])
        and record["outcomes"] == len(batch["outcomes"])
        and record["revisions"] == sum(x["revision"] > 0 for x in batch["outcomes"])
        and record["gaps"] == batch["gaps"]
    )
    return path_for(record["head"]).as_posix()
