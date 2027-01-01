#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.0 规则回测：与 tools/backtest_rules.py 同一份日 K（tools/.bt_bars.json.gz），
只把规则换成 v2.0：D1 收盘突破、F6 放量滞涨（突破档）、F7 高位翻倍（异动档）、
F8 近120日跌幅>50%、分数上限 10。输出 tools/.bt_result_v2.json。

用法：python3 tools/backtest_v2.py [limit]
"""
import json, gzip, os, sys, time, statistics as st
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BARS = os.path.join(ROOT, "tools/.bt_bars.json.gz")
OUT = os.path.join(ROOT, "tools/.bt_result_v2.json")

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
    """t 日收盘后按 v2.0 规则打分；返回 dict 或 {'blocked': 原因}"""
    if t + 1 < R["minBars"]:
        return None
    close = [r[2] for r in rows]; high = [r[3] for r in rows]; low = [r[4] for r in rows]; vol = [r[5] for r in rows]
    ret20 = pct(close[t], close[t - 20])
    if ret20 > R["ret20Max"]:
        return {"blocked": "ret20"}
    if nmc_yi < 20:
        return {"blocked": "floatmv"}
    ret120 = pct(close[t], close[max(0, t - 120)]) if t >= 120 else None
    if ret120 is not None and ret120 <= -50:
        return {"blocked": "F8"}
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
        peak = max(peak, c); dd = max(dd, pct(peak, c))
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
    d1 = close[t] >= priorHigh                      # v2.0：只看收盘
    d1t = (not d1) and high[t] >= priorHigh          # 盘中试压，不进候选
    if d1:
        hits.append("D1"); score += W["D1"]
    else:
        distHigh = pct(priorHigh, close[t])
        if distHigh <= R["nearHigh"]:
            hits.append("D2"); score += W["D2"]
    # D1c：以「突破前的前高」为基准（去掉突破后两日的高点），连续 3 日收盘都站在其上
    preHigh3 = max(high[max(0, t - 42):t - 2]) if t >= 3 else priorHigh
    d1c = bool(d1 and t >= 2 and close[t - 1] >= preHigh3 and close[t - 2] >= preHigh3)
    wAvgVol = sum(vol[winStart:winEnd + 1]) / max(1, (winEnd - winStart + 1))
    recentAvg = sum(vol[t - 2:t + 1]) / 3
    if wAvgVol and recentAvg >= wAvgVol * R["e1Mult"]:
        hits.append("E1"); score += W["E1"]
    turn = vol[t] / fs * 100 if fs else None
    if turn is not None and R["tMin"] <= turn <= R["tMax"]:
        hits.append("E2"); score += W["E2"]
    score = min(10.0, score)
    bHit = ("B1" in hits) or ("B2" in hits)
    tier = ""
    if score >= 6 and bHit:
        tier = "突破候选" if d1 else "异动观察"
    # F6 放量滞涨：只砍突破档
    avg5 = sum(vol[t - 5:t]) / 5 if t >= 5 else 0
    stagnant = (pct(close[t], close[t - 1]) < 1) and avg5 and vol[t] > avg5 * 1.5
    if tier == "突破候选" and stagnant:
        return {"blocked": "F6"}
    # F7 高位翻倍：只砍异动档
    if tier == "异动观察" and ret120 is not None and ret120 >= 120:
        return {"blocked": "F7"}
    pct_t = pct(close[t], close[t - 1])
    return dict(tier=tier, score=score, hits=hits, anom=anom, priorHigh=priorHigh, wMin=wMin,
                d1=d1, d1t=d1t, d1c=d1c, amp=amp, turn=turn, ret120=ret120, ret20=ret20, ret60=ret60,
                stagnant=stagnant, pct_t=pct_t,
                exec_risk=("一字" if (pct_t >= 9.8 and high[t] == low[t]) else "涨停" if pct_t >= 9.8 else ""))


def main(limit=None):
    t0 = time.time()
    with gzip.open(BARS, "rt", encoding="utf-8") as f:
        D = json.load(f)
    bars, info = D["bars"], D["info"]
    codes = list(bars.keys())
    if limit:
        codes = codes[:limit]
    recs, blocked = [], defaultdict(int)
    for n, code in enumerate(codes):
        rows = bars[code]
        if len(rows) < 140:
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
        for t in range(130, len(rows) - 6):
            ev = evaluate(rows, t, fs, nmc_yi)
            if not ev:
                continue
            if ev.get("blocked"):
                blocked[ev["blocked"]] += 1
                continue
            if not ev["tier"]:
                continue
            f1 = pct(close[t + 1], close[t]); f3 = pct(close[t + 3], close[t]); f5 = pct(close[t + 5], close[t])
            mfe = max(pct(rows[i][3], close[t]) for i in range(t + 1, t + 6))
            mae = min(pct(rows[i][4], close[t]) for i in range(t + 1, t + 6))
            fb3 = min(close[t + 1:t + 4]) < ev["priorHigh"] if ev["d1"] else None
            recs.append(dict(code=code, date=rows[t][0], tier=ev["tier"], score=round(ev["score"], 1),
                             d1c=ev["d1c"], d1t=ev["d1t"], stagnant=bool(ev["stagnant"]), ret120=ev["ret120"],
                             ret20=ev["ret20"], turn=round(ev["turn"], 2) if ev["turn"] is not None else None,
                             exec_risk=ev["exec_risk"],
                             f1=round(f1, 2), f3=round(f3, 2), f5=round(f5, 2),
                             mfe=round(mfe, 2), mae=round(mae, 2), fb3=fb3))
        if n % 500 == 0:
            print("scanned", n, "recs", len(recs), round(time.time() - t0), flush=True)
    idx = load_index()
    for r in recs:
        b = idx.get(r["date"])
        r["ex1"] = round(r["f1"] - b[0], 2) if b else None
        r["ex3"] = round(r["f3"] - b[1], 2) if b else None
        r["ex5"] = round(r["f5"] - b[2], 2) if b else None
        r["year"] = r["date"][:4]
    json.dump({"meta": {"made": time.strftime("%Y-%m-%d %H:%M:%S"), "n": len(recs), "stocks": len(codes), "blocked": dict(blocked)},
               "recs": recs}, open(OUT, "w", encoding="utf-8"), ensure_ascii=False)
    print("records", len(recs), "blocked", dict(blocked), "saved", OUT, round(time.time() - t0), "s", flush=True)
    return recs


def load_index():
    """中证1000 未来 1/3/5 日涨跌，按日期查表（与 backtest_rules.py 共用缓存）"""
    path = os.path.join(ROOT, "tools/.bt_index.json.gz")
    with gzip.open(path, "rt", encoding="utf-8") as f:
        d = json.load(f)
    dates = sorted(d["zz1000"].keys())
    out = {}
    for i, c in enumerate(dates):
        if i + 5 >= len(dates):
            continue
        z = d["zz1000"]
        out[c] = (pct(z[dates[i + 1]], z[c]), pct(z[dates[i + 3]], z[c]), pct(z[dates[i + 5]], z[c]))
    return out


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else None)
