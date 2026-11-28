# -*- coding: utf-8 -*-
"""裁判判别力检查 —— 空实现必须全红，否则裁判无效

四家一致说的最要命那条：
  现在只验证了"裁判能加载"，没验证"裁判能区分对错"
  → 空实现跑一遍，如果还绿，说明断言是恒真的/写反的，裁判不可信
"""
import sys, io, os, ast, json, subprocess, shutil
from orch_env import build_env
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

from orch_env import PY




def _count_assertions(test_path):
    """数测试文件里真正在断言的语句。
    空实现下会抛异常导致"全红"，但那份红可能是 error 而不是 failure
    —— 只有真的 assert 才能区分"算错了"和"没实现"。
    """
    src = io.open(test_path, encoding='utf-8').read()
    tree = ast.parse(src)
    n = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            n += 1
        if isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, 'attr', None) or getattr(fn, 'id', None) or ''
            if name.startswith('assert') or name in ('fail', 'raises'):
                n += 1
        if isinstance(node, ast.With):
            for item in node.items:
                ctx = item.context_expr
                if isinstance(ctx, ast.Call):
                    fn = ctx.func
                    nm = getattr(fn, 'attr', None) or getattr(fn, 'id', None) or ''
                    if nm in ('raises', 'assertRaises'):
                        n += 1
    return n


def _imported_names(test_path, impl_module):
    """从测试文件里找出 `from <impl_module> import a, b` 的名字"""
    src = io.open(test_path, encoding='utf-8').read()
    tree = ast.parse(src)
    names = []
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.module:
            # 支持相对导入与全路径：
            #   from .utils import ...      → module == '.utils'
            #   from .utils import ...  且 impl_module == 'project.utils'
            # 比较规则：先比全等，再比最后一段
            _mod = n.module.lstrip('.')
            _impl = impl_module.lstrip('.')
            if _mod == _impl or _mod.split('.')[-1] == _impl.split('.')[-1]:
                names.extend(a.name for a in n.names)
    return names


def _run_tests(test_module, cwd):
    """返回 (全过?, 总数, 断言失败数, 错误数, 跳过数, 输出)

    failure 和 error 必须分开数：
      failure = 断言不成立 → 代码行为不对（这才是判别力证据）
      error   = 跑不起来     → 没实现、导入失败、崩溃
    空实现下全是 error，那证明不了任何事。
    """
    import re
    # unittest 要的是点分隔的模块名：project/test_parser -> project.test_parser
    mod_arg = test_module.replace(os.sep, '.').replace('/', '.').replace('\\', '.')
    if mod_arg.endswith('.py'):
        mod_arg = mod_arg[:-3]
    p = subprocess.run([PY, '-m', 'unittest', mod_arg, '-v'],
                       capture_output=True, cwd=cwd, timeout=180, env=build_env())
    out = ((p.stdout or b'') + (p.stderr or b'')).decode('utf-8', errors='replace')
    total = nfail = nerr = nskip = 0
    for line in out.split('\n'):
        t = line.strip()
        if t.startswith('Ran ') and ' test' in t:
            try:
                total = int(t.split()[1])
            except Exception:
                pass
        # 汇总行可能是 "FAILED (...)" 也可能是 "OK (skipped=2)"
        # 两者都要解析，否则 nskip 永远是 0
        if t.startswith('FAILED') or t.startswith('OK'):
            for pat, key in ((r'failures=(\d+)', 'f'), (r'errors=(\d+)', 'e'),
                             (r'skipped=(\d+)', 's')):
                m = re.search(pat, t)
                if m:
                    if key == 'f': nfail = int(m.group(1))
                    elif key == 'e': nerr = int(m.group(1))
                    else: nskip = int(m.group(1))
    return (p.returncode == 0), total, nfail, nerr, nskip, out


def check_discrimination(test_module, cwd, impl_module):
    """核心：把 impl_module 换成空实现，跑测试，必须变红。

    返回 (ok, detail)
      ok=True  说明裁判**有判别力**（空实现下确实失败）
      ok=False 说明裁判**没有判别力**（空实现下还通过）→ 必须拒绝
    """
    # impl_module 可能是 'add' / 'project.utils' / 'project/utils'
    _iname = impl_module if impl_module.endswith('.py') else impl_module + '.py'
    # 2026-11-28 修 bug：原来写的是
    #     _irel = _iname.replace('.', os.sep) if os.sep not in _iname else _iname
    # 它把 **.py 里的那个点也替换了** → 'add.py' 变成 'add\\py'，路径不存在。
    # 后面那段兜底（_ialt）会把文件存在时的情况纠正回来，所以平时看不出来；
    # 但模块名写错、文件不存在时，报错会显示 "WD\\add\\py"，
    # 让人以为路径算错了，其实是模块名写错了。
    # 正确做法：先把 .py 剥掉再换点号。
    if os.sep in _iname or '/' in _iname:
        _irel = _iname                              # 已经是路径了，别动
    else:
        _irel = _iname[:-3].replace('.', os.sep) + '.py'
    impl_path = os.path.join(cwd, _irel)
    if not os.path.exists(impl_path):
        _ialt = _iname.replace('.py', '').replace('.', os.sep) + '.py'
        _ip2 = os.path.join(cwd, _ialt)
        if os.path.exists(_ip2):
            impl_path = _ip2

    _tname = test_module if test_module.endswith('.py') else test_module + '.py'
    # 同上修法（2026-11-28）：先剥 .py 再换点号
    if os.sep in _tname or '/' in _tname:
        pass                                        # 已经是路径，别动
    else:
        _tname = _tname[:-3].replace('.', os.sep) + '.py'
    test_path = os.path.join(cwd, _tname)
    if not os.path.exists(test_path):
        _alt = test_module.replace('.py', '').replace('.', os.sep) + '.py'
        _p2 = os.path.join(cwd, _alt)
        if os.path.exists(_p2):
            test_path = _p2

    if not os.path.exists(test_path):
        return False, '测试文件不存在: %s' % test_path

    names = _imported_names(test_path, impl_module)
    if not names:
        return False, '测试里没有 `from %s import ...`，无法做空实现检查' % impl_module

    # 先验：必须有真正的断言。
    # 否则空实现下抛异常也会"全红"，但那全是 error 不是 failure，说明不了判别力。
    n_assert = _count_assertions(test_path)
    if n_assert == 0:
        return False, ('测试里没有任何断言语句（0 个 assert/assertEqual/assertRaises）'
                       '\n→ 空实现下它会因为抛异常而"全红"，但那是 error 不是 failure'
                       '\n→ 无法证明它能区分对错')

    # 备份原实现（可能不存在——那就没有"原实现"可恢复，但空实现检查仍可做）
    backup = None
    if os.path.exists(impl_path):
        backup = impl_path + '.discbak'
        shutil.copy2(impl_path, backup)

    # 生成空实现：所有名字都是 raise NotImplementedError
    stub = ['# 空实现（判别力检查用）']
    for nm in names:
        stub.append('def %s(*a, **k):' % nm)
        stub.append('    raise NotImplementedError("%s 是空实现")' % nm)
    io.open(impl_path, 'w', encoding='utf-8').write('\n'.join(stub) + '\n')

    try:
        ok, total, nfail, nerr, nskip, out = _run_tests(test_module, cwd)
    finally:
        # 恢复
        if backup:
            shutil.move(backup, impl_path)
        else:
            if os.path.exists(impl_path):
                os.remove(impl_path)

    if total == 0:
        return False, '空实现下收集到 0 个用例（裁判本身有问题）\n' + out[-800:]

    # 全被跳过 → 等于没测（Astra 指出：nskip 之前永远是 0）
    if total > 0 and nskip == total:
        return False, ('空实现下 %d 个用例**全部被跳过**（共 %d），等于没测'
                       % (nskip, total))

    if ok:
        # 全绿 = 断言没能区分"实现"和"空实现" = 裁判无效
        return False, ('空实现下测试**仍然全部通过**（Ran %d，0 失败）'
                       '\n→ 说明断言无法区分对错（可能恒真 / 书写反了）'
                       '\n→ 这个裁判不可信' % total) + '\n' + out[-800:]

    # 空实现阶段：只要不是"全绿"就算过（红是因为跑不起来，正常）
    stub_result = '空实现 Ran %d：failure %d / error %d' % (total, nfail, nerr)

    # ---- 第二轮：哑实现（能跑但结果错）→ 必须有 failure ----
    # 这才是四家说的"能分辨对错"的证据：断言必须真的不成立
    if os.path.exists(impl_path):
        shutil.copy2(impl_path, impl_path + '.discbak2')
    # 哑实现：能调用、不抛异常，但结果肯定不对。
    # 关键是要能当"类"用（Ledger().balance() 不能崩），所以给一个"万能对象"：
    #   任何属性访问都返回一个返回 0 的函数；自己也能被调用；能迭代、能算长度。
    # 按 Opus 的改法：不能返回 0（assertEqual(x, 0) / assertFalse(x) 会通过）
    # 用 _Dummy 对象：比较恒 False、布尔恒 False、int 是怪值、迭代空、len 0
    dumb = [
        '# 哑实现（判别力检查用：能跑但结果错）',
        'class _Dumb:',
        '    def __getattr__(self, name):',
        '        def _f(*a, **k):',
        '            return _Dumb()',
        '        return _f',
        '    def __call__(self, *a, **k):',
        '        return _Dumb()',
        '    def __eq__(self, other):',
        '        return False',
        '    def __ne__(self, other):',
        '        return True',
        '    def __bool__(self):',
        '        return False',
        '    def __int__(self):',
        '        return -999999',
        '    def __float__(self):',
        '        return -999999.0',
        '    def __str__(self):',
        '        return ""',
        '    def __iter__(self):',
        '        return iter([])',
        '    def __len__(self):',
        '        return 0',
        '    def __hash__(self):',
        '        return id(self)',
        '    def __add__(self, o):',
        '        return _Dumb()',
        '    __radd__ = __add__',
        '',
    ]
    for nm in names:
        dumb.append('def %s(*a, **k):' % nm)
        dumb.append('    return _Dumb()')
    # 如果是类名，也要能实例化
    io.open(impl_path, 'w', encoding='utf-8').write('\n'.join(dumb) + '\n')
    try:
        ok2, total2, nfail2, nerr2, nskip2, out2 = _run_tests(test_module, cwd)
    finally:
        if os.path.exists(impl_path + '.discbak2'):
            shutil.move(impl_path + '.discbak2', impl_path)
        elif os.path.exists(impl_path):
            os.remove(impl_path)

    dumb_result = '哑实现 Ran %d：failure %d / error %d' % (total2, nfail2, nerr2)

    if ok2:
        return False, ('哑实现（能跑但结果全错）下测试**仍然通过**'
                       '\n→ 断言没有真正检查行为，无法区分对错'
                       '\n%s\n%s' % (stub_result, dumb_result)) + '\n' + out2[-800:]

    # 多文件项目里，只替换一个模块时其他测试仍可能通过 —— 这是正常的
    # 判据：
    #   有 failure  → 强证据（断言真的分辨出错了）
    #   0 failure 但 >0 error → **弱证据**（测试确实受影响了，只是表现为崩）
    #   0 failure 且 0 error  → 无证据（这个模块被替换了测试全过，说明没测到它）
    if nfail2 == 0 and nerr2 == 0:
        return False, ('哑实现下 %d 个用例**全过**（0 failure / 0 error）'
                       '\n→ 说明测试没有真正检查这个模块的行为'
                       '\n%s\n%s' % (total2, stub_result, dumb_result)) + '\n' + out2[-800:]

    if nfail2 == 0 and nerr2 > 0:
        # 弱证据：放行但标注
        return True, ('哑实现下 Ran %d：failure 0 / error %d（**弱证据**）'
                      '\n→ 测试确实受影响了（崩了 %d 个），但没有断言层面的 failure'
                      '\n→ 多文件项目里只替换一个模块时，这是可以接受的'
                      % (total2, nerr2, nerr2))

    return True, ('空实现 Ran %d（红）\n哑实现 Ran %d：**failure %d** / error %d / skip %d'
                  '\n→ 有 %d 个断言真正失败 → 裁判能区分对错（断言语句共 %d 处）'
                  % (total, total2, nfail2, nerr2, nskip2, nfail2, n_assert))


def main():
    if len(sys.argv) < 4:
        print('用法: python judge_discrimination.py <test_module> <cwd> <impl_module>')
        print('例如: ... test_parse_hard lab add')
        return 2
    test_module, cwd, impl_module = sys.argv[1], sys.argv[2], sys.argv[3]
    ok, detail = check_discrimination(test_module, cwd, impl_module)
    print(('✓ 裁判有判别力' if ok else '× 裁判不可信'))
    print(detail)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
