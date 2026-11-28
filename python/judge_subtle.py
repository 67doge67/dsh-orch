# -*- coding: utf-8 -*-
"""细微错误实现的判别力检查

四家说的缺口：哑实现只覆盖"完全错"，盖不到"看起来对但细微错"。
这里准备几种"只差一点点"的错误实现，测试必须能抓到。

每种错误都只改一处，其余与正确实现完全一样。
"""
import sys, io, os, re, subprocess, shutil
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

try:
    import orch_config as _cfg
    PY = _cfg.PYTHON
except Exception:
    import sys as _sys
    PY = _sys.executable

# ---- 正确实现（parse_duration）----
CORRECT = '''import re

_NUMBER = r"(?:\\d+(?:\\.\\d*)?|\\.\\d+)"
_TOKEN_RE = re.compile(rf"({_NUMBER})\\s*([hmsHMS])")


def parse_duration(s):
    if not isinstance(s, str):
        raise ValueError("must be str")
    text = s.strip()
    if not text:
        raise ValueError("empty")
    if re.fullmatch(_NUMBER, text):
        return float(text)
    mult = {"h": 3600, "m": 60, "s": 1}
    seen = set()
    total = 0.0
    pos = 0
    matched = False
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if m is None:
            raise ValueError("invalid: %r" % s)
        num, unit = m.groups()
        unit = unit.lower()
        if unit in seen:
            raise ValueError("repeated unit: %r" % unit)
        seen.add(unit)
        total += float(num) * mult[unit]
        pos = m.end()
        matched = True
    if not matched:
        raise ValueError("invalid: %r" % s)
    return total
'''

# ---- 五种"只差一处"的错误实现 ----
# 每一项：(名字, 说明, 要替换的东西)
SUBTLE = [
    ('不检查重复单位', '把 seen 检查删掉，1h2h 会被相加成 3h',
     ('        if unit in seen:\n            raise ValueError("repeated unit: %r" % unit)\n', '')),
    ('不 strip', '首尾空白不处理， 1h30m  会抛异常',
     ('    text = s.strip()', '    text = s')),
    ('只认小写', '不转小写，1H30M 会抛异常',
     ('        unit = unit.lower()\n', '')),
    ('接受内部空格', 'token 之前跳过空白，1h 30m 不再报错',
     ('        m = _TOKEN_RE.match(text, pos)',
      '        while pos < len(text) and text[pos].isspace():\n            pos += 1\n        m = _TOKEN_RE.match(text, pos)')),
    ('纯数字不特判', '去掉纯数字按秒的分支，"120" 会抛异常',
     ('    if re.fullmatch(_NUMBER, text):\n        return float(text)\n', '')),
]


def _run(test_module, cwd):
    p = subprocess.run([PY, '-m', 'unittest', test_module, '-v'],
                       capture_output=True, cwd=cwd, timeout=180)
    out = ((p.stdout or b'') + (p.stderr or b'')).decode('utf-8', errors='replace')
    passed = (p.returncode == 0)
    mf = re.search(r'failures=(\d+)', out)
    me = re.search(r'errors=(\d+)', out)
    nfail = int(mf.group(1)) if mf else 0
    nerr = int(me.group(1)) if me else 0
    return passed, nfail, nerr, out



def register_task(test_module, lab, skip_if_unknown=False):
    """题目注册时跑一次：这份测试能不能杀死代表性错误实现。

    skip_if_unknown=True 时，如果题目不是 parse_duration（没有预置变体），
    返回一个"跳过"结果而不是失败 —— 避免把"没为这题准备变体"当成测试不合格。

    四家共识：judge_subtle 不要每轮跑（错误实现是固定的，题目不变它就不变）。
    正确时机是题目注册/测试文件变更时跑一次。
    """
    import shutil
    # 预置变体只针对 parse_duration。别的题先判断一下。
    # test_module 可能是 'test_x' / 'test_x.py' / 'project/test_x.py' / 'project.test_x'
    _tn = test_module
    if _tn.endswith('.py'):
        _tn = _tn[:-3]
    _cands = [
        os.path.join(lab, _tn + '.py'),
        # 2026-11-28 修：下面这行原来写了两遍（一字不差），
        # 等于同一个路径 os.path.exists 两次，白跑一次 IO。
        os.path.join(lab, _tn.replace('.', os.sep) + '.py'),
    ]
    _tp = None
    for _c in _cands:
        if os.path.exists(_c):
            _tp = _c
            break
    if skip_if_unknown:
        if _tp is None:
            return True, 'SKIP 找不到测试文件 %r，跳过细微错误检查' % test_module
        _src = io.open(_tp, encoding='utf-8').read()
        if 'parse_duration' not in _src:
            return True, 'SKIP 这道题没有预置错误变体（只对 parse_duration 备了五种）'

    impl = os.path.join(lab, 'add.py')
    backup = None
    if os.path.exists(impl):
        backup = impl + '.regbak'
        shutil.copy2(impl, backup)
    try:
        io.open(impl, 'w', encoding='utf-8').write(CORRECT)
        ok, f, e, _ = _run(test_module, lab)
        if not ok:
            return False, '基准失败：正确实现都过不了 %s（failure %d / error %d）' % (
                test_module, f, e)
        caught, missed = [], []
        for name, desc, (old, new) in SUBTLE:
            if old not in CORRECT:
                continue
            broken = CORRECT.replace(old, new, 1)
            io.open(impl, 'w', encoding='utf-8').write(broken)
            ok2, f2, e2, _ = _run(test_module, lab)
            if ok2:
                missed.append(name)
            else:
                caught.append(name)
        return (len(missed) == 0), (
            '抓到 %d/%d 种错误实现%s' % (
                len(caught), len(caught) + len(missed),
                ('\n漏掉：' + '、'.join(missed)) if missed else ''))
    finally:
        if backup:
            shutil.move(backup, impl)
        else:
            if os.path.exists(impl):
                os.remove(impl)


def main():
    # 参数检查（2026-11-27 加）：原来直接取 sys.argv[1]，
    # 传 --help 或什么都不传时会试图打开
    # "<当前目录>/--help/add.py"，报看不懂的 FileNotFoundError。
    if len(sys.argv) < 2 or sys.argv[1] in ('-h', '--help'):
        print('用法: python judge_subtle.py <lab>')
        print('  lab  放测试和实现的目录（默认当前目录）')
        print()
        print('  干什么：往 lab 里的 add.py 注入五种「只差一处」的细微错误，')
        print('          逐个跑 test_parse_hard，测试必须全部抓出来。')
        print('          有任何一个没抓到，说明这份测试的判别力不够。')
        print()
        print('  例如: python judge_subtle.py ./lab')
        return 0 if (len(sys.argv) > 1 and sys.argv[1] in ('-h', '--help')) else 2


    lab = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lab')
    impl = os.path.join(lab, 'add.py')
    print('lab =', lab)
    print()

    # 先确认正确实现全绿
    io.open(impl, 'w', encoding='utf-8').write(CORRECT)
    ok, f, e, _ = _run('test_parse_hard', lab)
    print('=== 基准：正确实现 ===')
    print('  %s 全绿=failure %d / error %d' % ('✓' if ok else '×', f, e))
    if not ok:
        print('  × 正确实现都过不了测试，说明测试要求与实现不符，先修这个')
        return 2
    print()

    # 逐个注入细微错误
    print('=== 五种细微错误，测试必须全部抓到 ===')
    results = []
    for name, desc, (old, new) in SUBTLE:
        if old not in CORRECT:
            print('  SKIP %-16s 找不到要替换的片段' % name)
            continue
        broken = CORRECT.replace(old, new, 1)
        io.open(impl, 'w', encoding='utf-8').write(broken)
        ok, f, e, out = _run('test_parse_hard', lab)
        # 细微错误被"抓到"的判据：测试没全绿就算抓到
        # （failure = 断言不成立；error = 代码崩了 —— 都是测试在起作用）
        caught = (not ok)
        results.append((name, caught, f, e))
        kind = 'failure' if f > 0 else ('error' if e > 0 else '—')
        print('  %s %-16s %s %d / error %d   %s'
              % ('✓' if caught else '×', name, kind, f, e,
                 '被抓到' if caught else '**完全没抓到**'))

    # 恢复
    io.open(impl, 'w', encoding='utf-8').write(CORRECT)

    print()
    caught_n = sum(1 for _, c, _, _ in results if c)
    print('=== %d/%d 种细微错误被抓到 ===' % (caught_n, len(results)))
    for name, c, _, _ in results:
        if not c:
            print('  × 漏掉：%s' % name)
    return 0 if caught_n == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
