#!/usr/bin/env python3
"""盘中起爆检查：对跟踪池逐只比对实时价与近 40 日前高，估算全天量能，输出触发提醒（JSON）。
数据：腾讯行情（qt.gtimg.cn 实时报价，ifzq.gtimg.cn 日 K），均为公开接口。
用法：python3 intraday_check.py            # 正常输出
      python3 intraday_check.py --pool a   # 自定义池子文件（JSON: created, items[code,name,tier,price0]）
"""
import json, os, re, sys, urllib.request, datetime, concurrent.futures as cf

HOSTS = ['https://ifzq.gtimg.cn', 'https://web.ifzq.gtimg.cn', 'https://proxy.finance.qq.com/ifzqgtimg']
UA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://linmiao073.github.io/sector-stock-picker/'}

DEFAULT_POOL = {"created": "2026-12-28", "items": [
    ["002530","金财互联","突破候选",7.92],["600868","梅雁吉祥","突破候选",2.89],["002645","华宏科技","突破候选",14.89],["002559","亚威股份","突破候选",8.16],
    ["000582","北部湾港","突破候选",8.86],["600428","中远海特","突破候选",13.64],["300092","科新机电","突破候选",13.01],["600579","中化装备","突破候选",7.03],
    ["002448","中原内配","异动观察",10.56],["600843","上工申贝","异动观察",7.48],["002580","圣阳股份","异动观察",15.75],["002733","雄韬股份","异动观察",15.10],
    ["000768","中航西飞","异动观察",21.14],["002366","融发核电","异动观察",5.23],["600058","五矿发展","异动观察",8.40],["002145","钛能化学","异动观察",4.25],
    ["603969","银龙股份","异动观察",5.69],["002617","露笑科技","异动观察",5.28],["002255","海陆重工","异动观察",7.26],["000738","航发控制","异动观察",15.25],
    ["600765","中航重机","异动观察",11.21],["300358","楚天科技","异动观察",8.13],["300320","海达股份","异动观察",9.87],["601678","滨化股份","异动观察",4.35],
    ["300341","麦克奥迪","异动观察",11.90],["002734","利民股份","异动观察",10.64],["000985","大庆华科","异动观察",16.70],["000777","中核科技","异动观察",14.19],
    ["603308","应流股份","异动观察",27.65],["600468","百利电气","异动观察",5.42],["002258","利尔化学","异动观察",13.23],["000546","金圆股份","异动观察",3.85],
    ["002380","科远智慧","异动观察",25.72],["600391","航发科技","异动观察",37.90],["600719","大连热电","异动观察",6.42],["300415","伊之密","异动观察",20.06],
    ["300217","东方电热","异动观察",3.93],["601177","杭齿前进","异动观察",13.67],["300407","凯发电气","异动观察",10.88],["002584","西陇科学","异动观察",8.53],
    ["600714","金瑞矿业","异动观察",12.93],["600986","浙文互联","异动观察",5.71],["002012","凯恩股份","异动观察",5.89],["301696","三瑞智能","异动观察",77.18],
    ["600793","宜宾纸业","异动观察",14.63],["002480","新筑股份","异动观察",5.63]]}

def tx(code):
    code = str(code)
    return ('sh' if code.startswith(('6', '9')) else 'bj' if code.startswith(('4', '8')) else 'sz') + code

def get(url, timeout=10):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def elapsed_fraction(now):
    """已交易时间占全天的比例（A 股 09:30-11:30, 13:00-15:00），并按开盘前 20 分钟放量形状折算累计成交占比。"""
    t = now.hour * 60 + now.minute
    m = 0
    if t >= 9 * 60 + 30:
        m = min(t, 11 * 60 + 30) - (9 * 60 + 30)
    if t >= 13 * 60:
        m += min(t, 15 * 60) - 13 * 60
    m = max(0, min(m, 240))
    if m <= 0: return 0.0
    if m <= 20: return 0.17 * m / 20
    return min(1.0, 0.17 + 0.83 * (m - 20) / 220)

def quotes(codes):
    txt = get('https://qt.gtimg.cn/q=' + ','.join(tx(c) for c in codes)).decode('gbk', 'ignore')
    out = {}
    for line in txt.split('\n'):
        m = re.search(r'v_(\w+)="(.*)"', line)
        if not m: continue
        f = m.group(2).split('~')
        if len(f) < 50: continue
        out[f[2]] = dict(name=f[1], price=float(f[3] or 0), open=float(f[5] or 0), vol=float(f[6] or 0), high=float(f[33] or 0),
                         low=float(f[34] or 0), pct=float(f[32] or 0), turnover=float(f[38] or 0), stamp=f[30])
    return out

def sina_kline(code):
    txt = urllib.request.urlopen(urllib.request.Request(
        'https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData?symbol={S}&scale=240&ma=no&datalen=45'.replace('{S}', tx(code)),
        headers=UA), timeout=10).read().decode('utf-8', 'ignore')
    m = re.search(r'var _=\((.*)\);', txt, re.S)
    if not m or m.group(1) == 'null': raise RuntimeError('sina 为空')
    arr = json.loads(m.group(1))
    # Sina volume 单位为股，转成“手”与腾讯 f[6] 口径一致
    return [[x['day'], x['open'], x['high'], x['low'], x['close'], str(float(x['volume']) / 100)] for x in arr]

def kline(code):
    """统一返回 [日期, 开, 高, 低, 收, 量(手)]。腾讯原始格式为 [日期, 开, 收, 高, 低, 量]，这里做一次转换。"""
    path = '/appstock/app/fqkline/get?param=%s,day,,,45,qfq' % tx(code)
    last = None
    for h in HOSTS:
        try:
            j = json.loads(get(h + path))
            d = j['data'][tx(code)]
            return [[r[0], r[1], r[3], r[4], r[2], r[5]] for r in (d.get('qfqday') or d.get('day') or [])]
        except Exception as e:  # noqa
            last = e
    try:
        return sina_kline(code)
    except Exception as e2:  # noqa
        raise RuntimeError('K线获取失败 %s: %s' % (code, e2))

def levels(item):
    """返回 (前高=近40日最高价(不含当日), 5日均量(手), 最新K线日期)"""
    rows = kline(item[0])
    today = datetime.date.today().isoformat()
    if rows and rows[-1][0] >= today: rows = rows[:-1]
    highs = [float(r[2]) for r in rows[-40:]]
    vols = [float(r[5]) for r in rows[-5:]]
    return (max(highs) if highs else 0, sum(vols) / len(vols) if vols else 0, rows[-1][0] if rows else '')

def main():
    pool = DEFAULT_POOL
    if '--pool' in sys.argv:
        pool = json.load(open(sys.argv[sys.argv.index('--pool') + 1], encoding='utf-8'))
    items = pool['items']
    now = datetime.datetime.now()
    frac = elapsed_fraction(now)
    qs = quotes([i[0] for i in items])
    with cf.ThreadPoolExecutor(6) as ex:
        lv = dict(zip([i[0] for i in items], ex.map(levels, items)))
    alerts, rows = [], []
    for code, name, tier, price0 in items:
        q = qs.get(str(code)); L = lv.get(str(code))
        if not q or not L: continue
        ph, avg5, kdate = L
        chg_pool = (q['price'] / price0 - 1) * 100 if price0 else 0
        ratio = (q['vol'] / frac / avg5) if (frac > 0 and avg5 > 0) else 0
        rng = q['high'] - q['low']; pos = (q['price'] - q['low']) / rng if rng > 0 else 0.5
        rows.append(dict(code=code, name=name, tier=tier, price=q['price'], pct=q['pct'], chg_pool=round(chg_pool, 2), prior_high=ph, ratio=round(ratio, 2)))
        if q['price'] <= 0: continue
        if tier == '异动观察' and q['price'] >= ph and ratio >= 1.8 and q['pct'] > 0:
            quality = '高' if (pos >= 0.67 and q['price'] > q['open']) else '中'
            alerts.append(dict(type='突破起爆', code=code, name=name, text='%s %s 突破近40日前高 %.2f（现价 %.2f，今日 %+.2f%%，预计全天量能为5日均量 %.1f 倍，日内位置 %d%%，起爆质量%s）' % (
                name, code, ph, q['price'], q['pct'], ratio, round(pos * 100), quality)))
        elif tier == '突破候选' and q['price'] >= ph * 0.98 and q['price'] <= ph * 1.04 and q['pct'] < 0:
            alerts.append(dict(type='回踩起爆点', code=code, name=name, text='%s %s 回踩起爆位 %.2f 附近（现价 %.2f，今日 %+.2f%%，预计量能 %.1f 倍）' % (name, code, ph, q['price'], q['pct'], ratio)))
        if price0 and chg_pool <= -7:
            alerts.append(dict(type='走弱', code=code, name=name, text='%s %s 较入池价 %.2f 已下跌 %.1f%%（现价 %.2f）' % (name, code, price0, -chg_pool, q['price'])))
    # 同一天同一只股票同类提醒只报一次
    state_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.alert_state.json')
    try: state = json.load(open(state_path, encoding='utf-8'))
    except Exception: state = {}
    if state.get('date') != now.date().isoformat(): state = {'date': now.date().isoformat(), 'seen': []}
    fresh = []
    for a in alerts:
        key = a['code'] + a['type']
        if key not in state['seen']: state['seen'].append(key); fresh.append(a)
    try: json.dump(state, open(state_path, 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception: pass
    alerts = fresh
    chgs = [r['chg_pool'] for r in rows]
    out = dict(time=now.strftime('%Y-%m-%d %H:%M'), elapsed_frac=round(frac, 2), pool_created=pool.get('created'), count=len(rows),
               avg_chg=round(sum(chgs) / len(chgs), 2) if chgs else 0, up=sum(1 for c in chgs if c > 0.05), down=sum(1 for c in chgs if c < -0.05),
               alerts=alerts, rows=rows)
    print(json.dumps(out, ensure_ascii=False))

if __name__ == '__main__':
    try:
        main()
    except Exception as e:  # noqa
        print(json.dumps(dict(error=str(e)), ensure_ascii=False)); sys.exit(1)
