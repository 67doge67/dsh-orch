# -*- coding: utf-8 -*-
"""orch_verify.py —— 验收器的一切（2026-11-28 从 orch_deliver.py 拆出来）

## 为什么拆

orch_deliver.py 原来 1715 行，其中 **811 行（L408-1218）全部是验收器相关的**：
  · 验收命令解析（argv / 字符串 → 可执行）
  · 隔离检查（验收器是不是在 workdir 里 —— 被测模型能改它）
  · 验收器文件枚举 + 覆盖率警告
  · 跑前拍哈希快照 / 跑后复核（防篡改）
  · 超时 / 退出码 → 三态（verified_pass / verified_fail / unverified）
  · workdir 快照 + 差异 + 产物哈希
  · 「未验证时建议怎么做」

这些和「派活给模型」（run_attempt / main）是两件完全不同的事，
混在一个文件里改起来要来回翻 1000 行。

## 拆的约束（照评估会议）

  · 只搬代码不改行为
  · 三个外部入口保持可用（orch_chain.py 在用）：
        run_verify / snapshot_verifier / verify_with_tamper_check
    —— orch_deliver.py 里 re-export 了它们，所以 orch_chain 不用动
  · 拆前后跑 tests/tristate.py（它专门验三态边界，正好兜住这块）

## 依赖

只用 orch_env 的 build_env（统一子进程环境）+ 标准库。
不依赖 orch_deliver 里的任何东西 —— 常量都在本文件内定义。
"""

import hashlib
import io
import json
import os
import shlex
import subprocess
import time

from orch_env import build_env

# 本文件所在目录（原来在 orch_deliver.py 里叫 HERE，值一样）
HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.path.join(HERE, 'orch_agent.py')
AUDIT_LINE_PREFIX = '[AUDIT] '

def _runnable_cmd(verify_spec):
    """解析验收命令 → {'kind', 'argv'}。

    ★ 2026-11-28 修正 docstring（原来写错了）：
        旧：「argv 数组优先（shell=False），字符串兜底（shell=True）」
        错在最后那句 —— **字符串也是 shell=False**。

      实际的两种入口：
        · JSON 数组  '["python","x.py"]'  → json.loads → argv      （shell=False）
        · 普通字符串 'python x.py'        → shlex.split → argv     （shell=False）

      也就是说：**全程不经过 shell**，所以不存在
      「shell 启动成功但命令不存在 → 127/126」这种情况。
      程序不存在时 subprocess 直接抛 FileNotFoundError（已被上面处理成
      unverified / verifier_not_runnable）。

      为什么用 shlex 而不是 shell=True（安全性）：
        shell=True 下，用户写的 `python x.py && rm -rf /` 会真的执行
        后面的部分；shlex.split 之后它只是两个普通参数，不会被执行。
    """
    if verify_spec is None or (isinstance(verify_spec, str) and not verify_spec.strip()):
        return None, 'no_verify'
    s = verify_spec.strip()
    if s.startswith('['):
        try:
            arr = json.loads(s)
        except Exception:
            # 宽容兜底：不同 shell 对引号的处理不一样。
            # PowerShell 会把 ["python","x.py"] 里的双引号吃掉，变成 [python,x.py]，
            # 然后 json.loads 失败。用户没做错什么，是传参方式太难 —— 退化成按逗号分。
            inner = s
            if inner.startswith('['):
                inner = inner[1:]
            if inner.endswith(']'):
                inner = inner[:-1]
            arr = [x.strip().strip('"').strip("'") for x in inner.split(',') if x.strip()]
            if not arr:
                return None, 'bad_json: 解析不出命令（给了 %r）' % s[:60]
        if not isinstance(arr, list) or not arr or not all(isinstance(x, str) for x in arr):
            return None, 'bad_argv: 必须是字符串数组且非空'
        return {'kind': 'argv', 'argv': arr}, None
    # 字符串：用 shlex 拆（仍不经过 shell，更安全）
    try:
        # 用 posix=True：后面 subprocess 是 shell=False + argv 数组，
        # 引号该由 Python 剥掉。posix=False 会把引号留在字符串里
        # （`python -c "import x"` → ['python', '-c', '"import', 'x"']）
        arr = shlex.split(s, posix=True)
    except Exception as e:
        return None, 'bad_shell: %s' % str(e)[:80]
    if not arr:
        return None, 'no_verify'
    return {'kind': 'argv_from_string', 'argv': arr, 'raw': s}, None


def check_verify_isolation(verify_spec, workdir):
    """检查验收命令会不会被被测者篡改。

    为什么需要（Opus 在第六次评审里指出，我实测复现了）：
      验收脚本如果放在 workdir 里，被测模型可以把它改成「永远 exit 0」，
      然后拿到一个假的 verified_pass。
      实测：产物是错的 '41'，但 verify.py 被篡改后，系统判了 PASS。

    怎么判 —— **词法路径 + realpath 两个维度都查**：

      一开始我只用 abspath（纯词法），四家指出漏符号链接。
      我差点改成「只用 realpath」——那也是错的。实测发现：
      **Windows 上普通用户能建 junction（mklink /J），不需要管理员权限。**
      workdir 里放一个 junction 指向外面，模型就能通过它改外面的文件。
      这时 realpath 解析到外面、词法上在里面，只用 realpath 会判「安全」，是错的。

      所以：任一个维度显示「能碰到 workdir 内的文件」→ 危险。

    返回 (safe, warnings)。safe=False 表示发现风险。
    """
    warnings = []
    cmd, why = _runnable_cmd(verify_spec)
    if cmd is None:
        return True, []

    wd_abs = os.path.normcase(os.path.abspath(workdir))
    try:
        wd_real = os.path.normcase(os.path.realpath(workdir))
    except Exception:
        wd_real = wd_abs

    def _inside(path, root):
        """path 是否在 root 里面。无法判断时返回 None（UNC / 跨盘符）。"""
        try:
            return (os.path.normcase(os.path.commonpath([path, root]))
                    == os.path.normcase(root))
        except ValueError:
            return None

    for arg in cmd['argv']:
        if not arg or arg.startswith('-'):
            continue
        cand = None
        if os.path.isabs(arg):
            if os.path.exists(arg):
                cand = arg
        else:
            in_wd = os.path.join(workdir, arg)
            if os.path.exists(in_wd):
                cand = in_wd
        if cand is None:
            continue

        try:
            cand_abs = os.path.normcase(os.path.abspath(cand))
            cand_real = os.path.normcase(os.path.realpath(cand))
        except Exception:
            continue

        # 参数恰好就是 workdir 本身（或它的 realpath）—— 合法做法
        if cand_abs in (wd_abs, wd_real) or cand_real in (wd_abs, wd_real):
            continue

        in_lex = _inside(cand_abs, wd_abs)
        in_real = _inside(cand_real, wd_real)

        # 无法判断归属（UNC / 跨盘符）—— 保守当危险
        if in_lex is None and in_real is None:
            warnings.append(
                '验收命令引用了无法判断归属的文件：%s\n'
                '    → 可能是 UNC 路径或跨盘符。\n'
                '    → 无法确认被测模型能否改动它，按不安全处理。' % arg)
            continue

        if in_lex or in_real:
            if in_lex and in_real:
                why2 = '路径和实际文件都在 workdir 内'
            elif in_lex:
                why2 = ('路径看起来在 workdir 内，实际文件在外面（符号链接/junction）'
                        '—— 模型仍能通过这条路径碰到它')
            else:
                why2 = '路径看起来在 workdir 外，实际文件在 workdir 内（符号链接指回来了）'
            warnings.append(
                '验收命令引用了 workdir 内的文件：%s\n'
                '    → %s\n'
                '    → 被测模型可以修改它，从而伪造 verified_pass。\n'
                '    → 建议把验收脚本放在 workdir 外面，用参数传 workdir 路径。'
                % (arg, why2))
    return (len(warnings) == 0), warnings


# 解释器名单：argv[0] 是这些的时候不算「验收器文件」。
# 为什么：python.exe 本身不是验收逻辑，把它算进哈希会导致
#   · python 一更新，哈希就变，误报「验收器被篡改」
#   · 让「找不到脚本文件」的覆盖警告失效（files 不空就不报）
INTERPRETERS = {
    'python', 'python2', 'python3', 'py',
    'node', 'nodejs', 'deno', 'bun',
    'bash', 'sh', 'zsh', 'dash', 'fish',
    'powershell', 'pwsh', 'cmd',
    'perl', 'ruby', 'php', 'lua',
    'java', 'dotnet',
}


def _is_interpreter(path, workdir=None):
    """这个路径是不是「真的解释器」（不是冒充的验收器）。

    ⚠ 上一版只按文件名判断，四家一致指出这是真洞：
      模型把验收器命名成 `python.exe` 放在 workdir 里
      → 被当成解释器跳过 → 不进哈希快照 → 哈希保护失效
      → TOCTOU 防护也跟着失效（没有基准哈希可比）。

    现在要同时满足才跳过：
      ① 文件名像解释器（python / node / bash …）
      ② 它**不在 workdir 里** —— 解释器应当在系统路径或工具目录。
         workdir 里出现 python.exe，要么是模型放的，要么是便携版，
         两种都不该被当成「可信解释器」跳过。
    """
    base = os.path.basename(path).lower()
    if base.endswith('.exe'):
        base = base[:-4]

    name_ok = base in INTERPRETERS
    if not name_ok:
        for prefix in ('python', 'py', 'node'):
            tail = base[len(prefix):].replace('.', '')
            if base.startswith(prefix) and tail.isdigit():
                name_ok = True
                break
    if not name_ok:
        return False

    # ② 在 workdir 里的一律不算解释器
    if workdir:
        try:
            wd_nc = os.path.normcase(os.path.abspath(workdir))
            p_nc = os.path.normcase(os.path.abspath(
                path if os.path.isabs(path) else os.path.join(workdir, path)))
            if os.path.normcase(os.path.commonpath([p_nc, wd_nc])) == wd_nc:
                return False    # 在 workdir 里 → 当验收器，不跳过
        except ValueError:
            pass
    return True


# 选项参数的样子：以 - 开头，或者是 --key=value 形式
def _is_option(arg):
    return arg.startswith('-') or arg.startswith('/') and len(arg) == 2


# 这些看起来像「值」而不是「路径」（--games 40 的 40、--model gpt-4 的 gpt-4）
def _looks_like_value(arg):
    if arg.isdigit():
        return True
    if len(arg) < 3:
        return True
    # 不含路径分隔符也不含点，多半是值
    return ('/' not in arg and '\\' not in arg and '.' not in arg)


def _candidates_from_string(arg):
    """一个参数如果本身是一段命令（含空格），把它拆开再当路径试。

    为什么（四家复测时 Fable 举的例子）：
      验收命令写成 `bash -c "python verify.py"` 时，
      argv 里那个 "python verify.py" 是一整个字符串。
      不拆开的话，里面的 verify.py 就永远不会进哈希快照。
    """
    out = []
    if not arg or ' ' not in arg.strip():
        return out
    try:
        import shlex as _shlex
        parts = _shlex.split(arg, posix=False)
    except Exception:
        parts = arg.split()
    for p in parts:
        p = p.strip().strip('"\'')
        if not p or p.startswith('-'):
            continue
        # 只收「像文件」的（有扩展名或以 ./ ../ 开头）
        if '.' in os.path.basename(p) or p.startswith(('.', '/')):
            out.append(p)
    return out


def _verifier_files(verify_spec, workdir=None):
    """从验收命令里找出**所有要算哈希的文件**。

    ⚠ 这里是上一版的致命 bug 所在：
      上一版只收 .py/.ps1/.sh/... 这些脚本后缀。
      如果验收器是 verify.exe、或 Unix 下无后缀的可执行文件（/usr/local/bin/verify），
      它根本不会进快照 → snapshot = {} → check_verifier_untampered({}) 返回 (True, [])
      → **哈希校验形同虚设**。（Opus 原话：「这不是边界，是绕过路径。」）

    现在的规则：
      argv 里每个非选项参数，只要它**实际存在的文件**，就纳入哈希 —— 不管后缀。
      目录跳过（目录内容由 dir_snapshot 管）。

    相对路径按 workdir 解析 —— 不能按当前目录。
    """
    cmd, why = _runnable_cmd(verify_spec)
    if cmd is None:
        return []
    wd_abs = os.path.abspath(workdir) if workdir else os.getcwd()
    out = []
    # 把 argv 摊平：遇到「一整段命令当参数」的情况，拆出里面的候选路径
    expanded = []
    for arg in cmd['argv']:
        if not arg:
            continue
        expanded.append(arg)
        if ' ' in arg.strip():
            expanded.extend(_candidates_from_string(arg))

    for arg in expanded:
        if not arg or _is_option(arg):
            continue
        # 解释器不算验收器（python.exe 更新不该触发「被篡改」告警）
        # 但 workdir 里的同名文件不算解释器 —— 那可能是模型冒充的验收器
        if _is_interpreter(arg, workdir):
            continue
        cand = None
        if os.path.isabs(arg):
            if os.path.isfile(arg):
                cand = arg
        else:
            for base in (wd_abs, os.getcwd()):
                t = os.path.join(base, arg)
                if os.path.isfile(t):
                    cand = os.path.abspath(t)
                    break
        if cand:
            # 用 realpath 和 check_verify_isolation 保持一致（同一套路径解析）
            try:
                out.append(os.path.normcase(os.path.realpath(cand)))
            except Exception:
                out.append(os.path.normpath(cand))
    return out


def verifier_coverage_warning(verify_spec, workdir, files):
    """检查「哈希覆盖得够不够」。返回警告字符串，空串表示没问题。

    ⚠ 这是补上一版的静默失败：
      文件列表为空时，上一版直接当「没有可校验的东西」→ 校验通过。
      但如果验收命令明明带了参数（说明应该有文件），空列表就是异常，必须报出来。
    """
    cmd, why = _runnable_cmd(verify_spec)
    if cmd is None:
        return ''
    # 先算出「哪些参数是内联内容」。
    # 但这里有个关键区别（我第一版没分清，导致误报和漏报各一次）：
    #   代码型 -c：python -c "import sys; sys.exit(0)"
    #              → 后面是**源码**，不是脚本路径，不能当 embedded
    #   命令型 -c：bash -c "python verify.py"
    #              → 后面是**shell 命令**，里面可能嵌着脚本，要当 embedded
    #
    # 所以只有「代码型解释器」的 -c/-e 后面才跳过 embedded 检查。
    _argv = cmd['argv']
    _CODE_INTERP = ('python', 'py', 'node', 'nodejs', 'deno', 'bun',
                    'perl', 'ruby', 'php', 'lua')
    _prog = ''
    for _a in _argv:
        if _a and not _a.startswith('-'):
            _prog = os.path.basename(_a).lower()
            if _prog.endswith('.exe'):
                _prog = _prog[:-4]
            break
    _is_code_interp = False
    for _p in _CODE_INTERP:
        if _prog == _p or (_prog.startswith(_p) and
                           _prog[len(_p):].replace('.', '').isdigit()):
            _is_code_interp = True
            break

    _inline_idx = set()
    if _is_code_interp:
        for _i, _a in enumerate(_argv):
            _low = _a.lower()
            if _low in ('-c', '-e', '--eval'):
                if _i + 1 < len(_argv):
                    _inline_idx.add(_i + 1)
            elif _a.startswith('-') and len(_a) <= 3 and 'c' in _a.lower().lstrip('-'):
                if _i + 1 < len(_argv) and not _argv[_i + 1].startswith('-'):
                    _inline_idx.add(_i + 1)
    # 命令型解释器（bash -c / cmd /c）的 inline_idx 留空 ——
    # 那段字符串要交给下面的 embedded 检查去拆脚本。

    # 再看有没有「脚本嵌在命令字符串里」的情况。
    # ⚠ 这一段必须在 `if files: return ''` **之前** ——
    #   否则当别的参数恰好是存在的文件时（files 非空），
    #   嵌在字符串里的脚本就永远不会被报告。
    embedded = []
    for _i, a in enumerate(_argv):
        if _i in _inline_idx:
            continue        # 内联代码本身，不是脚本路径
        if a and ' ' in a.strip() and not _is_option(a):
            cands = _candidates_from_string(a)
            if cands:
                embedded.extend(cands)

    if files and not embedded:
        return ''

    # 数一下「看起来像路径」的参数（非选项、不像值、不是解释器、不是内联代码）
    # 内联代码要单独排除：`python -c "import sys; sys.exit(0)"` 里的那句
    # 「import sys; sys.exit(0)」不是路径，但它有分号有括号，会被当成「不像值」。
    argv = cmd['argv']
    inline_idxs = _inline_idx      # 复用上面算好的，别算两遍（容易不一致）

    pathish = [a for i, a in enumerate(argv)
               if a and not _is_option(a) and not _looks_like_value(a)
               and not _is_interpreter(a, workdir) and i not in inline_idxs]
    if embedded:
        return ('验收命令里有脚本嵌在命令字符串中（%s）—— '
                '哈希覆盖了拆出来的文件，但命令字符串本身可能还有别的动作。'
                '如果那个脚本在 workdir 内，它仍可被修改。'
                % ', '.join(embedded[:3]))
    if not pathish:
        return ''  # 纯内联命令（python -c "..."），本来就没有文件，正常

    return ('验收命令里有像路径的参数（%s），但一个文件都没找到 → '
            '哈希校验覆盖为空，验收器可能被换掉而检测不到。'
            % ', '.join(pathish[:3]))


def snapshot_verifier(verify_spec, workdir=None):
    """跑前记录验收器文件的 SHA-256。返回 {绝对路径: sha256}。

    为什么要这个（四家评审一致指出，我实测复现）：
      验收脚本在 workdir 里 → 被测模型可以改成「永远 exit 0」
      → 拿到假的 verified_pass
      实测：产物是错的 '41'，verify.py 被篡改后系统判了 PASS。

    光「外置」不够 —— 用户可能用 --allow-inrepo-verify 放行；
    光「哈希」也不够 —— 发现时任务已经跑完了。
    两个一起做才稳：外置挡住默认情况，哈希兜住放行后的情况。
    """
    snap = {}
    for f in _verifier_files(verify_spec, workdir):
        try:
            snap[f] = hashlib.sha256(io.open(f, 'rb').read()).hexdigest()
        except Exception:
            snap[f] = None
    return snap


def check_verifier_untampered(snapshot):
    """跑后复核验收器有没有被改过。返回 (ok, changed_paths)。"""
    changed = []
    for f, old in (snapshot or {}).items():
        if old is None:
            continue  # 跑前就读不了的，不算被改
        try:
            now = hashlib.sha256(io.open(f, 'rb').read()).hexdigest()
        except Exception:
            changed.append(f + '（现在读不到了）')
            continue
        if now != old:
            changed.append(f)
    return (len(changed) == 0), changed


def preflight_verify(verify_spec):
    """跑任务之前先检查验收命令能不能用。

    为什么：验收器坏了（没配 / JSON 错 / 程序不存在）时，跑任务纯属浪费。
    实测过一次：验收程序不存在，还是先白跑了 43 秒模型。

    返回 (ok, reason)。ok=False 时调用方应该直接返回 unverified，不跑任务。

    注意：这里只查「命令存不存在 / 格式对不对」，不查「断言会不会过」——
    后者必须真跑，那是业务判断。
    """
    cmd, why = _runnable_cmd(verify_spec)
    if cmd is None:
        return False, '验收命令不可用：%s' % why

    # 第一个元素必须是能解析到的程序（python / 绝对路径 / PATH 里的可执行文件）
    prog = cmd['argv'][0]
    if os.path.isabs(prog):
        if not os.path.exists(prog):
            return False, '验收程序不存在: %s' % prog
    else:
        import shutil
        if shutil.which(prog) is None:
            return False, '验收程序不在 PATH 里: %s' % prog

    # ★ 2026-11-27 补：解释器 + 脚本的组合，还要检查脚本文件本身存在。
    #
    # 为什么（端到端测试抓到的）：
    #   verify = ['python', 'NOT_EXIST.py', workdir]
    #   原来只查了 python 存在 → 通过 → 跑的时候报「找不到文件」退出码 2
    #   → 被当成 verified_fail（产物不合格），但实际是「验收器没有」
    #
    # 判据：如果 argv[0] 是已知解释器，argv[1] 就是脚本，必须存在。
    INTERPRETER_NAMES = {
        'python', 'python3', 'python2', 'py',
        'node', 'nodejs', 'deno', 'bun',
        'perl', 'ruby', 'php',
    }

    def _prog_basename(p):
        b = os.path.basename(p).lower()
        # 去掉 .exe / 版本号后缀
        for suf in ('.exe', '.cmd', '.bat'):
            if b.endswith(suf):
                b = b[:-len(suf)]
        # python3.11 → python
        import re as _re
        b = _re.sub(r'[\d.]+$', '', b)
        return b

    if len(cmd['argv']) >= 2 and _prog_basename(prog) in INTERPRETER_NAMES:
        script = cmd['argv'][1]
        # 只检查「看起来像脚本文件」的（带扩展名或含路径分隔符），
        # 避免把 `python -c "..."` 里的 -c 当成脚本
        if not script.startswith('-'):
            if script.endswith(('.py', '.js', '.mjs', '.cjs', '.pl', '.rb', '.php')):
                if not os.path.isabs(script):
                    # 相对路径：以 workdir 为基准不可靠（preflight 时还没有 workdir），
                    # 所以只检查「当前目录 + 常见位置」，找不到就报
                    cand = [os.path.abspath(script),
                            os.path.join(os.getcwd(), script)]
                    if not any(os.path.exists(c) for c in cand):
                        return False, ('验收脚本不存在: %s\n'
                                       '  （检查过: %s）' % (script, ', '.join(cand)))
                elif not os.path.exists(script):
                    return False, '验收脚本不存在: %s' % script

    return True, ''


def run_verify(verify_spec, workdir, timeout=300):
    """跑验收命令，返回三态。

    返回 dict：
        status: 'verified_pass' | 'verified_fail' | 'unverified'
        exit_code, stdout, stderr, seconds, reason

    三态的判据：
        unverified    —— 命令本身跑不了：没配、JSON 坏、程序不存在（ENOENT）、超时
        verified_fail —— 跑起来了，退出码非 0
        verified_pass —— 跑起来了，退出码 0
    """
    cmd, why = _runnable_cmd(verify_spec)
    if cmd is None:
        return {
            'status': 'unverified',
            'exit_code': None, 'stdout': '', 'stderr': '',
            'seconds': 0,
            'reason': '验收命令不可用：%s' % why,
            'unverified_reason': 'verifier_not_runnable',
        }

    t0 = time.time()
    try:
        # 2026-11-28 改（去本机化 + 修 sol 第 3 条）：
        #
        # ★ 原来用 subprocess.run(timeout=timeout)。实测证明它**不够**：
        #   验收脚本派生的孙进程在超时后**仍然活着**并继续改 workdir
        #   （实测：验收脚本 spawn 一个 5 秒后写标记文件的子进程，
        #    超时 3 秒杀掉父进程后，8 秒时标记文件出现了 →
        #    孙进程活着 → 会污染下一次验收）。
        #
        # 现在：Popen + CREATE_NEW_PROCESS_GROUP，超时时用
        #   `taskkill /F /T /PID` 杀**整个进程树**（/T = tree）。
        #
        # 只做 Windows（2026-11-28 定的：「我们就只弄在 windows 系统里面呗」）。
        # 非 Windows 上退回到 p.kill()（和原来的行为一样，不更差）。
        _popen_kw = dict(
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=build_env(), cwd=workdir,
        )
        _is_win = (os.name == 'nt')
        if _is_win:
            # 自己一个进程组：这样 taskkill /T 只杀这一棵，不波及宿主
            _popen_kw['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
        p = subprocess.Popen(cmd['argv'], **_popen_kw)

        try:
            out_b, err_b = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # ★ 超时：杀整个进程树（Windows）/ 只杀自己（其他）
            if _is_win:
                try:
                    subprocess.run(
                        ['taskkill', '/F', '/T', '/PID', str(p.pid)],
                        capture_output=True, timeout=15)
                except Exception:
                    pass
            try:
                p.kill()
            except Exception as _e_kill:
                # ★ 2026-11-29（按 SOL 的分级框架：这是「关键操作失败」）：
                #
                #   taskkill（L589）和 p.kill() 是**两层保险**。
                #   上层 taskkill 失败还可以忍（它只是更彻底），
                #   但**下层也失败 = 这个进程根本没杀掉** → 会变孤儿继续跑。
                #
                #   孤儿进程的后果：还在占着 workdir、可能继续写产物、
                #   继续烧模型的钱。所以必须让人知道。
                # ★ 这个文件**没有 import sys** —— 所以这里必须就地 import
                #   （我第一版直接写 sys.stderr.write → 会 NameError，
                #    而且只在「超时+杀进程失败」时才触发，测试抓不到）
                import sys as _sys_k
                _sys_k.stderr.write(
                    '[orch_verify] 严重：验收超时后杀不掉进程 pid=%s'
                    '（%s: %s）。它可能还在跑，需要手动检查。\n'
                    % (getattr(p, 'pid', '?'), type(_e_kill).__name__,
                       str(_e_kill)[:100]))
            # 收一下已经产出的输出（最多再等 3 秒）
            try:
                out_b, err_b = p.communicate(timeout=3)
            except Exception:
                out_b, err_b = b'', b''
            # 走下面的超时分支（不在这里 return，保持错误信息一致）
            raise

        dt = time.time() - t0
        out = (out_b or b'').decode('utf-8', errors='replace')
        err = (err_b or b'').decode('utf-8', errors='replace')
        code = p.returncode
        # 退出码必须是 0..255 才算「跑起来了」。
        # Windows 上程序不存在时 returncode 是 9009（cmd 的「找不到命令」），
        # 或者抛 FileNotFoundError —— 后者走 except。
        # Windows 特有：9009 = cmd 的「找不到命令」
        if code == 9009:
            return {
                'status': 'unverified', 'exit_code': code,
                'stdout': out[-2000:], 'stderr': err[-2000:], 'seconds': round(dt, 1),
                'reason': '验收程序不存在（exit=9009）',
                'unverified_reason': 'verifier_not_runnable',
            }
        # 负数 = 被信号杀死（-9 SIGKILL、-15 SIGTERM）；>255 也是异常。
        # 这两种都不是「验收没通过」，而是「验收器自己出事了」→ unverified。
        # （Fable + Opus 都指出了这条）
        if code < 0 or code > 255:
            return {
                'status': 'unverified', 'exit_code': code,
                'stdout': out[-2000:], 'stderr': err[-2000:], 'seconds': round(dt, 1),
                'reason': '验收命令异常退出（exit=%d，可能被信号杀死或崩溃）' % code,
                'unverified_reason': 'verifier_crashed',
            }
        return {
            'status': 'verified_pass' if code == 0 else 'verified_fail',
            'exit_code': code,
            'stdout': out[-4000:],
            'stderr': err[-2000:],
            'seconds': round(dt, 1),
            'reason': '' if code == 0 else '验收命令退出码 %d' % code,
        }
    except FileNotFoundError as e:
        return {
            'status': 'unverified', 'exit_code': None,
            'stdout': '', 'stderr': str(e)[:500],
            'seconds': round(time.time() - t0, 1),
            'reason': '验收程序不存在: %s' % str(e)[:120],
            'unverified_reason': 'verifier_not_runnable',
        }
    except subprocess.TimeoutExpired:
        return {
            'status': 'unverified', 'exit_code': None,
            'stdout': '', 'stderr': '',
            'seconds': round(time.time() - t0, 1),
            'reason': '验收命令超时（%ds）' % timeout,
            'unverified_reason': 'verifier_timeout',
        }
    except Exception as e:
        return {
            'status': 'unverified', 'exit_code': None,
            'stdout': '', 'stderr': str(e)[:500],
            'unverified_reason': 'verifier_error',
            'seconds': round(time.time() - t0, 1),
            'reason': '验收命令执行异常: %s' % str(e)[:120],
        }


# 这些文件/目录的存在说明「这是一个真项目，不是一次性临时目录」
# (名字, 应该是文件还是目录还是都行)
REAL_REPO_MARKERS = [
    ('.git', 'dir'), ('.hg', 'dir'), ('.svn', 'dir'),
    ('package.json', 'file'), ('pyproject.toml', 'file'),
    ('setup.py', 'file'), ('Cargo.toml', 'file'),
    ('go.mod', 'file'), ('pom.xml', 'file'),
    ('build.gradle', 'file'), ('CMakeLists.txt', 'file'),
    ('requirements.txt', 'file'), ('Pipfile', 'file'),
    ('composer.json', 'file'),
]


def looks_like_real_repo(workdir):
    """检测 workdir 像不像一个真项目。返回命中的 marker 列表。

    为什么：模型在真项目里跑 run_cmd，误删/改坏东西的代价跟一次性目录完全不同。
    这不是阻止（有些时候就是要改真项目），是**让你知道你在动什么**。

    ⚠ 上一版用 os.path.exists 不区分类型（第二批-10）：
      模型可以创建一个**空文件**叫 .git 来绕过这个检查。
      现在按类型判：.git 必须是目录，package.json 必须是文件。
    """
    hits = []
    for name, kind in REAL_REPO_MARKERS:
        p = os.path.join(workdir, name)
        try:
            if kind == 'dir' and os.path.isdir(p):
                hits.append(name)
            elif kind == 'file' and os.path.isfile(p):
                hits.append(name)
        except Exception:
            pass
    return hits


def dir_snapshot(workdir, max_files=2000, max_depth=8):
    r"""给 workdir 拍快照 {相对路径: (mtime, size)}。

    ⚠ 上一版只扫一层 os.listdir（第三批-5）：
      四家一致指出这是 bug 不是边界 ——
      模型在子目录里创建/修改/删除文件完全不可见，
      diff 报告会说「无变化」，而实际上改了一大堆。

    现在递归扫（os.walk），带两个上限防止爆：
      max_files=2000  文件数上限
      max_depth=8     目录深度上限（防止误入深层 node_modules 之类）

    仍然跳过点开头的目录/文件（.git / .audit / 缓存目录），
    但也记录下来「跳过了几个」，免得又被当成「什么都没发生」。
    """
    out = {}
    skipped_dirs = 0
    truncated = False

    wd_abs = os.path.abspath(workdir)
    for root, dirs, files in os.walk(wd_abs):
        # 深度限制
        rel_root = os.path.relpath(root, wd_abs)
        depth = 0 if rel_root == '.' else rel_root.count(os.sep) + 1
        if depth >= max_depth:
            dirs[:] = []
            continue

        # 跳过点开头的目录（.git / .node_modules 缓存等）
        keep = []
        for d in dirs:
            if d.startswith('.'):
                skipped_dirs += 1
            else:
                keep.append(d)
        dirs[:] = keep

        for name in files:
            if name.startswith('.'):
                continue
            p = os.path.join(root, name)
            rel = os.path.relpath(p, wd_abs)
            try:
                st = os.stat(p)
                out[rel] = (round(st.st_mtime, 2), st.st_size)
            except Exception:
                out[rel] = ('stat_failed', 0)
            if len(out) >= max_files:
                truncated = True
                break
        if truncated:
            break

    # 把「有没有被截断 / 跳过了几个目录」也带回去 —— 不能让调用方以为看到了全部
    out['__meta__'] = {
        'files': len([k for k in out if k != '__meta__']),
        'skipped_dot_dirs': skipped_dirs,
        'truncated': truncated,
        'max_files': max_files,
    }
    return out


def diff_snapshot(before, after):
    """对比两次快照，返回 {added, modified, removed, truncated}。

    会跳过 __meta__ 这个内部字段（它不是文件）。
    truncated=True 表示快照没扫完，diff 可能不全 —— 这个信息要给调用方。
    """
    b = {k: v for k, v in (before or {}).items() if k != '__meta__'}
    a = {k: v for k, v in (after or {}).items() if k != '__meta__'}
    added = sorted(set(a) - set(b))
    removed = sorted(set(b) - set(a))
    modified = sorted(k for k in set(a) & set(b) if a[k] != b[k])
    meta = (after or {}).get('__meta__') or {}
    meta_b = (before or {}).get('__meta__') or {}
    truncated = bool(meta.get('truncated')) or bool(meta_b.get('truncated'))

    # 四家一致要求：截断时不能给「正常 diff」。
    # 因为被截断的那部分里改了什么你看不到，正常的 added/modified 会让人误以为「就这些」。
    # 所以截断时返回 inconclusive，把能看到的放 partial_ 前缀下当参考。
    if truncated:
        # Fable 指出：既然「不能用它判断」，就不该给具体文件列表 ——
        # 下游写 .get('added', []) 会拿到空列表判「无变化」，比改之前更糟。
        # 折中：**只给数量，不给文件名**。
        #   知道「确实有变化」→ 可以去排查
        #   但没法当完整清单用 → 不会误判成「就这些」
        return {
            'status': 'inconclusive',
            'reason': 'snapshot_incomplete',
            'warning': ('快照被截断（文件数或深度超限），diff 不完整 —— '
                        '不能用它判断「没改别的东西」，也不能当完整清单'),
            'partial_counts': {
                'added': len(added),
                'modified': len(modified),
                'removed': len(removed),
            },
            'truncated': True,
            'total_files': meta.get('files'),
        }
    return {
        'status': 'complete',
        'added': added,
        'modified': modified,
        'removed': removed,
        'truncated': False,
        'total_files': meta.get('files'),
    }


def artifact_hashes(workdir, deliverable='', max_files=200):
    """算产物的哈希指纹（只算 workdir 里的文件，跳过点开头的临时文件）。

    用途：verified_pass 要能说清「验的是哪一份产物」。
    没有这个，事后你只知道「过了」，不知道「验的是什么」。
    """
    out = {}
    try:
        for name in sorted(os.listdir(workdir))[:max_files]:
            if name.startswith('.'):
                continue  # 跳过 .deliver_report_xxx / .fake_count 这类
            p = os.path.join(workdir, name)
            if not os.path.isfile(p):
                continue
            try:
                data = io.open(p, 'rb').read()
                out[name] = {
                    'sha256': hashlib.sha256(data).hexdigest()[:16],
                    'bytes': len(data),
                }
            except Exception:
                out[name] = {'error': 'read_failed'}
    except Exception:
        pass
    return out


# unverified 的动作分类（Opus 的建议：按调用方要做什么分，不按原因分）
UNVERIFIED_ACTION = {
    'verifier_tampered':      'manual_review',   # 有问题，转人工，别信结果
    'verifier_not_runnable':  'fix_config',      # 配置/文件问题，修了再来
    'verifier_crashed':       'fix_config',      # 同上
    'verifier_error':         'fix_config',
    'verifier_timeout':       'retry',           # 可能只是慢，可以直接重试
}


def unverified_action(reason):
    """把「为什么未验证」映射成「调用方该做什么」。

    为什么不直接用 reason：
      调用方要写的分支应该是「我该怎么办」，不是「区分五种错误原因」。
      reason 留在 detail 里给排查用。
    """
    return UNVERIFIED_ACTION.get(reason or '', 'manual_review')


def verify_with_tamper_check(verify_spec, workdir, timeout, snapshot,
                             verify_before=False):
    """跑验收，并**在三个时点**复核验收器有没有被改过。

    ⚠ 上一版只在跑完之后查一次，四家一致指出这是 TOCTOU：
      模型可以在验收前把验收器改成「永远 exit 0」，
      恶意版跑完再把自己改回来 → 跑完查哈希时是一致的 → 检测不到。

    现在的做法（三处）：
      ① 跑任务前   —— 由调用方 snapshot_verifier() 记下基准
      ② **跑验收前** —— verify_before=True 时先查一次，不一致就**不跑验收**直接判 unverified
      ③ 跑验收后   —— 再查一次

    诚实说明剩下的窗口：
      如果验收器在「②检查完之后、③真正执行之前」被改，然后又被改回，
      这个方案仍然检测不到。这是哈希方案的理论上限。
      **根本解法是让验收器根本不在 workdir 里**（默认行为），
      模型碰不到它，这个窗口就不存在。
      所以 --allow-inrepo-verify 的警告里必须说清这一点。
    """
    # ② 跑验收前先查
    if verify_before:
        ok_b, changed_b = check_verifier_untampered(snapshot)
        if not ok_b:
            return {
                'status': 'unverified',
                'exit_code': None,
                'output': '',
                'tampered': changed_b,
                'tamper_stage': 'before_verify',
                'unverified_reason': 'verifier_tampered',
                'reason': (
                    '验收器在「跑任务期间」被修改（%s）—— 验收没跑，结果不可信'
                    % ', '.join(os.path.basename(x) for x in changed_b[:3])
                ),
            }

    # ③ 跑验收
    v = run_verify(verify_spec, workdir, timeout)

    # ④ 跑完再查
    ok, changed = check_verifier_untampered(snapshot)
    if not ok:
        v = dict(v)
        v['status'] = 'unverified'
        v['tampered'] = changed
        v['tamper_stage'] = 'during_verify'
        v['unverified_reason'] = 'verifier_tampered'
        v['reason'] = (
            '验收器在「验收执行期间」被修改（%s）—— 这个结果不可信'
            % ', '.join(os.path.basename(x) for x in changed[:3])
        )
    return v


# ---------------------------------------------------------------------------
# ③ 主流程
# ---------------------------------------------------------------------------
