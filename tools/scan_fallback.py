#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
「板块优先选股」备用取数脚本（东方财富妙想连接器不可用时使用）
数据源：新浪财经（板块列表 / 成分股 / 日K线）。
口径说明：
  - 板块近 5 日 / 近 20 日涨跌幅 = 成交额前 20 只成分股等权平均（近似值）
  - 个股日K线来自新浪（不含当日），当日 bar 用新浪成分股实时行情补齐
  - B2「异动日成交额 ≥ 前一日 1.8 倍」用成交量倍数代替
用法：python3 tools/scan_fallback.py [slot]   slot ∈ 盘前名单/早盘确认/尾盘确认
输出：tools/.push_tmp.json（可用 tools/publish_push.py 发布）
"""
import json, re, sys, time, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import urllib.request, gzip

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
ROOT = "/home/user/Doubao/chats/38462448743233026/sector-stock-picker-web"
SINA = "https://vip.stock.finance.sina.com.cn"
KL = "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData?symbol={S}&scale=240&ma=no&datalen=70"


def get(url, gbk=False, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/", "Accept-Encoding": "gzip"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw.decode("gbk" if gbk else "utf-8", "ignore")
        except Exception as e:
            err = e
            time.sleep(0.5 * (attempt + 1))
    raise err


def pmap(fn, items, size=12):
    with ThreadPoolExecutor(size) as ex:
        return list(ex.map(lambda x: _safe(fn, x), items))


def _safe(fn, x):
    try:
        return fn(x)
    except Exception:
        return None


# ---------- 板块 ----------
def board_list(kind):
    if kind == "hy":
        url = SINA + "/q/view/newSinaHy.php"
    else:
        url = SINA + "/q/view/newFLJK.php?param=class"
    txt = get(url, gbk=True)
    m = re.search(r"=\s*(\{.*\})", txt, re.S)
    d = json.loads(m.group(1))
    out = []
    for node, v in d.items():
        f = v.split(",")
        out.append({"node": node, "name": f[1], "count": int(f[2] or 0), "pct": float(f[4] or 0), "amount": float(f[7] or 0), "type": "行业" if kind == "hy" else "概念"})
    return out


def constituents(node):
    allrows = []
    for p in range(1, 4):
        url = SINA + f"/quotes_service/api/json_v2.php/Market_Center.getHQNodeData?page={p}&num=100&sort=amount&asc=0&node={node}"
        arr = json.loads(get(url))
        if not isinstance(arr, list) or not arr:
            break
        allrows += arr
        if len(arr) < 100:
            break
    return allrows


# ---------- K 线 ----------
KCACHE = {}


def sym(code):
    code = str(code)
    if code[0] in "69":
        return "sh" + code
    if code[0] in "48" or code[:2] == "92":
        return "bj" + code
    return "sz" + code


def kline(code):
    if code in KCACHE:
        return KCACHE[code]
    txt = get(KL.replace("{S}", sym(code)))
    m = re.search(r"var _=\((.*)\);", txt, re.S)
    rows = []
    if m and m.group(1) and m.group(1) != "null":
        for x in json.loads(m.group(1)):
            rows.append([x["day"], float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"]), float(x["volume"])])
    KCACHE[code] = rows
    return rows


def kline_with_today(code, s):
    """s: 新浪成分股实时行（含当日 open/high/low/trade/volume）"""
    rows = [r[:] for r in kline(code)]
    today = dt.date.today().isoformat()
    price, vol = float(s.get("trade") or 0), float(s.get("volume") or 0)
    if price <= 0 or vol <= 0:
        return None
    if rows and rows[-1][0] == today:
        rows[-1] = [today, float(s.get("open") or price), float(s.get("high") or price), float(s.get("low") or price), price, vol]
    else:
        rows.append([today, float(s.get("open") or price), float(s.get("high") or price), float(s.get("low") or price), price, vol])
    return rows


def ret(rows, n):
    if len(rows) <= n:
        return None
    return (rows[-1][4] / rows[-1 - n][4] - 1) * 100


# ---------- 阶段一 ----------
def eval_board(b):
    rows = constituents(b["node"])
    if not rows:
        return None
    b["rows"] = rows
    up = sum(1 for s in rows if float(s.get("changepercent") or 0) > 0)
    b["up"] = up
    b["ratio"] = up / len(rows)
    b["amount"] = sum(float(s.get("amount") or 0) for s in rows)
    top = rows[:20]
    r5s, r20s = [], []
    for s in top:
        try:
            k = kline_with_today(s["code"], s)
        except Exception:
            continue
        if not k:
            continue
        a, c = ret(k, 5), ret(k, 20)
        if a is not None:
            r5s.append(a)
        if c is not None:
            r20s.append(c)
    b["ret5"] = sum(r5s) / len(r5s) if r5s else None
    b["ret20"] = sum(r20s) / len(r20s) if r20s else None
    return b


# ---------- 阶段二 ----------
def score_stock(s, bname):
    code, name = s["code"], s["name"]
    price, vol = float(s.get("trade") or 0), float(s.get("volume") or 0)
    turn = float(s.get("turnoverratio") or 0)
    float_yi = float(s.get("nmc") or 0) / 1e4
    if "ST" in name.upper() or "退" in name:
        return None, "ST"
    if code[:1] in ("4", "8", "9"):
        return None, "北交所"
    if price <= 0 or vol <= 0:
        return None, "停牌"
    k = kline_with_today(code, s)
    if not k or len(k) < 61:
        return None, "上市不足60日/无K线"
    r20 = ret(k, 20)
    if r20 is None or r20 > 30:
        return None, "近20日涨幅>30%"
    if float_yi < 20:
        return None, "流通<20亿"
    if not (1 <= turn <= 20):
        return None, "换手不在1%-20%"
    cl = [r[4] for r in k]; hi = [r[2] for r in k]; vo = [r[5] for r in k]; dates = [r[0] for r in k]
    n = len(cl)
    pc = [(cl[i] / cl[i - 1] - 1) * 100 if cl[i - 1] else 0 for i in range(n)]
    m5 = sum(cl[-5:]) / 5; m10 = sum(cl[-10:]) / 10; m20 = sum(cl[-20:]) / 20
    # B：近 10 日首个 涨幅≥4% 且量≥前日1.8倍 的异动日
    an = -1
    for i in range(n - 10, n):
        if i < 1:
            continue
        if pc[i] >= 4 and vo[i] >= vo[i - 1] * 1.8:
            an = i; break
    wEnd = an - 1 if an >= 0 else n - 2
    wStart = max(0, wEnd - 14)
    wc = cl[wStart:wEnd + 1]
    amp = (max(wc) / min(wc) - 1) * 100
    dd = 0; pk = wc[0]
    for c in wc:
        pk = max(pk, c); dd = max(dd, (pk / c - 1) * 100)
    r60 = ret(k, 60)
    hit = {}; sc = 0
    W = dict(A1=1, A2=1, A3=1, B1=1, B2=1, B3=1, C1=.5, C2=.5, C3=.5, D1=1.5, D2=.5, E1=.5, E2=.5)

    def h(kk, ok):
        nonlocal sc
        if ok:
            hit[kk] = 1; sc += W[kk]
    h("A1", amp <= 8); h("A2", dd <= 8); h("A3", r60 is not None and r60 < 30)
    ratio = 0; ad = ""
    if an >= 0:
        h("B1", True); h("B2", True)
        after = cl[an + 1:]; wMin = min(wc)
        h("B3", (not after or min(after) >= wMin * 0.995) and cl[-1] >= cl[-2] * 0.995)
        ratio = vo[an] / vo[an - 1] if vo[an - 1] else 0
        ad = dates[an][5:]
    h("C1", m5 >= m10); h("C2", m10 >= m20 * 0.99); h("C3", cl[-1] >= m5 * 0.98)
    prev_high = max(hi[-41:-1]) if n > 41 else max(hi[:-1])
    h40 = max(hi[-40:])
    d1 = cl[-1] >= prev_high
    dist = (h40 / cl[-1] - 1) * 100
    if d1:
        h("D1", True)
    else:
        h("D2", dist <= 3)
    wavg = sum(vo[wStart:wEnd + 1]) / len(wc) if wc else 0
    ravg = sum(vo[-3:]) / 3
    h("E1", wavg and ravg >= wavg * 1.2); h("E2", 1 <= turn <= 20)
    bhit = ("B1" in hit) or ("B2" in hit)
    tier = ""
    if sc >= 6 and bhit:
        tier = "突破候选" if d1 else "异动观察"
    return {"code": code, "name": name, "tier": tier, "score": round(sc, 1), "anomaly": ad, "ratio": round(ratio, 1),
            "pct": round(float(s.get("changepercent") or 0), 2), "turnover": round(turn, 2), "price": price, "hits": "".join(sorted(hit))}, None


def main():
    slot = sys.argv[1] if len(sys.argv) > 1 else "尾盘确认"
    t0 = time.time()
    hy = board_list("hy"); gn = board_list("gn")
    gn = sorted(gn, key=lambda b: -b["amount"])[:60]
    boards_all = hy + gn
    print(f"boards: hy={len(hy)} gn={len(gn)}", file=sys.stderr)
    res = [b for b in pmap(eval_board, boards_all, 10) if b]
    for b in res:
        r5, r20 = b.get("ret5"), b.get("ret20")
        if r5 is None or r20 is None:
            b["sel"] = False; b["score"] = 0; continue
        s1 = r20 >= 5; s2 = r5 >= -3 and b["ratio"] >= 0.4; s3 = r5 < 15
        amts = sorted(x["amount"] for x in res)
        s4 = b["amount"] >= amts[len(amts) // 2]
        b["sel"] = s1 and s2 and s3
        b["score"] = int(s1) + int(s2) + int(s3) + int(s4)
    sel = sorted([b for b in res if b["sel"]], key=lambda b: (-b["score"], -(b["ret20"] or 0)))
    hot = sorted([b for b in res if (b.get("ret5") or 0) >= 15], key=lambda b: -(b["ret5"] or 0))[:4]
    print(f"selected: {[b['name'] for b in sel]}  hot: {[b['name'] for b in hot]}  ({time.time()-t0:.0f}s)", file=sys.stderr)

    # 阶段二
    seen = {}; scanned = 0; filtered = 0; cands = []
    for b in sel:
        for s in b["rows"]:
            scanned += 1
            code = s["code"]
            if code in seen:
                seen[code]["boards"].append(b["name"]); continue
            r, why = score_stock(s, b["name"])
            if r is None:
                filtered += 1; continue
            r["boards"] = [b["name"]]
            seen[code] = r
            if r["tier"]:
                cands.append(r)
    scored = len(seen)
    # 对照组（只记录、不推送、不提醒）：① 硬过滤通过但评分 5–6 分落选的（按分数取前 30）；② 被过热规则排除的前 3 个板块里的候选
    ctrl_below = sorted([r for r in seen.values() if not r["tier"] and 5 <= r["score"] < 6], key=lambda r: -r["score"])[:30]
    ctrl_hot = []
    for b in hot[:3]:
        for s in b["rows"]:
            r, why = score_stock(s, b["name"])
            if r and r["tier"]:
                r["boards"] = [b["name"]]; ctrl_hot.append(r)
    controls = [("below", ctrl_below), ("hot", ctrl_hot)]
    print(f"control: below={len(ctrl_below)} hot={len(ctrl_hot)}", file=sys.stderr)
    order = {"突破候选": 0, "异动观察": 1}
    cands.sort(key=lambda r: (order[r["tier"]], -r["score"]))
    print(f"scanned={scanned} scored={scored} cands={len(cands)} ({time.time()-t0:.0f}s)", file=sys.stderr)

    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    out = {
        "slot": slot, "time": now, "source": "新浪财经成分股+日K线（妙想连接器备用口径）",
        "counts": {"boardsTotal": len(boards_all), "boardsHit": len(sel), "stocks": scanned, "scored": scored, "cands": len(cands)},
        "boards": [{"name": b["name"], "type": b["type"], "ret5": round(b["ret5"], 2), "ret20": round(b["ret20"], 2), "score": b["score"]} for b in sel],
        "boardsNote": ("被过热规则排除：" + "、".join(f"{b['name']}（近5日 +{b['ret5']:.1f}%）" for b in hot)) if hot else "",
        "items": [{"code": r["code"], "name": r["name"], "boards": r["boards"], "tier": r["tier"], "score": r["score"], "anomaly": r["anomaly"],
                   "pct": r["pct"], "turnover": r["turnover"], "price": r["price"]} for r in cands],
        "note": "板块涨跌幅为成分股等权近似；异动放量按成交量倍数计；换手率为当前盘中值。",
        "quote": "结果为复盘思路的量化筛选，仅作研究参考，不构成投资建议。",
    }
    path = ROOT + "/tools/.push_tmp.json"
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    # 追加到服务器端跟踪池 data/pool.json（只追加不覆盖，供一周记录与网页股票池使用）
    try:
        from pool_store import append_pool
        new, dup = append_pool(out["items"], now[:10], slot)
        msg = f"pool: 新增 {new} 只 / 已在池 {dup} 只"
        for ck, cl in controls:
            if cl:
                cn, cd = append_pool(cl, now[:10], slot, control=ck)
                msg += f" · 对照-{ck} +{cn}"
        print(msg, file=sys.stderr)
    except Exception as e:  # noqa
        print(f"pool append failed: {e}", file=sys.stderr)
    # 文本摘要
    print(f"\n【{slot} {now}】板块 {len(boards_all)}/{len(sel)} · 个股 {scanned}/{scored} → 候选 {len(cands)}")
    print("入选板块：")
    for b in sel:
        print(f"- {b['name']}（{b['type']}）· 近5日 {b['ret5']:+.2f}% · 近20日 {b['ret20']:+.2f}% · 评分 {b['score']}")
    if hot:
        print(out["boardsNote"])
    for t in ("突破候选", "异动观察"):
        g = [r for r in cands if r["tier"] == t]
        print(f"\n{t}（{len(g)}）：")
        if not g:
            print("本档暂无")
        for r in g[:30]:
            print(f"- {r['code']} {r['name']} · {'/'.join(r['boards'])} · {r['score']} · 异动 {r['anomaly']} · 现价 {r['pct']:+.2f}% · 换手 {r['turnover']}% · 量比 {r['ratio']} · {r['hits']}")
        if len(g) > 30:
            print(f"共 {len(g)} 只，仅列前 30")
    print("\n" + out["quote"])


if __name__ == "__main__":
    main()
