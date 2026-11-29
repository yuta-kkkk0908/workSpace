from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock

from jsonschema import ValidationError

from engine import INITIAL, simulate, target
from market import DAY, START, normalize
from research import BASE, check
from run import BASELINES, experiment


def candles():
    return [[100, 105, 95, 101, 10000, START + i * DAY] for i in range(366)]


def payload(rows):
    return {"success": 1, "data": {"candlestick": [{"type": "1day", "ohlcv": rows}]}}


def bars(opens, closes):
    return [(START + DAY*i, o, max(o,c), min(o,c), c, 10000)
            for i, (o, c) in enumerate(zip(opens, closes, strict=True))]


class MarketTests(unittest.TestCase):
    def test_complete_series(self):
        self.assertEqual(len(normalize(payload(candles()), START + 366 * DAY)), 366)

    def test_quality_failure(self):
        for idx, val in [(5, START), (5, START + 2 * DAY), (3, 110),
                         (2, -1), (0, "NaN"), (4, 0), (4, "Infinity")]:
            with self.subTest(idx=idx, val=val):
                rows = candles()
                rows[1][idx] = val
                with self.assertRaises(ValueError):
                    normalize(payload(rows), START + 366 * DAY)
        with self.assertRaises(ValueError):
            normalize(payload(candles()[:-1]), START + 366 * DAY)
        with self.assertRaises(ValueError):
            normalize(payload(candles()), START + 366 * DAY - 1)


class EngineTests(unittest.TestCase):
    def test_signal_next_open_cost_and_accounting(self):
        rows = bars([100, 100, 100, 150, 90], [100, 100, 120, 90, 90])
        spec = dict(template="momentum", days=2, bps=0)
        result, orders, daily = simulate(rows, 0, 5, spec)
        self.assertEqual([o["day"] for o in orders], ["2024-01-04", "2024-01-05"])
        buy, sell = orders
        self.assertAlmostEqual(buy["fill_price"], 150.15)
        self.assertAlmostEqual(sell["fill_price"], 89.91)
        qty = buy["requested_btc"]
        self.assertAlmostEqual(buy["fee"], qty * 150.15 * .0012)
        self.assertAlmostEqual(result["pnl"], qty * (89.91*.9988 - 150.15*1.0012), places=2)
        self.assertEqual(result["closed"], 1)
        self.assertEqual(result["expectancy"], result["pnl"])
        self.assertGreaterEqual(min(row["cash"] for row in daily), 0)
        self.assertEqual(result["unrealized"], 0)
        changed = rows[:4] + bars([999], [999])
        self.assertEqual(simulate(changed, 0, 5, spec)[2][:4], daily[:4])

    def test_minimum_and_liquidity(self):
        for op, volume, reason in [(1e10, 10000, "below_minimum"),
                                    (100, 1, "liquidity_limit")]:
            rows = bars([100, op], [100, op])
            rows[0] = (*rows[0][:-1], volume)
            score, orders, daily = simulate(rows, 1, 2, BASELINES["hold"])
            self.assertEqual(orders[0]["status"], reason)
            self.assertEqual(score["fee"], 0)
            self.assertEqual(daily[-1]["equity"], INITIAL)

    def test_reversion_is_strict_and_needs_history(self):
        spec = dict(template="reversion", days=2, bps=0)
        self.assertFalse(target(spec, [100, 50]))
        self.assertFalse(target(spec, [100, 90, 100]))
        self.assertTrue(target(spec, [100, 90, 99]))

    def test_strict_threshold_on_both_sides(self):
        for kind, ticks in [
            ("momentum", [(101.999999, False), (102, False), (102.000001, True)]),
            ("reversion", [(97.999999, True), (98, False), (98.000001, False)]),
        ]:
            for close, expected in ticks:
                with self.subTest(kind=kind, close=close):
                    spec = dict(template=kind, days=2, bps=200)
                    self.assertEqual(target(spec, [100, 101, close]), expected)

    def test_cash_and_open_position(self):
        rows = bars([100, 100], [100, 110])
        cash, orders, _ = simulate(rows, 1, 2, BASELINES["cash"])
        self.assertEqual((cash["pnl"], orders), (0, []))
        hold, orders, _ = simulate(rows, 1, 2, BASELINES["hold"])
        self.assertEqual(hold["pnl"], hold["unrealized"])
        self.assertEqual(hold["closed"], 0)
        self.assertIsNone(hold["expectancy"])


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache = self.root / "data.json"
        self.cache.write_text(json.dumps(payload(candles())))
        self.spec = dict(BASE, days=3, hypothesis="trend", reason="cost",
                         regime="trend", invalidation="loss")
        self.meta = {"usage": dict(input_tokens=10, output_tokens=20)}

    def test_schema_and_duplicates(self):
        for delta in [dict(days=1), dict(template="shell"), dict(code="pass"),
                      dict(days=True), dict(days=3.5), dict(bps=2.5), dict(bps=600)]:
            with self.assertRaises(ValidationError):
                check(dict(self.spec, **delta), [])
        with self.assertRaises(ValueError):
            check(dict(self.spec, **BASE), [])
        with self.assertRaises(ValueError):
            check(self.spec, [self.spec])

    def test_integral_json_numbers_in_generation_and_replay(self):
        spec = dict(self.spec, days=3.0, bps=2.0)
        report = experiment(self.root / "live", self.cache, rounds=1,
                            provider=Mock(return_value=(spec, self.meta)))
        for field in ("days", "bps"):
            self.assertIs(type(report["attempts"][0]["proposal"][field]), int)
        report["attempts"][0]["proposal"] = spec
        replay = experiment(self.root / "replay", self.cache, rounds=1, frozen=report)
        for field in ("days", "bps"):
            self.assertIs(type(replay["attempts"][0]["proposal"][field]), int)

    def test_cycle_replay_and_holdout_isolation(self):
        provider = Mock(side_effect=[(self.spec, self.meta), (dict(self.spec, days=5), self.meta)])
        report = experiment(self.root / "live", self.cache, provider=provider)
        self.assertEqual(provider.call_count, 2)
        feedback = provider.call_args.args[0]
        self.assertEqual(set(feedback), {"previous", "development", "task"})
        self.assertEqual(feedback["development"], report["results"]["development"]["ai1"])
        replay = experiment(self.root / "replay", self.cache, frozen=report, provider=Mock(side_effect=AssertionError))
        self.assertEqual(report, replay)
        rev = candles()
        rev[-1][3] = 104
        self.cache.write_text(json.dumps(payload(rev)))
        with self.assertRaisesRegex(ValueError, "dataset version"):
            experiment(self.root / "changed", self.cache, frozen=report)
        with self.assertRaises(FileExistsError):
            experiment(self.root / "live", self.cache)

    def test_fail_closed_and_audit_attempt(self):
        cases = [(TimeoutError("timed out"), "timed out"),
                 (RuntimeError("429"), "429"),
                 ((self.spec, {"usage": dict(input_tokens=30001, output_tokens=1)}), "allowance")]
        for i, (response, message) in enumerate(cases):
            out = self.root / str(i)
            provider = Mock(side_effect=[response])
            with self.assertRaisesRegex(Exception, message):
                experiment(out, self.cache, provider=provider)
            provider.assert_called_once()
            with closing(sqlite3.connect(out / "ledger.sqlite")) as db:
                self.assertIn(message, db.execute("select status from attempts").fetchone()[0])
            self.assertFalse((out / "report.json").exists())
        with self.assertRaises(ValueError):
            experiment(self.root / "many", self.cache, rounds=3)


if __name__ == "__main__":
    unittest.main()
