# -*- coding: utf-8 -*-
"""result_archive_test.py —— 大结果存档 + 引用占位 + read_result

★ 为什么做（第 2 步，SOL 的判断）：
  「把原文移出活跃上下文，不等于判定它永远没用；
   必须能明确知道省略了什么，并能按版本取回。」

★ 判据六条：
  ① 大结果（> RESULT_BUDGET）→ 存档 + 返回引用块（不是原文）
  ② 小结果（<= RESULT_BUDGET）→ 原样返回（不折腾）
  ③ 引用块要说清：result_id / 来源 / 快照 hash / 原始长度 / 怎么取回
  ④ read_result 能按行范围取回，且声明未返回范围
  ⑤ 取回失败时**明确报错**（不返回空串冒充空文件）
  ⑥ 取回的是**当时那次结果**，不是重新执行（改了文件也不受影响）
"""
import io
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PKG, 'python'))

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

import orch_agent as A

FAILED = []
QUIET = '--json' in sys.argv


def add(name, ok, detail=''):
    if not ok:
        FAILED.append(name)
        if not QUIET:
            print('  ✗ %-50s %s' % (name, detail))
    elif not QUIET:
        print('  ✓ %-50s %s' % (name, detail))


def main():
    if not QUIET:
        print('=' * 76)
        print('  大结果存档 + 引用占位 + read_result')
        print('=' * 76)
        print()

    wd = tempfile.mkdtemp(prefix='archive-')
    try:
        # ---------- ① 小结果 → 原样 ----------
        small = os.path.join(wd, 'small.txt')
        io.open(small, 'w', encoding='utf-8').write('hello\n')
        out1, e1 = A.exec_tool('read_file', {'path': 'small.txt'}, wd, [])
        add('① 小结果原样返回（没有 result_id）',
            'result_id' not in out1, out1.split('\n')[0][:50])

        # ---------- ② 大结果 → 存档 + 占位 ----------
        big = os.path.join(wd, 'big.txt')
        body = '\n'.join(['内容第 %d 行，' % i + 'x' * 100
                          for i in range(1, 200)])
        io.open(big, 'w', encoding='utf-8').write(body)
        add('② 造的大文件超过预算',
            os.path.getsize(big) > A.RESULT_BUDGET,
            '%d 字节 vs %d' % (os.path.getsize(big), A.RESULT_BUDGET))

        out2, e2 = A.exec_tool('read_file', {'path': 'big.txt',
                                             'limit': 99999}, wd, [])
        add('② 大结果被换成引用块', '历史工具结果已移出活跃上下文' in out2,
            out2.split('\n')[0][:60])
        add('② 引用块里有 result_id', 'result_id:' in out2)
        add('② 引用块里有来源', '来源:' in out2 and 'big.txt' in out2)
        add('② 引用块里有快照 hash', '快照:' in out2)
        add('② 引用块里有原始长度', '原始长度:' in out2)
        add('② 引用块里教怎么取回', 'read_result' in out2)

        # 取出 result_id
        rid = None
        for line in out2.split('\n'):
            if line.startswith('result_id:'):
                rid = line.split(':', 1)[1].strip()
                break
        add('② 能解析出 result_id', bool(rid), str(rid))

        # ---------- ③ read_result 能取回 ----------
        got3, ge3 = A._tool_read_result({'result_id': rid}, wd)
        add('③ read_result 能取回', ge3 is False and '内容第 1 行' in got3,
            got3.split('\n')[0][:50])
        add('③ 取回时说清共几行', '共' in got3 and '行' in got3)
        add('③ 取回时声明未返回范围（因为默认只 200 行）',
            '未返回' in got3 or '全文' in got3,
            got3.split('\n')[0][:60])

        # ---------- ④ 按范围取回 ----------
        got4, _ = A._tool_read_result(
            {'result_id': rid, 'start_line': 150, 'line_count': 5}, wd)
        add('④ 按范围取回第 150 行', '内容第 150 行' in got4,
            got4.split('\n')[1][:40] if '\n' in got4 else '')
        add('④ 按范围取回声明了前面未返回', '第 1-149 行' in got4,
            got4.split('\n')[0][:60])

        # ---------- ⑤ 取回失败要明确报错 ----------
        o5, e5 = A._tool_read_result({'result_id': 'r99999'}, wd)
        add('⑤ 不存在的 result_id → 报错', e5 is True, o5[:60])
        add('⑤ 报错内容不是空串', len(o5) > 10)
        o6, e6 = A._tool_read_result({'result_id': ''}, wd)
        add('⑤ 空 result_id → 报错', e6 is True)
        o7, e7 = A._tool_read_result({'result_id': rid, 'line_count': 0}, wd)
        add('⑤ line_count=0 → 报错', e7 is True, o7[:40])
        o8, e8 = A._tool_read_result({'result_id': rid, 'line_count': -3}, wd)
        add('⑤ line_count=-3 → 报错', e8 is True)
        o9, e9 = A._tool_read_result({'result_id': rid, 'start_line': 'x'}, wd)
        add('⑤ start_line=x → 报错', e9 is True)

        # ---------- ⑥ 取回的是「当时那次」，不是重新执行 ----------
        io.open(big, 'w', encoding='utf-8').write('文件被改了，完全不同\n')
        got6, _ = A._tool_read_result({'result_id': rid, 'start_line': 1,
                                       'line_count': 2}, wd)
        add('⑥ ★ 改了文件后，取回的还是当时那次（不是新内容）',
            '内容第 1 行' in got6 and '文件被改了' not in got6,
            got6.split('\n')[1][:40] if '\n' in got6 else '')

        # ---------- ⑦ 存档编号递增 ----------
        out7, _ = A.exec_tool('read_file', {'path': 'big.txt'}, wd, [])
        # 现在 big.txt 很小了，不会存档
        add('⑦ 小文件不会产生新 result_id', 'result_id' not in out7,
            out7.split('\n')[0][:40])

    finally:
        shutil.rmtree(wd, ignore_errors=True)

    if not QUIET:
        print()
        print('=' * 76)
    if FAILED:
        if not QUIET:
            print('  %d 项没通过：%s' % (len(FAILED), ', '.join(FAILED)))
        return 1
    print('  全过：20 项' if not QUIET else '20/20')
    return 0


if __name__ == '__main__':
    sys.exit(main())
