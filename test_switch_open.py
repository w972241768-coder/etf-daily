import unittest
import pandas as pd
from etf_backtest_long import _switch_open_return


class SwitchTest(unittest.TestCase):
    def test_legs(self):
        close = pd.DataFrame({"511010": [100, 103], "A": [10, 12], "B": [20, 21]})
        op = pd.DataFrame({"511010": [99, 101], "A": [9, 11], "B": [19, 22]})
        for old, new, proxy, gross in [
            ("CASH", "A", "511010", 1.01 * 12/11),
            ("A", "CASH", "511010", 1.1 * 103/101),
            ("A", "B", "511010", 1.1 * 21/22),
            ("CASH", "A", None, 12/11),
            ("A", "CASH", None, 1.1),
            ("A", "CASH", "missing", 1.1),
        ]:
            with self.subTest(old=old, new=new, proxy=proxy):
                self.assertAlmostEqual(_switch_open_return(close, op, 0, old, new, proxy), gross-1)
