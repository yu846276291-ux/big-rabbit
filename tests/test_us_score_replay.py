"""Regression tests against the original, committed NYSE archive of 2026-12-04."""

from collections import defaultdict
from copy import deepcopy
from datetime import date
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_us_report import SESSIONS, c as collector, sample
from src_us import archive, backfill, main, processor
from src_us.analytics import (
    Tape,
    build_paths,
    chain_row,
    daily_ranking,
    daily_signals,
    score,
    score_composites,
)
from src_us.settings import archived_plan, settings

DAY = date(2026, 12, 4)
ORIGINAL = main.ROOT / "data/us_daily/2026-12-04.json"
WINDOW = ("2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04")
OLD_SMALL = {"dram": 69.615385, "nand": 77.884615, "hdd": 47.884615, "systems": 43.269231}
ORIGINAL_MANIFEST = "0cfa25a59fd29b6812dd07f342a9809b497e36f14b6214a2cf397f9630067599"
FACTORS = {
    "excess3": "relative_qqq_3d",
    "excess5": "relative_qqq_5d",
    "excess10": "relative_qqq_10d",
    "excess20": "relative_qqq_20d",
    "breadth": "breadth",
    "activity": "activity",
    "core_return": "core_return",
    "lead_frequency": "lead_frequency",
}


def independent_scores(rows, weights):
    scores = {r["id"]: None for r in rows}
    groups = defaultdict(list)
    for r in rows:
        if r["valid"] >= 3 and r["quality_status"] == "complete":
            groups[tuple(k for k, f in FACTORS.items() if r[f] is not None)].append(r)
    for keys, peers in groups.items():
        if len(peers) < 2 or not keys:
            continue
        for r in peers:
            result = 0
            for k in keys:
                # Direct pairwise counts give a zero-based mid-rank, including ties.
                f = FACTORS[k]
                less = sum(v[f] < r[f] for v in peers)
                tied = sum(v[f] == r[f] for v in peers)
                result += weights[k] * (less + (tied - 1) / 2) / (len(peers) - 1)
            scores[r["id"]] = round(100 * result / sum(weights[k] for k in keys), 6)
    return scores


class HistoricalReplayTests(unittest.TestCase):
    def setUp(self):
        self.old = archive.load(ORIGINAL)
        self.cfg = settings()
        self.fresh = archive.replay_scores(ORIGINAL, self.old, self.cfg["weights"])

    def test_real_legacy_scores_clear_and_all_qualified_scores_match_independent_formula(self):
        old = {r["id"]: r for r in self.old["industry_chains"]}
        rows = archive.preserve(self.old, self.fresh)["industry_chains"]
        expected = independent_scores(rows, self.cfg["weights"])
        self.assertEqual({s: old[s]["score"] for s in OLD_SMALL}, OLD_SMALL)
        self.assertEqual({r["id"]: r["score"] for r in rows}, expected)
        self.assertEqual(sum(v is not None for v in expected.values()), 23)
        for r in rows:
            self.assertEqual(r["score_eligible"], r["id"] not in OLD_SMALL)
            self.assertEqual(r["score_exclusion_reason"], "small_sample" if r["id"] in OLD_SMALL else None)
            for key, value in old[r["id"]].items():
                if key not in {
                    "score",
                    "lead_frequency",
                    "score_inputs",
                    "score_group",
                    "provisional",
                    "ranks",
                }:
                    self.assertEqual(r[key], value, (r["id"], key))
            self.assertEqual(
                {k: v for k, v in r["ranks"].items() if k != "1"},
                {k: v for k, v in old[r["id"]]["ranks"].items() if k != "1"},
            )
        self.assertNotEqual(expected["cyber"], old["cyber"]["score"])

    def test_small_qualified_and_incomplete_baskets_do_not_distort_percentiles(self):
        rows = self.fresh["industry_chains"]
        base = [r for r in rows if r["score_eligible"]]
        self.assertTrue(any(r["valid"] == 3 for r in base))
        incomplete = deepcopy(base[0])
        incomplete.update(
            id="incomplete", quality_status="partial", valid=incomplete["expected"] - 1, missing=["X"]
        )
        score_composites([*rows, incomplete], self.cfg["weights"])
        self.assertEqual(incomplete["score_exclusion_reason"], "incomplete_sample")
        self.assertFalse(incomplete["score_eligible"])
        self.assertIsNone(incomplete["score"])
        expected = independent_scores(base, self.cfg["weights"])
        for r in base:
            self.assertEqual(r["score"], expected[r["id"]])
        text = processor.markdown(
            processor.report([dict(self.fresh, industry_chains=[*rows, incomplete])], "now")
        )
        self.assertIn("样本不完整", text.split("### 观察区")[1])

    def test_partial_factors_midrank_and_report_groups(self):
        rows = self.fresh["industry_chains"]
        peers = [r for r in rows if r["score_eligible"]][:3]
        for r in peers:
            r["core_return"] = None
        peers[0]["relative_qqq_3d"] = peers[1]["relative_qqq_3d"]
        score_composites(rows, self.cfg["weights"])
        expected = independent_scores(rows, self.cfg["weights"])
        for r in peers:
            self.assertTrue(r["provisional"])
            self.assertEqual(r["score"], expected[r["id"]])
        text = processor.markdown(processor.report([self.fresh], "now"))
        self.assertEqual(text.count("### 正式综合排名"), 2)
        self.assertIn("暂定评分", text)
        self.assertIn("可用配置权重合计 95%", text)
        self.assertIn("3日相对 QQQ 收益 15.79%", text)

    def test_insufficient_peers_only_clear_score_for_verified_group(self):
        rows = [r for r in self.fresh["industry_chains"] if r["score_eligible"]]
        old = deepcopy(self.old)
        # A legacy cohort with one normal basket and four small comparison baskets.
        old["industry_chains"] = [
            r for r in old["industry_chains"] if r["id"] in {*OLD_SMALL, rows[0]["id"]}
        ]
        new = deepcopy(old)
        score_composites(new["industry_chains"], self.cfg["weights"])
        archive.preserve(old, new)
        lone = next(r for r in new["industry_chains"] if r["score_eligible"])
        self.assertEqual((lone["score_exclusion_reason"], lone["score"]), ("insufficient_peer_group", None))
        rows[0].update(score=None, score_exclusion_reason="insufficient_peer_group")
        with self.assertRaises(ValueError):
            archive.preserve(self.old, self.fresh)

    def test_lost_original_observations_still_rejected(self):
        for field in (
            "close",
            "pct1",
            "volume",
            "amount",
            "volume_samples",
            "macro",
            "incomplete",
            "factor",
        ):
            with self.subTest(field=field):
                candidate = deepcopy(self.fresh)
                if field == "volume_samples":
                    candidate["stocks"]["MU"]["samples"]["rvol20"] -= 1
                elif field == "macro":
                    candidate["macro"]["^VIX"] = None
                elif field == "incomplete":
                    r = next(r for r in candidate["industry_chains"] if r["id"] == "nand")
                    r.update(valid=1, missing=["MU"], quality_status="partial")
                    score_composites(candidate["industry_chains"], self.cfg["weights"])
                elif field == "factor":
                    r = next(r for r in candidate["industry_chains"] if r["id"] == "chips")
                    r["core_return"] = None
                    score_composites(candidate["industry_chains"], self.cfg["weights"])
                else:
                    candidate["stocks"]["MU"][field] = None
                with self.assertRaises(ValueError):
                    archive.preserve(self.old, candidate)

    def test_sixty_original_hashes_and_report_consistency_after_daily_and_backfill(self):
        originals = sorted(p for p in ORIGINAL.parent.glob("*.json") if "2026-09-11" <= p.stem <= str(DAY))
        self.assertEqual(len(originals), 60)
        manifest = "".join(p.name + " " + archive.source_hash(p) + "\n" for p in originals)
        self.assertEqual(sha256(manifest.encode()).hexdigest(), ORIGINAL_MANIFEST)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "data/us_daily"
            folder.mkdir(parents=True)
            for p in originals:
                copyfile(p, folder / p.name)

            def hashes():
                return {p.name: sha256(p.read_bytes()).hexdigest() for p in folder.glob("*.json")}

            before = hashes()
            source = folder / ORIGINAL.name
            revised = archive.recalculated_path(source)
            with (
                patch.object(
                    collector, "universe", side_effect=AssertionError("replay must use archived members")
                ),
                patch.object(
                    collector,
                    "download",
                    side_effect=AssertionError("replay must use archived observations"),
                ),
            ):
                main.run(DAY, True, root)
                first = revised.read_bytes()
                backfill.backfill(DAY, DAY, True, root)
                main.publish_report(root)
            self.assertEqual(first, revised.read_bytes())
            self.assertEqual(before, hashes())
            d = archive.load(revised)
            self.assertEqual(d["source_archive_sha256_lf"], archive.source_hash(source))
            self.assertEqual(d["legacy_v1"], self.old["legacy_v1"])
            for k in self.old.keys() - {"industry_chains"}:
                self.assertEqual(self.old[k], d[k])
            md = (root / "us_latest_report.md").read_text(encoding="utf8")
            self.assertIn("data/us_recalculated/2026-12-04.json", md)
            rankings, observations = md.split("### 观察区", 1)
            for r in d["industry_chains"]:
                table = rankings if r["score_eligible"] else observations
                line = next(
                    x
                    for x in table.splitlines()
                    if x.startswith("| " + r["name"])
                    and x.split("|")[2].strip() == f"{r['valid']}/{r['expected']}"
                )
                self.assertEqual(
                    line.split("|")[-3].strip(), f"{r['score']:.1f}" if r["score_eligible"] else "暂不评分"
                )
                if not r["score_eligible"]:
                    self.assertNotIn("| " + r["name"] + "（", rankings)
            self.assertIn("单股代理、小样本观察", observations)
            # Check the shipped recalculation, including all scores at JSON precision.
            shipped = archive.load(archive.recalculated_path(ORIGINAL))
            self.assertEqual(d, shipped)
            shipped_md = (main.ROOT / "us_latest_report.md").read_text(encoding="utf8")
            dated_md = archive.recalculated_path(ORIGINAL).with_suffix(".md").read_text(encoding="utf8")
            self.assertEqual(dated_md.split("## 自定义产业链趋势")[1], md.split("## 自定义产业链趋势")[1])
            if f"美股交易日期（美东）：{DAY}" in shipped_md.splitlines():
                # Production may have advanced to a later trading day.
                self.assertEqual(
                    shipped_md.split("## 自定义产业链趋势")[1], md.split("## 自定义产业链趋势")[1]
                )

    def test_publisher_rejects_stale_or_restored_small_sample_score(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "data/us_daily" / ORIGINAL.name
            source.parent.mkdir(parents=True)
            for day in WINDOW:
                file = ORIGINAL.with_name(day + ".json")
                copyfile(file, source.with_name(file.name))
            revised = archive.recalculate(source, self.cfg)
            dest = archive.recalculated_path(source)
            for problem in ("wrong_source", "old_score", "old_qualified_score"):
                with self.subTest(problem=problem):
                    bad = deepcopy(revised)
                    if problem == "wrong_source":
                        bad["source_archive_sha256_lf"] = "wrong"
                    elif problem == "old_score":
                        next(r for r in bad["industry_chains"] if r["id"] == "dram")["score"] = OLD_SMALL[
                            "dram"
                        ]
                    else:
                        cyber = next(r for r in bad["industry_chains"] if r["id"] == "cyber")
                        cyber["score"] = next(
                            r["score"] for r in self.old["industry_chains"] if r["id"] == "cyber"
                        )
                    archive.write(dest, archive.serialize(bad))
                    with self.assertRaises(ValueError):
                        main.publish_report(root)
                    self.assertFalse((root / "us_latest_report.md").exists())

    def test_historical_membership_overrides_current_configuration(self):
        cfg = deepcopy(self.cfg)
        cfg["chains"][0]["symbols"].append("FUTURE")
        fixed, stocks, themes, _, sources = archived_plan(self.old, cfg)
        self.assertEqual(set(stocks), set(self.old["stocks"]) | set(self.old["stock_missing"]))
        self.assertNotIn("FUTURE", stocks)
        self.assertEqual(sources, self.old["universe_sources"])
        self.assertEqual(set(themes), {r["symbol"] for r in self.old["themes"]})
        self.assertEqual(len(fixed["chains"]), 27)

    def test_five_day_archive_rankings_and_frequency_against_independent_counts(self):
        standings = self.fresh["lead_frequency_window"]
        self.assertEqual(tuple(e["date"] for e in standings), WINDOW)
        net = defaultdict(int)
        for entry in standings:
            src = ORIGINAL.with_name(entry["date"] + ".json")
            rows = archive.load(src)["industry_chains"]
            peers = {
                r["id"]: r["pct1"]
                for r in rows
                if r["valid"] == r["expected"] >= 3
                and r["quality_status"] == "complete"
                and r["pct1"] is not None
            }
            self.assertEqual(entry["source_sha256_lf"], archive.source_hash(src))
            self.assertEqual(entry["eligible_count"], len(peers))
            top, bottom = set(), set()
            for key, value in peers.items():
                if sum(x > value for x in peers.values()) < 4:
                    top.add(key)
                if sum(x < value for x in peers.values()) < 4:
                    bottom.add(key)
                net[key] += int(key in top) - int(key in bottom)
            self.assertEqual((set(entry["top"]), set(entry["bottom"])), (top, bottom))
        for row in self.fresh["industry_chains"]:
            key = row["id"]
            self.assertEqual(row["lead_frequency"], net[key] / 5 if key in net else None)
            self.assertEqual(
                row["ranks"]["1"], 1 + sum(v > peers[key] for v in peers.values()) if key in peers else None
            )

    def test_extreme_small_baskets_cannot_move_live_rank_factors_or_score(self):
        def basket(i, n):
            symbols = [f"S{i}_{j}" for j in range(n)]
            return dict(id=str(i), name=str(i), symbols=symbols, core=symbols[:1])

        qualified = [basket(i, 4 if i == 0 else 3) for i in range(10)]
        small = [basket(i, n) for i, n in enumerate([1, 2, 2, 2], 10)]
        all_baskets = qualified + small
        bars = sample([s for b in all_baskets for s in b["symbols"]] + ["QQQ", "SPY"], SESSIONS)
        for i, b in enumerate(all_baskets):
            for s in b["symbols"]:
                bars[s]["Close"] = bars[s]["Close"].astype(float)
                price = 100.0
                for j, day in enumerate(SESSIONS):
                    change = ((i + j) % 10 - 4) / 100 if i < 10 else (0.7 if i % 2 else -0.5)
                    if j >= len(SESSIONS) - 8:
                        price *= 1 + change
                    bars[s].at[day, "Close"] = price
        # Three active quotes out of four are still incomplete on this day.
        bars[qualified[0]["symbols"][-1]].at[SESSIONS[-4], "Volume"] = 0
        tape = Tape(bars, SESSIONS)

        def measure(baskets):
            cfg = dict(self.cfg, chains=baskets)
            paths = build_paths(tape, cfg)
            result = []
            for i in range(len(SESSIONS) - 5, len(SESSIONS)):
                stocks = {s: row for s in bars if (row := tape.row(s, i)) is not None}
                rows = [
                    chain_row(b, paths[b["id"]], i, stocks, stocks["QQQ"], stocks["SPY"]) for b in baskets
                ]
                score(rows, cfg)
                result.append({r["id"]: r for r in rows})
            return paths, result

        original_paths, before = measure(qualified)
        extended_paths, after = measure(all_baskets)
        for b in qualified:
            key = b["id"]
            self.assertEqual(original_paths[key]["leading"], extended_paths[key]["leading"])
            for baseline, expanded in zip(before, after):
                left, right = baseline[key], expanded[key]
                for field in ("score_inputs", "lead_frequency", "score", "state"):
                    self.assertEqual(left[field], right[field])
                self.assertEqual(left["ranks"]["1"], right["ranks"]["1"])
        self.assertIsNone(after[1]["0"]["ranks"]["1"])
        self.assertIsNone(after[-1]["0"]["lead_frequency"])
        eligible = [after[-1][str(i)] for i in range(1, 10)]
        self.assertGreater(len({r["lead_frequency"] for r in eligible}), 1)
        self.assertGreater(len({r["score"] for r in eligible}), 1)
        self.assertEqual(
            {r["id"]: r["score"] for r in eligible}, independent_scores(eligible, self.cfg["weights"])
        )
        for b in small:
            key = b["id"]
            self.assertTrue(all(x is None for x in extended_paths[key]["leading"]))
            r = after[-1][key]
            self.assertIn(r["pct1"], (-50, 70))
            self.assertIsNotNone(r["amount"])
            self.assertTrue(r["state"])
            self.assertNotIn("lead_frequency", r["score_inputs"])
            self.assertEqual((r["ranks"]["1"], r["lead_frequency"], r["score"]), (None, None, None))

    def test_tied_cutoffs_and_minimum_eight_peers(self):
        values = dict(zip("abcdefghi", [5, 4, 3, 2, 2, 2, 1, 0, -1]))
        ranks, top, bottom = daily_ranking(values)
        self.assertEqual((ranks["d"], ranks["e"], ranks["f"]), (4, 4, 4))
        self.assertEqual((set(top), set(bottom)), (set("abcdef"), set("defghi")))
        self.assertEqual(daily_signals(ranks, top, bottom)["e"], 0)
        self.assertEqual(daily_signals(*daily_ranking(dict(list(values.items())[:7]))), {})

    def test_missing_session_cannot_replace_recalculated_archive(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "data/us_daily" / ORIGINAL.name
            source.parent.mkdir(parents=True)
            for day in WINDOW:
                if day != "2026-12-02":
                    copyfile(ORIGINAL.with_name(day + ".json"), source.with_name(day + ".json"))
            # An earlier trading day must not silently fill the gap.
            copyfile(ORIGINAL.with_name("2026-11-27.json"), source.with_name("2026-11-27.json"))
            dest = archive.recalculated_path(source)
            archive.write(dest, archive.serialize(self.fresh))
            before = dest.read_bytes()
            with self.assertRaisesRegex(ValueError, "2026-12-02"):
                archive.recalculate(source, self.cfg)
            self.assertEqual(dest.read_bytes(), before)
            changed = source.with_name("2026-12-02.json")
            changed.write_bytes(ORIGINAL.with_name(changed.name).read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "校验值"):
                archive.recalculate(source, self.cfg)
            self.assertEqual(dest.read_bytes(), before)

    def test_dec4_replay_preserves_already_published_newer_v1_report(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "data/us_daily"
            folder.mkdir(parents=True)
            for day in WINDOW:
                copyfile(ORIGINAL.with_name(day + ".json"), folder / (day + ".json"))
            newer = archive.load(ORIGINAL.with_name("2026-12-07.json"))
            archive.write(folder / "2026-12-07.json", archive.serialize(newer.get("legacy_v1", newer)))
            latest = root / "us_latest_report.md"
            archive.write(latest, "# 生产报告\n\n美股交易日期（美东）：2026-12-07\n")
            before = latest.read_bytes()
            main.run(DAY, True, root)
            main.publish_report(root)
            self.assertEqual(latest.read_bytes(), before)
            text = (root / "data/us_recalculated/2026-12-04.md").read_text(encoding="utf8")
            self.assertIn("美股交易日期（美东）：2026-12-04", text)
            self.assertIn("五个交易日的产业链日排名", text)

    def test_etf_hits_keep_original_window_counts_dates_and_labels(self):
        paths = sorted(p for p in ORIGINAL.parent.glob("*.json") if p.stem <= str(DAY))[-10:]
        h = [archive.load(p) for p in paths]
        text = processor.markdown(processor.report(h, "now"))
        for n in (5, 10):
            for direction, label in (("top", "持续领涨行业 ETF"), ("bottom", "持续落后行业 ETF")):
                self.assertIn(f"{n} 日{label}", text)
                dates = defaultdict(list)
                for d in h[-n:]:
                    ordered = sorted(
                        d["sectors"],
                        key=lambda r: (-r["pct1"] if direction == "top" else r["pct1"], r["symbol"]),
                    )
                    for r in ordered[:4]:
                        dates[r["name"]].append(d["date"])
                expected = sorted(
                    (name, len(days), days[-1]) for name, days in dates.items() if len(days) >= 2
                )
                self.assertEqual(sorted(processor.hits(h[-n:], direction)), expected)
        self.assertIn("不代表 ETF 真实资金净流入", text)
        self.assertNotIn("持续吸金主线", text)
        self.assertNotIn("持续退潮方向", text)
