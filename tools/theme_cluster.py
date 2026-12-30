#!/usr/bin/env python3
"""短线题材异动聚类（不看行业分类，看「有没有一起动」）。
在股票池内（对照组除外）自动找当日的题材簇，允许跨行业：
  1) 候选：今日涨幅 ≥2%，或 新突破，或 量比 ≥2 且收涨；
  2) 收益序列：近 15 个交易日日收益，减去池内等权平均（去掉大盘同涨同跌的成分）；
  3) 连边（贪心，按相关系数从高到低）：
       · 同向天数（近15日涨跌同号）≥10；且
       · 残差相关系数 ≥0.70（纯走势联动），或 ≥0.40 且两只股票有共同的有效标签（概念/行业，剔除融资融券等噪声标签）
  4) 成簇：≥3 只；簇内今日平均涨幅 ≥+2%，且至少 2 只今日涨幅 ≥3%；
  5) 领涨：簇内今日涨幅最大者；题材名：成员过半共有的标签，没有则领涨股的主标签/行业。
用法：python3 theme_cluster.py   # 读 data/pool_track.json + 日K，写 data/themes.json
"""
import os, sys, json, math, itertools, datetime as dt, concurrent.futures as cf
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
HIST = os.path.join(HERE, '..', 'data', 'pool_track.json')
OUT = os.path.join(HERE, '..', 'data', 'themes.json')

PARAMS = dict(candPct=2.0, win=15, sameDays=10, corrHigh=0.70, corrTag=0.40, minSize=3, minAvgPct=2.0, minStrong=2)
NOISE_TAGS = {'融资融券', 'QFII重仓', '沪股通', '深股通', '机构重仓', '预盈预增', '业绩预降', '业绩预升', '股权激励',
              '含B股', '含H股', '央企50', '专精特新', '本月解禁', '超跌反弹', '再融资', 'ST板块', '壳资源', '整体上市',
              '社保重仓', '央视50', '上证50', '沪深300', '中证500', 'MSCI', '富时罗素', '转债标的', '百元股', '次新股',
              '基金重仓', '高送转', '低市盈率', '低价股', '破净股', 'AH股', '创业板综', '深成500', '中证1000', '上证380',
              '创业成份', 'QFII持股', '养老金', '险资', '信托重仓', '券商重仓', '创投概念', '参股券商', '参股银行'}


def _closes(code):
    import scan_fallback as sf
    try:
        k = sf.kline(code)
        return [float(r[4]) for r in k][-(PARAMS['win'] + 2):]
    except Exception:
        return None


def _corr(a, b):
    n = min(len(a), len(b)); a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    da = math.sqrt(sum((x - ma) ** 2 for x in a)); db = math.sqrt(sum((x - mb) ** 2 for x in b))
    if not da * db:
        return 0.0
    return sum((a[i] - ma) * (b[i] - mb) for i in range(n)) / (da * db)


def compute(hist=None, today=None, save=True):
    hist = hist or json.load(open(HIST, encoding='utf-8'))
    st = hist['stocks']
    last_date = max((s['daily'][-1]['date'] for s in st.values() if s.get('daily')), default=None)
    today = today or last_date
    live = {}
    for c, s in st.items():
        if s.get('control') or not s.get('daily'):
            continue
        r = s['daily'][-1]
        if r['date'] == today:
            live[c] = r
    with cf.ThreadPoolExecutor(8) as ex:
        closes = dict(zip(live.keys(), ex.map(_closes, live.keys())))
    R = {}
    for c, cl in closes.items():
        if not cl:
            continue
        s = cl + [live[c]['close']]
        R[c] = [(s[i] / s[i - 1] - 1) * 100 for i in range(1, len(s))][-PARAMS['win']:]
    n = PARAMS['win']
    mkt = [sum(R[c][i] for c in R) / len(R) for i in range(-n, 0)]
    X = {c: [R[c][i] - mkt[i] for i in range(-n, 0)] for c in R}
    tags = {c: set(b for b in (st[c].get('boards') or []) if b not in NOISE_TAGS) for c in live}
    cands = [c for c, r in live.items() if c in X and (r['pct'] >= PARAMS['candPct'] or r['group'] == '新突破' or ((r.get('vol_ratio') or 0) >= 2 and r['pct'] > 0))]

    edges = []
    for a, b in itertools.combinations(cands, 2):
        v = _corr(X[a], X[b])
        if v < PARAMS['corrTag']:
            continue
        sd = sum(1 for x, y in zip(R[a], R[b]) if x * y > 0)
        if sd < PARAMS['sameDays']:
            continue
        if v >= PARAMS['corrHigh'] or (v >= PARAMS['corrTag'] and tags[a] & tags[b]):
            edges.append((v, a, b))
    edges.sort(reverse=True)

    cls = []
    for v, a, b in edges:
        ca = next((c for c in cls if a in c), None); cb = next((c for c in cls if b in c), None)
        if ca and cb:
            continue
        if ca:
            ca.append(b)
        elif cb:
            cb.append(a)
        else:
            cls.append([a, b])

    themes = []
    for members in cls:
        if len(members) < PARAMS['minSize']:
            continue
        avg = sum(live[c]['pct'] for c in members) / len(members)
        strong = sum(1 for c in members if live[c]['pct'] >= 3)
        if avg < PARAMS['minAvgPct'] or strong < PARAMS['minStrong']:
            continue
        members.sort(key=lambda c: -live[c]['pct'])
        lead = members[0]
        tc = Counter(t for c in members for t in tags[c])
        shared = [t for t, k in tc.most_common() if k * 2 >= len(members)]
        lb = [b for b in (st[lead].get('boards') or []) if b not in NOISE_TAGS]
        name = shared[0] if shared else (lb[0] if lb else '走势联动')
        themes.append(dict(
            name=name, size=len(members), avg_pct=round(avg, 2), shared_tag=bool(shared),
            leader=dict(code=lead, name=st[lead]['name'], pct=live[lead]['pct']),
            members=[dict(code=c, name=st[c]['name'], pct=live[c]['pct'], group=live[c]['group'],
                          view=live[c]['judge']['view'], boards=st[c].get('boards') or []) for c in members]))
    themes.sort(key=lambda t: (-t['size'], -t['avg_pct']))
    out = dict(date=today, updated=dt.datetime.now().strftime('%Y-%m-%d %H:%M'), params=PARAMS,
               cand_count=len(cands), themes=themes)
    if save:
        json.dump(out, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    return out


if __name__ == '__main__':
    o = compute()
    print(o['updated'], '候选', o['cand_count'], '题材', len(o['themes']))
    for t in o['themes']:
        print(' ·', t['name'], t['size'], '只 均 %+.2f%%' % t['avg_pct'], '领涨', t['leader']['name'], '%+.2f%%' % t['leader']['pct'],
              '|', '、'.join(m['name'] for m in t['members']))
