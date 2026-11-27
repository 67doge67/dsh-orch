# -*- coding: utf-8 -*-
"""分支覆盖（只用标准库，不装 coverage）

思路（按 Opus 的建议，但改用更稳的做法）：
  ① 用 ast 分析被测文件，找出每个条件语句的两条分支
     - If:      body[0] 和 orelse[0]
     - While:   body[0] 和（条件不成立时的出口，用语句结束近似）
     - For:     body[0] 和 orelse[0]
     - Try:     body[0] / handlers[0] / orelse[0] / finalbody[0]
     - BoolOp:  短路的两边
  ② 用 trace 跑测试，收集**执行过的行**
  ③ 某条分支的入口行没被执行 → 该分支未覆盖

注意：这是**近似**实现。它回答的是"这条分支的代码有没有跑过"，
不回答"这条分支跑的时候条件是不是真的那个值"（那需要真正的分支覆盖工具）。
但对"只测了 if 没测 else"这类问题足够。

用法：
  python check_branch.py <impl_module> <test_module> <cwd>
"""
import sys, io, os, ast, json, subprocess
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

try:
    import orch_config as _cfg
    PY = _cfg.PYTHON
except Exception:
    import sys as _sys
    PY = _sys.executable


def _env():
    e = os.environ.copy()
    e['PYTHONIOENCODING'] = 'utf-8'
    e['PYTHONUTF8'] = '1'
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        e.pop(k, None)
    return e


def find_branches(src_path):
    """用 ast 找出所有分支入口行。

    返回 list of dict: {kind, line, label}
    """
    src = io.open(src_path, encoding='utf-8').read()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []

    out = []

    def _first_line(body):
        for st in body:
            if hasattr(st, 'lineno'):
                return st.lineno
            # ast.Pass / ast.Expr 都有 lineno；如果是别的，递归找
            for sub in ast.iter_child_nodes(st):
                if hasattr(sub, 'lineno'):
                    return sub.lineno
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            L = _first_line(node.body)
            if L:
                out.append({'kind': 'if-true', 'line': L,
                            'label': 'if 成立的分支（行 %d）' % L})
            L2 = _first_line(node.orelse)
            if L2:
                out.append({'kind': 'if-false', 'line': L2,
                            'label': 'else 分支（行 %d）' % L2})
        elif isinstance(node, ast.While):
            L = _first_line(node.body)
            if L:
                out.append({'kind': 'while-body', 'line': L,
                            'label': 'while 循环体（行 %d）' % L})
            L2 = _first_line(node.orelse)
            if L2:
                out.append({'kind': 'while-else', 'line': L2,
                            'label': 'while 的 else（行 %d）' % L2})
        elif isinstance(node, ast.For):
            L = _first_line(node.body)
            if L:
                out.append({'kind': 'for-body', 'line': L,
                            'label': 'for 循环体（行 %d）' % L})
            L2 = _first_line(node.orelse)
            if L2:
                out.append({'kind': 'for-else', 'line': L2,
                            'label': 'for 的 else（行 %d）' % L2})
        elif isinstance(node, ast.Try):
            L = _first_line(node.body)
            if L:
                out.append({'kind': 'try-body', 'line': L,
                            'label': 'try 主体（行 %d）' % L})
            for h in node.handlers:
                L2 = _first_line(h.body)
                if L2:
                    out.append({'kind': 'except', 'line': L2,
                                'label': 'except 分支（行 %d）' % L2})
            L3 = _first_line(node.orelse)
            if L3:
                out.append({'kind': 'try-else', 'line': L3,
                            'label': 'try 的 else（行 %d）' % L3})
    return out


RUNNER = r'''
import sys, os, io, json, trace, unittest

cwd, impl_mod, test_mod = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, cwd)
os.chdir(cwd)

_impl = impl_mod[:-3] if impl_mod.endswith('.py') else impl_mod
_impl = _impl.replace(os.sep, '.').replace('/', '.')
impl_path = os.path.join(cwd, _impl.replace('.', os.sep) + '.py')

def _run():
    loader = unittest.TestLoader()
    mod = test_mod[:-3] if test_mod.endswith('.py') else test_mod
    mod = mod.replace(os.sep, '.').replace('/', '.')
    suite = loader.loadTestsFromName(mod)
    unittest.TextTestRunner(verbosity=0, stream=io.StringIO()).run(suite)

tracer = trace.Trace(count=1, trace=0)
tracer.runfunc(_run)
executed = set()
for (fname, lineno), cnt in tracer.results().counts.items():
    if os.path.abspath(fname) == os.path.abspath(impl_path):
        executed.add(lineno)
print(json.dumps({'executed': sorted(executed)}))
'''


def check_branch(impl_module, test_module, cwd, min_ratio=0.80):
    """返回 (ok, detail, stats)

    为什么阈值是 80% 不是 100%：
      有些分支在正常输入下确实不可达（比如 `if not matched:` 里
      matched 在循环里必被设），那是代码冗余，不是测试漏测。
      行覆盖用的 95%，分支因为分母小（通常只有几条），
      同样一个不可达分支占比会更高，所以放宽到 80%。
    """
    name = impl_module if impl_module.endswith('.py') else impl_module + '.py'
    rel = name.replace('.', os.sep) if os.sep not in name else name
    impl_path = os.path.join(cwd, rel)
    if not os.path.exists(impl_path):
        alt = name.replace('.py', '').replace('.', os.sep) + '.py'
        p2 = os.path.join(cwd, alt)
        if os.path.exists(p2):
            impl_path = p2
        else:
            return False, 'IMPL_MISSING 找不到被测文件: %s' % impl_path, {}

    branches = find_branches(impl_path)
    if not branches:
        return True, 'SKIP 被测文件里没有条件分支（无需分支覆盖检查）', {
            'total': 0, 'covered': 0}

    # 跑测试收集执行行
    runner = os.path.join(cwd, '_br_runner.py')
    io.open(runner, 'w', encoding='utf-8').write(RUNNER)
    try:
        e = _env()
        e['ORCH_DIR'] = os.path.dirname(os.path.abspath(__file__))
        p = subprocess.run([PY, runner, cwd, impl_module, test_module],
                           capture_output=True, timeout=180, env=e)
    finally:
        try:
            os.remove(runner)
        except Exception:
            pass

    out = (p.stdout or b'').decode('utf-8', errors='replace').strip()
    err = (p.stderr or b'').decode('utf-8', errors='replace').strip()
    if not out:
        return False, 'BR_ERR 分支覆盖脚本无输出: %s' % (err[-400:] or '(空)'), {}
    try:
        executed = set(json.loads(out.split('\n')[-1]).get('executed') or [])
    except Exception:
        return False, 'BR_ERR 输出不是 JSON: %s' % out[-300:], {}

    covered = [b for b in branches if b['line'] in executed]
    missing = [b for b in branches if b['line'] not in executed]
    stats = {'total': len(branches), 'covered': len(covered),
             'missing': missing}

    ratio = len(covered) / float(len(branches)) if branches else 1.0
    if ratio >= min_ratio:
        tail = ''
        if missing:
            tail = '；未覆盖：' + ', '.join('行%d' % b['line'] for b in missing[:5])
        return True, ('分支覆盖 %d/%d = %.0f%%（阈值 %.0f%%）%s'
                      % (len(covered), len(branches), ratio * 100,
                         min_ratio * 100, tail)), stats

    lines = ['  ' + b['label'] for b in missing[:8]]
    return False, ('分支覆盖 %d/%d = %.0f%%（低于阈值 %.0f%%，%d 条没跑到）：\n%s'
                   % (len(covered), len(branches), ratio * 100, min_ratio * 100,
                      len(missing), '\n'.join(lines))), stats


def main():
    if len(sys.argv) < 4:
        print('用法: python check_branch.py <impl_module> <test_module> <cwd>')
        return 2
    ok, detail, stats = check_branch(sys.argv[1], sys.argv[2], sys.argv[3])
    print(('OK 分支覆盖合格' if ok else 'FAIL 分支覆盖不足'))
    print(detail)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
