# -*- coding: utf-8 -*-
r"""orch_judge.py —— 主持模型的判断（链外的一层，可失败可降级）

为什么是「链外」而不是「链里一个节点」（2026-11-28 评估会议的原话）：

    「judge 要判『这活儿要不要拆成多条链』——
     如果 judge 在链里，它没法决定自己所在的这条链要不要拆。鸡生蛋。」
    「judge 的输出是『链的配置』，不是『链的一步产出』。」
    「judge 失败要能降级到机械查表 —— 链外才能做。」

所以形状是：

    orch_deliver(task, workdir, user_hint)
      ├─ plan = judge_or_fallback(...)        ← 这个文件，链外
      │    └─ 失败 → 降级到机械 route
      └─ for each sub_task in plan.tasks:
           run_chain(sub_task, plan.config)   ← orch_chain.py，链内

plan 的形状（评估会议定的）：

    {
      "tasks": [
        {"task": "...", "config": {"model": "...", "verify": "...", "review": false},
         "confidence": "high",       # 每条都带，方便追溯「哪条判 high 但实际 fail」
         "source": "rules|model|cached"}
      ],
      "source": "rules|model|cached",
      "confidence": "high|medium|low",
      "evidence": [{"signal": "...", "value": "...", "source": "..."}],
      "judge_model": "deepseek:deepseek-chat" or None,
      "should_split": false,
      "degraded": false,            # 模型挂了降级成规则时为 True
      "degraded_reason": "..."
    }

三个隐患的防护（评估会议点名最危险的三处）：
  ① judge 倾向派给自己擅长的 → judge 模型 ≠ 执行模型（强制检查）
  ② 倾向判容易过的验收 → plan.verify_suggested 和 plan.verify_actual 分开列
  ③ 拆得越多责任越稀释 → 每条 sub_task 带 confidence

用法：
    python orch_judge.py --task "帮我改个 PPT" --workdir D:/work --json
"""

import argparse
import io
import json
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import orch_config as _cfg          # noqa: E402
import orch_signals                 # noqa: E402


# ============================================================
# 判断用的模型（必须 ≠ 执行模型，防自我背书）
# ============================================================

# 候选判断模型（小、快、便宜 —— 评估会议：「judge 用便宜模型，不用贵模型」）
# 候选判断模型（2026-11-28 改顺序）：
#   ① deepseek 放第一位 —— 它是当前会话用的 provider，额度最可能有效
#     （今天踩过：GLM 有 key 但余额不足 → 429）
#   ② 同一 provider 换模型也算「不同」（评估会议只要求「judge 模型 ≠ 执行模型」，
#     不要求 provider 不同）
JUDGE_MODEL_CANDIDATES = (
    'deepseek:deepseek-reasoner',   # 和执行模型（deepseek-chat）不同
    'deepseek:deepseek-chat',
    'glm:glm-4-plus',
    'qwen:qwen-max',
)


def _providers_with_key():
    """读 credentials.yaml，返回有 key 的 provider 集合。

    为什么要有这个（2026-11-28 踩过）：
        第一版盲选 glm:glm-4-plus（因为 executor 是 deepseek 就跳过它），
        结果 GLM 余额不足 → 429 → 降级。
        虽然降级是对的，但不该**主动**挑一个没余额的。
    """
    have = set()
    cred = os.path.join(os.path.expanduser('~'), '.dsh', '.credentials.yaml')
    try:
        import yaml
        d = yaml.safe_load(io.open(cred, encoding='utf-8').read()) or {}
        for k, v in (d.get('refs') or {}).items():
            if k.endswith('_API_KEY') and (isinstance(v, str) and v
                                           or isinstance(v, dict)):
                have.add(k[:-len('_API_KEY')].lower())
    except Exception:
        pass
    for p in ('deepseek', 'glm', 'qwen', 'kimi', 'doubao', 'gemini'):
        if os.environ.get(p.upper() + '_API_KEY'):
            have.add(p)
    return have


def pick_judge_model(executor_model):
    """选一个判断用的模型，且必须和 executor 不同（防自我背书）。

    评估会议：
        「如果 judge 用 deepseek-chat 判，执行也派 deepseek-chat，
          judge 有系统性偏向『派给自己』。」
        「解法：judge 模型和执行模型必须不同。」

    选法（2026-11-28 改）：
      ① 只从「有 key 的 provider」里选（避免挑到没余额的）
      ② 优先选和 executor 不同的
      ③ 都不行 → 退而求其次（用 executor 同 provider 但换个模型，并标记偏向风险）

    返回 (judge_model, note)。
    """
    have = _providers_with_key()
    exec_base = (executor_model or '').split(':')[-1]
    exec_prov = (executor_model or '').split(':')[0] if ':' in (executor_model or '') else ''

    # ① 有 key 且模型名和 executor 不同（不要求 provider 不同）
    for c in JUDGE_MODEL_CANDIDATES:
        prov = c.split(':')[0]
        base = c.split(':')[-1]
        if prov not in have:
            continue
        if base != exec_base:
            note = ('与执行模型（%s）不同' % (executor_model or '?'))
            if prov == exec_prov:
                note += '，同 provider 但不同模型'
            else:
                note += '，不同 provider'
            return c, note

    # ② 有 key 但只能同 provider 换模型
    for c in JUDGE_MODEL_CANDIDATES:
        prov = c.split(':')[0]
        base = c.split(':')[-1]
        if prov in have and base != exec_base:
            return c, '⚠ 同 provider 但不同模型（有偏向风险）'

    # ③ 完全没得选
    if exec_prov:
        return executor_model, '⚠ 没有别的可用 provider，用执行模型判断（有自我偏向风险）'
    return JUDGE_MODEL_CANDIDATES[0], '⚠ 一个 key 都没检测到，盲选（可能失败）'


# ============================================================
# 规则 → plan
# ============================================================

# 任务类别 → 建议的验收方式（规则）
CLASS_TO_VERIFY = {
    'code_write': '跑项目里的测试命令（pytest / npm test）',
    'code_review': '跑测试 + 看覆盖率',
    'doc_edit': '打开文件不报错 + 抽查关键内容（字数/段落数）',
    'data_edit': '打开表格不报错 + 抽查行数/列数',
    'image_edit': '看图片尺寸/格式对不对',
    'video_edit': '看时长/分辨率',
    'research': '（没有可自动化的验收 —— 要人看）',
    'quick_check': '（没有可自动化的验收 —— 一句话的答案）',
}


def rules_to_plan(signals):
    """规则出 plan（模型不介入）。

    只在 rule_coverage == 'full' 时才是完整的；
    否则是「部分」，缺的部分要模型补。
    """
    cls = signals.get('task_class_hint')
    has_test = signals.get('has_test_cmd')
    ext_counts = signals.get('ext_counts') or {}

    evidence = [
        {'signal': 'task_class', 'value': cls,
         'source': signals.get('task_class_source'), 'weight': 'strong'},
    ]
    if ext_counts:
        top = sorted(ext_counts.items(), key=lambda x: -x[1])[0]
        evidence.append({'signal': 'file_ext', 'value': top[0],
                         'source': 'workdir_scan', 'weight': 'strong'})
    if signals.get('user_keywords'):
        evidence.append({'signal': 'user_keyword',
                         'value': str([k['hits'] for k in signals['user_keywords']]),
                         'source': 'user_hint', 'weight': 'strong'})
    if has_test:
        evidence.append({'signal': 'has_test_cmd', 'value': True,
                         'source': 'workdir_scan', 'weight': 'strong'})

    # 规则能给的：任务类别、建议的验收方式
    verify_hint = CLASS_TO_VERIFY.get(cls) if cls else None

    plan = {
        'tasks': [{
            'task': None,        # 规则不改进任务描述（原样传）
            'config': {
                'model': None,   # 规则不选模型（那是槽位 / 路由表的事）
                'verify': None,  # 规则只给「验收方式」，不给具体命令
                'verify_hint': verify_hint,
            },
            'confidence': 'high' if has_test else 'medium',
            'source': 'rules',
        }],
        'source': 'rules',
        'confidence': 'high' if signals.get('rule_coverage') == 'full' else 'medium',
        'evidence': evidence,
        'judge_model': None,
        'should_split': False,
        'rule_coverage': signals.get('rule_coverage'),
        'verify_suggested': verify_hint,
        'verify_actual': None,      # 实际跑的由调用方填（防 reward hacking）
    }
    return plan


# ============================================================
# 问模型（只补规则给不了的部分）
# ============================================================

JUDGE_PROMPT = """你是一个任务调度判断器。给你任务信息和规则已经判出的部分，你只补规则判不了的。

【规则已经判出的（不要重复）】
{rule_plan}

【任务】
{task}

【工作目录特征】
{signals}

【你要补的（只答这两项，不要答别的）】

1. **should_split**：这个任务要不要拆成多个子任务？
   · 如果任务是「改 PPT + 改配套 Excel」这种，要拆
   · 如果是一个单一目标（就算工作量大），不拆
   答 true / false，并在 evidence 里写依据

2. **verify**：如果规则给的验收方式不够具体，给一个可执行的验收命令（JSON argv 数组）。
   如果没法自动化验收，就填 null（不要硬编一个假的）。

【输出格式（严格 JSON，不要别的文字）】
{{
  "should_split": false,
  "tasks": [
    {{"task": "子任务的描述（不拆就原样返回）",
      "verify": "[\"python\",\"...\"] 或 null",
      "confidence": "high|medium|low"}}
  ],
  "evidence": [
    {{"signal": "你依据的信号名", "value": "值", "reason": "为什么"}}
  ],
  "why_not_self": "为什么不把这个任务派给『{judge_model}』自己（要有实质理由，不能敷衍）"
}}
"""


def call_judge_model(task, signals, rule_plan, judge_model, timeout=120):
    """问模型补规则判不了的部分。

    返回 (ok, data, err)。
    """
    import sys as _sys
    llm = os.path.join(os.path.expanduser('~'), '.dsh', 'tools', 'llm_chat.py')
    if not os.path.exists(llm):
        return False, None, 'llm_chat.py 不存在'

    prompt = JUDGE_PROMPT.format(
        rule_plan=json.dumps(rule_plan, ensure_ascii=False, indent=2),
        task=task,
        signals=json.dumps(signals, ensure_ascii=False, indent=2),
        judge_model=judge_model,
    )

    prov, _, mdl = judge_model.partition(':')
    env = os.environ.copy()
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        env.pop(k, None)

    try:
        r = subprocess.run(
            [_sys.executable, '-u', llm,
             '--provider', prov or 'deepseek',
             '--model', mdl or 'deepseek-chat',
             '--ask', prompt,
             '--max-tokens', '1200'],
            capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return False, None, '判断超时（%ds）' % timeout
    except Exception as e:
        return False, None, str(e)[:150]

    out = (r.stdout or b'').decode('utf-8', 'replace').strip()
    if not out:
        err = (r.stderr or b'').decode('utf-8', 'replace')[:200]
        return False, None, '模型没输出: ' + err

    # 从输出里抠 JSON（模型可能包了 ``` 或前后有废话）
    data = None
    start = out.find('{')
    while start >= 0 and data is None:
        # 从 start 开始找配对的大括号
        depth = 0
        for i in range(start, len(out)):
            if out[i] == '{':
                depth += 1
            elif out[i] == '}':
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(out[start:i + 1])
                    except Exception:
                        pass
                    break
        if data is not None:
            break
        start = out.find('{', start + 1)

    if data is None:
        return False, None, '模型输出里没有合法 JSON: ' + out[:150]
    return True, data, None


# ============================================================
# 合并 + 主入口
# ============================================================

def merge_plans(rule_plan, model_data, judge_model):
    """把模型的补充合进规则 plan。"""
    tasks = []
    model_tasks = (model_data or {}).get('tasks') or []

    base_task = rule_plan['tasks'][0] if rule_plan.get('tasks') else {}

    if model_tasks:
        for i, mt in enumerate(model_tasks):
            tasks.append({
                'task': mt.get('task') or None,
                'config': {
                    'model': None,
                    'verify': mt.get('verify'),
                    'verify_hint': (base_task.get('config') or {}).get('verify_hint'),
                },
                'confidence': mt.get('confidence') or 'medium',
                'source': 'model',
            })
    else:
        # 模型没给 tasks → 用规则的
        tasks = [dict(base_task, source='rules')]

    # 证据合并（规则的 + 模型的）
    evidence = list(rule_plan.get('evidence') or [])
    for e in (model_data or {}).get('evidence') or []:
        if isinstance(e, dict):
            e2 = dict(e)
            e2['source'] = 'model'
            evidence.append(e2)

    # why_not_self：模型说为什么不派给自己
    why_not_self = (model_data or {}).get('why_not_self')

    return {
        'tasks': tasks,
        'source': 'model',
        'confidence': 'medium',
        'evidence': evidence,
        'judge_model': judge_model,
        'should_split': bool((model_data or {}).get('should_split')),
        'rule_coverage': rule_plan.get('rule_coverage'),
        'verify_suggested': rule_plan.get('verify_suggested'),
        'verify_actual': None,
        'why_not_self': why_not_self,
    }


def judge_or_fallback(task, workdir, user_hint='', judge_model=None,
                      executor_model=None, timeout=120):
    """主入口：规则 → 模型 → 降级。

    评估会议的形状：
        1. 规则先抽信号（永远跑，便宜）
        2. 查判断沉淀库（Step 3 才做，现在跳过）
        3. 规则能全覆盖 → 直接出 plan，模型不碰
        4. 规则覆盖不全 → 模型只判规则判不了的那部分
        5. 模型挂了 → 降级到规则 plan，标记 degraded
    """
    signals = orch_signals.extract_signals(task, workdir, user_hint)
    rule_plan = rules_to_plan(signals)

    # ③ 规则全包 → 模型不碰
    if signals.get('rule_coverage') == 'full':
        out = dict(rule_plan)
        out['skipped_model_reason'] = (
            '规则已全覆盖（有明确任务类别 + 有测试命令），模型不介入')
        return out

    # 决定用哪个判断模型（必须 ≠ 执行模型）
    if not judge_model:
        if not executor_model:
            try:
                executor_model = _cfg.slot('executor')
            except Exception:
                executor_model = None
        judge_model, note = pick_judge_model(executor_model)
    else:
        note = '显式指定'

    # ④ 问模型
    ok, data, err = call_judge_model(task, signals, rule_plan, judge_model,
                                     timeout=timeout)

    if not ok:
        # ⑤ 降级
        out = dict(rule_plan)
        out['degraded'] = True
        out['degraded_reason'] = err
        out['judge_model'] = judge_model
        out['judge_model_note'] = note
        return out

    plan = merge_plans(rule_plan, data, judge_model)
    plan['judge_model_note'] = note
    plan['signals'] = signals
    return plan


# ============================================================
# CLI
# ============================================================

def main():
    ap = argparse.ArgumentParser(
        description='主持模型的判断（链外一层，可降级）')
    ap.add_argument('--task', required=True)
    ap.add_argument('--workdir', default='')
    ap.add_argument('--hint', default='')
    ap.add_argument('--judge-model', default='',
                    help='判断用哪个模型（默认自动选，且 ≠ 执行模型）')
    ap.add_argument('--executor-model', default='',
                    help='执行模型（用来确保 judge ≠ executor）')
    ap.add_argument('--timeout', type=int, default=120)
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()

    plan = judge_or_fallback(
        a.task, a.workdir, a.hint,
        judge_model=a.judge_model or None,
        executor_model=a.executor_model or None,
        timeout=a.timeout)

    if a.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print('=' * 70)
        print(' 判断结果（plan）')
        print('=' * 70)
        print('  来源: %s' % plan.get('source'))
        print('  置信度: %s' % plan.get('confidence'))
        if plan.get('degraded'):
            print('  ⚠ 降级了：%s' % plan.get('degraded_reason'))
        if plan.get('skipped_model_reason'):
            print('  ✓ %s' % plan['skipped_model_reason'])
        if plan.get('judge_model'):
            print('  判断模型: %s（%s）' % (plan['judge_model'],
                                          plan.get('judge_model_note', '')))
        print('  拆不拆: %s' % ('要拆' if plan.get('should_split') else '不拆'))
        print()
        print('  子任务:')
        for i, t in enumerate(plan.get('tasks') or [], 1):
            print('    %d. %s' % (i, t.get('task') or '(原任务)'))
            print('       verify: %s' % (t.get('config', {}).get('verify')
                                         or t.get('config', {}).get('verify_hint')
                                         or '(无)'))
            print('       confidence: %s  source: %s' % (
                t.get('confidence'), t.get('source')))
        print()
        print('  证据:')
        for e in (plan.get('evidence') or [])[:6]:
            print('    · %s = %s（%s）' % (e.get('signal'), e.get('value'),
                                          e.get('source')))
        if plan.get('why_not_self'):
            print()
            print('  为什么不派给判断模型自己:')
            print('    %s' % plan['why_not_self'][:200])
        if plan.get('verify_suggested'):
            print()
            print('  验证建议（judge 建议的，不是实际跑的）:')
            print('    %s' % plan['verify_suggested'])

    return 0


if __name__ == '__main__':
    sys.exit(main())
