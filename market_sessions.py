"""SSE session dates, independent of provider quotes. Refresh annually from
https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml
https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20261224_10842072.shtml
"""
from datetime import date, timedelta

CLOSED = {
    2026: ((101, 103), (215, 223), (404, 406), (501, 505), (619, 621),
           (925, 927), (1001, 1007)),
    2027: ((101, 103), (205, 213), (403, 405), (501, 505), (609, 609),
           (915, 915), (1001, 1007)),
}


def is_session(d):
    if d.year not in CLOSED:
        raise ValueError(f"请先更新 {d.year} 年交易日历")
    return d.weekday() < 5 and not any(
        lo <= d.month * 100 + d.day <= hi for lo, hi in CLOSED[d.year])


def sessions_after(previous, through):
    """ISO dates in (previous, through]."""
    d, end = date.fromisoformat(previous), date.fromisoformat(through)
    days = []
    while d < end:
        d += timedelta(days=1)
        if is_session(d):
            days.append(d.isoformat())
    return days


def market_phase(stamp):
    day = stamp.date()
    hm = stamp.hour * 100 + stamp.minute
    if is_session(day) and hm >= 925:
        return day.isoformat(), "preview" if hm < 1506 else "close"
    day -= timedelta(days=1)
    while not is_session(day):
        day -= timedelta(days=1)
    return day.isoformat(), "replay"


def coverage(cutoff, day, recorded):
    expected = sessions_after(cutoff, day)
    seen = set(recorded)
    missing = [s for s in expected if s not in seen]
    return dict(expected=len(expected), actual=len(expected)-len(missing),
                missing=missing, reason="无核验收盘记录，原因未确认" if missing else "",
                kind="verified_close", backfilled=False)
