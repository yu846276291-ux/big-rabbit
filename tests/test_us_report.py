"""Discoverable in either market's standalone environment."""
from datetime import date, datetime, timedelta
from importlib.util import find_spec
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if not all(find_spec(dep) for dep in ("yfinance", "pandas_market_calendars")):
    raise unittest.SkipTest("美股测试使用独立的 requirements-us.txt")

import pandas as pd
from src_us import collector as c, main as app, mailer, processor as p

DAY = date(2026, 12, 1)
NOW = datetime(2026, 12, 2, 11, tzinfo=c.ET)
SESSIONS = c.sessions_for(DAY,NOW)
SOURCES = {"sp500":"测试快照", "ndx100":"测试快照"}
STOCKS = {k:{"name":k, "sector":"Industrials"} for k in ("GAIN","LOSS","LOSS2","SMALL")}


def sample(tickers, sessions):
    bars = {}
    for t in tickers:
        close = {"GAIN":105,"LOSS":95,"LOSS2":94,"SMALL":110,
                 "RSP":103,"SPY":101,"^TNX":5.054}.get(t,100)
        previous = 4.923 if t=="^TNX" else 100
        vol = {"LOSS":10_000_000,"LOSS2":4_000_000,"SMALL":100}.get(t,4_000_000)
        bars[t] = pd.DataFrame({"Close":[previous]*(len(sessions)-1)+[close],
                                "Volume":[2_000_000]*(len(sessions)-1)+[vol]},index=sessions)
    return bars


def day_data():
    return sample(set(STOCKS) | c.BENCHMARKS.keys() | c.SECTORS.keys() | c.THEMES.keys() | c.MACRO.keys(),SESSIONS)


class UsReportTests(unittest.TestCase):
    def test_thanksgiving_early_close_and_summer_buffer(self):
        for d,h,m,expected in ((date(2026,11,26),17,0,False),(date(2026,11,27),13,19,False),
                               (date(2026,11,27),13,20,True),(date(2026,6,15),16,19,False),
                               (date(2026,6,15),16,20,True)):
            with self.subTest(d=d,m=m):
                self.assertEqual(bool(c.sessions_for(d,datetime(d.year,d.month,d.day,h,m,tzinfo=c.ET))),expected)

    def test_holiday_leaves_all_files_and_email_untouched(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(c,"universe") as fetch, patch.object(mailer,"send") as send:
            root=Path(folder)
            report=root/"us_latest_report.md"
            report.write_bytes(b"previous")
            app.run(date(2026,11,26),root=root,now=NOW)
            self.assertEqual(report.read_bytes(),b"previous")
            self.assertEqual(list(root.iterdir()),[report])
            fetch.assert_not_called()
            send.assert_not_called()

    def test_yahoo_column_order_and_single_symbol(self):
        idx=pd.to_datetime(["2026-12-01"])
        for ticker_first in (False,True):
            bars=pd.DataFrame([[100,1000]],index=idx,columns=pd.MultiIndex.from_tuples(
                [("Close","SPY"),("Volume","SPY")],names=["Price","Ticker"]))
            if ticker_first:
                bars.columns=bars.columns.swaplevel()
            self.assertEqual(c.split_batch(bars,["SPY"])["SPY"].at[DAY,"Close"],100)
        flat=pd.DataFrame({"Close":[20],"Volume":[1]},index=idx)
        self.assertEqual(c.split_batch(flat,["AA"])["AA"].at[DAY,"Volume"],1)

    def test_universe_fallback_contains_only_index_members(self):
        with patch.object(c,"get",side_effect=c.requests.Timeout()),patch.object(c.time,"sleep"):
            stocks,sources=c.universe(DAY)
        raw=json.loads(c.FALLBACK.read_text(encoding="utf-8"))
        self.assertEqual(set(stocks),set(raw["stocks"]))
        self.assertTrue(all(set(r["indices"]) <= {"sp500","ndx100"} and r["indices"] and r["sector"] for r in raw["stocks"].values()))
        self.assertIn("本地",sources["sp500"])
        self.assertIn("BRK-B",stocks)
        self.assertEqual(c.symbol("BRK.B"),"BRK-B")

    def test_retry_only_missing_no_stale_close(self):
        bars=sample(["SPY","QQQ"],SESSIONS)
        def fetch(pending,**kwargs):
            self.assertFalse(kwargs["auto_adjust"])
            selected={k:bars[k].copy() for k in pending}
            if len(pending)==2:
                selected["QQQ"]=selected["QQQ"].iloc[:-1]
            return pd.concat(selected,axis=1,names=["Ticker","Price"])
        with patch.object(c.yf,"download",side_effect=fetch) as f,patch.object(c.time,"sleep"):
            result=c.download(["SPY","QQQ"],SESSIONS)
        self.assertEqual(set(result),{"SPY","QQQ"})
        self.assertEqual(f.call_args_list[-1].args[0],["QQQ"])

    def test_rank_units_and_macro_degradation(self):
        bars=day_data()
        del bars["DX-Y.NYB"]
        d=p.snapshot(bars,SESSIONS,STOCKS,SOURCES)
        self.assertEqual([r["symbol"] for r in d["winners"]],["GAIN"])
        self.assertEqual([r["symbol"] for r in d["losers"]],["LOSS","LOSS2"])
        self.assertEqual(d["winners"][0]["rvol"],2)
        self.assertEqual(d["winners"][0]["amount"],4.2)
        self.assertEqual(d["macro"]["^TNX"]["bp"],13.1)
        self.assertEqual(d["breadth_pp"],2)
        self.assertIsNone(d["macro"]["DX-Y.NYB"])
        self.assertEqual(len(d["sectors"]),11)
        self.assertEqual(len(d["themes"]),10)
        text=p.markdown(p.report([d], "测试时间"))
        self.assertIn("今日接口暂缺",text)
        self.assertIn("当前第 1/5",text)
        del bars["XLK"]
        with self.assertRaises(ValueError):
            p.snapshot(bars,SESSIONS,STOCKS,SOURCES)

    def test_exact_amount_cutoff_and_calendar_windows(self):
        bars=day_data()
        bars["GAIN"].at[DAY,"Close"]=150
        bars["GAIN"].at[DAY,"Volume"]=2_000_000
        bars["GAIN"].loc[SESSIONS[-6],"Close"]=120
        bars["GAIN"].loc[SESSIONS[-11],"Close"]=125
        r=p.metrics(bars["GAIN"],SESSIONS)
        self.assertEqual(r["pct5"],25)
        self.assertAlmostEqual(r["pct10"],20)
        self.assertEqual(p.snapshot(bars,SESSIONS,STOCKS,SOURCES)["winners"][0]["amount"],3)
        bars["GAIN"]=bars["GAIN"].drop(SESSIONS[-6])
        r=p.metrics(bars["GAIN"],SESSIONS)
        self.assertIsNone(r["rvol"])
        self.assertIsNone(r["pct5"])
        bars["GAIN"].at[DAY,"Volume"]-=1
        self.assertFalse(p.snapshot(bars,SESSIONS,STOCKS,SOURCES)["winners"])

    def test_backfill_preview_hits_and_no_duplicate_mail(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(c,"universe",return_value=(STOCKS,SOURCES)), \
                patch.object(c,"download",side_effect=sample),patch.object(mailer,"configured",return_value=True), \
                patch.object(mailer,"send") as send:
            root=Path(tmp)
            app.run(DAY,True,root,NOW)
            d=app.run(DAY-timedelta(days=1),True,root,NOW)
            send.assert_not_called()
            self.assertIn(str(DAY),(root/"us_latest_report.md").read_text(encoding="utf-8").splitlines()[2])
            self.assertIn(str(DAY-timedelta(days=1)),(root/"output/us_preview.html").read_text(encoding="utf-8"))
            self.assertTrue(all(r[1]==2 for r in p.hits([d,d],"top")))
            self.assertIn("当前第 2/10",(root/"us_latest_report.md").read_text(encoding="utf-8"))
            app.run(DAY,False,root,NOW)
            app.run(DAY,False,root,NOW)
            send.assert_called_once()

    def test_html_and_optional_smtp(self):
        self.assertIn("&lt;A&amp;B&gt;",mailer.render([("p","<A&B>")]))
        with patch.dict(os.environ,{"SMTP_HOST":""}),patch.object(mailer.smtplib,"SMTP_SSL") as smtp:
            with self.assertLogs(level="INFO") as log:
                mailer.send(DAY,"plain","rich")
            self.assertIn("未配置 SMTP 环境变量",log.output[0])
            smtp.assert_not_called()
