import unittest
import json
from xml.etree import ElementTree as ET
from test_data import sample
from src_us_technical.data import sessions
from src_us_technical.engine import Scanner
from src_us_technical.report import build, render, validate_bundle
from src_us_technical.charts import svg


class Reports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        days = sessions("2025-02-01", "2026-12-11")
        f = sample(days)
        f["Close"] = [100 + i * 0.2 for i in range(len(days))]
        f["Open"] = f.Close - 0.2
        f["Low"] = f.Close - 2
        f["High"] = f.Close + 2
        f.iloc[-1, f.columns.get_loc("Volume")] = 1800
        sc = Scanner({"NVDA": f, "QQQ": sample(days), "XLK": sample(days)}, days)
        for d in sc.run():
            pass
        cls.frames = sc.frames
        cls.d = d

    def test_chart(self):
        s = svg("NVDA", self.frames["NVDA"], self.d["date"], None)
        xml = ET.fromstring(s)
        self.assertIn("RSI", s)
        self.assertIn("MACD", s)
        self.assertIn("Microsoft YaHei", s)
        self.assertIn("2026-12-11", s)
        self.assertIn("收盘", s)
        self.assertEqual(len([n for n in xml.iter() if n.get("data-day")]), 120)
        self.assertIn(f"{self.frames['NVDA'].iloc[-1].Close:.2f}", s)

    def test_contract(self):
        doc = build(self.d, "run-one", "2026-12-12T06:00:00+08:00", {}, {})
        files = render(doc, self.frames)
        validate_bundle(files)
        self.assertEqual(json.loads(files["json"])["run_id"], "run-one")
        self.assertIn("今日无重点机会", files["md"])
        self.assertIn("数据不足", files["md"])
        self.assertIn("viewport", files["html"])
        self.assertIn("@media", files["html"])
        self.assertIn("data-chain", files["html"])
        self.assertIn("2026-12-11", files["md"])
        with self.assertRaises(ValueError):
            validate_bundle(files | {"md": "wrong"})
