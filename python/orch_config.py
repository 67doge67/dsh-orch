# -*- coding: utf-8 -*-
"""orch_config.py —— 全系统的配置与自动探测

制定这条的原因（2026-11-27）：
> 「我想的就是这里面所有的都是槽位，而不是固定的。
>   因为如果我们把它放到其他环境里面去，或者是其他人用的话，就会出问题。」

所以这个文件解决两件事：

【一】能自动探测的，就不要写死
  · orchestrator 目录    = 本文件所在目录（自己找）
  · Python 解释器        = sys.executable（正在跑的那个）
  · DSH_HOME            = 环境变量 DSH_HOME 或 ~/.dsh
  · 面板端口            = 配置里读，默认 8765，被占就自动 +1

【二】不能探测的，做成槽位
  · 谁当评审员   → slots.gatekeeper
  · 谁当分诊     → slots.triage
  · 谁当执行者   → slots.executor
  · 谁当侦察兵   → slots.scout
  · 评审员提示词 → paths.gatekeeper_prompt
  全部在 ~/.dsh/orch-config.json，换环境/换人只改这个文件

用法：
  import orch_config as cfg
  cfg.ORCH_DIR          插件目录（自动探测）
  cfg.PYTHON            python 解释器（自动探测）
  cfg.DSH_HOME          ~/.dsh
  cfg.port()            面板端口
  cfg.slot('gatekeeper')  谁当评审员
  cfg.path('gatekeeper_prompt')
"""
import io
import json
import os
import shutil
import sys
import time

# ---------------------------------------------------------------------------
# 一、能探测的：自动探测，不写死
# ---------------------------------------------------------------------------

# orchestrator 目录 = 本文件所在目录。别人 clone 到哪都行。
ORCH_DIR = os.path.dirname(os.path.abspath(__file__))

# Python 解释器 = 正在跑这个脚本的那个。不写死 python313。
PYTHON = sys.executable or shutil.which('python') or 'python'

# DSH_HOME
HOME = os.path.expanduser('~')
DSH_HOME = os.environ.get('DSH_HOME') or os.path.join(HOME, '.dsh')

# llm_chat.py（DSH 自带的那个）
LLM_CHAT = os.path.join(DSH_HOME, 'tools', 'llm_chat.py')

# ---------------------------------------------------------------------------
# 二、不能探测的：配置 + 槽位
# ---------------------------------------------------------------------------

CONFIG_FILE = os.path.join(DSH_HOME, 'orch-config.json')

# 默认配置。**这里出现的模型名只是默认值，不是绑定** ——
# 别人用的时候改成自己的模型就行，不用改代码。
DEFAULTS = {
    'version': 1,
    'panel': {'port': 8765, 'autoPort': True},
    # 岗位槽位：岗位固定，坐的人可换
    'slots': {
        # ⚠ 下面这些模型名是作者机器上的「别名」（走 modelflare 中转），
        #   在公开环境里不存在。换人不用改代码，改 orch-config.json 或跑面板即可。
        #   orch_setup.py 会检测哪些在你这里调不通。
        'gatekeeper': {
            # 按需：只有开 orch_gate / review 时才需要
'required': False,
            'model': '', 'fallback': '',
            'label': '评审员（判断产物对不对）',
            'note': '这个岗位要有判断力。建议用你能拿到的较强模型。'
                    '没配的话 orch_gate 会抛 SlotNotConfigured，'
                    '明确告诉你「这是槽位空的，不是模型不存在」。',
        },
        'triage': {
            # ⚠ 目前没有任何代码读这个槽位（2026-11-28 核实过）。
            #   填了也不会生效，留着是为了将来可能的用途。
            'unused': True,
            'model': '', 'fallback': '', 'label': '分诊（第一关：值不值得派）',
            'note': '只要快，不需要聪明。DeepSeek / GLM 这类就够。',
        },
        'executor': {
            # ★ 必填：orch_chain / orch_agent 派活都用它
'required': True,
            'model': '', 'fallback': '', 'label': '执行者（默认干活的人）',
            'note': '日常干活用它。想省钱选便宜的；真难题再临时指定强模型。',
        },
        # ---- 视觉专用槽位（2026-11-27 加）----
        #
        # 为什么单独设，不塞进 executor：
        #   · 看图的 token 计价和文本完全不同（一张图几百到几千 token）
        #   · 看视频要先抽帧，每帧都算，比图贵 1-2 个数量级
        #   · 很多模型根本不能看图（能不能看是硬条件，不是「不太行」）
        #   · 需求也不同：图问「这张里有什么」，视频问「这段发生了什么」
        #
        # 这两个槽位的用法：
        #   想省钱 → 坐本地视觉模型（qwen-vl 之类）
        #   要准确 → 换成 gemini / fable / opus
        #   换人只改配置/面板，不改代码
        'vision': {
            # ★ 必填：orch_vision 是默认 3 工具之一（不用看图可以留空）
'required': True,
            'model': '', 'fallback': '', 'label': '看图（单张图片识别）',
            'note': '能看图的模型才行。本地 ollama（qwen3-vl）省钱，云端 gemini / claude 更准。',
        },
        'video': {
            # 按需：只有 --video 时才需要
'required': False,
            'model': '', 'fallback': '', 'label': '看视频（抽帧后理解内容）',
            'note': '先抽帧再送模型。视频比图贵 1-2 个数量级，别无脑加帧。',
        },
        'scout': {
            # ⚠ 目前没有任何代码读这个槽位（2026-11-28 核实过）。
            #   填了也不会生效，留着是为了将来可能的用途。
            'unused': True,
            'model': '', 'fallback': '', 'label': '侦察兵（查资料、摸底）',
            'note': '要快要便宜，不需要聪明。',
        },
    },
    # 路径（相对 ORCH_DIR 的会拼上）
    'paths': {
        'gatekeeper_prompt': 'GATEKEEPER-PROMPT.md',
        'models_registry': None,       # None = DSH_HOME/orch-models.json
        'status_file': None,           # None = DSH_HOME/orch-status.json
        'gate_cache': None,            # None = DSH_HOME/orch-gate-cache.json
    },
    # 对话模式（要求：界面能切）
    #   fresh    = 每轮新开，只带「任务 + 目录状态 + 进度条」—— 省 token
    #   continue = 累积全部历史 —— 同一工作更连贯，但越跑越贵
    'defaults': {
        # contextMode 管的是「任务内部」的粒度：
        #   continue（默认）= 任务内累积历史，做同一件工作时连贯
        #   fresh          = 任务内每轮清空，只在完全无状态的活上用
        # 注意：**任务之间本来就是新会话** —— 每次 orch_deliver / orch_agent
        # 调用都是一个独立进程，天然不继承上一次的上下文。
        # 所以「做完一件工作就新开一个对话」是默认行为，不需要额外开关。
        'contextMode': 'continue',
    },
    # 超时（秒）—— 不同环境网络速度不一样，所以可配
    'timeouts': {'gate': 600, 'gate_cheap': 120, 'probe': 180,
                 'dispatch': 300, 'panel_api': 60},
}


def _deep_merge(base, over):
    """把 over 合进 base（不覆盖 base 里 over 没有的键）"""
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


_ensured = False


def load():
    """读配置。

    文件不存在时**自动写一份默认的** —— 这样用户第一次用就能看到一个
    真实存在、可以直接改的配置文件（README 里承诺了这一点）。

    只在文件不存在时写，绝不覆盖用户已有的修改。
    """
    global _ensured
    cfg = json.loads(json.dumps(DEFAULTS))      # 深拷贝

    if os.path.exists(CONFIG_FILE):
        try:
            disk = json.loads(io.open(CONFIG_FILE, encoding='utf-8').read())
            _deep_merge(cfg, disk)
        except Exception:
            pass
    elif not _ensured:
        # 第一次（本次进程内）：写一份默认配置给用户看/改
        # 用 _ensured 防止每次 load 都尝试写（文件写失败时会反复重试）
        _ensured = True
        try:
            save(cfg)
        except Exception as e:
            # 不静默吞：写失败说明目录不可写/权限/磁盘，
            # 用户按 README 去 ls 找不到文件时会以为是插件 bug。
            # 打到 stderr（不抛，插件用内置默认值照样能跑）。
            try:
                import sys as _sys
                _sys.stderr.write(
                    '[orch_config] 提示：没能生成 %s（%s）。'
                    '插件会用内置默认值继续。\n' % (CONFIG_FILE, e))
            except Exception:
                pass

    return cfg


def save(cfg):
    tmp = CONFIG_FILE + '.tmp'
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    with io.open(tmp, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, CONFIG_FILE)


def ensure_file():
    """显式确保配置文件存在（load() 现在也会做这件事，这个留着给外部调用）。"""
    if not os.path.exists(CONFIG_FILE):
        save(load())
    return CONFIG_FILE


# 槽位值可直接指定模型或引用其他槽位；最大深度和循环检测避免无限递归。
_MAX_SLOT_DEPTH = 8


def _slot_value(name, field, depth, seen):
    if depth > _MAX_SLOT_DEPTH or name in seen:
        return None
    seen = seen | {name}
    cfg = load()
    s = (cfg.get('slots') or {}).get(name)
    if s is None:
        s = DEFAULTS['slots'].get(name) or {}
    value = s.get(field)
    if not value:
        return None
    if isinstance(value, str) and value.startswith('@'):
        ref = value[1:]
        if ref == 'none' or not ref:
            return None
        return _slot_value(ref, field, depth + 1, seen)
    return value


def slot(name, _depth=0, _seen=None):
    """谁坐在这个岗位。返回 model 字符串（或 None）。

    支持直接模型、@other_slot 引用及 @@none 明确空位；循环或超过 8 层返回 None。
    """
    return _slot_value(name, 'model', _depth, _seen if _seen is not None else set())


class SlotNotConfigured(Exception):
    """槽位没配。跟「模型不存在」分开报 —— 这两个的解法完全不同。"""
    pass


def require_slot(name):
    """取槽位模型；没配就抛 SlotNotConfigured（而不是返回 None 让调用方兜底）。

    为什么要有这个（2026-11-28，评审指出 README 承诺了但代码没做）：

        README 写「没填会怎样：调工具时报『槽位是空的，请配置』」，
        但 slot() 只返回 None，调用方兜底成了 'your-model' ——
        用户会看到一个「模型不存在」的错，然后去查模型名，
        而真正的问题是「槽位是空的」。**两种错的解法完全不同，不能混。**

    用法：model = require_slot('gatekeeper')
    """
    m = slot(name)
    if not m:
        raise SlotNotConfigured(
            '槽位 %r 是空的 —— 还没配模型。\n'
            '  这不是「模型不存在」，是「你没告诉它用哪个」。\n'
            '  解法：\n'
            '    ① python orch_setup.py --fill   （按你有的 API key 自动填）\n'
            '    ② 或手改 ~/.dsh/orch-config.json 的 slots.%s.model\n'
            '    ③ 或在面板「岗位」页点着选' % (name, name))
    return m


def slot_fallback(name, _depth=0, _seen=None):
    """这个槽位的备胎。同样支持 @引用。"""
    return _slot_value(name, 'fallback', _depth, _seen if _seen is not None else set())


def slots():
    """列出所有槽位（配置里的 + DEFAULTS 里的，配置优先）。"""
    cfg = load()
    merged = {name: dict(d) for name, d in (DEFAULTS.get('slots') or {}).items()}
    for name, d in (cfg.get('slots') or {}).items():
        if isinstance(d, dict):
            merged[name] = {**(merged.get(name) or {}), **d}
        else:
            merged[name] = d
    out = {}
    for name, d in merged.items():
        if isinstance(d, dict):
            item = dict(d)
            item['resolved'] = slot(name)
            out[name] = item
    return out


def slot_names():
    """有哪些槽位（名字列表）。"""
    return sorted(slots().keys())


def check_slot_chain(name, value):
    """校验一个槽位值能不能用（防循环、防引用不存在的槽位）。返回 (ok, msg)。"""
    if not isinstance(value, str) or not value.startswith('@'):
        return True, ''
    ref = value[1:]
    if ref == 'none' or not ref:
        return True, ''
    if ref == name:
        return False, '不能引用自己（%s → %s）' % (name, value)
    chain = [name]
    cur = ref
    for _ in range(_MAX_SLOT_DEPTH):
        if cur in chain:
            return False, '循环引用：%s' % ' → '.join(chain + [cur])
        chain.append(cur)
        cfg = load()
        s = (cfg.get('slots') or {}).get(cur)
        if s is None:
            s = DEFAULTS['slots'].get(cur) or {}
        nxt = (s or {}).get('model')
        if not (isinstance(nxt, str) and nxt.startswith('@')):
            break
        cur = nxt[1:]
        if cur == 'none' or not cur:
            break
    return True, ''


def set_slot(name, model=None, fallback=None, label=None, note=None):
    """改一个槽位；支持设置 DEFAULTS 里没有的新槽位。"""
    for value in (model, fallback):
        if value is not None:
            ok, msg = check_slot_chain(name, value)
            if not ok:
                raise ValueError(msg)
    cfg = load()
    cfg.setdefault('slots', {})
    cur = cfg['slots'].get(name) or {}
    for key, value in (('model', model), ('fallback', fallback),
                       ('label', label), ('note', note)):
        if value is not None:
            cur[key] = value
    cur['updatedAt'] = time.strftime('%Y-%m-%dT%H:%M:%S')
    cfg['slots'][name] = cur
    save(cfg)
    return True, '%s 现在由 %s 担任' % (name, slot(name) or '（空）')


def remove_slot(name):
    """删一个槽位（配置里删掉；DEFAULTS 里有的会回落到默认）。"""
    cfg = load()
    if name in (cfg.get('slots') or {}):
        del cfg['slots'][name]
        save(cfg)
        return True, '已从配置删除 %s' % name
    return False, '配置里没有 %s（可能是 DEFAULTS 预置的）' % name


def path(name):
    """按名字拿路径。相对路径会拼上 ORCH_DIR。"""
    cfg = load()
    p = (cfg.get('paths') or {}).get(name) or DEFAULTS['paths'].get(name)
    if not p:
        return None
    return p if os.path.isabs(p) else os.path.join(ORCH_DIR, p)


def context_mode():
    """任务内部的对话粒度；任务之间本来就是新会话。"""
    m = (load().get('defaults') or {}).get('contextMode') or 'continue'
    return m if m in ('fresh', 'continue') else 'continue'


def set_context_mode(mode):
    if mode not in ('fresh', 'continue'):
        return False, '只能是 fresh 或 continue'
    cfg = load()
    cfg.setdefault('defaults', {})['contextMode'] = mode
    save(cfg)
    return True, '对话模式已改成 %s' % mode


def review_self():
    """自我迭代模式开关（orch_review 的 --self 默认值）。

    ★ 默认 **False**（关闭）—— 这是67doge67 2026-11-28 定的：
      「这个自我迭代模式默认是关闭的，而且注明是需要时才开启。」

    两种模式的区别：
      False（默认）  叫第二个模型当评审员，给 A 的是**另一个模型的判断**
      True（--self） 不叫评审员，给 A 的是**测试输出原文**（机器判定的事实）

    风险（开启前该知道）：测试输出写得不清楚时它会改错地方；
    没有第二视角，错了会一直错。省一次模型调用，但可能多跑几轮。
    """
    return bool((load().get('defaults') or {}).get('reviewSelf') or False)


def set_review_self(on):
    cfg = load()
    cfg.setdefault('defaults', {})['reviewSelf'] = bool(on)
    save(cfg)
    return True, '自我迭代模式已%s' % ('开启' if on else '关闭')


def timeout(name):
    cfg = load()
    return (cfg.get('timeouts') or {}).get(name) or DEFAULTS['timeouts'].get(name, 300)


def port():
    """面板端口。autoPort 打开时，被占就往上找。"""
    panel = load().get('panel') or {}
    p = int(panel.get('port') or 8765)
    return _find_free_port(p) if panel.get('autoPort', True) else p


def _find_free_port(start, tries=30):
    import socket
    for i in range(tries):
        pp = start + i
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(('127.0.0.1', pp))
                return pp
            except OSError:
                continue
    return start


def selftest():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print('=' * 76)
    print(' 配置自检（这些值都是自动探测/可配置的，不是写死的）')
    print('=' * 76)
    print()
    print('  【自动探测】')
    print('    ORCH_DIR   %s' % ORCH_DIR)
    print('    PYTHON     %s' % PYTHON)
    print('    DSH_HOME   %s' % DSH_HOME)
    print('    LLM_CHAT   %s （存在: %s）' % (LLM_CHAT, os.path.exists(LLM_CHAT)))
    print('    端口       %d' % port())
    print()
    print('  【槽位】')
    cfg = load()
    for name, s in (cfg.get('slots') or {}).items():
        print('    %-12s %-24s %s' % (name, s.get('model'), s.get('label', '')))
    print()
    print('  【路径】')
    for k in (cfg.get('paths') or {}):
        print('    %-20s %s' % (k, path(k)))
    print()
    print('  【超时】')
    for k, v in (cfg.get('timeouts') or {}).items():
        print('    %-14s %s 秒' % (k, v))
    print()
    print('  配置文件：%s （存在: %s）' % (CONFIG_FILE, os.path.exists(CONFIG_FILE)))
    print('=' * 76)


if __name__ == '__main__':
    selftest()
