#!/usr/bin/env python3
"""验证统计（只读）：从 data/pool_track.json 计算对照组对比、规则贡献、分时段、判断校准、假突破率、MFE/MAE。
输出 data/validate.json 供网页「验证」页签展示。样本 < MIN_N 的格子标 low=True，网页提示「样本少」。
口径：收益均以记录日收盘为基准（T+1 起算）；超额 = 该组平均次日收益 − 次日中证1000 涨跌（池子以中小盘为主）；同时给出沪深300 作参考。
"""
import json, os, re, sys, datetime as dt
from collections import defaultdict

MIN_N = 30
VIEWS = ('看多', '中性', '看空')
GROUPS = [('cand_a', '突破候选'), ('cand_b', '异动观察'), ('ctrl_hot', '对照 · 过热板块候选'), ('ctrl_below', '对照 · 5–6 分落选')]
RULES = ['D1', 'D2', 'B1', 'B2', 'B3', 'C1', 'C2', 'C3', 'E1', 'E2', 'A1']
SLOTS = ['盘前名单', '早盘确认', '尾盘确认', '建池', '手动添加']


def has_rule(d, rl):
    """命中规则判定：兼容数组（v2.0）与无分隔字符串（旧数据），避免子串误判。"""
    h = d.get('hits')
    if isinstance(h, list):
        return rl in h
    return bool(re.search(r'(?<![A-Z0-9])' + rl + r'(?![0-9])', h or ''))


def mean(v):
    v = [x for x in v if x is not None]
    return round(sum(v) / len(v), 2) if v else None


def stat(recs, bench):
    """recs: daily 记录列表 → 次日/3日 收益、胜率、超额。"""
    r1 = [d['fwd']['r1'] for d in recs if d.get('fwd') and d['fwd'].get('r1') is not None]
    r3 = [d['fwd']['r3'] for d in recs if d.get('fwd') and d['fwd'].get('r3') is not None]
    # 基准取「次日」那天的涨跌：记录日 d 的次日 = bench 中 > d.date 的最近一天
    bd = sorted(bench)
    nb = []; nh = []
    for d in recs:
        if not d.get('fwd') or d['fwd'].get('r1') is None:
            continue
        nxt = [x for x in bd if x > d['date']]
        if nxt:
            nb.append(bench[nxt[0]].get('sh000852', {}).get('pct'))
            nh.append(bench[nxt[0]].get('sh000300', {}).get('pct'))
    nb = [x for x in nb if x is not None]; nh = [x for x in nh if x is not None]
    return dict(n=len(r1), n3=len(r3), avg1=mean(r1), win1=round(100 * sum(1 for x in r1 if x > 0) / len(r1), 1) if r1 else None,
                avg3=mean(r3), win3=round(100 * sum(1 for x in r3 if x > 0) / len(r3), 1) if r3 else None,
                bench1=mean(nb), hs300=mean(nh), ex1=(round(mean(r1) - mean(nb), 2) if (mean(r1) is not None and mean(nb) is not None) else None),
                low=len(r1) < MIN_N)


def median(v):
    v = sorted(x for x in v if x is not None)
    return round(v[len(v) // 2], 2) if v else None


def build(hist, out):
    bench = hist.get('bench', {})
    stocks = list(hist.get('stocks', {}).values())
    alld = [(st, d) for st in stocks for d in st['daily'] if d.get('judge')]
    # 统计只用「当日真实记录」，补录行（judge.view == '—'）不参与，避免稀释结论
    alld = [(st, d) for st, d in alld if d['judge']['view'] != '—']
    recs = [d for _, d in alld]
    real = recs

    def grp(st):
        if st.get('control') == 'hot':
            return 'ctrl_hot'
        if st.get('control') == 'below':
            return 'ctrl_below'
        return 'cand_a' if st.get('tier') == '突破候选' else 'cand_b'

    by_g = defaultdict(list)
    for st, d in alld:
        by_g[grp(st)].append(d)
    groups = [dict(key=k, label=lb, **stat(by_g[k], bench)) for k, lb in GROUPS]

    # 规则贡献：命中该规则的记录（仅正式候选）
    rules = []
    for rl in RULES:
        sel = [d for st, d in alld if not st.get('control') and has_rule(d, rl)]
        if sel:
            rules.append(dict(rule=rl, **stat(sel, bench)))
    rules.sort(key=lambda r: (r['avg1'] is None, -(r['avg1'] or 0)))

    # 分时段（入池时所在推送）
    slots = []
    for sl in SLOTS:
        sel = [d for st, d in alld if not st.get('control') and (st.get('entry_slot') or '建池') == sl]
        if sel:
            slots.append(dict(slot=sl, **stat(sel, bench)))

    # 判断校准
    judge = []
    for v in VIEWS:
        sel = [d for st, d in alld if not st.get('control') and d['judge']['view'] == v]
        rv = [d for d in sel if d.get('review') and d['review'].get('result')]
        judge.append(dict(view=v, n=len(sel), reviewed=len(rv), hit=sum(1 for d in rv if d['review']['result'] == '命中'),
                          miss=sum(1 for d in rv if d['review']['result'] == '失误'), dev=sum(1 for d in rv if d['review']['result'] == '偏差'),
                          avg_next=mean([d['review']['next_pct'] for d in rv]), low=len(rv) < MIN_N))

    # 假突破：D1 突破记录 3 日内是否跌回前高
    fbs = [d['fb'] for st, d in alld if d.get('fb') is not None and not st.get('control')]
    fb = dict(n=len(fbs), fb=sum(1 for x in fbs if x), rate=round(100 * sum(1 for x in fbs if x) / len(fbs), 1) if fbs else None, low=len(fbs) < MIN_N)

    # MFE/MAE：看多记录（含对照组的看多？只看正式池）
    bulls = [d for st, d in alld if not st.get('control') and d['judge']['view'] == '看多' and d.get('fwd')]
    full = [d for d in bulls if d['fwd'].get('r5') is not None]
    mfe = dict(n=len(bulls), n5=len(full), med_mfe=median([d['fwd']['mfe'] for d in full]), med_mae=median([d['fwd']['mae'] for d in full]),
               stop3=round(100 * sum(1 for d in full if d['fwd']['mae'] <= -3) / len(full), 1) if full else None,
               tp5=round(100 * sum(1 for d in full if d['fwd']['mfe'] >= 5) / len(full), 1) if full else None,
               low=len(full) < MIN_N)

    # 按日：池子均值 vs 基准
    byday = []
    for dday in hist.get('days', []):
        b = bench.get(dday['date'], {}).get('sh000300', {}).get('pct')
        z = bench.get(dday['date'], {}).get('sh000852', {}).get('pct')
        byday.append(dict(date=dday['date'], n=dday['up'] + dday['down'], avg=dday['avg'], up=dday['up'], down=dday['down'], hs300=b, zz1000=z,
                          ex=(round(dday['avg'] - z, 2) if z is not None else None)))

    # 采集进度：每组至少 MIN_N 个「有次日收益」的样本才算够
    g_n = {g['key']: g['n'] for g in groups}
    samples = dict(cand=sum(1 for st in stocks if not st.get('control')), ctrl=sum(1 for st in stocks if st.get('control')),
                   records=len(real), fwd1=sum(1 for d in recs if d.get('fwd') and d['fwd'].get('r1') is not None),
                   target=MIN_N, groups=g_n,
                   minGroup=min([v for k, v in g_n.items() if k.startswith('cand')] or [0]))
    outd = dict(updated=dt.datetime.now().strftime('%Y-%m-%d %H:%M'), minN=MIN_N, days=len(hist.get('days', [])), samples=samples,
                groups=groups, rules=rules, slots=slots, judge=judge, fb=fb, mfe=mfe, byDay=byday,
                note='收益以记录日收盘为基准、T+1 起算；超额 = 次日收益 − 次日中证1000 涨跌（池子以中小盘为主）；样本少于 %d 的格子标「样本少」，仅供参考。' % MIN_N)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(outd, open(out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    return outd


if __name__ == '__main__':
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    build(json.load(open(os.path.join(root, 'data', 'pool_track.json'), encoding='utf-8')), os.path.join(root, 'data', 'validate.json'))
    print('ok')
