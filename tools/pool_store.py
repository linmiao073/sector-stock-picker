#!/usr/bin/env python3
"""服务器端跟踪池 data/pool.json：每日选股结果只追加、不覆盖，供一周记录与网页「股票池」共用。
条目：{code, name, tier, score, price0, entry_date, entry_slot, seen:[{date,slot,tier,score,price}], note?}
同一只股票多日入选时保留最早入池日，其余写入 seen，便于回看「哪天被选出来、当时多少分」。
"""
import json, os, datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
POOL = os.path.join(ROOT, 'data', 'pool.json')


def load_pool():
    try:
        return json.load(open(POOL, encoding='utf-8'))
    except Exception:
        return {"created": dt.date.today().isoformat(), "items": [], "note": "服务器端跟踪池：只追加不覆盖"}


def save_pool(p):
    tmp = POOL + '.tmp'
    json.dump(p, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    os.replace(tmp, POOL)


def append_pool(items, date=None, slot=None, note=None, control=None):
    """把一批 {code,name,tier,score,price,boards?,hits?} 追加到池子；返回 (新增只数, 已存在只数)。
    control：对照组标记（'hot' 过热板块候选 / 'below' 5–6 分落选），只记录不推送。已在正式池的股票不再降为对照。"""
    p = load_pool()
    date = date or dt.date.today().isoformat()
    idx = {str(it['code']): it for it in p['items']}
    new = dup = 0
    for it in items:
        code = str(it['code'])
        if code[:1] in ('4', '8', '9'):
            continue  # 北交所不看（用户 2026-12-30 要求）
        seen = {"date": date, "slot": slot, "tier": it.get('tier'), "score": it.get('score'), "price": it.get('price')}
        if code in idx:
            dup += 1
            if control and not idx[code].get('control') and idx[code].get('entry_date', '9') <= date:
                continue  # 正式池已有的不记为对照
            s = idx[code].setdefault('seen', [])
            if not any(x.get('date') == date and x.get('slot') == slot for x in s):
                s.append(seen)
            continue
        new += 1
        rec = {"code": code, "name": it['name'], "tier": it.get('tier') or '异动观察', "score": it.get('score') or 0,
               "price0": it.get('price') or it.get('price0') or 0, "entry_date": date, "entry_slot": slot, "seen": [seen]}
        if it.get('boards'):
            bs = it['boards'] if isinstance(it['boards'], list) else [it['boards']]
            rec['boards'] = [b for b in bs if b][:3]   # 板块标签最多留 3 个，与网页展示一致
        if it.get('hits'):
            rec['hits'] = it['hits']
        if control:
            rec['control'] = control
        if note:
            rec['note'] = note
        p['items'].append(rec); idx[code] = rec
    save_pool(p)
    return new, dup
