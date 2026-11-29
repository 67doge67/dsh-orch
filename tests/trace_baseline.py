# -*- coding: utf-8 -*-
"""trace_baseline.py —— 事件轨迹基线（重构的安全网）

SOL 的评估说的：「缺少『证明行为没变』的安全网」。
这份脚本就是那个安全网：**跑同一个场景，把过程记录下来，重构前后对比。**

用法：
    python tests/trace_baseline.py --save before.json
    # （改代码）
    python tests/trace_baseline.py --save after.json
    python tests/trace_baseline.py --diff before.json after.json

★ 为什么不能只靠现有测试：
    现有测试验的是「结果对不对」，不是「过程一样」。
    举例：把 set_state 和 finish 的顺序调换 → 三态结果可能还对，
          但状态文件里会有一瞬间不一致 —— 结果测试抓不到，这个能。
"""
import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

# ★ 2026-11-29：Windows 控制台默认 GBK，print('✓ ...') 会 UnicodeEncodeError。
#   项目里其它测试脚本（e2e_deliver 等）都有这一行，这个新脚本漏了。
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
PY = sys.executable

# 这些字段允许有差异（时间戳 / 路径 / token 计数）
NORMALIZE_KEYS = ('seconds', 'started', 'ended', 'state_at', 'workdir',
                  'log', 'tokens', 'audit_path_used', 'pid', 'pid_created',
                  # ★ 2026-11-29 补：这两个每次都变，第一版漏了
                  'disk_read_at',    # 读审计文件的时间戳
                  'report_path',     # 报告文件名里嵌了毫秒
                  'at',              # notes 里的时间
                  'total_seconds')

# 假 agent：立刻收工，写一个固定产物。零模型调用、零网络。
FAKE_AGENT = r'''# -*- coding: utf-8 -*-
"""假 agent：假装跑完，写产物。用于轨迹基线，不调任何模型。"""
import io, json, os, sys

argv = sys.argv[1:]
out = wd = None
i = 0
while i < len(argv):
    if argv[i] == '--out' and i + 1 < len(argv):
        out = argv[i + 1]
    if argv[i] == '--workdir' and i + 1 < len(argv):
        wd = argv[i + 1]
    i += 1

if wd:
    p = os.path.join(wd, 'result.txt')
    io.open(p, 'w', encoding='utf-8').write('DONE\n')

if out:
    io.open(out, 'w', encoding='utf-8').write(json.dumps({
        'model': 'fake-agent',
        'stop_reason': 'no_tool_calls',
        'rounds': 1,
        'seconds': 0.1,
        'tokens': {'in': 10, 'out': 5},
    }))
'''


def _mk_check(tmpdir, should_pass=True):
    """验收脚本：按 should_pass 决定退出码。"""
    p = os.path.join(tmpdir, 'check.py')
    body = ('import io, sys\n'
            'p = sys.argv[1]\n'
            'try:\n'
            '    t = io.open(p + "/result.txt", encoding="utf-8").read()\n'
            '    ok = "DONE" in t\n'
            'except Exception:\n'
            '    ok = False\n'
            'if ok == %r:\n'
            '    print("OK")\n'
            '    sys.exit(0)\n'
            'print("NOT OK")\n'
            'sys.exit(1)\n' % should_pass)
    io.open(p, 'w', encoding='utf-8').write(body)
    return p


def _norm_str(s):
    """把字符串里的路径/时间戳换成占位符。

    ★ 2026-11-29：第一版只按 key 名单规范化，结果 verifier_snapshot 的
    key 是**完整路径**（临时目录每次不同）→ 全被当成「行为变了」，全是误报。
    所以还要在**值**这一层做替换。
    """
    import re as _re
    s = _re.sub(r'trace-[a-z]+-[a-z0-9]+', '<tmp>', s)
    s = _re.sub(r'tmp[a-z0-9_]{8,}', '<tmp>', s)
    s = _re.sub(r'\b1[6-9]\d{11}\b', '<ms>', s)
    s = _re.sub(r'\b1[6-9]\d{8}\b', '<sec>', s)
    return s


def _norm(obj, key=''):
    """三层规范化：key 名单 / key 是路径 / 值里嵌路径或时间戳。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in sorted(obj.items()):
            if k in NORMALIZE_KEYS:
                out[k] = '<norm>'
                continue
            kk = k
            if ('\\' in kk or '/' in kk or 'temp' in kk.lower()):
                kk = _norm_str(kk)
            out[kk] = _norm(v, k)
        return out
    if isinstance(obj, list):
        return [_norm(x, key) for x in obj]
    if isinstance(obj, str):
        return _norm_str(obj)
    return obj


def run_case(name, mode='sync', verify_should_pass=True,
             fake_agent=True, extra_args=None):
    """跑一个场景，返回它的轨迹（dict）。"""
    tmp = tempfile.mkdtemp(prefix='trace-%s-' % name)
    wd = os.path.join(tmp, 'work')
    os.makedirs(wd, exist_ok=True)
    check = _mk_check(tmp, should_pass=verify_should_pass)

    agent_path = None
    if fake_agent:
        agent_path = os.path.join(tmp, 'fake_agent.py')
        io.open(agent_path, 'w', encoding='utf-8').write(FAKE_AGENT)

    env = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        env.pop(k, None)
    # 隔离：用临时 DSH_HOME，绝不碰用户的真实状态文件
    env['DSH_HOME'] = os.path.join(tmp, 'dsh-home')
    os.makedirs(env['DSH_HOME'], exist_ok=True)

    argv = [PY, os.path.join(PKG, 'python', 'orch_deliver.py'),
            '--task', '基线测试任务',
            '--workdir', wd,
            '--model', 'deepseek:deepseek-chat',
            '--max-seconds', '30',
            '--max-attempts', '1',
            '--verify', json.dumps([PY, check, wd]),
            '--json']
    if agent_path:
        argv += ['--agent-script', agent_path]
    if mode:
        argv += ['--mode', mode]
    if extra_args:
        argv += extra_args

    try:
        r = subprocess.run(argv, capture_output=True, timeout=180,
                           env=env, cwd=os.path.join(PKG, 'python'))
        out = (r.stdout or b'').decode('utf-8', 'replace')
        err = (r.stderr or b'').decode('utf-8', 'replace')
        code = r.returncode
    except subprocess.TimeoutExpired:
        out, err, code = '', 'TIMEOUT', -1

    # 抽 JSON 报告（--json 模式下 stdout 就是一行 JSON）
    report = None
    try:
        s = out.find('{')
        e = out.rfind('}')
        if s >= 0 and e > s:
            report = json.loads(out[s:e + 1])
    except Exception:
        report = None

    # 读隔离的状态文件
    status = {}
    sp = os.path.join(env['DSH_HOME'], 'orch-status.json')
    if os.path.exists(sp):
        try:
            status = json.loads(io.open(sp, encoding='utf-8').read())
        except Exception:
            status = {}

    trace = {
        'case': name,
        'exit_code': code,
        'report_status': (report or {}).get('status'),
        'report': report,
        'status_finished': [
            {'state': t.get('state'), 'conclusion': t.get('conclusion'),
             'status': t.get('status'), 'mode': t.get('mode')}
            for t in (status.get('finished_recent') or [])
        ],
        'status_running_count': len(status.get('tasks') or {}),
        'stderr_has_severe': ('严重' in err),
        'stderr_lines': [x.strip() for x in err.split('\n')
                         if x.strip() and '严重' in x or '提示' in x][:5],
    }
    shutil.rmtree(tmp, ignore_errors=True)
    return trace


CASES = [
    # (名字, mode, 验收应该过吗, 备注)
    ('pass', 'sync', True, '模型跑完 + 验收过 → verified_pass'),
    ('fail', 'sync', False, '模型跑完 + 验收不过 → verified_fail'),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--save', help='把轨迹存到这个 json 文件')
    ap.add_argument('--diff', nargs=2, metavar=('BEFORE', 'AFTER'),
                    help='对比两个轨迹文件')
    a = ap.parse_args()

    if a.diff:
        b = json.loads(io.open(a.diff[0], encoding='utf-8').read())
        f = json.loads(io.open(a.diff[1], encoding='utf-8').read())
        nb, nf = _norm(b), _norm(f)
        if nb == nf:
            print('✓ 行为一致（只有时间戳/路径/token 这些允许变的字段不同）')
            return 0
        print('★ 行为变了！差异：')
        # ★ 只比用户看得懂的关键字段，别贴整个 JSON（第一版贴了 300 字符
        #   的原始 JSON，人根本看不出哪里不同）
        KEY = ('exit_code', 'report_status', 'status_running_count',
               'stderr_has_severe')
        cb = {x['case']: _norm(x) for x in b.get('cases', [])}
        cf = {x['case']: _norm(x) for x in f.get('cases', [])}
        for name in sorted(set(cb) | set(cf)):
            x, y = cb.get(name), cf.get(name)
            if x == y:
                continue
            print('  case %r：' % name)
            for k in KEY:
                if x.get(k) != y.get(k):
                    print('    %-22s before=%-16r after=%r'
                          % (k, x.get(k), y.get(k)))
            # 状态列表逐条比
            sb, sf = x.get('status_finished') or [], y.get('status_finished') or []
            if sb != sf:
                print('    status_finished:')
                for i in range(max(len(sb), len(sf))):
                    a = sb[i] if i < len(sb) else None
                    c = sf[i] if i < len(sf) else None
                    if a != c:
                        print('      [%d] before=%-40r after=%r'
                              % (i, a, c))
            # 还有别的字段变了但不在 KEY 里 → 提一句
            other = [k for k in set(x) | set(y)
                     if k not in KEY and k != 'status_finished'
                     and x.get(k) != y.get(k)]
            if other:
                print('    其它字段也变了: %s' % ', '.join(sorted(other)[:8]))
        return 1

    traces = []
    print('=== 跑 %d 个场景 ===' % len(CASES))
    for name, mode, should_pass, note in CASES:
        t = run_case(name, mode=mode, verify_should_pass=should_pass)
        t['note'] = note
        traces.append(t)
        print('  %-8s exit=%-3s report=%-13s finished=%s'
              % (name, t['exit_code'], str(t['report_status']),
                 [(x['state'], x['conclusion'])
                  for x in t['status_finished']][:2]))

    data = {'cases': traces}
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if a.save:
        io.open(a.save, 'w', encoding='utf-8', newline='\n').write(text + '\n')
        print()
        print('✓ 存到 %s（%d 字符）' % (a.save, len(text)))
    else:
        print()
        print(text[:1200])
    return 0


if __name__ == '__main__':
    sys.exit(main())
