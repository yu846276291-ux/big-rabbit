"""Cold starts read only the published pointer and its chain, never a local queue."""

from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from test_data import sample
from test_publish import git
from test_signals import bar
from src_us_technical.data import ET, sessions, symbols, CONFIG_HASH, archive
from src_us_technical.engine import transitions
from src_us_technical.forward_log import Journal, live_window, load, path_for, verify_head, validate_fields
from src_us_technical.main import process, latest, main
from src_us_technical.publish import publish, FILES
from src_us_technical.scoring import score, select
from src_us_technical.signals import Tracker


def stamp(day):
    return day + "T17:00:00-05:00"


def decision(t, day, **params):
    x = bar(**params)
    events = t.step(day, x, {}, "range")
    r = score(t.symbol, x, events, {})
    return dict(
        date=day,
        results={t.symbol: r},
        rows={t.symbol: x, "XLK": dict(trend20=1, trend50=0)},
        market={"state": "range"},
        changes=list(transitions(events, day)),
        lists=select({t.symbol: r}),
        coverage={"status": "complete", "missing": {}},
    )


class ForwardLog(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.days = sessions("2026-12-14", "2027-01-08")
        self.stock = Tracker("NVDA")
        self.prices = {"NVDA": sample(self.days)}
        decision(self.stock, self.days[0], High=105, Low=103, Close=104)
        self.d = decision(self.stock, self.days[1])
        self.identity = next(x["id"] for x in self.d["changes"] if x["key"] == "A")
        self.key = self.identity + "/confirm"

    def append(self, d, prev=None, version=1):
        day = d["date"]
        log = Journal(self.root, self.days[: self.days.index(day) + 1], prev or {})
        run = f"{self.days.index(day) * 10 + version:024x}"
        pointer = log.append(d, self.prices, run, stamp(day))
        return dict(
            as_of_et=day,
            origin="forward",
            run_id=run,
            config_hash=CONFIG_HASH,
            generated_at_bj=stamp(day),
            forward=pointer,
        )

    def test_restore_dates_levels_and_dedup(self):
        first = self.append(self.d)
        path = self.root / verify_head(self.root, first)
        original = path.read_bytes()
        batch = load(self.root, first["forward"]["head"])
        event = next(x for x in batch["signals"] if x["id"] == self.identity)
        self.assertEqual(event["phases"], ["confirm", "first_pick"])
        self.assertEqual(event["confirm_day"], event["first_pick_day"])
        self.assertEqual(event["levels"]["invalid"], 99)
        self.assertEqual(batch["market"], "range")
        self.assertEqual(batch["sectors"]["XLK"]["trend20"], 1)
        self.assertEqual(batch["scores"]["NVDA"]["opportunity"], 92)
        self.assertFalse(batch["outcomes"])
        again = self.append(self.d, first, 2)
        self.assertEqual(again["forward"]["new_events"], 0)
        self.assertEqual(path.read_bytes(), original)
        with self.assertRaises(ValueError):
            self.append(self.d, again, 2)

    def test_later_pick_and_fixed_maturity(self):
        self.d["lists"]["focus"] = []
        first = self.append(self.d)
        second = self.append(decision(self.stock, self.days[2]), first)
        log = Journal(self.root, self.days, second)
        self.assertEqual(log.picks[self.identity], self.days[2])
        self.assertEqual(log.events[self.key][0], self.days[1])
        self.assertNotIn((self.identity + "/first_pick", 1), log.labels)
        self.assertEqual(log.labels[self.key, 1]["mfe"], 2)
        self.assertEqual(log.labels[self.key, 1]["mae"], -2)
        self.assertEqual(log.labels[self.key, 1]["net"], -0.12)
        last = self.append(decision(self.stock, self.days[12]), second)
        log = Journal(self.root, self.days, last)
        for phase, offset in (("confirm", 1), ("first_pick", 2)):
            for h in (1, 3, 5, 10):
                self.assertEqual(
                    log.labels[self.identity + "/" + phase, h]["maturity"], self.days[offset + h]
                )

    def test_missing_repair_and_price_revision(self):
        first = self.append(self.d)
        d = decision(self.stock, self.days[2])
        f = self.prices.pop("NVDA")
        missed = self.append(d, first)
        self.assertEqual(Journal(self.root, self.days, missed).labels[self.key, 1]["status"], "missing")
        self.prices["NVDA"] = f
        filled = self.append(d, missed, 2)
        old = Journal(self.root, self.days, filled).labels[self.key, 1]
        self.assertEqual(old["status"], "ok")
        self.assertEqual(old["revision"], 1)
        f.loc[self.days[2], "Close"] = 101
        revised = self.append(d, filled, 3)
        b = Journal(self.root, self.days, revised)
        self.assertAlmostEqual(b.labels[self.key, 1]["net"], 0.88)
        self.assertEqual(b.labels[self.key, 1]["revision"], 2)
        self.assertEqual(Journal(self.root, self.days, filled).labels[self.key, 1], old)
        self.prices["NVDA"] = f.drop(index=self.days[1])
        late = self.append(d, revised, 4)
        self.assertEqual(late["forward"]["outcomes"], 0)
        self.assertEqual(Journal(self.root, self.days, late).labels[self.key, 1], b.labels[self.key, 1])

    def test_lost_session_repairs_outcomes_without_manufacturing_trades(self):
        first = self.append(self.d)
        lost = decision(self.stock, self.days[2], Close=92, Low=91, rvol=2)
        journal = Journal(self.root, self.days[:5], first)
        journal.observe_end(lost)
        self.prices["NVDA"].loc[self.days[3], "Open"] = 91
        d = decision(self.stock, self.days[4])
        pointer = journal.append(d, self.prices, "b" * 24, stamp(d["date"]))
        self.assertEqual(pointer["gaps"], self.days[2:4])
        self.assertFalse(any(day == self.days[2] for day, _ in journal.events.values()))
        self.assertEqual(journal.ends[self.identity]["origin"], "reconstruction")
        self.assertEqual(journal.ends[self.identity]["state"], "invalid")
        self.assertAlmostEqual(journal.labels[self.key, 3]["exit_net"], -9.12)
        self.assertAlmostEqual(journal.labels[self.key, 3]["net"], -0.12)

    def test_neutral_and_bearish_directions(self):
        t = Tracker("NVDA")
        d = decision(t, self.days[1], squeeze=1)
        first = self.append(d)
        second = self.append(decision(t, self.days[2], Close=90, Low=89, rvol=2), first)
        self.prices["NVDA"].loc[self.days[2:4], "Close"] = 101
        final = self.append(decision(t, self.days[3]), second)
        log = Journal(self.root, self.days, final)
        neutral = next(
            v for (k, h), v in log.labels.items() if "/C/" in k and k.endswith("/candidate") and h == 1
        )
        self.assertIsNone(neutral["net"])
        self.assertIsNone(neutral["gross"])
        negative = next(v for (k, h), v in log.labels.items() if "/F:drop/" in k and h == 1)
        self.assertAlmostEqual(negative["underlying"], 1)
        self.assertAlmostEqual(negative["net"], -1.12)

    def test_reject_bad_metadata_or_disallowed_data(self):
        doc = self.append(self.d)
        batch = load(self.root, doc["forward"]["head"])
        for key, value in (
            ("origin", "reconstruction"),
            ("config", "stale"),
            ("date", self.days[0]),
            ("date", "2026-12-19"),
            ("prices", {}),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                Journal(self.root, self.days, {}).accept(batch | {key: value})
        for section in ("levels", "event"):
            bad = deepcopy(batch)
            event = bad["signals"][0]
            (event["levels"] if section == "levels" else event)["Open"] = 123
            with self.assertRaises(ValueError):
                validate_fields(bad)
        with self.assertRaises(ValueError):
            verify_head(self.root, doc | {"run_id": "x" * 24})
        with self.assertRaises(ValueError):
            path_for("../prices")
        with self.assertRaises(ValueError):
            Journal(self.root, self.days[:2] + self.days[3:], doc)

    def test_tamper_and_orphan_recovery(self):
        original = self.append(self.d)
        d = decision(self.stock, self.days[2])
        orphan = self.append(d, original)
        self.assertFalse(Journal(self.root, self.days, original).labels)
        self.assertEqual(orphan, self.append(d, original))
        head = original["forward"]["head"]
        archive(self.root / path_for(head), load(self.root, head) | {"market": "up"})
        with self.assertRaisesRegex(ValueError, "digest"):
            Journal(self.root, self.days, orphan)

    def test_early_close_holiday_and_open_deadline(self):
        day = "2026-11-27"
        self.assertFalse(live_window(day, datetime(2026, 11, 27, 13, 19, tzinfo=ET)))
        self.assertTrue(live_window(day, datetime(2026, 11, 27, 13, 20, tzinfo=ET)))
        self.assertTrue(live_window(day, datetime(2026, 11, 30, 9, 29, tzinfo=ET)))
        self.assertFalse(live_window(day, datetime(2026, 11, 30, 9, 30, tzinfo=ET)))
        self.assertFalse(live_window("2026-11-26", datetime(2026, 11, 26, 17, tzinfo=ET)))

    def test_blocked_and_future_records(self):
        doc = self.append(self.d)
        d = decision(self.stock, self.days[2])
        with self.assertRaises(ValueError):
            self.append(d | {"coverage": {"status": "blocked"}}, doc)
        second = self.append(d, doc)
        batch = load(self.root, second["forward"]["head"])
        batch["outcomes"][0]["maturity"] = self.days[3]
        with self.assertRaises(ValueError):
            Journal(self.root, self.days, doc).accept(batch)
        with self.assertRaises(ValueError):
            Journal(self.root, self.days[:2], second)


class CrossRunner(TestCase):
    def test_two_fresh_checkouts_and_failed_publication(self):
        with TemporaryDirectory() as tmp:
            origin = Path(tmp) / "origin.git"
            a, b = Path(tmp) / "runner-a", Path(tmp) / "runner-b"
            env = dict(
                GIT_ALLOW_PROTOCOL="file",
                GIT_CONFIG_NOSYSTEM="1",
                GIT_CONFIG_GLOBAL=os.devnull,
                GIT_CONFIG_COUNT="3",
                GIT_AUTHOR_NAME="test",
                GIT_COMMITTER_NAME="test",
                GIT_AUTHOR_EMAIL="test@example.invalid",
                GIT_COMMITTER_EMAIL="test@example.invalid",
            )
            for i, p in enumerate((origin, a, b)):
                env[f"GIT_CONFIG_KEY_{i}"] = "safe.directory"
                env[f"GIT_CONFIG_VALUE_{i}"] = p.resolve().as_posix()
            with patch.dict(os.environ, env):
                git(tmp, "init", "--bare", "-b", "main", str(origin))
                git(tmp, "clone", str(origin), str(a))
                git(a, "commit", "--allow-empty", "-m", "init")
                git(a, "push", "origin", "main")
                days = sessions("2026-10-26", "2026-12-16")
                prices = {s: sample(days) for s in symbols()}
                prices["NVDA"].loc[days[-2], ["Low", "Close", "Volume"]] = [89, 90, 2000]

                def run(repo, grid):
                    with patch("src_us_technical.main.datetime") as clock:
                        clock.fromisoformat.side_effect = datetime.fromisoformat
                        clock.now.return_value = datetime.fromisoformat(stamp(grid[-1]))
                        return process(repo / "private", repo, prices, grid, grid[-1], live=True)

                first = run(a, days[:-1])
                first_path = verify_head(a, first)
                self.assertTrue(first["forward"]["new_events"])
                drop = next(e for e in first["securities"]["NVDA"]["events"] if e["key"] == "F:drop")
                self.assertEqual(drop["observed_confirm_day"], days[-2])
                self.assertIsNone(drop["first_pick_day"])
                (a / "data/us_technical_forward/unknown.json.gz").write_text("private")
                self.assertTrue(publish(a))
                self.assertEqual(
                    set(git(origin, "ls-tree", "-r", "--name-only", "main").splitlines()),
                    {*FILES.values(), first_path},
                )
                git(tmp, "clone", str(origin), str(b))
                self.assertFalse((b / "private").exists())
                self.assertEqual(run(b, days[:-1]), first)
                self.assertFalse(publish(b))
                with self.assertRaises(ValueError):
                    process(b / "private", b, prices, days, days[-1])
                with patch("src_us_technical.main.render", side_effect=RuntimeError("simulation")):
                    with self.assertRaises(RuntimeError):
                        run(b, days)
                self.assertEqual(latest(b), first)
                self.assertFalse(publish(b))
                second = run(b, days)
                self.assertEqual(second["forward"]["previous"], first["forward"]["head"])
                self.assertTrue(second["forward"]["outcomes"])
                second_path = verify_head(b, second)
                self.assertTrue(publish(b))
                self.assertFalse(publish(b))
                self.assertEqual(
                    set(git(origin, "ls-tree", "-r", "--name-only", "main").splitlines()),
                    {*FILES.values(), first_path, second_path},
                )
                self.assertEqual(json.loads(git(origin, "show", "main:" + FILES["json"])), second)
                self.assertTrue(any("/F:drop/" in k for k, h in Journal(b, days, second).labels))


class RunMode(TestCase):
    def test_only_automatic_online_production_freezes(self):
        context = dict(
            GITHUB_REPOSITORY="yu846276291-ux/big-rabbit",
            GITHUB_REF="refs/heads/main",
            GITHUB_EVENT_NAME="schedule",
            RADAR_PRODUCTION="true",
        )
        day = "2026-12-15"
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, context),
            patch("src_us_technical.main.ROOT", Path(tmp)),
            patch("src_us_technical.main.datetime") as clock,
            patch("src_us_technical.main.collect") as collect,
            patch("src_us_technical.main.get_prices", return_value={}),
            patch("src_us_technical.main.process") as scan,
        ):
            clock.now.return_value = datetime.fromisoformat(stamp(day))
            collect.return_value = {"as_of": day, "coverage": {"status": "complete"}}
            scan.return_value = dict(
                as_of_et=day, run_id="test", status="complete", coverage={}, opportunities=[]
            )
            main(["--scheduled"])
            self.assertTrue(scan.call_args.kwargs["live"])
            main(["--date", day, "--dry-run"])
            self.assertFalse(scan.call_args.kwargs["live"])
            for args in (["--scheduled", "--offline"], ["--date", day]):
                with self.assertRaises(SystemExit):
                    main(args)
            self.assertEqual(scan.call_count, 2)
            clock.now.return_value = datetime(2026, 12, 16, 10, 0, tzinfo=ET)
            main(["--scheduled"])
            self.assertEqual(scan.call_count, 2)
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request"}):
                clock.now.return_value = datetime.fromisoformat(stamp(day))
                main(["--scheduled"])
                self.assertFalse(scan.call_args.kwargs["live"])
