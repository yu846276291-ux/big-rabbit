from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from test_us_report import NOW, DAY, SESSIONS, SOURCES, sample
from src_us import backfill, main
from src_us.analytics import Tape, build_paths, classify, compound
from src_us.archive import load, preserve, serialize
from src_us.settings import collection_plan, settings
from src_us.snapshot import build


class IndustryTests(unittest.TestCase):
    def setUp(self):
        self.cfg = settings()
        self.cfg["chains"] = [
            dict(id="a", name="A组", symbols=["GAIN", "LOSS"], core=["GAIN"]),
            dict(id="b", name="B组", symbols=["GAIN"], core=["GAIN"]),
        ]
        self.cfg["pairs"] = [["a", "b"]]
        self.stocks, self.themes, self.symbols = collection_plan(
            {"QUIET": {"name": "Quiet", "sector": None}}, self.cfg
        )
        self.bars = sample(self.symbols, SESSIONS)

    def day(self):
        tape = Tape(self.bars, SESSIONS)
        return build(
            tape,
            build_paths(tape, self.cfg),
            len(SESSIONS) - 1,
            self.stocks,
            SOURCES,
            self.themes,
            self.cfg,
        )

    def test_configuration_universe_overlaps_and_disabled_etf(self):
        self.assertEqual(self.stocks["GAIN"]["chains"], ["a", "b"])
        self.assertEqual(self.symbols.count("GAIN"), 1)
        self.cfg["themes"]["CIBR"]["enabled"] = False
        self.assertNotIn("CIBR", collection_plan({}, self.cfg)[2])
        with TemporaryDirectory() as tmp:
            p = Path(tmp, "config.json")
            cfg = settings()
            cfg["chains"][0]["core"] = ["INVALID"]
            p.write_text(json.dumps(cfg), encoding="utf8")
            with self.assertRaises(ValueError):
                settings(p)

    def test_archive_full_quotes_and_units(self):
        r = self.day()
        self.assertEqual(set(r["stocks"]), {"GAIN", "LOSS", "QUIET"})
        q = r["stocks"]["GAIN"]
        self.assertEqual(q["data_date"], str(DAY))
        self.assertEqual((q["volume"], q["amount"], q["rvol20"]), (4_000_000, 4.2, 2))
        for n in (1, 3, 5, 10, 20):
            self.assertEqual(q[f"pct{n}"], 5)
        self.assertEqual(q["relative_qqq_20d"], 5)
        self.assertEqual(r["risk"]["10y_2y_bp"], 0)
        self.assertEqual(r, json.loads(serialize(r)))

    def test_chain_compounding_not_mean_of_interval_returns(self):
        self.bars["GAIN"].loc[SESSIONS[-2], "Close"] = 110
        self.bars["GAIN"].loc[DAY, "Close"] = 99
        self.bars["LOSS"].loc[DAY, "Close"] = 100
        r = self.day()["industry_chains"][0]
        self.assertEqual(compound([5, -5]), -0.25)
        self.assertEqual(r["pct3"], -0.25)
        self.assertEqual(r["pct1"], -5)
        self.assertEqual(r["relative_qqq_3d"], -0.25)
        self.assertEqual(r["relative_spy_3d"], -1.25)
        self.assertEqual((r["up"], r["down"], r["flat"]), (0, 1, 1))
        self.assertEqual(r["median"], -5)
        self.assertEqual(r["dispersion"], 5)
        self.assertEqual(r["core_gap_pp"], -5)
        self.assertAlmostEqual(r["activity"], (99 * 4 + 100 * 10) / (400 + 20 / 20), places=6)
        self.assertEqual(r["amount"], 13.96)

    def test_suspension_missing_sessions_and_ipo(self):
        self.bars["LOSS"].at[DAY, "Volume"] = 0
        self.bars["GAIN"] = self.bars["GAIN"].iloc[-4:]
        self.cfg["thresholds"]["min_market_coverage"] = 0.5
        day = self.day()
        self.assertEqual(day["stock_missing"], ["LOSS"])
        q = day["stocks"]["GAIN"]
        self.assertIsNone(q["pct5"])
        self.assertIsNone(q["rvol20"])
        self.assertEqual(q["samples"]["pct5"], 3)
        a = day["industry_chains"][0]
        self.assertEqual(a["pct1"], 5)
        self.assertIsNone(a["pct5"])
        self.assertIsNone(a["score"])
        self.assertIsNone(a["ranks"]["1"])
        self.assertIsNone(day["comparisons"][0]["spread1"])
        self.assertIsNone(day["industry_chains"][1]["score"])

    def test_comparisons_reversal_and_scores(self):
        # Both comparison baskets must also qualify for formal scoring.
        for basket in self.cfg["chains"]:
            basket["symbols"].extend(["QUIET", "FLAT"])
        self.stocks, self.themes, self.symbols = collection_plan({}, self.cfg)
        self.bars = sample(self.symbols, SESSIONS)
        self.bars["GAIN"].at[SESSIONS[-2], "Close"] = 98
        day = self.day()
        a, b = day["industry_chains"]
        comp = day["comparisons"][0]
        self.assertTrue(comp["reversal"])
        self.assertAlmostEqual(comp["spread1"], a["pct1"] - b["pct1"], places=5)
        self.assertEqual(comp["excess_spread5"], comp["spread5"])
        self.assertGreater(b["score"], a["score"])
        self.assertGreaterEqual(a["score"], 0)
        self.assertLessEqual(b["score"], 100)

    def test_declines_separate_liquidity_and_unusual_volume(self):
        self.bars["LOSS"].at[DAY, "Volume"] = 4_000_000
        self.bars["LOSS"].loc[SESSIONS[:-1], "Volume"] = 5_000_000
        alerts = self.day()["alerts"]
        self.assertEqual(alerts["volume_down"], [])
        self.assertEqual(alerts["turnover_down"][0]["rvol"], 0.8)
        self.assertFalse(alerts["turnover_down"][0]["amplified"])
        self.assertEqual(alerts["volume_up"][0]["symbol"], "GAIN")

    def test_all_trend_states(self):
        base = dict(
            pct1=0,
            activity=1,
            prior5=0,
            prior20=0,
            quality_status="complete",
            breadth=60,
            relative_qqq_3d=0,
            relative_qqq_5d=0,
            relative_qqq_10d=0,
        )
        cases = [
            ("持续强势主线", dict(relative_qqq_5d=3, relative_qqq_10d=3)),
            ("趋势加速", dict(pct1=3, relative_qqq_3d=4, relative_qqq_5d=4)),
            ("新启动方向", dict(pct1=3)),
            ("高位分歧", dict(prior20=12, pct1=-4, activity=1.6)),
            ("缩量调整", dict(prior5=1, pct1=-1, activity=0.7)),
            ("超跌反弹", dict(prior5=-4, pct1=3)),
            ("持续退潮", dict(prior5=-4, relative_qqq_5d=-1, relative_qqq_10d=-1, breadth=30)),
            ("震荡或轮动", {}),
            ("样本不足", dict(activity=None)),
        ]
        for state, changes in cases:
            with self.subTest(state=state):
                self.assertEqual(classify(base | changes, self.cfg["thresholds"]), state)

    def test_legacy_coexistence_regression_and_dates(self):
        new = self.day()
        old = {
            k: v
            for k, v in new.items()
            if k
            in (
                "date",
                "benchmarks",
                "macro",
                "breadth_pp",
                "sectors",
                "themes",
                "winners",
                "losers",
                "stock_count",
                "stock_missing",
                "universe_sources",
                "universe_size",
            )
        }
        old.update(schema_version=1, mail_reserved=True)
        migrated = preserve(old, new)
        self.assertEqual(migrated["legacy_v1"], old)
        self.assertTrue(migrated["mail_reserved"])
        bad = deepcopy(new)
        bad["stocks"]["GAIN"]["pct20"] = None
        with self.assertRaises(ValueError):
            preserve(new, bad)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "data/us_daily"
            folder.mkdir(parents=True)
            historic = old | {"date": str(SESSIONS[-2])}
            (folder / (historic["date"] + ".json")).write_text(serialize(historic), encoding="utf8")
            (folder / (new["date"] + ".json")).write_text(serialize(new), encoding="utf8")
            self.assertEqual(load(folder / (historic["date"] + ".json")), historic)
            main.publish_report(root, SESSIONS[-2])
            md = (root / "us_latest_report.md").read_text(encoding="utf8")
            self.assertIn(f"美股交易日期（美东）：{DAY}\n", md)
            self.assertIn("生成时间（北京时间）：", md)
            self.assertIn("产业链内部强弱对比", md)
            self.assertIn("全部 11 大行业", md)

    def test_backfill_resumption_batch_and_idempotence(self):
        with TemporaryDirectory() as tmp, patch.object(backfill, "settings", return_value=self.cfg):
            root = Path(tmp)
            download = Mock(side_effect=lambda symbols, sessions, **_: sample(symbols, sessions))
            universe = Mock(return_value=({"QUIET": {"name": "quiet", "sector": None}}, SOURCES))
            args = dict(
                start=SESSIONS[-2], end=DAY, root=root, now=NOW, universe=universe, download=download
            )
            self.assertEqual(backfill.backfill(**args), 2)
            hashes = [p.read_bytes() for p in sorted((root / "data/us_daily").glob("*.json"))]
            md = (root / "us_latest_report.md").read_bytes()
            self.assertEqual(backfill.backfill(**args), 0)
            self.assertEqual(
                hashes, [p.read_bytes() for p in sorted((root / "data/us_daily").glob("*.json"))]
            )
            self.assertEqual(md, (root / "us_latest_report.md").read_bytes())
            download.assert_called_once()
            universe.assert_called_once()

    def test_stale_core_quote_blocks_publication(self):
        self.bars["SPY"] = self.bars["SPY"].iloc[:-1]
        with self.assertRaisesRegex(ValueError, "核心 ETF"):
            self.day()

    def test_sector_switch_changes_plan_and_report(self):
        self.cfg["sectors"]["XLK"]["enabled"] = False
        self.assertNotIn("XLK", collection_plan({}, self.cfg)[2])
        self.bars.pop("XLK")
        d = self.day()
        self.assertNotIn("XLK", {r["symbol"] for r in d["sectors"]})
        from src_us.processor import markdown, report

        self.assertIn("全部 10 大行业", markdown(report([d], "2026-12-02 10:00:00")))

    def test_nested_samples_and_macro_regression(self):
        old = self.day()
        for edit in ("sample", "curve"):
            new = deepcopy(old)
            if edit == "sample":
                new["stocks"]["GAIN"]["samples"]["rvol20"] -= 1
            else:
                new["macro"]["^TNX"]["bp"] = None
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                preserve(old, new)
