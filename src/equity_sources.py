"""Dated TDX universe, point-in-time SW mapping and CSIndex observations."""

from datetime import datetime
from io import BytesIO
import math
import struct
import time
from zipfile import ZipFile

import requests

from archive import SW_CODES
from collector import SHANGHAI, SW_NAMES
from equity_store import atomic, digest

INDEX = {
    "000016": "上证50",
    "000300": "沪深300",
    "000905": "中证500",
    "000852": "中证1000",
    "932000": "中证2000",
    "399006": "创业板指",
    "000688": "科创50",
}
PREFIXES = {
    "sh": ("60", "688", "689"),
    "sz": ("000", "001", "002", "003", "300", "301", "302"),
    "bj": ("920",),
}


def clock():
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def get(url, params=None):
    for attempt in range(3):
        try:
            result = requests.get(url, params=params, timeout=(6, 25))
            result.raise_for_status()
            return result
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(2**attempt)


def cs2000(start, end):
    url = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
    values = get(
        url, {"indexCode": "932000", "startDate": start.replace("-", ""), "endDate": end.replace("-", "")}
    ).json()
    if str(values.get("code")) != "200":
        raise ValueError("中证指数返回错误")
    return {
        r["tradeDate"]: {"close": float(r["close"]), "pct_chg": float(r["changePct"]), "source": "中证指数"}
        for r in values["data"]
        if r["indexCode"] == "932000" and r["close"] and r["changePct"] is not None
    }


def industries(history, day):
    # Both effective date and publication/update date must already have occurred.
    import pandas as pd

    cutoff = pd.Timestamp(day)
    eligible = history[
        (pd.to_datetime(history.start_date) <= cutoff) & (pd.to_datetime(history.update_time) <= cutoff)
    ]
    latest = eligible.sort_values(["start_date", "update_time"]).drop_duplicates("symbol", keep="last")
    return {str(r.symbol).zfill(6): SW_NAMES.get(str(r.industry_code)[:2]) for r in latest.itertuples()}


def price(value):
    return round(value, 4) if math.isfinite(value) and 0 < value < 1e8 else None


def decode(blob, day, mapping, extra=None):
    stamp = str(day).replace("-", "")
    indices = dict.fromkeys(INDEX)
    indices["932000"] = extra
    rows, anomalies = [], []
    with ZipFile(BytesIO(blob)) as bundle:
        for market, prefixes in PREFIXES.items():
            base = market + stamp[2:]
            codes, quotes = bundle.read(base + ".cod"), bundle.read(base + ".md1")
            if len(codes) % 150 or len(quotes) != len(codes) // 150 * 512:
                raise ValueError("盘后包长度异常")
            for pos in range(0, len(codes), 150):
                rec = codes[pos : pos + 150]
                code = rec[:6].decode("ascii")
                is_index = code in INDEX and market == ("sz" if code == "399006" else "sh")
                if not is_index and not code.startswith(prefixes):
                    continue
                offset = 512 * struct.unpack_from("<H", rec, 32)[0]
                prev, op, high, low, close = map(price, struct.unpack_from("<5d", quotes, offset + 4))
                pct = round(100 * (close / prev - 1), 6) if close and prev else None
                if is_index:
                    if close and pct is not None:
                        indices[code] = {"close": close, "pct_chg": pct, "source": "通达信"}
                    continue
                vol = struct.unpack_from("<Q", quotes, offset + 56)[0]
                amount = struct.unpack_from("<d", quotes, offset + 72)[0]
                upper, lower = map(price, struct.unpack_from("<2d", quotes, offset + 354))
                name = rec[40:72].split(b"\0", 1)[0].decode("gbk").strip()
                # The dated file includes inactive and pre-listing rows. Keep these in the roster.
                state = "traded" if vol > 0 and amount > 0 else "no_trade"
                if (
                    not math.isfinite(amount)
                    or amount < 0
                    or bool(vol) != bool(amount)
                    or (
                        state == "traded"
                        and (
                            not all((op, high, low, close))
                            or not low <= min(op, close) <= max(op, close) <= high
                        )
                    )
                ):
                    state = "invalid"
                    anomalies.append(code)
                sector = mapping.get(code)
                rows.append(
                    dict(
                        date=str(day),
                        code=code,
                        name=name,
                        exchange=market,
                        open=op,
                        high=high,
                        low=low,
                        close=close,
                        pre_close=prev,
                        pct_chg=pct if state == "traded" else None,
                        volume=vol,
                        amount=round(amount, 2) if math.isfinite(amount) and amount >= 0 else None,
                        turnover_rate=None,
                        upper_limit=upper,
                        lower_limit=lower,
                        industry_code=SW_CODES.get(sector),
                        industry_name=sector,
                        status=state,
                    )
                )
    if any(sum(r["exchange"] == m for r in rows) < 1000 for m in ("sh", "sz")) or not any(
        r["exchange"] == "bj" for r in rows
    ):
        raise ValueError("交易所名录不全")
    if any(sum(r["exchange"] == m and r["status"] == "traded" for r in rows) < 1000 for m in ("sh", "sz")):
        raise ValueError("休市、未收盘或全市场有效报价严重不足")
    return dict(
        date=str(day),
        source="通达信分日盘后包",
        universe="当日沪深北股票代码表",
        source_sha256=digest(blob),
        indices=indices,
        anomalies=anomalies,
    ), rows


def acquire(root, day, history, index):
    stamp = str(day).replace("-", "")
    cache = root / "output/cache" / (stamp + ".zip")
    blob = (
        cache.read_bytes()
        if cache.exists()
        else get(f"https://www.tdx.com.cn/products/data/data/g4day/{stamp}.zip").content
    )
    result = decode(blob, day, industries(history, day) if history is not None else {}, index.get(stamp))
    if not cache.exists():
        atomic(cache, blob)
    return result
