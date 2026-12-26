import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd
import four_observation as fv


class FourTest(unittest.TestCase):
    def setUp(self):
        self.p = pd.DataFrame({"511010": [100, 101, 102, 103], "X": [10, 11, 10, 12]},
                              index=pd.date_range("2027-01-04", periods=4))
        self.same = dict.fromkeys(fv.VERSIONS, "CASH")
        self.diff = dict(self.same, M1="X")
        self.cfg = dict(proxy="511010", cost=.0002)

    def step(self, i, t, r=None):
        return fv.advance(str(self.p.index[i].date()), t, self.p.iloc[:i+1], self.cfg, r)

    def test_mark_then_switch(self):
        a = self.step(0, self.same)
        b = self.step(1, self.diff, a)
        self.assertAlmostEqual(b["stats"]["M1"]["nav"], 1.01 * .9998)
        self.assertEqual(b["pairs"]["BASE-M1"]["closed"], 0)
        c = self.step(2, self.same, b)
        self.assertAlmostEqual(c["stats"]["M1"]["nav"], 1.01 * .9998**2 * 10/11)
        self.assertAlmostEqual(c["stats"]["M1"]["drawdown"], 1 - .9998 * 10/11)
        self.assertEqual(c["pairs"]["BASE-M1"]["closed"], 1)
        self.assertEqual(c["pairs"]["BASE-M1"]["wins"], 0)

    def test_inherited_and_gap(self):
        a = self.step(0, self.diff)
        self.assertEqual(self.step(1, self.same, a)["pairs"]["BASE-M1"]["closed"], 0)
        b = self.step(2, self.diff, a)
        self.assertEqual((b["gap"], b["sessions"], b["stats"]["M1"]["nav"]), (1, 1, 1))
        self.assertEqual(b["pairs"]["BASE-M1"]["status"], "inherited")
        self.p.loc[self.p.index[1], "X"] = float("nan")
        with self.assertRaises(ValueError):
            self.step(1, self.same, a)

    def test_first_close_and_preview(self):
        with TemporaryDirectory() as root, patch.object(fv, "datetime") as clock:
            args = (root, "2027-01-04", self.p.iloc[:1], self.same,
                    dict(cash_proxy="511010", buy=.0001, sell=.0001), ["X"], "D", "2019-12-31")
            for day, hour in [(4, 14), (5, 16)]:
                clock.now.return_value = datetime(2027, 1, day, hour, tzinfo=fv.CST)
                with self.assertRaises(ValueError):
                    fv.archive(*args)
            clock.now.return_value = datetime(2027, 1, 4, 16, tzinfo=fv.CST)
            row = fv.archive(*args)
            self.assertEqual(fv.archive(*args), row)
            self.same["M1"] = "X"
            with self.assertRaises(ValueError):
                fv.archive(*args)
            page = fv.render(dict(day=args[1], hold="CASH", names={}, preview=True,
                                  four_targets=self.diff), root)
            self.assertIn("盘中预览", page)
            self.assertIn("1.0000", page)
            self.assertEqual(json.loads(next(Path(root).rglob("*.json")).read_text(encoding="utf8")), row)

    def test_same_target_changed_price(self):
        with TemporaryDirectory() as root, patch.object(fv, "datetime") as clock:
            clock.now.return_value = datetime(2027, 1, 4, 16, tzinfo=fv.CST)
            args = (root, "2027-01-04", self.p.iloc[:1].copy(), self.same,
                    dict(cash_proxy="511010", buy=.0001, sell=.0001), ["X"], "D", "2019-12-31")
            first = fv.archive(*args)
            args[2].iat[0,0] += 1
            with self.assertRaises(ValueError):
                fv.archive(*args)
            self.assertEqual(first, json.loads(next(Path(root).rglob("*.json")).read_text()))
