# -*- coding: utf-8 -*-
"""measure_meta_tax.py —— 量出工具结果里「元信息」占了多少

★ 为什么先量这个（Astra 的判据）：
  执行者的 system prompt 其实**没有税**（就是 task 原文，我刚查过）。
  那执行者侧的税只剩两处：
    ① 工具定义（~1,200 token，已压过一轮）
    ② **工具结果的元信息**（每个结果都带，现在没量过）

★ 元信息 = 结果里的「非内容」部分：
  · `[calc.py 共 12 行 —— 以下是**全文**]`
  · `[validator.py 共 914 行 · 本次返回第 340-409 行 · **未返回**：...]`
  · `[继续读：read_file(path="...", offset=410, limit=400)]`
  · `（已截断）`
  · 写入确认类：`已写入 x.py（284 字符 / 9 行）`

★ 怎么量：
  跑一个真任务（T1），拿到完整的 messages，
  然后按「元信息行」vs「真实内容」分类统计字符数。

用法：
    python measure_meta_tax.py --dry       只看会跑什么
    python measure_meta_tax.py             真跑一个任务并分析
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
PY = sys.executable
TOOLS_PY = os.path.join(PKG, 'python', 'orch_deliver.py')
TASKS_PY = os.path.join(HERE, 'framework_tax_tasks.py')

# 元信息的特征（正则）
META_PATTERNS = [
    r'^\[[^\]]*(共|以下是|未返回|继续读|看前面|行)[^\]]*\]$',   # [xxx 共 N 行 ...]
    r'^\[继续读：',
    r'^\[看前面：',
    r'^…（.*已截断.*）$',
    r'^…（这一段超过.*',
    r'^（已截断',
    r'^已写入 .*（\d+ 字符 / \d+ 行）$',
    r'^\[历史工具结果已移出活跃上下文\]$',
    r'^result_id: r\d+$',
    r'^来源: ',
    r'^快照: ',
    r'^原始长度: ',
    r'^取回: ',
]
META_RE = [re.compile(p) for p in META_PATTERNS]


def est_tok(n_chars):
    """粗估 token（中文按 1.5 字符/token，混着取 3）"""
    return int(n_chars / 3)


def is_meta(line):
    s = line.strip()
    if not s:
        return False
    for r in META_RE:
        if r.match(s):
            return True
    return False


def analyze_messages(messages):
    """把 messages 按「元信息」vs「真实内容」分类统计。"""
    total_meta = 0
    total_real = 0
    by_tool = {}

    for m in messages:
        role = m.get('role')
        if role != 'tool':
            continue
        content = str(m.get('content') or '')
        meta = 0
        real = 0
        for line in content.split('\n'):
            n = len(line) + 1
            if is_meta(line):
                meta += n
            else:
                real += n
        total_meta += meta
        total_real += real
        tcid = m.get('tool_call_id') or '?'
        by_tool[tcid] = {'meta': meta, 'real': real,
                         'total': len(content)}

    return {
        'meta_chars': total_meta,
        'real_chars': total_real,
        'total_chars': total_meta + total_real,
        'meta_pct': (total_meta / (total_meta + total_real) * 100)
                    if (total_meta + total_real) else 0,
        'by_tool': by_tool,
    }


def run_task(tid, dry=False):
    """跑一个任务，返回 (messages, 结果, token 统计)。"""
    tmp = tempfile.mkdtemp(prefix='metatax-')
    wd = os.path.join(tmp, 'work')

    # 造任务
    r = subprocess.run([PY, TASKS_PY, '--make', tid, wd],
                       capture_output=True, timeout=60)
    if r.returncode != 0:
        print('  ★ 造任务失败:', r.stderr.decode('utf-8', 'replace')[:300])
        return None
    info = json.loads(r.stdout.decode('utf-8', 'replace'))

    print('  任务 %s（%s）' % (tid, info['name']))
    print('  工作目录: %s' % wd)
    print('  验收: %s' % os.path.basename(info['check']))

    if dry:
        shutil.rmtree(tmp, ignore_errors=True)
        return {'dry': True}

    # 跑
    env = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
              'DSH_HOME'):
        env.pop(k, None)

    print('  跑 deliver（deepseek-chat，最多 5 分钟）...')
    t0 = time.time()
    r = subprocess.run(
        [PY, TOOLS_PY, '--task', info['task'], '--workdir', wd,
         '--model', 'deepseek:deepseek-chat',
         '--max-seconds', '300', '--max-attempts', '1',
         '--verify', info['verify']],
        capture_output=True, timeout=400, env=env, cwd=os.path.dirname(TOOLS_PY))
    dt = time.time() - t0
    out = (r.stdout or b'').decode('utf-8', 'replace')
    ok = 'verified_pass' in out

    print('  结果: %s · %.1f 秒' % ('verified_pass ✓' if ok else '失败', dt))

    # 找归档的 messages
    ctx = os.path.join(os.environ.get('DSH_HOME') or
                       os.path.join(os.path.expanduser('~'), '.dsh'),
                       'orch-contexts')
    messages = []
    if os.path.isdir(ctx):
        dirs = sorted(os.listdir(ctx),
                      key=lambda x: os.path.getmtime(os.path.join(ctx, x)),
                      reverse=True)
        if dirs:
            mp = os.path.join(ctx, dirs[0], 'messages.json')
            if os.path.exists(mp):
                messages = (json.loads(io.open(mp, encoding='utf-8').read())
                            .get('messages') or [])

    shutil.rmtree(tmp, ignore_errors=True)
    return {'messages': messages, 'ok': ok, 'seconds': dt, 'out': out}


def main():
    dry = '--dry' in sys.argv
    tid = 'T1'
    for i, a in enumerate(sys.argv):
        if a == '--task' and i + 1 < len(sys.argv):
            tid = sys.argv[i + 1]

    print('=' * 74)
    print('  量「工具结果元信息」占了多少')
    print('=' * 74)
    print()

    res = run_task(tid, dry=dry)
    if not res or res.get('dry'):
        return 0

    messages = res.get('messages') or []
    if not messages:
        print()
        print('  ★ 没拿到归档的 messages（可能任务失败了）')
        return 1

    print()
    print('=== 元信息 vs 真实内容 ===')
    print()
    a = analyze_messages(messages)
    print('  消息总数: %d' % len(messages))
    print('  工具结果字符: %d' % a['total_chars'])
    print('    · 元信息:  %6d 字符 ≈ %5d token（%.1f%%）'
          % (a['meta_chars'], est_tok(a['meta_chars']), a['meta_pct']))
    print('    · 真实内容: %6d 字符 ≈ %5d token'
          % (a['real_chars'], est_tok(a['real_chars'])))
    print()
    print('  ★ 如果元信息占比高，那就是可减的税')

    # 列出所有元信息行（去重）
    print()
    print('=== 实际出现的元信息行（去重）===')
    seen = set()
    for m in messages:
        if m.get('role') != 'tool':
            continue
        for line in str(m.get('content') or '').split('\n'):
            s = line.strip()
            if s and is_meta(line) and s not in seen:
                seen.add(s)
                print('  %s' % s[:100])
    if not seen:
        print('  （没有元信息）')

    print()
    print('=' * 74)
    print('  结论')
    print('=' * 74)
    print()
    if a['meta_pct'] > 10:
        print('  ★ 元信息占 %.1f%%，**值得减**' % a['meta_pct'])
        print('    目标：小文件不显示、截断时只留一行')
    elif a['meta_pct'] > 3:
        print('  元信息占 %.1f%%，**中等** —— 可减但不急' % a['meta_pct'])
    else:
        print('  元信息占 %.1f%%，**很小** —— 不是主要税源'
              % a['meta_pct'])
    return 0


if __name__ == '__main__':
    sys.exit(main())
