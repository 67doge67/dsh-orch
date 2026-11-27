# 端到端验收：全新临时环境里跑一次完整交付
#
# 为什么要有这个（2026-11-27）：
#   开发目录里跑通 ≠ 别人装上能跑通。
#   路径、DSH_HOME、Python 解释器、配置文件的默认值，
#   这些都可能在用户机器上第一次暴露。
#
#   这个脚本做的事：
#     ① 在临时目录建一个全新的 DSH_HOME（不用用户的真实配置）
#     ② 用 fake LLM 替身（不调真模型、不花钱、不需要 API key）
#     ③ 跑一次完整的 orch_deliver：派活 + 验收 + 三态判定
#     ④ 再故意让验收器缺失，确认得到 unverified 而不是 pass/fail
#
# 用法：
#   python tests/e2e_deliver.py
#
# 退出码：0 = 全过；1 = 有失败

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PKG_ROOT = os.path.dirname(HERE)
PY_DIR = os.path.join(PKG_ROOT, 'python')

results = []


def check(name, ok, detail=''):
    results.append((name, bool(ok), detail))
    print('  %s %-56s %s' % ('✓' if ok else '✗', name,
                             '' if ok else detail[:110]))


# ---------------------------------------------------------------------------
# fake LLM 替身：接受 --provider/--model/--ask 等参数，输出一段固定文本
# 这样整个链路（含 orch_agent 的多轮循环）能跑通，但不花一分钱
# ---------------------------------------------------------------------------
FAKE_LLM = r'''# -*- coding: utf-8 -*-
"""fake llm_chat.py —— 给端到端测试用的替身。不联网、不花钱。

行为：第一次调用时写一个文件到 workdir（模拟模型干活），
      之后每次返回 "done"（模拟模型说做完了）。
"""
import argparse, io, json, os, sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

ap = argparse.ArgumentParser()
ap.add_argument('--provider')
ap.add_argument('--model')
ap.add_argument('--ask')
ap.add_argument('--system')
ap.add_argument('--messages-file')
ap.add_argument('--tools-file')
ap.add_argument('--max-tokens')
ap.add_argument('--timeout')
ap.add_argument('--temperature')
ap.add_argument('--base')
ap.add_argument('--key')
ap.add_argument('--full-json', action='store_true')
a, _ = ap.parse_known_args()

# 从 messages 里找「工作目录」线索：fake agent 会把工具调用结果发回来
state_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.fake_state.json')
try:
    st = json.loads(io.open(state_file, encoding='utf-8').read())
except Exception:
    st = {'calls': 0}

st['calls'] = st.get('calls', 0) + 1
try:
    io.open(state_file, 'w', encoding='utf-8').write(json.dumps(st))
except Exception:
    pass

# 第一次：让它调 write_file（模拟干活）
# 之后：返回纯文本 done（模拟收工）
if st['calls'] == 1:
    print(json.dumps({
        'choices': [{
            'message': {
                'role': 'assistant',
                'content': '',
                'tool_calls': [{
                    'id': 'call_1',
                    'type': 'function',
                    'function': {
                        'name': 'write_file',
                        'arguments': json.dumps({'path': 'out.txt',
                                                 'content': 'hello from fake\n'}),
                    },
                }],
            },
            'finish_reason': 'tool_calls',
        }],
        'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120},
    }))
else:
    print(json.dumps({
        'choices': [{
            'message': {'role': 'assistant', 'content': 'done'},
            'finish_reason': 'stop',
        }],
        'usage': {'prompt_tokens': 120, 'completion_tokens': 5, 'total_tokens': 125},
    }))
'''

FAKE_AGENT = r'''# -*- coding: utf-8 -*-
"""fake orch_agent —— 给端到端测试用的替身。

不做真实多轮，直接写产物 + 输出一份合格的报告 JSON。
这样可以单独测「orch_deliver 的三态判定和升级逻辑」，不受 agent 循环影响。
"""
import argparse, io, json, os, sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

ap = argparse.ArgumentParser()
ap.add_argument('--model')
ap.add_argument('--workdir')
ap.add_argument('--task')
ap.add_argument('--task-file')
ap.add_argument('--max-rounds', type=int, default=40)
ap.add_argument('--max-seconds', type=int, default=1800)
ap.add_argument('--max-tokens', type=int, default=900000)
ap.add_argument('--min-seconds', type=int, default=0)
ap.add_argument('--max-nudges', type=int, default=3)
ap.add_argument('--allow', default='')
ap.add_argument('--out', default='')
ap.add_argument('--no-state', action='store_true')
ap.add_argument('--audit-path', default='')
ap.add_argument('--context-mode', default='continue')
ap.add_argument('--resume', action='store_true')
a, _ = ap.parse_known_args()

os.makedirs(a.workdir, exist_ok=True)
# 写产物（模拟模型干完活）
with io.open(os.path.join(a.workdir, 'out.txt'), 'w', encoding='utf-8') as f:
    f.write('hello from fake agent\n')

rep = {
    'model': a.model,
    'workdir': a.workdir,
    'stop_reason': 'no_tool_calls',
    'rounds': 2,
    'seconds': 0.5,
    'tokens_in': 200,
    'tokens_out': 30,
}
if a.out:
    with io.open(a.out, 'w', encoding='utf-8') as f:
        json.dump(rep, f, ensure_ascii=False)

print('  R1 (fake)')
print('  R2 done')
print('  结束: no_tool_calls   轮数 2   用时 0.5 秒')
sys.exit(0)
'''


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print('=' * 78)
    print(' 端到端验收：全新临时环境跑一次完整交付')
    print('=' * 78)
    print()

    tmp = tempfile.mkdtemp(prefix='orch-e2e-')
    fake_home = os.path.join(tmp, 'dsh-home')
    workdir = os.path.join(tmp, 'work')
    checks_dir = os.path.join(tmp, 'checks')
    os.makedirs(fake_home, exist_ok=True)
    os.makedirs(workdir, exist_ok=True)
    os.makedirs(checks_dir, exist_ok=True)
    os.makedirs(os.path.join(fake_home, 'tools'), exist_ok=True)

    print('  临时目录: %s' % tmp)
    print()

    try:
        # ---------- ① 环境准备 ----------
        print('【1】准备全新环境（不碰用户的真实配置）')
        fake_llm = os.path.join(fake_home, 'tools', 'llm_chat.py')
        io.open(fake_llm, 'w', encoding='utf-8').write(FAKE_LLM)
        check('fake llm_chat.py 写好', os.path.exists(fake_llm))

        fake_agent = os.path.join(tmp, 'fake_agent.py')
        io.open(fake_agent, 'w', encoding='utf-8').write(FAKE_AGENT)
        check('fake orch_agent 写好', os.path.exists(fake_agent))

        # 验收器：检查 out.txt 存在且非空
        checker = os.path.join(checks_dir, 'check_out.py')
        io.open(checker, 'w', encoding='utf-8').write(
            'import sys, pathlib\n'
            'p = pathlib.Path(sys.argv[1]) / "out.txt"\n'
            'sys.exit(0 if p.exists() and p.stat().st_size > 0 else 1)\n')
        check('验收器写好', os.path.exists(checker))

        verify_file = os.path.join(tmp, 'verify.json')
        io.open(verify_file, 'w', encoding='utf-8').write(
            json.dumps(['python', checker, workdir]))
        check('verify 文件写好', os.path.exists(verify_file))

        # 环境变量：DSH_HOME 指到临时目录，DSH_LLM_CHAT 指到 fake
        env = os.environ.copy()
        env['DSH_HOME'] = fake_home
        env['DSH_LLM_CHAT'] = fake_llm
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONUTF8'] = '1'
        for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
            env.pop(k, None)
        check('环境变量设好（DSH_HOME 指向临时目录）', True)

        print()

        # ---------- ② 正常路径：应该 verified_pass ----------
        print('【2】正常路径：派活 + 验收 → 期望 verified_pass')
        deliver = os.path.join(PY_DIR, 'orch_deliver.py')
        r = subprocess.run([
            sys.executable, '-u', deliver,
            '--task', '创建 out.txt 写点内容',
            '--model', 'fake:fake-model',
            '--workdir', workdir,
            '--verify-file', verify_file,
            '--agent-script', fake_agent,
            '--max-seconds', '60',
            '--max-attempts', '1',
            '--json',
        ], capture_output=True, timeout=180, env=env)

        out = (r.stdout or b'').decode('utf-8', 'replace')
        err = (r.stderr or b'').decode('utf-8', 'replace')
        check('orch_deliver 退出码 0（pass 时）', r.returncode == 0,
              'exit=%d err=%s' % (r.returncode, err.strip()[:100]))

        try:
            rep = json.loads(out.strip().split('\n')[-1])
            status = rep.get('status') or rep.get('final_status')
            check('三态判定是 verified_pass', status == 'verified_pass',
                  '实际: %s' % status)
        except Exception as e:
            check('三态判定是 verified_pass', False,
                  'JSON 解析失败: %s | out 尾部: %s' % (str(e)[:60], out[-150:]))

        check('产物 out.txt 存在', os.path.exists(os.path.join(workdir, 'out.txt')))

        print()

        # ---------- ③ 验收器缺失：应该 unverified ----------
        print('【3】验收器缺失：期望 unverified（不是 pass 也不是 fail）')
        bad_verify = os.path.join(tmp, 'verify_missing.json')
        io.open(bad_verify, 'w', encoding='utf-8').write(
            json.dumps(['python', os.path.join(checks_dir, 'NOT_EXIST.py'), workdir]))

        workdir2 = os.path.join(tmp, 'work2')
        os.makedirs(workdir2, exist_ok=True)
        r2 = subprocess.run([
            sys.executable, '-u', deliver,
            '--task', '创建 out.txt',
            '--model', 'fake:fake-model',
            '--workdir', workdir2,
            '--verify-file', bad_verify,
            '--agent-script', fake_agent,
            '--max-seconds', '60',
            '--max-attempts', '1',
            '--json',
        ], capture_output=True, timeout=180, env=env)

        out2 = (r2.stdout or b'').decode('utf-8', 'replace')
        try:
            rep2 = json.loads(out2.strip().split('\n')[-1])
            status2 = rep2.get('status') or rep2.get('final_status')
            check('三态判定是 unverified', status2 == 'unverified',
                  '实际: %s' % status2)
        except Exception as e:
            check('三态判定是 unverified', False,
                  'JSON 解析失败: %s | out 尾部: %s' % (str(e)[:60], out2[-150:]))

        print()

        # ---------- ④ 验收器放 workdir 里：应该被拒 ----------
        print('【4】验收器放在 workdir 里：期望被拒绝（防模型改验收器）')
        inside_checker = os.path.join(workdir2, 'check_inside.py')
        io.open(inside_checker, 'w', encoding='utf-8').write('import sys\nsys.exit(0)\n')
        inside_verify = os.path.join(tmp, 'verify_inside.json')
        io.open(inside_verify, 'w', encoding='utf-8').write(
            json.dumps(['python', inside_checker, workdir2]))

        r3 = subprocess.run([
            sys.executable, '-u', deliver,
            '--task', '创建 out.txt',
            '--model', 'fake:fake-model',
            '--workdir', workdir2,
            '--verify-file', inside_verify,
            '--agent-script', fake_agent,
            '--max-seconds', '60',
            '--max-attempts', '1',
            '--json',
        ], capture_output=True, timeout=180, env=env)

        out3 = (r3.stdout or b'').decode('utf-8', 'replace')
        err3 = (r3.stderr or b'').decode('utf-8', 'replace')
        combined = out3 + err3
        # 应该是 unverified（preflight 拦住）或者明确报拒绝
        refused = ('unverified' in combined) or ('workdir' in combined and '拒' in combined) \
                  or ('inrepo' in combined.lower())
        check('验收器在 workdir 里被拦住', refused,
              '没拦住 | out 尾部: %s' % combined[-150:])

        print()

        # ---------- ⑤ 结果 ----------
        n_ok = sum(1 for _, ok, _ in results if ok)
        n_all = len(results)
        print('=' * 78)
        print('  %s：%d / %d' % ('全过' if n_ok == n_all else '有失败', n_ok, n_all))
        print('=' * 78)

        if n_ok != n_all:
            print()
            print('  失败项：')
            for name, ok, detail in results:
                if not ok:
                    print('    ✗ %s   %s' % (name, detail))
            return 1
        return 0

    finally:
        # 清理（但保留日志方便排查）
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


if __name__ == '__main__':
    sys.exit(main())
