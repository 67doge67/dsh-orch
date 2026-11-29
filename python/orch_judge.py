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
# 候选判断模型（2026-11-28 实测后定的顺序）
#
# 为什么要这个顺序 —— 实测数据（同一天测的）：
#   qwen:qwen-max          ✓ 能出严格 JSON（7.6 秒）
#   qwen2:qwen2.5-72b      403 无权限
#   kimi:moonshot-v1-8k    429 余额不足
#   glm:glm-4-plus         429 余额不足
#   deepseek-reasoner      ✗ 输出思考过程，不是 JSON（推理模型不适合结构化输出）
#   deepseek-chat          和执行模型相同（违反「judge ≠ executor」）
#
# 所以：qwen 优先，deepseek-reasoner 排后面（只在别的都不行时试）。
# 注意：「配了 key」≠「能用」—— 这是今天学到的。
JUDGE_MODEL_CANDIDATES = (
    'qwen:qwen-max',                # 实测 4/4 正确
    'glm:glm-4-plus',
    'deepseek:deepseek-chat',       # 实测 4/4 正确（但可能和执行模型相同）
    'kimi:moonshot-v1-8k',
)

# 明确排除的弱模型档（2026-11-28 实测，见 README「每个槽位对模型能力的要求」）
#
# 实测数据：同一份 JUDGE-PROMPT.md，
#   deepseek-chat 4/4 正确 / qwen-max 4/4 正确 / glm-4-flash 1/4
# glm-4-flash 的错误模式固定：不判「缺信息」，一律放行。
# 规范能让它「格式对」，但提升不了「判断力」。
JUDGE_WEAK_PATTERNS = ('flash', 'turbo', 'mini', '-8b', ':8b', 'tiny', 'lite')


def is_weak_model(name):
    """判断一个模型名是不是弱模型档（不该用来做判断）。"""
    n = (name or '').lower()
    return any(p in n for p in JUDGE_WEAK_PATTERNS)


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
        if is_weak_model(c):
            continue        # 弱模型不配做判断（实测 1/4 正确）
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
        # 2026-11-28：规则判出来的也要有「放行 + 缘由」，不能是空的
        'verdict': 'pass',
        'reason': _rule_reason(signals, cls, has_test),
    }
    return plan


def _rule_reason(signals, cls, has_test):
    """规则判「放行」时给一句缘由（不是模型写的，是规则写的）。"""
    parts = []
    if cls:
        parts.append('识别为 %s' % cls)
    exts = (signals.get('ext_counts') or {})
    if exts:
        top = sorted(exts.items(), key=lambda x: -x[1])[0][0]
        parts.append('目录里有 %s' % top)
    if has_test:
        parts.append('有测试命令（验收是现成的）')
    if not parts:
        return '规则判不了具体类别，但任务描述没说缺什么 → 放行试试'
    return '，'.join(parts)


# ============================================================
# 问模型（只补规则给不了的部分）
# ============================================================

def _load_prompt_file(name, fallback):
    """优先从同目录的 md 文件读岗位提示词；文件不在就用内嵌兜底。

    为什么这样（2026-11-28）：
        GATEKEEPER-PROMPT.md 是「评审员这个岗位的全部定义」，
        改成文件后可以直接编辑不用改代码。
        judge 也照这个方式做 —— 文件优先，代码兜底。
    """
    try:
        p = os.path.join(HERE, name)
        if os.path.exists(p):
            txt = io.open(p, encoding='utf-8').read().strip()
            if txt:
                return txt
    except Exception:
        pass
    return fallback


JUDGE_PROMPT_FALLBACK = """你是一个任务调度判断器。给你任务信息和规则已经判出的部分，你只补规则判不了的。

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
{
  "should_split": false,
  "tasks": [
    {"task": "子任务的描述（不拆就原样返回）",
      "verify": "[\"python\",\"...\"] 或 null",
      "confidence": "high|medium|low"}
  ],
  "evidence": [
    {"signal": "你依据的信号名", "value": "值", "reason": "为什么"}
  ],
  "why_not_self": "为什么不把这个任务派给『{judge_model}』自己（要有实质理由，不能敷衍）"
}
"""

# 文件优先（JUDGE-PROMPT.md 在 python/ 目录里）
JUDGE_PROMPT = _load_prompt_file('JUDGE-PROMPT.md', JUDGE_PROMPT_FALLBACK)


def call_judge_model(task, signals, rule_plan, judge_model, timeout=120):
    """问模型补规则判不了的部分。

    返回 (ok, data, err)。
    """
    import sys as _sys
    llm = os.path.join(os.path.expanduser('~'), '.dsh', 'tools', 'llm_chat.py')
    if not os.path.exists(llm):
        return False, None, 'llm_chat.py 不存在'

    # 2026-11-28 修：不能用 .format() ——
    # JUDGE-PROMPT.md 里的 JSON 示例有 {"signal": ...}，
    # .format() 会把它当占位符，抛 KeyError('"signal"')。
    # 改成「岗位提示词 + 具体情况」两段拼接。
    # 2026-11-28 改：payload 用纯文本而不是 ```json 代码块
    #
    # 为什么（实测发现）：
    #   弱模型（glm-4-flash）看到 ```json 以为「要输出代码块」，
    #   不会答时就吐一个空的 ```。三个例子外的场景全这么挂的。
    #   改成纯文本后不引导它输出代码块 —— 它的输出只有一句话。
    _lines = ['任务：' + task]
    _sig = signals or {}
    if _sig.get('file_exts'):
        _lines.append('目录里的文件类型：' + ', '.join(_sig['file_exts'][:8]))
    if _sig.get('workdir_size'):
        _lines.append('文件数：%d' % _sig['workdir_size'])
    _lines.append('有没有测试命令：' + ('有' if _sig.get('has_test_cmd') else '没有'))
    if _sig.get('task_class_hint'):
        _lines.append('规则判出的类别：%s' % _sig['task_class_hint'])
    if _sig.get('user_keywords'):
        _kws = []
        for k in _sig['user_keywords']:
            if isinstance(k, dict):
                _kws += (k.get('hits') or [])
        if _kws:
            _lines.append('用户提到的关键词：' + ', '.join(_kws[:6]))
    _cov = (rule_plan or {}).get('rule_coverage')
    if _cov:
        _lines.append('规则覆盖程度：%s' % _cov)

    prompt = (
        JUDGE_PROMPT
        + chr(10) + chr(10) + '---' + chr(10) + chr(10)
        + '## 这次的具体情况（按上面的规则判断，直接回答一行）' + chr(10) + chr(10)
        + chr(10).join(_lines) + chr(10)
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
             '--max-tokens', '1200',
             '--role', 'triage'],
            capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return False, None, '判断超时（%ds）' % timeout
    except Exception as e:
        return False, None, str(e)[:150]

    out = (r.stdout or b'').decode('utf-8', 'replace').strip()
    if not out:
        err = (r.stderr or b'').decode('utf-8', 'replace')[:200]
        return False, None, '模型没输出: ' + err

    # 解析一行「放行：<缘由>」或「不放行：<缘由>」（2026-11-28 改）
    #
    # 为什么不用 JSON 了：
    #   用户要求「只输出两个字 + 缘由，尽量一句话」。
    #   而且 JSON 解析在模型输出不标准时会失败（之前踩过 KeyError）。
    #   一行文字更稳，也更容易读。
    first = ''
    for line in out.split(chr(10)):
        if line.strip():
            first = line.strip()
            break

    # 去掉可能的 markdown 加粗/列表符号
    clean = first.lstrip('-*#> ').strip()

    blocked = None
    reason = ''
    # 注意顺序：「不放行」要在「放行」之前判（否则子串会误匹配）
    for kw, verdict in (('不放行', 'block'), ('放行', 'pass')):
        if clean.startswith(kw) or clean.startswith('**' + kw):
            blocked = verdict
            reason = clean.split(kw, 1)[1].strip()
            reason = reason.lstrip('：: ').strip().strip('*')
            break

    if blocked is None:
        # 模型输出不标准 —— 按「放行」处理（规则 1：不确定就放行）
        return True, {
            'verdict': 'pass',
            'reason': '模型输出不标准，按放行处理：' + clean[:80],
            'raw': out[:200],
        }, None

    return True, {'verdict': blocked, 'reason': reason[:200],
                  'raw': out[:200]}, None


# ============================================================
# 判断沉淀库（Step 3）
# ============================================================

STORE_NAME = 'orch-judgments.jsonl'      # 一行一条，append-only，好审计
_STORE_MAX = 2000                        # 最多留多少条（防止无限长）


def _store_path():
    """沉淀库放哪：~/.dsh/orch-judgments.jsonl（不进仓库）。"""
    dsh = os.environ.get('DSH_HOME') or os.path.join(
        os.path.expanduser('~'), '.dsh')
    return os.path.join(dsh, STORE_NAME)


def record_judgment(signals, plan, outcome=None):
    """记一条判断。

    为什么要记（评估会议）：
        「judge 的长期价值是『把自己干掉』」——
        记够了，高频 pattern 能升格成规则，模型就不用调了。

    参数：
        outcome: {'status': 'verified_pass'|..., 'kind': '...'} 或 None
                 （判完之后有了执行结果，可以回来补 —— 这是「judge 准不准」的数据）
    """
    import time
    import uuid
    rec = {
        'id': uuid.uuid4().hex[:12],      # Step 4：判断 ID（能回填结果）
        'ts': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'fingerprint': signals.get('project_fingerprint'),
        'task_class': signals.get('task_class_hint'),
        'task_class_source': signals.get('task_class_source'),
        'has_test_cmd': signals.get('has_test_cmd'),
        'rule_coverage': signals.get('rule_coverage'),
        'file_exts': (signals.get('file_exts') or [])[:8],
        'user_keywords': [k.get('class') for k in (signals.get('user_keywords') or [])],
        # 判断本身
        'source': plan.get('source'),
        'confidence': plan.get('confidence'),
        'judge_model': plan.get('judge_model'),
        'should_split': plan.get('should_split'),
        'n_tasks': len(plan.get('tasks') or []),
        'verify_suggested': plan.get('verify_suggested'),
        'degraded': bool(plan.get('degraded')),
        # 结果（可以后补）
        'outcome': outcome,
    }
    p = _store_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with io.open(p, 'a', encoding='utf-8', newline='\n') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        _trim_store(p)
        # 把 id 塞回 plan，调用方回填结果时要用
        if isinstance(plan, dict):
            plan['judgment_id'] = rec['id']
        return True
    except Exception:
        return False


def _trim_store(path):
    """库太大就切片（保留最近 _STORE_MAX 条）。"""
    try:
        if os.path.getsize(path) < 2 * 1024 * 1024:      # 2MB 以下不管
            return
        lines = io.open(path, encoding='utf-8', errors='ignore').readlines()
        if len(lines) > _STORE_MAX:
            io.open(path, 'w', encoding='utf-8', newline='\n').write(
                ''.join(lines[-_STORE_MAX:]))
    except Exception:
        pass


def lookup_judgment(signals):
    """查沉淀库：同项目 + 同任务类别 → 历史判断。

    评估会议的用法：
        「不建缓存：同项目同特征 → 历史判断
          cached and confidence == 'high' → 直接返回，模型不介入」

    判据（严格，避免误用历史）：
        · fingerprint 相同（同一个项目）
        · task_class 相同
        · 历史判断是 source='model'（规则记的没信息量）
        · 历史判断的 outcome 是 verified_pass（判对了才有参考价值）
        · 最近 30 天内的
    """
    import time
    p = _store_path()
    if not os.path.exists(p):
        return None

    fp = signals.get('project_fingerprint')
    cls = signals.get('task_class_hint')
    if not fp or not cls:
        return None

    cutoff = time.time() - 30 * 86400
    best = None
    try:
        for line in io.open(p, encoding='utf-8', errors='ignore'):
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get('fingerprint') != fp:
                continue
            if r.get('task_class') != cls:
                continue
            if r.get('source') != 'model':
                continue
            # outcome 是 verified_pass 才有参考价值
            oc = r.get('outcome') or {}
            if (oc.get('status') if isinstance(oc, dict) else None) != 'verified_pass':
                continue
            # 30 天内
            try:
                ts = time.mktime(time.strptime(r['ts'], '%Y-%m-%dT%H:%M:%S'))
                if ts < cutoff:
                    continue
            except Exception:
                continue
            best = r
    except Exception:
        return None

    return best


def store_stats():
    """库的统计（多少条、模型介入占比、升级成规则的候选）。"""
    p = _store_path()
    if not os.path.exists(p):
        return {'total': 0, 'by_source': {}, 'by_class': {},
                'rule_candidates': [], 'model_call_ratio': None}

    total = 0
    by_source = {}
    by_class = {}
    patterns = {}       # (fingerprint, task_class) → {model: n, rules: n}

    for line in io.open(p, encoding='utf-8', errors='ignore'):
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        total += 1
        src = r.get('source') or '?'
        by_source[src] = by_source.get(src, 0) + 1
        cls = r.get('task_class') or '?'
        by_class[cls] = by_class.get(cls, 0) + 1
        key = (r.get('fingerprint'), cls)
        patterns.setdefault(key, {'model': 0, 'rules': 0})
        if src == 'model':
            patterns[key]['model'] += 1
        elif src == 'rules':
            patterns[key]['rules'] += 1

    # 「可以升格成规则」的候选：同项目同类别，规则命中 >= 3 次且模型也 >= 3 次
    # （说明这类任务规则已经能稳定处理，模型可以退场）
    cands = []
    for (fp, cls), c in patterns.items():
        if c['rules'] >= 3 and c['model'] >= 3:
            cands.append({'fingerprint': fp, 'task_class': cls,
                          'rules_hits': c['rules'], 'model_hits': c['model']})

    model_n = by_source.get('model', 0)
    return {
        'total': total,
        'by_source': by_source,
        'by_class': by_class,
        'rule_candidates': cands[:10],
        # 核心 KPI：「模型介入占比」应该逐月下降
        'model_call_ratio': round(model_n / total, 3) if total else None,
    }



def record_outcome(judgment_id, status, kind=None, note=''):
    """判完之后回填结果（Step 4 的追溯基础）。

    用法：
        plan = judge_or_fallback(...)
        ... 跑完链 ...
        record_outcome(plan['judgment_id'], result['status'],
                       result.get('kind'), '跑完了')

    为什么必须回填（评估会议）：
        「没有回归集的 judge 不是 judge，是玄学。」
        没有结果的判断，无法知道 judge 准不准。
    """
    p = _store_path()
    if not os.path.exists(p):
        return False
    try:
        lines = io.open(p, encoding='utf-8').readlines()
    except Exception:
        return False

    changed = False
    out = []
    for line in lines:
        line2 = line
        try:
            r = json.loads(line)
            if r.get('id') == judgment_id:
                r['outcome'] = {'status': status, 'kind': kind, 'note': note}
                line2 = json.dumps(r, ensure_ascii=False) + '\n'
                changed = True
        except Exception:
            pass
        out.append(line2)

    if changed:
        try:
            io.open(p, 'w', encoding='utf-8', newline='\n').writelines(out)
        except Exception:
            return False
    return changed


def judge_accuracy():
    """算 judge 准不准（评估会议要的四个量化指标里的两个）。

    指标 1：confidence 相关性
        high confidence 的通过率 vs low 的
        如果差不多 → confidence 是假的，judge 没在判断

    指标 2：verify 建议 vs 实际 kind
        judge 说「能自动验收」，实际返回 verifier_bad → judge 判错了

    指标 3：判错代价加权
        派错模型（代价小）vs 拆错任务（代价大）
        这里用「拆了但全 fail」作为高代价错误
    """
    p = _store_path()
    if not os.path.exists(p):
        return {'total': 0, 'with_outcome': 0}

    rows = []
    total_lines = 0        # 2026-11-28 修：原来在最后又 open 一次算 total
    for line in io.open(p, encoding='utf-8', errors='ignore'):
        line = line.strip()
        if not line:
            continue
        total_lines += 1
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get('outcome'):
            rows.append(r)

    if not rows:
        return {'total': 0, 'with_outcome': 0,
                'note': '还没有回填结果的判断 —— 无法算准确率'}

    # ① confidence × 通过率
    by_conf = {}
    for r in rows:
        c = r.get('confidence') or '?'
        ok = (r['outcome'].get('status') == 'verified_pass')
        d = by_conf.setdefault(c, {'n': 0, 'pass': 0})
        d['n'] += 1
        if ok:
            d['pass'] += 1

    conf_stats = {c: {'n': d['n'], 'pass': d['pass'],
                      'rate': round(d['pass'] / d['n'], 3)}
                  for c, d in by_conf.items()}

    # confidence 相关性：high 的通过率应该 > medium > low
    hi = conf_stats.get('high', {}).get('rate')
    lo = conf_stats.get('low', {}).get('rate')
    conf_works = None
    if hi is not None and lo is not None:
        conf_works = (hi > lo)

    # ② verify 建议 vs 实际 kind
    #   judge 建议了具体 verify 命令，但实际返回 verifier_bad → 判错了
    verify_wrong = 0
    verify_checked = 0
    for r in rows:
        if not r.get('verify_suggested'):
            continue
        # 只有「建议了具体命令」才检查（verify_hint 是模糊描述，不算）
        if '[' not in str(r.get('verify_suggested')):
            continue
        verify_checked += 1
        if (r['outcome'].get('kind') == 'verifier_bad'):
            verify_wrong += 1

    # ③ 判错代价加权
    #   高代价：judge 说要拆（should_split）但所有子任务都 fail
    #   低代价：judge 判 high 但 fail（可能是模型的问题）
    high_cost_errors = 0
    for r in rows:
        if r.get('should_split') and r['outcome'].get('status') in (
                'verified_fail', 'unverified', 'no_outsourcer'):
            high_cost_errors += 1

    # ④ 按 source 分（规则/模型/缓存 各自的通过率）
    by_source = {}
    for r in rows:
        src = r.get('source') or '?'
        ok = (r['outcome'].get('status') == 'verified_pass')
        d = by_source.setdefault(src, {'n': 0, 'pass': 0})
        d['n'] += 1
        if ok:
            d['pass'] += 1

    source_stats = {s: {'n': d['n'], 'rate': round(d['pass'] / d['n'], 3)}
                    for s, d in by_source.items()}

    return {
        'total': total_lines,          # 第一次读时数的，不再二次 open
        'with_outcome': len(rows),
        'by_confidence': conf_stats,
        'confidence_is_meaningful': conf_works,
        'verify_suggestion_wrong': (verify_wrong, verify_checked),
        'high_cost_errors': high_cost_errors,
        'by_source': source_stats,
    }



# ============================================================
# 合并 + 主入口
# ============================================================

def merge_plans(rule_plan, model_data, judge_model):
    """合并：judge 只给「放行/不放行 + 缘由」，规则管其余。

    2026-11-28 简化：
        原来要合 tasks / evidence / confidence / why_not_self，
        现在只合一个 verdict。派谁/验收模板都由规则给。
    """
    verdict = (model_data or {}).get('verdict') or 'pass'
    reason = (model_data or {}).get('reason') or ''

    out = dict(rule_plan)
    out['source'] = 'model'
    out['judge_model'] = judge_model
    out['verdict'] = verdict          # 'pass' / 'block'
    out['reason'] = reason
    out['confidence'] = 'high' if verdict == 'pass' else 'low'
    return out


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

    # ② 先查判断沉淀库（Step 3）
    #    评估会议：「同项目同特征 → 历史判断，直接返回，模型不介入」
    cached = lookup_judgment(signals)
    if cached:
        out = dict(rule_plan)
        out['source'] = 'cached'
        out['cached_at'] = cached.get('ts')
        out['cached_from'] = cached.get('judge_model')
        out['skipped_model_reason'] = (
            '命中沉淀库（同项目同类别，过去判对过 %s 次）—— 模型不介入'
            % cached.get('ts', '?'))
        out['confidence'] = 'high'
        out['verdict'] = 'pass'
        out['reason'] = '命中沉淀库（同项目同类别，过去判对过）'
        return out

    # ③ 规则全包 → 模型不碰
    if signals.get('rule_coverage') == 'full':
        out = dict(rule_plan)
        out['skipped_model_reason'] = (
            '规则已全覆盖（有明确任务类别 + 有测试命令），模型不介入')
        out['verdict'] = 'pass'
        out['reason'] = out.get('reason') or _rule_reason(
            signals, signals.get('task_class_hint'), signals.get('has_test_cmd'))
        record_judgment(signals, out)     # 记一条（来源 rules）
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
        record_judgment(signals, out)     # 降级也记（知道哪个模型不行）
        return out

    plan = merge_plans(rule_plan, data, judge_model)
    plan['judge_model_note'] = note
    plan['signals'] = signals
    record_judgment(signals, plan)        # 记一条（来源 model）

    # 「不放行」要让调用方看到明确信号（2026-11-28）
    if plan.get('verdict') == 'block':
        plan['degraded'] = False
        plan['blocked'] = True
        plan['blocked_reason'] = plan.get('reason') or '判断者不放行'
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
    ap.add_argument('--stats', action='store_true',
                    help='看沉淀库统计（模型介入占比 = judge 的核心 KPI）')
    ap.add_argument('--accuracy', action='store_true',
                    help='算 judge 准不准（四个量化指标）')
    ap.add_argument('--outcome', default='',
                    help='回填结果：<judgment_id>:<status>[:<kind>]'
                         '  例如 abc123:verified_pass')
    a = ap.parse_args()

    if a.outcome:
        parts = a.outcome.split(':')
        if len(parts) < 2:
            print('格式：<judgment_id>:<status>[:<kind>]', file=sys.stderr)
            return 2
        jid, status = parts[0], parts[1]
        kind = parts[2] if len(parts) > 2 else None
        changed = record_outcome(jid, status, kind)
        print('%s 回填 %s → %s%s' % (
            '✓' if changed else '✗ 没找到', jid, status,
            (' / ' + kind) if kind else ''))
        return 0

    if a.accuracy:
        acc = judge_accuracy()
        if a.json:
            print(json.dumps(acc, ensure_ascii=False, indent=2))
        else:
            print('=' * 66)
            print(' judge 准不准（四个量化指标）')
            print('=' * 66)
            print('  总判断: %d   已回填结果: %d'
                  % (acc.get('total', 0), acc.get('with_outcome', 0)))
            if acc.get('note'):
                print('  %s' % acc['note'])
                return 0
            print()
            print('  ① 按 confidence 分档的通过率:')
            for c, d in (acc.get('by_confidence') or {}).items():
                print('     %-8s n=%-4d 通过率 %.1f%%'
                      % (c, d['n'], d['rate'] * 100))
            cw = acc.get('confidence_is_meaningful')
            if cw is None:
                print('     （数据不够，无法判断 confidence 有没有意义）')
            elif cw:
                print('     ✓ confidence 有意义（high 的通过率高于 low）')
            else:
                print('     ✗ confidence 是假的（high 和 low 通过率差不多）')

            vw = acc.get('verify_suggestion_wrong')
            if vw:
                wrong, checked = vw
                if checked:
                    print()
                    print('  ② verify 建议出错: %d / %d（%.1f%%）'
                          % (wrong, checked, wrong * 100.0 / checked))
                else:
                    print()
                    print('  ② verify 建议: 还没有「具体命令」级别的建议可验')

            print()
            print('  ③ 高代价错误（判要拆但全 fail）: %d' % acc.get('high_cost_errors', 0))
            print()
            print('  ④ 按来源的通过率:')
            for s_, d in (acc.get('by_source') or {}).items():
                print('     %-8s n=%-4d 通过率 %.1f%%'
                      % (s_, d['n'], d['rate'] * 100))
        return 0

    if a.stats:
        st = store_stats()
        if a.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
        else:
            print('=' * 66)
            print(' 判断沉淀库统计')
            print('=' * 66)
            print('  总条数: %d' % st['total'])
            print('  按来源: %s' % json.dumps(st['by_source'], ensure_ascii=False))
            print('  按类别: %s' % json.dumps(st['by_class'], ensure_ascii=False))
            ratio = st['model_call_ratio']
            if ratio is None:
                print('  模型介入占比: （还没有数据）')
            else:
                print('  模型介入占比: %.1f%%  ← 这个数应该逐月下降' % (ratio * 100))
            if st['rule_candidates']:
                print()
                print('  可以升格成规则的 pattern:')
                for c in st['rule_candidates'][:5]:
                    print('    %s / %s（规则命中 %d 次，模型也判过 %d 次）'
                          % (c['fingerprint'], c['task_class'],
                             c['rules_hits'], c['model_hits']))
        return 0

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
        # 2026-11-28 改：judge 只输出「放行/不放行 + 缘由」，一行
        verdict = plan.get('verdict') or ('pass' if not plan.get('blocked') else 'block')
        reason = plan.get('reason') or plan.get('blocked_reason') or ''
        word = '放行' if verdict == 'pass' else '不放行'

        print('  %s：%s' % (word, reason or '（无）'))

        if plan.get('degraded'):
            print('  ⚠ 降级：%s' % plan.get('degraded_reason'))
        elif plan.get('skipped_model_reason'):
            print('  ✓ %s' % plan['skipped_model_reason'])
        elif plan.get('judge_model'):
            print('  （判断模型: %s）' % plan['judge_model'])

        print()
        print('  （库文件: %s）' % _store_path())

    return 0


if __name__ == '__main__':
    sys.exit(main())
