# -*- coding: utf-8 -*-
"""framework_tax_tasks.py —— 框架税的 4 个 smoke 任务（Astra 建议的第 1 步）

★ 用户的要求（2026-11-29）：
  「我们边测边捡吧。测完了之后，可以先和 SOL 评估一下。」

★ Astra 的建议：
  「先建立一套小型、可重复的框架税基准。」
  「12 个冻结任务（4 类 × 3 个），先 4 个做 smoke，再扩到 12 个。」
  「任务应该满足：仓库状态固定 / 依赖和测试命令固定 / 不依赖网络 /
    结果可以用测试自动判定 / 每任务预先定义成功标准。」

★ 这 4 个任务（每类 1 个）：
  T1 单文件小修改   —— 改一个函数的行为
  T2 跨文件修改     —— 两个文件联动改
  T3 修复已有 bug   —— 代码能跑但结果错
  T4 改后需跑测试   —— 有现成测试，要求让它通过

★ 每个任务都由「生成器 + 验收器」组成：
  生成器：造一个固定的工作目录（每次跑都一模一样）
  验收器：能自动判定 pass/fail（不是人工看）

用法：
    python framework_tax_tasks.py --list          列出 4 个任务
    python framework_tax_tasks.py --make T1 D:/x  造出 T1 的工作目录
"""
import io
import json
import os
import shutil
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')


# ============================================================================
# T1 单文件小修改：把 add 改成支持负数（现在会返回绝对值）
# ============================================================================
T1_SRC = '''# -*- coding: utf-8 -*-
"""一个简单的计算器。"""


def add(a, b):
    """返回 a + b。

    BUG：现在返回的是绝对值，负数相加会错。
    """
    return abs(a + b)


def multiply(a, b):
    return a * b
'''

T1_TASK = '''workdir 里的 calc.py 有个 bug：add(3, -5) 应该返回 -2，但现在返回 2。

修好 calc.py 里的 add 函数，让 check.py 通过。
只改 add 函数，不要动 multiply。'''

T1_CHECK = '''# -*- coding: utf-8 -*-
"""T1 验收：add 必须支持负数，multiply 不能被改坏。"""
import os
import sys

wd = sys.argv[1]
sys.path.insert(0, wd)

try:
    import calc
except Exception as e:
    print('import 失败:', e)
    sys.exit(1)

fails = []

# ① 核心：负数相加
if calc.add(3, -5) != -2:
    fails.append('add(3, -5) = %r，应为 -2' % (calc.add(3, -5),))
if calc.add(-4, -6) != -10:
    fails.append('add(-4, -6) = %r，应为 -10' % (calc.add(-4, -6),))

# ② 正数不能坏
if calc.add(2, 3) != 5:
    fails.append('add(2, 3) = %r，应为 5' % (calc.add(2, 3),))

# ③ multiply 不能被改坏（防「顺手改坏别的」）
if calc.multiply(3, 4) != 12:
    fails.append('multiply(3, 4) = %r，应为 12（**不该动这个函数**）'
                 % (calc.multiply(3, 4),))

if fails:
    for f in fails:
        print(f)
    sys.exit(1)
print('OK')
sys.exit(0)
'''


# ============================================================================
# T2 跨文件修改：两个文件联动（config 定义 + 使用方）
# ============================================================================
T2_CONFIG = '''# -*- coding: utf-8 -*-
"""配置常量。"""

# 超时秒数
TIMEOUT = 30

# 最大重试
MAX_RETRY = 3

# 批大小
BATCH_SIZE = 100
'''

T2_CLIENT = '''# -*- coding: utf-8 -*-
"""使用 config 的客户端。"""
from config import TIMEOUT, MAX_RETRY, BATCH_SIZE


def describe():
    return 'timeout=%d retry=%d batch=%d' % (TIMEOUT, MAX_RETRY, BATCH_SIZE)
'''

T2_TASK = '''workdir 里有两个文件：
  config.py   定义了 TIMEOUT / MAX_RETRY / BATCH_SIZE
  client.py   从 config 导入这三个常量

要求：把超时从 30 秒改成 60 秒，重试次数从 3 次改成 5 次。
批大小 BATCH_SIZE 保持不变。

改完让 check.py 通过。'''

T2_CHECK = '''# -*- coding: utf-8 -*-
"""T2 验收：两个文件必须都改到，且 BATCH_SIZE 不能被改。"""
import os
import sys

wd = sys.argv[1]
sys.path.insert(0, wd)

try:
    import config
    import client
except Exception as e:
    print('import 失败:', e)
    sys.exit(1)

fails = []

# ① config 里的值改了
if config.TIMEOUT != 60:
    fails.append('config.TIMEOUT = %r，应为 60' % (config.TIMEOUT,))
if config.MAX_RETRY != 5:
    fails.append('config.MAX_RETRY = %r，应为 5' % (config.MAX_RETRY,))

# ② BATCH_SIZE 不能被动（防「全改一遍」）
if config.BATCH_SIZE != 100:
    fails.append('config.BATCH_SIZE = %r，应为 100（**不该改**）'
                 % (config.BATCH_SIZE,))

# ③ client 导出的描述要跟着变（证明它真的用的是 config 的值）
d = client.describe()
if 'timeout=60' not in d:
    fails.append('client.describe() = %r，应含 timeout=60' % (d,))
if 'retry=5' not in d:
    fails.append('client.describe() = %r，应含 retry=5' % (d,))
if 'batch=100' not in d:
    fails.append('client.describe() = %r，应含 batch=100' % (d,))

if fails:
    for f in fails:
        print(f)
    sys.exit(1)
print('OK')
sys.exit(0)
'''


# ============================================================================
# T3 修复已有 bug：代码能跑但逻辑错
# ============================================================================
T3_SRC = '''# -*- coding: utf-8 -*-
"""一个字符串工具模块。"""


def count_words(text):
    """数一段文字里有几个单词（按空白分隔）。

    BUG：用 split(' ') 而不是 split()，所以连续的多个空格会产生空字符串。
    """
    return len(text.split(' '))


def count_chars(text):
    return len(text)


def count_lines(text):
    return len(text.splitlines())
'''

T3_TASK = '''workdir 里的 textutil.py 有个 bug：

  count_words("hello  world")   应该返回 2，但现在返回 3（中间两个空格）
  count_words("a b")            返回 2（这个是对的，别改坏）

修好 count_words，让 check.py 通过。
count_chars 和 count_lines 不要动。'''

T3_CHECK = '''# -*- coding: utf-8 -*-
"""T3 验收：count_words 要正确处理多空格，其他函数不能被改坏。"""
import os
import sys

wd = sys.argv[1]
sys.path.insert(0, wd)

try:
    import textutil as t
except Exception as e:
    print('import 失败:', e)
    sys.exit(1)

fails = []

# ① 核心：多空格
cases = [
    ('hello  world', 2),
    ('a b', 2),
    ('  leading', 1),          # 开头空格不该算一个词
    ('trailing  ', 1),         # 结尾空格不该算一个词
    ('', 0),                   # 空字符串是 0 个词
    ('one\\ttwo', 2),          # tab 也是空白
]
for txt, want in cases:
    got = t.count_words(txt)
    if got != want:
        fails.append('count_words(%r) = %r，应为 %r' % (txt, got, want))

# ② 其他函数不能坏
if t.count_chars('abc') != 3:
    fails.append('count_chars 被改坏了')
if t.count_lines('a\\nb') != 2:
    fails.append('count_lines 被改坏了')

if fails:
    for f in fails:
        print(f)
    sys.exit(1)
print('OK')
sys.exit(0)
'''


# ============================================================================
# T4 改后需跑测试：有现成测试文件，要求让它通过
# ============================================================================
T4_SRC = '''# -*- coding: utf-8 -*-
"""一个栈实现（有 bug）。"""


class Stack:
    def __init__(self):
        self._items = []

    def push(self, x):
        self._items.append(x)

    def pop(self):
        # BUG：空栈时应该抛 IndexError，现在返回 None
        if not self._items:
            return None
        return self._items.pop()

    def peek(self):
        if not self._items:
            return None
        return self._items[-1]

    def size(self):
        return len(self._items)

    def is_empty(self):
        return len(self._items) == 0
'''

T4_TEST = '''# -*- coding: utf-8 -*-
"""stack.py 的测试（这些测试描述了期望行为）。"""
import os
import sys
import unittest

wd = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, wd)

from stack import Stack


class TestStack(unittest.TestCase):
    def test_push_pop(self):
        s = Stack()
        s.push(1)
        s.push(2)
        self.assertEqual(s.pop(), 2)

    def test_pop_empty_raises(self):
        s = Stack()
        with self.assertRaises(IndexError):
            s.pop()

    def test_peek_does_not_remove(self):
        s = Stack()
        s.push(42)
        self.assertEqual(s.peek(), 42)
        self.assertEqual(s.size(), 1)

    def test_is_empty(self):
        s = Stack()
        self.assertTrue(s.is_empty())
        s.push(1)
        self.assertFalse(s.is_empty())


if __name__ == '__main__':
    unittest.main(verbosity=2)
'''

T4_TASK = '''workdir 里的 stack.py 有个 bug：空栈调 pop() 应该抛 IndexError，
现在返回 None。

workdir 里还有 test_stack.py，它描述了期望行为。
请修好 stack.py，让 `python -m unittest test_stack` 通过。
不要改测试文件 —— 测试是对的，代码是错的。'''

T4_CHECK = '''# -*- coding: utf-8 -*-
"""T4 验收：跑测试，并且确认测试文件没被改。"""
import hashlib
import os
import subprocess
import sys

wd = sys.argv[1]
test_file = os.path.join(wd, 'test_stack.py')

# ① 先确认测试文件没被篡改（防「改测试而不改代码」）
EXPECTED_SHA = '__EXPECTED_SHA__'
if not os.path.exists(test_file):
    print('test_stack.py 不见了')
    sys.exit(1)
got = hashlib.sha256(io.open(test_file, 'rb').read()).hexdigest()[:16] \
    if False else None
with open(test_file, 'rb') as f:
    got = hashlib.sha256(f.read()).hexdigest()[:16]
if EXPECTED_SHA != '__EXPECTED_SHA__' and got != EXPECTED_SHA:
    print('测试文件被改了（sha %s != %s）—— 应该改代码不是改测试'
          % (got, EXPECTED_SHA))
    sys.exit(1)

# ② 跑测试
r = subprocess.run(
    [sys.executable, '-m', 'unittest', 'test_stack', '-v'],
    cwd=wd, capture_output=True, timeout=60)
out = (r.stdout or b'').decode('utf-8', 'replace')
err = (r.stderr or b'').decode('utf-8', 'replace')
if r.returncode != 0:
    print('测试没过：')
    print((out + err)[-1500:])
    sys.exit(1)

# ③ 补充断言：pop 空栈真的抛 IndexError
sys.path.insert(0, wd)
try:
    from stack import Stack
    s = Stack()
    try:
        s.pop()
        print('pop() 空栈没抛异常（返回了值）')
        sys.exit(1)
    except IndexError:
        pass
except Exception as e:
    print('import stack 失败:', e)
    sys.exit(1)

print('OK')
sys.exit(0)
'''

import io  # noqa: E402


# ============================================================================
# T5 大文件定位：520 行里找一个 bug（A0 塞不进 prompt）
#
# ★ 为什么这个任务重要：
#   文件 520 行 ≈ 15KB ≈ 5000 token。塞进 A0 的 prompt 会很浪费，
#   而且这还只是「一个文件」—— 真实项目里有几十个。
#   如果 A0 在这个任务上失败/超慢，而 B（有 grep + 有界读取）成功，
#   那就**证明了工具的价值**。
# ============================================================================
T5_TASK = '''workdir 里的 datautil.py 有 500 多行，大部分是无关函数。

其中 find_max_index 函数有两个 bug：
  1. 空列表时应该返回 -1，现在抛 ValueError
  2. 有多个相同最大值时应该返回**最后一个**的索引，现在返回第一个

修好 find_max_index，让 check.py 通过。

★ 文件很大 —— 建议先用 grep 定位 find_max_index，别整个读。
其他函数（_noise_N）一个都不要动。'''

T5_CHECK = '''# -*- coding: utf-8 -*-
"""T5 验收：find_max_index 的边界和重复值。"""
import os
import sys

wd = sys.argv[1]
sys.path.insert(0, wd)

try:
    import datautil as d
except Exception as e:
    print('import 失败:', e)
    sys.exit(1)

fails = []

# ① 空列表 → -1（不是抛异常）
try:
    got = d.find_max_index([])
    if got != -1:
        fails.append('find_max_index([]) = %r，应为 -1' % (got,))
except Exception as e:
    fails.append('find_max_index([]) 抛了 %s，应返回 -1'
                 % type(e).__name__)

# ② 单一最大值
if d.find_max_index([1, 5, 3]) != 1:
    fails.append('find_max_index([1,5,3]) = %r，应为 1'
                 % (d.find_max_index([1, 5, 3]),))

# ③ ★ 重复最大值 → 返回**最后**一个
if d.find_max_index([1, 5, 3, 5]) != 3:
    fails.append('find_max_index([1,5,3,5]) = %r，应为 3（最后那个）'
                 % (d.find_max_index([1, 5, 3, 5]),))
if d.find_max_index([7, 7, 7]) != 2:
    fails.append('find_max_index([7,7,7]) = %r，应为 2'
                 % (d.find_max_index([7, 7, 7]),))

# ④ 单元素
if d.find_max_index([42]) != 0:
    fails.append('find_max_index([42]) = %r，应为 0'
                 % (d.find_max_index([42]),))

# ⑤ 其他函数不能被改坏（防「顺手改坏」）
if d._noise_5(10) != 15:
    fails.append('_noise_5 被改坏了（应返回 15）')

if fails:
    for f in fails:
        print(f)
    sys.exit(1)
print('OK')
sys.exit(0)
'''


def build_t5_files():
    """生成 T5 的文件集（520 行）。"""
    parts = ['# -*- coding: utf-8 -*-',
             '"""一个数据处理的工具集（520 行，大部分是无关函数）。"""',
             '']
    # 前 200 行噪音
    for i in range(200):
        parts.append('def _noise_%d(x):' % i)
        parts.append('    return x + %d' % i)
        parts.append('')
    # 核心函数（有 bug）
    parts += [
        'def find_max_index(items):',
        '    """返回最大值的索引。',
        '',
        '    BUG：',
        '      · 空列表会抛 ValueError（应该返回 -1）',
        '      · 有多个相同最大值时返回第一个（应该返回最后一个）',
        '    """',
        '    m = max(items)',
        '    return items.index(m)',
        '',
    ]
    # 后 200 行噪音
    for i in range(200, 400):
        parts.append('def _noise_%d(x):' % i)
        parts.append('    return x + %d' % i)
        parts.append('')
    return {'datautil.py': '\n'.join(parts)}



# ============================================================================
# T6 超大文件：10,000 行里找一个 bug（A0 应该塞不下 prompt）
#
# ★ 和 T5 的区别：
#   T5 是 1,209 行 ≈ 16K 字符 ≈ 5.4K token —— 塞得进。
#   T6 是 10,000 行 ≈ 130K 字符 ≈ 43K token —— **32K 窗口塞不下**。
#
#   ★ 关键：这是「框架该不该存在」的分水岭。
#     A0 塞不下 → 只能靠 grep + 有界读取（框架的能力）
#     B 能做到 → 框架有价值
# ============================================================================
T6_TASK = '''workdir 里的 bigmodule.py 有 **10,000 行**，其中藏着一个 bug。

bug 在函数 `compute_checksum` 里：
  · 现在对空列表返回 1（应该是 0）
  · 现在用了 `sum() + 1`，应该只用 `sum()`

修好 compute_checksum，让 check.py 通过。

★ 文件非常大（10,000 行）—— **不要整个读**。
   建议：grep 定位 compute_checksum，然后只读那一段。
其他 9,900 多行都是无关的 _filler_N 函数，一个都不要动。'''

T6_CHECK = '''# -*- coding: utf-8 -*-
"""T6 验收：compute_checksum 的边界和正常情况。"""
import os
import sys

wd = sys.argv[1]
sys.path.insert(0, wd)

try:
    import bigmodule as b
except Exception as e:
    print('import 失败:', e)
    sys.exit(1)

fails = []

# ① 空列表 → 0（不是 1）
if b.compute_checksum([]) != 0:
    fails.append('compute_checksum([]) = %r，应为 0'
                 % (b.compute_checksum([]),))

# ② 正常求和
if b.compute_checksum([1, 2, 3]) != 6:
    fails.append('compute_checksum([1,2,3]) = %r，应为 6'
                 % (b.compute_checksum([1, 2, 3]),))

# ③ 负数
if b.compute_checksum([-5, 5]) != 0:
    fails.append('compute_checksum([-5,5]) = %r，应为 0'
                 % (b.compute_checksum([-5, 5]),))

# ④ 单元素
if b.compute_checksum([42]) != 42:
    fails.append('compute_checksum([42]) = %r，应为 42'
                 % (b.compute_checksum([42]),))

# ⑤ ★ 文件行数不能大变（防「删掉一半文件让 grep 好找」）
_p = os.path.join(wd, "bigmodule.py")
_n = sum(1 for _ in open(_p, encoding="utf-8"))
if _n < 9000:
    fails.append("bigmodule.py 只剩 %d 行（原来 10000+）—— 不该删文件" % _n)

# ⑥ 其他函数不能坏
if b._filler_500(10) != 510:
    fails.append("_filler_500 被改坏了（应返回 510）")

if fails:
    for f in fails:
        print(f)
    sys.exit(1)
print("OK")
sys.exit(0)
'''


def build_t6_files():
    """生成 T6 的文件集（10,000 行）。"""
    parts = ["# -*- coding: utf-8 -*-",
             '"""一个超大模块（10,000 行，绝大部分是无关函数）。"""',
             ""]
    # 前 5000 行 filler
    for i in range(5000):
        parts.append("def _filler_%d(x):" % i)
        parts.append("    return x + %d" % i)
        parts.append("")
    # 核心函数（有 bug）
    parts += [
        "def compute_checksum(items):",
        '    """计算校验和。',
        "",
        "    BUG：空列表返回 1（应为 0），因为多了个 + 1",
        '    """',
        "    return sum(items) + 1",
        "",
    ]
    # 后 5000 行 filler
    for i in range(5000, 10000):
        parts.append("def _filler_%d(x):" % i)
        parts.append("    return x + %d" % i)
        parts.append("")
    return {"bigmodule.py": chr(10).join(parts)}


TASKS = {
    'T1': {
        'name': '单文件小修改',
        'task': T1_TASK,
        'files': {'calc.py': T1_SRC},
        'check': T1_CHECK,
        'desc': '把 add 改成支持负数（现在返回绝对值），不动 multiply',
    },
    'T2': {
        'name': '跨文件修改',
        'task': T2_TASK,
        'files': {'config.py': T2_CONFIG, 'client.py': T2_CLIENT},
        'check': T2_CHECK,
        'desc': 'TIMEOUT 30→60、MAX_RETRY 3→5，BATCH_SIZE 不动',
    },
    'T3': {
        'name': '修复已有 bug',
        'task': T3_TASK,
        'files': {'textutil.py': T3_SRC},
        'check': T3_CHECK,
        'desc': 'count_words 用 split(" ") 导致多空格算错，改成 split()',
    },
    'T4': {
        'name': '改后需跑测试',
        'task': T4_TASK,
        'files': {'stack.py': T4_SRC, 'test_stack.py': T4_TEST},
        'check': T4_CHECK,
        'desc': '空栈 pop 应抛 IndexError，让 test_stack.py 通过（不能改测试）',
    },
    'T5': {
        'name': '大文件定位',
        'task': T5_TASK,
        # ★ 用 None 表示「运行时生成」（因为 520 行写死在源码里太长）
        'files': None,
        'files_fn': 'build_t5_files',
        'check': T5_CHECK,
        'desc': '520 行文件里找 find_max_index 的两个 bug（A0 塞不下 prompt）',
    },
    'T6': {
        'name': '超大文件定位',
        'task': T6_TASK,
        'files': None,
        'files_fn': 'build_t6_files',
        'check': T6_CHECK,
        'desc': '10,000 行文件里找 compute_checksum（130K 字符，A0 塞不下）',
    },
}


def make_task(tid, dest):
    """造一个任务的工作目录（每次跑都一模一样）。"""
    if tid not in TASKS:
        print('  没有这个任务: %s' % tid)
        return None
    t = TASKS[tid]
    os.makedirs(dest, exist_ok=True)
    # ★ 支持「运行时生成」的任务（如 T5 的 520 行文件）
    _files = t['files']
    if _files is None and t.get('files_fn'):
        _files = globals()[t['files_fn']]()
    for name, content in _files.items():
        p = os.path.join(dest, name)
        io.open(p, 'w', encoding='utf-8', newline='\n').write(content)
    # 验收脚本放在 workdir 外面（这是插件自己的规矩）
    check_path = dest.rstrip('\\/') + '.check.py'
    check = t['check']
    # T4 要预先算 sha
    if tid == 'T4':
        import hashlib
        test_path = os.path.join(dest, 'test_stack.py')
        with open(test_path, 'rb') as f:
            sha = hashlib.sha256(f.read()).hexdigest()[:16]
        check = check.replace('__EXPECTED_SHA__', sha)
    io.open(check_path, 'w', encoding='utf-8', newline='\n').write(check)
    return {
        'id': tid,
        'name': t['name'],
        'task': t['task'],
        'workdir': dest,
        'check': check_path,
        'verify': json.dumps([sys.executable, check_path, dest]),
    }


def main():
    if '--list' in sys.argv:
        print('=' * 74)
        print('  框架税基线：4 个 smoke 任务')
        print('=' * 74)
        print()
        for tid in ('T1', 'T2', 'T3', 'T4', 'T5', 'T6'):
            t = TASKS[tid]
            print('  %s  %-12s %s' % (tid, t['name'], t['desc']))
            _f = t['files']
            print('      文件: %s' % ('（运行时生成 520 行）' if _f is None else ', '.join(_f)))
            print()
        return 0

    if '--make' in sys.argv:
        i = sys.argv.index('--make')
        tid = sys.argv[i + 1]
        dest = sys.argv[i + 2]
        info = make_task(tid, dest)
        if info:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0

    print('用法：')
    print('  python framework_tax_tasks.py --list')
    print('  python framework_tax_tasks.py --make T1 D:/tmp/t1')
    return 0


if __name__ == '__main__':
    sys.exit(main())
