"""Synthetic session sequences, including missing, repeated and future records."""
import unittest
from datetime import timedelta

from src_us_options import history as h
from tests_us_options.test_research import DAY, SESSIONS, compute, pair


class HistoryTest(unittest.TestCase):
    def test_location_ranks_exact_sessions(self):
        series = [{"iv": i} for i in range(1, 253)]
        for n in h.WINDOWS:
            x = h.location(series, "iv", n)
            self.assertEqual(x["n"], n)
            self.assertEqual(x["percentile"], 100 * (n - 1) / n)
            self.assertEqual(x["rank"], 100)
        series[-10] = {}
        self.assertEqual(h.location(series, "iv", 20)["n"], 19)
        self.assertIsNone(h.location(series, "iv", 20)["rank"])
        self.assertEqual(h.location([{"iv": 5}]*20, "iv", 20)["status"], "flat_range")

    def test_trends_gaps_future_and_no_fallback(self):
        m = compute(pair(7, .3) + pair(30, .4))
        f = h.frame(m)
        old = {d: dict(f, iv30=.15, volume_all=.7) for d in SESSIONS[:-1]}
        old[str(DAY + timedelta(days=1))] = dict(f, iv30=9)
        del old[SESSIONS[-6]]
        h.enrich(m, f, old, SESSIONS)
        ch = m["changes"]
        self.assertAlmostEqual(ch["iv30"]["1"]["value"], .25)
        self.assertIsNone(ch["iv30"]["5"]["value"])
        self.assertAlmostEqual(ch["volume_all"]["20"]["value"], .3)
        self.assertEqual(m["history"]["iv30"]["20"]["n"], 19)
        # Synthetic earlier frames carry today's OI date, which is in their future.
        self.assertEqual(m["oi_change_status"], "not_consecutive")

    def test_oi_uses_adjacent_actual_dates_not_processing_dates(self):
        days = SESSIONS[-6:]
        old = [{"asof": days[0], "date": days[1]}, {"asof": days[1], "date": days[2]},
               {"asof": days[1], "date": days[3]}, {"asof": days[2], "date": days[4]}]
        seq, code = h.oi_history(old, days)
        self.assertEqual(code, "ok")
        self.assertEqual([x["date"] for x in seq], days[:3])
        for last, code in [(days[1], "repeated_or_older"), (days[3], "not_consecutive"),
                           ("2000-01-01", "unknown_oi_date")]:
            data = [*old[:-1], {"date": days[4], "asof": last}]
            self.assertEqual(h.oi_history(data, days)[1], code)

    def test_oi_absolute_change_and_missing_days(self):
        m = compute(pair(7))
        f = h.frame(m)
        old = {d: dict(f, asof=d, oi_call=10) for d in SESSIONS[-8:-1]}
        h.enrich(m, f, old, SESSIONS)
        self.assertEqual(m["changes"]["oi_call"]["1"]["value"], 7)
        del old[SESSIONS[-3]]
        h.enrich(m, f, old, SESSIONS)
        self.assertIsNone(m["changes"]["oi_call"]["5"]["value"])

    def test_alert_rule_has_no_self_inclusion_or_constant_baseline(self):
        data = [{"n": i % 5} for i in range(60)]
        up = h.detect(data + [{"n": 1000}], "n", delta=False)
        self.assertEqual((up["median"], up["mad"], up["n"], up["direction"]), (2, 1, 60, "up"))
        self.assertEqual(h.detect(data + [{"n": -1000}], "n", delta=False)["direction"], "down")
        self.assertEqual(h.detect(data[:15], "n")["status"], "short_history")
        self.assertEqual(h.detect([{"n": 1}]*80, "n")["status"], "flat_history")
        self.assertIsNone(h.detect(data + [{"n": 999, "poor": ["n"]}], "n")["direction"])

    def test_coupled_move_up_and_down_and_ranking(self):
        for sign, direction in [(1, "up"), (-1, "down")]:
            m = compute(pair(30))
            f = h.frame(m)
            f.update(iv30=.4 + sign*.2, **{"return": sign * .02})
            old = {d: dict(f, iv30=.4 + (i*i % 7)*.001) for i, d in enumerate(SESSIONS[:-1])}
            h.enrich(m, f, old, SESSIONS)
            signal = m["monitor"]["spot_iv_same_direction"]
            self.assertEqual(signal["direction"], direction)
            for field in ("basis", "threshold", "n", "quality", "median", "mad", "score"):
                self.assertIn(field, signal)
