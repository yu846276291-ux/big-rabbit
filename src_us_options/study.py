"""Isolate in-memory private state from the V1.1 collection/quality channel."""
from collections import Counter

from src_us_options import archive, audit, history, reports, research

STORAGE_ERRORS = (archive.ArchiveError, OSError, ValueError, TypeError, KeyError,
                  AttributeError, IndexError, ArithmeticError)


class Study:
    def __init__(self, token=None):
        self.store = archive.Archive(token) if token else None
        self.storage = "pending" if token else "unconfigured"
        self.rows = {}
        self.rosters = {}
        self.sessions, self.prices = [], {}
        self.prior = {}

    def completed(self, day):
        if self.store:
            self.storage = "pending"
            self.prior.clear()
            self.rows.clear()
            self.rosters.clear()
            try:
                return self.store.open(str(day))
            except STORAGE_ERRORS:
                self.storage = "unavailable"
        return False

    def load(self):
        if self.store and self.storage == "pending":
            try:
                self.prior = self.store.load(self.sessions)
            except STORAGE_ERRORS:
                self.storage = "unavailable"

    def finish(self, report):
        self.load()
        items, frames = {}, {}
        tested, failures = Counter(), Counter()
        for symbol, quality in report["results"].items():
            rows, spot = self.rows.get(symbol, ([], None))
            bars = self.prices.get(symbol, {})
            try:
                item = research.compute(rows, spot, self.close, self.sessions, bars)
                item["collection"] = quality["status"]
                item["coverage_pct"] = quality.get("coverage_pct", {})
                item["layers"] = quality.get("layers")
                universe = quality.get("universe", {})
                item["universe"] = {**universe, "roster_sha256": self.rosters.get(symbol)}
                eligible = bool(quality["status"] == "ok" and spot and self.calendar_ok
                                and universe.get("query_same_et_day"))
                item["history_eligible"] = eligible
                frame = history.frame(item)
                current = frame if eligible else {k: [] if k == "poor" else None for k in frame}
                history.enrich(item, current,
                               {d: group.get(symbol, {}) for d, group in self.prior.items()},
                               self.sessions)
                tested.update(audit.check(item, rows, spot, self.sessions, bars))
                archive.encode(item)
                items[symbol] = item
                if eligible:
                    frames[symbol] = frame
            except audit.Mismatch:
                failures["mismatch"] += 1
                items[symbol] = {"status": "recalculation_failed"}
            except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError):
                failures["calculation"] += 1
                items[symbol] = {"status": "calculation_failed"}
        if not self.calendar_ok:
            failures["calendar"] += 1
        if self.price_api_error:
            failures["stock_history"] += 1
        calculated = not failures and all(item["status"] == "ok" for item in items.values())
        research_status = "ok" if calculated else "partial"
        complete = calculated and report["quality_status"] == "ok"
        # This payload becomes visible only if the atomic ref update succeeds. A failed
        # write is reported independently in Actions, never as a successful archive.
        target = "saved" if complete else "saved_partial"
        private = reports.private_report(
            report, items, research_status=research_status, errors=dict(failures),
            archive_status=target if self.storage == "pending" else self.storage)
        markdown = reports.markdown(private)
        archive.encode(private)
        if self.store and self.storage == "pending":
            try:
                self.store.publish(private, markdown, frames, complete)
                self.storage = target
            except STORAGE_ERRORS:
                self.storage = "failed"
        report.update(research_status=research_status, report_complete=complete,
                      archive_status=self.storage, archive_complete=self.storage == "saved")
        report["research"] = {
            "availability": audit.availability(items), "recomputed": dict(tested),
            "errors": dict(failures), "calendar_ok": self.calendar_ok,
            "stock_history_ok": not self.price_api_error, "archive": self.storage,
            "rendered": True, "complete": complete and self.storage in ("saved", "unconfigured"),
        }
