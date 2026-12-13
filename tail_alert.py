"""Independent intraday preview. Does not update Pages or the daily signal."""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd
import etf_backtest_long as engine
import online_data as od
import recent_rotations as rr
import notify

BJ = timezone(timedelta(hours=8))


def now():
    return datetime.now(BJ)


def wait_until(target):
    time.sleep(max(0, (target - now()).total_seconds()))


def fresh(quotes, codes, at):
    stamps = []
    for code in codes:
        q = quotes[code]
        stamp = datetime.strptime(q['date'] + q['time'].replace(':', ''), '%Y-%m-%d%H%M%S').replace(tzinfo=BJ)
        if not -5 <= (at-stamp).total_seconds() <= 120 or not q['px'] > 0:
            raise ValueError("行情时间或价格无效")
        stamps.append(stamp)
    return min(stamps)


def calculate(frame, today):
    pool, defense, _ = engine.read_pools()
    required = set(pool + [defense[0], '511010'])
    bars = frame.loc[pd.to_datetime(frame.date).dt.strftime('%Y-%m-%d') == today]
    if not required <= set(bars.loc[bars.close > 0, 'code']) or bars.code.duplicated().any():
        raise ValueError('当日行情不完整')
    # The report-only US benchmark is unnecessary here.
    with patch.object(od, "fetch_us_index", return_value=None):
        result = rr.recent_rotation_pnl(pool=pool, defensive=defense[0], live_df=frame, pivot=today)
    p = result.get('p3') or {}
    if not p.get('ok') or result.get('asof') != today or not p.get('hold'):
        raise ValueError('主口径未更新')
    if p['hold'] == 'CASH':
        return '511010 国债ETF'
    if p['hold'] not in required:
        raise ValueError('标的异常')
    return f"{p['hold']} {p['hold_name']}"


def preview():
    pool, defense, _ = engine.read_pools()
    codes = pool + [defense[0], '511010']
    stamps = []
    # Validate the exact quotes consumed by the production data loader.
    def checked(fetch):
        def wrap(requested):
            q = fetch(requested)
            stamps.append(fresh(q, codes, now()))
            return q
        return wrap
    with patch.object(od, 'sina_quotes_ex', checked(od.sina_quotes_ex)), \
         patch.object(od, 'tencent_quotes_ex', checked(od.tencent_quotes_ex)):
        data = od.fetch_online(codes, cache=False, live_quote=True)
    if not stamps or not data.get('live'):
        raise ValueError('未获得实时快照')
    return calculate(data['df'], now().date().isoformat()), min(stamps)


def main():
    target = now().replace(hour=14, minute=55, second=0, microsecond=0)
    if now().weekday() >= 5 or now() < target - timedelta(minutes=25):
        raise RuntimeError('不在尾盘任务时段')
    wait_until(target - timedelta(seconds=45))
    if now() >= target + timedelta(minutes=2):
        raise RuntimeError('已错过尾盘提醒窗口')
    try:
        holding, stamp = preview()
    except Exception as exc:
        raise RuntimeError('无可用当日信号，可能休市或数据异常，未发送') from exc
    wait_until(target)
    if now() >= target + timedelta(minutes=2) or (now()-stamp).total_seconds() > 120:
        raise RuntimeError('超时或报价过期，未发送')
    msg = (f'{target:%Y-%m-%d} 北京时间，最早报价 {stamp:%H:%M:%S}\n'
           f'策略目标持仓 {holding}\n盘中预览，收盘结果可能变化。请核对实际持仓。')
    if not os.environ.get('PUSHPLUS_TOKEN'):
        raise RuntimeError('缺少微信推送配置')
    response = json.loads(notify.send_pushplus(msg, 'ETF 轮动 · 尾盘预览'))
    if str(response.get('code')) != '200':
        raise RuntimeError('PushPlus 未受理，请检查渠道设置')
    print('PushPlus 已受理，最终送达以微信为准')


if __name__ == '__main__':
    main()
