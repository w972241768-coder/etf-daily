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
    if p['hold'] not in required | {'CASH'}:
        raise ValueError('标的异常')
    return operation_note(p)


def operation_note(p):
    def label(code, name):
        if code in ('CASH', '511010'):
            return '511010 国债ETF'
        return f"{code} {name or ''}".strip()

    old, new = p.get('prev_hold'), p['hold']
    before = label(old, p.get('prev_hold_name')) if old else '待核对'
    after = label(new, p.get('hold_name'))
    if not old:
        action = '先核对持仓'
        steps = ['缺少前一交易日记录，请先核对日报和账户，暂不按邮件换仓。']
    elif before.split()[0] == after.split()[0]:
        action = '继续持有'
        steps = [f'若已持有 {after}，今日无需换仓或重复买入。']
    else:
        action = '换仓'
        steps = [f'若账户与昨日策略一致，先卖出 {before}。',
                 f'确认成交后，再按原计划买入 {after}。']
    lines = [f'【今日操作】{action}', *steps, '',
             f'上一交易日策略持仓  {before}', f'今日目标持仓  {after}']
    if p.get('dip5_active'):
        lines.append(f"低吸持仓第 {p['dip5_day']} 天，计划持有 {p['dip5_hold_n']} 天，可提前退出。")
    elif p.get('weak_active'):
        lines.append('当前由弱势抄底规则持有。')
    elif new == 'CASH':
        lines.append('防守期间持有国债ETF。')
        if p.get('cash_reason'):
            lines.append(str(p['cash_reason']))
    trade = next((x for x in p.get('rows', []) if x.get('open') and x.get('to') == new), None)
    if trade and trade.get('reason'):
        reason = trade['reason'].replace('pp', '个百分点').replace(' -> ', '，')
        if reason.count('(') == reason.count(')') + 1:
            reason += ')'
        lines.append(f"本次建仓依据（{trade['date']}）  {reason}")
    lines.extend(['', '若已调至目标仓位，请勿重复下单。若实际持仓与策略不符，请先核对成交记录。',
                  '盘中预览，收盘结果可能变化。'])
    return chr(10).join(lines)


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
    msg = f'{target:%Y-%m-%d} 北京时间，最早报价 {stamp:%H:%M:%S}\n\n{holding}\n'
    deliver(msg)


def deliver(msg):
    account = os.getenv("ETF_QQ_ADDRESS", "").strip()
    auth = os.getenv("ETF_QQ_SMTP_AUTH", "").strip()
    if account or auth:
        import smtplib
        import ssl
        import re
        from email.message import EmailMessage
        if not auth or not re.fullmatch(r"[0-9]+@qq\.com", account):
            raise RuntimeError("QQ 邮箱配置不完整")
        mail = EmailMessage()
        mail["From"] = mail["To"] = account
        mail["Subject"] = "ETF 轮动 · 尾盘预览" + next(("｜" + a for a in ("继续持有", "换仓", "先核对持仓") if "【今日操作】" + a in msg), "")
        mail.set_content(msg)
        try:
            with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=15,
                                  context=ssl.create_default_context()) as smtp:
                smtp.login(account, auth)
                smtp.send_message(mail)
        except (OSError, smtplib.SMTPException):
            raise RuntimeError("QQ 邮箱提交失败，请核对授权状态和网络") from None
        print("QQ 邮件已提交，收件以邮箱为准")
        return
    if not os.environ.get("PUSHPLUS_TOKEN"):
        raise RuntimeError("未设置提醒渠道")
    response = json.loads(notify.send_pushplus(msg, 'ETF 轮动 · 尾盘预览'))
    if str(response.get('code')) != '200':
        raise RuntimeError('PushPlus 未受理，请检查渠道设置')
    print('PushPlus 已受理，最终送达以微信为准')


if __name__ == '__main__':
    main()
