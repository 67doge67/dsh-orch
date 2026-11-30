# -*- coding: utf-8 -*-
"""orch_status.py —— 编排状态面板的状态写入器

目的：让用户**实时看到**谁在干什么。

设计取舍（为什么不做 DSH 客户端插件）：
  · DSH 客户端插件要走它自己的 API，我没探到可参考的例子；
  · 而且客户端插件改动要 rebuild + 刷新页面，反馈慢。
  · 所以先做最直接的：**写一个状态文件 + 一个本地页面轮询它**。
    好处：立刻能用、不依赖 DSH 内部、坏了也不影响主流程。

状态文件：~/.dsh/orch-status.json
  结构：
  {
    "updated": "2026-11-27T15:30:00",
    "tasks": {
      "<task_id>": {
        "id": "...", "kind": "deliver|agent|dispatch|many",
        "model": "your-model", "provider": "provider",
        "task": "任务描述前 80 字",
        "workdir": "D:\\...",
        "status": "running|pass|fail|unverified|error",
        "started": "...", "ended": "...",
        "progress": {"round": 1, "verify": "pending"},
        "tokens": {"in": 0, "out": 0},
        "notes": []          // 关键事件
      }
    },
    "finished_recent": [ ... ]   // 最近 20 条完成的
  }

用法（在 orch_* 里调）：
    import orch_status as ost
    tid = ost.begin('deliver', model, task, workdir)
    ost.note(tid, '第 1 轮开始')
    ost.set_progress(tid, round=1, verify='pending')
    ost.finish(tid, 'pass', tokens_in=..., tokens_out=...)
"""
import contextlib
import os
import sys          # ★ 2026-11-30：顶层补上。L731 用了 sys.stderr.write，
                    #   而原来三处 import sys 全是局部（L481/L778）或只在 __main__（L904），
                    #   导致以库方式 import 时 finish() 收到未知 status 会抛 NameError，
                    #   任务卡在 tasks 里永远显示运行中。已用 repro 脚本复现证实。
import time
import uuid
import io
import json

sys_path_hint = None  # 占位，避免 import 时报错

HOME = os.path.expanduser('~')
# 用 orch_config 的 DSH_HOME（支持自定义），别写死 ~/.dsh
try:
    import orch_config as _cfg
    _DSH_HOME = _cfg.DSH_HOME
except Exception:
    _DSH_HOME = os.path.join(HOME, '.dsh')
STATUS_FILE = os.path.join(_DSH_HOME, 'orch-status.json')
LOCK_FILE = STATUS_FILE + '.lock'
MAX_FINISHED = 20


# ============================================================
# 文件锁（2026-11-29 加，SOL 评估后定的）
# ============================================================
#
# ★ 问题：`_write` 是原子写（tmp + os.replace），所以**读不会读到半个文件**。
#   但 `begin()` / `note()` / `finish()` 全是「读 → 改 → 写」三步：
#
#       进程A: _read() → 改 → _write()
#       进程B:      _read() → 改 → _write()      ← 覆盖了 A 的改动
#
#   实测存在多条并发路径：
#     · 面板（cancelling 标记、清理）
#     · orch_deliver（begin/finish）
#     · orch_agent（set_progress）
#     · 体检/测试
#   所以必须加锁。LOCK_FILE 这个常量早就定义了，但从没用过。
#
# ★ 为什么不用 SQLite（SOL 建议过）：
#   保守方案 —— orch-status.json 已经被面板 / JS 工具 / 测试读了很多版本，
#   换 SQLite 是三个前端一起改。先加锁，语义等价的收益拿到；
#   如果以后并发压力真的大到 JSON 扛不住，再换存储层。
#
# ★ 跨平台：
#   Windows 用 msvcrt.locking（阻塞式），POSIX 用 fcntl.flock。
#   两边都**阻塞等**，等不到就超时抛异常 —— 不静默放弃。

import contextlib

_LOCK_TIMEOUT = 10.0      # 秒。等不到锁就抛，不静默跳过


@contextlib.contextmanager
def _file_lock(timeout=_LOCK_TIMEOUT):
    """独占锁。超时抛 TimeoutError（**不静默** —— 调用方必须知道）。"""
    os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
    f = io.open(LOCK_FILE, 'a+b')
    locked = False
    t0 = time.time()
    try:
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
            except (OSError, IOError):
                if time.time() - t0 > timeout:
                    raise TimeoutError(
                        '等状态文件锁超时（%.0f 秒）：%s' % (timeout, LOCK_FILE))
                time.sleep(0.05)
        yield
    finally:
        if locked:
            try:
                if os.name == 'nt':
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
        try:
            f.close()
        except Exception:
            pass


def _now():
    import datetime as dt
    return dt.datetime.now().strftime('%Y-%m-%dT%H:%M:%S')


def _read():
    """读状态文件。坏了就当空的。"""
    if not os.path.exists(STATUS_FILE):
        return {'updated': _now(), 'tasks': {}, 'finished_recent': []}
    try:
        d = json.loads(io.open(STATUS_FILE, encoding='utf-8').read())
        if not isinstance(d, dict):
            raise ValueError('not a dict')
        d.setdefault('tasks', {})
        d.setdefault('finished_recent', [])
        return d
    except Exception:
        return {'updated': _now(), 'tasks': {}, 'finished_recent': []}


_PROC_STARTED = None


def _proc_started():
    """本进程是什么时候起来的（Windows 会复用 pid，光记 pid 不够）。"""
    global _PROC_STARTED
    if _PROC_STARTED is None:
        _PROC_STARTED = _now()
    return _PROC_STARTED


def _write(d):
    """原子写（避免页面读到半个文件）。

    ★★ 2026-11-29 修（SOL 指出的第二个洞）：
      「状态文件里没有记录『这次写入来自哪个 attempt / 哪个进程』。
        出问题时无法判断『这个终态是谁写的』。」

      → 每次写都记一个 _writer：{pid, proc_started, at, changed_tids}

      ★ 为什么记 proc_started 而不只记 pid：
        Windows 会复用 pid。pid + 启动时间才能唯一定位一次运行。
        今天为「旧 attempt 覆盖新 attempt」查了很久，如果有这个字段
        就能一眼看出「这个终态是哪个进程在什么时候写的」。
    """
    d['updated'] = _now()
    try:
        # 给每个 task 标「最后一次写它的是谁」
        _stamp = '%d@%s' % (os.getpid(), _proc_started())
        for _tk in (d.get('tasks') or {}).values():
            if isinstance(_tk, dict):
                _tk['written_by'] = _stamp
        _tids = sorted((d.get('tasks') or {}).keys())
        _prev = d.get('_writer') or {}
        _prev_tids = set(_prev.get('changed_tids') or [])
        d['_writer'] = {
            'pid': os.getpid(),
            'proc_started': _proc_started(),
            'at': _now(),
            'changed_tids': _tids,
            # 上一轮的写入者（方便对比「谁覆盖了谁」）
            'prev_pid': _prev.get('pid'),
            'prev_at': _prev.get('at'),
        }
    except Exception:
        # ★ 记录失败不能影响写盘本身
        pass
    os.makedirs(os.path.dirname(STATUS_FILE), exist_ok=True)
    tmp = STATUS_FILE + '.tmp.' + uuid.uuid4().hex[:8]
    try:
        with io.open(tmp, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, STATUS_FILE)      # 原子替换
        return True
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        return False


def process_create_time(pid):
    """拿进程的创建时间（Unix 时间戳）。拿不到返回 None。

    ★ 为什么需要它（SOL 指出的「防 PID 复用」）：
      PID 会被复用 —— 老进程退出后，系统可能把同一个号分配给新进程。
      这时 `pid_alive(pid)` 返回 True，但那个进程**已经不是原来那个了**。
      结果：一个早就死掉的任务，因为「pid 恰好被复用」而**永远不被清理**。

      判据：begin() 时记下 (pid, create_time)，清理时比对 ——
      现在这个 pid 的 create_time 和记录的不一致 → PID 被复用了 → 判僵尸。
    """
    if os.name != 'nt':
        return None      # 非 Windows 先不做（Linux 要读 /proc/<pid>/stat）
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    try:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return None
        try:
            creation = ctypes.c_ulonglong()
            exit_t = ctypes.c_ulonglong()
            kernel = ctypes.c_ulonglong()
            user = ctypes.c_ulonglong()
            ok = ctypes.windll.kernel32.GetProcessTimes(
                h, ctypes.byref(creation), ctypes.byref(exit_t),
                ctypes.byref(kernel), ctypes.byref(user))
            if not ok:
                return None
            # FILETIME：100ns 单位，从 1601-01-01 起 → 转 Unix 时间戳
            return creation.value / 10_000_000.0 - 11644473600.0
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        return None


def pid_alive(pid):
    """这个 PID 还活着吗。查不了返回 True（宁可保守，别乱清）。"""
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
                return code.value == 259      # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        os.kill(int(pid), 0)
        return True
    except Exception:
        return True


MAX_UNREAD_KEEP = 100   # 未读记录最多保留这么多（防止无限增长）


def _trim_finished(d):
    """截断 finished_recent —— **优先保留未读的**。

    ★ 为什么需要（2026-11-29，担心的事被复现了）：
      原来三处都写 `d['finished_recent'][:MAX_FINISHED]`（20 条）。
      于是：**用户一直不看 → 完成超过 20 个 → 最早的未读记录被挤掉**
      → `/ping` 的 unseen_done 卡在 20，甚至**减少**。

      实测：造 23 个未读 → unseen_done 只数到 20。

    ★ 的要求：「它会一直留着，直到被人点进去看」——
      所以未读的**不能**因为「更早」而被扔掉。

    ★ 现在的策略：
      · 未读：最多保留 MAX_UNREAD_KEEP（100）条 —— 防止无限增长
      · 已读：最多 MAX_FINISHED（20）条 —— 历史够用就行
      · 未读在前、已读在后（顺序不影响 count_unseen_done，它靠 ended 比较）
    """
    last = d.get('last_seen_at') or ''
    rows = d.get('finished_recent') or []
    unread = []
    read = []
    for t in rows:
        if not isinstance(t, dict):
            continue
        ended = t.get('ended') or ''
        if ended and ended > last:
            unread.append(t)
        else:
            read.append(t)
    # 未读按时间倒序（最新的在前），保留前 N
    unread.sort(key=lambda x: x.get('ended') or '', reverse=True)
    d['finished_recent'] = unread[:MAX_UNREAD_KEEP] + read[:MAX_FINISHED]
    return d


def count_unseen_done(session_id=''):
    """有多少个任务「完成了但用户还没看过」。

    ★ 用途（2026-11-29，的设计）：
      FAB 上那个小点点，现在只在「有任务在跑」时变蓝。
      说：**有任务完成时应该变橙色，直到用户检查过才恢复。**
      这个函数就是给 /ping 用的 —— 它数「该变橙色的有几个」。

    ★ 为什么不用 seen 字段、而是用「finished_recent 里 at > last_seen_at」：
      不用改 finish() 的写入逻辑，也不会和历史数据打架。
      last_seen_at 存在状态文件里，用户「检查」时更新它。
    """
    d = _read()
    last = d.get('last_seen_at') or ''
    n = 0
    for t in (d.get('finished_recent') or []):
        ended = t.get('ended') or ''
        if not ended:
            continue
        # ★ 2026-11-29 加（用户：「每个对话的面板完全独立」）：
        #   传了 session_id 就只数这个会话的；不传就数全部（兼容）。
        if session_id and str(t.get('session_id') or '') != session_id:
            continue
        # ended 是 'YYYY-MM-DDTHH:MM:SS'，字符串比较即可
        if ended > last:
            n += 1
    return n


def mark_all_seen():
    """用户检查过了 —— 把 last_seen_at 推到最新。

    ★ 语义：不是「清空记录」，是「下次不再提醒这些」。
      finished_recent 里的记录**永远保留**（那是历史，不该丢）。
    """
    import datetime as _dt
    with _file_lock():
        d = _read()
        cur = d.get('last_seen_at') or ''
        for t in (d.get('finished_recent') or []):
            ended = t.get('ended') or ''
            if ended > cur:
                cur = ended
        d['last_seen_at'] = cur or _dt.datetime.now().strftime(
            '%Y-%m-%dT%H:%M:%S')
        _write(d)
    return True


def cleanup_abandoned(max_age_seconds=0, true_grace=60):
    """把「进程已经不在」的在跑任务标成 abandoned。

    ★ 为什么要这个（2026-11-29，SOL 步骤 4）：
      DSH 重启 / 进程被杀之后，orch-status.json 里的 tasks 会**永远留着**
      那些任务（因为没进程去调 finish()）。
      面板就一直显示「正在跑」，用户以为它在跑，其实早就没了。

      实测过：我自己造的假任务、以及测试脚本的任务，都曾这样卡在面板上。

    ★ 判据：任务里记了 pid，而那个 pid 已经不在了 → abandoned
      · 没记 pid 的老任务 → **不动它**（无法判断，宁可保守）
      · pid 还在 → 不动（它可能真的在跑）
      · pid 已被复用（另一个进程占了这个号）→ 这条判不出来，需要
        结合进程启动时间 —— 留给后面（SOL 说的「防 PID 复用」）

    ★ 结论写 unverified：这是「生产中断」，不是「产物不合格」。
    """
    import time as _t
    now = _t.time()
    with _file_lock():
        d = _read()
        tasks = d.get('tasks') or {}
        n_abandoned = 0
        for tid, t in list(tasks.items()):
            if not isinstance(t, dict):
                continue
            # ★★ 2026-11-29 二次修（async 状态被误标暴露的）：
            #
            #   判据不能只看「pid 还在不在」—— 因为**正常完成的任务，
            #   它的进程也退出了**（跑完就退，这是对的）。
            #   于是「成功完成」和「崩溃了没收拾」在 pid 上没有区别。
            #
            #   更稳的判据：**已经到终态的任务根本不该被 clean 碰。**
            #   终态 = completed / cancelled / failed / abandoned。
            #   （它们本应该已经被 finish() 移到 finished_recent，
            #     还留在 tasks 里说明 finish() 还没跑完 —— 那就再等等。）
            _st = t.get('state') or ''
            if _st in ('completed', 'cancelled', 'failed', 'abandoned'):
                continue
            # 已经有结论的也不碰（conclusion 非空 = 验收已经做完了）
            if t.get('conclusion'):
                continue

            pid = t.get('pid')
            if not pid:
                continue          # 老任务，没记 pid → 不动
            if pid_alive(pid):
                # ★ 防 PID 复用（SOL 指出的）：pid 活着，但可能已经是**另一个**进程了。
                #   比对创建时间：记录的和现在的差超过 2 秒 → 不是同一个进程
                _rec = t.get('pid_created')
                if _rec:
                    _now_ct = process_create_time(pid)
                    if _now_ct is not None and abs(_now_ct - _rec) > 2.0:
                        # PID 被复用 → 原来那个进程早就没了 → 继续往下判僵尸
                        pass
                    else:
                        continue      # 确实是同一个进程，还在跑 → 不动
                else:
                    continue          # 没记创建时间（老任务）→ 保守不动

            # ★★ 2026-11-29 修（async 模式实测暴露的竞态）：
            #
            #   进程刚退出，但**它可能还没来得及 finish()** ——
            #   async 子进程跑完 → 退出 → finish() 写状态。
            #   如果清理在「退出之后、finish() 之前」这个窗口里跑，
            #   就会把一个**成功完成**的任务误标成 abandoned。
            #
            #   实测：async 任务日志里明明是 verified_pass，
            #        但 status 里变成了 abandoned / unverified。
            #        就是面板的 /api/status 每轮都调 cleanup_abandoned 撞上的。
            #
            #   修法：加**宽限期**（默认 60 秒）。
            #   pid 刚死不到 60 秒 → 再等等（它可能在写收尾状态）。
            #   超过 60 秒还没 finish() → 那才是真的僵尸。
            #   ★ 注意：这里不能用 for + continue ——
            #     continue 跳的是**内层 for**，不是外层任务循环（我第一版就这么写错了）。
            #     用明确的 _too_new 标志。
            if true_grace > 0:
                import datetime as _dt2
                _too_new = False
                for _k in ('state_at', 'started'):
                    _ts = t.get(_k) or ''
                    if not _ts:
                        continue
                    try:
                        _t0 = _dt2.datetime.strptime(_ts, '%Y-%m-%dT%H:%M:%S')
                        if now - _t0.timestamp() < true_grace:
                            _too_new = True
                        break
                    except Exception:
                        continue
                if _too_new:
                    continue      # ← 这才是跳过**这个任务**

            # 可选：只清超过某年龄的
            if max_age_seconds:
                started = t.get('started') or ''
                try:
                    import datetime as _dt
                    t0 = _dt.datetime.strptime(started, '%Y-%m-%dT%H:%M:%S')
                    if now - t0.timestamp() < max_age_seconds:
                        continue
                except Exception as _e_t0:
                    # ★ 2026-11-29（同 SOL 框架）：
                    #   started 解析不了 → **不跳过**，继续往下清理（标 abandoned）。
                    #   这个行为本身是对的（坏记录不该永远卡着），
                    #   但**必须留痕** —— 万一是个还有效的任务因为格式坏了被误清，
                    #   事后要能查到原因。
                    import sys as _s_t0
                    _s_t0.stderr.write(
                        '[orch_status] 提示：任务 %s 的 started 格式不对（%s），'
                        '按超龄处理。\n' % (tid, str(_e_t0)[:60]))
            t['state'] = 'abandoned'
            t['conclusion'] = 'unverified'
            t['status'] = 'error'
            t['ended'] = _now()
            t['notes'] = (t.get('notes') or []) + [{
                'at': _now(),
                'text': ('进程（pid=%s）已经不在了 —— 标成 abandoned。'
                         '结论 unverified（生产中断，不是产物不合格）。'
                         % pid)}]
            d.setdefault('finished_recent', []).insert(0, t)
            del tasks[tid]
            n_abandoned += 1
        if n_abandoned:
            # 只保留最近 MAX_FINISHED 条
            _trim_finished(d)
            ok = _write(d)
        else:
            ok = True
    return n_abandoned, ok


def begin(kind, model, task, workdir='', provider='', mode='sync',
          session_id=''):
    """开始一个任务。返回 task_id。

    ★ 2026-11-29：整段包进 _file_lock —— 原来是「_read() → 改 → _write()」三步，
      两个进程同时进来会互相覆盖（后写的赢，先写的那条任务凭空消失）。
    """
    tid = uuid.uuid4().hex[:12]
    with _file_lock():
        d = _read()
        d['tasks'][tid] = {
            'id': tid,
            'kind': kind,
            'model': model,
            'provider': provider or _guess_provider(model),
            'task': (task or '')[:120],
            'workdir': workdir,
            # ★ 2026-11-29：记下这次是 sync 还是 async
            #   面板靠它区分（异步任务不该混在「正在跑」里）
            'mode': mode,
            # ★ 2026-11-29 加（用户：「每个对话的面板完全独立」）：
            #   记下这个任务是从哪个会话派出来的。
            #   面板按它过滤 —— 每个对话只看自己的活。
            #   ★ 缺省空串：老记录没有这个字段，不能因此报错。
            'session_id': session_id or '',
            'status': 'running',
            # ★ SOL 要求的状态机字段（2026-11-29 加）
            #   state 是「执行状态」，conclusion 是「验收结论」，两者分开：
            #     state 未到终态时 conclusion 必须是 None
            #     （「还没完成」不是 unverified —— 那是「验收做完了但不可信」）
            'state': 'running',
            'conclusion': None,
            # ★ 2026-11-29：记下发起进程的 pid ——
            #   重启后 cleanup_abandoned() 靠它判断「这个任务还有人管吗」。
            'pid': os.getpid(),
            # ★ 防 PID 复用：记下发起进程的创建时间
            'pid_created': process_create_time(os.getpid()),
            'started': _now(),
            'ended': None,
            'progress': {'round': 0, 'verify': 'pending'},
            'tokens': {'in': 0, 'out': 0},
            'notes': [],
        }
        ok = _write(d)
    if not ok:
        # ★ 不静默：写失败意味着面板看不到这条任务
        raise IOError('_write 失败，状态没落盘（面板会看不到这条任务）')
    return tid


def _guess_provider(model):
    m = (model or '').lower()
    if m.startswith(('gpt', 'o1', 'o3')):
        return 'provider'
    if m.startswith('claude'):
        return 'provider'
    if m.startswith('glm'):
        return 'glm'
    if m.startswith('qwen'):
        return 'qwen'
    if m.startswith('deepseek'):
        return 'deepseek'
    if m.startswith('kimi'):
        return 'kimi'
    return '?'


def note(tid, text):
    """记一条关键事件（页面会显示最新的几条）。"""
    # ★ 2026-11-30：加锁。原来是 _read() → 改 → _write() 三步裸奔，
    #   多进程并发时旧快照会覆盖新写入（notes 丢失，甚至把已 finish 的任务写回来）。
    #   begin / finish / set_state 都有锁，这三个函数当时漏了。
    with _file_lock():
        d = _read()
        t = d['tasks'].get(tid)
        if not t:
            return False
        t['notes'].append({'at': _now(), 'text': str(text)[:200]})
        t['notes'] = t['notes'][-12:]      # 只留最近 12 条
        return _write(d)


def set_progress(tid, **kw):
    """更新进度：round / verify / tokens_in / tokens_out"""
    # ★ 2026-11-30：加锁。理由同 note()。
    with _file_lock():
        d = _read()
        t = d['tasks'].get(tid)
        if not t:
            return False
        p = t.setdefault('progress', {})
        tok = t.setdefault('tokens', {})
        for k, v in kw.items():
            if k in ('round', 'verify'):
                p[k] = v
            elif k == 'tokens_in':
                tok['in'] = v
            elif k == 'tokens_out':
                tok['out'] = v
        return _write(d)


# ============================================================
# 状态机（2026-11-29 加，SOL 评估后定的）
# ============================================================
#
# ★ 为什么「执行状态」和「验收结论」必须分开（SOL 强调过）：
#
#     「还没完成」     ≠ unverified
#     「验收做完了但不可信」= unverified
#     「验收做完了，产物确实不合格」= verified_fail
#     「验收做完了，产物合格」    = verified_pass
#
#   把前两者混在一起，异步模式下会**扩大误导**：
#   用户看到 unverified 会以为是「验收器坏了」，而实际是「根本没跑完」。
#
# 状态机（SOL 给的）：
#   执行状态 state：
#     queued → running → sealing → verifying → completed
#     异常：cancelling → cancelled / failed / abandoned
#   验收结论 conclusion：
#     未到终态 = None
#     终态 = verified_pass / verified_fail / unverified
#
VALID_STATES = ('queued', 'running', 'sealing', 'verifying', 'completed',
                'cancelling', 'cancelled', 'failed', 'abandoned')
TERMINAL_STATES = ('completed', 'cancelled', 'failed', 'abandoned')


def set_state(tid, state, conclusion=None, note_text=None):
    """推进任务状态机。返回 (ok, msg)。

    ★ 条件更新规则（SOL 要求「完成与取消用条件更新裁定先后」）：
      已经是终态的任务**不能被改回非终态** ——
      否则会出现「先报取消成功、随后又报通过」这种自相矛盾。
    """
    if state not in VALID_STATES:
        return False, '不认识的状态: %s' % state
    if conclusion is not None and conclusion not in (
            'verified_pass', 'verified_fail', 'unverified'):
        return False, '不认识的结论: %s' % conclusion
    with _file_lock():
        d = _read()
        t = (d.get('tasks') or {}).get(str(tid))
        if not isinstance(t, dict):
            return False, '任务不在跑（可能已经结束）: %s' % tid
        cur = t.get('state') or t.get('status') or ''
        if cur in TERMINAL_STATES:
            # ★ 不静默：这是真冲突，要让人看见
            return False, ('任务已经是终态（%s），不能再改成 %s'
                           % (cur, state))
        t['state'] = state
        if conclusion is not None:
            t['conclusion'] = conclusion
        t['state_at'] = _now()
        if note_text:
            t.setdefault('notes', []).append(
                {'at': _now(), 'text': note_text})
        ok = _write(d)
    if not ok:
        return False, '_write 失败'
    return True, '%s → %s' % (cur, state)


def finish(tid, status, tokens_in=None, tokens_out=None, note_text=''):
    """结束一个任务。status: pass / fail / unverified / error

    ★★ 2026-11-29 修（SOL 指出的「旧 attempt 覆盖新 attempt」找到了真身）：

      原来这个函数**没有 _file_lock** —— 而 begin() 和 set_state() 都有。
      于是两个进程并发时：
        · 进程 A 调 finish()  → _read() 拿到快照
        · 进程 B 调 begin()   → 加锁写入，登记了新任务
        · 进程 A 的 _write(d) → 用**旧快照**覆盖 → **B 刚登记的任务凭空消失**

      这不是「读到半个文件」（原子写防住了那个），
      而是「读到旧文件再写回去」（原子写管不了这个）。

      修法就一行：把整个函数体包进 _file_lock()。
    """
    with _file_lock():
        return _finish_locked(tid, status, tokens_in, tokens_out, note_text)


def _finish_locked(tid, status, tokens_in=None, tokens_out=None,
                   note_text=''):
    """finish() 的实际实现 —— 必须在 _file_lock 里调用。"""
    d = _read()
    t = d['tasks'].pop(tid, None)
    if not t:
        return False
    t['status'] = status
    # ★★ 2026-11-29 修（用户报的「任务过一会又冒出来」）：
    #
    #   原来这里**只改 status，不改 state** ——
    #   于是任务被移进 finished_recent 时，state 还是 begin() 时写的 'running'。
    #   面板画卡片时优先看 state → 一个**早就结束**的任务显示成「运行中」，
    #   看起来就是「过一会又冒出来一个」。
    #
    #   实测：finished_recent 里 22 条全是 state='running'、conclusion=None。
    #
    #   现在按 status 推出终态。注意 pass/fail/unverified **都**是 completed ——
    #   它们表示「跑完了，验收有结论」，区别在 conclusion 不在 state。
    #   'cancelled' / 'stale' 各自对应自己的终态。
    _STATUS_TO_STATE = {
        'pass': 'completed',
        'fail': 'completed',
        'unverified': 'completed',
        'error': 'failed',
        'cancelled': 'cancelled',
        'stale': 'abandoned',
    }
    if status in _STATUS_TO_STATE:
        t['state'] = _STATUS_TO_STATE[status]
        # ★ 2026-11-29：conclusion 也要有值，否则面板显示「未验证」但
        #   status 是 pass，两处对不上（同一个坑的另一半）。
        #
        #   ★ 只在**为空**时才推 —— 因为 orch_deliver 走的是
        #     set_state(completed, conclusion='verified_pass') 再 finish()，
        #     那时 conclusion 已经是真值了，不能被这里覆盖。
        if not t.get('conclusion'):
            t['conclusion'] = {
                'pass': 'verified_pass',
                'fail': 'verified_fail',
                'unverified': 'unverified',
                'error': 'unverified',
                'cancelled': 'unverified',
                'stale': 'unverified',
            }.get(status)
    else:
        # 未知 status —— 不猜，但要说一声（不能静默留 running）
        sys.stderr.write(
            '[orch_status] finish() 收到未知 status=%r，state 保持原值 %r\n'
            % (status, t.get('state')))
    t['ended'] = _now()
    if tokens_in is not None:
        t['tokens']['in'] = tokens_in
    if tokens_out is not None:
        t['tokens']['out'] = tokens_out
    if note_text:
        t['notes'].append({'at': _now(), 'text': str(note_text)[:200]})
    # 算时长
    try:
        import datetime as dt
        a = dt.datetime.strptime(t['started'], '%Y-%m-%dT%H:%M:%S')
        b = dt.datetime.strptime(t['ended'], '%Y-%m-%dT%H:%M:%S')
        t['seconds'] = round((b - a).total_seconds(), 1)
    except Exception:
        t['seconds'] = None
    d['finished_recent'].insert(0, t)
    _trim_finished(d)
    return _write(d)


def cleanup_stale(max_age_seconds=7200):
    """把超时还挂着 running 的任务标成 stale（进程被杀时不会调 finish）。

    ★ 2026-11-29：整段包进 _file_lock。
      原来这里也是「读-改-写」三步裸露 —— 面板调它的同时
      orch_deliver 可能在 begin()，两边会互相覆盖。
    """
    import datetime as dt
    with _file_lock():
        d = _read()
        now = dt.datetime.now()
        changed = False
        for tid, t in list(d['tasks'].items()):
            try:
                a = dt.datetime.strptime(t['started'], '%Y-%m-%dT%H:%M:%S')
                if (now - a).total_seconds() > max_age_seconds:
                    t['status'] = 'stale'
                    t['state'] = 'abandoned'
                    t['conclusion'] = 'unverified'
                    t['ended'] = _now()
                    d['finished_recent'].insert(0, d['tasks'].pop(tid))
                    changed = True
            except Exception as _e:
                # ★ 不静默：解析不了 started 说明这条记录坏了，要说一声
                import sys as _s
                _s.stderr.write('[orch_status] 清理时跳过一条坏记录 %s（%s）\n'
                                % (tid, str(_e)[:60]))
        _trim_finished(d)
        if changed:
            _write(d)
    return changed


# ============================================================
# 取消（2026-11-28 加，用户：「能停」那条）
# ============================================================
#
# ★ 设计（SOL 评估后定的，别自己改）：
#
#   ① **用标记文件传取消信号，不要改 orch-status.json**
#      理由：多个 orch_deliver / 面板进程会同时读-改-写那个 JSON，
#           读-改-写会互相覆盖（这是 SOL 指出的真实风险）。
#      标记文件的存在性判断是原子的，不需要锁。
#
#   ② **区分两种状态**：
#        request_cancel() 被调   → 只是「请求了」
#        agent 在检查点停下      → 才是「真的停了」（stop_reason=cancelled）
#      **点击按钮时不能把任务写成最终状态。**
#
#   ③ orch-status.json 只用来**展示** cancel_requested=true。
#
CANCEL_DIR = os.path.join(_DSH_HOME, "orch-cancel")


def request_cancel(tid):
    """请求取消一个任务。

    返回 True  = 这次新建了请求（第一次点）
         False = 之前已经请求过（重复点，不算错）

    ★ 用 `open(p, "x")` —— 那是 O_CREAT|O_EXCL，原子操作。
      两个进程同时点也只会有一个拿到 True，不需要锁。
    """
    if not tid:
        raise ValueError("request_cancel 需要 tid")
    os.makedirs(CANCEL_DIR, exist_ok=True)
    p = os.path.join(CANCEL_DIR, str(tid))
    try:
        with io.open(p, "x", encoding="utf-8") as f:
            f.write(_now())
        return True
    except FileExistsError:
        return False
    # ★ 其它异常**不吞** —— 取消请求失败必须让调用方知道，
    #   否则面板会显示「已请求停止」而实际什么都没写。


def is_cancelled(tid):
    """这个任务被请求取消了吗。

    ★ 只查文件存在性 —— 不解析内容、不加锁。
      这是它能被高频调用（每轮都查）的原因。
    """
    if not tid:
        return False
    return os.path.exists(os.path.join(CANCEL_DIR, str(tid)))


def mark_cancel_requested(tid):
    """在 orch-status.json 的该任务上标 cancel_requested=True（**只用于展示**）。

    ★ 这个函数和 request_cancel 的区别（别混）：

        request_cancel(tid)          → 写**标记文件** → 这是**信号**，
                                        agent 靠它决定要不要停
        mark_cancel_requested(tid)   → 写**状态文件** → 这是**展示**，
                                        让人在面板上看到「已经请求停止了」

      SOL 评估时特别强调过：不要用 orch-status.json 传取消信号
      （多进程读-改-写会互相覆盖）。但用来展示是没问题的。
    """
    if not tid:
        return False
    # ★ 2026-11-30：加锁。理由同 note() / set_progress()。
    with _file_lock():
        d = _read()
        t = (d.get('tasks') or {}).get(str(tid))
        if not isinstance(t, dict):
            return False        # 任务不在跑（可能刚结束）—— 不算错
        t['cancel_requested'] = True
        t['cancel_requested_at'] = _now()
        return _write(d)


def clear_cancel(tid):
    """清掉取消标记（任务结束后调用，避免文件堆积）。

    返回 True = 删掉了 / False = 本来就没有。
    """
    if not tid:
        return False
    try:
        os.remove(os.path.join(CANCEL_DIR, str(tid)))
        return True
    except FileNotFoundError:
        return False


def who_wrote():
    """诊断用：最近一次写入是谁（pid + 启动时间 + 改了哪些任务）。

    ★ 用途（SOL 说的「出问题时无法判断这个终态是谁写的」）：
      怀疑状态被覆盖时，先调这个看清「最后一次写的是谁、上一轮是谁」。
    """
    d = _read()
    return {
        'last_writer': d.get('_writer') or None,
        'updated': d.get('updated'),
        'task_count': len(d.get('tasks') or {}),
        'tasks': {
            tid: {
                'status': t.get('status'),
                'written_by': t.get('written_by'),
            }
            for tid, t in (d.get('tasks') or {}).items()
        },
    }


if __name__ == '__main__':
    # 自测
    import sys
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    # ★★ 2026-11-29 修（用户报的「任务过一会又冒出来」的真凶之一）：
    #
    #   这个自测原来**直接写真实的状态文件**（~/.dsh/orch-status.json）。
    #   于是每跑一次 `python orch_status.py`，就往用户的**真实面板**里
    #   塞一条「测试任务：写个 42」。
    #
    #   实测：finished_recent 里 12 条一模一样的「写个 42」，
    #   时间从 07:20 到 07:36，每 2–3 分钟一条 —— 全是我测试时跑出来的。
    #   看到的就是「任务过一会又冒出来一个」。
    #
    #   修：自测跑在**临时 DSH_HOME** 里，跑完删掉。
    #   和 tristate.py 是同一套做法（2026-11-28 加的那次）。
    import os as _os_self
    import shutil as _sh_self
    import tempfile as _tf_self
    _orig_home = _os_self.environ.get('DSH_HOME')
    _tmp_home = _tf_self.mkdtemp(prefix='orch-status-selftest-home-')
    _os_self.environ['DSH_HOME'] = _tmp_home

    # DSH_HOME 变了，STATUS_FILE 是模块级常量 —— 要重新算
    _mod = sys.modules[__name__]
    _mod.STATUS_FILE = _os_self.path.join(_tmp_home, 'orch-status.json')
    _mod.CANCEL_DIR = _os_self.path.join(_tmp_home, 'orch-cancel')

    print('状态文件: %s（临时，自测完删掉）' % _mod.STATUS_FILE)
    # 2026-11-28 去本机化：原来是 r'D:\tmp'（本机特定路径），
    # 换成系统临时目录 —— 在任何机器上都能跑，而且不会在 D 盘留垃圾
    import tempfile as _tf
    _wd = _tf.mkdtemp(prefix='orch-status-selftest-')
    tid = begin('deliver', 'your-model', '测试任务：写个 42', _wd)
    print('开了任务:', tid)
    note(tid, '第 1 轮开始')
    set_progress(tid, round=1, verify='pending')
    note(tid, '验收通过')
    finish(tid, 'pass', 1234, 56, '三态：verified_pass')
    print('结束任务')
    d = _read()
    print('当前 running: %d 个' % len(d['tasks']))
    print('最近完成: %d 条' % len(d['finished_recent']))
    if d['finished_recent']:
        t = d['finished_recent'][0]
        print('  最新: %s %s %ss' % (t['model'], t['status'], t.get('seconds')))

    # 清理：恢复环境变量 + 删临时目录
    try:
        _sh_self.rmtree(_tmp_home, ignore_errors=True)
    except Exception:
        pass
    if _orig_home is None:
        _os_self.environ.pop('DSH_HOME', None)
    else:
        _os_self.environ['DSH_HOME'] = _orig_home
    print('（已清理临时文件；真实状态文件没被碰过）')
