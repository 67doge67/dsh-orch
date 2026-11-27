# -*- coding: utf-8 -*-
r"""orch_deliver.py —— 带验收合同的一次失败升级闭环

为什么需要这个：
  已有的 orch_agent 能让模型多轮迭代，但**跑完只能看它自己说 done**。
  四家双向评审（Astra/Opus/Sol/Fable）一致指出：双方（我们 vs dsh-outsourcing-expert）
  都缺同一件事 —— 从「派给谁」到「这件事到底完成没有」的闭环。

  Sol 的原话：当前最容易失守的不是「模型选弱了」，而是：
    ① 子模型拿到的上下文不够   ② 它做了个相似任务，不是用户真正要的
    ③ 答案很好看，但产物没落地 ④ 局部都通过，合起来不能跑
    ⑤ 无限加模型加轮次，收益不抵成本

核心是**三态判断**（Astra 强调的）：
    通过    verified_pass   验收命令退出码 0
    失败    verified_fail   验收命令退出码非 0
    未验证  unverified      验收命令本身跑不了 / 超时 / 没配
                            → 明确说「未验证」，不当成功，也不无限重试

  「验收命令跑不了」既不能算通过、也不能算失败 —— 这是它和「验收失败」的关键区别。
  重试对前者没用（坏的是验收器，不是执行者）。

流程：
    ① 用 model 跑任务（调 orch_agent.py，复用它 14 个参数和多轮循环）
    ② 跑验收命令
    ③ 三态判定：
         verified_pass  → 交付
         verified_fail  → 有 fallback_model 就换模型重跑一次，再验收
         unverified     → 直接报未验证，不重试
    ④ 输出报告（每轮模型、停止原因、验收结果、产物路径、成本）

用法：
    python orch_deliver.py \
      --task "实现 add(a,b) 返回两数之和，写到 calc.py" \
      --model your-model \
      --workdir D:\tmp\deliver_test \
      --deliverable calc.py \
      --verify "[\"python\", \"-c\", \"import calc; assert calc.add(2,3)==5\"]" \
      --fallback-model your-strong-model \
      --max-seconds 300

    # 验收命令也可以写成字符串（会用 shell=True，不推荐）
    --verify "python test_calc.py"

退出码：
    0 = 验收通过（verified_pass）
    1 = 验收失败，且升级后仍失败 / 没有 fallback
    2 = 参数错误
    3 = 未验证（验收命令本身有问题）—— 调用方必须把这个和「通过」区分对待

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
import argparse
import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# 能探测的就别写死：解释器和 llm_chat 都从 orch_config 拿
try:
    import orch_config as _cfg
    PY = _cfg.PYTHON
    LLM = _cfg.LLM_CHAT
except Exception:
    import sys as _sys
    PY = _sys.executable
    LLM = os.path.join(os.environ.get('DSH_HOME') or
                       os.path.join(os.path.expanduser('~'), '.dsh'),
                       'tools', 'llm_chat.py')
HERE = os.path.dirname(os.path.abspath(__file__))

# 状态面板（可选）—— 写不进去也不影响主流程
try:
    import orch_status as _ost
except Exception:
    _ost = None
AGENT = os.path.join(HERE, 'orch_agent.py')

# 编译器目录：只在真的存在时才加进 PATH（不能写死开发机路径）
_CXX_CANDIDATES = (
    os.environ.get('ORCH_CXX_BIN'),
    r'D:\Tools\w64devkit\w64devkit\bin',
    r'C:\Tools\w64devkit\w64devkit\bin',
)
CXX_BIN = next((c for c in _CXX_CANDIDATES if c and os.path.isdir(c)), None)


def _env():
    env = os.environ.copy()
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    # 让模型能跑 g++ / python
    env['PATH'] = CXX_BIN + os.pathsep + os.path.dirname(PY) + os.pathsep + env.get('PATH', '')
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        env.pop(k, None)
    return env


# ---------------------------------------------------------------------------
# ① 执行一轮（复用 orch_agent.py）
# ---------------------------------------------------------------------------

def _trace_one(ex):
    """算单轮的执行记录状态。返回 dict（不含跨轮合并）。"""
    json_logs = ex.get('audit_log') or []
    disk_logs = ex.get('disk_audit') or []
    disk_read_ok = bool(ex.get('disk_read_ok'))
    warnings = []

    def warn(code, msg):
        warnings.append({'code': code, 'msg': msg})

    # 第 4 项：不再查 os.path.exists —— 用「读的时候在不在」这个记录
    if not disk_read_ok:
        warn('disk_deleted',
             '调度器去读磁盘副本时它不在（路径由调度器决定：%s）—— '
             '模型可能删掉了它，或者 agent 没写成功。'
             % os.path.basename(str(ex.get('audit_path_used') or '?')))
    else:
        # 读到了，但要和 JSON 比
        pass

    if not json_logs and not disk_logs:
        integrity = 'both_missing'
        warn('both_missing',
             'JSON 和磁盘副本都没有记录 —— agent 可能崩了，'
             '也可能它主动把痕迹都清掉了（这两者从记录上区分不了）。')
        events = []
    elif json_logs and not disk_logs:
        integrity = 'json_only'
        events = json_logs
        warn('json_missing' if not disk_read_ok else 'disk_empty',
             '只有 agent 交出的 JSON，磁盘副本读不到。'
             'JSON 是 agent 自己写的文件 —— 它也能改。')
    elif disk_logs and not json_logs:
        integrity = 'disk_only'
        events = disk_logs
        warn('json_missing',
             'agent 没交出 JSON（可能崩了），只能用磁盘副本 —— '
             '这份磁盘副本同一权限下模型能改，**事件列表不可采信**。')
    else:
        # 两份都有，比内容
        if json_logs == disk_logs:
            integrity = 'complete'
            events = json_logs
        else:
            integrity = 'inconsistent'
            events = json_logs     # 给 JSON 那份，但标不可信
            warn('disk_json_mismatch',
                 'JSON 里的记录（%d 条）和磁盘副本（%d 条）内容不一致。'
                 '要么磁盘副本被改过，要么 agent 写盘时崩了。'
                 '**事件列表不可采信**。' % (len(json_logs), len(disk_logs)))

    malformed = ex.get('stdout_audit_malformed') or 0
    if malformed:
        warn('malformed_lines', '有 %d 行 stdout 审计没解析成功（只影响展示，不影响上面的数据）' % malformed)

    # 第 3 项：哪些状态下的 events 可以采信
    trusted = integrity == 'complete'

    return {
        'attempt': ex.get('attempt'),
        'model': ex.get('model'),
        'integrity': integrity,
        'events': events,
        'count': len(events),
        'events_trusted': trusted,
        'json_count': len(json_logs),
        'disk_count': len(disk_logs),
        'disk_read_ok': disk_read_ok,
        'warning_codes': [w['code'] for w in warnings],
        'warnings': warnings,
    }


def _build_trace(attempts):
    """组装执行记录。

    ⚠ 这里有三条我改错过、四家指出来的地方，记下来：

      第一次：让 stdout 里的 [AUDIT] 行也算数据源，还「取两份中多的一份」。
              → 四家：模型能控制自己的 stdout，伪造 100 条就赢。多不等于真。

      第二次：只用 JSON + 磁盘副本。
              → 四家：这两个是**同一信任级别**，只是把伪造入口从 stdout 换成了文件。
              而且完整度判断有 bug：两份不一致时仍标 complete；
              agent 崩了只剩磁盘副本时，伪造内容照样进 events。

      现在的原则：
        ① 数据源仍然只有 JSON + 磁盘副本，但**明确标出哪份能采信**（events_trusted）
        ② 完整度语义收紧：
             complete      两份都有且内容一致
             inconsistent  两份都有但内容不一致（events_trusted=False）
             json_only     只有 JSON（events_trusted=False）
             disk_only     只有磁盘副本（events_trusted=False）
             both_missing  都没有
        ③ 逐轮保存（per_attempt）—— 前几轮的问题不会被最后一轮吞掉
        ④ warnings 带机器可读 code，调用方不用解析字符串

    诚实说：这些改动**不能阻止**伪造（同一权限下做不到），
    只能让「记录可能有问题」这件事在报告里显式出现。
    """
    per = []
    for i, a in enumerate(attempts or []):
        ex = dict(a.get('exec') or {})
        ex['attempt'] = a.get('attempt', i + 1)
        ex['model'] = a.get('model')
        per.append(_trace_one(ex))

    # 总状态：取最差的（有任一不一致就不算 complete）
    order = ['complete', 'json_only', 'disk_only', 'inconsistent', 'both_missing']
    worst = 'complete'
    for p in per:
        if order.index(p['integrity']) > order.index(worst):
            worst = p['integrity']

    all_events = []
    for p in per:
        all_events.extend(p['events'])

    all_warnings = []
    for p in per:
        for w in p['warnings']:
            w2 = dict(w)
            w2['attempt'] = p['attempt']
            all_warnings.append(w2)

    return {
        'integrity': worst,
        'events': all_events,
        'count': len(all_events),
        'events_trusted': all(p['events_trusted'] for p in per) if per else False,
        'per_attempt': per,          # 逐轮，前几轮的问题不会被吞
        'warnings': all_warnings,
        'warning_codes': [w['code'] for w in all_warnings],
        'scope': ('记录的是「模型试过的动作」：跑了的命令、被拒绝的命令、'
                  '超时、写到 workdir 外的路径。'
                  '注意：run_cmd 内部再派生的进程做的动作不在记录范围内。'),
        'not_a_guarantee': (
            '不是不可篡改的审计。四件事要说清：'
            '① JSON 和磁盘副本都在模型的权限范围内，两份都能被改 —— '
            '「两份一致」只说明两份同权限的文件当时内容相同，不说明没被改过；'
            '② agent 崩溃时记录会丢，而且**主动制造崩溃**来抹痕迹是可能的，'
            '从记录上区分不了「真崩」和「演崩」；'
            '③ 没有 Job Object：结束的只是 agent 主进程，'
            '模型启动的后台进程可能仍在运行，并在验收期间改文件；'
            '④ 所以不能据此说「它作弊你一定会知道」。'
        ),
        'data_sources': (
            '数据源只有两个，都不是 stdout：'
            '① agent 交出的 JSON（路径由调度器指定）'
            '② 磁盘副本（调度器在跑验收之前读一次，之后不再读）'
            'stdout 里的 [AUDIT] 行只给人看 —— 模型能控制自己的 stdout，伪造是可能的。'
        ),
    }


AUDIT_LINE_PREFIX = '[AUDIT] '


def parse_audit_from_stdout(stdout_text):
    """从 orch_agent 的 stdout 里刮出 [AUDIT] 行。

    为什么要有这个兜底（Opus 的建议）：
      正常路径下审计随 --out 的 JSON 一起返回。
      但如果 agent 崩溃 / 被超时杀掉 / --out 写失败，那一份就没了。
      stdout 是**流式**的 —— 已经打出来的行，父进程已经收到了，
      子进程死了也不影响。所以从这里再刮一遍。

    返回 (records, malformed_count)。
    """
    recs = []
    bad = 0
    for line in (stdout_text or '').split('\n'):
        line = line.strip()
        if not line.startswith(AUDIT_LINE_PREFIX):
            continue
        body = line[len(AUDIT_LINE_PREFIX):]
        try:
            recs.append(json.loads(body))
        except Exception:
            bad += 1
    return recs, bad


def run_attempt(model, task, workdir, max_seconds, allow, extra_argv=None,
                min_seconds=0, timeout_pad=120, agent_script=None,
                context_mode='fresh'):
    """调 orch_agent.py 跑一轮，返回它的结构化报告 + 原始 stdout

    返回 dict：
        {ok, model, stop_reason, rounds, seconds, tokens_in, tokens_out,
         report_path, stdout, stderr, error}
    """
    os.makedirs(workdir, exist_ok=True)
    # 文件名带时间戳，每轮唯一 —— 不靠「先删旧的」来保证不读错。
    # （原来同名覆盖：agent 崩了没写新报告时，读回的是上一轮的旧数据，
    #   而 exit=0 会被当成「成功但没报告」，很迷惑。）
    tag = model.replace(':', '_').replace('/', '_')
    _stamp_ms = int(time.time() * 1000)
    report_path = os.path.join(
        workdir, '.deliver_report_%s_%d.json' % (tag, _stamp_ms))

    # 审计路径也由调度器定（和 workdir 同级，但名字由我们决定）
    _audit_dir = os.path.join(os.path.dirname(os.path.abspath(workdir)), '.orch-audit')
    try:
        os.makedirs(_audit_dir, exist_ok=True)
    except Exception:
        _audit_dir = os.path.dirname(os.path.abspath(workdir))
    audit_path = os.path.join(_audit_dir, '%s-%d.jsonl' % (tag, _stamp_ms))

    # agent_script 可以换成测试替身（确定性故障注入用）
    agent = agent_script or AGENT
    argv = [
        PY, agent,
        '--model', model,
        '--workdir', workdir,
        '--task', task,
        '--max-seconds', str(max_seconds),
        '--allow', allow,
        '--out', report_path,
        '--no-state',          # 每轮独立，不继承上一次的 resume 状态
        # ★ 审计路径由**调度器**决定（四家一致要求）。
        #   不让 agent 上报，因为它上报的路径就在它自己控制范围内。
        '--audit-path', audit_path,
        '--context-mode', context_mode,   # fresh=每轮新开（省 token）/ continue=累积
    ]
    if min_seconds:
        argv += ['--min-seconds', str(min_seconds)]
    if extra_argv:
        argv += extra_argv

    t0 = time.time()
    try:
        p = subprocess.run(
            argv,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=_env(), cwd=workdir,
            timeout=max_seconds + timeout_pad,
        )
        out = (p.stdout or b'').decode('utf-8', errors='replace')
        err = (p.stderr or b'').decode('utf-8', errors='replace')
        code = p.returncode
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b'').decode('utf-8', errors='replace') if e.stdout else ''
        err = (e.stderr or b'').decode('utf-8', errors='replace') if e.stderr else ''
        code = -1
        out += '\n[DELIVER] orch_agent 超时被杀（%ds）' % (max_seconds + timeout_pad)
    except Exception as e:
        out, err, code = '', str(e), -2

    dt = time.time() - t0
    # 从 stdout 刮审计（兜底：--out 丢了也有）
    _stdout_audit, _stdout_audit_bad = parse_audit_from_stdout(out)

    rec = {
        'ok': code == 0,
        'model': model,
        'exit_code': code,
        'seconds': round(dt, 1),
        # stdout 里的 [AUDIT] 行：只给人看，**不当数据源**（模型能伪造）
        'stdout_audit_display_only': _stdout_audit,
        'stdout_audit_malformed': _stdout_audit_bad,
        'stop_reason': None,
        'rounds': None,
        'tokens_in': None,
        'tokens_out': None,
        'report_path': report_path if os.path.exists(report_path) else None,
        'stdout': out,
        'stderr': err,
        'error': None,
    }
    if rec['report_path']:
        try:
            d = json.loads(io.open(report_path, encoding='utf-8').read())
            rec['stop_reason'] = d.get('stop_reason')
            rec['rounds'] = d.get('rounds')
            rec['tokens_in'] = d.get('tokens_in')
            rec['tokens_out'] = d.get('tokens_out')
            # ★ 读磁盘副本 —— 用**调度器自己记的 audit_path**，
            #   不用 agent 在 JSON 里报的（四家一致要求：路径不该由 agent 上报）。
            #   「存在性」和「内容」在**同一个时点**确定，之后不再查（避免 TOCTOU）。
            _disk = []
            _disk_read_ok = False
            _disk_read_at = time.time()
            try:
                if audit_path and os.path.isfile(audit_path):
                    _disk_read_ok = True
                    for _ln in io.open(audit_path, encoding='utf-8', errors='replace'):
                        _ln = _ln.strip()
                        if not _ln:
                            continue
                        try:
                            _disk.append(json.loads(_ln))
                        except Exception:
                            pass
            except Exception:
                _disk_read_ok = False
            rec['disk_audit'] = _disk
            rec['disk_read_ok'] = _disk_read_ok
            rec['disk_read_at'] = _disk_read_at
            rec['audit_path_used'] = audit_path
        except Exception as e:
            rec['error'] = '报告读不了: %s' % str(e)[:100]
    elif code not in (0, 1):
        rec['error'] = '没有产出报告文件（exit=%d）' % code
    return rec


# ---------------------------------------------------------------------------
# ② 跑验收命令（三态的关键）
# ---------------------------------------------------------------------------

def _runnable_cmd(verify_spec):
    """解析验收命令。argv 数组优先（shell=False），字符串兜底（shell=True）。"""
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
        p = subprocess.run(
            cmd['argv'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=_env(), cwd=workdir, timeout=timeout,
        )
        dt = time.time() - t0
        out = (p.stdout or b'').decode('utf-8', errors='replace')
        err = (p.stderr or b'').decode('utf-8', errors='replace')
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

def main():
    ap = argparse.ArgumentParser(
        description='带验收合同的一次失败升级闭环')
    ap.add_argument('--task', default=None, help='要做什么（短任务直接给；长的用 --task-file）')
    ap.add_argument('--task-file', default=None,
                    help='任务描述写到文件里，从这里读（避免命令行过长/多行转义）')
    ap.add_argument('--model', required=True, help='主模型')
    ap.add_argument('--workdir', required=True, help='工作目录')
    ap.add_argument('--deliverable', default='', help='要交什么（文件路径或描述）')
    ap.add_argument('--verify-file', default=None,
                    help='验收命令写到文件里（一行 JSON）。'
                         '比在命令行传 JSON 稳 —— 不用跟 shell 的引号打架。')
    ap.add_argument('--verify', default='',
                    help='验收命令。argv 数组的 JSON（推荐）或字符串')
    ap.add_argument('--fallback-model', default='',
                    help='验收失败后换谁重跑一次。不给就不升级')
    ap.add_argument('--max-seconds', type=int, default=1800, help='每轮上限，默认 1800')
    ap.add_argument('--fallback-max-seconds', type=int, default=0,
                    help='升级那一轮的预算。默认 0 = 自动用 max-seconds × 1.5。'
                         '为什么：第一轮常常是因为时间不够失败的，'
                         '升级后给同样的时间，结果大概率还是一样。')
    ap.add_argument('--max-attempts', type=int, default=2, help='最多几轮，默认 2')
    ap.add_argument('--verify-timeout', type=int, default=300, help='验收命令超时，默认 300')
    ap.add_argument('--allow', default='python,g++,gcc,node',
                    help='允许模型执行的命令前缀')
    ap.add_argument('--out', default='', help='报告写到哪（JSON）')
    ap.add_argument('--json', action='store_true', help='stdout 只输出 JSON')
    ap.add_argument('--force-real-repo', action='store_true',
                    help='允许在看起来是真项目（有 .git/package.json 等）的目录里跑。'
                         '默认会警告并建议改用一次性副本。')
    ap.add_argument('--allow-inrepo-verify', action='store_true',
                    help='允许验收脚本放在 workdir 里（默认拒绝）。'
                         '放了就要接受风险：被测模型可以改它伪造 verified_pass。'
                         '如果放行，跑前跑后的哈希校验仍会执行 —— '
                         '真被改了会判 unverified，但那时任务已经跑了。')
    _cfg_mode = 'continue'
    try:
        import orch_config as _oc
        _cfg_mode = _oc.context_mode()
    except Exception:
        pass
    ap.add_argument('--context-mode', default=_cfg_mode,
                    choices=['fresh', 'continue'],
                    help='任务内部的对话粒度。continue（默认）=连贯；fresh=每轮清空。'
                         '任务之间本来就是新会话，不用切。')
    ap.add_argument('--agent-script', default='',
                    help='用哪个 agent 脚本执行（默认 orch_agent.py）。'
                         '测试时换成替身可以做确定性故障注入。')
    a = ap.parse_args()

    # 长任务描述从文件读（命令行塞不下多行文本）
    if a.task_file:
        if not os.path.exists(a.task_file):
            print('ERR 找不到任务文件：%s' % a.task_file, file=sys.stderr)
            return 2
        a.task = io.open(a.task_file, encoding='utf-8', errors='replace').read()
    if not a.task:
        print('ERR 要 --task 或 --task-file', file=sys.stderr)
        return 2
    if a.verify_file:
        if not os.path.exists(a.verify_file):
            print('ERR 找不到验收命令文件：%s' % a.verify_file, file=sys.stderr)
            return 2
        a.verify = io.open(a.verify_file, encoding='utf-8', errors='replace').read().strip()

    # 参数自相矛盾时明确说，别默默忽略
    if a.fallback_model and a.max_attempts < 2:
        print('[警告] 传了 --fallback-model 但 --max-attempts=%d，升级不会发生'
              % a.max_attempts, file=sys.stderr)

    if os.path.isabs(a.workdir):
        workdir = a.workdir
    else:
        # 用调用者的当前目录，不是脚本所在目录。
        # （原来是 HERE，会让 `--workdir ./test` 跑到脚本目录下，不是你以为的地方）
        workdir = os.path.abspath(a.workdir)
    workdir = os.path.normpath(workdir)
    os.makedirs(workdir, exist_ok=True)

    attempts = []
    T0 = time.time()

    # 状态面板：登记这次任务（写不进去也不影响）
    _tid = None
    if _ost:
        try:
            _tid = _ost.begin('deliver', a.model, a.task, workdir,
                              _guess_provider_safe(a.model))
        except Exception:
            _tid = None

    # ---- 0. 先查 workdir 是不是真项目（提醒风险）----
    repo_hits = looks_like_real_repo(workdir)
    if repo_hits and not a.force_real_repo:
        warn = (
            'workdir 看起来是个真项目（发现: %s）。\n'
            '模型会在里面执行命令、改文件 —— 误删/改坏的代价和一次性目录不同。\n'
            '建议：把项目复制到临时目录再跑（orch_many 的 base 参数会自动这么做）。\n'
            '确认要在原地改，加 --force-real-repo。' % ', '.join(repo_hits)
        )
        if a.json:
            print(json.dumps({
                'schema_version': 1, 'ok': False, 'status': 'refused',
                'reason': 'workdir 是真项目，默认不在这里跑',
                'workdir': workdir, 'repo_markers': repo_hits,
            }, ensure_ascii=False))
        else:
            print('=' * 66)
            print(' orch_deliver —— 没跑任务就停了')
            print('=' * 66)
            for l in warn.split('\n'):
                print('  ' + l)
            print('=' * 66)
        return 2
    elif repo_hits and a.force_real_repo and not a.json:
        print('[警告] 你用了 --force-real-repo，正在真项目里跑：')
        print('  ' + workdir)
        print('  发现: %s' % ', '.join(repo_hits))
        print()

    # ---- 0a. 先查验收器的隔离性（能不能被被测者篡改）----
    # 默认**硬拒绝**：验收脚本在 workdir 里，被测模型能改它伪造 pass。
    # （四家评审一致要求，我实测复现过：产物是错的 41，篡改 verify.py 后判了 PASS）
    # 要放行必须显式 --allow-inrepo-verify，并且哈希校验仍会跑。
    iso_safe, iso_warns = check_verify_isolation(a.verify, workdir)
    if not iso_safe:
        if not a.allow_inrepo_verify:
            msg_lines = [
                '验收器在 workdir 里，被测模型可以修改它来伪造 verified_pass。',
                '（实测复现过：产物是错的 41，把 verify.py 改成 exit 0 后判了 PASS）',
                '',
            ] + iso_warns + [
                '',
                '两种改法：',
                '  ① 把验收脚本移到 workdir 外面，用参数传 workdir 路径：',
                '     ["python", "D:/checks/verify_x.py", "<workdir>"]',
                '  ② 确认你接受风险，加 --allow-inrepo-verify',
                '     （哈希校验仍会跑，真被改了会判 unverified —— 但那时任务已经跑了）',
            ]
            if a.json:
                print(json.dumps({
                    'schema_version': 1, 'ok': False,
                    'status': 'refused',
                    'reason': '验收器在 workdir 内，拒绝执行',
                    'workdir': workdir,
                    'verify_isolation': {'safe': False, 'warnings': iso_warns},
                }, ensure_ascii=False))
            else:
                print('=' * 66)
                print(' orch_deliver —— 没跑任务就拒绝了')
                print('=' * 66)
                for l in msg_lines:
                    print('  ' + l)
                print('=' * 66)
            # 状态面板：拒绝也要收尾，不然留下僵尸任务
            if _ost and _tid:
                try:
                    _ost.finish(_tid, 'unverified', note_text='验收器隔离拒绝')
                except Exception:
                    pass
            return 2
        else:
            if not a.json:
                print('[警告] 你用了 --allow-inrepo-verify，接受验收器可能被篡改的风险：')
                for w in iso_warns:
                    print('  · ' + w)
                print()

    # ---- 0a2. 跑前记录验收器哈希（放行后靠它兜底）----
    verifier_snap = snapshot_verifier(a.verify, workdir)
    # 覆盖检查：验收命令里有像路径的参数，却一个文件都没算进哈希 → 报警
    _cover_warn = verifier_coverage_warning(
        a.verify, workdir, _verifier_files(a.verify, workdir))
    if _cover_warn and not a.json:
        print('[警告] ' + _cover_warn)
        print()
    if verifier_snap and not a.json:
        print('  验收器哈希已记录（%d 个文件），跑前/验收前/跑完都会复核'
              % len(verifier_snap))

    # ---- 0b. 先检查验收器能不能用 —— 坏的话不跑任务，直接报未验证 ----
    # 为什么放最前面：验收器坏了换模型也没用，跑任务纯浪费。
    verify_ok, verify_why = preflight_verify(a.verify)
    if not verify_ok:
        report = {
            'schema_version': 1,
            'ok': False,
            'status': 'unverified',
            # 第四批-11：把「为什么未验证」结构化，别让调用方去解析 reason 字符串
            'unverified_reason': 'verifier_not_runnable',
            'escalated': False,
            'deliverable': a.deliverable,
            'workdir': workdir,
            'attempts': [],
            'total_seconds': round(time.time() - T0, 1),
            'tokens_in': 0,
            'tokens_out': 0,
            'preflight_failed': True,
            'reason': verify_why,
        }
        if not a.json:
            print('=' * 66)
            print(' orch_deliver —— 没跑任务就停了')
            print('=' * 66)
            print('  最终：? unverified（preflight 就拦住了，没跑任务）')
            print()
            print('  原因：验收器本身有问题，跑任务也没法判断成没成')
            print('  %s' % verify_why)
            print()
            print('  这是「未验证」，不是通过也不是失败。'
                  '换模型没用 —— 坏的是验收器，不是执行者。')
            print('  （0 轮执行，0 token —— 这是 preflight 拦住的）')
            print('=' * 66)
        else:
            print(json.dumps(report, ensure_ascii=False))
        if a.out:
            io.open(a.out, 'w', encoding='utf-8').write(
                json.dumps(report, ensure_ascii=False, indent=2))
        return 3

    # ---- 0c. 拍一份 workdir 快照（跑完对比，看模型改了哪些文件）----
    snap_before = dir_snapshot(workdir)

    # 状态面板：第 1 轮开始
    if _ost and _tid:
        try:
            _ost.set_progress(_tid, round=1, verify='pending')
            _ost.note(_tid, '第 1 轮：%s' % a.model)
        except Exception:
            pass

    # ---- 第一轮 ----
    m1 = a.model
    r1 = run_attempt(m1, a.task, workdir, a.max_seconds, a.allow,
                     agent_script=a.agent_script or None,
                    context_mode=a.context_mode)
    r1['budget_seconds'] = a.max_seconds
    v1 = verify_with_tamper_check(a.verify, workdir, a.verify_timeout, verifier_snap,
                                  verify_before=True)
    attempts.append({'attempt': 1, 'model': m1, 'exec': r1, 'verify': v1})

    final_status = v1['status']
    escalated = False

    # ---- 决定要不要升级 ----
    # 只有「验收失败」才升级。「未验证」不升级 —— 坏的是验收器，换模型没用。
    # ---- 判断第一轮执行器到底有没有跑完（2026-11-27 加，SOL 指出）----
    #
    # 为什么要分：产物「验收失败」有两种根本不同的原因
    #   ① 跑完了，但写错了      -> 换模型有独立解法的价值，值得升级
    #   ② 没跑完（时间/轮数耗尽） -> 产物只是「没写完」，换个模型同样跑不完
    #                              白花一轮钱，还多等一倍时间
    _incomplete_reasons = ('max_seconds', 'max_seconds_reached',
                           'max_rounds', 'max_tokens', 'no_progress',
                           'llm_error')
    _run_completed = r1.get('stop_reason') not in _incomplete_reasons


    if (final_status == 'verified_fail'
            and a.fallback_model
            and a.max_attempts >= 2):
        escalated = True
        m2 = a.fallback_model
        # ---- 升级轮预算（2026-11-27 改）----
        # 三种情况分开：
        #   ① 用户显式给了 fallback_max_seconds → 就用它
        #   ② 第一轮没跑完（时间/轮数/token 耗尽）→ 给 2 倍
        #      根因是资源不够，多给才有意义
        #   ③ 跑完了但写错了 → 给一样的预算
        #      根因是逻辑错，多给时间没用
        # （Fable 指出过：一律 1.5 倍，对「逻辑错」的失败是白加预算）
        if a.fallback_max_seconds > 0:
            sec2 = a.fallback_max_seconds
        elif not _run_completed:
            sec2 = int(a.max_seconds * 2)
            print('  ⚠ 第一轮没跑完（%s），产物只是「没写完」不是「写错了」。'
                  % r1.get('stop_reason'))
            print('    换模型大概率也跑不完 —— 升级轮预算给到 %d 秒（原 %d）。'
                  % (sec2, a.max_seconds))
            print('    下次想省这一轮，可以先把 --max-seconds 加大再跑同一个模型。')
        else:
            sec2 = a.max_seconds

        # 把第一轮的失败信息带给第二轮。
        # 为什么必须带：不带的话第二轮是「再猜一次」，不是「根据反馈修复」。
        # （Sol 在评审里专门指出这一点）
        v1_out = (v1.get('stdout') or v1.get('stderr') or '').strip()
        if len(v1_out) > 3000:
            v1_out = '…（前面省略）' + v1_out[-3000:]
        # 反馈只留对「修复」有用的东西。
        # 去掉的：
        #   · 「上一轮用的模型」—— 第二轮是另一个模型，这名字对它没意义
        #   · 「工作目录里的文件你可以看」—— 废话，它本来就能看
        # 加上的：失败输出被截断时说一声，别让它以为看到的是全部。
        trunc_note = ''
        if len(v1_out) >= 3000:
            trunc_note = '\n（注意：上面只保留了最后 3000 字）'
        task2 = (
            a.task
            + '\n\n【上一次尝试没通过验收，验收命令说】\n'
            + (v1_out or '（验收命令没有任何输出）')
            + trunc_note
            + '\n\n请针对上面的失败做修复，不要从头重写。\n'
        )
        r2 = run_attempt(m2, task2, workdir, sec2, a.allow,
                         agent_script=a.agent_script or None,
                    context_mode=a.context_mode)
        v2 = verify_with_tamper_check(a.verify, workdir, a.verify_timeout, verifier_snap,
                                      verify_before=True)
        r2['budget_seconds'] = sec2
        r2['got_failure_feedback'] = bool(v1_out or v1.get('exit_code') is not None)
        attempts.append({'attempt': 2, 'model': m2, 'exec': r2, 'verify': v2})
        final_status = v2['status']

    total_seconds = round(time.time() - T0, 1)
    tin = sum(x['exec'].get('tokens_in') or 0 for x in attempts)
    tout = sum(x['exec'].get('tokens_out') or 0 for x in attempts)

    # verified_pass 到底证明了什么 —— 写在报告里，不让调用方自己猜
    MEANING = {
        'verified_pass': '指定的验收命令在「这份产物」上返回了 0',
        'verified_fail': '指定的验收命令在「这份产物」上返回了非 0',
        'unverified': '验收器本身有问题（跑不了/超时/被篡改），既不能算通过也不能算失败',
    }

    # 先算好文件变化（下面 report 里两处要用：workspace_changes 和 acceptance_reliability）
    report_ws_changes = diff_snapshot(snap_before, dir_snapshot(workdir))

    report = {
        'schema_version': 1,
        'ok': final_status == 'verified_pass',
        # 语义边界：verified_pass 不承诺什么
        'meaning': MEANING.get(final_status, ''),
        'does_not_promise': [
            '产物没有被污染或篡改（只算了哈希，不代表内容对）',
            '运行环境没有被破坏',
            '验收命令覆盖了需求的全部（漏测就会漏判）',
            '这段代码安全（run_cmd 仍在宿主机执行）',
        ],
        # 证据：验的是哪条命令、哪份产物
        # 篡改痕迹（从最后一轮验收结果里取；没有就是空）
        'tamper_stage': (v1 or v2 or {}).get('tamper_stage') if attempts else None,
        'tampered': (v1 or v2 or {}).get('tampered') if attempts else None,
        # 第四批-11：unverified 的细分原因。pass/fail 时是 None
        'unverified_reason': (
            (v1 or v2 or {}).get('unverified_reason')
            if attempts and final_status == 'unverified' else None
        ) if attempts else None,
        # 调用方该做什么 —— 只需处理这三个值，不用管具体原因
        'unverified_action': (
            unverified_action((v1 or v2 or {}).get('unverified_reason'))
            if attempts and final_status == 'unverified' else None
        ) if attempts else None,
        # workdir 像不像真项目
        'real_repo_markers': repo_hits,
        # 模型改了什么（只看 workdir 内）
        'workspace_changes': report_ws_changes,
        # 执行记录（四家评审后从「审计日志」降级改名 —— 它不承诺防篡改）
        'execution_trace': _build_trace(attempts),
        # 第 7 项：验收结果的可信度。
        # 快照被截断时，验收虽然在干净产物上通过了，
        # 但「只改了这些文件」这个结论不可信 —— 看不到的那些也可能改了。
        'acceptance_reliability': (
            'partial'
            if (report_ws_changes or {}).get('status') == 'inconclusive'
            else 'full'
        ),
        'acceptance_reliability_note': (
            'partial 表示：验收命令本身跑通了，但文件变化快照不完整，'
            '「除了这些没改别的」这个结论不可信。'
            if (report_ws_changes or {}).get('status') == 'inconclusive'
            else ''
        ),
        'evidence': {
            'verify_command': a.verify,
            'verifier_snapshot': verifier_snap,
            'artifacts': artifact_hashes(workdir, a.deliverable),
            'exit_code': v1.get('exit_code') if attempts else None,
        },
        'verify_isolation': {
            'safe': iso_safe,
            'warnings': iso_warns,
            # 重要：如果 safe=False，verified_pass 的可信度要打折 ——
            # 被测模型有可能改过验收器。
        },
        'status': final_status,
        'escalated': escalated,
        'deliverable': a.deliverable,
        'workdir': workdir,
        'attempts': attempts,
        'total_seconds': total_seconds,
        'tokens_in': tin,
        'tokens_out': tout,
    }

    # ---- 人看的输出 ----
    if not a.json:
        print('=' * 66)
        print(' orch_deliver —— 带验收的交付')
        print('=' * 66)
        print('  任务      %s' % a.task[:60])
        print('  工作目录  %s' % workdir)
        if a.deliverable:
            print('  要交      %s' % a.deliverable)
        print()
        for x in attempts:
            ex, vf = x['exec'], x['verify']
            print('  [第 %d 轮] %s' % (x['attempt'], x['model']))
            print('            执行   exit=%s  停止原因=%s  轮数=%s  用时=%ss  预算=%ss'
                  % (ex['exit_code'], ex['stop_reason'], ex['rounds'],
                     ex['seconds'], ex.get('budget_seconds')))
            if ex.get('error'):
                print('            错误   %s' % ex['error'])
            print('            验收   %s%s' % (
                vf['status'],
                ('（%s）' % vf['reason']) if vf['reason'] else ''))
            if vf['stdout'].strip():
                tail = vf['stdout'].strip().split('\n')[-3:]
                for l in tail:
                    print('                   | ' + l[:90])
            print()
        print('-' * 66)
        icon = {'verified_pass': '✓', 'verified_fail': '✗', 'unverified': '?'}
        print('  最终：%s %s' % (icon.get(final_status, '?'), final_status))
        if escalated:
            print('  （升级过：%s → %s）' % (a.model, a.fallback_model))
        if final_status == 'unverified':
            print('  注意：这是「未验证」，不是通过，也不是失败 —— 验收器本身有问题')
        if final_status == 'verified_pass' and not iso_safe:
            print()
            print('  ⚠ 但验收器在 workdir 内，被测模型可能改过它。')
            print('    这个 PASS 不可全信 —— 建议把验收脚本放到 workdir 外面重跑。')
        print('  用时 %.1fs   token in=%d out=%d' % (total_seconds, tin, tout))
        print()

        # 模型改了哪些文件（只看 workdir 内）
        ch = report.get('workspace_changes') or {}
        if ch.get('status') == 'inconclusive':
            pc = ch.get('partial_counts') or {}
            print('  ⚠ 文件变化清单不完整（快照被截断）：')
            print('    ' + (ch.get('warning') or '')[:70])
            print('    能看到的部分：新增 %s / 修改 %s / 删除 %s（具体文件名不给 —— '
                  '这是不完整清单，拿去当全量会误判）'
                  % (pc.get('added'), pc.get('modified'), pc.get('removed')))
            print()
        elif ch.get('added') or ch.get('modified') or ch.get('removed'):
            print('  模型改了这些文件（只在 workdir 内看得见）：')
            for x in (ch.get('added') or [])[:6]:
                print('    + ' + x)
            for x in (ch.get('modified') or [])[:6]:
                print('    ~ ' + x)
            for x in (ch.get('removed') or [])[:6]:
                print('    - ' + x)
            print()

        # verified_pass 到底证明什么 —— 不给用户留误解空间
        if final_status == 'verified_pass':
            print('  这个「通过」证明的是：')
            print('    ' + (report.get('meaning') or '指定的验收命令返回了 0'))
            print('  它不证明：')
            # 注意：does_not_promise 在 report 里，不在 MEANING 里
            # （原来写成 MEANING['does_not_promise'] → KeyError，人看输出直接崩）
            for line in (report.get('does_not_promise') or []):
                print('    · ' + line)
        print('=' * 66)
    else:
        print(json.dumps(report, ensure_ascii=False))

    # 状态面板：结束
    if _ost and _tid:
        try:
            _map = {'verified_pass': 'pass', 'verified_fail': 'fail',
                    'unverified': 'unverified'}
            _ost.finish(_tid, _map.get(final_status, 'error'),
                        tokens_in=tin, tokens_out=tout,
                        note_text='%s（%s）' % (final_status,
                                                '升级过' if escalated else '一轮'))
        except Exception:
            pass

    if a.out:
        io.open(a.out, 'w', encoding='utf-8').write(
            json.dumps(report, ensure_ascii=False, indent=2))
        if not a.json:
            print(' 报告写到 %s' % a.out)

    # 退出码
    if final_status == 'verified_pass':
        return 0
    if final_status == 'unverified':
        return 3
    return 1


if __name__ == '__main__':
    sys.exit(main())
