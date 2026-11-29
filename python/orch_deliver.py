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
      --workdir ./my-test-output \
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

from orch_env import build_env
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# 能探测的就别写死：解释器和 llm_chat 都从 orch_config 拿
from orch_env import PY, LLM_CHAT
HERE = os.path.dirname(os.path.abspath(__file__))

# 状态面板（可选）—— 写不进去也不影响主流程
try:
    import orch_status as _ost
except Exception:
    _ost = None
AGENT = os.path.join(HERE, 'orch_agent.py')

# 编译器目录由 lib 外的 orch_env.cxx_dirs() 统一管（2026-11-28）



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


# ============================================================
# 「没跑完」的停止原因（2026-11-29 加，SOL 评估后定的）
# ============================================================
#
# ★ 为什么单独抽出来：
#   SOL 指出「『坏的东西必须红』≠『所有异常都返回 verified_fail』」。
#   一个任务可能：
#     · 真的跑完了，产物确实不合格   → verified_fail（验收器的结论可信）
#     · 压根没跑完（取消/超时/崩溃） → 产成品是半成品，**验它没有意义**
#
#   原代码的问题：agent 一返回就**立刻验收**，不管它为什么停。
#   于是：
#     取消（stop_reason=cancelled）→ 半成品 → 验收 → verified_fail
#     父进程消失（parent_gone）    → 同上
#     超时（max_seconds）           → 同上
#   而用户看到 verified_fail 会以为「模型干砸了」，
#   真相是「它还没干完」—— 这是两种完全不同的结论。
#
#   ★ SOL 的判据：
#       有效验收确实证明不满足要求     → verified_fail
#       生产中断/验收器崩溃/证据损坏   → unverified + 结构化原因
#       尚未完成                       → **不是 unverified，是「还没有结论」**
#
#   实现上：没跑完 → 跳过验收，判 unverified，并写清 stop_reason。
#   （「还没有结论」在状态机里就是 state 不到 completed。
#     但 sync 模式下工具必须返回一个三态给调用方，所以用 unverified + reason。）

# ★ 2026-11-29 二次修正（我第一版把 max_seconds 也拦了，结果 tristate 红了）：
#
#   第一版我拦了全部「没跑完」的原因，包括 max_seconds / max_rounds / max_tokens。
#   但**原来这些是会去验收的** —— 用户和测试都依赖那个行为：
#     tristate 里「验收必失败」那个用例用的是 `--max-seconds 60`，
#     而 agent 正常收工后验收命令 exit 1 → 应该判 verified_fail（exit 1）。
#     我一拦，它就变成 unverified（exit 3）→ 三态语义被我改坏了。
#
#   所以收窄范围：**只拦「用户主动停」和「父进程消失」这两种**。
#   这两种原来根本不存在（是今天新加的 stop_reason），
#   拦它们不会改变任何既有行为。
#
#   ★ 更彻底的「半成品不验收」留给以后：那需要先把
#     「超时算不算半成品」这件事和用户确认清楚 —— 因为
#     「跑了 30 分钟超时，产物写了大半」和「5 秒就崩了」不是一回事。

# 只拦这两种：它们的产物**必然**不完整（任务是被外部打断的）
INCOMPLETE_STOP_REASONS = ('cancelled', 'parent_gone')

# 下面这个是「跑完的可能性低」的名单 —— 只用于决定要不要升级，不用于拦验收
LIKELY_INCOMPLETE_REASONS = (
    'max_seconds', 'max_seconds_reached', 'max_rounds', 'max_tokens',
    'no_progress', 'llm_error',
) + INCOMPLETE_STOP_REASONS


def is_incomplete(stop_reason):
    """这次执行到底跑完了没有。跑完 = 产物可验；没跑完 = 验它就是误导。"""
    return (stop_reason or '') in INCOMPLETE_STOP_REASONS


def _parent_alive_pid(pid):
    """这个 PID 还活着吗（用于决定要不要给 agent 传 --parent-pid）。"""
    if not pid or pid <= 0:
        return False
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
                return code.value == 259      # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def run_attempt(model, task, workdir, max_seconds, allow, extra_argv=None,
                min_seconds=0, timeout_pad=120, agent_script=None,
                context_mode='fresh', status_id=None, inherit_path=None):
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
    # ★ 2026-11-28：把任务 id 传给 agent，让它能在主循环里检查「有没有人要停我」。
    #   status_id 为 None 时**不加这个参数** —— 老行为完全不变。
    if status_id:
        argv += ['--status-id', str(status_id)]

    # ★ 2026-11-29（C 方案）：继承了历史就传给 agent。
    #   升级轮也带着 —— 让另一个模型也能看到背景（C 的本意）。
    if inherit_path:
        argv += ['--inherit-messages', str(inherit_path)]

    # ★ 2026-11-29（实测：「我把对话停了，那边还在继续跑」）：
    #
    #   **三层孤儿**：
    #     DSH（Node）→ orch_deliver（Python）→ orch_agent（Python）
    #   原来只修了第二层（deliver 死了 agent 停）。
    #   但实测发现：DSH 停了，orch_deliver **不跟着停**（它是独立进程），
    #   于是 agent 的父（deliver）还活着 → agent 也继续跑。
    #
    #   orch_deliver 自己没法检测父进程（它阻塞在 subprocess.run 里）。
    #   但它**知道**自己的父 PID —— 把它传给 agent，让 agent 一起看着。
    # ★ 2026-11-29 修（async 模式实测暴露的）：
    #
    #   原来无条件传 --parent-pid str(os.getppid()) —— 让 agent 检查「祖父」。
    #
    #   但 async 模式下：父进程**按设计立刻退出**（它是 detached 的），
    #   于是 agent 一起来就看到「祖父没了」→ stop_reason=parent_gone
    #   → 轮数 0 → 任务立刻死。实测日志：
    #       执行 exit=0 停止原因=parent_gone 轮数=0 用时=0.2s
    #
    #   修法：async 子进程不传 --parent-pid。
    #   agent 仍然会检查它**自己的父**（_ORIG_PPID = async 子进程）——
    #   那才是它真正的「上级」，保护不减。
    #
    #   判断依据：父进程还活着才传（async 的父已经退了 → 不传）
    _ppid = os.getppid()
    if _ppid and _ppid > 1 and _parent_alive_pid(_ppid):
        argv += ['--parent-pid', str(_ppid)]
    if min_seconds:
        argv += ['--min-seconds', str(min_seconds)]
    if extra_argv:
        argv += extra_argv

    t0 = time.time()
    try:
        p = subprocess.run(
            argv,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=build_env(), cwd=workdir,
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

            # ★ 2026-11-28 修（真实使用抓到的真 bug，不是评审说的）
            #
            # 实测场景（WPS 自启任务）：
            #   模型在 30 秒里读了同一个测试文件 **78 次**，一次都没写文件，
            #   跑满 40 轮被截断，而 **ok=True**。
            #
            # 根因：orch_agent.py 的退出码是
            #     `return 0 if stop_reason != 'llm_error' else 1`
            #   所以「跑满轮数被截断」也是退出码 0 → rec['ok'] = True
            #   → step_agent 以为「派活成功了」→ 上层拿到 ok=True 却什么都没有。
            #
            #   这是比「代码有 bug」更糟的一类：**它会不会被误判成成功**。
            #   三态判定（verified_pass/fail/unverified）本来就是为了防这个，
            #   结果在它前面先被 ok=True 骗过去一次。
            #
            # 修法：截断不算完成。
            #   · no_tool_calls  → 模型主动收工（算完成，ok 保持 True）
            #   · max_rounds / max_seconds / max_tokens → 被截断（ok=False）
            #   · llm_error → 退出码本来就非 0（ok=False）
            _TRUNCATED = ('max_rounds', 'max_seconds', 'max_tokens')
            _sr = rec['stop_reason']
            if rec['ok'] and _sr in _TRUNCATED:
                rec['ok'] = False
                rec['error'] = (
                    '模型没做完就被截断了（stop_reason=%s，跑了 %s 轮 / %s 秒）。'
                    '这不代表「活干完了」—— 只是没时间了。'
                    '要么加大预算重试，要么把任务拆小。'
                    % (_sr, rec.get('rounds'), rec.get('seconds')))
            rec['tokens_in'] = d.get('tokens_in')
            rec['tokens_out'] = d.get('tokens_out')
            # ★ 读磁盘副本 —— 用**调度器自己记的 audit_path**，
            #   不用 agent 在 JSON 里报的（四家一致要求：路径不该由 agent 上报）。
            #   「存在性」和「内容」在**同一个时点**确定，之后不再查（避免 TOCTOU）。
            _disk = []
            _bad_lines = []          # 坏行（解析不了的），后面会报出来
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
                            # ★ 2026-11-29：跳过的坏行要计数。
                            #   原来纯 pass —— 审计记录坏了几行没人知道。
                            #   不报错是对的（一行坏不该毁掉整份记录），
                            #   但**必须留下痕迹**。
                            #
                            #   ★ 用列表而不是 int：Python 的 locals() 对函数
                            #     局部变量是**只读**的，`locals()['x'] = 1` 不生效。
                            #     列表的 append 是原地修改，一定生效。
                            _bad_lines.append(_ln[:60])
            except Exception:
                _disk_read_ok = False
            if _bad_lines:
                sys.stderr.write(
                    '[orch_deliver] 提示：审计日志有 %d 行解析失败'
                    '（已跳过，不影响本次判定）。第一行样例：%s\n'
                    % (len(_bad_lines), _bad_lines[0]))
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

# 验收器的一切已经拆到 orch_verify.py（2026-11-28）
#
# 拆的理由：这 811 行（原 L408-1218）全是「验收器相关」，
# 和「派活给模型」是两件事，混在一起改起来要来回翻 1000 行。
#
# 这里 re-export，让 orch_chain.py 不用改（它在用这 3 个）：
#   run_verify / snapshot_verifier / verify_with_tamper_check
from orch_verify import (          # noqa: F401  (re-export, 故意不直接用)
    _runnable_cmd,
    check_verify_isolation,
    _is_interpreter,
    _is_option,
    _looks_like_value,
    _candidates_from_string,
    _verifier_files,
    verifier_coverage_warning,
    snapshot_verifier,
    check_verifier_untampered,
    preflight_verify,
    run_verify,
    looks_like_real_repo,
    dir_snapshot,
    diff_snapshot,
    artifact_hashes,
    unverified_action,
    verify_with_tamper_check,
)

def run_async_mode(a):
    """async 模式：登记 + 起独立子进程 + 立刻返回 job_id。

    设计要点（SOL 判断 4）：
      子进程跑的还是**原来那套 sync 逻辑**（三层阻塞照旧）。
      变的只有「谁在这里等」：sync = 父进程等，async = 子进程等。
      所以执行 / 验收 / 取消逻辑**完全共用**。
    """
    # ---- ① 检查 allowAsync（默认关闭 = 保守）----
    allowed = getattr(a, 'allow_async', False)
    if not allowed:
        try:
            import orch_config as _c
            allowed = (((_c.load().get('defaults') or {})
                        .get('allowAsync')) is True)
        except Exception:
            allowed = False
    if not allowed:
        print('拒绝：async 模式没开。')
        print('  到 orch-config.json 设 "defaults": {"allowAsync": true}，')
        print('  或者在面板「设置」页打开「允许异步派活」。')
        print('  ★ 默认关闭是故意的：异步会打破「派出去的活和这轮对话共同存亡」。')
        return 2

    if not _ost:
        print('拒绝：orch_status 没加载，async 模式需要它记 job_id。')
        return 2

    # ---- ② 父进程先登记 ----
    workdir = os.path.normpath(os.path.abspath(a.workdir))
    os.makedirs(workdir, exist_ok=True)
    tid = _ost.begin('deliver', a.model, a.task or '', workdir,
                     mode='async', session_id=getattr(a, 'session_id', '') or '')
    _ost.set_state(tid, 'queued', note_text='async 已登记，等子进程接管')

    # ---- ③ 拼子进程参数 ----
    child_argv = [sys.executable, os.path.abspath(__file__)]
    for key, val in (('--task', a.task), ('--task-file', a.task_file),
                     ('--model', a.model), ('--workdir', a.workdir),
                     ('--deliverable', a.deliverable),
                     ('--verify-file', a.verify_file),
                     ('--verify', a.verify),
                     ('--fallback-model', a.fallback_model),
                     ('--agent-script', a.agent_script)):
        if val:
            child_argv += [key, str(val)]
    child_argv += ['--max-seconds', str(a.max_seconds)]
    if getattr(a, 'min_seconds', 0):
        child_argv += ['--min-seconds', str(a.min_seconds)]
    child_argv += ['--max-attempts', str(a.max_attempts)]
    child_argv += ['--verify-timeout', str(a.verify_timeout)]
    if getattr(a, 'allow', None):
        child_argv += ['--allow', a.allow]
    if getattr(a, 'context_mode', None):
        child_argv += ['--context-mode', a.context_mode]
    # 子进程：sync + 接管 tid + 跳过 allowAsync
    child_argv += ['--mode', 'sync', '--reuse-tid', tid, '--allow-async']

    # ---- ④ 起子进程（detached）----
    try:
        try:
            import orch_config as _ch
            _home = _ch.DSH_HOME
        except Exception:
            _home = os.path.join(os.path.expanduser('~'), '.dsh')
        _log_dir = os.path.join(_home, 'orch-async-logs')
        os.makedirs(_log_dir, exist_ok=True)
        _log_path = os.path.join(_log_dir, '%s.log' % tid)
        _log = io.open(_log_path, 'w', encoding='utf-8')
        _kw = {}
        if os.name == 'nt':
            # DETACHED_PROCESS(0x8) | CREATE_NEW_PROCESS_GROUP(0x200)
            _kw['creationflags'] = 0x00000008 | 0x00000200
        else:
            _kw['start_new_session'] = True
        _child = subprocess.Popen(child_argv, stdout=_log,
                                  stderr=subprocess.STDOUT,
                                  env=build_env(), cwd=workdir, **_kw)
    except Exception as _e:
        _ost.set_state(tid, 'failed', conclusion='unverified',
                       note_text='async 子进程起不来：%s' % str(_e)[:100])
        _ost.finish(tid, 'error', note_text='async 启动失败')
        print('拒绝：async 子进程起不来（%s: %s）'
              % (type(_e).__name__, str(_e)[:160]))
        return 2

    # ---- ⑤ 更新状态（记子进程 pid）----
    try:
        with _ost._file_lock():
            _d = _ost._read()
            if tid in (_d.get('tasks') or {}):
                _d['tasks'][tid]['pid'] = _child.pid
                _d['tasks'][tid]['state'] = 'running'
                _d['tasks'][tid]['notes'] = (
                    (_d['tasks'][tid].get('notes') or [])
                    + [{'at': _ost._now(),
                        'text': 'async 子进程 pid=%d，日志 %s'
                                % (_child.pid, _log_path)}])
                _ost._write(_d)
    except Exception as _e2:
        sys.stderr.write('[orch_deliver] 提示：async 状态更新失败（%s）\n'
                         % str(_e2)[:100])

    # ---- ⑥ 立刻返回 ----
    if getattr(a, 'json', False):
        print(json.dumps({'ok': True, 'mode': 'async', 'job_id': tid,
                          'pid': _child.pid, 'workdir': workdir,
                          'log': _log_path}, ensure_ascii=False))
    else:
        print('=' * 66)
        print('  async 模式：已派出，不阻塞')
        print('=' * 66)
        print('  job_id : %s' % tid)
        print('  子进程 : pid=%d' % _child.pid)
        print('  日志   : %s' % _log_path)
        print()
        print('  ★ 它**不会**自动回到这个对话'
              '（DSH 没有「完成即唤醒」的 API）。')
        print('    稍后自己看面板，或让调度定期检查。')
    return 0


def _contexts_root():
    """归档根目录。和 orch_agent / orch_contexts 保持一致。"""
    try:
        import orch_config as _c
        home = _c.DSH_HOME
    except Exception:
        home = os.path.join(os.path.expanduser('~'), '.dsh')
    return os.path.join(home, 'orch-contexts')


def backfill_conclusion(job_id, conclusion, mode='sync'):
    """验收完把结论写回归档的 meta.json。

    ★ 2026-11-29 加（实测发现 list 里「结论」列是空的）：
      agent 归档的时候还不知道结论 —— 结论是 orch_deliver 验收后才定的。
      所以这里补一次。

    ★ 为什么不管失败：meta 写不了不影响交付（对话已经存好了），
      但**要说出来** —— 静默失败正是这个项目反复栽的坑。
    """
    if not job_id:
        return False
    try:
        p = os.path.join(_contexts_root(), job_id, 'meta.json')
        if not os.path.exists(p):
            return False
        d = json.loads(io.open(p, encoding='utf-8').read())
        d['conclusion'] = conclusion
        d['mode'] = mode
        io.open(p, 'w', encoding='utf-8', newline='\n').write(
            json.dumps(d, ensure_ascii=False, indent=2))
        return True
    except Exception as e:
        sys.stderr.write('[orch_deliver] 提示：回填结论到归档失败（%s）\n'
                         % str(e)[:120])
        return False


def run_verify_selfcheck(verify_spec, workdir, timeout=60):
    """跑 orch_verify_selfcheck.py 检查验收器挡不挡得住坏产物。

    ★ 2026-11-29 加（Astra 的「轻量 self-check」）：
      verified_pass 只代表「你写的那个命令退出码 0」。
      如果验收脚本太松（断言太浅、只测 happy path、甚至 sys.exit(0)），
      它会报 pass，而产物可能是错的。
      ★ 插件不防这个，也防不了 —— 只有你能验证你自己的尺子。
      ★ 但这件事可以机械化。

    返回 (ok, summary)。ok=False 表示「验收器可能挡不住」，但**不阻止**继续。
    """
    import json as _json
    import subprocess as _sp
    here = os.path.dirname(os.path.abspath(__file__))
    sc = os.path.join(os.path.dirname(here), 'orch_verify_selfcheck.py')
    if not os.path.exists(sc):
        return True, '（找不到 orch_verify_selfcheck.py，跳过）'
    try:
        r = _sp.run(
            [sys.executable, sc,
             '--verify', verify_spec,
             '--artifact', workdir,     # ★ 必填参数（第一次漏了）
             '--workdir', workdir,
             '--timeout', str(timeout),
             '--json'],
            capture_output=True, timeout=timeout * 4)
    except Exception as e:
        return True, '（自检自己崩了：%s，跳过）' % type(e).__name__
    out = (r.stdout or b'').decode('utf-8', 'replace')
    # ★ 2026-11-29 修：自检的输出是「标题 + 结果 + JSON 块」，
    #   直接 json.loads 会失败（前面有非 JSON 内容）。
    #   实测格式：
    #     ============ 验收器自检 ============
    #       【基线】原样跑一次 → verified_pass
    #       ✓ empty      验收器变红（正确）
    #     ============
    #     { ok: true, results: [...] }
    #   → 从**最后一个** '{' 开头的行开始截。
    d = None
    for _marker in ('\n{', '{\n'):
        _i = out.rfind(_marker)
        if _i >= 0:
            _cand = out[_i + 1:] if _marker == '\n{' else out[_i:]
            try:
                d = _json.loads(_cand)
                break
            except Exception:
                continue
    if d is None:
        return True, '（自检输出里找不到可解析的 JSON，跳过）'
    bad = []
    for item in (d.get('checks') or d.get('results') or []):
        if isinstance(item, dict) and item.get('ok') is False:
            bad.append(str(item.get('kind') or item.get('name') or '?'))
    if bad:
        return False, '★ 验收器挡不住这些坏版本：%s' % ', '.join(bad[:4])
    return True, '验收器能挡住坏产物 ✓'


def prepare_inherit(job_id, new_task, max_tokens, workdir,
                    use_relevance=True):
    """读旧任务的归档 → 裁到预算 → 写成临时文件，返回路径（给 agent 的 --inherit-messages）。

    ★ C 方案（用户的判断）：
      「独立 agent 对话也是有价值的。毕竟这样就不用让新一轮
        零记忆地重新读一遍要求。」

    ★★ 三条 SOL 指出的必须守住的东西：

      ① **不继承旧任务的验收**（由调用方在 main 里强制要求新 --verify）
      ② **不假装「恢复旧任务」**：
         旧历史只是背景。标记文案由 orch_agent 那边加
         （「那个任务已经结束了，不要试图完成它未完成的事」）。
      ③ **必须裁剪**（「保存得下 ≠ 请求发得进去」）：
         用 orch_trim.trim_context 成对处理 tool_call/tool_result。

    返回 (path, err_msg)。err_msg 非空表示失败。
    """
    d = os.path.join(_contexts_root(), job_id)
    mp = os.path.join(d, 'messages.json')
    if not os.path.exists(mp):
        return None, ('找不到 %r 的归档（%s）。'
                      '用 python orch_contexts.py list 看看有哪些' % (job_id, mp))
    try:
        data = json.loads(io.open(mp, encoding='utf-8').read())
    except Exception as e:
        return None, '归档的 messages.json 解析失败：%s' % str(e)[:160]
    old = data.get('messages') or []
    if not old:
        return None, '归档里没有 messages（空的）'

    # ---- 裁剪（C 的核心难点，SOL 的坑②）----
    try:
        import orch_trim as _trim
        if use_relevance and hasattr(_trim, 'pick_relevant'):
            # ★ 第 3 步：按「和新任务的相关度」挑，而不是从最老开始扔
            trimmed, rep = _trim.pick_relevant(old, new_task, max_tokens)
        else:
            trimmed, rep = _trim.trim_context(old, max_tokens)
    except Exception as e:
        return None, ('裁剪模块不可用（%s）—— 直接塞进去可能超限，'
                      '为安全起见拒绝' % str(e)[:120])

    # ---- 完整性自检（裁剪后必须过）----
    try:
        import orch_trim as _trim2
        probs = _trim2.self_check(trimmed)
        if probs:
            return None, ('裁剪后协议坏了（%s）—— 拒绝用这份历史'
                          % '; '.join(probs[:3]))
    except Exception:
        pass

    # ---- 写临时文件 ----
    import tempfile as _tf
    fd, path = _tf.mkstemp(prefix='orch-inherit-', suffix='.json')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump({'schema_version': 1, 'messages': trimmed,
                       'source_job_id': job_id},
                      f, ensure_ascii=False)
    except Exception as e:
        return None, '写继承临时文件失败：%s' % str(e)[:120]

    # 打印裁剪报告（让人知道发生了什么）
    print('  继承上下文：%d 条 → %d 条，%d → %d token（预算 %d）'
          % (len(old), len(trimmed),
             rep['before_tokens'], rep['after_tokens'], max_tokens))
    if rep.get('truncated_head'):
        print('  ⚠ 原始任务描述太长，已截断')
    for note in (rep.get('notes') or []):
        print('  ⚠ %s' % note)
    return path, None


def normalize_args(a):
    """把命令行参数整理成可直接用的形态。返回 (workdir, err_code)。

    ★ 2026-11-29 从 main 提取（优化第 2 步第二刀，SOL 说的「参数归一化」）。

    ★ 做了什么（四件，全是不改语义的整理）：
      ① --task-file → 读进 a.task（命令行塞不下多行）
      ② 校验 a.task 非空
      ③ --verify-file → 读进 a.verify
      ④ --fallback-model 与 --max-attempts 矛盾时警告
      ⑤ --workdir → 绝对路径 + normpath + 建目录

    ★★ 为什么返回 workdir（而不是像上一个函数那样什么都不返回）——
       这是上次失败教训的应用：
       我先 grep 了「这段定义的局部变量后面还有谁在用」，
       发现 `workdir` 后面被用了 **31 处**（L888 / L915 / L924 ...）。
       所以它必须**返回**出去，不能吞在函数里。

    ★ 行为完全不变：
      · 找不到 task 文件 → (None, 2)
      · task 为空        → (None, 2)
      · 找不到 verify 文件 → (None, 2)
      · 正常             → (workdir, None)

    ★ 注意：**async 分流不在这里**（它在 main 里，紧跟本函数调用之后）。
      因为 run_async_mode 要用完整的 a，那是流程控制不是参数整理。
    """
    # ① 长任务描述从文件读（命令行塞不下多行文本）
    if a.task_file:
        if not os.path.exists(a.task_file):
            print('ERR 找不到任务文件：%s' % a.task_file, file=sys.stderr)
            return None, 2
        a.task = io.open(a.task_file, encoding='utf-8',
                         errors='replace').read()
    # ② 校验
    if not a.task:
        print('ERR 要 --task 或 --task-file', file=sys.stderr)
        return None, 2

    # ③ 验收命令从文件读
    if a.verify_file:
        if not os.path.exists(a.verify_file):
            print('ERR 找不到验收命令文件：%s' % a.verify_file,
                  file=sys.stderr)
            return None, 2
        a.verify = io.open(a.verify_file, encoding='utf-8',
                           errors='replace').read().strip()

    # ④ 参数自相矛盾时明确说，别默默忽略
    if a.fallback_model and a.max_attempts < 2:
        print('[警告] 传了 --fallback-model 但 --max-attempts=%d，升级不会发生'
              % a.max_attempts, file=sys.stderr)

    # ⑤ workdir 归一化
    if os.path.isabs(a.workdir):
        workdir = a.workdir
    else:
        # 用调用者的当前目录，不是脚本所在目录。
        # （原来是 HERE，会让 `--workdir ./test` 跑到脚本目录下）
        workdir = os.path.abspath(a.workdir)
    workdir = os.path.normpath(workdir)
    os.makedirs(workdir, exist_ok=True)
    return workdir, None


def warn_if_real_repo(repo_hits, workdir, force_real_repo, json_mode):
    """真项目就警告/拒绝。返回 2 = 拒绝，None = 继续。

    ★ 2026-11-29 从 main 提取（优化第 2 步第一刀，630 → 601 行）。

    ★★ 为什么要**传 repo_hits** 而不是自己算 —— 这是第一次提取失败的原因：
       我第一版把 `repo_hits = looks_like_real_repo(workdir)` 也挪进了函数，
       结果 main 后面 L1177 还有一句：
           'real_repo_markers': repo_hits,
       那是写进报告 JSON 的 → 变量不存在 → **NameError** →
       端到端从 10/10 掉到 8/10，trace_baseline 的 diff 也立刻报警。

       ★ 教训：**提取一段代码前，必须查「它定义的变量后面还有谁在用」。**
         用 grep 那个变量名，比肉眼扫可靠。

    ★ 行为完全不变（五个分支）：
      · 真项目 + 没 force + json   → 打印 JSON + return 2
      · 真项目 + 没 force + 人看   → 打印框   + return 2
      · 真项目 + force  + 人看     → 打印警告后继续（None）
      · 真项目 + force  + json     → 静默继续（None）
      · 不是真项目                  → 静默继续（None）
    """
    if repo_hits and not force_real_repo:
        warn = (
            'workdir 看起来是个真项目（发现: %s）。\n'
            '模型会在里面执行命令、改文件 —— 误删/改坏的代价和一次性目录不同。\n'
            '建议：把项目复制到临时目录再跑（orch_many 的 base 参数会自动这么做）。\n'
            '确认要在原地改，加 --force-real-repo。' % ', '.join(repo_hits)
        )
        if json_mode:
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
    if repo_hits and force_real_repo and not json_mode:
        print('[警告] 你用了 --force-real-repo，正在真项目里跑：')
        print('  ' + workdir)
        print('  发现: %s' % ', '.join(repo_hits))
        print()
    return None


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
    ap.add_argument('--min-seconds', type=float, default=0,
                    help='最少跑这么多秒（0 = 不要求）。'
                         '主要用途：手动测试「停止」功能时，'
                         '让任务活久一点，你才有时间点按钮。')
    ap.add_argument('--fallback-max-seconds', type=int, default=0,
                    help='升级那一轮的预算。默认 0 = 自动用 max-seconds × 1.5。'
                         '为什么：第一轮常常是因为时间不够失败的，'
                         '升级后给同样的时间，结果大概率还是一样。')
    ap.add_argument('--max-attempts', type=int, default=2, help='最多几轮，默认 2')
    ap.add_argument('--verify-timeout', type=int, default=300, help='验收命令超时，默认 300')
    ap.add_argument('--allow', default='python,g++,gcc,node',
                    help='允许模型执行的命令前缀')
    ap.add_argument('--out', default='', help='报告写到哪（JSON）')
    ap.add_argument('--session-id', default='', help='会话 id（写进状态文件，用于按会话过滤）')
    ap.add_argument('--json', action='store_true', help='stdout 只输出 JSON')
    ap.add_argument('--force-real-repo', action='store_true',
                    help='允许在看起来是真项目（有 .git/package.json 等）的目录里跑。'
                         '默认会警告并建议改用一次性副本。')
    ap.add_argument('--allow-inrepo-verify', action='store_true',
                    help='允许验收脚本放在 workdir 里（默认拒绝）。'
                         '放了就要接受风险：被测模型可以改它伪造 verified_pass。'
                         '如果放行，跑前跑后的哈希校验仍会执行 —— '
                         '真被改了会判 unverified，但那时任务已经跑了。')
    # ★ 2026-11-29 加（Astra：「orch_deliver 对新验收脚本做轻量 self-check」）
    #   ★ 默认关 —— Astra 说「不每轮跑，否则增加主流程复杂度和上下文成本」。
    #   开启后，在跑任务之前先验一下你的验收器挡不挡得住坏产物。
    ap.add_argument('--selfcheck', action='store_true',
                    help='跑任务前先自检验收器挡不挡得住坏产物（默认关）')
    _cfg_mode = 'continue'
    try:
        import orch_config as _oc
        _cfg_mode = _oc.context_mode()
    except Exception as _e_cfg:
        # ★ 2026-11-29：读配置失败要用默认值，但**必须说出来**。
        #   原来纯 pass —— 用户改了 contextMode 却因为读取异常没生效，
        #   他完全不会知道（和「配置改了但没反应」是同一个坑）。
        sys.stderr.write(
            '[orch_deliver] 提示：读不到 contextMode 配置（%s: %s），'
            '用默认 continue。\n'
            % (type(_e_cfg).__name__, str(_e_cfg)[:80]))
    ap.add_argument('--context-mode', default=_cfg_mode,
                    choices=['fresh', 'continue'],
                    help='任务内部的对话粒度。continue（默认）=连贯；fresh=每轮清空。'
                         '任务之间本来就是新会话，不用切。')
    ap.add_argument('--inherit-from', default=None,
                    help='（C 方案）从哪个 job_id 的归档里读「历史上下文」。'
                         '读了就带着那份历史起一个新任务 —— '
                         '模型不用从零重读需求。'
                         '★ 会强制要求新的 --verify（不继承旧验收）。')
    ap.add_argument('--inherit-max-tokens', type=int, default=60000,
                    help='继承历史的预算（token）。默认 60000 —— '
                         '原来的 900000 几乎等于不裁，旧任务整份塞进新任务。')
    ap.add_argument('--no-relevance', action='store_true',
                    help='继承时不按相关性挑，改为「从最老开始扔」的老行为。')
    ap.add_argument('--mode', choices=['sync', 'async'], default='sync',
                    help='sync（默认）= 阻塞等到三态结论；'
                         'async = 立刻返回 job_id，后台跑。'
                         'async 需要 orch-config.json 的 allowAsync=true。')
    ap.add_argument('--reuse-tid', default=None,
                    help='（内部用）接管已 begin() 的任务 id')
    ap.add_argument('--allow-async', action='store_true',
                    help='（内部用）子进程跳过 allowAsync 检查')
    ap.add_argument('--agent-script', default='',
                    help='用哪个 agent 脚本执行（默认 orch_agent.py）。'
                         '测试时换成替身可以做确定性故障注入。')
    a = ap.parse_args()

    # ★ 2026-11-29 参数归一化提取成函数（优化第 2 步第二刀，行为完全不变）
    #   ★ workdir 必须接出来 —— 后面 31 处要用（这是上次提取失败的教训）
    workdir, _nerr = normalize_args(a)
    if _nerr is not None:
        return _nerr

    # ★ 2026-11-29（C 方案）：继承历史上下文
    #
    #   用户的判断：「独立 agent 对话也是有价值的。
    #   毕竟这样就不用让新一轮零记忆地重新读一遍要求。」
    #
    #   ★★ SOL 指出的三条必须守住的：
    #     ① 不继承旧验收 —— 这里强制要求新的 --verify
    #     ② 不假装恢复旧任务 —— 标记由 agent 那边加
    #     ③ 必须裁剪 —— prepare_inherit 里用 trim_context
    _inherit_path = None
    if getattr(a, 'inherit_from', None):
        # ① 强制要求新的 --verify（旧任务的结论绝对不能继承）
        if not (a.verify or '').strip():
            print('ERR 用了 --inherit-from 就必须给新的 --verify。')
            print('    旧任务的 verified_pass **不会**继承 —— ')
            print('    它是「上一个任务」的结论，不是这个任务的。')
            return 2
        _inherit_path, _inh_err = prepare_inherit(
            a.inherit_from, a.task or '',
            getattr(a, 'inherit_max_tokens', 0) or 60000, workdir,
            use_relevance=not getattr(a, 'no_relevance', False))
        if _inh_err:
            print('ERR 继承上下文失败：%s' % _inh_err)
            return 2

    # ★ 2026-11-29：async 模式分流。
    #   放在这里（而不是 parse_args 之后）是因为：
    #   a.task 要等到 --task-file 读完之后才有值（normalize_args 里读了）。
    #   子进程跑的还是下面那套 sync 逻辑（三层阻塞照旧）。
    if getattr(a, 'mode', 'sync') == 'async':
        return run_async_mode(a)

    attempts = []
    T0 = time.time()

    # 状态面板：登记这次任务
    #
    # ★★ 2026-11-29 修（用户：「我都没看见他们跑的状态」的真根因）：
    #
    #   原来这里传的第 5 个参数是 `_guess_provider_safe(a.model)` ——
    #   而这个函数**从来没定义过**（全文件只有这一处调用，没有 def）。
    #   于是每次跑都抛 NameError → 被 `except Exception: _tid = None` **静默吞掉**
    #   → status 里**永远没有任务** → 面板永远显示「现在没有在跑的任务」。
    #
    #   ★ 为什么一直没被发现：
    #     except 把它吞了，而且注释写着「写不进去也不影响」——
    #     那句话本身是对的（状态面板是可选功能），但它掩盖了一个**必然失败**。
    #
    #   ★ 怎么修：
    #     orch_status.begin() 的 provider 是这个签名：begin(kind, model, task,
    #     workdir='', provider='')。不传就由 begin 内部自己猜（它有 _guess_provider）。
    #     所以直接不传 —— 少一个可能出错的点。
    #
    #   ★ 顺便把 except 改成**会说话**：
    #     状态写不进去仍然不影响交付（这是设计），但要打出来，
    #     不能让它再静默三年。
    _tid = None
    if _ost:
        try:
            # ★ 2026-11-29（async 模式的关键一环）：
            #   有 --reuse-tid 就**接管**父进程登记的那个任务，不再新登记。
            #
            #   不加这段的话：父进程 begin() 登记了 T1，子进程又 begin() 登记了 T2
            #   → 面板上出现两个任务 → T1 永远停在 running（没人 finish 它）。
            #   实测就是这个现象：任务日志明明 verified_pass，
            #   但 status 里那条还是 state=running。
            _reuse = getattr(a, 'reuse_tid', None)
            if _reuse:
                _tid = _reuse
                _ok_r, _msg_r = _ost.set_state(
                    _tid, 'running',
                    note_text='async 子进程接管（pid=%d）' % os.getpid())
                if not _ok_r:
                    sys.stderr.write(
                        '[orch_deliver] 提示：接管任务 %s 失败（%s）\n'
                        % (_tid, _msg_r))
            else:
                _tid = _ost.begin('deliver', a.model, a.task, workdir)
        except Exception as _e_tid:
            _tid = None
            # 不静默：这不影响交付，但用户会「看不到任务」，得让他知道原因
            sys.stderr.write(
                '[orch_deliver] 提示：状态面板登记失败（%s: %s）。'
                '这次任务不会出现在面板上，但交付本身照常。\n'
                % (type(_e_tid).__name__, str(_e_tid)[:120]))

    # ---- 0. 先查 workdir 是不是真项目（提醒风险）----
    # ★ 2026-11-29 提取成函数（优化第 2 步第一刀，行为完全不变）
    #   ★ repo_hits 必须留在 main 里 —— 下面 L1177 的报告 JSON 还要用它
    repo_hits = looks_like_real_repo(workdir)
    _rw = warn_if_real_repo(repo_hits, workdir, a.force_real_repo, a.json)
    if _rw is not None:
        return _rw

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
                    # ★ 2026-11-29：这条路径也要推进状态机
                    #   （原来只 finish，state 停在 running ——
                    #     实测任务 987c535b11ab 就是这样：
                    #     status=unverified 但 state=running）
                    _ost.set_state(_tid, 'completed', conclusion='unverified',
                                   note_text='验收器隔离拒绝')
                    _ost.finish(_tid, 'unverified', note_text='验收器隔离拒绝')
                except Exception as _e_iso:
                    # ★ 不静默
                    sys.stderr.write(
                        '[orch_deliver] 提示：隔离拒绝时状态收尾失败（%s）\n'
                        % str(_e_iso)[:100])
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

    # ★ 2026-11-29 加（Astra：「orch_deliver 对新验收脚本做轻量 self-check」）
    #   ★ 默认关（--selfcheck），不每轮跑 —— 否则增加主流程复杂度。
    #   开了就在跑任务之前先验一下：你的验收器挡不挡得住坏产物？
    #   ★ 自检失败**不阻止**继续 —— 它的作用是提醒，不是拦截。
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
            # ★ 2026-11-29：agent 跑完了，进「验收中」状态
            _ost.set_state(_tid, 'verifying',
                           note_text='agent 跑完，开始验收')
        except Exception as _e_st:
            # ★★ 2026-11-29 修（这是今天最危险的一处静默）：
            #
            #   原来这里纯 `except: pass` —— 和上次那个 _tid 的 bug **一模一样**：
            #   状态机没推进（面板显示「运行中」但实际在验收），
            #   而异常被吞掉，**一点痕迹都没有**。
            #
            #   今天上午就是靠这个漏洞，NameError 被吞了整整几小时，
            #   面板从来没显示过任务。
            sys.stderr.write(
                '[orch_deliver] 提示：状态面板更新失败（%s: %s）。'
                '交付结果不受影响，但面板可能显示不准。\n'
                % (type(_e_st).__name__, str(_e_st)[:100]))

    # ---- 第一轮 ----
    m1 = a.model
    r1 = run_attempt(m1, a.task, workdir, a.max_seconds, a.allow,
                     agent_script=a.agent_script or None,
                    context_mode=a.context_mode, status_id=_tid,
                    inherit_path=_inherit_path,
                     min_seconds=getattr(a, 'min_seconds', 0) or 0)
    r1['budget_seconds'] = a.max_seconds

    # ★ 2026-11-29（SOL 指出的「验收入口隔离」）：
    #   agent 没跑完就去验收 = 拿半成品验 = 报一个像「活没干好」的 verified_fail。
    #   那是**误导** —— 真相是「它还没干完」。
    #   所以：没跑完 → 跳过验收，直接 unverified，并把 stop_reason 写进原因。
    _r1_stop = r1.get('stop_reason')
    if is_incomplete(_r1_stop):
        v1 = {
            'status': 'unverified',
            'reason': 'incomplete:%s' % _r1_stop,
            'detail': ('执行没跑完（stop_reason=%s），产物是半成品，'
                       '跳过验收 —— 验它只会得到一个误导性的结论。'
                       % _r1_stop),
            'skipped': True,
        }
    else:
        v1 = verify_with_tamper_check(a.verify, workdir, a.verify_timeout,
                                      verifier_snap, verify_before=True)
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
    # ★ 用 LIKELY_INCOMPLETE（含原有的 max_seconds 等 + 新的两个）
    #   注意不是 is_incomplete —— 那个现在只用来拦验收
    _run_completed = (r1.get('stop_reason')
                      not in LIKELY_INCOMPLETE_REASONS)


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
                    context_mode=a.context_mode, status_id=_tid,
                    inherit_path=_inherit_path,
                     min_seconds=getattr(a, 'min_seconds', 0) or 0)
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

    # ★ 2026-11-29：把结论回填到归档（agent 归档时还不知道）
    if _tid:
        backfill_conclusion(_tid, final_status,
                            mode=getattr(a, 'mode', 'sync'))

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
            # ★ 2026-11-29：跳过验收时 vf 里没有 stdout 字段
            #   （原来直接 vf['stdout'] → KeyError，整个进程崩掉）
            if (vf.get('stdout') or '').strip():
                tail = vf['stdout'].strip().split('\n')[-3:]
                for l in tail:
                    print('                   | ' + l[:90])
            print()
        print('-' * 66)
        icon = {'verified_pass': '✓', 'verified_fail': '✗', 'unverified': '?'}
        print('  最终：%s %s' % (icon.get(final_status, '?'), final_status))

        # ★ 2026-11-29 修正位置：自检放在「任务成功后」，不是之前。
        #   原因：selfcheck 自己会先跑一次基线「原样应该 verified_pass」。
        #   任务还没跑时产物是坏的，基线不过，自检会直接放弃（实测过）。
        #   ★ 但现在它有价值了：它说 pass 了，再验一下这个 pass 可不可信。
        if getattr(a, 'selfcheck', False) and final_status == 'verified_pass':
            print()
            print('  [selfcheck] 它说 verified_pass 了 —— 再验一下这个 pass 可不可信...')
            _sc_ok, _sc_msg = run_verify_selfcheck(
                a.verify, workdir, timeout=60)
            print('  [selfcheck] %s' % _sc_msg)
            if not _sc_ok:
                print('  [selfcheck] ★ 不是错误，是提醒：'
                      '那种情况下 verified_pass 不可信 —— 尺子太松。')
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
                    'unverified': 'unverified',
                    # ★ 2026-11-29：用户主动停 → status='cancelled'
                    #   （原来会落到 get(..., 'error') → 显示成「出错」，
                    #    但它不是出错，是用户主动停的）
                    'cancelled': 'cancelled'}
            # ★ 2026-11-29：进终态（SOL 要求 state 和 conclusion 分开）
            #
            # ★ 检查返回值 —— 原来这里（和 finish 一起）裹在 `except: pass` 里，
            #   于是 set_state 失败（比如任务不在 tasks 里）**一点痕迹都没有**。
            #   实测就是靠这个漏洞：state 停在 running 但 status 变成了 pass。
            _ok, _msg = _ost.set_state(
                _tid, 'completed',
                conclusion=(final_status
                            if final_status in ('verified_pass',
                                                'verified_fail',
                                                'unverified')
                            else 'unverified'),
                note_text='最终结论：%s' % final_status)
            if not _ok:
                # 不是致命错误（交付本身成功了），但必须让人看见
                sys.stderr.write(
                    '[orch_deliver] 提示：状态机没推进到 completed（%s）。'
                    '交付结果不受影响。\n' % _msg)
            _ost.finish(_tid, _map.get(final_status, 'error'),
                        tokens_in=tin, tokens_out=tout,
                        note_text='%s（%s）' % (final_status,
                                                '升级过' if escalated else '一轮'))
        except Exception as _e_st:
            # ★ 不静默：状态面板失败不影响交付，但要打出来
            sys.stderr.write(
                '[orch_deliver] 提示：状态面板收尾失败（%s: %s）。'
                '交付结果不受影响。\n'
                % (type(_e_st).__name__, str(_e_st)[:120]))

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
