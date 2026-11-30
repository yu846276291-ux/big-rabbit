import json
import os
import tempfile
import unittest
from copy import deepcopy
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from test_report import DAY, collector, main, p, sample
from archive import MODULES, SW_CODES, finish_concepts, quality
from trends import CONFIG, calculate, compound, state

DATES = [date(2026, 11, d) for d in (20, 23, 24, 25, 26, 27, 30)]
CONFIG_DATA = json.loads(CONFIG.read_text(encoding="utf-8"))


def complete_raw():
    raw = sample()
    universe = list(SW_CODES)
    codes = [str(600700 + i) for i in range(len(universe))]
    extra = pd.DataFrame({"代码": codes, "名称": ["股票" + c for c in codes], "涨跌幅": 1.0, "成交额": 1e8,
                          "收盘价": 10.0, "涨停价": 11.0, "跌停价": 9.0})
    raw["quotes"] = pd.concat([raw["quotes"], extra], ignore_index=True)
    raw["industries"] = pd.Series({n: float(i % 7 - 2) for i, n in enumerate(universe)})
    raw["members"] = pd.concat([raw["members"], pd.Series(universe, index=codes)])
    return raw


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / f"data/daily/{DAY}.json"
        self.latest = self.root / "latest_report.md"
        self.enterContext(patch.object(main, "trade_dates", return_value=DATES))
        self.fetch = self.enterContext(patch.object(main, "collect", side_effect=lambda *args: complete_raw()))
        self.send = self.enterContext(patch.object(main, "send"))
        self.enterContext(patch.object(main, "configured", return_value=True))

    def run_day(self, **kwargs):
        return main.run(DAY, root=self.root, **kwargs)

    def test_first_skip_no_duplicate_commit_or_mail(self):
        self.assertEqual(self.run_day(), "complete")
        self.assertTrue(all(quality(p.read_day(self.path)).values()))
        original = [(f.read_bytes(), f.stat().st_mtime_ns) for f in (self.path, self.latest)]
        self.assertEqual(self.run_day(), "skipped")
        self.assertEqual(self.fetch.call_count, 1)
        self.send.assert_called_once()
        self.assertEqual(original, [(f.read_bytes(), f.stat().st_mtime_ns) for f in (self.path, self.latest)])
        self.assertEqual(self.run_day(force=True), "complete")
        self.send.assert_called_once()
        self.assertEqual(original, [(f.read_bytes(), f.stat().st_mtime_ns) for f in (self.path, self.latest)])

    def test_partial_repair_preserves_and_reranks(self):
        first = complete_raw()
        missing = dict(code="888", name="测试概念", pct=None, source="同花顺概念指数日线", status="日期不足")
        first["concepts"].append(missing)
        self.fetch.side_effect = [first, dict.fromkeys(first) | {"concepts": [dict(missing, pct=4, status="ok")]}]
        self.assertEqual(self.run_day(), "partial")
        prior = p.read_day(self.path)
        self.assertEqual(p.hits([prior, prior], "top"), [x for x in p.hits([prior, prior], "top") if x[0] == "行业"])
        self.assertEqual(self.run_day(), "complete")
        after = p.read_day(self.path)
        self.assertEqual(self.fetch.call_args.args[4], {"concept"})
        self.assertEqual(after["concept"]["top"][0]["name"], "测试概念")
        self.assertEqual(after["market"], prior["market"])
        self.assertEqual(after["industry_rows"], prior["industry_rows"])
        self.assertEqual(after["concept_count"], 2)
        self.send.assert_called_once()

    def test_failed_force_preserves_valid_fields(self):
        self.run_day()
        before = p.read_day(self.path)
        raw = complete_raw()
        raw.update(up=None, prior=None, members=None, industries=None, concepts=None)
        raw["quotes"] = raw["quotes"].drop(columns=["涨停价", "跌停价"])
        self.fetch.side_effect = [raw]
        self.run_day(force=True)
        self.assertEqual(before, p.read_day(self.path))

    def test_invalid_json_or_wrong_date_rebuilt_and_report_repaired(self):
        self.path.parent.mkdir(parents=True)
        for content in ("{", '{"date":"1990-01-01","schema_version":2}'):
            self.path.write_text(content, encoding="utf-8")
            self.assertEqual(self.run_day(dry_run=True), "complete")
        self.latest.write_text(self.latest.read_text(encoding="utf-8").replace("2. 行业", "错误章节"), encoding="utf-8")
        self.assertEqual(self.run_day(), "complete")
        self.assertNotIn("错误章节", self.latest.read_text(encoding="utf-8"))
        self.assertEqual(self.fetch.call_count, 2)

    def test_missing_market_fails_before_publication(self):
        self.fetch.side_effect = collector.DataError("市场校验失败")
        with self.assertRaises(collector.DataError):
            self.run_day()
        self.assertFalse(self.path.exists())
        self.assertFalse(self.latest.exists())
        self.send.assert_not_called()

    def test_history_repair_does_not_roll_back_latest(self):
        main.run(DATES[-1], True, self.root)
        self.run_day(dry_run=True)
        md = self.latest.read_text(encoding="utf-8")
        self.assertIn("数据日期：2026-11-30", md)
        self.assertIn("归档区间内缺少交易日：2026-11-27", md)
        self.assertIn("历史样本数：已积累 2 个交易日", md)

    def test_legacy_file_migrates_and_ambiguous_mail_is_not_repeated(self):
        self.run_day(dry_run=True)
        legacy = p.read_day(self.path)
        for k in ("industry_rows", "concept_rows", "concept_directory_verified", "classification_coverage_pct"):
            legacy.pop(k)
        legacy["schema_version"] = 1
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        self.run_day()
        v2 = p.read_day(self.path)
        self.assertEqual(v2["schema_version"], 2)
        self.assertEqual(v2["mail_delivery"], "legacy_unknown")
        self.assertEqual(legacy["market"], v2["market"])
        self.send.assert_not_called()

    def test_invalid_rank_or_missing_height_triggers_repair(self):
        self.run_day(dry_run=True)
        saved = p.read_day(self.path)
        saved["industry_rows"][0]["pct_rank"] = 90
        saved["market"].pop("max_streak")
        self.path.write_text(json.dumps(saved), encoding="utf-8")
        self.run_day(dry_run=True)
        self.assertEqual(self.fetch.call_args.args[4], {"industry", "up"})
        self.assertTrue(all(quality(p.read_day(self.path)).values()))

    def test_smtp_uncertainty_does_not_submit_twice(self):
        self.send.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.run_day()
        self.assertEqual(self.run_day(), "skipped")
        self.send.assert_called_once()

    def test_defer_mail_reserves_only_once(self):
        out = self.root / "gh-output"
        with patch.dict(os.environ, {"GITHUB_OUTPUT": str(out), "MAIL_CONFIGURED": "true"}):
            self.run_day(defer_mail=True)
            self.assertIn(f"mail_date={DAY}", out.read_text())
            out.write_text("")
            self.run_day(defer_mail=True)
            self.assertEqual(out.read_text(), "")
        self.send.assert_not_called()


class TrendTests(unittest.TestCase):
    def test_compound_share_and_independent_window_samples(self):
        template = p.build_snapshot(DAY, complete_raw())
        history = []
        for i, dt in enumerate(DATES):
            d = deepcopy(template)
            d["date"] = str(dt)
            r = d["industry_rows"][0]
            r.update(pct=10 if i % 2 == 0 else -10, amount_yi=100+i, share_pct=1+i/10)
            history.append(d)
        rows, gaps = calculate(history, DATES)
        r = next(r for r in rows if r["code"] == template["industry_rows"][0]["code"])
        self.assertFalse(gaps)
        self.assertAlmostEqual(r["ret2"], -1)
        self.assertAlmostEqual(r["ret3"], compound([10,-10,10]))
        self.assertAlmostEqual(r["share_change"], .1)
        self.assertAlmostEqual(r["attention"], .2)
        self.assertAlmostEqual(r["share3"], 1.5)
        self.assertAlmostEqual(r["amount_vs5"], 100*(106/103-1))
        self.assertAlmostEqual(r["amount_change"], 100*(106/105-1))
        self.assertEqual(r["weight"], 100)
        self.assertTrue(0 <= r["score"] <= 100)
        self.assertEqual(r["up"], 1)
        self.assertIsNone(r["ret10"])
        self.assertEqual(r["n10"], 7)
        rows, gaps = calculate(history[:-2]+history[-1:], DATES)
        g = next(x for x in rows if x["code"]==r["code"])
        self.assertEqual(gaps, [str(DATES[-2])])
        self.assertIsNone(g["ret2"])
        self.assertIsNone(g["amount_change"])
        self.assertEqual(g["n3"], 2)
        self.assertTrue(g["up_open"])
        self.assertEqual(g["weight"], 0)
        self.assertEqual(g["amount_baseline_n"], 5)

    def test_all_six_states_and_auxiliary_label(self):
        base = dict(pct_rank=10, rank3=11, rank5=11, prior_rank=9, pct=.5, attention=.1,
                    prior3=2.0, ret3=1, ret5=1, positive5=3, negative5=3)
        cases = [
            ({}, "震荡或轮动"),
            (dict(pct_rank=1,pct=2), "新启动方向"),
            (dict(pct_rank=1,pct=2,prior3=-5), "超跌反弹"),
            (dict(prior_rank=1,pct_rank=30), "高位分歧"),
            (dict(rank3=2,rank5=2), "持续强势主线"),
            (dict(rank3=2,rank5=2,pct=-1), "持续强势主线 / 当日分歧"),
            (dict(rank3=30,rank5=30,ret3=-2,ret5=-3,attention=-.2), "持续退潮")]
        for fields, label in cases:
            with self.subTest(label=label):
                self.assertEqual(state(base | fields, CONFIG_DATA), label)

    def test_missing_cross_section_suppresses_percentile_score(self):
        history = [p.build_snapshot(d, complete_raw()) for d in DATES[-5:]]
        history[0]["industry_rows"][0]["pct"] = None
        rows, _ = calculate(history,DATES)
        self.assertTrue(all("return5" not in r["components"] for r in rows))
        self.assertTrue(all("frequency" not in r["components"] for r in rows))
        self.assertEqual(rows[0]["weight"], 60)


class ConceptTests(unittest.TestCase):
    def test_dated_but_intraday_bar_cannot_replace_closed_quote(self):
        day = date(2026, 11, 30)
        quote = {"1": "20261130", "11": "2434.789", "open": 0, "dt": "1501"}
        self.assertEqual(collector.confirmed_concept_close(quote, day, day, 2434.789, 2372.65), 2434.789)
        for changed in ({"open": 1}, {"dt": "1155"}, {"1": "20261127"}, {"11": "2300"}):
            with self.subTest(changed=changed), self.assertRaises(collector.DataError):
                collector.confirmed_concept_close(quote | changed, day, day, 2434.789, 2372.65)
        self.assertEqual(collector.confirmed_concept_close(quote | {"dt":"0256"}, day, date(2026,12,1),
                                                          2434.789, None), 2434.789)

    def test_conflicting_observation_is_preserved_but_excluded_until_verified(self):
        old = dict(code="001", name="甲", pct=1, source="年度日线", status="ok")
        failed = dict(old, pct=None, status="收盘点位未确认", close_check="pending")
        archive = {"concept_count":1}
        finish_concepts(archive, [old], [failed])
        self.assertIsNone(archive["concept_rows"][0]["pct"])
        self.assertEqual(archive["concept_rows"][0]["last_observation"]["pct"], 1)
        self.assertEqual(archive["concept_count"], 0)
        verified = dict(old, pct=2, close_check="verified", previous_close=100, close=102)
        finish_concepts(archive, [verified], [failed])
        self.assertEqual(archive["concept_rows"], [verified])

    def test_old_success_survives_renaming_and_nulls(self):
        old = [dict(code="001", name="甲", pct=2, source="日线", status="ok")]
        rows = [dict(code="001", name="甲新版", pct=None, source="日线", status="日期不足"),
                dict(code="002", name="乙", pct=5, source="日线", status="ok")]
        d = {}
        finish_concepts(d, old, rows)
        self.assertEqual(d["concept_count"], 2)
        self.assertEqual([r["name"] for r in d["concept"]["top"]], ["乙", "甲新版"])
        self.assertEqual(d["concept"]["bottom"][0]["pct"], 2)

    def test_collect_attempts_after_twelve_missing_and_skips_old_success(self):
        names=[f"概念{i:02d}" for i in range(15)]
        directory=pd.DataFrame({"code":[str(i) for i in range(15)], "name":names})
        def prices(name, *_):
            return {DATES[-2]:100, DATES[-1]:103} if name==names[-1] else {}
        old=[dict(code="0",name=names[0],pct=1,source="日线",status="ok")]
        with patch.object(collector.ak,"stock_board_concept_name_ths",return_value=directory), \
                patch.object(collector,"concept_prices",side_effect=prices) as calls, \
                patch.object(collector,"recent_concept_prices",return_value={}), patch.object(collector.time,"sleep"):
            rows=collector.concept_changes(DATES[-1],DATES[-2],lambda n:True,old,today=date(2026,12,15))
        self.assertEqual(calls.call_count,14)
        self.assertNotIn(names[0],[c.args[0] for c in calls.call_args_list])
        self.assertEqual(sum(x["pct"] is not None for x in rows),2)
        self.assertEqual(next(x for x in rows if x["name"]==names[-1])["pct"],3)
