"""Daily publication gates. No network, no writes to the repository."""
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd

import four_observation as fv
import online_data as od
import report_guard as gate
from market_sessions import market_phase, sessions_after


class ReportGuardTest(TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 30, 15, 10)
        self.pool = [("513100", "轮动", ""), ("511010", "国债", "cash"),
                     ("512040", "价值", "defensive"), ("512880", "证券", "watch")]
        self.frame = pd.concat([pd.DataFrame(dict(date=pd.bdate_range(end="2026-10-30", periods=205),
                                                   close=1., code=c)) for c, _, _ in self.pool])
        self.feed = dict(df=self.frame, live=False)

    def test_each_core_required(self):
        for c, _, role in self.pool:
            if role == "watch":
                continue
            for missing in (self.frame.code == c,
                            (self.frame.code == c) & (self.frame.date == self.frame.date.max())):
                with self.assertRaises(gate.Unverified):
                    gate.validate_feed(dict(df=self.frame[~missing]), self.pool, self.now, 20)

    def test_invalid_or_duplicate_core(self):
        for value in (0, float("inf"), float("nan")):
            df = self.frame.copy()
            df.iloc[204, 1] = value
            with self.assertRaises(gate.Unverified):
                gate.validate_feed(dict(df=df), self.pool, self.now, 20)
        with self.assertRaises(gate.Unverified):
            gate.validate_feed(dict(df=pd.concat([self.frame, self.frame.head(1)])), self.pool, self.now, 20)

    def test_watch_isolation(self):
        frame = self.frame.iloc[:-1]
        data = gate.validate_feed(dict(df=frame), self.pool, self.now, 20)
        self.assertEqual(data["skipped"], ["512880"])
        self.assertEqual(data["lastdate"], "2026-10-30")
        self.assertNotIn("512880", set(data["df"].code))

    @patch("report_guard.time.sleep")
    def test_retry(self, sleep):
        fetch = Mock(side_effect=[TimeoutError(), self.feed])
        preflight = Mock()
        gate.fetch_checked(fetch, self.pool, lambda: self.now, 20, preflight)
        self.assertEqual(fetch.call_count, 2)
        preflight.assert_called_once()

    def test_splice_missing_date_or_price(self):
        ix = pd.to_datetime(["2026-12-21", "2026-12-22", "2026-12-23"])
        panel = pd.DataFrame({"a": [1., 2., 3.]}, index=ix)
        gate.check_panel(panel, {"a"}, ix[0], "2026-12-23")
        for bad in (panel.iloc[::2], panel.assign(a=[1., None, 2.]), panel.rename(columns={"a":"b"})):
            with self.assertRaises(gate.Unverified):
                gate.check_panel(bad, {"a"}, ix[0], "2026-12-23")

    def test_calendar_and_close(self):
        self.assertEqual(market_phase(self.now.replace(minute=5))[1], "preview")
        self.assertEqual(market_phase(self.now.replace(minute=6))[1], "close")
        self.assertEqual(market_phase(datetime(2027, 1, 1, 16)), ("2026-12-31", "replay"))
        self.assertEqual(sessions_after("2027-02-04", "2027-02-15"), ["2027-02-15"])
        with self.assertRaises(ValueError):
            market_phase(datetime(2028, 2, 15, 16))

    def test_calendar_is_not_derived_from_quotes(self):
        from market_sessions import coverage
        info = coverage("2026-12-25", "2026-12-30", ["2026-12-28", "2026-12-30"])
        self.assertEqual(info["missing"], ["2026-12-29"])
        self.assertEqual((info["expected"], info["actual"]), (3, 2))
        self.assertFalse(info["backfilled"])

    def test_gap_when_price_row_also_absent(self):
        ix = pd.to_datetime(["2026-12-21", "2026-12-23"])
        panel = pd.DataFrame({"a": [1., 1.02]}, index=ix)
        targets = dict.fromkeys(fv.VERSIONS, "a")
        cfg = dict(proxy="a", cost=.0002)
        first = fv.advance("2026-12-21", targets, panel.iloc[:1], cfg)
        row = fv.advance("2026-12-23", targets, panel, cfg, first)
        self.assertEqual((row["gap"], row["stats"]["BASE"]["nav"]), (1, 1.))

    def quote(self, live, today, stamp, tm):
        date = "2026-10-30" if today else "2026-10-29"
        frame = pd.DataFrame({"date": [pd.Timestamp(date)], "code": ["513100"], "close": [1.05]})
        raw = dict(df=frame, lastdate=date, ok="1/1", info=[], fails=[])
        clock = pd.Timestamp("2026-10-30 " + ("14:55:59" if live else "15:10"))
        quote = {"513100": dict(px=1., date=stamp, time=tm)}
        with patch.multiple(od, _sina_reachable=Mock(return_value=True),
                            fetch_online_raw=Mock(return_value=raw),
                            find_adj_csv=Mock(return_value=(None, None)),
                            _trade_session_now=Mock(return_value=(live, clock)),
                            sina_quotes_ex=Mock(return_value=quote)):
            return od.fetch_online(["513100"], cache=False)

    def test_snapshot_date_and_time(self):
        for stamp, tm in [("2026-10-29", "14:55:00"), ("2026-10-30", "155000"),
                          ("2026-10-30", "invalid")]:
            self.assertEqual(self.quote(True, True, stamp, tm)["df"].close.iloc[-1], 1.05)
        self.assertEqual(self.quote(True, True, "2026-10-30", "145500")["df"].close.iloc[-1], 1.)
        self.assertEqual(self.quote(False, False, "2026-10-30", "14:55:00")["lastdate"], "2026-10-29")
        self.assertEqual(self.quote(False, False, "2026-10-30", "150000")["lastdate"], "2026-10-30")

    def test_preview_comparison(self):
        with TemporaryDirectory() as root:
            f = Path(root, "preview_compare", "2026-10-30.json")
            for tm in ["145400", "145510", "145520"]:
                gate.record_preview(root, "2026-10-30", "preview", tm, {"a":tm}, {"a"})
            gate.record_preview(root, "2026-10-30", "close", "CASH", {}, {"a"})
            row = json.loads(f.read_text())
            self.assertEqual((row["preview"], row["close"], row["changed"]), ("145510", "CASH", True))

    @patch("builtins.print")
    def test_block_does_not_touch_state(self, output):
        with TemporaryDirectory() as root:
            page = Path(root, "index.html")
            state = Path(root, "state.json")
            page.write_text("<body>old report</body>")
            state.write_text('{"asof":"2026-10-29"}')
            for i in range(2):
                gate.blocked(page, state, "missing", str(i), self.now)
            self.assertEqual(page.read_text(encoding="utf8").count("data-blocked"), 1)
            self.assertEqual(state.read_text(), '{"asof":"2026-10-29"}')
            self.assertIsNone(json.loads(Path(root, "refresh.json").read_text(encoding="utf8"))["targets"])

    def test_dividend_diagnostics(self):
        for reason, message in [("short_window","取数窗口"), ("implausible","加法假设"),
                                ("missing_helper","组件不可用"), ("unavailable","不可用")]:
            with patch.object(od, "_div_steps_probe", return_value=(None, reason, None)):
                _, notes = od._post_t0_div_offsets({"511010":[]}, {"511010":pd.Timestamp("2026-10-30")})
                self.assertIn(message, notes[0])
