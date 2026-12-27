"""Offline history builder only. Keep the online adjustment path independent."""
import math
import pandas as pd
STEP_TOL = 0.005
MIN_STEP = 1e-06
STEPS_PER_YEAR = 5

def plausible(steps, bars: int=252, diff=None, tol: float=STEP_TOL) -> bool:
    if steps is None:
        return False
    limit = max(3, int(math.ceil(bars / 244.0 * STEPS_PER_YEAR)) + 1)
    if len(steps) > limit:
        return False
    if diff is not None and len(diff):
        try:
            uniq = len(set((int(round(float(v) / tol)) for v in diff)))
        except (TypeError, ValueError):
            return False
        if uniq > limit + 2:
            return False
    return True

def steps_from_raw_qfq(dates, raw, qfq, tol: float=STEP_TOL):
    df = pd.DataFrame({'d': pd.to_datetime(list(dates)), 'raw': pd.Series(list(raw), dtype=float).values, 'q': pd.Series(list(qfq), dtype=float).values}).dropna()
    if len(df) < 2:
        return []
    df = df.sort_values('d').reset_index(drop=True)
    diff = (df['raw'] - df['q']).round(6)
    out, prev = ([], None)
    for i in range(len(df)):
        cur = float(diff.iloc[i])
        if prev is not None and prev - cur > tol:
            out.append((pd.Timestamp(df['d'].iloc[i]), round(prev - cur, 6)))
        prev = cur
    return out

def compare_with_table(steps, table, tol: float=0.002, day_tol: int=10):
    used = set()
    new, ok = ([], [])
    for d, D in steps:
        hit = None
        for i, (ds, Ds) in enumerate(table):
            if i in used:
                continue
            if abs((pd.Timestamp(ds) - pd.Timestamp(d)).days) <= day_tol and abs(Ds - D) <= max(tol, 0.02 * Ds):
                hit = i
                break
        if hit is None:
            new.append((d, D))
        else:
            used.add(hit)
            ok.append((d, D))
    miss = [(pd.Timestamp(ds), Ds) for i, (ds, Ds) in enumerate(table) if i not in used]
    return dict(new=new, miss=miss, ok=ok)

def fmt_snippet(code, steps):
    if not steps:
        return f'    "{code}": [],'
    norm = sorted(((pd.Timestamp(d), float(D)) for d, D in steps), key=lambda x: x[0])
    items = [f'("{d:%Y-%m-%d}", {D:g})' for d, D in norm]
    lines, cur = ([], '    ')
    for it in items:
        piece = it + ', '
        if len(cur) + len(piece) > 84:
            lines.append(cur.rstrip())
            cur = '     '
        cur += piece
    lines.append(cur.rstrip().rstrip(','))
    return f'    "{code}": [' + '\n'.join(lines).lstrip() + '],'
