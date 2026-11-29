"""三态边界回归测试（2026-11-28 加）

## 为什么要有这个

orch_deliver.py 的**三态判定**是整个插件最核心的语义：

    0 = verified_pass   验收命令退出码 0
    1 = verified_fail   验收命令退出码非 0（且升级后仍失败 / 没有 fallback）
    2 = 参数错误
    3 = unverified      验收命令本身跑不了 / 超时 / 没配

其中 **3 和 1 的区别**是最容易被改坏的地方：
「验收器坏了」不能算「产物失败」—— 重试对前者没用（坏的是验收器，不是执行者）。

这个测试只验**边界**，不验「模型写得好不好」：
  · unverified 的 4 个入口（程序不存在 / JSON 坏 / 空串 / 空数组）→ 必须 3
  · 参数错误的 3 个入口（缺 model / 缺 workdir / 没给 task）→ 必须 2
  · verified_fail（验收必失败、无 fallback）→ 必须 1
  · verified_pass 不在这里测（要真跑模型，太慢；由 e2e_deliver.py 覆盖）

## 已知盲区（2026-11-28 诚实记录）

orch_deliver.py 的 main() 里有**两个** return 3：

    L1437  preflight 失败时早退（没跑任务）
    L1709  任务跑完了，但最终状态是 unverified

本测试覆盖的是 **L1437**（四个 unverified 场景都是 preflight 就拦的）。
**L1709 没有被覆盖** —— 因为能走到它的现实场景是「验收器超时」，
而那个超时是硬编码 300 秒（不受 --max-seconds 控制），
跑一次要 5 分钟，不适合放进回归测试。

实测证据（2026-11-28 手跑过一次，确认行为正确）：
    验收器 = time.sleep(999)
    结果：最终 unverified（验收命令超时（300s））→ exit 3 ✓
    用时：301.6 秒

★ 后果：如果有人把 L1437 的 return 3 改成别的值，这个测试会红；
  但如果只改 L1709，这个测试**不会红**。
  知道这个盲区，比假装覆盖了全部要好。

用法：
    python tests/tristate.py          # 跑全部（约 10 秒）
    python tests/tristate.py --json   # 只输出 JSON

退出码：0 全过 / 1 有失败
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

# Windows 控制台默认 GBK，输出 ✓ / ✗ 会 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
DELIVER = os.path.join(PKG, 'python', 'orch_deliver.py')
PY = sys.executable

# 测试用到的临时 DSH_HOME（退出时全删）
_TEST_HOMES = []


def _cleanup_homes():
    import shutil as _sh
    for h in _TEST_HOMES:
        _sh.rmtree(h, ignore_errors=True)


import atexit as _atexit
_atexit.register(_cleanup_homes)

ENV = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
for _k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
           'DSH_HOME'):
    ENV.pop(_k, None)

# ★ 2026-11-29 修（67doge67：「我现在看见编排里面有 4 个，随便写个文件在跑」）：
#
#   这个测试会真的跑 orch_deliver（要验三态 exit code），
#   而 orch_deliver 会往 **真实** 的 ~/.dsh/orch-status.json 里登记任务。
#   它只清理 workdir（shutil.rmtree），**从来不清理 status 里的任务** ——
#   于是每跑一次体检，面板上就多 4 个永远「running」的「随便写个文件」。
#
#   实测：00:12:11 一次性留了 4 个 tz 僵尸。
#
#   修法：给测试一个**隔离的 DSH_HOME**（临时目录）。
#     · orch_deliver 写的 status / 取消标记 / 用量日志全落在临时目录
#     · 测试结束后整个删掉
#     · 真实 ~/.dsh 一个字节都不碰
#
#   ★ 这正是「测试不该污染生产数据」的通例 ——
#     同目录下的 judge_store / chain_judge / verify_isolation 也该这么办。
ENV['DSH_HOME'] = tempfile.mkdtemp(prefix='tristate-home-')
_TEST_HOMES.append(ENV['DSH_HOME'])

results = []


def add(name, ok, detail=''):
    results.append({'name': name, 'ok': bool(ok), 'detail': detail})


def run_deliver(args, timeout=120):
    r = subprocess.run([PY, DELIVER] + args, capture_output=True,
                       timeout=timeout, env=ENV)
    out = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
    return r.returncode, out


def check_unverified():
    """验收器本身有问题 → 必须 3（不能是 1，也不能是 0）"""
    cases = [
        ('验收程序不存在', '["D:/nope/nope.exe","x"]'),
        ('验收命令 JSON 坏', 'not-json-at-all'),
        ('验收是空字符串', ''),
        ('验收数组是空的', '[]'),
    ]
    for label, spec in cases:
        wd = tempfile.mkdtemp(prefix='tristate-')
        try:
            rc, out = run_deliver([
                '--task', '随便写个文件',
                '--model', 'deepseek:deepseek-chat',
                '--workdir', wd,
                '--max-seconds', '30',
                '--verify', spec,
            ])
            good = (rc == 3 and 'unverified' in out)
            add('unverified: ' + label, good, 'rc=%d' % rc)
        finally:
            shutil.rmtree(wd, ignore_errors=True)


def check_arg_errors():
    """参数错 → 必须 2"""
    wd = tempfile.mkdtemp(prefix='tristate2-')
    try:
        cases = [
            ('缺 --model', ['--task', 'x', '--workdir', wd]),
            ('缺 --workdir', ['--task', 'x', '--model', 'a:b']),
            ('没给 task', ['--model', 'a:b', '--workdir', wd]),
        ]
        for label, args in cases:
            rc, _ = run_deliver(args, timeout=60)
            add('参数错: ' + label, rc == 2, 'rc=%d' % rc)
    finally:
        shutil.rmtree(wd, ignore_errors=True)


def check_verified_fail():
    """验收必失败、无 fallback → 必须 1"""
    wd = tempfile.mkdtemp(prefix='tristate3-')
    checks = tempfile.mkdtemp(prefix='tristate3-chk-')
    try:
        fail_py = os.path.join(checks, 'always_fail.py')
        with open(fail_py, 'w', encoding='utf-8') as f:
            f.write('import sys\nsys.exit(1)\n')
        spec = json.dumps([PY, fail_py, wd])
        rc, out = run_deliver([
            '--task', '写一个 hi.txt',
            '--model', 'deepseek:deepseek-chat',
            '--workdir', wd,
            '--verify', spec,
            '--max-seconds', '60',
        ], timeout=180)
        add('verified_fail → exit 1', rc == 1, 'rc=%d' % rc)
    finally:
        shutil.rmtree(wd, ignore_errors=True)
        shutil.rmtree(checks, ignore_errors=True)


def main():
    as_json = '--json' in sys.argv

    check_unverified()
    check_arg_errors()
    check_verified_fail()

    n_ok = sum(1 for r in results if r['ok'])
    n = len(results)

    if as_json:
        print(json.dumps({'pass': n_ok, 'total': n, 'results': results},
                         ensure_ascii=False, indent=2))
    else:
        print('=' * 70)
        print(' 三态边界回归测试')
        print('=' * 70)
        for r in results:
            print('  %s %-32s %s'
                  % ('✓' if r['ok'] else '✗', r['name'], r['detail']))
        print()
        print('  %d / %d 通过' % (n_ok, n))

    return 0 if n_ok == n else 1


if __name__ == '__main__':
    sys.exit(main())
