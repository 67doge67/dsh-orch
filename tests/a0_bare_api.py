# -*- coding: utf-8 -*-
"""a0_bare_api.py —— A0 组：裸 API（无工具、无循环、无框架）

★ 这是 Astra 说的「测模型基本解题能力」的对照基线：
  「A0：裸 API + 任务 + 文件内容 → 输出 patch 或完整修改后的文件
   外部程序负责应用 patch 和运行测试」

★ 关键设计：
  · **不给工具**（模型不能读文件、不能跑命令）
  · **不给循环**（一次调用，输出就是最终答案）
  · **文件内容直接塞进 prompt**
  · 让模型输出**完整文件内容**（比 patch 好解析，不用实现 diff 应用）

★ 和 B 组的区别：
  · A0：一次调用，模型看到全部文件 → 输出新文件 → 我写回去 → 跑验收
  · B（orch_agent）：多轮，模型自己 read_file / write_file / run_cmd

★ 这个基线回答一个问题：
  「如果模型只靠一次阅读就能做对，那框架就是多余的；
   如果 A0 做不到而 B 做到了，那框架在帮忙；
   如果 A0 做到了而 B 要很多轮，那框架在拖后腿。」

用法：
    python a0_bare_api.py --dry
    python a0_bare_api.py --task T1
    python a0_bare_api.py --all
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
TASKS_PY = os.path.join(HERE, 'framework_tax_tasks.py')
LLM = os.path.join(os.path.expanduser('~'), '.dsh', 'tools', 'llm_chat.py')


def est_tok(n):
    return int(n / 3)


def build_prompt(task_text, files):
    """构造 A0 的 prompt：任务 + 全部文件内容 + 输出格式要求。

    ★ 关键：不给任何「你是执行者」的角色包装 —— 这是 A0 的定义
      （Astra：「A1 最小执行器…没有自定义系统提示词」；
        A0 更极端，连执行器都没有）
    """
    parts = [task_text, '', '=' * 60, '当前文件内容：', '=' * 60]
    for name, content in sorted(files.items()):
        parts.append('')
        parts.append('--- 文件：%s ---' % name)
        parts.append(content.rstrip('\n'))
        parts.append('--- 文件结束 ---')
    parts.append('')
    parts.append('=' * 60)
    parts.append('输出要求（严格遵守）：')
    parts.append('=' * 60)
    parts.append('只输出**修改后的完整文件内容**，每个文件用下面的格式：')
    parts.append('')
    parts.append('###FILE: 文件名')
    parts.append('（文件的完整新内容）')
    parts.append('###END')
    parts.append('')
    parts.append('不要输出解释、不要说「这是修改后的代码」、不要用 markdown 代码块。')
    parts.append('只需要改该改的，其他内容原样保留。')
    return '\n'.join(parts)


def parse_output(text):
    """解析模型的输出，返回 {文件名: 内容}。"""
    files = {}
    # 格式：###FILE: name \n ... \n ###END
    for m in re.finditer(r'###FILE:\s*(\S+)\s*\n(.*?)\n###END',
                         text, re.S):
        name = m.group(1).strip()
        content = m.group(2)
        files[name] = content
    return files


def run_a0(tid, model='deepseek:deepseek-chat', dry=False):
    """跑一个任务的 A0 版本。"""
    tmp = tempfile.mkdtemp(prefix='a0-')
    wd = os.path.join(tmp, 'work')

    r = subprocess.run([PY, TASKS_PY, '--make', tid, wd],
                       capture_output=True, timeout=60)
    if r.returncode != 0:
        print('  ★ 造任务失败')
        shutil.rmtree(tmp, ignore_errors=True)
        return None
    info = json.loads(r.stdout.decode('utf-8', 'replace'))

    # 读原始文件
    files = {}
    for f in os.listdir(wd):
        if f.endswith('.py'):
            files[f] = io.open(os.path.join(wd, f),
                               encoding='utf-8').read()

    prompt = build_prompt(info['task'], files)
    print('  任务 %s（%s）' % (tid, info['name']))
    print('  文件: %s' % ', '.join(sorted(files)))
    print('  prompt: %d 字符 ≈ %d token' % (len(prompt), est_tok(len(prompt))))

    if dry:
        print()
        print('  === prompt 预览（前 600 字符）===')
        for line in prompt[:600].split('\n'):
            print('    ' + line[:88])
        shutil.rmtree(tmp, ignore_errors=True)
        return {'dry': True}

    # 调 LLM（一次，无工具）
    print('  调 %s（一次，无工具）...' % model)
    t0 = time.time()
    # ★ 2026-11-29 修：max_tokens 原来是写死的 4000 ——
    #   但 T5 的原文 15,751 字节 ≈ 5,250 token，**输出完整文件也需要这么多**，
    #   于是输出被截在 ###END 之前 → 解析出 0 个文件 → 误判「A0 失败」。
    #   实测：同一任务用 8000 就成功了。这是**我的 bug**，不是模型的。
    #   改成：按 prompt 大小的 2 倍算（输出最多是原文的 2 倍），最少 4000，最多 16000。
    _mt = max(4000, min(16000, len(prompt) * 2 // 3))
    print('    max_tokens=%d（按 prompt %d 字符算）' % (_mt, len(prompt)))
    # ★ 2026-11-29 修（SOL 指出的第 1 个问题）：
    #   「改用 stdin、临时文件或直接请求体，不再把大 prompt 塞进命令行。」
    #
    #   原来用 --ask prompt，prompt 作为**命令行参数**传 ——
    #   超 32,767 字符就 FileNotFoundError: [WinError 206]。
    #   T6 的 prompt 是 418,656 字符，所以 A0 在**模型执行前**就崩了，
    #   那不是「模型能力不够」，是**传输错误**。
    #
    #   对策：用 --stdin（llm_chat.py L285 已支持），prompt 走管道。
    r = subprocess.run(
        [PY, LLM, '--provider', model.split(':')[0],
         '--model', model.split(':')[1] if ':' in model else model,
         '--stdin', '--max-tokens', str(_mt)],
        input=prompt.encode('utf-8'),
        capture_output=True, timeout=300,
        env={**{k: v for k, v in os.environ.items()
                if k not in ('HTTP_PROXY', 'HTTPS_PROXY',
                             'http_proxy', 'https_proxy')},
             'PYTHONIOENCODING': 'utf-8'})
    dt = time.time() - t0
    out = (r.stdout or b'').decode('utf-8', 'replace')
    err = (r.stderr or b'').decode('utf-8', 'replace')

    if r.returncode != 0:
        print('  ★ LLM 调用失败: %s' % err[:200])
        shutil.rmtree(tmp, ignore_errors=True)
        return {'error': err[:300], 'seconds': dt}

    # 解析
    got = parse_output(out)
    print('  耗时 %.1f 秒，输出 %d 字符，解析出 %d 个文件'
          % (dt, len(out), len(got)))

    if not got:
        print('  ★ 解析失败 —— 模型没按格式输出')
        print('  === 输出前 400 字符 ===')
        for line in out[:400].split('\n'):
            print('    ' + line[:88])
        shutil.rmtree(tmp, ignore_errors=True)
        return {'parse_fail': True, 'seconds': dt, 'raw': out[:500]}

    # 写回去
    for name, content in got.items():
        # 安全：只允许原文件集合里的文件
        if name not in files:
            print('  ⚠ 模型输出了不存在的文件 %r，忽略' % name)
            continue
        p = os.path.join(wd, name)
        io.open(p, 'w', encoding='utf-8', newline='\n').write(content)
        print('    写回 %s（%d 字符）' % (name, len(content)))

    # 跑验收
    r = subprocess.run([PY, info['check'], wd],
                       capture_output=True, timeout=60)
    ok = (r.returncode == 0)
    cout = (r.stdout or b'').decode('utf-8', 'replace')
    print('  验收: %s' % ('verified_pass ✓' if ok else 'FAIL'))
    if not ok:
        for line in cout.split('\n')[:3]:
            if line.strip():
                print('    ' + line.strip()[:80])

    shutil.rmtree(tmp, ignore_errors=True)
    return {
        'ok': ok, 'seconds': dt,
        'prompt_chars': len(prompt),
        'out_chars': len(out),
        'files_parsed': len(got),
        'fail_detail': cout[:300] if not ok else '',
    }


def main():
    dry = '--dry' in sys.argv
    if '--all' in sys.argv:
        tids = ['T1', 'T2', 'T3', 'T4', 'T5']
    elif '--task' in sys.argv:
        i = sys.argv.index('--task')
        tids = [sys.argv[i + 1]]
    else:
        print('用法：--dry / --task T1 / --all')
        return 0

    print('=' * 74)
    print('  A0 组：裸 API（无工具、无循环、无框架）')
    print('=' * 74)
    print()

    results = {}
    for tid in tids:
        print('─' * 74)
        r = run_a0(tid, dry=dry)
        results[tid] = r
        print()

    if dry:
        return 0

    # 汇总
    print('=' * 74)
    print('  A0 汇总')
    print('=' * 74)
    print()
    print('  %-4s %-8s %-8s %-10s %s'
          % ('任务', '结果', '耗时', 'prompt', '输出'))
    print('  ' + '-' * 66)
    passed = 0
    total = 0
    for tid in tids:
        r = results.get(tid) or {}
        if r.get('error'):
            mark = '★ 调用失败'
        elif r.get('parse_fail'):
            mark = '★ 解析失败'
        elif r.get('ok'):
            mark = '✓ pass'
            passed += 1
        else:
            mark = '✗ fail'
        total += 1
        print('  %-4s %-8s %-8s %-10s %s'
              % (tid, mark,
                 '%.1fs' % r.get('seconds', 0),
                 '%d 字' % r.get('prompt_chars', 0),
                 '%d 字' % r.get('out_chars', 0)))
    print('  ' + '-' * 66)
    print('  通过率: %d/%d' % (passed, total))
    print()
    print('  ★ 这个数字就是「模型只靠一次阅读能不能做对」的基线。')
    print('    如果 A0 全过而 B（orch_agent）也要很多轮 → 框架在拖后腿。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
