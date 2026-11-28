"""run_chain_with_judge 的汇总逻辑测试（2026-11-28 加）

## 为什么只测汇总

run_chain_with_judge 里真正跑任务的是 run_chain（那个由实测 orch_chain 覆盖）。
这里要测的是**它自己那部分逻辑**：

  ① judge 崩了 → 降级成单链（不拖垮）
  ② judge 返回 N 条 → 跑 N 次 run_chain，config 覆盖生效
  ③ ★ 汇总状态：不能因为第 1 条通过就判整个 pass
       all(pass)           → pass
       any(fail)           → fail        （优先于 no_outsourcer）
       any(no_outsourcer)  → no_outsourcer
       其他                → unverified
  ④ use_judge=False → 等价于直接 run_chain（A/B 对比用）

## 怎么做到不调模型

把 orch_chain.run_chain 换成一个假函数（记录调用参数、返回指定 status），
把 orch_judge.judge_or_fallback 也换掉。

★ 这是「解析/判定」测试，不是「跑通」测试 —— 跑通由实测 orch_chain 覆盖。

用法：
    python tests/chain_judge.py
    python tests/chain_judge.py --json
"""
import json
import os
import sys
import types

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PKG, 'python'))

results = []


def add(name, ok, detail=''):
    results.append({'name': name, 'ok': bool(ok), 'detail': detail})


def run_all():
    import orch_chain as C

    # 保留原函数，跑完恢复
    orig_run_chain = C.run_chain
    calls = []

    def fake_run_chain(task, workdir, **kw):
        calls.append({'task': task, 'kw': kw})
        # 按任务内容决定返回什么
        if 'FAIL' in str(task):
            st = 'verified_fail'
        elif 'NOOUT' in str(task):
            st = 'no_outsourcer'
        elif 'UNVER' in str(task):
            st = 'unverified'
        else:
            st = 'verified_pass'
        return {'status': st, 'chain': [{'step': 'fake'}],
                'verdict': 'fake verdict for ' + str(task)[:20],
                'total_seconds': 1.5}

    C.run_chain = fake_run_chain

    try:
        # ---------- ① judge 崩了 → 降级 ----------
        fake_judge = types.ModuleType('orch_judge')

        def boom(*a, **kw):
            raise RuntimeError('judge 炸了')
        fake_judge.judge_or_fallback = boom
        sys.modules['orch_judge'] = fake_judge

        calls.clear()
        r = C.run_chain_with_judge('普通任务', '/tmp', use_judge=True)
        add('judge 崩了不抛', r.get('status') == 'verified_pass',
            'status=%s' % r.get('status'))
        plan = r.get('plan') or {}
        add('降级标记写进 plan', bool(plan.get('degraded')))
        add('降级原因里有 judge', 'judge' in str(plan.get('degraded_reason', '')))
        add('judge 崩了仍然跑了 1 次 chain', len(calls) == 1,
            '实际 %d 次' % len(calls))

        # ---------- ② judge 返回 N 条 ----------
        def two_tasks(task, workdir, hint='', executor_model=None, timeout=120):
            return {'tasks': [
                {'task': 'A 任务', 'config': {'model': 'm:one', 'verify': 'vA'},
                 'source': 'model', 'confidence': 'high'},
                {'task': 'B 任务', 'config': {'model': 'm:two'},
                 'source': 'model', 'confidence': 'low'},
            ]}
        fake_judge.judge_or_fallback = two_tasks

        calls.clear()
        r = C.run_chain_with_judge('原始任务', '/tmp', use_judge=True,
                                   explicit_model='m:default',
                                   verify_spec='vDefault')
        add('两条任务跑 2 次', len(calls) == 2, '实际 %d' % len(calls))
        if len(calls) == 2:
            add('第1条用 judge 给的 model（覆盖默认）',
                calls[0]['kw'].get('explicit_model') == 'm:one')
            add('第1条用 judge 给的 verify（覆盖默认）',
                calls[0]['kw'].get('verify_spec') == 'vA')
            add('第2条 model 覆盖', calls[1]['kw'].get('explicit_model') == 'm:two')
            add('第2条没用 judge 的 verify（回落到默认）',
                calls[1]['kw'].get('verify_spec') == 'vDefault')
            add('任务内容被替换', calls[0]['task'] == 'A 任务')
        add('results 有 2 条', len(r.get('results') or []) == 2)

        # ---------- ③ 汇总状态 ----------
        def set_tasks(*specs):
            """specs 是 (task文本, 期望 status 由 fake_run_chain 决定)"""
            fake_judge.judge_or_fallback = lambda *a, **kw: {
                'tasks': [{'task': s, 'config': {}} for s in specs]}

        # 3a. 全 pass → pass
        set_tasks('A', 'B')
        r = C.run_chain_with_judge('t', '/tmp', use_judge=True)
        add('全 pass → verified_pass', r.get('status') == 'verified_pass',
            r.get('status'))

        # 3b. 1 pass + 1 fail → fail（不能因为第 1 条过就判整个过）
        set_tasks('A', 'B FAIL')
        r = C.run_chain_with_judge('t', '/tmp', use_judge=True)
        add('1 pass + 1 fail → verified_fail',
            r.get('status') == 'verified_fail', r.get('status'))

        # 3c. 1 pass + 1 no_outsourcer → no_outsourcer
        set_tasks('A', 'B NOOUT')
        r = C.run_chain_with_judge('t', '/tmp', use_judge=True)
        add('1 pass + 1 no_out → no_outsourcer',
            r.get('status') == 'no_outsourcer', r.get('status'))

        # 3d. fail 优先于 no_outsourcer
        set_tasks('A FAIL', 'B NOOUT')
        r = C.run_chain_with_judge('t', '/tmp', use_judge=True)
        add('fail 优先于 no_outsourcer',
            r.get('status') == 'verified_fail', r.get('status'))

        # 3e. 全是 unverified → unverified
        set_tasks('A UNVER', 'B UNVER')
        r = C.run_chain_with_judge('t', '/tmp', use_judge=True)
        add('全 unverified → unverified',
            r.get('status') == 'unverified', r.get('status'))

        # 3f. 单条时 verdict 直接用那条的
        set_tasks('A')
        r = C.run_chain_with_judge('t', '/tmp', use_judge=True)
        add('单条时 verdict 直接用', 'fake verdict' in str(r.get('verdict')))
        add('单条时 results 是 None', r.get('results') is None)

        # 3g. 多条时 verdict 说清几条
        set_tasks('A', 'B FAIL')
        r = C.run_chain_with_judge('t', '/tmp', use_judge=True)
        add('多条时 verdict 说「拆成 2 条」',
            '拆成 2 条' in str(r.get('verdict')), str(r.get('verdict'))[:40])

        # ---------- ④ use_judge=False ----------
        calls.clear()
        r = C.run_chain_with_judge('普通任务', '/tmp', use_judge=False)
        add('use_judge=False 不调 judge', len(calls) == 1)
        add('use_judge=False 时 plan 是 None', r.get('plan') is None)

        # ---------- ⑤ total_seconds 是各条之和 ----------
        set_tasks('A', 'B')
        r = C.run_chain_with_judge('t', '/tmp', use_judge=True)
        add('total_seconds 是各条之和', r.get('total_seconds') == 3.0,
            '实际 %s' % r.get('total_seconds'))

    except Exception as e:
        import traceback
        add('整体跑起来', False, '%s: %s' % (type(e).__name__, str(e)[:100]))
        traceback.print_exc()
    finally:
        C.run_chain = orig_run_chain
        sys.modules.pop('orch_judge', None)


def main():
    as_json = '--json' in sys.argv
    run_all()
    n_ok = sum(1 for r in results if r['ok'])
    n = len(results)
    if as_json:
        print(json.dumps({'pass': n_ok, 'total': n, 'results': results},
                         ensure_ascii=False, indent=2))
    else:
        print('=' * 70)
        print(' chain + judge 汇总逻辑测试')
        print('=' * 70)
        for r in results:
            print('  %s %-36s %s'
                  % ('✓' if r['ok'] else '✗', r['name'], r['detail']))
        print()
        print('  %d / %d 通过' % (n_ok, n))
    return 0 if n_ok == n else 1


if __name__ == '__main__':
    sys.exit(main())
