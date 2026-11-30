#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""restart_panel.py —— 改完面板代码后**必须**用它重启

★ 为什么要有这个脚本（今天踩了 4 次同一个坑）：
  1. 面板进程是启动时把 panel_page / orch_panel 读进内存的
  2. 可能有多个 orch_panel 进程（只杀监听端口的那个不够）
  3. __pycache__ 的 .pyc 可能比源码新
  4. 「进程起来了」不等于「页面是新代码」

  所以重启后必须**验证页面长度变了**，否则就是没生效。

用法：
    python restart_panel.py            # 重启并验证
    python restart_panel.py --port 8765
"""
import io, os, subprocess, sys, time, urllib.request

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
PANEL = os.path.join(HERE, 'orch_panel.py')
PORT = 8765
for i, a in enumerate(sys.argv):
    if a == '--port' and i + 1 < len(sys.argv):
        PORT = int(sys.argv[i + 1])


def page_len(port):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open('http://127.0.0.1:%d/' % port, timeout=6) as r:
            return len(r.read())
    except Exception:
        return None


def health_check(port):
    """真健康检查：不只看页面能不能打开，还要看关键 API 能不能用。

    ★ 2026-11-30 加：只查页面长度会假成功。
      实测过一次：页面返回 103,617 字节（正常），但 /api/status 返回 503
      {"stale": true, "error": "源码已改动，但面板还是旧进程"}。
      页面能开 ≠ 面板能用。

    返回 (ok, 详情字符串)。
    """
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    problems = []

    # ① 页面
    L = page_len(port)
    if L is None:
        return False, '页面打不开'

    # ② /ping
    try:
        with op.open('http://127.0.0.1:%d/ping' % port, timeout=6) as r:
            ping = r.read().decode('utf-8', 'replace')
        if '"ok": true' not in ping and '"ok":true' not in ping:
            problems.append('/ping 不是 ok: %s' % ping[:80])
    except Exception as e:
        problems.append('/ping 失败: %s' % str(e)[:60])

    # ③ /api/status（需要 token）—— 这是最容易「假成功」的地方
    tok_file = os.path.join(os.path.expanduser('~'), '.dsh', 'orch-panel-token')
    token = ''
    if os.path.exists(tok_file):
        try:
            token = io.open(tok_file, encoding='utf-8').read().strip()
        except Exception:
            pass
    if token:
        try:
            req = urllib.request.Request(
                'http://127.0.0.1:%d/api/status' % port,
                headers={'X-Orch-Token': token})
            with op.open(req, timeout=10) as r:
                body = r.read().decode('utf-8', 'replace')
            try:
                import json as _json
                d = _json.loads(body)
                if d.get('stale'):
                    problems.append('/api/status stale=true: %s'
                                    % str(d.get('error'))[:120])
            except Exception:
                pass
        except urllib.error.HTTPError as e:
            detail = e.read().decode('utf-8', 'replace')[:160]
            problems.append('/api/status HTTP %d: %s' % (e.code, detail))
        except Exception as e:
            problems.append('/api/status 失败: %s' % str(e)[:80])
    else:
        problems.append('（没读到 orch-panel-token，跳过 /api/status 检查）')

    if problems:
        return False, '; '.join(problems)
    return True, '页面 %d 字节 + /ping ok + /api/status ok' % L


def main():
    print('=== 1. 停掉所有 orch_panel 进程 ===')
    ps = subprocess.run(
        ['powershell', '-NoProfile', '-Command',
         "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
         "Where-Object { $_.CommandLine -like '*orch_panel*' } | "
         "ForEach-Object { $_.ProcessId }"],
        capture_output=True, timeout=30)
    pids = [x.strip() for x in ps.stdout.decode('utf-8', 'replace').split('\n')
            if x.strip().isdigit()]
    for pid in pids:
        print('  停 %s' % pid)
        subprocess.run(['taskkill', '/F', '/PID', pid],
                       capture_output=True, timeout=10)
    if not pids:
        print('  （没有在跑的）')
    time.sleep(2)

    print('=== 2. 清 __pycache__ ===')
    pyc = os.path.join(HERE, '__pycache__')
    n = 0
    if os.path.isdir(pyc):
        for f in os.listdir(pyc):
            if f.endswith('.pyc'):
                try:
                    os.remove(os.path.join(pyc, f))
                    n += 1
                except OSError:
                    pass
    print('  删了 %d 个 pyc' % n)

    print('=== 3. 启动 ===')
    env = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
    # ★ 2026-11-30：把 stderr 落到文件，失败时能读到真因（原来全丢 DEVNULL，出错完全没线索）
    log_path = os.path.join(HERE, '.panel-restart.log')
    log_f = open(log_path, 'w', encoding='utf-8', errors='replace')
    p = subprocess.Popen([PY, PANEL, '--no-browser', '--port', str(PORT)],
                         stdout=log_f,
                         stderr=subprocess.STDOUT,
                         env=env, cwd=HERE)
    log_f.close()   # 子进程已继承句柄，父进程这边可以关
    print('  新 PID: %d' % p.pid)
    print('  日志: %s' % log_path)

    print('=== 4. 等它起来 + 验证（页面 + /ping + /api/status）===')
    detail = ''
    for _ in range(30):
        time.sleep(0.5)
        # 子进程提前死掉就立刻报错，不用傻等
        if p.poll() is not None:
            print('  ✗ 面板进程已退出（exit=%s）' % p.returncode)
            _dump_log_tail(log_path)
            return 1
        ok, detail = health_check(PORT)
        if ok:
            print('  ✓ %s' % detail)
            print()
            print('  ★ 如果页面长度跟上次一样，说明页面没变（改的可能没生效）')
            print('  刷新浏览器：http://127.0.0.1:%d/' % PORT)
            return 0

    print('  ✗ 面板起来了但不健康：%s' % detail)
    _dump_log_tail(log_path)
    return 1


def _dump_log_tail(path, n=25):
    """启动失败时把日志尾巴打出来，不让人瞎猜。"""
    if not os.path.exists(path):
        print('  （没有日志文件）')
        return
    try:
        lines = io.open(path, encoding='utf-8', errors='replace').read().split('\n')
    except Exception as e:
        print('  （日志读不了: %s）' % str(e)[:60])
        return
    tail = [l for l in lines if l.strip()][-n:]
    if tail:
        print('  --- 日志尾部 ---')
        for l in tail:
            print('  | %s' % l[:140])


if __name__ == '__main__':
    sys.exit(main())