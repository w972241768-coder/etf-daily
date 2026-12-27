"""Verify the common replay window before replacing the production adjusted CSV."""
from pathlib import Path
import json

import pandas as pd

import etf_backtest_long as engine
from four_observation import VERSIONS, early_exit
from report_guard import check_panel


def replay(panel, pool, defensive):
    pad = panel.iloc[[-1]].copy()
    pad.index = [panel.index[-1] + pd.Timedelta(days=1)]
    data = pd.concat([panel, pad])
    args = (data, data.index, data.index.get_loc("2019-12-31"), len(data)-1, pool, defensive)
    for name in VERSIONS:
        exit_rule = early_exit(data, name) if name in ("N1", "M1") else None
        run = engine.backtest(*args, **engine.LIVE_COMPOSITE, observation_exit=exit_rule,
                              a40_shadow=name == "A40")
        yield name, pd.DataFrame.from_dict(run["decisions"], orient="index")[["target", "nav_at_close"]]


def compare(old, candidate):
    pool, defensive, _ = engine.read_pools()
    before, after = engine.read_panel(old), engine.read_panel(candidate)
    cutoff = before.index[-1]
    codes = set(pool + defensive + [engine.LIVE_COMPOSITE["cash_proxy"]])
    if after.index[-1] < cutoff or not before.index.equals(after.loc[:cutoff].index):
        raise ValueError("旧区间交易日发生变化，拒绝覆盖")
    check_panel(after, codes, cutoff, after.index[-1].date().isoformat())
    report = dict(through=cutoff.date().isoformat(), proposed=after.index[-1].date().isoformat(),
                  versions={})
    for (key, a), (_, b) in zip(replay(before, pool, defensive[0]),
                                replay(after.loc[:cutoff], pool, defensive[0]), strict=True):
        if not a.index.equals(b.index):
            raise ValueError("回测日期不一致")
        delta = (a.nav_at_close-b.nav_at_close).abs()
        changed = a.target != b.target
        report["versions"][key] = dict(days=len(a), max_nav_delta=float(delta.max()),
                                         target_changes=int(changed.sum()),
                                         differences=a.index[changed | (delta > 1e-10)].tolist())
    report["passed"] = all(not v["differences"] for v in report["versions"].values())
    return report


def verify_replacement(old, candidate):
    report = compare(old, candidate)
    Path(str(old) + ".check.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    print(json.dumps(report))
    if not report["passed"]:
        raise ValueError("新旧历史复算不一致，拒绝覆盖。请使用 ADJ_OUT 另存候选数据复核")
