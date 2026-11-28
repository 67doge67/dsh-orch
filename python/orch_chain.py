# -*- coding: utf-8 -*-
r"""orch_chain.py —— 事件链（Step 1：只串 route + agent）

为什么有这个文件（2026-11-28，评估会议的原话）：

    「11 个原子工具 = 好设计。平级暴露给用户 = 错的产品形态。」
    「这个插件唯一的产品是『可信的交付』，不是『编排能力』。」
    「JS 是壳，Python 是链，现有脚本是零件。三层，每层单一职责。」

所以：
    lib/index.js   壳（注册工具、转发参数）
    orch_chain.py  链（编排：选模型 → 派活 → 验收 → 判定）
    其他脚本       零件（route / agent / deliver 的实现）

⚠ Step 1 只做「选模型 → 派活」，不接 check。
   check（三态判定）是 Step 2 的事 ——
   评估会议说「check 是链的返回值，不是链的环节」。

返回结构（评估会议给的）：

    {
      "status": "unverified",
      "chain": [
        {"step": "route", "ok": true, "model": "deepseek:deepseek-chat"},
        {"step": "agent", "ok": true, "elapsed": 12.3}
      ],
      "verdict": "..."
    }

用法：
    python orch_chain.py --task "写一个 calc.py" --workdir D:/work/calc
    python orch_chain.py --task "..." --workdir ... --model deepseek:deepseek-chat
    python orch_chain.py --task "..." --workdir ... --json
"""

import argparse
import io
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# ---- 零件（import，不是 subprocess 调脚本）----
# Step 0 已验证：这 5 个模块都能 import，零副作用
import orch_config as _cfg        # noqa: E402
import orch_route                 # noqa: E402
import orch_deliver as _deliver   # noqa: E402


# ============================================================
# 链的环节
# ============================================================

def step_route(task, difficulty='medium', explicit_model=None,
              task_type='code_write'):
    """环节①：选模型。

    评估会议说：
        「route 选模型 —— 用户不需要知道为什么选 A 不选 B，除非失败。
          失败时在结果里附一句『试过 A/B/C』。」

    所以：成功就只留 model 名字，失败才留详细原因。

    ⚠ 注意 task 和 task_type 是两回事（2026-11-28 踩过）：
        task       = "写一个 calc.py"        ← 给模型看的任务描述
        task_type  = "code_write"            ← 给 route 看的分类
        route() 只认后者。第一次我把 task 塞进去，
        它报「路由表里没有 '写一个 calc.py' 这个任务类型」。
    """
    if explicit_model:
        return {'step': 'route', 'ok': True, 'model': explicit_model,
                'source': 'explicit'}

    # 先问槽位（用户配的）
    try:
        slot_model = _cfg.slot('executor')
    except Exception:
        slot_model = None

    if slot_model:
        return {'step': 'route', 'ok': True, 'model': slot_model,
                'source': 'slot:executor'}

    # 槽位空 → 问路由表（用 task_type，不是 task）
    try:
        rec = orch_route.route(task_type, difficulty)
    except Exception as e:
        return {'step': 'route', 'ok': False,
                'error': 'route 崩了: %s' % str(e)[:100]}

    model = rec.get('recommended')
    if not model:
        return {'step': 'route', 'ok': False,
                'error': (rec.get('reason') or 'route 没推荐出模型')
                         + '\n  → 可以显式给 --model，或 --task-type 换分类',
                'tried': [], }

    return {'step': 'route', 'ok': True, 'model': model,
            'source': 'route:%s/%s' % (task_type, difficulty),
            'alternatives': [a.get('model') for a in (rec.get('alternatives') or [])]}


def step_agent(model, task, workdir, max_seconds=900, allow='python'):
    """环节②：派活。

    import orch_deliver.run_attempt（内部会调 orch_agent.py）——
    不复制逻辑，直接用现成的。
    """
    t0 = time.time()
    try:
        rep = _deliver.run_attempt(
            model=model,
            task=task,
            workdir=workdir,
            max_seconds=max_seconds,
            allow=allow,
        )
    except Exception as e:
        return {'step': 'agent', 'ok': False,
                'error': 'run_attempt 崩了: %s' % str(e)[:150],
                'elapsed': round(time.time() - t0, 1)}

    ok = bool(rep.get('ok'))
    out = {
        'step': 'agent',
        'ok': ok,
        'elapsed': round(rep.get('seconds') or (time.time() - t0), 1),
        'rounds': rep.get('rounds'),
        'stop_reason': rep.get('stop_reason'),
    }
    if not ok:
        out['error'] = rep.get('error') or rep.get('stop_reason') or '未知原因'
    # 模型说的话（截断）
    stdout = rep.get('stdout') or ''
    if stdout.strip():
        out['said'] = stdout.strip()[:500]
    return out


# ============================================================
# 链
# ============================================================

def run_chain(task, workdir, explicit_model=None, difficulty='medium',
              max_seconds=900, allow='python', task_type='code_write'):
    """跑整条链。返回评估会议定的结构。"""
    chain = []

    # ① route
    r = step_route(task, difficulty, explicit_model, task_type)
    chain.append(r)
    if not r.get('ok'):
        return {
            'status': 'error',
            'chain': chain,
            'verdict': '选模型就失败了：%s' % r.get('error', ''),
        }

    model = r['model']

    # ② agent
    a = step_agent(model, task, workdir, max_seconds, allow)
    chain.append(a)
    if not a.get('ok'):
        return {
            'status': 'unverified',    # Step 1 还没有 check，所以用 unverified
            'chain': chain,
            'verdict': '派活失败（%s）：%s' % (a.get('stop_reason', '?'),
                                              a.get('error', '')),
        }

    # Step 1 到此为止：没有 check，所以状态是 unverified
    # （Step 2 才会接 check，把这里换成三态判定）
    return {
        'status': 'unverified',
        'chain': chain,
        'verdict': '派活成功，但还没跑验收（Step 1 尚未接 check）',
        'model': model,
        'workdir': workdir,
    }


# ============================================================
# CLI
# ============================================================

def main():
    ap = argparse.ArgumentParser(
        description='事件链：选模型 → 派活（Step 1，尚未接 check）')
    ap.add_argument('--task', required=True, help='任务描述')
    ap.add_argument('--workdir', required=True, help='工作目录')
    ap.add_argument('--model', default='', help='显式指定模型（不写就走 route）')
    ap.add_argument('--difficulty', default='medium',
                    help='难度（route 用）：easy/medium/hard/very_hard')
    ap.add_argument('--task-type', default='code_write',
                    help='任务类型（route 用，和 --task 不是一回事）：'
                         'code_write / code_review / long_task / research / quick_check')
    ap.add_argument('--max-seconds', type=int, default=900,
                    help='派活上限秒数')
    ap.add_argument('--allow', default='python',
                    help='run_cmd 允许的命令前缀')
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    a = ap.parse_args()

    result = run_chain(
        task=a.task,
        workdir=a.workdir,
        explicit_model=a.model or None,
        difficulty=a.difficulty,
        max_seconds=a.max_seconds,
        allow=a.allow,
        task_type=a.task_type,
    )

    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print('=' * 70)
        print(' 事件链结果')
        print('=' * 70)
        print('  状态: %s' % result.get('status'))
        print('  判定: %s' % result.get('verdict', ''))
        print()
        print('  chain:')
        for s in result.get('chain') or []:
            mark = '✓' if s.get('ok') else '✗'
            extra = s.get('model') or s.get('elapsed') or s.get('error') or ''
            print('    %s %-8s %s' % (mark, s.get('step'), str(extra)[:60]))

    return 0 if result.get('status') != 'error' else 1


if __name__ == '__main__':
    sys.exit(main())
