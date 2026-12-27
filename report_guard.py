"""Input and publication gates for the online daily report, outside the trading engine."""
import json
import time
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd

from market_sessions import market_phase, sessions_after


class Unverified(ValueError):
    pass


def validate_feed(res, pool, now, window):
    day, phase = market_phase(now)
    live = phase == "preview"
    if res.get("df") is None or bool(res.get("live")) != live:
        raise Unverified(f"{day} 行情不可用或盘中/收盘状态不符")
    frame = res["df"][["date", "code", "close"]].copy()
    frame["date"] = pd.to_datetime(frame.date, errors="coerce")
    frame["close"] = pd.to_numeric(frame.close, errors="coerce")
    end = pd.Timestamp(day)
    groups = {code: group for code, group in frame.groupby("code")}
    failed, skipped = [], []
    for code, _, role in pool:
        g = groups.get(code)
        need = max(window+1, 200 if role == "defensive" else 0)
        if (g is None or len(g) < need or g.date.isna().any() or g.date.max() != end
                or g.date.duplicated().any() or not np.isfinite(g.close).all()
                or (g.close <= 0).any()
                or ("aligned" in res and code not in res["aligned"])):
            (skipped if role == "watch" else failed).append(code)
    if failed:
        raise Unverified(f"{day} 核心行情缺失、滞后或无效 " + "、".join(failed))
    good = {c for c, _, _ in pool} - set(skipped)
    notes = list(res.get("info", []))
    if skipped:
        notes.append("[WATCH] ⚠ 观察行情未通过校验，已单独跳过 " + "、".join(skipped))
    return dict(res, df=frame[frame.code.isin(good)], lastdate=day, phase=phase,
                info=notes, skipped=skipped, ok=f"{len(good)}/{len(pool)}")


def check_panel(panel, required, hist_end, day):
    """Check the actual post-splice input, including whole missing trading days."""
    if panel.empty or not panel.index.is_unique or panel.index[-1] != pd.Timestamp(day):
        raise Unverified(f"复权行情未能拼接到 {day}")
    start = hist_end.date().isoformat()
    expected = [start, *sessions_after(start, day)]
    data = panel.loc[start:, sorted(set(required) & set(panel.columns))]
    if data.index.strftime("%Y-%m-%d").tolist() != expected:
        raise Unverified("复权拼接区间与独立交易日历不一致")
    bad = set(required) - set(data.columns)
    bad.update(data.columns[~(np.isfinite(data) & (data > 0)).all()])
    if bad:
        raise Unverified("核心复权拼接不完整 " + "、".join(sorted(bad)))


def fetch_checked(fetch, pool, now, window, preflight):
    for attempt in range(2):
        try:
            res = validate_feed(fetch(), pool, now(), window)
            preflight(res["df"], res["lastdate"])
            return res
        except Exception as exc:
            if attempt:
                if isinstance(exc, Unverified):
                    raise
                raise Unverified("行情重试失败，请检查运行记录") from exc
            print(f"[行情] 复核失败，重试一次 {exc}")
            time.sleep(2)


def blocked(out, state, reason, refresh_id, stamp):
    """Preserve the last report and state. Never turn a failure into a sell signal."""
    from a40_observation import _atomic_json
    page, path = Path(out), Path(state)
    prior = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    asof = prior.get("asof", "暂无")
    target = prior.get("hold_default")
    if target == "CASH":
        target = prior.get("cash_proxy")
    # Provider exceptions may contain URLs or local filesystem details.
    if not isinstance(reason, str) or len(reason) > 180 or any(c in reason for c in ("/", "\\", "\n", "\r", "<", "://")):
        reason = "请查看本次运行记录。"
    text = (f"⚠ {stamp:%Y-%m-%d %H:%M} 北京时间 · 本次校验未通过，未生成换仓指令。"
            f"上次正式记录 {asof} {target or ''}。下方为旧页面，可能含盘中预览。{reason}")
    if page.exists():
        import re
        content = page.read_text(encoding="utf8")
        banner = ('<aside id="data-blocked" role="alert" style="padding:16px;background:#fff1cf;'
                  'color:#7a2600;font-weight:bold">' + escape(text) + '</aside>')
        content = re.sub(r'<aside id="data-blocked".*?</aside>', '', content, flags=re.S)
        content = re.sub(r'<body[^>]*>', lambda m: m[0] + banner, content, count=1)
        page.write_text(content, encoding="utf8", newline="\n")
    path.parent.mkdir(exist_ok=True, parents=True)
    _atomic_json(path.with_name("refresh.json"), dict(id=refresh_id, day=asof, blocked=True,
                 mode="已暂停更新", message=text, targets=None, history=None))
    print("::warning::" + text)


def record_preview(root, day, phase, hold, times, required):
    """Compare only actual 14:55 snapshots. Never invent missing preview observations."""
    from a40_observation import _atomic_json
    path = Path(root) / "preview_compare" / (day + ".json")
    if phase == "preview":
        if not all(times.get(c, "").startswith("1455") for c in required):
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_json(path, dict(asof=day, preview=hold, times={c: times[c] for c in sorted(required)}),
                     first_only=True)
    elif phase == "close" and path.exists():
        row = json.loads(path.read_text(encoding="utf8"))
        if "close" not in row:
            row.update(close=hold, changed=hold != row["preview"])
            _atomic_json(path, row)
