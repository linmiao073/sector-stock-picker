#!/usr/bin/env python3
"""把一次定时推送的结果发布到网页版（GitHub Pages）。

用法：
  python3 tools/publish_push.py <结果json路径>

结果 json 格式见 data/latest.json；必填字段：slot, time, items[]（code/name/tier/score）。
脚本会校验 json，覆盖 data/latest.json，并按 linmiao073 身份 commit + push 到 main。
"""
import json, os, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, 'data', 'latest.json')
GIT_ID = ['-c', 'user.name=linmiao073', '-c', 'user.email=linmiao073@users.noreply.github.com']


def main(src):
    with open(src, encoding='utf-8') as f:
        data = json.load(f)
    for k in ('slot', 'time', 'items'):
        if k not in data:
            raise SystemExit(f'结果 json 缺少字段 {k}')
    if not isinstance(data['items'], list) or not data['items']:
        raise SystemExit('items 为空，不发布')
    for it in data['items']:
        for k in ('code', 'name', 'tier', 'score'):
            if k not in it:
                raise SystemExit(f'个股 {it} 缺少字段 {k}')
    os.makedirs(os.path.dirname(TARGET), exist_ok=True)
    with open(TARGET, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    def git(*args):
        return subprocess.run(['git', *GIT_ID, *args], cwd=ROOT, capture_output=True, text=True)

    git('add', 'data/latest.json', 'data/pool.json')
    st = git('status', '--porcelain', 'data/latest.json', 'data/pool.json')
    if not st.stdout.strip():
        print('内容无变化，无需发布')
        return
    r = git('commit', '-m', f"push: {data['slot']} {data['time']} ({len(data['items'])} 只)")
    if r.returncode:
        raise SystemExit('commit 失败: ' + r.stderr.strip())
    for i in range(3):
        r = git('push', 'origin', 'main')
        if r.returncode == 0:
            print('已发布到 GitHub Pages：' + data['slot'] + ' ' + data['time'])
            return
    raise SystemExit('push 失败: ' + r.stderr.strip())


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
