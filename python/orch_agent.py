# -*- coding: utf-8 -*-
"""orch_agent.py —— 通用 agent 循环（带工具、多轮、到点收卷）

和 orch_dispatch 的区别：
  orch_dispatch  一问一答，模型只能回一段文字
  orch_agent     给模型 7 个工具（read_file / grep / read_result / write_file / list_dir / run_cmd / see_image），
                 让它在工作目录里自己读、自己写、自己跑命令，多轮迭代到时间用完

用法：
  python orch_agent.py --model your-model --workdir <目录> --task-file <任务> \
                       [--max-rounds 40] [--max-seconds 1800] [--max-tokens 900000]

环境：
  DSH_LLM_CHAT    llm_chat.py 路径
  DSH_AGENT_ALLOW 允许的命令前缀，逗号分隔（默认 "python,g++"）


关于命名的说明（2026-11-27 四家评审后加）
─────────────────────────────────────
本文件里叫 audit_* 的东西，对外应该叫「执行记录（execution trace）」。
为什么不改名：改函数名会牵动很多调用点，风险大于收益；
为什么必须说明：叫「审计」会让人以为它防篡改 —— 它不防。

它记录的是「模型试过的动作」（跑了的命令、被拒绝的命令、超时、
写到 workdir 外的路径）。它**不是**不可篡改的审计：
  · 磁盘副本同一权限下模型能删改
  · 模型能控制自己的 stdout，伪造 [AUDIT] 行是可能的
    （所以 orch_deliver 不从 stdout 取数据，只把它当展示用）
  · 没有 Job Object，模型留下的后台进程在「跑完」之后仍可能改文件

对外承诺的只有一句：正常情况下，它跑过的命令会留下记录。

【这个工具不保证什么】（2026-11-27 加，选定方案 A 后明确写清）

它**不是沙箱**。在这个环境里，模型（也就是被派活的那个）确实有能力：
  · 读 ~/.dsh/.credentials.yaml 里的 API key
  · 访问网络（调用别的服务、上传数据）
  · 删除工作目录外的文件

本机同权限下挡不住这些 —— 三次尝试改通道都失败了（审计换路径、改 stdout、
换 JSON+磁盘副本），每次都被指出只是把伪造入口挪了个位置。

所以它的定位是：
  ✓ 防模型失误、偷懒、把没做完的说成做完了
  ✓ 防改验收器糊弄过去（验收器必须在 workdir 外 + 三次哈希校验）
  ✓ 命令参数化（没 shell 元字符就用 argv，防拼接注入）
  ✗ 不防蓄意对抗

要真隔离，只有一条路：换一个用户 / 换一台机器 / 用 OS 级沙箱。
"""
import sys, io, os, json, time, subprocess, argparse
from orch_env import build_env, run_command
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# sys.path / UsageTracker 由 orch_env 统一处理（2026-11-28）
from orch_env import UsageTracker

# 能探测的就别写死：解释器和 llm_chat 都从 orch_config 拿
from orch_env import PY, LLM_CHAT

# ---------------------------------------------------------------------------
# 工具定义（OpenAI function-calling 格式）
# ---------------------------------------------------------------------------
TOOLS = [
    {'type': 'function', 'function': {
        'name': 'read_file',
        'description': '读一个文本文件，返回内容（超长会截断）。',
        'parameters': {'type': 'object', 'properties': {
            'path': {'type': 'string', 'description': '相对工作目录的路径'},
            'offset': {'type': 'integer', 'description': '从第几行开始（1 起）'},
            'limit': {'type': 'integer', 'description': '读多少行'}},
            'required': ['path']}}},
    {'type': 'function', 'function': {
        'name': 'write_file',
        'description': '写文件（覆盖）。父目录会自动建。',
        'parameters': {'type': 'object', 'properties': {
            'path': {'type': 'string'}, 'content': {'type': 'string'}},
            'required': ['path', 'content']}}},
    {'type': 'function', 'function': {
        'name': 'grep',
        'description': ('在文件或目录里找匹配的行（带行号）。'
                        '比 read_file 读整个文件省很多 —— 先定位再精确读。'),
        'parameters': {'type': 'object', 'properties': {
            'pattern': {'type': 'string',
                        'description': '要找的文本（普通字符串，不是正则）'},
            'path': {'type': 'string',
                     'description': '文件或目录（相对工作目录）'},
            'ignore_case': {'type': 'boolean', 'description': '忽略大小写'}},
            'required': ['pattern']}}},
    {'type': 'function', 'function': {
        'name': 'read_result',
        'description': ('取回之前被移出上下文的工具结果的一段。'
                        '上下文里看到「result_id: rN」时用它。'),
        'parameters': {'type': 'object', 'properties': {
            'result_id': {'type': 'string', 'description': '形如 r12'},
            'start_line': {'type': 'integer', 'description': '从第几行开始（1 起）'},
            'line_count': {'type': 'integer', 'description': '读多少行，默认 200'}},
            'required': ['result_id']}}},
    {'type': 'function', 'function': {
        'name': 'list_dir',
        'description': '列目录。',
        'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}}}}},
    {'type': 'function', 'function': {
        'name': 'run_cmd',
        'description': '在工作目录里跑一条命令（限 python 脚本与本目录文件）。',
        'parameters': {'type': 'object', 'properties': {'cmd': {'type': 'string'}},
                       'required': ['cmd']}}},
    {'type': 'function', 'function': {
        'name': 'see_image',
        'description': ('看一张图片（截图/图表/UI 效果图）。'
                        '返回视觉模型的文字描述。'
                        '用它来对比「改完之后长什么样」、'
                        '读界面上的文字、判断图表趋势。'
                        '注意：描述来自另一个模型，可能不准 —— '
                        '关键判断要自己核对，不要只信描述。'),
        'parameters': {'type': 'object', 'properties': {
            'path': {'type': 'string', 'description': '相对工作目录的图片路径'},
            'question': {'type': 'string',
                         'description': '想问什么。不给就让它描述图里有什么。'}},
            'required': ['path']}}},
]

MAX_READ = 24000       # 单次 read_file 最多返回多少字符

# ★ 2026-11-29（SOL 的核心建议）：
#   「内容在第一次读取时就少进上下文，而不是完整进入以后再付费判断怎么删。」
#   所以 read_file 默认只读这么多行，不再默认读全文。
DEFAULT_READ_LINES = 400


def _未返回说明(total, off, shown_end):
    """拼出「未返回哪几段」（SOL：「不要偷偷截断」）。"""
    parts = []
    if off > 0:
        parts.append('第 1-%d 行' % off)
    if shown_end < total:
        parts.append('第 %d-%d 行' % (shown_end + 1, total))
    return '、'.join(parts) if parts else '（无）'
MAX_CMD_OUT = 6000     # run_cmd 输出最多返回多少字符

# ★ 2026-11-29（第 2 步：大结果存档 + 引用占位）
#   SOL：「把原文移出活跃上下文，不等于判定它永远没用；
#         必须能明确知道省略了什么，并能按版本取回。」
#
#   超过 RESULT_BUDGET 的工具结果存进运行内快照目录，
#   上下文里只留一个引用块；模型要看细节就调 read_result。
#
#   ★ 放临时目录（不是 workdir）：那里有被测模型在写，它能删能改。
#   ★ 「运行内」就够了：read_result 只在本进程有用 —— 历史证据本来就该这么短命。
RESULT_BUDGET = 6000
_RESULT_DIR = None
_RESULT_SEQ = [0]


def _result_dir():
    """存档目录（进程级，懒建）。"""
    global _RESULT_DIR
    if _RESULT_DIR is None:
        import tempfile as _tf
        _RESULT_DIR = _tf.mkdtemp(prefix='orch-results-')
    return _RESULT_DIR


def _archive_result(name, args, result):
    """把大结果存成快照。成功返回引用块，失败返回 None。

    ★ SOL 硬要求：「存档失败时不替换原文，并通过可见告警通知。」
      → 调用方检查返回值，None 就保留原文。
    """
    try:
        import hashlib
        _RESULT_SEQ[0] += 1
        rid = 'r%d' % _RESULT_SEQ[0]
        d = _result_dir()
        p = os.path.join(d, rid + '.txt')
        with io.open(p, 'w', encoding='utf-8', newline='') as f:
            f.write(result)
        h = hashlib.sha256(result.encode('utf-8', 'replace')).hexdigest()[:16]
        n_lines = result.count(chr(10)) + 1
        src = (name + ' ' + str(args.get('path') or args.get('cmd') or ''))[:120]
        head = [
            '[历史工具结果已移出活跃上下文]',
            'result_id: ' + rid,
            '来源: ' + src,
            '快照: ' + h,
            '原始长度: %d 字符 / %d 行' % (len(result), n_lines),
            '取回: read_result(result_id="' + rid + '", start_line=1, line_count=200)',
        ]
        return chr(10).join(head)
    except Exception as e:
        sys.stderr.write('[orch_agent] 提示：大结果存档失败（%s）'
                         '—— 保留原文不压缩' % str(e)[:120] + chr(10))
        return None


def _tool_read_result(args, workdir):
    """从快照里取回一段。

    ★ SOL 硬警告：「取回的是**当时那次结果**，不是重新执行命令，
      也不默认读取当前已修改的文件。」→ 这里只读存档，绝不重跑工具。

    ★ 取回失败时明确返回失败，不返回空串冒充空文件。
    """
    rid = str(args.get('result_id') or '').strip()
    if not rid or not rid.startswith('r'):
        return 'read_result 需要 result_id（形如 r12）', True
    p = os.path.join(_result_dir(), rid + '.txt')
    if not os.path.exists(p):
        return ('没有这个快照: %s（可能已经过期 —— 存档只在本次运行内有效）'
                % rid), True
    try:
        all_lines = io.open(p, encoding='utf-8',
                            errors='replace').read().split(chr(10))
    except Exception as e:
        return '读快照失败: %s' % str(e)[:120], True

    total = len(all_lines)
    try:
        start = int(args.get('start_line') or 1)
    except (TypeError, ValueError):
        return 'start_line 必须是整数', True
    # ★ 和 read_file 的 limit 是同一个坑：0 **不是**「用默认」，是无效输入。
    #   我第一版写 args.get('line_count') or 200 —— 0 被当成「没给」，
    #   于是静默用了 200 行，模型会以为自己指定了 0 却读到 200 行。
    _raw_cnt = args.get('line_count')
    if _raw_cnt is None or _raw_cnt == '':
        cnt = 200
    else:
        try:
            cnt = int(_raw_cnt)
        except (TypeError, ValueError):
            return 'line_count 必须是整数', True
        if cnt <= 0:
            return 'line_count 必须 > 0', True

    off = max(0, start - 1)
    off = min(off, max(0, total - 1))
    seg = all_lines[off:off + cnt]
    shown_end = off + len(seg)

    if off == 0 and shown_end >= total:
        head = '[%s 共 %d 行 —— 以下是**全文**]' % (rid, total) + chr(10)
    else:
        miss = []
        if off > 0:
            miss.append('第 1-%d 行' % off)
        if shown_end < total:
            miss.append('第 %d-%d 行' % (shown_end + 1, total))
        head = ('[%s 共 %d 行 · 本次返回第 %d-%d 行 · **未返回**：%s]'
                % (rid, total, off + 1, shown_end,
                   '、'.join(miss) if miss else '（无）')) + chr(10)
    return head + chr(10).join(seg), False






def _dir_fingerprint(workdir):
    """目录指纹：文件名 + 大小 + 修改时间的哈希。

    用来判断「这一轮到底有没有推进」。机械判定，不问模型。
    """
    import hashlib
    h = hashlib.sha256()
    try:
        for root, dirs, files in os.walk(workdir):
            dirs[:] = [d for d in dirs if d not in
                       ('node_modules', '.git', '__pycache__', '.orch-audit')]
            for f in sorted(files):
                if f.startswith('.') and f != '.gitignore':
                    continue
                fp = os.path.join(root, f)
                try:
                    st = os.stat(fp)
                    h.update(('%s|%d|%d\n' % (
                        os.path.relpath(fp, workdir), st.st_size,
                        int(st.st_mtime))).encode('utf-8', 'replace'))
                except Exception as _e:
                    # ★ 2026-11-29 改（P2：状态不一致）：
                    #   原来 `pass` —— 这个文件不进指纹 = 它变了也发现不了
                    #   → 可能误判「目录没变化」。
                    #   现在：把「读不到」也算进指纹（用文件名 + 占位符），
                    #   这样至少「从能读到读不到」这种变化会被发现。
                    h.update(('%s|STAT_FAIL\n' % os.path.relpath(
                        fp, workdir)).encode('utf-8', 'replace'))
    except Exception:
        return ''
    return h.hexdigest()[:16]


def _dir_snapshot(workdir, limit=40):
    """工作目录的当前状态（给 fresh 模式当上下文用）。

    为什么用这个代替历史：模型不需要知道「第 3 轮我试过什么」，
    它需要知道「现在目录里有什么、我要交的东西长什么样」。
    """
    try:
        items = []
        n = 0
        for root, dirs, files in os.walk(workdir):
            dirs[:] = [d for d in dirs if d not in
                       ('node_modules', '.git', '__pycache__', '.orch-audit')]
            rel = os.path.relpath(root, workdir)
            for f in sorted(files):
                # 跳过隐藏/临时文件（.orch-audit、.deliver_report_*.json 这些是工具产物，
                # 不是任务内容，列出来只会干扰模型）
                if f.startswith('.') or f.endswith('.tmp'):
                    continue
                if n >= limit:
                    items.append('…（还有更多，用 list_dir 看）')
                    return '\n'.join(items)
                fp = os.path.join(root, f)
                try:
                    sz = os.path.getsize(fp)
                except Exception:
                    sz = 0
                p = os.path.join(rel, f) if rel != '.' else f
                items.append('  %-46s %6d 字节' % (p, sz))
                n += 1
        return '\n'.join(items) if items else '  （空目录）'
    except Exception as e:
        return '  （读目录失败：%s）' % str(e)[:60]


def _progress_line(round_no, text, tools):
    """把一轮压成一行进度（50-120 字）。

    为什么要压：这是 fresh 模式不丢信息又不膨胀的关键。
    """
    acts = []
    for tc in (tools or [])[:6]:
        fn = (tc.get('function') or {})
        nm = fn.get('name') or tc.get('name') or '?'
        args = fn.get('arguments') or ''
        brief = ''
        try:
            a = json.loads(args) if isinstance(args, str) else (args or {})
            brief = str(a.get('path') or a.get('file') or a.get('cmd') or '')[:40]
        except Exception:
            brief = str(args)[:40]
        acts.append('%s(%s)' % (nm, brief) if brief else str(nm))
    t = (text or '').replace('\n', ' ').strip()
    head = 'R%d: ' % round_no
    if acts:
        head += '调了 ' + '、'.join(acts)
    if t:
        head += ('；说了 ' if acts else '') + t[:80]
    return head[:200]


def build_fresh_messages(task, workdir, progress, round_no):
    """fresh 模式的上下文：任务 + 目录状态 + 进度（不是全文历史）。

    progress 是「每轮一行」的列表，由调用方维护。
    这是它比 continue 省的原因：第 50 轮也只有 50 行，而不是前 49 轮全文。
    """
    parts = []
    parts.append('【工作目录当前状态】')
    parts.append(_dir_snapshot(workdir))
    if progress:
        parts.append('')
        parts.append('【已经做过的事】（从早到晚，别重复做）')
        # 只带最近 30 条，更早的压成一句
        if len(progress) > 30:
            parts.append('  （更早的 %d 轮略）' % (len(progress) - 30))
            show = progress[-30:]
        else:
            show = progress
        for line in show:
            parts.append('  ' + line)
    parts.append('')
    parts.append('继续干下一步。用工具做事，不要只描述；'
                 '已经做完的事别重做，用列表里的文件名和大小判断现状。')
    parts.append('')
    parts.append('⚠ 如果你判断任务已经完成（交付物存在且内容正确），'
                 '直接回复 done 并且不要调用任何工具 —— 那表示结束。'
                 '重复读同一个文件来"确认"没有意义，读一次就够了。')
    return [
        {'role': 'system', 'content': task},
        {'role': 'user', 'content': '\n'.join(parts)},
    ]


# ============================================================
# 父进程存活检测（2026-11-29 加）
# ============================================================
#
# ★ 问题（实测确证）：
#   orch_deliver 用 subprocess.run() 起 orch_agent，然后阻塞等它。
#   如果 orch_deliver 崩了 / 被 Ctrl+C / 被 kill：
#     Windows 上**没有**「父死子亡」这回事
#     实测：父进程死后 6 秒，子进程还在跑（继续烧 token、写半成品）
#
# ★ 为什么不能用 os.getppid()：
#   实测：Windows 上父进程死了，getppid() 仍然返回原来的死号 → 判不出来
#
# ★ 可靠判据（实测有效）：
#   Windows: OpenProcess + GetExitCodeProcess（拿不到句柄 / 退出码 != 259 = 没了）
#   POSIX  : os.kill(pid, 0)
#
# ★ 只报「父进程不在」，不杀父进程 —— 孩子知道爸爸没了就自己收工。

def parent_alive(pid):
    """这个 PID 还活着吗。查不了的时候返回 True（宁可继续跑，别乱退）。"""
    if not pid or pid <= 0:
        return True
    try:
        if os.name == 'nt':
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                if not ctypes.windll.kernel32.GetExitCodeProcess(
                        h, ctypes.byref(code)):
                    return True
                return code.value == 259   # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        else:
            os.kill(int(pid), 0)
            return True
    except Exception:
        return True    # 查不了 → 不下结论（宁可继续跑）


def call_llm(provider, model, messages, tools, max_tokens=8000, timeout=300):
    # ★ 2026-11-29：默认 timeout 从 600 降到 300（10 分钟 → 5 分钟）。
    #
    #   为什么：这个 timeout 决定了「用户点停止后最长要等多久」——
    #   因为取消检查在**每轮开头**，而 agent 卡在一次 LLM 调用里时，
    #   要等那次调用返回才能看到取消标记。
    #
    #   实测：Opus 一次调用通常 30–90 秒，5 分钟够用；
    #   而 10 分钟会让「点停止 → 真的停」之间隔得太久，
    #   用户会以为按钮失灵了。
    #
    #   ★ 保守选择：300 秒。再短会误杀慢模型（Opus/Fable 偶尔要 2-3 分钟）。
    """调一次模型，返回 (text, tool_calls, usage)"""
    import tempfile
    mf = tf = None
    try:
        fd, mf = tempfile.mkstemp(suffix='.json'); os.close(fd)
        io.open(mf, 'w', encoding='utf-8').write(
            json.dumps(messages, ensure_ascii=False))
        fd2, tf = tempfile.mkstemp(suffix='.json'); os.close(fd2)
        io.open(tf, 'w', encoding='utf-8').write(
            json.dumps(tools, ensure_ascii=False))

        p = subprocess.run(
            [PY, LLM_CHAT, '--provider', provider, '--model', model,
             '--messages-file', mf, '--tools-file', tf,
             '--role', 'agent',
             # 自定义模型（界面里加的）需要显式 baseURL
             ] + (['--base', _custom_base_for(provider, model)]
                  if _custom_base_for(provider, model) else []) + [
             '--full-json', '--max-tokens', str(max_tokens),
             '--timeout', str(timeout)],
            capture_output=True, env=build_env(), timeout=timeout + 60)
        out = (p.stdout or b'').decode('utf-8', errors='replace')
        err = (p.stderr or b'').decode('utf-8', errors='replace')
        # FULLJSON 在 stderr
        for line in err.split('\n'):
            if line.strip().startswith('FULLJSON '):
                d = json.loads(line.strip()[len('FULLJSON '):])
                return (d.get('content') or '',
                        d.get('tool_calls') or [],
                        d.get('usage') or {})
        # 没有 FULLJSON，退回纯文本
        if out.strip():
            return out.strip(), [], {}
        raise RuntimeError('模型无输出: %s' % (err[:300] or '(空)'))
    finally:
        for f in (mf, tf):
            if f and os.path.exists(f):
                try:
                    os.remove(f)
                except Exception:
                    pass



def _normalize_tc_id(raw_id, fallback):
    """原样使用 API 返回的 id。

    曾经试过把 call_ 前缀换成 fc_（因为报错里提到 fc_xxx），
    但那样会导致间歇性 "No tool output found" —— 说明代理记的是它原本给的 id。
    结论：不改造，原样回传。
    """
    if not raw_id:
        return fallback
    return raw_id


def resolve_workdir_path(workdir, rel):
    """把模型的路径限制在工作目录内（防 ../ 逃逸）"""
    p = os.path.normpath(os.path.join(workdir, rel))
    wd = os.path.normpath(workdir)
    if not (p == wd or p.startswith(wd + os.sep)):
        raise ValueError('路径越界（只能在工作目录内）: %s' % rel)
    return p


# ---------------------------------------------------------------------------
# 内联代码拦截
#
# 为什么需要：allow 白名单只查命令的第一个词。`python` 在白名单里，
# 于是 `python -c "import os; os.remove(...)"` 照样能跑。
#
# 但要诚实地定位它：**这不是安全边界。**
# 模型完全可以用 write_file 写一个 evil.py 再 `python evil.py`，一样执行任意代码。
# 所以这一步的价值是「减少顺手用 -c 干坏事的机会 + 让命令更可审查」，
# 不是「拦住恶意代码」。真正的留痕靠 audit 日志（见 orch_deliver 的报告）。
# ---------------------------------------------------------------------------
INLINE_CODE_PATTERNS = [
    # 第三批-9：正则要能抓「中间夹了别的选项」的情况，
    #   比如 python -O -c "..."、python -u -c "..."、node --no-warnings -e "..."
    # 写法：在解释器名后面允许任意个「-x」形式的选项，然后才是 -c / -e
    (r'^python\w*(\.exe)?\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*c\b', 'python -c（内联代码）'),
    # python -m 不能一律拦（第四批-8）：`python -m pytest` 是正常用法。
    # 危险的只是特定模块（起服务、调试器、能执行任意代码的）。
    # 改成：只有命中 DANGEROUS_MODULES 才拦，见 check_inline_code 里单独处理。
    (r'^node(\.exe)?\s+(?:--?[A-Za-z-]+\s+)*(?:-e|--eval)\b', 'node -e（内联代码）'),
    (r'^(bash|sh|zsh)(\.exe)?\s+(?:-[A-Za-z]+\s+)*-c\b', 'shell -c（内联命令）'),
    (r'^cmd(\.exe)?\s+(?:/[A-Za-z]\s+)*/c\b', 'cmd /c（内联命令）'),
    # -Command 和它的缩写 -c / -C 都要拦（2026-11-28 补：
    #   原来只匹配全称，`powershell -c "..."` 直接放行 —— 这是 Windows 上最常用的内联写法）
    # `\b` 保证 -c 不会吞掉 -count / -Compress 之类的别的参数
    (r'^powershell(\.exe)?\b.*-(c|C(?:ommand)?)\b', 'powershell -Command（内联命令）'),
    (r'^pwsh(\.exe)?\b.*-(c|C(?:ommand)?)\b', 'pwsh -Command（内联命令）'),
    (r'^perl\s+(?:-[A-Za-z]+\s+)*-e\b', 'perl -e（内联代码）'),
    (r'^ruby\s+(?:-[A-Za-z]+\s+)*-e\b', 'ruby -e（内联代码）'),
]

import re as _re
_INLINE_COMPILED = [(_re.compile(p, _re.IGNORECASE), why) for p, why in INLINE_CODE_PATTERNS]


# ---------------------------------------------------------------------------
# 命令执行：参数化优先（2026-11-27 加，方案 A）
#
# 判据：命令里有 shell 元字符 → 必须用 shell（否则管道/重定向跑不了）；
#       没有 → 用 shlex.split 转 argv，shell=False，这样模型没法靠拼接注入。
#
# ⚠ 这**不是沙箱**。模型仍然可以：
#   · 读 ~/.dsh/.credentials.yaml 里的 API key
#   · 访问网络
#   · 删除工作目录外的文件
#   本机同权限下挡不住这些。这里只做「命令字符串不被拼接利用」。
# ---------------------------------------------------------------------------








def extract_outside_paths(cmd, workdir):
    r"""从命令文本里抽出「看起来在 workdir 外面」的路径。

    为什么需要（第 4 步目标里有这一条，我一开始只做了 workdir 内部快照）：
      目录快照只能看到 workdir 里面的变化。
      模型 `del C:/Users\xxx\important.txt` 这种，快照完全看不到。
      所以从命令文本里静态抽一遍，把「疑似越界」的路径记进审计日志。

    第三批-6 补的三类（四家一致指出漏了）：
      · UNC 路径（\\server\share\...）
      · 单层 ../ 逃逸（上一版要求至少两层）
      · 含空格的引号路径（上一版遇空格就断）

    **局限（必须说清，不然会给人虚假的安全感）：**
      · 只能抓命令行里**字面出现**的路径
      · `open(some_var)` / 拼接 / 环境变量展开，抓不到
      它的作用是「让可疑命令更容易被事后发现」，不是「拦住越界」。
    """
    import re as _re
    wd_abs = os.path.normcase(os.path.abspath(workdir))
    hits = []

    def _add(raw):
        if raw and raw not in hits:
            hits.append(raw)

    def _outside(p):
        """p 是否在 workdir 外。无法判断时保守算「外」。"""
        try:
            if not os.path.isabs(p):
                return True
            return (os.path.normcase(os.path.commonpath([os.path.abspath(p), wd_abs]))
                    != wd_abs)
        except ValueError:
            return True   # 跨盘符 / UNC → 一定在外面
        except Exception:
            return True

    # ① Windows 盘符绝对路径（允许带空格，用引号包起来的也算）
    for m in _re.finditer(r'(?:"|\')(([A-Za-z]:[\\/][^"\']*))(?:"|\')', cmd):
        _add(m.group(1))
    for m in _re.finditer(r'(?<!["\'A-Za-z])[A-Za-z]:[\\/][^\s"\'<>|&;]*', cmd):
        _add(m.group(0).rstrip('.,;)'))

    # ② UNC 路径（第三批-6 补）
    for m in _re.finditer(r'(?:"|\')?(\\\\[^\s"\'<>|&;]+)(?:"|\')?', cmd):
        _add(m.group(1))

    # ③ 单层和多层 ../ 逃逸（第三批-6：原来要求 {2,}，单层漏了）
    for m in _re.finditer(r'(?:\.\.[\\/])+', cmd):
        _add(m.group(0))

    # ④ Unix 绝对路径（补上常见顶层目录，之前只列了 home/root/etc/usr/var/tmp）
    for m in _re.finditer(r'(?<![\w:])/(?:home|root|etc|usr|var|tmp|opt|srv|mnt|proc|sys|dev|bin|sbin)/[^\s"\'<>|&;]*', cmd):
        _add(m.group(0))

    # ⑤ 环境变量形式的外部路径（第三批-6 顺手补：%USERPROFILE% / $HOME）
    for m in _re.finditer(r'(?:%[A-Za-z_][A-Za-z0-9_]*%|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?)[\\/][^\s"\'<>|&;]*', cmd):
        _add(m.group(0))

    # 过滤：真正在 workdir 内的去掉
    out = []
    for h in hits:
        if h.endswith('..') or h.endswith('../') or h.endswith('..\\'):
            out.append(h)          # 相对逃逸无法判断，保留
            continue
        if _outside(h):
            out.append(h)
    return out


# python -m 里这些模块要拦（起服务、调试器、能跑任意代码）
DANGEROUS_MODULES = {
    'http.server', 'smtpd', 'smtp', 'pdb', 'pudb', 'cgi', 'cgitb',
    'webbrowser', 'antigravity', 'idlelib', 'tkinter', 'asynchat',
    'mimetypes_server', 'SimpleHTTPServer', 'CGIHTTPServer',
}
# 这些是正常开发用的（四家评审后：全部 -m 都放行，这份名单保留作参考）
SAFE_MODULES_REFERENCE = {
    'pytest', 'unittest', 'pip', 'venv', 'ensurepip', 'json.tool',
    'compileall', 'py_compile', 'pydoc', 'site', 'platform',
    'timeit', 'cProfile', 'pstats', 'doctest', 'trace', 'pickle',
    'calendar', 'tokenize', 'zipfile', 'tarfile', 'gzip', 'base64',
    'httpx', 'requests', 'smtplib_tool',
}


def check_inline_code(cmd):
    """检查命令是不是内联代码执行。返回 (ok, reason)。

    注意：这个函数只在**模型的 run_cmd** 里用，不用在我自己指定的 verify 上
    —— 我用 `python -c` 写验收命令是合理的，那是我的代码不是模型写的。

    第四批-8 修正：`python -m` 不再一律拦。
      `python -m pytest` / `python -m unittest` / `python -m json.tool` 都是正常用法，
      上一版把它们全拦了是误伤。现在只拦 DANGEROUS_MODULES 里的，
      SAFE_MODULES 里的明确放行（哪怕名字撞上模糊匹配）。
    """
    stripped = cmd.strip()

    # python -m：**不拦**（四家一致建议）。
    #
    # 理由（Opus / Astra / Sol / Fable 都说）：
    #   「在 shell=True 下，python -c、先写 .py 再运行、powershell 都能绕过名单，
    #     所以名单不构成安全边界。」
    #   「我常用 -m pip / -m pytest / -m venv，拦掉这些就没法正常干活。」
    #   「模型可以在 workdir 写 malicious.py 再 python -m malicious」
    #
    # 所以：放行，但**记录**。执行痕迹进审计（run_cmd 记录里能看到完整命令）。
    # 只有最危险的那几个（起 HTTP 服务、调试器）保留拦截 —— 那是防手滑，不是防对抗。
    m = _re.match(r'^python\w*(\.exe)?\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*m\s+(\S+)',
                  stripped, _re.IGNORECASE)
    if m:
        mod = m.group(2).strip().strip('"\'')
        if mod in DANGEROUS_MODULES:
            return False, 'python -m %s（起服务或调试器，容易忘记关）' % mod
        return True, ''    # 其余全部放行（含未知模块）

    # ★ 2026-11-29 减税（实测依据）：
    #
    #   T1（15 行的 calc.py）上跑了 6 轮，其中一轮是这么浪费的：
    #     R2 改完文件 → R3 `python -c "print(add(-3,4))"` **被拒**
    #     → R4 被迫写 check_calc.py → R5 才跑验证
    #   本来 1 轮能做的验证，花了 2 轮。
    #
    #   计时分解证实：模型 5.8s（6 次）+ 工具 0.0s + 本地 0.0s
    #   → 时间全花在「多绕的轮次」上。
    #
    #   ★ 这个限制本来就是「让命令可审查」，不是安全边界
    #     （见本文件 L506-509 自己写的：「这不是安全边界」）。
    #     短内联一眼能审查，长的才难审查 —— 所以按长度分。
    _SHORT_INLINE_MAX = 200   # 字符
    for pat, why in _INLINE_COMPILED:
        if pat.match(stripped):
            if len(stripped) <= _SHORT_INLINE_MAX:
                # 短内联 → 放行（但仍有审计日志留痕）
                return True, ''
            return False, why + '（超过 %d 字符，请写文件）' % _SHORT_INLINE_MAX
    return True, ''


# ---------------------------------------------------------------------------
# 审计日志
#
# 目的：事后能查「模型到底跑了什么」。
# 这是「选 C（不装真隔离）」之后唯一的兜底 —— 挡不住，但留下痕迹。
# ---------------------------------------------------------------------------
_AUDIT_PATH = None
_AUDIT_MODEL = None
_AUDIT_FAILED = 0          # 写失败次数（静默失败要给个信号）
# 内存里的审计记录 —— **这才是可信的那一份**。
# 磁盘上的文件模型能删能改；已经通过 stdout 交出去的改不了。
_AUDIT_MEMORY = []
_AUDIT_MEMORY_MAX = 500    # 上限，防止内存爆掉


def _audit_dir_for(workdir):
    """审计日志放哪 —— **必须在 workdir 外面**。

    ⚠ 上一版放在 <workdir>/.audit.jsonl，四家一致指出这是致命问题：
      被测模型有 workdir 写权限 → 可以删掉、截断、或追加伪造记录
      → 审计和被审计对象在同一信任域，审计价值为零。

    现在的选择顺序：
      ① <workdir 的父目录>/.orch-audit/   —— 跟 workdir 关联，但模型碰不到
      ② 系统临时目录 /orch-audit/        —— 父目录不可写时兜底
    """
    try:
        parent = os.path.dirname(os.path.abspath(workdir))
        d = os.path.join(parent, '.orch-audit')
        os.makedirs(d, exist_ok=True)
        # 试写一下确认真的可写（避免建了目录却写不进去）
        probe = os.path.join(d, '.w')
        with io.open(probe, 'w', encoding='utf-8') as f:
            f.write('x')
        os.remove(probe)
        return d
    except Exception:
        import tempfile
        d = os.path.join(tempfile.gettempdir(), 'orch-audit')
        os.makedirs(d, exist_ok=True)
        return d


def audit_init(workdir, model=''):
    """为这次运行开一个审计日志。返回路径。

    日志文件在 workdir **外面**（见 _audit_dir_for 的说明）。
    文件名带 time 和 workdir 名，避免多次运行互相覆盖。
    """
    global _AUDIT_PATH, _AUDIT_MODEL, _AUDIT_FAILED
    import datetime as _dt

    # 优先用调度器指定的路径（--audit-path）。
    # 为什么不让 agent 自己算（四家一致指出）：
    #   路径由 agent 上报 = 路径在 agent 的控制范围内。
    #   调度器应该决定路径、传给 agent、读的时候也用自己记的值。
    forced = os.environ.get('ORCH_AUDIT_PATH') or ''
    if not forced:
        try:
            # audit_init 的第三个参数（可选）
            forced = getattr(audit_init, '_forced_path', '') or ''
        except Exception:
            forced = ''

    if forced:
        _AUDIT_PATH = os.path.abspath(forced)
        try:
            os.makedirs(os.path.dirname(_AUDIT_PATH) or '.', exist_ok=True)
        except Exception as _e:
            # ★ 2026-11-29 改（P2）：
            #   原来 `pass` —— 目录建不出来，后面写审计会失败，
            #   但错误发生在**别的地方**，排查时会看错地方。
            print('  ⚠ 审计目录建不出来（%s）：%s'
                  % (os.path.dirname(_AUDIT_PATH) or '.', str(_e)[:80]))
    else:
        d = _audit_dir_for(workdir)
        wdname = os.path.basename(os.path.abspath(workdir)) or 'root'
        stamp = _dt.datetime.now().strftime('%Y%m%d-%H%M%S')
        _AUDIT_PATH = os.path.join(d, '%s-%s.jsonl' % (wdname, stamp))

    _AUDIT_MODEL = model
    reset_audit()
    return _AUDIT_PATH


def audit_write(kind, payload):
    """记一条审计。返回 True/False（磁盘副本是否写成功）。

    **内存那份永远成功**（除非内存满了），磁盘那份可能失败。
    为什么要两份：磁盘上的模型能删改，内存里的随 stdout 交出去改不了。
    调用方应该以 get_audit_log() 拿到的为准，文件只当给人看的副本。
    """
    global _AUDIT_FAILED
    import datetime as _dt
    rec = {
        'ts': _dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3],
        'kind': kind,
        'model': _AUDIT_MODEL,
    }
    rec.update(payload)

    # ① 内存（可信那份）
    if len(_AUDIT_MEMORY) < _AUDIT_MEMORY_MAX:
        _AUDIT_MEMORY.append(rec)
    elif len(_AUDIT_MEMORY) == _AUDIT_MEMORY_MAX:
        _AUDIT_MEMORY.append({'kind': '_truncated',
                              'note': '超过 %d 条，后续不再记录到内存' % _AUDIT_MEMORY_MAX})

    # ② 实时输出到 stdout —— 这是「交出去就收不回来」的那一份。
    # 即使后面 --out 没写、磁盘文件被删、进程崩了，父进程也已经收到了。
    try:
        print('[AUDIT] ' + json.dumps(rec, ensure_ascii=False), flush=True)
    except Exception as _e_audit:
        # ★ 2026-11-29（按 SOL 的分级框架，这是 8 处里唯一「该修」的两处之一）：
        #
        #   上面那段注释写得很清楚：「这是『交出去就收不回来』的那一份」。
        #   也就是说：审计记录靠 stdout 传给父进程。
        #   如果 print 都失败了（管道断了/BrokenPipe/编码错），
        #   那这条记录**根本没有交出去** —— 而原来纯 pass。
        #
        #   ★ 为什么只能写 stderr 而不是重试：stdout 已经不可用，
        #     这时候能用的通道只剩 stderr 和内存。
        sys.stderr.write(
            '[orch_agent] 严重：审计记录写 stdout 失败（%s: %s）。'
            '这条记录没有交出去。\n'
            % (type(_e_audit).__name__, str(_e_audit)[:100]))

    # ③ 磁盘（副本，可能被模型删改 —— 所以不作为可信来源）
    if not _AUDIT_PATH:
        return False
    try:
        with io.open(_AUDIT_PATH, 'a', encoding='utf-8', newline='\n') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        return True
    except Exception as e:
        _AUDIT_FAILED += 1
        sys.stderr.write('[audit] 写审计文件失败（第 %d 次）: %s: %s\n'
                         % (_AUDIT_FAILED, type(e).__name__, str(e)[:100]))
        return False


def get_audit_log():
    """拿内存里的审计记录 —— **这份是可信的**（已经离开模型的控制范围）。"""
    return list(_AUDIT_MEMORY)


def reset_audit():
    """清空内存审计（每次运行开始/结束各调一次，避免跨任务串）。"""
    global _AUDIT_MEMORY, _AUDIT_FAILED
    _AUDIT_MEMORY = []
    _AUDIT_FAILED = 0


def audit_status():
    """审计的健康状态。调用方拿这个判断「没记录」还是「记失败」。"""
    return {
        'path': _AUDIT_PATH,
        'model': _AUDIT_MODEL,
        'failed_writes': _AUDIT_FAILED,
        'healthy': _AUDIT_FAILED == 0,
    }


def exec_tool(name, args, workdir, allowed_cmds):
    """执行一个工具调用，返回 (结果字符串, 是否出错)

    2026-11-28 拆过：工具分支（read_file / grep / read_result / write_file / list_dir /
    see_image / run_cmd）各自搬成 _tool_xxx 函数。原来这个函数 168 行，
    现在只做 dispatch —— 改某个工具时不用在 168 行里找。
    """
    try:
        # ★ 2026-11-29（第 2 步）：统一过一道「大结果存档」
        #   小结果原样返回；存档失败时保留原文（SOL 要求）。
        _r = _exec_tool_inner(name, args, workdir, allowed_cmds)
        _text, _is_err = _r
        if (not _is_err and isinstance(_text, str)
                and len(_text) > RESULT_BUDGET):
            _ph = _archive_result(name, args, _text)
            if _ph:
                return _ph, False
        return _r
    except subprocess.TimeoutExpired:
        return '命令超时（300 秒）', True
    except Exception as e:
        return '%s: %s' % (type(e).__name__, e), True


def _exec_tool_inner(name, args, workdir, allowed_cmds):
    """真正的 dispatch（exec_tool 的主体）。"""
    try:
        if name == 'read_file':
            return _tool_read_file(args, workdir)
        if name == 'grep':
            return _tool_grep(args, workdir)
        if name == 'read_result':
            return _tool_read_result(args, workdir)
        if name == 'write_file':
            return _tool_write_file(args, workdir)
        if name == 'list_dir':
            return _tool_list_dir(args, workdir)
        if name == 'see_image':
            return _tool_see_image(args, workdir)
        if name == 'run_cmd':
            return _tool_run_cmd(args, workdir, allowed_cmds)
        return '未知工具: %s' % name, True
    except subprocess.TimeoutExpired:
        return '命令超时（300 秒）', True
    except Exception as e:
        return '%s: %s' % (type(e).__name__, e), True


def _tool_read_file(args, workdir):
    """读文件的一段。

    ★ 2026-11-29 改（SOL 的核心建议）：
      「内容在第一次读取时就少进上下文，而不是完整进入以后再付费判断怎么删。」

      原来的问题是 `lim = int(args.get('limit') or len(lines))` ——
      **默认读全文**。一个 500 行的文件，一次就读 500 行进上下文。

      现在默认只读 DEFAULT_READ_LINES 行。要看更多就传 limit/offset。

    ★ SOL 第二条硬要求：
      「不要偷偷截断，也不要把部分内容包装成『全文』。」
      → 返回值必须明确说：共几行、本次给了哪段、**未返回哪段**、怎么继续读。
    """
    p = resolve_workdir_path(workdir, args.get('path', ''))
    if not os.path.exists(p):
        return '文件不存在: %s' % args.get('path'), True
    if os.path.isdir(p):
        return '这是一个目录，用 list_dir', True

    all_lines = io.open(p, encoding='utf-8',
                        errors='replace').read().split('\n')
    total = len(all_lines)

    # offset 从 1 起，钳到合法范围
    try:
        off = int(args.get('offset') or 1) - 1
    except (TypeError, ValueError):
        return 'offset 必须是整数', True
    off = max(0, min(off, max(0, total - 1)))

    # limit：没给就用默认；给了就钳到合法
    raw_lim = args.get('limit')
    # ★ 注意：0 **不是**「用默认」，是无效输入 —— 要明确报错。
    #   我第一版把 0 和 None 一起当「没给」，结果 limit=0 静默用了默认值，
    #   模型会以为自己指定了 0 却读到 400 行。
    if raw_lim is None or raw_lim == '':
        lim = DEFAULT_READ_LINES
    else:
        try:
            lim = int(raw_lim)
        except (TypeError, ValueError):
            return 'limit 必须是整数', True
        if lim <= 0:
            return 'limit 必须 > 0（你要读多少行？）', True

    end_idx = min(total, off + lim)
    seg = all_lines[off:end_idx]
    text = '\n'.join(seg)

    # 单次字符上限（防超长行）
    if len(text) > MAX_READ:
        # ★ 减税：压成一行（原来那句 39 字符）
        text = text[:MAX_READ] + '\n[char-truncated at %d]' % MAX_READ

    shown_end = off + len(seg)

    # ★ 2026-11-29 减税（Astra 的判据：「只保留会改变下一步决策的信息」）：
    #
    #   改前：
    #     全文 → [calc.py 共 15 行 —— 以下是**全文**]        ← 27 字符纯噪音
    #     截断 → [a.py 共 500 行 · 本次返回第 1-400 行 · **未返回**：...]
    #            [继续读：read_file(path="a.py", offset=401, limit=400)]
    #                                                    ← 70+ 字符两行
    #
    #   改后：
    #     全文 → （什么都不加）                              ← 模型看到内容就是全部
    #     截断 → [lines 1-400/500; truncated; request 401-500] ← 45 字符一行
    #
    #   ★ 为什么全文可以完全不加：模型能看到「内容到这里就结束了」，
    #     它不需要我告诉它「这是全文」—— 那是在替它做它自己能做的判断。
    #   ★ 为什么截断必须留：SOL 的硬要求「不要偷偷截断」。
    #     不留标记，模型会以为文件就这么长。
    if off == 0 and shown_end >= total:
        # 全文 —— 不加任何头
        head = ''
    else:
        # 截断 —— 压成一行（Astra 给的格式）
        _parts = ['lines %d-%d/%d' % (off + 1, shown_end, total),
                  'truncated']
        if shown_end < total:
            _parts.append('request %d-%d'
                          % (shown_end + 1,
                             min(total, shown_end + DEFAULT_READ_LINES)))
        if off > 0:
            _parts.append('before %d'
                          % max(1, off - DEFAULT_READ_LINES + 1))
        head = '[' + '; '.join(_parts) + ']\n'

    return head + text, False
def _tool_grep(args, workdir):
    """在一个文件或目录里找匹配的行，返回「文件:行号: 内容」。

    ★ 2026-11-29 加（SOL 的建议）：
      「加 grep(pattern, path) 工具，让模型能精确定位而不是读整个文件。」

    ★ 为什么用普通字符串而不是正则：
      模型给的正则经常写错（转义、括号），写错了就**什么都找不到**，
      它还以为「文件里没有」。普通字符串最不容易出错。

    ★ 为什么命中要限 80 条：
      不然一个常见词（比如「def」）会把整个文件倒出来 ——
      那就等于又读了一遍全文，白干。
    """
    pat = args.get('pattern') or ''
    if not pat:
        return 'grep 需要 pattern 参数', True
    rel = args.get('path') or '.'
    p = resolve_workdir_path(workdir, rel)
    if not os.path.exists(p):
        return '路径不存在: %s' % rel, True

    ign = bool(args.get('ignore_case'))
    needle = pat.lower() if ign else pat

    hits = []
    scanned = 0
    unreadable = []          # ★ 读不到的文件（2026-11-29 加）
    MAX_HITS = 80
    SKIP_DIRS = {'node_modules', '.git', '__pycache__', '.orch-audit'}

    def _scan_file(fp, shown_name):
        nonlocal scanned
        try:
            with io.open(fp, encoding='utf-8', errors='replace') as fh:
                for ln, line in enumerate(fh, 1):
                    scanned += 1
                    hay = line.lower() if ign else line
                    if needle in hay:
                        hits.append('%s:%d: %s'
                                    % (shown_name, ln,
                                       line.rstrip()[:200]))
                        if len(hits) >= MAX_HITS:
                            return True
        except Exception as _e:
            # ★ 2026-11-29 改（SOL 的判据 P1）：
            #   原来这里是 `pass` —— 读文件失败 = 静默跳过 = 模型以为
            #   「这个文件里没有」，而真实情况是「文件根本没读到」。
            #   这是「错误结果被当成成功结果」的典型。
            #   现在：记下文件名，在返回结果里明说。
            unreadable.append('%s（%s）' % (shown_name, str(_e)[:60]))
        return False

    hit_limit = False
    if os.path.isfile(p):
        hit_limit = _scan_file(p, rel)
    else:
        for root, dirs, files in os.walk(p):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in sorted(files):
                fp = os.path.join(root, f)
                try:
                    if os.path.getsize(fp) > 2_000_000:
                        continue
                except OSError:
                    continue
                shown = os.path.relpath(fp, p)
                if _scan_file(fp, shown):
                    hit_limit = True
                    break
            if hit_limit:
                break

    if not hits:
        _msg = ('没找到 %r（扫了 %d 行）—— '
                '检查一下大小写，或者用更短的片段' % (pat, scanned))
        # ★ 2026-11-29 加：读不到的文件必须说出来，否则模型以为「文件里没有」
        if unreadable:
            _msg += (chr(10) + chr(10) + '[注意] 有 %d 个文件读不到，结果可能不全：'
                     + chr(10) + '  ' + (chr(10) + '  ').join(unreadable[:10]))
        return _msg, False

    out = ['找到 %d 处（扫了 %d 行）' % (len(hits), scanned), '']
    out.extend(hits)
    # ★ 2026-11-29 加：读不到的文件要说出来（结果可能不全）
    if unreadable:
        out.append('')
        out.append('[注意] 有 %d 个文件读不到，结果可能不全：' % len(unreadable))
        for _u in unreadable[:10]:
            out.append('  ' + _u)
    if hit_limit:
        out.append('')
        out.append('…（命中太多，只列了前 %d 条 —— 用更精确的 pattern）'
                   % MAX_HITS)
    return '\n'.join(out), False


def _tool_write_file(args, workdir):
    """orch_agent 的一个工具分支（2026-11-28 从 exec_tool 抽出来）"""
    p = resolve_workdir_path(workdir, args.get('path', ''))
    os.makedirs(os.path.dirname(p) or workdir, exist_ok=True)
    content = args.get('content') or ''
    io.open(p, 'w', encoding='utf-8', newline='').write(content)
    # ★ 2026-11-29 减税：去掉「（N 字符 / M 行）」
    #   那个信息对「下一步做什么」没有影响 —— 模型已经知道自己写了什么。
    #   Astra：「只保留会改变模型下一步决策的信息。」
    return '已写入 %s' % args.get('path'), False



def _tool_list_dir(args, workdir):
    """orch_agent 的一个工具分支（2026-11-28 从 exec_tool 抽出来）"""
    p = resolve_workdir_path(workdir, args.get('path') or '.')
    if not os.path.isdir(p):
        return '不是目录: %s' % args.get('path'), True
    items = sorted(os.listdir(p))
    out = []
    for it in items[:200]:
        fp = os.path.join(p, it)
        if os.path.isdir(fp):
            out.append(it + '/')
        else:
            out.append('%s  (%d B)' % (it, os.path.getsize(fp)))
    return '\n'.join(out) or '(空目录)', False



def _tool_see_image(args, workdir):
    """orch_agent 的一个工具分支（2026-11-28 从 exec_tool 抽出来）"""
    # 调 orch_vision.py（走 vision 槽位，默认本地 qwen3-vl）
    # 为什么不直接发像素给模型：它的上下文是纯文本，
    # 只能通过「另一个模型写的描述」间接看到图。
    p_img = resolve_workdir_path(workdir, args.get('path', ''))
    if not os.path.exists(p_img):
        return '图片不存在: %s' % args.get('path'), True
    q = (args.get('question') or '').strip() or '描述这张图里有什么。'
    try:
        py = sys.executable
        vision_script = os.path.join(os.path.dirname(
            os.path.abspath(__file__)), 'orch_vision.py')
        r = subprocess.run(
            [py, '-u', vision_script, '--image', p_img,
             '--task', q, '--json'],
            capture_output=True, timeout=300, env=build_env())
        raw = (r.stdout or b'').decode('utf-8', 'replace').strip()
        if not raw:
            err = (r.stderr or b'').decode('utf-8', 'replace')[:200]
            return '看图失败（没有输出）: %s' % err, True
        import json as _json
        try:
            d = _json.loads(raw.split('\n')[-1])
        except Exception:
            return raw[:2000], False
        if d.get('error'):
            return '看图失败: %s' % str(d['error'])[:300], True
        txt = (d.get('text') or '').strip()
        model_used = d.get('model') or '?'
        secs = d.get('seconds') or 0
        audit_write('see_image', {
            'path': args.get('path'), 'model': model_used,
            'seconds': secs, 'chars': len(txt),
        })
        return ('[图 %s，用 %s 看的，%.1f 秒]\n%s'
                % (args.get('path'), model_used, secs, txt)), False
    except subprocess.TimeoutExpired:
        return '看图超时（300 秒）', True
    except Exception as e:
        return '看图出错: %s' % str(e)[:200], True




# ---------------------------------------------------------------------------
# 工具输出压缩（2026-11-29 加，SOL 的方案）
#
# ★ SOL 的原话：「做『可逆的机械压缩』，不要做不可逆的语义删减。」
#
# ★ 为什么不能「全过只留汇总」（它列了 5 种例外）：
#   · 模型需要确认某个特定测试是否被执行
#   · 测试被 skip / xfail / 过滤器跳过
#   · 测试名称本身带重要信息
#   · 有 warning 但退出码是 0
#   · 实际运行的不是预期目录或测试集合
#
# ★ 所以这里只做两件**机械**事：
#   ① 连续重复行合并（`PASSED` ×14 → `PASSED ×14`）
#   ② 超长时留「头 + 失败行 + 尾」，中间省略
#
#   ★ 被省略的部分进结果存档 → 给 result_id → 可以取回。
# ---------------------------------------------------------------------------

# 失败/异常相关的关键词（SOL 给的清单 + 我补的两个中文）
_ERR_KEYWORDS = (
    'error', 'failed', 'failure', 'traceback', 'assert',
    'exception', 'warning', 'denied', 'not found', 'no such file',
    '错误', '失败', '异常', '找不到',
)


def _merge_repeat_lines(text, min_repeat=3):
    """连续相同的行合并：A\nA\nA\nA → A ×4。

    ★ 为什么安全：完全相同的行重复，信息量就是「重复了几次」。
    ★ 为什么 min_repeat=3：2 次重复很常见（比如两行空行），不值得合并。
    """
    import collections
    lines = text.split('\n')
    out = []
    i = 0
    while i < len(lines):
        cur = lines[i]
        j = i + 1
        while j < len(lines) and lines[j] == cur:
            j += 1
        n = j - i
        if n >= min_repeat and cur.strip():
            out.append('%s   ×%d（连续重复，已合并）' % (cur, n))
        else:
            out.extend(lines[i:j])
        i = j
    return '\n'.join(out)


def _is_err_line(line):
    low = line.lower()
    return any(k in low for k in _ERR_KEYWORDS)


def _compress_cmd_output(cmd, out, rc, max_chars=2000, head=12, tail=12):
    """压缩 run_cmd 的输出。返回 (compressed_text, omitted_chars)。

    ★ 参数（SOL 建议 1000-2000，取 2000）：
      max_chars —— 超过这个长度才压缩
      head/tail —— 头尾各留几行

    ★ 压缩规则（机械，不判断语义）：
      ① 先合并连续重复行（这一步总是做）
      ② 还是超长 → 留「头 head 行 + 所有失败行 + 尾 tail 行」
      ③ 中间省略的字符数报出来
    """
    if not out:
        return out, 0

    # ① 总是先合并重复行（这一步对小输出也无害）
    merged = _merge_repeat_lines(out)

    if len(merged) <= max_chars:
        return merged, 0

    # ② 超长：留头 + 失败行 + 尾
    lines = merged.split('\n')
    n = len(lines)

    # 找出所有失败行（最多取 30 条，免得失败行本身泛滥）
    err_lines = []
    for idx, line in enumerate(lines):
        if _is_err_line(line):
            err_lines.append(idx)
            if len(err_lines) >= 30:
                break

    # 组装：头 + 中间失败行 + 尾
    keep = set()
    for i in range(min(head, n)):
        keep.add(i)
    for i in range(max(0, n - tail), n):
        keep.add(i)
    for i in err_lines:
        keep.add(i)

    # 按顺序输出，跳过的段落标明省略
    result = []
    prev = -1
    for i in sorted(keep):
        if i > prev + 1:
            skipped = i - prev - 1
            if skipped > 0:
                result.append('[跳过 %d 行]' % skipped)
        result.append(lines[i])
        prev = i
    if prev < n - 1:
        result.append('[跳过 %d 行]' % (n - 1 - prev))

    compressed = '\n'.join(result)
    omitted = len(merged) - len(compressed)

    # 如果压缩后反而更长（比如每行都短、失败行太多），退回截断
    if len(compressed) >= len(merged):
        compressed = merged[:max_chars] + '\n…（已截断）'
        omitted = len(merged) - len(compressed)

    return compressed, omitted


def _tool_run_cmd(args, workdir, allowed_cmds):
    """orch_agent 的一个工具分支（2026-11-28 从 exec_tool 抽出来）"""
    cmd = (args.get('cmd') or '').strip()
    if not cmd:
        audit_write('run_cmd_refused', {
            'cmd': '', 'cwd': workdir, 'reason': 'empty_cmd',
        })
        return 'cmd 为空', True
    # 去掉 .exe 后缀 —— 必须用 endswith 判断，不能用 rstrip！
    # rstrip('.exe') 是按「字符集合」删：'node' → 'nod'，'core' → 'cor'
    # （这是原有代码里的老 bug：node 命令一直跑不了，因为 'nod' != 'node'）
    _first_raw = cmd.split()[0].lower()
    first = _first_raw[:-4] if _first_raw.endswith('.exe') else _first_raw
    allow = [x.strip().lower() for x in allowed_cmds if x.strip()]
    if not any(first == a or first.endswith('\\' + a) or first.endswith('/' + a)
               for a in allow):
        # 被拒绝也是一种执行尝试，必须留痕（原来这里直接 return，审计里看不到）
        audit_write('run_cmd_refused', {
            'cmd': cmd, 'cwd': workdir,
            'reason': 'not_in_allowlist',
            'allow': allow,
        })
        return ('命令不在白名单（允许: %s）。收到了: %s'
                % (', '.join(allow), cmd[:80])), True

    # 内联代码检查（白名单过了才查 —— 顺序反了会给「不在白名单」的误导错误）
    # 诚实定位：这不是安全边界，你仍可以写文件再执行。
    # 它只做两件事：减少顺手用 -c、让命令更可审查。
    inline_ok, inline_why = check_inline_code(cmd)
    if not inline_ok:
        audit_write('run_cmd_refused', {
            'cmd': cmd, 'cwd': workdir,
            'reason': 'inline_code',
            'detail': inline_why,
        })
        return ('拒绝：%s。\n'
                '请把代码写到文件里再运行 —— 例如先 write_file 写 xxx.py，'
                '再 run_cmd "python xxx.py"。\n'
                '（注意：这不是安全边界，你仍可以写任意脚本。'
                '这一步只是让命令可审查、减少内联执行。）' % inline_why), True
    # 审计：跑之前记一条。顺带静态扫一遍「疑似越界的路径」——
    # 目录快照看不到 workdir 外面，这一条是补那个缺口。
    _outside = extract_outside_paths(cmd, workdir)
    audit_write('run_cmd_start', {
        'cmd': cmd, 'cwd': workdir,
        'outside_paths': _outside,
        'outside_warning': (
            '命令里出现了 workdir 外的路径（静态抽取，可能不全）'
            if _outside else ''
        ),
    })
    # 在 cmd.exe / bash 语义下跑
    try:
        # 参数化优先：没元字符就用 argv（防注入），有才走 shell
        _shelled = []

        def _note_shell(c):
            _shelled.append(c)

        rc, _o, _e, _used_shell = run_command(
            cmd, workdir, build_env(), 300, on_shell=_note_shell, audit=audit_write)
        out = (_o + _e).decode('utf-8', errors='replace')
        # 走 shell 的审计已经在 orch_env.run_command 里记了（kind=run_cmd_uses_shell，
        # 带 reason 说明是元字符还是拆不开）。这里不再重复记一条。
    except subprocess.TimeoutExpired:
        audit_write('run_cmd_timeout', {'cmd': cmd, 'cwd': workdir,
                                        'timeout': 300})
        raise
    # ★ 2026-11-29 改（SOL 的方案）：
    #   原来：out = out[:MAX_CMD_OUT] + '…（已截断）'
    #     → **只留前 6000 字符**，失败的堆栈如果在后面就全丢了。
    #   现在：可逆的机械压缩 —— 合并重复行 + 留「头 + 失败行 + 尾」。
    _raw_len = len(out)
    out, _omitted = _compress_cmd_output(cmd, out, rc)
    if _omitted > 0:
        # 原文进结果存档（超 RESULT_BUDGET 才存，否则就地保留）
        out = out + '\n[压缩：省略 %d 字符（原文见下方 result_id，如有）]' % _omitted
    # 审计：跑完记一条（含退出码和输出长度，不存全文免得日志爆掉）
    audit_write('run_cmd_done', {
        'cmd': cmd, 'exit': rc,
        'out_len_raw': _raw_len, 'out_len_sent': len(out),
        'out_head': out[:300],
    })
    return 'exit=%d\n%s' % (rc, out or '(无输出)'), rc != 0




def _state_path(workdir, explicit):
    return explicit or os.path.join(workdir, '.orch_agent_state.json')


def load_state(path, model, workdir):
    """读回上次进度。返回 (messages, rounds, t0, nudges, tin, tout) 或 None"""
    if not os.path.exists(path):
        return None
    try:
        d = json.loads(io.open(path, encoding='utf-8').read())
    except Exception:
        return None
    # 校验是不是同一个任务
    if d.get('model') != model:
        print('  ⚠ 状态文件的模型是 %r，本次是 %r → 不恢复' % (d.get('model'), model))
        return None
    if os.path.normpath(d.get('workdir') or '') != os.path.normpath(workdir):
        print('  ⚠ 状态文件的工作目录不同 → 不恢复')
        return None
    msgs = d.get('messages') or []
    if not msgs:
        return None
    return (msgs, int(d.get('rounds') or 0), d.get('t0_iso'),
            int(d.get('nudges') or 0), int(d.get('tin') or 0), int(d.get('tout') or 0))


def save_state(path, model, workdir, messages, rounds, t0_iso, nudges, tin, tout,
               stop_reason='running'):
    """把当前进度落盘。原子写（先写 .tmp 再替换），避免半截文件"""
    try:
        d = {
            'model': model,
            'workdir': workdir,
            'rounds': rounds,
            't0_iso': t0_iso,
            'nudges': nudges,
            'tin': tin,
            'tout': tout,
            'stop_reason': stop_reason,
            'saved_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'messages': messages,
        }
        # 原子写：同目录临时文件 + fsync + os.replace
        # 为什么不能先 os.remove 再 os.rename：两步之间崩溃会让状态文件**整个消失**
        # （不是半截），--resume 就彻底没得救了。os.replace 是原子的，无中间态。
        import tempfile
        d_abs = os.path.dirname(os.path.abspath(path))
        fd, tmp = tempfile.mkstemp(
            prefix=os.path.basename(path) + '.', suffix='.tmp', dir=d_abs)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(d, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
        return True
    except Exception as e:
        print('  ⚠ 状态落盘失败: %s' % str(e)[:120])
        return False


def _contexts_root():
    """上下文归档的根目录：~/.dsh/orch-contexts

    ★ 为什么不放 workdir：workdir 里有被测模型在写，它能删能改。
      归档必须放在**模型碰不到**的地方，否则「事后能看」就是假的。
    """
    try:
        import orch_config as _c
        home = _c.DSH_HOME
    except Exception:
        home = os.path.join(os.path.expanduser('~'), '.dsh')
    return os.path.join(home, 'orch-contexts')


def archive_context(job_id, model, provider, workdir, messages,
                    stop_reason, rounds, seconds, tin, tout,
                    conclusion=None, mode='sync'):
    """把一个任务的完整对话历史归档到 ~/.dsh/orch-contexts/<job_id>/。

    ★ 2026-11-29 新增（用户的 C 方案的基础）：
      用户要「每个模型的历史上下文单独存起来，能自由选择删除和保留」，
      还要「带历史起新任务」（C 方案）—— 那就必须先可靠地存下来。

    ★ 为什么不在 workdir 里（这是现在 .orch_agent_state.json 的问题）：
      workdir 里有被测模型在写，它能删能改。
      归档必须放**模型碰不到**的地方。

    ★ 为什么按 job_id 分目录（这是现在每次覆盖的问题）：
      现在所有任务共用 <workdir>/.orch_agent_state.json → 只留最后一次。
      按 job_id 分目录 → 不同任务互不覆盖。

    返回：归档目录路径；失败返回 None（但**不静默** —— 会打 stderr）。
    """
    if not messages:
        return None

    # 没有 job_id 时用「时间戳-模型名」兜底（直接跑 orch_agent.py 的情况）
    if not job_id:
        import time as _t
        _safe_model = (model or 'unknown').replace('/', '_').replace(':', '-')
        job_id = _t.strftime('%Y%m%d-%H%M%S-') + _safe_model[:32]

    root = _contexts_root()
    d = os.path.join(root, job_id)
    try:
        os.makedirs(d, exist_ok=True)
    except Exception as e:
        sys.stderr.write('[orch_agent] 归档失败：建不了目录 %s（%s）\n'
                         % (d, str(e)[:100]))
        return None

    # ---- messages.json（完整对话）----
    msgs_path = os.path.join(d, 'messages.json')
    try:
        import tempfile as _tf
        fd, tmp = _tf.mkstemp(prefix='messages.', suffix='.tmp', dir=d)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump({'schema_version': 1, 'messages': messages},
                          f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, msgs_path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
    except Exception as e:
        sys.stderr.write('[orch_agent] 归档失败：写不了 messages.json（%s）\n'
                         % str(e)[:100])
        return None

    # ---- meta.json（轻量索引，列表页只读这个）----
    try:
        # ★ 2026-11-29 修（实测发现 list 里任务列显示「开始吧。」）：
        #   真正的任务描述在 **system** 里（由 orch_deliver 传的 --task 生成），
        #   而 user 第一条永远是「开始吧。」—— 用它当 preview 是错的。
        #   优先 system，退而用第一条 user（老行为兜底）。
        _task = ''
        for m in messages:
            if m.get('role') == 'system':
                _c = (m.get('content') or '').strip()
                if _c:
                    _task = _c[:200]
                    break
        if not _task:
            for m in messages:
                if m.get('role') == 'user':
                    _task = (m.get('content') or '')[:200]
                    break
        meta = {
            'schema_version': 1,
            'job_id': job_id,
            'model': model,
            'provider': provider,
            'task_preview': _task,
            'workdir': workdir,
            'stop_reason': stop_reason,
            'rounds': rounds,
            'seconds': seconds,
            'tokens': {'in': tin, 'out': tout},
            'conclusion': conclusion,
            'mode': mode,
            'messages_count': len(messages),
            'messages_bytes': os.path.getsize(msgs_path),
            'archived_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        }
        io.open(os.path.join(d, 'meta.json'), 'w',
                encoding='utf-8', newline='\n').write(
            json.dumps(meta, ensure_ascii=False, indent=2))
    except Exception as e:
        # meta 写不了不算致命（messages 已经存好了，能用 show 看）
        sys.stderr.write('[orch_agent] 提示：归档的 meta.json 写失败（%s）\n'
                         % str(e)[:100])

    return d


def _iso_to_ts(iso):
    """ISO 时间串 → 时间戳；解析不了就返回 None"""
    if not iso:
        return None
    try:
        import datetime as _dt
        return _dt.datetime.strptime(iso, '%Y-%m-%d %H:%M:%S').timestamp()
    except Exception:
        return None


def _custom_base_for(provider, model):
    """查 orch_models 里有没有这个自定义模型。返回 baseURL 或 None。

    为什么要这个：split_model 是按模型名前缀硬编码的
    （claude*/glm*/gemini*/默认 provider），
    用户自己加的 provider（比如 myapi）不在里面，会被兜底成 provider 然后调不通。
    所以先问一下注册表。
    """
    try:
        import orch_models as _om
        args = _om.get_call_args(provider, model)
        if args and args.get('base'):
            return args['base']
    except Exception as _e:
        # ★ 2026-11-29 改（P3）：
        #   原来 `pass` —— 注册表查不了时返回 None，
        #   上层会兜底成默认 baseURL，然后调不通，用户不知道真因。
        print('  ⚠ 查注册表失败（按默认 baseURL 兜底）：%s' % str(_e)[:100])
    return None


def split_model(spec):
    """拆 model 规格 → (provider, model)。

    支持三种写法：
        provider:model           明确指定（如 myapi:gpt-4o-mini）
        model                    按前缀猜（claude*→provider / glm*→glm / …）
    """
    if ':' in spec:
        i = spec.index(':')
        return spec[:i], spec[i + 1:]
    m = spec.lower()
    if m.startswith('claude') or 'opus' in m or 'fable' in m or 'haiku' in m:
        return 'provider', spec
    if m.startswith('glm'):
        return 'glm', spec
    if m.startswith('gemini'):
        return 'gemini', spec
    return 'provider', spec
# 启动时记下父进程 PID（后面每轮检查它还活不活）
# ★ 2026-11-29：Windows 上父进程死了 Windows 不会杀子进程，
#   agent 会变孤儿继续烧 token。每 3 轮查一次这个 PID。
_ORIG_PPID = os.getppid()


def main():
    ap = argparse.ArgumentParser(description='通用 agent 循环')
    ap.add_argument('--model', required=True, help='模型，如 your-model 或 provider:model')
    ap.add_argument('--workdir', required=True, help='工作目录（模型只能在这里读写）')
    ap.add_argument('--task', default=None)
    ap.add_argument('--task-file', default=None)
    _cfg_mode = 'continue'
    try:
        import orch_config as _oc
        _cfg_mode = _oc.context_mode()
    except Exception as _e_cfg2:
        # ★ 2026-11-29（同 SOL 框架）：读配置失败用默认值是对的，
        #   但**必须说出来** —— 用户改了 contextMode 却因异常没生效，他不会知道。
        sys.stderr.write(
            '[orch_agent] 提示：读不到 contextMode（%s: %s），'
            '用默认 continue。\n'
            % (type(_e_cfg2).__name__, str(_e_cfg2)[:80]))
    ap.add_argument('--parent-pid', type=int, default=None,
                    help='祖父进程 PID（orch_deliver 的父，通常是 DSH）。'
                         '给了就每轮检查它 —— DSH 被关掉时 agent 会自己停。')
    ap.add_argument('--status-id', default=None,
                    help='任务 id（由 orch_deliver 传入）。'
                         '给了就能被面板「停止」—— 每轮开头检查一次取消标记。'
                         '不给则完全没有取消能力（老行为不变）。')
    ap.add_argument('--context-mode', default=_cfg_mode,
                    choices=['fresh', 'continue'],
                    help='任务内部的对话粒度。continue（默认）=累积历史，做同一件工作时连贯；'
                         'fresh=每轮清空，只在完全无状态的活上用。'
                         '注意：任务之间本来就是新会话（每次调用是独立进程），'
                         '所以「做完一件工作就新开」是默认行为，不用切。')
    # ★ 2026-11-28 修（指出的深层问题）：
    #
    #   的判断：「之前用 fresh 不是目的是为了一轮出结果吗？」
    #
    #   对。fresh 的设计意图是「每轮重建上下文」——
    #   它隐含假设是**任务不需要跨轮记忆**（办事型，一轮或几轮做完）。
    #   而 --max-rounds 的默认值原来是硬编码的 **40**。
    #
    #   于是 `fresh + 40` 这个组合等于：
    #     40 次「重新理解任务」→ 每次都重读同样的文件 → 卡死循环
    #   实测：40 轮里 read_file 同一个测试文件 78 次，一次都没写。
    #
    #   而 `continue + 40` 是正常的（累积历史，模型记得上一轮做了什么）。
    #   实测同一个任务：5-6 轮就做完，verified_pass。
    #
    #   → 所以不是「fresh 不好」，是**两种模式该配不同的轮数上限**：
    #       fresh    ：轮数要小（每轮都是重新理解，多了就是浪费）
    #       continue ：轮数可以大（累积历史，多几轮是加深）
    #   用户显式传了就听用户的。
    ap.add_argument('--max-rounds', type=int, default=None,
                    help='最多几轮。不写时按 context-mode 定默认：'
                         'fresh=8（每轮重建，多了浪费）/ continue=40（累积历史）')
    ap.add_argument('--max-seconds', type=int, default=1800)
    ap.add_argument('--max-tokens', type=int, default=900000)
    ap.add_argument('--min-seconds', type=int, default=0,
                    help='最少跑多少秒（没到就说 done 也会被推回去继续）；0 = 不限制')
    ap.add_argument('--max-nudges', type=int, default=5,
                    help='最多推回去几次（防止模型一直说 done 导致死循环）')
    ap.add_argument('--no-trim', action='store_true',
                    help='不裁剪上下文（默认会裁到 --max-ctx-tokens 以内）。'
                         '调试或排查「裁完模型忘了前面做了什么」时用。')
    ap.add_argument('--max-ctx-tokens', type=int, default=110000,
                    help='每轮发给模型的上下文上限（token）。'
                         '默认 110000 —— 比常见窗口（128K/200K）留了输出余量。')
    ap.add_argument('--allow', default='python,g++,gcc,node')
    ap.add_argument('--out', default=None, help='把完整记录写到这个 json')
    ap.add_argument('--audit-path', default='',
                    help='执行记录的写入路径。由调度器决定 —— '
                         '不传的话自己算一个（向后兼容）')
    ap.add_argument('--state', default=None,
                    help='中断恢复用的状态文件（默认 <workdir>/.orch_agent_state.json）')
    ap.add_argument('--resume', action='store_true',
                    help='从 --state 读回上次的进度继续跑，不重跑已经做过的步骤')
    ap.add_argument('--no-state', action='store_true',
                    help='不落盘状态（默认会落盘，方便中断后恢复）')
    ap.add_argument('--inherit-messages', default=None,
                    help='（C 方案用）从哪个 JSON 读「继承来的历史」。'
                         '读了就用它当初始上下文。会强制加一条标记'
                         '说明「这是上一个任务的历史，已结束」。')
    a = ap.parse_args()

    if a.task_file:
        a.task = io.open(a.task_file, encoding='utf-8').read()
    if not a.task or not a.task.strip():
        print('ERR 必须给 --task 或 --task-file')
        return 2

    workdir = os.path.abspath(a.workdir)
    os.makedirs(workdir, exist_ok=True)
    if not os.path.isdir(workdir):
        print('ERR 工作目录不存在: %s' % workdir)
        return 2

    provider, model = split_model(a.model)

    # 开审计日志：模型跑的每条 run_cmd 都会记下来。
    # 注意 audit_init 必须在 model 定义之后调用（用到了 model 名）。
    # 磁盘副本在 <workdir>/../.orch-audit/（模型理论上能删 —— 所以可信的那份在内存，
    # 随 JSON 输出返回，见 get_audit_log）。
    # 把 --audit-path 交给 audit_init（调度器决定路径）
    if getattr(a, 'audit_path', ''):
        audit_init._forced_path = a.audit_path
    audit_init(workdir, model)
    allowed = [x.strip() for x in a.allow.split(',') if x.strip()]

    print('=' * 66)
    print('  agent: %s (%s)' % (model, provider))
    print('  workdir: %s' % workdir)
    # ★ 2026-11-28：按 context-mode 定轮数默认（见上面 --max-rounds 的注释）
    if getattr(a, 'max_rounds', None) is None:
        a.max_rounds = 8 if a.context_mode == 'fresh' else 40

    print('  上限: %d 轮 / %d 秒 / %d token（%s 模式）'
          % (a.max_rounds, a.max_seconds, a.max_tokens, a.context_mode))
    print('=' * 66)

    _tracker = UsageTracker() if UsageTracker else None

    _sp = _state_path(workdir, a.state)
    _resumed = None
    if a.resume:
        _resumed = load_state(_sp, model, workdir)
        if _resumed:
            print('  ↺ 从状态文件恢复：%s' % _sp)
        else:
            print('  （没有可恢复的状态，从头开始）')

    if _resumed:
        messages, rounds, t0_iso, nudges, tin, tout = _resumed
        t0 = _iso_to_ts(t0_iso) or time.time()
        history = []
        print('  　已执行 %d 轮，已用 %d 秒'
              % (rounds, int(time.time() - t0)))
        if a.max_seconds and (time.time() - t0) >= a.max_seconds:
            print('  ⚠ 恢复后剩余时间为 0（已用 %d / 上限 %d 秒）'
                  % (int(time.time() - t0), a.max_seconds))
    else:
        # ★ 2026-11-29（C 方案）：如果给了 --inherit-messages，用它当初始上下文
        _inh = getattr(a, 'inherit_messages', None)
        _inherited = False
        if _inh:
            try:
                _d = json.loads(io.open(_inh, encoding='utf-8').read())
                _old = _d.get('messages') or []
                if _old:
                    # ★★ 关键：加「这是继承来的历史」标记。
                    #   SOL 的原话：「旧历史是背景和证据，不是待执行队列。」
                    #   模型很可能想「把上一个任务没做完的做完」——
                    #   那不是 C 的目标，必须在第一条就定性成「背景」。
                    messages = [{
                        'role': 'system',
                        'content': (
                            '【以下是上一个任务的历史记录，供你理解背景】\n'
                            '那个任务**已经结束**了。不要试图完成它未完成的事，'
                            '也不要重放它里面的工具调用 —— 那些都已经发生过了。\n\n'
                            '【你这次的新任务】\n' + (a.task or '(未提供)')
                        ),
                    }] + list(_old) + [
                        {'role': 'user',
                         'content': '上面的历史供你参考。现在请开始执行新任务：'
                                    + (a.task or '')},
                    ]
                    _inherited = True
                    print('  ↳ 继承了 %d 条历史消息（来自 %s）'
                          % (len(_old), os.path.basename(_inh)))
                else:
                    print('  ⚠ --inherit-messages 里没有 messages，忽略')
            except Exception as _e_inh:
                # 不静默：继承失败会直接影响任务质量，必须说
                sys.stderr.write(
                    '[orch_agent] 提示：读 --inherit-messages 失败（%s），'
                    '退回普通模式。\n' % str(_e_inh)[:120])
        if not _inherited:
            messages = [
                {'role': 'system', 'content': a.task},
                {'role': 'user', 'content': '开始吧。'},
            ]
        history = []
        t0 = time.time()
        tin = tout = 0
        rounds = 0
        nudges = 0
    stop_reason = 'max_rounds'
    # ★ 2026-11-29 加（SOL 的第 ② 条：计时分解）
    #
    #   SOL：「当前最大的信息缺口是时间花在哪里。」
    #        「T总 = Σ模型请求 + Σ工具执行 + 本地处理 + 验收」
    #
    #   这里只记最粗的两项（模型请求 / 工具执行）。
    #   本地处理 = T总 - 两项。
    _llm_time = 0.0
    _tool_time = 0.0
    _llm_calls = 0
    _tool_calls = 0
    _t0_iso = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t0))
    _save_on = not a.no_state
    # fresh 模式的进度条（每轮一行，不存全文）
    _progress = []
    # 无进展检测：连续几轮目录指纹不变 = 模型在原地打转，该停了
    _last_fp = None
    _stall = 0
    STALL_LIMIT = 2

    for rd in range(rounds + 1, a.max_rounds + 1):
        # ★ 2026-11-28 加（用户：「能停」那条）：
        #   每轮开头检查一次「有没有人要停我」。
        #
        #   ★ 这里为什么不用 except 吞异常：
        #     取消检查失败（文件系统问题）时，宁可让任务继续跑完，
        #     也不能让它**静默地以为没人要停**。所以异常会往上冒，
        #     由外层当成任务失败处理 —— 那是可见的，不是静默的。
        _cancel_requested = False
        if getattr(a, 'status_id', None):
            try:
                import orch_status as _os_cancel
                _cancel_requested = _os_cancel.is_cancelled(a.status_id)
            except Exception as _ce:
                # 查不了就明确说一句，然后按「没请求取消」继续
                # （不让「检查坏了」变成「任务默默被取消」）
                print('  ⚠ 取消检查失败（按未请求处理）: %s' % str(_ce)[:100])
        if _cancel_requested:
            stop_reason = 'cancelled'
            print('  ⏹ 收到停止请求，停在第 %d 轮' % (rd - 1))
            break

        # ★ 2026-11-29 加：每 3 轮查一次「爸爸还在吗」。
        #   实测：父进程崩了，Windows 不会杀子进程 → agent 变孤儿继续烧钱。
        #   这比「让父进程 kill 子进程」可靠：父进程被 SIGKILL 也有效。
        if rd == rounds + 1 or rd % 3 == 1:
            # 查两个：自己的父（orch_deliver）+ 祖父（DSH）
            #   DSH 被关掉时，orch_deliver 不一定跟着死（独立进程），
            #   所以光查父进程不够 —— 实测就是这个漏的。
            _gone = None
            if _ORIG_PPID and not parent_alive(_ORIG_PPID):
                _gone = ('父进程（orch_deliver）', _ORIG_PPID)
            elif (getattr(a, 'parent_pid', None)
                  and not parent_alive(a.parent_pid)):
                _gone = ('祖父进程（DSH）', a.parent_pid)
            if _gone:
                stop_reason = 'parent_gone'
                print('  ⚠ %s（%d）已经不在了，自己停在第 %d 轮'
                      % (_gone[0], _gone[1], rd - 1))
                break

        if time.time() - t0 > a.max_seconds:
            stop_reason = 'max_seconds'
            print('  ⏱ 到时间上限，停在第 %d 轮' % (rd - 1))
            break
        # ---- 预算检查（2026-11-27 修：调用前预留，不是只看已用）----
        #
        # 原来只判 tin+tout > max_tokens，但下一句就要 call_llm（默认输出上限 8000）。
        # 第 N 轮开始剩 1 个 token 也能过检查，这次调用可能花掉几万 →
        # 超了是「钱已经花了」，而且要到第 N+1 轮才发现。
        #
        # 现在：先估这次输入要多少，再从剩余预算里扣，
        #       不够最小调用就直接停（stop_reason=max_tokens），
        #       够就按剩余量缩减本次的输出上限。
        _spent = tin + tout
        _remaining = a.max_tokens - _spent
        if _remaining <= 0:
            stop_reason = 'max_tokens'
            print('  ⏱ 到 token 上限（已用 %d / 上限 %d），停在第 %d 轮'
                  % (_spent, a.max_tokens, rd - 1))
            break

        # 粗估本次输入（字符数 / 3，宁可高估；中文大约 1.5 字符/token）
        # 加上工具定义的开销
        _est_in = max(1200,
                      sum(len(str(m.get('content') or '')) for m in messages) // 3)

        # 本次允许的输出上限：不超过 8000，也不超过「剩余 - 预估输入 - 余量」
        _call_out = min(8000, _remaining - _est_in - 512)
        if _call_out < 256:
            stop_reason = 'max_tokens'
            print('  ⏱ token 预算不够再调一次（剩 %d，预估输入 %d），停在第 %d 轮'
                  % (_remaining, _est_in, rd - 1))
            break


        rounds = rd

        # 机械判定：连续 N 轮「既没改目录、也没做别的动作」才判定原地打转。
        #
        # ⚠ 这里踩过坑：最初只看目录指纹不变，结果模型「只读文件不写文件」时
        # （比如读一堆源码来评估）被误判成原地打转，3 轮就停，报告都没写出来。
        # 正确判据要看「上一轮做了什么」：
        #   · 有写操作 → 有进展
        #   · 只有读操作 → 不一定没进展（它可能在收集材料）
        #   · 没有工具调用 + 目录不变 → 才是真的卡住了
        _fp = _dir_fingerprint(a.workdir)
        _last_acts = history[-1].get('tool_calls') if history else None
        _had_write = False
        for _tc in (_last_acts or []):
            _fn = ((_tc.get('function') or {}).get('name')
                   or _tc.get('name') or '')
            if _fn in ('write_file', 'run_cmd'):
                _had_write = True
                break
        if (_last_fp is not None and _fp == _last_fp and not _had_write
                and not _last_acts):
            # 上一轮既没改目录、也没调任何工具 → 真的没动作
            _stall += 1
            if _stall >= STALL_LIMIT and rd > 2:
                stop_reason = 'no_progress'
                print('  ⏹ 连续 %d 轮既没改文件也没调工具，判定卡住，停在第 %d 轮'
                      % (_stall, rd - 1))
                break
        else:
            _stall = 0
        _last_fp = _fp

        # fresh 模式：每轮重建上下文，不累积历史（办事用）
        # continue 模式：保持原来的累积行为（跑比赛用，需要记住每步试过什么）
        if a.context_mode == 'fresh':
            messages = build_fresh_messages(a.task, a.workdir, _progress, rd)
        # 调试用的中间快照：写到系统临时目录，别写死开发机路径
        try:
            import tempfile as _tf
            io.open(os.path.join(_tf.gettempdir(), '_orch_last_msg.json'),
                    'w', encoding='utf-8').write(
                json.dumps(messages, ensure_ascii=False, indent=1))
        except Exception:
            pass
        # ★ 2026-11-29（第 1 步：执行上下文裁剪）
        #
        #   SOL 的 4 条硬要求：
        #     ① 只在每轮请求模型之前裁剪，且上一轮所有 tool_call 都已执行完
        #        → prepare_send_messages 里会检查 find_pending_tool_calls
        #     ② 不覆盖原历史，每次生成发送副本
        #        → _send 是新的 list，下面的 messages 不动
        #     ③ 不指望历史里的文件内容长期有效 → 这条靠提示词（见 trim 的 note）
        #     ④ 裁剪失败要显式失败 → 下面的 except 会 break，不静默继续
        #
        #   ★ 为什么默认开启：实测「派活执行」中位 64.4K、P90 161K，
        #     而窗口只有 128K/200K —— 不裁就是在赌不会超。
        _send = messages
        _trim_rep = None
        if not getattr(a, 'no_trim', False):
            try:
                import orch_trim as _trim
                _send, _trim_rep = _trim.prepare_send_messages(
                    messages, getattr(a, 'max_ctx_tokens', 110000))
                if _trim_rep and _trim_rep.get('dropped_groups'):
                    print('  ✂ R%-3d 上下文裁剪: %d → %d token（扔了 %d 组）'
                          % (rd, _trim_rep.get('before_tokens', 0),
                             _trim_rep.get('after_tokens', 0),
                             _trim_rep['dropped_groups']))
            except ValueError as _e_trim:
                # ★ 显式失败：不静默发未裁剪的上下文，也不吞异常
                stop_reason = 'ctx_trim_failed'
                print('  ❌ 第 %d 轮上下文裁剪失败: %s' % (rd, str(_e_trim)[:200]))
                print('     （不发送未裁剪的上下文 —— 那可能直接超限）')
                break
            except Exception as _e_trim2:
                # 裁剪模块本身有问题 —— 同样不静默
                stop_reason = 'ctx_trim_error'
                print('  ❌ 第 %d 轮裁剪模块出错: %s' % (rd, str(_e_trim2)[:200]))
                break

        try:
            # 按预算算出的输出上限传进去（不是固定的 8000）
            _llm_t = time.time()
            text, tcs, usage = call_llm(provider, model, _send, TOOLS,
                                        max_tokens=_call_out)
            _llm_time += time.time() - _llm_t
            _llm_calls += 1
        except Exception as e:
            stop_reason = 'llm_error'
            print('  ❌ 第 %d 轮调用失败: %s' % (rd, str(e)[:200]))
            break

        tin += usage.get('prompt_tokens') or 0
        tout += usage.get('completion_tokens') or 0
        summary = (text or '').replace('\n', ' ')[:70]
        print('  R%-3d %s' % (rd, summary or '(无文本)'))

        _hist_idx = len(history)
        history.append({'round': rd, 'text': text, 'tool_calls': tcs,
                        'usage': usage, 'at': round(time.time() - t0, 1)})
        _progress.append(_progress_line(rd, text, tcs))

        if not tcs:
            # 没有工具调用 = 模型认为做完了。
            # 但如果还没到 min_seconds，推回去一次让它继续（官方比赛"做满才许交卷"）。
            _elapsed = time.time() - t0
            if (a.min_seconds > 0 and _elapsed < a.min_seconds
                    and nudges < a.max_nudges):
                nudges += 1
                _left = int(a.min_seconds - _elapsed)
                _msg = ('还没到收工时间（已用 %d 秒，要求至少 %d 秒，还剩 %d 秒）。'
                        '不许停下：继续改进你的交付物。'
                        '可以做的事：读你还没读的源码、画新地图测、'
                        '跟自己上一版对比、扩大测试局数到 200 局。'
                        '只有确实无事可做时才回复 done。'
                        % (int(_elapsed), a.min_seconds, _left))
                print('  ↻ 想收工但还差 %d 秒，推回去（第 %d 次）' % (_left, nudges))
                messages.append({'role': 'assistant', 'content': text or ''})
                messages.append({'role': 'user', 'content': _msg})
                continue
            stop_reason = 'no_tool_calls'
            break

        # 追加 assistant 消息（含 tool_calls）
        # 每条 assistant 消息只带一个 tool_call，紧跟着它的 tool 输出。
        # 原因：一次塞多个 tool_calls 时，代理会间歇性报
        #   "No tool output found for function call fc_xxx"
        # （拆成一对一之后稳定）。
        for i, tc in enumerate(tcs):
            _id = tc.get('id') or ('call_%d_%d' % (rd, i))
            messages.append({
                'role': 'assistant',
                'content': None,
                'tool_calls': [{
                    'id': _id,
                    'type': 'function',
                    'function': {'name': tc.get('name'),
                                 'arguments': tc.get('arguments_raw') or '{}'},
                }],
            })
            _args_raw = tc.get('arguments_raw') or '{}'
            try:
                _args = json.loads(_args_raw) if _args_raw.strip() else {}
            except Exception:
                _args = {}
                _result, _is_err = 'arguments 不是合法 JSON: %s' % _args_raw[:200], True
            else:
                _tool_t = time.time()
            _result, _is_err = exec_tool(tc.get('name'), _args, workdir, allowed)
            _tool_time += time.time() - _tool_t
            _tool_calls += 1
            if _is_err:
                print('       ✗ %s: %s' % (tc.get('name'),
                                           _result.replace('\n', ' ')[:80]))
            else:
                print('       ✓ %s: %s' % (tc.get('name'),
                                           _result.replace('\n', ' ')[:80]))
            messages.append({
                'role': 'tool',
                'tool_call_id': _id,
                'content': _result,
            })

        # 追加完 tool 消息后记录快照（诊断用）
        history[_hist_idx]['messages_snapshot'] = [dict(m) for m in messages]

        # 每轮落盘：中断后可以从这一轮之后继续
        if _save_on:
            _u = _tracker.summary() if _tracker else {}
            save_state(_sp, model, workdir, messages, rd, _t0_iso,
                       nudges, _u.get('tokens_in') or tin,
                       _u.get('tokens_out') or tout)

    dt = time.time() - t0
    if _save_on:
        _uu = _tracker.summary() if _tracker else {}
        save_state(_sp, model, workdir, messages, rounds, _t0_iso,
                   nudges, _uu.get('tokens_in') or tin,
                   _uu.get('tokens_out') or tout, stop_reason=stop_reason)
        print('  状态已保存（--resume 可继续）: %s' % _sp)
    _usage = _tracker.summary() if _tracker else None
    if _usage:
        tin = _usage['tokens_in'] or tin
        tout = _usage['tokens_out'] or tout
    print()
    print('=' * 66)
    print('  结束: %s   轮数 %d   用时 %.1f 秒' % (stop_reason, rounds, dt))
    # ★ 2026-11-29 加（SOL 的第 ② 条：计时分解）
    #   SOL：「当前最大的信息缺口是时间花在哪里。」
    #   T总 = 模型请求 + 工具执行 + 本地处理
    _local = max(0.0, dt - _llm_time - _tool_time)
    print('  分解: 模型 %.1fs（%d 次）+ 工具 %.1fs（%d 次）+ 本地 %.1fs'
          % (_llm_time, _llm_calls, _tool_time, _tool_calls, _local))
    if _usage:
        print('  花费: %s' % (_tracker.text() if _tracker else ''))
        _det = _tracker.detail() if _tracker else ''
        if _det:
            print(_det)
    else:
        print('  token: in=%d out=%d（日志不可用）' % (tin, tout))
    if nudges:
        print('  推回去次数: %d' % nudges)

    if a.out:
        io.open(a.out, 'w', encoding='utf-8').write(json.dumps({
            'model': model, 'provider': provider, 'workdir': workdir,
            'stop_reason': stop_reason, 'rounds': rounds, 'seconds': round(dt, 1),
            'tokens_in': tin, 'tokens_out': tout,
            'usage': _usage, 'nudges': nudges, 'history': history,
            # 审计记录随输出返回 —— 这份模型改不了（它已经跑完了）
            'audit_log': get_audit_log(),
            'audit_status': audit_status(),
        }, ensure_ascii=False, indent=2))
        print('  记录写到 %s' % a.out)

    # ★ 2026-11-29：归档完整对话历史（用户要的 C 方案的基础）
    #   放在这里是因为：messages / model / round / stop_reason / status_id
    #   全都在作用域里，而且任务已经跑完了（不会再变）。
    _arch_dir = archive_context(
        job_id=getattr(a, 'status_id', None),
        # ★ 2026-11-29 修（实测：面板聊天报「ERR 未知 provider」）：
        #   原来只存 model（不带 provider）→ 归档里是 'deepseek-chat'。
        #   后来 split_model('deepseek-chat') 兜底成 provider='provider'
        #   → llm_chat.py 不认识 → 聊天直接失败。
        #   改成存**完整规格** provider:model，这样任何调用方都能直接用。
        model=('%s:%s' % (provider, model)) if provider and provider != 'provider'
              else ('deepseek:%s' % model if 'deepseek' in model.lower()
                    else model),
        provider=provider, workdir=workdir,
        messages=messages, stop_reason=stop_reason, rounds=rounds,
        seconds=round(dt, 1), tin=tin, tout=tout,
        mode=getattr(a, 'context_mode', 'continue'))
    if _arch_dir:
        print('  上下文归档: %s' % _arch_dir)

    # ★ 2026-11-28：任务结束后清掉取消标记（避免文件堆积，
    #   也让「下一个同名任务」不会被上一个的标记误伤）。
    if getattr(a, 'status_id', None):
        try:
            import orch_status as _os_clean
            _os_clean.clear_cancel(a.status_id)
        except Exception as _e:
            # 清不掉不是致命问题（标记文件会被后续的 cleanup 扫掉），
            # 但要打出来 —— 静默失败正是今天反复栽的坑。
            print('  ⚠ 清理取消标记失败: %s' % str(_e)[:100])

    return 0 if stop_reason != 'llm_error' else 1


if __name__ == '__main__':
    sys.exit(main())
