#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回测取数：全 A 股抽样 + 新浪日 K（1023 根上限，本次取 700 根 ≈ 2024-02 至今）

用法：python3 tools/bt_data.py [抽样间隔，默认 4]
输出：tools/.bt_bars.json.gz   {"meta":{...},"bars":{code:[[date,open,close,high,low,vol],...]}, "info":{code:{name,nmc,price}}}
"""
import json, gzip, re, sys, time, os
from concurrent.futures import ThreadPoolExecutor
import urllib.request

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools/.bt_bars.json.gz")
KL = "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData?symbol={S}&scale=240&ma=no&datalen=700"
LIST = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData?page={P}&num=100&sort=amount&asc=0&node=hs_a"


def get(url, timeout=15, tries=3):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/", "Accept-Encoding": "gzip"})
    err = None
    for a in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw.decode("utf-8", "ignore")
        except Exception as e:
            err = e
            time.sleep(0.4 * (a + 1))
    raise err


def sym(code):
    if code[0] in "69":
        return "sh" + code
    return "sz" + code


def kline(code):
    txt = get(KL.replace("{S}", sym(code)))
    m = re.search(r"var _=\((.*)\);", txt, re.S)
    rows = []
    if m and m.group(1) and m.group(1) != "null":
        for x in json.loads(m.group(1)):
            rows.append([x["day"], float(x["open"]), float(x["close"]), float(x["high"]), float(x["low"]), float(x["volume"])])
    return rows


def main():
    step = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    allrows = []
    for p in range(1, 70):
        try:
            arr = json.loads(get(LIST.replace("{P}", str(p))))
        except Exception:
            break
        if not arr:
            break
        allrows += arr
        if len(arr) < 100:
            break
    allrows.sort(key=lambda x: x["code"])
    picked = [x for i, x in enumerate(allrows) if i % step == 0]
    picked = [x for x in picked if x["code"][0] not in "489" and "ST" not in x["name"] and "退" not in x["name"]]
    print("universe", len(picked), flush=True)
    bars, info = {}, {}

    def one(x):
        c = x["code"]
        try:
            rows = kline(c)
        except Exception:
            return
        if len(rows) < 200:
            return
        bars[c] = rows
        info[c] = {"name": x["name"], "nmc": x["nmc"], "price": x["trade"]}

    t0 = time.time()
    with ThreadPoolExecutor(12) as ex:
        for i, _ in enumerate(ex.map(one, picked)):
            if i % 100 == 0:
                print(i, round(time.time() - t0), flush=True)
    meta = {"source": "sina", "datalen": 700, "step": step, "fetched": time.strftime("%Y-%m-%d %H:%M:%S"), "n": len(bars)}
    with gzip.open(OUT, "wt", encoding="utf-8") as f:
        json.dump({"meta": meta, "bars": bars, "info": info}, f, ensure_ascii=False)
    print("done", len(bars), meta, flush=True)


if __name__ == "__main__":
    main()
