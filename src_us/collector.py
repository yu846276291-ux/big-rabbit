"""NYSE sessions, index membership and Yahoo daily OHLCV."""
import csv
import io
import json
import logging
import os
import re
import time
from datetime import date, timedelta
from xml.etree import ElementTree
from pathlib import Path
from zoneinfo import ZoneInfo

from .recovery import History

import pandas as pd
import pandas_market_calendars as calendars
import requests

# On Windows the requests backend also picks up the system proxy settings.
if os.name == "nt":
    os.environ.setdefault("YF_DISABLE_CURL_CFFI", "1")
import yfinance as yf

ET = ZoneInfo("America/New_York")
BEIJING = ZoneInfo("Asia/Shanghai")
FALLBACK = Path(__file__).with_name("universe_fallback.json")
SP_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
NDX_URL = "https://api.nasdaq.com/api/quote/list-type/nasdaq100"
SECTOR_URL = ("https://www.blackrock.com/ca/investors/en/products/239698/"
              "ishares-nasdaq-100-index-etf-cadhedged-fund/1464253357814.ajax"
              "?fileType=csv&fileName=XQQ_holdings&dataType=fund")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; USCloseReport/1.0)"}

BENCHMARKS = {"SPY":"标普500", "QQQ":"纳斯达克100", "DIA":"道琼斯工业", "IWM":"罗素2000", "RSP":"标普500等权"}
MACRO = {"^VIX":"VIX", "^TNX":"10年期美债收益率", "DX-Y.NYB":"美元指数"}
SECTORS = {"XLK":"科技", "XLF":"金融", "XLV":"医疗健康", "XLE":"能源", "XLI":"工业", "XLY":"可选消费",
           "XLP":"必选消费", "XLU":"公用事业", "XLB":"材料", "XLRE":"房地产", "XLC":"通讯服务"}
THEMES = {"SMH":"半导体", "IGV":"软件", "XBI":"生物科技", "ITA":"国防军工", "URA":"核电铀矿",
          "ARKK":"创新成长", "KWEB":"中概互联", "IBIT":"比特币现货", "GLD":"黄金", "TLT":"长期美债"}


def configure_cache(root):
    folder=(root/"output/us-yf-cache").resolve()
    folder.mkdir(parents=True,exist_ok=True)
    yf.set_tz_cache_location(str(folder))


def sessions_for(day, now):
    schedule = calendars.get_calendar("NYSE").schedule(day - timedelta(days=36), day)
    stamp = pd.Timestamp(day)
    if stamp not in schedule.index:
        logging.info("%s 非 NYSE 交易日，跳过", day)
        return []
    ready = schedule.at[stamp, "market_close"] + pd.Timedelta(minutes=20)
    if now < ready:
        logging.info("%s 尚未到结算时间 %s，跳过", day, ready.tz_convert(ET))
        return []
    return list(schedule.index.date)


def retry(label, fn):
    for attempt in range(4):
        try:
            return fn()
        except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
            if attempt == 3:
                raise
            logging.warning("%s 请求失败 %s，准备重试", label, type(exc).__name__)
            time.sleep(2 ** attempt)


def get(url):
    response = requests.get(url, headers=HEADERS, timeout=(5, 18))
    response.raise_for_status()
    return response


def symbol(value):
    value = str(value).strip().upper().replace(".", "-")
    if not re.fullmatch(r"[A-Z][A-Z0-9-]{0,9}", value):
        raise ValueError("成分代码无效")
    return value


def parse_sp(content):
    frames = pd.read_html(io.BytesIO(content), encoding="utf-8", attrs={"id": "constituents"}, flavor="lxml")
    frame = frames[0][["Symbol", "Security", "GICS Sector"]]
    if frame.isna().any().any():
        raise ValueError("标普成分表缺字段")
    rows = {symbol(t): {"name": n, "sector": s} for t,n,s in frame.itertuples(index=False, name=None)}
    if not 500 <= len(rows) <= 510 or len(rows) != len(frame):
        raise ValueError("标普成分表数量或唯一性异常")
    return rows


def parse_ndx(payload):
    data = payload["data"]
    records = data["data"]["rows"]
    rows = {symbol(r["symbol"]): {"name":r["companyName"], "sector":None} for r in records}
    if not 100 <= len(rows) <= 105 or len(rows) != len(records) or len(rows) != int(data["totalrecords"]):
        raise ValueError("纳指成分表不完整")
    return rows


def parse_sectors(content):
    lines = content.decode("utf-8-sig").splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("Ticker,Name,Sector,")), None)
    if start is None:
        raise ValueError("基金行业表格式异常")
    return {r["Ticker"]: ("Communication Services" if r["Sector"] == "Communication" else r["Sector"])
            for r in csv.DictReader(lines[start:]) if r.get("Asset Class") == "Equity"}


def universe(as_of):
    fallback = json.loads(FALLBACK.read_text(encoding="utf-8"))
    stocks = {}
    sources = {}
    for index, fetch in (("sp500", lambda: parse_sp(get(SP_URL).content)),
                         ("ndx100", lambda: parse_ndx(get(NDX_URL).json()))):
        try:
            rows = retry(index, fetch)
            sources[index] = f"在线 {as_of}"
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
            logging.warning("%s 使用本地快照（%s）", index, type(exc).__name__)
            rows = {k:v for k,v in fallback["stocks"].items() if index in v["indices"]}
            sources[index] = "本地 " + fallback["as_of"]
        for code, row in rows.items():
            stocks.setdefault(code, {"name":row["name"], "sector":row["sector"]})
    # The Nasdaq index feed uses ICB. Enrich only member symbols, never add fund holdings.
    unknown = [s for s,v in stocks.items() if not v["sector"]]
    if unknown:
        try:
            sectors = retry("XQQ 行业", lambda: parse_sectors(get(SECTOR_URL).content))
        except (ValueError, requests.RequestException):
            sectors = {}
        for ticker in unknown:
            stocks[ticker]["sector"] = sectors.get(ticker) or fallback["stocks"].get(ticker, {}).get("sector")
    return stocks, sources


def split_batch(frame, tickers):
    if frame.empty:
        return {}
    result = {}
    for ticker in tickers:
        if isinstance(frame.columns, pd.MultiIndex):
            if "Ticker" not in frame.columns.names:
                raise ValueError("Yahoo 列索引缺少 Ticker")
            if ticker not in frame.columns.get_level_values("Ticker"):
                continue
            bars = frame.xs(ticker, axis=1, level="Ticker")
        elif len(tickers) == 1:
            bars = frame
        else:
            raise ValueError("Yahoo 批量行情缺少证券标识")
        if {"Close", "Volume"} <= set(bars.columns) and not bars.index.has_duplicates:
            bars = bars[["Close","Volume"]].copy()
            idx = pd.DatetimeIndex(bars.index)
            bars.index = (idx.tz_convert(ET) if idx.tz is not None else idx).date
            result[ticker] = bars
    return result


def treasury(sessions):
    # Both legs of the curve use the Treasury's same-day par yields, quoted in percent.
    rows = {}
    for month in sorted({d.strftime("%Y%m") for d in sessions}):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
               f"?data=daily_treasury_yield_curve&field_tdr_date_value_month={month}")
        def read():
            root = ElementTree.fromstring(get(url).content)
            result = {}
            for item in root.findall("{*}entry"):
                d = date.fromisoformat(item.findtext(".//{*}NEW_DATE")[:10])
                result[d] = [pd.to_numeric(item.findtext(".//{*}"+f), errors="coerce") for f in ("BC_2YEAR","BC_10YEAR")]
            if not result:
                raise ValueError("美债曲线空表")
            return result
        try:
            rows.update(retry("美国财政部",read))
        except (requests.RequestException, ValueError, TypeError, ElementTree.ParseError) as exc:
            logging.warning("美国财政部 %s 暂缺 %s",month,type(exc).__name__)
    rates=pd.DataFrame.from_dict(rows,orient="index",columns=["UST2","UST10"])
    return {s:pd.DataFrame({"Close":rates[s],"Volume":float("nan")}) for s in rates if rates[s].notna().any()}


def download(tickers, sessions, *, historical=False):
    result = treasury(sessions) if {"UST2","UST10"}.intersection(tickers) else {}
    tickers = [s for s in tickers if s not in ("UST2","UST10")]
    history_only = {}
    recovery = History(sessions)
    day, prev = sessions[-1], sessions[-2]
    for i in range(0, len(tickers), 80):
        pending = list(tickers[i:i+80])
        for attempt in range(4):
            try:
                frame = yf.download(pending, start=sessions[0], end=day + timedelta(days=1), interval="1d",
                                    group_by="ticker", auto_adjust=False, multi_level_index=True,
                                    ignore_tz=True, threads=4, progress=False, timeout=15)
                batch = split_batch(frame, pending)
            except Exception as exc:
                logging.warning("Yahoo 批次异常 %s", type(exc).__name__)
                batch = {}
            for ticker, bars in batch.items():
                if not historical and ticker not in MACRO:
                    bars = recovery.restore(ticker, bars)
                if bars["Close"].notna().any():
                    history_only[ticker] = bars
                pair = bars.reindex([prev, day])
                if pair["Close"].between(0, float("inf"), inclusive="neither").all() and (
                        ticker in MACRO or 0 < pair.iloc[-1]["Volume"] < float("inf")):
                    result[ticker] = bars
            if historical:
                result.update({s:history_only[s] for s in pending if s in history_only})
            pending = [ticker for ticker in pending if ticker not in result]
            if not pending:
                break
            if attempt < 3:
                time.sleep(2 ** (attempt + 1))
        logging.info("行情进度 %d/%d，本批缺 %d", min(i+80,len(tickers)), len(tickers), len(pending))
    recovery.summary()
    for ticker, bars in history_only.items():
        if ticker not in result and day in bars.index and pd.notna(bars.at[day,"Close"]):
            result[ticker]=bars
    return result
