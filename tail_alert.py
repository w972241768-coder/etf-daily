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
        result = rr.recent_rotation_pnl(pool=pool, defensive=defense[0], live_df=frame, pivot=today, required_codes=required)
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


# 尾盘窗口（北京时间）：
#   14:40 起允许任务启动（外部定时器在这个区间每 5 分钟触发一次）
#   14:54:15 之后取实时行情，14:55 发出
#   14:59 之后作废，避免用一个偏离收盘太远的信号让人下单
WINDOW_START = (14, 40)
FRESH_FROM = (14, 54, 15)
TARGET = (14, 55)
DEADLINE = (14, 59)


def _at(ref, hm, sec=0):
    """把 ref 那一天的时刻换成 hm。

    ⚠️ ref 必须是 datetime（date 的 replace 不接受 hour/minute）。
    """
    return ref.replace(hour=hm[0], minute=hm[1], second=(hm[2] if len(hm) > 2 else sec),
                       microsecond=0)


def already_sent():
    """当天是否已有一次成功的推送。

    GitHub 的 schedule 不可靠，所以窗口内会被触发多次（外部定时器 + 自带 cron）。
    这里查本 workflow 今天更早的成功运行：有就跳过，避免一天发四封一样的邮件。

    只认「比本次运行更早」的成功记录 —— 本次自己还没结束，不会被算进去。
    查询失败时返回 False（宁可多发一封，也不整天不吭声）。
    """
    import urllib.request
    repo = os.getenv('GITHUB_REPOSITORY')
    token = os.getenv('GITHUB_TOKEN')
    me = os.getenv('GITHUB_RUN_ID')
    if not (repo and token and me):
        return False                       # 本地手动运行：不做去重
    # ⚠️ 用 FRESH_FROM（14:54:15）而不是 WINDOW_START（14:40）作为分界：
    #    14:40~14:54:15 之间的触发会「早到退出」，那也是 success，
    #    若按 14:40 算，14:55 那次会把它们误判成「今天已发」而跳过，整天一封都发不出。
    #    只有 14:54:15 之后启动的运行才可能真的发过信。
    ref = now()
    window_start = _at(ref, FRESH_FROM)
    branch = os.getenv('GITHUB_REF_NAME') or 'main'
    url = (f'https://api.github.com/repos/{repo}/actions/workflows/tail-alert.yml'
           f'/runs?status=success&branch={branch}&per_page=30')
    req = urllib.request.Request(url, headers={
        'Authorization': f'Bearer {token}',
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28'})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            runs = json.load(r).get('workflow_runs', [])
    except Exception as exc:               # noqa: BLE001
        print(f'[tail] 去重查询失败（{type(exc).__name__}），继续发送')
        return False
    for run in runs:
        if str(run.get('id')) == str(me):
            continue
        created = run.get('created_at') or ''
        try:
            ts = datetime.strptime(created, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if ts.astimezone(BJ) >= window_start and int(run.get('id', 0)) < int(me):
            print(f'[tail] 今天 {ts.astimezone(BJ):%H:%M} 的运行 {run.get("id")} 已发送，本次跳过')
            return True
    return False


def main():
    ref = now()
    start = _at(ref, WINDOW_START)
    fresh_at = _at(ref, FRESH_FROM)
    target = _at(ref, TARGET)
    deadline = _at(ref, DEADLINE)
    if now().weekday() >= 5 or not start <= now() < deadline:
        # 窗口外是常态（外部定时器/自带 cron 都可能在窗口边缘多触发一次），
        # 不是故障，安静退出即可，别把 Actions 刷成红色。
        print(f'[tail] {now():%H:%M} 不在 14:40~14:59 窗口内，跳过')
        return
    if already_sent():
        return
    if now() < fresh_at:
        # ⚠️ 不能在这里「等到 14:54:15 再发」：窗口内会有 14:40/14:45/14:50 多次触发，
        #    它们会一起等到 14:55 同时发信，already_sent() 那时还没看到成功记录，去重失效。
        #    早到的直接退出，只让 14:54:15 之后的触发干活。
        print(f'[tail] {now():%H:%M:%S} 早于 14:54:15，等下一轮触发')
        return
    try:
        note, stamp = preview()
    except Exception as exc:
        raise RuntimeError('无可用当日信号，可能休市或数据异常，未发送') from exc
    if now() < target:
        wait_until(target)                 # 保持 14:55 这个发送时点不变
    if now() >= deadline or (now() - stamp).total_seconds() > 120:
        raise RuntimeError('超时或报价过期，未发送')
    # 等待期间可能已有另一条触发先发出去了，发信前再确认一次
    if already_sent():
        return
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
        # 标题就是通知栏最显眼的一行，尽量短：【换】518880 黄金ETF
        mail["Subject"] = title or "ETF轮动 尾盘预览"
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
    response = json.loads(notify.send_pushplus(text, title or 'ETF轮动 尾盘预览'))
    if str(response.get('code')) != '200':
        raise RuntimeError('PushPlus 未受理，请检查渠道设置')
    print('PushPlus 已受理，最终送达以微信为准')


if __name__ == '__main__':
    main()
