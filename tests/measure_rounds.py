# -*- coding: utf-8 -*-
"""measure_rounds.py —— 用**固定的 task 文本**跑 N 次，报告轮数/耗时/token 的中位数

★ 为什么需要（我上一轮犯的错）：

  上一轮我为了测「短内联放行」的效果，直接跑：
    --task 'Fix the code in the workdir so the check passes.'
  但我之前测基线时用的是：
    --task '修好 calc.py 里的 add 函数，让 check.py 通过。只改 add 函数，不要动 multiply。'

  **task 换了 → 数据不可比。** 这是测量方法的问题，不是改动的问题。

★ 这个脚本做什么：

  · 从 framework_tax_tasks.py 取**任务自带的原文**（就是 T1-T6 定义里那份）
  · 每个任务跑 N 次（默认 3），每次都重置工作目录
  · 报告：轮数 / 耗时 / token 的**中位数和范围**
  · 直接调用 orch_agent（不走 deliver，减少一层干扰）

★ SOL 的要求（第 ③ 条）：
  「先对代表性任务跑 3–5 次，交错执行 A/B，每次重置工作区。
    报告：通过情况；耗时中位数和范围；token 用量；模型请求次数；失败阶段。」
"""
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
PY = sys.executable
AGENT = os.path.join(PKG, 'python', 'orch_agent.py')
TASKS_PY = os.path.join(HERE, 'framework_tax_tasks.py')


def get_task_text(tid):
    """从 framework_tax_tasks.py 读任务自带的原文。"""
    spec = importlib.util.spec_from_file_location('ftt', TASKS_PY)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    t = m.TASKS.get(tid)
    return t['task'] if t else None


def run_once(tid, task_text, max_rounds=15):
    """跑一次，返回 {rounds, seconds, llm_time, tool_time, ok, stop}。"""
    tmp = tempfile.mkdtemp(prefix='mr-')
    wd = os.path.join(tmp, 'work')
    r = subprocess.run([PY, TASKS_PY, '--make', tid, wd],
                       capture_output=True, timeout=60)
    if r.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        return {'error': 'make 失败'}
    check = wd.rstrip('\\/') + '.check.py'

    env = {k: v for k, v in os.environ.items()
           if k not in ('HTTP_PROXY', 'HTTPS_PROXY',
                        'http_proxy', 'https_proxy', 'DSH_HOME')}
    env['PYTHONIOENCODING'] = 'utf-8'

    r = subprocess.run(
        [PY, AGENT, '--task', task_text, '--workdir', wd,
         '--model', 'deepseek:deepseek-chat',
         '--max-seconds', '300', '--max-rounds', str(max_rounds),
         '--no-state'],
        capture_output=True, timeout=400, env=env)
    out = (r.stdout or b'').decode('utf-8', 'replace')
    err = (r.stderr or b'').decode('utf-8', 'replace')

    # 解析「结束: xxx   轮数 N   用时 X 秒」
    rounds = seconds = None
    stop = ''
    m = re.search(r'结束:\s*(\S+)\s+轮数\s+(\d+)\s+用时\s+([\d.]+)\s*秒', out)
    if m:
        stop, rounds, seconds = m.group(1), int(m.group(2)), float(m.group(3))

    # 解析「分解: 模型 X s（N 次）+ 工具 Y s（M 次）+ 本地 Z s」
    llm_t = tool_t = None
    m2 = re.search(r'分解:\s*模型\s*([\d.]+)s（(\d+)\s*次）'
                   r'\+?\s*工具\s*([\d.]+)s（(\d+)\s*次）', out)
    if m2:
        llm_t, tool_t = float(m2.group(1)), float(m2.group(3))

    # 解析 token
    tin = tout = None
    m3 = re.search(r'in=(\d+)\s+out=(\d+)', out)
    if m3:
        tin, tout = int(m3.group(1)), int(m3.group(2))

    # 跑验收
    ok = False
    if os.path.exists(check):
        rr = subprocess.run([PY, check, wd], capture_output=True, timeout=60)
        ok = (rr.returncode == 0)

    shutil.rmtree(tmp, ignore_errors=True)
    return {'rounds': rounds, 'seconds': seconds, 'stop': stop,
            'llm_t': llm_t, 'tool_t': tool_t, 'ok': ok,
            'tin': tin, 'tout': tout}


def med(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    vals = sorted(vals)
    n = len(vals)
    return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2


def rng(vals):
    vals = [v for v in vals if v is not None]
    return (min(vals), max(vals)) if vals else (None, None)


def main():
    tries = 3
    tids = ['T1', 'T2', 'T3', 'T4']
    for i, a in enumerate(sys.argv):
        if a == '--times' and i + 1 < len(sys.argv):
            tries = int(sys.argv[i + 1])
        if a == '--tasks' and i + 1 < len(sys.argv):
            tids = sys.argv[i + 1].split(',')

    print('=' * 76)
    print('  跑 %d 次 × %d 个任务（固定 task 文本，每次重置工作区）'
          % (tries, len(tids)))
    print('=' * 76)
    print()

    all_res = {}
    for tid in tids:
        task_text = get_task_text(tid)
        if not task_text:
            print('  ★ 没有任务 %s' % tid)
            continue
        print('── %s ──' % tid)
        res = []
        for k in range(tries):
            r = run_once(tid, task_text)
            res.append(r)
            print('  第 %d 次: %s 轮=%s 耗时=%ss 模型=%ss 验收=%s'
                  % (k + 1,
                     r.get('stop') or '-',
                     r.get('rounds'), r.get('seconds'),
                     r.get('llm_t'),
                     'pass' if r.get('ok') else 'FAIL'))
        all_res[tid] = res
        rounds = [r.get('rounds') for r in res]
        secs = [r.get('seconds') for r in res]
        print('  ★ 轮数中位数 %s（范围 %s）· 耗时中位数 %ss（范围 %s）'
              % (med(rounds), rng(rounds), med(secs), rng(secs)))
        print()

    # 汇总
    print('=' * 76)
    print('  汇总')
    print('=' * 76)
    print()
    print('  %-4s %-8s %-10s %-16s %-10s'
          % ('任务', '通过率', '轮数中位', '轮数范围', '耗时中位'))
    print('  ' + '-' * 62)
    for tid in tids:
        res = all_res.get(tid) or []
        if not res:
            continue
        ok = sum(1 for r in res if r.get('ok'))
        rounds = [r.get('rounds') for r in res]
        secs = [r.get('seconds') for r in res]
        rmin, rmax = rng(rounds)
        print('  %-4s %d/%d      %-10s %-16s %ss'
              % (tid, ok, len(res), med(rounds),
                 '%s-%s' % (rmin, rmax), med(secs)))
    print()
    print('  ★ 下次改动后跑同一个脚本，对比这两列 —— 这才是可比的。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
