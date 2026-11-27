# -*- coding: utf-8 -*-
"""被测代码可用性检查（Opus 指出的洞）

问题：第一关不 import（避免误判），第二关用空实现/哑实现替换
→ 真正交来的代码只在第三关才第一次 import
→ 如果它有语法错或顶层 import 失败，你看到的是"测试全 error"
   但分不清是"代码坏了"还是"测试坏了"

这个检查在跑测试**之前**单独验一次被测代码：
  ① 能 ast.parse（语法）
  ② 能在子进程里 import 成功（顶层依赖可用）
失败 → 报 IMPL_UNUSABLE，明确区分于测试失败
"""
import sys, io, os, ast, subprocess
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


import hashlib

_IMPORT_CACHE = {}


def _import_check_cached(impl_module, cwd, src_hash):
    """按 (路径, 内容哈希) 缓存 import 结果 —— 同一份代码不重复起子进程"""
    key = (os.path.abspath(os.path.join(cwd, impl_module + '.py')), src_hash)
    if key in _IMPORT_CACHE:
        return _IMPORT_CACHE[key]
    _imp = impl_module[:-3] if impl_module.endswith('.py') else impl_module
    _imp = _imp.replace(os.sep, '.').replace('/', '.').replace('\\', '.')
    code = 'import sys; sys.path.insert(0, %r); import %s; print("OK")' % (
        os.path.abspath(cwd), _imp)
    try:
        p = subprocess.run([PY, '-c', code], capture_output=True, cwd=cwd,
                           timeout=3, env=_env())
    except subprocess.TimeoutExpired:
        r = (False, 'IMPL_IMPORT_TIMEOUT 导入超时（3s）')
        _IMPORT_CACHE[key] = r
        return r
    except Exception as e:
        r = (False, 'IMPL_IMPORT_ERR %s' % e)
        _IMPORT_CACHE[key] = r
        return r
    out = ((p.stdout or b'') + (p.stderr or b'')).decode('utf-8', errors='replace')
    if p.returncode != 0 or 'OK' not in out:
        lines = [l for l in out.strip().split('\n') if l.strip()]
        tail = lines[-1] if lines else out[-300:]
        r = (False, 'IMPL_IMPORT_FAIL 导入失败: %s' % tail[:300])
    else:
        r = (True, 'OK 语法正常、导入成功')
    _IMPORT_CACHE[key] = r
    return r


def check_impl_usable(impl_module, cwd):
    """返回 (ok, detail)

    ok=False 时 detail 会说明是语法错还是 import 失败，
    这样调用方可以报「被测模块不可用」，而不是混进测试失败。
    """
    # impl_module 可能是 'add' / 'project.utils' / 'project/utils'
    name = impl_module if impl_module.endswith('.py') else impl_module + '.py'
    rel = name.replace('.', os.sep) if os.sep not in name else name
    path = os.path.join(cwd, rel)
    if not os.path.exists(path):
        alt = name.replace('.py', '').replace('.', os.sep) + '.py'
        p2 = os.path.join(cwd, alt)
        if os.path.exists(p2):
            path = p2
        else:
            return False, 'IMPL_MISSING 被测代码不存在: %s（也试过 %s）' % (path, p2)

    # ① 语法
    try:
        src = io.open(path, encoding='utf-8').read()
    except Exception as e:
        return False, 'IMPL_UNREADABLE 读不了: %s' % e
    try:
        ast.parse(src)
    except SyntaxError as e:
        return False, 'IMPL_SYNTAX 语法错误 line %s: %s' % (e.lineno, e.msg)
    if not src.strip():
        return False, 'IMPL_EMPTY 被测代码是空文件'

    # ② 真 import（子进程 + 按内容哈希缓存，同一份代码不重复起进程）
    src_hash = hashlib.sha256(src.encode('utf-8')).hexdigest()[:16]
    return _import_check_cached(impl_module, cwd, src_hash)


def main():
    if len(sys.argv) < 3:
        print('用法: python check_impl.py <impl_module> <cwd>')
        return 2
    ok, detail = check_impl_usable(sys.argv[1], sys.argv[2])
    print(('✓ 被测代码可用' if ok else '× 被测代码不可用'))
    print(detail)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
