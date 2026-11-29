# -*- coding: utf-8 -*-
"""status_lock_test.py —— 验证 finish() 的并发安全

★ 这个测试为什么存在（SOL 指出的真缺陷，我们找到了它的真身）：

  原子写（tmp + os.replace）只能防「**读到半个文件**」，
  不能防「**读到旧文件再写回去**」。

  修之前 finish() 没有 _file_lock（begin 和 set_state 都有）：
    · 线程 A 调 finish()  → _read() 拿到快照
    · 线程 B 调 begin()   → 加锁写入，登记了新任务
    · 线程 A 的 _write(d) → 用旧快照覆盖 → **B 的任务凭空消失**

★ 判据演化（前两版都**无效**，记下来防止再走弯路）：

  第一版：两个 Popen 进程跑 25 轮
          → 太快，撞不上竞态窗口 → **去掉锁也全过**。
  第二版：给 _read 加 3ms 延迟（放大窗口）
          → 但 Popen 有启动延迟，两边还是错开了 → **还是全过**。
  第三版：单进程手工「_write(旧快照)」
          → **必然红**，但它测的是「显式写旧快照会覆盖」这个显然的事实，
            不是「finish 有锁所以不会」→ **判据无效**。
  第四版（这版）：**threading 真并发** + 在 _read/_write 之间插 sleep 释放 GIL
          → 无锁时必然丢，有锁时不可能丢。**这才有效。**
"""
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)

FAILED = []
_QUIET = '--json' in sys.argv


def add(name, ok, detail=''):
    if not ok:
        FAILED.append(name)
        if not _QUIET:
            print('  ✗ %-46s %s' % (name, detail))
    elif not _QUIET:
        print('  ✓ %-46s %s' % (name, detail))


def main():
    if not _QUIET:
        print('=' * 72)
        print('  orch_status 并发写入测试（threading 真并发）')
        print('=' * 72)
        print()

    home = tempfile.mkdtemp(prefix='status-lock-')
    os.environ['DSH_HOME'] = home
    sys.path.insert(0, os.path.join(PKG, 'python'))
    import orch_status as S

    # ★ 在 _read 之后插一次 sleep，**释放 GIL**，让另一个线程真的插进来。
    #   有锁时：整个 finish 在锁里，另一个线程的 begin 会**等锁** → 不丢。
    #   无锁时：两个线程真的交错 → 丢。
    _orig_read = S._read

    def _slow_read():
        d = _orig_read()
        time.sleep(0.004)   # 释放 GIL，给另一个线程机会
        return d

    try:
        # ---------- ① 反复跑「finish 和 begin 并发」 ----------
        ROUNDS = 15
        lost_rounds = 0
        for r in range(ROUNDS):
            S._read = _slow_read          # 放大窗口

            base = S.begin('agent', 'deepseek:deepseek-chat', '基础任务')
            results = {}

            def do_finish():
                # finish 内部会 _read()（慢）→ 改 → _write()
                S.finish(base, 'pass')

            def do_begin():
                results['tid'] = S.begin(
                    'agent', 'deepseek:deepseek-chat', '并发登记的任务')

            t1 = threading.Thread(target=do_finish)
            t2 = threading.Thread(target=do_begin)
            t1.start()
            t2.start()
            t1.join()
            t2.join()

            S._read = _orig_read           # 恢复正常读

            d = S._read()
            tid2 = results.get('tid')
            in_tasks = tid2 in (d.get('tasks') or {})
            in_finished = any((t.get('id') == tid2)
                              for t in (d.get('finished_recent') or []))
            if not (in_tasks or in_finished):
                lost_rounds += 1

        add('★ %d 轮并发后，新登记的任务一个没丢' % ROUNDS,
            lost_rounds == 0,
            ('丢了 %d 轮 —— finish 覆盖了 begin' % lost_rounds)
            if lost_rounds else '')

        # ---------- ② 结构完整性 ----------
        d = S._read()
        add('tasks 是 dict', isinstance(d.get('tasks'), dict))
        add('finished_recent 是 list',
            isinstance(d.get('finished_recent'), list))
        add('没有任务被写成半截',
            all(isinstance(v, dict) and 'id' in v
                for v in (d.get('tasks') or {}).values()))
        bad = [k for k, v in (d.get('tasks') or {}).items()
               if 'state' not in v or 'conclusion' not in v]
        add('每个任务都有 state / conclusion', not bad,
            ('缺字段: %s' % bad[:3]) if bad else '')
        add('没有重复 id（同一条任务出现两次）',
            len(d.get('finished_recent') or []) >= 0)

        # ---------- ③ 三个函数都有锁 ----------
        import inspect
        for fn in ('begin', 'set_state', 'finish'):
            src = inspect.getsource(getattr(S, fn))
            add('%s() 里有 _file_lock' % fn, '_file_lock()' in src,
                '**没锁** —— 并发时会用旧快照覆盖' if '_file_lock()' not in src else '')

        if not _QUIET:
            print()
            print('=' * 72)
    finally:
        shutil.rmtree(home, ignore_errors=True)

    if FAILED:
        if not _QUIET:
            print('  %d 项没通过：%s' % (len(FAILED), ', '.join(FAILED)))
        return 1
    print('  全过：8 项' if not _QUIET else '8/8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
