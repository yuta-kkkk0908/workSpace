import unittest
from datetime import date, timedelta
import numpy as np
from study import INITIAL, VARIANTS, signals, simulate


class AccountingTests(unittest.TestCase):
    def test_exact_round_trip_including_terminal_sale(self):
        for position in ([True, True], [True, False], [False, True]):
            daily, sides = simulate(np.array(position)[:, None], np.zeros((2, 1)), 22)
            self.assertAlmostEqual(np.prod(1 + daily), (1 - .0022) / (1 + .0022))
            self.assertEqual(sides.tolist(), [2])

    def test_no_rule_reads_newer_than_two_bars_back(self):
        dates = [(date(2021, 1, 1) + timedelta(days=i)).isoformat() for i in range(110)]
        close = np.random.default_rng(7).uniform(10, 20, (110, 4))
        for name in INITIAL + VARIANTS:
            for day in range(90, 105):
                ids = np.arange(80, day + 1)
                expected = signals(name, ids, dates, close)
                changed = close.copy()
                changed[day - 1:] *= 100
                np.testing.assert_array_equal(expected, signals(name, ids, dates, changed))
