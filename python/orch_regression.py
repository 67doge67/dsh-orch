# -*- coding: utf-8 -*-
r"""orch_regression.py —— judge 的回归集判分

为什么有这个（2026-11-28 评估会议的原话）：

    「没有回归集的 judge 不是 judge，是玄学。」
    「攒 50 个真实任务 + 人工标注的『正确 judge 输出』，
      每次改 judge 跑一遍，算准确率。」

用法：

    # 默认：只测规则部分（信号抽取），不调模型，零成本
    python orch_regression.py --set tests/judge-regression.json

    # 要测「拆不拆 / 验收方式」才加 --with-model（会花钱）
    python orch_regression.py --set tests/judge-regression.json --with-model

    # 只看失败的
    python orch_regression.py --set tests/judge-regression.json --verbose

判分逻辑：
    每条 case 有 expect 里的字段。字段值有四种情况：
      · 具体值   → 必须相等
      · null     → 期望是 null（判不出来）
      · "auto"   → 期望能自动验收
      · "manual" → 期望要人看
    比对不上就记一条失败，并打印「期望 vs 实际」。
"""

import argparse
import io
import json
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import orch_signals as _sig      # noqa: E402


def make_fixture(case, root):
    """按 case.fixture 造一个临时工作目录。"""
    wd = os.path.join(root, case['id'])
    os.makedirs(wd, exist_ok=True)
    fx = case.get('fixture') or {}
    for fname in fx.get('files') or []:
        p = os.path.join(wd, fname)
        os.makedirs(os.path.dirname(p) or wd, exist_ok=True)
        content = (fx.get('contents') or {}).get(fname, '')
        io.open(p, 'w', encoding='utf-8').write(content)
    return wd


def check_case(case, workdir, with_model=False):
    """跑一条 case，返回 (通过?, 失败详情列表, 实际结果)。"""
    signals = _sig.extract_signals(case['task'], workdir)
    actual = {
        'task_class': signals.get('task_class_hint'),
        'rule_coverage': signals.get('rule_coverage'),
        'has_test_cmd': signals.get('has_test_cmd'),
    }

    # 规则能判的字段
    expect = case.get('expect') or {}
    fails = []

    for field in ('task_class', 'rule_coverage', 'has_test_cmd'):
        if field not in expect:
            continue
        want = expect[field]
        got = actual.get(field)
        if want != got:
            fails.append('%s: 期望 %r，实际 %r' % (field, want, got))

    # 模型才能判的字段（可选，要花钱）
    if with_model:
        try:
            import orch_judge as _judge
            plan = _judge.judge_or_fallback(
                case['task'], workdir, timeout=90)
            actual['should_split'] = plan.get('should_split')
            actual['source'] = plan.get('source')
            actual['degraded'] = plan.get('degraded')
            if plan.get('degraded'):
                fails.append('模型降级了：%s' % plan.get('degraded_reason', '')[:80])
            for field in ('should_split',):
                if field in expect:
                    want = expect[field]
                    got = actual.get(field)
                    if want != got:
                        fails.append('%s: 期望 %r，实际 %r' % (field, want, got))
        except Exception as e:
            fails.append('模型判断崩了: %s' % str(e)[:100])

    return (len(fails) == 0), fails, actual


def main():
    ap = argparse.ArgumentParser(description='judge 回归集判分')
    # 默认路径：python/ 的上一级就是包根，回归集在 tests/ 里
    _default_set = os.path.join(os.path.dirname(HERE), 'tests',
                                'judge-regression.json')
    ap.add_argument('--set', default=_default_set,
                    help='回归集文件（默认 tests/judge-regression.json）')
    ap.add_argument('--with-model', action='store_true',
                    help='也测模型判断（会花钱）')
    ap.add_argument('--verbose', action='store_true', help='打印每条详情')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()

    if not os.path.exists(a.set):
        print('找不到回归集: %s' % a.set, file=sys.stderr)
        return 2

    data = json.loads(io.open(a.set, encoding='utf-8').read())
    cases = data.get('cases') or []
    if not cases:
        print('回归集是空的', file=sys.stderr)
        return 2

    root = tempfile.mkdtemp(prefix='regr-')
    results = []
    try:
        for c in cases:
            wd = make_fixture(c, root)
            ok, fails, actual = check_case(c, wd, a.with_model)
            results.append({'id': c['id'], 'ok': ok, 'fails': fails,
                            'actual': actual, 'expect': c.get('expect') or {}})
    finally:
        shutil.rmtree(root, ignore_errors=True)

    passed = sum(1 for r in results if r['ok'])
    total = len(results)
    rate = passed / total if total else 0

    if a.json:
        print(json.dumps({'total': total, 'passed': passed,
                          'rate': round(rate, 3), 'results': results},
                         ensure_ascii=False, indent=2))
        return 0 if passed == total else 1

    print('=' * 70)
    print(' judge 回归集：%d / %d 通过（%.1f%%）'
          % (passed, total, rate * 100))
    print('=' * 70)

    if a.verbose or passed < total:
        for r in results:
            mark = '✓' if r['ok'] else '✗'
            print()
            print('  %s %s' % (mark, r['id']))
            if not r['ok']:
                for f in r['fails']:
                    print('      %s' % f)
            if a.verbose:
                print('      实际: %s' % json.dumps(r['actual'], ensure_ascii=False))
                print('      期望: %s' % json.dumps(
                    {k: v for k, v in r['expect'].items() if not k.startswith('_')},
                    ensure_ascii=False))

    if passed < total:
        print()
        print('  ⚠ 有 %d 条不符合 —— 要么改 judge，要么改期望（如果期望写错了）'
              % (total - passed))
    else:
        print()
        print('  ✓ 全部符合')

    return 0 if passed == total else 1


if __name__ == '__main__':
    sys.exit(main())
