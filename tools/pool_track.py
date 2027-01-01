#!/usr/bin/env python3
"""股票池一周跟踪（记录 + 判断 + 次日复盘）。
对建池的个股逐只记录：入池时间/入池价、每日 开高低收/涨跌幅/换手/量比/评分/分组，
并给出当日「分析判断」（看多/中性/看空 + 理由），次日运行时自动回填「复盘」（判断是否命中）。
数据：腾讯实时报价 + 日 K（腾讯 ifzq，失败回退新浪）。
用法：python3 pool_track.py            # 输出一行 JSON（含 text 手机可读摘要），并把记录写到 data/pool_track.json
      python3 pool_track.py --pool a.json
记录文件格式 data/pool_track.json：
{ created, updated, days:[{date,day,avg,up,down,judge:{看多:[命中,失误,偏差],...}}],
  stocks:{ code:{ code,name,tier,entry_date,entry_price,entry_score,
                  daily:[{date,open,high,low,close,pct,turnover,vol_ratio,score,group,
                          judge:{view,reason}, review:{next_pct,result,text} }] } } }
"""
import json, os, re, sys, time, datetime as dt, concurrent.futures as cf
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from intraday_check import DEFAULT_POOL, quotes, kline, get

# 12-28 建池时的入池总分（来自建池推送）
ENTRY_SCORE = {'002530': 10, '600868': 10, '002645': 10, '002559': 10, '000582': 9, '600428': 8, '300092': 8, '600579': 7, '002448': 9, '600843': 9,
               '002580': 8.5, '002733': 8.5, '000768': 8.5, '002366': 8.5, '600058': 8.5, '002145': 8.5, '603969': 8.5, '002617': 8, '002255': 8, '000738': 8,
               '600765': 8, '300358': 8, '300320': 7.5, '601678': 7.5, '300341': 7.5, '002734': 7.5, '000985': 7.5, '000777': 7.5, '603308': 7, '600468': 7,
               '002258': 7, '000546': 7, '002380': 7, '600391': 6.5, '600719': 6.5, '300415': 6.5, '300217': 6.5, '601177': 6.5, '300407': 6.5, '002584': 6,
               '600714': 6, '600986': 6, '002012': 6, '301696': 6, '600793': 6, '002480': 6}

HERE = os.path.dirname(os.path.abspath(__file__))
HIST = os.path.join(HERE, '..', 'data', 'pool_track.json')


def kline_with_today(code, q):
    last = None
    for attempt in range(5):
        try:
            raw = kline(code)
            break
        except Exception as e:  # noqa  新浪偶发限流，稍后重试
            last = e; time.sleep(1.5 * (attempt + 1))
    else:
        raise last
    rows = [[r[0]] + [float(x) for x in r[1:]] for r in raw]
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
    """按 rules.md A–E 规则打分（B2 用成交量倍数）。"""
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
    anomaly = ''
    if an >= 0:
        h('B1', True); h('B2', True)
        after = cl[an + 1:]
        h('B3', (not after or min(after) >= min(wc) * 0.995) and cl[-1] >= cl[-2] * 0.995)
        anomaly = dates[an][5:]
    h('C1', m5 >= m10); h('C2', m10 >= m20 * 0.99); h('C3', cl[-1] >= m5 * 0.98)
    prev_high = max(hi[-41:-1]) if n > 41 else max(hi[:-1])
    d1 = cl[-1] >= prev_high                     # v2.0：D1 只看收盘，盘中触及不算突破
    dist = (prev_high / cl[-1] - 1) * 100        # 与网页同口径：前高不含当日
    if d1:
        h('D1', True)
    else:
        h('D2', dist <= 3)
    wavg = sum(vo[wStart:wEnd + 1]) / len(wc) if wc else 0
    h('E1', wavg and sum(vo[-3:]) / 3 >= wavg * 1.2); h('E2', 1 <= turn <= 20)
    avg5v = sum(vo[-6:-1]) / 5 if n > 5 else 0
    return dict(score=round(min(10.0, sc), 1), d1=d1, prev_high=round(prev_high, 2), window_low=round(min(lo[wStart:wEnd + 1]), 2),
                anomaly=anomaly, ma5=round(m5, 2), ma10=round(m10, 2), vol_ratio=round(vo[-1] / avg5v, 2) if avg5v else 0,
                hits=''.join(sorted(hit, key=lambda x: ('ABCDE'.index(x[0]), x))))


def judge(code, q, s, tier, chg, group):
    """当日分析判断：返回 (view, reason)。view ∈ 看多/中性/看空"""
    price, pct = q['price'], q['pct']; vr = s['vol_ratio']
    rng = q['high'] - q['low']; pos = (price - q['low']) / rng if rng > 0 else 0.5
    if group == '新突破':
        return '看多', '新突破近40日前高 %.2f，量比 %.1f%s' % (s['prev_high'], vr, '，收在日内高位' if pos >= 0.67 else '')
    if s['d1'] and pct > 0 and vr >= 1.2:
        return '看多', '站稳前高 %.2f 之上，量比 %.1f 放量' % (s['prev_high'], vr)
    if price < s['window_low']:
        return '看空', '跌破横盘窗口低点 %.2f，起爆结构失效' % s['window_low']
    if chg <= -5 and pct < 0:
        return '看空', '入池以来 %.1f%% 且今日继续下跌，趋势走坏' % chg
    if pct <= -3 and vr >= 1.5:
        return '看空', '放量下跌（今日 %+.2f%%，量比 %.1f）' % (pct, vr)
    if price < s['ma10'] and pct < 0:
        return '看空', '收在 10 日线 %.2f 下方，短期转弱' % s['ma10']
    if tier == '突破候选' and s['prev_high'] * 0.98 <= price <= s['prev_high'] * 1.04 and pct < 0 and vr < 0.8:
        return '看多', '回踩起爆位 %.2f 缩量（量比 %.1f），视为洗盘' % (s['prev_high'], vr)
    if s['score'] >= 7 and price >= s['ma5'] and pct >= 0:
        return '看多', '均线多头、评分 %.1f，站在 5 日线 %.2f 上方' % (s['score'], s['ma5'])
    if price >= s['ma5'] and pct > 0:
        return '中性', '站上 5 日线 %.2f 但量能不足（量比 %.1f），观望' % (s['ma5'], vr)
    if price < s['ma5'] and price >= s['ma10']:
        return '中性', '5 日线 %.2f 与 10 日线 %.2f 之间震荡' % (s['ma5'], s['ma10'])
    return '中性', '方向未明：评分 %.1f，量比 %.1f，等待量价确认' % (s['score'], vr)


def plan_of(tier, d, boom):
    """基于当日判断给出关键价位与应对（写入 judge.plan）。boom = 起爆位（突破候选取入池时的 40 日前高；异动观察取首次突破日或当前前高）"""
    price = d['close']; v = d['judge']['view']; m10 = d['ma10']
    stop = round(boom * 0.97, 2)
    levels = '关键价位：起爆位 %.2f · 止损参照 %.2f · MA5 %.2f / MA10 %.2f' % (boom, stop, d['ma5'], m10)
    if v == '看多' and price >= boom:
        act = ('已站上起爆位：持仓以 %.2f 为止盈/止损参照，收盘跌回起爆位下方按假突破处理；未持仓不追高，'
               '等回踩 %.2f–%.2f 缩量再考虑，追高需控制仓位（T+1 当日无法卖出）' % (boom, boom * 0.98, boom * 1.04))
    elif v == '看多':
        act = '仍在起爆位下方：以站上 %.2f 且量比 ≥ 1.2 为确认信号，未确认前不提前埋伏；跌破 MA10 %.2f 则取消观察' % (boom, m10)
    elif v == '看空':
        act = '结构走弱：持仓按止损处理、不补仓；观望者等重新站上 %.2f 并放量再看' % boom
    else:
        act = '方向未明：放量站上 %.2f 转多，跌破起爆位 %.2f 或 MA10 %.2f 转空，区间内以观望为主' % (boom, boom, m10)
    return levels + '。应对：' + act


def review_of(view, next_pct):
    """用次日涨跌检验当日判断。返回 (result, text)"""
    if next_pct is None:
        return None, ''
    if view == '看多':
        r = '命中' if next_pct >= 1 else '失误' if next_pct <= -1 else '偏差'
    elif view == '看空':
        r = '命中' if next_pct <= -1 else '失误' if next_pct >= 1 else '偏差'
    else:
        r = '命中' if abs(next_pct) < 2 else '偏差'
    return r, '判断%s，次日 %+.2f%% → %s' % (view, next_pct, r)


def backfill(st, code, today):
    """入池后未记录的交易日（追加进池的个股）用日 K 补录行情，判断标为「—」（当日未做判断，不计入复盘）。"""
    have = {d['date'] for d in st['daily']}
    try:
        rows = [[r[0]] + [float(x) for x in r[1:]] for r in kline(code)]
    except Exception:
        return 0
    add = []
    for i, r in enumerate(rows):
        if r[0] < st['entry_date'] or r[0] >= today or r[0] in have:
            continue
        pc = rows[i - 1][4] if i and rows[i - 1][4] else r[4]
        base = [x[5] for x in rows[max(0, i - 5):i]]
        add.append(dict(date=r[0], open=r[1], high=r[2], low=r[3], close=r[4], pct=round((r[4] / pc - 1) * 100, 2),
                        chg_pool=round((r[4] / st['entry_price'] - 1) * 100, 2), turnover=None,
                        vol_ratio=round(r[5] / (sum(base) / len(base)), 2) if base else None, score=None, group='补录',
                        judge=dict(view='—', reason='补录：入池当日未记录判断', plan=''), backfill=True))
    st['daily'] += add; st['daily'].sort(key=lambda d: d['date'])
    return len(add)


BENCH = {'sh000300': '沪深300', 'sz399006': '创业板指', 'sh000852': '中证1000'}


def index_kline(symbol, n=120):
    """指数日 K（腾讯）→ [date, open, high, low, close, vol]"""
    path = 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,qfq' % (symbol, n)
    j = json.loads(get(path))
    d = j['data'][symbol]
    return [[r[0], float(r[1]), float(r[3]), float(r[4]), float(r[2]), float(r[5])] for r in (d.get('qfqday') or d.get('day') or [])]


def bench_backfill(hist):
    """补齐缺失交易日的指数基准（用指数日 K 回补），避免「超额」列出现「—」。"""
    days = [d['date'] for d in hist.get('days', [])]
    bench = hist.setdefault('bench', {})
    miss = [d for d in days if not bench.get(d)]
    if not miss:
        return 0
    filled = 0
    for symbol, name in BENCH.items():
        try:
            rows = index_kline(symbol, 160)
        except Exception:
            continue
        m = {}
        for i, r in enumerate(rows):
            if i == 0:
                continue
            m[r[0]] = dict(name=name, pct=round((r[4] / rows[i - 1][4] - 1) * 100, 2), close=round(r[4], 2))
        for d in miss:
            if d in m:
                bench.setdefault(d, {})[symbol] = m[d]
                filled += 1
    return filled


def bench_today():
    """当日基准涨跌（腾讯实时）：指数代码 → {name, pct}。"""
    try:
        txt = get('https://qt.gtimg.cn/q=' + ','.join(BENCH)).decode('gbk', 'ignore')
        out = {}
        for line in txt.split('\n'):
            m = re.search(r'v_(\w+)="(.*)"', line)
            if not m or m.group(1) not in BENCH:
                continue
            f = m.group(2).split('~')
            out[m.group(1)] = dict(name=BENCH[m.group(1)], pct=round(float(f[32] or 0), 2), close=float(f[3] or 0))
        return out
    except Exception:
        return {}


def fwd_metrics(st, code, today, bar=None):
    """每条记录向后看 5 个交易日（T+1 起）：次日/3日/5日收益、最大有利 MFE / 不利 MAE、D1 突破后 3 日内是否跌回前高（假突破）。
    含当日 K（15:10 运行时已收盘），随每天运行逐步补齐；不改变已有判断。"""
    try:
        rows = [[r[0]] + [float(x) for x in r[1:]] for r in kline(code)]
    except Exception:
        return
    rows = [r for r in rows if r[0] < today]
    if bar and bar.get('price'):
        rows.append([today, bar['open'], bar['high'], bar['low'], bar['price'], bar.get('vol', 0)])
    idx = {r[0]: i for i, r in enumerate(rows)}
    for d in st['daily']:
        i = idx.get(d['date'])
        if i is None:
            continue
        f = rows[i + 1:i + 6]
        if not f:
            continue
        c0 = d['close']
        d['fwd'] = dict(n=len(f), r1=round((f[0][4] / c0 - 1) * 100, 2),
                        r3=round((f[2][4] / c0 - 1) * 100, 2) if len(f) >= 3 else None,
                        r5=round((f[4][4] / c0 - 1) * 100, 2) if len(f) >= 5 else None,
                        mfe=round((max(x[2] for x in f) / c0 - 1) * 100, 2), mae=round((min(x[3] for x in f) / c0 - 1) * 100, 2))
        if d.get('d1') and d.get('prev_high'):
            f3 = f[:3]
            if any(x[4] < d['prev_high'] for x in f3):   # 与网页/回测同口径：收盘跌回前高才算假突破
                d['fb'] = True
            elif len(f3) >= 3:
                d['fb'] = False
            else:
                d.pop('fb', None)


def sync_pool_only():
    """只把池内新个股同步进记录（按入池日用日 K 补录行情，判断标「—」），不写当日实时行；用于盘中追加历史选股后立即生效。"""
    from pool_store import load_pool, POOL
    pool = load_pool() if os.path.exists(POOL) else DEFAULT_POOL
    items = pool['items']; created = pool.get('created', '2026-12-28'); today = dt.date.today().isoformat()
    try:
        hist = json.load(open(HIST, encoding='utf-8'))
    except Exception:
        hist = {}
    if hist.get('created') != created or 'stocks' not in hist:
        hist = {'created': created, 'days': [], 'stocks': {}}
    added = 0
    for it in items:
        code = str(it['code']); escore = it.get('score', 0)
        st = hist['stocks'].setdefault(code, dict(code=code, name=it['name'], tier=it.get('tier') or '异动观察', entry_date=it.get('entry_date') or created,
                                                entry_price=it.get('price0') or 0, entry_score=escore, daily=[]))
        if not st['daily']:
            added += 1
        if it.get('control'): st['control'] = it['control']
        if it.get('boards'): st['boards'] = it['boards']
        if it.get('entry_slot'): st['entry_slot'] = it['entry_slot']
        backfill(st, code, today); fwd_metrics(st, code, today)
    hist['updated'] = dt.datetime.now().strftime('%Y-%m-%d %H:%M')
    json.dump(hist, open(HIST, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    import validate_stats
    validate_stats.build(hist, os.path.join(HERE, '..', 'data', 'validate.json'))
    print(json.dumps(dict(added=added, total=len(hist['stocks'])), ensure_ascii=False))


def main():
    from pool_store import load_pool, POOL
    pool = DEFAULT_POOL
    if os.path.exists(POOL):
        pool = load_pool()
    if '--pool' in sys.argv:
        pool = json.load(open(sys.argv[sys.argv.index('--pool') + 1], encoding='utf-8'))
    items = pool['items']; created = pool.get('created', '2026-12-28')
    now = dt.datetime.now(); today = now.date().isoformat()
    qs = quotes([str(i[0] if isinstance(i, list) else i['code']) for i in items])

    # 读取历史记录
    try:
        hist = json.load(open(HIST, encoding='utf-8'))
    except Exception:
        hist = {}
    if hist.get('created') != created or 'stocks' not in hist:
        hist = {'created': created, 'days': [], 'stocks': {}}

    def one(it):
        if isinstance(it, dict):
            code, name, tier, price0, escore = it['code'], it['name'], it['tier'], it.get('price0') or it.get('price', 0), it.get('score', 0)
        else:
            code, name, tier, price0 = it[:4]; escore = ENTRY_SCORE.get(str(it[0]), 0)
        code = str(code); q = qs.get(code)
        if not q or q['price'] <= 0:
            return None
        try:
            s = score(code, q)
        except Exception as e:  # noqa
            return dict(code=code, name=name, err=str(e))
        chg = (q['price'] / price0 - 1) * 100
        ctrl = it.get('control') if isinstance(it, dict) else None
        if ctrl and not tier:
            tier = '异动观察'
        if tier == '异动观察' and s['d1']:
            grp = '新突破'
        elif chg >= 10:
            grp = '延续强势'
        elif chg <= -5 or q['price'] < s['window_low'] or (s['score'] < 6 and q['pct'] < 0):
            grp = '走弱'
        else:
            grp = '跟踪中'
        view, reason = judge(code, q, s, tier, chg, grp)
        return dict(code=code, name=name, tier=tier, price0=price0, entry_score=escore, control=ctrl, boards=it.get('boards') if isinstance(it, dict) else None,
                    slot=(it.get('entry_slot') if isinstance(it, dict) else None), price=q['price'], open=q['open'], high=q['high'], low=q['low'],
                    pct=round(q['pct'], 2), chg_pool=round(chg, 2), turnover=round(q['turnover'], 2), score=s['score'], group=grp,
                    vol_ratio=s['vol_ratio'], anomaly=s['anomaly'], d1=s['d1'], prev_high=s['prev_high'], ma5=s['ma5'], ma10=s['ma10'],
                    window_low=s['window_low'], hits=s['hits'], judge=dict(view=view, reason=reason))

    with cf.ThreadPoolExecutor(6) as ex:
        rows = [r for r in ex.map(one, items) if r]
    errs = [r for r in rows if r.get('err')]
    rows = [r for r in rows if not r.get('err')]

    # 写入每只股票的 daily 记录，并回填复盘
    for r in rows:
        it = next((x for x in items if str(x['code'] if isinstance(x, dict) else x[0]) == r['code']), {})
        entry_date = it.get('entry_date') if isinstance(it, dict) else None
        st = hist['stocks'].setdefault(r['code'], dict(code=r['code'], name=r['name'], tier=r['tier'], entry_date=entry_date or created, entry_price=r['price0'], entry_score=r['entry_score'], daily=[]))
        if entry_date and st['entry_date'] != entry_date and not st['daily']:
            st['entry_date'] = entry_date
        st['name'] = r['name']; st['group'] = r['group']; st['tier'] = r['tier']
        if r.get('control'): st['control'] = r['control']
        if r.get('boards'): st['boards'] = r['boards']
        if r.get('slot'): st['entry_slot'] = r['slot']
        if r['entry_score']: st['entry_score'] = r['entry_score']
        backfill(st, r['code'], today)
        if r['entry_score']: st['entry_score'] = r['entry_score']
        rec = dict(date=today, open=r['open'], high=r['high'], low=r['low'], close=r['price'], pct=r['pct'], chg_pool=r['chg_pool'],
                   turnover=r['turnover'], vol_ratio=r['vol_ratio'], score=r['score'], group=r['group'], judge=r['judge'],
                   d1=r['d1'], hits=r['hits'], prev_high=r['prev_high'], ma5=r['ma5'], ma10=r['ma10'], window_low=r['window_low'])
        # 起爆位：突破候选 = 入池价（突破日收盘，固定）；异动观察 = 首次突破日的前高（之后固定），尚未突破则随当前前高更新
        if r['tier'] == '突破候选' or r['group'] == '新突破':
            if not st.get('boom'):
                st['boom'] = r['price0'] if r['tier'] == '突破候选' else r['prev_high']
        elif not st.get('boomed'):
            st['boom'] = r['prev_high']
        if r['group'] == '新突破':
            st['boomed'] = True
        rec['judge']['plan'] = plan_of(r['tier'], rec, st['boom'])
        st['daily'] = [d for d in st['daily'] if d['date'] != today] + [rec]
        st['daily'].sort(key=lambda d: d['date'])
        for i, d in enumerate(st['daily']):
            if d['judge']['view'] == '—':
                d.pop('review', None); continue
            if i + 1 < len(st['daily']):
                res, txt = review_of(d['judge']['view'], st['daily'][i + 1]['pct'])
                d['review'] = dict(next_pct=st['daily'][i + 1]['pct'], result=res, text=txt)
            else:
                d.pop('review', None)
        fwd_metrics(st, r['code'], today, r)

    # 基准（当日实时）
    hist.setdefault('bench', {})[today] = bench_today()

    # 每日汇总 + 判断复盘统计（对照组不计入池子均值）
    rows = [r for r in rows if not r.get('control')]
    chgs = [r['chg_pool'] for r in rows]
    avg = round(sum(chgs) / len(chgs), 2) if chgs else 0
    up = sum(1 for c in chgs if c > 0.05); down = sum(1 for c in chgs if c < -0.05)
    day_n = (now.date() - dt.date.fromisoformat(created)).days
    jd = {v: dict(命中=0, 失误=0, 偏差=0, total=0) for v in ('看多', '中性', '看空')}
    for st in hist['stocks'].values():
        if st['daily'] and st['daily'][-1]['date'] == today:
            v = st['daily'][-1]['judge']['view']
            if v in jd: jd[v]['total'] += 1
    # 上一交易日的判断 → 今日验证
    prev = {}
    for st in hist['stocks'].values():
        d = st['daily']
        if len(d) >= 2 and d[-1]['date'] == today and d[-2].get('review'):
            res = d[-2]['review']['result']
            if res: prev[res] = prev.get(res, 0) + 1
            if res and d[-2]['judge']['view'] in jd: jd[d[-2]['judge']['view']][res] += 1
    hist['days'] = [d for d in hist['days'] if d['date'] != today]
    hist['days'].append(dict(date=today, day=day_n, avg=avg, up=up, down=down, judge_today={v: jd[v]['total'] for v in jd}, review_prev=prev))
    hist['days'].sort(key=lambda d: d['date'])
    try:
        bench_backfill(hist)
    except Exception as e:  # noqa
        print('bench_backfill failed: %s' % e, file=sys.stderr)
    hist['updated'] = now.strftime('%Y-%m-%d %H:%M')
    try:
        import validate_stats
        validate_stats.build(hist, '/tmp/validate_test.json' if '--no-save' in sys.argv else os.path.join(HERE, '..', 'data', 'validate.json'))
    except Exception as e:  # noqa
        print('validate_stats failed: %s' % e, file=sys.stderr)
    themes = None
    try:
        import theme_cluster
        themes = theme_cluster.compute(hist, today, save='--no-save' not in sys.argv)
    except Exception as e:  # noqa
        print('theme_cluster failed: %s' % e, file=sys.stderr)
    if '--no-save' not in sys.argv:
        # 无逐日记录的股票（如北交所取不到行情）不写入，避免网页排序读到空记录
        for c in [c for c, s in hist['stocks'].items() if not s.get('daily')]:
            hist['stocks'].pop(c, None)
        try:
            os.makedirs(os.path.dirname(HIST), exist_ok=True)
            json.dump(hist, open(HIST, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        except Exception:
            pass
        else:
            import subprocess
            g = lambda *a: subprocess.run(['git', '-c', 'user.name=linmiao073', '-c', 'user.email=linmiao073@users.noreply.github.com', *a], cwd=os.path.dirname(HERE), capture_output=True)
            g('add', 'data/pool_track.json', 'data/pool.json', 'data/validate.json', 'data/themes.json')
            if g('status', '--porcelain', 'data/pool_track.json', 'data/pool.json', 'data/validate.json', 'data/themes.json').stdout.strip():
                g('commit', '-q', '-m', 'track: 股票池跟踪快照 + 验证统计'); g('push', '-q', 'origin', 'main')

    # 手机可读摘要
    lines = ['股票池跟踪 第 %d 天（建池 %s）· 池子 %d 只 · 平均 %+.2f%%（涨 %d 跌 %d）' % (day_n, created[5:], len(rows), avg, up, down)]
    if prev:
        lines.append('昨日判断复盘：命中 %d · 失误 %d · 偏差 %d' % (prev.get('命中', 0), prev.get('失误', 0), prev.get('偏差', 0)))
    # 板块异动：按板块汇总新突破/看多只数（对照组不计）
    bag = {}
    for r in rows:
        bs = hist['stocks'][r['code']].get('boards') or []
        bull = r['group'] == '新突破' or r['judge']['view'] == '看多'
        for b in bs:
            a = bag.setdefault(b, dict(n=0, bull=0, brk=0, pcts=[], names=[]))
            a['n'] += 1; a['pcts'].append(r['pct'])
            if bull: a['bull'] += 1; a['names'].append(('★' if r['group'] == '新突破' else '') + r['name'])
            if r['group'] == '新突破': a['brk'] += 1
    mv = sorted([dict(b=b, **a, pct=sum(a['pcts']) / len(a['pcts'])) for b, a in bag.items() if (a['brk'] or a['bull'] >= 2) and a['n'] >= 3], key=lambda a: (-a['brk'], -a['bull'], -a['pct']))[:6]
    if themes and themes.get('themes'):
        lines.append('【题材异动（跨板块联动）】' + '；'.join('%s %d只（均 %+.1f%%：%s）' % (t['name'], t['size'], t['avg_pct'], '、'.join(m['name'] for m in t['members'])) for t in themes['themes'][:4]))
    if mv:
        lines.append('【板块异动】' + '；'.join('%s 看多 %d/%d（今日均 %+.1f%%：%s）' % (a['b'], a['bull'], a['n'], a['pct'], '、'.join(a['names'][:3]) + ('等' if len(a['names']) > 3 else '')) for a in mv))
    bfmt = lambda r: ('· ' + '/'.join((hist['stocks'][r['code']].get('boards') or [])[:2]) + ' ') if hist['stocks'][r['code']].get('boards') else ''
    fmt = lambda r: '- %s %s %s· 入池 %s%s · 入池以来 %+.2f%% · 今日 %+.2f%% · 换手 %s · 判断%s（%s）' % (r['name'], r['code'], bfmt(r), hist['stocks'][r['code']]['entry_date'][5:], '' if r['tier'] == '突破候选' else '·观察', r['chg_pool'], r['pct'], ('%.1f%%' % r['turnover']) if r['turnover'] is not None else '—', r['judge']['view'], r['judge']['reason'])
    for g in ('新突破', '延续强势', '走弱'):
        sel = [r for r in rows if r['group'] == g]
        if sel:
            sel = sorted(sel, key=lambda r: -r['chg_pool'])
            if g == '走弱' and len(sel) > 15:
                lines.append('【走弱 %d 只，仅列跌最多 15 只】' % len(sel)); lines += [fmt(r) for r in sel[:15]]
            else:
                lines.append('【%s】' % g); lines += [fmt(r) for r in sel]
    vt = lambda r: {'看多': 0, '中性': 1, '看空': 2}[r['judge']['view']]
    bull = sorted([r for r in rows if r['judge']['view'] == '看多'], key=lambda r: -r['chg_pool'])
    if bull:
        lines.append('【明日看多 %d 只】' % len(bull)); lines += [fmt(r) for r in bull[:10]]
        if len(bull) > 10: lines.append('（看多共 %d 只，仅列前 10，完整记录见网页「一周记录」）' % len(bull))
    mid = sorted([r for r in rows if r['group'] == '跟踪中' and r['judge']['view'] != '看多'], key=lambda r: -r['chg_pool'])[:5]
    if mid:
        lines.append('【跟踪中·涨幅前 5】'); lines += [fmt(r) for r in mid]
    print(json.dumps(dict(time=now.strftime('%Y-%m-%d %H:%M'), day=day_n, count=len(rows), avg=avg, up=up, down=down,
                          errors=errs, review_prev=prev, judge_today={v: jd[v]['total'] for v in jd},
                          groups={g: sum(1 for r in rows if r['group'] == g) for g in ('新突破', '延续强势', '走弱', '跟踪中')},
                          text='\n'.join(lines), rows=rows), ensure_ascii=False))


if __name__ == '__main__':
    try:
        if '--sync' in sys.argv:
            sync_pool_only(); sys.exit(0)
        main()
    except Exception as e:  # noqa
        print(json.dumps(dict(error=str(e)), ensure_ascii=False)); sys.exit(1)
