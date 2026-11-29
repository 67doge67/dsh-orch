# -*- coding: utf-8 -*-
"""test_cmd_compress.py —— 验证 run_cmd 输出压缩

★ SOL 的最小实现第 6 条：「先统计压缩前后 token + 实际重发次数」

★ 测 4 种典型场景：
  ① pytest 全过（14 条 PASSED）
  ② 长输出 + 失败堆栈在**末尾**（旧逻辑会丢）
  ③ 大量重复行
  ④ 短输出（不该动）
"""
import io
import os
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PKG, 'python'))

import orch_agent as A  # noqa: E402


def show(name, raw, compressed, omitted):
    raw_len = len(raw)
    cmp_len = len(compressed)
    pct = (1 - cmp_len / raw_len) * 100 if raw_len else 0
    print('  %s' % name)
    print('    原始: %d 字符 ≈ %d token' % (raw_len, raw_len // 3))
    print('    压缩: %d 字符 ≈ %d token' % (cmp_len, cmp_len // 3))
    print('    省:   %.1f%%  · 省略 %d 字符' % (pct, omitted))
    # 检查关键信息还在不在
    return raw_len, cmp_len


def main():
    print('=' * 72)
    print('  run_cmd 输出压缩测试')
    print('=' * 72)
    print()

    # ① pytest 全过
    p1 = '\n'.join(['test_%d.py::test_case_%d PASSED [ %3d%% ]' % (i, i, i * 7)
                    for i in range(1, 15)])
    p1 += '\n\n============================= 14 passed in 0.52s =============================='
    c, o = A._compress_cmd_output('pytest', p1, 0)
    print('① pytest 全过（14 条 PASSED）')
    print('    原始 %d → 压缩 %d 字符（省 %.0f%%）' % (len(p1), len(c), (1-len(c)/len(p1))*100))
    print('    摘要还在: %s' % ('✓' if '14 passed' in c else '★ 丢了'))
    print()

    # ② 长输出 + 失败在末尾（旧逻辑会丢）
    p2 = '\n'.join(['line %d: some normal output here' % i for i in range(1, 200)])
    p2 += '\n'
    p2 += '\n'.join([
        'Traceback (most recent call last):',
        '  File "x.py", line 10, in <module>',
        '    raise ValueError("boom")',
        'ValueError: boom',
        'FAILED test_x.py::test_y - AssertionError',
    ])
    c2, o2 = A._compress_cmd_output('python x.py', p2, 1)
    print('② 长输出 + 失败堆栈在末尾（旧逻辑会丢）')
    print('    原始 %d → 压缩 %d 字符（省 %.0f%%）' % (len(p2), len(c2), (1-len(c2)/len(p2))*100))
    print('    Traceback 还在: %s' % ('✓' if 'Traceback' in c2 else '★ 丢了'))
    print('    ValueError 还在: %s' % ('✓' if 'ValueError' in c2 else '★ 丢了'))
    print('    FAILED 还在: %s' % ('✓' if 'FAILED' in c2 else '★ 丢了'))
    print()

    # ③ 重复行
    p3 = '\n'.join(['OK'] * 50)
    c3, o3 = A._compress_cmd_output('echo', p3, 0)
    print('③ 重复行（50 个 OK）')
    print('    原始 %d → 压缩 %d 字符' % (len(p3), len(c3)))
    print('    合并了: %s' % ('✓' if '×50' in c3 else '★ 没合并'))
    print('    内容: %r' % c3[:60])
    print()

    # ④ 短输出
    p4 = 'exit=0\nOK'
    c4, o4 = A._compress_cmd_output('echo', p4, 0)
    print('④ 短输出（不该动）')
    print('    原始 %r → 压缩 %r' % (p4, c4))
    print('    没动: %s' % ('✓' if c4 == p4 else '★ 被改了'))
    print()

    print('=' * 72)
    print('  汇总')
    print('=' * 72)
    all_ok = (
        '14 passed' in c
        and 'Traceback' in c2 and 'ValueError' in c2 and 'FAILED' in c2
        and '×50' in c3
        and c4 == p4
    )
    total_raw = len(p1) + len(p2) + len(p3) + len(p4)
    total_cmp = len(c) + len(c2) + len(c3) + len(c4)
    print('  总原始: %d 字符 ≈ %d token' % (total_raw, total_raw // 3))
    print('  总压缩: %d 字符 ≈ %d token' % (total_cmp, total_cmp // 3))
    print('  省: %.1f%%' % ((1 - total_cmp / total_raw) * 100))
    print()
    print('  关键信息都保住了: %s' % ('✓' if all_ok else '★ 有丢失'))
    return 0 if all_ok else 1


if __name__ == '__main__':
    sys.exit(main())
