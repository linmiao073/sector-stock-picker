#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""规则回测：用全 A 股日 K 复现 index.html 的 scoreStock 打分，再对比「改进项」是否真的更好。

阶段：
  1) tools/bt_data.py 已把 4972 只个股日 K 落到 tools/.bt_bars.json.gz（700 根，2024-02 起）
  2) 本脚本逐日复算规则，记录信号与未来 1/3/5 日收益、假突破、MFE/MAE
  3) 输出 tools/.bt_result.json 与控制台分层统计

改进项（对照首份材料）：
  P1 突破看收盘价 + 连续 3 日站稳（原实现允许盘中触及）
  P3 触压次数（近 60 日触及前高 0.995 以上的天数）与低点抬高
  P4 回踩缩量 / 放量滞涨
  P5 位置过滤（近 120 日涨幅 >80% 视为高位）
"""
import json, gzip, os, sys, re, time, statistics as st
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BARS = os.path.join(ROOT, "tools/.bt_bars.json.gz")
OUT = os.path.join(ROOT, "tools/.bt_result.json")

R = dict(rangeWin=15, rangeMax=8, ddMax=8, ret60Max=30, anomalyWin=10, anomalyPct=4, volMult=1.8,
         maTol=0.99, closeToMa5=0.98, highWin=40, nearHigh=3, e1Mult=1.2, tMin=1, tMax=20,
         ret20Max=30, minBars=60)
W = dict(A1=1, A2=1, A3=1, B1=1, B2=1, B3=1, C1=.5, C2=.5, C3=.5, D1=1.5, D2=.5, E1=.5, E2=.5)


def pct(a, b):
    return (a / b - 1) * 100 if b else 0.0


def ma(arr, i, n):
    if i + 1 < n:
        return None
    return sum(arr[i - n + 1:i + 1]) / n


def evaluate(rows, t, fs, nmc_yi):
    """在 t 日收盘后按现状规则打分。fs=流通股数(股)。返回 dict 或 None（被硬过滤）"""
    if t + 1 < R["minBars"]:
        return None
    close = [r[2] for r in rows]; high = [r[3] for r in rows]; low = [r[4] for r in rows]; vol = [r[5] for r in rows]
    ret20 = pct(close[t], close[t - 20])
    if ret20 > R["ret20Max"]:
        return {"blocked": "ret20"}
    if nmc_yi < 20:
        return {"blocked": "floatmv"}
    hits, score = [], 0.0

    anom = -1
    for i in range(t - R["anomalyWin"] + 1, t + 1):
        if i < 1:
            continue
        if pct(close[i], close[i - 1]) >= R["anomalyPct"] and vol[i] >= vol[i - 1] * R["volMult"]:
            anom = i
            break
    winEnd = anom - 1 if anom >= 0 else t - 1
    winStart = max(0, winEnd - R["rangeWin"] + 1)
    wc = close[winStart:winEnd + 1]
    if not wc:
        return None
    wMax, wMin = max(wc), min(wc)
    amp = pct(wMax, wMin)
    peak, dd = wc[0], 0.0
    for c in wc:
        peak = max(peak, c)
        dd = max(dd, pct(peak, c))
    ret60 = pct(close[t], close[max(0, t - 60)])
    for k, ok in (("A1", amp <= R["rangeMax"]), ("A2", dd <= R["ddMax"]), ("A3", ret60 < R["ret60Max"])):
        if ok:
            hits.append(k); score += W[k]
    if anom >= 0:
        hits += ["B1", "B2"]; score += 2
        after = close[anom + 1:t + 1]
        lowOk = (not after) or min(after) >= wMin * 0.995
        steady = close[t] >= close[t - 1] * 0.995
        if lowOk and steady:
            hits.append("B3"); score += 1
    m5, m10, m20 = ma(close, t, 5), ma(close, t, 10), ma(close, t, 20)
    if m5 is not None and m10 is not None and m5 >= m10:
        hits.append("C1"); score += W["C1"]
    if m10 is not None and m20 is not None and m10 >= m20 * R["maTol"]:
        hits.append("C2"); score += W["C2"]
    if m5 is not None and close[t] >= m5 * R["closeToMa5"]:
        hits.append("C3"); score += W["C3"]
    priorHigh = max(high[max(0, t - R["highWin"]):t])
    d1_intra = high[t] >= priorHigh
    d1_close = close[t] >= priorHigh
    if d1_intra or d1_close:
        hits.append("D1"); score += W["D1"]
    else:
        distHigh = pct(priorHigh, close[t])
        if distHigh <= R["nearHigh"]:
            hits.append("D2"); score += W["D2"]
    wAvgVol = sum(vol[winStart:winEnd + 1]) / max(1, (winEnd - winStart + 1))
    recentAvg = sum(vol[t - 2:t + 1]) / 3
    if wAvgVol and recentAvg >= wAvgVol * R["e1Mult"]:
        hits.append("E1"); score += W["E1"]
    turn = vol[t] / fs * 100 if fs else None
    if turn is not None and R["tMin"] <= turn <= R["tMax"]:
        hits.append("E2"); score += W["E2"]
    bHit = ("B1" in hits) or ("B2" in hits)
    tier = "none"
    if score >= 6 and bHit:
        tier = "突破候选" if "D1" in hits else "异动观察"
    return dict(tier=tier, score=score, hits=hits, anom=anom, priorHigh=priorHigh, wMin=wMin,
                d1_intra=d1_intra, d1_close=d1_close, amp=amp, turn=turn,
                ret120=pct(close[t], close[max(0, t - 120)]) if t >= 120 else None,
                ret20=ret20, ret60=ret60)


def extra(rows, t, ev):
    """改进项所需的额外指标"""
    close = [r[2] for r in rows]; high = [r[3] for r in rows]; low = [r[4] for r in rows]; vol = [r[5] for r in rows]
    ph = ev["priorHigh"]
    # 触压次数：近 60 日（不含当日）触及前高 99.5% 以上的天数
    touch = sum(1 for i in range(max(0, t - 60), t) if high[i] >= ph * 0.995)
    # 低点抬高：近 10 日最低 > 前 20 日最低
    low_rise = min(low[max(0, t - 10):t]) > min(low[max(0, t - 30):max(1, t - 10)])
    # 放量滞涨
    avg5 = sum(vol[t - 5:t]) / 5 if t >= 5 else None
    stagnant = (pct(close[t], close[t - 1]) < 1) and avg5 and vol[t] > avg5 * 1.5
    # 回踩缩量：异动日之后的下跌日均量 / 上涨日均量
    vol_dry = None
    a = ev["anom"]
    if a >= 0 and t - 1 > a:
        down, up = [], []
        for i in range(a + 1, t + 1):
            (down if close[i] < close[i - 1] else up).append(vol[i])
        if down and up:
            up_avg = sum(up) / len(up)
            if up_avg > 0:
                vol_dry = (sum(down) / len(down)) / up_avg
    return dict(touch=touch, low_rise=low_rise, stagnant=stagnant, vol_dry=vol_dry)


def confirm3(rows, t, ev):
    """P1：连续 3 日收盘站在突破位（前高）上方"""
    close = [r[2] for r in rows]
    ph = ev["priorHigh"]
    if t < 2:
        return False
    return close[t] >= ph and close[t - 1] >= ph and close[t - 2] >= ph


def main(limit=None):
    t0 = time.time()
    with gzip.open(BARS, "rt", encoding="utf-8") as f:
        D = json.load(f)
    bars, info = D["bars"], D["info"]
    codes = list(bars.keys())
    if limit:
        codes = codes[:limit]
    recs = []
    for n, code in enumerate(codes):
        rows = bars[code]
        n_bars = len(rows)
        if n_bars < 140:
            continue
        mi = info.get(code) or {}
        try:
            nmc_yi = float(mi.get("nmc") or 0) / 10000.0
            price = float(mi.get("price") or 0)
        except (TypeError, ValueError):
            continue
        fs = (nmc_yi * 1e8) / price if price else None
        if not fs:
            continue
        close = [r[2] for r in rows]
        for t in range(130, n_bars - 6):
            ev = evaluate(rows, t, fs, nmc_yi)
            if not ev or ev.get("blocked") or ev["tier"] == "none":
                continue
            if not (4.5 <= ev["score"]):
                continue
            ex = extra(rows, t, ev)
            f1 = pct(close[t + 1], close[t]); f3 = pct(close[t + 3], close[t]); f5 = pct(close[t + 5], close[t])
            mfe = max(pct(rows[i][3], close[t]) for i in range(t + 1, t + 6))
            mae = min(pct(rows[i][4], close[t]) for i in range(t + 1, t + 6))
            fb3 = min(close[t + 1:t + 4]) < ev["priorHigh"] if ev["d1_intra"] or ev["d1_close"] else None
            recs.append(dict(code=code, date=rows[t][0], tier=ev["tier"], score=round(ev["score"], 1),
                             d1i=ev["d1_intra"], d1c=ev["d1_close"], conf3=confirm3(rows, t, ev),
                             touch=ex["touch"], low_rise=ex["low_rise"], stagnant=ex["stagnant"],
                             vol_dry=ex["vol_dry"], ret120=ev["ret120"], ret60=ev["ret60"], ret20=ev["ret20"],
                             turn=round(ev["turn"], 2) if ev["turn"] is not None else None,
                             f1=round(f1, 2), f3=round(f3, 2), f5=round(f5, 2), mfe=round(mfe, 2), mae=round(mae, 2), fb3=fb3))
        if n % 500 == 0:
            print("scanned", n, "recs", len(recs), round(time.time() - t0), flush=True)
    idx = load_index()
    for r in recs:
        b = idx.get(r["date"])
        r["ex1"] = r["f1"] - b[0] if b else None
        r["ex3"] = r["f3"] - b[1] if b else None
        r["ex5"] = r["f5"] - b[2] if b else None
        r["year"] = r["date"][:4]
    json.dump({"meta": {"made": time.strftime("%Y-%m-%d %H:%M:%S"), "n": len(recs), "stocks": len(codes)}, "recs": recs},
              open(OUT, "w", encoding="utf-8"), ensure_ascii=False)
    print("records", len(recs), "saved", OUT, round(time.time() - t0), "s", flush=True)
    return recs


def load_index():
    """中证1000 / 沪深300 未来 1/3/5 日收益，按日期查表"""
    path = os.path.join(ROOT, "tools/.bt_index.json.gz")
    if os.path.exists(path):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            d = json.load(f)
    else:
        import urllib.request
        UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
        d = {}
        for name, s in (("zz1000", "sh000852"), ("hs300", "sh000300")):
            url = ("https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData"
                   f"?symbol={s}&scale=240&ma=no&datalen=700")
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/", "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            m = re.search(r"var _=\((.*)\);", raw.decode("utf-8", "ignore"), re.S)
            arr = json.loads(m.group(1))
            d[name] = {x["day"]: float(x["close"]) for x in arr}
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(d, f)
    dates = sorted(d["zz1000"].keys())
    pos = {c: i for i, c in enumerate(dates)}
    out = {}
    for i, c in enumerate(dates):
        if i + 5 >= len(dates):
            continue
        z, h = d["zz1000"], d["hs300"]
        out[c] = (pct(z[dates[i + 1]], z[c]), pct(z[dates[i + 3]], z[c]), pct(z[dates[i + 5]], z[c]))
    return out


def agg(recs, key=None):
    n = len(recs)
    if not n:
        return dict(n=0)
    f = lambda k: [r[k] for r in recs if r.get(k) is not None]
    a = dict(n=n,
             f1=st.mean(f("f1")) if f("f1") else None,
             f3=st.mean(f("f3")) if f("f3") else None,
             f5=st.mean(f("f5")) if f("f5") else None,
             win1=100 * sum(1 for x in f("f1") if x > 0) / len(f("f1")) if f("f1") else None,
             ex1=st.mean(f("ex1")) if f("ex1") else None,
             mfe=st.mean(f("mfe")) if f("mfe") else None,
             mae=st.mean(f("mae")) if f("mae") else None)
    fb = [r["fb3"] for r in recs if r.get("fb3") is not None]
    a["fb3"] = 100 * sum(1 for x in fb if x) / len(fb) if fb else None
    a["nfb"] = len(fb)
    return a


if __name__ == "__main__":
    lim = int(sys.argv[1]) if len(sys.argv) > 1 else None
    recs = main(lim)
