"""orch_env.py —— 子进程统一环境（2026-11-28 从 8 个文件里抽出来）

## 为什么有这个文件

原来 `_env()` 在 8 个文件里各写一遍，而且**有 4 种写法**：

    写法 1（5 个文件：check_branch / check_coverage / check_impl /
            judge_discrimination / review_loop）
        e = os.environ.copy()
        PYTHONIOENCODING / PYTHONUTF8
        清代理
        —— 没有 PATH，子进程里跑不了 python / g++

    写法 2（orch_agent.py）
        同上 + _cxx_dirs() 加 PATH（有 PATH 检测，4 个兜底位置）← 最好

    写法 3（orch_deliver.py）
        env['PATH'] = CXX_BIN + os.pathsep + os.path.dirname(PY) + ...
        —— CXX_BIN 可能是 None！

    写法 4（run_many.py）
        同写法 2（复制粘贴的）

## 写法 3 是个真 bug（2026-11-28 验证）

    CXX_BIN = next((c for c in _CXX_CANDIDATES if c and os.path.isdir(c)), None)
    env['PATH'] = CXX_BIN + os.pathsep + ...      # ← CXX_BIN 是 None 时这里崩

    实测：
        这台机器 D:\\Tools\\w64devkit 存在 → CXX_BIN 有值 → 不崩
        换台机器（没装 w64devkit）→ CXX_BIN = None → TypeError 崩

    也就是说：orch_deliver.py 在**没装编译器的机器上，任何一次调用都会崩**，
    而且崩在 _env() 里，看起来像「环境有问题」而不是「代码有 bug」。

## 现在怎么用

    from orch_env import build_env

    env = build_env()              # 需要 PATH（要跑 python / g++）
    env = build_env(need_path=False)   # 只跑 python 脚本，不需要编译器目录

统一之后：
    · 只有一处实现，改一处就全改
    · CXX_BIN 为 None 的那个 bug 消失
    · 5 个「写法 1」的文件现在也有 PATH 了（原来子进程里跑不了 python）
"""

import os
import shutil

# 清掉这些：国内 provider 直连，代理会干扰
_PROXY_KEYS = ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
               'ALL_PROXY', 'all_proxy', 'NO_PROXY', 'no_proxy')

# 常见编译器位置（按顺序试，存在才用）
# 为什么写多个：不能写死开发机路径，别人机器上要有兜底
_CXX_CANDIDATES = (
    r'D:/Tools/w64devkit/w64devkit/bin',
    r'C:/Tools/w64devkit/w64devkit/bin',
    '/usr/local/bin',
    '/opt/homebrew/bin',
)


def cxx_dirs():
    """找编译器目录，加进子进程 PATH。

    优先级（2026-11-27 定的，这里原样保留）：
      ① 环境变量 ORCH_CXX_BIN（显式指定，最可靠）
      ② PATH 里已有 g++/gcc → 不需要额外加
      ③ 常见位置兜底（w64devkit 等，存在才用）
      ④ 都找不到 → 返回空列表，编译类任务会在验收阶段暴露失败

    ★ 返回**列表**而不是 None —— 调用方用 `+ dirs` 拼接时不会崩。
    """
    dirs = []

    env_bin = os.environ.get('ORCH_CXX_BIN')
    if env_bin and os.path.isdir(env_bin):
        dirs.append(env_bin)

    # PATH 里已经有就不用加
    if not (shutil.which('g++') or shutil.which('gcc')):
        for cand in _CXX_CANDIDATES:
            if os.path.isdir(cand):
                dirs.append(cand)
                break

    return dirs


def build_env(need_path=True, py_dir=None):
    """造一个给子进程用的环境。

    @param need_path  true（默认）= 把 python 和编译器目录加进 PATH，
                      这样子进程里 `python x.py` / `g++ x.cpp` 能跑
    @param py_dir     当前 python 解释器所在目录（不传则自动从 sys.executable 取）
    @return dict（可以直接传给 subprocess 的 env）

    ★ 每个调用都返回**新 dict**（不共享），避免一个调用改脏另一个。
    """
    e = os.environ.copy()
    e['PYTHONIOENCODING'] = 'utf-8'
    e['PYTHONUTF8'] = '1'

    for k in _PROXY_KEYS:
        e.pop(k, None)

    if need_path:
        if py_dir is None:
            import sys
            py_dir = os.path.dirname(sys.executable)
        parts = [py_dir] + cxx_dirs()
        cur = e.get('PATH', '')
        if cur:
            parts.append(cur)
        e['PATH'] = os.pathsep.join([p for p in parts if p])

    return e


# ===========================================================================
# 命令拆分（2026-11-28 从 orch_agent.py 和 run_many.py 抽出来）
#
# 为什么抽：这两个文件里 _SHELL_META / _needs_shell / _to_argv
# 是**完全相同**的三段代码（逐字符比过），改一处漏一处。
#
# 注意 run_command 本身没抽 —— 它依赖 audit_write（只有 orch_agent 有），
# 而且两边的审计方式不同。等审计统一了再说，不硬抽。
# ===========================================================================

# 出现这些字符就必须走 shell（shell 才认的语法）
_SHELL_META = set('|&;<>()$`\\\n*?[]{}#~!\'"')


def needs_shell(cmd):
    """命令里有没有 shell 才认的语法。"""
    return any(ch in _SHELL_META for ch in cmd)


def to_argv(cmd):
    """把命令拆成 argv。拆不开就返回 None（让调用方退回 shell）。"""
    try:
        import shlex
        # posix=False 在 Windows 上保留反斜杠（路径）
        argv = shlex.split(cmd, posix=(os.name != 'nt'))
        return argv if len(argv) >= 1 else None
    except Exception:
        return None


def run_command(cmd, cwd, env, timeout, on_shell=None, audit=None):
    """统一的命令执行入口（2026-11-28 从 orch_agent.py / run_many.py 合并）。

    返回 (returncode, stdout, stderr, used_shell)。
    used_shell=True 表示这条命令必须走 shell（有元字符或拆不开）。

    @param on_shell  回调，走 shell 时调用一次（老接口，保留兼容）
    @param audit     回调，audit(kind, payload) —— 可选。
                     orch_agent.py 传自己的 audit_write 进来，
                     run_many.py 暂时传 None（它没有审计机制）。
                     这样「要不要审计」由调用方决定，函数本体不用知道。

    ★ 关于 shell=True（README 里也写了）：
      走 shell 不是我们选的，是这几类命令用 shell=False 根本跑不了。
      能被 shlex 拆开的命令都走下面 shell=False 那条路。
      风险已知：shell=True 下 cmd 由 shell 解释，所以白名单只比第一个词不够。
      缓解：check_inline_code 拦 -c；audit 记完整命令；README 写清边界。
    """
    import subprocess

    def _note(reason):
        if audit:
            try:
                audit('run_cmd_uses_shell', {
                    'cmd': cmd, 'cwd': cwd, 'reason': reason,
                })
            except Exception:
                pass          # 审计失败不影响命令本身
        if on_shell:
            on_shell(cmd)

    if needs_shell(cmd):
        _note('metacharacters')
        p = subprocess.run(cmd, shell=True, capture_output=True,
                           cwd=cwd, env=env, timeout=timeout)
        return p.returncode, p.stdout or b'', p.stderr or b'', True

    argv = to_argv(cmd)
    if argv is None:
        _note('unparsable_argv')
        p = subprocess.run(cmd, shell=True, capture_output=True,
                           cwd=cwd, env=env, timeout=timeout)
        return p.returncode, p.stdout or b'', p.stderr or b'', True

    p = subprocess.run(argv, shell=False, capture_output=True,
                       cwd=cwd, env=env, timeout=timeout)
    return p.returncode, p.stdout or b'', p.stderr or b'', False


# ===========================================================================
# 解释器和 llm_chat 路径（2026-11-28 从 7 个文件里抽出来）
#
# 原来这 7 个文件各写一段 try/except：
#
#   A 型（4 个：check_branch / check_coverage / check_impl / judge_discrimination）
#       try:
#           import orch_config as _cfg
#           PY = _cfg.PYTHON
#       except Exception:
#           import sys as _sys
#           PY = _sys.executable
#
#   B 型（3 个：orch_agent / orch_deliver / review_loop）
#       同上 + LLM = _cfg.LLM_CHAT / 自己算 DSH_HOME
#
# 现在统一从这里拿。算法和 orch_config 一致：
#   PY       = sys.executable（本进程的解释器，最可靠）
#   LLM_CHAT = <DSH_HOME>/tools/llm_chat.py
# ===========================================================================

import sys as _sys

PY = _sys.executable or 'python'

try:
    import orch_config as _cfg
    PY = _cfg.PYTHON or PY
    LLM_CHAT = _cfg.LLM_CHAT
except Exception:
    # orch_config 不在（单独拷某个脚本出去跑的情况）→ 自己算
    _home = os.environ.get('DSH_HOME') or os.path.join(
        os.path.expanduser('~'), '.dsh')
    LLM_CHAT = os.path.join(_home, 'tools', 'llm_chat.py')


# ===========================================================================
# LLM 适配器的兜底（2026-11-28 加，sol 第 1 条）
#
# 问题：原来 LLM_CHAT 指向 <DSH_HOME>/tools/llm_chat.py —— 那是**用户自己准备的**
#       脚本，不随插件分发。装完插件、配好 key 之后，第一次跑会报
#       「llm_chat.py 不存在」，然后用户要去翻 README 找骨架、复制、改路径。
#
# 改法：用户的没有 → 用插件自带的 llm_chat_default.py（只 OpenAI 兼容）。
#       用户的**有** → 优先用用户的（他可以支持任何协议）。
#
# 项目负责人 2026-11-28 定的：「只带一个 openai 兼容接口。
# 因为我们本来就用的是 DSH 插件，又不是其他插件。」
#
# 查找顺序（明确写在这儿，别再猜）：
#   ① DSH_LLM_CHAT 环境变量（显式指定，最高优先）
#   ② <DSH_HOME>/tools/llm_chat.py（用户自己的）
#   ③ 本插件 python/llm_chat_default.py（自带的兜底）
# ===========================================================================

_explicit = os.environ.get('DSH_LLM_CHAT')
if _explicit and os.path.exists(_explicit):
    LLM_CHAT = _explicit
elif not os.path.exists(LLM_CHAT):
    _bundled = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'llm_chat_default.py')
    if os.path.exists(_bundled):
        LLM_CHAT = _bundled


# ===========================================================================
# 同目录模块导入 + UsageTracker（2026-11-28 从 orch_agent / review_loop 抽出来）
#
# 原来这两个文件各写一遍：
#     _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
#     try:
#         from usage_track import UsageTracker
#     except Exception:
#         UsageTracker = None
#
# 为什么放在这里就够：orch_env 是它们**都要 import** 的基础模块
# （拿 build_env / run_command / PY），所以它的 sys.path.insert
# 在它们 import 的那一刻就已经生效了，不用各自再插一次。
#
# ★ 这只是「顺带修好」，不是「靠副作用」。如果以后有脚本不 import orch_env，
#   它还是要自己插 sys.path —— 那时再说，不要为了消重复把依赖搞反。
# ===========================================================================

_sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from usage_track import UsageTracker
except Exception:                    # usage_track 不在 → 不记用量，但流程照跑
    UsageTracker = None


def resolve_module_file(module, cwd, ext='.py'):
    """把「模块名」或「相对路径」解析成 cwd 下的真实文件路径。

    2026-11-28 从 4 个文件里抽出来（check_branch / check_impl /
    check_coverage / judge_discrimination）。原来这四段几乎一字不差，
    而且**都带着同一个 bug**：

        name = module if module.endswith('.py') else module + '.py'
        rel = name.replace('.', os.sep) if os.sep not in name else name
                                              ↑ 这个 .replace 把 .py 的点也换了
        → 'add.py' 变成 'add\\py'（路径不存在）

    文件存在时，后面的兜底分支会把结果纠正回来，所以平时看不出来；
    只在「模块名写错 / 文件不存在」时报错会显示 "WD\\add\\py"，
    让人以为路径算错了，其实是模块名写错了。

    @param module 'add' / 'add.py' / 'project.utils' / 'project/utils' / 'pkg/sub/mod.py'
    @param cwd    根目录
    @param ext    后缀，默认 '.py'
    @return (path, tried)  path 是找到的绝对/相对路径；找不到时 path=None，
            tried 是试过的候选路径列表（给错误信息用）
    """
    name = module if module.endswith(ext) else module + ext

    if os.sep in name or '/' in name:
        # 已经是路径了，别动它
        rel = name
    else:
        # 模块名：先把后缀剥掉再换点号（★ 这是修 bug 的关键）
        rel = name[:-len(ext)].replace('.', os.sep) + ext

    p1 = os.path.join(cwd, rel)
    if os.path.exists(p1):
        return p1, [p1]

    # 兜底：有些写法是 project.utils 指 project/utils/utils.py 这种
    alt = name.replace(ext, '').replace('.', os.sep) + ext
    p2 = os.path.join(cwd, alt)
    tried = [p1, p2] if p2 != p1 else [p1]
    if os.path.exists(p2):
        return p2, tried

    return None, tried
