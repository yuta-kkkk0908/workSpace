from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from g4 import STRATEGIES, YEAR_START
from market import DAY
from paper import LOOKBACK, MAX_AGE, connect, health, initialize, observation, tick


def sample(now):
    day = now // DAY * DAY
    rows = [(day - i * DAY, 100, 100, 100, 100, 100000) for i in range(LOOKBACK, 0, -1)]
    return rows, dict(timestamp=now, buy=99, sell=101)


class PaperTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name, "study.sqlite")
        self.now = YEAR_START + 2 * MAX_AGE
        initialize(self.path)

    def run_tick(self, now, fetch=None):
        with closing(connect(self.path)) as db:
            return tick(db, fetch or (lambda: sample(now)), lambda: now)

    def status(self, now):
        with closing(connect(self.path)) as db:
            return health(db, now)

    def test_concurrent_observation_and_restart(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.run_tick, [self.now, self.now]))
        self.assertCountEqual(results, ["recorded", "already_recorded"])
        first = self.status(self.now)["accounts"]
        self.assertEqual(first.keys(), STRATEGIES.keys())
        self.assertAlmostEqual(first["hold"]["order"]["fill_price"], 101 * 1.0005)
        self.assertEqual(first["cash"]["equity"], 14148)
        self.assertEqual(self.status(self.now + DAY)["state"], "day_due")
        later = self.now + DAY * 3
        self.run_tick(later)
        status = self.status(later)
        self.assertEqual(status["last_event"][2], "missed_days=2")
        self.assertEqual(status["accounts"]["hold"]["cash"], first["hold"]["cash"])
        self.assertIsNone(status["accounts"]["hold"]["order"])

    def test_fail_closed_and_resume(self):
        for override in [dict(timestamp=self.now - MAX_AGE - 1),
                         dict(timestamp=self.now + 1), dict(sell=95), dict(buy="NaN")]:
            rows, quote = sample(self.now)
            quote.update(override)
            with self.assertRaises(ValueError):
                self.run_tick(self.now, lambda: (rows, quote))
        with self.assertRaisesRegex(ValueError, "history"):
            rows, quote = sample(self.now)
            self.run_tick(self.now, lambda: (rows[:-1], quote))
        with self.assertRaises(TimeoutError):
            self.run_tick(self.now, Mock(side_effect=TimeoutError("disconnected")))
        report = self.status(self.now)
        self.assertEqual(report["state"], "halted")
        self.assertFalse(report["accounts"])
        self.assertEqual(self.run_tick(self.now), "recorded")

    def test_atomic_rollback_and_version_guard(self):
        with closing(connect(self.path)) as db:
            db.execute("""CREATE TRIGGER injected BEFORE INSERT ON accounts WHEN NEW.name='hold'
                          BEGIN SELECT RAISE(ABORT,'injected failure'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                tick(db, lambda: sample(self.now), lambda: self.now)
            self.assertEqual(db.execute("SELECT count(*) FROM ticks").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM accounts").fetchone()[0], 0)
            db.execute("DROP TRIGGER injected")
        self.run_tick(self.now)
        with self.assertRaises(sqlite3.OperationalError):
            initialize(self.path)
        with closing(connect(self.path)) as db:
            db.execute("UPDATE protocol SET version='other'")
            db.commit()
        with self.assertRaisesRegex(ValueError, "protocol mismatch"):
            connect(self.path)

    def test_year_boundary_and_unfinished_candle(self):
        now = self.now + DAY
        rows, quote = sample(now)
        def read(path):
            if path == "ticker":
                return quote
            year_rows = [r for r in rows if (r[0] >= YEAR_START) == path.endswith("2025")]
            raw = [[*r[1:], r[0]] for r in year_rows]
            if path.endswith("2025"):
                raw.append([999, 999, 999, 999, 1, YEAR_START + DAY])
            return {"candlestick": [{"type": "1day", "ohlcv": raw}]}
        with patch("paper.clock", return_value=now), patch("paper.get", side_effect=read):
            observed, ticker = observation()
        self.assertEqual(observed, rows)
        self.assertEqual(ticker, quote)
