"""Persist A40 comparison and first verified close for each observation date."""
import hashlib
import json
import math
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import urlopen

RESEARCH_CUTOFF = "2026-12-16"
VERSION = "power_ma60_dip_b+a40-v1"
BASELINE_COMMIT = "980bade6c5e68a6c695ccd05a24035f451d7e1a6"
BASELINE_BLOB = "fef86a498ecf85c4b371465e04e3e6df7e4d7f6a"


def run_regressions():
    """Run offline tests and compare both engines on the same committed CSV."""
    repo = Path(__file__).resolve().parent
    with TemporaryDirectory() as directory:
        baseline_file = Path(directory) / "production_engine.py"
        url = ("https://raw.githubusercontent.com/w972241768-coder/etf-daily/"
               f"{BASELINE_COMMIT}/etf_backtest_long.py")
        try:
            source = subprocess.check_output(["git", "cat-file", "blob", BASELINE_BLOB],
                                             cwd=repo, stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.SubprocessError):
            # Shallow Actions checkouts normally lack this object.
            try:
                with urlopen(url, timeout=10) as response:
                    source = response.read(256_000)
            except OSError:
                import base64
                api = ("https://api.github.com/repos/w972241768-coder/etf-daily/git/blobs/"
                       + BASELINE_BLOB)
                with urlopen(api, timeout=10) as response:
                    source = base64.b64decode(json.load(response)["content"])
        blob = f"blob {len(source)}\0".encode() + source
        if hashlib.sha1(blob).hexdigest() != BASELINE_BLOB:
            raise ValueError("历史正式引擎文件与锁定提交不符")
        baseline_file.write_bytes(source)
        env = dict(os.environ, ETF_REGRESSION_BASELINE=str(baseline_file),
                   ETF_REGRESSION_PRICES=str(repo / "tdx_adj_long_2019_2026.csv"))
        # A40 tests are isolated from report generation and notification delivery.
        subprocess.run([sys.executable, "-m", "unittest", "-v",
                        "test_power_dip_b", "test_switch_open", "test_a40_observation",
                        "test_four_observation", "test_report_guard"],
                       cwd=repo, env=env, timeout=120, check=True)


def _atomic_json(path, record, *, first_only=False):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(record, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        except Exception:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if first_only:
            try:
                os.link(temp, path)
            except FileExistsError:
                pass
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _safe_decision(decision):
    return {key: (None if isinstance(value, float) and not math.isfinite(value) else value)
            for key, value in decision.items()}


def write_comparison(output, day, panel, baseline, candidate, settings, pool, defensive):
    """Write historical replay and append one forward observation on the current close."""
    root = Path(output)
    root.mkdir(parents=True, exist_ok=True)
    cost = settings["buy"] + settings["sell"]
    proxy = settings["cash_proxy"]
    variants = {"baseline": baseline, "a40": candidate}
    stamp = datetime.now(timezone(timedelta(hours=8)))
    config = dict(version=VERSION, cost=cost, cash_proxy=proxy, settings=settings,
                  pool=sorted(pool), defensive=defensive,
                  base_date=str(baseline["navs"].index[0]))
    pair = {}
    for name, run in variants.items():
        current = _safe_decision(run["decisions"][day])
        pair[name] = dict(current=current, trades=run["trades"],
                          daily={d: _safe_decision(v) for d, v in run["decisions"].items()},
                          engine_nav=run["navs"].to_dict())
    _atomic_json(root / "latest.json", dict(asof=day, recorded_at=stamp.isoformat(),
                                          source_commit=os.getenv("GITHUB_SHA"),
                                          config=config, **pair))
    from market_sessions import coverage, market_phase, sessions_after
    if day <= RESEARCH_CUTOFF or market_phase(stamp) != (day, "close"):
        return

    archive = root / "observations"
    archive.mkdir(exist_ok=True)
    path = archive / f"{day}.json"
    if path.exists():
        return
    history = sorted(archive.glob("????-??-??.json"))
    previous = json.loads(history[-1].read_text(encoding="utf-8")) if history else None
    if previous and previous["asof"] >= day:
        raise ValueError("不能向已记录日期前补写前瞻观察")
    if previous and previous["config"] != config:
        raise ValueError("前瞻配置已变动，请启用单独的观察版本")
    gap = None
    if previous:
        gap = len(sessions_after(previous["asof"], day)) - 1
        if gap:
            # 缺少中间信号的时段，前瞻累计净值停止连乘。
            previous_for_return = None
        else:
            previous_for_return = previous
    else:
        previous_for_return = None
    current_pair = {}
    for name, item in pair.items():
        current = dict(item["current"])
        effective_target = proxy if current["target"] == "CASH" else current["target"]
        close = float(panel.at[day, effective_target])
        if not math.isfinite(close) or close <= 0:
            raise ValueError(f"{effective_target} 缺少目标收盘价")
        current["target_close"] = close
        current["forward_nav"] = 1.0
        if previous_for_return:
            prior = previous_for_return[name]
            prior_code = proxy if prior["target"] == "CASH" else prior["target"]
            yesterday, today = (float(panel.at[d, prior_code])
                                for d in (previous_for_return["asof"], day))
            if not all(math.isfinite(x) and x > 0 for x in (yesterday, today)):
                raise ValueError(f"{prior_code} 缺少可核对的复权收盘价")
            current["forward_nav"] = prior["forward_nav"] * today / yesterday
            if current["target"] != prior["target"]:
                current["forward_nav"] *= 1.0 - cost
        current_pair[name] = current
    segment_start = previous_for_return["segment_start"] if previous_for_return else day
    _atomic_json(path, dict(asof=day, recorded_at=stamp.isoformat(), config=config,
                            source_commit=os.getenv("GITHUB_SHA"),
                            previous_observation=previous["asof"] if previous else None,
                            coverage=coverage(RESEARCH_CUTOFF, day, [f.stem for f in history] + [day]),
                            missing_sessions=gap, segment_start=segment_start, **current_pair),
                 first_only=True)
