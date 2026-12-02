# -*- coding: utf-8 -*-
"""2026-11-27：把生产 CSV 的现金分红从「减法前复权」改成「等比复权」，生成新长表。

背景（R4-F0，主控独立复核）：腾讯 qfq 对现金分红是减法（P−ΣD），只有拆分等比。
后果是除息**之前**的价格路径被压低 ⇒ 早期到后期的涨幅被放大，历史净值整体高估
11~15%。修法：还原不复权 Praw = Pa + Σ(其后分红)，再按 Π(1−D/P除息日收盘) 等比缩放。

⚠️ 本脚本**不覆盖**生产 CSV，默认写 `_ratio.csv`。确认数值后由人工替换。
分红表来自 out/review_dip5_1126/r5_lib.py::DIV（r4-data 核对，r5 自检通过）。

🔴 2026-11-30（Q2）：默认源改为 `tdx_adj_long_2019_2026_additive_backup.csv`，并加源文件
签名断言 —— 原来默认指向的是**已被替换成等比口径**的生产文件，重跑一次就二次摊薄
（510300 首日因子 1.0464 / 512040 1.0815 / 511010 1.0068，且不报错）。

用法：
  python rebuild_ratio_csv.py                     # 备份 → tdx_adj_long_2019_2026_ratio.csv
  ADJ_SRC=tdx_adj_long_2014_2026_additive_backup.csv \
  ADJ_OUT=tdx_adj_long_2014_2026_ratio.csv python rebuild_ratio_csv.py
"""
import os
import sys
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.stdout.reconfigure(encoding="utf-8")

SRC = os.environ.get("ADJ_SRC") or os.path.join(
    HERE, "tdx_adj_long_2019_2026_additive_backup.csv")
OUT = os.environ.get("ADJ_OUT") or os.path.join(HERE, "tdx_adj_long_2019_2026_ratio.csv")

# 🔴 2026-11-30（Q2）：默认源从**生产文件**改为 `_additive_backup.csv`。
#   原默认指向 tdx_adj_long_2019_2026.csv，而那个文件 11-27 已经被替换成**等比口径**了。
#   在等比文件上再跑一次 = 二次摊薄（实测 510300 首日因子 1.0464、512040 1.0815、
#   511010 1.0068），且不会报错 —— 属于最容易悄悄污染全盘的坑。
#   除默认值外再加一道**签名断言**：512040 在 2023-12-12（除息前一日）必须是 0.838
#   （不复权原价）。等比文件里是 0.8244，一比就露。
# 签名（源文件必须是「减法前复权」原稿）：
#   code -> [(日期, 期望价, 相对容差), ...]
# 512040 2023-12-12（除息前一日）= 0.838（不复权原价）；等比文件里是 0.8244，差 −1.62%
# 510300 2024-01-17（除息前一日）= 3.012（additive）/ 3.0681（ratio），差 1.86%
# 至少要有 1 条命中才算校验生效（2026-11-30 data-critic m1：原来全跳过等于零防护）
SIGNATURE = {
    "512040": [("2023-12-12", 0.838, 0.005)],
    "510300": [("2024-01-17", 3.012, 0.005)],
}

# 除息日 -> 每份现金分红（与 r5_lib.DIV 逐字一致）
DIV = {
    "510300": [("2014-01-21", 0.048), ("2015-01-20", 0.035), ("2016-01-20", 0.051),
               ("2017-01-23", 0.055), ("2018-01-23", 0.046), ("2019-01-16", 0.059),
               ("2019-12-11", 0.062), ("2021-01-18", 0.072), ("2022-01-19", 0.075),
               ("2023-01-16", 0.064), ("2024-01-18", 0.069), ("2025-06-18", 0.088),
               ("2026-01-19", 0.123)],
    "512040": [("2023-12-13", 0.104)],
    "511010": [("2025-09-23", 1.45), ("2025-12-26", 0.6542), ("2026-03-25", 0.5715),
               ("2026-06-25", 0.8144), ("2026-09-18", 0.6204)],
}


def to_ratio_mult(close: pd.Series, divs) -> pd.Series:
    """返回该股票每个日期的乘性因子（Pa -> 等比复权价）。 OHLC 同乘。"""
    s = pd.Series(0.0, index=close.index)
    for d, D in divs:
        if close.index[0] < pd.Timestamp(d):
            s[close.index < pd.Timestamp(d)] += D
    raw = close + s                       # 还原不复权
    fac = pd.Series(1.0, index=close.index)
    for d, D in divs:
        if pd.Timestamp(d) in close.index:
            fac[close.index < pd.Timestamp(d)] *= (1.0 - D / raw.loc[pd.Timestamp(d)])
        elif pd.Timestamp(d) > close.index[-1]:
            break                          # 除息日晚于数据末日，正常（未来事件）
        elif pd.Timestamp(d) >= close.index[0]:
            # 🔴 2026-11-30（Q2）：原来这里静默跳过 ⇒ 除息日不是交易日就漏缩放且不报错
            print(f"  [WARN] {d} 不在交易日索引里，该笔分红 {D:g} 未缩放", file=sys.stderr)
    return raw * fac / close              # 乘性因子


def check_src(df) -> None:
    """源文件签名校验：拦住「在已等比的文件上再跑一次」这种静默二次摊薄。"""
    bad, checked = [], 0
    for code, sigs in SIGNATURE.items():
        for day, want, tol in sigs:
            s = df[(df["code"] == code) & (df["date"] == pd.Timestamp(day))]["close"]
            if not len(s):
                continue                # 该 CSV 未覆盖此日（如 2013/2015 版缺 512040 早期）
            checked += 1
            got = float(s.iloc[0])
            if abs(got - want) / want > tol:
                bad.append(f"{code} {day} 实际 {got:.4f}，应为 {want:.4f}（差 "
                           f"{(got / want - 1) * 100:+.2f}%）")
    if not checked:
        print("[ABORT] 源文件一条签名都没命中 ⇒ 校验等于没做，拒绝重建：", file=sys.stderr)
        print(f"        当前 SRC={SRC}", file=sys.stderr)
        print(f"        签名表={SIGNATURE}", file=sys.stderr)
        sys.exit(2)
    if bad:
        print("[ABORT] 源文件不像是「减法前复权」原稿，拒绝重建（否则二次摊薄）：",
              file=sys.stderr)
        for b in bad:
            print("        " + b, file=sys.stderr)
        print(f"        当前 SRC={SRC}", file=sys.stderr)
        print("        应使用 *_additive_backup.csv；若确实要换源，先确认该文件未经等比调整。",
              file=sys.stderr)
        sys.exit(2)
    print(f"[SRC] 签名校验通过（{checked} 条命中）")


def main():
    df = pd.read_csv(SRC, dtype={"code": str})
    df["date"] = pd.to_datetime(df["date"].astype(str), format="%Y%m%d")
    check_src(df)
    changed = []
    for code, divs in DIV.items():
        sub = df["code"] == code
        if not sub.any():
            continue
        idx = df.index[sub]
        g = df.loc[idx].sort_values("date").set_index("date")
        close = g["close"].astype(float)
        m = to_ratio_mult(close, divs)
        for col in ("open", "high", "low", "close"):
            df.loc[idx, col] = (g[col].astype(float) * m).reindex(
                df.loc[idx, "date"].values).values
        changed.append((code, len(idx), float(m.iloc[0]), float(m.iloc[-1])))
    df["date"] = df["date"].dt.strftime("%Y%m%d")
    # 分红表新鲜度（不 ABORT：可能真的没有新分红；用 fetch_adj_long 的台阶检测做精确核验）
    _last_div = max(pd.Timestamp(d) for v in DIV.values() for d, _ in v)
    _last_day = pd.Timestamp(df["date"].max())
    _gap = (_last_day - _last_div).days
    if _gap > 150:
        print(f"[WARN] DIV 表最新一条 {_last_div:%Y-%m-%d} 距数据末日 "
              f"{_last_day:%Y-%m-%d} 已 {_gap} 天；"
              f"先跑 fetch_adj_long.py（含台阶核验）确认没有漏分红", file=sys.stderr)
    tmp = OUT + ".tmp"
    df.to_csv(tmp, index=False, encoding="utf-8")
    os.replace(tmp, OUT)
    print(f"WROTE {OUT} rows={len(df)} codes={df.code.nunique()}")
    for code, n, m0, m1 in changed:
        print(f"  {code}: {n} bars, 首日因子 {m0:.4f}, 末日因子 {m1:.4f}")


if __name__ == "__main__":
    main()
