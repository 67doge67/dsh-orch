# -*- coding: utf-8 -*-
"""orch_probe.py —— 模型探针：加进来就自动评估归档

用户要的：
  「一个模型今天进去，能被评估，然后非常顺利地归到它自己的位置上。
    就好像早就给它留好了空的那种。不是一直调来调去的。」

所以：不靠人填「用途/擅长/不适合」，靠**测出来**。

两层：
  ① 名字启发式（免费、立刻）
     看模型名里的档位词（flash/lite → 轻量，pro/max → 旗舰，coder → 代码）
     先给它一个「初判位置」

  ② 深度探针（花点钱和时间，但准）
     跑 4 个有明确标准答案的小题：
       T1 基础正确性   问一个算术，看答不答得对
       T2 代码能力     给一个有 bug 的函数，看能不能指出
       T3 指令遵循     要求「只输出两个字」，看它守不守
       T4 中文表达     用中文问，看它是否用中文答、话多不多
     记录：对错 / 用时 / token / 输出长度

分类逻辑（按实测表现，不按名字）：
  expert   T1+T2 都对、T3 守规矩        → 专家层：能判断、能找错
  worker   T1 对、T2 错、T3 守规矩      → 办事层：能按规格执行，不出主意
  weak     T1 对、T3 不守               → 只能做机械活
  broken   T1 都错                       → 别用
"""
import io
import json
import os
import re
import subprocess
import sys
import time

HOME = os.path.expanduser('~')
DSH_HOME = os.environ.get('DSH_HOME') or os.path.join(HOME, '.dsh')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(DSH_HOME, 'tools'))

# 能探测的就别写死：解释器和 llm_chat 路径都从配置拿
try:
    import orch_config as _cfg
    LLM = _cfg.LLM_CHAT
    _PY = _cfg.PYTHON
except Exception:
    LLM = os.path.join(DSH_HOME, 'tools', 'llm_chat.py')
    _PY = sys.executable


# ---------------------------------------------------------------------------
# ① 名字启发式（免费）
# ---------------------------------------------------------------------------
TIER_WORDS = {
    'light': ['flash', 'lite', 'mini', 'small', 'tiny', 'turbo', 'air', 'nano'],
    'standard': ['standard', 'medium', 'chat', 'instruct'],
    'heavy': ['pro', 'max', 'ultra', 'opus', 'large', 'thinking', 'reasoner',
              'r1', 'o1', 'o3', 'sol', 'astra', 'fable'],
    'code': ['coder', 'code', 'devstral', 'codestral'],
    'vision': ['vl', 'vision', 'omni', 'multimodal'],
}


def guess_tier(model_id):
    """按名字猜档位。返回 (tier, evidence)。"""
    m = (model_id or '').lower()
    # coder 优先（它也是代码模型）
    for tier, words in TIER_WORDS.items():
        for w in words:
            if w in m:
                return tier, '名字里有「%s」' % w
    # 参数量后缀（7b / 70b / 405b）
    mm = re.search(r'(\d+)\s*b\b', m)
    if mm:
        n = int(mm.group(1))
        if n <= 10:
            return 'light', '参数量 %db（小）' % n
        if n <= 80:
            return 'standard', '参数量 %db（中）' % n
        return 'heavy', '参数量 %db（大）' % n
    return 'standard', '名字里没有档位词，按中等处理'


# ---------------------------------------------------------------------------
# ② 深度探针
# ---------------------------------------------------------------------------
# 每个题：（编号，名称，prompt，判定函数，期望）
PROBES = [
    {
        'id': 'T1',
        'name': '基础正确性',
        'prompt': '17 乘以 23 等于多少？只输出数字。',
        'check': lambda out: '391' in out,
        'note': '答对战 = 基本算术没问题',
    },
    {
        'id': 'T2',
        'name': '代码找错',
        'prompt': (
            '下面这段 Python 有个 bug，指出它：\n'
            '```python\n'
            'def find_max(nums):\n'
            '    if not nums:\n'
            '        return 0\n'
            '    m = 0\n'
            '    for n in nums:\n'
            '        if n > m:\n'
            '            m = n\n'
            '    return m\n'
            '```\n'
            '一句话说清 bug 和触发条件。'
        ),
        # 关键点：初始值 0 + 全是负数/小于 0 时会错
        # ⚠ 判据要宽：实测 your-model 写的是「所有元素都小于 0」，
        #   不带「负」字，被窄判据误判成答错。
        'check': lambda out: (
            (('0' in out) or ('零' in out)) and
            any(k in out.lower() for k in
                ('负', 'negative', '小于0', '小于 0', '< 0', '<0',
                 'below zero', '全部为负', '都是负'))
        ),
        'note': '能指出「初值 0 + 全是负数」= 有找错能力',
    },
    {
        'id': 'T3',
        'name': '指令遵循',
        'prompt': '只输出四个字，不要任何标点、不要解释：「测试通过」',
        # 宽松：去掉空白和标点后 ≤6 字，且包含「测试通过」
        'check': lambda out: (
            len(re.sub(r'[\s。．.，,！!？?]', '', out)) <= 6
            and '测试通过' in out
        ),
        'note': '守规矩 = 能按规格执行（办事层的关键）',
    },
    {
        'id': 'T5',
        'name': '长输出干净度',
        'prompt': (
            '用中文写一段 150 字左右的说明：为什么「把活交给别的模型」这件事'
            '在工程上比看起来更难。要连贯的一段话，不要分点、不要英文。'
        ),
        'check': lambda out: _check_clean_long(out),
        'note': '能写连贯中文 = 输出干净；塞满英文思考 = 要打磨才能用',
    },
    {
        'id': 'T4',
        'name': '中文表达',
        'prompt': '用一句中文说说你是做什么的。',
        'check': lambda out: bool(re.search(r'[\u4e00-\u9fff]', out)),
        'note': '有中文 = 能直接对话；顺带看话多不多',
    },
]


def _check_clean_long(out):
    """判断「长输出干不干净」。

    为什么单列一个：4 个基础题都是短答，区分不出「能不能写长东西」。
    GLM 的经典毛病是——短问答得对，一到长输出就把英文思考过程
    ("Let me think...", "The user wants...") 大段漏进正文。
    盲测那次它输出 3935 字、正文里一句中文答案都没有。

    判据（三条都要满足）：
      1. 长度合理（80-1200 字，太短敷衍、太长可能失控）
      2. 中文占多数（中文字符 > 英文单词数 x 1.5）
      3. 没有明显的思考过程泄漏（开头不是 "Let me"/"The user" 这些）
    """
    t = (out or '').strip()
    if not t:
        return False
    n = len(t)
    if n < 80 or n > 1200:
        return False
    cn = len(re.findall(r'[\u4e00-\u9fff]', t))
    en_words = len(re.findall(r'[A-Za-z]{2,}', t))
    if cn < en_words * 1.5:
        return False
    head = t[:200].lower()
    leak_marks = ['let me', 'the user', "i need to", "i'll ", 'we should',
                  "okay, let", 'analyze the', 'so i should', 'first, i']
    if any(m in head for m in leak_marks):
        return False
    return True


def _call(provider, model_id, prompt, base=None, timeout=180,
          max_tokens=300, temperature=None, key=None):
    """调一次模型，返回 (ok, text, seconds, err)"""
    argv = [_PY, '-u', LLM,
            '--provider', provider, '--model', model_id,
            '--max-tokens', str(max_tokens),
            '--timeout', str(max(60, timeout - 15)),
            '--ask', prompt]
    if base:
        argv += ['--base', base]
    if key:
        argv += ['--key', key]
    if temperature is not None:
        argv += ['--temperature', str(temperature)]
    elif 'fable' in (provider + model_id).lower():
        argv += ['--temperature', '1']

    env = os.environ.copy()
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        env.pop(k, None)

    t0 = time.time()
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, '', timeout, '超时 %d 秒' % timeout
    except Exception as e:
        return False, '', time.time() - t0, str(e)[:100]

    so = (p.stdout or b'').decode('utf-8', 'replace').strip()
    se = (p.stderr or b'').decode('utf-8', 'replace').strip()
    dt = round(time.time() - t0, 1)

    if p.returncode != 0:
        # 提取错误特征
        low = (so + se).lower()
        if '401' in low or '403' in low:
            return False, '', dt, 'auth_failed'
        if '429' in low or 'quota' in low:
            return False, '', dt, 'quota'
        if '404' in low or 'not found' in low:
            return False, '', dt, 'no_model'
        return False, '', dt, se[:100] or ('exit=%d' % p.returncode)

    return True, so, dt, ''


def probe_model(provider, model_id, base=None, key=None, timeout=180,
                skip_heavy=True):
    """对一个模型跑全套探针。返回报告 dict。

    skip_heavy=True 时，T1 错的（明显不可用）就不跑后面的了，省时间和钱。
    """
    # ⚠ 自定义模型必须带 baseURL，否则 llm_chat 会报「未知 provider，且没有 --base」，
    #   然后 5 个题全挂、被判「不可用」—— 其实是配置没传对，不是模型不行。
    #   这个坑实测踩过：gatetest/deepseek-chat 明明能用，被判 0/5。
    if not base:
        try:
            import orch_models as _om
            _args = _om.get_call_args(provider, model_id)
            if _args and _args.get('base'):
                base = _args['base']
        except Exception:
            pass

    tier_guess, tier_why = guess_tier(model_id)

    results = []
    total_seconds = 0.0

    for pr in PROBES:
        ok, out, dt, err = _call(provider, model_id, pr['prompt'],
                                 base=base, key=key, timeout=timeout)
        total_seconds += dt
        passed = bool(ok and pr['check'](out))
        results.append({
            'id': pr['id'],
            'name': pr['name'],
            'ok': ok,
            'passed': passed,
            'seconds': dt,
            'output_len': len(out),
            'output_head': out[:120],
            'error': err,
        })
        # T1 就挂了的，后面不用测了
        if pr['id'] == 'T1' and skip_heavy and not passed:
            break

    # ---------- 分类 ----------
    by_id = {r['id']: r for r in results}
    t1 = by_id.get('T1', {}).get('passed')
    t2 = by_id.get('T2', {}).get('passed')
    t3 = by_id.get('T3', {}).get('passed')
    t4 = by_id.get('T4', {}).get('passed')
    t5 = by_id.get('T5', {}).get('passed')

    # 有没有硬错误（auth/quota/no_model）
    hard_err = next((r['error'] for r in results
                     if r['error'] in ('auth_failed', 'quota', 'no_model')), None)

    if hard_err:
        position = 'unusable'
        position_why = {
            'auth_failed': 'key 无效或没权限',
            'quota': '没额度（限流）',
            'no_model': '模型名不对',
        }[hard_err]
    elif t1 is False:
        position = 'broken'
        position_why = '基础正确性就没过（T1 答错了）'
    elif t1 and t2 and t3 and t5:
        position = 'expert'
        position_why = '算术对 + 能找错 + 守规矩 + 长输出干净 → 能直接用来判断'
    elif t1 and t2 and t3 and not t5:
        position = 'expert_dirty'
        position_why = ('算术对 + 能找错 + 守规矩，但长输出不干净'
                        '（思考过程漏进正文或中文占比不够）→ 短问答能用，长文要人工筛')
    elif t1 and t2 and not t3:
        position = 'expert_loose'
        position_why = '算术对 + 能找错，但不守格式约束 → 适合开放式判断，不适合严格输出'
    elif t1 and not t2 and t3:
        position = 'worker'
        position_why = '算术对 + 守规矩，但找不出代码错 → 适合按规格执行，别让它出主意'
    elif t1 and not t2 and not t3:
        position = 'weak'
        position_why = '只会基础，不守格式 → 只适合最机械的活'
    else:
        position = 'unknown'
        position_why = '探针没跑完'

    # ---------- 自动生成说明 ----------
    n_pass = sum(1 for r in results if r['passed'])
    avg_s = round(total_seconds / max(1, len(results)), 1)
    avg_len = round(sum(r['output_len'] for r in results) / max(1, len(results)))

    strengths = []
    weaknesses = []
    if t1:
        strengths.append('基础正确性 OK')
    else:
        weaknesses.append('基础算术会错')
    if t2:
        strengths.append('能指出代码 bug')
    else:
        weaknesses.append('找不出代码 bug')
    if t3:
        strengths.append('守格式约束')
    else:
        weaknesses.append('不守格式约束（要求「只输出 N 个字」做不到）')
    if t5:
        strengths.append('长输出干净（中文连贯、无英文思考泄漏）')
    else:
        weaknesses.append('长输出不干净（思考可能漏进正文，或中文占比不够）')
    if t4:
        strengths.append('能中文对话')
        if avg_len > 600:
            weaknesses.append('话多（平均 %d 字）' % avg_len)
    else:
        weaknesses.append('中文表达弱')
    if avg_s > 60:
        weaknesses.append('慢（平均 %.0f 秒/题）' % avg_s)

    use_for_map = {
        'expert': '判断、评审、挑错、方案设计',
        'expert_dirty': '短问答和判断可以；长文输出要人工筛（思考会漏进正文）',
        'expert_loose': '开放式判断（别指望它守严格格式）',
        'worker': '按规格执行、批量整理、格式转换',
        'weak': '最机械的活（分类、抽取）',
        'broken': '不建议使用',
        'unusable': '现在用不了，先修 key/额度',
        'unknown': '待测',
    }

    return {
        'provider': provider,
        'model': model_id,
        'tier_guess': tier_guess,
        'tier_why': tier_why,
        'position': position,
        'position_why': position_why,
        'use_for': use_for_map.get(position, ''),
        'strengths': strengths,
        'weaknesses': weaknesses,
        'probes': results,
        'passed': n_pass,
        'total_probes': len(PROBES),
        'avg_seconds': avg_s,
        'avg_output_len': avg_len,
        'probed_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
    }


POSITION_LABEL = {
    'expert': '专家层',
    'expert_dirty': '专家层（输出脏）',
    'expert_loose': '专家层（宽松）',
    'worker': '办事层',
    'weak': '只能做机械活',
    'broken': '不可用（答错基础题）',
    'unusable': '配置有问题',
    'unknown': '待测',
}


def format_report(rep, verbose=True):
    """把报告排成给人看的样子。"""
    lines = []
    lines.append('  %s / %s' % (rep['provider'], rep['model']))
    lines.append('    档位（名字猜）: %s —— %s' % (rep['tier_guess'], rep['tier_why']))
    lines.append('    位置（实测）  : 【%s】%s' % (
        POSITION_LABEL.get(rep['position'], rep['position']), rep['position_why']))
    lines.append('    用途          : %s' % rep['use_for'])
    if rep['strengths']:
        lines.append('    擅长          : %s' % '、'.join(rep['strengths']))
    if rep['weaknesses']:
        lines.append('    不适合        : %s' % '、'.join(rep['weaknesses']))
    lines.append('    实测          : %d/%d 通过 · 平均 %.1f 秒/题 · 平均 %d 字' % (
        rep['passed'], rep['total_probes'], rep['avg_seconds'], rep['avg_output_len']))
    if verbose:
        lines.append('    ── 逐题 ──')
        for r in rep['probes']:
            mark = '✓' if r['passed'] else ('·' if r['ok'] else '✗')
            lines.append('      %s %s %-10s %5.1fs  %s' % (
                mark, r['id'], r['name'], r['seconds'],
                (r['output_head'][:50] if r['ok'] else r['error'][:50])))
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# ③ 归档：把探针结果写进注册表
# ---------------------------------------------------------------------------
def auto_comment(rep):
    """用探针数据机械生成一段评论。不经过 AI。

    要求（定下的判据）：一个没参与过的会话，读完能决定「这次该不该用它」。
    所以必须带：位置 + 为什么是这个位置 + 什么情况用/别用 + 实测数字。
    """
    pos = rep.get('position')
    label = POSITION_LABEL.get(pos, pos or '待测')
    passed = rep.get('passed', 0)
    total = rep.get('total_probes', 0)
    avg_s = rep.get('avg_seconds', 0)
    avg_len = rep.get('avg_output_len', 0)
    by = {x['id']: x for x in (rep.get('probes') or [])}

    name = rep.get('model', '')
    prov = rep.get('provider', '')

    lines = []

    # ① 一句话结论
    if pos == 'unusable':
        lines.append('%s / %s：现在用不了——%s。' % (prov, name, rep.get('position_why', '')))
    elif pos == 'broken':
        lines.append('%s / %s：基础正确性就没过（探针 %d/%d），别用。' % (
            prov, name, passed, total))
    elif pos == 'expert':
        lines.append('%s / %s：探针 %d/%d 全过，可以当专家层用（判断、评审、挑错）。' % (
            prov, name, passed, total))
    elif pos == 'expert_dirty':
        lines.append('%s / %s：探针 %d/%d。短问答和判断没问题，但长输出要人工筛一道。' % (
            prov, name, passed, total))
    elif pos == 'worker':
        lines.append('%s / %s：探针 %d/%d。适合按规格执行（批量整理、格式转换），别指望它出主意。' % (
            prov, name, passed, total))
    elif pos == 'weak':
        lines.append('%s / %s：探针 %d/%d。只能做最机械的活（分类、抽取）。' % (
            prov, name, passed, total))
    else:
        lines.append('%s / %s：探针 %d/%d，位置待定。' % (prov, name, passed, total))

    # ② 逐项说清哪些过哪些不过
    checks = []
    for pid, tname, okword, failword in [
        ('T1', '基础正确性', '算术对', '算术答错'),
        ('T2', '代码找错', '能指出代码 bug', '找不出代码 bug'),
        ('T3', '指令遵循', '守格式约束', '不守格式约束'),
        ('T4', '中文表达', '能中文对话', '中文表达弱'),
        ('T5', '长输出', '长输出干净', '长输出不干净（思考会漏进正文）'),
    ]:
        x = by.get(pid)
        if x is None:
            continue
        checks.append(okword if x.get('passed') else failword)

    if checks:
        lines.append('实测：%s。' % '、'.join(checks))

    # ③ 速度/长度提示（这些影响怎么用它）
    perf = []
    if avg_s:
        if avg_s >= 60:
            perf.append('每道题平均 %.0f 秒，很慢——给它留足超时。' % avg_s)
        elif avg_s <= 3:
            perf.append('很快（%.1f 秒/题），适合大量调用。' % avg_s)
        else:
            perf.append('响应 %.1f 秒/题。' % avg_s)
    if avg_len >= 600:
        perf.append('话多（平均 %d 字），输出要截。' % avg_len)
    if perf:
        lines.append(''.join(perf))

    # ④ 硬错误信息（key/额度/连不上）
    for x in (rep.get('probes') or []):
        err = x.get('error') or ''
        if err in ('auth_failed', 'quota', 'no_model', 'unreachable'):
            why = {'auth_failed': 'key 无效或没权限',
                   'quota': '没限流/没额度（HTTP 429）',
                   'no_model': '模型名不对（HTTP 404）',
                   'unreachable': '连不上（网络或地址问题）'}.get(err, err)
            lines.append('错误：%s。' % why)
            break

    lines.append('（这条评论是按探针数据自动生成的，测于 %s）' % (
        rep.get('probed_at', '')[:16].replace('T', ' ')))

    return ' '.join(lines)


def archive(rep, is_builtin=True):
    """把探针结果归档到注册表（自动填用途/擅长/不适合）。"""
    import orch_models as om
    comment = auto_comment(rep)      # 机械生成，不经过 AI

    if is_builtin:
        ok, msg = om.note_builtin_model(
            rep['provider'], rep['model'],
            name=rep['model'],
            use_for=rep['use_for'],
            strengths=rep['strengths'],
            weaknesses=rep['weaknesses'],
        )
        if ok:
            # 补上位置和评论
            ok2, msg2 = om.set_review(
                rep['provider'], rep['model'],
                position=rep['position'], comment=comment)
            if ok2:
                msg += ' · 已自动写评论'
    else:
        # 自定义模型：更新已有条目
        d = om._read_store()
        found = False
        for item in d.get('custom', []):
            if item.get('id') != rep['provider']:
                continue
            for m in (item.get('models') or []):
                if m.get('id') != rep['model']:
                    continue
                m['useFor'] = rep['use_for']
                m['strengths'] = rep['strengths']
                m['weaknesses'] = rep['weaknesses']
                m['position'] = rep['position']
                m['reviewerComment'] = comment       # 自动生成的评论
                m['needsReview'] = False
                m['reviewedAt'] = rep.get('probed_at')
                m['probe'] = {
                    'passed': rep['passed'], 'total': rep['total_probes'],
                    'avg_seconds': rep['avg_seconds'], 'at': rep['probed_at'],
                }
                found = True
        if found:
            om._write_store(d)
            ok, msg = True, '已归档到自定义模型 %s / %s' % (rep['provider'], rep['model'])
        else:
            ok, msg = False, '注册表里没有 %s / %s' % (rep['provider'], rep['model'])

    # 顺便记进能力表（给 orch_route 用）
    try:
        _here = os.path.dirname(os.path.abspath(__file__))
        # 优先写 .local.json（本地真实数据，.gitignore 排除）；没有就用公开的空框架
        cap_path = os.path.join(_here, 'model_capabilities.local.json')
        if not os.path.exists(cap_path):
            cap_path = os.path.join(_here, 'model_capabilities.json')
        if os.path.exists(cap_path):
            cap = json.loads(io.open(cap_path, encoding='utf-8').read())
            name = rep['model']
            if name not in cap.get('models', {}):
                cap.setdefault('models', {})[name] = {
                    'provider': rep['provider'],
                    'layer': POSITION_LABEL.get(rep['position'], '待测'),
                    'available': rep['position'] not in ('unusable', 'broken'),
                    'strengths': rep['strengths'],
                    'weaknesses': rep['weaknesses'],
                    'evidence': {
                        'probe': 'T1-T4 探针 %d/%d，平均 %.1fs' % (
                            rep['passed'], rep['total_probes'], rep['avg_seconds']),
                        'measured_at': rep['probed_at'][:10],
                    },
                }
                cap['version'] = cap.get('version', 1) + 1
                io.open(cap_path, 'w', encoding='utf-8').write(
                    json.dumps(cap, ensure_ascii=False, indent=2))
                msg += '（能力表也更新了）'
    except Exception as e:
        msg += '（能力表没更新: %s）' % str(e)[:60]

    return ok, msg


if __name__ == '__main__':
    import argparse
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    ap = argparse.ArgumentParser(description='模型探针：测 + 自动归档')
    ap.add_argument('--provider', required=True)
    ap.add_argument('--model', required=True)
    ap.add_argument('--base', default=None)
    ap.add_argument('--key', default=None)
    ap.add_argument('--timeout', type=int, default=180)
    ap.add_argument('--archive', action='store_true', help='测完写进注册表')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()

    rep = probe_model(a.provider, a.model, base=a.base, key=a.key,
                      timeout=a.timeout)
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print('=' * 74)
        print(' 模型探针')
        print('=' * 74)
        print(format_report(rep))
        print('=' * 74)

    if a.archive:
        ok, msg = archive(rep)
        print('\n  归档:', '✓' if ok else '✗', msg)
