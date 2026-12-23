"""Read-only US options collection. Keep contract data in memory only."""
import hashlib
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
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

# The isolated Actions entry point uses python -I, which omits the script directory.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src_us_options import analysis
from src_us_options.archive import VERSION
from src_us_options.study import Study

ET = ZoneInfo("America/New_York")
CN = ZoneInfo("Asia/Shanghai")
PAPER = "https://paper-api.alpaca.markets/v2/"
DATA = "https://data.alpaca.markets/v1beta1/options/"
STOCK_BARS = "https://data.alpaca.markets/v2/stocks/bars"
QUALITY_PREFIX = "options-v" + VERSION.replace(".", "")
SYMBOLS = ("SPY", "QQQ", "NVDA", "MU", "AVGO", "AMD", "NBIS", "CRWV", "IREN", "AAOI")
SNAPSHOT_URLS = {DATA + "snapshots/" + symbol for symbol in SYMBOLS} | {DATA + "snapshots"}
ENDPOINTS = SNAPSHOT_URLS | {PAPER + "calendar", PAPER + "options/contracts", DATA + "bars",
                             STOCK_BARS}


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
        if (url not in ENDPOINTS or (url in SNAPSHOT_URLS and params.get("feed") != "indicative")
                or (url == STOCK_BARS and params.get("feed") != "sip")):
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


def stock_closes(api, close):
    """Unadjusted consolidated history, requested at least 35 min after the close."""
    candidates = {s: [] for s in SYMBOLS}
    for page in pages(api, STOCK_BARS, "bars", symbols=",".join(SYMBOLS),
                      timeframe="1Day", feed="sip", adjustment="raw",
                      start=close.replace(hour=0, minute=0).isoformat(),
                      end=close.isoformat(), limit=1000):
        for name, bars in page.items():
            if name in candidates and isinstance(bars, list):
                candidates[name].extend(bars)
    prices = {}
    for name, bars in candidates.items():
        # No nearest-date / previous-close substitution, no ambiguous duplicate bars.
        if len(bars) != 1 or not isinstance(bars[0], dict):
            continue
        at = stamp(bars[0].get("t"))
        value = bars[0].get("c")
        if (at and at.date() == close.date() and at.time() == datetime.min.time()
                and analysis.number(value) and value > 0):
            prices[name] = Decimal(str(value))
    return prices


def research_inputs(api, close, study):
    """Pull a calendar window and one batch of split-adjusted closes, never future bars."""
    day = close.date()
    start = day - timedelta(days=420)
    study.close = close
    study.calendar_ok, study.price_api_error = False, True
    study.sessions = [str(day)]
    try:
        data = api.get(PAPER + "calendar", start=start, end=day)
        days = [iso_date(x["date"]) for x in data]
        if (not isinstance(data, list) or len(days) < 253 or days != sorted(set(days))
                or days[0] < start or days[-1] != day or any(d.weekday() > 4 for d in days)
                or data[-1]["close"] != close.strftime("%H:%M")):
            return
        study.sessions = list(map(str, days[-260:]))
        study.calendar_ok = True
        candidates = {s: {} for s in SYMBOLS}
        for page in pages(api, STOCK_BARS, "bars", symbols=",".join(SYMBOLS),
                          timeframe="1Day", feed="sip", adjustment="split", asof=str(day),
                          start=datetime.combine(days[-61], datetime.min.time(), ET).isoformat(),
                          end=close.isoformat(), limit=1000):
            for name, bars in page.items():
                if name not in candidates or not isinstance(bars, list):
                    continue
                for bar in bars:
                    if not isinstance(bar, dict):
                        continue
                    at = stamp(bar.get("t"))
                    if (not at or at.time() != datetime.min.time()
                            or str(at.date()) not in study.sessions[-61:]):
                        continue
                    d, price = str(at.date()), bar.get("c")
                    if d in candidates[name] or not analysis.number(price) or price <= 0:
                        candidates[name][d] = None
                    else:
                        candidates[name][d] = Decimal(str(price))
        study.prices = {s: {d: v for d, v in values.items() if v is not None}
                        for s, values in candidates.items()}
        study.price_api_error = False
    except Problem as e:
        if str(e) == "http_401":
            raise
    except (ValueError, TypeError, KeyError, IndexError):
        return


def observations(contracts, snaps, volumes, close, spot):
    return [analysis.observe(c, snaps.get(s), volumes[s][0] if s in volumes else None,
                             close, spot, stamp) for s, c in contracts.items()]


def quality(contracts, snaps, close, *, rows=None):
    """V1.0 field definitions. IV/Gamma coverage here still requires a near-close quote."""
    n = len(contracts)
    oi_dates = Counter(c.oi_date for c in contracts.values() if c.oi_date)
    rates = {"dated_oi": analysis.pct(sum(oi_dates.values()), n)}
    result = {"contracts": n, "coverage_pct": rates, "oi_asof_counts": dict(oi_dates),
              "by_type": dict(Counter(c.kind for c in contracts.values()))}
    if snaps is None:
        return result
    if rows is None:
        rows = observations(contracts, snaps, {}, close, None)
    counts = {
        "snapshot": sum(r.snapshot for r in rows),
        "same_day_quote": sum(r.quote_time is not None for r in rows),
        "two_sided": sum(r.mid is not None for r in rows),
        "near_close": sum(r.near for r in rows),
        "spread_le_20pct": sum(r.near and r.spread <= 20 for r in rows),
        "iv": sum(r.near and r.iv is not None for r in rows),
        "gamma": sum(r.near and r.gamma is not None for r in rows),
    }
    rates.update({k: analysis.pct(v, n) for k, v in counts.items()})
    result["missing_pct"] = {k: analysis.pct(sum(getattr(r, k) is None for r in rows), n)
                             for k in ("iv", "gamma")}
    return result


def volume_probe(api, symbols, close):
    # No bar is not necessarily a failure: an option may not have traded.
    valid, inconsistent = {}, set()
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
                    if at and at.date() == close.date() and type(v) is int and 0 <= v < 10**20:
                        if name in valid and valid[name][0] != v:
                            inconsistent.add(name)
                        valid[name] = (v, at.date().isoformat())
    for name in inconsistent:
        del valid[name]
    return valid


def universe_stats(rows, close, started, listed, quoted, finished, errors):
    """The active listing is a query-time universe, not a historical closing roster."""
    n = len(rows)
    has_quotes = "snapshot_error" not in errors
    complete = not errors
    snapshots = sum(r.snapshot for r in rows) if has_quotes else None
    near = sum(r.near for r in rows) if has_quotes else None
    observed = sum(r.quote_time is not None or r.volume is not None for r in rows) if complete else None
    same_date = started.date() == finished.date() == close.date()
    return {
        "contracts_start_et": started.isoformat(), "contracts_end_et": listed.isoformat(),
        "snapshots_end_et": quoted.isoformat(), "query_end_et": finished.isoformat(),
        "query_same_et_day": same_date, "contracts_n": n, "snapshot_n": snapshots,
        "no_snapshot_n": n - snapshots if has_quotes else None,
        "same_day_quote_n": sum(r.quote_time is not None for r in rows) if has_quotes else None,
        "two_sided_n": sum(r.mid is not None for r in rows) if has_quotes else None,
        "near_close_n": near, "near_close_per_snapshot_pct": analysis.pct(near, snapshots) if snapshots else None,
        "near_iv_n": sum(r.near and r.iv is not None for r in rows) if has_quotes else None,
        "volume_n": sum(r.volume is not None for r in rows) if "volume_error" not in errors else None,
        "same_day_evidence_n": observed, "no_same_day_evidence_n": n - observed if complete else None,
        "same_day_evidence_pct": analysis.pct(observed, n) if complete else None,
    }


def probe(api, symbol, close, *, spot=None, pool=None, study=None, clock=lambda: datetime.now(ET)):
    day = close.date()
    bounds = {"root_symbol": symbol, "expiration_date_gte": day + timedelta(days=1),
              "expiration_date_lte": day + timedelta(days=35), "limit": 1000}
    contracts = {}
    excluded = 0
    started = clock().astimezone(ET)
    for batch in pages(api, PAPER + "options/contracts", "option_contracts",
                       underlying_symbols=symbol, status="active", show_deliverables="true", **bounds):
        for item in batch:
            contract = standard_contract(item, symbol, day)
            if contract is None:
                excluded += 1
            elif contracts.setdefault(contract.symbol, contract) != contract:
                raise Problem("inconsistent_contract")
    listed = clock().astimezone(ET)
    if not contracts:
        raise Problem("no_standard_contracts")
    errors = {}
    snapshots = {}
    gaps = set()
    try:
        for batch in pages(api, DATA + "snapshots/" + symbol, "snapshots",
                           feed="indicative", **bounds):
            snapshots.update(batch)
    except Problem as e:
        if str(e) == "http_401":
            raise
        errors["snapshot_error"] = str(e)
        snapshots = None
    else:
        try:
            gaps = recheck_snapshots(api, contracts, snapshots)
        except Problem as e:
            if str(e) == "http_401":
                raise
            errors["recheck_error"] = str(e)
    quoted = clock().astimezone(ET)
    try:
        volumes = volume_probe(api, contracts, close)
    except Problem as e:
        if str(e) == "http_401":
            raise
        errors["volume_error"] = str(e)
        volumes = {}

    finished = clock().astimezone(ET)
    rows = observations(contracts, snapshots or {}, volumes, close, spot)
    if study is not None:
        study.rows[symbol] = rows, spot
        # Keep only hashes in private diagnostics, never the roster or contract quotes.
        study.rosters[symbol] = {
            "contracts": hashlib.sha256("\n".join(sorted(contracts)).encode()).hexdigest(),
            "snapshots": hashlib.sha256("\n".join(sorted(
                s for s in contracts if has_snapshot((snapshots or {}).get(s))
            )).encode()).hexdigest() if snapshots is not None else None,
        }
    result = quality(contracts, snapshots, close, rows=rows)
    result["universe"] = universe_stats(rows, close, started, listed, quoted, finished, errors)
    result.update(errors, excluded_rows=excluded)
    rates = result["coverage_pct"]
    if "volume_error" not in errors:
        result["volume_asof_counts"] = dict(Counter(d for _, d in volumes.values()))
        rates["daily_volume_bar"] = analysis.pct(len(volumes), len(contracts))
    if "snapshot_error" not in errors and "recheck_error" not in errors:
        missing = {s for s in gaps if not has_snapshot(snapshots.get(s))}
        result["snapshot_recheck"] = {"requested": len(gaps), "recovered": len(gaps - missing)}
        if missing and "volume_error" not in errors:
            result["snapshot_recheck"]["also_missing_bar_and_oi"] = sum(
                s not in volumes and contracts[s].oi_date is None for s in missing)

    if errors:
        result["status"] = "partial"
    elif not rates["near_close"]:
        result["status"] = "no_valid_quotes"
    elif rates["snapshot"] < 90 or not all(rates[k] for k in
                                          ("iv", "gamma", "dated_oi", "daily_volume_bar")):
        result["status"] = "partial"
    else:
        result["status"] = "ok"

    # A failed API is different from a measured absence of data.
    if not errors:
        result["layers"] = analysis.layers(rows)
        result["atm"] = analysis.atm(rows, spot)
        if pool is not None:
            pool.extend(rows)
    return result


def http_stats(api):
    return {"calls": api.calls, "limited": api.limited, "retries": api.retries}


def prior_success(day):
    """Look up the dated quality artifact, scoped to this repo and trusted ref."""
    name = f"{QUALITY_PREFIX}-ok-{day}"
    repo_id = int(os.environ["GITHUB_REPOSITORY_ID"])
    ref = os.environ["GITHUB_REF_NAME"]
    endpoint = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/actions/artifacts"
    request = Request(endpoint + "?" + urlencode({"name": name, "per_page": 100}), headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + os.environ["ACTIONS_READ_TOKEN"],
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            payload = json.load(response)
        artifacts = payload["artifacts"]
        if not isinstance(artifacts, list) or payload["total_count"] != len(artifacts):
            raise Problem("incomplete_run_history")
        for item in artifacts:
            run = item["workflow_run"]
            if (item["name"] == name and not item["expired"] and run["head_branch"] == ref
                    and run["repository_id"] == run["head_repository_id"] == repo_id):
                return True
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        raise Problem("history_unavailable") from None
    return False


def collect(api, start, now, clock=lambda: datetime.now(CN), *, verify_latest=False,
            completed=None, study=None):
    now = now.astimezone(ET)
    session, close = trading_window(api, start, now, verify_latest=verify_latest)
    day = close.date() if close else now.date()
    report = {"version": VERSION, "us_date": str(day), "feed": "indicative", "session": session,
              "started_cn": now.astimezone(CN).isoformat(timespec="seconds")}
    if close is None:
        report.update(status="skipped", reason=session, **http_stats(api))
        return report
    # Public artifacts cannot prove that a private transaction committed.
    private = study is not None and study.store is not None
    duplicate = study.completed(day) if private else completed and completed(day)
    if duplicate:
        report.update(status="skipped", reason="already_collected", **http_stats(api),
                      dedup_source="private_archive" if private else "quality_artifact",
                      archive_status="saved" if private else "unconfigured",
                      archive_complete=private)
        return report
    try:
        spots = stock_closes(api, close)
    except Problem as e:
        if str(e) == "http_401":
            raise
        report["stock_error"] = str(e)
        spots = {}
    if study:
        research_inputs(api, close, study)
    pool = []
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
            item = probe(api, name, close, spot=spots.get(name), pool=pool, study=study, clock=clock)
        except Problem as e:
            item = {"status": str(e)}
            unauthorized = str(e) == "http_401"
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError, IndexError):
            item = {"status": "invalid_payload"}
        item["stock_date"] = str(day) if name in spots else None
        item["seconds"] = round(time.perf_counter() - t, 6)
        item.update({k: value - before[k] for k, value in http_stats(api).items()})
        results[name] = item
    report["pooled"] = analysis.layers(pool)
    report["pooled_symbols"] = [s for s, r in results.items() if "layers" in r]
    deadline = datetime.combine(day + timedelta(days=1),
                                datetime.strptime("07:30", "%H:%M").time(), CN)
    end = clock().astimezone(CN)
    report["elapsed_s"] = round((end - now).total_seconds(), 2)
    ok = sum(r["status"] == "ok" for r in results.values())
    report.update(ok_symbols=ok, **http_stats(api),
                  finished_cn=end.isoformat(timespec="seconds"), before_deadline=end < deadline)
    passed = ok == len(SYMBOLS) and len(spots) == len(SYMBOLS)
    report.update(stock_feed="sip", aligned_symbols=len(spots),
                  quality_status="ok" if passed else "partial",
                  timing_status="on_time" if end < deadline else "late",
                  accepted=passed and not verify_latest and end < deadline)
    report["status"] = ("partial" if not passed else "late"
                        if not verify_latest and end >= deadline else "ok")
    if study:
        study.finish(report)
        if not report["research"]["complete"]:
            if report["archive_status"] in ("failed", "unavailable"):
                report["status"] = "archive_failed"
            elif report["research_status"] != "ok":
                report["status"] = "research_partial"
            else:
                report["status"] = "partial"
            report["accepted"] = False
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
        if report.get("reason") == "already_collected":
            reason = ("同版本完整私有归档" if report.get("dedup_source") == "private_archive"
                      else "同版本质量采集标记")
            lines.append(f"\n当日已有{reason}，跳过重复请求。")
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
    if "pooled" in report:
        lines.append(analysis.summary(report))
    if "research" in report:
        checks = report["research"]
        lines.append(f"\n研究计算 {checks['availability'].get('calculated', 0)} 个标的，"
                     f"复算 {sum(checks['recomputed'].values())} 项，归档 {checks['archive']}。")
        lines.append(f"\n采集质量 {report['quality_status']}，计算 {report['research_status']}，"
                     f"报告完整 {report['report_complete']}，时效 {report['timing_status']}。")
    return "\n".join(lines) + "\n"


def public_quality(report):
    """Explicit public schema. Never serialize private study objects or weighted amounts."""
    if "results" not in report:
        return report
    fields = ("version", "us_date", "feed", "session", "started_cn", "finished_cn", "status",
              "quality_status", "timing_status", "accepted", "calls", "limited", "retries",
              "elapsed_s", "ok_symbols", "before_deadline", "aligned_symbols", "research",
              "research_status", "archive_status", "archive_complete", "report_complete")
    result = {k: report[k] for k in fields if k in report}
    allowed = ("coverage_pct", "missing_pct", "by_type", "status", "stock_date", "seconds",
               "calls", "limited", "retries", "oi_asof_counts", "volume_asof_counts",
               "snapshot_error", "recheck_error", "volume_error", "contracts", "universe")
    result["results"] = {s: {k: v[k] for k in allowed if k in v}
                         for s, v in report["results"].items()}
    return result


def main():
    api = None
    try:
        now = datetime.now(ET)
        start = os.getenv("PILOT_START")
        start = iso_date(start) if start else None
        api = Client(os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY"))
        study = Study(os.getenv("OPTIONS_ARCHIVE_TOKEN"))
        report = collect(api, start, now, study=study, verify_latest=os.getenv("VERIFY_LATEST") == "true",
                         completed=prior_success if os.getenv("OPTIONS_REPORT") else None)
    except Problem as e:
        report = {"status": "failed", "error": str(e)}
    except Exception:  # noqa: BLE001
        # No exception text, credentials, response bodies or URLs in public logs.
        report = {"status": "failed", "error": "invalid_configuration_or_response"}
    if api:
        report.update(http_stats(api))
    report = public_quality(report)
    if "results" in report and (output := os.getenv("OPTIONS_REPORT")):
        Path(output).write_text(json.dumps(report, allow_nan=False), encoding="utf-8")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            quality_tag = "ok" if report["status"] in ("ok", "late") else "partial"
            print(f"artifact={QUALITY_PREFIX}-{quality_tag}-{report['us_date']}", file=out)
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as out:
            out.write(summary(report))
    if report["status"] == "late":
        print("::warning::数据质量通过，超过北京时间 07:30，未通过准时验收。")
    if report.get("research", {}).get("archive") == "unconfigured":
        print("::warning::未启用私有归档，研究报告仅在内存中验证，不保留历史。")
    return 0 if report["status"] in ("ok", "late", "skipped") else 1


if __name__ == "__main__":
    sys.exit(main())
