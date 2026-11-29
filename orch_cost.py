# -*- coding: utf-8 -*-
"""orch_cost.py —— Token 消耗统计（**只看 Token，不看价格**）

★ 用户纠正了我（2026-11-29）：
  「每个人用的接口不一样，它的价格就不一样，我觉得完全不用填。
    Token 才是最主要的变化方式。」

  他的理由（我理解为）：
    · 走代理 vs 官方，同一模型能差 100 倍 → **价格不是客观的**
    · 填价格表 = 每天维护的负担
    · Token 是**客观**的，不随价格变

  而且这符合他定的红线：「能机械判定的一律脚本做」。
    价格会变 → 不是机械的
    Token 不会变 → 是机械的

★ 所以这个文件做的是：
  ① 按模型 / 按角色出 Token 表（**这是主指标**）
  ② 看**变化**：哪个角色涨了、涨在输入还是输出
  ③ 价格是**完全可选**的 —— 填了才算，不填不影响任何东西
"""
import io
import json
import os
import sys
from collections import Counter

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HOME = os.path.join(os.path.expanduser('~'), '.dsh')
USAGE = os.path.join(HOME, 'llm-usage.log')
PRICES = os.path.join(HOME, 'orch-prices.json')

# 测试残留的假 provider
_FAKE = ('test', 'sdtest', 'gatetest', 'autotest', 'apie2e',
         'demochat', 'fake', 'dummy', 'last', 'final')


def fmt(n):
    if n >= 1_000_000:
        return '%.2fM' % (n / 1_000_000)
    if n >= 1000:
        return '%.1fK' % (n / 1000)
    return str(int(n))


def load_usage():
    rows = []
    if not os.path.exists(USAGE):
        return rows
    for line in io.open(USAGE, encoding='utf-8', errors='replace'):
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if 'model' in d:
            rows.append(d)
    return rows


def _is_fake(prov):
    p = (prov or '').lower()
    return any(f in p for f in _FAKE)


def load_prices():
    """价格是**可选**的。没这文件就返回 None，什么也不影响。"""
    if not os.path.exists(PRICES):
        return None
    try:
        d = json.loads(io.open(PRICES, encoding='utf-8').read())
        return d if isinstance(d, dict) and d else None
    except Exception:
        return None


def price_of(prices, provider, model):
    if not prices:
        return None
    for key in ('%s:%s' % (provider, model), model):
        p = prices.get(key)
        if isinstance(p, dict) and 'in' in p and 'out' in p:
            return p
    return None


def main():
    rows = load_usage()
    dirty = [r for r in rows if int(r.get('in') or 0) > 200_000]
    fake = [r for r in rows if _is_fake(r.get('provider'))]
    clean = [r for r in rows
             if int(r.get('in') or 0) <= 200_000
             and not _is_fake(r.get('provider'))]

    print('=' * 80)
    print('  Token 消耗统计（主指标 = Token，不是钱）')
    print('=' * 80)
    print()
    print('  记录 %d 条 · 有效 %d 条' % (len(rows), len(clean)))
    if dirty:
        print('  剔除 %d 条（in>200K，超模型窗口，上游数据不可信）' % len(dirty))
    if fake:
        print('  剔除 %d 条（测试残留：%s）'
              % (len(fake), ', '.join(sorted(set(
                  r.get('provider') or '?' for r in fake))[:5])))
    print()

    # ================= 按角色（主表）=================
    by_role = {}
    for d in clean:
        role = d.get('role') or '（未标）'
        a = by_role.setdefault(role, {'calls': 0, 'ins': [], 'out': 0})
        a['calls'] += 1
        a['ins'].append(int(d.get('in') or 0))
        a['out'] += int(d.get('out') or 0)

    print('=' * 80)
    print('  按角色（这就是「每个职位的压力」）')
    print('=' * 80)
    print()
    print('  %-12s %6s %10s %10s %10s %10s'
          % ('角色', '调用', '中位输入', 'P90', '最大', '总输出'))
    print('-' * 76)
    for role, a in sorted(by_role.items(),
                          key=lambda x: -sorted(x[1]['ins'])[len(x[1]['ins']) // 2]):
        ins = sorted(a['ins'])
        n = len(ins)
        med = ins[n // 2]
        p90 = ins[int(n * 0.9)] if n > 1 else ins[0]
        print('  %-12s %6d %10s %10s %10s %10s'
              % (role[:12], a['calls'], fmt(med), fmt(p90),
                 fmt(ins[-1]), fmt(a['out'])))
    print()
    print('  ★ 中位才是日常压力；最大是偶发峰值。')
    print('    如果某天「（未标）」那行特别大 —— 说明有调用点没传 role。')
    print()

    # ================= 按模型（明细）=================
    by_model = {}
    for d in clean:
        key = (d.get('provider') or '?', d.get('model') or '?')
        a = by_model.setdefault(key, {'calls': 0, 'in_sum': 0, 'out_sum': 0})
        a['calls'] += 1
        a['in_sum'] += int(d.get('in') or 0)
        a['out_sum'] += int(d.get('out') or 0)

    print('=' * 80)
    print('  按模型（谁吃掉了最多的 Token）')
    print('=' * 80)
    print()
    print('  %-34s %6s %12s %10s'
          % ('provider:model', '调用', '总输入', '总输出'))
    print('-' * 76)
    total_in = 0
    for (prov, mdl), a in sorted(by_model.items(),
                                 key=lambda x: -x[1]['in_sum'])[:15]:
        print('  %-34s %6d %12s %10s'
              % (('%s:%s' % (prov, mdl))[:34], a['calls'],
                 fmt(a['in_sum']), fmt(a['out_sum'])))
        total_in += a['in_sum']
    print('-' * 76)
    print('  %-34s %6s %12s' % ('（以上合计）', '', fmt(total_in)))
    print()

    # ================= 变化：按天 =================
    print('=' * 80)
    print('  每天的变化（看哪一天突然涨了）')
    print('=' * 80)
    print()
    by_day = {}
    for d in clean:
        day = (d.get('at') or '')[:10]
        if not day:
            continue
        a = by_day.setdefault(day, {'calls': 0, 'in_sum': 0})
        a['calls'] += 1
        a['in_sum'] += int(d.get('in') or 0)
    days = sorted(by_day.items())[-10:]
    if days:
        mx = max(a['in_sum'] for _, a in days) or 1
        for day, a in days:
            bar = '#' * int(a['in_sum'] / mx * 30)
            print('  %s  %6d 次  %10s  %s'
                  % (day, a['calls'], fmt(a['in_sum']), bar))
    else:
        print('  （没有日期数据）')
    print()

    # ================= 价格（可选，完全不影响主表）=================
    prices = load_prices()
    print('=' * 80)
    print('  价格（可选）')
    print('=' * 80)
    print()
    if not prices:
        print('  没有价格表（%s）—— 这是**正常**的。' % PRICES)
        print()
        print('  ★ 用户的原话：「每个人用的接口不一样，它的价格就不一样，')
        print('    我觉得完全不用填。Token 才是最主要的。」')
        print()
        print('  所以这里默认不算钱。要看钱的话，自己建 %s：' % PRICES)
        print('    {"mfopenai:gpt-6.1-sol": {"in": 0.03, "out": 0.12}}')
        print('  （每 1M token 的美元价）')
    else:
        total_cost = 0.0
        unpriced = 0
        for (prov, mdl), a in by_model.items():
            p = price_of(prices, prov, mdl)
            if p:
                total_cost += (a['in_sum'] / 1e6 * p['in']
                               + a['out_sum'] / 1e6 * p['out'])
            else:
                unpriced += a['calls']
        print('  有价格表，按它算出来：$%.4f' % total_cost)
        if unpriced:
            print('  ★ 但有 %d 次调用的模型没定价 —— 所以这个数**不完整**。'
                  % unpriced)
            print('    （没定价的照样算 Token，只是不算钱）')
    print()
    return 0


if __name__ == '__main__':
    sys.exit(main())
