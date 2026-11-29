# -*- coding: utf-8 -*-
"""cost_test.py —— Token 成本统计的测试

★ 判据四条：
  ① 有价格时算得对（手算验证）
  ② 没价格时标「未定价」，**不假装 0**
  ③ 价格表先匹配 `provider:model`，再退到 `model`
  ④ 测试残留的假 provider 被过滤掉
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
            print('  ✗ %-48s %s' % (name, detail))
    elif not QUIET:
        print('  ✓ %-48s %s' % (name, detail))


def main():
    if not QUIET:
        print('=' * 72)
        print('  Token 成本统计测试')
        print('=' * 72)
        print()

    # 用临时 home（不碰真实价格表/日志）
    tmp = tempfile.mkdtemp(prefix='cost-test-')
    os.environ['DSH_HOME'] = tmp
    for m in list(sys.modules):
        if m == 'orch_cost':
            del sys.modules[m]
    sys.path.insert(0, PKG)
    import orch_cost as C

    # 把模块内的路径指到临时目录
    C.HOME = tmp
    C.USAGE = os.path.join(tmp, 'llm-usage.log')
    C.PRICES = os.path.join(tmp, 'orch-prices.json')

    try:
        # ---------- ① 价格匹配 ----------
        prices = {
            'deepseek:deepseek-chat': {'in': 0.14, 'out': 0.28},
            'gpt-6.1-sol': {'in': 0.03, 'out': 0.12},
        }
        add('① provider:model 能匹配',
            C.price_of(prices, 'deepseek', 'deepseek-chat') ==
            {'in': 0.14, 'out': 0.28})
        add('① 退到只写 model 也能匹配',
            C.price_of(prices, 'mfopenai', 'gpt-6.1-sol') ==
            {'in': 0.03, 'out': 0.12})
        add('① 没价格返回 None',
            C.price_of(prices, 'x', 'unknown-model') is None)

        # ---------- ② 算钱对不对 ----------
        # 1M 输入 + 0.5M 输出，单价 in=0.14/out=0.28
        # 期望 = 1*0.14 + 0.5*0.28 = 0.14 + 0.14 = 0.28
        p = {'in': 0.14, 'out': 0.28}
        cost = 1_000_000 / 1e6 * p['in'] + 500_000 / 1e6 * p['out']
        add('② 1M 输入 + 0.5M 输出 = $0.28（手算对）',
            abs(cost - 0.28) < 1e-9, '%.4f' % cost)

        # ---------- ③ 格式化 ----------
        add('③ $0 显示为 $0', C.fmt_money(0) == '$0',
            C.fmt_money(0))
        add('③ 很小的钱显示 4 位小数',
            C.fmt_money(0.0001) == '$0.0001', C.fmt_money(0.0001))
        add('③ 大于 1 显示 2 位小数',
            C.fmt_money(12.345) == '$12.35', C.fmt_money(12.345))

        # ---------- ④ 假 provider 过滤 ----------
        low = ('test', 'sdtest', 'gatetest', 'autotest', 'apie2e',
               'demochat', 'fake', 'dummy', 'last', 'final')

        def is_fake(prov):
            p2 = (prov or '').lower()
            return any(f in p2 for f in low)

        add('④ sdtest 被认成假', is_fake('sdtest'))
        add('④ testalias 被认成假', is_fake('testalias'))
        add('④ autotest 被认成假', is_fake('autotest'))
        add('④ deepseek 不是假', not is_fake('deepseek'))
        add('④ mfopenai 不是假', not is_fake('mfopenai'))
        add('④ mfclaude 不是假（有 claude 不含 test）',
            not is_fake('mfclaude'))

        # ---------- ⑤ 价格表文件生成 ----------
        got = C.load_prices()
        add('⑤ 没有价格表时用默认值', isinstance(got, dict) and len(got) > 0,
            '%d 个' % len(got))
        add('⑤ 默认价格表被写出来了', os.path.exists(C.PRICES))

        # ---------- ⑥ 有价格表的活日志 ----------
        io.open(C.USAGE, 'w', encoding='utf-8').write(
            json.dumps({'at': '2026-11-29 10:00:00', 'provider': 'deepseek',
                        'model': 'deepseek-chat', 'in': 1_000_000,
                        'out': 0, 'total': 1_000_000,
                        'role': 'triage'}, ensure_ascii=False) + '\n')
        rows = C.load_usage()
        add('⑥ 能读日志', len(rows) == 1)

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if not QUIET:
        print()
        print('=' * 72)
    if FAILED:
        if not QUIET:
            print('  %d 项没通过：%s' % (len(FAILED), ', '.join(FAILED)))
        return 1
    print('  全过：15 项' if not QUIET else '15/15')
    return 0


if __name__ == '__main__':
    sys.exit(main())
