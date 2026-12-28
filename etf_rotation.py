#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ETF 动横阶梯轮动 · 一键报告
================================================================
默认在线取【前复权】日线（腾讯财经，免费无密钥，支持盘中实时快照）
-> 复算动横阶梯 -> 生成 HTML -> 自动打开。
断网/限流/接口变更时自动回退本地通达信（不复权，会明确标注），不会中断。

为什么要前复权：本地通达信 .day 为不复权价，ETF 分红/拆分日会产生虚假跳空
（实测 588170 2026-07-06 每 1 拆 3，不复权动横20 = -52.62%，前复权 +42.07%）。

用法:
  python etf_rotation.py                    # 默认池, 在线前复权, 生成HTML并自动打开
  python etf_rotation.py --no-open          # 不自动打开 (后台/定时任务必须加)
  python etf_rotation.py --offline          # 强制只用本地通达信(不复权)
  python etf_rotation.py --date 2026-09-22  # 指定锚定日
  python etf_rotation.py --csv data.csv     # 改用长表CSV (绕过在线与本地TDX)
  python etf_rotation.py --feishu           # 额外投递飞书 (需已授权)
  python etf_rotation.py --sticky-lead 0.5  # 改粘性带阈值

依赖: pandas  (用 venv: C:/Users/王旭/.workbuddy/binaries/python/envs/default/Scripts/python.exe)
"""

import argparse
import csv
import html
import json
import os
import struct
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roc_ladder as core  # noqa: E402  (动横/乖离/粘性带 唯一事实来源)
import etf_backtest_long as bl  # noqa: E402  (LIVE_COMPOSITE = 默认口径唯一事实源)

HERE = os.path.dirname(os.path.abspath(__file__))
# 池子 / 输出目录: 同时兼容「工作区根目录」与「skill/scripts」两种摆放
_POOL_CAND = [os.path.join(HERE, "etf_pool.csv"),
              os.path.join(os.path.dirname(HERE), "etf_pool.csv")]
DEFAULT_POOL = next((p for p in _POOL_CAND if os.path.exists(p)), _POOL_CAND[-1])
_OUT_CAND = [os.path.join(HERE, "out"), os.path.join(os.path.dirname(HERE), "out")]
DEFAULT_OUT_DIR = next((p for p in _OUT_CAND if os.path.isdir(p)), _OUT_CAND[-1])
DEFAULT_TDX_CANDIDATES = [r"E:/tdx", r"D:/tdx", r"C:/tdx", r"E:/new_tdx"]
FEISHU_USER = "ou_137e56eb64ada250b5f52fd691f8ec2e"

RED = "#d4380d"    # 涨 (中国习惯: 红涨)
GREEN = "#0f9d58"  # 跌 (绿跌)

# ---- 空仓期替代载体（2026-11-01 接入 LIVE_COMPOSITE.cash_proxy）----
# 回测里 CASH 段按该标的日收益计息（实测 +6.2%~+8.2%），页面上要如实告诉用户
# 「空仓」不是躺着不动，而是换持国债。三处文案统一引用，别再散写。
CASH_PROXY = bl.LIVE_COMPOSITE.get("cash_proxy")
CASH_LABEL = (f"空仓·持 {CASH_PROXY} 国债" if CASH_PROXY else "空仓持币")
CASH_SHORT = (f"国债{CASH_PROXY}" if CASH_PROXY else "空仓")

# ---- 「极端波动」提示阈值（2026-11-03 用户拍板，纯展示、零参数）----
# 背景：2026-08-18→10-26 那段 −18% 回撤的峰值持仓 588170，当时 60 日年化波动率 90%。
# 复盘发现「动量排名买入」这条路径完全没有波动率约束（weak_max_vol=45% 只管抄底）。
# 试过给引擎加 mom_max_vol 闸门：四窗口终值全升、MDD 一致改善 2.23pp，但
#   ① 全期只触发 3 次，全在 2026-08 同一个标的；② 2019~2025 七年零触发；
#   ③ 阈值 88%→90% 结果翻转（20.00 → 19.26） ⇒ 判定为对单次事件的定点雕花，不接入。
# 改为「把信息告诉你，不替你做决定」：仅当建议持仓的 60 日年化波动率 ≥ 本阈值时，
# 在今日操作指引里多显示一行提示。不参与排名、不触发任何买卖、不影响回测口径。
VOL_WARN = 85.0

# ---- 抄底「建仓日涨幅」样本外提示（2026-11-04 用户拍板，纯展示、零参数）----
# 背景：11-04 末位 159967 当日 +9.34%，用户担心尾盘追在反弹第一天、次日回撤。
# 实测（_r20_weak_surge.py，2014 CSV 全样本 16 笔抄底）：
#   · 建仓日涨幅区间 −4.40% ~ **+3.76%**，没有一笔超过 4% ⇒ 今天是首次样本外；
#   · 全局延后一天买入四窗口 −27%/−27%/−14%/−2%，所有分组都是「次日买更差」；
#   · 2022-04-26 当日买 +14.93% vs 次日买 +6.34%（差 8.59pp）⇒ 抄底吃的就是反弹第一天。
# ⇒ 不改规则（保持当日买入），只在抄底卡片多显示一行：建仓日涨幅 + 历史基准 + 样本外标注。
# ⚠️ 这是**截至 2026-10-30 的历史统计基准**，不是策略参数。日后若抄底样本增加，
#    用 `_r20_weak_surge.py` 重算并更新下面两个常量（不影响任何回测结果）。
WEAK_HIST_N = 16
WEAK_HIST_MAX_CHG = 3.76


# ---- 三条策略序列的统一配色（2026-10-25 改）----
# 旧版「红 / 紫 / 品红」三种色相太近（紫 #7b3fe4 与品红 #c2185b 几乎分不开），
# 改为「蓝 / 橙 / 玫红」——色相分别约 225° / 36° / 336°，两两间隔足够大。
# ⚠️ 年度柱状图、净值曲线、图例、注释文字必须全部引用这三个常量，不要再散写颜色。
CLR_STRAT = "#3d57e5"   # 基础轮动（沿用报告主色蓝）
CLR_D3 = "#e8890c"      # 橙：曲线/柱状图的「D3+P3（不含抄底）」参照
CLR_P3 = "#c2185b"      # D3+P3 止盈（玫红）
CLR_BENCH_SH = "#9aa3b2"  # 上证指数（基准，灰）
CLR_BENCH_NDX = "#00897b"  # 纳斯达克综合指数（基准，青）

# ---- 策略二：512890 红利低波「回踩 MA200 买 / 超 +6% 卖」每日跟踪 ----
# 2026-10-21 用户指定。与 512040 价值引擎同一状态机，唯一差别是买线改成「回踩即买」：
#   512040: 收盘 < MA200×0.97 才买（要求跌破 3 个点，安全垫更厚）
#   512890: 收盘 < MA200×1.00 就买（低波品种偏离窄，跌破 −3% 的天数只占 4.1%，
#           用 −3% 买线会长期打不到；实测回踩买 + 6% 卖 5 年净值 2.1220 优于 1.7102）
VE_TRACK_CODE = "512890"
VE_TRACK_NAME = "红利低波ETF华泰柏瑞"
VE_TRACK_BUY = 1.00      # 回踩 MA200 即买
VE_TRACK_SELL = 1.06     # 超 MA200 +6% 卖（与 512040 一致）

# ---- ② 板块内「D3 单笔止损」参照卡（非默认口径，仅作对比）----
_D3_CSS = """
.d3card{margin:12px 0 0;background:#fbfcff;border:1px dashed #c3d0f0;border-radius:12px;
  padding:13px 15px;font-size:12.5px;color:#333a4d}
.d3hd{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:7px}
.d3tag{background:#e8edfb;border:1px solid #c8d4f5;color:#2c4fb8;border-radius:6px;
  padding:1px 8px;font-size:11.5px;font-weight:700;white-space:nowrap}
.d3off{color:#6c717f;font-size:12px}
.d3rule{line-height:1.75;color:#3a4560;margin-bottom:8px}
/* 规则定义折叠（2026-10-26）：同一套 D3/P3 定义在页首 details 已写过，卡片里收起来 */
.d3rd{margin:0 0 7px}
.d3rd>summary{cursor:pointer;color:#3d57e5;font-size:11.5px;font-weight:600;
  list-style:none;display:inline-block}
.d3rd>summary::-webkit-details-marker{display:none}
.d3rd>summary::before{content:"▸ "}
.d3rd[open]>summary::before{content:"▾ "}
.d3rd .d3rule{margin:6px 0 0;padding:6px 9px;background:#f7f9fd;border-radius:7px;
  border:1px dashed #dbe3f5}
.d3state{background:#fff;border:1px solid #e2e5ea;border-radius:8px;padding:7px 11px;
  margin-bottom:9px;line-height:1.7}
.d3badge{display:inline-block;border-radius:5px;padding:0 7px;font-size:11px;
  font-weight:700;margin-right:7px;border:1px solid}
.d3badge.on{background:#fff3e8;border-color:#f3cfc6;color:#b3351a}
.d3badge.off{background:#eef7f1;border-color:#cfe8dc;color:#1a7a4a}
table.d3tbl{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e2e5ea;
  border-radius:9px;overflow:hidden;font-size:12px}
table.d3tbl th,table.d3tbl td{padding:5px 9px;border-bottom:1px solid #eef0f3;
  text-align:left;white-space:nowrap}
table.d3tbl th{background:#f4f6fa;font-weight:600;color:#42474f;font-size:11.5px}
table.d3tbl tbody tr:last-child td{border-bottom:none}
table.d3tbl tr.hi td{background:#eef2fd}
table.d3tbl.sm{font-size:11.5px}
.d3card .num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.d3card .mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  font-size:11.5px;white-space:nowrap}
.d3card .dimtxt{color:#98a1ad;font-size:11.5px}
.d3meta{display:flex;flex-wrap:wrap;gap:4px 18px;color:#5b6470;font-size:11.8px;margin:8px 0 0}
.d3meta b{color:#202020}
.d3last{margin-top:9px}
.d3last .cap{color:#6c717f;font-size:11.8px;margin-bottom:5px;white-space:normal}
.d3sw{background:#fff;border-left:3px solid #3d57e5;border-radius:6px;padding:7px 11px;
  margin-top:9px;line-height:1.7}
.d3foot{color:#98a1ad;font-size:11.3px;margin-top:8px;line-height:1.6}
.d3card.p3{background:#fffafc;border-color:#f0c7d6}
.d3card.p3 .d3tag{background:#fceef4;border-color:#f2c8d9;color:#c2185b}
.d3card.p3 .d3sw{border-left-color:#c2185b}
"""


def _dip_html(p3) -> str:
    """空仓期低吸折叠胶囊（2026-11-26 接入，同日按用户要求改为默认收起）。

    理由：它是「说明性内容」，每天摊开占三行会盖住真正的结论（今日持什么）。
    改成纯 HTML <details> 药丸折叠（无 JS）：收起只留「已接入 + N + 触发次数」，
    点开才看阈值/表现/今日判定/最近一笔。今日正在持有则转暖色，直接显示标的与进度。

    数据来自 recent["p3"]：dip5_active / dip5_day / dip5_hold_n / dip5_log / dip5_last / dip5_thr。
    未接入（dip5_thr 为 None）时返回空串，不影响版面。
    """
    try:
        thr = (p3 or {}).get("dip5_thr")
        if thr is None:
            return ""
        lg = (p3 or {}).get("dip5_log") or []
        act = bool((p3 or {}).get("dip5_active"))
        day = (p3 or {}).get("dip5_day")
        hold_n = int((p3 or {}).get("dip5_hold_n") or 5)
        rets = [x.get("ret") for x in lg if isinstance(x.get("ret"), (int, float))]
        avg = (sum(rets) / len(rets)) if rets else None
        win = (sum(1 for r in rets if r > 0) / len(rets) * 100) if rets else None
        last = (p3 or {}).get("dip5_last") or {}
        neg = lambda s: str(s).replace("-", "\u2212")      # 负号用 − (U+2212) 更整齐

        # 2026-11-27：A2 独立止损参数（None/0 = 关闭）
        stop_pct = (p3 or {}).get("dip5_stop_pct")
        # 满 N 日当日 = 今日尾盘卖出、下一交易日生效 ⇒ 必须显式预警（旧版无）
        due = bool(act and isinstance(day, (int, float)) and day >= hold_n)

        # ---- 收起态：一行药丸 ----
        if act and isinstance(day, (int, float)):
            # 🔴 2026-11-27 修复（首页两个标的打架）：原来标题用 last["code"]，
            #   而 last = dip5_log[-1] 是「最后一笔**已平仓**记录」——正在持仓的那笔
            #   还没进 dip5_log，于是标题显示上一笔的历史标的（如 563300），
            #   天数却来自当前持仓 ⇒ 「持 A（1/5）」与主胶囊「持 B」互相矛盾。
            #   持仓中必须用引擎给的当前代码 dip5_code，缺失时才退回 last。
            _cur = (p3 or {}).get("dip5_code") or last.get("code", "")
            _cur_nm = (p3 or {}).get("dip5_name") or last.get("name", "")
            head = (f'今日持有 {_cur} {html.escape(str(_cur_nm))}'
                    f'（{int(day)}/{hold_n}）')
            # 2026-11-27：低吸标的恰好=当日轮动头名时（历史 6/35 笔），
            # 两处说的是同一笔仓位，别让用户以为要买两次。
            _rot_code = (p3 or {}).get("hold")
            if _rot_code and _cur and _rot_code == _cur:
                head += '<span class="dipmeta">（与轮动持仓同一笔）</span>'
            meta = ("<b>今日尾盘卖出</b>" if due else "到期回国债")
        else:
            head = f"空仓期低吸 · N={hold_n}"
            meta = (f"{len(lg)} 次" if lg else "未触发过")

        # ---- 展开态：四行键值 ----
        _stop_txt = (f"独立止损 <b>{stop_pct*100:.0f}%</b>" if isinstance(stop_pct, (int, float))
                     and stop_pct > 0 else "无独立止损")
        rows = [
            f'<div class="diprow"><span class="dipk">触发</span>'
            f'<span class="dipv">阈值 <b>{neg(f"{thr:.0f}%")}</b>'
            f'<span class="sep">｜</span>持有 <b>{hold_n}</b> 个交易日'
            f'<span class="sep">｜</span>软持：{_stop_txt} / 基线回场可提前释放</span></div>'
        ]
        if lg:
            rows.append(
                f'<div class="diprow"><span class="dipk">窗口</span>'
                f'<span class="dipv">触发 <b>{len(lg)}</b> 次'
                f'<span class="sep">｜</span>单笔均值(毛) <b>{neg(f"{avg:+.2f}%")}</b>'
                f'<span class="sep">｜</span>胜率 <b>{win:.0f}%</b></span></div>')
        rows.append(
            f'<div class="diprow"><span class="dipk">今日</span>'
            f'<span class="dipv">'
            + (f'<b>持有第 {int(day)}/{hold_n} 天，今日尾盘卖出回国债</b>' if due else
               (f'持有中第 {int(day)}/{hold_n} 天（独立止损或基线回场可提前释放）'
                if act and isinstance(day, (int, float)) else
                '未触发（需「轮动要空仓 + 当前已空仓 + 池内 5 日跌幅触线」三条件同时成立）'))
            + '</span></div>')
        if last and isinstance(last.get("ret"), (int, float)):
            _lr = neg("%+.2f%%" % last["ret"])
            rows.append(
                f'<div class="diprow"><span class="dipk">最近</span>'
                f'<span class="dipv">{html.escape(str(last.get("date", "")))}'
                f'<span class="sep">·</span>{last.get("code", "")} '
                f'{html.escape(str(last.get("name", "")))} '
                f'<b>{_lr}</b>'
                f'（{html.escape(str(last.get("why", "")))}）</span></div>')

        return (f'<div class="dipwrap"><details class="{"dipdet hot" if act else "dipdet"}">'
                f'<summary><i class="dipdot"></i><span>{head}</span>'
                f'<span class="dipmeta">{meta}</span>'
                f'<i class="dipar">▾</i></summary>'
                f'<div class="dipbody">{"".join(rows)}</div></details></div>')
    except Exception:                          # noqa: BLE001
        return ""


def _wstate_html(ws) -> str:
    """抄底锁定状态条（2026-10-28 用户需求：像 D3 一样显示「现在处在什么状态」）。

    设计要点（2026-10-28 二次改版）：
      · 两个离场出口量纲不同（时间 vs 价格），**分行并列**才读得出「哪个先到」；
      · 时间出口给进度条（2/10 天），价格出口给「还差多少 pp」；
      · 用橙色系但只做左侧细边，避免和红色告警抢注意力。
    数据来自 recent["p3"]["weak_state"]，不处于锁定期就返回空串。
    """
    if not ws:
        return ""
    days = int(ws.get("days") or 0)
    lim = int(ws.get("limit") or 0)
    remain = ws.get("remain")
    dev = ws.get("dev")
    pnl = ws.get("pnl")
    pct = (min(100.0, days / lim * 100) if lim else 0.0)
    pc = (RED if (pnl or 0) > 0 else (GREEN if (pnl or 0) < 0 else "#42474f"))

    rows = []
    # ① 时间出口
    if lim:
        rows.append(
            '<div class="wrow"><span class="wlab">时间出口 · 满 '
            f'{lim} 日</span>'
            f'<span class="wnum">{days} / {lim}</span>'
            f'<span class="wbar"><i style="width:{pct:.0f}%"></i></span>'
            f'<span class="wrest">还差 <b>{int(remain or 0)}</b> 个交易日</span></div>')
    # ② 价格出口
    if ws.get("use_ma20") and dev is not None:
        _far = "已回到 MA20 上方" if dev >= 0 else f"还差 <b>{abs(dev):.2f}</b>pp"
        rows.append(
            '<div class="wrow"><span class="wlab">价格出口 · 回 MA20</span>'
            f'<span class="wnum">{dev:+.2f}%</span>'
            '<span class="wbar flat"><i></i></span>'
            f'<span class="wrest">需回到 <b>0%</b> 上方（{_far}）</span></div>')
    # ③ 浮动盈亏
    _pnl_row = ""
    if pnl is not None and ws.get("entry_px"):
        _pnl_row = (f'<div class="wpnl">建仓 <b>{ws["entry_px"]:.3f}</b>'
                    f'（{html.escape(str(ws.get("entry_date") or ""))}）'
                    f' → 现价 <b>{(ws.get("px") or 0):.3f}</b> '
                    f'<b style="color:{pc}">{pnl:+.2f}%</b></div>')
    # ④ 波动率（2026-10-31 接入 weak_max_vol 闸门后新增）
    #   只在「抄底持仓中」显示，一行讲清两件事：当前波动率是多少、它跟闸门什么关系。
    #   超闸门用琥珀色而非红色 —— 这是口径提示，不是亏损告警。
    _vol_row = ""
    _v = ws.get("vol")
    _vl = ws.get("vol_lim") or 0
    if _v is not None:
        if _vl and _v > _vl:
            _vol_row = (
                '<div class="wvol over">60 日下行波动率 '
                f'<b>{_v:.1f}%</b> ＞ 闸门 {_vl:.0f}%'
                ' · <b>新口径不会买入本笔</b>，按你的决定继续持到满 '
                f'{lim or 10} 日</div>')
        else:
            _vol_row = (
                '<div class="wvol">60 日下行波动率 <b>'
                f'{_v:.1f}%</b>'
                + (f' ≤ 闸门 {_vl:.0f}%' if _vl else '')
                + ' · 符合入场条件</div>')
    # ⑤ 建仓日涨幅（2026-11-04 新增，纯展示、零参数）
    #   超历史最高时标注「样本外」，把信息交给用户自行判断，不改当日买入规则。
    #   ⚠️ 2026-11-04 修（专家审查指出）：day_chg 是**建仓首日**的固定值，
    #     若不分 days，持仓第 2~10 天仍会高亮「尾盘是否执行自行判断」，与「已持仓 N 日」矛盾。
    _surge_row = ""
    _dc = ws.get("day_chg")
    if _dc is not None:
        _over = _dc > WEAK_HIST_MAX_CHG
        if int(ws.get("days") or 0) == 0:            # 建仓当日 → 操作提示
            _cls = "wvol surge" if _over else "wvol"
            _tail = (' · <b>超出历史区间（样本外）</b>，尾盘是否执行自行判断；'
                     '规则仍为当日买入、次日不补' if _over else ' · 处于历史区间内')
            _surge_row = (
                f'<div class="{_cls}">建仓日涨幅 <b>{_dc:+.2f}%</b>'
                f' · 历史 {WEAK_HIST_N} 笔抄底最高 <b>+{WEAK_HIST_MAX_CHG:.2f}%</b>'
                + _tail + '</div>')
        else:                                        # 锁定期内 → 中性复盘
            _surge_row = (
                f'<div class="wvol">建仓首日（'
                f'{html.escape(str(ws.get("entry_date") or ""))}）涨幅 '
                f'<b>{_dc:+.2f}%</b> · 历史 {WEAK_HIST_N} 笔上限 '
                f'<b>+{WEAK_HIST_MAX_CHG:.2f}%</b>'
                + ('（样本外）' if _over else '') + ' · 复盘记录</div>')
    return (
        '<div class="wstate">'
        '<div class="whd"><span class="wbadge">🎯 抄底持仓中</span>'
        f'<b>{html.escape(str(ws.get("code") or ""))} '
        f'{html.escape(str(ws.get("name") or ""))}</b>'
        '<span class="wtip">锁定期内 D3 / P3 都不介入</span></div>'
        f'{"".join(rows)}'
        f'{_pnl_row}'
        f'{_vol_row}'
        f'{_surge_row}'
        '<div class="wnote">满足任一出口即换回当日第 1 名；'
        '这是 2026-10-28 起的新口径（旧口径为「亏 3% 由 D3 止损」）。</div>'
        '</div>')


def _wskip_html(p3, asof: str) -> str:
    """波动率闸门提示条（2026-10-31 接入 weak_max_vol 后新增）。

    只在「模型口径当前没有抄底持仓」时作为替代显示，且仅限最近 14 个自然日内
    有被拦记录 —— 过期自动消失，不在首屏长期占位。
    这一条存在的意义：新口径下抄底持仓条常年为空，用户就看不到波动率这条规则了。
    """
    try:
        sk = (p3 or {}).get("weak_skip_last")
        lim = float((p3 or {}).get("weak_max_vol") or 0)
        if not sk or not lim or not asof:
            return ""
        d = str(sk.get("date") or "")
        if not d:
            return ""
        if (pd.Timestamp(asof) - pd.Timestamp(d)).days > 14:
            return ""
        v = sk.get("vol")
        hold = (p3 or {}).get("hold")
        hname = (p3 or {}).get("hold_name") or hold or "—"
        _v = f"{v:.1f}%" if isinstance(v, (int, float)) else "—"
        _n = int(sk.get("n") or 1)
        _span = sk.get("span")
        # ★ 2026-11-02 修表述：原来一律写「起连续 N 日」，但 N 其实是**被拦次数**，
        #   不是连续天数（10-29/30 抄底条件没触发，中间是断的）。
        #   现在把「区间交易日跨度」和「实际被拦天数」分开写，两个数都能对上。
        if isinstance(_span, int) and _span > _n:
            _dtxt = (f"{html.escape(d)} 起 · 已 <b>{_span}</b> 个交易日"
                     f" · 其中 <b>{_n}</b> 日被拦")
        elif _n > 1:
            _dtxt = f"{html.escape(d)} 起连续 {_n} 日"
        else:
            _dtxt = html.escape(d)
        _days = sk.get("days") or []
        # ★ 2026-11-02（用户要求第 3 点）：原来 3 行（起止/波动率/被拦日流水账）
        #   压成「1 行主文 + 1 个折叠明细」，首屏只留结论。
        _tail = (f" → 维持头名 <b>{html.escape(str(hname))}</b>"
                 if hold and hold != "CASH" else "")
        # 前缀加「· 」：手机折行时文字紧贴上一句会黏在一起（2026-11-02 实测）
        _cnt = (f"· 近 {_span} 个交易日拦 {_n} 次"
                if (isinstance(_span, int) and _span > 1) else
                (f"· 累计拦 {_n} 次" if _n > 1 else ""))
        _detail = (f"{html.escape(d)} 起 · 已 {_span} 个交易日 · 其中 {_n} 日被拦"
                   if isinstance(_span, int) and _span > _n else _dtxt)
        if _days:
            _detail += ("　｜　被拦日 " + " / ".join(html.escape(str(x)) for x in _days)
                        + ("（其余交易日未触发抄底条件）"
                           if (isinstance(_span, int) and _span > _n) else ""))
        return (
            '<div class="wstate skip"><div class="whd">'
            '<span class="wbadge skipb">⛔ 波动率闸门</span>'
            f'<b>末位 {html.escape(str(sk.get("code") or ""))} '
            f'下行波动率 {_v} ＞ {lim:.0f}% 不抄底</b>{_tail}'
            + (f'<span class="wtip">{_cnt}</span>' if _cnt else "")
            + f'<details class="wskd"><summary>明细</summary>'
              f'<div class="wskipd">{_detail}</div></details>'
            '</div></div>')
    except Exception:                          # noqa: BLE001
        return ""


def _migrate_note_html(recent):
    """口径升级提示（折叠条）：2026-11-02 从 cbsum 内部移到【今日操作】最底部。

    用户要求：首屏只留「主卡 → 闸门 → 支线卡」，历史口径说明统一沉到底部折叠。
    """
    if not recent or recent.get("error"):
        return ""
    # ---- 口径变更提示（过渡期显示，默认折叠）----
    # ★ 2026-10-29（用户要求「把首屏最顶端的位置彻底腾出来」）：
    #   这条提示从**顶部 4 行橙框**改为**底部折叠条目**（默认收起），过期自动消失。
    # ★ 2026-10-31：内容换成「抄底加波动率闸门 45%」，显示至 11-06。
    _migrate_html = ""
    _asof_s = str(recent.get("asof") or "")
    if "2026-10-30" <= _asof_s <= "2026-11-06":
        _migrate_html = (
            '<details class="migrdet"><summary>⚠ 10-31 / 11-01 口径升级'
            '（当时为总波动率闸门 45% + 空仓持 511010 国债）</summary>'
            '<div class="migr">'
            '<b>① 10-31：抄底加波动率闸门</b> —— 抄底触发前多一道检查：末位标的'
            '<b>60 日年化波动率须 ≤ 45%</b>，超过就不抄底。'
            '<span class="dimtxt">（注：11-04 起已升级为「60 日<b>下行</b>波动率 ≤ 45%」，'
            '只统计下跌日；历史结论不变，仅口径更贴合「别接飞刀」的本意。）</span>'
            '理由是「跌得最狠的往往就是波动最大的」，'
            '历史上 17 笔抄底里只有 1 笔被这道闸门拦下'
            '（2026-10-26 的 588170，波动率 58.5%），'
            '而它正好是唯一造成两位数亏损的那笔 —— '
            '近 10 年 Calmar <b>1.07 → 2.03</b>、最大回撤 <b>−31.01% → −17.92%</b>。<br>'
            '<b>② 11-01：空仓期改持 511010 国债ETF</b>（原来现金 0 收益）—— '
            '全样本 545 日（17.5%）空仓期不再闲置，'
            '主窗净值 <b>13.8259 → 14.6901（+6.25%）</b>、Calmar <b>2.64 → 2.70</b>。<br>'
            '⚠️ 因此本页「胜率」会明显高于 10-31 版：'
            '空仓段（220 笔里的 36 笔）过去收益恒为 0（不算胜），'
            '现在其中 <b>14 笔</b>拿到国债正收益 ⇒ 交易胜率 <b>45.0% → 51.4%</b>、'
            '日胜率 <b>40.0% → 51.6%</b>。<b>不是统计 bug，是资金真的在生息。</b><br>'
            '你手上这笔 588170 按 10-31 的决定<b>继续持到满 10 日</b>'
            '（新口径本来不会买入它），页面「当前持 X」是模型口径，'
            '<b>请以实际持仓为准</b>。</div></details>')
    return _migrate_html


def _combo_summary_html(recent, sub_html="", overheated=False):
    """【今日操作指引】顶部的一眼可见摘要：基础轮动 / D3 / D3+P3 止盈 三方案今日对照。

    用户 2026-10-25 要求：把叠加组合的简要信息提到操作指引里，不用往下翻到 ② 才看到。
    数据全部取自 `recent['d3']` / `recent['p3']`（同一次影子回测，不额外计算）。
    任何缺项都降级跳过，绝不影响操作指引主体。
    """
    try:
        if not recent or recent.get("error"):
            return ""
        d3 = recent.get("d3") or {}
        p3 = recent.get("p3") or {}
        # ---- 滑点敏感性披露（2026-12-02 审计 NEW-5）：只展示，不改主口径 ----
        # 滑点是对成交价的偏移，换仓判据（ROC/乖离/领先度/低吸阈值）与成本无关，
        # 因此这条线的「换仓笔数」必然与上表一致；若不一致，说明滑点漏进了决策层（bug）。
        _sl = recent.get("slip") or {}
        _slip_line = ""
        if _sl.get("ok"):
            try:
                _slip_line = (
                    f"<br><b>滑点敏感性</b>：若单边再加 <b>{_sl['extra_bp']:.2f}bp</b> 滑点"
                    f"（单边合计 {_sl['side_bp']:.2f}bp、往返 {_sl['side_bp'] * 2 / 100:.2f}%），"
                    f"同一套规则净值 <b>{_sl['final']:.4f}</b>、总收益 {_sl['total']:+.1f}%、"
                    f"最大回撤 {_sl['mdd']:.2f}%、Calmar {_sl['calmar']:.2f}；"
                    f"换仓笔数 <b>{_sl['trades_n']}</b> 与上表<b>完全一致</b>"
                    f" —— 滑点只改成交价、不改任何换仓决策，主口径仍为不计滑点的单边万1。"
                )
            except (TypeError, KeyError, ValueError):
                _slip_line = ""
        if not d3.get("ok"):
            return ""
        base_pack = d3.get("base") or {}

        _migrate_html = ""   # 2026-11-02：已移出 cbsum，改由 _migrate_note_html 渲染到区块末尾

        def _hold_cell(name, is_cash):
            cls = "cash" if is_cash else "hold"
            return f'<td class="{cls}">{html.escape(str(name or "—"))}</td>'

        def _num(v, d=4):
            return f"{v:.{d}f}" if isinstance(v, (int, float)) else "—"

        rows = []
        if p3.get("ok"):
            _n_p3days = None
            try:
                _n_p3days = len(p3["navs"]) - 1
            except Exception:                  # noqa: BLE001
                _n_p3days = None
            rows.append(("D3+P3+抄底+电力MA60+低吸B", p3.get("hold_name"), p3.get("hold") == "CASH",
                         dict(final=p3.get("final"), mdd=p3.get("mdd"),
                              calmar=p3.get("calmar"), total=p3.get("total"),
                              ann=_ann_pct(p3.get("total"), _n_p3days)), True))
            # 2026-10-26：只保留「仅 P3」一个参照；基础策略与 D3 单列不再进正文表


        def _pctc(v, nd=1):
            """带涨跌色的百分数单元格（累计 / 平均年收益共用）。"""
            if v is None:
                return '<td class="num">—</td>'
            return (f'<td class="num" style="color:{_color(v)};font-weight:600">'
                    f'{v:+.{nd}f}%</td>')

        body = "".join(
            f'<tr{" class=\"hi\"" if (hi or i == 0) else ""}>'
            f'<td>{"<b>" + nm + "</b>" if (hi or i == 0) else nm}</td>'
            + _hold_cell(hn, cash)
            + f'<td class="num"{" style=\"font-weight:700\"" if (hi or i == 0) else ""}>{_num(pk.get("final"))}</td>'
            + _pctc(pk.get("total"))
            + _pctc(pk.get("ann"))
            + f'<td class="num" style="color:#42474f">{_num(pk.get("mdd"), 2)}%</td>'
            f'<td class="num">{_num(pk.get("calmar"), 2)}</td></tr>'
            for i, (nm, hn, cash, pk, hi) in enumerate(rows))

        # ---- 历史胜率条（2026-10-30 用户要求加进回测卡）----
        # 口径与 make_compare_report.perf_stats 完全一致（同一份 trades/navs 推出来）。
        # 全部用中性色 —— 胜率/盈亏比是**非方向性指标**，不该染红绿。
        _wr = (p3.get("wr") or {}) if p3.get("ok") else {}
        _wr_html = ""
        if _wr and _wr.get("n"):
            _p1 = lambda v, d=1: f"{v:.{d}f}"
            _pf = _wr.get("pf", float("nan"))
            _wr_html = (
                '<div class="cbwr">'
                '<span class="k">历史胜率</span>'
                f'<span class="v">交易 <b>{_p1(_wr["win"])}%</b>'
                f'<i>{_wr["n_win"]} 胜 / {_wr["n_loss"]} 负 · 共 {_wr["n"]} 笔</i></span>'
                + (f'<span class="v">盈亏比 <b>{_pf:.2f}</b>'
                   f'<i>均赚 {_wr["avg_gain"]:.2f}% / 均亏 {_wr["avg_loss"]:.2f}%</i></span>'
                   if _pf == _pf else '')
                + f'<span class="v">月胜率 <b>{_p1(_wr["m_win"])}%</b></span>'
                  f'<span class="v">年胜率 <b>{_p1(_wr["y_win"])}%</b></span>'
                  f'<span class="v">日胜率 <b>{_p1(_wr["d_win"])}%</b></span>'
                '</div>')

        # ---- 今日动作结论（以 D3+P3 为默认口径，其余作参照）----
        p3_hold_nm = p3.get("hold_name") if p3.get("ok") else None
        base_hold_nm = d3.get("base_hold_name")
        d3_hold_nm = d3.get("hold_name")
        if not p3.get("ok"):
            concl = ("<b>D3+P3 本次未算出</b>，暂按基础轮动执行。"
                     "（详见下方 ② 的 D3 卡片）")
            tone = "warn"
        elif p3.get("hold") == d3.get("base_hold"):
            # ⚠️ 2026-11-01：_same 原本自带 <b></b>，外层又套一层 <b>{_same}</b>
            #   ⇒ 渲染出 <b><b>电力ETF博时</b></b>。改为只在外层加粗。
            _same = (CASH_LABEL if p3.get("hold") == "CASH"
                     else html.escape(str(p3_hold_nm)))
            # 🔴 2026-11-27 修复：只看「目标==基础持仓」不足以判「无需动作」——
            #   基线回场日昨天手里是低吸/抄底仓，今天目标虽与基础口径一致，但要卖出换回。
            #   必须同时看昨日实际持仓 prev_hold。
            _prev = p3.get("prev_hold")
            if _prev is not None and _prev != p3.get("hold"):
                # ⚠️ 2026-11-27 修正：原因不一定是「基线回场」——也可能是过热切防守、
                #   抄底/低吸到期等。这里只陈述「昨日持什么、今日目标什么、要动手」，
                #   具体归哪个子策略由胶囊里的「子策略 · XXX」标签给出，避免两处说法打架。
                concl = (f"昨日实际持 <b>{html.escape(str(p3.get('prev_hold_name') or _prev))}</b>，"
                         f"今日目标 <b>{_same}</b> → <b>需换仓</b>。")
                tone = "diff"
            else:
                concl = (f"今日持仓 <b>{_same}</b> → <b>无需任何操作</b>。")
                tone = "ok"
        elif p3.get("hold") == "CASH":
            concl = (f"<b>今日空仓</b>（D3 止损 或 P3 追高触发）→ "
                     f"<b>卖出换持 {CASH_PROXY} 国债</b>。" if CASH_PROXY else
                     "<b>今日空仓</b>（D3 止损 或 P3 追高触发）→ <b>卖出清仓</b>。")
            tone = "diff"
        else:
            concl = (f"<b>今日调整为 {html.escape(str(p3_hold_nm))}</b>"
                     f"（D3 / P3 / 抄底 三者叠加后的结果）。")
            tone = "diff"

        # ---- 一行胶囊：打开页面第一眼只需要知道「今天持什么 · 要不要动手」----
        # ⚠️ 回测表本身**不删**（用户 2026-10-25 明确要求三口径对照），
        #    只是收进 <details>：一致时默认收起（多数日子），
        #    口径不一致时默认展开（那天必须看细节对比）。
        _h_p3, _h_base = p3.get("hold"), d3.get("base_hold")
        _h_disp = (CASH_LABEL if _h_p3 == "CASH"
                   else html.escape(f"{_h_p3 or ''} {p3_hold_nm or ''}".strip()))
        _weak = bool(p3.get("weak_active"))
        if not p3.get("ok"):
            pill_cls = "warn"
            pill = "⚠ 默认口径本次未算出 · 暂按基础轮动执行"
        elif _h_p3 == _h_base:
            # 🔴 2026-11-27：昨日实际持仓 != 今日目标时，目标虽与基础口径一致，
            #   但要动手卖出，不能说「无需动作」。原因交给「子策略」标签说明。
            _prev = p3.get("prev_hold")
            if _prev is not None and _prev != _h_p3:
                pill_cls = "diff"
                pill = (f"⚠ 昨日持 <b>{html.escape(str(p3.get('prev_hold_name') or _prev))}</b>"
                        f" → 今日<b>换回 {_h_disp}</b>")
            else:
                pill_cls = "ok"
                pill = f"✓ 今日持 <b>{_h_disp}</b> → <b>无需动作</b>"
        elif _weak:
            # 抄底触发：这不是「口径打架」，而是规则主动换持末位，要说得像件事
            pill_cls = "diff"
            pill = (f"🎯 <b>抄底触发</b>（主选池动横20 全部为负）→ "
                    f"<b>换持末位 {_h_disp}</b>")
        elif _h_p3 == "CASH":
            pill_cls = "diff"
            # 2026-11-03：空仓已不是「躺现金」，统一用 CASH_LABEL（空仓·持 511010 国债）
            # 2026-11-26 二次精简：原来括号里挂「D3 止损 或 P3 追高触发」，
            #   与下面「今日建议持仓 = CASH…」那句重复，且把一行挤成两行。
            #   原因改由 final_note 用一句话给出（D3/P3 + 已空仓几天），此处只留结论。
            pill = f"⚠ 今日<b>{CASH_LABEL}</b>"
        else:
            pill_cls = "diff"
            pill = f"⚠ <b>今日调整为 {_h_disp}</b>（D3 / P3 / 抄底 叠加）"
        _cal = (p3.get("calmar") if p3.get("ok") else None) or base_pack.get("calmar")
        # ---- 子策略归属标签（2026-11-27 用户要求）----
        # 用户原话：「红框后面增加一个，目前是按照哪一个子策略持仓的，这样我能更直接看到」。
        # 判定顺序与引擎目标持仓的优先级完全一致（见 _p3_shadow / backtest 的目标决策）：
        #   空仓(冷却/防守持币) > 抄底 > 低吸 > 过热切防守 > 粘性带保留 > 正常轮动头名
        # ⚠️ 这里只做「展示归属」，不改任何交易判定；每一项都对应引擎里真实存在的分支。
        _src_tag = ""
        try:
            _src_kind = None
            if _h_p3 == "CASH":
                _cs = str(p3.get("cash_src") or "").upper()
                _src_kind = ("D3 止损冷却" if _cs == "D3"
                             else ("P3 追高止盈冷却" if _cs == "P3" else "规则冷却"))
            elif _weak:
                _src_kind = "抄底"
            elif p3.get("dip5_active"):
                _src_kind = "低吸"
            elif overheated:
                _src_kind = "过热防守"
            elif p3.get("prev_hold") and p3.get("prev_hold") == _h_p3 \
                    and _h_p3 != p3.get("base_hold"):
                # 目标=昨日持仓 且 与基础轮动头名不同 ⇒ 粘性带内保留
                _src_kind = "粘性带保留"
            else:
                _src_kind = "轮动头名"
            if _src_kind:
                _cls = {"抄底": " srcw", "低吸": " srcd", "过热切防守": " srch",
                        "粘性带保留": " srcs"}.get(_src_kind, "")
                _src_tag = (f'<span class="pillcal srcpill{_cls}">'
                            f'子策略 · <b>{_src_kind}</b></span>')
        except Exception:                      # noqa: BLE001
            _src_tag = ""
        if _cal:
            # ★ 2026-11-02（用户要求第 1 点）：无需动作日原来下面还挂一行
            #   「未触发过热熔断，持仓已一致 · 无交易」，与「→ 无需动作」完全同义。
            #   把「正常轮动」并进括号，孤儿行整段删除。
            if pill_cls == "ok":
                _mode = ("防守期" if overheated else
                         ("正常轮动" if p3.get("decision") else "组合状态待核实"))
                pill += (f'<span class="pillcal">（{_mode} · Calmar '
                         f'<b>{_cal:.2f}</b>）</span>')
            # 2026-11-26（用户反馈「很乱」）：换仓/空仓日主句本来就长，
            #   再挂「历史 Calmar」会把「回测对比 · 规则」挤到第二行。
            #   改由下方数据行统一承载（见 _pd_html 的「历史 Calmar」），主句独占一行。
        _det_open = ""      # 2026-10-29：回测对比表一律默认折叠（用户要求），不再按口径自动展开

        # ---- 胶囊数据行（2026-11-03 用户要求）----
        # 主句回答「今天动不动手」，这一行补上「这套东西历史上到底赚了多少」：
        # 回测起点 + 累计收益 + 平均年收益。用 11px 灰色小字排在胶囊内第二行，
        # 不抢主句的注意力；缺数据时整行不渲染。
        _pd_html = ""
        if p3.get("ok") and p3.get("total") is not None:
            _pdt = float(p3["total"])
            try:
                _pda = _ann_pct(_pdt, len(p3["navs"]) - 1)
            except Exception:                  # noqa: BLE001
                _pda = None
            _pd_html = (
                '<div class="pilldata">'
                f'<span>回测起点 <b>{html.escape(str(recent.get("base") or ""))}</b></span>'
                f'<span>累计 <b style="color:{_color(_pdt)}">{_pdt:+.1f}%</b></span>'
                + (f'<span>平均年收益 <b style="color:{_color(_pda)}">'
                   f'{_pda:+.1f}%</b></span>' if _pda is not None else "")
                + (f'<span>历史 Calmar <b>{_cal:.2f}</b></span>' if _cal else "")
                + '</div>')

        # 抄底状态条：处于锁定期显示进度；不处于锁定期但近期有「被闸门拦下」的记录，
        # 就换成闸门提示条 —— 否则新口径下这段永远空白，用户看不到波动率这条新规则。
        _wstate_bar = _wstate_html(((recent.get("p3") or {}).get("weak_state")))
        if not _wstate_bar:
            _wstate_bar = _wskip_html(((recent.get("p3") or {})),
                                      str(recent.get("asof") or ""))
        # 2026-11-26：空仓期低吸状态条
        # ★ 2026-11-27（用户要求「可以隐藏，或放进 D3+P3+抄底 模块」）：
        #   首屏只保留**持仓中**的低吸条 —— 那是要动手的事（第几天 / 今天到期卖出）；
        #   不持有时的「N=5 · 38 次」纯属说明性信息，每天占首屏是噪音，
        #   下沉到下方 ② 的「D3 + P3 + 抄底」卡片里（见 _p3_card_html）。
        _dip_bar = (_dip_html(((recent.get("p3") or {})))
                    if (recent.get("p3") or {}).get("dip5_active") else "")
        return f"""<div class="cbsum {pill_cls}">
<div class="cbpill"><span class="pillmain">{pill}</span>{_src_tag}
<details class="cbdet"{_det_open}><summary>回测对比 · 规则</summary>
<div class="tblwrap"><table class="cbst"><thead><tr>
<th>方案</th><th>今日应持</th><th class="num">净值</th>
<th class="num">累计收益</th><th class="num">平均年收益</th>
<th class="num">最大回撤</th><th class="num">Calmar</th>
</tr></thead><tbody>{body}</tbody></table></div>
{_wr_html}
<div class="cbsn">{concl}
<span class="dimtxt">　<b>默认口径＝第一行 D3+P3+抄底+电力MA60+低吸B</b>：D3＝换出时亏≥3% 空仓 5 日；P3＝头名 ROC60 进自身历史 95 分位空仓 20 日；{(f"<b>空仓期均自动转持 {CASH_PROXY} 国债ETF</b>（2026-11-01 起，不再是现金 0 收益）；") if CASH_PROXY else ""}
抄底＝主选池动横20 全为负时换持末位{("、同标的 " + str(bl.LIVE_COMPOSITE["weak_cd"]) + " 日内不重复") if bl.LIVE_COMPOSITE.get("weak_cd", 0) else ""}（池内少于 {bl.LIVE_COMPOSITE.get("weak_min_pool", 0)} 只不做{(("、末位 60 日下行波动率须 ≤" + str(int(bl.LIVE_COMPOSITE.get("weak_max_vol") or 0)) + "%") if bl.LIVE_COMPOSITE.get("weak_max_vol", 0) else "")}）。
{(f"低吸＝<b>空仓期补仓</b>（阈值 {bl.LIVE_COMPOSITE.get('dip5_thr'):.0f}% / 持 {int(bl.LIVE_COMPOSITE.get('dip5_hold', 5))} 日 / 独立止损 {bl.LIVE_COMPOSITE.get('dip5_stop_pct', 0)*100:.0f}%，详见下方 ② 卡片）；") if bl.LIVE_COMPOSITE.get("dip5_thr") is not None else ""}
<b>优先级：D3/P3 冷却 &gt; 抄底 &gt; 低吸 &gt; 轮动</b>——抄底持仓期不是空仓，低吸自动不触发，两者不会抢同一笔仓位。
详细规则与触发明细见下方 ② 的卡片。
{(f"<br><b>口径</b>：本表净值/最大回撤按<b>连续净值</b>统计至最新交易日，<b>含在线补数段</b>（长历史 CSV 止于 {p3.get('hist_end')}）；"
  f"仅 CSV 区间（至 {p3.get('hist_end')}）的历史最大回撤为 <b>{p3.get('mdd_hist'):.2f}%</b>。"
  f"两者差异来自补数段的真实行情，非拼接跳变（逐日对账 MAE 0.005pp）。成本＝<b>单边万1</b>（往返 0.02%）。")
 if p3.get('mdd_hist') is not None else ""}</span>{_slip_line}</div>
</details>
</div>
{sub_html}
{_pd_html}
{_wstate_bar}{_dip_bar}</div>"""
    except Exception:                          # noqa: BLE001
        return ""


def _p3_card_html(p3, recent, cost):
    """渲染 ② 板块里的「D3+P3 止盈」参考卡（与 D3 卡并列）。

    **主口径 = D3 + P3 叠加**（2026-10-25 用户拍板的现行组合）。两条规则互相独立：
      · D3 单笔止损：某笔换出时亏 ≥3% → 空仓 5 日（看盈亏）
      · P3 追高止盈：头名 ROC60 进自身滚动 95 分位 → 空仓 20 日（不看盈亏）
    P3 本身**不是** D3 的延伸；卡片额外保留「仅 P3（不挂 D3）」一行作参照。
    本卡回答「要不要把基础轮动换成 D3+P3」，因此主对比基准是**基础轮动**。
    任何异常都降级成一行提示，绝不影响 ② 主体。
    """
    try:
        if not p3:
            return ""
        if not p3.get("ok"):
            return (f'<style>{_D3_CSS}</style><div class="d3card p3">'
                    f'<div class="d3hd"><span class="d3tag">D3+P3 止盈 · 参考</span></div>'
                    f'<div class="d3rule">本次未能计算：'
                    f'{html.escape(str(p3.get("error", "未知原因")))}</div></div>')

        def col(v):
            return RED if v > 0 else GREEN

        # 「口径」行里抄底那一截（2026-11-01 补）：卡片标题写着「D3+P3+抄底」，
        # 但口径行原先只列了 D3 / P3 两条，漏掉抄底与波动率闸门，页面自相矛盾。
        _weak_meta = ""
        if bl.LIVE_COMPOSITE.get("weak_mode"):
            _vmv = float(bl.LIVE_COMPOSITE.get("weak_max_vol") or 0)
            _weak_meta = (" + 抄底（全池动横20 全负→末位"
                          + (f"，60 日下行波动率≤{_vmv:.0f}%" if _vmv > 0 else "")
                          + "）")

        IMP, WOR = "#3d57e5", "#b3351a"
        base = p3.get("base") or {}
        d3 = p3.get("d3") or {}
        p3o = p3.get("p3only") or {}
        # 2026-10-26 用户要求：正文不再体现「基础策略（原始轮动）」——
        # 它只是底座，不是现在在用的东西。差值改为「叠加 D3 相对仅 P3 的增量」。
        up = p3["total"] - p3o.get("total", 0)
        um = p3["mdd"] - p3o.get("mdd", 0)        # 更接近 0 = 回撤更浅 = 改善
        # ---- 抄底「何时卖出」说明（2026-10-28 按口径自动切换）----
        # E3 接入后旧文案（隔夜短打 / 靠 D3 兜底）全部失效，必须跟着引擎常量走，
        # 避免以后改回旧口径时页面说错话。⚠️ HTML 属性一律用单引号，别用 \" 转义。
        _lc = bl.LIVE_COMPOSITE
        _lock_on = bool(_lc.get("weak_exit_ma20") or (_lc.get("weak_exit_days") or 0) > 0)
        if _lock_on:
            _ex_parts = []
            if _lc.get("weak_exit_ma20"):
                _ex_parts.append("收盘<b>回到自身 MA20 上方</b>"
                                 "（主要出口，实测 13/16 次）")
            if (_lc.get("weak_exit_days") or 0) > 0:
                _ex_parts.append(f"持满 <b>{int(_lc['weak_exit_days'])} 个交易日</b>"
                                 f"（兜底出口，实测 3/16 次）")
            if _lc.get("weak_exit_pos"):
                _ex_parts.append("池内出现动横20 ≥ 0 的标的（轮动转正）")
            _weak_exit_txt = (
                "<b>抄底持仓何时卖出</b>（锁定期规则，2026-10-28 起）："
                "抄底买入后进入锁定期，期内 <b>D3 / P3 都不介入</b>，"
                "满足下列任一条件即换回<b>当日第 1 名</b>：<br>"
                + "；<br>".join(f"{'①②③④'[i]} {t}" for i, t in enumerate(_ex_parts))
                + "。<br><span class='dimtxt'>实测：持有中位 <b>6 个交易日</b>、"
                  "单笔收益中位 <b>+2.52%</b>、胜率 <b>75%</b>、"
                  "最大单笔 <b>−3.83%</b>。"
                  "不再按「池内转正 / 末位换人」离场 —— 实测加「转正」出口"
                  "反而少 2.3 净值。代价：抄底那笔亏到 3% 也不止损了"
                  "（等回 MA20 或满 10 日）。</span><br>")
        else:
            _weak_exit_txt = (
                "<b>抄底持仓何时卖出</b>（每天收盘按顺序判断）："
                "① 池内<b>不再全负</b>（有标的动横20 ≥ 0）→ 次日换回<b>当日第 1 名</b>；"
                "② 仍全负但<b>末位换人</b> → 换到<b>新的末位</b>；"
                "③ 仍全负且末位没变 → <b>继续持有</b>，但受 D3 约束："
                "<b>亏 ≥3% 即止损空仓 5 日</b>。<br>")
        if p3["active"]:
            rem = (f"还剩 <b>{p3['remain']}</b> 个交易日"
                   if p3.get("remain") is not None else "")
            back = html.escape(str(p3.get("back") or "\u2014"))
            _csr = p3.get("cash_src")
            _cun = (p3.get("cash_until") or p3.get("cash_note") or "")
            if _csr == "D3":
                state = (f'<span class="d3badge on">空仓中 · D3 单笔止损触发</span>'
                         f'{html.escape(str(p3.get("cash_reason") or ""))} → '
                         f'<b>空仓 5 个交易日</b>，{_cun} 收盘回场')
                act = ((f'今天收盘卖出、换持 <b>{CASH_PROXY} 国债</b>；'
                        '回场日以每日报告更新（按当日排名第 1 名买回）。') if CASH_PROXY else
                       ('今天收盘卖出清仓；回场日以每日报告更新'
                        '（按当日排名第 1 名买回）。'))
            elif _csr == "P3":
                state = (f'<span class="d3badge on">空仓中 · P3 追高止盈触发</span>'
                         f'{html.escape(str(p3.get("cash_reason") or ""))} → '
                         f'<b>空仓 20 个交易日</b>，{_cun} 收盘回场')
                act = ((f'今天收盘卖出、换持 <b>{CASH_PROXY} 国债</b>；'
                        '回场日以每日报告更新（按当日排名第 1 名买回）。') if CASH_PROXY else
                       ('今天收盘卖出清仓；回场日以每日报告更新'
                        '（按当日排名第 1 名买回）。'))
            else:
                state = (f'<span class="d3badge on">空仓中</span>'
                         f'D3+P3 组合此刻要求<b>空仓</b>，{rem}，约 <b>{back}</b> 收盘回场')
                act = ((f'若按 D3+P3 执行：<b>今天收盘应卖出、换持 {CASH_PROXY} 国债</b>，'
                        f'到 <b>{back}</b> 收盘再按当日头名买回。') if CASH_PROXY else
                       (f'若按 D3+P3 执行：<b>今天收盘应卖出、转入空仓</b>，'
                        f'到 <b>{back}</b> 收盘再按当日头名买回。'))
        elif p3.get("same_base"):
            # 2026-10-28 用户要求：不再提「基础轮动」——既然只用这一套口径，
            # 拿基础策略做对照只会让人分心。
            state = (f'<span class="d3badge off">持仓已一致</span>'
                     f'今日持 <b>{html.escape(p3["hold_name"])}</b>，<b>无需任何动作</b>')
            act = ("今天<b>不用操作</b>。"
                   "D3 / P3 / 抄底 三条规则各自独立判定，谁触发谁生效。")
        else:
            # ★ 2026-10-29（用户指出歧义）：只要「今日该持」≠「基础轮动头名」，
            #   这段每天都会输出「今天应调整为 X」——可实际上昨天就已经持有 X 了，
            #   连着几天读会误以为天天都要动手。改为与**上一交易日实际持仓**比较：
            #     已持有 → 「无需调整，继续持有（自 X 起）」
            #     确实要换 → 才说「今天应调整为 X」
            _prev = p3.get("prev_hold")
            _same_prev = bool(_prev) and _prev == p3.get("hold")
            if _same_prev:
                _ws = p3.get("weak_state") or {}
                _since = (f'（自 <b>{_ws["entry_date"]}</b> 建仓，锁定期内不随头名换仓）'
                          if _ws.get("entry_date") else "")
                state = (f'<span class="d3badge off">持仓维持</span>'
                         f'按现行口径继续持 <b>{html.escape(p3["hold_name"])}</b>')
                act = (f'今天<b>无需调整</b>，继续持有 '
                       f'<b>{html.escape(p3["hold_name"])}</b>{_since}。')
            else:
                state = (f'<span class="d3badge on">今日调整</span>'
                         f'按现行口径应持 <b>{html.escape(p3["hold_name"])}</b>')
                act = f'今天应调整为 <b>{html.escape(p3["hold_name"])}</b>。'

        def _n(v, unit="%", sign=True):
            """None/NaN 统一显示「—」，避免卡片出现 nan。"""
            if not isinstance(v, (int, float)) or v != v:
                return "—"
            return f"{v:+.2f}{unit}" if sign else f"{v:.2f}{unit}"

        def _c2(v):
            """None/NaN 一律灰色，其余红涨绿跌。"""
            return col(v) if (isinstance(v, (int, float)) and v == v) else "#98a1ad"

        rows_last = ""
        for x in (p3.get("last") or []):
            _p = x.get("pct")
            _pcell = (f'<span style="color:{CLR_P3};font-weight:700">{_p:.1f} 分位</span>'
                      if isinstance(_p, (int, float)) and _p == _p else "—")
            _head_cell = (f'{html.escape(str(x.get("head_name") or "—"))}'
                          f'<span class="dimtxt"> {html.escape(str(x.get("head") or ""))}</span>')
            _sell_cell = (f'{html.escape(str(x.get("name") or "—"))}'
                          f'<span class="dimtxt"> {html.escape(str(x.get("code") or ""))}</span>')
            if x.get("head") == x.get("code"):
                _sell_cell += '<span class="dimtxt">（同上）</span>'
            # 本次事件表现（2026-10-29 用户要求）：该笔赚了多少 / 同期上证 / 超额；
            # 空仓格里再补一行「空仓期上证」，说明这 20 天躲过（或错过）了多少。
            _bc = x.get("bench_cool")
            _bc_txt = (f'<br><span class="dimtxt">上证 {_n(_bc)}</span>'
                       if isinstance(_bc, (int, float)) and _bc == _bc else "")
            rows_last += (
                f'<tr><td class="mono">{html.escape(str(x["date"]))}</td>'
                f'<td>{_head_cell}</td>'
                f'<td class="num" style="color:{CLR_P3};font-weight:700">{_n(x.get("roc"))}</td>'
                f'<td class="num">{_pcell}</td>'
                f'<td>{_sell_cell}</td>'
                f'<td class="num" style="color:{_c2(x.get("hold_ret"))};font-weight:600">'
                f'{_n(x.get("hold_ret"))}</td>'
                f'<td class="num" style="color:{_c2(x.get("bench_hold"))}">'
                f'{_n(x.get("bench_hold"))}</td>'
                f'<td class="num" style="color:{_c2(x.get("excess"))};font-weight:600">'
                f'{_n(x.get("excess"))}</td>'
                f'<td class="num">{x["days"]} 日{_bc_txt}</td>'
                f'<td class="mono">{html.escape(str(x["until"]))}</td></tr>')
        if not rows_last:
            rows_last = '<tr><td colspan="10" class="dimtxt">区间内没有触发</td></tr>'

        # 平均年收益（2026-11-03 用户要求）：同一窗口的总收益按 244 交易日/年折算，
        # 与「累计」并排 —— 累计 900% 听着抽象，年化 40% 才知道「一年赚多少」。
        try:
            _nd = len(p3["navs"]) - 1
        except Exception:                      # noqa: BLE001
            _nd = None
        _ann = _ann_pct(p3.get("total"), _nd)
        _ann_cell = (f'<td class="num" style="color:{col(_ann)};font-weight:600">'
                     f'{_ann:+.2f}%</td>' if _ann is not None
                     else '<td class="num dimtxt">—</td>')

        # ---- 低吸小节（2026-11-27 用户要求：从首屏下沉到这里）----
        # 不持有低吸仓时，首屏不再显示「N=5 · 38 次」这种说明性信息；
        # 改为在本卡片的规则区展示，需要时点开就能看到阈值/止损/历史表现。
        _dip_block = ""
        try:
            _dthr = p3.get("dip5_thr")
            if _dthr is not None:
                _dstop = p3.get("dip5_stop_pct")
                _dhold = int(p3.get("dip5_hold_n") or
                             bl.LIVE_COMPOSITE.get("dip5_hold", 5))
                _dlg = p3.get("dip5_log") or []
                _drets = [x.get("ret") for x in _dlg
                          if isinstance(x.get("ret"), (int, float))]
                _davg = (sum(_drets) / len(_drets)) if _drets else None
                _dwin = (sum(1 for r in _drets if r > 0) / len(_drets) * 100) if _drets else None
                _dact = bool(p3.get("dip5_active"))
                _dday = p3.get("dip5_day")
                _dstop_txt = (f"独立止损 <b>{_dstop*100:.0f}%</b>"
                              if isinstance(_dstop, (int, float)) and _dstop > 0
                              else "无独立止损")
                _dstat = (f'<span class="d3badge on">持有中 {int(_dday)}/{_dhold}</span>'
                          f'当前持 <b>{html.escape(str(p3.get("dip5_code") or ""))} '
                          f'{html.escape(str(p3.get("dip5_name") or ""))}</b>'
                          if (_dact and isinstance(_dday, (int, float))) else
                          '<span class="d3badge off">未触发</span>今日无低吸持仓')
                _dperf = (f'历史 <b>{len(_dlg)}</b> 笔 ｜ 单笔均值(毛) '
                          f'<b>{_davg:+.2f}%</b> ｜ 胜率 <b>{_dwin:.0f}%</b>'
                          if _davg is not None else "历史未触发")
                _dip_block = f"""<div class="d3state">{_dstat}</div>
  <div class="d3rule" style="margin-top:6px">
  <b>空仓期低吸</b>（第四条规则，2026-11-26 接入）：轮动本来就要空仓、且<b>当前已空仓</b>时，
  若主选池任一只 5 日跌幅 ≤ <b>{_dthr:.0f}%</b>，则先选跌幅最大的标的，按<b>低吸专用B</b>确定持仓，持 <b>{_dhold}</b> 个交易日后回国债。
  <br>候选20日动量为负且20日年化波动率高于35%时，在合格轮动池中选择与它近60日收益相关性低于0.3、20日动量为正且最高的标的。找不到时保留原候选。<br>
  {_dstop_txt}：相对建仓价、不占 D3 冷却、防守期也生效；基线回场可提前释放。<br>
  <span class="dimtxt">优先级 <b>D3/P3 冷却 &gt; 抄底 &gt; 低吸 &gt; 轮动</b>；{_dperf}。
  实盘：尾盘或 T+1 开盘成交，赶不上就放弃本笔（次日收盘买不如不做）。</span></div>"""
        except Exception:                      # noqa: BLE001
            _dip_block = ""

        return f"""<style>{_D3_CSS}</style>
<div class="d3card p3">
  <div class="d3hd">
    <span class="d3tag">D3 + P3 + 抄底 + 电力MA60 + 低吸B · 默认口径</span>
    <span class="d3off">当前<b>默认执行组合</b> —— 今日操作与年度主柱均按此给出；下表按本口径回测（含换仓成本）</span>
  </div>
  <details class="d3rd"><summary>规则定义（D3 / P3 / 抄底）</summary>
  <div class="d3rule">主口径 = <b>三条独立规则</b>（各判各的、独立计时，
  目标持仓优先级 D3 &gt; P3 &gt; 抄底；<b>抄底锁定期内 D3 / P3 让位</b>）：<br>
  ① <b>D3 单笔止损</b>（看盈亏）：某笔在换出时相对建仓价亏损 ≥3% ⇒ 空仓 5 个交易日{(f"（<b>空仓期均转持 {CASH_PROXY} 国债ETF</b>）") if CASH_PROXY else ""}；<br>
  ② <b>P3 追高止盈</b>（不看盈亏）：<b>头名的 60 日动量（ROC60）冲进它自身历史的 95 分位</b>
  ——即已涨到「历史极高位」、动量透支 ⇒ 空仓 20 个交易日{(f"（<b>同上，空仓期同样转持 {CASH_PROXY} 国债ETF</b>）") if CASH_PROXY else ""}；<br>
  ③ <b>抄底</b>（三道前置条件）：主选池 <b>全部</b> 标的动横20 都为负 ⇒ 当日换持<b>排名最后一名</b>
  （不是倒数第二）；{("同一标的 " + str(bl.LIVE_COMPOSITE["weak_cd"]) + " 个交易日内不重复抄底；") if bl.LIVE_COMPOSITE.get("weak_cd", 0) else ""}
  池内可用标的少于 {bl.LIVE_COMPOSITE.get('weak_min_pool', 0)} 只时不做（小池子最弱恒为同一只，会连买暴跌品）；
  {(("<b>末位标的 60 日<u>下行</u>波动率须 ≤" + str(int(bl.LIVE_COMPOSITE.get("weak_max_vol") or 0))
     + "%</b>，超过则不抄底 —— 下行波动率<b>只统计下跌日</b>的波动，把「涨出来的波动」剔除，"
     "所以大涨推高总波动时不会误拦（2026-11-04 起）；"
     "历史上 17 笔里仅 588170（下行 46.2%）被此闸门拦下，而它正是唯一两位数亏损那笔。")
    if bl.LIVE_COMPOSITE.get("weak_max_vol", 0) else "")}<br>
  {_weak_exit_txt}
  到期都按当日排名第 1 名恢复；只改「多久之后回来」，<b>不改卖出条件、不改选股</b>。
  <span class="dimtxt">三条规则互不替代；下表即为现行口径在该窗口的历史表现。</span></div>
  </details>
  <div class="d3state">{state}</div>
  <div class="tblwrap"><table class="d3tbl"><thead><tr>
    <th>同一窗口（{recent.get('base', '')} → {html.escape(str(recent.get('asof', '')))}）</th>
    <th class="num">净值</th><th class="num">区间收益</th>
    <th class="num" title="区间总收益按 244 个交易日/年折算的几何平均年收益，与「净值」同一口径">平均年收益</th>
    <th class="num">最大回撤</th><th class="num">夏普</th><th class="num">Calmar</th></tr></thead><tbody>
    <tr class="hi"><td><b>D3+P3+抄底+电力MA60+低吸B（现行口径）</b></td>
      <td class="num">{p3['final']:.4f}</td>
      <td class="num" style="color:{col(p3['total'])}">{p3['total']:+.2f}%</td>
      {_ann_cell}
      <td class="num" style="color:#42474f">{p3['mdd']:.2f}%</td>
      <td class="num">{p3.get('sharpe') or 0:.2f}</td>
      <td class="num">{p3.get('calmar') or 0:.2f}</td></tr>
  </tbody></table></div>
  <div class="d3meta">
    <span>P3 触发 <b>{p3['roc_n']}</b> 次</span>
    <span>P3 累计空仓 <b>{p3['roc_days_total']}</b> 个交易日</span>
    <span>换仓 <b>{p3['trades_n']}</b> 笔</span>
    <span>口径 <b>D3 亏≥{int(p3.get('thr', 0.03) * 100)}% 空仓 5 日 + ROC{p3['n']} 滚动 {p3['q']*100:.0f} 分位 空仓 {p3['days']} 日{_weak_meta}</b></span>
  </div>
  <div class="d3last">
    <div class="cap">最近 {len(p3.get('last') or [])} 次追高止盈事件</div>
    <div class="tblwrap"><table class="d3tbl sm"><thead><tr>
      <th>触发日（＝清仓日）</th>
      <th title="当日动横20 排名第 1 名；P3 看的是它的 ROC60">触发依据 · 当日头名</th>
      <th class="num" title="当日头名的 60 日动量">该头名 ROC60</th>
      <th class="num" title="该 ROC60 在自身扩张历史中的百分位；触发线 95，故必然 ≥95">自身历史分位</th>
      <th>当日卖出（当时持仓）</th>
      <th class="num" title="被止盈那一笔的持仓段收益（策略净值口径，已含双边成本）">本次持仓</th>
      <th class="num" title="与该笔持仓完全同窗口的上证指数涨跌">同期上证</th>
      <th class="num" title="本次持仓 − 同期上证">超额</th>
      <th class="num" title="空仓交易日数；下方小字为这 20 天上证的涨跌（空仓期转持 {CASH_PROXY} 国债，收益≈国债涨幅）">空仓</th>
      <th>回场日</th></tr></thead>
      <tbody>{rows_last}</tbody></table></div>
    <div class="sub" style="margin-top:6px;font-size:11px;line-height:1.6">
    <b>三件事别混</b>：①「触发依据 · 当日头名」= 当天动横20 排名第 1 名，P3 判定的是<b>它的</b> ROC60 有没有进自身历史 95 分位；
    ②「当日卖出」= 你那时<b>实际持有的</b>那只 —— 因为冷却/未换仓，它可能不是当日头名，两者不同是正常的；
    ③ <b>触发日＝清仓日</b>：当天收盘判定、当天收盘清仓，次日起空仓{(f"（<b>空仓期转持 {CASH_PROXY} 国债</b>，2026-11-01 起）") if CASH_PROXY else ""}；<b>回场日</b> = 空仓满 {p3['days']} 个交易日后那天，按当日动横20 第 1 名买回。
    <br>「自身历史分位」= 该值在该标的自身扩张历史里排第几（0~100），触发线固定 95，所以必然 ≥95；越接近 100 说明当时涨得越极端。
    <br>「本次持仓 / 同期上证 / 超额」= 被止盈那一笔从建仓到清仓的收益、同一窗口的上证涨跌、两者之差
    （策略收益含双边成本 {cost*100:.2f}%）；「空仓」格里的小字是<b>空仓期</b>的上证涨跌 ——
    空仓期{(f"转持 {CASH_PROXY} 国债，只拿≈国债涨幅" ) if CASH_PROXY else "收益为 0"}，
    所以上证为正 = 这 20 天躲过了上涨（代价），为负 = 躲过了下跌（收益）。</div>
  </div>
  <div class="d3sw">{act}</div>
  {_dip_block}
  <div class="d3foot">数据与本节同源：同一次回测、同基点、同双边成本 {cost*100:.2f}%（单边万1），
  相对<b>基础策略</b>增加电力MA60、低吸专用B及「亏≥3% 空仓 5 日」+「头名 ROC60 进 95 分位空仓 20 日」+ 抄底 + 低吸。回测口径，非实盘成交。<br>
  信号实测：ROC60 触发后头名未来 20 日中位 <b>−4.11%</b>、胜率仅 <b>37%</b>（动量透支）。
  <span class="dimtxt">口径已内置于引擎（etf_backtest_long.LIVE_COMPOSITE），
  改规则只改那一处。</span></div>
</div>
"""
    except Exception as e:                     # noqa: BLE001
        return (f'<style>{_D3_CSS}</style><div class="d3card p3">'
                f'<div class="d3hd"><span class="d3tag">D3+P3 止盈 · 参考</span></div>'
                f'<div class="d3rule">渲染失败：{html.escape(f"{type(e).__name__}: {e}")}</div></div>')


def _d3_card_html(d3, recent, cost):
    """渲染 ② 板块里的「D3 单笔止损」参考卡。任何异常都降级成一行提示，绝不影响 ② 主体。"""
    try:
        if not d3:
            return ""
        if not d3.get("ok"):
            return (f'<style>{_D3_CSS}</style><div class="d3card">'
                    f'<div class="d3hd"><span class="d3tag">D3 单笔止损 · 参考</span></div>'
                    f'<div class="d3rule">本次未能计算：'
                    f'{html.escape(str(d3.get("error", "未知原因")))}</div></div>')

        def col(v):
            return RED if v > 0 else GREEN

        IMP, WOR = "#3d57e5", "#b3351a"        # 改善 / 恶化
        up = d3["total"] - d3["base"]["total"]
        um = d3["mdd"] - d3["base"]["mdd"]     # 更接近 0 = 回撤更浅 = 改善
        base_txt = "\u2014"
        if d3["active"]:
            rem = (f"还剩 <b>{d3['remain']}</b> 个交易日"
                   if d3.get("remain") is not None else "")
            back = html.escape(str(d3.get("back") or "\u2014"))
            state = (f'<span class="d3badge on">冷却中</span>'
                     f'D3 此刻要求<b>空仓</b>，{rem}，约 <b>{back}</b> 收盘回场')
            act = (f'若按 D3 执行：<b>今天收盘应卖出、转入空仓</b>，'
                   f'到 <b>{back}</b> 收盘再按当日头名买回。')
        elif d3["same"]:
            state = (f'<span class="d3badge off">与现方案一致</span>'
                     f'今日两者都持 <b>{html.escape(d3["hold_name"])}</b>，<b>无需任何动作</b>')
            act = ("若按 D3 执行：今天<b>不用操作</b>。"
                   "区别只在某笔亏损 ≥3% 换出时，多空仓 5 个交易日再回来。")
        else:
            state = (f'<span class="d3badge on">持仓不同</span>'
                     f'D3 持 <b>{html.escape(d3["hold_name"])}</b> ／ '
                     f'现方案持 <b>{html.escape(d3["base_hold_name"])}</b>')
            act = f'若按 D3 执行：今天应调整为 <b>{html.escape(d3["hold_name"])}</b>。'

        rows_last = "".join(
            f'<tr><td class="mono">{html.escape(str(x["date"]))}</td>'
            f'<td>{html.escape(str(x["name"]))}</td>'
            f'<td class="num" style="color:{col(x["ret"])}">{x["ret"]:+.2f}%</td>'
            f'<td class="num">{x["days"]} 日</td>'
            f'<td class="mono">{html.escape(str(x["until"]))}</td></tr>'
            for x in d3.get("last") or [])
        if not rows_last:
            rows_last = '<tr><td colspan="5" class="dimtxt">区间内没有触发</td></tr>'

        return f"""<style>{_D3_CSS}</style>
<div class="d3card">
  <div class="d3hd">
    <span class="d3tag">D3 单笔止损 · 参照</span>
    <span class="d3off">当前<b>参照组合</b> —— 非默认口径。下表两条线<b>同为「基础策略」</b>，只差 D3 一个变量，
    因此「差（D3 − 现方案）」可<b>单独归因于 D3</b>；现行默认口径是 D3+P3+抄底+电力MA60+低吸B（见上方 ① 表第一行），不是这里的任何一条。</span>
  </div>
  <details class="d3rd"><summary>规则定义（D3）</summary>
  <div class="d3rule">规则：轮动期内，任一笔在<b>换出时</b>相对建仓价亏损 ≥{d3['thr']*100:.0f}%，
  就不立刻买入新头名，改为<b>空仓 {d3['days']} 个交易日</b>，之后按当日排名第 1 名恢复。
  只改「卖出后多久回来」，<b>不改卖出条件、不改选股</b>。</div>
  </details>
  <div class="d3state">{state}</div>
  <div class="tblwrap"><table class="d3tbl"><thead><tr>
    <th>同一窗口（{recent.get('base', '')} → {html.escape(str(recent.get('asof', '')))}）</th>
    <th class="num">净值</th><th class="num">区间收益</th>
    <th class="num">最大回撤</th><th class="num">夏普</th></tr></thead><tbody>
    <tr><td>基础策略（未开 D3/P3/抄底/低吸）</td>
      <td class="num">{d3['base']['final']:.4f}</td>
      <td class="num" style="color:{col(d3['base']['total'])}">{d3['base']['total']:+.2f}%</td>
      <td class="num" style="color:#42474f">{d3['base']['mdd']:.2f}%</td>
      <td class="num">{d3['base'].get('sharpe') or 0:.2f}</td></tr>
    <tr class="hi"><td><b>D3 单笔止损（若切换）</b></td>
      <td class="num">{d3['final']:.4f}</td>
      <td class="num" style="color:{col(d3['total'])}">{d3['total']:+.2f}%</td>
      <td class="num" style="color:#42474f">{d3['mdd']:.2f}%</td>
      <td class="num">{d3.get('sharpe') or 0:.2f}</td></tr>
    <tr><td class="dimtxt">差（D3 − 现方案）</td>
      <td class="num dimtxt">{d3['final']-d3['base']['final']:+.4f}</td>
      <td class="num" style="color:{IMP if up > 0 else WOR};font-weight:700">{up:+.2f}pp</td>
      <td class="num" style="color:{IMP if um > 0 else WOR};font-weight:700">{um:+.2f}pp</td>
      <td class="num dimtxt">—</td></tr>
  </tbody></table></div>
  <div class="d3meta">
    <span>累计触发 <b>{d3['cool_n']}</b> 次</span>
    <span>累计空仓 <b>{d3['cool_days']}</b> 个交易日（占 {d3['cash_pct']:.1f}%）</span>
    <span>换仓 <b>{d3['trades_n']}</b> 笔</span>
  </div>
  <div class="d3last">
    <div class="cap">最近 {len(d3.get('last') or [])} 次冷却事件</div>
    <div class="tblwrap"><table class="d3tbl sm"><thead><tr><th>触发日</th><th>被换出标的</th>
      <th class="num">该笔亏损</th><th class="num">空仓</th><th>回场日</th></tr></thead>
      <tbody>{rows_last}</tbody></table></div>
  </div>
  <div class="d3sw">{act}</div>
  <div class="d3foot">数据与本节同源：同一次回测、同基点、同双边成本 {cost*100:.2f}%（单边万1）。
  两条线<b>均为「基础策略」</b>（未开 P3 / 抄底 / 低吸），只是把「亏损 ≥3% 就空仓 5 日」这一条打开
  ⇒ 差异可<b>单独归因于 D3</b>。回测口径，非实盘成交。<br>
  想启用时：照上面「若按 D3 执行」那一句做即可，<b>不需要改代码</b>；不启用就忽略本卡。</div>
</div>
"""
    except Exception as e:                     # noqa: BLE001
        return (f'<style>{_D3_CSS}</style><div class="d3card">'
                f'<div class="d3hd"><span class="d3tag">D3 单笔止损 · 参考</span></div>'
                f'<div class="d3rule">渲染失败：{html.escape(f"{type(e).__name__}: {e}")}</div></div>')



# ---------------------------------------------------------------- 数据读取
def price_divisor(code: str) -> float:
    """通达信 .day 价格整数还原除数: 基金/ETF 为 x1000, 其余(股票)为 x100。"""
    return 1000.0 if code[:1] in ("1", "5") else 100.0


def find_tdx_root(user_root=None):
    if user_root:
        return user_root if os.path.isdir(user_root) else None
    env = os.environ.get("TDX_ROOT")
    if env and os.path.isdir(env):
        return env
    for c in DEFAULT_TDX_CANDIDATES:
        if os.path.isdir(os.path.join(c, "vipdoc")):
            return c
    return None


def day_file_path(tdx_root, code):
    mkt = "sz" if code[:1] in ("0", "1", "2", "3") else "sh"
    order = [mkt, "sh" if mkt == "sz" else "sz"]
    for m in order:
        p = os.path.join(tdx_root, "vipdoc", m, "lday", f"{m}{code}.day")
        if os.path.exists(p):
            return p
    return None


def read_day(path, divisor=1000.0, want=120):
    """读取 .day (32字节/条) 末尾 want 条, 返回 [(date_str, close), ...] 升序。"""
    size = os.path.getsize(path)
    n = size // 32
    if n == 0:
        return []
    take = min(want, n)
    with open(path, "rb") as f:
        f.seek((n - take) * 32)
        buf = f.read(take * 32)
    out = []
    for i in range(take):
        rec = buf[i * 32:(i + 1) * 32]
        d, o, h, l, c, amt, vol, _ = struct.unpack("<5if2i", rec)
        y, mo, dy = d // 10000, (d // 100) % 100, d % 100
        out.append((f"{y:04d}-{mo:02d}-{dy:02d}", c / divisor))
    return out


def load_pool(path):
    pool = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            code = (row.get("code") or "").strip()
            if not code:
                continue
            pool.append((code,
                         (row.get("name") or "").strip(),
                         (row.get("role") or "").strip().lower()))
    return pool


def build_panel_from_tdx(pool, tdx_root, want, want_by_code=None):
    """返回 (DataFrame[date,code,close,name,role], info_log, info_by_code)。

    want_by_code: {code: n} 可为个别标的指定更多历史 (如防守位算 MA200 需 200+ 根)。
    """
    want_by_code = want_by_code or {}
    recs, info, info_by_code = [], [], {}
    for code, name, role in pool:
        p = day_file_path(tdx_root, code)
        if not p:
            line = f"[MISSING] {code} {name}: 通达信里找不到 .day 文件"
            info.append(line)
            info_by_code[code] = line
            continue
        rows = read_day(p, price_divisor(code), want_by_code.get(code, want))
        if not rows:
            line = f"[EMPTY] {code} {name}: .day 无数据"
            info.append(line)
            info_by_code[code] = line
            continue
        for d, c in rows:
            recs.append(dict(date=d, code=code, close=c, name=name, role=role))
        line = f"[OK] {code} {name}: {len(rows)} 条, 最新 {rows[-1][0]} 收 {rows[-1][1]:.3f}"
        info.append(line)
        info_by_code[code] = line
    df = pd.DataFrame(recs)
    df["date"] = pd.to_datetime(df["date"])
    return df, info, info_by_code


# ---------------------------------------------------------------- HTML
def _fmt(v, pct=True, sign=True, nd=2):
    if v is None or (isinstance(v, float) and v != v):
        return "-"
    s = f"{v:+.{nd}f}" if sign else f"{v:.{nd}f}"
    return s + ("%" if pct else "")


def _color(v):
    if v is None or v != v:
        return "#666"
    return RED if v > 0 else (GREEN if v < 0 else "#666")


def _ann_pct(total_pct, n_days):
    """区间总收益(%) → 平均年收益(%)，按 244 个交易日/年折算。

    与 etf_backtest_long.stats() 的 ann 口径完全一致（同一个 244 常数），
    所以「累计 +893.7% / 6.8 年 → 年化 +40.3%」在任何卡片上都对得上。
    """
    try:
        t = float(total_pct)
        n = float(n_days or 0)
        if n <= 0:
            return None
        return ((1.0 + t / 100.0) ** (244.0 / n) - 1.0) * 100.0
    except Exception:                          # noqa: BLE001
        return None


def _bg(v, vmax):
    """阶梯单元格热力底色 (红正绿负, 淡色)。"""
    if v is None or v != v or vmax <= 0:
        return "#fff"
    a = min(abs(v) / vmax, 1.0) * 0.55
    if v > 0:
        return f"rgba(212,56,13,{a:.3f})"
    if v < 0:
        return f"rgba(15,157,88,{a:.3f})"
    return "#fff"


# ------------------------------------------------- 盘中实时（联网，可选）
EM_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
EM_FIELDS = "f2,f3,f12,f14,f18,f124"   # 最新价/涨跌幅/代码/名称/昨收/行情时间戳


def bj_now(now=None):
    """取【北京时间】(A股作息基准)。本机可能在南非 UTC+2，必须显式转换。"""
    base = now or datetime.now()
    if base.tzinfo is None:
        base = base.astimezone()          # naive 视为本机时间
    return base.astimezone(timezone(timedelta(hours=8)))


def _em_secid(code: str) -> str:
    """东财 secid: 沪市(5/6/9开头)=1.xxx, 深市(0/1/3开头)=0.xxx"""
    return ("1." if code[:1] in ("5", "6", "9") else "0.") + code


def _pfx(code: str) -> str:
    """腾讯/新浪前缀: sh510300 / sz159967"""
    return ("sh" if code[:1] in ("5", "6", "9") else "sz") + code


def _http_get(url, timeout, referer=None):
    import ssl as _ssl
    import urllib.request as _ur
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    if referer:
        h["Referer"] = referer
    ctx = _ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = _ssl.CERT_NONE
    with _ur.urlopen(_ur.Request(url, headers=h), timeout=timeout, context=ctx) as f:
        return f.read()


def _fetch_em(pool, timeout):
    """东方财富批量（JSON，含昨收/涨跌幅/行情时间戳）。"""
    import json as _json
    url = (f"{EM_URL}?secids={','.join(_em_secid(c) for c, _n, _r in pool)}"
           f"&fields={EM_FIELDS}&fltt=2&invt=2")
    obj = _json.loads(_http_get(url, timeout, "https://quote.eastmoney.com/")
                      .decode("utf-8"))
    diff = (obj.get("data") or {}).get("diff") or []
    out = {}
    for it in diff:
        code = str(it.get("f12") or "")
        px = it.get("f2")
        if not code or not isinstance(px, (int, float)) or px <= 0:
            continue
        prev, chg, ts = it.get("f18"), it.get("f3"), it.get("f124")
        out[code] = dict(price=float(px),
                         prev=float(prev) if isinstance(prev, (int, float)) else None,
                         chg=float(chg) if isinstance(chg, (int, float)) else None,
                         name=str(it.get("f14") or ""),
                         ts=int(ts) if isinstance(ts, (int, float)) else None)
    if not out:
        raise RuntimeError("东财返回空数据")
    return out


def _fetch_tx(pool, timeout):
    """腾讯行情（GBK，`~` 分隔；[3]最新 [4]昨收 [30]时间戳）。"""
    txt = _http_get("https://qt.gtimg.cn/q=" + ",".join(_pfx(c) for c, _n, _r in pool),
                    timeout).decode("gbk", "replace")
    out = {}
    for line in txt.split(";"):
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        k = key.strip()                        # v_sh510300
        if len(k) < 9:
            continue
        code = k[2:][2:]                       # -> 510300
        p = val.strip().strip('"').split("~")
        if len(p) < 6:
            continue
        try:
            px, prev = float(p[3]), float(p[4])
        except ValueError:
            continue
        if px <= 0:
            continue
        ts = None
        if len(p) > 30 and len(p[30]) >= 14:
            try:
                ts = int(datetime.strptime(p[30][:14], "%Y%m%d%H%M%S")
                         .replace(tzinfo=timezone(timedelta(hours=8))).timestamp())
            except ValueError:
                pass
        out[code] = dict(price=px, prev=prev or None,
                         chg=round((px / prev - 1) * 100, 2) if prev else None,
                         name=p[1], ts=ts)
    if not out:
        raise RuntimeError("腾讯返回空数据")
    return out


def _fetch_sina(pool, timeout):
    """新浪行情（GBK，逗号分隔；[2]昨收 [3]最新 [30][31]日期时间）。"""
    txt = _http_get("https://hq.sinajs.cn/list=" + ",".join(_pfx(c) for c, _n, _r in pool),
                    timeout, "https://finance.sina.com.cn").decode("gbk", "replace")
    out = {}
    for line in txt.split("\n"):
        if "=" not in line or '"' not in line:
            continue
        key, val = line.split("=", 1)
        code = key.strip().split("_")[-1]       # hq_str_sh510300
        if len(code) < 8:
            continue
        code = code[2:]                         # -> 510300
        p = val.strip().strip(";").strip('"').split(",")
        if len(p) < 6:
            continue
        try:
            prev, px = float(p[2]), float(p[3])
        except ValueError:
            continue
        if px <= 0:
            continue
        ts = None
        if len(p) > 31 and p[30] and p[31]:
            try:
                ts = int(datetime.strptime(p[30] + " " + p[31], "%Y-%m-%d %H:%M:%S")
                         .replace(tzinfo=timezone(timedelta(hours=8))).timestamp())
            except ValueError:
                pass
        out[code] = dict(price=px, prev=prev or None,
                         chg=round((px / prev - 1) * 100, 2) if prev else None,
                         name=p[0], ts=ts)
    if not out:
        raise RuntimeError("新浪返回空数据")
    return out


LIVE_SOURCES = [("东财", _fetch_em), ("腾讯", _fetch_tx), ("新浪", _fetch_sina)]


def _online(timeout=2.5):
    """快速探测外网可达性：任一行情域名可建立 TCP 连接即视为在线。

    目的：完全断网时不要在 3 个源上挨个等超时，直接走离线数据。
    """
    import socket as _s
    for host in ("push2.eastmoney.com", "qt.gtimg.cn", "hq.sinajs.cn"):
        try:
            _s.create_connection((host, 443), timeout=timeout).close()
            return True
        except Exception:                               # noqa: BLE001
            continue
    return False


def fetch_live_quotes(pool, timeout=5.0, retries=1):
    """多源实时行情（含盘中），任一源成功即返回。

    顺序 东财 → 腾讯 → 新浪，每源重试 retries 次（间隔递增）。
    实测东财批量偶发 HTTP 502，故必须多源容错。
    返回 (quotes, 源名)；全失败抛 RuntimeError（消息含各源错误）。
    """
    import time as _t
    errs = []
    for name, fn in LIVE_SOURCES:
        for k in range(retries):
            try:
                q = fn(pool, timeout)
                return q, name
            except Exception as e:                      # noqa: BLE001
                errs.append(f"{name}#{k + 1}:{type(e).__name__} {e}")
                _t.sleep(0.6 * (k + 1))
    raise RuntimeError(" ｜ ".join(errs[-4:]))


def apply_live(df, pool, quotes):
    """把实时价并入长表：本地缺当日 -> 追加；已有当日 -> 用实时价覆盖。"""
    today = pd.Timestamp(bj_now().strftime("%Y-%m-%d"))
    rows, added, updated, skipped = [], [], [], []
    for code, name, role in pool:
        q = quotes.get(code)
        if not q:
            skipped.append(code)
            continue
        sub = df[df["code"] == code]
        if not len(sub):
            skipped.append(code)
            continue
        last = sub["date"].max()
        if last < today:
            rows.append(dict(date=today, code=code, close=q["price"],
                             name=name, role=role))
            added.append(code)
        elif last == today:
            df.loc[(df["code"] == code) & (df["date"] == today), "close"] = q["price"]
            updated.append(code)
        else:
            skipped.append(code)
    if rows:
        df = pd.concat([df, pd.DataFrame(rows)], ignore_index=True)
        df["date"] = pd.to_datetime(df["date"])
    return df, dict(added=added, updated=updated, skipped=skipped, today=str(today.date()))


def data_freshness(pivot, now=None):
    """本地数据新鲜度提示（离线判断，不联网）。

    本脚本是【离线模式】——只读本地通达信 vipdoc，不会去网上取数。
    而通达信日线（.day）是「盘后数据下载」才落盘的，所以：
      · 今天还没收盘（<15:00）时，本地最新交易日必然是"上一个交易日"；
      · 今天已收盘但没有在通达信里执行下载，本地也不会自动更新。
    这里只做"看起来落后了"的温和提示，不做交易日历推断（避免节假日误报）。
    ⚠️ 时区: 判断必须用【北京时间】(A股 15:00 收盘), 本机可能在南非(UTC+2)等地。
    返回 (is_stale, text)。
    """
    bj = bj_now(now)
    lag = (bj.date() - datetime.strptime(pivot, "%Y-%m-%d").date()).days
    wd = "一二三四五六日"[bj.weekday()]
    stale = (bj.weekday() < 5 and bj.hour >= 16 and lag >= 1) or lag >= 5
    if stale:
        tip = ("⚠️ <b>本地数据可能不是最新</b>（若今天为交易日且已收盘，通常需要重新下载）："
               "请在通达信中执行：<b>系统 → 盘后数据下载 → 勾选「沪深日线」→ 开始下载</b>，"
               "完成后重新运行本脚本即可更新。")
    else:
        tip = ("本脚本为<b>离线模式</b>（只读本地通达信文件、不联网）。"
               "要拿到当日数据，须先在通达信中执行「盘后数据下载」"
               "（当天收盘 15:00 之后），再重新运行本脚本。")
    return stale, (f"本地数据最新交易日 <b>{pivot}</b>（距今 {lag} 天）｜ "
                   f"北京时间 {bj:%Y-%m-%d %H:%M} 周{wd}。{tip}")


# ------------------------------------------------- 近 5 年 / 近 2 月净值曲线（内联 SVG + 可移动光标）
ZOOM_DAYS = 62            # 「近 2 个月」放大窗口（自然日）

CURVE_SERIES = [
    ("nv",  "策略净值（规则复算）",  CLR_STRAT, 2.4),
    ("dp",  "D3+P3（不含抄底）",     CLR_D3, 1.9),
    ("p3",  "D3+P3+抄底+电力MA60+低吸B（默认口径）", CLR_P3, 1.9),
    ("sh",  "上证指数",              CLR_BENCH_SH, 1.4),
    ("ndx", "纳斯达克综合指数",      CLR_BENCH_NDX, 1.4),
]
CURVE_LEGEND = ("nv", "dp", "p3", "sh", "ndx")          # 图例/光标顺序
# 末端标注用短名（全名在图例里，末端太长会压住折线）
CURVE_SHORT = {"nv": "策略", "dp": "D3+P3", "p3": "主口径", "sh": "上证", "ndx": "纳指"}
CURVE_Z = {"sh": 0, "ndx": 1, "nv": 2, "dp": 3, "p3": 4}   # 绘制叠放顺序（数值大者画在上层）

_CV_CSS = """
.cvbox{position:relative;width:100%;min-width:0}
.cvhint{color:#98a1ad;font-size:11.5px;margin-top:3px;line-height:1.6}
/* 图例 chips 与说明文字：说明必须另起一段，否则手机上会和 chips 挤成一坨（2026-11-02） */
.cvdesc{margin-top:6px;line-height:1.65}
.cvdesc .dimtxt{font-size:11.5px}
.cvbox.cvlk .cvhint{color:#3d57e5;font-weight:600}
.cvtip{position:fixed;z-index:99;pointer-events:none;display:none;background:#fff;
  border:1px solid #dfe3e8;border-radius:8px;box-shadow:0 6px 18px rgba(16,24,40,.16);
  padding:8px 11px;font-size:12px;line-height:1.8;color:#202020;white-space:nowrap}
.cvtip .d{color:#6c717f;font-size:11.5px;margin-bottom:2px;font-weight:600}
.cvtip i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}
"""

_CV_JS = """
<script>
(function(){
  function fmt(v){ return (v>=0?'+':'')+v.toFixed(2)+'%'; }
  function col(v){ return v>0.005?'#d4380d':(v<-0.005?'#0f9d58':'#42474f'); }
  function setup(box){
    var id=box.getAttribute('data-cv');
    var svg=box.querySelector('svg');
    var raw=document.getElementById(id+'-data');
    if(!svg||!raw) return;
    var d=JSON.parse(raw.textContent);
    if(!d||!d.ser) return;
    var g=document.getElementById(id+'-x');
    var vl=document.getElementById(id+'-vl');
    if(!g||!vl) return;
    var dots=[],s;
    for(s=0;s<d.ser.length;s++){ dots.push(document.getElementById(id+'-d'+s)); }
    var tip=document.createElement('div');
    tip.className='cvtip'; document.body.appendChild(tip);
    var locked=false, hideTimer=null, lastTouch=0;
    function pt(e){
      return (e.touches && e.touches.length) ? e.touches[0] : e;
    }
    function move(ev){
      var e=pt(ev);
      if(!e) return;
      var r=svg.getBoundingClientRect();
      if(!r.width) return;
      var vx=(e.clientX-r.left)/r.width*d.w;
      var i=Math.round((vx-d.pl)/d.iw*(d.n-1));
      i=Math.max(0,Math.min(d.n-1,i));
      var x=d.pl+d.iw*i/(d.n-1);
      vl.setAttribute('x1',x); vl.setAttribute('x2',x);
      var h=['<div class="d">'+d.dates[i]+'</div>'];
      for(s=0;s<d.ser.length;s++){
        var k=d.ser[s][0], arr=d.v[k];
        if(!arr||arr[i]===null||!dots[s]) continue;
        var y=d.pt+d.ih*(1-(arr[i]-d.lo)/d.span);
        dots[s].setAttribute('cx',x); dots[s].setAttribute('cy',y);
        dots[s].style.opacity=1;
        h.push('<div><i style="background:'+d.ser[s][2]+'"></i>'+d.ser[s][1]+
               ' <b style="color:'+col(arr[i])+'">'+fmt(arr[i])+'</b></div>');
      }
      g.style.opacity=1;
      tip.innerHTML=h.join('');
      tip.style.display='block';
      var tw=tip.offsetWidth, th=tip.offsetHeight;
      var lx=e.clientX+16, ly=e.clientY-th/2;
      if(lx+tw>window.innerWidth-8){ lx=e.clientX-tw-16; }
      if(lx<8){ lx=8; }
      if(ly<8){ ly=8; }
      if(ly+th>window.innerHeight-8){ ly=window.innerHeight-th-8; }
      tip.style.left=lx+'px'; tip.style.top=ly+'px';
    }
    function clearTip(){
      g.style.opacity=0; tip.style.display='none';
      for(var k=0;k<dots.length;k++){ if(dots[k]) dots[k].style.opacity=0; }
    }
    function leave(){
      if(locked) return;                 // 桌面端单击锁定后移出也不消失
      clearTip();
    }
    // ★ 2026-11-02 手机端修复：原来 touchstart 会 move()、随后浏览器补发一个 click
    //   → locked 被置 true，而触屏没有 mouseleave ⇒ 浮窗永久钉在屏幕上无法消除。
    //   现在：触屏一律**不锁定**，抬手后 3.2 秒自动消失；点图表外 / 滚动页面立即消失。
    function scheduleHide(ms){
      if(hideTimer){ clearTimeout(hideTimer); }
      hideTimer=setTimeout(function(){ if(!locked) clearTip(); }, ms);
    }
    svg.addEventListener('mousemove',move);
    svg.addEventListener('mouseleave',leave);
    svg.addEventListener('touchstart',function(e){
      lastTouch=Date.now(); if(hideTimer){ clearTimeout(hideTimer); }
      move(e);
    },{passive:true});
    svg.addEventListener('touchmove',function(e){
      lastTouch=Date.now(); move(e);
    },{passive:true});
    svg.addEventListener('touchend',function(){ scheduleHide(3200); },{passive:true});
    svg.addEventListener('click',function(e){
      // 触屏点按后浏览器会补发 click：此时只续时，不锁定
      if(Date.now()-lastTouch<900){ move(e); scheduleHide(3200); return; }
      locked=!locked; box.classList.toggle('cvlk',locked); move(e);
    });
    // 点图表以外的地方（含正文空白）→ 立即收起并解锁
    document.addEventListener('pointerdown',function(e){
      if(box.contains(e.target)) return;
      locked=false; box.classList.remove('cvlk');
      if(hideTimer){ clearTimeout(hideTimer); }
      clearTip();
    },true);
    // 页面滚动时浮窗位置会与图脱节（position:fixed）→ 未锁定时直接收起
    window.addEventListener('scroll',function(){ if(!locked) clearTip(); },{passive:true});
    document.addEventListener('keydown',function(e){
      if(e.key==='Escape'){ locked=false; box.classList.remove('cvlk'); clearTip(); }
    });
  }
  function boot(){
    var boxes=document.querySelectorAll('.cvbox');
    for(var i=0;i<boxes.length;i++){ setup(boxes[i]); }
  }
  if(document.readyState==='loading'){
    document.addEventListener('DOMContentLoaded',boot);
  } else { boot(); }
})();
</script>
"""


def _json_dump(v):
    import json as _j
    return _j.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _pct_series(series, n):
    """把「首日 = 1.0 的归一化序列」转成「自首日起累计涨跌 %」。"""
    out = {}
    for k, arr in series.items():
        a = np.asarray(arr, dtype=float)
        if a.size != n:
            continue
        out[k] = (a - 1.0) * 100.0
    return out


def _rebase_pct(pct, i0):
    """把累计涨跌再以第 i0 日为基准重定基（近 2 个月放大图用）。"""
    out = {}
    for k, a in pct.items():
        if i0 >= len(a):
            continue
        base = 1.0 + float(a[i0]) / 100.0
        if not np.isfinite(base) or base <= 0:
            continue
        out[k] = ((1.0 + a[i0:] / 100.0) / base - 1.0) * 100.0
    return out


def _svg_chart(dates, pct, switches=None, *, W=920.0, H=300.0, uid="cv1",
               tail_html="", after_svg=""):
    """单张内联 SVG 折线图 + 光标数据；失败返回 None。

    静态部分（网格/折线/末端标注/切换点）全在 SVG 里，打印与禁用 JS 时仍正确；
    光标是叠在上面的一层：鼠标移动只改一条竖线与几个高亮点的坐标，不重建 DOM。
    """
    n = len(dates)
    if n < 4 or "nv" not in pct:
        return None
    vis = []
    for k, label, color, lw in CURVE_SERIES:
        a = pct.get(k)
        if a is None or len(a) != n or not np.all(np.isfinite(a)):
            continue
        vis.append((k, label, color, lw, a))
    if not vis:
        return None

    pl, pr, pt, pb = 62.0, 16.0, 16.0, 28.0
    iw, ih = W - pl - pr, H - pt - pb

    vals = np.concatenate([v[4] for v in vis])
    vals = vals[np.isfinite(vals)]
    if not len(vals):
        return None
    lo, hi = float(vals.min()), float(vals.max())
    span0 = max(hi - lo, 1.0)
    lo -= span0 * 0.12
    hi += span0 * 0.12
    lo = min(lo, 0.0)
    hi = max(hi, 0.0)
    span = max(hi - lo, 1e-9)

    def ypx(v):
        return pt + ih * (1.0 - (v - lo) / span)

    def xpx(i):
        return pl + iw * (i / (n - 1)) if n > 1 else pl + iw / 2.0

    def _glab(v, st):
        """刻度文案：整数步长不显示小数（+400% 而非 +400.0%）；零线写 0%。"""
        if abs(v) < 1e-9:
            return "0%"
        if st >= 1.0 and abs(st - round(st)) < 1e-9:
            return f"{v:+.0f}%"
        return f"{v:+.1f}%"

    def _nice_step(raw):
        for s in (0.2, 0.5, 1.0, 2.0, 2.5, 5.0, 10.0, 20.0, 25.0, 50.0,
                  100.0, 150.0, 200.0, 300.0, 400.0):
            if raw / s <= 6:
                return s
        return raw / 5.0

    step = _nice_step(span)
    grids = []
    gv = np.ceil(lo / step) * step
    while gv <= hi + step * 0.5:
        if abs(gv) < step * 1e-9:
            gv = 0.0
        yy = ypx(float(gv))
        cls = ' class="cz"' if abs(gv) < 1e-9 else ""
        grids.append(
            f'<line x1="{pl:.1f}" y1="{yy:.1f}" x2="{W-pr:.1f}" y2="{yy:.1f}"'
            f' stroke="#dfe3e8" stroke-width="1"{cls}/>'
            f'<text x="{pl-8:.1f}" y="{yy+4:.1f}" class="cg">{_glab(gv, step)}</text>')
        gv += step
    grid_svg = "".join(grids)

    nticks = 5 if n > 200 else 6
    want = [round(i * (n - 1) / (nticks - 1)) for i in range(nticks)]
    xt, seen = [], set()
    for i in want:
        if i in seen:
            continue
        seen.add(i)
        d = dates[i]
        lab = d[:7] if n > 200 else f"{d[5:7]}-{d[8:10]}"
        anchor = ("start" if i == 0 else ("end" if i == n - 1 else "middle"))
        xt.append(f'<text x="{xpx(i):.1f}" y="{H-8:.1f}" class="cx" '
                  f'text-anchor="{anchor}">{lab}</text>')
    xt_svg = "".join(xt)

    # 折线：按叠放层次先画基准、再画策略、最后 D3（细线压在最上层）
    lines = []
    for k, label, color, lw, a in sorted(vis, key=lambda t: CURVE_Z.get(t[0], 9)):
        pts = " ".join(f"{xpx(i):.1f},{ypx(float(a[i])):.1f}" for i in range(n))
        lines.append(f'<polyline points="{pts}" fill="none" stroke="{color}" '
                     f'stroke-width="{lw}" stroke-linejoin="round" stroke-linecap="round"/>')

    # 末端标注：按终点涨跌自上而下排；重叠下移，整体越界再上推
    fin = sorted([(float(a[-1]), color, label, k) for k, label, color, _lw, a in vis],
                 key=lambda t: -t[0])
    ys = []
    for v, color, label, _k in fin:
        y = ypx(v)
        for prev in ys:
            if abs(y - prev) < 12.5:
                y = prev + 12.5
        ys.append(max(pt + 5.0, y))
    if ys and ys[-1] > H - pb + 8:
        dsh = ys[-1] - (H - pb + 8)
        ys = [y - dsh for y in ys]
    ends = []
    for (v, color, label, k), yy in zip(fin, ys):
        ends.append(
            f'<circle cx="{xpx(n-1):.1f}" cy="{ypx(v):.1f}" r="3" fill="{color}"/>'
            f'<text x="{W-pr-9:.1f}" y="{yy+4:.1f}" class="ce" text-anchor="end" '
            f'stroke="#fff" stroke-width="3" paint-order="stroke" fill="{color}">'
            f'{CURVE_SHORT.get(k, label)} {v:+.2f}%</text>')
    ends_svg = "".join(ends)

    # 状态机切换点（红=切回轮动 / 绿=切防守）
    mark = []
    nv_arr = pct["nv"]
    if switches:
        d2i = {d: i for i, d in enumerate(dates)}
        for sw in switches:
            i = d2i.get(str(sw.get("date", "")))
            if i is None:
                continue
            colr = RED if sw.get("state") == "ROT" else GREEN
            tip = "正向轮动切换" if sw.get("state") == "ROT" else "防守切换"
            mark.append(
                f'<circle cx="{xpx(i):.1f}" cy="{ypx(float(nv_arr[i])):.1f}" r="3.4" '
                f'fill="{colr}" stroke="#fff" stroke-width="1.3" opacity="0.95">'
                f'<title>{sw["date"]} {tip}</title></circle>')
    mark_svg = "".join(mark)

    # 光标层（初始透明）
    cur = [f'<line id="{uid}-vl" x1="{pl:.1f}" y1="{pt:.1f}" x2="{pl:.1f}" '
           f'y2="{pt+ih:.1f}" stroke="#5b6470" stroke-width="1" stroke-dasharray="3 3"/>']
    for s, (k, _l, color, _w, _a) in enumerate(vis):
        cur.append(f'<circle id="{uid}-d{s}" r="4" cx="{pl:.1f}" cy="{pt:.1f}" '
                   f'fill="#fff" stroke="{color}" stroke-width="2" opacity="0"/>')
    cursor_svg = (f'<g id="{uid}-x" opacity="0" pointer-events="none">'
                  + "".join(cur) + "</g>")

    svg = (f'<div class="cvbox" data-cv="{uid}">'
           f'<div class="tblwrap"><svg id="{uid}-svg" viewBox="0 0 {W:.0f} {H:.0f}" '
           f'class="csvg" role="img" aria-label="净值曲线 {uid}">'
           f'{grid_svg}{xt_svg}{"".join(lines)}{ends_svg}{mark_svg}{cursor_svg}'
           f'</svg>{tail_html}{after_svg}</div>'
           f'<div class="cvhint"><span class="only-d">鼠标在图上移动 → 竖线与高亮点跟随，'
           f'浮窗显示当日各序列的累计涨跌；<b>单击可锁定/解锁</b>，方便对着某一天慢慢看。</span>'
           f'<span class="only-m">👆 点一下图表看当日数值（3 秒后自动消失）；'
           f'按住拖动可连续查看，点空白处立即收起。</span></div>'
           f'</div>')

    data = dict(w=W, pl=pl, iw=iw, pt=pt, ih=ih, lo=lo, span=span, n=n,
                dates=list(dates),
                ser=[[k, label, color] for k, label, color, _w, _a in vis],
                v={k: [None if not np.isfinite(x) else round(float(x), 2) for x in a]
                   for k, _l, _c, _w, a in vis})
    return dict(html=svg, data=data,
                vis=[(k, label, color) for k, label, color, _w, _a in vis],
                last={k: float(a[-1]) for k, _l, _c, _w, a in vis})


def _health_html(m) -> str:
    """近 5 年「策略体检」横条（2026-10-27 用户需求，10-27 晚按「单段波段」重写）。

    用户明确要求：看的是**单段波段**（波谷→波峰 / 波峰→波谷），
    不是「从起点或最近低点的累计涨幅」。故改用 ZigZag（5% 阈值）识别波段：
      · 近5年最大波段涨幅 = max(各上涨段 谷→峰)
      · 近5年最大波段回撤 = min(各下跌段 峰→谷)
      · 当前波段 = 现在所处那一段的方向与幅度（起点日期一并给出）
    另保留「当前持仓段收益 + 其在所有持仓段中的百分位」。
    """
    if not m:
        return ""
    def _pc(v, d=1):
        return f"{v:+.{d}f}%" if isinstance(v, (int, float)) else "—"
    up = m.get("seg_max_up")
    dn = m.get("seg_max_dn")
    cdd = m.get("cur_dd") or 0.0
    cup = m.get("cur_up") or 0.0
    hr = m.get("hold_ret")
    hp = m.get("hold_pct")
    # 当前波段：谁非零就是谁（两者互斥）
    if cdd < -0.05:
        cur_v = f'<b style="color:{GREEN}">↓ 下跌中 {_pc(cdd)}</b>'
        cur_n = f'<i>自 {html.escape(str(m.get("peak_date") or ""))} 的峰起</i>'
    elif cup > 0.05:
        cur_v = f'<b style="color:{RED}">↑ 上涨中 {_pc(cup)}</b>'
        cur_n = f'<i>自 {html.escape(str(m.get("trough_date") or ""))} 的谷起</i>'
    else:
        cur_v = '<b style="color:#42474f">刚触新低/新高</b>'
        cur_n = ""
    hcol = (RED if (hr or 0) > 0 else (GREEN if (hr or 0) < 0 else "#42474f"))
    pct_txt = ""
    if isinstance(hp, (int, float)):
        _n = int(m.get("seg_n") or 0)
        if hp <= 5:
            pct_txt = (f'<i><b style="color:{GREEN}">近 5 年最差区间</b>'
                       f'（第 {hp:.0f} 百分位 / 共 {_n} 段）</i>')
        elif hp >= 95:
            pct_txt = (f'<i><b style="color:{RED}">近 5 年最佳区间</b>'
                       f'（第 {hp:.0f} 百分位 / 共 {_n} 段）</i>')
        else:
            pct_txt = f'<i>第 <b>{hp:.0f}</b> 百分位（共 {_n} 段，越高越好）</i>'
    # ★ 2026-10-29 用户要求：每个数据下面标出它对应的时间段，避免「+45.4% 是哪一年」的歧义
    def _rng(a, b, tail=""):
        if not a:
            return ""
        _t = f'{html.escape(str(a))} → {html.escape(str(b or "至今"))}{tail}'
        return f'<span class="hseg">{_t}</span>'
    up_rng = _rng(m.get("seg_up_from"), m.get("seg_up_to"))
    dn_rng = _rng(m.get("seg_dn_from"), m.get("seg_dn_to"))
    cur_rng = ""
    if cdd < -0.05 and m.get("peak_date"):
        cur_rng = _rng(m.get("peak_date"), "至今")
    elif cup > 0.05 and m.get("trough_date"):
        cur_rng = _rng(m.get("trough_date"), "至今")
    hold_rng = _rng(m.get("hold_since"), "至今")
    cells = [
        ("近 5 年最大波段涨幅",
         f'<b style="color:{RED}">{_pc(up)}</b><i>单段 谷→峰</i>{up_rng}'),
        ("近 5 年最大波段回撤",
         f'<b style="color:{GREEN}">{_pc(dn)}</b><i>单段 峰→谷</i>{dn_rng}'),
        ("当前波段", cur_v + cur_n + cur_rng),
        ("当前持仓段收益",
         f'<b style="color:{hcol}">{_pc(hr, 2)}</b>{pct_txt}{hold_rng}'),
    ]
    body = "".join(f'<div class="hc"><span class="hk">{k}</span>{v}</div>'
                   for k, v in cells)
    return (f'<section class="hsec">'
            f'<div class="hhd"><h2 class="hh2">📊 近 5 年策略体检</h2>'
            f'<span class="htip">{html.escape(str(m.get("since") or ""))} 起 · '
            f'波段按 5% 阈值切分（{int(m.get("piv_n") or 0)} 个拐点：'
            f'{int(m.get("up_n") or 0)} 涨 / {int(m.get("dn_n") or 0)} 跌）</span></div>'
            f'<div class="hrow">{body}</div></section>')


def _mine_block_html(mine) -> str:
    """「我的实盘跟踪」区块（2026-10-26 用户需求）。

    数据来自 my_since.json 的 since/capital，由 recent_rotations 按当前生产口径
    （D3+P3+抄底）从启用日起理论复算。没配置 / 出错时返回空串，不占版面。
    """
    if not mine or mine.get("error"):
        return ""
    def _p(v, d=2):
        return f"{v:+.{d}f}%" if isinstance(v, (int, float)) else "—"
    up = float(mine.get("total") or 0)
    col = RED if up > 0 else (GREEN if up < 0 else "#42474f")
    cap = mine.get("capital")
    money = ""
    if isinstance(cap, (int, float)) and cap > 0:
        now = cap * float(mine.get("final") or 1.0)
        money = (f'<div class="msub">起始资金 <b>{cap:,.0f}</b> 元 → '
                 f'现在 <b>{now:,.0f}</b> 元'
                 f'（<b style="color:{col}">{now-cap:+,.0f}</b> 元）'
                 f'　｜　当前持 <b>{html.escape(str(mine.get("hold_name") or "—"))}</b>'
                 f'</div>')
    else:
        money = (f'<div class="msub">当前持 '
                 f'<b>{html.escape(str(mine.get("hold_name") or "—"))}</b>'
                 f'　｜　填入起始资金可换算成金额（见 my_since.json）</div>')
    _ann = mine.get("ann")
    _mdd = mine.get("mdd")
    cells = [
        ("起始日", f'<b>{html.escape(str(mine.get("since") or ""))}</b>', ""),
        ("已运行", f'<b>{int(mine.get("days_td") or 0)}</b> 个交易日', ""),
        ("累计收益", f'<b style="color:{col}">{_p(up)}</b>', ""),
        ("年化", f'<b style="color:{RED if (_ann or 0) > 0 else "#42474f"}">{_p(_ann)}</b>', ""),
        ("最大回撤", f'<b style="color:#42474f">{_mdd:.2f}%</b>' if isinstance(_mdd, (int, float)) else "<b>—</b>", ""),
        ("换仓 / 抄底", f'<b>{int(mine.get("trades_n") or 0)}</b> 笔 ／ '
                        f'<b>{int(mine.get("weak_n") or 0)}</b> 次', ""),
    ]
    body = "".join(f'<div class="mcell"><span class="mk">{k}</span>{v}</div>'
                   for k, v, _ in cells)
    return (f'<section class="minesec">'
            f'<div class="mhd"><h2 class="mh2">📌 我的实盘跟踪</h2>'
            f'<span class="mtip">自你启用日起，按现行口径理论复算</span></div>'
            f'<div class="mrow">{body}</div>{money}'
            f'<div class="mnote">理论值：假设每次严格按信号以收盘价成交，'
            f'不含滑点与手动干预，与真实成交可能有差。改 my_since.json 的 since '
            f'即可调整起点。</div></section>')


# ---- 持仓色带（2026-10-29 用户需求，参考博主的持仓条）----
# 目的：在「近 2 个月放大」净值图下方直接看到**每一段持有什么、哪几天空仓**，
#      比在曲线上找换仓点直观得多。
# 配色按标的固定，**刻意避开纯红/纯绿**——这里是「持有什么」的分类信息，
# 不是涨跌方向，用红绿会与页面别处的语义打架。
_HOLD_COLORS = {
    "513100": ("#3d57e5", "#ffffff"),   # 纳指
    "588170": ("#c2185b", "#ffffff"),   # 科创半导体
    "518880": ("#c9930a", "#ffffff"),   # 黄金
    "561700": ("#6f5bd6", "#ffffff"),   # 电力
    "510300": ("#1f9e8f", "#ffffff"),   # 沪深300
    "563300": ("#2f7fd0", "#ffffff"),   # 中证2000
    "159967": ("#d0703a", "#ffffff"),   # 创成长
    "516080": ("#5b8f3a", "#ffffff"),   # 创新药
    "513660": ("#8a6d3b", "#ffffff"),   # 恒生
    "512040": ("#4b5563", "#ffffff"),   # 防守位
    "512890": ("#7b8ea8", "#ffffff"),   # 策略二
    "CASH":   ("#d5dae1", "#4b5563"),   # 空仓
    # 保险项（2026-11-02）：若引擎直接以 cash_proxy 代码（511010）作为持仓段，
    # 也给同色，避免冒出没配色的灰块。
    "511010": ("#d5dae1", "#4b5563"),   # 空仓期持国债
}


def _short_hold(nm):
    """持仓色带里的短标签：去掉「ETF」和基金公司后缀，最长 6 字。"""
    s = str(nm or "")
    for suf in ("ETF华夏", "ETF易方达", "ETF博时", "ETF富国", "ETF华泰柏瑞",
                "ETF国泰", "ETF嘉实", "ETF南方", "ETF广发", "ETF汇添富", "ETF",
                "华夏", "易方达", "博时", "富国", "华泰柏瑞", "国泰"):
        s = s.replace(suf, "")
    return s[:6]


def _hold_band_svg(dates, holds, names=None, *, W=920.0, H=34.0):
    """持仓色带 SVG：与上方净值图**共用 x 轴**（pl/pr 与 _svg_chart 完全一致）。

    每段连续持仓画一个圆角矩形，宽度够就写短名；灰块 = 空仓。
    """
    n = len(dates)
    if n < 2 or not holds or len(holds) != n:
        return ""
    pl, pr = 62.0, 16.0                       # ⚠ 必须与 _svg_chart 的 pl/pr 同步
    iw = W - pl - pr
    step = iw / (n - 1)

    def _x(i):
        return pl + iw * i / (n - 1)

    segs, i = [], 0
    while i < n:
        j = i
        while j + 1 < n and holds[j + 1] == holds[i]:
            j += 1
        segs.append((i, j, holds[i]))
        i = j + 1

    parts = []
    for i, j, code in segs:
        x0 = max(pl, _x(i) - step / 2.0)
        x1 = min(pl + iw, _x(j) + step / 2.0)
        w = max(1.2, x1 - x0)
        fill, tc = _HOLD_COLORS.get(code, ("#9aa3ae", "#ffffff"))
        parts.append(f'<rect x="{x0:.1f}" y="3" width="{w:.1f}" height="{H - 11:.1f}" '
                     f'rx="2" fill="{fill}"/>')
        lab = (CASH_SHORT if code == "CASH"
               else _short_hold((names or {}).get(code) or code))
        if w >= 34 and lab:
            parts.append(f'<text x="{x0 + w / 2:.1f}" y="{H / 2 + 2:.1f}" font-size="9.5" '
                         f'text-anchor="middle" fill="{tc}" '
                         f'style="font-weight:600">{html.escape(lab)}</text>')
    return (f'<svg viewBox="0 0 {W:.0f} {H:.0f}" class="csvg cband" role="img" '
            f'aria-label="持仓色带（灰=空仓）">{"".join(parts)}</svg>')


def _curve_block(curve):
    """把 recent_rotations._build_curve 的结果渲染成两张内联 SVG（近 5 年 + 近 2 个月放大）。

    序列：策略净值 / D3 单笔止损影子组合 / P3 追高止盈影子组合 / 上证指数 / 纳斯达克综合指数。
    两张图都带可移动光标（纯 JS、无外部依赖）；禁用 JS 时静态图仍完整。
    ★ 2026-10-29（用户需求，参考博主持仓条）：「近 2 个月放大」图下加**持仓色带**，
      与该图共用 x 轴，直接看每一段持有什么、哪几天空仓；
      且整个曲线块（放大图在前、5 年图在后）移到「近 5 年策略体检」**之前**。
    """
    if not curve:
        return ""
    dates = curve["dates"]
    n = len(dates)
    if n < 8 or "nv" not in (curve.get("series") or {}):
        return ""
    pct = _pct_series(curve["series"], n)
    if "nv" not in pct:
        return ""
    switches = curve.get("switches") or []

    big = _svg_chart(dates, pct, switches, W=920.0, H=300.0, uid="cv1")
    if not big:
        return ""    # —— 近 2 个月放大：同一批序列，基准重置到该段首日 ——
    small, zoom_from = None, ""
    _zband = ""
    i0 = None
    try:
        z0 = pd.Timestamp(dates[-1]) - pd.Timedelta(days=ZOOM_DAYS - 1)
        for i, d in enumerate(dates):
            if pd.Timestamp(d) >= z0:
                i0 = i
                break
    except Exception:                              # noqa: BLE001
        i0 = None
    if i0 is not None and n - i0 >= 8:
        zpct = _rebase_pct(pct, i0)
        zsw = [s for s in switches if str(s.get("date", "")) >= dates[i0]]
        # ★ 2026-10-30：色带必须塞进**同一张图的滚动容器**（after_svg），
        #   否则它自己是 560px 的独立 svg，在手机上会把整页撑宽 194px。
        if curve.get("holds") and len(curve["holds"]) == n:
            _zband = _hold_band_svg(dates[i0:], curve["holds"][i0:],
                                    curve.get("hold_names") or {}, W=920.0, H=34.0)
        small = _svg_chart(dates[i0:], zpct, zsw, W=920.0, H=232.0, uid="cv2",
                           after_svg=_zband)
        if small:
            zoom_from = dates[i0]

    def _chips(pairs):
        out = []
        for k, label, color in pairs:
            v = pairs_v.get(k)
            if v is None:
                continue
            out.append(f'<span class="chip"><i style="background:{color}"></i>'
                       f'{label} <b style="color:{_color(v)}">{_fmt(v)}</b></span>')
        return "".join(out)

    pairs_v = {k: (float(v[-1]) if len(v) else None) for k, v in pct.items()}
    pairs = [(k, lb, c) for k, lb, c, _lw in CURVE_SERIES if k in pct]
    pairs.sort(key=lambda t: CURVE_LEGEND.index(t[0]) if t[0] in CURVE_LEGEND else 9)
    chips_html = _chips(pairs)

    zoom_block = ""
    if small:
        pairs_v = dict(small["last"])
        zpairs = list(small["vis"])
        zpairs.sort(key=lambda t: CURVE_LEGEND.index(t[0]) if t[0] in CURVE_LEGEND else 9)
        zchips_html = _chips(zpairs)
        # 持仓色带已在上面作为 after_svg 塞进同一张图的滚动容器（2026-10-30 改），
        # 这里只保留说明文字。
        zoom_block = f"""
<h3 class="sph3" style="margin-top:18px">🔍 近 2 个月放大（{zoom_from} 起 = 1.0）</h3>
<div class="note" style="margin-bottom:8px;padding:9px 12px">
{zchips_html}
<div class="cvdesc"><span class="dimtxt">把上面同一批序列截到最近 {ZOOM_DAYS} 个自然日，并把<b>区间首日重定为 1.0</b>，
便于看清最近两个月的相对强弱；纵轴仍是自该日以来的累计涨跌，光标用法相同。
<span class="only-m">📱 手机上<b>左右滑动</b>可看完整区间（图与下方色带同步滚动）。</span></span></div>
</div>
{small["html"]}
{('<div class="sub" style="margin-top:6px">底条 = 每个交易日实际持有的标的'
  '（按主口径 D3+P3+抄底 复算），<b>灰块 = 空仓（持 511010 国债）</b>；与上方曲线共用同一时间轴，'
  '手机上可左右滑动查看。</div>')
 if _zband else ""}
"""

    dp_note = ("；<b style=\"color:" + CLR_D3 + "\">D3+P3（不含抄底）</b>是参照组合"
               "（D3「换出时亏≥3% 空仓 5 日」+ P3「头名 ROC60 进自身 95 分位空仓 20 日」，"
               "<b>不含抄底模块</b>），与主口径只差「抄底」一个变量 —— "
               "两条线的差距就是抄底的实际贡献") \
        if "dp" in pct else ""
    p3_note = ("；<b style=\"color:#c2185b\">D3+P3+抄底+电力MA60+低吸B</b>是<b>当前的默认执行组合</b>"
               "（在 D3+P3 之上再叠加「主选池动横20 全为负时换持末位」与「空仓期低吸」），"
               "与 ② 里的卡片同源") \
        if "p3" in pct else ""

    return f"""<style>{_CV_CSS}</style>
{zoom_block}
<h3 class="sph3" style="margin-top:20px">📈 净值曲线 2020 年至今<span class="only-d">（策略 / D3+P3 / D3+P3+抄底 vs 上证指数 · 纳斯达克综合指数）</span></h3>
<div class="note" style="margin-bottom:8px;padding:9px 12px">
{chips_html}
<span class="chip"><i style="background:{RED};width:8px;height:8px;border-radius:50%"></i>正向轮动切换</span>
<span class="chip"><i style="background:{GREEN};width:8px;height:8px;border-radius:50%"></i>防守切换</span>
<div class="cvdesc"><span class="dimtxt">{html.escape(curve.get("info", ""))}。全部序列以窗口首个交易日 = 1.0 归一化，
纵轴为自该日起的累计涨跌；策略净值与「② 近期换仓复盘」同源同口径（前复权长历史 + 同一套规则复算）{dp_note}{p3_note}。</span></div>
</div>
{big["html"]}
<div class="sub" style="margin-top:8px">注：纳斯达克综合指数为美股日线，按公历日与 A 股交易日对齐（休市日沿用前值），
仅作全球风险偏好对比，不参与任何信号计算。曲线上每个圆点为一次系统换仓：
<b style="color:{RED}">● 红 = 正向轮动切换</b>（切到动量头名）、
<b style="color:{GREEN}">● 绿 = 防守切换</b>（因过热熔断切防守位或持币）。
两张图都可移动光标逐日查看；D3 曲线只回答「若启用会走成什么样」，不进入任何信号。</div>
<div hidden><script type="application/json" id="cv1-data">{_json_dump(big["data"])}</script>
<script type="application/json" id="cv2-data">{_json_dump(small["data"]) if small else "{}"}</script></div>
{_CV_JS}
"""


# ---------------------------------------------------------------- 近 1 年偏离区间
def _dev_win_stats(s, days: int, buy_line=None):
    """单窗口内 MA200 偏离的极值 / 当前分位 / 买线下方天数（s 已 dropna 升序）。

    窗口优先按**日历**切（「近 1 年」= 最近 365 天）；index 解析不了日期时
    按 244 日/年 折算成 bar 数兜底。样本 < 20 根返回 None。
    """
    if s is None or len(s) == 0:
        return None
    w = None
    try:
        t = pd.to_datetime(s.index)
        # ⚠️ `DatetimeIndex >= Timestamp` 返回 **numpy.ndarray** 而非 pandas 数组，
        #    早先多写一个 `.values` 直接 AttributeError → 整段静默退化成 tail()，
        #    窗口天数与声称的「近 1 年」不符（实测少 18 天）。用 timedelta 而非
        #    pd.Timedelta，避免 pandas 2.3 + numpy 2.x 的 generic-unit 弃用警告刷屏。
        w = s[t >= (t[-1] - timedelta(days=int(days)))]
    except Exception:                                  # noqa: BLE001
        w = None
    if w is None or len(w) < 20:
        w = s.tail(max(20, int(round(days * 244 / 365.0))))
    if len(w) < 20:
        return None

    def _d(x):
        try:
            return pd.Timestamp(x).strftime("%Y-%m-%d")
        except Exception:                              # noqa: BLE001
            return str(x)[:10]

    lo, hi = float(w.min()), float(w.max())
    cur = float(s.iloc[-1])
    pos = 50.0 if hi - lo < 1e-9 else (cur - lo) / (hi - lo) * 100.0
    nb = nbp = None
    if buy_line is not None:
        nb = int((w <= float(buy_line)).sum())
        nbp = nb / len(w) * 100.0
    return dict(
        lo=lo, lo_date=_d(w.idxmin()), hi=hi, hi_date=_d(w.idxmax()),
        cur=cur, pos=max(0.0, min(100.0, pos)), n=int(len(w)),
        start=_d(w.index[0]), end=_d(w.index[-1]),
        n_below=nb, below_pct=nbp,
    )


def _ma_dev_span(dev, *, days: int = 365, buy_line=None, extra_years=(3, 5)):
    """「近 N 年 MA200 偏离」的极值区间 —— 给当前偏离找一个历史坐标。

    dev      : 偏离序列（百分数，index 为交易日；可含 NaN）
    buy_line : 买线偏离（%）。给了就统计「窗口内有多少交易日低于买线」，
               用来回答「这种入场机会一年能遇到几次 / 有多稀缺」
    extra_years : 额外给这些年的**同一统计**（只取极值与当前分位）。

    ⚠️ 为什么必须给长窗口：只看 1 年会严重误判。实测 512040 近 1 年最深仅
       −5.03%、当前 3 分位（看着像一年最便宜），但近 3 年最深 −8.66%、近 5 年
       −12.76%，当前在 5 年区间只是 26 分位 ⇒ 单窗口会把「年内相对位置」误读成
       「历史低位」。长窗口就是用来防这个的。

    返回 dict(lo, lo_date, hi, hi_date, cur, pos, n, start, end, n_below,
              below_pct, extra=[{years, lo, lo_date, hi, pos, n}])；数据不足返回 None。
    """
    if dev is None:
        return None
    try:
        s = pd.Series(dev).astype(float).dropna()
    except Exception:                                  # noqa: BLE001
        return None
    if len(s) < 30:
        return None

    base = _dev_win_stats(s, days, buy_line)
    if base is None:
        return None
    extra = []
    for yr in extra_years or ():
        st = _dev_win_stats(s, 365 * int(yr), buy_line)
        if st is None or st["n"] < 244:                # 不足约 1 年样本就不硬凑
            continue
        extra.append(dict(years=int(yr), lo=st["lo"], lo_date=st["lo_date"],
                          hi=st["hi"], pos=st["pos"], n=st["n"]))
    base["extra"] = extra
    return base


def _span_word(pos: float) -> str:
    """把分位翻成一句人话（低 = 便宜，因为偏离越低越接近/跌破 MA200）。"""
    if pos <= 5.0:
        return "≈近 1 年最便宜"
    if pos <= 33.0:
        return "近 1 年偏便宜区"
    if pos <= 67.0:
        return "近 1 年中性区"
    if pos <= 95.0:
        return "近 1 年偏贵区"
    return "≈近 1 年最贵"


def _hspan_html(span, *, label: str = "近 1 年 MA200 偏离区间",
                buy_label: str = "", alt=None, alt_label: str = "指数口径",
                hold_stat=None) -> str:
    """渲染「历史参照」条带：近 1 年偏离极值 + 当前所处位置 + 买线下方天数 + 长窗口参照。

    与 512040 的暖色 action 条（.gidxbar）、512890 的冷色 action 条（.tvbar）
    用中性灰虚线区分 —— 这是**判贵贱的参照数据**，不是当日动作信号。
    alt(可选) = 另一口径的同一统计，只在末尾并排给极值，省宽度。
    """
    if not span:
        return ""
    RED_, GRN_ = RED, GREEN

    def _c(v):
        return RED_ if v > 0 else GRN_

    # ★ 2026-10-25 移动端改造：常显只留「窗口 + 当前值与分位」（判贵贱的核心结论），
    #   极值/买线下方天数/长窗口/口径/起止全部收进 <details> —— 手机首屏不再被
    #   十几行 span 淹没，且**无需 JS**；桌面端点一下 summary 即可展开。
    # ⚠️ 但「只报近 1 年分位会说反」是硬坑（512040 近1年 3 分位 vs 近5年 26 分位），
    #   所以把**最长的那个窗口分位**提到常显，折叠区只放极值等细节。
    _long = None
    for _e in (span.get("extra") or []):
        if _e.get("years") == 5:
            _long = _e
    if _long is None and span.get("extra"):
        _long = span["extra"][-1]
    _long_txt = (f'<span class="v dimtxt">｜近 {_long["years"]} 年仍 {_long["pos"]:.0f} 分位</span>'
                 if _long else "")
    head = [
        f'<span class="k">{html.escape(label)}（{span["n"]} 日）</span>',
        f'<span class="v">当前 <b style="color:{_c(span["cur"])}">{span["cur"]:+.2f}%</b>'
        f'位于 <b>{span["pos"]:.0f} 分位</b><i>{_span_word(span["pos"])}</i></span>',
        _long_txt,
    ]

    body = [
        f'<span class="v">最深回踩 <b style="color:{_c(span["lo"])}">{span["lo"]:+.2f}%</b>'
        f'<i>{html.escape(span["lo_date"])}</i></span>',
        f'<span class="v">最高冲高 <b style="color:{_c(span["hi"])}">{span["hi"]:+.2f}%</b>'
        f'<i>{html.escape(span["hi_date"])}</i></span>',
    ]
    if span.get("n_below") is not None:
        _bl = html.escape(buy_label) if buy_label else "买线"
        body.append(
            f'<span class="v">{_bl}下方 <b>{span["n_below"]}/{span["n"]}</b> 日'
            f'（{span["below_pct"]:.1f}%）</span>')
    # ★ 2026-10-30 用户要求：持仓时长（按交易日计）。与「买线下方天数」相邻，
    #   因为两者是同一件事的两端：多久等到买点 → 买到后持多久。
    if hold_stat and hold_stat.get("avg") is not None:
        body.append(
            f'<span class="v">平均持仓 <b>{hold_stat["avg"]:.0f}</b> 个交易日'
            f'<i>{hold_stat.get("n") or 0} 笔已平仓</i></span>')
    if hold_stat and hold_stat.get("last") is not None:
        _lw = ("今天刚买入" if (hold_stat.get("live") and not hold_stat["last"])
               else ("进行中" if hold_stat.get("live") else "上一次"))
        body.append(
            f'<span class="v">最近一次 <b>{hold_stat["last"]:.0f}</b> 个交易日'
            f'<i>{_lw}</i></span>')
    # ⓘ 固收+徽章已于 2026-11-01 移到「价值引擎策略」顶部 chips（紧挨胜率右侧），
    #   因为它原本在这个折叠区里，默认状态下看不到。此处不再渲染。
    if span.get("extra"):
        # 每个长窗口单独一格（不合并成一句）：单格文字短，flex-wrap 才能在各宽度下
        # 自然换行、不会撑出横向滚动条；合并成一长句在 600px 屏会超出容器。
        for e in span["extra"]:
            body.append(
                f'<span class="v">更长期 · {e["years"]} 年 <b>{e["lo"]:+.2f}%</b>'
                f'<i>当前 {e["pos"]:.0f} 分位</i></span>')
    if alt:
        body.append(
            f'<span class="v dimtxt">{html.escape(alt_label)} '
            f'{alt["lo"]:+.2f}% ~ {alt["hi"]:+.2f}%</span>')
    body.append(f'<span class="v dimtxt">窗口 {span["start"]} ~ {span["end"]}</span>')

    return ('<div class="hspan">' + "".join(head)
            + '<details class="hdet"><summary>极值 · 长窗口 · 买点稀缺度</summary>'
            + '<div class="hdetb">' + "".join(body) + "</div></details></div>")


# ---------------------------------------------------------------- 指数口径对照
# 512040 价值ETF富国（场内简称 价值100ETF）跟踪【中证国信价值指数 931052.CSI】。
IDX_OF_DEF = {"512040": ("931052", "中证国信价值")}


def build_index_cmp(df, def_code, ma=200, index_code=None, lookback=500, *, prefetched=None):
    """基金口径 vs 其跟踪指数口径 的 MA200 偏离对照（防守位区域渲染用）。

    两者口径不同，偏离天然不等：
      · 基金 = **前复权价**（分红已加回）→ 历史价被压低、MA200 偏平 → 偏离系统性偏高；
      · 指数 = **价格指数**（分红不加回，成分股除息直接扣点位）→ 偏离系统性偏低。
    实测近 500 个交易日口径差（基金 − 指数）均值约 +1.6~2.1pp，
    因此同一条 −3% 买线对两者含义不同，不能直接互换阈值。

    返回 dict；取数失败/样本不足返回 None（报告退化为只显示基金口径）。
    """
    info = IDX_OF_DEF.get(def_code) if index_code is None else (index_code, "")
    if df is None or not info:
        return None
    index_code, index_name = info
    try:
        # ⚠️ 必须用「长历史 CSV 打底 + 在线补尾」的合并序列，不能只用在线：
        #    512040 在 2023-10-11 有份额折算，新浪日线（不复权）留一根 −50.1% 假跳空，
        #    单靠常数复权因子修不掉。近 1 年窗口虽不含它，但「近 3/5 年参照」和
        #    MA200 的早期回溯段会中招 ⇒ 用已修正的长历史（整段按复权比重定基）。
        sf, _vnotes = _ve_merged_series(df, def_code, ma=ma)
        if sf is None or len(sf) < ma + 5:
            return None
        maf = sf.rolling(ma).mean()
        devf = (sf / maf - 1.0) * 100.0

        import online_data as od
        di = (prefetched.result() if prefetched is not None else
              od.fetch_csindex_daily(index_code, beg="2019-01-01"))
        if di is None or len(di) < ma + 5:
            return None
        si = di.set_index("date")["close"].astype(float).sort_index()
        mai = si.rolling(ma).mean()
        devi = (si / mai - 1.0) * 100.0

        cmp = pd.DataFrame({"f": devf, "i": devi}).dropna()
        if cmp.empty:
            return None
        cmp["gap"] = cmp["f"] - cmp["i"]
        rec = cmp.tail(lookback)
        both = int(((rec["i"] <= -3.0) & (rec["f"] > -3.0)).sum())
        return dict(
            code=index_code, name=index_name,
            f_date=sf.index[-1].strftime("%Y-%m-%d"), f_close=float(sf.iloc[-1]),
            f_ma=float(maf.iloc[-1]), f_dev=float(devf.iloc[-1]),
            i_date=si.index[-1].strftime("%Y-%m-%d"), i_close=float(si.iloc[-1]),
            i_ma=float(mai.iloc[-1]), i_dev=float(devi.iloc[-1]),
            gap=float(cmp["gap"].iloc[-1]),
            gap_mean=float(rec["gap"].mean()),
            gap_p10=float(rec["gap"].quantile(0.10)),
            gap_p90=float(rec["gap"].quantile(0.90)),
            n_gap_days=both, n_days=int(len(rec)),
            ohlc_bars=int(len(si)),
            # 近 1 年偏离区间（2026-10-25 用户要求）：给「当前偏离算不算便宜」一个历史坐标。
            # 两口径都算 —— 基金口径用于实盘判断，指数口径只作交叉参照。
            f_span=_ma_dev_span(devf, buy_line=-3.0),
            i_span=_ma_dev_span(devi, buy_line=-3.0),
        )
    except Exception:                                  # noqa: BLE001
        return None


# ------------------------------------------------- 防守位策略净值曲线（价值引擎回测）
def _ve_merged_series(df, code, ma=200):
    """取标的的「前复权长序列」：长历史 CSV 打底 + 本次运行在线数据补尾部。

    返回 (Series 按日期升序, notes 列表)。数据不足或没有该标的返回 (None, notes)。

    ⚠️ 为什么不能直接用在线序列：新浪日线不回溯复权，份额拆分日会留一根假跳空
    （512040 在 2023-10-11 有 −50.1%、512890 在 2021-10-25 有 −51.1%），
    而 `fetch_online` 报的 factors 是单常数因子，修不掉序列**中段**事件。
    """
    notes = []
    if df is None or not code:
        return None, notes
    g = df[df["code"].astype(str).str.zfill(6) == code]
    if g.empty:
        return None, notes
    onl = (g.sort_values("date").set_index("date")["close"].astype(float)
           .pipe(lambda s: s[~s.index.duplicated(keep="last")]).sort_index())
    if onl.empty:
        return None, notes

    s = None
    try:
        import online_data as od
        path = od.find_adj_csv()[0]
        hist = pd.read_csv(path, parse_dates=["date"])
        h = hist[hist["code"].astype(str).str.zfill(6) == code]
        if not h.empty:
            hs = (h.sort_values("date").set_index("date")["close"].astype(float)
                  .pipe(lambda x: x[~x.index.duplicated(keep="last")]).sort_index())
            common = hs.index.intersection(onl.index)
            if len(common) >= 20:
                # 把历史段整体换算到「当前前复权基准」：分红/拆分后比值会 ≠1，
                # 只缩放尾部会造成接缝跳空，必须整段乘。
                ratio = float(onl.loc[common[-1]]) / float(hs.loc[common[-1]])
                if abs(ratio - 1.0) > 1e-4:
                    notes.append(f"历史段按时点复权比 {ratio:.4f} 整体重定基")
                hs = hs * ratio
                extra = onl[sorted(set(onl.index) - set(hs.index))]
                s = pd.concat([hs, extra]).sort_index()
                s = s[~s.index.duplicated(keep="last")]
                notes.append(f"长历史 CSV（{hs.index[0]:%Y-%m-%d} 起）"
                             + (f" + 在线补 {len(extra)} 日" if len(extra) else ""))
    except Exception as e:                             # noqa: BLE001
        notes.append(f"长历史不可用（{type(e).__name__}）→ 仅用在线序列")

    if s is None or len(s) < ma + 30:
        s = onl
        notes.append("⚠ 仅用在线序列，历史可能不足")
    return s, notes


# ---------------------------------------------------------------- 参考信号：同指数合成中位数
# 用户 2026-11-15 要求：策略二卡片并列展示「合成信号」，供人工共同判断。
# ★ 铁律：本模块只产出【展示数据】，绝不参与 build_ve_track / build_ve_curve /
#   轮动状态机 / 任何调仓决策。取数失败一律返回 None，不影响主流程。
# ★ 口径：腾讯 fqkline 前复权（生产自洽、可每日自动更新）。
#   与研究看板 out/div_etf_20261114/signals.csv（新浪不复权 + F10 分红表还原）
#   在有分红的克隆除息日附近可能有 ≤0.24pp 偏离差，临界处会改变状态判定；
#   页面已标注，本页以腾讯生产口径为准，研究快照仅作历史参照。
SYNTH_CLONES = ["512890", "563020", "159547", "560150", "159525",
                "563690", "560730"]
SYNTH_BARS = 480
SYNTH_MA = 200


def build_synth_med_signal(*, ma=SYNTH_MA, bars=SYNTH_BARS,
                           buy=VE_TRACK_BUY, sell=VE_TRACK_SELL):
    """同指数 7 只 ETF 日收益中位数合成价 → MA200 偏离与状态机（仅展示）。

    返回 dict 或 None。字段与 build_ve_track 同规格，便于并排渲染。
    ⚠ 该状态机是「参考口径」，与生产策略二的判定完全隔离。
    """
    try:
        import online_data as od
        res = od.fetch_tencent_raw(SYNTH_CLONES, datalen=bars)
        raw = res.get("df")
        if raw is None or raw.empty:
            return None
        raw = raw.copy()
        raw["date"] = pd.to_datetime(raw["date"])
        wide = raw.pivot(index="date", columns="code", values="close").sort_index()
        if "512890" not in wide.columns:
            return None
        # ★ 日历必须以【执行标的 512890 自身】为准，不能用 7 只的并集：
        #   克隆上市日不同，并集会混入 512890 没有的 bar，还会让首日 pct_change 连环 NaN。
        cal = wide["512890"].dropna().index
        rets = pd.DataFrame(index=cal)
        for c in SYNTH_CLONES:
            if c in wide.columns:
                rets[c] = (wide[c].dropna().pct_change(fill_method=None)
                           .reindex(cal))
        ncomp = rets.notna().sum(axis=1)
        # 只统计 MA200 成形之后的段（预热期不参与任何判定）
        ncomp_valid = ncomp.iloc[ma - 1:]
        ncomp_valid = ncomp_valid[ncomp_valid > 0]
        med = rets.median(axis=1, skipna=True).fillna(0.0)
        s = (1.0 + med).cumprod()
        s = s / s.iloc[-1] * 100.0
        if len(s) < ma + 20:
            return None
        mav = s.rolling(ma).mean()
        dev = (s / mav - 1.0) * 100.0
        if dev.dropna().empty:
            return None
        bl, sl = (buy - 1.0) * 100.0, (sell - 1.0) * 100.0
        hold, states = False, []
        for x in dev.values:
            if x == x:
                if x < bl:
                    hold = True
                elif hold and x > sl:
                    hold = False
            states.append(hold)
        st = pd.Series(states, index=cal, dtype=bool)
        last = cal[-1]
        d, mv = float(dev.loc[last]), float(mav.loc[last])
        if d != d or mv != mv:
            return None
        zone = "buy" if d < bl else ("sell" if d > sl else "mid")
        sw = st.astype(int).diff().fillna(0)
        lb, ls = cal[sw == 1], cal[sw == -1]
        return dict(
            date=last, close=float(s.loc[last]), ma200=mv, dev=d,
            buy_line=mv * buy, sell_line=mv * sell,
            to_buy=d - bl, to_sell=sl - d,
            holding=bool(st.iloc[-1]), zone=zone,
            last_buy=(lb[-1] if len(lb) else None),
            last_sell=(ls[-1] if len(ls) else None),
            n_components=int(ncomp.iloc[-1]),
            n_components_min=(int(ncomp_valid.min()) if len(ncomp_valid) else 0),
            n_components_max=int(ncomp.max()),
            n_bars=len(s), d0=cal[0], d1=last,
            n_ok=len([c for c in SYNTH_CLONES if c in wide.columns]),
            fails=list(res.get("fails") or []),
            ma=ma, buy=buy, sell=sell,
        )
    except Exception:                                       # noqa: BLE001
        return None


def _synth_ref_html(t, ref):
    """策略二卡片里的「参考信号」并列块。纯展示，不改任何判定。"""
    if not ref:
        # 静默降级：取数失败或 --no-synth 时不占版面；诊断区已有 [参考信号] 记录。
        return ""

    def _d(x):
        return f"{x:%Y-%m-%d}" if x is not None and hasattr(x, "strftime") else "—"

    def _st(x):
        # 2026-11-16：空仓期实为持 511010 国债，不再写「空仓 / 持币」
        return "持有中" if x else ((f"持 {CASH_PROXY} 国债") if CASH_PROXY else "空仓 / 持币")

    ph, rh = bool(t["holding"]), bool(ref["holding"])
    agree = ph == rh
    # ★ 口径噪声是真实存在且会翻转状态的（2026-11-15 实测）：
    #   两套数据源（腾讯前复权 vs 新浪不复权+F10 分红还原）在合成净值上最大分歧 ≤0.24pp；
    #   2026-10-30 合成口径 +6.01% 已越 +6% 卖线、腾讯口径 +5.98% 未越 —— 0.03pp 之差
    #   让两个状态机分叉（一个已空仓、一个仍持有）。故「余量 < 噪声量级」时，
    #   同向/分歧都不构成有效信息，必须显式提示人工复核。
    NOISE_PP = 0.30                      # 略高于实测上限 0.24pp，留一点安全边
    marg_p = min(abs(t["to_sell"]), abs(t["dev"]))
    marg_r = min(abs(ref["to_sell"]), abs(ref["dev"]))
    marg = min(marg_p, marg_r)
    crit = marg < NOISE_PP
    if crit:
        crit_html = (f"<div class='gidxnote hot'>⚡ <b>临界区</b>："
                     f"最近一侧余量仅 <b>{marg:.2f}pp</b>，"
                     f"已小于两套数据源的历史分歧量级（实测 ≤0.24pp）。"
                     f"2026-10-30 就发生过一次：合成口径 <b>+6.01%</b> 越线、"
                     f"腾讯口径 <b>+5.98%</b> 未越，<b>0.03pp 之差让状态机分叉</b>。"
                     f"当日的同向/分歧都不足以下结论，<b>请人工复核当日收盘价与卖线</b>。</div>")
    else:
        crit_html = ""
    if agree:
        if crit:
            note = (f"<div class='gidxnote hot'>✅ 两口径<b>同向</b>（都是{_st(ph)}），"
                    f"但两者都<b>贴着阈值</b>，这个「同向」不构成互相印证。</div>")
        else:
            note = (f"<div class='gidxnote pos'>✅ 两口径<b>同向</b>"
                    f"（都是{_st(ph)}）—— 可互相印证。</div>")
    else:
        note = (f"<div class='gidxnote hot'>⚠ 两口径<b>分歧</b>："
                f"生产口径 <b>{_st(ph)}</b>、参考口径 <b>{_st(rh)}</b>。"
                f"<b>策略二仍按生产口径执行</b>，合成信号只作参考，"
                f"不触发任何买卖、不改参数与净值曲线。</div>")
    return f"""
<div class="synthbox">
  <div class="syntitle">🔎 参考信号 · 同指数合成中位数
    <span class="tag">仅供并列判断</span></div>
  <table class="dgtbl">
    <tr><th style="width:235px">口径</th><th>偏离 MA200</th><th>当前状态</th>
        <th>距 +6% 卖线</th><th>最近买入</th></tr>
    <tr><td><b>生产口径</b> · 512890 自身前复权价<br>
        <span class="dimtxt">策略二实际执行依据（不变）</span></td>
        <td><b>{t['dev']:+.2f}%</b></td><td><b>{_st(ph)}</b></td>
        <td>{t['to_sell']:.2f}pp</td><td>{_d(t.get('last_buy'))}</td></tr>
    <tr><td><b>参考口径</b> · 同指数 7 只 ETF 日收益中位数合成<br>
        <span class="dimtxt">腾讯前复权 · 当日成分 {ref['n_components']} 只</span></td>
        <td><b>{ref['dev']:+.2f}%</b></td><td><b>{_st(rh)}</b></td>
        <td>{ref['to_sell']:.2f}pp</td><td>{_d(ref['last_buy'])}</td></tr>
  </table>
  {crit_html}
  {note}
  <div class="dgnote">
    <b>这是什么</b>：把跟踪同一「中证红利低波动指数」的 7 只 ETF 每天各算一次涨跌、
    取<b>中位数</b>，拼成一条不含单只分红/折溢价噪声的合成价，再用<b>同样</b>的
    MA{ref['ma']} / {ref['buy']:.2f} / {ref['sell']:.2f} 状态机判定。
    它<b>只用于并列观察</b>，不参与任何调仓、不改参数、不改净值曲线。<br>
    <b>数据口径</b>：腾讯前复权日线 {ref['n_bars']} 根、T 日收盘可得，
    成分 {ref['n_components_min']}~{ref['n_components_max']} 只动态。
    与研究看板（新浪不复权 + F10 分红还原）在分红除息日附近有
    <b>≤0.24pp</b> 偏离差，<b>临界日会真的翻转状态</b>（见上）；
    <b>本页以腾讯生产口径为准</b>。<br>
    <b>研究结论（v3~v7）</b>：合成信号不改造生产口径；仅在「将来换执行标的」
    或 512890 数据异常/停牌/清盘时，登记为应急备选信号源。
    <b>历史回测不代表未来，不构成投资建议。</b>
  </div>
</div>"""


def build_ve_track(df, code, *, ma=200, buy=1.00, sell=1.06, name="",
                   cash_code=None):
    """单标的「价值引擎」每日跟踪快照（给 512890 这类第二条策略用）。

    规则与 `build_ve_curve` 同一状态机，但只取**最新一根**的状态与操作提示：
      · 收盘 < MA200×buy  → 买点（未持有则买入，已持有则继续持有）
      · 收盘 > MA200×sell → 卖点（已持有则卖出，已持币则继续持币）
      · 中间区间           → 维持上一状态（不给动作）
    返回 dict；数据不足返回 None。
    """
    s, notes = _ve_merged_series(df, code, ma=ma)
    if s is None or len(s) < ma:
        return None

    mav = s.rolling(ma).mean()
    state, hold = [], False
    for t in s.index:
        px = float(s.loc[t])
        mv = float(mav.loc[t]) if mav.loc[t] == mav.loc[t] else None
        if mv:
            if px < mv * buy:
                hold = True
            elif hold and px > mv * sell:
                hold = False
        state.append(hold)
    st = pd.Series(state, index=s.index, dtype=bool)

    last = s.index[-1]
    px = float(s.loc[last])
    mv = float(mav.loc[last])
    dev = (px / mv - 1.0) * 100.0
    holding = bool(st.iloc[-1])

    # 距两条线的位置（pp）
    to_buy = dev - (buy - 1.0) * 100.0       # >0 = 高于买线（还差多少才能买）
    to_sell = (sell - 1.0) * 100.0 - dev     # >0 = 距卖线还有多少
    # ★ 2026-11-16（用户要求）：空仓不是「持币躺现金」，而是**换持 cash_code 国债ETF**。
    #   原来这里硬编码「保持持币 / 继续持币」，与同卡片规则行的「空仓持 511010 国债」
    #   直接矛盾（2026-11-16 512890 越线当日页面就是「保持持币」，用户当场指出）。
    #   回测口径一直是 cash_code 计息（build_ve_curve / _ve_fixed_income 都传了
    #   cash_code=CASH_PROXY），所以这里只是把**文案**对齐到真实执行，不动任何信号。
    _cash_act = (f"转持 {CASH_PROXY} 国债" if CASH_PROXY else "空仓持币")
    if dev < (buy - 1.0) * 100.0:
        zone, act = "buy", ("买入" if not holding else "继续持有")
    elif dev > (sell - 1.0) * 100.0:
        zone, act = "sell", ("卖出并" + _cash_act if holding else _cash_act + "（等回踩）")
    else:
        zone, act = "mid", ("继续持有" if holding else _cash_act + "（不追）")

    # 上一次状态切换日（买点/卖点发生的日期）
    sw = st.astype(int).diff().fillna(0)
    last_buy = s.index[sw == 1]
    last_sell = s.index[sw == -1]
    return dict(
        code=code, name=name, ma=ma, buy=buy, sell=sell,
        date=last, close=px, ma200=mv, dev=dev,
        buy_line=mv * buy, sell_line=mv * sell,
        holding=holding, zone=zone, action=act,
        to_buy=to_buy, to_sell=to_sell,
        last_buy=(last_buy[-1] if len(last_buy) else None),
        last_sell=(last_sell[-1] if len(last_sell) else None),
        n=len(s), d0=s.index[0], notes=notes,
        # 近 1 年偏离区间（2026-10-25）：买线偏离 = (buy-1)*100，
        # 例 512890 回踩即买 → 0.0；512040 跌 3% 买 → −3.0。
        span=_ma_dev_span((s / mav - 1.0) * 100.0,
                          buy_line=(buy - 1.0) * 100.0),
        # 固收+口径（2026-11-01 专家第九轮建议 1）：空仓期改持 cash_code 后的真实年化。
        # 只做展示徽章，不参与任何信号计算。
        fi=_ve_fixed_income(s, st, df, cash_code),
    )


def _ve_fixed_income(s, st, df, cash_code):
    """策略二「固收+」口径：持仓期吃标的收益、空仓期吃 cash_code 收益。

    返回 dict(ann, mdd, years) 或 None。口径 = 前复权、零手续费、信号当日成交
    （与 build_ve_curve 一致）。⚠️ 仅供页面徽章展示，不参与调仓。

    ★ 2026-11-02 修复：原来只从本次 `df`（在线数据）里取 cash_code 序列，
      盘中补数若该标的缺失/行数不足（`len(sub) < 100`）就直接返回 None，
      徽章静默消失（用户 11-02 14:07 版撞上）。现改为三级取数：
        ① 长历史 CSV 打底 + 在线补尾（与净值曲线同源，最稳）
        ② 直接读长历史 CSV
        ③ 只用 df 里的序列
    """
    if not cash_code:
        return None
    try:
        cash = None
        # ① 与净值曲线同源：长历史打底 + 本次在线补尾
        if df is not None:
            try:
                cs, _ = _ve_merged_series(df, str(cash_code), ma=200)
                if cs is not None and len(cs) >= 100:
                    cash = cs
            except Exception:                  # noqa: BLE001
                cash = None
        # ② 退路：直接读长历史 CSV
        if cash is None:
            try:
                import online_data as od
                path = od.find_adj_csv()[0]
                hist = pd.read_csv(path, parse_dates=["date"])
                h = hist[hist["code"].astype(str).str.zfill(6) == str(cash_code)]
                if not h.empty:
                    cash = (h.sort_values("date").set_index("date")["close"].astype(float)
                            .pipe(lambda x: x[~x.index.duplicated(keep="last")]).sort_index())
            except Exception:                  # noqa: BLE001
                cash = None
        # ③ 最后退路：df 里的在线序列
        if cash is None and df is not None and "code" in getattr(df, "columns", []):
            sub = (df[df["code"].astype(str).str.zfill(6) == str(cash_code)]
                   .drop_duplicates("date").set_index("date")["close"]
                   .astype(float).sort_index())
            if len(sub):
                cash = sub
        if cash is None or len(cash) < 20:
            return None

        cash = cash.reindex(s.index).ffill().bfill()
        r_hold = s.pct_change(fill_method=None).fillna(0.0)
        r_cash = cash.pct_change(fill_method=None).fillna(0.0)
        # ★ 2026-11-02 修前视/后视错配：状态必须用**前一日**收盘后确定的那个，
        #   才与本文件的净值曲线（build_ve_curve：`if sw[i-1]: nav *= w[i]/w[i-1]`）同口径。
        #   原来用同日 `st`（当天收盘才知的状态去结算当天涨跌），会系统性低估：
        #   实测 512890 全历史 8.71% vs 正确 16.07%（近 5 年 2.3999 与曲线卡 2.3981 对齐验证）。
        r = r_hold.where(st.shift(1, fill_value=False), r_cash)
        nav = (1.0 + r).cumprod()
        yrs = (s.index[-1] - s.index[0]).days / 365.25
        if yrs <= 0 or nav.iloc[-1] <= 0:
            return None
        ann = (float(nav.iloc[-1]) ** (1.0 / yrs) - 1.0) * 100.0
        mdd = float((nav / nav.cummax() - 1.0).min()) * 100.0
        return dict(ann=ann, mdd=mdd, years=yrs)
    except Exception:                            # noqa: BLE001
        return None


def build_ve_curve(df, def_code, *, ma=200, buy=0.97, sell=1.06, years=5,
                   cash_code=None):
    """512040 价值引擎「买入 / 持有 / 卖出」状态机的近 N 年回测净值。

    规则与报告里「防守位操作指南」表格完全一致：
      · 收盘 < MA200×0.97  → 买入（进入持有状态）
      · 收盘 > MA200×1.06  → 卖出（转为空仓；传 cash_code 时转持该国债ETF）
      · 中间区间            → 维持上一状态
      · 未满足买点          → 空仓（不追高；传 cash_code 时转持该国债ETF）
    口径：**前复权**、**零手续费**、初始净值 = 1。

    cash_code（2026-11-01 用户要求）：**空仓期改持该标的**（生产为 511010 国债ETF），
    而不是零收益现金。传入后净值曲线即「固收+」真实账户口径；
    默认 None ⇒ 空仓期收益 0（向后兼容，512040 防守位曲线不受影响）。

    收益归属：用 **k-1 日收盘后的状态** 决定 k-1→k 的收益（信号当日成交、次日才吃涨跌），
    与 `etf_backtest_long.backtest()` 同口径，不含未来函数。

    数据：长历史前复权 CSV（已核验）打底 + 本次运行的前复权在线数据补尾部。
    ⚠️ 不能直接用在线序列做 5 年窗口：新浪日线在 2023-10-11 有一根 −50.1% 的
    **拆分未复权假跳空**（512040 份额折算），单靠常数因子修不掉；长历史 CSV 是干净的。

    返回 dict（净值为 list，供内联 SVG 渲染）；数据不足返回 None。
    """
    if df is None or not def_code:
        return None
    s, notes = _ve_merged_series(df, def_code, ma=ma)
    if s is None or len(s) < ma + 30:
        return None
    onl = (df[df["code"].astype(str).str.zfill(6) == def_code]
           .sort_values("date").set_index("date")["close"].astype(float)
           .pipe(lambda x: x[~x.index.duplicated(keep="last")]).sort_index())

    mav = s.rolling(ma).mean()
    state, hold = [], False
    for t in s.index:
        px, mv = float(s.loc[t]), float(mav.loc[t]) if mav.loc[t] == mav.loc[t] else None
        if mv:
            if px < mv * buy:
                hold = True
            elif hold and px > mv * sell:
                hold = False
        state.append(hold)
    st = pd.Series(state, index=s.index, dtype=bool)

    # 空仓期载体序列（2026-11-01）：与标的同源取「长历史 CSV + 在线补尾」，
    # 再对齐到标的的交易日索引（国债数据比 512890 上市早，ffill 足够）。
    cs, cw = None, None
    if cash_code:
        try:
            cs, _cnotes = _ve_merged_series(df, str(cash_code), ma=ma)
            if cs is not None and len(cs) >= 100:
                cs = cs.reindex(s.index).ffill()
            else:
                cs = None
        except Exception:                      # noqa: BLE001
            cs = None

    cut = s.index[-1] - pd.DateOffset(years=years)
    w, sw = s[s.index >= cut], st[s.index >= cut]
    if cs is not None:
        cw = cs[cs.index >= cut]
    if len(w) < 60:
        return None

    nav, navs, events = 1.0, [1.0], []
    if bool(sw.iloc[0]):
        events.append(dict(date=w.index[0], act="HOLD",
                           note="窗口首日已处于持有状态（买点发生在窗口之前）"))
    _cash_ret = 1.0                                    # 空仓段累计（国债）收益
    for i in range(1, len(w)):
        if bool(sw.iloc[i - 1]):                       # k-1 持仓 → 吃 k-1→k 的涨跌
            nav *= float(w.iloc[i]) / float(w.iloc[i - 1])
        elif cw is not None:                           # k-1 空仓 → 吃国债涨跌
            _c0, _c1 = float(cw.iloc[i - 1]), float(cw.iloc[i])
            if _c0 == _c0 and _c1 == _c1 and _c0 > 0:
                nav *= _c1 / _c0
                _cash_ret *= _c1 / _c0
        navs.append(nav)
        if bool(sw.iloc[i]) != bool(sw.iloc[i - 1]):
            events.append(dict(date=w.index[i], act="BUY" if bool(sw.iloc[i]) else "SELL",
                               note=""))
    navs = pd.Series(navs, index=w.index)
    bh = w / float(w.iloc[0])

    # ---- 每笔「买入→卖出」的胜率（2026-10-29 用户要求：两个策略都要看胜率）----
    # 口径：只统计**已平仓**的完整回合（BUY → 下一次 SELL），用净值比算该段收益
    # （零手续费口径，与卡片其余数字同源）；当前未平仓的那一笔不计入，避免虚高/虚低。
    _trips, _open_d = [], None
    # ★ 2026-10-30 用户要求：两个策略都要显示「每次持仓大概多久」+「最近一次持仓多久」。
    #   口径：按**交易日数**计（不是自然日），只统计已平仓回合；进行中的那笔单独给。
    _dpos = {d: k for k, d in enumerate(w.index)}
    _tdays, _open_i = [], None
    for _e in events:
        if _e["act"] == "BUY":
            _open_d = _e["date"]
            _open_i = _dpos.get(_e["date"])
        elif _e["act"] == "SELL" and _open_d is not None:
            try:
                _trips.append(float(navs.loc[_e["date"]]) / float(navs.loc[_open_d]) - 1.0)
            except Exception:                  # noqa: BLE001
                pass
            if _open_i is not None and _e["date"] in _dpos:
                _tdays.append(_dpos[_e["date"]] - _open_i)
            _open_d = None
            _open_i = None
    _n_tr = len(_trips)
    _win_rate = (sum(1 for _x in _trips if _x > 0) / _n_tr * 100) if _n_tr else None
    _trip_avg = (sum(_trips) / _n_tr * 100) if _n_tr else None
    _avg_hd = (sum(_tdays) / len(_tdays)) if _tdays else None
    # 最近一次持仓：当前仍持有 → 从最近一次买入算到窗口末日（进行中）；
    #              否则 → 最后一次已平仓回合的时长。
    _lb_d = next((e["date"] for e in reversed(events) if e["act"] == "BUY"), None)
    _last_hd, _last_live = None, False
    if bool(sw.iloc[-1]) and _lb_d is not None and _lb_d in _dpos:
        _last_hd, _last_live = (len(w) - 1) - _dpos[_lb_d], True
    elif _tdays:
        _last_hd = _tdays[-1]

    yrs = (w.index[-1] - w.index[0]).days / 365.25
    mdd = float((navs / navs.cummax() - 1).min() * 100)
    return dict(
        code=def_code, ma=ma, buy=buy, sell=sell, years=years,
        d0=w.index[0], d1=w.index[-1], n=len(w), yrs=yrs,
        dates=[d.strftime("%Y-%m-%d") for d in w.index],
        nav=[float(v) for v in navs.values],
        bh=[float(v) for v in bh.values],
        hold=[bool(v) for v in sw.values],
        events=events,
        final=float(navs.iloc[-1]), ret=(float(navs.iloc[-1]) - 1) * 100,
        cagr=(float(navs.iloc[-1]) ** (1 / yrs) - 1) * 100 if yrs > 0 else 0.0,
        mdd=mdd,
        hold_rate=float(sw.mean() * 100),
        n_buy=sum(1 for e in events if e["act"] == "BUY"),
        n_sell=sum(1 for e in events if e["act"] == "SELL"),
        win_rate=_win_rate, trips_n=_n_tr, trip_avg=_trip_avg,
        avg_hold_days=_avg_hd, hold_days_n=len(_tdays),
        last_hold_days=_last_hd, last_hold_live=_last_live,
        bh_final=float(bh.iloc[-1]), bh_ret=(float(bh.iloc[-1]) - 1) * 100,
        bh_mdd=float((bh / bh.cummax() - 1).min() * 100),
        holding_now=bool(sw.iloc[-1]),
        last_buy=next((e["date"] for e in reversed(events) if e["act"] == "BUY"), None),
        notes=notes,
        # 空仓期载体（2026-11-01）：供页面标注「空仓期持 511010 国债」
        cash_code=(str(cash_code) if (cash_code and cw is not None) else None),
        cash_ret=(_cash_ret - 1.0) * 100,
    )


def _ve_curve_block(vc, fi=None):
    """把 build_ve_curve 的结果渲染成内联 SVG（净值曲线 + 持仓色带 + 买卖点）。

    fi：策略二「固收+」口径数据（2026-11-01），仅用于顶部 chips 徽章，不参与绘图。
    """
    if not vc:
        return ""
    nav = vc["nav"]
    bh = vc["bh"]
    hold = vc["hold"]
    n = len(nav)
    if n < 30:
        return ""

    W_, H_ = 980.0, 300.0
    pl, pr, pt = 62.0, 96.0, 16.0
    pb = 46.0                                   # 底部留给日期刻度 + 持仓色带
    iw, ih = W_ - pl - pr, H_ - pt - pb

    vals = np.asarray(nav + bh, dtype=float)
    lo, hi = float(vals.min()), float(vals.max())
    span = max(hi - lo, 1e-6)
    lo, hi = lo - span * 0.10, hi + span * 0.10
    span = hi - lo

    def ypx(v):
        return pt + ih * (1.0 - (v - lo) / span)

    def xpx(i):
        return pl + iw * (i / (n - 1))

    # 纵向网格 + 刻度（净值，保留 2 位）
    step = next((s for s in (0.05, 0.1, 0.2, 0.25, 0.5, 1.0) if span / s <= 6), span / 5)
    g0 = np.ceil(lo / step) * step            # ⚠️ 用 ceil：floor 会画到绘图区外（如 0.50 落到轴下）
    grid = []
    for gv in np.arange(g0, hi + step / 2, step):
        yy = ypx(float(gv))
        grid.append(f'<line x1="{pl:.1f}" y1="{yy:.1f}" x2="{W_ - pr:.1f}" y2="{yy:.1f}"'
                    f' stroke="#dfe3e8" stroke-width="1"/>'
                    f'<text x="{pl - 8:.1f}" y="{yy + 4:.1f}" class="cg">{gv:.2f}</text>')
    grid_svg = "".join(grid)

    # 持仓色带（底部）：蓝=持有 512040，灰=持币
    rb_y, rb_h = H_ - pb + 12, 9.0
    bands, i = [], 0
    while i < n:
        j = i
        while j + 1 < n and hold[j + 1] == hold[i]:
            j += 1
        x0, x1 = xpx(i), xpx(min(j + 1, n - 1))
        if hold[i]:
            bands.append(f'<rect x="{x0:.1f}" y="{rb_y:.1f}" width="{max(x1 - x0, 1.2):.1f}"'
                         f' height="{rb_h:.1f}" fill="#3d57e5" opacity="0.42"/>')
        i = j + 1
    bands_svg = "".join(bands)
    band_frame = (f'<rect x="{pl:.1f}" y="{rb_y:.1f}" width="{iw:.1f}" height="{rb_h:.1f}"'
                  f' fill="#eef0f3" rx="2"/>')

    # 折线
    bh_pts = " ".join(f"{xpx(i):.1f},{ypx(bh[i]):.1f}" for i in range(n))
    nav_pts = " ".join(f"{xpx(i):.1f},{ypx(nav[i]):.1f}" for i in range(n))
    lines = (f'<polyline points="{bh_pts}" fill="none" stroke="#98a1ad" stroke-width="1.4"'
             f' stroke-dasharray="5 4" stroke-linejoin="round"/>'
             f'<polyline points="{nav_pts}" fill="none" stroke="#3d57e5" stroke-width="2.2"'
             f' stroke-linejoin="round" stroke-linecap="round"/>')

    # 买卖点
    d2i = {d: k for k, d in enumerate(vc["dates"])}
    marks = []
    for ev in vc["events"]:
        # events 里的 date 是 Timestamp，d2i 的键是 "YYYY-MM-DD" 字符串，必须转换后查
        k = d2i.get(pd.Timestamp(ev["date"]).strftime("%Y-%m-%d"))
        if k is None:
            continue
        x, y = xpx(k), ypx(nav[k])
        if ev["act"] == "BUY":
            marks.append(f'<path d="M {x:.1f} {y - 11:.1f} L {x - 4.4:.1f} {y - 3.6:.1f}'
                         f' L {x + 4.4:.1f} {y - 3.6:.1f} Z" fill="{RED}">'
                         f'<title>{ev["date"]} 买入（净值 {nav[k]:.3f}）</title></path>')
        elif ev["act"] == "SELL":
            marks.append(f'<path d="M {x:.1f} {y + 11:.1f} L {x - 4.4:.1f} {y + 3.6:.1f}'
                         f' L {x + 4.4:.1f} {y + 3.6:.1f} Z" fill="{GREEN}">'
                         f'<title>{ev["date"]} 卖出（净值 {nav[k]:.3f}）</title></path>')
        else:                                          # 窗口首日已持仓
            marks.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.4" fill="#3d57e5"'
                         f' stroke="#fff" stroke-width="1.4">'
                         f'<title>{ev["date"]} {ev["note"]}</title></circle>')
    marks_svg = "".join(marks)

    # 末端标注（两条线）
    ends = []
    for v, color, label in ((nav[-1], "#3d57e5", "策略"),
                            (bh[-1], "#8a929c", "买入持有")):
        yy = ypx(v)
        ends.append(f'<circle cx="{xpx(n - 1):.1f}" cy="{yy:.1f}" r="3.2" fill="{color}"/>'
                    f'<text x="{W_ - pr + 6:.1f}" y="{yy + 4:.1f}" class="ce" fill="{color}">'
                    f'{label} {v:.2f}</text>')
    ends_svg = "".join(ends)

    # 日期刻度
    xt = []
    want = [0, n // 4, n // 2, 3 * n // 4, n - 1]
    for k in sorted(set(want)):
        xt.append(f'<text x="{xpx(k):.1f}" y="{H_ - 4:.1f}" class="cx">'
                  f'{vc["dates"][k][:7]}</text>')
    xt_svg = "".join(xt)

    # 顶部信息条
    def _cc(v):
        return RED if v >= 0 else GREEN

    chips = (
        f'<span class="chip"><i style="background:#3d57e5"></i>价值引擎策略 '
        f'<b style="color:{_cc(vc["ret"])}">{vc["ret"]:+.2f}%</b></span>'
        f'<span class="chip"><i style="background:#98a1ad"></i>同期买入持有 '
        f'<b style="color:{_cc(vc["bh_ret"])}">{vc["bh_ret"]:+.2f}%</b></span>'
        f'<span class="chip">最大回撤 <b style="color:{GREEN}">{vc["mdd"]:.2f}%</b>'
        f'（买入持有 {vc["bh_mdd"]:.2f}%）</span>'
        f'<span class="chip">近 {vc["years"]:.0f} 年年化 '
        f'<b style="color:{_cc(vc["cagr"])}">{vc["cagr"]:+.2f}%</b></span>'
        + (f'<span class="chip">空仓期持 <b>{vc["cash_code"]}</b>'
           f'<span class="cnote">（本窗口贡献 {vc["cash_ret"]:+.2f}%）</span></span>'
           if vc.get("cash_code") else "")
        + f'<span class="chip">持仓 <b>{vc["hold_rate"]:.1f}%</b> 交易日</span>'
        f'<span class="chip">买卖 <b>{vc["n_buy"]}</b> 买 / <b>{vc["n_sell"]}</b> 卖</span>'
        # 胜率：非方向性指标，按页面规范用中性色（不用红涨绿跌）
        # ⚠️ 注释文字必须用 .cnote，不能再用 <i>：`.chip i` 是图例色块（14×3px），
        #   复用它会把说明文字挤进 14px 的框里溢出到卡片外（2026-10-30 手机端撞出 74px 溢出）。
        + (f'<span class="chip">胜率 <b style="color:#42474f">{vc["win_rate"]:.0f}%</b>'
           f'<span class="cnote">（{vc["trips_n"]} 笔已平仓，均 {vc["trip_avg"]:+.2f}%）</span></span>'
           if vc.get("win_rate") is not None else "")
        # ★ 固收+徽章（2026-11-01）：从「极值·长窗口」折叠区提到常显 chips，
        #   紧挨胜率右侧。空仓期接国债后的真实复利水平，一眼可见。
        # ⚠️ 与上面「近 5 年年化」是**两个不同窗口**：这里是标的上市至今（约 7.8 年），
        #   上面是近 5 年。两个数字必然不同，标签必须写明窗口，否则会被误读成矛盾。
        + (f'<span class="chip">全历史固收+ 年化 <b style="color:#42474f">{fi["ann"]:.2f}%</b>'
           f'<span class="cnote">（空仓接 {CASH_PROXY} · MDD {fi["mdd"]:.1f}% · {fi["years"]:.1f} 年）</span></span>'
           if fi and fi.get("ann") is not None else "")
        + f'<span class="chip">当前 <b>{"持仓中" if vc["holding_now"] else (("空仓 · 持 " + vc["cash_code"] + " 国债") if vc.get("cash_code") else "持币中")}</b>'
        + (f'（{vc["last_buy"]:%m-%d} 买入）'
           if vc["holding_now"] and vc["last_buy"] is not None else "")
        + '</span>'
    )

    notes = "".join(f"<br>· {html.escape(x)}" for x in (vc.get("notes") or []))
    if vc.get("win_rate") is not None:
        # 口径说明必须写在屏上（触屏没有 hover）：本策略的卖出条件本身就是
        # 「涨过 MA200×1.06」，属盈利出场，所以胜率天然接近 100%，区分度看平均每笔。
        notes += (f'<br>· <b>胜率口径</b>：已平仓回合「收益 &gt; 0」的比例'
                  f'（当前未平仓那笔不计）。本策略卖出条件是 '
                  f'MA{vc["ma"]}×{vc["sell"]:.2f}，本身即<b>盈利出场</b>，'
                  f'故胜率天然接近 100%；真正区分度看<b>平均每笔</b>与<b>持仓天数</b>。')

    return f"""
<h3 class="sph3" style="margin-top:22px">📉 {vc['code']} 价值引擎 · 近 {vc['years']:.0f} 年回测净值曲线{(f"（固收+口径 · 空仓持 {vc['cash_code']} 国债）") if vc.get("cash_code") else ""}</h3>
<div class="note" style="margin-bottom:8px;padding:9px 12px">
{chips}
<div class="dimtxt" style="margin-top:6px;line-height:1.75">
口径：<b>前复权</b>收盘价 · <b>零手续费</b> · 初始净值 <b>1.00</b> ·
窗口 {vc['d0']:%Y-%m-%d} ~ {vc['d1']:%Y-%m-%d}（{vc['n']} 个交易日 / {vc['yrs']:.2f} 年）。
{(f"<b>空仓期转持 {vc['cash_code']} 国债ETF</b>（2026-11-01 起，原来空仓期零收益）——"
  f"曲线蓝线的空仓段不再是水平线，而是跟着国债小幅上行；"
  f"本窗口空仓段国债累计贡献 <b>{vc['cash_ret']:+.2f}%</b>。") if vc.get("cash_code") else ""}
规则：收盘 &lt; MA{vc['ma']}×{vc['buy']:.2f} 买入 → 收盘 &gt; MA{vc['ma']}×{vc['sell']:.2f} 卖出 →
中间区间维持上一状态，未达买点{("空仓（持 " + vc["cash_code"] + " 国债）") if vc.get("cash_code") else "持币"}。收益按「前一日收盘后的状态」结算，信号当日成交、次日才计入涨跌，无未来函数。
<b>▲ 红 = 买入　▼ 绿 = 卖出</b>，底部色带 = 持有 {vc['code']} 的区间
（空白即空仓{(f"，此时持 {vc['cash_code']} 国债" ) if vc.get("cash_code") else "（持币）"}）。
{notes}
</div>
</div>
<div class="tblwrap"><svg viewBox="0 0 {W_:.0f} {H_:.0f}" class="csvg" role="img"
  aria-label="{vc['code']} 价值引擎近 {vc['years']} 年回测净值：策略 {vc['ret']:+.2f}%，同期买入持有 {vc['bh_ret']:+.2f}%，最大回撤 {vc['mdd']:.2f}%">
{grid_svg}{band_frame}{bands_svg}{lines}{ends_svg}{marks_svg}{xt_svg}
</svg></div>
"""


def _vol_source_df(df):
    """给「波动率历史分位」用的长样本：长历史 CSV 打底 + 当期 df 尾部覆盖。

    ⚠️ 为什么不能直接用 df（2026-11-03 专家审查后修正）：
      · 在线模式 df 每只只有 480 根（KLINE_BARS，<2 年）——「历史分位」实为近两年分位；
      · 离线模式非防守标的只取 window+8 = 28 根 —— 连 60 日波动率都算不出，静默失效；
      · 在线 480 根复权基准是末端常数，区间内如有份额折算会残留跳空，污染 std。
    这里优先读 tdx_adj_long_2014_2026.csv（2014 起、真实前复权），再用当期 df 覆盖尾部。
    任何异常都退回 df 本身 —— 只降级、不报错。
    """
    if df is None or getattr(df, "empty", True):
        return df
    try:
        cur = df[["date", "code", "close"]].copy()
        cur["date"] = pd.to_datetime(cur["date"])
        cur["code"] = cur["code"].astype(str)
        cut = cur["date"].min()
        full = None                     # 完整长表（含与 cur 的重叠期，用于求缩放比）
        for cand in ("tdx_adj_long_2014_2026.csv", "tdx_adj_long_2019_2026.csv"):
            path = os.path.join(HERE, cand)
            if not os.path.exists(path):
                path = cand
            if not os.path.exists(path):
                continue
            ld = pd.read_csv(path, dtype={"code": str})
            ld["date"] = pd.to_datetime(ld["date"].astype(str), format="%Y%m%d")
            full = ld[["date", "code", "close"]]
            break                       # 只用第一份可用的（2014 优先）
        if full is None or full.empty:
            return cur
        # ★★ 2026-11-04 修（专家审查指出）：长 CSV 与当期 df 的**复权基准可能不同**，
        #   硬拼接会在接缝处留一个跳空，而 60 日滚动波动率正好跨过它 ⇒ 波动率被污染。
        #   实测重叠期比值：多数标的恰好 1.0000（完全一致），但 510300 达 1.0255±0.023、
        #   511010 达 1.0195±0.011；588170 更极端（份额折算，2025-04~2026-04 恒为 3.00）。
        #   做法：按 code 用**完整长表与 cur 的重叠期**求比值中位数，把待拼接段缩放到 cur 的基准；
        #   比值偏离 [0.5, 2.0] 之外视为数据不可信，该标的直接放弃长历史（宁短勿错）。
        #   ⚠️ 踩过的坑：若拿「已过滤成 date<cut 的 base」去和 cur 求交，交集恒为空 ⇒
        #      比值恒 1.0、缩放静默失效。必须用未过滤的 full 求比值。
        scaled = []
        for code, g in full.groupby("code"):
            b_all = g.set_index("date")["close"].astype(float)
            c = cur.loc[cur["code"] == code].set_index("date")["close"].astype(float)
            j = b_all.index.intersection(c.index)
            ratio = 1.0
            if len(j) >= 5:
                r = (c[j] / b_all[j]).replace([np.inf, -np.inf], np.nan).dropna()
                if len(r) >= 5:
                    ratio = float(r.median())
            if not (ratio == ratio) or ratio <= 0 or not (0.5 <= ratio <= 2.0):
                continue                # 比值离谱 ⇒ 该标的不拼长历史
            b = b_all[b_all.index < cut]
            if b.empty:
                continue
            if abs(ratio - 1.0) > 1e-9:
                b = b * ratio
            scaled.append(pd.DataFrame({"date": b.index, "code": code,
                                        "close": b.values}))
        if not scaled:
            return cur
        return pd.concat(scaled + [cur], ignore_index=True)
    except Exception:                   # noqa: BLE001
        return df


def build_vol_map(df, codes, n=60):
    """60 日年化波动率快照，供「极端波动」提示使用（2026-11-03）。

    返回 {code: dict(vol=当前%, med=自身历史中位%, pct=当前所处分位, n=样本数)}。
    ⚠️ 纯展示，不进入任何排名/买卖判定，也不改回测口径。
    """
    out = {}
    if df is None or getattr(df, "empty", True):
        return out
    try:
        d = df.copy()
        d["date"] = pd.to_datetime(d["date"])
        d["code"] = d["code"].astype(str)
        for code in codes:
            s = d.loc[d["code"] == str(code), ["date", "close"]]
            if len(s) < n + 20:
                continue
            s = s.sort_values("date")["close"].astype(float)
            ret = s.pct_change().dropna()
            v = (ret.rolling(n).std() * (252 ** 0.5) * 100).dropna()
            if len(v) == 0:
                continue
            cur = float(v.iloc[-1])
            if cur != cur:                       # NaN 防护
                continue
            out[str(code)] = dict(vol=cur, med=float(v.median()),
                                  pct=float((v <= cur).mean() * 100), n=int(len(v)))
    except Exception:                            # noqa: BLE001
        return out
    return out


def _next_position_card(recent, pivot):
    fallback = ('<section id="next-position"><b>次日持仓预演</b> · 本次数据未通过核验，'
                '暂停预演。正式信号不受影响。</section>')
    try:
        p3 = (recent or {}).get("p3") or {}
        view = p3.get("next_position") or {}
        if (not p3.get("ok") or view.get("asof") != str(pivot)
                or view["today"] != p3["decision"]["target"]):
            return fallback
        from etf_backtest_long import NAMES

        def name(code):
            if code == "CASH":
                code = view["proxy"]
                if not code:
                    return "现金"
            return html.escape(f"{code} {NAMES.get(code, '')}".strip())

        today, target = view["today"], view["target"]
        action = "续持" if today == target else "切换至"
        risk = "按此假设，未出现隔日往返"
        if view["roundtrip"]:
            risk = f'<mark>隔日往返风险</mark> 前仓 {name(view["previous"])} → 今日 {name(today)} → 次日回到原仓'
        elif today != target:
            risk = "按此假设，次日换仓，无隔日往返"
        watch = ""
        if "raw" in view:
            raw = view["raw"]
            outcome = "未触及"
            if view["opened"]:
                outcome = "触及并新开低吸" if raw == target else f"触及，低吸 B 改选 {name(target)}"
            elif view["hit"]:
                outcome = "已触线，低吸仓续持" if view["dip"] else "触及，但策略未新开低吸"
            delta = 100*(view["line"]/view["price"]-1)
            watch = (f'<div><b>低吸观察</b>　最弱候选 {name(raw)} · 次日五日涨跌 {view["roc"]:+.2f}%'
                     f' · {outcome}<br>五日涨跌幅 ≤ {view["threshold"]:g}% · 临界价约 {view["line"]:.4f}'
                     f'（较今日 {view["price"]:.4f} 变动 {delta:+.2f}%）</div>')
        if "stop" in view:
            watch += f'<div>今日低吸仓 {name(today)} · 独立止损线约 {view["stop"]:.4f}</div>'
        return f"""<section id="next-position" aria-label="次日持仓预演">
<style>
#next-position{{margin:18px 0;padding:14px 16px;border:1px solid #879aaa55;border-left:4px solid #318789;border-radius:12px;font-size:13px;line-height:1.75;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}}
#next-position strong{{font-size:16px}} #next-position mark{{background:#ffebc4;color:#894200;padding:2px 7px;border-radius:6px}}
#next-position .scenario{{border-top:1px solid #879aaa44;margin-top:8px;padding-top:8px}}
</style>
<strong>次日持仓预演 · {html.escape(view["day"])}</strong>　假设全池价格与 {html.escape(view["asof"])} 快照相同
<div>今日目标 {name(today)} → <strong>{action} {name(target)}</strong></div>
<div>{html.escape(view["reason"])} · 次日有效头名 {name(view["head"])}</div>
<div>{risk}</div>
<div class="scenario">{watch}</div>
<div>{html.escape(p3.get("next_note", ""))}</div>
<small>价格按策略复权口径估算。新开低吸须今日目标和次日低吸前的策略目标均为空仓，触线后仍需筛选。仅供观察，以次日正式信号为准。</small>
</section>"""
    except Exception as exc:
        print(f"::warning::次日预演展示暂停: {exc}", file=sys.stderr)
        return fallback



def _a40_card(recent, pivot, output, snapshot, error):
    """Embed this run's two decisions. Never fall back to cached latest.json."""
    try:
        day = str(pivot)
        p3 = (recent or {}).get("p3") or {}
        data = dict(p3.get("a40_view") or {})
        if not p3.get("ok") or not p3.get("decision"):
            data = dict(day=day, error="正式策略复算不可用，暂停比较")
        elif data.get("day") != day:
            data = dict(day=day, error=error or "行情日期不齐或非当日数据，暂停比较")
        elif output and data.get("shadow") and not data.get("preview"):
            path = os.path.join(output, "observations", day + ".json")
            try:
                with open(path, encoding="utf-8") as stream:
                    data["record"] = json.load(stream)
            except (OSError, ValueError):
                data["record"] = None
        data.update(hold=p3.get("hold"), names={s.code: s.name for s in snapshot})
        payload = json.dumps(data, ensure_ascii=True, allow_nan=False).replace("<", "\\u003c")
        with open(os.path.join(HERE, "a40_card.html"), encoding="utf-8") as stream:
            original = stream.read().replace("__A40_DATA__", payload)
        try:
            from four_observation import render
            return original + render(data, output)
        except Exception as exc:
            print(f"::warning::四版观察展示失败: {exc}")
            return original + '<div>四版前瞻暂不可用，正式策略未受影响。</div>'
    except Exception as exc:
        print(f"::warning::A40 展示失败: {exc}")
        return '<div id="a40-compare">A40 对比暂不可用，请查看正式策略。</div>'


def render_html(*, pivot, window, sticky, defensive, snap, ranked, cols, steps,
                swap_days, tie_days, head1, head2, lead, overheated,
                overheat_dev, overheat_lead, info, source, now,
                watch=(), info_watch=(), freshness=(False, ""), live=(False, ""),
                recent=None, adj_note="", yearly=None, idx=None, ve_curve=None,
                ve_track=None, ve2_curve=None, vol_map=None, synth_ref=None,
                a40_card=""):
    primary = ((recent or {}).get("p3") or {}).get("decision") or {}
    primary_target = primary.get("target")
    defense_active = primary.get("state") == "DEF"
    heat_trigger = primary.get("heat_trigger", overheated)
    cells = [s.momentum for s in snap]
    vmax = max((abs(v) for m in cells for v in m.values() if v == v), default=1.0)

    def mcell(v, is_head):
        style = f"background:{_bg(v, vmax)};color:{_color(v)};font-weight:600"
        mark = " ★" if is_head else ""
        return f'<td class="num" style="{style}">{_fmt(v, pct=False, nd=1)}{mark}</td>'

    # 各列头名集合 (粘性带后)
    eff_heads = {st["eff_head"] for st in steps}

    # ---- 防守位 / 价值引擎判定（排名表防守行、③ 操作指引、防守位指南三处共用同一结论）----
    _def = next((r for r in snap if r.role == "defensive"), None)
    def_code = _def.code if _def else "防守位"
    def_nm = _def.name if _def else ""
    def_close = _def.close if _def else float("nan")
    ve_state = _def.ve_state if _def else "不适用"
    ve_ratio = _def.ve_ratio if _def else float("nan")
    ve_ma200 = _def.ma200 if _def else float("nan")
    ve_ok = ve_state in ("可买入", "应持有")     # 防守期该不该持有防守位
    # 只有真需要关注防守位（头名过热熔断）时, 才在防守位上标注"应该持有/应该持币"
    def_now_txt = ("现在应该持有" if ve_ok else "现在应该持币")

    # 排名表（末列 = MA20，由 乖离 = P/MA20−1 反推：MA20 = P / (1 + 乖离%)）
    def _ma20(r):
        if r.dev == r.dev and r.close > 0:
            return r.close / (1.0 + r.dev / 100.0)
        return float("nan")

    # 「切换至今」：该标的最近一次被系统买入 → 至今（或已换出）的价格涨跌。
    # ⚠️ 2026-10-31：该列已从排名表**删除**（用户要求）—— 它对每只标的都显示
    #   「最近一次被买入那一段」的历史收益，与实际只持一只的事实无关，容易被误读。
    #   函数保留备用（日后若做「历史持仓复盘」可直接复用），当前无调用点。
    # ★ 2026-10-29 修复（用户审阅指出）：必须绑定**主口径 D3+P3+抄底**的交易序列。
    #   原来用基础轮动（since），抄底换持后仍显示「513100 持仓 18 日」，
    #   与 ② 节「10-26 已换出 → 588170」直接打架。since_live 由 recent_rotations
    #   用主口径 trades 复算；缺失时才退回基础口径。
    _since = ((recent or {}).get("since_live")
              or (recent or {}).get("since") or {})
    _asof = (recent or {}).get("asof") or pivot

    def _since_cell(code):
        """返回 (显示文本, 颜色, 悬停明细, 是否陈旧, 移动端副文本)。

        ⚠️ 陈旧标记：若「买入日」距锚定日超过 120 个**日历日**（约半年），数字虽对
        但代表的是很久以前那一段行情（例 510300 最近一次被买入是 2023-07-31，
        收益率是三年前的），直接摆在「今日涨跌」旁边极易被误读为近期表现
        ⇒ 加淡色 + 虚线下划线。注意用「距今」而不是「该段持仓天数」——
        后者只描述那一段有多长，510300 那一段本身只有 15 个交易日。

        ★ 第 5 项「移动端副文本」（2026-10-25）：手机没有 hover，title 完全看不到，
          把「持仓/已换出 + 天数」直接渲染成 <small> 挂在单元格内，桌面端 CSS 隐藏。
        """
        d = _since.get(code)
        if not d:
            return "—", "#98a1ad", "回测区间内从未被系统买入", False, ""
        r_ = d.get("ret")
        if r_ is None or r_ != r_:
            return "—", "#98a1ad", "缺价，无法计算", False, ""
        v = r_ * 100.0
        _days = d.get("days") or 0
        tip = (f"{d['start']} 买入 → {d['end']}"
               f"（{'持有中' if d['holding'] else '已换出'}，持仓 {_days} 个交易日）")
        mob = f"{'持仓' if d['holding'] else '已换出'} {_days} 日"
        try:
            _gap = (pd.Timestamp(_asof) - pd.Timestamp(d["start"])).days
        except Exception:                                  # noqa: BLE001
            _gap = 0
        stale = bool(_gap > 120 and not d["holding"])
        if stale:
            tip += f"　⚠ 该买入日距 {_asof} 已 {_gap} 天，非近期表现"
            return f'<span class="stale">{v:+.2f}%</span>', _color(v), tip, True, mob
        return f"{v:+.2f}%", _color(v), tip, False, mob

    rank_rows = []
    # 「② 近期换仓复盘」同口径复算出的当前真实持仓（用于排名表里标出「你现在拿着哪只」）
    # ★ 2026-10-29：必须取**主口径**（p3）的最后一笔，否则抄底换持后仍标着基础轮动的 513100。
    _main_rows = (((recent or {}).get("p3") or {}).get("rows")
                  or (recent or {}).get("rows") or [])
    _held_row = None
    if recent and not recent.get("error") and _main_rows:
        try:
            _held_row = (_main_rows[-1] or {}).get("to")
        except Exception:                              # noqa: BLE001
            _held_row = None
    # 抄底锁定期（2026-10-29）：排名表在锁定期内不标「头名」为当前持仓，
    # 改为高亮真正持有的末位标的，并给横幅换一套「暂不随头名换仓」的措辞。
    _ws_lock = (((recent or {}).get("p3") or {}).get("weak_state")
                if (recent and not recent.get("error")) else None)
    _lock_code = str((_ws_lock or {}).get("code") or "") or None
    for i, r in enumerate(ranked, 1):
        _rcls = []
        # 锁定期内头名不是持仓 → 不再给 row-top1 蓝边，避免「第 1 行=你在拿的」错觉
        if i == 1 and not _lock_code:
            _rcls.append("row-top1")
        if _held_row and r.code == _held_row:
            _rcls.append("row-held")
        _tr = ' class="%s"' % " ".join(_rcls) if _rcls else ""
        _now_tag = ('<span class="tag nowheld">👈<span class="nwt"> 当前持仓</span></span>'
                    if (_held_row and r.code == _held_row) else "")
        rank_rows.append(
            f'<tr{_tr}>'
            f'<td class="num c-idx">{i}</td>'
            f'<td class="mono c-code">{r.code}</td>'
            f'<td class="c-nm">{html.escape(r.name)}{_now_tag}'
            f'<span class="code-sub">{r.code}</span></td>'
            f'<td class="num c-m20" style="color:{_color(r.momentum[window])};font-weight:600">'
            f'{_fmt(r.momentum[window])}</td>'
            f'<td class="num c-dev" style="color:{_color(r.dev)}">{_fmt(r.dev)}</td>'
            f'<td class="num c-px">{r.close:.3f}</td>'
            f'<td class="num c-chg" style="color:{_color(r.chg1)};font-weight:600">{_fmt(r.chg1)}</td>'
            f'<td class="num c-ma20">{_ma20(r):.3f}</td>'
            "</tr>")
    for r in snap:
        if r.role != "defensive":
            continue
        # ⚠️ 只有真进入防守期（头名过热熔断）才在防守行上打"应该持有/应该持币"标记,
        #    否则正常轮动时该行只作参考, 避免用户误以为要卖出手上的头名。
        if defense_active:
            _mark = ('<span class="tag defhot">正式防守持仓</span>' if primary_target == r.code
                     else '<span class="dim2">防守期 · 见正式目标持仓</span>')
        else:
            _mark = '<span class="dim2">防守参考</span>'
        # 指数口径徽标：把「基金 MA200 偏离」与「跟踪指数 MA200 偏离」并排展示。
        # ⚠️ 2026-10-20 排版改造：徽标原是塞进「名称」单元格里的 nowrap 内联块（宽 347px），
        #    它把名称列顶到 359px、整表 697px，导致右侧排名卡出现横向滚动条。
        #    现改为**独占一行**（colspan 跨 8 列的子行），文字可自然换行，表格最小宽度回落到内容本身。
        _ibadge = ""
        if idx:
            _fdv, _idv = float(idx["f_dev"]), float(idx["i_dev"])
            _cfd = RED if _fdv > 0 else GREEN
            _cid = RED if _idv > 0 else GREEN
            _ibadge = (f'<span class="idxbadge">MA200 偏离 ｜ 基金 '
                       f'<b style="color:{_cfd}">{_fdv:+.2f}%</b> ｜ '
                       f'指数{idx["code"]} <b style="color:{_cid}">{_idv:+.2f}%</b>'
                       f'（差 {idx["gap"]:+.2f}pp）</span>')
        # ⚠️ 2026-11-01（用户要求）：防守位 512040 及其 MA200 偏离子行**不再进排名表**。
        #   理由：① 它不参与动横20 排名（MEMORY.md 明确写着），列在这里本身自相矛盾；
        #   ② 它的全部数据（MA200 偏离 / 买线距离 / 历史胜率）已在下方
        #      「🛡 防守位操作指南」折叠框里完整展示，这里是重复。
        #   排名表从此只展示 1~9 名轮动标的，视觉更干净。
        _ = _ibadge  # 保留计算（下方折叠框仍用），此处不再渲染

    # ---- 年度表现（近 6 年，每年三根竖柱：基础轮动 / D3 单笔止损 / P3 追高止盈）----
    # yearly: [{year, ret, mdd, ...}] 来自长历史回测，ret/mdd 均为小数(0.5=50%)。
    # D3 / P3 的逐年数据从 recent['d3']['yearly'] / recent['p3']['yearly'] 取（同一次影子回测，不重算）。
    _yl = [d for d in (yearly or []) if d.get("year")]
    _yl = sorted(_yl, key=lambda d: str(d["year"]))[-6:]     # 近 6 年
    for _d in _yl:                            # 统一转成百分数
        if _d.get("ret") is not None:
            _d["ret"] = float(_d["ret"]) * 100.0
        if _d.get("mdd") is not None:
            _d["mdd"] = float(_d["mdd"]) * 100.0

    def _yy(src):
        """影子组合的逐年收益 → {year_str: {ret, mdd}}（百分数）"""
        out = {}
        for _d in (src or []):
            _r, _m = _d.get("ret"), _d.get("mdd")
            out[str(_d.get("year"))] = dict(
                ret=(float(_r) * 100.0 if _r is not None and _r == _r else None),
                mdd=(float(_m) * 100.0 if _m is not None and _m == _m else None))
        return out

    # 2026-10-31：第三条柱子由「D3 单笔止损」改为「D3+P3（不含抄底）」，
    #   与净值曲线统一口径 —— 三根柱只差「抄底」与「风控」两层，逐看更清楚。
    _dpy = _yy(((recent or {}).get("p3") or {}).get("dp_yearly"))
    _p3y = _yy(((recent or {}).get("p3") or {}).get("yearly"))

    # 三条序列：[(键, 显示名, 颜色, {year: ret}, {year: mdd})]
    # ★ 第一根 = D3+P3+抄底（默认执行组合）；后两根「基础轮动 / D3+P3（不含抄底）」为参照。
    _yseries = [
        ("p3", "D3+P3+抄底（默认）", CLR_P3, {k: v["ret"] for k, v in _p3y.items()},
         {k: v["mdd"] for k, v in _p3y.items()}),
        ("nv", "基础轮动", CLR_STRAT, {str(d["year"]): d.get("ret") for d in _yl},
         {str(d["year"]): d.get("mdd") for d in _yl}),
        ("dp", "D3+P3（不含抄底）", CLR_D3, {k: v["ret"] for k, v in _dpy.items()},
         {k: v["mdd"] for k, v in _dpy.items()}),
    ]
    _yv = [v for _k, _n, _c, rr, _m in _yseries for v in rr.values()
           if v is not None and v == v]
    _vmax = max([0.0] + _yv)
    _vmin = min([0.0] + _yv)
    _ytop = _vmax + max(6.0, abs(_vmax) * 0.16)     # 柱顶留标签空间（2026-11-03：0.24→0.16，省出竖向空间给柱子）
    _ybot = _vmin - max(5.0, abs(_vmin) * 0.40)     # 柱底留标签空间
    _yspan = (_ytop - _ybot) or 1.0

    # ---- SVG 竖柱分组图（viewBox 定幅，宽度 100% 自适应）----
    # ★ 2026-11-03（用户要求）本图三处改造：
    #   ① 图例从 SVG 里搬到 HTML（.ytdleg）—— SVG 内的 tspan 会随整图等比缩放，
    #      字号没法单独控制；搬出来才能与正文同规格、窄屏还能自动换行；
    #   ② 每年柱组下面直接印灰字「回撤 −14.8%」，底部那段整段解释文字删掉；
    #   ③ 画布由 300×224 改扁成 300×158 ⇒ 同样的卡片高度下绘图区能横向铺满，
    #      柱宽由约 14px 提到约 20px，柱子不再拥挤。
    _VW, _VH = 300.0, 158.0
    _PX0, _PX1 = 6.0, 294.0                        # 绘图区左右
    _PYT, _PYB = 6.0, 124.0                        # 绘图区上下（118pt 高）
    _PH = _PYB - _PYT
    _ZY = _PYB - (0.0 - _ybot) / _yspan * _PH      # 零轴线 y
    _nyr = max(1, len(_yl))
    _nser = len(_yseries)
    _bw = 11.5                                    # 柱宽
    _dgap = 10.0                                  # 组间距（保证跨组柱心距 ≥ 标签宽，永不相撞）
    # 组内柱心距 s：_nyr*((_nser-1)*s + bw) + (_nyr-1)*dgap = 绘图区宽
    _s = (((_PX1 - _PX0) - (_nyr - 1) * _dgap - _nyr * _bw)
          / max(1.0, _nyr * (_nser - 1)))
    _grp_w = (_nser - 1) * _s + _bw               # 单组宽度
    _gstep = _grp_w + _dgap                       # 组步进

    def _sy(v):
        return _PYB - (v - _ybot) / _yspan * _PH

    _yparts = [
        # 零轴线
        f'<line x1="{_PX0}" y1="{_ZY:.1f}" x2="{_PX1}" y2="{_ZY:.1f}" '
        f'stroke="#c9cfd8" stroke-width="1"/>',
    ]
    for _gi, _d in enumerate(_yl):
        _yr = str(_d.get("year", ""))
        _gx = _PX0 + _gi * _gstep + (_PX1 - _PX0 - (_nyr * _grp_w + (_nyr - 1) * _dgap)) / 2.0
        # 组分隔虚线
        if _gi:
            _sx = _gx - _dgap / 2.0
            _yparts.append(f'<line x1="{_sx:.1f}" y1="{_PYT-4}" x2="{_sx:.1f}" '
                           f'y2="{_PYB+4}" stroke="#eceef2" stroke-width="1" '
                           f'stroke-dasharray="2 2"/>')
        _gbars, _glabs = [], []          # 本年的柱与数值标签（标签最后统一发，避免互相压字）
        for _ki, (_k, _n, _c, _rr, _mm) in enumerate(_yseries):
            _v = _rr.get(_yr)
            _bx = _gx + _ki * _s
            if _v is None or _v != _v:
                _gbars.append(
                    f'<rect x="{_bx:.1f}" y="{_ZY-1:.1f}" width="{_bw:.1f}" '
                    f'height="2" fill="#e3e6ea"><title>{_yr} {_n}: 无数据</title></rect>')
                continue
            _h = abs(_v) / _yspan * _PH
            _by = _ZY - _h if _v >= 0 else _ZY
            _md = _mm.get(_yr)
            _tip = f"{_yr} {_n}: {_v:+.1f}%"
            if _md is not None and _md == _md:
                _tip += f" · 最大回撤 {_md:.1f}%"
            _gbars.append(
                f'<rect x="{_bx:.1f}" y="{_by:.1f}" width="{_bw:.1f}" '
                f'height="{max(_h, 0.8):.1f}" fill="{_c}" rx="1.5" '
                f'opacity="{1.0 if _k == "nv" else 0.82}">'
                f'<title>{html.escape(_tip)}</title></rect>')
            # 数值标签基准位：正值在柱上方、负值在柱下方（离零轴更远那侧）
            _ly0 = (_by - 3.0) if _v >= 0 else (_by + _h + 7.5)
            _glabs.append([_bx + _bw / 2.0, _ly0, _c, _v, _ki])
        _yparts.extend(_gbars)
        # 标签避撞：三根柱的数值接近时（如 2021 年 D3 与 P3 相等）标签会压字。
        # 左右两根相距 2*(bw+gap)≈34pt，与中间那根只隔 17pt，而标签宽约 18pt
        # ⇒ 只需把中间那根（D3）逐步推远；推不开就放到同侧三标签的最外侧。
        if len(_glabs) == 3:
            _mid = _glabs[1]
            _side = [_glabs[0], _glabs[2]]
            _hw, _hh = 9.2, 3.4                      # 标签半宽 / 半高（保守估值）

            def _hit(a, b):
                return (abs(a[0] - b[0]) < 2 * _hw and abs(a[1] - b[1]) < 2 * _hh)

            for _ in range(10):
                if not any(_hit(_mid, s) for s in _side):
                    break
                _mid[1] += -2.0 if _mid[3] >= 0 else 2.0    # 正值上推、负值下推
            if any(_hit(_mid, s) for s in _side):
                _oth = [s[1] for s in _side]
                if _mid[3] >= 0:
                    _mid[1] = max(_PYT + 2.0, min(_oth) - 8.0)   # 正值：抬到最高那个之上
                else:
                    _mid[1] = min(_PYB + 7.0, max(_oth) + 8.0)   # 负值：压到最低那个之下
        for _lx, _ly, _lc, _lv, _ki in _glabs:
            _yparts.append(
                f'<text x="{_lx:.1f}" y="{_ly:.1f}" font-size="6.4" '
                f'text-anchor="middle" fill="{_lc}" font-weight="600">'
                f'{_lv:+.1f}</text>')
        # 年份标签 + 当年最大回撤（灰字，取默认口径 D3+P3+抄底）
        _yparts.append(f'<text x="{_gx + _grp_w / 2:.1f}" y="{_PYB + 13:.1f}" '
                       f'font-size="7.2" text-anchor="middle" fill="#5b6472" '
                       f'font-weight="600">{_yr}</text>')
        _gy_md = (_p3y.get(_yr) or {}).get("mdd")
        if _gy_md is not None and _gy_md == _gy_md:
            _yparts.append(
                f'<text x="{_gx + _grp_w / 2:.1f}" y="{_PYB + 24.5:.1f}" '
                f'font-size="5.9" text-anchor="middle" fill="#98a1ad" '
                f'letter-spacing="-0.15">回撤 {_gy_md:.1f}%</text>')
    # 刻度参考（画在绘图区内侧，避免与「年份 / 回撤」两行标签抢位置）
    _yparts.append(f'<text x="{_PX1}" y="{_PYT + 6.5:.1f}" font-size="5.8" '
                   f'text-anchor="end" fill="#c8ced6">{_ytop:.0f}%</text>')
    _yparts.append(f'<text x="{_PX1}" y="{_PYB - 1.5:.1f}" font-size="5.8" '
                   f'text-anchor="end" fill="#c8ced6">{_ybot:.0f}%</text>')
    ytd_svg = (f'<svg viewBox="0 0 {_VW:.0f} {_VH:.0f}" width="100%" '
               f'preserveAspectRatio="xMidYMid meet" role="img" '
               f'aria-label="年度表现分组柱状图">{"".join(_yparts)}</svg>')

    n_yr = len(_yl)
    # ---- 图例：HTML 一行 chips（原来塞在 SVG 里，缩放时字号不可控）----
    _leg_html = "".join(
        f'<span class="ytdlg"><i style="background:{c}"></i>{n}</span>'
        for _k, n, c, _r, _m in _yseries)

    # ---- 柱下双窗口对照（2026-11-03 用户要求）----
    # 2020 行 = 主口径 recent['p3']（与页面所有数字同源）；
    # 2014 行 = recent['longwin']（研究 CSV 同参数重跑，只为补 2014~2018 那段）。
    _cmp_rows = []

    def _cmp_add(label, years_txt, total, ann, mdd, cur, tip):
        if total is None and ann is None:
            return
        _ct = RED if (total or 0) > 0 else GREEN
        _ca = RED if (ann or 0) > 0 else GREEN
        _at = f"{ann:+.1f}%" if ann is not None else "—"
        _tt = f"{total:+.1f}%" if total is not None else "—"
        _mt = f"{mdd:.1f}%" if mdd is not None else "—"
        _cmp_rows.append(
            f'<tr{" class=\"now\"" if cur else ""} title="{html.escape(tip)}">'
            f'<td>{label}<i>{years_txt}</i></td>'
            f'<td class="num" style="color:{_ca}">{_at}</td>'
            f'<td class="num" style="color:{_ct}">{_tt}</td>'
            f'<td class="num ytdmddv">{_mt}</td></tr>')

    _pk = ((recent or {}).get("p3") or {})
    if _pk.get("ok"):
        _yrs, _annp = None, None
        try:
            _b = pd.Timestamp(str(recent.get("base") or "2019-12-31"))
            _e = pd.Timestamp(str(recent.get("asof")))
            _yrs = (_e - _b).days / 365.25
        except Exception:                      # noqa: BLE001
            _yrs = None
        try:
            if _pk.get("navs") is not None:
                _annp = float(bl.stats(_pk["navs"])["ann"]) * 100.0
        except Exception:                      # noqa: BLE001
            _annp = None
        _cmp_add("2020 至今", (f"{_yrs:.1f} 年" if _yrs else ""),
                 _pk.get("total"), _annp, _pk.get("mdd"), True,
                 f"主口径 D3+P3+抄底：{recent.get('base')} → {recent.get('asof')}，"
                 f"与页面其他数字完全同源")
    _lw = ((recent or {}).get("longwin") or {})
    if _lw.get("total") is not None and not _lw.get("error"):
        _cmp_add("2014 至今", (f"{_lw.get('years'):.1f} 年" if _lw.get("years") else ""),
                 _lw.get("total"), _lw.get("ann"), _lw.get("mdd"), False,
                 f"研究口径：{_lw.get('start')} → {_lw.get('end')}，同参数同成本在"
                 f"「2014 起」长历史上重跑；该 CSV 的 P3 滚动分位起点不同，"
                 f"与上一行不作逐位比较")
    _cmp_html = ""
    if _cmp_rows:
        _cmp_html = ('<div class="ytdcmpw"><table class="ytdcmp"><thead><tr>'
                     '<th>区间</th><th class="num">平均年收益</th>'
                     '<th class="num">累计收益</th><th class="num">最大回撤</th>'
                     '</tr></thead><tbody>' + "".join(_cmp_rows) + "</tbody></table></div>")

    ytd_block = f"""
<div class="ytdchart">
<div class="ytdh">年度表现<span class="sphs">（近 {n_yr} 年 · 三柱对比）</span></div>
<div class="ytdleg">{_leg_html}<span class="ytdnote">灰字＝当年最大回撤</span></div>
<div class="ytdbody">
{ytd_svg}
</div>
{_cmp_html}
</div>"""

    # 阶梯表
    lad_rows = []
    for r in snap:
        tds = "".join(mcell(r.momentum.get(n, float("nan")), r.code in eff_heads)
                      for n in cols)
        cls = " class='def'" if r.role == "defensive" else ""
        lad_rows.append(
            f"<tr{cls}><td class='mono'>{r.code}</td><td>{html.escape(r.name)}</td>"
            f"{tds}"
            f'<td class="num">{r.close:.3f}</td>'
            f'<td class="num" style="color:{_color(r.chg1)};font-weight:600">{_fmt(r.chg1)}</td>'
            "</tr>")

    # 逐列头名
    step_rows = []
    nm_by_code = {r.code: r.name for r in snap}
    for st in steps:
        h, s = st["head"], st["second"]
        if st["is_swap"]:
            tag = "<span class='tag swap'>换仓日</span>"
        elif st["held"]:
            tag = (f"<span class='tag tie'>粘性带保留 {st['eff_head']}</span>")
        elif st["tied"]:
            tag = "<span class='tag tie'>平手带内</span>"
        else:
            tag = ""
        st_lead = st["lead"]          # 注意: 不能覆盖外层的 lead 参数
        gap = max(0.0, sticky - st_lead) if st_lead == st_lead else float("nan")
        if gap != gap:
            gap_txt = "-"
        elif gap <= 1e-9:
            gap_txt = "<span class='good'>已达标</span>"
        else:
            gap_txt = f"差 {gap:.2f}pp"
        eff = st["eff_head"]
        eff_txt = ((f"<span class='mono'>{eff}</span> "
                    f"{html.escape(nm_by_code.get(eff, ''))}") if eff else "-")
        step_rows.append(
            f"<tr><td class='num'>{st['idx']}</td><td class='num'>横{st['n']}</td>"
            f"<td class='mono'>{h.code}</td><td>{html.escape(h.name)}</td>"
            f"<td class='num' style='color:{_color(h.momentum[st['n']])}'>"
            f"{_fmt(h.momentum[st['n']])}</td>"
            f"<td class='mono'>{(s.code if s else '-')}</td>"
            f"<td class='num'>{_fmt(st_lead, pct=False, sign=True)}pp</td>"
            f"<td class='num'>{gap_txt}</td>"
            f"<td>{eff_txt}</td><td>{tag}</td></tr>")

    # ---- 今日操作指引（第 1 列 = 今日；叠加过热熔断后的最终建议）----
    t0 = steps[0]
    eff0 = t0["eff_head"]
    eff0_nm = nm_by_code.get(eff0, "")
    # 「② 近期换仓复盘」与本报告同规则同口径复算出的「当前应持仓」，
    # 用于粘性带平手时判定"保留谁"——阶梯推演只知窗口内的列链，不知道真实上一持仓。
    _prev_held = None
    if recent and not recent.get("error") and _main_rows:
        try:
            _prev_held = (_main_rows[-1] or {}).get("to")
        except Exception:                              # noqa: BLE001
            _prev_held = None
    # def_code / def_nm / ve_state / ve_ok / def_now_txt 已在上方（排名表前）算好，此处直接复用。
    if defense_active or (not primary and overheated):
        if ve_state == "数据不足":
            final_code, final_nm = "CASH", CASH_LABEL
            final_note = ("当前处于防守期，防守位 200 日线数据不足，"
                          "价值引擎无法判定 → 持币")
        elif ve_ok:
            final_code, final_nm = def_code, def_nm
            final_note = (f"当前处于防守期；"
                          f"价值引擎对防守位判定为「{ve_state}」"
                          f"（偏离 MA200 {ve_ratio:+.2f}%）→ 建议切到防守位")
        else:
            final_code, final_nm = "CASH", CASH_LABEL
            final_note = (f"头名已触发过热熔断（乖离 {head1.dev:+.2f}% 或 领先 {lead:+.2f}pp 触线）；"
                          f"但价值引擎对防守位判定为「{ve_state}」"
                          f"（偏离 MA200 {ve_ratio:+.2f}%，已涨破 +6% 卖出线）→ 防守期持币，不买防守位")
    else:
        final_code, final_nm = eff0, eff0_nm
        _held_nm = nm_by_code.get(_prev_held or "", "")
        if _prev_held and _held_nm and _prev_held != eff0 and lead < sticky:
            # 粘性带内平手 → 保留「② 近期换仓复盘」同口径复算的真实上一持仓，
            # 而非阶梯推演自己算出来的列链头名（两者可能不同，阶梯不知真实持仓）
            final_code, final_nm = _prev_held, _held_nm
            final_note = (f"今日头名 {head1.code} 领先次名仅 {lead:+.2f}pp，"
                          f"落在粘性带（&lt;{sticky:.1f}pp）内视为平手 → "
                          f"<b>保留上一持仓 {final_code} {html.escape(final_nm)}</b>"
                          f"（阶梯推演的有效头名为 {eff0} {html.escape(eff0_nm)}，"
                          f"不换仓、不产生成本）")
        else:
            final_note = ("头名未过热，按「粘性带后有效头名」持仓"
                          if not (t0["held"] or t0["tied"]) else
                          f"今日领先 {t0['lead']:+.2f}pp &lt; {sticky:.1f}pp，视为平手 → 保留原持仓")
    # ---- 主口径覆盖（2026-10-26 接入抄底后必须补）----
    # 上面的 final_code 只由「当日阶梯 + 粘性带 + 过热」决定，**不知道** D3/P3 冷却
    # 与抄底规则；而生产默认口径 = LIVE_COMPOSITE（D3+P3+抄底）。
    # 不对齐会出现「顶部胶囊说 588170、下方操作表说 513100」的自相矛盾。
    # 故以 recent["p3"]（同一次回测算出的真实持仓）为准覆盖。
    _p3v = ((recent or {}).get("p3") or {})
    _weak_active = bool(_p3v.get("weak_active"))
    # 2026-11-26 空仓期低吸接入：与抄底互斥（抄底持仓期 held!=CASH，低吸不触发）
    _dip_active = bool(_p3v.get("dip5_active"))
    _dip_day = _p3v.get("dip5_day")
    _dip_hold_n = _p3v.get("dip5_hold_n")
    _dip_thr = _p3v.get("dip5_thr")
    if _p3v.get("ok") and _p3v.get("hold") and (_p3v["hold"] != final_code
                                               or _dip_active):
        _ph, _ph_nm = _p3v["hold"], (_p3v.get("hold_name") or "")
        if _ph == "CASH":
            # 2026-10-28 用户需求：空仓期要直观显示「已经空仓几天」
            # 2026-11-26 二次精简：不再重复「今日空仓」（胶囊已说），只补「什么原因 + 几天」
            _cd = _p3v.get("cash_days")
            _cd_txt = (f"，<b>已空仓 {int(_cd)} 个交易日</b>"
                       if isinstance(_cd, (int, float)) and _cd > 0 else "")
            _src = str(_p3v.get("cash_src") or "").upper()
            _src_txt = ("D3 止损" if _src == "D3"
                        else ("P3 追高止盈" if _src == "P3" else "规则冷却"))
            final_note = f"<b>{_src_txt}</b>触发的冷却期{_cd_txt}"
        elif _weak_active:
            # 不再重复「排名末位 XXX」——「今日建议持仓 = XXX」与胶囊已说过（2026-10-28 去重）
            final_note = "依据：主选池动横20 <b>全部为负</b>，抄底规则取末位"
        elif _dip_active:
            # 2026-11-26 空仓期低吸：明确写出「不是轮动头名，而是空仓期补仓」
            _dn = (f"，第 <b>{int(_dip_day)}/{int(_dip_hold_n)}</b> 天"
                   if isinstance(_dip_day, (int, float))
                   and isinstance(_dip_hold_n, (int, float)) else "")
            _due = (isinstance(_dip_day, (int, float)) and isinstance(_dip_hold_n, (int, float))
                    and _dip_day >= _dip_hold_n)
            if _due:
                # 🔴 2026-11-27：满 N 日当日必须显式提示卖出，否则用户不知道今天要动手。
                final_note = (f"低吸已满 <b>{int(_dip_hold_n)}/{int(_dip_hold_n)}</b> 天 → "
                              f"<b>今日尾盘卖出 {html.escape(str(_ph))}、换回国债</b>"
                              f"（次日收盘才卖不如不买）")
            else:
                _thr_txt = (f"roc5 ≤ {_dip_thr:.0f}%" if isinstance(_dip_thr, (int, float))
                            else "池内急跌")
                final_note = (f"依据：主口径处于空仓期，且主选池有标的 <b>{_thr_txt}</b> → "
                              f"按低吸专用B确定标的、持 {int(_dip_hold_n) if isinstance(_dip_hold_n, (int, float)) else 5} "
                              f"个交易日{_dn}（非轮动头名，到期回国债）")
        else:
            final_note = (f"主口径调整为 <b>{_ph} {html.escape(_ph_nm)}</b>")
        final_code, final_nm = _ph, _ph_nm


    # ---- 指数口径条带（跨 4 列独占一行，跟在「防守位」行下面，就地可见不用往下翻）----
    # 用户 2026-10-19 要求：基金口径与「跟踪指数」口径的 MA200 偏离各是多少、差多少。
    # 两个口径的偏离天然不等（基金=前复权含分红回补，指数=价格指数除息扣点位），
    # 所以这里只做「并列展示 + 距 −3% 买线还差多少」，不改判定规则。
    _grow = ""
    if idx:
        _fdv, _idv = float(idx["f_dev"]), float(idx["i_dev"])
        _cfd = RED if _fdv > 0 else GREEN
        _cid = RED if _idv > 0 else GREEN

        def _dist(v):
            """到 −3% 买线的距离：v 高于 −3% → 还差多少 pp；v 低于 −3% → 已破多少 pp。"""
            if v <= -3.0:
                return f"已破 {-3.0 - v:.2f}pp"
            return f"还差 {v + 3.0:.2f}pp"
        if _idv <= -3.0 and _fdv > -3.0:
            _gtip = ("⚑ 指数已先破 −3%，基金还差 "
                     f"<b>{_fdv + 3.0:.2f}pp</b>：可先备资金，"
                     "但按回测所用基金口径<b>尚未触发</b>（改规则未验证）")
            _gtip_cls = "hot"
        elif _fdv <= -3.0 and _idv <= -3.0:
            _gtip = "✅ 两个口径都已跌破 −3% → 按价值引擎<b>该建仓 / 补仓</b>防守位"
            _gtip_cls = "pos"
        elif _fdv <= -3.0:
            _gtip = "基金已破 −3%、指数未破 → 以基金口径为准，<b>可建仓 / 补仓</b>"
            _gtip_cls = "pos"
        else:
            _gtip = ""
            _gtip_cls = ""
        # 2026-10-20 排版改造：原来是两段文字硬塞进「依据」窄列（约 190px），被迫折成 4~5 行，
        # 而左边「今日动作」列下方大片留白 → 改成**跨 4 列独占一行**的条带，
        # 三个数值做成并列 chip（自动换行），结论单独一行，文字横向铺开、不再挤压。
        _grow_cls = "hotx" if overheated else "dimx"
        _grow = (
            f"<tr class='defx {_grow_cls}'><td colspan='4'>"
            '<div class="gidxbar">'
            '<span class="k">MA200 偏离（买线 −3%）</span>'
            f'<span class="v">基金 {def_code} <b style="color:{_cfd}">{_fdv:+.2f}%</b>'
            f'<i>{_dist(_fdv)}</i></span>'
            f'<span class="v">指数 {idx["code"]} <b style="color:{_cid}">{_idv:+.2f}%</b>'
            f'<i>{_dist(_idv)}</i></span>'
            f'<span class="v">口径差 <b>{idx["gap"]:+.2f}pp</b></span>'
            # 历史胜率（2026-10-29 用户要求）：用户实持 512040，需要知道这套规则的历史命中率
            + (f'<span class="v">历史胜率 <b style="color:#42474f">{ve_curve["win_rate"]:.0f}%</b>'
               f'<i>{ve_curve["trips_n"]} 笔已平仓 · 均 {ve_curve["trip_avg"]:+.2f}%</i></span>'
               if (ve_curve or {}).get("win_rate") is not None else "")
            + '</div>'
            # 近 1 年偏离区间：判「今天 −4.38% 到底算便宜还是还在半山腰」的参照
            + _hspan_html(idx.get("f_span"), buy_label="−3% 买线",
                          alt=idx.get("i_span"), alt_label="指数口径",
                          hold_stat=dict(
                              avg=(ve_curve or {}).get("avg_hold_days"),
                              n=(ve_curve or {}).get("hold_days_n", 0),
                              last=(ve_curve or {}).get("last_hold_days"),
                              live=(ve_curve or {}).get("last_hold_live", False)))
            + (f'<div class="gidxnote {_gtip_cls}">{_gtip}</div>' if _gtip else "")
            + "</td></tr>")
    else:
        _grow = ""

    # ---- 512890 红利低波「回踩 MA200 买 / 超 +6% 卖」每日跟踪（2026-10-21 新增）----
    # 用户要求：在 512040 防守位下面增加一条同规格的每日跟踪，用于提醒当日操作。
    # 规则与 512040 的写法完全一致（同一状态机），只是买线不同：
    #   512040 = 低于 MA200 3 个点买（×0.97）；512890 = 回踩 MA200 即买（×1.00）。
    # ⚠️ 这是**独立策略**，不参与轮动排名、不受过热熔断控制、也不替代防守位。
    _trow = ""
    _tv_card = ""
    if ve_track:
        _t = ve_track
        _tdev = float(_t["dev"])
        _tcls = RED if _tdev > 0 else GREEN
        if _t["zone"] == "buy":
            _tact = f"<b class='good'>{_t['action']} {_t['code']}</b>"
            _tact_cls = "tvbuy"
        elif _t["zone"] == "sell":
            _tact = f"<b class='warn'>{_t['action']}</b>"
            _tact_cls = "tvsell"
        else:
            # ★ 2026-11-01（用户要求）：临界预警 —— 距买线/卖线 < 0.5pp 时升级为橙色提示。
            #   痛点：今天 512890 持有 197 天、浮盈近 10%、距 +6% 卖线只差 0.12pp，
            #   却只显示「继续持有」埋在表格小字里，临门一脚最容易漏单。
            _NEAR = 0.5
            _tsell = _t.get("to_sell")
            _tbuy = _t.get("to_buy")
            # ★ 2026-11-24 修复：临界文案必须跟随 holding 状态。
            #   原版无条件写「继续持有」，空仓（持国债等入场）且价格逼近卖线/买线时
            #   会误显示成持有 ETF，与下方详解「空仓期持国债」直接矛盾，误导实盘。
            _hold_txt = "继续持有" if _t["holding"] else f"持 {CASH_PROXY} 国债等入场"
            if isinstance(_tsell, (int, float)) and 0 <= _tsell < _NEAR:
                _near_tip = ("留意挂单止盈" if _t["holding"] else "未持有，不追、等回踩")
                _tact = (f"<b class='warn'>{_hold_txt}</b>"
                         f"<span class='near'>⚠ 距 +6% 卖线仅差 "
                         f"{_tsell:.2f}pp，{_near_tip}</span>")
                _tact_cls = "tvnear"
            elif isinstance(_tbuy, (int, float)) and 0 <= _tbuy < _NEAR:
                _near_tip = ("可留意回踩买点" if _t["holding"] else "临近买线，准备入场")
                _tact = (f"<b class='warn'>{_hold_txt}</b>"
                         f"<span class='near'>⚠ 距 MA200 买线仅差 "
                         f"{_tbuy:.2f}pp，{_near_tip}</span>")
                _tact_cls = "tvnear"
            else:
                _tact = f"<b>{_t['action']}</b>"
                _tact_cls = "tvmid"
        # 距两条线的距离（只在有意义时给出提示方向）
        if _tdev < 0:
            _tbuy_txt = f"已破 <b>{-_tdev:.2f}pp</b>"
        else:
            _tbuy_txt = f"还差 <b>{_tdev:.2f}pp</b>"
        # 2026-11-16：sell 区间且已空仓时 to_sell 为负，原来会显示「还差 -1.23pp」，改成「已越 1.23pp」
        _tsell_txt = (f"已越 <b>{-_t['to_sell']:.2f}pp</b>" if _t["to_sell"] < 0
                      else f"还差 <b>{_t['to_sell']:.2f}pp</b>")
        if _t["zone"] == "mid":
            # ★ 2026-10-26：mid 区间原本还有一句「介于买入线~卖出线之间 → 继续持有，
            #   距卖线还差 X pp」，但「偏离/距买线/距卖线/状态」在上面的 .tvbar 里已给全，
            #   「继续持有」也在那儿 —— 三行里同一个事实说了三遍，故 mid 不再输出本句。
            #   buy / sell 两个区间是**强指令**（该买 / 该卖），继续保留。
            _tnote = ""
            _tnote_cls = ""
        elif _t["zone"] == "buy":
            if _t["holding"]:
                _tnote = (f"收盘已跌破买线（回踩 MA200），本就持有 → <b>继续持有 / 可补仓</b>。")
            else:
                _tnote = (f"✅ 收盘跌破买线（回踩 MA200）→ <b>按规则该买入 {_t['code']}</b>。")
            _tnote_cls = "pos"
        else:
            if _t["holding"]:
                _tnote = (f"⚠️ 收盘已涨破 +6% 卖线 → <b>按规则该卖出</b>，"
                          f"卖出后资金换持 <b>{CASH_PROXY} 国债</b>，需重新回踩才买回。")
            else:
                _tnote = (f"已涨破卖线、当前空仓 → <b>空仓期持 {CASH_PROXY} 国债</b>，"
                          f"不追高，等回踩 MA200 再买。")
            _tnote_cls = "hot"
        _lb = (f"最近买入 {_t['last_buy']:%Y-%m-%d}" if _t["last_buy"] is not None
               else "窗口内无买入信号")
        _ls = (f"最近卖出 {_t['last_sell']:%Y-%m-%d}" if _t["last_sell"] is not None
               else "窗口内无卖出信号")
        _tstate = ("持有中" if _t["holding"]
                   else (f"持 {CASH_PROXY} 国债" if CASH_PROXY else "持币中"))
        # ---- 参考口径对比（2026-11-16 用户要求）----
        # 用户原话：「在策略二的极值与规则的胶囊里增加上参考口径的对比，简单对比一下
        # 当前价格与买线与卖线」。合成价是「7 只同指数 ETF 日收益中位数」拼出来的
        # **归一化指数**（量级 ~100），绝对价位与 512890 真实价（~1.26）不可直接比，
        # 所以统一**折算到 512890 当日价位**再并列：
        #   折算买线 = 512890 现价 /(1 + 参考偏离%)  （偏离 0% 即参考口径的买线）
        #   折算卖线 = 折算买线 × sell
        # 这样两套口径的三条线落在同一价格坐标上，一眼能看出差多少。
        # ⚠ 纯展示：不参与 _t 的任何判定，也不改写 zone/action。
        _rref_txt = ""
        if synth_ref:
            _rv = float(synth_ref["dev"])
            _rbase = float(_t["close"]) / (1.0 + _rv / 100.0)
            _rbl = _rbase * float(synth_ref.get("buy") or 1.0)
            _rsl = _rbase * float(synth_ref.get("sell") or 1.06)
            _rcl = RED if _rv > 0 else GREEN
            _rb_txt = (f"已破 {abs(float(synth_ref['to_buy'])):.2f}pp"
                       if float(synth_ref["to_buy"]) < 0
                       else f"还差 {float(synth_ref['to_buy']):.2f}pp")
            _rs_txt = (f"已越 {abs(float(synth_ref['to_sell'])):.2f}pp"
                       if float(synth_ref["to_sell"]) < 0
                       else f"还差 {float(synth_ref['to_sell']):.2f}pp")
            _rst = ("持有中" if synth_ref["holding"]
                    else (f"持 {CASH_PROXY} 国债" if CASH_PROXY else "持币"))
            _rref_txt = (
                f'<span class="v refk">参考口径 <i>7 只同指数合成·折算价</i>'
                f'买线 <b>{_rbl:.4f}</b><i>{_rb_txt}</i>'
                f'　卖线 <b>{_rsl:.4f}</b><i>{_rs_txt}</i>'
                f'　偏离 <b style="color:{_rcl}">{_rv:+.2f}%</b>'
                f'　<b>{_rst}</b></span>')
        # ★ 2026-11-02（用户要求第 2 点）：512890 从折叠框里**提出来常显**，
        #   并把原来的「主行 + 进度条」压成一张 2 行小卡：标题行给结论与现价，
        #   数据条给两条线的距离 + 胜率 + 固收+，其余（规则/极值/最近买卖）收进 <details>。
        _tvbar_html = (
            f'<div class="tvbar">'
            f'<span class="k">规则：回踩 MA200 买 / 超 +6% 卖 · 空仓持 {CASH_PROXY} 国债</span>'
            f'<span class="v">买线 <b>{_t["buy_line"]:.4f}</b>'
            f'<i>{_tbuy_txt}</i></span>'
            f'<span class="v">卖线 <b>{_t["sell_line"]:.4f}</b>'
            f'<i>{_tsell_txt}</i></span>'
            f'<span class="v">偏离 <b style="color:{_tcls}">{_tdev:+.2f}%</b></span>'
            f'<span class="v">状态 <b>{_tstate}</b></span>'
            # 参考口径（同指数合成中位数）并列对照 —— 2026-11-16 用户要求
            + _rref_txt
            # 历史胜率（2026-10-29 用户要求）：512890 也实持，同样给命中率
            + (f'<span class="v">历史胜率 <b style="color:#42474f">{ve2_curve["win_rate"]:.0f}%</b>'
               f'<i>{ve2_curve["trips_n"]} 笔已平仓 · 均 {ve2_curve["trip_avg"]:+.2f}%</i></span>'
               if (ve2_curve or {}).get("win_rate") is not None else "")
            + '</div>'
            # 近 1 年偏离区间：判「现在 +2.42% 该不该等回踩」的参照
            + _hspan_html(_t.get("span"), buy_label="MA200 买线",
                          hold_stat=dict(
                              avg=(ve2_curve or {}).get("avg_hold_days"),
                              n=(ve2_curve or {}).get("hold_days_n", 0),
                              last=(ve2_curve or {}).get("last_hold_days"),
                              live=(ve2_curve or {}).get("last_hold_live", False)))
            + (f'<div class="gidxnote {_tnote_cls}">{_tnote}</div>' if _tnote else "")
            + (f'<div class="tvcdx">{_lb}、{_ls}</div>'))
        # 表格形态（仅在需要并进主表时使用，例如过热熔断期）
        _trow = (
            f"<tr class='tvmk {_tact_cls}'><td class='mono'>{_t['code']}</td>"
            f"<td class='nm2'>{html.escape(_t['name'] or '')} "
            f"<span class='tag tvt'>策略二 · 每日跟踪</span></td>"
            f"<td>{_tact}</td>"
            f"<td class='rs'>收盘 <b>{_t['close']:.3f}</b> / MA200 "
            f"<b>{_t['ma200']:.4f}</b>；{_lb}、{_ls}</td></tr>"
            f"<tr class='tvx'><td colspan='4'>{_tvbar_html}</td></tr>")
        # 常显卡片（2026-11-02）：紧跟在主策略下方
        # ⚠️ 固收+ 数据挂在 ve_track 上（build_ve_track 的返回），不是 ve2_curve —— 
        #   卡片那边也是 `_ve_curve_block(ve2_curve, fi=(ve_track or {}).get("fi"))`。
        _fi2 = (ve_track or {}).get("fi") or {}
        _tv_card = (
            '<div class="tvcard">'
            '<div class="tvch">'
            f'<span class="tvcname">📌 策略二 · {_t["code"]} '
            f'{html.escape(_short_hold(_t["name"] or ""))}</span>'
            f'<span class="tvcact">{_tact}</span>'
            f'<span class="tvcpx">现价 <b>{_t["close"]:.3f}</b> / MA200 '
            f'<b>{_t["ma200"]:.4f}</b>（偏离 '
            f'<b style="color:{_tcls}">{_tdev:+.2f}%</b>）</span>'
            '</div>'
            '<div class="tvcbar">'
            f'<span>卖线 <b>{_t["sell_line"]:.4f}</b> {_tsell_txt}</span>'
            f'<span>买线 <b>{_t["buy_line"]:.4f}</b> {_tbuy_txt}</span>'
            + (f'<span>胜率 <b style="color:#42474f">{ve2_curve["win_rate"]:.0f}%</b>'
               f'（{ve2_curve["trips_n"]} 笔均 {ve2_curve["trip_avg"]:+.2f}%）</span>'
               if (ve2_curve or {}).get("win_rate") is not None else "")
            + (f'<span>固收+ 年化 <b style="color:#42474f">{_fi2["ann"]:.2f}%</b>'
               f'<i>（MDD {_fi2["mdd"]:.1f}% · {_fi2["years"]:.1f} 年）</i></span>'
               if _fi2.get("ann") is not None else "")
            + '<details class="tvcd"><summary>极值与规则</summary>'
              f'{_tvbar_html}</details>'
            '</div></div>')

    # 首行的「动作」不能再写死「无需动作」：抄底换持 / 主口径空仓都会真的产生交易。
    # 以「主口径持仓 vs 当前真实持仓」判定是否换仓。
    # ★ 2026-10-27：「当前持 X」必须用**主口径**的昨日持仓（prev_hold）——
    #   主口径昨天可能刚抄底换过仓（如 588170），与基础轮动的持仓（513100）不同；
    #   用基础轮动的持仓会显示成「当前持 513100」，与实盘不符。
    _real_prev = ((_p3v.get("prev_hold") if _p3v.get("ok") else None)
                  or _prev_held)
    _need_switch = bool(_real_prev and final_code != _real_prev)
    _held_disp = _real_prev or "—"
    _held_disp_nm = ((_p3v.get("prev_hold_name") if _p3v.get("ok") else None)
                     or nm_by_code.get(_held_disp, _held_disp))
    if _need_switch:
        _act_txt = (f"<b class='good'>买入 {final_code}</b>"
                    if final_code != "CASH" else
                    (f"<b class='warn'>卖出换持 {CASH_PROXY} 国债</b>" if CASH_PROXY
                     else "<b class='warn'>卖出清仓</b>"))
        _tag = ("<span class='tag weakb'>抄底买入</span>" if _weak_active
                else "<span class='tag rot'>今日建议持仓</span>")
        _why_txt = (f"当前持 {_held_disp} {html.escape(str(_held_disp_nm or ''))}"
                    f" → 主口径换持 {final_code}"
                    + ("（抄底规则）" if _weak_active else "") + "，换仓成本约双边 0.02%（单边万1）")
        if live[0] and "盘中" in str(live[1] or ""):
            # ★ 2026-10-27：盘中实时价会产生「盘中看似触发、收盘可能收回」的换仓指令
            #   （今天 D3 空仓就是 13:38 盘中价触发的，14:10 价格回升后指令消失），
            #   必须显式警示，不能只靠页头小字。已收盘时（live_txt 无「盘中」）不显示。
            _why_txt += ("<br><b style='color:#b45309'>⚠ 当前为盘中实时价，"
                         "换仓判定以收盘为准 —— 收盘前该指令可能消失，勿提前操作</b>")
    else:
        _act_txt = "<b>无需动作</b>"
        _tag = "<span class='tag rot'>今日建议持仓</span>"
        _why_txt = ("防守期内" if defense_active else "当前组合持仓") + \
                   "，持仓已一致 · 无交易"

    # ---- 「极端波动」提示（2026-11-03 用户拍板）----
    # 只在建议持仓的 60 日年化波动率 ≥ VOL_WARN 时出现。**不构成任何操作信号**：
    # 不改排名、不改买卖、不影响回测口径，只是把「你现在站在多陡的坡上」讲清楚。
    # ⚠️ 必须是**独立渲染块**，不能只塞进 _why_txt：
    #   `_plain_hold`（无需动作日）会把整张操作表砍掉，而一年 220+ 天都是这种日子
    #   ⇒ 挂在表格里的提示会随机消失，正好在最该看见的时候看不见（2026-11-03 踩过）。
    _vol_warn_html = ""
    if str(final_code) != "CASH":
        _vh = (vol_map or {}).get(str(final_code))
        try:
            _vv = float((_vh or {}).get("vol"))
        except (TypeError, ValueError):
            _vv = None
        if _vv is not None and _vv == _vv and _vv >= VOL_WARN:
            _vol_warn_html = (
                f'<div class="volwarn">⚠ <b>极端波动</b>：{final_code} '
                f'{html.escape(str(final_nm or ""))} 60 日年化波动率 '
                f'<b>{_vv:.1f}%</b>，该标的自身历史中位 {_vh["med"]:.1f}%、'
                f'当前处 {_vh["pct"]:.0f} 分位。'
                f'持有它就要接受同量级的回撤可能 —— '
                f'<span class="vnb">这只是提示，不是买卖信号</span>，'
                f'策略不会因为它改变任何动作。</div>')
            _why_txt += (f"<br><span class='volwarn2'>⚠ 60 日年化波动 "
                         f"{_vv:.1f}%（历史中位 {_vh['med']:.1f}%）</span>")

    guide_rows = [
        f"<tr><td class='mono'>{final_code}</td>"
        f"<td class='nm2'>{html.escape(final_nm)} {_tag}</td>"
        f"<td>{_act_txt}</td>"
        f"<td class='rs'>{_why_txt}</td></tr>",
    ]
    _def_fold = []          # 未过热时收进折叠框的防守位/策略二参考行（2026-10-29）
    # ★ 2026-11-01（用户要求）：512890 策略二提到 512040 防守位**之前**。
    #   理由：512890 是独立策略、随时可能触发买卖（今天距 +6% 卖线仅 0.12pp）；
    #   512040 只在头名过热熔断时才启用，平时 95% 时间都是陪跑，排在前面只是占位。
    # ★ 2026-11-02（用户要求第 2 点）：512890 一律走常显卡片 `_tv_card`，
    #   不再进折叠框、也不再并进主表（原来为了让它可见，被迫把整个折叠框设成 open，
    #   结果把 512040 那 4 行平时用不上的数据一起顶上首屏）。
    # ---- 防守位行：只有真进入防守期（过热熔断）才给出"应该持有/应该持币"的强指令 ----
    if defense_active:
        if final_code == def_code:
            _act = f"<b class='good'>现在应该继续持有</b>"
            _why = ("正式策略处于防守期，目标为防守 ETF" )
        else:
            _act = "<b>以正式目标持仓为准</b>"
            _why = f"正式状态处于防守期，当前目标 {html.escape(str(final_code))}"
        guide_rows.append(
            f"<tr class='defhot defmain'><td class='mono'>{def_code}</td>"
            f"<td class='nm2'>{html.escape(def_nm)} "
            f"<span class='tag def'>防守位 · 已进入防守期</span></td>"
            f"<td>{_act}</td><td class='rs'>{_why}</td></tr>")
        if _grow:
            guide_rows.append(_grow)
        if final_code == "CASH":
            guide_rows.append(
                f"<tr class='defhot'><td class='mono'>CASH</td>"
                f"<td class='nm2'>持币（空仓） <span class='tag def'>防守期</span></td>"
                f"<td><b class='warn'>维持持币</b></td>"
                f"<td class='rs'>价值引擎已给出卖出信号，防守期不买防守位 → 持币</td></tr>")
    else:
        # 正常轮动：防守位只作灰色参考，不给动作指令，避免误以为要卖出手上的头名。
        # ★ 2026-10-29（用户审阅指出）：这 3 行 + 「✅ 该建仓」绿勾在未过热时纯属背景噪音，
        #   整体折叠进表格下方的 <details>，需要时才展开。
        _def_fold.append(
            f"<tr class='defdim defmain'><td class='mono'>{def_code}</td>"
            f"<td class='nm2'>{html.escape(def_nm)} "
            f"<span class='tag def'>防守位</span></td>"
            f"<td class='dimtxt'>本轮无需关注</td>"
            f"<td class='rs dimtxt'>仅当头名乖离 &gt; {overheat_dev:.0f}% "
            f"或领先 &gt; {overheat_lead:.0f}pp（过热熔断）时才启用；"
            f"届时按下方「防守位操作指南」执行</td></tr>")
        if _grow:
            _def_fold.append(_grow)
    if defense_active and final_code == def_code:
        # 防守期但价值引擎允许持有 → 若当前是持币状态, 需要建仓防守位
        guide_rows.append(
            f"<tr class='defhot'><td class='mono'>CASH</td>"
            f"<td class='nm2'>持币（空仓） <span class='tag def'>防守期</span></td>"
            f"<td><b class='good'>买入 {def_code}</b></td>"
            f"<td class='rs'>价值引擎判定「{ve_state}」（偏离 MA200 {ve_ratio:+.2f}%），"
            f"防守期应持有防守位而非持币</td></tr>")
    # ★ 512890 策略二：未过热且 zone=mid 时已在上面**提前插入** _def_fold（排在 512040 之前）；
    #   有买卖信号（zone=buy/sell）时仍平铺在主表里 —— 强指令不能藏进折叠框。
    # （512890 已改为常显卡片，不再并进主表）
    # ⚠️ 2026-11-01 已删除固定行「其他 | 既非今日建议持仓、也非防守位 → 换到 X」：
    #   顶部胶囊已硕大写「✓ 今日持 X → 无需动作」，这行是每天固定占位的重复说明。

    # ---- 防守位 / 策略二分组框（2026-10-29 用户要求「藏绿勾」→ 同日改为**默认展开**）----
    # ⚠️ 用户实际持有 512040 与 512890 两只基金，需要每次打开页面就能看到它们的
    #    MA200 偏离 / 买线距离 / 状态，**不能默认藏起来**。
    #    故这里保留分组标题（一眼看出是这两只），但默认 open，仍可手动点开/收起。
    _def_fold_html = ""
    if _def_fold:
        # ★ 2026-11-02（用户要求第 2 点）：512040 单独收进**默认闭合**的折叠框，
        #   摘要压成一行灰字，把「离买区还有多远」直接写在标题里 ——
        #   平时 4 行 MA200/分位/黄旗全部隐藏，需要时才点开。
        if isinstance(ve_ratio, float) and ve_ratio == ve_ratio:
            _d_buy = ve_ratio + 3.0          # 买线 = MA200×0.97 ⇒ 距买区 = 偏离 + 3pp
            _pos = ("已进买区" if _d_buy <= 0
                    else f"距买区还差 {_d_buy:.2f}pp")
            _fsum_pos = f"本轮未启用 · 基金偏离 {ve_ratio:+.2f}% · {_pos}"
        else:
            _fsum_pos = "本轮未启用"
        _fold_sum = (f'🛡 防守位 {def_code} {html.escape(def_nm)}'
                     f'（{_fsum_pos} · 点击展开）')
        _def_fold_html = (
            f'<details class="defcol"><summary>{_fold_sum}</summary>'
            '<table class="gtbl"><thead><tr><th>代码</th><th>标的</th>'
            '<th>今日动作</th><th>依据</th></tr></thead>'
            f'<tbody>{"".join(_def_fold)}</tbody></table></details>')
    # ★ 2026-10-26：正常轮动日这段文字是**第三遍重复**（状态条一遍、这里一遍、
    #   操作表首行「依据」列一遍），三句在说同一件事：「持 513100、无需动作、未过热」。
    #   故只在「非正常轮动」（过热熔断 / 粘性带保留旧仓 / 空仓）时才保留文字解释——
    #   那几种情形下原因需要展开，且表格依据列写不下。
    # ★ 2026-10-29（用户审阅指出）：抄底日这段文字是第 4 遍重复
    #   （胶囊一遍、抄底状态条一遍、操作表首行依据一遍、这里再一遍），
    #   手机首屏被同一件事刷满 → 抄底持仓期整段不输出。
    _guide_normal = (((not defense_active) and final_code == eff0 and final_nm == eff0_nm)
                     or _weak_active)
    if _guide_normal:
        guide_note = ""
    elif final_code == "CASH":
        # 2026-11-26（用户反馈「页面很乱」）：胶囊已说「今日空仓·持 511010」，
        #   这里不再重复「今日建议持仓 = CASH … → 今日空仓」（同一件事说两遍）。
        #   只留一句灰字：为什么空仓 + 要不要管防守位。
        #   原「ℹ️ 头名未过热…下方操作指南已列出备用」占整整两行，是常驻解释 ⇒ 压成括号短语。
        guide_note = f"<span class='dimtxt'>{final_note} · 以正式目标持仓为准</span>"
    else:
        guide_note = f"今日建议持仓 = <b>{final_code} {html.escape(final_nm)}</b>。{final_note}。"
        if not defense_active:
            if _weak_active:
                # ★ 2026-10-28：抄底时手里是**末位**，不是「排名第一」——
                #   旧文案在这里直接说错话（用户截图里就撞上了）。
                guide_note += ("<span class='dimtxt'><br>ℹ️ 头名未过热，"
                               "你现在持有的是<b>抄底选出的末位标的</b>（不是头名），"
                               "本轮无需关注防守位（仅过热熔断时启用）。</span>")
            else:
                guide_note += "<span class='dimtxt'><br>正式目标持仓如上。</span>"

    # ---- 防守位操作指南（规则常驻报告，不必记；强度随是否进入防守期切换）----
    if ve_state == "数据不足":
        ve_state_txt = "<b>MA200 数据不足</b>（历史不足 200 根，暂无法判定）"
    else:
        ve_state_txt = (f"当前偏离 MA200 <b>{_fmt(ve_ratio, pct=False, sign=True)}%</b>"
                        f"（现价 {def_close:.3f} vs MA200 {ve_ma200:.3f}）→ 判定「{ve_state}」")

    # ---- 基金口径 vs 跟踪指数口径（用户 2026-10-19 要求：直观看该不该补仓/建仓）----
    idx_cmp_html = ""
    if idx:
        _fd, _id = float(idx["f_dev"]), float(idx["i_dev"])
        _gap, _gm = float(idx["gap"]), float(idx["gap_mean"])
        _need = _fd - (-3.0)                    # >0 = 基金口径距 −3% 买线还差几个点
        _fg = RED if _fd > 0 else GREEN
        _ig = RED if _id > 0 else GREEN
        _ftxt = ("<b>已跌破</b> −3% 建仓线" if _fd <= -3.0
                 else f"距 −3% 建仓线<b>还差 {_need:.2f}pp</b>")
        _itxt = ("<b>已跌破</b> −3% 建仓线" if _id <= -3.0
                 else f"距 −3% 建仓线还差 {(-3.0 - _id):.2f}pp")
        if _id <= -3.0 and _fd > -3.0:
            _vcls = "hot"
            _eq = -3.0 + _gm                          # 指数 -3% 时，基金口径的等效位置
            _d = _fd - _eq
            _rel = (f'比等效位置<b>高 {_d:.2f}pp</b>，说明这一段基金相对指数更强'
                    if _d >= 0 else
                    f'比等效位置<b>低 {abs(_d):.2f}pp</b>，说明这一段基金相对指数更弱')
            _verdict = (f'⚑ <b>这正是你说的情况：指数已破 −3%，基金还没破。</b>'
                        f'按长期平均口径差折算，指数在 −3% 时基金等效约 {_eq:+.2f}%，'
                        f'而基金此刻实际 {_fd:+.2f}%——{_rel}'
                        f'（跟踪误差 + 分红节奏差异叠加）。<br>'
                        f'所以「基金没破线」不是错觉，也<b>不是指数信号失效</b>，'
                        f'而是 <b>{abs(_gap):.2f}pp 的系统性口径偏移</b>。'
                        f'按回测所用的基金口径，<b>当前仍不满足建仓条件</b>（还差 {_need:.2f}pp）；'
                        f'若改成指数 −3% 就买，等于把买点整体上移约 {_gm:.1f}pp，属<b>改动规则、回测未验证</b>，'
                        f'请勿直接照做。（近 {idx["n_days"]} 个交易日里，这种「指数破、基金未破」的分歧出现 '
                        f'{idx["n_gap_days"]} 天。）')
        elif _fd <= -3.0 and _id <= -3.0:
            _vcls = "hot"
            _verdict = (f'✅ <b>两个口径都已在 −3% 建仓线下方</b>（基金 {_fd:+.2f}% / '
                        f'指数 {_id:+.2f}%）→ 按价值引擎规则，<b>现在该建仓 / 补仓 {def_code}</b>，'
                        f'并进入「持有」状态直到偏离涨过 +6%。')
        elif _fd <= -3.0:
            _vcls = "hot"
            _verdict = (f'✅ <b>基金口径已跌破 −3% 建仓线，指数口径还没破</b>'
                        f'（基金 {_fd:+.2f}% / 指数 {_id:+.2f}%）→ 按回测所用的基金口径，'
                        f'<b>现在该建仓 / 补仓 {def_code}</b>。'
                        f'两个口径方向相反时<b>以基金口径为准</b>（回测就是按它做的），'
                        f'指数没破说明基金这一段相对指数更弱（分红节奏 / 跟踪误差）。')
        else:
            _vcls = ""
            _verdict = (f'两边都未到 −3% 建仓线，<b>无需动作</b>。'
                        f'注意指数口径系统性低约 {abs(_gm):.2f}pp，'
                        f'所以「指数 −3%」大约只相当于基金 {_gm - 3.0:+.2f}% 的位置，'
                        f'别拿同一条线去套两个口径。')
        idx_cmp_html = f"""
  <div class="dgcmp">
    <div class="cmpc fund">
      <div class="cmpl"><b>基金 {def_code}</b> {html.escape(def_nm)} · 前复权口径
        <span class="dimtxt">（策略回测实际使用的口径）</span></div>
      <div class="cmpv" style="color:{_fg}">{_fd:+.2f}%<small>偏离 MA200</small></div>
      <div class="cmps">{idx['f_close']:.3f} vs MA200 {idx['f_ma']:.4f}（{idx['f_date']}）→ {_ftxt}</div>
    </div>
    <div class="cmpc idx">
      <div class="cmpl"><b>指数 {idx['code']}</b> {html.escape(idx['name'])} · 价格指数口径
        <span class="dimtxt">（你看到的「指数已破 3%」口径）</span></div>
      <div class="cmpv" style="color:{_ig}">{_id:+.2f}%<small>偏离 MA200</small></div>
      <div class="cmps">{idx['i_close']:.2f} vs MA200 {idx['i_ma']:.2f}（{idx['i_date']}）→ {_itxt}</div>
    </div>
    <div class="cmpgap {_vcls}">
      <b>口径差 {_gap:+.2f}pp</b>（基金 − 指数；近 {idx['n_days']} 个交易日
      {idx['gap_p10']:+.2f} ~ {idx['gap_p90']:+.2f}pp、均值 {_gm:+.2f}pp）。这不是数据错误，是
      <b>系统性偏移</b>：基金用前复权价（分红已加回 → 历史价被压低、MA200 更平 → 偏离天然偏高），
      指数是价格指数（成分股除息直接扣点位 → 偏离天然偏低）。<b>同一条 −3% 线对两者不是同一件事。</b><br>
      {_verdict}
    </div>
  </div>"""
    if defense_active:
        head_act = (f'<div class="dghdr on">现在处于<b>防守期</b> '
                    f'（起于 {primary.get("defense_since")}，'
                    f'已历 {primary.get("defense_days")} 个后续交易日）。'
                    f'正式目标 <b>{html.escape(str(final_code))}</b>。</div>')
        dcls, dstate_cls = "dcard on", ("hold" if ve_ok else "cash")
    else:
        state_label = "不在防守期" if primary else "正式防守状态待核实"
        head_act = (f'<div class="dghdr off"><b>{state_label}</b>。'
                    '请以正式目标持仓为准。'
                    '以下规则仅作备用，进入防守期时照做即可。</div>')
        dcls, dstate_cls = "dcard off", "idle"
    def_guide_card = f"""
<h2>🛡 防守位操作指南 · {def_code} {html.escape(def_nm)}（价值引擎）</h2>
<div class="{dcls}">
  {head_act}
  <div class="dgstate {dstate_cls}">当前价值引擎状态：{ve_state_txt}</div>
{idx_cmp_html}
  <table class="dgtbl">
    <tr><th style="width:190px">触发条件（收盘价 vs MA200）</th><th style="width:150px">动作</th><th>说明</th></tr>
    <tr><td>收盘 <b>&lt; MA200×0.97</b><br><span class="dimtxt">低于 200 日线 3 个点</span></td>
        <td class="good"><b>干 → 买入持有 {def_code}</b></td>
        <td>逻辑：把 MA200 当作合理的中长期均价。标的本身股息率约 5%，
            再加"低于均价 3%"的破位幅度 ≈ 8% 的安全垫，大资金在这个位置愿意买。
            <b>买入后进入持有状态。</b></td></tr>
    <tr><td>收盘 <b>&gt; MA200×1.06</b><br><span class="dimtxt">高于 200 日线 6 个点</span></td>
        <td class="warn"><b>跑 → 卖出 / 转为持币</b></td>
        <td>已涨过合理均价 6 个点，8% 安全垫已被吃掉，继续持有性价比下降 → 离场。
            <b>卖出后不会自动买回</b>，必须重新跌破 0.97 才可再买。</td></tr>
    <tr><td>收盘 介于 <b>0.97×MA200 ~ 1.06×MA200</b><br><span class="dimtxt">中间区间</span></td>
        <td><b>维持上一状态</b></td>
        <td>状态机逻辑：不涨破卖线就不卖、不跌破买线就不买，避免在区间里被反复摩擦。
            所以判定是"记忆性"的，取决于之前是买还是卖。</td></tr>
    <tr><td>防守期到来时，<b>尚未跌破 0.97</b></td>
        <td class="warn"><b>持币（空仓）</b></td>
        <td>没有达到买点就不买防守位，<b>宁可空仓也不追高</b>。这是新策略的持币来源之一
            （打破策略B 原"始终满仓"设计）。</td></tr>
  </table>
  <div class="dgnote">
    <b>切回轮动的三个条件（同时满足才换回头名，与价值引擎独立判断）</b>：
    ① 有效头名乖离 &lt; 9%（当前 {primary.get("dev", head1.dev):+.2f}%）　
    ② 原始头名领先 &lt; 10pp（当前 {primary.get("lead", lead):+.2f}pp）　
    ③ 自进入防守起满 5 个交易日。<br>
    <b>当日过热条件</b>：{'满足' if heat_trigger else '未满足'}。
    <b>正式防守状态</b>：{'持续防守' if defense_active else ('轮动' if primary else '待核实')}。
  </div>
</div>
{_ve_curve_block(ve_curve)}
"""

    # ---------- 策略二卡片：512890 红利低波「回踩 MA200 买 / 超 +6% 卖」 ----------
    # 与 512040 防守位同规格：规则表 + 今日状态 + 近 5 年回测曲线。
    # 但**独立成卡**，因为两者是两条互不替代的策略（买线不同、标的属性不同）。
    _ve2_card = ""
    _synth_html = ""
    if ve_track or ve2_curve:
        if ve_track:
            _t = ve_track
            _tdc = RED if _t["dev"] > 0 else GREEN
            _tst = ("持有中" if _t["holding"]
                    else (f"持 {CASH_PROXY} 国债" if CASH_PROXY else "持币中"))
            if _t["zone"] == "buy":
                _z = (f'<b class="good">已跌破买线（回踩 MA200）→ 该买入</b>'
                      if not _t["holding"] else
                      f'<b class="good">已跌破买线 → 继续持有 / 可补仓</b>')
                _zcls = "pos"
            elif _t["zone"] == "sell":
                _z = (f'<b class="warn">已涨破 +6% 卖线 → 该卖出，资金换持 {CASH_PROXY} 国债</b>'
                      if _t["holding"] else
                      f'<b class="warn">已涨破卖线、当前空仓 → 持 {CASH_PROXY} 国债，不追高</b>')
                _zcls = "hot"
            else:
                # ★ 2026-11-01（用户要求）：临界预警 —— 与折叠面板里的跟踪行口径一致。
                #   距卖线/买线 < 0.5pp 时不再只说「继续持有」，而是把临门一脚喊出来。
                _near2 = ""
                _ts2 = _t.get("to_sell")
                _tb2 = _t.get("to_buy")
                if isinstance(_ts2, (int, float)) and 0 <= _ts2 < 0.5:
                    _near2 = (f'　<span class="near">⚠ 距 +6% 卖线仅差 '
                              f'{_ts2:.2f}pp，留意挂单止盈</span>')
                elif isinstance(_tb2, (int, float)) and 0 <= _tb2 < 0.5:
                    _near2 = (f'　<span class="near">⚠ 距 MA200 买线仅差 '
                              f'{_tb2:.2f}pp，留意回踩买点</span>')
                _z = (f'介于两条线之间 → 沿用状态机记忆：<b>继续持有</b>，不动作'
                      if _t["holding"] else
                      f'介于两条线之间且当前空仓 → <b>不追高</b>，等回踩 MA200 才买')
                _z = _z + _near2
                _zcls = ""
            _today = f"""
  <div class="dgstate {'hold' if _t['holding'] else 'cash'}">
    当前状态：<b>{_tst}</b>　｜　收盘 <b>{_t['close']:.3f}</b> vs MA200
    <b>{_t['ma200']:.4f}</b> → 偏离
    <b style="color:{_tdc}">{_t['dev']:+.2f}%</b>　｜　
    买线 <b>{_t['buy_line']:.4f}</b>（{_t['dev']:.2f}% vs 1.00 基准）
    卖线 <b>{_t['sell_line']:.4f}</b>
  </div>
  <div class="gidxnote {_zcls}" style="margin-bottom:10px">{_z}</div>"""
            _synth_html = _synth_ref_html(_t, synth_ref)
        else:
            _today = ('<div class="dgstate idle">MA200 数据不足，'
                      '暂时无法给出今日判定</div>')
        _ve2_card = f"""
<h2>📈 策略二 · {VE_TRACK_CODE} {html.escape(VE_TRACK_NAME)}（回踩买 / +6% 卖）</h2>
<div class="dcard off">
{_today}
{_synth_html}
  <table class="dgtbl">
    <tr><th style="width:190px">触发条件（收盘价 vs MA200）</th><th style="width:150px">动作</th><th>说明</th></tr>
    <tr><td>收盘 <b>&lt; MA200×1.00</b><br><span class="dimtxt">回踩 200 日线</span></td>
        <td class="good"><b>干 → 买入 {VE_TRACK_CODE}</b></td>
        <td>与 512040 唯一的差别就在这条买线：<b>不要求再跌破 3 个点，回踩到 MA200 就买</b>。
            原因：{VE_TRACK_CODE} 是低波品种，相对 MA200 的偏离中枢偏高（近 5 年均值约 +3.5%），
            跌破 −3% 的天数只占约 4%，用 −3% 买线会长期打不到、大段时间空仓。
            <b>买入后进入持有状态。</b></td></tr>
    <tr><td>收盘 <b>&gt; MA200×1.06</b><br><span class="dimtxt">高于 200 日线 6 个点</span></td>
        <td class="warn"><b>跑 → 卖出 / 转持 {CASH_PROXY} 国债</b></td>
        <td>与 512040 完全一致。<b>卖出后不会自动买回</b>，必须重新回踩到 MA200 才可再买。
            卖出所得资金<b>转入 {CASH_PROXY} 国债ETF 生息</b>（2026-11-01 起），不再是零收益现金。</td></tr>
    <tr><td>收盘 介于 <b>MA200 ~ 1.06×MA200</b></td>
        <td><b>维持上一状态</b></td>
        <td>状态机逻辑，判定是"记忆性"的，取决于之前是买还是卖。</td></tr>
    <tr><td>未回踩到 MA200</td>
        <td class="warn"><b>空仓 · 持 {CASH_PROXY} 国债</b></td>
        <td>没到买点就不买，<b>宁可空仓也不追高</b>；但空仓不等于闲置 ——
            这笔钱放在 <b>{CASH_PROXY} 国债ETF</b> 里吃票息（年化约 2.5%），
            等回踩 MA200 再卖出换股。</td></tr>
  </table>
  <div class="dgnote">
    <b>这条策略和 512040 是什么关系</b>：<b>互不替代、可并行</b>。
    512040 是轮动策略的<b>防守位</b>（只在头名过热熔断时启用）；
    {VE_TRACK_CODE} 是<b>独立策略二</b>，不参与轮动排名、不受过热熔断控制，
    每天都在跑，按自己的 MA200 偏离决定买卖。<br>
    <b>空仓期资金去哪了（2026-11-01 起）</b>：本策略约 <b>59%</b> 的交易日空仓，
    过去这部分资金零收益。现改为<b>空仓期转持 {CASH_PROXY} 国债ETF</b>，
    于是整条策略变成「<b>大部分时间吃债券票息 + 偶尔回踩抄底红利低波</b>」的<b>固收+</b>结构：
    同 5 年窗口净值 <b>2.1745 → 2.3981</b>（+22.4pp），最大回撤<b>完全不变（−11.82%）</b>，
    年化 <b>16.83% → 19.14%</b>。下方净值曲线的<b>蓝色空仓段因此不再是水平线</b>。<br>
    <b>买线为什么定 1.00 而不是 0.97</b>：这是实测结论 —— 同 5 年窗口、卖出线同为 +6%、
    且都按固收+口径的条件下，回踩买（×1.00）净值 <b>2.3981</b>、跑赢 −3% 买（×0.97）的
    <b>2.0405</b> 约 <b>+35.8pp</b>，也跑赢 512040 同期的 2.2641。若把卖出线收紧到 +3%，
    净值反而掉到 <b>1.8599</b>（交易翻倍但每笔只赚 3~6%）→ <b>买入线该放宽，卖出线不该收紧</b>。
  </div>
</div>
{_ve_curve_block(ve2_curve, fi=(ve_track or {}).get("fi"))}
"""

    # ---------- 备选观察池（独立分组，渲染在报告最后，不干扰主选池筛选） ----------
    watch = list(watch or [])
    watch_block = ""
    if watch:
        wvmax = max((abs(v) for r in watch for v in r.momentum.values() if v == v),
                    default=1.0)

        def wmcell(v):
            style = f"background:{_bg(v, wvmax)};color:{_color(v)};font-weight:600"
            return f'<td class="num" style="{style}">{_fmt(v, pct=False, nd=1)}</td>'

        wrank_rows = []
        for i, r in enumerate(watch, 1):
            wrank_rows.append(
                "<tr>"
                f'<td class="num">{i}</td>'
                f'<td class="mono">{r.code}</td><td>{html.escape(r.name)}</td>'
                f'<td class="num" style="color:{_color(r.momentum[window])};font-weight:600">'
                f'{_fmt(r.momentum[window])}</td>'
                f'<td class="num" style="color:{_color(r.dev)}">{_fmt(r.dev)}</td>'
                f'<td class="num">{r.close:.3f}</td>'
                f'<td class="num" style="color:{_color(r.chg1)};font-weight:600">{_fmt(r.chg1)}</td>'
                "</tr>")
        wlad_rows = []
        for r in watch:
            tds = "".join(wmcell(r.momentum.get(n, float("nan"))) for n in cols)
            wlad_rows.append(
                f"<tr><td class='mono'>{r.code}</td><td>{html.escape(r.name)}</td>"
                f"{tds}"
                f'<td class="num">{r.close:.3f}</td>'
                f'<td class="num" style="color:{_color(r.chg1)}">{_fmt(r.chg1)}</td>'
                "</tr>")
        wh1 = watch[0]
        wh2 = watch[1] if len(watch) > 1 else None
        wlead = (wh1.momentum[window] - wh2.momentum[window]) if wh2 else float("nan")
        wgap = wh1.momentum[window] - head1.momentum[window]
        wh2_txt = (f"{wh2.code} {html.escape(wh2.name)} {_fmt(wh2.momentum[window])}"
                   if wh2 else "-")
        wgap_txt = (f'<b style="color:{RED}">高出 {abs(wgap):.2f}pp ★ 出现更替候选</b>'
                    if wgap > 0 else f'低于 {abs(wgap):.2f}pp（主选池仍更强）')
        wcol_txt = "、".join(
            f"横{n}:{sorted(watch, key=lambda r: r.momentum.get(n, -9e9), reverse=True)[0].code}"
            for n in cols)
        # ★ 2026-11-04：备选池这 15 行 `[OK] xxx 481根` 默认收起（页头已有绿标），
        #   有任何 FAIL/MISSING 则强制平铺。与主选池 ④ 节同一套规则。
        _wok = [x for x in (info_watch or []) if str(x).startswith("[OK]")]
        _wother = [x for x in (info_watch or []) if not str(x).startswith("[OK]")]
        _wbad = any(("FAIL" in str(x)) or ("MISSING" in str(x)) for x in (info_watch or []))
        if _wok and not _wbad:
            _wh = "<br>".join(html.escape(x) for x in _wother)
            _wfold = (f'<details style="margin-top:2px"><summary style="cursor:pointer;'
                      f'color:#6c717f">✅ 数据源 {len(_wok)} 只全部正常'
                      f'（点击展开明细）</summary>'
                      f'<div style="margin-top:6px">'
                      + "<br>".join(html.escape(x) for x in _wok)
                      + '</div></details>')
            winfo_txt = (_wh + _wfold) if _wh else _wfold
        else:
            winfo_txt = ("<br>".join(html.escape(x) for x in (info_watch or []))
                         or "（无）")
        watch_block = f"""
<div class="sep"></div>
<h2 class="wh2">⑤ 备选观察池（{len(watch)} 只 · 不参与调仓，仅供"更替候选"参考）</h2>
<div class="note" style="margin-bottom:10px">
<b>本节与上面的主选池完全独立</b>：备选标的<b>不进入排名、不参与任何换仓判定</b>，
只用来看它们的动量水位，判断有没有出现值得纳入主选池的标的。<br>
· 备选头名 <b>{wh1.code} {html.escape(wh1.name)}</b>：动横{window} <b>{_fmt(wh1.momentum[window])}</b>
　次名 {wh2_txt}　领先 <b>{_fmt(wlead, pct=False, sign=True)}pp</b><br>
· 对照主选池头名 <b>{head1.code} {html.escape(head1.name)} {_fmt(head1.momentum[window])}</b>
→ 备选头名 {wgap_txt}<br>
· 备选池各列头名（仅列示）：<span class="mono">{wcol_txt}</span><br>
· 说明：博主原面板的 19 只中，若某标的已纳入主选池（或作为防守位），本节不再重复列入。
</div>
<div class="tblwrap"><table><thead><tr><th>#</th><th>代码</th><th>名称</th><th>动横{window}</th><th>乖离</th>
<th>现价</th><th>今日涨跌</th></tr></thead><tbody>
{''.join(wrank_rows)}
</tbody></table></div>
<h2 class="wh2">备选观察池 · 动横阶梯（第 n 列 = 冻结价格下未来第 {window}-n 个交易日的动横{window}）</h2>
<div class="tblwrap"><table class="lad"><thead><tr><th>代码</th><th>名称</th>
{''.join(f'<th>横{n}</th>' for n in cols)}
<th>现价</th><th>今日涨跌</th></tr></thead><tbody>
{''.join(wlad_rows)}
</tbody></table></div>
<h2 class="wh2">备选观察池 · 数据体检</h2>
<div class="note">{winfo_txt}</div>
"""

    # ---- 近期换仓复盘（recent_rotations 模块，失败时渲染降级提示）----
    rr_rows = []
    rr_block = ""
    if recent:
        if recent.get("error"):
            rr_block = f"""
<h2>② 近期换仓复盘 · 近 {recent.get('n', 3)} 次建议换仓（vs 同期上证指数）</h2>
<div class="note" style="color:#8a6d3b">
<b>本节暂不可用</b>：{html.escape(recent['error'])}。
近期换仓盈亏可改用 <span class="mono">etf_backtest_long.py</span> 的长周期回测结果查看。
</div>
"""
        else:
            _n = recent["n"]
            # ★ 2026-10-28：改用**主口径**（D3+P3+抄底）的换仓记录 —— 原来用的是基础策略，
            #   所以抄底买入（10-23 买 588170）和 D3 止损空仓（10-27 → CASH）都看不到，
            #   用户以为这张表「不更新」。现按主口径复算，与今日操作同一口径。
            _rows_src = ((recent.get("p3") or {}).get("rows") or recent["rows"])
            for rw in _rows_src:
                # 模块返回的是小数（-0.024 = -2.4%），×100 后交给 _fmt 显示
                _r = None if rw["ret"] is None else rw["ret"] * 100.0
                _b = None if rw["bench"] is None else rw["bench"] * 100.0
                _a = None if rw["alpha"] is None else rw["alpha"] * 100.0
                _closed = rw.get("closed", not rw.get("open", True))
                _tag = ("已平仓" if _closed
                        else ('<span class="tag tie">今日刚换仓 · 尚无收益</span>'
                              if rw["end_date"] == rw["date"]
                              else '<span class="tag tie">持仓中 · 未扣卖出成本</span>'))
                _days = rw.get("days", 0) or 0
                _dtxt = (f"{_days} 日" if _days
                         else '<span class="dimtxt">0 日</span>')
                # ★ 2026-10-28：空仓段（换到 CASH）不参与指数比较 ——
                #   现金 vs 指数会显示成「跑输大盘」，属误导，直接标「空仓」。
                # ★ 2026-11-03 修正：接入 cash_proxy 后「空仓净值不变」的前提已不成立 ——
                #   现在空仓段持 511010 国债生息（并扣了换仓成本），与股票段同样可比。
                #   再抹成「空仓 / —」会出现「持国债亏了 -0.18% 却没有超额对照」的困惑。
                _bench_cell = _fmt(_b)
                _alpha_cell = ('<span class="dimtxt">—</span>' if _a is None
                               else _fmt(_a, pct=False, nd=2) + "pp")
                rr_rows.append(
                    "<tr>"
                    f'<td class="num">{rw["idx"]}</td>'
                    f'<td class="mono num">{rw["date"]}</td>'
                    f'<td><span class="mono">{rw["to"]}</span> {html.escape(rw["to_name"])}'
                    f' <span class="tag tie">自 {rw["frm_name"]}</span></td>'
                    f'<td class="mono num">{rw["end_date"]}<br><span class="dimtxt">{_tag}</span></td>'
                    f'<td class="num" style="font-weight:600">{_dtxt}</td>'
                    f'<td class="num" style="color:{_color(_r)};font-weight:600">'
                    f'{_fmt(_r)}</td>'
                    f'<td class="num" style="color:{_color(_b)}">{_bench_cell}</td>'
                    f'<td class="num" style="color:{_color(_a)};font-weight:600">'
                    f'{_alpha_cell}</td>'
                    f'<td class="rs" style="min-width:150px">{html.escape(rw["reason"])}'
                    + (f'<span class="rvol">下行波动 {rw["vol"]:.1f}%</span>'
                       if rw.get("vol") is not None else "")
                    + '</td>'
                    "</tr>")
            # ★ 2026-10-28：Σ 行必须与**上面这张表**同源（明细已改主口径），
            #   否则「与上表严格自洽」是假话。这里按 _rows_src 自行连乘。
            # ★ 2026-11-03（用户问「是不是该累加」）：**连乘才是对的** ——
            #   这三段是同一个账户前后相接的三笔持仓，第 2 段的本金里已经含着第 1 段的盈亏，
            #   真实净值就是 ∏(1+rᵢ)；直接相加只有当每段都「只拿原始本金」去跑才成立。
            #   单段幅度小（−1.5%~−0.1%）时两者几乎相等，所以同时把算术和印出来做对照。
            _pr, _pb = 1.0, 1.0
            _sr = 0.0
            _n_r = _n_b = 0
            for _rw in _rows_src:
                if _rw.get("ret") is not None:
                    _pr *= (1.0 + _rw["ret"]); _n_r += 1
                    _sr += _rw["ret"]
                if _rw.get("bench") is not None:
                    _pb *= (1.0 + _rw["bench"]); _n_b += 1
            # 末段若是「今日刚换仓」，同期上证可能无数据（_n_b < _n_r），
            # 此时用**可算的段**连乘，并在说明里标注，避免整列显示「-」
            _ok_b = (_n_b > 0 and _n_b == _n_r)
            _ok_b_part = (_n_b > 0 and _n_b < _n_r)
            _c = dict(
                start=(_rows_src[0]["date"] if _rows_src else recent["cum"]["start"]),
                end=recent["cum"]["end"], trades=len(_rows_src),
                ret=(_pr - 1.0) if _n_r else None,
                bench=(_pb - 1.0) if (_ok_b or _ok_b_part) else None,
                alpha=((_pr - _pb)) if _ok_b else None,
                bench_partial=_ok_b_part)
            _cr = None if _c["ret"] is None else _c["ret"] * 100.0
            _cb = None if _c["bench"] is None else _c["bench"] * 100.0
            _ca = None if _c["alpha"] is None else _c["alpha"] * 100.0
            _cum_days = sum((rw.get("days") or 0) for rw in _rows_src)
            _sr_pct = _sr * 100.0
            _gap_pp = (abs(_sr_pct - (_cr or 0.0)))
            rr_rows.append(
                '<tr class="def">'
                f'<td class="num">Σ</td>'
                f'<td class="mono num">{_c["start"]}</td>'
                f'<td><b>累计 {_c["trades"]} 次换仓 · 连乘复利</b></td>'
                f'<td class="mono num">{_c["end"]}</td>'
                f'<td class="num" style="font-weight:700">{_cum_days} 日</td>'
                f'<td class="num" style="color:{_color(_cr)};font-weight:700" '
                f'title="同一账户连续复利：∏(1+rᵢ)−1；算术和 {_sr_pct:+.2f}%，'
                f'两者相差 {_gap_pp:.2f}pp（单段幅度越小，连乘越接近相加）">'
                f'{_fmt(_cr)}</td>'
                f'<td class="num" style="color:{_color(_cb)}">{_fmt(_cb)}</td>'
                f'<td class="num" style="color:{_color(_ca)};font-weight:700">'
                f'{"<span class=\"dimtxt\">—</span>" if _ca is None else _fmt(_ca, pct=False, nd=2) + "pp"}</td>'
                f'<td class="rs" style="min-width:150px">三段是<b>同一账户前后相接</b>的持仓，'
                f'故按 <b>∏(1+r)−1</b> 连乘（＝净值口径）；'
                f'若直接相加得 {_sr_pct:+.2f}%，差 {_gap_pp:.2f}pp —— '
                f'相加只在「每段都回到原始本金」时成立'
                f'{"；同期上证只算持仓段（空仓段/末段不计），故不列超额" if _c.get("bench_partial") else ""}'
                f'</td>'
                '</tr>')
            _ext_txt = ""
            if recent.get("extended"):
                _ext_txt = (f"；长历史止于 <b>{recent['hist_end']:%Y-%m-%d}</b>，"
                            f"其后 {html.escape(str(recent.get('ext_note') or ''))}"
                            f" <b>→ 已补至 {recent['asof']}，故「至今」= 锚定日</b>")
            rr_src = (f"数据源：{html.escape(recent['info'])}；"
                      f"「至今」= <b>{recent['asof']}</b>"
                      + _ext_txt
                      + ("" if recent.get("extended") or not recent.get("data_end")
                         or str(recent["data_end"]) >= pivot.replace("-", "")
                         else f" ｜ ⚠ 长历史（{recent.get('data_end','')}）早于锚定日 {pivot}，"
                              f"且在线补数失败，以长历史截止日为准"))
            rr_note = ("最后一段为当前持仓、未平仓，不计卖出成本；其余各段已扣双边成本。"
                       "<b>持仓天数</b>按交易日计（非自然日），今日刚换仓记 0 日。"
                       "本节为事后规则复算（模型输出），非实盘成交记录。")
            rr_block = f"""
<h2>② 近期换仓复盘 · 近 {_n} 次建议换仓（vs 同期上证指数）</h2>
<div class="note" style="margin-bottom:10px">
已复算最近 {_n} 次建议换仓的收益、持仓天数与同期上证对比。
<details class="lgd"><summary>复算规则</summary>
<div class="lgdb">按<b>同一套策略规则</b>（动横{window} 排名 + 粘性带 {sticky:.1f}pp + 过热熔断 + 价值引擎）在长历史前复权数据上复算，
取最近 {_n} 次系统建议换仓，计算「该次换仓日起到下一次换仓（或至今）」的净值收益与<b>持仓天数</b>，
并与<b>同期上证指数</b>对比。{rr_src}</div></details>
</div>
<div class="tblwrap"><table class="rtbl"><thead><tr><th class="num">#</th><th class="num">建议换仓日</th><th>买入</th><th class="num">持仓至</th>
<th class="num" title="该段实际持仓的交易日根数">持仓天数</th>
<th class="num">策略收益</th><th class="num">同期上证</th><th class="num">超额</th><th>触发依据</th></tr></thead><tbody>
{''.join(rr_rows)}
</tbody></table></div>
<div class="sub" style="margin-top:8px">{rr_note}</div>
{_p3_card_html(recent.get("p3") or {}, recent, recent.get("cost", 0.0002))}
<!-- 2026-10-29 用户要求：「近 2 个月放大 + 持仓色带」与 5 年净值曲线排在
     「近 5 年策略体检」**之前**，故体检卡从本块移出，改由外层按序插入。 -->
<!-- 2026-10-26 用户要求：正文不再单列「D3 单笔止损 · 参照」卡片（现在没人只看这一条）。
     recent["d3"] 仍照常计算并保留在净值曲线里，只是不单独成卡。 -->
"""

    # ★ 2026-11-04：数据源全部正常时，把 26 行 `[OK] xxx 2733天 缺失0` 收进折叠条 ——
    #   页头已有绿标「数据正常 · 截至 X」，平铺 26 行纯属噪音（用户多次提「不要臃肿」）。
    #   · 任何 [FAIL] / [MISSING] 出现 ⇒ 强制全平铺展开；
    #   · 非 [OK] 行（[指数口径] / [策略二回测] / [波动] 等）始终平铺，不藏。
    _ok_lines = [x for x in info if str(x).startswith("[OK]")]
    _other_lines = [x for x in info if not str(x).startswith("[OK]")]
    _has_bad = any(("FAIL" in str(x)) or ("MISSING" in str(x)) for x in info)
    if _ok_lines and not _has_bad:
        _ok_body = "<br>".join(html.escape(x) for x in _ok_lines)
        _head = "<br>".join(html.escape(x) for x in _other_lines)
        _fold = (f'<details style="margin-top:2px"><summary style="cursor:pointer;'
                 f'color:#6c717f">✅ 数据源 {len(_ok_lines)} 只全部正常'
                 f'（点击展开明细）</summary>'
                 f'<div style="margin-top:6px">{_ok_body}</div></details>')
        info_txt = (_head + _fold) if _head else _fold
    else:
        info_txt = "<br>".join(html.escape(x) for x in info)
    _fs_stale, _fs_txt = freshness
    fresh_cls = "fresh stale" if _fs_stale else "fresh"
    _lv_on, _lv_txt = live
    # ★ 2026-10-25：数据校验条平时只占**一行小徽章**（正常 = 不需要每天读两行说明），
    #   只有抓取失败 / 数据非最新时才退回整宽醒目横幅。详细来源收进 <details>。
    # ★ 2026-10-26：数据正常时收成**页头内的一行小徽章**（占用最小）；
    #   异常（抓取失败 / 非最新交易日）时改为 hero 之外的整宽醒目横幅 —— 异常必须刺眼。
    _fresh_ok = (_lv_on and not _fs_stale
                 and "⚠" not in _lv_txt and "失败" not in _lv_txt
                 # 🔴 2026-11-30（Q2）：分红台阶检测失败/不适用时，数据其实不"正常"
                 #   （T0 后若有除息，动横会带一根假跌幅），徽章必须变色，否则告警藏在
                 #   <details> 里没人看。
                 and not any(("分红台阶" in str(x)) or ("双口径" in str(x))
                             for x in info))
    # ★ 2026-11-02 用户要求：盘中状态也做成**单行胶囊**，长解释收进 <details>。
    #   原来盘中会在页头下方顶出 3~4 行整宽横幅（数据源 / 最后一根 / 26 只 / 收盘后请重跑），
    #   与「今日操作」副标题「数字随盘中波动」完全重复，白占手机首屏 3 行。
    _is_live = bool(_lv_on and "盘中" in str(_lv_txt or ""))
    _live_n = ""
    _t = str(_lv_txt or "")
    _i = _t.find("成功 ")
    if _i >= 0:
        _tok = _t[_i + 3:_i + 3 + 14].split("只")[0].strip()
        if "/" in _tok:
            _live_n = _tok
    # 截至时间用**北京时间**（本机在南非 SAST，直接取 now 会差 6 小时，A 股语境下会看错）
    _now_short = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%m-%d %H:%M")
    if _is_live:
        # 文案刻意压到一行能放下（390px 实测）：「说明」用 ⓘ 图标代替，省 ~40px
        fresh_inline = (
            f'<div class="fdot fdot-live"><span class="fdot-i"></span>⚡ 盘中快照'
            f' · 截至 <b>{_now_short}</b>'
            f'{(" · " + _live_n + " 正常") if _live_n else ""}'
            f'<details class="fdet"><summary>ⓘ</summary>'
            f'<div class="fdetb">{_lv_txt}</div></details></div>')
        fresh_alert = ""
    elif _fresh_ok:
        fresh_inline = (
            f'<div class="fdot"><span class="fdot-i"></span>数据正常 · 截至 '
            f'<b>{html.escape(str(pivot))}</b>'
            f'<details class="fdet"><summary>来源</summary>'
            f'<div class="fdetb">{_lv_txt}</div></details></div>')
        fresh_alert = ""
    else:
        fresh_inline = ""
        fresh_alert = (f'<div class="fresh live">{_lv_txt}</div>' if _lv_on
                       else f'<div class="{fresh_cls}">{_fs_txt}</div>')

    # ---- 粘性带安全垫（2026-10-25）：一眼回答「今天收盘前会不会换仓」----
    # 用户原来要自己心算「第1名 − 第2名 − 粘性带」，现在直接给结果。
    # 距换仓 = lead − sticky：次名相对头名追近这么多 pp，才会触发换仓判定。
    # ★ 2026-10-29（用户审阅指出）：抄底锁定期内「头名一变就可能换仓」是**假命题**
    #   —— 期内只看 588170 的两个出口，榜首再怎么变都不会调仓。
    #   故锁定期优先渲染「锁定期横幅」，不再输出粘性带话术。
    _sr = []
    if _ws_lock and _lock_code:
        _lnm = str(_ws_lock.get("name") or "")
        _lpos = next((i for i, r in enumerate(ranked, 1) if r.code == _lock_code), None)
        _ldays = int(_ws_lock.get("days") or 0)
        _llim = int(_ws_lock.get("limit") or 0)
        _lrem = _ws_lock.get("remain")
        _lpos_txt = f"#{_lpos} " if _lpos else ""
        _sr.append(f'<span class="sr-t">🔒 抄底锁定期 · 持仓 {_lpos_txt}{_lock_code} '
                   f'{html.escape(_lnm)}</span>')
        if _llim:
            _sr.append(f'<span>时间出口 <b>{_ldays}/{_llim}</b> 日'
                       + (f'<i>剩 {int(_lrem)} 日</i>' if _lrem is not None else "") + '</span>')
        if _ws_lock.get("use_ma20") and _ws_lock.get("dev") is not None:
            _sr.append(f'<span>价格出口 回 MA20 还差 '
                       f'<b>{abs(float(_ws_lock["dev"])):.2f}pp</b></span>')
        _sr.append(f'<span class="dimtxt2">锁定期内 D3 / P3 不介入；榜首 {head1.code} '
                   f'{html.escape(head1.name)}（动横{window} {head1.momentum[window]:+.2f}%）'
                   f'暂不触发调仓</span>')
        _saferow_html = '<div class="saferow lock">' + "".join(_sr) + "</div>"
    elif defense_active:
        _sr.append(f'<span class="sr-t">正式策略处于防守期</span>')
        _sr.append(f'<span>正式目标 <b>{html.escape(str(final_code))}</b></span>')
        _saferow_html = '<div class="saferow hot">' + "".join(_sr) + "</div>"
    else:
        _sr.append(f'<span class="sr-t">🥇 {html.escape(head1.code)} '
                   f'{html.escape(head1.name)}</span>')
        if head2 is not None and lead == lead:
            _sr.append(f'<span>领先次名 <b>{lead:+.2f}pp</b></span>')
            _pad = lead - sticky
            if _pad > 0:
                _sr.append(f'<span>距换仓 <b>{_pad:.2f}pp</b>'
                           f'<i>次名需再追近这么多</i></span>')
            else:
                _sr.append('<span style="color:#d4380d;font-weight:700">'
                           '已在粘性带内 · 头名一变就可能换仓</span>')
            _sr.append(f'<span class="dimtxt2">粘性带 {sticky:.1f}pp</span>')
        _cands = []
        if head1.dev == head1.dev:
            _cands.append((overheat_dev - head1.dev, "乖离"))
        if lead == lead:
            _cands.append((overheat_lead - lead, "领先"))
        if _cands:
            _m, _w = min(_cands, key=lambda x: x[0])
            if _m > 0:
                _sr.append(f'<span>距过热 <b>{_m:.2f}pp</b>'
                           f'<i>（{_w}口径）</i></span>')
        _saferow_html = '<div class="saferow">' + "".join(_sr) + "</div>"

    # ---- 抄底影子信号卡片：2026-10-29 已删除（用户审阅指出）----
    # 「全池转负 → 买末位」自 2026-10-28 起已是默认口径（D3+P3+抄底）的一部分，
    # 再挂一张「参照，不改默认口径」的卡片属于历史遗留：
    #   · 与今日操作里的抄底结论重复第 5 遍，手机首屏白占半个屏；
    #   · 卡片里的回测净值（11.0196 → 13.6360）与上方表格（8.8255）口径不同，互相打架。
    # 保留 _all_neg 供后续可能的复用，不再渲染。
    _all_neg = bool(ranked) and all(r.momentum[window] < 0 for r in ranked)
    _weak_html = ""

    # ---- 「无需动作日」的极简呈现（2026-11-02 用户要求 2 + 3）----
    # 用户实测：一年 250 个交易日里 220+ 天是「继续持有」，此时
    #   ① 标题栏常驻两行挂单 SOP（尾盘 14:50~14:57 / 次日 9:32~9:35）纯属噪音；
    #   ② 上面绿色胶囊已说「今日持 X → 无需动作」，下面那张只剩 1 行的表 100% 重复。
    # 故：无需动作日 → 不出 SOP、不出表格，只留胶囊 + 一行「依据」副标题；
    #     真换仓日 → SOP 升格为表格正上方的琥珀色高亮条（平时隐身、用时跳出）。
    _plain_hold = (not _need_switch) and (not defense_active)
    _sop_bar = ""
    if _need_switch:
        if final_code == "CASH":
            # 2026-11-26：空仓日只是「卖出换国债」，不是买入新标的 ⇒ 琥珀色高亮太重，
            #   会跟上面的红色空仓结论一起抢注意力。降级成淡灰提示：信息不丢，视觉让位。
            _sop_bar = (
                '<div class="sopbar light">⏱ 执行时点：尾盘 <b>14:50~14:57</b> 最优；'
                '只能次日则 <b>9:32~9:35</b> 开盘（勿抢 9:25 竞价）。'
                '低吸/抄底<b>次日收盘买不如不做</b>。</div>')
        else:
            _sop_bar = (
                '<div class="sopbar">⏱ <b>今日需换仓</b>：当日尾盘 '
                '<b>14:50~14:57</b> 执行最优；只能次日则 <b>9:32~9:35</b> 开盘'
                '（勿抢 9:25 竞价，跨境标的先看 IOPV 溢价 ≤2%）。'
                '低吸/抄底<b>次日收盘买不如不做</b>。</div>')
    _guide_table_html = ""
    _guide_sub = ""          # 2026-11-02：孤儿行已并入主胶囊（「（正常轮动 · Calmar X）」）
    if not _plain_hold:
        _guide_table_html = (
            '<table class="gtbl"><thead><tr><th>代码</th><th>标的</th>'
            '<th>今日动作</th><th>依据</th></tr></thead>'
            f'<tbody>{"".join(guide_rows)}</tbody></table>')

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<!-- PWA：手机「添加到主屏幕」后全屏运行，无地址栏 / 底部工具栏 -->
<link rel="manifest" href="manifest.json">
<meta name="theme-color" content="#eef0f3">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="ETF日报">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<link rel="icon" type="image/png" sizes="64x64" href="favicon-64.png">
<title>ETF 动横阶梯轮动报告 · {pivot}</title>
<style>
  :root{{--bd:#e2e5ea;--mut:#6c717f;--fg:#202020;}}
  *{{box-sizing:border-box}}
  body{{margin:0;padding:24px;background:#eef0f3;color:var(--fg);
    font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}}
  .wrap{{max-width:1500px;margin:0 auto}}
  /* 顶部蓝色渐变标题带 */
  .hero{{border-radius:16px;padding:22px 26px;margin:0 0 18px;color:#fff;
    background:linear-gradient(120deg,#3d57e5 0%,#4a64e8 55%,#566de7 100%);
    box-shadow:0 6px 18px rgba(61,87,229,.25)}}
  .hero h1{{font-size:22px;margin:0;letter-spacing:.5px}}
  .hero .sub{{color:rgba(255,255,255,.86);font-size:12.5px;margin:6px 0 0}}
  .hero .sub b{{color:#fff}}
  h2{{font-size:15px;margin:28px 0 10px;padding-left:10px;color:#202020;
    border-left:4px solid;border-image:linear-gradient(180deg,#3d57e5,#566de7) 1}}
  .sub{{color:var(--mut);font-size:12.5px;margin-bottom:14px}}
  table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--bd);
    border-radius:10px;overflow:hidden;font-size:13px;box-shadow:0 1px 3px rgba(16,24,40,.05)}}
  th,td{{padding:7px 9px;border-bottom:1px solid #f0f2f5;text-align:left;white-space:nowrap}}
  th{{background:#f4f6fa;font-weight:600;font-size:12.5px;color:#2a3140}}
  tr:last-child td{{border-bottom:none}}
  tr.def td{{background:#fafbfc;color:#555}}
  .num{{text-align:right;font-variant-numeric:tabular-nums}}
  .mono{{font-family:Consolas,Menlo,monospace}}
  .tag{{display:inline-block;padding:1px 7px;border-radius:9px;font-size:11.5px}}
  .tag.swap{{background:#fff1e8;color:{RED};border:1px solid #ffd0b8}}
  .tag.tie{{background:#f2f4f7;color:#5b6472;border:1px solid #e0e4ea}}
  .tag.def{{background:#f2f4f7;color:#5b6472;border:1px solid #e0e4ea}}
  .tag.rot{{background:#eef1fe;color:#3d57e5;border:1px solid #cdd8fb}}
  /* 抄底买入标记（2026-10-26）：与常规轮动区分，一眼看出这笔是「全池转弱→买末位」 */
  .tag.weakb{{background:#fff4e8;color:#b45309;border:1px solid #fcd9a8}}
  .tag.defhot{{background:#fff1e8;color:{RED};border:1px solid #ffcbb0;margin-top:3px}}
  .tag.defcash{{background:#f2f4f7;color:#5b6472;border:1px solid #e0e4ea;margin-top:3px}}
  tr.defhot td{{background:#fff8f3}}
  tr.defdim td{{background:#fbfcfd}}
  .dimtxt{{color:#98a1ad;font-size:12px}}
  /* 防守位操作指南 */
  .dcard{{border-radius:12px;padding:14px 16px;margin:0 0 8px;border:1px solid var(--bd);
    background:#fff;box-shadow:0 1px 3px rgba(16,24,40,.05)}}
  .dcard.on{{border-color:#ffcbb0;background:#fffaf6;box-shadow:0 2px 8px rgba(212,56,13,.10)}}
  .dcard.off{{border-color:#e2e5ea;background:#fcfcfd}}
  .dghdr{{font-size:14px;line-height:1.75;padding:9px 12px;border-radius:9px;margin-bottom:10px}}
  .dghdr.on{{background:#fff1e8;color:#8a2c08;border:1px solid #ffd7c2}}
  .dghdr.off{{background:#f2f4f7;color:#5b6472;border:1px solid #e4e8ed}}
  .dgstate{{font-size:13.5px;padding:8px 12px;border-radius:9px;margin-bottom:10px;border:1px solid}}
  .dgstate.hold{{background:#eef1fe;border-color:#cdd8fb;color:#2c4fb8}}
  .dgstate.cash{{background:#f2f4f7;border-color:#e0e4ea;color:#5b6472}}
  .dgstate.idle{{background:#fafbfc;border-color:#e9ecef;color:#6c717f}}
  /* 参考信号 · 同指数合成中位数（2026-11-15，仅展示不改决策） */
  .synthbox{{border:1px solid #ccd7fb;background:#f8faff;border-radius:10px;
    padding:10px 13px;margin:12px 0 10px}}
  .syntitle{{font-size:13.5px;font-weight:700;color:#2c4fb8;margin-bottom:7px}}
  .synthbox table.dgtbl{{margin-bottom:7px}}
  /* 防守位：基金口径 vs 跟踪指数口径（MA200 偏离对照） */
  .dgcmp{{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px}}
  .cmpc{{border:1px solid var(--bd);border-radius:10px;padding:10px 13px;background:#fff;
    box-shadow:0 1px 2px rgba(16,24,40,.04);min-width:0}}
  .cmpc.fund{{border-color:#ccd7fb;background:#f8faff}}
  .cmpc.idx{{border-color:#ffe1c4;background:#fffbf5}}
  .cmpl{{font-size:11.5px;color:var(--mut);margin-bottom:3px;line-height:1.5}}
  .cmpl b{{color:var(--fg);font-weight:600}}
  .cmpv{{font-size:22px;font-weight:700;line-height:1.15;letter-spacing:-.5px}}
  .cmpv small{{font-size:11.5px;font-weight:500;color:var(--mut);letter-spacing:0;margin-left:5px}}
  .cmps{{font-size:11.5px;color:var(--mut);margin-top:5px;line-height:1.65}}
  .cmpgap{{grid-column:1/-1;font-size:12.5px;line-height:1.8;padding:9px 12px;
    border-radius:9px;border:1px dashed #d8dee6;background:#f7f9fb;color:#374151}}
  .cmpgap.hot{{background:#fff4ec;border-color:#ffd0b0;color:#8a2c08}}
  .cmpgap.pos{{background:#f2fbf6;border-color:#c9ecd9;color:#0b6b3a}}
  @media(max-width:700px){{.dgcmp{{grid-template-columns:1fr}}}}
  .idxbadge{{display:inline-block;margin-top:4px;font-size:11px;line-height:1.6;
    padding:2px 7px;border-radius:6px;background:#fff7ef;border:1px solid #ffe0c4;
    color:#7a4a20;font-weight:400}}
  .idxbadge b{{font-weight:700}}
  /* 排名表防守位：徽标下沉为 colspan 子行（不再撑宽「名称」列 → 消灭横向滚动条） */
  tr.def td{{border-bottom:none}}
  tr.defsub td{{background:#fafbfc;color:#555;padding:0 6px 7px}}
  .defbar{{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;min-width:0}}
  .defbar .idxbadge{{margin-top:0;white-space:normal;line-height:1.55}}
  .defbar .dim2{{color:#6c717f;font-size:11px;white-space:nowrap}}
  /* 今日操作指引 · 防守位口径条带：跨 4 列独占一行，数值并列 chip + 结论单行 */
  table.gtbl tr.defmain td{{border-bottom:none}}
  table.gtbl tr.defx td{{padding:0 9px 8px}}
  tr.defx.dimx td{{background:#fbfcfd}}
  tr.defx.hotx td{{background:#fff8f3}}
  .gidxbar{{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 14px;
    padding:7px 10px;border:1px solid #ffe3c8;border-radius:8px;background:#fffaf4;
    font-size:11.5px;line-height:1.65;color:#6b4320;min-width:0}}
  .gidxbar .k{{font-weight:600;color:#8a5a2b;white-space:nowrap}}
  .gidxbar .v{{white-space:nowrap}}
  .gidxbar .v i{{font-style:normal;color:#8a6a45;margin-left:4px;font-size:11px}}
  .gidxnote{{margin-top:5px;padding:6px 10px;border-radius:8px;font-size:11.5px;
    line-height:1.65;background:#f7f9fb;border:1px dashed #d8dee6;color:#4b5563;
    white-space:normal}}
  .gidxnote.hot{{background:#fff4ec;border-color:#ffd0b0;color:#8a2c08}}
  .gidxnote.pos{{background:#f2fbf6;border-color:#c9ecd9;color:#0b6b3a}}
  /* 「近 1 年偏离区间」= 历史参照条：中性灰虚线，刻意弱于上面的 action 条（暖/冷实线），
     避免被误读成「今天要做的事」 */
  .hspan{{display:flex;flex-wrap:wrap;align-items:baseline;gap:3px 14px;margin-top:5px;
    padding:6px 10px;border:1px dashed #d8dee6;border-radius:8px;background:#fafbfc;
    font-size:11.5px;line-height:1.65;color:#4b5563;min-width:0}}
  .hspan .k{{font-weight:600;color:#5b6472;white-space:nowrap}}
  .hspan .v{{white-space:nowrap}}
  .hspan .v i{{font-style:normal;color:#8b93a1;margin-left:4px;font-size:11px}}
  /* MA200 条带的「极值 · 长窗口」折叠区（2026-10-25 手机端改造，纯 HTML 无需 JS） */
  .hspan .hdet{{flex:0 0 100%;margin:1px 0 0}}
  .hdet>summary{{cursor:pointer;color:#3d57e5;font-size:11px;font-weight:600;
    list-style:none;display:inline-flex;align-items:center;gap:4px;outline:none;
    padding:1px 0}}
  .hdet>summary::-webkit-details-marker{{display:none}}
  .hdet>summary::before{{content:"▸";font-size:10px;color:#3d57e5}}
  .hdet[open]>summary::before{{content:"▾"}}
  .hdetb{{display:flex;flex-wrap:wrap;align-items:baseline;gap:3px 14px;
    margin-top:3px;padding-top:4px;border-top:1px dashed #e4e8ee}}
  .hdetb .v{{white-space:nowrap}}   /* 手机端改为 normal（见媒体查询） */
  /* 策略二（512890）：每日跟踪行 */
  table.gtbl tr.tvmk td{{border-bottom:none}}
  table.gtbl tr.tvx td{{padding:0 9px 8px}}
  /* 「今日执行口径」胶囊条：一行给结论，回测表收进 details（不一致时自动展开） */
  .cbsum{{background:#fbfcfe;border:1px solid #e2e5ea;border-left:3px solid #2e9e5b;
    border-radius:8px;padding:7px 10px;margin:0 0 8px}}
  .cbsum.diff{{border-left-color:#d4380d;background:#fff8f6}}
  .cbsum.warn{{border-left-color:#d4a017;background:#fffdf6}}
  /* 胶囊放大（2026-10-26 用户要求「第一时间看到」）：12.5px → 15px，结论加粗 */
  /* 抄底锁定状态条（2026-10-28 二次改版）：左侧细边 + 双出口分行，避免与红色告警抢注意力 */
  .wstate{{margin:9px 0 0;padding:9px 12px 8px;background:#fffdfa;
    border:1px solid #eee6dc;border-left:3px solid #d99a4e;border-radius:9px;
    line-height:1.65;white-space:normal}}
  .whd{{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 8px;margin-bottom:7px}}
  .wbadge{{display:inline-block;background:#fdf1e2;border:1px solid #f0d9bd;color:#8a5312;
    border-radius:5px;padding:0 7px;font-size:11px;font-weight:700}}
  .wtip{{font-size:10.5px;color:#9aa3ae;margin-left:auto}}
  /* 双出口：label / 数值 / 条 / 剩余，四列对齐 */
  .wrow{{display:grid;grid-template-columns:96px 62px 1fr auto;align-items:center;
    gap:8px;padding:2px 0}}
  .wlab{{font-size:11.5px;color:#6c717f;white-space:nowrap}}
  .wnum{{font-size:13px;font-weight:800;font-variant-numeric:tabular-nums;color:#202020;
    text-align:right;white-space:nowrap}}
  .wbar{{height:5px;background:#f2ece4;border-radius:3px;overflow:hidden;min-width:50px}}
  .wbar i{{display:block;height:100%;background:linear-gradient(90deg,#e8b978,#c98336);
    border-radius:3px}}
  .wbar.flat{{background:transparent}}
  .wrest{{font-size:11.5px;color:#5b6472;white-space:nowrap}}
  .wpnl{{margin-top:6px;padding-top:6px;border-top:1px dashed #ece4d9;font-size:12px;
    color:#42474f}}
  /* 波动率行（2026-10-31 接入 weak_max_vol）：一行说清「多少 / 跟闸门什么关系」 */
  .wvol{{margin-top:3px;font-size:11.5px;color:#6c717f}}
  .wvol b{{color:#42474f;font-variant-numeric:tabular-nums}}
  .wvol.over{{color:#8a5312}}
  .wvol.over b{{color:#8a5312}}
  .wvol.surge{{color:#b45309;font-weight:600}}
  .wvol.surge b{{color:#b45309}}
  .wskipd{{font-size:10.5px;color:#98a1ad;margin-top:3px;line-height:1.5}}
  /* 闸门明细折叠（2026-11-02）：首屏只留一行结论，历史流水账收进这里 */
  /* 手机上 badge 与正文同行流动（flex 会把 badge 挤到单独一行） */
  .wstate.skip .whd{{display:block;line-height:1.75}}
  .wstate.skip .wbadge{{margin-right:6px;vertical-align:1px}}
  .wstate.skip .wtip{{margin-left:6px}}
  .wskd{{display:inline;font-size:11px;color:#6c717f;margin-left:6px}}
  .wskd>summary{{cursor:pointer;list-style:none;display:inline;color:#7b8ea8;
    text-decoration:underline;text-underline-offset:2px;white-space:nowrap}}
  .wskd>summary::-webkit-details-marker{{display:none}}
  .wskd>summary::before{{content:"▸ "}}
  .wskd[open]>summary::before{{content:"▾ "}}
  /* 波动率闸门提示条：冷色系，和「抄底持仓中」的暖色区分开 */
  .wstate.skip{{background:#f7f9fc;border-color:#dfe6ef;border-left-color:#7b8ea8}}
  .skipb{{background:#eef2f8;border-color:#d7e0ec;color:#4a5c72}}
  .wnote{{margin-top:4px;font-size:10.5px;color:#9aa3ae}}
  @media(max-width:640px){{.wrow{{grid-template-columns:1fr auto;gap:2px 8px}}
    .wbar{{grid-column:1 / -1}} .wrest{{grid-column:1 / -1;font-size:11px}}}}
  /* 口径变更提示：一次性通知而非风险告警，用中性灰蓝，别抢红色警报的注意力 */
  .migr{{margin:0 0 9px;padding:8px 12px;background:#f7f9fb;border:1px solid #e2e8ef;
    border-left:3px solid #7b8ea8;border-radius:9px;font-size:11.5px;line-height:1.7;
    color:#4b5563;white-space:normal}}
  /* 口径变更说明（2026-10-29）：从首屏顶部挪到「今日操作」最底部，默认折叠，3 天后自动消失 */
  details.migrdet{{margin:9px 0 0;font-size:11.5px;color:#6c717f}}
  details.migrdet>summary{{cursor:pointer;list-style:none;outline:none;color:#7b8ea8;
    padding:2px 0}}
  details.migrdet>summary::-webkit-details-marker{{display:none}}
  details.migrdet>summary::before{{content:"▸ "}}
  details.migrdet[open]>summary::before{{content:"▾ "}}
  details.migrdet .migr{{margin:6px 0 0}}
  .pillcal{{font-size:11px;color:#8b93a1;font-weight:400}}
  /* 子策略归属标签（2026-11-27 用户要求）：紧跟在「今日持 X → 无需动作」后面，
     一眼看出这笔仓位是哪个模块给的。按模块用不同底色，但不抢主句注意力：
       · 轮动头名/粘性带 = 中性灰蓝（默认，不加类）
       · 抄底 = 橙（warm）· 低吸 = 青（dip）· 过热切防守 = 琥珀（hot）
     形状做成胶囊小药丸，与主句之间留 8px，窄屏允许换行不挤主句。 */
  .srcpill{{display:inline-flex;align-items:center;gap:3px;flex:0 0 auto;
    margin-left:8px;padding:1px 8px;border-radius:999px;white-space:nowrap;
    background:#eef2f8;border:1px solid #dbe3ee;color:#5b6470;
    font-size:11px;line-height:1.7;font-weight:400}}
  .srcpill b{{font-weight:700;color:#39424e}}
  .srcpill.srcw{{background:#fff4e8;border-color:#f5d9b8;color:#9a6220}}
  .srcpill.srcw b{{color:#8a5416}}
  .srcpill.srcd{{background:#eaf6f4;border-color:#c8e6e0;color:#2f7a6d}}
  .srcpill.srcd b{{color:#1f6558}}
  .srcpill.srch{{background:#fdf1e3;border-color:#f3dcc0;color:#96602a}}
  .srcpill.srch b{{color:#7f4f1e}}
  .srcpill.srcs{{background:#f1f3f7;border-color:#dfe4ec;color:#66707c}}
  /* 胶囊内第二行数据条（2026-11-03）：起点 / 累计 / 平均年收益 / 最大回撤。
     主句 15px 加粗负责「动不动手」，这行 11px 灰色负责「值不值」——层级分开不打架。 */
  .pilldata{{display:flex;flex-wrap:wrap;align-items:baseline;gap:1px 14px;
    margin:2px 0 0;font-size:11px;color:#8b93a1;line-height:1.6}}
  .pilldata span{{white-space:nowrap}}
  .pilldata b{{font-weight:700;font-variant-numeric:tabular-nums}}
  /* 2026-11-26（用户反馈「很乱」）：主句与「回测对比 · 规则」两端对齐。
     原来链接紧跟结论，读起来像一句话没说完（「…国债（D3 止损 或 P3 追高触发）▸回测对比」）；
     改成左结论 / 右入口，视线落点清楚，也不会因为结论变长把链接挤到第二行。 */
  .cbpill{{font-size:15px;line-height:1.58;color:#202020;white-space:normal;
    font-weight:500;display:flex;align-items:baseline;justify-content:space-between;
    gap:2px 12px;flex-wrap:wrap}}
  .cbpill .pillmain{{flex:1 1 auto;min-width:0}}
  .cbpill b{{font-weight:800}}
  .cbsum.diff .cbpill{{font-size:15px}}
  .cbdet{{display:inline;flex:0 0 auto}}
  .cbdet>summary{{cursor:pointer;color:#3d57e5;font-size:11.5px;font-weight:600;
    list-style:none;display:inline-block;margin-left:8px}}
  .cbdet>summary::-webkit-details-marker{{display:none}}
  .cbdet>summary::before{{content:"▸ "}}
  .cbdet[open]>summary::before{{content:"▾ "}}
  .cbdet .tblwrap{{margin-top:7px}}
  /* 空仓期低吸折叠胶囊（2026-11-26 用户要求：说明内容不必每天占版面）
     设计：收起=一行药丸（只留「已接入 + 阈值 + 触发次数」），点开才看明细；
     颜色用低饱和紫，与抄底的琥珀色、告警的橙红色区分，不抢主结论。 */
  .dipwrap{{margin:8px 0 0}}
  .dipdet>summary{{list-style:none;cursor:pointer;display:inline-flex;align-items:center;
    flex-wrap:wrap;gap:5px;max-width:100%;padding:3px 10px 3px 9px;border-radius:999px;
    background:#f7f4ff;border:1px solid #e6ddfb;font-size:11.5px;line-height:1.55;
    color:#5b3fb0;font-weight:600;transition:background .15s,border-color .15s;
    -webkit-tap-highlight-color:transparent}}
  .dipdet>summary::-webkit-details-marker{{display:none}}
  .dipdet>summary:hover{{background:#f0e9ff;border-color:#cfbef6}}
  .dipdet>summary:focus-visible{{outline:2px solid #b39ae8;outline-offset:1px}}
  .dipdot{{width:6px;height:6px;border-radius:50%;background:#722ed1;flex:0 0 6px;
    box-shadow:0 0 0 2.5px #ebe3fb}}
  .dipmeta{{color:#8b7ab8;font-weight:500;font-variant-numeric:tabular-nums}}
  .dipmeta::before{{content:"·";margin-right:5px;opacity:.65}}
  .dipar{{font-size:9px;opacity:.6;transition:transform .15s}}
  .dipdet[open] .dipar{{transform:rotate(180deg)}}
  .dipbody{{margin-top:7px;padding:9px 12px 8px;background:#fbf9ff;border:1px solid #ece4fb;
    border-radius:7px;font-size:12px;line-height:1.85;color:#42474f}}
  .diprow{{display:flex;gap:0 8px;align-items:baseline;flex-wrap:wrap}}
  .dipk{{flex:0 0 34px;color:#8a7ab8;font-weight:600}}
  .dipv{{flex:1 1 60%;min-width:0}}
  .dipv b{{font-weight:800;color:#202020;font-variant-numeric:tabular-nums}}
  .dipv .sep{{color:#c8c2d6;margin:0 5px}}
  /* 今日正在持有：胶囊转暖色，一眼看出「今天这笔是低吸买的」 */
  .dipdet.hot>summary{{background:#fff7f4;border-color:#f6d7cb;color:#b4401d}}
  .dipdet.hot .dipdot{{background:#d4380d;box-shadow:0 0 0 2.5px #fbe3da}}
  @media(max-width:680px){{
    .dipmeta{{display:none}}
    .dipk{{flex:0 0 30px}}
    /* 2026-11-26：窄屏溢出修复 —— 操作表「依据」列 min-width:260px 会把整页撑破
       （420px 屏实测右侧被裁），手机上改由文字自然换行。 */
    .rs{{min-width:0 !important}}
    /* 两端对齐在手机上会把「回测对比」推到很远的右边，改回自然紧随 */
    .cbpill{{justify-content:flex-start}}
    /* 关键：pillmain 的 flex-grow 会把剩余宽度全吃掉，把右侧链接顶到容器最右 ——
       窄屏改为按内容宽度，链接才能紧跟在结论后面（否则会被挤出屏幕）。 */
    .cbpill .pillmain{{flex:0 1 auto}}
    /* 净值曲线 SVG 原设 min-width:560px（桌面为保可读性），在 420px 手机上会把整页撑宽、
       导致顶部结论右侧被裁。窄屏改为按容器缩放（height:auto 保比例）。 */
    .csvg{{min-width:0 !important}}
  }}
  .cbsh{{font-size:12px;font-weight:600;color:#202020;margin-bottom:5px}}
  .cbsh span{{font-weight:400;color:#6c717f;font-size:11px}}
  /* 抄底影子信号卡片样式已于 2026-10-29 删除（该卡片已随口径转正一并移除） */
  table.cbst{{font-size:11.5px;margin:0;width:100%}}
  table.cbst th,table.cbst td{{padding:3px 5px}}
  table.cbst tr.hi td{{background:#fdf2f7}}
  table.cbst td.hold{{font-weight:600}}
  table.cbst td.cash{{color:#b3351a;font-weight:700}}
  .cbwr{{display:flex;flex-wrap:wrap;align-items:baseline;gap:3px 14px;
    font-size:11.5px;color:#42474f;margin-top:6px;padding:5px 8px;
    background:#f4f6fa;border-radius:5px}}
  .cbwr .k{{font-weight:600;color:#5b6472;white-space:nowrap}}
  .cbwr .v{{white-space:nowrap}}
  .cbwr .v b{{color:#202020;font-weight:700}}
  .cbwr .v i{{font-style:normal;color:#8b93a1;margin-left:4px;font-size:11px}}
  .cbsn{{font-size:11.5px;color:#42474f;line-height:1.6;margin-top:5px;
    white-space:normal}}
  .cbsn b{{color:#111}}
  tr.tvmk.tvbuy td{{background:#f4fbf7}}
  tr.tvmk.tvsell td{{background:#fff8f3}}
  tr.tvmk.tvmid td{{background:#fbfcfd}}
  /* 临界预警（2026-11-01）：距买线/卖线 <0.5pp ⇒ 橙色行底 + 醒目副标 */
  tr.tvmk.tvnear td{{background:#fffaf2}}
  tr.tvmk.tvnear td:first-child{{box-shadow:inset 3px 0 0 #d99a4e}}
  .near{{display:block;margin-top:2px;font-size:11.5px;font-weight:700;
    color:#8a5312;white-space:normal;line-height:1.5}}
  .tvbar{{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 14px;
    padding:7px 10px;border:1px solid #d3dced;border-radius:8px;background:#f7f9fe;
    font-size:11.5px;line-height:1.65;color:#3a4560;min-width:0}}
  .tvbar .k{{font-weight:600;color:#33447a;white-space:nowrap}}
  .tvbar .v{{white-space:nowrap}}
  /* 2026-11-03：≤400px 时展开「极值与规则」里 k/v 仍是 nowrap，会把整页撑宽 39px
     （实测 320px：.tvbar 内容 294 > 容器 214）。窄屏一律允许折行。 */
  @media (max-width:400px){{
    .tvbar .k,.tvbar .v{{white-space:normal}}
    details.tvcd{{max-width:100%;min-width:0}}
  }}
  .tvbar .v i{{font-style:normal;color:#5d6a86;margin-left:4px;font-size:11px}}
  /* 参考口径（2026-11-16 用户要求）：与生产口径并列，加一道竖虚线以示「另一套口径」 */
  .tvbar .v.refk{{color:#5d6a86;border-left:1px dashed #c3ccdc;padding-left:9px}}
  .tvbar .v.refk b{{color:#3a4560}}
  .tag.tvt{{background:#e8edfb;border:1px solid #c8d4f5;color:#2c4fb8}}
  table.dgtbl{{font-size:12.5px;margin-bottom:10px}}
  table.dgtbl th,table.dgtbl td{{white-space:normal;vertical-align:top;line-height:1.7}}
  .dgnote{{font-size:12.5px;line-height:1.85;color:#374151;background:#f7f9fb;
    border:1px dashed #d8dee6;border-radius:9px;padding:10px 12px}}
  .rs{{color:#5b6470;font-size:12.5px;white-space:normal;min-width:260px}}
  /* 抄底那笔的入场波动率（2026-10-31）：小灰标，跟在原因后面不抢眼 */
  .rvol{{display:inline-block;margin-left:6px;padding:0 5px;border-radius:4px;
    background:#f1f4f9;color:#5b6472;font-size:11px;white-space:nowrap}}
  h3{{font-size:14px;font-weight:600;margin:24px 0 8px;color:#202020}}
  .good{{color:{GREEN};font-weight:600}} .warn{{color:#b26a00;font-weight:600}}
  .bad{{color:{RED};font-weight:700}}
  .note{{background:#fff;border:1px solid var(--bd);border-radius:12px;padding:12px 14px;
    color:#374151;font-size:12.5px;box-shadow:0 1px 3px rgba(16,24,40,.05)}}
  .sep{{margin:36px 0 0;border-top:3px double #d9dee5}}
  h2.wh2{{border-image:linear-gradient(180deg,#9aa3ae,#b6bdc6) 1;color:#5b6472}}
  .fresh{{border-radius:10px;padding:10px 14px;font-size:12.5px;line-height:1.75;
    margin:12px 0 4px;border:1px solid #d8dee6;background:#f7f9fb;color:#4b5563}}
  .fresh.stale{{background:#fffbe6;border-color:#ffe58f;color:#614700}}
  .fresh.live{{background:#eef1fe;border-color:#cdd8fb;color:#2c4fb8}}
  /* 数据正常 = 一行小徽章（异常才用上面的整宽横幅） */
  .fdot{{display:flex;align-items:center;gap:7px;flex-wrap:wrap;margin:8px 0 2px;
    font-size:11.5px;color:#5b6472}}
  .fdot-i{{width:7px;height:7px;border-radius:50%;background:#2e9e5b;flex:0 0 auto;
    box-shadow:0 0 0 3px rgba(46,158,91,.14)}}
  .fdet{{display:inline}}
  .fdet>summary{{cursor:pointer;color:#3d57e5;font-weight:600;list-style:none;
    display:inline;font-size:11.5px}}
  .fdet>summary::-webkit-details-marker{{display:none}}
  .fdet>summary::before{{content:"· "}}
  .fdetb{{flex:0 0 100%;margin-top:3px;padding:5px 8px;background:#f7f9fb;
    border:1px solid #e6eaf0;border-radius:7px;color:#4b5563;font-size:11.5px;
    line-height:1.6;white-space:normal}}
  /* 数据徽章嵌进蓝色 hero 后的反白配色（2026-10-26） */
  .hero .fdot{{margin:7px 0 0;color:rgba(255,255,255,.9);font-size:11.5px}}
  .hero .fdot b{{color:#fff}}
  .hero .fdot .fdot-i{{background:#7fe3a9;box-shadow:0 0 0 3px rgba(127,227,169,.22)}}
  /* 盘中胶囊（2026-11-02）：半透明白底小药丸，一眼区分「盘中快照」与「收盘数据」 */
  .hero .fdot.fdot-live{{background:rgba(255,255,255,.16);
    border:1px solid rgba(255,255,255,.3);border-radius:20px;
    padding:3px 11px;width:fit-content;margin:8px 0 0}}
  .hero .fdot.fdot-live .fdot-i{{background:#ffd166;
    box-shadow:0 0 0 3px rgba(255,209,102,.3)}}
  .hero .fdot.fdot-live .fdetb{{color:#fff;background:rgba(0,0,0,.18)}}
  .hero .fdet>summary{{color:#fff;text-decoration:underline;text-underline-offset:2px}}
  .hero .fdetb{{background:rgba(255,255,255,.14);border-color:rgba(255,255,255,.28);
    color:#fff}}
  .foot{{margin-top:24px;padding-top:14px;border-top:1px solid #dfe3e8;
    color:var(--mut);font-size:11.5px;line-height:1.8}}
  .lead{{margin:14px 0 0;color:#5b6472;font-size:13px}}
  /* 图例 / 复算规则折叠：每天一字不差的说明书式段落默认收起（2026-10-25） */
  .lgd{{display:inline}}
  .lgd>summary{{cursor:pointer;color:#3d57e5;font-size:12px;font-weight:600;
    list-style:none;display:inline-block;margin-left:6px}}
  .lgd>summary::-webkit-details-marker{{display:none}}
  .lgd>summary::before{{content:"▸ "}}
  .lgd[open]>summary::before{{content:"▾ "}}
  .lgdb{{margin-top:5px;padding:6px 9px;background:#f9fafc;border:1px dashed #dfe4ea;
    border-radius:7px;line-height:1.72;font-size:12px;color:#5b6472;
    white-space:normal}}
  /* 近 5 年策略体检横条（2026-10-27）：跟在 D3+P3 卡片后面 */
  .hsec{{margin:12px 0 0;background:#fbfcfe;border:1px solid #e2e5ea;border-radius:10px;
    padding:11px 13px}}
  .hhd{{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;margin-bottom:8px}}
  .hh2{{font-size:14px;margin:0;color:#202020;font-weight:700}}
  .htip{{font-size:11px;color:#6c717f}}
  .hrow{{display:flex;flex-wrap:wrap;gap:9px 0}}
  .hc{{flex:1 1 19%;min-width:132px;padding:4px 10px 4px 0;display:flex;
    flex-direction:column;gap:2px}}
  .hc .hk{{font-size:11px;color:#6c717f}}
  .hc b{{font-size:16px;font-weight:800;font-variant-numeric:tabular-nums}}
  .hc i{{font-style:normal;font-size:10.5px;color:#8b93a1;line-height:1.5}}
  /* 指标对应的时间段（2026-10-29）：小一号、更淡，紧贴在数值说明下面 */
  .hc .hseg{{font-size:10px;color:#a3abb8;line-height:1.45;
    font-variant-numeric:tabular-nums}}
  @media(max-width:600px){{.hc{{flex:1 1 46%}}}}
  /* 「我的实盘跟踪」区块（2026-10-26）：放在 ③ 之后，不挤占首屏 */
  .minesec{{margin:26px 0 0;background:#fbfcfe;border:1px solid #e2e5ea;
    border-left:3px solid #3d57e5;border-radius:10px;padding:12px 14px}}
  .mhd{{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;margin-bottom:9px}}
  .mh2{{font-size:15px;margin:0;color:#202020;font-weight:700}}
  .mtip{{font-size:11.5px;color:#6c717f}}
  .mrow{{display:flex;flex-wrap:wrap;gap:8px 0}}
  .mcell{{flex:1 1 30%;min-width:104px;padding:6px 10px 6px 0;
    display:flex;flex-direction:column;gap:2px}}
  .mcell .mk{{font-size:11px;color:#6c717f}}
  .mcell b{{font-size:16px;font-weight:800;color:#202020;font-variant-numeric:tabular-nums}}
  .msub{{margin-top:8px;padding-top:8px;border-top:1px dashed #e2e5ea;
    font-size:12px;color:#42474f;line-height:1.7}}
  .mnote{{margin-top:6px;font-size:11px;color:#8b93a1;line-height:1.6}}
  /* ===== 今日操作（2026-10-25 重排：置顶 + 独占整宽）=====
     旧版是「左 42% 放 4 列操作表 | 右放排名表+年度卡」，4 列被挤在 42% 里文字
     严重折行、整页显乱。现在操作表拿到整宽（表格 auto 布局，依据列自然变宽，
     不需要 table-layout:fixed——那样反而会留大片空白），并把排名表与年度卡
     降到它下面并排。 */
  .gsec{{background:#fff;border:1px solid var(--bd);border-radius:12px;
    padding:14px 16px 12px;margin:16px 0 0;box-shadow:0 1px 3px rgba(16,24,40,.05)}}
  .ghead{{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin:0 0 10px}}
  .gh2{{font-size:16px;font-weight:700;margin:0;color:#202020;
    padding-left:10px;border-left:4px solid;
    border-image:linear-gradient(180deg,#3d57e5,#566de7) 1}}
  .gh2 .gtip{{font-size:12px;font-weight:400;color:var(--mut);margin-left:8px}}
  /* 2026-11-02：原来 white-space:nowrap，加上 SOP 执行时点后内容宽 971px，
     390px 手机上把整页撑宽 610px（能一直右滑）。改为可换行，
     并把「执行时点」拆成 .gsop 独立段：桌面用「｜」接在同一行，手机换行显示。 */
  .gdate{{margin-left:auto;font-size:12px;color:var(--mut);
    white-space:normal;line-height:1.62;text-align:right}}
  /* .gsop（执行时点 SOP）已于 2026-11-02 移出标题栏 —— 改为「真换仓日」才在
     操作表上方出现的 .sopbar 高亮条，无需动作日完全不渲染。 */
  .gsec table.gtbl{{font-size:12.5px;width:100%;table-layout:fixed;
    border:none;border-radius:0;box-shadow:none;background:transparent}}
  /* ⚠️ 全局 table 自带 border+圆角+阴影（卡片样式）；放进 .gsec 白卡片里会变成
     「卡片套卡片」的双层边框与双层圆角 —— 这是之前显乱的主要原因之一，故清零。 */
  /* fixed 布局：前三列定宽，第 4 列（依据）吃掉剩余，避免 auto 布局下
     「依据」列被拉到近千 px、文字只占左侧一小段的空旷感 */
  .gsec table.gtbl th:nth-child(1){{width:104px}}
  .gsec table.gtbl th:nth-child(2){{width:296px}}
  .gsec table.gtbl th:nth-child(3){{width:214px}}
  .gsec table.gtbl th{{background:#f4f6fa;font-weight:600;color:#4b5563;
    padding:7px 9px;border-bottom:1px solid var(--bd)}}
  .gsec table.gtbl td{{padding:7px 9px;border-bottom:1px solid #eef0f3}}
  .gsec table.gtbl tbody tr:last-child td{{border-bottom:none}}
  /* 白卡片里的说明块改成浅灰底，避免「白上白」看不出层次 */
  .gsec .note{{background:#f7f9fb;box-shadow:none;border-color:#e2e5ea}}
  /* 无需动作日的「依据」副标题（2026-11-02）：替代原来那行 1 行的操作表 */
  .gsub{{margin:-4px 0 10px;font-size:11.5px;color:#6c717f;line-height:1.6}}
  /* 换仓日的执行时点 SOP 高亮条（2026-11-02）：平时不渲染，真换仓才出现 */
  .sopbar{{margin:0 0 9px;padding:8px 12px;border-radius:9px;
    background:#fff8e6;border:1px solid #ffe0a3;border-left:3px solid #f0a020;
    font-size:11.5px;line-height:1.65;color:#7a5217}}
  .sopbar b{{color:#8a5a00}}
  /* 空仓日专用：只是「卖出换国债」，用淡灰蓝降级，不与红色空仓结论抢视觉 */
  .sopbar.light{{background:#f7f9fc;border-color:#e5eaf1;border-left-color:#9aa5b5;
    color:#5b6472}}
  .sopbar.light b{{color:#3b4453}}
  /* 排名表 + 年度卡：并排、等高（年度卡被拉伸到排名表高度，底边齐平） */
  .split2{{display:flex;gap:14px;align-items:stretch;margin:14px 0 0}}
  .s2l{{flex:1 1 auto;min-width:0;display:flex;flex-direction:column;min-height:0}}
  /* 年度卡 400px（原 300）：给图更多横向空间，同时把排名表自然压窄、
     列间距收紧，不再出现「表格被拉得很散」的观感 */
  /* 2026-10-31：删掉排名表「切换至今」列后，右侧年度柱状图从 400px 加宽到 480px */
  /* 2026-11-03（用户要求「柱子别那么拥挤」）：480 → 560px。
     左表实测自然宽度 ~498px，1452-560-14 = 878 仍远宽于它；窄桌面由下面的
     1150/1050 两档断点回收，绝不会把排名表顶出横向滚动条。 */
  .s2r{{flex:0 0 560px;min-width:0;display:flex;flex-direction:column;min-height:0}}
  /* min-height 防「排名表很矮时年度卡被压扁到看不见图」；两者底边仍由 stretch 齐平 */
  .s2r .ytdchart{{flex:1 1 auto;min-height:250px}}
  /* ===== ① 今日排名卡片（2026-10-25 补）=====
     此前 h2 写在卡片**外面**、表格自带边框当「框」，而右边年度卡把标题包在**框内**，
     于是左框整体下移约 30px、两框底边永远对不上。现在左边也包成同规格卡片、
     标题收进框内，两框的顶边与底边同时对齐。 */
  .pcard{{display:flex;flex-direction:column;min-height:0;flex:1 1 auto;
    background:#fff;border:1px solid var(--bd);border-radius:10px;
    padding:10px 12px;box-shadow:0 1px 3px rgba(16,24,40,.05)}}
  .pcard h2.sph2{{margin:0 0 8px;font-size:15px;padding-left:9px;
    border-left-width:3px;display:flex;align-items:baseline;gap:2px;flex-wrap:wrap}}
  .pcard .rtblwrap2{{flex:1 1 auto;min-height:0;overflow-x:auto}}
  /* 全局 table 自带 border+radius+shadow（卡片样式）→ 内层清零，避免「卡片套卡片」 */
  .pcard table.rtbl{{border:none;border-radius:0;box-shadow:none;background:transparent}}
  /* 旧布局遗留（.split/.rwrap）保留但已不在主流程使用 */
  /* 操作指引 与 ① 今日排名 并排（左右等高） */
  .split{{display:flex;gap:18px;align-items:stretch;margin:20px 0 6px}}
  .split .l{{flex:0 0 42%;min-width:0}}
  .split .r{{flex:1;min-width:0;display:flex;flex-direction:column;min-height:0}}
  /* ① 今日排名表 + 年度表现柱状图 并排（等高，表内溢出不外泄到页面）
     ⚠️ 对齐约束（2026-10-25）：右列整体撑满 .split 行高 → .rwrap 撑满右列 →
     年度卡再撑满 .rwrap，SVG 用 height:100% 等比缩放填充剩余空间。
     这样「左列底边 = 排名表底边 = 年度卡底边」三条线天然重合，不会出现台阶。 */
  .rwrap{{display:flex;gap:12px;align-items:stretch;flex:1 1 auto;min-height:0}}
  .rtblwrap{{flex:1 1 auto;min-width:0;overflow-x:auto;min-height:0}}
  .ytdchart{{flex:0 0 268px;min-width:0;display:flex;flex-direction:column;
    min-height:0;overflow:hidden;
    background:#fff;border:1px solid var(--bd);border-radius:10px;padding:10px 12px;
    box-shadow:0 1px 3px rgba(16,24,40,.05)}}
  /* 与 .pcard 的标题同规格（字号/缩进/左边框/下间距一致）⇒ 两框内部内容起点也齐平 */
  .ytdh{{font-size:15px;font-weight:600;color:#202020;margin:0 0 8px;
    padding-left:9px;border-left:3px solid #3d57e5;
    display:flex;align-items:baseline;gap:2px;flex-wrap:wrap}}
  /* 年度表现 = SVG 分组竖柱（每年三根：基础轮动 / D3 / D3+P3） */
  .ytdbody{{flex:1 1 0;min-height:0;display:flex;align-items:center;justify-content:center}}
  .ytdbody svg{{display:block;width:100%;height:auto}}
  @media (min-width:761px){{
    /* 并排时让 SVG 吃满卡片剩余高度，卡片底边不被内容顶出去 */
    .ytdbody svg{{height:100%;max-height:100%}}
  }}
  .ytdfoot{{margin-top:4px;font-size:9.5px;color:#98a1ad;line-height:1.5;
    white-space:normal;flex:0 0 auto}}
  .ytdfoot .ytdmdd{{color:#6c717f;font-variant-numeric:tabular-nums}}
  /* ===== 年度表现 · 图例 + 柱下双窗口对照（2026-11-03）=====
     原底部整段解释文字已删；图例从 SVG 搬到 HTML（可换行、字号与正文同级）；
     柱组底下直接印灰字「回撤 x%」；最底下一张 4 列小表给 2014/2020 两个窗口。 */
  .ytdleg{{display:flex;flex-wrap:wrap;align-items:center;gap:2px 10px;
    margin:0 0 1px;font-size:10px;color:#5b6472;flex:0 0 auto}}
  .ytdleg .ytdlg{{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}}
  .ytdleg i{{width:9px;height:9px;border-radius:2px;display:inline-block;flex:0 0 auto}}
  .ytdleg .ytdnote{{margin-left:auto;color:#a8b0bb;font-size:9.5px;white-space:nowrap}}
  .ytdcmpw{{flex:0 0 auto;margin-top:3px;padding-top:5px;
    border-top:1px dashed #e8ebf0}}
  /* 固定列宽（32/24/24/20）：窄屏 320px 时四列也不会被内容顶宽而溢出卡片 */
  table.ytdcmp{{width:100%;table-layout:fixed;border-collapse:collapse;font-size:10.5px;
    font-variant-numeric:tabular-nums}}
  table.ytdcmp th{{font-weight:600;color:#a3abb6;font-size:9.5px;
    padding:0 0 2px;text-align:right;line-height:1.25}}
  table.ytdcmp th:first-child{{text-align:left;width:32%}}
  table.ytdcmp th:nth-child(2){{width:24%}}
  table.ytdcmp th:nth-child(3){{width:24%}}
  table.ytdcmp th:nth-child(4){{width:20%}}
  table.ytdcmp td{{padding:1px 0;text-align:right;color:#42474f;line-height:1.45}}
  table.ytdcmp td:first-child{{text-align:left;color:#202020;font-weight:600}}
  table.ytdcmp td:first-child i{{font-style:normal;font-weight:400;color:#a3abb6;
    font-size:9.5px;margin-left:5px;white-space:nowrap}}
  table.ytdcmp tr.now td{{font-weight:700}}
  table.ytdcmp td.ytdmddv{{color:#6c717f}}
  .split .l .rs{{min-width:0}}
  .sphs{{font-size:12px;font-weight:400;color:var(--mut)}}
  h2.sph2{{margin:0 0 8px}}
  h3.sph3{{margin:0 0 10px;font-size:15px;font-weight:600;color:#202020;
    padding-left:10px;border-left:4px solid;border-image:linear-gradient(180deg,#3d57e5,#566de7) 1}}
  table.rtbl{{font-size:12px}}
  /* ① 排名表：粘性带安全垫横条 + 第1名 / 当前持仓行标记（2026-10-25） */
  .saferow{{display:flex;flex-wrap:wrap;align-items:baseline;gap:3px 12px;
    margin:0 0 7px;padding:6px 9px;background:#f4f8ff;border:1px solid #dbe6fb;
    border-radius:8px;font-size:11.5px;line-height:1.6;color:#3b4a63}}
  .saferow.hot{{background:#fff6f3;border-color:#ffd6c8;color:#8a3a1c}}
  .saferow .sr-t{{font-weight:700;color:#3d57e5;white-space:nowrap}}
  .saferow.hot .sr-t{{color:#c2410c}}
  .saferow b{{color:#202020}}
  .saferow i{{font-style:normal;color:#8b93a1;margin-left:3px;font-size:10.5px}}
  .saferow .dimtxt2{{color:#8b93a1}}
  /* 抄底锁定期横幅（2026-10-29）：琥珀色系，与「过热熔断」的橙红区分开 */
  .saferow.lock{{background:#fffbf0;border-color:#ffe3b0;color:#7a5217}}
  .saferow.lock .sr-t{{color:#b45309}}
  /* 「👈 当前持仓」小标（2026-10-29）：锁定期内持仓可能是末位而非头名 */
  .tag.nowheld{{background:#eaf7ee;color:#1f7a45;border:1px solid #c8ead4;
    font-weight:700;margin-left:6px;white-space:nowrap}}
  table.rtbl tr.row-top1 td:first-child{{border-left:3px solid #3d57e5}}
  table.rtbl tr.row-held td{{background:#f1faf4}}
  table.rtbl tr.row-held td:first-child{{border-left:3px solid #2e9e5b}}
  /* 未过热时折叠防守位细节（2026-10-29）：默认收起，避免背景噪音占首屏 */
  details.defcol{{margin:8px 0 0;background:#fafbfd;border:1px solid #e6e9ef;
    border-radius:10px;padding:0 10px}}
  details.defcol>summary{{cursor:pointer;font-size:12px;color:#5b6472;
    padding:8px 0;list-style:none;outline:none}}
  details.defcol>summary::-webkit-details-marker{{display:none}}
  details.defcol>summary::before{{content:"▸ ";color:#98a1ad}}
  details.defcol[open]>summary::before{{content:"▾ "}}
  details.defcol[open]>summary{{border-bottom:1px solid #eceff4;margin-bottom:2px}}
  details.defcol .dfh{{color:#9aa3b0;font-size:11px;margin-left:8px}}
  /* 手机端：防守位分组标题里的提示语省掉，避免标题折成两行 */
  @media(max-width:640px){{details.defcol .dfh{{display:none}}}}
  details.defcol table.gtbl{{margin:2px 0 10px}}
  /* ===== 策略二常显小卡（2026-11-02）=====
     512890 从折叠框里提出来，压成「标题行 + 数据条 + 折叠明细」两行结构，
     与主策略胶囊并列，构成「主 + 支」双线看板。 */
  .tvcard{{margin:9px 0 0;border:1px solid #e6e9ef;border-radius:10px;
    background:#fbfcfe;padding:9px 11px}}
  .tvch{{display:flex;flex-wrap:wrap;align-items:baseline;gap:3px 10px}}
  .tvcname{{font-size:12.5px;font-weight:700;color:#202020}}
  .tvcact{{font-size:12.5px}}
  .tvcpx{{font-size:11.5px;color:#6c717f}}
  .tvcbar{{display:flex;flex-wrap:wrap;gap:3px 14px;margin-top:5px;
    font-size:11.5px;color:#4b5563;line-height:1.6}}
  .tvcbar i{{font-style:normal;color:#98a1ad;margin-left:2px}}
  .tvcd{{margin-top:2px}}
  .tvcd>summary{{cursor:pointer;list-style:none;font-size:11px;color:#7b8ea8;
    text-decoration:underline;text-underline-offset:2px}}
  .tvcd>summary::-webkit-details-marker{{display:none}}
  .tvcd>summary::before{{content:"▸ "}}
  .tvcd[open]>summary::before{{content:"▾ "}}
  .tvcdx{{font-size:10.5px;color:#98a1ad;margin-top:4px}}
  table.rtbl th,table.rtbl td{{padding:6px 6px}}
  /* 数字列居中（2026-10-29 用户要求）：① 排名表与 ② 换仓复盘共用 .rtbl，
     表头与数值同列对齐，扫行时不再左右横跳 */
  table.rtbl td.num, table.rtbl th.num,
  table.rtbl th.c-idx, table.rtbl th.c-m20, table.rtbl th.c-dev,
  table.rtbl th.c-since, table.rtbl th.c-px, table.rtbl th.c-chg,
  table.rtbl th.c-ma20{{text-align:center}}
  table.rtbl td.vcell{{white-space:normal;min-width:130px}}
  /* ①「切换至今」列：买入日距今 >120 交易日 → 数字淡色 + 虚线下划线，
     提醒这是很久以前那一段的收益，不是近期表现（悬停看起止日） */
  .stale{{opacity:.62;text-decoration:underline dotted #b6bcc7;
    text-underline-offset:2px;cursor:help}}
  /* 左列操作指引：缩小字号、允许换行，确保不出现横向滑块 */
  table.gtbl{{font-size:12px;width:100%}}
  table.gtbl th,table.gtbl td{{padding:6px 7px;vertical-align:top}}
  table.gtbl td.rs{{white-space:normal;min-width:0}}
  table.gtbl td.nm2{{white-space:normal}}
  .split .l .note{{font-size:12px;line-height:1.7}}
  /* ≤1320px：年度表现柱状图移到排名表下方，把整宽让给 8 列排名表 → 不再出现横向滚动条 */
  /* 旧布局（.split / .rwrap）遗留规则保留，但已不在主流程使用 */
  @media (max-width:1320px){{
    .rwrap{{flex-direction:column}}
  }}
  /* 中等窗口：年度卡收窄，把宽度让给排名表（2026-10-31 删列后 8 列）
     ⚠️ 2026-11-03：主档由 480 加到 560 后，这里补两档阶梯 ——
     1150~1050 用 440px（此时左表 1050-48-440-14=548 > 自然宽 498 ✓），
     ≤1050 仍回落到 340px。断点都按「左表自然宽 498」倒推，不会再挤出横向滚动条。 */
  @media (max-width:1150px){{
    .s2r{{flex:0 0 440px}}
    /* 2026-11-03：窄卡（440px）配高表（~460px）时，拉伸会把画布拉成
       上下各 100px 的空白（画布比例 1.9，实际只用到一半高度）。
       这一段放弃「等高拉伸」，让年度卡按自身内容高度收住，图跟着宽度走。 */
    .split2{{align-items:flex-start}}
    .s2r .ytdchart{{flex:0 0 auto}}
    .ytdbody{{flex:0 0 auto}}
  }}
  @media (max-width:999px){{
    .s2r{{flex:0 0 340px}}
  }}
  /* ===== 并排断点 760px（2026-10-25 修）=====
     ⚠️ 原来断点是 1320px，导致「内嵌预览面板 / 未最大化窗口」等实际渲染宽度
     <1320 的环境一律退化成上下堆叠 —— 用户看到的正是堆叠而非并排。
     现降到 760：≥761 一律并排（左栏 flex:1 自动占剩余宽度；排名表放不下时由
     .rtblwrap2 内部横向滚动兜底，绝不撑破页面）；≤760（手机/极窄）才堆叠。 */
  @media (max-width:760px){{
    .split2{{flex-direction:column}}
    .s2r{{flex:0 0 auto}}
    .s2r .ytdchart{{flex:0 0 auto;overflow:visible}}
    .ytdchart{{flex:0 0 auto;overflow:visible}}
    /* 堆叠后容器变全宽，svg width:100% 会把图等比放大到极高 → 按高度上限缩放并居中 */
    .ytdbody{{flex:0 0 auto;min-height:150px;display:block}}
    .ytdbody svg{{width:auto;max-width:100%;height:auto;max-height:330px;margin:0 auto}}
  }}
  @media (max-width:1100px){{
    .split{{flex-direction:column}}
    .split .l,.split .r{{flex:1 1 auto;align-self:stretch}}
    .rwrap{{flex-direction:column}}
  }}
  /* 窄屏：定宽列会把内容挤爆 → 退回 auto 布局，让内容自己决定宽度 */
  @media (max-width:900px){{
    .gsec table.gtbl{{table-layout:auto}}
    .gsec table.gtbl th:nth-child(1),
    .gsec table.gtbl th:nth-child(2),
    .gsec table.gtbl th:nth-child(3){{width:auto}}
    .ghead{{gap:6px}}
    .gdate{{margin-left:0;width:100%;text-align:left;font-size:11.5px}}

  }}

  /* ===== 手机竖屏（≤640px）排名表瘦身（2026-10-25）=====
     问题：9 列在 375px 宽下每列仅约 41px，字小如蚂蚁；
           且「切换至今」的持仓信息只写在 title 里，触屏无 hover 完全看不到。
     方案：① 代码并入名称列（名称在上、代码灰色小字在下）
           ② 隐藏 现价 / MA20 —— 乖离 = P/MA20−1，已完整包含这两列的信息
           ③ 条带内 nowrap 改 normal，避免长文本撑出横向滚动
     结果：8 列 → 5 列（2026-10-31 删掉「切换至今」列后），375px 下无需左右拖动。 */
  .code-sub,.since-sub{{display:none}}
  @media (max-width:640px){{
    table.rtbl{{font-size:11.5px}}
    /* 2026-10-30：6 列在 390px 下仍差 34px → 名称允许折行、单元格左右内边距收窄，
       让「今日涨跌」不再被裁掉（原来要靠左右滑动才看得到最后一列）。 */
    table.rtbl th,table.rtbl td{{padding:5px 3px}}
    table.rtbl .c-nm{{white-space:normal;line-height:1.25;max-width:118px}}
    table.rtbl .c-code,table.rtbl .c-px,table.rtbl .c-ma20{{display:none}}
    table.rtbl .c-nm .code-sub{{display:block;font-size:10px;color:#98a1ad;
      font-weight:400;line-height:1.2;margin-top:1px}}
    table.rtbl .c-since .since-sub{{display:block;font-size:10px;color:#8b93a1;
      font-weight:400;line-height:1.2;margin-top:1px}}
    /* 「👈 当前持仓」在窄屏只留箭头，避免撑宽名称列（行底色仍标记持仓） */
    table.rtbl .tag.nowheld .nwt{{display:none}}
    table.rtbl .tag.nowheld{{padding:0 3px;font-size:10px;margin-left:3px}}
    .hspan{{font-size:11px;padding:5px 8px;gap:2px 10px}}
    .hdetb .v,.hspan .v{{white-space:normal}}
    .cbwr .v{{white-space:normal}}
    .hdet>summary{{font-size:10.5px}}
    /* 今日操作明细表：手机上允许换行，避免长名称撑宽 */
    .gsec table.gtbl{{font-size:11.5px}}
    /* ===== 今日操作表 → 「一行一卡」（2026-10-30 手机端重排）=====
       问题：桌面端 table-layout:fixed + 104/296/214px 定宽列，390px 屏上被硬压
             ⇒「标的」一个字一行、标签竖排、依据只剩 1 字宽，整页横向溢出 194px。
       方案：拆掉表格语义，每行变一张独立卡片：
             ① 代码（灰小字）→ ② 标的（粗体 + 标签）→ ③ 今日动作 → ④ 依据（灰小字）
             条带行（MA200 偏离 / 512890 跟踪）不套卡片，保持块状自然换行。 */
    .gsec table.gtbl{{display:block;table-layout:auto;width:100%;
      border:none;background:transparent;box-shadow:none}}
    .gsec table.gtbl thead{{display:none}}
    .gsec table.gtbl tbody{{display:block}}
    .gsec table.gtbl tr{{display:block;background:#fff;border:1px solid #e2e5ea;
      border-radius:10px;padding:9px 11px;margin:0 0 8px}}
    .gsec table.gtbl tr:last-child{{margin-bottom:0}}
    .gsec table.gtbl td{{display:block;width:auto;border:none;padding:0;
      white-space:normal;text-align:left;min-width:0}}
    .gsec table.gtbl td.mono{{font-size:11.5px;color:#8b93a1;line-height:1.4}}
    .gsec table.gtbl td.nm2{{font-size:13.5px;font-weight:600;line-height:1.55;
      margin:1px 0 6px}}
    .gsec table.gtbl td.nm2 .tag{{font-size:10.5px;margin-left:4px;
      vertical-align:2px}}
    .gsec table.gtbl td:nth-child(3){{font-size:13px;margin-bottom:3px}}
    .gsec table.gtbl td.rs{{font-size:11.5px;color:#6c717f;line-height:1.65;
      min-width:0}}
    /* 条带行（colspan=4）不套卡片 */
    .gsec table.gtbl tr.defx,.gsec table.gtbl tr.tvx{{background:transparent;
      border:none;border-radius:0;padding:0;margin:-2px 0 8px}}
    .gsec table.gtbl tr.defx td,.gsec table.gtbl tr.tvx td{{padding:0}}
    details.defcol table.gtbl tr{{background:#f8fafc;border-color:#e6e9ef}}
    /* 防守位/策略二「触发条件表」：内联 190px+150px 定宽在 340px 屏上会把「说明」压成
       一字一行 → 取消定宽、退回自动布局（2026-11-02） */
    table.dgtbl{{width:100%;table-layout:auto;font-size:11.5px}}
    table.dgtbl th,table.dgtbl td{{padding:5px 4px}}
    table.dgtbl th[style]{{width:auto !important}}
    /* 底部留白：给固定定位的「刷新日报」按钮让位，避免压住最后一张卡片 */
    body{{padding:14px 12px 86px}}
    .wrap{{max-width:100%}}
  }}

  /* 净值曲线 SVG */
  .csvg{{display:block;width:100%;height:auto;min-width:560px;background:#fff;
    border:1px solid var(--bd);border-radius:10px;box-shadow:0 1px 3px rgba(16,24,40,.05)}}
  .csvg .cg{{font-size:10.5px;fill:#98a1ad;text-anchor:end;font-family:inherit}}
  .csvg .cx{{font-size:10.5px;fill:#98a1ad;text-anchor:middle;font-family:inherit}}
  .csvg .cz{{stroke:#b9c0ca;stroke-dasharray:5 4}}
  .csvg .ce{{font-size:11px;font-weight:700;font-family:inherit}}
  /* 持仓色带（2026-10-29）：与上方净值曲线共用时间轴，紧贴图底 */
  /* 手机端才显示的提示（如「左右滑动」） */
  .only-m{{display:none}}
  .only-d{{display:inline}}
  @media(max-width:640px){{.only-d{{display:none}}}}
  @media(max-width:640px){{.only-m{{display:inline}}}}
  /* 持仓色带（2026-10-30）：紧贴曲线下方、无边框背景；与曲线同宽同滚动容器 */
  .cband{{background:transparent;border:none;border-radius:0;box-shadow:none;
    margin:-4px 0 0}}
  .bandwrap .csvg{{min-width:560px;background:transparent;
    border:1px solid #e6e9ef;border-radius:8px;padding:2px 0}}
  .chip{{display:inline-flex;align-items:center;gap:5px;margin:0 12px 0 0;
    font-size:12px;color:#374151;white-space:nowrap}}
  .chip i{{display:inline-block;width:14px;height:3px;border-radius:2px}}
  /* chip 里的说明文字（不能用 <i>，那是色块） */
  /* 允许折行：320px 屏上「胜率 100%（5 笔已平仓，均 +14.28%）」整条 340px，
     继承 .chip 的 nowrap 会把页面撑宽（2026-11-02） */
  .chip .cnote{{font-style:normal;font-size:11px;color:#8b93a1;white-space:normal}}
  /* 「极端波动」提示（2026-11-03）：只在 60 日年化波动率 ≥ VOL_WARN 时出现。
     独立成块（不依赖操作表是否渲染 —— 无需动作日整张表会被砍掉）。
     琥珀色警示：醒目但不抢红色「买入」信号的位置。 */
  .volwarn{{margin:0 0 8px;font-size:12px;line-height:1.55;color:#8a4b08;
    background:#fffbeb;border-left:3px solid #f59e0b;border-radius:4px;
    padding:7px 10px;white-space:normal}}
  .volwarn .vnb{{color:#a16207;font-style:normal}}
  /* 操作表「依据」列里的紧凑版 */
  .volwarn2{{display:inline-block;margin-top:2px;font-size:11.5px;color:#b45309}}
  /* 阶梯表压缩：单位省略 %、小字、紧凑内边距 */
  table.lad{{font-size:11.5px}}
  table.lad th,table.lad td{{padding:4px 4px}}
  table.lad td.mono{{font-size:11.5px}}
  .tblwrap{{overflow-x:auto}}
</style></head><body><div class="wrap">
<div class="hero">
<div class="hero-main">
<h1>ETF 动横阶梯轮动报告</h1>
<div class="sub"><b>动横{window}</b> · 粘性带 <b>{sticky:.1f}pp</b> · 主选 <b>{len(ranked)}+{len([r for r in snap if r.role == 'defensive'])}</b> 只
 ｜ 生成 {now}</div>
{fresh_inline}
</div>
<div class="hero-amv" id="amvCard">
<div class="amv-hd"><span class="amv-ttl">活跃市值</span><span class="amv-tag" id="amvTag">连接中</span><span class="amv-src" id="amvSrc">zgnb.top</span></div>
<div class="amv-num"><span id="amvVal">--</span><small>亿</small><span class="amv-chg" id="amvChg"></span></div>
<div class="amv-ft" id="amvFoot">正在获取当日数据…</div>
</div>
</div>
{fresh_alert}

<section class="gsec">
<div class="ghead">
  <h2 class="gh2">🎯 今日操作<span class="gtip">按你当前持仓对号入座</span></h2>
  <span class="gdate">锚定日 <b>{pivot}</b> ｜ 数字随盘中波动，以<b>收盘价</b>为准</span>
</div>
{_combo_summary_html(recent, _guide_sub, defense_active)}
{_vol_warn_html}
{('<div class="note" style="margin-bottom:8px">' + guide_note + '</div>') if guide_note else ''}
{_sop_bar}
{_guide_table_html}
{_tv_card}
{_def_fold_html}
{_migrate_note_html(recent)}
</section>

<div class="lead">以下为主选池结论（第 ① ~ ④ 节，含 📌 实盘跟踪 / 🛡 防守位 / 📈 策略二 三个子块），备选观察池在报告末尾第 ⑤ 节、与主选池完全独立。
<details class="lgd"><summary>📖 表格字段与图例说明</summary>
<div class="lgdb"><span class="dimtxt">① 排名表按 <b>动横{window}</b> 降序；
<span style="color:{RED}">红</span>为涨、<span style="color:{GREEN}">绿</span>为跌；
「👈 当前持仓」标记模型口径今天应持的那只。
<span style="color:#98a1ad">（原「切换至今」列已于 2026-10-31 按用户要求删除 —— 它显示的是各标的
「最近一次被买入那一段」的历史收益，与当前持仓无关，容易被误读成实时盈亏。）</span></span></div>
</details></div>

<div class="split2">
<div class="s2l">
<div class="pcard">
<div class="sub"><b>电力MA60＋低吸专用B</b>　561700 收盘价须高于60日均线才可入选。今日{ {True:"符合",False:"已过滤",None:"资格未核实"}.get(_p3v.get("power_ok")) }。阶梯沿用今日资格。</div>
<h2 class="sph2">① 今日排名 · 主选池<span class="sphs">（按 动横{window} 降序）</span></h2>
{_saferow_html}
<div class="rtblwrap2">
<table class="rtbl"><thead><tr><th class="c-idx">#</th><th class="c-code">代码</th>
<th class="c-nm">名称</th><th class="c-m20">动横{window}</th><th class="c-dev">乖离</th>
<th class="c-px">现价</th><th class="c-chg">今日涨跌</th><th class="c-ma20">MA20</th></tr></thead><tbody>
{''.join(rank_rows)}
</tbody></table>
</div>
</div>
</div>
<div class="s2r">
{ytd_block}
</div>
</div>

{rr_block}

{_next_position_card(recent, pivot)}

{a40_card}

{_curve_block(recent.get("curve") if recent else "")}

{_health_html(((recent or {}).get("p3") or {}).get("metrics"))}

<h2>③ 动横阶梯全表 · 主选池（第 n 列 = 冻结价格下未来第 {window}-n 个交易日的动横{window}）</h2>
<div class="tblwrap"><table class="lad"><thead><tr><th>代码</th><th>名称</th>
{''.join(f'<th>横{n}</th>' for n in cols)}
<th>现价</th><th>今日涨跌</th></tr></thead><tbody>
{''.join(lad_rows)}
</tbody></table></div>
<div class="sub" style="margin-top:8px">★ = 该列为头名（已含粘性带判定）。数值单位为 <b>%</b>（省略百分号），
保留 1 位小数。底色深浅表示幅度，<span style="color:{RED}">红</span>为涨、
<span style="color:{GREEN}">绿</span>为跌。阶梯值为「价格冻结」推演，非预测。</div>

{_mine_block_html(recent.get("mine") if recent else None)}



{def_guide_card}
{_ve2_card}

<h2>④ 数据体检 · 主选池</h2>
<div class="note">{info_txt}</div>
{watch_block}

<div class="foot">
口径: 动横(n)=P_t/P_(t-n)−1 ｜ 乖离=P_t/MA20−1 ｜ 阶梯=假设未来价格冻结、窗口向历史滑移 ｜
今日涨跌=P_t/P_(t-1)−1 ｜ 过热熔断: 乖离&gt;{overheat_dev:.0f}% 或 领先&gt;{overheat_lead:.0f}pp<br>
防守位 = 512040 价值ETF富国（原 512880 证券ETF国泰，2026-09-24 替换）｜ 防守期叠加价值引擎:
收盘 &lt; MA200×0.97 买入持有、&gt; MA200×1.06 卖出、中间区间维持上一状态；未触发买入条件时转持 {CASH_PROXY} 国债。
<br>{adj_note}<br>
本报告仅供研究参考，不构成个人投资建议。
</div>
</div></body></html>"""


# ---------------------------------------------------------------- main
def _fmt_factors(res):
    """把 fetch_online 返回的复权因子格式化为报告用的提示串（全为 1 时返回空串）。"""
    try:
        f = res.get("factors") or {}
        ev = {c: v for c, v in f.items() if abs(v - 1.0) > 1e-6}
        return ", ".join(f"{c} F={v:.4f}" for c, v in sorted(ev.items())) if ev else ""
    except Exception:                                # noqa: BLE001
        return ""


# 手机端「一键刷新」浮窗：点击触发 GitHub Actions 工作流重算日报。
# 关键安全设计：GitHub Token 仅由用户在本机浏览器 localStorage 保存，
# 不进入仓库源码、不发送给任何第三方，只发往 api.github.com。
# 注意：report 主体是一个 f-string（其中 { } 会被当格式字段），本常量必须是
# 普通字符串（非 f-string），并在写文件时用 .replace 注入到 </body> 前，
# 以避免 JS 里的 { }（如 JSON.stringify({ref:...})）被 f-string 误解析。
# === 顶部「活跃市值」实时卡（2026-11-23）===
# 数据通道：前端只读同目录 amv_live.json（由取数脚本/CI 定时写入），
# 不直连第三方站 —— zgnb.top 全站 API 有登录墙且 CSP connect-src 'self'，
# 浏览器跨域直连必然失败；把 token 写进公开页面更是不可接受。
# 一切异常（网络/HTTP/JSON/字段缺失/数值异常/数据过期）都在卡片内显式提示。
# ★ 2026-11-23：按用户要求去掉前端 setInterval / visibilitychange 自动刷新 ——
#   只在「首次打开页面」「手动 F5/刷新页面」「点失败卡片的重试」「点🔄刷新日报触发整页 reload」时取数，
#   数值与百分比始终由同一次 load() 一起写入，不再出现无人操作时的数据跳动。
# ⚠️ 同样必须是普通字符串：JS 里的 { } 在 f-string 中会被当格式字段。
AMV_LIVE_WIDGET = """
<style>
/* === 顶部活跃市值卡：蓝底玻璃拟态，与 hero 同源 === */
.hero{display:flex;align-items:center;justify-content:space-between;gap:18px}
.hero-main{flex:1 1 auto;min-width:0}
.hero-amv{flex:0 0 470px;min-width:0;box-sizing:border-box;
  border:1px solid rgba(255,255,255,.26);border-radius:12px;
  background:rgba(255,255,255,.10);padding:10px 15px;color:#fff;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.12)}
.amv-hd{display:flex;align-items:center;gap:8px;font-size:11.5px;line-height:1.4}
.amv-ttl{font-weight:700;letter-spacing:.5px;white-space:nowrap}
.amv-tag{font-size:10px;padding:1px 7px;border-radius:8px;white-space:nowrap;
  background:rgba(255,255,255,.17);color:rgba(255,255,255,.9)}
.amv-tag.is-long{background:rgba(255,120,100,.30);color:#fff}
.amv-tag.is-short{background:rgba(120,235,175,.24);color:#fff}
.amv-tag.is-err{background:rgba(255,205,90,.24);color:#ffe4a3}
.amv-src{margin-left:auto;color:rgba(255,255,255,.60);font-size:10px;white-space:nowrap}
/* 2026-11-26 用户拍板：主数值「数字+亿」不再显示，只保留涨跌幅并放大为主视觉 */
.amv-num{margin-top:0;font-size:42px;font-weight:800;line-height:1.12;
  font-variant-numeric:tabular-nums;letter-spacing:.5px}
.amv-num #amvVal,.amv-num small{display:none!important}
.amv-chg{display:inline-flex;align-items:baseline;gap:2px;margin-left:0;
  font-size:42px;font-weight:800;white-space:nowrap;vertical-align:0}
.amv-chg .amv-pctnum{font-variant-numeric:tabular-nums}
.amv-chg .amv-pctsym{line-height:1;font-size:.62em;font-weight:700;
  margin-left:2px;opacity:.92}
.amv-chg.up{color:#ffcdbf}      /* 中国习惯：涨=红 */
.amv-chg.down{color:#b9f0d0}    /* 跌=绿 */
.amv-ft{margin-top:2px;font-size:10.5px;color:rgba(255,255,255,.74);
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.amv-ft.warn{color:#ffe08a}
.amv-retry{pointer-events:auto;cursor:pointer;text-decoration:underline;
  text-underline-offset:2px;margin-left:6px}
@media(max-width:760px){
  .hero{flex-direction:column;align-items:stretch;gap:13px}
  .hero-amv{flex:1 1 auto;width:100%}
}
</style>
<script>
(function(){
  var card=document.getElementById('amvCard');
  if(!card) return;
  var TAG=document.getElementById('amvTag'), VAL=document.getElementById('amvVal'),
      CHG=document.getElementById('amvChg'), FOOT=document.getElementById('amvFoot'),
      SRC=document.getElementById('amvSrc');
  var DATA_URL='amv_live.json', busy=false;   // 2026-11-23：去掉定时自动刷新，仅手动触发

  function fmt(n){
    try{ return Number(n).toLocaleString('zh-CN',{minimumFractionDigits:1,maximumFractionDigits:1}); }
    catch(e){ return String(n); }
  }
  function fail(msg){
    TAG.textContent='数据异常'; TAG.className='amv-tag is-err';
    VAL.innerHTML='--'; CHG.textContent='';
    FOOT.className='amv-ft warn';
    FOOT.innerHTML=msg+' <span class="amv-retry" id="amvRetry">重试</span>';
    var rb=document.getElementById('amvRetry');
    if(rb) rb.addEventListener('click',function(){ load(); });
  }
  async function load(){
    if(busy) return; busy=true;
    var ctrl=(typeof AbortController!=='undefined')?new AbortController():null;
    var to=setTimeout(function(){ if(ctrl) ctrl.abort(); },9000);
    try{
      var opt={cache:'no-store'}; if(ctrl) opt.signal=ctrl.signal;
      var res=await fetch(DATA_URL+'?t='+Date.now(),opt);
      if(!res.ok) throw new Error('HTTP '+res.status);
      var j=await res.json();
      if(!j || typeof j!=='object') throw new Error('数据为空');
      if(j.ok===false) throw new Error(j.error||'数据源不可用');
      var v=Number(j.value);
      if(!isFinite(v) || v<=0) throw new Error('活跃市值数值异常');
      var chg=(j.change_pct===null||j.change_pct===undefined)?null:Number(j.change_pct);
      if(chg!==null && !isFinite(chg)) throw new Error('涨跌幅格式异常');

      VAL.innerHTML=fmt(v);
      if(chg===null){ CHG.textContent=''; }
      else{
        // 2026-11-23：数值小、% 符号大（强调单位），基线对齐
        CHG.innerHTML='<span class="amv-pctnum">'+(chg>0?'+':'')+chg.toFixed(2)+'</span>'+
                      '<span class="amv-pctsym">%</span>';
        CHG.className='amv-chg '+(chg>0?'up':(chg<0?'down':''));
      }
      var st=String(j.state||'');
      TAG.textContent=st||'已更新';
      TAG.className='amv-tag'+(st.indexOf('多')>=0?' is-long':(st.indexOf('空')>=0?' is-short':''));

      var d=String(j.trade_date||''), u=String(j.updated_at||'');
      SRC.textContent=j.source?String(j.source):'zgnb.top';
      var warn='';
      if(d){
        // 数据日期超过 5 个自然日 ⇒ 明确提示可能过期（交易日/节假日会正常滞后）
        var days=(Date.now()-new Date(d+'T00:00:00+08:00').getTime())/86400000;
        if(days>5) warn='⚠ 数据可能过期 · ';
      }
      FOOT.className='amv-ft'+(warn?' warn':'');
      FOOT.textContent=warn+'数据日 '+(d||'--')+' · 更新 '+(u||'--')+' · 刷新页面更新';
    }catch(e){
      var m=(e && e.name==='AbortError')?'请求超时':((e && e.message)?e.message:'未知错误');
      fail('读取失败：'+m);
    }finally{
      clearTimeout(to); busy=false;
    }
  }
  load();   // 仅此一次：打开页面/刷新页面时取数。不再 setInterval，也不监听 visibilitychange。
})();
</script>
"""

# PWA：注册 Service Worker（注入到 </body> 前）。
# ⚠️ 用普通字符串、不用 f-string —— JS 的花括号在 f-string 里要写成双括号，极易出错。
# sw.js 是 network-first：保证「添加到主屏幕」后每天看到的是最新持仓，不是首次缓存。
PWA_TAIL = """
<script>
if ('serviceWorker' in navigator) {
  window.addEventListener('load', function () {
    navigator.serviceWorker.register('sw.js').catch(function () {});
  });
}
</script>
"""

REFRESH_WIDGET = """
<style>
#rfFab{position:fixed;right:14px;bottom:14px;z-index:9999;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif}
#rfBtn{background:#3d57e5;color:#fff;border:none;border-radius:24px;padding:12px 18px;font-size:15px;font-weight:600;box-shadow:0 4px 14px rgba(61,87,229,.45);cursor:pointer}
/* 手机端（2026-10-30）：收成 46px 圆形图标，尽量少压正文（文字用 CSS 隐藏、图标用 ::before 补） */
@media(max-width:640px){#rfFab{right:12px;bottom:12px}
#rfBtn{width:46px;height:46px;padding:0;border-radius:50%;font-size:0;
box-shadow:0 3px 10px rgba(61,87,229,.38)}
#rfBtn::before{content:"🔄";font-size:19px;line-height:1}}
#rfPanel{display:none;position:fixed;right:14px;bottom:66px;z-index:9999;width:min(88vw,320px);background:#fff;border:1px solid #e2e5ea;border-radius:12px;padding:14px;box-shadow:0 8px 28px rgba(0,0,0,.18);font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;font-size:13px;color:#202020;box-sizing:border-box}
#rfPanel h4{margin:0 0 8px;font-size:14px;color:#3d57e5}
#rfPanel p{margin:0 0 8px;line-height:1.5;color:#42474f}
#rfToken{width:100%;box-sizing:border-box;padding:8px;border:1px solid #e2e5ea;border-radius:8px;font-size:13px;margin-bottom:8px}
#rfPanel button{background:#3d57e5;color:#fff;border:none;border-radius:8px;padding:8px 12px;font-size:13px;font-weight:600;cursor:pointer;margin:0 6px 0 0}
#rfPanel a{color:#3d57e5}
#rfPanel{max-height:78vh;overflow:auto}
#rfQuick:not(:empty){font-variant-numeric:tabular-nums;background:#ecf5f5;border-radius:8px;padding:8px;line-height:1.65;margin:6px 0}
#rfQuick div:first-child,#rfQuick div:nth-child(3){font-weight:700}
#rfPanel button:disabled{opacity:.6}
#rfStatus{margin-top:8px;line-height:1.5;color:#42474f}
#rfGen{margin:0 0 8px;color:#6c717f;font-size:12px}
</style>
<div id="rfFab"><button id="rfBtn" onclick="rfToggle()">🔄 刷新日报</button></div>
<div id="rfPanel">
  <h4>一键刷新（触发云端重算）</h4>
  <div id="rfGen">本页生成于：__RF_GEN__</div>
  <p>首次使用粘贴一次 <b>GitHub Token</b>（仅需 repo 权限）。<b>仅存你本机浏览器</b>，不进仓库、不发给任何第三方，只发往 api.github.com。</p>
  <input id="rfToken" type="password" placeholder="ghp_... 或 github_pat_..." />
  <button onclick="rfSaveRun()">保存并刷新</button>
  <button onclick="rfRun()">直接刷新</button>
  <div id="rfStatus" role="status"></div>
  <div id="rfQuick" aria-live="polite"></div>
  <a href="https://github.com/w972241768-coder/etf-daily/actions/workflows/daily.yml" target="_blank" rel="noopener">查看运行记录</a>
</div>
<script>
(function(){
  var REPO="w972241768-coder/etf-daily", WF="daily.yml", REF="main";
  function el(id){return document.getElementById(id);}
  var st=el("rfStatus"), quick=el("rfQuick"), busy=false;
  const api="https://api.github.com/repos/"+REPO+"/";
  const url="https://github.com/"+REPO+"/actions/workflows/"+WF;
  window.rfToggle=function(){
    const p=el("rfPanel");
    p.style.display=getComputedStyle(p).display==="none"?"block":"none";
  };
  function saved(){try{return localStorage.getItem("rfGhToken")||"";}catch(e){return "";}}
  el("rfToken").value=saved();
  function lock(active){
    busy=active;
    el("rfPanel").querySelectorAll("button").forEach(b=>b.disabled=active);
  }
  function result(d){
    quick.replaceChildren();
    function line(msg){
      const div=document.createElement("div");
      div.textContent=msg;
      quick.appendChild(div);
    }
    if(d.blocked){line(d.message);return;}
    line(d.day+" · "+d.mode+" · 本次刷新");
    if(!d.targets||!d.history){line("四版数据未通过核验，请等待整页更新。");return;}
    line("目标 / 历史净值 / 最大回撤");
    for(const k of ["BASE","N1","M1","A40"]){
      const c=d.targets[k]==="CASH"?d.proxy:d.targets[k], h=d.history[k];
      line((k==="BASE"?"正式版":k)+"  "+c+" "+(d.names[c]||(c===d.proxy?"国债ETF":""))+" · "+h.nav.toFixed(2)+"倍 / "+(h.dd*100).toFixed(2)+"%");
    }
    line("仅上方为本次结果，原页面待发布。");
  }
  async function get(path,tok,raw=false){
    const headers=tok?{Authorization:"Bearer "+tok,Accept:raw?"application/vnd.github.raw+json":"application/vnd.github+json"}:{};
    const r=await fetch(path,{cache:"no-store",headers,signal:AbortSignal.timeout(7000)});
    if(!r.ok)throw Error(r.status);
    return r.json();
  }
  async function run(){
    if(busy)return;
    const tok=el("rfToken").value.trim()||saved();
    if(!tok){st.textContent="请先粘贴 GitHub Token。";return;}
    const id=Array.from(crypto.getRandomValues(new Uint32Array(4)),x=>x.toString(16).padStart(8,"0")).join("");
    const t0=Date.now();
    lock(true);quick.replaceChildren();
    let phase="正在触发",finished=false,shown=false,published=false;
    const time=()=>Math.floor((Date.now()-t0)/1000);
    const display=()=>st.textContent=phase+" · "+time()+" 秒";
    display();
    const tick=setInterval(display,1000);
    try{
      const r=await fetch(api+"actions/workflows/"+WF+"/dispatches",{
        method:"POST",headers:{Authorization:"Bearer "+tok,Accept:"application/vnd.github+json","Content-Type":"application/json"},
        body:JSON.stringify({ref:REF,inputs:{refresh_id:id}}),signal:AbortSignal.timeout(15000)
      });
      if(!r.ok){phase="触发失败 HTTP "+r.status+"，请检查权限或任务配置";return;}
      phase="已触发，等待云端启动";
      let job=null,count=0;
      async function status(){
        if(shown)return;
        if(!job){
          const data=await get(api+"actions/workflows/"+WF+"/runs?branch=main&event=workflow_dispatch&per_page=10",tok);
          const found=data.workflow_runs.find(x=>x.display_title==="日报 "+id);
          if(!found)return;
          job=found.id;
        }
        const j=(await get(api+"actions/runs/"+job+"/jobs",tok)).jobs[0];
        if(!j||shown)return;
        const step=j.steps?.find(x=>x.status==="in_progress");
        if(j.conclusion&&j.conclusion!=="success"&&!j.steps?.some(x=>x.name.startsWith("提交并推送")&&x.conclusion==="success")){
          phase="任务未完成，请查看运行记录";finished=true;
        }else phase=step?step.name:j.status==="completed"?"等待仓库同步":"云端运行中";
      }
      while(!finished&&time()<240){
        const pending=[];
        if(!shown&&count%3===0)pending.push(status().catch(()=>{}));
        if(!shown&&time()>=12)pending.push(get(api+"contents/docs/refresh.json?ref=main",tok,true).then(d=>{
          if(d.id!==id)return;
          result(d);shown=true;phase="结果已到，等待整页发布";
        }).catch(()=>{}));
        if(time()>=18)pending.push(get("refresh.json?t="+Date.now()).then(d=>{
          if(d.id!==id)return;
          if(!shown)result(d);
          published=true;finished=true;phase="发布完成，正在打开新日报";
        }).catch(()=>{}));
        await Promise.all(pending);
        if(!finished)await new Promise(resolve=>setTimeout(resolve,3000));
        count++;
      }
      if(!finished)phase=shown?"结果已到，整页发布仍在等待":"等待超时，请查看运行记录";
    }catch(e){phase="网络异常，请先查看运行记录，避免重复触发";}
    finally{
      clearInterval(tick);display();
      if(published){
        const u=new URL(location.href);u.searchParams.set("v",id);location.replace(u.href);
      }else lock(false);
    }
  }
  window.rfRun=run;
  window.rfSaveRun=function(){
    try{localStorage.setItem("rfGhToken",el("rfToken").value.trim());}
    catch(e){st.textContent="无法保存，请选择直接刷新";return;}
    run();
  };

})();
</script>
"""


def main():
    ap = argparse.ArgumentParser(description="ETF 动横阶梯轮动 · 一键报告（在线前复权，可回退本地）")
    ap.add_argument("--pool", default=None, help="标的池 CSV (code,name,role)")
    ap.add_argument("--tdx-root", default=None, help="通达信安装根目录 (含 vipdoc)")
    ap.add_argument("--csv", default=None, help="改用长表 CSV (绕过本地通达信)")
    ap.add_argument("--date", default=None, help="锚定日 YYYY-MM-DD, 默认取共有最新交易日")
    ap.add_argument("--window", type=int, default=20)
    ap.add_argument("--defensive", default=None, help="防守标的(逗号分隔); 默认取池内 role=defensive")
    ap.add_argument("--overheat-dev", type=float, default=12.0)
    ap.add_argument("--overheat-lead", type=float, default=15.0)
    ap.add_argument("--sticky-lead", type=float, default=1.0)
    ap.add_argument("--recent-n", type=int, default=3,
                    help="「近期换仓复盘」显示最近 N 次建议换仓 (默认 3)")
    ap.add_argument("--recent-cost", type=float, default=0.0002,
                    help="复盘每次换仓按双边计的成本（默认 0.0002 = 双边万2 = 单边万1，"
                         "与引擎 CLI / 全部研究口径一致；旧默认 0.002 会让页面数字比生产低 41%%）")
    ap.add_argument("--recent-slip-bp", type=float, default=3.84,
                    help="披露用滑点(bp，单边额外)，默认 3.84 ⇒ 单边合计 4.84bp（万1+半跳）。"
                         "只影响披露行与净值，不改变任何换仓决策；设 0 关闭该行")
    ap.add_argument("--no-recent", action="store_true",
                    help="跳过「近期换仓复盘」板块（长历史 CSV 缺失时可用）")
    ap.add_argument("--out", default=None, help="HTML 输出路径")
    ap.add_argument("--dump-csv", default=None,
                    help="把本次读取的长表(date,code,close,name,role)另存为 CSV")
    ap.add_argument("--no-open", action="store_true", help="不自动打开 HTML (后台必加)")
    ap.add_argument("--no-synth", action="store_true",
                    help="跳过策略二的「合成信号参考」并列展示（默认开启；仅展示，不改决策）")
    ap.add_argument("--offline", action="store_true",
                    help="强制离线: 只读本地通达信不复权数据（默认为在线前复权，"
                         "断网/限流时自动回退本地，不会中断）")
    ap.add_argument("--live", action="store_true",
                    help="（已废弃，保留兼容）默认即在线模式，自动支持盘中实时；"
                         "失败自动回退本地离线数据，不会中断")
    ap.add_argument("--feishu", action="store_true", help="额外投递飞书单聊")
    ap.add_argument("--a40-output", default=None,
                    help="收盘时另存 A40 对比及前瞻记录的目录")
    ap.add_argument("--state-out", default=None,
                    help="同时输出状态快照 JSON（供「仅换仓/触发日提醒」比对用）")
    a = ap.parse_args()
    from report_guard import blocked, fetch_checked, record_preview, check_panel, Unverified
    from pathlib import Path
    def now_cst():
        return datetime.now(timezone(timedelta(hours=8)))

    def pause(reason):
        if not (a.out and a.state_out and os.getenv("ETF_REFRESH_ID")):
            raise SystemExit(f"本次停止生成，保留原报告。{reason}")
        blocked(a.out, a.state_out, reason, os.environ["ETF_REFRESH_ID"], now_cst())

    guarded = not (a.csv or a.offline or a.date)
    phase, required = None, None
    if os.getenv("GITHUB_ACTIONS") == "true" and a.state_out and (not guarded or a.no_recent):
        raise SystemExit("离线及指定日期复算不可发布正式状态")
    # A40 仅用于观察卡，不进入正式持仓和通知。
    a40_error = ""
    if (os.getenv("GITHUB_ACTIONS") == "true"
            and os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and os.path.normpath(a.state_out or "") == os.path.join("docs", "state.json")):
        if a.a40_output is None:
            a.a40_output = os.path.join("docs", "research", "a40")
        try:
            from a40_observation import run_regressions
            run_regressions()
        except Exception as exc:
            print(f"::warning::A40 回归检查失败，本次暂停影子记录: {exc}", file=sys.stderr)
            a.a40_output = None
            a40_error = "A40 回归检查未通过，暂停比较"

    pool_path = a.pool or (DEFAULT_POOL if os.path.exists(DEFAULT_POOL) else None)
    info = []
    info_by_code = {}
    live_on, live_txt, live_err = False, "", ""
    complete_close = None
    preview_day = None
    adj_note = ("数据为通达信本地 vipdoc 不复权价；ETF 分红日会有约 0.6~0.8pp 的假跳空，"
                "拆分日（如 588170 于 2026-07-06 每 1 拆 3）更会产生高达 90+pp 的虚假动横跳变 —— "
                "⚠ 请恢复联网后用在线前复权数据重跑。")
    index_jobs = {}
    sh_job = synth_job = None
    if a.csv:
        df = core.load_panel(a.csv)
        source = f"CSV {os.path.basename(a.csv)}"
        if not a.defensive:
            raise SystemExit("--csv 模式请显式指定 --defensive")
        defensive = set(x for x in a.defensive.split(",") if x)
        info.append(f"[SRC] 长表 CSV: {a.csv}")
        adj_note = "数据为长表 CSV，复权口径以该文件本身为准。"
        if a.live:
            info.append("[LIVE] --csv 模式不支持在线取数（请用默认池模式），已忽略")
    else:
        if not pool_path or not os.path.exists(pool_path):
            raise SystemExit(f"找不到标的池文件: {pool_path}")
        pool = load_pool(pool_path)
        if a.defensive:
            defensive = set(x for x in a.defensive.split(",") if x)
        else:
            defensive = {c for c, _, r in pool if r == "defensive"}
        _def_codes = {c for c, _n, r in pool if r == "defensive"}
        n_watch = sum(1 for _c, _n, r in pool if r == "watch")

        df = None
        source = None
        # ---------- 默认：在线（新浪不复权 × 前复权因子校正，免费无密钥，支持盘中实时） ----------
        if a.live:
            info.append("[LIVE] --live 已废弃（默认即在线模式，自动支持盘中实时），本次按在线模式运行")
        if not a.offline:
            try:
                import online_data as od
                # Only prefetch independent reference feeds. Trading inputs still
                # run synchronously through the original fetch/validation path.
                from concurrent.futures import ThreadPoolExecutor
                from time import perf_counter
                def timed(label, fn, *args, **kwargs):
                    t = perf_counter()
                    try:
                        return fn(*args, **kwargs)
                    finally:
                        print(f"[timing] {label} {perf_counter()-t:.2f}s", flush=True)
                refs = ThreadPoolExecutor(max_workers=3)
                try:
                    sh_job = refs.submit(timed, "Shanghai", od.fetch_sina_kline_sh000001, datalen=90)
                    for code in defensive:
                        if code in IDX_OF_DEF:
                            index_jobs[code] = refs.submit(timed, "index", od.fetch_csindex_daily,
                                                          IDX_OF_DEF[code][0], beg="2019-01-01")
                    if not a.no_synth:
                        synth_job = refs.submit(timed, "reference", build_synth_med_signal)
                finally:
                    refs.shutdown(wait=False)
                def fetch():
                    return timed("ETF", od.fetch_online, [c for c, _n, _r in pool],
                                 cache_tag=(a.date or None))
                if guarded:
                    import recent_rotations as rr_mod
                    main_pool = [c for c, _, role in pool if not role]
                    required = set(main_pool) | defensive | {CASH_PROXY}
                    if (len(main_pool) != 9 or len(required) != 11 or defensive != {"512040"}
                            or {c for c, _, role in pool if role == "cash"} != {CASH_PROXY}
                            or len({c for c, _, _ in pool}) != len(pool)):
                        return pause("正式池配置不完整")
                    hist_path, _ = rr_mod.find_adj_csv()
                    hist = bl.read_panel(hist_path)

                    def preflight(frame, day):
                        joined, _ = rr_mod._extend_panel(hist, frame, day)
                        check_panel(joined, required, hist.index.max(), day)

                    res = fetch_checked(fetch, pool, now_cst, a.window, preflight)
                    phase = res["phase"]
                else:
                    res = fetch()
                if res["df"] is not None:
                    codes_ok = set(res["df"]["code"].unique())
                    meta = pd.DataFrame(
                        [(c, n, r) for c, n, r in pool],
                        columns=["code", "name", "role"])
                    df = res["df"].merge(meta, on="code", how="left")
                    df = df[["date", "code", "close", "name", "role"]]
                    source = res["src"]
                    live_on = True
                    if res["live"]:
                        preview_day = str(res["lastdate"])[:10]
                        live_txt = (
                            f"⚡ <b>盘中实时数据</b>（未收盘）　数据源 <b>{source}</b>"
                            f"　｜　最后一根 = <b>{res['lastdate']}</b> 盘中快照"
                            f"　｜　成功 {res['ok']} 只"
                            f"。⚠ <b>价格为盘中快照、非收盘价</b>，动横与信号会随盘中波动；"
                            f"收盘后请再跑一次以收盘价复算。")
                    else:
                        complete_close = str(res["lastdate"])[:10]
                        live_txt = (
                            f"✓ <b>在线前复权数据</b>　数据源 <b>{source}</b>"
                            f"　｜　数据截至 <b>{res['lastdate']}</b>（已收盘/非交易时段）"
                            f"　｜　成功 {res['ok']} 只。复权校验详见数据体检。"
                            + (f"　｜　近期事件校正: {_adj_ev}" if (_adj_ev := _fmt_factors(res)) else ""))
                    if res.get("skipped"):
                        live_txt += "　｜　⚠ 观察池已跳过 " + html.escape("、".join(res["skipped"]))
                    if res.get("adj_end"):
                        live_txt += "　｜　复权基准 " + html.escape(str(res["adj_end"]))
                    info.extend(res["info"])
                    _sub = res["df"].groupby("code")
                    for c, n, r in pool:
                        if c not in codes_ok:
                            info_by_code[c] = f"[FAIL] {c} {n}: 在线取数失败"
                            continue
                        g = _sub.get_group(c).sort_values("date")
                        info_by_code[c] = (f"[OK] {c} {n}: {len(g)} 根, "
                                           f"最新 {g['date'].max():%Y-%m-%d} "
                                           f"收 {g['close'].iloc[-1]:.3f} (前复权)")
                    info.insert(0, f"[SRC] {source} ｜ 池: {os.path.basename(pool_path)} "
                                   f"({len(pool)} 只 = 主选池 {len(pool) - n_watch} 只 + "
                                   f"备选观察池 {n_watch} 只)")
                    adj_note = "在线日线按长历史共同日对齐，基准日后的分红与拆分校验情况见数据体检。"
                else:
                    why = f"在线取数不完整（{res['ok']}）"
                    info.append(f"[ONLINE] {why} → 回退本地通达信（不复权）")
                    live_err = f"在线前复权取数不完整（{res['ok']}）→ 已回退本地通达信不复权数据"
            except Exception as e:                     # noqa: BLE001
                if guarded:
                    print(f"[ONLINE] {type(e).__name__}: {e}", file=sys.stderr)
                    return pause(str(e) if isinstance(e, Unverified) else "行情校验异常，请检查运行记录")
                info.append(f"[ONLINE] 在线取数异常（{type(e).__name__}: {e}）"
                            f" → 回退本地通达信（不复权）")
                live_err = f"在线取数异常（{type(e).__name__}: {e}）→ 已回退本地通达信不复权数据"

        # ---------- 回退：本地通达信（不复权） ----------
        if df is None:
            tdx_root = find_tdx_root(a.tdx_root)
            if not tdx_root:
                # 云端 / 无通达信环境兜底：直接用仓库已提交的长表 CSV（前复权口径），
                # 避免 workflow 因找不到 TDX 根目录而崩溃退出。
                # 数据为最近一次本地推送的快照，可能不是最新交易日（页面会明确标注）。
                csv_fb = os.path.join(HERE, "tdx_adj_long_2019_2026.csv")
                if os.path.exists(csv_fb):
                    df = core.load_panel(csv_fb)
                    source = (f"仓库历史CSV {os.path.basename(csv_fb)}"
                              "（在线/通达信均不可用时的兜底，口径为前复权）")
                    info.insert(0, f"[SRC] ⚠ {source}（在线前复权失败后的兜底，"
                                   f"数据可能滞后于最新交易日）"
                                   f" ｜ 池: {os.path.basename(pool_path)} "
                                   f"({len(pool)} 只 = 主选池 {len(pool) - n_watch} 只 + "
                                   f"备选观察池 {n_watch} 只)")
                    live_err = ("在线与本地通达信均不可用，已回退到仓库历史数据"
                                "(可能滞后于最新交易日)")
                else:
                    raise SystemExit("在线取数失败且找不到通达信根目录(含 vipdoc)。"
                                     "请用 --tdx-root 指定，或检查网络后重试。")
            else:
                # 防守位需要 MA200 价值引擎, 必须多取历史; 其余标的 window+8 根够算动横即可。
                want_def = max(a.window + 8, 260)      # 260 = 200(MA) + 60 余量
                df, _info2, info_by_code = build_panel_from_tdx(
                    pool, tdx_root, want=a.window + 8,
                    want_by_code={c: want_def for c in _def_codes})
                info.extend(_info2)
                source = f"本地通达信 {tdx_root}/vipdoc (不复权)"
                info.insert(0, f"[SRC] ⚠ {source}（在线前复权失败后的回退，口径为不复权）"
                               f" ｜ 池: {os.path.basename(pool_path)} "
                               f"({len(pool)} 只 = 主选池 {len(pool) - n_watch} 只 + "
                               f"备选观察池 {n_watch} 只)")

    if df.empty:
        raise SystemExit("没有任何可用数据, 无法生成报告。")

    if a.dump_csv:
        dump = df.sort_values(["code", "date"]).copy()
        dump["date"] = dump["date"].dt.strftime("%Y-%m-%d")
        dump = dump[dump["date"] <= (a.date or df["date"].max().strftime("%Y-%m-%d"))]
        dump.to_csv(a.dump_csv, index=False, encoding="utf-8-sig")
        print(f"长表已导出: {a.dump_csv} ({len(dump)} 行)")

    # 锚定日: 默认 = 所有标的都能取到的「共有最新交易日」
    if a.date:
        pivot = a.date
    else:
        anchor = df[df.code.isin(required)] if required else df
        last = anchor.groupby("code")["date"].max()
        pivot = last.min().strftime("%Y-%m-%d")
        if last.max() != last.min():
            info.append(f"[ANCHOR] 各标的最新日不一致(最新 {last.max():%Y-%m-%d}), "
                        f"取共有最新日 {pivot} 以保证同窗口可比")

    W = a.window
    is_stale, fresh_txt = data_freshness(pivot)
    snap = core.build_snapshot(df, pivot, W, defensive)
    # ★ 主选池 / 备选观察池 分组（唯一入口 core.split_pools）
    ranked, defs, watched = core.split_pools(snap)
    if required and ({r.code for r in ranked} != set(main_pool) or len(ranked) != len(main_pool)):
        return pause("主轮动池不完整")
    if not ranked:
        raise SystemExit("主选池排名为空, 请检查标的池与 --defensive 设置。")
    snap_main = ranked + defs
    head1, head2 = ranked[0], (ranked[1] if len(ranked) > 1 else None)
    lead = (head1.momentum[W] - head2.momentum[W]) if head2 else float("nan")
    overheated = (head1.dev > a.overheat_dev) or (lead > a.overheat_lead)
    cols, steps, swap_days, tie_days = core.analyze_ladder(ranked, W, a.sticky_lead)

    recent = None
    # 「② 近期换仓复盘」的「至今」必须真到今天：长历史 CSV 的 T0（2026-09-24）通常比
    # 锚定日晚一个月，只喂长历史会把「本次换仓截止目前」算成一个月前。
    # 故把本次运行的前复权数据（df）作为 live_df 传下去，由 recent_rotations 负责拼接。
    # ⚠️ 上证指数必须单独按 sh000001 取：`fetch_online` 的 _market() 会把 "000001"
    #    判成 sz000001（平安银行），再除以前复权因子后点位看着像大盘、实则完全错。
    _bench_live = None
    try:
        import online_data as od
        _bdf = sh_job.result() if sh_job is not None else od.fetch_sina_kline_sh000001(datalen=90)
        if _bdf is not None and len(_bdf):
            _bench_live = _bdf
            # ★ 2026-11-02：指数日线在盘中、以及收盘后到 16:00 前后都**没有当日 K 线**
            #   （ETF 有 sina_quotes_ex 快照兜底，指数没有）⇒ ② 最后一段「同期上证」恒为 -。
            #   这里用 sh000001 实时快照补最后一根，日期必须与锚定日一致才补。
            try:
                _blast = pd.to_datetime(_bdf["date"]).max().strftime("%Y-%m-%d")
            except Exception:                  # noqa: BLE001
                _blast = ""
            if str(pivot) > _blast:
                _q = od.fetch_sina_quote_sh000001()
                if _q and _q[1] and _q[1] > 0 and str(_q[0]) == str(pivot):
                    _bench_live = pd.concat(
                        [_bdf,
                         pd.DataFrame([(pd.Timestamp(str(pivot)), "000001", float(_q[1]))],
                                      columns=["date", "code", "close"])],
                        ignore_index=True)
                    info.append(f"[BENCH] 上证指数用实时快照补 {pivot}（{_q[1]:.2f}）")
                else:
                    info.append(f"[BENCH] 上证指数当日快照不可用（日线止于 {_blast}），"
                                f"② 最后一段「同期上证」将为 -")
        else:
            info.append("[BENCH] 上证指数日线取数失败，② 的「同期上证」只算到长历史末日")
    except Exception as e:                     # noqa: BLE001
        info.append(f"[BENCH] 上证指数在线补数失败（{type(e).__name__}: {e}），"
                    f"② 的「同期上证」将只算到长历史末日")
    if not a.no_recent:
        try:
            import recent_rotations as rr_mod
            _live = df if (df is not None and not df.empty) else None
            if _live is not None and _bench_live is not None:
                _live = pd.concat([_live[["date", "code", "close"]], _bench_live],
                                  ignore_index=True)
            # 「我的实盘跟踪」：读 my_since.json（没有该文件 / since 为空则不显示）
            _m_since, _m_cap = None, None
            try:
                _mp = os.path.join(HERE, "my_since.json")
                if os.path.exists(_mp):
                    with open(_mp, encoding="utf-8") as _mf:
                        _mc = json.load(_mf)
                    _m_since = str(_mc.get("since") or "").strip() or None
                    _m_cap = _mc.get("capital") or None
            except Exception as _e:                 # noqa: BLE001
                info.append(f"[MINE] my_since.json 读取失败: {type(_e).__name__}: {_e}")
            recent = rr_mod.recent_rotation_pnl(
                # Membership was checked above. Keep the original tie-breaking order.
                pool=[r.code for r in ranked],
                required_codes=required, defensive=next(iter(defensive), None),
                n=a.recent_n, pivot=pivot, cost=a.recent_cost,
                slippage=a.recent_slip_bp / 10000.0,
                W=W, MA=W, sticky=a.sticky_lead,
                enter_dev=a.overheat_dev, enter_lead=a.overheat_lead,
                value_engine=True, live_df=_live,
                mine_since=_m_since, mine_capital=_m_cap,
                four_replay=bool(a.a40_output and not a.date and complete_close == str(pivot)
                                 and complete_close != datetime.now(timezone(timedelta(hours=8))).date().isoformat()),
                a40_preview=bool(a.a40_output and not a.date and preview_day == str(pivot)
                                 == datetime.now(timezone(timedelta(hours=8))).date().isoformat()),
                a40_output=(a.a40_output if complete_close == str(pivot)
                            == datetime.now(timezone(timedelta(hours=8))).date().isoformat()
                            and not a.date else None))
        except Exception as e:                 # noqa: BLE001
            recent = dict(error=f"复算异常（{type(e).__name__}: {e}）", n=a.recent_n)
            info.append(f"[RECENT] 近期换仓复盘失败: {e}")

    if guarded and not a.no_recent:
        p3 = (recent or {}).get("p3") or {}
        if (not p3.get("ok") or (recent or {}).get("asof") != pivot
                or p3.get("hold") not in required | {"CASH"}):
            print("[RECENT]", (recent or {}).get("error"), file=sys.stderr)
            return pause("正式引擎未能核验目标及日期")
    # 历史引擎始终保留完整轮动池，仅对今天排名应用今日资格。
    power_ok = ((recent or {}).get("p3") or {}).get("power_ok")
    if power_ok is False:
        ranked = [r for r in ranked if r.code != "561700"]
        if not ranked:
            raise SystemExit("电力MA60过滤后无有效轮动标的")
        snap_main = ranked + defs
        head1, head2 = ranked[0], (ranked[1] if len(ranked) > 1 else None)
        lead = (head1.momentum[W] - head2.momentum[W]) if head2 else float("nan")
        overheated = (head1.dev > a.overheat_dev) or (lead > a.overheat_lead)
        cols, steps, swap_days, tie_days = core.analyze_ladder(ranked, W, a.sticky_lead)

    # ---- 年度表现：策略近 6 年每年收益，取自「② 近期换仓复盘」同一次长历史回测 ----
    yearly = None
    if recent and not recent.get("error"):
        yearly = recent.get("yearly")

    # 数据体检拆成 主选池 / 备选池 两段
    wcodes = [r.code for r in watched]
    info_watch = [info_by_code[c] for c in wcodes if c in info_by_code]
    _wset = set(info_watch)
    info_main = [x for x in info if x not in _wset]
    # ★ 2026-11-04 修（专家审查指出）：在线模式下 26 只标的的逐只体检明细存在
    #   info_by_code，却只被 info_watch（备选池 15 只）取用 ⇒ ④ 主选池只有两行
    #   [SRC]/[ONLINE] 汇总，与 ⑤ 备选项的折叠明细不对称。
    #   补入「不在备选池」的 11 只（主选 9 + 防守 1 + 国债 1）；build_html 里
    #   已有的 [OK] 折叠逻辑会自动收成「✅ 数据源 11 只全部正常（点击展开明细）」。
    #   离线模式下 info 已含这些行，靠 `v not in info_main` 去重，不会重复平铺。
    info_main += [v for v in info_by_code.values()
                  if v not in _wset and v not in info_main]

    # ---- 指数口径对照（防守位 512040 跟踪 中证国信价值 931052）----
    idx = None
    try:
        index_code = defs[0].code if defs else None
        idx = build_index_cmp(df, index_code, prefetched=index_jobs.get(index_code))
    except Exception as e:                      # noqa: BLE001
        info_main.append(f"[IDX] 指数口径对照计算异常: {type(e).__name__}: {e}")
    if idx is None:
        info_main.append("[IDX] 指数口径数据不可用（中证指数官网/东财均取数失败，"
                         "且无 out/csindex_931052.csv 本地缓存）→ 防守位仅显示基金口径")
    else:
        print(f"[指数口径] {idx['code']} {idx['name']} {idx['i_date']} 收 "
              f"{idx['i_close']:.2f} vs MA200 {idx['i_ma']:.2f} → 偏离 {idx['i_dev']:+.2f}%")
        print(f"           基金 {defs[0].code} {idx['f_date']} 收 {idx['f_close']:.3f} vs "
              f"MA200 {idx['f_ma']:.4f} → 偏离 {idx['f_dev']:+.2f}% ｜ "
              f"口径差(基金−指数) {idx['gap']:+.2f}pp，"
              f"近 {idx['n_days']} 日均值 {idx['gap_mean']:+.2f}pp")

    # ---- 防守位策略净值曲线（价值引擎近 5 年回测，前复权 + 零手续费）----
    ve_curve = None
    try:
        ve_curve = build_ve_curve(df, defs[0].code if defs else None, years=5)
    except Exception as e:                      # noqa: BLE001
        info_main.append(f"[VE] 防守位净值曲线计算异常: {type(e).__name__}: {e}")
    if ve_curve:
        print(f"[防守位回测] {ve_curve['code']} {ve_curve['d0']:%Y-%m-%d}~"
              f"{ve_curve['d1']:%Y-%m-%d}（{ve_curve['n']} 日）净值 "
              f"{ve_curve['final']:.4f}（{ve_curve['ret']:+.2f}%）｜"
              f"最大回撤 {ve_curve['mdd']:.2f}% ｜ 持仓 {ve_curve['hold_rate']:.1f}% ｜"
              f"买 {ve_curve['n_buy']} 卖 {ve_curve['n_sell']} ｜"
              f"同期买入持有 {ve_curve['bh_final']:.4f}（{ve_curve['bh_ret']:+.2f}%）")
    else:
        info_main.append("[VE] 防守位净值曲线不可用（历史数据不足）")

    # ---- 512890 红利低波「回踩 MA200 买 / 超 +6% 卖」每日跟踪（策略二）----
    # 用户 2026-10-21 指定：与 512040 同规格，放在防守位下面，用于提醒当日操作。
    # 买线不同：512890 用「回踩 MA200 即买（×1.00）」，卖出同样 +6%。
    # 该标的在 etf_pool.csv 里是 watch 角色（不参与轮动排名），这是刻意的：
    # 它是独立策略而非轮动候选，所以不能改成 defensive 或去掉 role。
    ve_track = None
    try:
        ve_track = build_ve_track(
            df, VE_TRACK_CODE,
            buy=VE_TRACK_BUY, sell=VE_TRACK_SELL, name=VE_TRACK_NAME,
            # 固收+徽章（2026-11-01）：空仓期改持国债后的真实年化，仅展示用。
            cash_code=CASH_PROXY)
    except Exception as e:                      # noqa: BLE001
        info_main.append(f"[VE2] {VE_TRACK_CODE} 每日跟踪计算异常: "
                         f"{type(e).__name__}: {e}")
    if ve_track:
        _tt = ve_track
        print(f"[策略二跟踪] {_tt['code']} {_tt['date']:%Y-%m-%d} 收 {_tt['close']:.3f} vs "
              f"MA200 {_tt['ma200']:.4f} → 偏离 {_tt['dev']:+.2f}% ｜ "
              f"买线 {_tt['buy_line']:.4f} / 卖线 {_tt['sell_line']:.4f} ｜ "
              f"状态 {'持有中' if _tt['holding'] else ('持 ' + str(CASH_PROXY) + ' 国债' if CASH_PROXY else '持币中')} ｜ 动作 {_tt['action']}")
    else:
        info_main.append(f"[VE2] {VE_TRACK_CODE} 每日跟踪不可用（历史数据不足或标的缺失）")

    # ---- 策略二「参考信号」：同指数合成中位数（2026-11-15 用户要求，仅并列展示）----
    # ★ 完全独立：不写回 ve_track、不参与任何状态机 / 调仓 / 净值曲线。
    #   取数失败时静默跳过，绝不影响主流程。
    synth_ref = None
    if a.no_synth:
        info_main.append("[参考信号] --no-synth 已跳过（策略二判定不受影响）")
    elif a.offline:
        info_main.append("[参考信号] 离线模式无腾讯行情，本次不展示合成信号")
    else:
        try:
            synth_ref = synth_job.result() if synth_job is not None else build_synth_med_signal()
        except Exception as e:                          # noqa: BLE001
            info_main.append(f"[参考信号] 合成信号计算异常: {type(e).__name__}: {e}")
        if synth_ref:
            info_main.append(
                f"[参考信号] 合成中位数 {synth_ref['date']:%Y-%m-%d} 偏离 "
                f"{synth_ref['dev']:+.2f}% → "
                f"{'持有' if synth_ref['holding'] else '空仓'}｜"
                f"成分 {synth_ref['n_components']} 只（仅展示，不改决策）")
        else:
            info_main.append("[参考信号] 合成信号不可用，本次不展示（不影响策略二）")

    # ---- 策略二 512890 的近 5 年回测曲线（与 512040 同规格，便于并排比较）----
    ve2_curve = None
    try:
        ve2_curve = build_ve_curve(
            df, VE_TRACK_CODE, buy=VE_TRACK_BUY, sell=VE_TRACK_SELL, years=5,
            # ★ 2026-11-01 用户要求：策略二曲线改「固收+」口径 —— 空仓期持国债，
            #   否则曲线在 90% 的空仓时间里是水平线，与真实账户（空仓吃国债）不符。
            cash_code=CASH_PROXY)
    except Exception as e:                      # noqa: BLE001
        info_main.append(f"[VE2] {VE_TRACK_CODE} 净值曲线计算异常: "
                         f"{type(e).__name__}: {e}")
    if ve2_curve:
        print(f"[策略二回测] {ve2_curve['code']} {ve2_curve['d0']:%Y-%m-%d}~"
              f"{ve2_curve['d1']:%Y-%m-%d}（{ve2_curve['n']} 日）净值 "
              f"{ve2_curve['final']:.4f}（{ve2_curve['ret']:+.2f}%）｜"
              f"最大回撤 {ve2_curve['mdd']:.2f}% ｜ 持仓 {ve2_curve['hold_rate']:.1f}% ｜"
              f"买 {ve2_curve['n_buy']} 卖 {ve2_curve['n_sell']} ｜"
              f"同期买入持有 {ve2_curve['bh_final']:.4f}（{ve2_curve['bh_ret']:+.2f}%）")
    else:
        info_main.append(f"[VE2] {VE_TRACK_CODE} 净值曲线不可用（历史数据不足）")

    # ---- 「极端波动」提示（2026-11-03）：只算波动率快照，不改任何策略口径 ----
    try:
        _vcodes = [r.code for r in snap_main]
        if defensive:
            # ⚠️ defensive 是 set（{'512040'}），必须 extend 不能 append ——
            #    append 会把整个集合塞进列表，str(code) 变成 "{'512040'}"，
            #    在 build_vol_map 里永远匹配不到（2026-11-03 修正）。
            _vcodes.extend(defensive)
        if CASH_PROXY:
            _vcodes.append(CASH_PROXY)
        # ⚠️ 分位必须有长样本：在线 df 仅 480 根（<2 年）、离线仅 28 根，
        #    直接拿它算「历史分位」名不副实，离线还会静默失效 ⇒
        #    改用「长历史 CSV 打底 + 当期尾部覆盖」（见 _vol_source_df）。
        vol_map = build_vol_map(_vol_source_df(df), _vcodes)
        _vhw = [f"{k}:{v['vol']:.0f}%" for k, v in vol_map.items()
                if v["vol"] >= VOL_WARN]
        if _vhw:
            info_main.append(f"[波动] 极端波动标的（≥{VOL_WARN:.0f}%）："
                             f"{'、'.join(_vhw)}")
    except Exception as e:                      # noqa: BLE001
        vol_map = {}
        info_main.append(f"[波动] 波动率快照计算异常: {type(e).__name__}: {e}")

    gen_now = now_cst().strftime("%Y-%m-%d %H:%M")
    # The forecast ledger must never gate the official report.
    _next = (recent or {}).get("p3") or {}
    if a.state_out and _next.get("next_position"):
        try:
            from next_hold_log import close_note
            _next["next_note"] = close_note(
                Path(a.state_out).parent / "research" / "next_hold",
                phase, now_cst(), str(pivot), _next)
        except Exception as exc:
            _next["next_note"] = "预演记录暂不可用，正式信号不受影响。"
            print(f"::warning::次日预演记录失败: {exc}", file=sys.stderr)
    html_doc = render_html(
        pivot=pivot, window=W, sticky=a.sticky_lead, defensive=defensive, snap=snap_main,
        ranked=ranked, cols=cols, steps=steps, swap_days=swap_days, tie_days=tie_days,
        head1=head1, head2=head2, lead=lead, overheated=overheated,
        overheat_dev=a.overheat_dev, overheat_lead=a.overheat_lead,
        info=info_main, source=source, now=gen_now,
        watch=watched, info_watch=info_watch,
        freshness=(is_stale, fresh_txt), live=(live_on, live_txt),
        recent=recent, adj_note=adj_note, yearly=yearly, idx=idx, ve_curve=ve_curve,
        ve_track=ve_track, ve2_curve=ve2_curve, vol_map=vol_map,
        synth_ref=synth_ref,
        a40_card=_a40_card(recent, pivot, a.a40_output, snap, a40_error))

    out_dir = a.out and os.path.dirname(os.path.abspath(a.out)) or DEFAULT_OUT_DIR
    os.makedirs(out_dir, exist_ok=True)
    out_path = a.out or os.path.join(out_dir, f"etf_rotation_{pivot}.html")
    html_doc = html_doc.replace(
        "</body>",
        AMV_LIVE_WIDGET + REFRESH_WIDGET.replace("__RF_GEN__", gen_now)
        + PWA_TAIL + "\n</body>", 1)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(html_doc)

    print("=" * 70)
    print(f"锚定日 {pivot} ｜ 动横{W} ｜ 粘性带<{a.sticky_lead:.1f}pp ｜ "
          f"主选池 {len(ranked)} 只轮动 + {len(defs)} 只防守 ｜ "
          f"备选观察池 {len(watched)} 只(不参与调仓)")
    import re as _re
    if live_on:
        print("[实时] " + _re.sub(r"<[^>]+>", "", live_txt))
    elif live_err:
        print("⚠ " + live_err)
    elif is_stale:
        print("⚠ 数据可能不是最新: " + _re.sub(r"<[^>]+>", "", fresh_txt))
    else:
        print(f"[数据] {source} ｜ 最新交易日 {pivot}")
    print(f"动横头名（非正式目标）: {head1.code} {head1.name}  现价 {head1.close:.3f} "
          f"(今日 {head1.chg1:+.2f}%)  动横{W} {head1.momentum[W]:+.2f}%")
    if guarded and not a.no_recent:
        print(f"主口径（{phase}）: {p3['hold']}")
    print(f"次名 {head2.code if head2 else '-'}  领先 {lead:+.2f}pp ｜ "
          f"乖离 {head1.dev:+.2f}% ｜ {'★过热熔断' if overheated else '未过热'}")
    print(f"换仓: {len(swap_days)} 次 (粘性带抹平 {tie_days} 列)")
    if watched:
        _wg = watched[0].momentum[W] - head1.momentum[W]
        print(f"备选池头名(仅参考): {watched[0].code} {watched[0].name} "
              f"{watched[0].momentum[W]:+.2f}%  ->  比主选池头名"
              f"{'高' if _wg > 0 else '低'} {abs(_wg):.2f}pp"
              + ("  ★ 出现更替候选" if _wg > 0 else ""))
    print(f"报告: {out_path}")
    print("=" * 70)

    # ---- 状态快照（2026-10-25）：供「只在换仓/触发日提醒」比对用 ----
    # 由 notify.py 读取，与仓库里上一版 docs/state.json 逐字段比对；
    # 无变化则静默，有变化才推送。字段名一旦改动，要与 notify.py 的事件规则同步。
    if a.state_out:
        _p3 = ((recent or {}).get("p3") or {})
        _ve2 = ve_track or {}
        _snap_state = dict(
            asof=str(pivot),
            gen=gen_now,
            # 执行口径：默认 = D3+P3；算不出时退化为基础策略头名
            # 🔴 2026-12-01 修（审计 P0-8）：退化值本身保留（否则 notify 的
            #   diff_events 会把 None 当成一次换仓、误报「持仓变更」），但必须
            #   同时落盘 hold_default_ok=False，让 notify 知道这不是主口径结论，
            #   推送时显式标注「主口径计算失败」。原先没有任何标记，notify 拿
            #   基础头名当 D3+P3 结论推出去，等于给了一个假信号。
            strategy="power_ma60_dip_b", power_ok=_p3.get("power_ok"),
            hold_default=(_p3.get("hold") if _p3.get("ok") else None) or head1.code,
            hold_default_name=(_p3.get("hold_name") if _p3.get("ok") else None)
            or head1.name,
            hold_default_ok=bool(_p3.get("ok")),
            hold_base=head1.code,
            hold_base_name=head1.name,
            overheat=bool(overheated),
            heat_trigger=(_p3.get("decision") or {}).get("heat_trigger"),
            defense_active=(_p3["decision"]["state"] == "DEF") if _p3.get("decision") else None,
            defense_since=(_p3.get("decision") or {}).get("defense_since"),
            defense_days=(_p3.get("decision") or {}).get("defense_days"),
            effective_head=(_p3.get("decision") or {}).get("effective_head"),
            p3_active=bool(_p3.get("active")),
            p3_remain=_p3.get("remain"),
            p3_back=_p3.get("back"),
            # ★ 2026-11-04：空仓原因必须一起落盘 —— p3_active 只表示「空仓中」，
            #   不区分 D3 止损 / P3 止盈 / 防守期持币。notify 若只看 p3_active，
            #   会把 D3 止损误报成「P3 追高止盈触发」并带上过期的回场日。
            cash_src=_p3.get("cash_src"),
            cash_reason=_p3.get("cash_reason"),
            cash_until=_p3.get("cash_until"),
            # 抄底模块：weak_active=今日持仓由抄底产生；weak_n=窗口内触发总次数
            weak_active=bool(_p3.get("weak_active")),
            weak_n=_p3.get("weak_n"),
            # 波动率闸门（2026-10-31 接入）：阈值 + 窗口内被拦次数
            weak_max_vol=_p3.get("weak_max_vol"),
            weak_skip_n=_p3.get("weak_skip_n"),
            # 空仓期低吸（2026-11-26 接入）：active=今日持仓由低吸产生；
            # n=窗口内触发次数；last=最近一笔建仓标的。notify.py 暂不消费这些字段，
            # 但落盘是必须的 —— 否则「页面说有低吸、state 里查不到」无法对账。
            dip5_active=bool(_p3.get("dip5_active")),
            dip5_thr=_p3.get("dip5_thr"),
            dip5_stop_pct=_p3.get("dip5_stop_pct"),   # 2026-11-27 A2 独立止损参数
            dip5_day=_p3.get("dip5_day"),             # 持有第几天（满 N 日为卖出日）
            dip5_hold=_p3.get("dip5_hold_n")
            or bl.LIVE_COMPOSITE.get("dip5_hold", 5),
            dip5_n=len(_p3.get("dip5_log") or []),
            dip5_last=(_p3.get("dip5_last") or {}).get("code"),
            nav_default=_p3.get("final"),
            calmar_default=_p3.get("calmar"),
            # 防守位（512040）MA200 偏离与买线（%，买线 = (VE_BUY−1)×100 = −3.0）
            def_code=(defs[0].code if defs else None),
            def_dev=(float(idx["f_dev"]) if idx else None),
            def_buy_pct=-3.0,
            # 策略二（512890）当日位置与动作
            ve2_code=VE_TRACK_CODE,
            ve2_dev=_ve2.get("dev"),
            ve2_zone=_ve2.get("zone"),
            ve2_action=_ve2.get("action"),
            ve2_holding=_ve2.get("holding"),
            # 空仓期替代载体（2026-11-03 补）：notify.py 靠这个把「空仓持币」
            # 改写成「空仓·持 511010 国债」，否则手机通知与页面口径打架。
            cash_proxy=CASH_PROXY,
        )
        try:
            _sd = os.path.dirname(os.path.abspath(a.state_out))
            if _sd:
                os.makedirs(_sd, exist_ok=True)
            # Intraday and historical pages cannot move the notification baseline.
            export_only = phase is None and not os.getenv("ETF_REFRESH_ID")
            if (phase == "close" or export_only) and _snap_state["hold_default_ok"]:
                from a40_observation import _atomic_json
                _atomic_json(Path(a.state_out), _snap_state)
                print(f"状态快照: {a.state_out}")
            if phase in ("preview", "close") and _snap_state["hold_default_ok"]:
                try:
                    record_preview(_sd, str(pivot), phase, _snap_state["hold_default"],
                                   res.get("quote_times", {}), required)
                except Exception as exc:
                    print(f"::warning::预览对照记录失败 {exc}")
            # 🔴 2026-12-01 修（审计 P0-1）：页面 ↔ state 对账自检。
            #   审计发现旧页面 9.9044 / −33.42% / 277 笔，用任何「代码 × 数据 × 成本」
            #   组合都复现不出来；根因是页面链路 --recent-cost 用 0.002（单边千1），
            #   而生产/文档/引擎 CLI 都是单边万1（往返 0.0002）。口径已在上面统一。
            #   这里再补一道闸：刚落盘的 HTML 里必须能找到「主口径终值 + 最大回撤」，
            #   两者都来自同一份 navs；任一对不上就非零退出 —— 宁可这次不提交，
            #   也不要再让页面显示一个回测里不存在的回撤。
            if _p3.get("ok") and out_path and os.path.exists(out_path):
                _want = (f"{float(_p3['final']):.4f}", f"{float(_p3['mdd']):.2f}%")
                with open(out_path, encoding="utf-8") as _hf:
                    _html_txt = _hf.read()
                _miss = [s for s in _want if s not in _html_txt]
                if _miss:
                    print(f"✗ 自检失败：页面中找不到主口径 {_miss}"
                          f"（state nav={_p3.get('final')} mdd={_p3.get('mdd')}）",
                          file=sys.stderr)
                    sys.exit(1)
                print(f"✓ 自检通过：页面主口径 {_want[0]}x / {_want[1]} = state")
        except Exception as _e:                 # noqa: BLE001
            # 🔴 2026-12-01 修（审计 P0-7）：原先只 print「不影响日报」并继续，
            #   而 index.html 已经落盘 ⇒ 页面与 state 永久错版（页面说 A、提醒说 B），
            #   CI 还是绿的。改为非零退出：宁可这次不提交，也不要错版。
            print(f"✗ 状态快照写入失败（页面已生成但 state 未更新，禁止提交）: "
                  f"{type(_e).__name__}: {_e}", file=sys.stderr)
            sys.exit(1)

    if a.state_out and os.getenv("ETF_REFRESH_ID"):
        # Independent public status. A refresh never loads executable code from the API.
        view = _p3.get("a40_view") or {}
        valid = (_snap_state.get("hold_default_ok") and not view.get("four_error")
                 and view.get("four_targets", {}).get("BASE") == _snap_state.get("hold_default")
                 and view.get("day") == str(pivot))
        payload = dict(id=os.environ["ETF_REFRESH_ID"], gen=gen_now, day=str(pivot),
                       mode="盘中预览" if phase == "preview" else "历史复算" if phase == "replay" else "收盘",
                       targets=view.get("four_targets") if valid else None,
                       history=view.get("history") if valid else None, proxy=CASH_PROXY,
                       names={item.code: item.name for item in snap})
        with open(os.path.join(_sd, "refresh.json"), "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False)

    if a.feishu and phase == "close":
        md = (f"**ETF 动横阶梯轮动**（锚定 {pivot}，{source}）\n\n"
              f"- 今日目标：**{head1.code} {head1.name}** 现价 {head1.close:.3f}"
              f"（今日 {head1.chg1:+.2f}%）动横{W} {head1.momentum[W]:+.2f}%\n"
              f"- 次名 {head2.code if head2 else '-'} {head2.name if head2 else ''}"
              f" {head2.momentum[W]:+.2f}%，领先 {lead:+.2f}pp\n"
              f"- 头名乖离 {head1.dev:+.2f}%（过热线 {a.overheat_dev:.0f}%）\n"
              f"- 换仓 {len(swap_days)} 次，粘性带抹平 {tie_days} 列\n")
        try:
            r = subprocess.run(["lark-cli", "im", "+messages-send", "--user-id", FEISHU_USER,
                                "--as", "user", "--markdown", md],
                               capture_output=True, text=True, timeout=60)
            print("飞书投递:", "OK" if r.returncode == 0 else f"FAIL {r.stdout[:200]}{r.stderr[:200]}")
        except Exception as e:
            print("飞书投递失败(忽略):", e)

    if not a.no_open:
        _open_report(out_path)


def _open_report(path: str):
    """自动打开 HTML 报告。

    ⚠ 不用 os.startfile(): 若系统 .html 默认关联是 IE（常见旧配置），IE 已被禁用会一闪而过，
    用户看不到报告。改为显式用已在运行的浏览器（Chrome 优先，--new-window 强制新窗口到前台），
    都没有时才回退 startfile。
    """
    import subprocess as _sp
    cands = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    try:
        for exe in cands:
            if os.path.exists(exe):
                _sp.Popen([exe, "--new-window", os.path.abspath(path)], close_fds=True)
                print(f"[打开] {exe} --new-window")
                return
        os.startfile(path)                       # noqa: S606  (回退)
        print("[打开] os.startfile(回退)")
    except Exception as e:
        print("自动打开失败:", e)
        print("报告路径:", os.path.abspath(path))


if __name__ == "__main__":
    main()
