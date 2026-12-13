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
import mail_format as mf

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
    return mf.operation_note(p)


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
        note, stamp = preview()
    except Exception as exc:
        raise RuntimeError('无可用当日信号，可能休市或数据异常，未发送') from exc
    wait_until(target)
    if now() >= target + timedelta(minutes=2) or (now()-stamp).total_seconds() > 120:
        raise RuntimeError('超时或报价过期，未发送')
    title, _ = mf.headline(note)
    text = mf.render_text(note, target, stamp) + '\n'
    html = mf.render_html(note, target, stamp)
    deliver(text, html, title)


def deliver(text, html=None, title=''):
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
        # 标题就是通知栏最显眼的一行：放「要不要换仓 + 换完持有哪只」。
        mail["Subject"] = "ETF轮动 " + (title or "尾盘预览")
        mail.set_content(text)                    # 纯文本兜底（不支持 HTML 的客户端）
        if html:
            mail.add_alternative(html, subtype="html")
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
    response = json.loads(notify.send_pushplus(text, 'ETF轮动 ' + (title or '尾盘预览')))
    if str(response.get('code')) != '200':
        raise RuntimeError('PushPlus 未受理，请检查渠道设置')
    print('PushPlus 已受理，最终送达以微信为准')


if __name__ == '__main__':
    main()
