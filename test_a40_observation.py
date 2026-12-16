"""Regression coverage for the display state, A40, and forward records."""
import importlib.util
import json
import os
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import pandas as pd

import etf_backtest_long as engine
import notify
from a40_observation import write_comparison

POOL = ["510300", "159967", "563300", "518880", "513100", "588170",
        "516080", "561700", "513660"]
DEFENSE = "512040"


class A40Regression(unittest.TestCase):
    def test_adjacent_windows_and_missing_prices(self):
        prices = np.full(82, 100.0)
        prices[1:41] = 90.0
        prices[-1] = 80.0
        panel = pd.DataFrame({"a": prices, "b": np.ones(82)})
        panel.loc[12, "b"] = np.nan
        current, previous = engine.a40_downside_windows(panel)
        self.assertAlmostEqual(previous["a"].iloc[80], 0.01)
        self.assertAlmostEqual(current["a"].iloc[80], 0.0)
        self.assertAlmostEqual(current["a"].iloc[81], 0.04)
        self.assertTrue(pd.isna(previous["a"].iloc[79]))
        self.assertTrue(pd.isna(previous["b"].iloc[81]))

    def test_heat_changes_do_not_generate_defense_notice(self):
        baseline = dict(hold_default="512040", defense_active=True, overheat=True)
        self.assertEqual(notify.diff_events(baseline, dict(baseline, overheat=False)), [])
        self.assertEqual(notify.diff_events({"hold_default": "512040"}, baseline), [])
        self.assertIn(("结束过热防守", []),
                      notify.diff_events(baseline, dict(baseline, defense_active=False)))

    @unittest.skipUnless(os.getenv("ETF_REGRESSION_BASELINE"), "requires pinned baseline source")
    def test_pinned_production_and_a40(self):
        spec = importlib.util.spec_from_file_location(
            "pre_a40_engine", os.environ["ETF_REGRESSION_BASELINE"])
        prior = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(prior)
        panel = prior.read_panel(os.environ["ETF_REGRESSION_PRICES"])
        dates = panel.index
        args = (panel, dates, dates.get_loc("2019-12-31"), len(dates) - 1, POOL, DEFENSE)
        settings = dict(prior.LIVE_COMPOSITE)
        self.assertEqual(engine.LIVE_COMPOSITE, settings)
        before = prior.backtest(*args, **settings)
        after = engine.backtest(*args, **settings)
        for key, value in before.items():
            if key != "navs":
                self.assertEqual(json.dumps(value, default=str),
                                 json.dumps(after[key], default=str), key)
        pd.testing.assert_series_equal(before["navs"], after["navs"], check_exact=True)
        a40 = engine.backtest(*args, **settings, a40_shadow=True)
        self.assertEqual(after["decisions"]["2020-08-25"]["target"], "CASH")
        day = a40["decisions"]["2020-08-25"]
        self.assertEqual(day["target"], "513100")
        self.assertTrue(day["heat_trigger"])
        self.assertFalse(day["a40_confirmed"])
        self.assertGreater(day["a40_previous"], day["a40_recent"])
        self.assertGreater(a40["final"], after["final"])

    def test_forward_snapshot_retains_first_run(self):
        dates = pd.to_datetime(["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"])
        panel = pd.DataFrame({"a": [100.0, 110.0, 120.0, 125.0]}, index=dates)
        days = dates.strftime("%Y-%m-%d")
        settings = dict(buy=.0001, sell=.0001, cash_proxy="a")
        run = dict(decisions={day: dict(target="a", state="ROT") for day in days},
                   trades=[], navs=pd.Series([1.0], index=[days[0]]))
        with TemporaryDirectory() as directory, patch("a40_observation.datetime") as clock:
            def collect(day):
                clock.now.return_value = datetime.fromisoformat(day + "T16:00:00+08:00")
                write_comparison(directory, day, panel, run, run, settings, ["a"], "a")
                path = Path(directory, "observations", day + ".json")
                return json.loads(path.read_text(encoding="utf-8"))

            first = collect(days[0])
            self.assertEqual(collect(days[0]), first)
            second = collect(days[1])
            self.assertAlmostEqual(second["a40"]["forward_nav"], 1.1)
            self.assertEqual(second["segment_start"], days[0])
            gap = collect(days[3])
            self.assertEqual(gap["missing_sessions"], 1)
            self.assertEqual(gap["segment_start"], days[3])
            self.assertEqual(gap["a40"]["forward_nav"], 1.0)


if __name__ == "__main__":
    unittest.main()
