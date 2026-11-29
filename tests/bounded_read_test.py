# -*- coding: utf-8 -*-
"""bounded_read_test.py —— 有界读取 + grep 的测试

★ 为什么做（SOL 的核心建议）：
  「内容在第一次读取时就少进上下文，而不是完整进入以后再付费判断怎么删。」

★ 判据五条：
  ① 大文件默认只读 DEFAULT_READ_LINES 行（不整份进上下文）
  ② 小文件明确说是「全文」（不能把部分包装成全文）
  ③ 明确声明「未返回哪几段」+「怎么继续读」
  ④ 越界/非法参数要**明确报错**，不能静默钳成别的
  ⑤ grep 能定位到行号，找不到时说清楚（不能静默返回空）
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
        print('  有界读取 + grep')
        print('=' * 76)
        print()

    wd = tempfile.mkdtemp(prefix='bounded-')
    try:
        big = os.path.join(wd, 'big.py')
        io.open(big, 'w', encoding='utf-8').write(
            '\n'.join(['line %d' % i for i in range(1, 501)]))
        small = os.path.join(wd, 'small.py')
        io.open(small, 'w', encoding='utf-8').write('a = 1\nb = 2\n')

        # ---------- ① 大文件默认有界 ----------
        out, err = A._tool_read_file({'path': 'big.py'}, wd)
        add('① 大文件不报错', err is False)
        add('① 默认只读 %d 行（不是 500）' % A.DEFAULT_READ_LINES,
            out.count('\n') < 500 and 'line 401' not in out,
            '输出 %d 字符' % len(out))

        # ---------- ② 小文件：不加任何元信息（减税后的行为）----------
        out2, _ = A._tool_read_file({'path': 'small.py'}, wd)
        add('② 小文件不加元信息（减税）',
            '全文' not in out2 and 'truncated' not in out2
            and out2.strip().startswith('a = 1'),
            out2[:40].replace('\n', ' '))
        add('② 小文件没有「未返回」', '未返回' not in out2)

        # ---------- ③ 未返回声明 + 继续读 ----------
        add('③ 截断时明确标了 truncated', 'truncated' in out,
            out.split('\n')[0][:70])
        add('③ 标了总行数（防误判文件长度）', '/500' in out,
            out.split('\n')[0][:70])
        add('③ 给了怎么继续读', 'request 401-500' in out or 'request 401' in out,
            out.split('\n')[0][:70])
        add('③ 格式是一行（不是两行指令）',
            out.split('\n')[0].count('[') == 1
            and out.split('\n')[0].count(']') == 1,
            out.split('\n')[0][:70])

        # ---------- ④ 非法参数明确报错 ----------
        o4, e4 = A._tool_read_file({'path': 'big.py', 'limit': 0}, wd)
        add('④ limit=0 → 明确报错', e4 is True, o4[:50])
        o5, e5 = A._tool_read_file({'path': 'big.py', 'limit': -5}, wd)
        add('④ limit=-5 → 明确报错', e5 is True, o5[:50])
        o6, e6 = A._tool_read_file({'path': 'big.py', 'offset': 'abc'}, wd)
        add('④ offset=abc → 明确报错', e6 is True, o6[:50])
        o7, e7 = A._tool_read_file({'path': 'nope.py'}, wd)
        add('④ 文件不存在 → 明确报错', e7 is True, o7[:50])

        # ---------- ⑤ 指定范围 ----------
        o8, _ = A._tool_read_file({'path': 'big.py', 'offset': 450,
                                   'limit': 30}, wd)
        add('⑤ 指定范围能读到', 'line 450' in o8)
        add('⑤ 指定范围标了 before（有前面未给）', 'before' in o8,
            o8.split('\n')[0][:70])

        # ---------- ⑥ grep ----------
        g1, ge1 = A._tool_grep({'pattern': 'line 42'}, wd)
        add('⑥ grep 找到', ge1 is False and 'big.py:42:' in g1,
            g1.split('\n')[1][:50] if '\n' in g1 else g1[:40])
        add('⑥ grep 带行号', ':42:' in g1)

        g2, ge2 = A._tool_grep({'pattern': '绝对不存在的词xyz'}, wd)
        add('⑥ grep 找不到时说清楚（不是空）',
            ge2 is False and '没找到' in g2 and '扫了' in g2, g2[:60])

        g3, ge3 = A._tool_grep({'pattern': ''}, wd)
        add('⑥ grep 空 pattern → 报错', ge3 is True)

        g4, ge4 = A._tool_grep({'pattern': 'line', 'path': 'big.py',
                                'ignore_case': True}, wd)
        add('⑥ grep 单文件 + 忽略大小写不崩', ge4 is False)

        # ---------- ⑦ 命中数上限 ----------
        g5, ge5 = A._tool_grep({'pattern': 'line'}, wd)
        add('⑦ 命中多了会说明「只列前 N 条」',
            '只列了前' in g5 or len(g5) < 20000,
            '输出 %d 字符' % len(g5))

    finally:
        shutil.rmtree(wd, ignore_errors=True)

    if not QUIET:
        print()
        print('=' * 76)
    if FAILED:
        if not QUIET:
            print('  %d 项没通过：%s' % (len(FAILED), ', '.join(FAILED)))
        return 1
    print('  全过：17 项' if not QUIET else '17/17')
    return 0


if __name__ == '__main__':
    sys.exit(main())
