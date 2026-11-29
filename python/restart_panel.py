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
    p = subprocess.Popen([PY, PANEL, '--no-browser', '--port', str(PORT)],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         env=env, cwd=HERE)
    print('  新 PID: %d' % p.pid)

    print('=== 4. 等它起来 + 验证 ===')
    for _ in range(25):
        time.sleep(0.5)
        L = page_len(PORT)
        if L:
            print('  ✓ 页面长度: %d' % L)
            print()
            print('  ★ 如果这个长度跟上次一样，说明页面没变（改的可能没生效）')
            print('  刷新浏览器：http://127.0.0.1:%d/' % PORT)
            return 0
    print('  ★ 面板没起来（25 秒内连不上）')
    return 1


if __name__ == '__main__':
    sys.exit(main())