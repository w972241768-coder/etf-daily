# -*- coding: utf-8 -*-
"""观察条款笔数核对（审计 P1-2）：561700 / 563300 累计有效持仓笔数

口径（2026-12-01 定，写进 PROJECT/04）：
    一笔「有效持仓」= 一次建仓，即 trades 里 `to == code` 的记录。
    · 含低吸 / 抄底买入（它们同样占用仓位、承担风险，复盘必须计入）；
    · 含尚未换出的最后一笔（只要买过就算）；
    · 窗口 = 长历史 CSV 起点 ~ 最新交易日（默认在线补数，--offline 则止于 CSV 末日）。

用法：
    python check_observation.py              # 在线补数到最新交易日（默认）
    python check_observation.py --offline    # 只用长历史 CSV（快，但会少算最近一个月）
    python check_observation.py --threshold 20 --strict   # 未达阈值返回非零（供 CI）

输出：每只标的的 建仓 / 换出 / 其中低吸抄底 笔数，以及是否已达复盘阈值。
"""
import argparse
import sys

import pandas as pd

import etf_backtest_long as bl

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

WATCH_CODES = ("561700", "563300")     # 观察条款标的
START = "2018-12-03"


def build_panel(live: bool, pivot: str):
    panel = bl.read_panel("tdx_adj_long_2019_2026.csv")
    note = ""
    if live:
        import online_data as od
        import recent_rotations as rr
        # 🔴 cache=False：本脚本只请求主选池 9 只，若写缓存会把 out/online_adj_<date>.csv
        #   覆盖成「9 只」版本。该文件虽不参与计算（load_cache 零调用），但第三方拿它复现
        #   会得到 16.3641 / 最后两日净值不动（缺 512040、511010），与页面 16.4639 对不上
        #   —— 2026-12-01 第二轮审计就踩了这个坑。缓存只应由页面（27 只）写。
        res = od.fetch_online([c for c in bl.read_pools()[0]], cache_tag=pivot, cache=False)
        if res.get("df") is not None:
            panel, note = rr._extend_panel(panel, res["df"], pivot)
    return panel, note


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="不取在线数据，止于 CSV 末日")
    ap.add_argument("--asof", default=pd.Timestamp.today().strftime("%Y-%m-%d"))
    ap.add_argument("--threshold", type=int, default=20)
    ap.add_argument("--strict", action="store_true", help="未达阈值时返回 1（默认只报告）")
    a = ap.parse_args()

    rot, deff, _ = bl.read_pools()
    panel, note = build_panel(not a.offline, a.asof)
    d = panel.index
    s0 = int(d.searchsorted(pd.Timestamp(START)))
    r = bl.backtest(panel, d, s0, len(d) - 1, rot, bl.DEFENSIVE,
                    buy=1e-4, sell=1e-4, **bl.LIVE_COMPOSITE)
    tr = r["trades"]

    print(f"窗口 {d[s0].date()} ~ {d[-1].date()}   总换仓 {len(tr)} 笔"
          + (f"   {note}" if note else "   （离线：未补在线数据）"))
    print(f"{'标的':<8}{'建仓':>6}{'换出':>6}{'其中低吸抄底':>10}")
    total = 0
    per = {}
    for code in WATCH_CODES:
        ins = [t for t in tr if t["to"] == code]
        oth = [t for t in tr if t["frm"] == code and t["to"] != code]
        dip = [t for t in ins
               if any(k in (t.get("reason") or "") for k in ("低吸", "抄底"))]
        per[code] = len(ins)
        total += len(ins)
        print(f"{code:<8}{len(ins):>6}{len(oth):>6}{len(dip):>10}")

    hit = total >= a.threshold
    print(f"\n合计 {total} 笔 / 阈值 {a.threshold} 笔 ⇒ "
          f"{'已达阈值，应执行复盘（留一法 + 大肉归因）' if hit else '未达，继续观察'}")
    if a.strict and not hit:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
