"""Read-only strategy comparison. Each shadow gets its own state and engine run."""
import json
import math
import os
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path

from a40_observation import _atomic_json
from market_sessions import coverage, market_phase, sessions_after, is_session
from datetime import date

VERSIONS = ("BASE", "N1", "M1", "A40")
CUTOFF = "2026-12-25"
CST = timezone(timedelta(hours=8))


def early_exit(panel, version):
    """Frozen N1/M1 rules from the research replay. No shared/global trading state."""
    if version not in ("N1", "M1"):
        raise ValueError(version)
    avg = panel.rolling(20).mean()
    roc = panel.pct_change(20, fill_method=None) * 100
    lock, eligible, lag = None, False, 0

    def decide(i, state, head, held, target, reason, entry, weak, dip):
        nonlocal lock, eligible, lag
        normal = (state == "ROT" and target == head and target != "CASH"
                  and not weak and not dip and "抄底" not in reason and "低吸" not in reason)
        if lock and (head != lock or state != "ROT"):
            lock = None
        if normal and lock == target:
            return "CASH", "提前退出后等待头名或状态改变", False
        if held != target:
            eligible, lag = normal, 0
        below = normal and panel[target].iat[i] / avg[target].iat[i] - 1 < 0
        lag = lag + 1 if below else 0
        if normal and eligible and held == target and lag:
            if (version == "N1" and roc[target].iat[i] < 1) or (version == "M1" and lag >= 3):
                lock, eligible = target, False
                return "CASH", version + " 提前退出", panel[target].iat[i] / entry - 1 <= -.03
        return target, reason, False

    return decide


def signals(panel, dates, start, end, pool, defensive, settings, base, a40, day, table=None):
    import etf_backtest_long as bl
    runs = {"BASE": base, "A40": a40}
    for name in ("N1", "M1"):
        runs[name] = bl.backtest(panel, dates, start, end, pool, defensive,
                                 observation_exit=early_exit(panel, name), sig_list=table, **settings)
    targets = {k: runs[k]["decisions"][day]["target"] for k in VERSIONS}
    if any(t not in [*pool, defensive, "CASH"] for t in targets.values()):
        raise ValueError("未知持仓")
    history = {}
    calendar = list(base["decisions"])
    for k in VERSIONS:
        decisions = runs[k]["decisions"]
        if list(decisions) != calendar or calendar[-1] != day:
            raise ValueError("四版回测日期不一致")
        peak = dd = deep = 0
        for item in decisions.values():
            nav = float(item["nav_at_close"])
            if not math.isfinite(nav) or nav <= 0:
                raise ValueError("无效净值")
            peak = max(peak, nav)
            fall = 1 - nav / peak
            dd = max(dd, fall)
            deep += int(fall >= .10)
        history[k] = dict(nav=nav, dd=dd, deep=deep)
    return targets, history


def advance(day, targets, prices, config, last=None):
    """Mark yesterday's target to today's close, then debit today's switches."""
    if set(targets) != set(VERSIONS) or not prices.index.is_unique or not prices.index.is_monotonic_increasing:
        raise ValueError("信号或交易日不完整")
    if str(prices.index[-1].date()) != day:
        raise ValueError("行情日期不符")
    if last and (day <= last["asof"] or last["config"] != config):
        raise ValueError("日期或观察配置异常")
    if not is_session(date.fromisoformat(day)):
        raise ValueError("非交易日")
    gap = len(sessions_after(last["asof"], day)) - 1 if last else 0
    prior = None if gap else last
    row = dict(asof=day, config=config, targets=targets, previous=last and last["asof"],
               start=prior["start"] if prior else day, gap=gap, stats={}, pairs={},
               sessions=prior["sessions"] + 1 if prior else 1)

    def price(d, code):
        value = float(prices.at[d, config["proxy"] if code == "CASH" else code])
        if not math.isfinite(value) or value <= 0:
            raise ValueError("无有效复权收盘价 " + code)
        return value

    for k, code in targets.items():
        current = dict(nav=1., peak=1., drawdown=0., close=price(day, code), switches=0)
        if prior:
            prev = prior["stats"][k]
            old = prior["targets"][k]
            nav = prev["nav"] * price(day, old) / price(prior["asof"], old)
            if old != code:
                nav *= 1 - config["cost"]
            peak = max(nav, prev["peak"])
            current.update(nav=nav, peak=peak, drawdown=max(prev["drawdown"], 1 - nav / peak),
                           switches=prev["switches"] + int(old != code))
        row["stats"][k] = current

    for a, b in combinations(VERSIONS, 2):
        key = a + "-" + b
        same = targets[a] == targets[b]
        pair = dict(status="same" if same else "inherited", closed=0, wins=0, ties=0)
        if prior:
            pair = prior["pairs"][key].copy()
            if pair["status"] == "same" and not same:
                pair.update(status="open", since=day,
                            initial=prior["stats"][b]["nav"] / prior["stats"][a]["nav"])
            elif pair["status"] != "same" and same:
                if pair["status"] == "open":
                    delta = row["stats"][b]["nav"] / row["stats"][a]["nav"] / pair.pop("initial") - 1
                    pair.pop("since")
                    pair["closed"] += 1
                    pair["wins"] += int(delta > 1e-10)
                    pair["ties"] += int(abs(delta) <= 1e-10)
                pair["status"] = "same"
        row["pairs"][key] = pair
    return row


def archive(root, day, panel, targets, settings, pool, defensive, start):
    stamp = datetime.now(CST)
    if day <= CUTOFF or market_phase(stamp) != (day, "close"):
        raise ValueError("仅记录当日正式收盘")
    directory = Path(root) / "four"
    directory.mkdir(exist_ok=True, parents=True)
    cfg = dict(version=1, proxy=settings["cash_proxy"], cost=settings["buy"] + settings["sell"],
               settings=settings, pool=sorted(pool), defensive=defensive, base_date=start)
    files = sorted(directory.glob("????-??-??.json"))
    last = json.loads(files[-1].read_text(encoding="utf-8")) if files else None
    path = directory / (day + ".json")
    # Recompute against the same previous day even for duplicate refreshes.
    # Corrections to either side of a return must not silently change the frozen series.
    duplicate = bool(last and day == last["asof"])
    prior = last
    if duplicate:
        prior = json.loads(files[-2].read_text(encoding="utf-8")) if len(files)>1 else None
    row = advance(day, targets, panel, cfg, prior)
    if not duplicate:
        row["coverage"] = coverage(CUTOFF, day, [f.stem for f in files] + [day])
        row.update(recorded_at=stamp.isoformat(), source_commit=os.getenv("GITHUB_SHA"))
        _atomic_json(path, row, first_only=True)
    saved = json.loads(path.read_text(encoding="utf-8"))
    fields = ("asof", "previous", "config", "targets", "stats", "start", "sessions", "gap", "pairs")
    if any(saved[k] != row[k] for k in fields):
        raise ValueError("与首次收盘归档不同，保留原记录")
    return saved



def render(data, output):
    """Static HTML works offline. Never present a preview as a settled return."""
    from html import escape
    root = Path(output) if output else None
    files = sorted((root / "four").glob("????-??-??.json")) if root else []
    row = json.loads(files[-1].read_text(encoding="utf-8")) if files else None
    snapshot = row
    if not row and root and (root / "four_reference.json").exists():
        snapshot = json.loads((root / "four_reference.json").read_text(encoding="utf-8"))
    targets = data.get("four_targets")
    preview = bool(targets and data.get("preview"))
    day = data.get("day")
    if preview:
        stamp = day + " · 盘中预览，未归档"
    elif targets:
        stamp = day + (" · 历史复算，未计入前瞻" if data.get("replay") else " · 收盘归档")
    elif snapshot:
        targets = snapshot["targets"]
        stamp = snapshot["asof"] + (" · 收盘归档" if row else " · 历史复算，未计入前瞻")
    else:
        stamp = "等待首次收盘记录"
    if targets and (data.get("four_targets") or snapshot["asof"] == day) and targets["BASE"] != data.get("hold"):
        return '<section id="four-forward">四版前瞻 · 与正式持仓不符，暂停比较</section>'
    proxy = row["config"]["proxy"] if row else "511010"
    def label(code):
        code = proxy if code == "CASH" else code
        return escape(code + " " + data["names"].get(code, "国债ETF" if code == proxy else ""))
    titles = dict(BASE="正式版", N1="N1", M1="M1", A40="A40")
    tiles = []
    for k in VERSIONS:
        diff = targets and targets[k] != targets["BASE"]
        tag = "正式基准" if k == "BASE" else ("目标不同" if diff else "目标相同")
        position = label(targets[k]) if targets else "待记录"
        stats = row and row["stats"][k]
        nav = f'{stats["nav"]:.4f}' if stats else "—"
        dd = f'{stats["drawdown"]:.2%}' if stats else "—"
        extra = "累计收益" if k == "BASE" else "较正式版"
        value = "—"
        note = "等待起算"
        if row:
            value = (f'{stats["nav"]-1:+.2%}' if k == "BASE" else
                     f'{100*(stats["nav"]-row["stats"]["BASE"]["nav"]):+.2f} 个百分点')
            note = f'换仓 {stats["switches"]} 次'
            if k != "BASE":
                pair = row["pairs"]["BASE-" + k]
                n = pair["closed"]
                status = {"same":"", "inherited":" · 起始分歧不计", "open":" · 另有进行中"}[pair["status"]]
                note = (f'已结 {n} 次 · 胜 {pair["wins"]} · 平 {pair["ties"]}' if n else "暂无已结分歧") + status
        if not stats:
            tiles.append(f'<div class="fv-item{" fv-alt" if diff else ""}"><div class="fv-top">'
                         f'<strong>{titles[k]}</strong><span>{tag if targets else "待记录"}</span></div>'
                         f'<div class="fv-code">{position}</div></div>')
            continue
        tiles.append(f'<div class="fv-item{" fv-alt" if diff else ""}"><div class="fv-top">'
                     f'<strong>{titles[k]}</strong><span>{tag if targets else "待记录"}</span></div>'
                     f'<div class="fv-code">{position}</div><div class="fv-num">{nav}</div>'
                     f'<div>最大回撤 {dd}</div><div>{extra} {value}</div><small>{note}</small></div>')
    info = "上线后首次有效收盘统一起算，初值 1.0000。请在交易日收盘后手动刷新日报。"
    if row:
        info = f'净值区间 {row["start"]} 至 {row["asof"]} · {row["sessions"]} 次收盘记录'
        if row["previous"] and row["start"] == row["asof"]:
            info += f' · 缺 {row["gap"]} 个交易日，已重新起算'
    if row and row.get("coverage"):
        audit = row["coverage"]
        info += f' · 前瞻实记 {audit["actual"]}/{audit["expected"]} 日'
        if audit["missing"]:
            info += " · 未归档 " + escape("、".join(audit["missing"])) + "（原因未确认，未补录）"
    if data.get("four_error"):
        info += " · 本次核验未通过，请检查行情和归档，仅展示已有记录"
    elif not preview and row and day != row["asof"]:
        info += " · 本期未更新，仅展示上次归档"
    different = [k for k in VERSIONS[1:] if targets and targets[k] != targets["BASE"]]
    summary = ("、".join(different)+" 与正式版目标不同" if different else "四版目标一致") if targets else "等待信号"
    if preview and row:
        info += " · 仅目标为盘中数据，净值和胜负沿用上次收盘"
    tip = ("净值、最大回撤及分歧统计等待首次收盘归档。" if not row else
           "大号数字为前瞻净值，差值按同一起点的累计收益计算。")
    hist = data.get("history")
    def grid(headers, rows):
        def line(cells):
            return '<div class="fv-line">' + ''.join('<span>'+escape(str(c))+'</span>' for c in cells) + '</div>'
        return '<div class="fv-table">'+line(headers)+''.join(line(r) for r in rows)+'</div>'
    past = "本期历史复算不可用"
    if hist:
        past = '<small>2020-01-01 至 '+escape(day)+(' · 含盘中估算' if preview else '')+'</small>'
        past += grid(["版本","净值","最大回撤","深回撤天数"],
                     [[titles[k], f'{hist[k]["nav"]:.2f}倍', f'{hist[k]["dd"]:.2%}', hist[k]["deep"]] for k in VERSIONS])
    forward = []
    events = []
    for k in VERSIONS:
        s = row and row["stats"][k]
        delta = "基准" if k=="BASE" else (f'{100*(s["nav"]-row["stats"]["BASE"]["nav"]):+.2f}' if s else "—")
        forward.append([titles[k], f'{s["nav"]-1:+.2%}' if s else "—", f'{s["drawdown"]:.2%}' if s else "—", delta])
        if k!="BASE":
            pair = row and row["pairs"]["BASE-"+k]
            n = pair["closed"] if pair else 0
            wins = pair["wins"] if pair else 0
            events.append([k,n,wins,f'{wins/n:.1%}' if n else '—'])
    return Path(__file__).with_name("four_card.html").read_text(encoding="utf-8").replace(
        "__STAMP__", escape(stamp)).replace("__PAST__",past).replace(
        "__FORWARD__", grid(["版本","累计收益","最大回撤","超额(pp)"], forward)).replace(
        "__EVENTS__",grid(["版本","已结束","获胜","胜率"],events)).replace("__TIP__", tip).replace("__SUMMARY__", summary).replace("__INFO__", escape(info)).replace("__TILES__", "".join(tiles))
