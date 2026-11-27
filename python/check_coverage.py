# -*- coding: utf-8 -*-
"""行覆盖率检查（用标准库 trace，不需要装 coverage）

用途：找出"测试根本没执行到"的代码行 —— 这就是覆盖不足。
四家指出的：judge_subtle 只能报"某个错误变体没被杀死"，
            但分不清是"断言太软"还是"这段代码根本没测"。
            覆盖率能直接回答后者。

用法：
  python check_coverage.py <impl_module> <test_module> <cwd> [--min 0.9]

判定：
  正确实现的全绿前提下，被测文件里"可执行但没被执行"的行 > 0
  → 报出具体行号，供人判断哪些是漏测的关键行为
"""
import sys, io, os, re, json, subprocess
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


# 在子进程里跑：用 trace 记录被测模块执行了哪些行，输出 JSON
RUNNER = r'''
import sys, os, io, json, trace, unittest

cwd, impl_mod, test_mod, impl_path = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
sys.path.insert(0, cwd)
os.chdir(cwd)

# impl_path 由调用方传入（支持 project.utils 这种点形式）

def _run():
    loader = unittest.TestLoader()
    _m = test_mod[:-3] if test_mod.endswith('.py') else test_mod
    _m = _m.replace(os.sep, '.').replace('/', '.').replace('\\', '.')
    suite = loader.loadTestsFromName(_m)
    unittest.TextTestRunner(verbosity=0, stream=io.StringIO()).run(suite)

tracer = trace.Trace(count=1, trace=0)
tracer.runfunc(_run)
results = tracer.results()

# 收集被测文件被判定的行
executed = set()
counts = results.counts
for (fname, lineno), cnt in counts.items():
    if os.path.abspath(fname) == os.path.abspath(impl_path):
        executed.add(lineno)

# 用 dis 取真实可执行行（Astra/Opus 都指出：文本筛会把 docstring/else:/try: 算进去）
_orch_dir = os.environ.get('ORCH_DIR') or os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _orch_dir)
import exec_lines
_cand_set, _cand_msg = exec_lines.executable_lines(impl_path)
candidates = sorted(_cand_set)
src = io.open(impl_path, encoding='utf-8').read()
lines = src.split('\n')

missing = [n for n in candidates if n not in executed]
print(json.dumps({
    'impl': impl_path,
    'executed': sorted(executed),
    'candidates': candidates,
    'missing': missing,
    'missing_src': {n: lines[n-1].rstrip() for n in missing},
}, ensure_ascii=False))
'''


def check_coverage(impl_module, test_module, cwd, min_ratio=0.95):
    """返回 (ok, detail)

    ok=True 表示被测文件的可执行行覆盖率 >= min_ratio。
    注意：这只说明"每行都跑过"，不说明"每行都断言过"。

    为什么不是 100%：有些兜底分支在正常输入下确实不可达
    （比如 `if not matched:` 后面那句，因为 matched 在循环里必被设）。
    那是代码冗余，不是测试漏测。
    """
    # impl_module 可能是 add / project.utils / project/utils
    _iname = impl_module if impl_module.endswith('.py') else impl_module + '.py'
    _irel = _iname.replace('.', os.sep) if os.sep not in _iname else _iname
    impl_path = os.path.join(cwd, _irel)
    if not os.path.exists(impl_path):
        _ialt = _iname.replace('.py', '').replace('.', os.sep) + '.py'
        _ip2 = os.path.join(cwd, _ialt)
        if os.path.exists(_ip2):
            impl_path = _ip2
        else:
            return False, '被测文件不存在: %s（也试过 %s）' % (impl_path, _ip2)

    runner_path = os.path.join(cwd, '_cov_runner.py')
    io.open(runner_path, 'w', encoding='utf-8').write(RUNNER)
    try:
        _e = _env()
        _e['ORCH_DIR'] = os.path.dirname(os.path.abspath(__file__))
        p = subprocess.run([PY, runner_path, cwd, impl_module, test_module, impl_path],
                           capture_output=True, timeout=180, env=_e)
    finally:
        try:
            os.remove(runner_path)
        except Exception:
            pass

    out = (p.stdout or b'').decode('utf-8', errors='replace').strip()
    err = (p.stderr or b'').decode('utf-8', errors='replace').strip()
    if not out:
        return False, 'COV_ERR 覆盖率脚本无输出: %s' % (err[-400:] or '(空)')
    try:
        data = json.loads(out.split('\n')[-1])
    except Exception:
        return False, 'COV_ERR 输出不是 JSON: %s' % out[-400:]

    missing = data.get('missing') or []
    total = len(data.get('candidates') or [])
    if total == 0:
        return False, 'COV_ERR 找不到可执行行'
    covered = total - len(missing)
    ratio = covered / total
    if ratio >= min_ratio:
        return True, ('覆盖 %d/%d = %.1f%%（阈值 %.0f%%）%s'
                      % (covered, total, ratio * 100, min_ratio * 100,
                         ('；未覆盖行：' + ', '.join('L%d' % n for n in missing[:5]))
                         if missing else ''))

    lines_desc = []
    for n in missing[:8]:
        src = (data.get('missing_src') or {}).get(str(n)) or (data.get('missing_src') or {}).get(n, '')
        lines_desc.append('  L%d: %s' % (n, src))
    return False, ('覆盖 %d/%d = %.1f%%（低于阈值 %.0f%%）：\n%s'
                   % (covered, total, ratio * 100, min_ratio * 100,
                      '\n'.join(lines_desc)))


def main():
    if len(sys.argv) < 4:
        print('用法: python check_coverage.py <impl_module> <test_module> <cwd>')
        return 2
    ok, detail = check_coverage(sys.argv[1], sys.argv[2], sys.argv[3])
    print(('+ 覆盖完整' if ok else '- 覆盖不足'))
    print(detail)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
