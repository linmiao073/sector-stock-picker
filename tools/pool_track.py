#!/usr/bin/env python3
"""股票池一周跟踪：对 12-28 建池的 46 只逐只计算入池以来涨跌幅、当日涨跌/换手，并按最新 K 线重算 A–E 规则打分，
标记 新突破 / 延续强势 / 走弱 / 跟踪中。数据：腾讯实时报价 + 日 K（腾讯 ifzq，失败回退新浪）。
用法：python3 pool_track.py            # 输出一行 JSON（含 text 手机可读摘要），并把当日快照追加到 data/pool_track.json
      python3 pool_track.py --pool a.json
"""
import json, os, sys, datetime as dt, concurrent.futures as cf
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from intraday_check import DEFAULT_POOL, quotes, kline

HERE = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(HERE, '..', 'data', 'pool_track.json')


def kline_with_today(code, q):
    rows = [r[:] for r in kline(code)]
    today = dt.date.today().isoformat()
    if rows and rows[-1][0] >= today:
        rows = rows[:-1]
    rows.append([today, q['open'], q['high'], q['low'], q['price'], q['vol']])
    return rows


def ret(rows, n):
    if len(rows) <= n:
        return None
    return (rows[-1][4] / rows[-1 - n][4] - 1) * 100


def score(code, q):
    """按 rules.md A–E 规则打分（B2 用成交量倍数）。返回 dict(score, d1, window_low, anomaly)"""
    k = kline_with_today(code, q)
    cl = [r[4] for r in k]; hi = [r[2] for r in k]; lo = [r[3] for r in k]; vo = [r[5] for r in k]; dates = [r[0] for r in k]
    n = len(cl)
    pc = [(cl[i] / cl[i - 1] - 1) * 100 if cl[i - 1] else 0 for i in range(n)]
    m5 = sum(cl[-5:]) / 5; m10 = sum(cl[-10:]) / 10; m20 = sum(cl[-20:]) / 20
    an = -1
    for i in range(n - 10, n):
        if i >= 1 and pc[i] >= 4 and vo[i] >= vo[i - 1] * 1.8:
            an = i; break
    wEnd = an - 1 if an >= 0 else n - 2
    wStart = max(0, wEnd - 14)
    wc = cl[wStart:wEnd + 1]
    amp = (max(wc) / min(wc) - 1) * 100
    dd = 0; pk = wc[0]
    for c in wc:
        pk = max(pk, c); dd = max(dd, (pk / c - 1) * 100)
    r60 = ret(k, 60)
    hit = set(); sc = 0
    W = dict(A1=1, A2=1, A3=1, B1=1, B2=1, B3=1, C1=.5, C2=.5, C3=.5, D1=1.5, D2=.5, E1=.5, E2=.5)

    def h(kk, ok):
        nonlocal sc
        if ok:
            hit.add(kk); sc += W[kk]
    turn = q['turnover']
    h('A1', amp <= 8); h('A2', dd <= 8); h('A3', r60 is not None and r60 < 30)
    ad = ''
    if an >= 0:
        h('B1', True); h('B2', True)
        after = cl[an + 1:]
        h('B3', (not after or min(after) >= min(wc) * 0.995) and cl[-1] >= cl[-2] * 0.995)
        ad = dates[an][5:]
    h('C1', m5 >= m10); h('C2', m10 >= m20 * 0.99); h('C3', cl[-1] >= m5 * 0.98)
    prev_high = max(hi[-41:-1]) if n > 41 else max(hi[:-1])
    d1 = cl[-1] >= prev_high
    dist = (max(hi[-40:]) / cl[-1] - 1) * 100
    if d1:
        h('D1', True)
    else:
        h('D2', dist <= 3)
    wavg = sum(vo[wStart:wEnd + 1]) / len(wc) if wc else 0
    h('E1', wavg and sum(vo[-3:]) / 3 >= wavg * 1.2); h('E2', 1 <= turn <= 20)
    return dict(score=round(sc, 1), d1=d1, window_low=round(min(lo[wStart:wEnd + 1]), 2), anomaly=ad)


def main():
    pool = DEFAULT_POOL
    if '--pool' in sys.argv:
        pool = json.load(open(sys.argv[sys.argv.index('--pool') + 1], encoding='utf-8'))
    items = pool['items']; created = pool.get('created', '2026-12-28')
    now = dt.datetime.now()
    qs = quotes([i[0] for i in items])

    def one(it):
        code, name, tier, price0 = it
        q = qs.get(str(code))
        if not q or q['price'] <= 0:
            return None
        try:
            s = score(str(code), q)
        except Exception as e:  # noqa
            s = dict(score=None, d1=False, window_low=0, anomaly='', err=str(e))
        chg = (q['price'] / price0 - 1) * 100
        if tier == '异动观察' and s['d1']:
            grp = '新突破'
        elif chg >= 10:
            grp = '延续强势'
        elif chg <= -5 or (s['window_low'] and q['price'] < s['window_low']) or (s['score'] is not None and s['score'] < 6):
            grp = '走弱'
        else:
            grp = '跟踪中'
        return dict(code=code, name=name, tier=tier, price0=price0, price=q['price'], pct=round(q['pct'], 2), chg_pool=round(chg, 2),
                    turnover=round(q['turnover'], 2), score=s['score'], anomaly=s['anomaly'], group=grp)

    with cf.ThreadPoolExecutor(6) as ex:
        rows = [r for r in ex.map(one, items) if r]
    chgs = [r['chg_pool'] for r in rows]
    avg = round(sum(chgs) / len(chgs), 2) if chgs else 0
    up = sum(1 for c in chgs if c > 0.05); down = sum(1 for c in chgs if c < -0.05)
    day_n = (now.date() - dt.date.fromisoformat(created)).days
    lines = ['股票池跟踪 第 %d 天（建池 %s）· 平均 %+.2f%%（涨 %d 跌 %d）' % (day_n, created[5:], avg, up, down)]
    for g in ('新突破', '延续强势', '走弱'):
        sel = [r for r in rows if r['group'] == g]
        if sel:
            lines.append('【%s】' % g)
            lines += ['- %s %s · 入池以来 %+.2f%% · 今日 %+.2f%%' % (r['name'], r['code'], r['chg_pool'], r['pct']) for r in sorted(sel, key=lambda r: -r['chg_pool'])]
    mid = sorted([r for r in rows if r['group'] == '跟踪中'], key=lambda r: -r['chg_pool'])[:5]
    if mid:
        lines.append('【跟踪中·入池以来涨幅前 5】')
        lines += ['- %s %s · 入池以来 %+.2f%% · 今日 %+.2f%%' % (r['name'], r['code'], r['chg_pool'], r['pct']) for r in mid]
    # 历史快照：连续记录一周
    try:
        hist = json.load(open(HIST, encoding='utf-8')) if os.path.exists(HIST) else {'created': created, 'days': []}
    except Exception:
        hist = {'created': created, 'days': []}
    hist['days'] = [d for d in hist['days'] if d['date'] != now.date().isoformat()]
    hist['days'].append(dict(date=now.date().isoformat(), time=now.strftime('%H:%M'), day=day_n, avg=avg, up=up, down=down,
                             items=[{k: r[k] for k in ('code', 'name', 'tier', 'group', 'price', 'pct', 'chg_pool', 'turnover', 'score')} for r in rows]))
    try:
        os.makedirs(os.path.dirname(HIST), exist_ok=True)
        json.dump(hist, open(HIST, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    except Exception:
        pass
    print(json.dumps(dict(time=now.strftime('%Y-%m-%d %H:%M'), day=day_n, count=len(rows), avg=avg, up=up, down=down,
                          groups={g: sum(1 for r in rows if r['group'] == g) for g in ('新突破', '延续强势', '走弱', '跟踪中')},
                          text='\n'.join(lines), rows=rows), ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception as e:  # noqa
        print(json.dumps(dict(error=str(e)), ensure_ascii=False)); sys.exit(1)
