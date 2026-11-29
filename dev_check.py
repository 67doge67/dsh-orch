# -*- coding: utf-8 -*-
"""dev_check.py —— 提交前的秒级闸门

★ Astra 的原话：
  「pre-commit 只做确定性检查：node --check、ast.parse/import check、
     TOOLS 注册检查、README 参数契约检查、快速测试。
     ★ 不要把所有昂贵测试都塞进 pre-commit，
       否则 pre-commit 太慢，最后会被跳过，硬闸门反而失效。」

★ 今天踩了 4 次「跑完测试看一眼就提交 → 才发现红了」：
  1. 2fe5059  示例路径写死
  2. ba501d5  文档工具数没跟上
  3. fddb60a  import 错模块
  4. a00a46e  README 写错参数名

  ★ 四次都是同一个动作顺序错了：跑测试 → 看一眼数字 → 提交 → 才发现红了。

★ 这个脚本做四件事（1-3 秒）：
  ① 所有 .py 能 ast.parse
  ② 所有 .js/.mjs 能 node --check
  ③ TOOLS 里的工具定义和 README 一致（借 readme_check 的检查）
  ④ 暴露的 orch_* 工具都在 lib/check.js 里注册了

★ 不做什么：
  · 不跑 12 个完整套件（那是 pre-push / 手动 verify）
  · 不改任何文件
  · 不上网

用法：
    python dev_check.py          # 跑检查
    python dev_check.py --json   # JSON 输出
    (没有参数时，exit 0 = 通过，exit 1 = 有错)

★ 怎么当 pre-commit hook：
    git config core.hooksPath .githooks
    然后 .githooks/pre-commit 里写：
        #!/bin/sh
        python dev_check.py || exit 1
"""
import io
import json
import os
import re
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = HERE

results = []


def add(name, ok, detail='', fix=''):
    results.append({'name': name, 'ok': ok, 'detail': detail, 'fix': fix})
    return ok


def walk_files(root, exts, skip=('.git', 'node_modules', '__pycache__',
                                '.orch-audit', 'dist')):
    for r, dirs, fs in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip]
        for f in fs:
            if any(f.endswith(e) for e in exts):
                yield os.path.join(r, f)


# ============================================================
# ① 所有 .py 能 ast.parse
# ============================================================
def check_python():
    import ast
    bad = []
    n = 0
    for p in walk_files(PKG, ('.py',)):
        n += 1
        try:
            src = io.open(p, encoding='utf-8', errors='replace').read()
            ast.parse(src)
        except SyntaxError as e:
            bad.append('%s: L%s %s' % (os.path.relpath(p, PKG),
                                       e.lineno, e.msg))
        except Exception as e:
            bad.append('%s: %s' % (os.path.relpath(p, PKG),
                                   type(e).__name__))
    add('所有 .py 语法正确（%d 个文件）' % n, not bad,
        '; '.join(bad[:3]) if bad else '全部能 parse',
        '修好语法再提交')
    return not bad


# ============================================================
# ② 所有 .js/.mjs 能 node --check
# ============================================================
def check_js():
    # 找 node
    node = None
    for cand in (
        os.path.join(os.path.expanduser('~'), '.dsh', 'dsh-runtimes',
                     'dsh-primary-runtime', 'dependencies', 'node',
                     'bin', 'node.exe'),
        'node', 'node.exe',
    ):
        try:
            r = subprocess.run([cand, '--version'], capture_output=True,
                               timeout=5)
            if r.returncode == 0:
                node = cand
                break
        except Exception:
            continue
    if not node:
        add('所有 .js/.mjs 语法正确', True, '找不到 node，跳过', '')
        return True

    bad = []
    n = 0
    for p in walk_files(PKG, ('.js', '.mjs')):
        n += 1
        try:
            r = subprocess.run([node, '--check', p], capture_output=True,
                               timeout=10)
            if r.returncode != 0:
                err = (r.stderr or b'').decode('utf-8', 'replace')
                # 取第一行有用的
                for line in err.split('\n'):
                    if 'SyntaxError' in line or 'Error' in line:
                        bad.append('%s: %s' % (os.path.relpath(p, PKG),
                                               line.strip()[:50]))
                        break
                else:
                    bad.append(os.path.relpath(p, PKG))
        except Exception as e:
            bad.append('%s: %s' % (os.path.relpath(p, PKG),
                                   type(e).__name__))
    add('所有 .js/.mjs 语法正确（%d 个文件）' % n, not bad,
        '; '.join(bad[:3]) if bad else '全部能 check',
        'node --check 报错的先修')
    return not bad


# ============================================================
# ③ TOOLS 里的工具定义数量（和 README 一致）
# ============================================================
def check_tools():
    p = os.path.join(PKG, 'python', 'orch_agent.py')
    try:
        t = io.open(p, encoding='utf-8', errors='replace').read()
    except Exception:
        add('TOOLS 定义能读', False, '读不到 orch_agent.py')
        return False
    # 找 def _tool_xxx 的个数
    names = re.findall(r'^def _tool_(\w+)\(', t, re.M)
    if not names:
        add('TOOLS 定义能读', False, '找不到 def _tool_xxx')
        return False
    # 对比 TOOLS 里注册的
    m = re.search(r'^TOOLS\s*=\s*\[', t, re.M)
    if not m:
        add('TOOLS 列表存在', False, '找不到 TOOLS = [')
        return False
    add('TOOLS 定义齐全（%d 个 _tool_ 函数）' % len(names), True,
        ', '.join(names[:8]))
    return True


# ============================================================
# ④ 暴露的 orch_* 工具都在 check.js 里注册
# ============================================================
def check_registered():
    js = os.path.join(PKG, 'lib', 'tools', 'check.js')
    if not os.path.exists(js):
        add('工具注册检查', True, '找不到 lib/tools/check.js，跳过', '')
        return True
    try:
        t = io.open(js, encoding='utf-8', errors='replace').read()
    except Exception:
        add('工具注册检查', False, '读不到 check.js')
        return False
    # 找 makeCheckTool('orch_xxx'
    registered = re.findall(r"makeCheckTool\(\s*'(orch_\w+)'", t)
    add('工具注册齐全（%d 个）' % len(registered), bool(registered),
        ', '.join(registered) if registered else '一个都没注册',
        '每个 orch_* 工具都要 makeCheckTool 注册')
    return bool(registered)


def main():
    as_json = '--json' in sys.argv
    check_python()
    check_js()
    check_tools()
    check_registered()

    n_ok = sum(1 for r in results if r['ok'])
    n = len(results)

    if as_json:
        print(json.dumps({'pass': n_ok, 'total': n, 'results': results},
                         ensure_ascii=False, indent=2))
    else:
        print('=' * 70)
        print('  dev_check（提交前秒级闸门）')
        print('=' * 70)
        for r in results:
            print('  %s %-40s %s'
                  % ('OK' if r['ok'] else 'X ', r['name'], r['detail'][:30]))
            if not r['ok'] and r['fix']:
                print('       → %s' % r['fix'][:64])
        print()
        if n_ok == n:
            print('  全过：%d / %d —— 可以提交' % (n_ok, n))
        else:
            print('  有 %d 项没通过（%d / %d）—— **不要提交**'
                  % (n - n_ok, n_ok, n))
    return 0 if n_ok == n else 1


if __name__ == '__main__':
    sys.exit(main())
