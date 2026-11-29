# -*- coding: utf-8 -*-
"""orch_gate.py —— 评审员（门卫）

设计来源：项目负责人 2026-11-27 的原话
> 「靠流程来让 AI 知道要干什么事情，而不是全部都机械地来做。
>   评审员本来每次都是一个新的对话。
>   他在干这件事情之前，他就有提示词告诉他他要干的事情是什么。」

所以这个脚本做的事只有一件：
  **起一个新会话，把 GATEKEEPER-PROMPT.md 作为 system prompt 交给它，
    再把产物和「它该干什么」一起给它，收回结论。**

它自己不判断任何东西 —— 判断是那个新会话里的事。
它的价值在于「每次都保证那个会话一上来就知道自己是评审员」。

用法：
  python orch_gate.py --artifact <文件> --purpose "这段代码该干什么" \
      [--model your-strong-model] [--json]

返回码：
  0  通过
  1  不通过
  2  判断不了
  3  评审员自己出错（不是产物的问题）
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import time

from orch_env import build_env
HERE = os.path.dirname(os.path.abspath(__file__))
try:
    import orch_config as _cfg
except Exception:
    _cfg = None

PROMPT_FILE = (_cfg.path('gatekeeper_prompt') if _cfg else None) \
    or os.path.join(HERE, 'GATEKEEPER-PROMPT.md')

try:
    import orch_config as _cfg2
    HOME = os.path.expanduser('~')
    DSH_HOME = _cfg2.DSH_HOME
    LLM = _cfg2.LLM_CHAT
except Exception:
    HOME = os.path.expanduser('~')
    DSH_HOME = os.environ.get('DSH_HOME') or os.path.join(HOME, '.dsh')
    LLM = os.path.join(DSH_HOME, 'tools', 'llm_chat.py')

# 评审员**不是固定模型**，是「槽位」里坐着的人。
# 换人改 ~/.dsh/orch-slots.json，不改代码（项目负责人 2026-11-27 的要求）。
def _slot_model():
    # 岗位槽位：改 ~/.dsh/orch-config.json，不改代码
    try:
        import orch_config as _c
        m = _c.slot('gatekeeper')
        if m:
            return m
    except Exception:
        pass
    try:
        import orch_slots
        m = orch_slots.get_model('gatekeeper')
        if m:
            return m
    except Exception:
        pass
    # 最后兜底：不再返回假模型名（2026-11-28 评审指出）
    #
    # 原来 return 'your-model' —— 用户会看到一个「模型不存在」的错，
    # 然后去查模型名，而真正的问题是「槽位是空的」。
    # 两种错的解法完全不同，不能混。
    return _cfg.require_slot('gatekeeper')


def _slot_fallback():
    try:
        import orch_config as _c
        return _c.slot_fallback('gatekeeper')
    except Exception:
        pass
    try:
        import orch_slots
        return orch_slots.get_fallback('gatekeeper')
    except Exception:
        return 'your-strong-model'


# ⚠ 不要在模块级求值（2026-11-28 修）：
#   _slot_model() 在槽位没配时会抛 SlotNotConfigured，
#   模块级求值 → import 就崩 → --help 也崩 → CI 红。
#   改成懒加载：用的时候再取。
def _default_gatekeeper():
    """取 gatekeeper 槽位的模型（懒加载，槽位没配会抛）。"""
    return _slot_model()


# 兼容老代码：需要「默认评审员」的地方改成调 _default_gatekeeper()
# （下面三处已经改了）


def _safe_slot_model():
    """取 gatekeeper 槽位；没配就返回 None（不抛）。

    为什么要有这个：--help 和 cheap 判断不该因为「槽位没配」而崩。
    """
    try:
        return _slot_model()
    except Exception:
        return None




import hashlib

CACHE_FILE = os.path.join(DSH_HOME, 'orch-gate-cache.json')


def _artifact_hash(text, purpose, model):
    """同一个产物 + 同一个目的 + 同一个评审员 = 同一个 key。

    为什么要带 purpose：同一段代码，用途不同判断标准不同
    （比如「找最大值」和「演示 bug」）。
    为什么要带 model：不同评审员的判断可能不一样，不能混。
    """
    h = hashlib.sha256()
    h.update(text.encode('utf-8', 'replace'))
    h.update(b'\x00')
    h.update((purpose or '').encode('utf-8', 'replace'))
    h.update(b'\x00')
    h.update((model or '').encode('utf-8', 'replace'))
    return h.hexdigest()[:16]


def _load_cache():
    if not os.path.exists(CACHE_FILE):
        return {}
    try:
        return json.loads(io.open(CACHE_FILE, encoding='utf-8').read())
    except Exception:
        return {}


def _save_cache(c):
    try:
        tmp = CACHE_FILE + '.tmp'
        with io.open(tmp, 'w', encoding='utf-8') as f:
            json.dump(c, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CACHE_FILE)
    except Exception:
        pass


def cache_get(text, purpose, model):
    k = _artifact_hash(text, purpose, model)
    c = _load_cache()
    e = c.get(k)
    if not e:
        return None
    # 缓存有效期 7 天（评审标准会变，不能永久用）
    age = time.time() - e.get('at', 0)
    if age > 7 * 86400:
        return None
    return e


def cache_put(text, purpose, model, verdict, reason, reply):
    k = _artifact_hash(text, purpose, model)
    c = _load_cache()
    c[k] = {
        'verdict': verdict,
        'reason': reason,
        'full_reply': reply,
        'at': time.time(),
        'purpose': (purpose or '')[:80],
        'model': model,
    }
    # 只留最近 200 条，防止文件无限长
    if len(c) > 200:
        items = sorted(c.items(), key=lambda kv: kv[1].get('at', 0), reverse=True)[:200]
        c = dict(items)
    _save_cache(c)


def load_prompt():
    if not os.path.exists(PROMPT_FILE):
        raise SystemExit('找不到岗位提示词：%s' % PROMPT_FILE)
    return io.open(PROMPT_FILE, encoding='utf-8').read()


# ★ 2026-11-29（第 2 步：评审证据按需读取）
#
#   实测：评审员中位 35.5K token、P90 134.8K、最大 195.6K。
#   原因就是下面这个函数把产物**整份**塞进 prompt：
#     · 单文件最多 400K 字符
#     · 目录最多 40 个文件 × 每个 60K = 最多 2.4M 字符
#
#   SOL 的判断：「评审证据按需读取，降低重复阅读。」
#   但评审员**没有工具**（只拿到文本），所以「按需」只能是：
#     · 产物小（< 预算）→ 给全文，保持评审质量
#     · 产物大（> 预算）→ 给**文件清单 + 每个文件的开头**，
#       让人（或下一次调用）明确要哪几个
#
#   ★ 为什么不做「先摘要再要全文」的两轮：
#     那要 2 次调用 = 1 次 8K + 1 次 35.5K，**比现在更贵**。
#     除非大部分评审不需要看全文 —— 那就需要真实数据支撑，不能猜。
ARTIFACT_BUDGET = int(os.environ.get('ORCH_GATE_ARTIFACT_CHARS') or 200_000)


def _summarize_dir(path, budget):
    """目录超预算时：给文件清单 + 每个文件的开头 N 行。

    ★ 保留「能让人判断该看哪个」的信息：
      文件路径、大小、前几行（通常是 import / 定义 / 头部注释）。
    """
    entries = []
    total = 0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs
                   if d not in ('node_modules', '.git', '__pycache__')]
        for f in sorted(files):
            fp = os.path.join(root, f)
            rel = os.path.relpath(fp, path)
            try:
                sz = os.path.getsize(fp)
            except OSError:
                continue
            entries.append((rel, fp, sz))
            total += sz
            if len(entries) >= 200:
                break
        if len(entries) >= 200:
            break

    parts = ['（产物太大：%d 个文件共 %d 字符，超过预算 %d —— '
             '下面是文件清单 + 每个文件的开头）'
             % (len(entries), total, budget), '']
    for rel, fp, sz in entries:
        head = ''
        try:
            with io.open(fp, encoding='utf-8', errors='replace') as fh:
                head = fh.read(300)
        except Exception:
            head = '（读不了）'
        parts.append('=== %s === （%d 字节）' % (rel, sz))
        if head.strip():
            parts.append(head.rstrip()[:300])
        parts.append('')
    parts.append('…（要看哪个文件的全文，请明确指定路径）')
    return '\n'.join(parts)


def read_artifact(path):
    """读产物。文件或目录都行。

    ★ 2026-11-29 加预算：超过 ARTIFACT_BUDGET 字符就不给全文，改给清单+摘要。
      这样评审员单次上下文从「最多 2.4M 字符」压到「最多 200K 字符」
      （≈ 70K token），P90 从 134.8K 降下来。
    """
    _budget = ARTIFACT_BUDGET
    if os.path.isfile(path):
        try:
            sz = os.path.getsize(path)
            if sz > 400_000:
                return io.open(path, encoding='utf-8', errors='replace').read(400_000) \
                    + '\n\n…（文件太大，只给了前 400 KB）'
            return io.open(path, encoding='utf-8', errors='replace').read()
        except Exception as e:
            raise SystemExit('读不了 %s：%s' % (path, e))
    if os.path.isdir(path):
        # ★ 先估总量：超过预算就直接给清单+摘要，不读全文
        _est = 0
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs
                       if d not in ('node_modules', '.git', '__pycache__')]
            for f in files:
                try:
                    _est += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
            if _est > _budget:
                break
        if _est > _budget:
            return _summarize_dir(path, _budget)

        parts = []
        n = 0
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if d not in ('node_modules', '.git', '__pycache__')]
            for f in files:
                if n >= 40:
                    parts.append('\n…（文件太多，只列了前 40 个）')
                    break
                fp = os.path.join(root, f)
                rel = os.path.relpath(fp, path)
                try:
                    if os.path.getsize(fp) > 60_000:
                        parts.append('=== %s === （%d 字节，太大跳过）' % (rel, os.path.getsize(fp)))
                        continue
                    txt = io.open(fp, encoding='utf-8', errors='replace').read()
                    parts.append('=== %s ===\n%s' % (rel, txt))
                    n += 1
                except Exception:
                    continue
            if n >= 40:
                break
        return '\n\n'.join(parts)
    raise SystemExit('产物不存在：%s' % path)


def parse_verdict(text):
    """从评审员的回复里抽结论。返回 (verdict, reason)。

    verdict: 'pass' / 'fail' / 'unsure'
    """
    if not text:
        return 'unsure', '评审员没给回复'
    head = text[:600]

    # 优先看「结论：xxx」这一行
    m = re.search(r'结论\s*[:：]\s*([^\n]{0,60})', head)
    if m:
        s = m.group(1)
        if any(k in s for k in ('通过', 'pass', 'OK', 'ok')):
            if any(k in s for k in ('不通过', '未通过')):
                return 'fail', s.strip()
            return 'pass', s.strip()
        if any(k in s for k in ('不通过', '未通过', 'fail', '拒绝')):
            return 'fail', s.strip()
        if any(k in s for k in ('判断不了', 'unsure', '无法判断')):
            return 'unsure', s.strip()

    # 兜底：全文找词
    if '不通过' in head or '未通过' in head:
        return 'fail', '（从正文推断：不通过）'
    if '通过' in head:
        return 'pass', '（从正文推断：通过）'
    if '判断不了' in head:
        return 'unsure', '（从正文推断：判断不了）'
    return 'unsure', '评审员没说清结论'


def call_gatekeeper(artifact_text, purpose, model=None,
                    timeout=600, extra_context=''):
    """起一个新会话当评审员。返回 (ok, text, err, seconds)。"""
    prompt = load_prompt()

    user_msg = []
    user_msg.append('## 要评审的产物\n')
    user_msg.append('```\n' + artifact_text + '\n```\n')
    user_msg.append('## 它该干什么\n')
    user_msg.append(purpose or '（项目负责人没说明它该干什么 —— 如果缺这个我没法判断，请说明）')
    if extra_context:
        user_msg.append('\n## 额外背景\n' + extra_context)

    # 用 llm_chat 起一个独立会话（system = 岗位提示词）
    tmpf = os.path.join(DSH_HOME, '_orch-gate-msg.json')
    io.open(tmpf, 'w', encoding='utf-8').write(json.dumps(
        [{'role': 'user', 'content': '\n'.join(user_msg)}], ensure_ascii=False))

    # 拆 model
    if ':' in model:
        prov, mdl = model.split(':', 1)
    else:
        import sys as _s
        _s.path.insert(0, HERE)
        import orch_agent
        prov, mdl = orch_agent.split_model(model)

    argv = [
        sys.executable, '-u', LLM,
        '--provider', prov, '--model', mdl,
        '--system', prompt,
        '--messages-file', tmpf,
        '--max-tokens', '2000',
        '--timeout', str(max(60, timeout - 15)),
    ]
    # 自定义模型要 base
    try:
        import orch_models
        args = orch_models.get_call_args(prov, mdl)
        if args and args.get('base'):
            argv += ['--base', args['base']]
    except Exception:
        pass
    if 'fable' in (prov + mdl).lower():
        argv += ['--temperature', '1']
    argv += ['--role', 'gatekeeper']

    # 2026-11-28 改：和 orch_env.build_env 统一（原来这是第 9/10/11 份复制）
    # need_path=False —— 这几处只调 llm_chat.py，不需要编译器目录
    env = build_env(need_path=False)

    t0 = time.time()
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, '', '超时 %d 秒' % timeout, time.time() - t0
    except Exception as e:
        return False, '', str(e)[:150], time.time() - t0

    so = (p.stdout or b'').decode('utf-8', 'replace').strip()
    se = (p.stderr or b'').decode('utf-8', 'replace').strip()
    dt = time.time() - t0
    try:
        os.unlink(tmpf)
    except Exception:
        pass

    if p.returncode != 0:
        return False, '', (se or so)[:300] or ('exit=%d' % p.returncode), dt
    return True, so, '', dt


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    ap = argparse.ArgumentParser(description='评审员（门卫）—— 起一个新会话检查产物')
    ap.add_argument('--artifact', required=True, help='要评审的文件或目录')
    ap.add_argument('--purpose', required=True, help='这段产物该干什么（不知道就没法判）')
    ap.add_argument('--model', default=None, help='评审员模型（默认取 gatekeeper 槽位）')
    ap.add_argument('--context', default='', help='额外背景')
    ap.add_argument('--timeout', type=int, default=None,
                    help='超时秒数。默认 Opus 600 / cheap 120')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--no-cache', action='store_true', help='不吃缓存，强制重审')
    ap.add_argument('--cheap', action='store_true',
                    help='用便宜快的评审员（deepseek-chat），'
                         '日常筛用；重要产物还是用默认的 Opus')
    a = ap.parse_args()

    # --cheap 用便宜快的（2 秒级）；默认用 Opus（140 秒级，但判断更准）
    # ⚠ 必须判断「用户有没有显式给 --model」—— a.model 的默认值不是空，
    #   写成 `a.model = a.model or 'qwen-max'` 永远不生效（实测踩过）。
    # 没显式给 model → 取槽位（这里才可能抛 SlotNotConfigured）
    if a.model is None:
        a.model = _safe_slot_model()
        if a.model is None:
            _cfg.require_slot('gatekeeper')    # 抛，带清晰提示

    if a.cheap and (a.model is None or a.model == _safe_slot_model()):
        # 用「分诊」槽位里坐着的人（要快不要聪明）
        try:
            import orch_slots
            a.model = orch_slots.get_model('triage')
        except Exception:
            a.model = 'deepseek:deepseek-chat'

    if a.timeout is None:
        a.timeout = 120 if a.cheap else 600

    text = read_artifact(a.artifact)

    # 先查缓存：同一个产物 + 同一个目的 + 同一个评审员，7 天内不重复审
    if not a.no_cache:
        hit = cache_get(text, a.purpose, a.model)
        if hit:
            out = {
                'ok': True,
                'verdict': hit['verdict'],
                'reason': hit['reason'],
                'gatekeeper': a.model,
                'seconds': 0,
                'cached': True,
                'full_reply': hit.get('full_reply', ''),
            }
            if a.json:
                print(json.dumps(out, ensure_ascii=False))
            else:
                mark = {'pass': '✓ 通过', 'fail': '✗ 不通过',
                        'unsure': '? 判断不了'}[hit['verdict']]
                print('=' * 70)
                print(' 评审结论：%s（缓存，%s）' % (mark, a.model))
                print('=' * 70)
                print()
                print(hit.get('full_reply', hit.get('reason', '')))
            return 0 if hit['verdict'] == 'pass' else (
                2 if hit['verdict'] == 'unsure' else 1)

    ok, reply, err, dt = call_gatekeeper(text, a.purpose, a.model,
                                         a.timeout, a.context)

    # 评审员自己挂了 → 换 fallback 再试一次（不放弃，也不误判成产物有问题）
    if not ok:
        fb = _slot_fallback()
        if fb and fb != a.model:
            ok2, reply2, err2, dt2 = call_gatekeeper(
                text, a.purpose, fb, a.timeout, a.context)
            if ok2:
                reply, dt = reply2, dt + dt2
                ok = True
                a.model = fb + '（fallback）'

    if not ok:
        out = {
            'ok': False,
            'error': err,
            'seconds': round(dt, 1),
            'note': '评审员自己出错了 —— 这不是产物的问题，是门卫的问题',
        }
        if a.json:
            print(json.dumps(out, ensure_ascii=False))
        else:
            print('评审员出错：%s' % err)
            print('（这是门卫的问题，不是产物的问题）')
        return 3

    verdict, reason = parse_verdict(reply)
    cache_put(text, a.purpose, a.model, verdict, reason, reply)   # 存起来，下次秒回
    out = {
        'ok': True,
        'verdict': verdict,                 # pass / fail / unsure
        'reason': reason,
        'gatekeeper': a.model,
        'seconds': round(dt, 1),
        'full_reply': reply,
    }
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        mark = {'pass': '✓ 通过', 'fail': '✗ 不通过', 'unsure': '? 判断不了'}[verdict]
        print('=' * 70)
        print(' 评审结论：%s（%s，%.1f 秒）' % (mark, a.model, dt))
        print('=' * 70)
        print()
        print(reply)
    return 0 if verdict == 'pass' else (2 if verdict == 'unsure' else 1)


if __name__ == '__main__':
    sys.exit(main())
