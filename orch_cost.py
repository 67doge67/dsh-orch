# -*- coding: utf-8 -*-
"""orch_cost.py —— 把 llm-usage.log 的 token 换成钱

★ 用户的需求（第 4 步）：
  「总体 Token 成本统计 —— 计算真实消耗和费用。」

★ 外部评审（SOL）指出的限制：
  「截图没有说明 Token 是输入、输出还是两者合计，也没有给出模型缓存 Token
    和价格。因此我们现在能比较上下文压力，但还不能直接算出真实费用。」

  → 现在 llm-usage.log **有分开了**（in = prompt_tokens，out = completion_tokens），
    缺的只有**价格**。

★ 所以这个文件做的是：
  ① 一张**可编辑**的价格表（~/.dsh/orch-prices.json），用户自己填
  ② 只算「有价格的」；没价格的明确标「未定价」，**不假装算出来了**
  ③ 按 role / model 出两张表

价格表格式（每 1M token 的美元价）：
{
  "deepseek:deepseek-chat": {"in": 0.14, "out": 0.28},
  "mfopenai:gpt-6.1-sol":   {"in": 0.03, "out": 0.12},
  ...
}
`provider:model` 或只写 `model` 都能匹配（先精确匹配 provider:model，再退到 model）。
"""
import io
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HOME = os.path.join(os.path.expanduser('~'), '.dsh')
USAGE = os.path.join(HOME, 'llm-usage.log')
PRICES = os.path.join(HOME, 'orch-prices.json')

# ★ 已知的单价比（用户 2026-11-24 记下的，走自己的代理渠道）
#   注意：这是**部分**已知，没列的标「未定价」，不猜。
DEFAULT_PRICES = {
    # 走 modelflare 代理的 GPT 系（约为官方价 1.5%）
    'gpt-6.1-terra': {'in': 0.015, 'out': 0.060},
    'gpt-6.2-sol': {'in': 0.030, 'out': 0.120},
    'gpt-6-sol': {'in': 0.030, 'out': 0.120},
    # DeepSeek 官方（用户渠道）
    'deepseek-chat': {'in': 0.140, 'out': 0.280},
    'deepseek-reasoner': {'in': 0.550, 'out': 2.190},
}


def load_prices():
    """读价格表。没有就用默认的，并把默认的**写出去**让人能改。"""
    if os.path.exists(PRICES):
        try:
            d = json.loads(io.open(PRICES, encoding='utf-8').read())
            if isinstance(d, dict):
                return d
        except Exception as e:
            sys.stderr.write('[orch_cost] 价格表解析失败（%s），用默认\n'
                             % str(e)[:100])
    # 第一次跑：写一份默认的出来，方便用户改
    try:
        io.open(PRICES, 'w', encoding='utf-8', newline='\n').write(
            json.dumps(DEFAULT_PRICES, ensure_ascii=False, indent=2))
        sys.stderr.write('[orch_cost] 已生成价格表 %s —— 请按你的实际单价改\n'
                         % PRICES)
    except Exception as e:
        sys.stderr.write('[orch_cost] 写不了价格表（%s）\n' % str(e)[:100])
    return dict(DEFAULT_PRICES)


def price_of(prices, provider, model):
    """找单价。先 {provider}:{model}，再退到 {model}。找不到返回 None。"""
    for key in ('%s:%s' % (provider, model), model):
        if key in prices:
            p = prices[key]
            if isinstance(p, dict) and 'in' in p and 'out' in p:
                return p
    return None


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


def fmt_money(x):
    if x <= 0:
        return '$0'
    if x < 0.01:
        return '$%.4f' % x
    if x < 1:
        return '$%.3f' % x
    return '$%.2f' % x


def fmt(n):
    if n >= 1_000_000:
        return '%.2fM' % (n / 1_000_000)
    if n >= 1000:
        return '%.1fK' % (n / 1000)
    return str(int(n))


def main():
    rows = load_usage()
    prices = load_prices()

    # ★ 过滤掉「测试残留」的假 provider
    #   （实测：日志里有 sdtest / testalias / gatetest2 / autotest 这些，
    #    是端到端测试留下的 —— 混进统计表里会让表很难看，还会让「未定价」爆炸）
    _FAKE = ('test', 'sdtest', 'gatetest', 'autotest', 'apie2e',
             'demochat', 'fake', 'dummy', 'last', 'final')

    def _is_fake(prov):
        p = (prov or '').lower()
        return any(f in p for f in _FAKE)

    # 脏数据：in > 200K 的记录（模型窗口装不下，上游返回有问题）
    dirty = [r for r in rows if int(r.get('in') or 0) > 200_000]
    fake = [r for r in rows if _is_fake(r.get('provider'))]
    clean = [r for r in rows
             if int(r.get('in') or 0) <= 200_000 and not _is_fake(r.get('provider'))]

    print('=' * 82)
    print('  Token 成本统计')
    print('=' * 82)
    print()
    print('  数据源: %s' % USAGE)
    print('  价格表: %s' % PRICES)
    print('  总记录 %d 条 · 有效 %d 条'
          % (len(rows), len(clean)))
    if dirty:
        print('  剔除 %d 条（in>200K，超过模型窗口，上游数据不可信）'
              % len(dirty))
    if fake:
        print('  剔除 %d 条（测试残留的假 provider：%s）'
              % (len(fake), ', '.join(sorted(set(
                  r.get('provider') or '?' for r in fake))[:5])))
    print()

    # ---------- 按模型 ----------
    agg = {}
    unpriced = {}
    for d in clean:
        prov = d.get('provider') or '?'
        mdl = d.get('model') or '?'
        role = d.get('role') or '（未标）'
        key = (prov, mdl, role)
        a = agg.setdefault(key, {'calls': 0, 'in': 0, 'out': 0, 'cost': 0.0,
                                 'priced': False})
        a['calls'] += 1
        a['in'] += int(d.get('in') or 0)
        a['out'] += int(d.get('out') or 0)
        p = price_of(prices, prov, mdl)
        if p:
            a['cost'] += (a_in := int(d.get('in') or 0)) / 1e6 * p['in']
            a['cost'] += (a_out := int(d.get('out') or 0)) / 1e6 * p['out']
            a['priced'] = True
        else:
            unpriced[(prov, mdl)] = unpriced.get((prov, mdl), 0) + 1

    print('  %-22s %-12s %6s %10s %10s %11s'
          % ('模型', '角色', '调用', '输入', '输出', '花费'))
    print('-' * 82)
    total_cost = 0.0
    priced_models = 0
    for (prov, mdl, role), a in sorted(
            agg.items(), key=lambda x: -x[1]['in']):
        cost_s = fmt_money(a['cost']) if a['priced'] else '未定价'
        print('  %-22s %-12s %6d %10s %10s %11s'
              % ('%s:%s' % (prov, mdl) if len(mdl) < 14 else mdl[:22],
                 role[:12], a['calls'], fmt(a['in']), fmt(a['out']), cost_s))
        if a['priced']:
            total_cost += a['cost']
            priced_models += 1

    print('-' * 82)
    print('  合计花费（只算有价格的）: %s' % fmt_money(total_cost))
    print()

    # ---------- 按角色 ----------
    print('=' * 82)
    print('  按角色')
    print('=' * 82)
    print()
    print('  %-14s %6s %12s %12s %14s'
          % ('角色', '调用', '总输入', '总输出', '花费'))
    print('-' * 82)
    by_role = {}
    for (prov, mdl, role), a in agg.items():
        r = by_role.setdefault(role, {'calls': 0, 'in': 0, 'out': 0,
                                      'cost': 0.0, 'priced_n': 0, 'n': 0})
        r['calls'] += a['calls']
        r['in'] += a['in']
        r['out'] += a['out']
        r['cost'] += a['cost']
        r['n'] += 1
        if a['priced']:
            r['priced_n'] += 1
    for role, r in sorted(by_role.items(), key=lambda x: -x[1]['in']):
        cs = fmt_money(r['cost']) if r['priced_n'] else '未定价'
        if r['priced_n'] and r['priced_n'] < r['n']:
            cs += '（部分）'
        print('  %-14s %6d %12s %12s %14s'
              % (role[:14], r['calls'], fmt(r['in']), fmt(r['out']), cs))

    print()
    if unpriced:
        print('=' * 82)
        print('  ⚠ 这些模型没定价（所以上面的「花费」不完整）')
        print('=' * 82)
        print()
        for (prov, mdl), n in sorted(unpriced.items(), key=lambda x: -x[1]):
            print('  %-40s %d 次调用' % ('%s:%s' % (prov, mdl), n))
        print()
        print('  → 在 %s 里给它们加价格，再跑一次就能算全：' % PRICES)
        print('     {"%s": {"in": <每1M输入美元>, "out": <每1M输出美元>}}'
              % (list(unpriced)[0][1] if unpriced else 'model'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
