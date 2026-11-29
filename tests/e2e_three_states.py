# -*- coding: utf-8 -*-
"""e2e_three_states.py —— 造出三种真实状态的端到端样本

★ 外部评审最狠的一条：

  「③ 核心价值押在用户身上，而且没被失败样本检验过。
     20 次交付、20 次 verified_pass、0 次 verified_fail。
     一个用来区分三种状态的机制，却没有一条真实失败记录，
     等于这套判定逻辑主要还停留在设计层面。」

  「把『20 次全 pass』换成『故意让 3 条验收失败』的真实样本」

★ 为什么这条重要：

  三态语义（verified_pass / verified_fail / unverified）是这个项目的核心。
  但**只有 verified_pass 被真实跑过** = 「机制存在」不能证明「机制正确」。

  如果验收器永远返回 pass，那它和「永远返回 true」的桩没有区别。

★ 本测试做什么（真的起进程，不是 mock）：

  ① verified_fail —— 模型写对了，但验收命令故意判失败
  ② verified_fail —— 验收器检查一个不存在的文件
  ③ unverified   —— 验收命令本身是个不存在的程序（★ 必须与 ② 区分）

  ★ ③ 是关键：验收器坏了 ≠ 模型做错了。
    如果这种情况报 verified_fail，用户会以为是自己的活没干好。

★ 复用 e2e_deliver.py 的 fake LLM / fake agent（不联网、不花钱）。
"""
import io
import os
import shutil
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, HERE)

DELIVER = os.path.join(PKG, 'python', 'orch_deliver.py')
PY = sys.executable

# 导入 e2e_deliver 的 fake 替身
try:
    import e2e_deliver as E
    FAKE_LLM = E.FAKE_LLM
    FAKE_AGENT = E.FAKE_AGENT
    print('  ✓ 复用了 e2e_deliver 的 fake LLM / fake agent')
except Exception as e:
    print('  ★ 导入 e2e_deliver 失败：%s' % str(e)[:100])
    sys.exit(1)

results = []


def add(name, ok, detail=''):
    results.append((name, ok, detail))
    print('  %s %-44s %s' % ('✓' if ok else '✗', name, detail[:60]))


def make_env(tag):
    """建一个隔离的 DSH_HOME，里面放 fake llm_chat.py。"""
    home = tempfile.mkdtemp(prefix='e2e3-' + tag + '-')
    os.makedirs(os.path.join(home, 'tools'), exist_ok=True)
    io.open(os.path.join(home, 'tools', 'llm_chat.py'), 'w',
            encoding='utf-8').write(FAKE_LLM)
    env = {**os.environ, 'DSH_HOME': home, 'PYTHONIOENCODING': 'utf-8'}
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
              'NO_PROXY', 'no_proxy'):
        env.pop(k, None)
    return home, env


def run_deliver(workdir, task, verify, tag, timeout=180):
    """跑一次 orch_deliver，返回 (exit_code, stdout+stderr)。"""
    home, env = make_env(tag)
    fake_agent = os.path.join(home, 'fake_agent.py')
    io.open(fake_agent, 'w', encoding='utf-8').write(FAKE_AGENT)
    cmd = [PY, DELIVER,
           '--task', task,
           '--workdir', workdir,
           '--verify', verify,
           '--model', 'fake:fake-model',
           '--agent-script', fake_agent]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           env=env, cwd=PKG)
        return (p.returncode,
                ((p.stdout or b'') + (p.stderr or b'')).decode(
                    'utf-8', 'replace'))
    except subprocess.TimeoutExpired:
        return (-9, 'timeout')
    finally:
        shutil.rmtree(home, ignore_errors=True)


def main():
    print('=' * 74)
    print('  三种状态的真实样本（端到端，不是 mock）')
    print('=' * 74)

    if not os.path.exists(DELIVER):
        print('  ★ 找不到 %s' % DELIVER)
        return 1

    TASK = '把 add 函数写进 calc.py，支持负数'

    # ① 验收命令故意判失败
    print()
    print('① 验收命令故意判失败（模型写对了，但尺子说不行）')
    wd1 = tempfile.mkdtemp(prefix='e2e3-w1-')
    try:
        rc1, out1 = run_deliver(
            wd1, TASK,
            '["%s", "-c", "import sys; sys.exit(1)"]' % PY, 'a')
        add('① 退出码是 1', rc1 == 1, 'exit=%d' % rc1)
        add('① 状态是 verified_fail', 'verified_fail' in out1,
            '找到' if 'verified_fail' in out1 else '没找到')
        if 'verified_fail' not in out1:
            print('     尾部: %r' % out1[-300:])
    finally:
        shutil.rmtree(wd1, ignore_errors=True)

    # ② 验收器检查不存在的文件
    print()
    print('② 验收器检查一个不存在的文件')
    wd2 = tempfile.mkdtemp(prefix='e2e3-w2-')
    chkdir = tempfile.mkdtemp(prefix='e2e3-chk-')
    try:
        checker = os.path.join(chkdir, 'chk.py')
        io.open(checker, 'w', encoding='utf-8').write(
            'import os, sys\n'
            't = sys.argv[1]\n'
            'if not os.path.exists(t):\n'
            '    print("MISSING", t)\n'
            '    sys.exit(1)\n'
            'sys.exit(0)\n')
        rc2, out2 = run_deliver(
            wd2, TASK,
            '["%s", "%s", "must_exist_xyz.py"]' % (PY, checker), 'b')
        add('② 退出码是 1', rc2 == 1, 'exit=%d' % rc2)
        add('② 状态是 verified_fail', 'verified_fail' in out2,
            '找到' if 'verified_fail' in out2 else '没找到')
    finally:
        shutil.rmtree(wd2, ignore_errors=True)
        shutil.rmtree(chkdir, ignore_errors=True)

    # ③ 验收命令本身不存在 → unverified
    print()
    print('③ 验收命令本身是个不存在的程序（验收器坏了）')
    wd3 = tempfile.mkdtemp(prefix='e2e3-w3-')
    try:
        rc3, out3 = run_deliver(
            wd3, TASK,
            '["this_program_does_not_exist_xyz", "--check"]', 'c')
        add('③ 状态是 unverified', 'unverified' in out3,
            '找到' if 'unverified' in out3 else '没找到')
        add('③ 没有错报成 verified_fail', 'verified_fail' not in out3,
            '区分正确' if 'verified_fail' not in out3 else '★ 混为一谈')
        if 'unverified' not in out3:
            print('     尾部: %r' % out3[-300:])
    finally:
        shutil.rmtree(wd3, ignore_errors=True)

    print()
    print('=' * 74)
    n_ok = sum(1 for _, ok, _ in results if ok)
    print('  %d / %d 通过' % (n_ok, len(results)))
    print('=' * 74)
    return 0 if n_ok == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
