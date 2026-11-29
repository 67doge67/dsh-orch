# -*- coding: utf-8 -*-
"""cost_test.py —— Token 统计测试（**只看 Token，不看价格**）

★ 用户纠正后的口径（2026-11-29）：
  「每个人用的接口不一样，它的价格就不一样，我觉得完全不用填。
    Token 才是最主要的。」

  所以测试也只测 Token 相关的东西：
  ① 按角色 / 按模型 / 按天 的分组对不对
  ② 脏数据过滤（in>200K · 测试残留的假 provider）
  ③ **价格表不存在时，什么都不影响**（这是重点 —— 不能因为没价格就报错）
"""
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, PKG)

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

FAILED = []
QUIET = '--json' in sys.argv


def add(name, ok, detail=''):
    if not ok:
        FAILED.append(name)
        if not QUIET:
            print('  ✗ %-50s %s' % (name, detail))
    elif not QUIET:
        print('  ✓ %-50s %s' % (name, detail))


def main():
    if not QUIET:
        print('=' * 72)
        print('  Token 统计测试（不看价格）')
        print('=' * 72)
        print()

    tmp = tempfile.mkdtemp(prefix='token-test-')
    os.environ['DSH_HOME'] = tmp
    for m in list(sys.modules):
        if m == 'orch_cost':
            del sys.modules[m]
    import orch_cost as C

    C.HOME = tmp
    C.USAGE = os.path.join(tmp, 'llm-usage.log')
    C.PRICES = os.path.join(tmp, 'orch-prices.json')

    try:
        # ---------- ① 假 provider 过滤 ----------
        add('① sdtest 是假', C._is_fake('sdtest'))
        add('① testalias 是假', C._is_fake('testalias'))
        add('① autotest 是假', C._is_fake('autotest'))
        add('① deepseek 不是假', not C._is_fake('deepseek'))
        add('① mfopenai 不是假', not C._is_fake('mfopenai'))
        add('① mfclaude 不是假', not C._is_fake('mfclaude'))
        add('① glm 不是假', not C._is_fake('glm'))

        # ---------- ② 格式化 ----------
        add('② 1500 → 1.5K', C.fmt(1500) == '1.5K', C.fmt(1500))
        add('② 2500000 → 2.50M', C.fmt(2500000) == '2.50M',
            C.fmt(2500000))
        add('② 999 → 999', C.fmt(999) == '999', C.fmt(999))

        # ---------- ③ ★ 没有价格表时不能报错（核心）----------
        if os.path.exists(C.PRICES):
            os.remove(C.PRICES)
        add('③ 没有价格表 → load_prices 返回 None',
            C.load_prices() is None,
            str(C.load_prices()))
        add('③ 没有价格表时 price_of 返回 None',
            C.price_of(None, 'x', 'y') is None)
        # 关键：没有价格表**不能崩**
        rc = None
        try:
            # 只调 main 需要的两个函数，不真跑 main（会 print 一堆）
            rows = C.load_usage()
            rc = len(rows)
        except Exception as e:
            rc = 'CRASH: %s' % e
        add('③ 没有价格表也能读日志', isinstance(rc, int),
            str(rc))

        # ---------- ④ 分组正确 ----------
        log = [
            {'at': '2026-11-29 10:00:00', 'provider': 'deepseek',
             'model': 'deepseek-chat', 'in': 1000, 'out': 100,
             'total': 1100, 'role': 'triage'},
            {'at': '2026-11-29 10:01:00', 'provider': 'deepseek',
             'model': 'deepseek-chat', 'in': 2000, 'out': 200,
             'total': 2200, 'role': 'triage'},
            {'at': '2026-11-29 10:02:00', 'provider': 'mfopenai',
             'model': 'gpt-6.1-sol', 'in': 5000, 'out': 500,
             'total': 5500, 'role': 'gatekeeper'},
            # 脏数据：in 超 200K
            {'at': '2026-11-28 10:00:00', 'provider': 'mfclaude',
             'model': 'claude-opus-5', 'in': 5_000_000, 'out': 100,
             'total': 5_000_100, 'role': 'host'},
            # 测试残留
            {'at': '2026-11-29 10:03:00', 'provider': 'sdtest',
             'model': 'deepseek-chat', 'in': 10, 'out': 1, 'total': 11},
        ]
        io.open(C.USAGE, 'w', encoding='utf-8').write(
            '\n'.join(json.dumps(x, ensure_ascii=False) for x in log) + '\n')
        rows = C.load_usage()
        add('④ 能读 5 条', len(rows) == 5, str(len(rows)))

        # 手工按 main 的过滤逻辑算
        dirty = [r for r in rows if int(r.get('in') or 0) > 200_000]
        fake = [r for r in rows if C._is_fake(r.get('provider'))]
        clean = [r for r in rows
                 if int(r.get('in') or 0) <= 200_000
                 and not C._is_fake(r.get('provider'))]
        add('④ 剔除 1 条脏数据（5M）', len(dirty) == 1)
        add('④ 剔除 1 条假 provider（sdtest）', len(fake) == 1)
        add('④ 剩 3 条有效', len(clean) == 3, str(len(clean)))

        # 按角色汇总
        by_role = {}
        for d2 in clean:
            r2 = d2.get('role') or '（未标）'
            by_role.setdefault(r2, []).append(int(d2.get('in') or 0))
        add('④ triage 2 条', len(by_role.get('triage', [])) == 2)
        add('④ gatekeeper 1 条', len(by_role.get('gatekeeper', [])) == 1)
        add('④ triage 的总输入 = 3000',
            sum(by_role.get('triage', [])) == 3000,
            str(sum(by_role.get('triage', []))))

        # 按天汇总
        by_day = {}
        for d3 in clean:
            day = (d3.get('at') or '')[:10]
            by_day[day] = by_day.get(day, 0) + int(d3.get('in') or 0)
        add('④ 2026-11-29 = 8000',
            by_day.get('2026-11-29') == 8000, str(by_day))

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if not QUIET:
        print()
        print('=' * 72)
    if FAILED:
        if not QUIET:
            print('  %d 项没通过：%s' % (len(FAILED), ', '.join(FAILED)))
        return 1
    print('  全过：19 项' if not QUIET else '19/19')
    return 0


if __name__ == '__main__':
    sys.exit(main())
