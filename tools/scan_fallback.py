#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
「板块优先选股」备用取数脚本（东方财富妙想连接器不可用时使用）v2.0
数据源：新浪财经（板块列表 / 成分股 / 实时行情）+ 腾讯 ifzq（日 K，前复权），失败回退新浪。
口径说明：
  - 板块近 5 日 / 近 20 日涨跌幅 = 成交额前 20 只成分股等权平均（近似值）
  - 个股日 K 为前复权；当日 bar 用成分股实时行情补齐，仅当"当日有真实成交"时才补
  - 盘前（08:45）不补当日 bar：日 K 不含未收盘的当日，实时字段仍是上一交易日值，
    硬补会复制一根昨日 K 线，导致均线/量比/异动/前高全部错位一天
  - B2「异动日成交额 ≥ 前一日 1.8 倍」用成交量倍数代替
  - 规则口径与 index.html 的 scoreStock 保持一致（D1 收盘突破、A3 60 日、D2 同口径前高、E2 仅加分）
用法：python3 tools/scan_fallback.py [slot]   slot ∈ 盘前名单/早盘确认/尾盘确认
输出：tools/.push_tmp.json（可用 tools/publish_push.py 发布）
"""
import json, re, sys, time, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import urllib.request, gzip

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
ROOT = "/home/user/Doubao/chats/38462448743233026/sector-stock-picker-web"
SINA = "https://vip.stock.finance.sina.com.cn"
KL = "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData?symbol={S}&scale=240&ma=no&datalen=180"
TX_HOSTS = ["https://ifzq.gtimg.cn", "https://web.ifzq.gtimg.cn", "https://proxy.finance.qq.com/ifzqgtimg"]
TX_PATH = "/appstock/app/fqkline/get?param={S},day,,,180,qfq"

# 当日是否补 bar：主流程按 slot 与时间设置（盘前不补）
WITH_TODAY = True
# 日 K 源：tx=腾讯前复权，sina=新浪不复权（腾讯通道不可用时自动降级，启动时探测一次）
USE_TX = True
# 每次每档最多写入股票池的条数
POOL_CAP = 60
# 当日数据来源说明（写入推送备注）
BAR_SOURCE = "当日实时"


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


# ---------- 季节标签（只标注，不进打分） ----------
# 实测口径：2024-01~2026-12 新浪行业板块（成交额前 400 成分）等权月度收益
SEASON = {
    1: {"label": "1月·消费不灵", "short": "1月消费并未偏强（酿酒 −2.8% vs 其他月 −0.9%）", "own": ["酿酒行业", "食品行业", "商业百货", "家电行业", "酒店旅游"], "alias": ["白酒概念", "婴童概念", "奢侈品"]},
    2: {"label": "2月·农业偏多", "short": "2月农业偏多（农林牧渔 +4.6% vs 其他月 +0.3%）", "own": ["农林牧渔", "农药化肥"], "alias": ["生态农业", "生物育种", "土地流转", "乡村振兴", "猪肉", "鸡肉", "水产品"]},
    3: {"label": "3月·两会无行业证据", "short": "3月政策驱动的基建并未偏强（建筑建材 −1.0% vs 其他月 +0.9%）", "own": ["建筑建材", "水泥行业", "机械行业", "房地产"], "alias": ["水利建设", "雄安新区", "京津冀"]},
    4: {"label": "4月·业绩个股逻辑", "short": "4月年报季是个股业绩逻辑，行业层面无稳定信号", "own": [], "alias": []},
    5: {"label": "5月·电力偏多", "short": "5月电力最强（电力 +7.7% vs 其他月 +0.5%，但多在头 5 个交易日）", "own": ["电力行业", "发电设备"], "alias": ["智能电网"]},
    6: {"label": "6月·电力兑现月", "short": "6月是电力/煤炭兑现月（电力 −8.7% vs 其他月 +2.0%）", "own": ["电力行业", "煤炭行业"], "alias": ["智能电网"]},
    7: {"label": "7月·无稳定信号", "short": "7月没有可验证的行业季节信号", "own": [], "alias": []},
    8: {"label": "8月·科技偏多", "short": "8月科技偏多（电子器件 +7.8% vs 其他月 +1.4%）", "own": ["电子器件", "电子信息", "传媒娱乐"], "alias": ["苹果概念", "华为概念", "小米概念", "无线耳机", "触摸屏"]},
    9: {"label": "9月·保供偏多(衰减)", "short": "9月能源保供偏多但在衰减（供水供气 +4.3% vs 其他月 +0.1%，2026 转负）", "own": ["供水供气", "煤炭行业", "石油行业"], "alias": ["页岩气", "可燃冰"]},
    10: {"label": "10月·无稳定信号", "short": "10月无稳定行业信号（2024-10 数据被 9·24 行情扭曲）", "own": [], "alias": []},
    11: {"label": "11月·排序唯一较稳", "short": "11月是全年排序最稳的月份，但幅度小", "own": [], "alias": []},
    12: {"label": "12月·小盘逆风", "short": "12月机构排名的钱挪去权重，微盘被杀（小市值20% −4.2% vs 其他月 +0.63%）", "own": [], "alias": []},
}


def season_tag(name):
    """返回 (标签, 是否实测) 或 None"""
    cur = SEASON.get(dt.date.today().month)
    if not cur:
        return None
    if name in cur["own"]:
        return cur["label"], True
    if name in cur["alias"]:
        return cur["label"], False
    return None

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
    for p in range(1, 5):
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


def kline_tx(code):
    """腾讯前复权日 K → [date, open, high, low, close, vol(股)]；腾讯原始 [date, open, close, high, low, vol(手)]"""
    s = sym(code)
    last = None
    for h in TX_HOSTS:
        try:
            j = json.loads(get(h + TX_PATH.replace("{S}", s)))
            d = j["data"][s]
            rows = d.get("qfqday") or d.get("day") or []
            return [[r[0], float(r[1]), float(r[3]), float(r[4]), float(r[2]), float(r[5]) * 100] for r in rows]
        except Exception as e:  # noqa
            last = e
    raise last or RuntimeError("腾讯K线失败")


def kline_sina(code):
    txt = get(KL.replace("{S}", sym(code)))
    m = re.search(r"var _=\((.*)\);", txt, re.S)
    rows = []
    if m and m.group(1) and m.group(1) != "null":
        for x in json.loads(m.group(1)):
            rows.append([x["day"], float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"]), float(x["volume"])])
    return rows


def kline(code):
    if code in KCACHE:
        return KCACHE[code]
    rows = None
    if USE_TX:
        try:
            rows = kline_tx(code)
        except Exception:
            rows = None
    if not rows:
        rows = kline_sina(code)   # 新浪不复权：仅作通道降级，口径差异记入推送备注
    KCACHE[code] = rows
    return rows


def kline_with_today(code, s):
    """s: 成分股实时行。
    WITH_TODAY=True 时用实时行情覆盖/追加当日 bar；False（盘前）时原样返回，最后一条即上一交易日。
    返回 None 表示数据不可用（停牌、价格异常）。"""
    rows = [r[:] for r in kline(code)]
    price = float(s.get("trade") or 0)
    vol = float(s.get("volume") or 0)
    if price <= 0:
        return None
    if not WITH_TODAY:
        return rows
    if vol <= 0:
        return None
    today = dt.date.today().isoformat()
    bar = [today, float(s.get("open") or price), float(s.get("high") or price), float(s.get("low") or price), price, vol]
    if rows and rows[-1][0] == today:
        rows[-1] = bar
    else:
        rows.append(bar)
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
W = dict(A1=1, A2=1, A3=1, B1=1, B2=1, B3=1, C1=.5, C2=.5, C3=.5, D1=1.5, D2=.5, E1=.5, E2=.5)


def score_stock(s, bname):
    """与 index.html scoreStock 对齐的 v2.0 打分。返回 (记录, 剔除原因)。"""
    code, name = s["code"], s["name"]
    price, vol = float(s.get("trade") or 0), float(s.get("volume") or 0)
    turn = float(s.get("turnoverratio") or 0)
    float_yi = float(s.get("nmc") or 0) / 1e4
    if "ST" in name.upper() or "退" in name:
        return None, "ST"
    if code[:1] in ("4", "8", "9"):
        return None, "北交所"
    if price <= 0:
        return None, "停牌"
    k = kline_with_today(code, s)
    if not k or len(k) < 61:
        return None, "上市不足60日/无K线"
    cl = [r[4] for r in k]; hi = [r[2] for r in k]; lo = [r[3] for r in k]; vo = [r[5] for r in k]; dates = [r[0] for r in k]
    n = len(cl)
    r20 = ret(k, 20)
    if r20 is None or r20 > 30:
        return None, "近20日涨幅>30%"
    if float_yi and float_yi < 20:
        return None, "流通<20亿"
    r60 = ret(k, 60)
    r120 = ret(k, 120)
    if r120 is not None and r120 <= -50:
        return None, "F8 近120日跌幅>50%"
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
    hit = {}; sc = 0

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
    # D：收盘突破（盘中触及只记 D1t），前高与网页同口径（不含当日）
    prev_high = max(hi[-41:-1]) if n > 41 else max(hi[:-1])
    c = cl[-1]
    d1 = c >= prev_high
    d1t = (not d1) and hi[-1] >= prev_high
    dist = (prev_high / c - 1) * 100
    if d1:
        h("D1", True)
    else:
        h("D2", dist <= 3)
    # D1c：以突破前的前高为基准，连续 3 日收盘都站在其上（突破已站稳）
    pre_high3 = max(hi[max(0, n - 43):n - 3]) if n >= 4 else prev_high
    d1c = bool(d1 and n >= 3 and cl[-2] >= pre_high3 and cl[-3] >= pre_high3)
    wavg = sum(vo[wStart:wEnd + 1]) / len(wc) if wc else 0
    ravg = sum(vo[-3:]) / 3
    h("E1", bool(wavg) and ravg >= wavg * 1.2)
    h("E2", 1 <= turn <= 20)   # 仅加分，不再作为硬过滤
    bhit = ("B1" in hit) or ("B2" in hit)
    tier = ""
    if sc >= 6 and bhit:
        tier = "突破候选" if d1 else "异动观察"
    sc = min(10.0, sc)
    pct_t = pc[-1]
    # ---- v2.0 新增硬过滤 ----
    avg5v = sum(vo[-6:-1]) / 5 if n > 5 else 0
    if d1 and avg5v and vo[-1] > avg5v * 1.5 and pct_t < 1:
        return None, "F6 放量滞涨"
    if tier == "异动观察" and r120 is not None and r120 >= 120:
        return None, "F7 近120日涨幅≥120%"
    # ---- 可执行性标记 ----
    exec_risk = ""
    if pct_t >= 9.8:
        exec_risk = "一字涨停" if hi[-1] == lo[-1] else "涨停收盘·次日难追"
    return {"code": code, "name": name, "tier": tier, "score": round(sc, 1), "anomaly": ad, "ratio": round(ratio, 1),
            "pct": round(pct_t if not WITH_TODAY else float(s.get("changepercent") or 0), 2),
            "turnover": round(turn, 2), "price": round(c, 2), "hits": sorted(hit),
            "d1": d1, "d1t": d1t, "d1c": d1c, "ret120": round(r120, 1) if r120 is not None else None,
            "prev_high": round(prev_high, 2), "exec_risk": exec_risk}, None


def main():
    global WITH_TODAY, BAR_SOURCE
    slot = sys.argv[1] if len(sys.argv) > 1 else "尾盘确认"
    now = dt.datetime.now()
    mins = now.hour * 60 + now.minute
    WITH_TODAY = (slot != "盘前名单") and mins >= 9 * 60 + 30
    BAR_SOURCE = "当日实时" if WITH_TODAY else "上一交易日收盘（盘前不补当日 K 线）"
    t0 = time.time()
    global USE_TX
    try:
        probe = kline_tx("000001")
        USE_TX = bool(probe)
    except Exception:
        USE_TX = False
    print(f"kline source: {'腾讯前复权' if USE_TX else '新浪不复权（腾讯通道不可用）'}", file=sys.stderr)
    hy = board_list("hy"); gn = board_list("gn")
    gn = sorted(gn, key=lambda b: -b["amount"])[:60]
    boards_all = hy + gn
    print(f"boards: hy={len(hy)} gn={len(gn)}  with_today={WITH_TODAY}", file=sys.stderr)
    res = [b for b in pmap(eval_board, boards_all, 14) if b]
    amts = sorted(b["amount"] for b in res)
    for b in res:
        r5, r20 = b.get("ret5"), b.get("ret20")
        if r5 is None or r20 is None:
            b["sel"] = False; b["score"] = 0; continue
        s1 = r20 >= 5; s2 = r5 >= -3 and b["ratio"] >= 0.4; s3 = r5 < 15
        s4 = b["amount"] >= amts[len(amts) // 2] if amts else False
        b["sel"] = s1 and s2 and s3
        b["score"] = int(s1) + int(s2) + int(s3) + int(s4)
    sel = sorted([b for b in res if b["sel"]], key=lambda b: (-b["score"], -(b["ret20"] or 0)))
    hot = sorted([b for b in res if (b.get("ret5") or 0) >= 15], key=lambda b: -(b["ret5"] or 0))[:4]
    print(f"selected: {[b['name'] for b in sel]}  hot: {[b['name'] for b in hot]}  ({time.time()-t0:.0f}s)", file=sys.stderr)

    # 阶段二
    seen = {}; scanned = 0; filtered = 0; cands = []; drop = {}
    # 先把入选板块的日 K 并发拉完（写进 KCACHE），阶段二再顺序打分，否则逐只串行取数会拖到十几分钟
    for b in sel:
        pmap(lambda c: kline(c), [s["code"] for s in b["rows"]], 16)
        print(f"  prefetch {b['name']} {len(b['rows'])} 只 · {time.time()-t0:.0f}s", file=sys.stderr)
    for b in sel:
        for s in b["rows"]:
            scanned += 1
            code = s["code"]
            if code in seen:
                if len(seen[code]["boards"]) < 3 and b["name"] not in seen[code]["boards"]:
                    seen[code]["boards"].append(b["name"])
                continue
            r, why = score_stock(s, b["name"])
            if r is None:
                filtered += 1; drop[why] = drop.get(why, 0) + 1; continue
            r["boards"] = [b["name"]]
            seen[code] = r
            if r["tier"]:
                cands.append(r)
    scored = len(seen)
    # 对照组（只记录、不推送、不提醒）：① 硬过滤通过但评分 5 分以上仍未达档的（取前 30）；② 被过热规则排除的板块里的候选
    ctrl_below = sorted([r for r in seen.values() if not r["tier"] and r["score"] >= 5], key=lambda r: -r["score"])[:30]
    ctrl_hot = []
    for b in hot[:3]:
        for s in b["rows"]:
            r, why = score_stock(s, b["name"])
            if r and (r["tier"] or r["score"] >= 5):
                r["boards"] = [b["name"]]; ctrl_hot.append(r)
    controls = [("below", ctrl_below), ("hot", ctrl_hot)]
    print(f"control: below={len(ctrl_below)} hot={len(ctrl_hot)}  drop={drop}", file=sys.stderr)
    # v2.0：异动观察是首选建仓档，排在前面；同档按分数降序
    order = {"异动观察": 0, "突破候选": 1}
    cands.sort(key=lambda r: (order[r["tier"]], -r["score"]))
    print(f"scanned={scanned} scored={scored} cands={len(cands)} ({time.time()-t0:.0f}s)", file=sys.stderr)

    out = {
        "slot": slot, "time": now.strftime("%Y-%m-%d %H:%M"), "version": "v2.0",
        "source": "新浪财经成分股 + 腾讯前复权日K（妙想连接器备用口径，腾讯不可用时降级新浪不复权）",
        "counts": {"boardsTotal": len(boards_all), "boardsHit": len(sel), "stocks": scanned, "scored": scored, "cands": len(cands),
                   "ctrl": len(ctrl_below) + len(ctrl_hot), "filtered": filtered},
        "boards": [{"name": b["name"], "type": b["type"], "ret5": round(b["ret5"], 2), "ret20": round(b["ret20"], 2), "score": b["score"]} for b in sel],
        "boardsNote": ("被过热规则排除：" + "、".join(f"{b['name']}（近5日 +{b['ret5']:.1f}%）" for b in hot)) if hot else "",
        "items": [{"code": r["code"], "name": r["name"], "boards": r["boards"], "tier": r["tier"], "score": r["score"], "anomaly": r["anomaly"],
                   "pct": r["pct"], "turnover": r["turnover"], "price": r["price"], "hits": r["hits"],
                   "d1c": r["d1c"], "exec_risk": r["exec_risk"]} for r in cands],
        "note": "板块涨跌幅为成分股等权近似；日K为" + ("前复权（腾讯）" if USE_TX else "不复权（新浪，腾讯通道不可用时降级）") + "；异动放量按成交量倍数计；当日数据源：" + BAR_SOURCE + "。",
        "season": ({"month": now.month, "label": SEASON[now.month]["label"], "short": SEASON[now.month]["short"]} if now.month in SEASON else None),
        "quote": "结果为复盘思路的量化筛选，仅作研究参考，不构成投资建议。",
        "warnings": [],
    }
    path = ROOT + "/tools/.push_tmp.json"
    json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    # 追加到服务器端跟踪池 data/pool.json（只追加不覆盖，供一周记录与网页股票池使用）
    # 每次每档最多入库 POOL_CAP 只：池子只做样本跟踪，不追求全量，避免一天几百条把池子撑爆
    try:
        from pool_store import append_pool
        keep = []
        cnt = {}
        for r in out["items"]:
            t = r["tier"]
            if cnt.get(t, 0) >= POOL_CAP:
                continue
            cnt[t] = cnt.get(t, 0) + 1
            keep.append(r)
        new, dup = append_pool(keep, now.strftime("%Y-%m-%d"), slot)
        msg = f"pool: 新增 {new} 只 / 已在池 {dup} 只"
        for ck, cl in controls:
            if cl:
                cn, cd = append_pool(cl, now.strftime("%Y-%m-%d"), slot, control=ck)
                msg += f" · 对照-{ck} +{cn}"
        print(msg, file=sys.stderr)
    except Exception as e:  # noqa
        warn = "股票池写入失败，本次推送未同步进股票池：%s" % e
        out["warnings"].append(warn)
        json.dump(out, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("POOL_APPEND_FAILED: " + warn, file=sys.stderr)
    # 文本摘要
    print(f"\n【{slot} {now:%Y-%m-%d %H:%M}】板块 {len(boards_all)}/{len(sel)} · 个股 {scanned}/{scored} → 候选 {len(cands)}（{BAR_SOURCE}）")
    for w in out["warnings"]:
        print("⚠️ " + w)
    print("入选板块：")
    for b in sel:
        st_ = season_tag(b["name"])
        mark = ""
        if st_:
            mark = f"  [季节: {st_[0]}{'' if st_[1] else '·外推'}]"
        print(f"- {b['name']}（{b['type']}）· 近5日 {b['ret5']:+.2f}% · 近20日 {b['ret20']:+.2f}% · 评分 {b['score']}{mark}")
    if now.month in SEASON:
        print(f"季节标签（只标注、不进打分）：{SEASON[now.month]['short']}")
    if hot:
        print(out["boardsNote"])
    for t in ("异动观察", "突破候选"):
        g = [r for r in cands if r["tier"] == t]
        print(f"\n{t}（{len(g)}）：")
        if not g:
            print("本档暂无")
        for r in g[:30]:
            tag = "★站稳3日 " if r["d1c"] else ""
            risk = f" · ⚠️{r['exec_risk']}" if r["exec_risk"] else ""
            print(f"- {r['code']} {r['name']} · {'/'.join(r['boards'])} · {r['score']} · 异动 {r['anomaly']} · 现价 {r['pct']:+.2f}% · 换手 {r['turnover']}% · 量比 {r['ratio']} · {tag}{''.join(r['hits'])}{risk}")
        if len(g) > 30:
            print(f"共 {len(g)} 只，仅列前 30")
    print("\n" + out["quote"])


if __name__ == "__main__":
    main()
