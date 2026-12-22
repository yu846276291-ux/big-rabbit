"""Read-only US options collection. Keep contract data in memory only."""
import json
import os
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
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
SNAPSHOT_URLS = {DATA + "snapshots/" + symbol for symbol in SYMBOLS} | {DATA + "snapshots"}
ENDPOINTS = SNAPSHOT_URLS | {PAPER + "calendar", PAPER + "options/contracts", DATA + "bars"}


class Problem(Exception):
    """Only fixed internal codes and HTTP status numbers may be reported."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, key, secret):
        if not key or not key.strip() or not secret or not secret.strip():
            raise Problem("missing_paper_keys")
        self.headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        self.open = build_opener(NoRedirect()).open
        self.calls = self.limited = self.retries = 0

    def get(self, url, **params):
        if url not in ENDPOINTS or (url in SNAPSHOT_URLS and params.get("feed") != "indicative"):
            raise Problem("unsupported_endpoint_or_feed")
        req = Request(url + "?" + urlencode(params), headers=self.headers, method="GET")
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
                    headers = e.headers or {}
                    try:
                        if "Retry-After" in headers:
                            delay = int(headers["Retry-After"])
                        else:
                            delay = int(headers["X-RateLimit-Reset"]) - int(time.time()) + 1
                        wait = max(wait, min(60, delay))
                    except (KeyError, TypeError, ValueError):
                        wait *= 10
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
        if token is None or token == "":
            return
        if not isinstance(token, str) or token in seen:
            raise Problem("bad_page_token")
        seen.add(token)
        params["page_token"] = token
    raise Problem("page_limit")


def iso_date(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("invalid_date")
    return parsed


def trading_window(api, start, now, *, verify_latest=False):
    """An optional ET start selects a fixed five-session window, never history."""
    day = now.date()
    if verify_latest and start:
        raise Problem("conflicting_modes")
    first = day - timedelta(days=14) if verify_latest else start or day
    if day < first:
        return "before_start", None
    if (day - first).days > 30:
        return "expired", None
    last = first + timedelta(days=30) if start else day
    calendar = api.get(PAPER + "calendar", start=first, end=last)
    if not isinstance(calendar, list):
        raise Problem("bad_calendar")
    closes = {}
    try:
        for row in calendar:
            d = iso_date(row["date"])
            if d in closes or d.weekday() >= 5 or not first <= d <= last:
                raise Problem("bad_calendar")
            hour = datetime.strptime(row["close"], "%H:%M").time()
            closes[d] = datetime.combine(d, hour, ET)
    except (KeyError, ValueError, TypeError):
        raise Problem("bad_calendar") from None
    if verify_latest:
        # Only latest quotes exist. Don't reuse a live session for yesterday's close.
        opened = now.replace(hour=9, minute=30, second=0, microsecond=0)
        if day in closes and opened <= now < closes[day] + timedelta(minutes=35):
            return "too_early", None
        eligible = [c for c in closes.values() if c + timedelta(minutes=35) <= now]
        if not eligible:
            raise Problem("no_closed_session")
        return "verify_latest", max(eligible)
    sessions = sorted(closes)[:5]
    if start and len(sessions) < 5:
        raise Problem("bad_calendar")
    if start and day > sessions[-1]:
        return "finished", None
    if day not in sessions:
        return "non_trading_day", None
    close = closes[day]
    if now < close + timedelta(minutes=35):
        return "too_early", None
    return sessions.index(day) + 1 if start else "daily", close


def number(x):
    return type(x) in (float, int) and -sys.float_info.max <= x <= sys.float_info.max


def dated_oi(row, day):
    try:
        asof = iso_date(row["open_interest_date"])
        value = str(row["open_interest"])
        if asof <= day and value.isascii() and value.isdecimal() and len(value) <= 20:
            return asof.isoformat()
    except (KeyError, TypeError, ValueError):
        pass
    return None


def stamp(ts):
    try:
        dt = datetime.fromisoformat(ts)
        return dt.astimezone(ET) if dt.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class Contract:
    """Private data, never serialize this object in the public report."""
    symbol: str
    kind: str
    strike: Decimal
    expiration: date
    open_interest: int | None
    oi_date: str | None


def standard_contract(row, underlying, day):
    """Require an ordinary OCC series delivering exactly 100 underlying shares."""
    try:
        if (row["underlying_symbol"] != underlying or row.get("root_symbol", underlying) != underlying
                or row["status"] != "active" or row["type"] not in ("call", "put")
                or Decimal(str(row["size"])) != 100 or Decimal(str(row["multiplier"])) != 100):
            return None
        delivery = row["deliverables"]
        if not isinstance(delivery, list) or len(delivery) != 1:
            return None
        leg = delivery[0]
        if (leg["type"] != "equity" or leg["symbol"] != underlying
                or leg["delayed_settlement"] is not False or Decimal(str(leg["amount"])) != 100):
            return None
        expiry = iso_date(row["expiration_date"])
        strike = Decimal(str(row["strike_price"]))
        if not 1 <= (expiry - day).days <= 35 or not 0 < strike < 100000:
            return None
        units = strike * 1000
        side = "C" if row["type"] == "call" else "P"
        if units != int(units) or row["symbol"] != f"{underlying}{expiry:%y%m%d}{side}{int(units):08d}":
            return None
        asof = dated_oi(row, day)
        oi = int(row["open_interest"]) if asof else None
        return Contract(row["symbol"], row["type"], strike, expiry, oi, asof)
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return None


def has_snapshot(value):
    return isinstance(value, dict) and bool(value)


def recheck_snapshots(api, contracts, snapshots):
    """Ask the contract-specific endpoint once for gaps in the chain."""
    gaps = {s for s in contracts if not has_snapshot(snapshots.get(s))}
    for batch in batched(sorted(gaps), 100):
        for page in pages(api, DATA + "snapshots", "snapshots", feed="indicative",
                          symbols=",".join(batch), limit=100):
            for s in batch:
                if has_snapshot(page.get(s)):
                    snapshots[s] = page[s]
    return gaps


def quality(contracts, snaps, close):
    """Keep raw field availability separate from quote freshness and spreads."""
    counts = Counter()
    n = len(contracts)
    oi_dates = Counter(c.oi_date for c in contracts.values() if c.oi_date)
    rates = {"dated_oi": round(100 * sum(oi_dates.values()) / n, 2)}
    result = {"contracts": n, "coverage_pct": rates, "oi_asof_counts": dict(oi_dates),
              "by_type": dict(Counter(c.kind for c in contracts.values()))}
    if snaps is None:  # A failed request is not a measured 100% missing rate.
        return result
    for symbol in contracts:
        snap = snaps.get(symbol)
        if not has_snapshot(snap):
            continue
        counts["snapshot"] += 1
        iv = snap.get("impliedVolatility")
        greeks = snap.get("greeks")
        gamma = greeks.get("gamma") if isinstance(greeks, dict) else None
        has_iv = number(iv) and iv > 0
        has_gamma = number(gamma) and gamma >= 0
        counts["has_iv"] += has_iv
        counts["has_gamma"] += has_gamma
        q = snap.get("latestQuote")
        if not isinstance(q, dict):
            continue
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
        counts["iv"] += has_iv
        counts["gamma"] += has_gamma
    fields = ("snapshot", "same_day_quote", "two_sided", "near_close",
              "spread_le_20pct", "iv", "gamma")
    rates.update({k: round(100 * counts[k] / n, 2) for k in fields})
    result["missing_pct"] = {
        k: round(100 * (n - counts["has_" + k]) / n, 2) for k in ("iv", "gamma")
    }
    return result


def volume_probe(api, symbols, close):
    # No bar is not necessarily a failure: an option may not have traded.
    valid = {}
    for batch in batched(sorted(symbols), 100):
        for page in pages(api, DATA + "bars", "bars", symbols=",".join(batch),
                          timeframe="1Day", start=close.replace(hour=0, minute=0).isoformat(),
                          end=(close + timedelta(minutes=15)).isoformat(),
                          limit=1000):
            for name, rows in page.items():
                if name not in batch or rows is None:
                    continue
                if not isinstance(rows, list):
                    raise Problem("invalid_bars")
                for bar in rows:
                    if not isinstance(bar, dict):
                        continue
                    at = stamp(bar.get("t"))
                    v = bar.get("v")
                    if at and at.date() == close.date() and type(v) is int and v >= 0:
                        valid[name] = (v, at.date().isoformat())
    return valid


def probe(api, symbol, close):
    day = close.date()
    bounds = {"root_symbol": symbol, "expiration_date_gte": day + timedelta(days=1),
              "expiration_date_lte": day + timedelta(days=35), "limit": 1000}
    contracts = {}
    excluded = 0
    for batch in pages(api, PAPER + "options/contracts", "option_contracts",
                       underlying_symbols=symbol, status="active", show_deliverables="true", **bounds):
        for item in batch:
            contract = standard_contract(item, symbol, day)
            if contract is None:
                excluded += 1
            elif contracts.setdefault(contract.symbol, contract) != contract:
                raise Problem("inconsistent_contract")
    if not contracts:
        raise Problem("no_standard_contracts")
    missing = set()
    try:
        snapshots = {}
        for batch in pages(api, DATA + "snapshots/" + symbol, "snapshots",
                           feed="indicative", **bounds):
            snapshots.update(batch)
    except Problem as e:
        if str(e) == "http_401":
            raise
        result = quality(contracts, None, close)
        result.update(status="partial", snapshot_error=str(e))
    else:
        try:
            gaps = recheck_snapshots(api, contracts, snapshots)
        except Problem as e:
            if str(e) == "http_401":
                raise
            result = quality(contracts, snapshots, close)
            result.update(status="partial", recheck_error=str(e))
        else:
            missing = {s for s in gaps if not has_snapshot(snapshots.get(s))}
            result = quality(contracts, snapshots, close)
            result["snapshot_recheck"] = {"requested": len(gaps), "recovered": len(gaps - missing)}
            result["status"] = "ok" if result["coverage_pct"]["near_close"] else "no_valid_quotes"
    result["excluded_rows"] = excluded
    try:
        volumes = volume_probe(api, contracts, close)
        if missing:
            result["snapshot_recheck"]["also_missing_bar_and_oi"] = sum(
                s not in volumes and contracts[s].oi_date is None for s in missing)
        result["volume_asof_counts"] = dict(Counter(d for _, d in volumes.values()))
        result["coverage_pct"]["daily_volume_bar"] = round(100 * len(volumes) / len(contracts), 2)
    except Problem as e:
        if str(e) == "http_401":
            raise
        result["volume_error"] = str(e)
        result["status"] = "partial"
    # A single usable quote is not evidence that an entire chain is healthy.
    rates = result["coverage_pct"]
    if result["status"] == "ok" and (
            rates["snapshot"] < 90 or not all(rates[field] for field in
                                              ("iv", "gamma", "dated_oi", "daily_volume_bar"))):
        result["status"] = "partial"
    return result


def http_stats(api):
    return {"calls": api.calls, "limited": api.limited, "retries": api.retries}


def collect(api, start, now, clock=lambda: datetime.now(CN), *, verify_latest=False):
    now = now.astimezone(ET)
    session, close = trading_window(api, start, now, verify_latest=verify_latest)
    day = close.date() if close else now.date()
    report = {"us_date": str(day), "feed": "indicative", "session": session,
              "started_cn": now.astimezone(CN).isoformat(timespec="seconds")}
    if close is None:
        report.update(status="skipped", **http_stats(api))
        return report
    results = report["results"] = {}
    unauthorized = False
    for name in SYMBOLS:
        if unauthorized:
            results[name] = {"status": "skipped_auth", "calls": 0, "limited": 0,
                             "retries": 0, "seconds": 0}
            continue
        t = time.perf_counter()
        before = http_stats(api)
        try:
            item = probe(api, name, close)
        except Problem as e:
            item = {"status": str(e)}
            unauthorized = str(e) == "http_401"
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError, IndexError):
            item = {"status": "invalid_payload"}
        item["seconds"] = round(time.perf_counter() - t, 6)
        item.update({k: value - before[k] for k, value in http_stats(api).items()})
        results[name] = item
    deadline = datetime.combine(day + timedelta(days=1),
                                datetime.strptime("07:30", "%H:%M").time(), CN)
    end = clock().astimezone(CN)
    report["elapsed_s"] = round((end - now).total_seconds(), 2)
    ok = sum(r["status"] == "ok" for r in results.values())
    report.update(ok_symbols=ok, **http_stats(api),
                  finished_cn=end.isoformat(timespec="seconds"), before_deadline=end < deadline)
    report["status"] = "ok" if ok == len(SYMBOLS) and (verify_latest or end < deadline) else "partial"
    return report


def summary(report, *, simulated=False):
    """Render only the aggregate report. Never pass through server messages."""
    label = "离线模拟 · 合成数据" if simulated else "Alpaca Paper · 免费参考行情"
    lines = [f"### {label} · {report.get('us_date', '—')} · {report['status']}", ""]
    if "error" in report:
        lines.append(report["error"])
    if "session" in report:
        lines.append(f"运行窗口 {report['session']} · 请求 {report['calls']} · "
                     f"重试 {report['retries']} · HTTP 429 共 {report['limited']} 次")
    if report.get("session") == "verify_latest":
        lines.append(f"\n采集于北京时间 {report['started_cn']}。用最新快照核验最近收盘日，"
                     "仅验证字段质量，不计入按时试采。")
    if "results" not in report:
        return "\n".join(lines) + "\n"
    lines += [
        (f"\n通过 {report['ok_symbols']}/{len(report['results'])} · "
         f"耗时 {report['elapsed_s']} 秒 · 07:30 前完成 {'是' if report['before_deadline'] else '否'}"),
        "",
        ("| 标的 | 状态 | Call / Put | 快照% | 收盘附近双边% | IV 缺失% | Gamma 缺失% | "
         "成交量% | 成交量日期 | OI% | OI 日期（合约数） | 429 | 重试 | 秒 |"),
        "|---|---|---:|---:|---:|---:|---:|---:|---|---:|---|---:|---:|---:|",
    ]
    for name, item in report["results"].items():
        rates = item.get("coverage_pct", {})
        missing = item.get("missing_pct", {})
        kinds = item.get("by_type")
        sides = f"{kinds.get('call', 0)} / {kinds.get('put', 0)}" if kinds else "—"
        dates = "、".join(f"{d} ({n})" for d, n in sorted(item.get("oi_asof_counts", {}).items()))
        volume = "、".join(item.get("volume_asof_counts", {}))
        status = [item["status"]]
        for field in ("snapshot_error", "recheck_error", "volume_error"):
            if field in item:
                status.append(f"{field} {item[field]}")
        cells = [name, " · ".join(status), sides, rates.get("snapshot"), rates.get("near_close"),
                 missing.get("iv"), missing.get("gamma"), rates.get("daily_volume_bar"),
                 volume or None, rates.get("dated_oi"), dates or None, item["limited"],
                 item["retries"], item["seconds"]]
        lines.append("| " + " | ".join("—" if x is None else str(x) for x in cells) + " |")
    return "\n".join(lines) + "\n"


def main():
    api = None
    try:
        now = datetime.now(ET)
        start = os.getenv("PILOT_START")
        start = iso_date(start) if start else None
        api = Client(os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY"))
        report = collect(api, start, now, verify_latest=os.getenv("VERIFY_LATEST") == "true")
    except Problem as e:
        report = {"status": "failed", "error": str(e)}
    except Exception:  # noqa: BLE001
        # No exception text, credentials, response bodies or URLs in public logs.
        report = {"status": "failed", "error": "invalid_configuration_or_response"}
    if api:
        report.update(http_stats(api))
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as out:
            out.write(summary(report))
    return 0 if report["status"] in ("ok", "skipped") else 1


if __name__ == "__main__":
    sys.exit(main())
