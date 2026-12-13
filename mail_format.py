# -*- coding: utf-8 -*-
"""尾盘提醒邮件的排版：结构化操作建议 → 纯文本 / HTML。

单独成模块的原因：
  · tail_alert 顶部要导入 pandas 和回测引擎，排版逻辑没必要跟着一起加载；
  · 预览脚本（.github/workflows 里的临时分支）可以只导入本模块，零依赖跑通。

颜色约定按 A 股习惯：买入红、卖出绿。
"""
from html import escape as esc

SITE = "https://w972241768-coder.github.io/etf-daily/"

RED = '#c62828'
GREEN = '#2e7d32'
INK = '#1f2328'
MUTED = '#6b7280'
FAINT = '#8a8f98'
FONT = ("-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC',"
        "'Microsoft YaHei',sans-serif")


def label(code, name):
    if code in ('CASH', '511010'):
        return '511010 国债ETF'
    return f"{code} {name or ''}".strip()


def operation_note(p):
    """把 p3 结果整理成结构化操作建议，文本版和 HTML 版共用同一份数据。

    返回 dict：
      action   继续持有 / 换仓 / 先核对持仓
      steps    [(kind, text)]，kind ∈ sell / buy / hold / note
      before   上一交易日策略持仓
      after    今日目标持仓
      extras   低吸天数、弱势抄底、防守原因等补充说明
      reason   本次建仓依据；reason_date 对应日期
    """
    old, new = p.get('prev_hold'), p['hold']
    before = label(old, p.get('prev_hold_name')) if old else '待核对'
    after = label(new, p.get('hold_name'))
    steps = []
    if not old:
        action = '先核对持仓'
        steps.append(('note', '缺少前一交易日记录，请先核对日报和账户，暂不按邮件换仓。'))
    elif before.split()[0] == after.split()[0]:
        action = '继续持有'
        steps.append(('hold', f'若已持有 {after}，今日无需换仓或重复买入。'))
    else:
        action = '换仓'
        steps.append(('sell', f'若账户与昨日策略一致，先卖出 {before}。'))
        steps.append(('buy', f'确认成交后，再按原计划买入 {after}。'))
    extras = []
    if p.get('dip5_active'):
        extras.append(f"低吸持仓第 {p['dip5_day']} 天，计划持有 {p['dip5_hold_n']} 天，可提前退出。")
    elif p.get('weak_active'):
        extras.append('当前由弱势抄底规则持有。')
    elif new == 'CASH':
        extras.append('防守期间持有国债ETF。')
        if p.get('cash_reason'):
            extras.append(str(p['cash_reason']))
    reason, reason_date = None, None
    trade = next((x for x in p.get('rows', []) if x.get('open') and x.get('to') == new), None)
    if trade and trade.get('reason'):
        reason = trade['reason'].replace('pp', '个百分点').replace(' -> ', '，')
        if reason.count('(') == reason.count(')') + 1:
            reason += ')'
        reason_date = trade['date']
    return dict(action=action, steps=steps, before=before, after=after,
                extras=extras, reason=reason, reason_date=reason_date)


def headline(n):
    """通知栏只显示「标题 + 正文前两行」，最要紧的信息必须放在这两处。

    标题放：要不要换仓 + 换完持有什么（或继续持有什么）。
    正文首行放：从哪只换到哪只（或继续持有哪只），不带日期时间。
    """
    if n['action'] == '换仓':
        return f"【换仓】买 {n['after']}", f"卖出 {n['before']} → 买入 {n['after']}"
    if n['action'] == '继续持有':
        return f"【持有】{n['after']}", f"继续持有 {n['after']}，今日无需换仓"
    return "【核对】持仓待确认", "缺少上一交易日记录，请先核对账户，暂不换仓"


def render_text(n, day=None, stamp=None):
    """纯文本版。通知栏通常只截前两行，所以第 1 行放结论、第 2 行放补充状态。"""
    _, lead = headline(n)
    lines = [lead]
    if n['extras']:
        lines.append(n['extras'][0])
    lines.extend(['', *(t for _, t in n['steps']), '',
                  f"上一交易日策略持仓  {n['before']}"])
    if n['reason']:
        lines.append(f"本次建仓依据（{n['reason_date']}）  {n['reason']}")
    lines.extend(['', '若已调至目标仓位，请勿重复下单。若实际持仓与策略不符，请先核对成交记录。',
                  '盘中预览，收盘结果可能变化。'])
    if day:
        lines.append(f"{day:%Y-%m-%d} 北京时间" + (f"，最早报价 {stamp:%H:%M:%S}" if stamp else ""))
    return chr(10).join(lines)


def render_html(n, day, stamp):
    """QQ 邮箱 HTML 版：表格 + 内联样式，不依赖 <style> 和图片。

    用 <table> 而不是 div/flex：QQ 邮箱和微信内置浏览器对 flex 支持不稳定，
    表格布局在桌面端、手机端和暗色模式下都不会塌。
    """
    action = esc(n['action'])
    color, tint = {'换仓': (RED, '#fdecea'),
                   '继续持有': ('#1565c0', '#e8f1fb'),
                   '先核对持仓': ('#92400e', '#fffbeb')}.get(
                       n['action'], ('#374151', '#f3f4f6'))
    # 只有换仓时才有「卖出/买入」方向，此时才上红绿；不换仓保持中性色。
    before_color = GREEN if n['action'] == '换仓' else INK
    after_color = RED if n['action'] == '换仓' else INK

    # 顶部摘要：换仓时直接把「卖出哪只 → 买入哪只」摆出来，扫一眼即可。
    # ⚠️ 这段是通知栏能看到的正文开头，不要在它前面再放任何标语或日期。
    if n['action'] == '换仓':
        summary = (f'卖出 <b style="color:{GREEN};">{esc(n["before"])}</b>'
                   f'<span style="color:{FAINT};"> → </span>'
                   f'买入 <b style="color:{RED};">{esc(n["after"])}</b>')
    elif n['action'] == '继续持有':
        summary = f'<b style="color:{INK};">{esc(n["after"])}</b>，今日无需换仓'
    else:
        summary = f'<b style="color:{INK};">{esc(n["after"])}</b>（待与账户核对）'

    rows = []
    for i, (kind, text) in enumerate(n['steps'], 1):
        body = esc(text)
        if kind == 'sell':
            body = body.replace(esc(n['before']),
                                f'<b style="color:{GREEN};">{esc(n["before"])}</b>', 1)
        elif kind == 'buy':
            body = body.replace(esc(n['after']),
                                f'<b style="color:{RED};">{esc(n["after"])}</b>', 1)
        rows.append(
            '<tr><td valign="top" width="26" style="padding:0 8px 8px 0;">'
            f'<span style="display:inline-block;width:20px;height:20px;line-height:20px;'
            f'text-align:center;border-radius:10px;background:{color};color:#ffffff;'
            f'font-size:12px;font-weight:700;">{i}</span></td>'
            f'<td valign="top" style="padding:0 0 8px;font-size:15px;line-height:1.65;'
            f'color:{INK};">{body}</td></tr>')

    extras = ''.join(
        f'<div style="margin-top:6px;font-size:13px;line-height:1.6;color:{MUTED};">'
        f'{esc(x)}</div>' for x in n['extras'])

    reason = ''
    if n['reason']:
        reason = ('<tr><td style="padding:16px 24px 0;">'
                  '<div style="background:#f8f9fa;border-radius:8px;padding:12px 14px;">'
                  f'<div style="font-size:12px;color:{FAINT};">本次建仓依据（'
                  f'{esc(str(n["reason_date"]))}）</div>'
                  f'<div style="margin-top:4px;font-size:13px;line-height:1.6;color:{INK};">'
                  f'{esc(n["reason"])}</div></div></td></tr>')

    return (
        f'<div style="background:#f4f5f7;padding:20px 12px;font-family:{FONT};">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" '
        'style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #e5e7eb;'
        'border-radius:12px;">'
        # 标题区：结论在前，品牌标语移到页脚
        '<tr><td style="padding:22px 24px 0;">'
        f'<div style="font-size:26px;font-weight:700;line-height:1.25;color:{color};">'
        f'{action}</div>'
        f'<div style="margin-top:8px;font-size:17px;line-height:1.55;">{summary}</div>'
        f'<div style="margin-top:8px;font-size:12px;color:{FAINT};">'
        f'ETF 轮动 · {esc(f"{day:%Y-%m-%d}")} 北京时间 · 最早报价 {esc(f"{stamp:%H:%M:%S}")}'
        '</div></td></tr>'
        # 操作块
        '<tr><td style="padding:16px 24px 0;">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" '
        f'style="background:{tint};border-left:4px solid {color};border-radius:6px;">'
        f'<tr><td style="padding:14px 14px 8px;font-size:13px;font-weight:700;color:{color};">'
        f'【今日操作】{action}</td></tr>'
        '<tr><td style="padding:0 14px 10px;"><table role="presentation" cellpadding="0" '
        f'cellspacing="0" border="0" width="100%">{"".join(rows)}</table></td></tr>'
        f'</table>{extras}</td></tr>'
        # 持仓对照
        '<tr><td style="padding:18px 24px 0;">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" '
        'style="font-size:14px;border-top:1px solid #eef0f2;">'
        f'<tr><td style="padding:10px 0 0;color:{MUTED};">上一交易日策略持仓</td>'
        f'<td align="right" style="padding:10px 0 0;font-weight:600;color:{before_color};">'
        f'{esc(n["before"])}</td></tr>'
        f'<tr><td style="padding:8px 0 0;color:{MUTED};">今日目标持仓</td>'
        f'<td align="right" style="padding:8px 0 0;font-weight:700;color:{after_color};">'
        f'{esc(n["after"])}</td></tr>'
        '</table></td></tr>'
        + reason +
        # 页脚
        '<tr><td style="padding:18px 24px 22px;">'
        f'<div style="border-top:1px solid #eef0f2;padding-top:12px;font-size:12px;'
        f'line-height:1.7;color:{FAINT};">'
        '若已调至目标仓位，请勿重复下单；若实际持仓与策略不符，请先核对成交记录。<br>'
        '盘中预览，收盘结果可能变化。</div>'
        '<div style="margin-top:10px;font-size:12px;">'
        f'<a href="{SITE}" style="color:#1565c0;text-decoration:none;">'
        '查看策略页面 →</a></div>'
        '</td></tr>'
        '</table></div>')
