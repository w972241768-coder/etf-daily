"""在线日线数据源（免费、无需密钥）。

================================================================
数据源取舍（2026-09-26 实测论证，可复现见 adj_evidence.py）
================================================================
1) 新浪 getKLineData（不复权）：与本地通达信 .day **逐日完全一致**（3 位小数级），
   另有 Yahoo（510300.SS 等）第三方复核一致。→ 本机可稳定访问，作为主数据源。
2) 腾讯 fqkline（前复权）：2026-09-26 起该接口对近期日期曾返回错误价格
   （510300 差 0.3~1.4%、588170 差 4~6%）→ 故**不用于本地本机**；但腾讯行情是
   全局 CDN，境外（GitHub 云端 runner）可稳定访问，且只提供前复权价、与长历史 CSV
   同口径，故作为**云端兜底源**：当新浪对境外 IP 被拦时自动切换，按长历史 T0 基准
   对齐缩放后与回测完全同口径（实测 510300 腾讯前复权=新浪前复权=4.178）。
3) 东方财富 push2his：本机 IP 被限流（RemoteDisconnected / 502），不可用。

【三级容错】fetch_online 实际策略：① 快速探测新浪是否可达 → 可达走新浪（不复权×F）；
   ② 新浪整体不可达（典型：GitHub 云端境外 IP）→ 兜底腾讯（前复权×T0 对齐）；
   ③ 两者皆失败 → 返回 df=None，由调用方回退仓库历史 CSV（不崩溃，但数据滞后）。

【前复权校正】新浪给的是不复权价。真正的「前复权」= 不复权价 ÷ 复权因子 F(t)，
F(t) 只在分红/拆分日变化。已核验的长历史 CSV（tdx_adj_long_2019_2026.csv，
抓取时经 verify_long_data.py 与通达信逐项校验）提供截至 T0 的前复权序列，
于是 F(T0) = 不复权(T0) / 前复权(T0)，把在线不复权序列整体除以 F(T0) 即得
与长历史同口径的前复权序列；只要 T0 之后没有新的分红/拆分，结果严格正确
（新事件会在下次更新长历史时被吸收；T0 过期时本模块会明确告警）。
"""
import json
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "out")
TIMEOUT = 15
WORKERS = 8
RETRIES = 2
KLINE_BARS = 480          # 新浪取约 480 根日线（>2 年，够 MA200 与动横窗口）
ADJ_CANDIDATES = [
    os.path.join(HERE, "tdx_adj_long_2019_2026.csv"),
    os.path.join(os.path.dirname(HERE), "tdx_adj_long_2019_2026.csv"),
    r"D:/娱乐（音乐、视频）Q-骑牛/ETF轮动战法/tdx_adj_long_2019_2026.csv",
]

# ------------------------------------------------- 新浪不复权日线（主源）
SINA_KLINE = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php"
              "/CN_MarketData.getKLineData")
SINA_QUOTE = "https://hq.sinajs.cn/list="

# ------------------------------------------------- 腾讯行情（云端可达，作为新浪兜底）
# 新浪对境外 IP 常限流/拦截（GitHub 云端 runner 即典型受害者）；腾讯行情为全局 CDN，
# 境外可稳定访问。腾讯 fqkline 仅提供【前复权】价（不复权端点已废弃），与长历史 CSV
# 同为前复权口径，故取数后按长历史 T0 基准做一次对齐缩放即可与现有回测完全一致。
TENCENT_KLINE = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
TENCENT_QUOTE = "https://qt.gtimg.cn/q="

# ------------------------------------------------- 中证指数日线（防守位指数口径）
# 512040 价值ETF富国 / 价值100ETF富国 跟踪【中证国信价值指数 931052.CSI】。
# 用户 2026-10-20 需求：指数跌破 MA200×0.97 往往早于基金跌破，需要同时看两个口径。
CSINDEX_URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
EM_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
CSINDEX_CACHE = os.path.join(HERE, "out", "csindex_{code}.csv")



def _market(code: str) -> str:
    return "sh" if code.startswith(("5", "6", "9")) else "sz"


def _http_get(url: str, timeout: int = TIMEOUT, gbk: bool = False,
              referer: str = "https://finance.sina.com.cn"):
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0", "Referer": referer})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("gbk", "replace") if gbk else r.read().decode("utf-8", "replace")


def fetch_sina_kline(code: str, datalen: int = KLINE_BARS):
    """新浪不复权日线。返回 (code, DataFrame[date, close]) 或 (code, None)。"""
    sym = _market(code) + code
    last_err = None
    for _ in range(RETRIES + 1):
        try:
            txt = _http_get(f"{SINA_KLINE}?symbol={sym}&scale=240&ma=no&datalen={datalen}")
            rows = json.loads(txt)
            if not rows:
                return code, None
            recs = []
            for r in rows:
                d = str(r.get("day") or "")[:10]
                c = float(r.get("close"))
                if d and c == c and c > 0:
                    recs.append((pd.Timestamp(d), c))
            if len(recs) < 30:
                return code, None
            return code, pd.DataFrame(recs, columns=["date", "close"])
        except Exception as e:                       # noqa: BLE001
            last_err = e
            time.sleep(0.5)
    print(f"[ONLINE] {code} 新浪取数失败: {last_err}")
    return code, None


def fetch_sina_kline_sh000001(datalen: int = 90):
    """上证指数（sh000001）日线，返回长表 DataFrame[date, code, close]。

    ★ 必须单独走这个函数，不能用 `fetch_online(["000001"])`：
      `_market("000001")` 只按首位数字判断，会返回 "sz" ⇒ 取到 **平安银行**，
      再除以长历史里对上证算出的复权因子，点位看着像大盘（约 3800）实则完全是另一只票。
      2026-10-23 排查「② 近期换仓复盘 同期上证」时踩到，实测 sh000001=3690 而
      sz000001 复权后≈3888，肉眼无法分辨，属于极危险的静默错值。
    指数无分红拆分，不做任何复权。数据源：新浪优先，不可达时兜底腾讯。
    """
    last_err = None
    if _sina_reachable("sh000001"):
        for _ in range(RETRIES + 1):
            try:
                txt = _http_get(f"{SINA_KLINE}?symbol=sh000001&scale=240&ma=no&datalen={datalen}")
                rows = json.loads(txt)
                if not rows:
                    break
                recs = []
                for r in rows:
                    d = str(r.get("day") or "")[:10]
                    try:
                        c = float(r.get("close"))
                    except (TypeError, ValueError):
                        continue
                    if d and c == c and c > 0:
                        recs.append((pd.Timestamp(d), "000001", c))
                if len(recs) < 5:
                    break
                return pd.DataFrame(recs, columns=["date", "code", "close"])
            except Exception as e:                       # noqa: BLE001
                last_err = e
                time.sleep(0.5)
        print(f"[ONLINE] sh000001 新浪取数失败: {last_err}")
    # 腾讯兜底（前复权；指数无分红，前复权==不复权）
    return fetch_tencent_kline_sh000001(datalen)


def fetch_sina_quote_sh000001():
    """上证指数**实时快照** → (日期字符串, 最新点位)；失败返回 None。

    ★ 2026-11-02 为什么需要它：指数日线在盘中、以及收盘后到 16:00 前后都拿不到当日 K 线
      （实测 15:00 时 sh000001 日线最后一根仍是 10-30）。而 ETF 有 `sina_quotes_ex` 快照兜底，
      指数没有 ⇒ ② 表最后一段「同期上证」永远是「-」。
      ⚠️ 不能用 `sina_quotes_ex(["000001"])`：它按首位数字判市场，会取到 **sz000001 平安银行**。
    """
    try:
        txt = _http_get(f"{SINA_QUOTE}sh000001", gbk=True)
        for line in txt.split("\n"):
            if "sh000001" not in line or '"' not in line:
                continue
            val = line.split("=", 1)[1].strip().strip(";").strip('"')
            p = val.split(",")
            if len(p) < 4:
                continue
            try:
                px = float(p[3])
            except (TypeError, ValueError):
                continue
            if px > 0:
                d = str(p[30])[:10] if len(p) > 30 else ""
                return d, px
    except Exception as e:                       # noqa: BLE001
        print(f"[ONLINE] sh000001 实时快照失败: {type(e).__name__}: {e}")
    return None


def sina_quotes_ex(codes):
    """新浪实时行情快照（GBK）。返回 {code: dict(px=最新价, date=行情日期, prev=昨收)}。

    ★ 关键用途：A 股收盘后新浪日线接口通常要等到 16:00 前后才发布当日 K 线，
    15:00~16:00 的「空窗期」内日线最后一根仍是昨日；此时快照的「最新价」就是
    当日收盘价（快照行情日期 field[30] 可用于校验是否为今日）。
    """
    try:
        syms = ",".join(_market(c) + c for c in codes if c)
        txt = _http_get(SINA_QUOTE + syms, gbk=True)
        out = {}
        for line in txt.split("\n"):
            if "=" not in line or '"' not in line:
                continue
            key, val = line.split("=", 1)
            code = key.strip().split("_")[-1][2:]
            if len(code) != 6:
                continue
            p = val.strip().strip(";").strip('"').split(",")
            if len(p) < 4:
                continue
            try:
                px = float(p[3])
            except ValueError:
                continue
            if px > 0:
                d = str(p[30]) if len(p) > 30 else ""
                prev = None
                try:
                    prev = float(p[2])
                except ValueError:
                    pass
                out[code] = dict(px=px, date=d[:10], prev=prev, time=p[31] if len(p)>31 else "")
        return out
    except Exception:                                # noqa: BLE001
        return {}


def sina_quotes(codes):
    """新浪实时行情（盘中快照，GBK）。返回 {code: price}，失败返回空 dict。"""
    q = sina_quotes_ex(codes)
    return {c: v["px"] for c, v in q.items() if v.get("px")}


def _trade_session_now():
    """当前北京时间是否在 A 股交易时段（用于判断最后一根是否为盘中实时）。"""
    bj = pd.Timestamp.now(tz="UTC").tz_convert("Asia/Shanghai")
    if bj.weekday() >= 5:
        return False, bj
    hm = bj.hour * 60 + bj.minute
    return (9 * 60 + 25 <= hm <= 15 * 60 + 5), bj


def fetch_online_raw(codes, *, datalen: int = KLINE_BARS):
    """并发取新浪不复权日线。返回 dict(df, ok, fails, lastdate, info)。"""
    codes = [c for c in codes if c]
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        raw = list(ex.map(lambda c: fetch_sina_kline(c, datalen), codes))
    fails = [c for c, d in raw if d is None]
    ok_n = len(raw) - len(fails)
    recs, lastdate = [], ""
    for c, d in raw:
        if d is None:
            continue
        for _, row in d.iterrows():
            recs.append((row["date"], c, row["close"]))
        lastdate = max(lastdate, str(d["date"].max().date()))
    info = [f"[ONLINE] 新浪不复权日线: {ok_n}/{len(codes)} 只成功, {len(recs)} 根, "
            f"最新 {lastdate}"]
    if fails:
        info.append(f"[ONLINE] 失败 {len(fails)} 只: {','.join(fails)}")
    df = None
    if recs:
        df = pd.DataFrame(recs, columns=["date", "code", "close"])
        df["code"] = df["code"].astype(str)
    return dict(df=df, ok=f"{ok_n}/{len(codes)}", fails=fails,
                lastdate=lastdate, info=info)


# ------------------------------------------------- 腾讯行情（新浪兜底源）
def _tencent_sym(code: str) -> str:
    """腾讯行情对上证指数 000001 必须显式 sh 前缀（_market 会误判为 sz）。"""
    return "sh000001" if code == "000001" else (_market(code) + code)


def _src_label(family: str) -> str:
    """数据源中文标签（写进报告页眉）。"""
    return "腾讯财经" if family == "tencent" else "新浪财经"


def _sina_reachable(sample_sym: str = "sh510300", timeout: int = 8) -> bool:
    """快速探测新浪是否可达（云端境外 IP 常被拦）。sample_sym 需带市场前缀。"""
    try:
        txt = _http_get(f"{SINA_KLINE}?symbol={sample_sym}&scale=240&ma=no&datalen=3",
                        timeout=timeout)
        rows = json.loads(txt)
        return bool(rows)
    except Exception:                                # noqa: BLE001
        return False


def fetch_tencent_kline(code: str, datalen: int = KLINE_BARS):
    """腾讯前复权日K。返回 (code, DataFrame[date, close]) 或 (code, None)。"""
    sym = _tencent_sym(code)
    url = f"{TENCENT_KLINE}?param={sym},day,,,{datalen},qfq"
    last_err = None
    for _ in range(RETRIES + 1):
        try:
            txt = _http_get(url, referer="https://gu.qq.com/")
            j = json.loads(txt)
            node = (j.get("data") or {}).get(sym)
            if not node:
                return code, None
            rows = node.get("qfqday") or node.get("day")
            if not rows:
                return code, None
            recs = []
            for r in rows:
                if len(r) < 6:
                    continue
                d = str(r[0])[:10]
                try:
                    c = float(r[2])          # [date, open, close, high, low, volume]
                except (TypeError, ValueError):
                    continue
                if d and c == c and c > 0:
                    recs.append((pd.Timestamp(d), c))
            if len(recs) < 30:
                return code, None
            return code, pd.DataFrame(recs, columns=["date", "close"])
        except Exception as e:                       # noqa: BLE001
            last_err = e
            time.sleep(0.5)
    print(f"[ONLINE] {code} 腾讯取数失败: {last_err}")
    return code, None


def fetch_tencent_kline_sh000001(datalen: int = 90):
    """上证指数（sh000001）前复权日线，返回长表 DataFrame[date, code, close]。"""
    last_err = None
    for _ in range(RETRIES + 1):
        try:
            url = f"{TENCENT_KLINE}?param=sh000001,day,,,{datalen},qfq"
            txt = _http_get(url, referer="https://gu.qq.com/")
            j = json.loads(txt)
            node = (j.get("data") or {}).get("sh000001")
            if not node:
                return None
            rows = node.get("qfqday") or node.get("day")
            if not rows:
                return None
            recs = []
            for r in rows:
                if len(r) < 6:
                    continue
                d = str(r[0])[:10]
                try:
                    c = float(r[2])
                except (TypeError, ValueError):
                    continue
                if d and c == c and c > 0:
                    recs.append((pd.Timestamp(d), "000001", c))
            if len(recs) < 5:
                return None
            return pd.DataFrame(recs, columns=["date", "code", "close"])
        except Exception as e:                       # noqa: BLE001
            last_err = e
            time.sleep(0.5)
    print(f"[ONLINE] sh000001 腾讯取数失败: {last_err}")
    return None


def fetch_tencent_raw(codes, *, datalen: int = KLINE_BARS):
    """并发取腾讯前复权日线。返回 dict(df, ok, fails, lastdate, info)。"""
    codes = [c for c in codes if c]
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        raw = list(ex.map(lambda c: fetch_tencent_kline(c, datalen), codes))
    fails = [c for c, d in raw if d is None]
    ok_n = len(raw) - len(fails)
    recs, lastdate = [], ""
    for c, d in raw:
        if d is None:
            continue
        for _, row in d.iterrows():
            recs.append((row["date"], c, row["close"]))
        lastdate = max(lastdate, str(d["date"].max().date()))
    info = [f"[ONLINE] 腾讯前复权日线: {ok_n}/{len(codes)} 只成功, {len(recs)} 根, "
            f"最新 {lastdate}"]
    if fails:
        info.append(f"[ONLINE] 失败 {len(fails)} 只: {','.join(fails)}")
    df = None
    if recs:
        df = pd.DataFrame(recs, columns=["date", "code", "close"])
        df["code"] = df["code"].astype(str)
    return dict(df=df, ok=f"{ok_n}/{len(codes)}", fails=fails,
                lastdate=lastdate, info=info)


def tencent_quotes_ex(codes):
    """腾讯实时行情快照（GBK）。返回 {code: dict(px, date, prev)}。

    字段(~分隔): [3]=最新价 [4]=昨收 [30]=行情时间戳 YYYYMMDDHHMMSS。
    """
    try:
        syms = ",".join(_tencent_sym(c) for c in codes if c)
        txt = _http_get(TENCENT_QUOTE + syms, gbk=True, referer="https://gu.qq.com/")
        out = {}
        for line in txt.split("\n"):
            if "=" not in line or '"' not in line:
                continue
            key, val = line.split("=", 1)
            sym = key.strip().split("_")[-1]        # sh510300
            code = sym[2:] if len(sym) >= 8 else ""
            if len(code) != 6:
                continue
            p = val.strip().strip(";").strip('"').split("~")
            if len(p) < 6:
                continue
            try:
                px = float(p[3])
            except ValueError:
                continue
            if px <= 0:
                continue
            d = ""
            if len(p) > 30 and p[30]:
                ts = p[30]
                if len(ts) >= 8:
                    d = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
            try:
                prev = float(p[4])
            except ValueError:
                prev = None
            out[code] = dict(px=px, date=d, prev=prev, time=p[30][8:14] if len(p)>30 else "")
        return out
    except Exception:                                # noqa: BLE001
        return {}


def tencent_quotes(codes):
    """腾讯实时行情（盘中快照，GBK）。返回 {code: price}，失败返回空 dict。"""
    q = tencent_quotes_ex(codes)
    return {c: v["px"] for c, v in q.items() if v.get("px")}


# ------------------------------------------------- 前复权校正
def find_adj_csv(explicit: str = None):
    """挑数据最新的已核验前复权长历史 CSV。返回 (path, lastdate_str) 或 (None, None)。"""
    order = []
    if explicit:
        order.append(explicit)
    env = os.environ.get("ETF_ADJ_CSV")
    if env:
        order.append(env)
    order.extend(ADJ_CANDIDATES)
    best, best_end = None, ""
    for p in order:
        if not p or not os.path.exists(p):
            continue
        try:
            end = pd.read_csv(p, usecols=["date"], dtype={"date": str})["date"].max()
        except Exception:                      # noqa: BLE001
            continue
        if end > best_end:
            best, best_end = p, end
    return (best, best_end) if best else (None, None)


def _load_adj_base(path: str):
    """长历史 -> {code: pd.Series(date, close)}（前复权）。"""
    try:
        df = pd.read_csv(path, dtype={"code": str})
        df["date"] = pd.to_datetime(df["date"].astype(str), format="%Y%m%d")
        out = {}
        for c, g in df.groupby("code"):
            out[c] = g.sort_values("date").set_index("date")["close"].astype(float)
        return out
    except Exception:                                # noqa: BLE001
        return None


# 🔴 2026-11-30（Q2）：需要「T0 之后新分红补偿」的标的 —— 现金分红、且腾讯 qfq 为减法口径。
# 必须与 fetch_adj_long.py::CASH_DIV 的键保持一致；新增分红标的时两处同步。
# 为什么需要：拼接常数 m 在 T0 校准后不再变，若 T0 之后发生除息，不复权价真跌 D，
# 而 m 不会跟着变 ⇒ 拼接段里出现一根假的 −D/P 单日跌幅，直接喂动横20 与低吸信号。
#
# ⚠️ 512040 已移除（2026-11-30）：它的腾讯「不复权/前复权」不满足加法假设（实测 263 个
#    伪台阶），台阶检测永远走 implausible ⇒ 每次白跑 2 个请求 + 永久一条 ⚠ 行。
#    它仍在 CASH_DIV（手工表驱动等比重建），只是没有自动补偿。
DIV_CODES = ("510300", "511010")

# 断言：DIV_CODES 必须是 CASH_DIV 的子集，否则说明两处不同步（code-critic MINOR-c）
def _assert_div_codes():
    try:
        from fetch_adj_long import CASH_DIV
    except Exception:                                # noqa: BLE001
        return
    extra = set(DIV_CODES) - set(CASH_DIV)
    assert not extra, f"DIV_CODES 里 {extra} 不在 fetch_adj_long.CASH_DIV 中"


def _tencent_raw_close(code: str, datalen: int = 260):
    """腾讯**不复权**日K收盘 {Timestamp: close}（用于与 qfq 相减求分红台阶）。

    失败返回 None。只用于 DIV_CODES 的诊断，量很小（≤3 只）。
    """
    sym = _tencent_sym(code)
    # ⚠️ 末尾必须留逗号（qfq 槽位）：`...,day,,,260` 会被腾讯判为 bad params，
    #    `...,day,,,260,` 才返回不复权的 node["day"]。2026-11-30 实测。
    url = f"{TENCENT_KLINE}?param={sym},day,,,{datalen},"
    try:
        txt = _http_get(url, referer="https://gu.qq.com/")
        node = (json.loads(txt).get("data") or {}).get(sym) or {}
        rows = node.get("day")
        if not rows:
            return None
        out = {}
        for r in rows:
            if len(r) < 6:
                continue
            try:
                out[pd.Timestamp(str(r[0])[:10])] = float(r[2])
            except (TypeError, ValueError):
                continue
        return out or None
    except Exception:                                # noqa: BLE001
        return None


def _div_steps_probe(code: str, datalen: int = 260, t0=None):
    """腾讯「不复权 − 前复权」台阶 → (steps, why, pending_step)。

    why: "ok" 成功 / "unavailable" 取数失败 / "implausible" 双口径不满足加法假设（弃用）
         / "short_window" 取数窗口没覆盖到 T0 / "pending"|"ok_pending" 末根未定格已剔除
    pending_step: 被剔除的末根台阶（除息当天盘中），供调用方写进 info
    台阶 = 该日除息、每份现金分红 D（精确，见 div_util.steps_from_raw_qfq）。
    """
    raw = _tencent_raw_close(code, datalen=datalen)
    if not raw:
        return None, "unavailable", None
    code2, qdf = fetch_tencent_kline(code, datalen=datalen)
    if qdf is None or not len(qdf):
        return None, "unavailable", None
    q = {pd.Timestamp(d): float(c) for d, c in zip(qdf["date"], qdf["close"])}
    ks = sorted(set(raw) & set(q))
    if len(ks) < 30:
        return None, "unavailable", None
    try:
        from div_util import steps_from_raw_qfq, plausible
    except Exception:                                # noqa: BLE001
        return None, "missing_helper", None
    steps = steps_from_raw_qfq(ks, [raw[k] for k in ks], [q[k] for k in ks])
    # 上限随窗口长度折算（260 根 → 7 个），并做**形态**校验（diff 的唯一值个数必须与台阶数
    # 相称）。双口径不满足加法假设（如 512040 的温和漂移）⇒ 弃用，绝不能把噪声当分红。
    _diff = [raw[k] - q[k] for k in ks]
    if not plausible(steps, bars=len(ks), diff=_diff):
        return None, "implausible", None
    # 窗口必须覆盖到 T0：否则 T0 与窗口起点之间的除息会被静默漏补（code-critic 2026-11-30）
    if t0 is not None and len(ks) and ks[0] > pd.Timestamp(t0):
        return None, "short_window", None
    # 「当日盘中未定格」那根 K 上的台阶：盘中价随时在动，raw−qfq 的抖动会误报 ⇒ 本次不补偿，
    # 但要**明确告知**（原来静默丢弃，除息当天会既不加补偿、也不留任何痕迹）。
    # 收盘后那根已定格，正常保留。
    try:
        _in_sess, _bj = _trade_session_now()
        _today = pd.Timestamp(_bj.strftime("%Y-%m-%d"))
        if steps and steps[-1][0] == ks[-1] and ks[-1] >= _today and _in_sess:
            tail = steps[-1]
            return steps[:-1], "pending", tail
    except Exception:                                # noqa: BLE001
        pass
    return steps, "ok", None


def _post_t0_div_offsets(raw_by, t0_by):
    """T0 之后新除息「应补回的金额」→ ({code: Series(offset, index=date)}, notes)。

    offset_t = Σ_{T0 < τ ≤ t} D_τ，单位=元/份，与**不复权**价同纲（乘 m 后即为前复权口径）。
    【为什么是加法不是乘法】除息是不复权价的水平下移 D，经济上等价于持有者收到 D 现金；
    补回只需 +D，不需要按比例缩放 —— 这样对「盘中快照价」同样成立（快照也是不复权价）。
    【为什么只对 sina 源调用】腾讯兜底的 `res["df"]` 本身就是**前复权**序列，除息日没有
    跳空（这正是复权的定义）；再 +D 就是重复计一次分红，会造出一根 +D/P 的**假上跳**
    （code-critic 2026-11-30 实测：物理正确的行情会被抬到 +0.4417%）。
    """
    out, notes = {}, []
    unavail, implaus, short, missing_helper = [], [], [], []
    for c in [x for x in DIV_CODES if x in t0_by and x in raw_by]:
        # 窗口必须覆盖 T0 之前（T0 距今可能已 >260 根，例如长历史很久没更新）
        _bars = max(260, int((pd.Timestamp.now() - pd.Timestamp(t0_by[c])).days
                             / 365.0 * 244) + 80)
        steps, why, pending = _div_steps_probe(c, datalen=min(1600, _bars), t0=t0_by[c])
        if steps is None:
            ({"unavailable": unavail, "implausible": implaus,
              "short_window": short, "missing_helper": missing_helper}.get(why, unavail)).append(c)
            continue
        if pending is not None:
            notes.append(f"⚠ {c} 今日（{pending[0]:%Y-%m-%d}）盘中有台阶 {pending[1]:g}，"
                         f"疑当日除息但价格未定格，本次未补偿；收盘后重跑即会补上")
        evs = [(d, D) for d, D in steps if d > t0_by[c]]
        if not evs:
            continue
        raw = raw_by.get(c)
        if raw is None or not len(raw):
            continue
        off = pd.Series(0.0, index=raw.index)
        for d, D in evs:
            off[raw.index >= d] += D
        out[c] = off
        notes.append(f"{c} T0({t0_by[c]:%Y-%m-%d}) 后检测到 "
                     + "、".join(f"{d:%Y-%m-%d} 除息 {D:g}" for d, D in evs)
                     + "，已按不复权价补回（否则会留下一根假跌幅）")
    # 合并成最多两行，避免同一条网络故障把 info 刷满（腾讯 501 限流时三只会一起失败）
    if missing_helper:
        notes.append("⚠ 分红台阶检测组件不可用，未补偿 " + ",".join(missing_helper))
    if unavail:
        notes.append(f"⚠ 分红台阶检测不可用（腾讯接口不可用或无有效数据）："
                     f"{','.join(unavail)}；T0 后若这些标的除息，动横会有假跌幅 —— "
                     f"恢复后重跑 fetch_adj_long.py 更新长历史")
    if implaus:
        notes.append(f"⚠ {','.join(implaus)} 的腾讯双口径不满足加法假设，台阶检测不适用；"
                     f"该标的 T0 后除息无自动防护，分红表须人工维护")
    if short:
        notes.append(f"⚠ {','.join(short)} 取数窗口未覆盖到 T0，T0 与窗口起点之间的除息"
                     f"可能漏补；请重跑 fetch_adj_long.py")
    return out, notes


def fetch_online(codes, *, adj_csv=None, datalen: int = KLINE_BARS,
                 cache=True, cache_tag=None, live_quote=True):
    """在线日线（默认 = 新浪不复权 × 前复权因子校正）。

    返回 dict:
      df      : 长表 (date, code, close) —— 已按前复权因子校正
      ok      : 成功只数 / 总数
      fails   : 失败代码列表
      src     : 数据源标签（写进报告页眉）
      live    : 最后一根是否为盘中实时快照
      lastdate: 数据最新日期
      factors : {code: 复权因子}（=1 表示无近期分红/拆分）
      info    : 诊断信息行
    """
    codes = [c for c in codes if c]
    if not codes:
        return dict(df=None, ok="0/0", fails=[], src="在线(空池)", live=False,
                    lastdate=None, factors={}, info=["[ONLINE] 池为空"])
    # ---- 数据源选择：新浪（本地可达）优先；整体不可达时兜底腾讯（云端可达）----
    sample_sym = _tencent_sym(codes[0])
    if _sina_reachable(sample_sym):
        res = fetch_online_raw(codes, datalen=datalen)
        family = "sina"
    else:
        res = dict(df=None, ok="0/0", fails=list(codes), lastdate="",
                   info=["[ONLINE] 新浪不可达（疑似境外 IP 被拦），改用腾讯兜底"])
        family = None
    info = list(res["info"])
    if res["df"] is None:
        tres = fetch_tencent_raw(codes, datalen=datalen)
        if tres["df"] is not None:
            res = tres
            family = "tencent"
        else:
            return dict(df=None, ok=res["ok"], fails=(res["fails"] + tres["fails"]),
                        src="新浪+腾讯 在线均失败", live=False, lastdate=None,
                        factors={}, info=info + tres["info"])

    # ---- 前复权因子：F(T0) = 不复权(T0) / 前复权(T0)，T0 = 与长历史的最后共有时 ----
    adj_path, adj_end = find_adj_csv(adj_csv)
    base = _load_adj_base(adj_path) if adj_path else None
    mult, factors, adj_note_codes, t0_by = {}, {}, [], {}
    if base:
        raw_by = {c: g.sort_values("date").set_index("date")["close"].astype(float)
                  for c, g in res["df"].groupby("code")}
        for c in codes:
            s_raw = raw_by.get(c)
            s_q = base.get(c)
            m, repF = 1.0, 1.0
            if s_raw is not None and s_q is not None and len(s_raw) and len(s_q):
                common = s_raw.index.intersection(s_q.index)
                if len(common):
                    t0 = common[-1]
                    q0, r0 = float(s_q.loc[t0]), float(s_raw.loc[t0])
                    if q0 > 0 and r0 > 0:
                        t0_by[c] = t0
                        if family == "sina":
                            m, repF = q0 / r0, r0 / q0   # 不复权→前复权: 乘 adj/raw
                        else:
                            m, repF = q0 / r0, q0 / r0    # 前复权对齐长历史基准(T0)
            mult[c], factors[c] = m, repF
            if abs(repF - 1.0) > 1e-6:
                adj_note_codes.append(f"{c}(F={repF:.4f})")
        if adj_note_codes:
            info.append(f"[ONLINE] 已按前复权因子对齐长历史基准(T0={adj_end}): "
                        f"{', '.join(adj_note_codes)}")
        # 长历史新鲜度：T0 距今超过 35 天则新事件可能未被吸收
        if adj_end:
            end_d = pd.to_datetime(str(adj_end))
            gap = res["df"]["date"].max() - end_d
            if gap > pd.Timedelta(days=35):
                info.append(f"[ONLINE] ⚠ 前复权长历史({adj_end})已过期 {gap.days} 天，"
                            f"期间若有新的分红/拆分，动横口径会有偏差；"
                            f"建议恢复后重跑 fetch_adj_long.py")
    else:
        mult = {c: 1.0 for c in codes}
        factors = {c: 1.0 for c in codes}
        info.append("[ONLINE] ⚠ 未找到已核验的前复权长历史 CSV，本次按原始口径"
                    "（分红/拆分窗口内动横会有偏差）")

    df = res["df"].copy()
    df["_m"] = df["code"].map(mult).astype(float)
    df["close"] = df["close"] * df["_m"]
    df = df.drop(columns=["_m"])

    # ---- 🔴 2026-11-30（Q2）：T0 之后的新分红补偿（先算，最后统一施加）----
    # 只算 offset、不立刻改 df：盘中快照/补K线还会覆写 close，必须等它们写完再一次性 +offset，
    # 否则快照那一行会漏补偿（快照价同样是不复权价，也要 +D）。
    # ⚠️ **只在 family=="sina"（不复权源）时补偿**：腾讯兜底是 qfq 前复权序列，
    #    它在除息日**没有跳空**（这是复权的定义），再 +D 就是重复计一次分红。
    div_off, div_notes = ({}, [])
    if base and t0_by and family == "sina":
        try:
            div_off, div_notes = _post_t0_div_offsets(raw_by, t0_by)
        except Exception as _e:                      # noqa: BLE001
            div_notes = [f"⚠ T0 后分红补偿失败（{_e!r}），本次未补偿；"
                         f"T0 后若有除息动横会有假跌幅"]
    elif base and t0_by and family == "tencent":
        div_notes = ["腾讯兜底走前复权序列，除息日无跳空，不做 +D 补偿"
                     "（代价：T0 后若有除息，收益口径不含该笔分红，量级 ≤1%）"]
    for _t in div_notes:
        info.append("[ONLINE] " + _t)

    # ---- 盘中实时 / 收盘后空窗期补全 ----
    in_session, bj = _trade_session_now()
    today_str = bj.strftime("%Y-%m-%d")
    lastdate = res["lastdate"]
    live = False
    appended = False
    quote_times = {}
    if live_quote:
        q_ex = (sina_quotes_ex if family == "sina" else tencent_quotes_ex)(codes)
        # Validate each instrument independently. Partial K-line rollovers are normal.
        import math
        from datetime import datetime
        # The network request itself can span a quote update.
        _, received = _trade_session_now()
        live = in_session and lastdate == today_str
        today = pd.Timestamp(today_str)
        new_rows = []
        if bj.weekday() < 5 and (bj.hour, bj.minute) >= (9, 25):
            for c in codes:
                v = q_ex.get(c) or {}
                if v.get("date") != today_str:
                    continue
                try:
                    tm = str(v["time"]).replace(":", "")
                    if len(tm) != 6 or not tm.isdigit():
                        continue
                    at = datetime.strptime(tm, "%H%M%S").time()
                    px = float(v["px"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not math.isfinite(px) or px <= 0 or tm < "092500" or at > received.time():
                    continue
                mask = (df["code"] == c) & (df["date"] == today)
                # After the close prefer the published daily candle. A fallback
                # must carry a closing timestamp, never a pre-close quote.
                if not in_session and (tm < "150000" or mask.any()):
                    continue
                if mask.any():
                    df.loc[mask, "close"] = px * mult[c]
                else:
                    new_rows.append((today, c, px * mult[c]))
                quote_times[c] = tm
        if new_rows:
            df = pd.concat([df, pd.DataFrame(new_rows, columns=["date", "code", "close"])],
                           ignore_index=True)
        if quote_times:
            lastdate = today_str
            live, appended = in_session, not in_session
            info.append(f"[ONLINE] {len(quote_times)} 只使用已核验的"
                        + ("盘中快照" if live else "收盘快照"))
    if adj_end:
        age = (pd.Timestamp(lastdate) - pd.Timestamp(str(adj_end))).days
        info.append(f"[ONLINE] 前复权基准 {adj_end}，与行情相隔 {age} 个自然日")

    # ---- T0 后分红补偿：所有写价动作（含快照/补K线）都完成后统一施加 ----
    if div_off:
        for c, off in div_off.items():
            sub = df["code"] == c
            if not sub.any():
                continue
            try:
                add = off.reindex(df.loc[sub, "date"].values,
                                  method="ffill").fillna(0.0).values
            except (ValueError, TypeError):
                continue
            df.loc[sub, "close"] = (df.loc[sub, "close"].astype(float)
                                    + add * mult.get(c, 1.0))

    # 当日缓存（供失败回退时复用）
    if cache and df is not None:
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            tag = cache_tag or today_str
            df.to_csv(os.path.join(CACHE_DIR, f"online_adj_{tag}.csv"),
                      index=False, encoding="utf-8-sig")
        except Exception as e:                       # noqa: BLE001
            info.append(f"[ONLINE] 缓存写入失败(忽略): {e}")

    src = (f"{_src_label(family)} 日线(在线, 前复权校正, {'盘中实时' if live else ('已收盘·快照补全' if appended else '已收盘')})"
           if base else f"{_src_label(family)} 日线(在线, 原始口径)")
    return dict(df=df, ok=res["ok"], fails=res["fails"], src=src, live=live,
                lastdate=lastdate, factors=factors, info=info, aligned=sorted(t0_by),
                quote_times=quote_times, adj_end=adj_end)


def load_cache(tag=None):
    """读取当日在线缓存(失败回退用)。"""
    if tag is None:
        bj = pd.Timestamp.now(tz="UTC").tz_convert("Asia/Shanghai")
        tag = bj.strftime("%Y-%m-%d")
    p = os.path.join(CACHE_DIR, f"online_adj_{tag}.csv")
    if not os.path.exists(p):
        return None
    try:
        df = pd.read_csv(p, dtype={"code": str})
        df["date"] = pd.to_datetime(df["date"])
        return df
    except Exception:                                # noqa: BLE001
        return None


# ------------------------------------------------- 美股指数（净值曲线对比用）
NDX_SYMBOL = "^IXIC"         # 纳斯达克综合指数(Yahoo)
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart"


def fetch_us_index(symbol: str = NDX_SYMBOL, beg: str = None, end: str = None):
    """美股指数日线(Yahoo Finance chart 接口, 免费无密钥)。返回 DataFrame(date, close) 或 None。

    Yahoo 的 ^IXIC = 纳斯达克综合指数。时间戳为 UTC, 转成日期后与 A 股交易日按公历日对齐
    （美股收盘日与北京日期基本同日，少数跨日夜盘差一天；仅作曲线对比、不参与信号计算）。
    """
    import time as _time
    try:
        t1 = int(_time.mktime(_time.strptime(beg, "%Y-%m-%d")))
        t2 = int(_time.mktime(_time.strptime(end, "%Y-%m-%d")) + 86400)
    except Exception:                                # noqa: BLE001
        return None
    url = (f"{YAHOO_URL}/{symbol}?period1={t1}&period2={t2}&interval=1d")
    try:
        import urllib.request as _ur
        req = _ur.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with _ur.urlopen(req, timeout=20) as r:
            import json as _json
            d = _json.load(r)
        res = (d.get("chart") or {}).get("result") or []
        if not res:
            return None
        item = res[0]
        ts = item.get("timestamp") or []
        closes = (item.get("indicators") or {}).get("quote", [{}])[0].get("close")
        if not ts or not closes:
            return None
        recs = [(pd.Timestamp(t, unit="s", tz="UTC").date(), c)
                for t, c in zip(ts, closes) if c is not None]
        df = pd.DataFrame(recs, columns=["date", "close"])
        df["date"] = pd.to_datetime(df["date"])
        return df
    except Exception:                                # noqa: BLE001
        return None

# ------------------------------------------------- 中证指数日线（指数口径 MA200）
def fetch_csindex_daily(code: str = "931052", beg: str = "2024-01-01",
                        end: str = None, timeout: int = 20):
    """中证指数日线（如 931052 中证国信价值）。

    源优先中证指数官网(csindex.com.cn, 官方、含 OHLC)，失败回退东方财富
    (secid=2.<code>, 中证指数市场号 2)。返回 DataFrame(date, close)，失败返回 None。
    结果缓存到 out/csindex_<code>.csv：断网时回退缓存（并标注）。
    """
    import datetime as _dt
    if not end:
        end = _dt.date.today().strftime("%Y%m%d")
    b = str(beg).replace("-", "")[:8]
    e = str(end).replace("-", "")[:8]
    recs = None
    # --- 1) 中证指数官网 ---
    try:
        import urllib.request as _ur
        import urllib.parse as _up
        q = _up.urlencode({"indexCode": code, "startDate": b, "endDate": e})
        req = _ur.Request(f"{CSINDEX_URL}?{q}",
                          headers={"User-Agent": "Mozilla/5.0"})
        with _ur.urlopen(req, timeout=timeout) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
        rows = (j or {}).get("data") or []
        out = []
        for it in rows:
            d = str(it.get("tradeDate") or "")[:8]
            c = it.get("close")
            if len(d) == 8 and c is not None:
                out.append((pd.Timestamp(f"{d[:4]}-{d[4:6]}-{d[6:]}"), float(c)))
        if len(out) >= 60:
            recs = out
    except Exception:                                # noqa: BLE001
        recs = None
    # --- 2) 东方财富兜底 ---
    if recs is None:
        try:
            import urllib.request as _ur
            url = (f"{EM_KLINE_URL}?secid=2.{code}&fields1=f1,f2,f3&fields2=f51,f53"
                   f"&klt=101&fqt=0&beg={b}&end={e}")
            req = _ur.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with _ur.urlopen(req, timeout=timeout) as r:
                j = json.loads(r.read().decode("utf-8", "replace"))
            kl = ((j or {}).get("data") or {}).get("klines") or []
            out = []
            for line in kl:
                parts = str(line).split(",")
                if len(parts) >= 2:
                    out.append((pd.Timestamp(parts[0]), float(parts[1])))
            if len(out) >= 60:
                recs = out
        except Exception:                            # noqa: BLE001
            recs = None
    cache = CSINDEX_CACHE.format(code=code)
    if recs:
        df = pd.DataFrame(recs, columns=["date", "close"]).drop_duplicates("date")
        df = df.sort_values("date").reset_index(drop=True)
        try:
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            df.assign(date=df["date"].dt.strftime("%Y-%m-%d")).to_csv(
                cache, index=False)
        except Exception:                            # noqa: BLE001
            pass
        return df
    # --- 3) 断网回退缓存 ---
    try:
        if os.path.exists(cache):
            df = pd.read_csv(cache)
            df["date"] = pd.to_datetime(df["date"])
            return df.sort_values("date").reset_index(drop=True)
    except Exception:                                # noqa: BLE001
        pass
    return None


def index_ma_dev(code: str = "931052", ma: int = 200, beg: str = "2024-01-01"):
    """指数相对自身 MA200 的偏离。返回 dict(code, date, close, ma, dev) 或 None。"""
    df = fetch_csindex_daily(code, beg)
    if df is None or len(df) < ma:
        return None
    s = df.set_index("date")["close"].astype(float).dropna()
    m = s.rolling(ma).mean()
    if pd.isna(m.iloc[-1]):
        return None
    return dict(code=code, date=s.index[-1].strftime("%Y-%m-%d"),
                close=float(s.iloc[-1]), ma=float(m.iloc[-1]),
                dev=float(s.iloc[-1] / m.iloc[-1] - 1.0) * 100.0,
                bars=int(len(s)))

