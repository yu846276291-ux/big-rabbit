"""Five-session, read-only US option data quality probe. Python 3.12 stdlib."""
import json
import math
import os
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta
from http.client import HTTPException
from itertools import batched
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CN = ZoneInfo("Asia/Shanghai")
PAPER = "https://paper-api.alpaca.markets/v2/"
DATA = "https://data.alpaca.markets/v1beta1/options/"
SYMBOLS = ("SPY", "QQQ", "NVDA", "MU", "AVGO", "AMD", "NBIS", "CRWV", "IREN", "AAOI")


class Problem(Exception):
    """Only fixed internal codes and HTTP status numbers may be reported."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, key, secret):
        if not key or not secret:
            raise Problem("missing_paper_keys")
        self.headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        self.open = build_opener(NoRedirect()).open
        self.calls = self.limited = self.retries = 0

    def get(self, url, **params):
        req = Request(url + "?" + urlencode(params), headers=self.headers)
        for attempt in range(3):
            time.sleep(0.4)  # at most 150 requests/min
            self.calls += 1
            wait = 2 ** attempt
            try:
                with self.open(req, timeout=15) as res:
                    return json.load(res)
            except HTTPError as e:
                code = "http_" + str(e.code)
                e.close()
                if e.code == 429:
                    self.limited += 1
                    retry = e.headers.get("Retry-After", "")
                    wait = min(60, int(retry)) if retry.isdigit() else 10 * wait
                elif not 500 <= e.code < 600:
                    raise Problem(code) from None
            except (OSError, HTTPException, ValueError):
                code = "network_or_json"
            if attempt < 2:
                self.retries += 1
                time.sleep(wait)
        raise Problem(code)


def pages(api, url, field, **params):
    seen = set()
    for _ in range(100):
        resp = api.get(url, **params)
        if not isinstance(resp, dict) or field not in resp:
            raise Problem("invalid_" + field)
        data = resp[field]
        if data is None and field == "bars":
            data = {}
        if not isinstance(data, list if field == "option_contracts" else dict):
            raise Problem("invalid_" + field)
        yield data
        token = resp.get("next_page_token")
        if not token:
            return
        if not isinstance(token, str) or token in seen:
            raise Problem("bad_page_token")
        seen.add(token)
        params["page_token"] = token
    raise Problem("page_limit")


def trading_window(api, start, now):
    day = now.date()
    if day < start:
        return "before_start", None
    if (day - start).days > 30:
        return "expired", None
    calendar = api.get(PAPER + "calendar", start=start, end=start + timedelta(days=30))
    if not isinstance(calendar, list):
        raise Problem("bad_calendar")
    closes = {date.fromisoformat(r["date"]): r["close"] for r in calendar}
    sessions = sorted(closes)[:5]
    if len(sessions) < 5 or sessions[0] < start:
        raise Problem("bad_calendar")
    if day > sessions[-1]:
        return "finished", None
    if day not in sessions:
        return "non_trading_day", None
    close = datetime.fromisoformat(f"{day}T{closes[day]}").replace(tzinfo=ET)
    if now < close + timedelta(minutes=35):
        return "too_early", None
    return sessions.index(day) + 1, close


def number(x):
    return type(x) in (float, int) and math.isfinite(x)


def dated_oi(row, day):
    try:
        asof = date.fromisoformat(row["open_interest_date"])
        if asof <= day and str(row["open_interest"]).isdigit():
            return asof.isoformat()
    except (KeyError, TypeError, ValueError):
        pass
    return None


def stamp(ts):
    try:
        dt = datetime.fromisoformat(ts)
        return dt.astimezone(ET) if dt.tzinfo else None
    except (TypeError, ValueError):
        return None


def quality(contracts, snaps, close):
    counts = Counter()
    oi_dates = Counter()
    for symbol, contract in contracts.items():
        asof = dated_oi(contract, close.date())
        if asof:
            oi_dates[asof] += 1
        snap = snaps.get(symbol) or {}
        if not snap:
            continue
        counts["snapshot"] += 1
        q = snap.get("latestQuote") or {}
        t = stamp(q.get("t"))
        if not t or t.date() != close.date():
            continue
        counts["same_day_quote"] += 1
        bid, ask = q.get("bp"), q.get("ap")
        if not (number(bid) and number(ask) and 0 < bid <= ask):
            continue
        counts["two_sided"] += 1
        if not close - timedelta(minutes=15) <= t <= close + timedelta(minutes=15):
            continue
        counts["near_close"] += 1
        if (ask - bid) / ((ask + bid) / 2) <= 0.2:
            counts["spread_le_20pct"] += 1
        iv = snap.get("impliedVolatility")
        greeks = snap.get("greeks") or {}
        counts["iv"] += int(number(iv) and iv > 0)
        counts["gamma"] += int(number(greeks.get("gamma")) and greeks["gamma"] >= 0)
    n = len(contracts)
    fields = ("snapshot", "same_day_quote", "two_sided", "near_close",
              "spread_le_20pct", "iv", "gamma")
    rates = {k: round(100 * counts[k] / n, 2) for k in fields}
    rates["dated_oi"] = round(100 * sum(oi_dates.values()) / n, 2)
    return {"contracts": n, "coverage_pct": rates, "oi_asof_counts": dict(oi_dates)}


def volume_probe(api, symbols, close):
    # No bar is not necessarily a failure: an option may not have traded.
    valid = set()
    for batch in batched(sorted(symbols), 100):
        for page in pages(api, DATA + "bars", "bars", symbols=",".join(batch),
                          timeframe="1Day", start=close.date(),
                          end=(close + timedelta(minutes=15)).isoformat(),
                          limit=1000):
            for name, rows in page.items():
                if name in batch:
                    for bar in rows:
                        at = stamp(bar.get("t"))
                        v = bar.get("v")
                        if at and at.date() == close.date() and number(v) and v >= 0:
                            valid.add(name)
    return round(100 * len(valid) / len(symbols), 2)


def probe(api, symbol, close):
    day = close.date()
    bounds = dict(expiration_date_gte=day + timedelta(days=1),
                  expiration_date_lte=day + timedelta(days=35), limit=1000)
    contracts = {}
    for batch in pages(api, PAPER + "options/contracts", "option_contracts",
                       underlying_symbols=symbol, status="active", **bounds):
        for item in batch:
            if item["underlying_symbol"] == symbol and str(item.get("size")) == "100":
                contracts[item["symbol"]] = item
    if not contracts:
        raise Problem("no_standard_contracts")
    snapshots = {}
    for batch in pages(api, DATA + "snapshots/" + symbol, "snapshots",
                       feed="indicative", **bounds):
        snapshots.update(batch)
    result = quality(contracts, snapshots, close)
    result["status"] = "ok" if result["coverage_pct"]["near_close"] else "no_valid_quotes"
    try:
        result["coverage_pct"]["daily_volume_bar"] = volume_probe(api, contracts, close)
    except Problem as e:
        result["volume_error"] = str(e)
        result["status"] = "partial"
    # A single usable quote is not evidence that an entire chain is healthy.
    rates = result["coverage_pct"]
    if result["status"] == "ok" and (
            rates["snapshot"] < 90 or not all(rates[field] for field in
                                              ("iv", "gamma", "dated_oi", "daily_volume_bar"))):
        result["status"] = "partial"
    return result


def collect(api, start, now, clock=lambda: datetime.now(CN)):
    session, close = trading_window(api, start, now)
    report = {"us_date": str(now.date()), "feed": "indicative", "session": session,
              "started_cn": now.astimezone(CN).isoformat(timespec="seconds")}
    if close is None:
        report["status"] = "skipped"
        return report
    results = report["results"] = {}
    for name in SYMBOLS:
        t = time.monotonic()
        try:
            item = probe(api, name, close)
        except Problem as e:
            item = {"status": str(e)}
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
            item = {"status": "invalid_payload"}
        item["seconds"] = round(time.monotonic() - t, 2)
        results[name] = item
        if item["status"] == "http_401":
            break
    deadline = datetime.combine(now.date() + timedelta(days=1),
                                datetime.strptime("07:30", "%H:%M").time(), CN)
    end = clock().astimezone(CN)
    report["elapsed_s"] = round((end - now).total_seconds(), 2)
    ok = sum(r["status"] == "ok" for r in results.values())
    report.update(ok_symbols=ok, calls=api.calls, retries=api.retries, limited=api.limited,
                  finished_cn=end.isoformat(timespec="seconds"), before_deadline=end < deadline)
    report["status"] = "ok" if ok == len(SYMBOLS) and end < deadline else "partial"
    return report


def main():
    try:
        now = datetime.now(ET)
        start = date.fromisoformat(os.getenv("PILOT_START") or str(now.date()))
        api = Client(os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY"))
        report = collect(api, start, now)
    except Problem as e:
        report = {"status": "failed", "error": str(e)}
    except Exception:
        # No exception text, credentials, response bodies or URLs in public logs.
        report = {"status": "failed", "error": "invalid_configuration_or_response"}
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return 0 if report["status"] in ("ok", "skipped") else 1


if __name__ == "__main__":
    sys.exit(main())
