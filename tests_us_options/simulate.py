"""End-to-end fixture for five sessions. No keys, network, or real market data."""
import io
import json
import time
from datetime import date, datetime, timedelta
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from src_us_options import pilot as p

CAL = [{"date": f"2026-12-{i}", "close": "13:00" if i == 24 else "16:00"}
       for i in [21, 22, 23, 24, 28, 29, 30, 31]]


def make_contract(symbol, kind, strike, asof):
    side = "C" if kind == "call" else "P"
    return {
        "symbol": f"{symbol}261231{side}{strike * 1000:08d}",
        "underlying_symbol": symbol, "root_symbol": symbol, "type": kind,
        "status": "active", "size": "100", "multiplier": "100",
        "strike_price": str(strike), "expiration_date": "2026-12-31",
        "deliverables": [{"type": "equity", "symbol": symbol, "amount": "100",
                          "delayed_settlement": False}],
        "open_interest": "0", "open_interest_date": str(asof),
    }


class Fixture:
    """Exercise the real HTTP parser with synthetic responses, including one 429."""

    def __init__(self, index):
        self.asof = CAL[index - 1]["date"] if index else "2026-12-18"
        session = CAL[index]
        self.close = datetime.fromisoformat(
            session["date"] + "T" + session["close"]).replace(tzinfo=p.ET)
        self.throttle = index == 0

    def __call__(self, request, timeout):
        url = urlsplit(request.full_url)
        query = parse_qs(url.query)
        if url.path == "/v2/calendar":
            data = CAL
        elif url.path == "/v2/stocks/bars":
            at = self.close.replace(hour=0).isoformat()
            data = {"bars": {s: [{"t": at, "c": 100}] for s in p.SYMBOLS}}
        elif url.path == "/v2/options/contracts":
            name = query["underlying_symbols"][0]
            self.rows = [make_contract(name, kind, strike, self.asof)
                         for strike in range(98, 103) for kind in ("call", "put")]
            data = {"option_contracts": self.rows}
        elif url.path.endswith("/snapshots"):
            data = {"snapshots": {}}
        elif "/snapshots/" in url.path:
            if self.throttle:
                self.throttle = False
                raise HTTPError("fixture", 429, "", {"Retry-After": "2"}, None)
            symbol = url.path.split("/")[-1]
            index = p.SYMBOLS.index(symbol)
            snaps = {}
            for i, row in enumerate(self.rows[:10 - index % 2]):
                quote = self.close - timedelta(minutes=45 if i == 0 else 1)
                snaps[row["symbol"]] = {
                    "latestQuote": {"bp": 1.5, "ap": 1.6, "t": quote.isoformat()},
                    "greeks": {"gamma": 0.02} if i >= index % 4 else None,
                    "impliedVolatility": 0.4 if i >= index % 3 else None,
                }
            data = {"snapshots": snaps}
        elif url.path == "/v1beta1/options/bars":
            at = self.close.replace(hour=0).isoformat()
            data = {"bars": {s: [{"t": at, "v": 7}]
                             for s in query["symbols"][0].split(",")[:8]}}
        else:
            raise AssertionError("unexpected endpoint")
        return io.BytesIO(json.dumps(data).encode())


@patch("time.sleep", lambda _: None)
def simulate(index):
    client = p.Client("fixture-id", "fixture-secret")
    client.open = fixture = Fixture(index)
    now = fixture.close.replace(hour=17, minute=30)
    start = time.perf_counter()
    return p.collect(client, date(2026, 12, 21), now,
                     lambda: now + timedelta(seconds=time.perf_counter() - start))


if __name__ == "__main__":
    print("# 期权采集离线验证\n\n合成样本。429 为注入故障，耗时不含网络与等待。\n")
    for index in range(5):
        report = simulate(index)
        print(p.summary(report, simulated=True))
        if report["session"] != index + 1 or report["status"] != "ok":
            raise SystemExit(1)
