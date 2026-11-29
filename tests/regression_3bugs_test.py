# -*- coding: utf-8 -*-
"""regression_3bugs_test.py —— 今天修的三个 bug 的回归测试

★ 为什么单独建（SOL 的评估）：
  「⑦ 三个 bug：修复价值明确，**验证欠账**。
    列出的都是实际功能问题，但表中没给回归结果，暂不能算已闭环。」

★ 三个 bug：

  ① `_pick_target` 选错靶子
     症状：orch_deliver 跑完会写 .deliver_report_*.json，
           `_pick_target` 按 sorted 拿第一个「能当文本读」的文件，
           因为 '.' < 'c'，选中的是 JSON 报告而不是 calc.py
     影响：自检改的是报告，不是产物 → 三种突变全部「仍绿」→ **误报「你的尺子太松」**
     修法：跳过 '.' 开头的隐藏文件 + 源码文件优先

  ② `max_tokens` 写死 4000
     症状：A0 的 prompt 大时，输出被截断 → 解析出 0 个文件 → 误判「模型做不出来」
     修法：按 prompt 大小动态算（len(prompt)*2//3，最少 4000，最多 16000）

  ③ GET 闸门拦页面
     症状：源码变了没重启 → GET / 也返回 503 → 用户看到 JSON 不是页面
     影响：用户报「面板只剩一个美化按钮」
     修法：页面类（/、/request/、/requests、/static/）放行，API 类仍拦

用法：
    python tests/regression_3bugs_test.py
"""
import importlib.util
import io
import json
import os
import re
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)

results = []


def add(name, ok, detail=''):
    results.append({'name': name, 'ok': ok, 'detail': detail})


# ============================================================================
# ① _pick_target 不选隐藏文件，源码优先
# ============================================================================
def test_pick_target():
    p = os.path.join(PKG, 'orch_verify_selfcheck.py')
    if not os.path.exists(p):
        add('① _pick_target', False, '找不到 orch_verify_selfcheck.py')
        return
    spec = importlib.util.spec_from_file_location('ovs', p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)

    import tempfile
    tmp = tempfile.mkdtemp(prefix='reg-pick-')
    try:
        # 造一个「像 orch_deliver 跑完那样」的目录：
        #   一个隐藏报告（字母序在前）+ 一个源码文件
        io.open(os.path.join(tmp, '.deliver_report_x.json'), 'w',
                encoding='utf-8').write('{"ok": true}')
        io.open(os.path.join(tmp, 'calc.py'), 'w',
                encoding='utf-8').write('def add(a,b):\n    return a+b\n')
        # 再加一个非源码文本（应该排第二选）
        io.open(os.path.join(tmp, 'notes.md'), 'w',
                encoding='utf-8').write('# notes\n')

        got = m._pick_target(tmp)
        base = os.path.basename(got) if got else None
        add('① _pick_target 跳过 .deliver_report_*.json',
            base != '.deliver_report_x.json',
            '选了 %r' % base)
        add('① _pick_target 源码优先（选 .py 不选 .md）',
            base == 'calc.py',
            '选了 %r' % base)
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


# ============================================================================
# ② A0 的 max_tokens 按 prompt 大小动态算（不再写死 4000）
# ============================================================================
def test_a0_max_tokens():
    p = os.path.join(HERE, 'a0_bare_api.py')
    if not os.path.exists(p):
        add('② A0 max_tokens', False, '找不到 a0_bare_api.py')
        return
    t = io.open(p, encoding='utf-8').read()
    # 不能有写死的 '--max-tokens', '4000'
    has_hard = re.search(r"'--max-tokens',\s*'4000'", t) is not None
    add('② A0 不再写死 max_tokens=4000', not has_hard,
        '还是写死的' if has_hard else '已改成动态')
    # 应该有动态计算的痕迹
    has_dyn = ('_mt' in t) and ('len(prompt)' in t)
    add('② A0 按 prompt 大小算 max_tokens', has_dyn,
        '找到 _mt = ...len(prompt)...' if has_dyn else '没找到动态计算')


# ============================================================================
# ③ GET 闸门：页面放行，API 仍拦
# ============================================================================
def test_get_gate():
    p = os.path.join(PKG, 'python', 'orch_panel.py')
    if not os.path.exists(p):
        add('③ GET 闸门', False, '找不到 orch_panel.py')
        return
    t = io.open(p, encoding='utf-8').read()
    # 应该有 _is_page 的判断
    has_page = '_is_page' in t
    add('③ GET 闸门有 _is_page 判断', has_page,
        '找到 _is_page' if has_page else '没找到 —— 页面会被拦')
    # _is_page 里应该包含 '/' 和 /request/
    if has_page:
        seg = t[t.find('_is_page'):t.find('_is_page') + 400]
        _has_slash = ('/' in seg)
        _has_req = ('/request/' in seg)
        add('③ _is_page 包含 / 和 /request/',
            _has_slash and _has_req,
            '对' if (_has_slash and _has_req) else '缺某个路径')
        # 应该有 `not _is_page` 的条件
        add('③ 条件里用了 not _is_page',
            'not _is_page' in t,
            '对' if 'not _is_page' in t else '没用到')


def main():
    print('=' * 72)
    print('  三个 bug 的回归测试')
    print('=' * 72)
    print()
    test_pick_target()
    test_a0_max_tokens()
    test_get_gate()

    n_ok = sum(1 for r in results if r['ok'])
    n = len(results)
    for r in results:
        print('  %s %-44s %s'
              % ('OK' if r['ok'] else 'X ', r['name'], r['detail'][:40]))
    print()
    print('  %d / %d 通过' % (n_ok, n))
    return 0 if n_ok == n else 1


if __name__ == '__main__':
    sys.exit(main())
