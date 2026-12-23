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
        self.sessions, self.prices = [], {}
        self.prior = {}

    def completed(self, day):
        if self.store:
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
                frame = history.frame(item)
                history.enrich(item, frame, {d: group.get(symbol, {}) for d, group in self.prior.items()},
                               self.sessions)
                tested.update(audit.check(item, rows, spot, self.sessions, bars))
                archive.encode(item)
                items[symbol] = item
                if quality["status"] == "ok" and spot and self.calendar_ok:
                    frames[symbol] = frame
            except audit.Mismatch:
                failures["mismatch"] += 1
                items[symbol] = {"status": "recalculation_failed"}
            except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError):
                failures["calculation"] += 1
                items[symbol] = {"status": "calculation_failed"}
        private = reports.private_report(report, items)
        markdown = reports.markdown(private)
        archive.encode(private)
        complete = (not failures and self.calendar_ok and not self.price_api_error
                    and report["quality_status"] == "ok")
        if self.store and self.storage == "pending":
            try:
                self.store.publish(private, markdown, frames, complete)
                self.storage = "saved" if complete else "saved_partial"
            except STORAGE_ERRORS:
                self.storage = "failed"
        report["research"] = {
            "availability": audit.availability(items), "recomputed": dict(tested),
            "errors": dict(failures), "calendar_ok": self.calendar_ok,
            "stock_history_ok": not self.price_api_error, "archive": self.storage,
            "rendered": True, "complete": complete and self.storage in ("saved", "unconfigured"),
        }
