"""Read-only consumer of report signals. Freeze one forecast per verified close."""
import json
from datetime import date, timedelta
from pathlib import Path

from a40_observation import _atomic_json
from market_sessions import is_session, market_phase, sessions_after


def close_note(root, phase, stamp, day, p3):
    if phase == "preview":
        return "盘中试算，收盘后再核对。"
    if phase != "close" or market_phase(stamp) != (day, "close"):
        return "非当日完整收盘，不新增记录。"
    v = p3.get("next_position") or {}
    actual = p3.get("hold")
    if not (p3.get("ok") and actual and actual == v.get("today")
            == (p3.get("decision") or {}).get("target") and v.get("asof") == day
            and v.get("target") and sessions_after(day, v["day"]) == [v["day"]]):
        return "本次信号未通过校验，暂不记录。"
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / (day + ".json")
    prior = date.fromisoformat(day) - timedelta(days=1)
    while not is_session(prior):
        prior -= timedelta(days=1)
    prev = root / (prior.isoformat() + ".json")
    row = dict(asof=day, day=v["day"], today=actual, target=v["target"],
               proxy=v["proxy"], recorded_at=stamp.isoformat(), method="flat-v1",
               comparison=None)
    if prev.exists():
        old = json.loads(prev.read_text(encoding="utf-8"))
        if (old.get("day") == day and old.get("asof") == prior.isoformat()
                and old.get("method") == row["method"] and old.get("target")):
            row["comparison"] = dict(asof=old["asof"], expected=old["target"],
                                     actual=actual, matched=old["target"] == actual)
    _atomic_json(path, row, first_only=True)
    saved = json.loads(path.read_text(encoding="utf-8"))
    if any(saved.get(k) != row[k] for k in ("asof", "day", "today", "target", "method")):
        return "同日重算与首份记录不同，已保留首次预演。"
    result = saved["comparison"]
    if not result:
        return "本次收盘预演已记录，暂无上一交易日预演可核对。"
    def display(code):
        return saved["proxy"] if code == "CASH" else code
    status = "一致" if result["matched"] else "不同"
    return (f"上次预演 {display(result['expected'])} · 今日正式 {display(actual)}"
            f" · {status}。本次收盘预演已记录。")
