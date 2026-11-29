# -*- coding: utf-8 -*-
"""gate_budget_test.py —— 评审预算测试

★ 为什么做（第 2 步）：评审员中位 35.5K token、P90 134.8K。
  原因：read_artifact 把产物整份塞进 prompt（单文件最多 400K 字符，
  目录最多 40 文件 × 60K = 2.4M 字符）。

★ 判据三条：
  ① 小产物（< 预算）→ 给**全文**（评审质量不能降）
  ② 大目录（> 预算）→ 给**文件清单 + 每个文件开头**（能看清单挑）
  ③ 摘要里必须有「要看哪个文件的全文，请明确指定路径」这句
     （否则评审员不知道该干什么）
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

FAILED = []
QUIET = '--json' in sys.argv


def add(name, ok, detail=''):
    if not ok:
        FAILED.append(name)
        if not QUIET:
            print('  ✗ %-52s %s' % (name, detail))
    elif not QUIET:
        print('  ✓ %-52s %s' % (name, detail))


def main():
    if not QUIET:
        print('=' * 78)
        print('  评审证据预算测试')
        print('=' * 78)
        print()

    import orch_gate as G

    tmp = tempfile.mkdtemp(prefix='gate-budget-')
    try:
        # ---------- ① 小文件 → 全文 ----------
        small = os.path.join(tmp, 'small.py')
        body = 'def f():\n    return 42\n'
        io.open(small, 'w', encoding='utf-8').write(body)
        got = G.read_artifact(small)
        add('① 小文件 → 给全文', got == body,
            '%d 字符' % len(got))
        add('① 小文件没有「太大」字样', '太大' not in got)

        # ---------- ② 大目录 → 摘要 ----------
        bigdir = os.path.join(tmp, 'big')
        os.makedirs(bigdir, exist_ok=True)
        # 造 10 个文件 × 每份 ~40K 字符 = 400K，超过默认 200K 预算
        for i in range(10):
            p = os.path.join(bigdir, 'file%02d.py' % i)
            io.open(p, 'w', encoding='utf-8').write(
                '# 文件 %d 的开头\n' % i + ('x = 1\n' * 8000))
        total_bytes = sum(os.path.getsize(os.path.join(bigdir, f))
                          for f in os.listdir(bigdir))
        add('② 造的目录超预算', total_bytes > G.ARTIFACT_BUDGET,
            '%d 字节 vs 预算 %d' % (total_bytes, G.ARTIFACT_BUDGET))

        got2 = G.read_artifact(bigdir)
        add('② 大目录 → 走摘要', '超过预算' in got2,
            got2[:60].replace('\n', ' '))
        add('② 摘要里有文件清单（file00）', 'file00.py' in got2)
        add('② 摘要里有文件大小', '字节' in got2)
        add('② 摘要里有每个文件的开头',
            '文件 0 的开头' in got2 or 'x = 1' in got2)
        add('② ★ 摘要里有「要看哪个请指定」',
            '明确指定路径' in got2,
            '**评审员不知道该看哪个就废了**')
        add('② 摘要比全文短很多',
            len(got2) < total_bytes * 0.5,
            '%d 字符 vs 原 %d 字节' % (len(got2), total_bytes))

        # ---------- ③ 预算可调（环境变量）----------
        add('③ ARTIFACT_BUDGET 默认 200000',
            G.ARTIFACT_BUDGET == 200000,
            str(G.ARTIFACT_BUDGET))

        # ---------- ④ 小目录 → 全文（不误伤） ----------
        smalldir = os.path.join(tmp, 'small_dir')
        os.makedirs(smalldir, exist_ok=True)
        io.open(os.path.join(smalldir, 'a.py'), 'w',
                encoding='utf-8').write('A\n')
        io.open(os.path.join(smalldir, 'b.py'), 'w',
                encoding='utf-8').write('B\n')
        got4 = G.read_artifact(smalldir)
        add('④ 小目录 → 给全文（不误伤）',
            'A' in got4 and 'B' in got4 and '超过预算' not in got4,
            got4[:40].replace('\n', ' '))

        # ---------- ⑤ 单文件 400K 上限还在（没用摘要替代）----------
        big1 = os.path.join(tmp, 'big1.py')
        io.open(big1, 'w', encoding='utf-8').write('y = 2\n' * 100000)
        got5 = G.read_artifact(big1)
        add('⑤ 单个大文件仍走 400K 截断（不是摘要）',
            '只给了前 400' in got5,
            got5[-40:].replace('\n', ' '))

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if not QUIET:
        print()
        print('=' * 78)
    if FAILED:
        if not QUIET:
            print('  %d 项没通过：%s' % (len(FAILED), ', '.join(FAILED)))
        return 1
    print('  全过：12 项' if not QUIET else '12/12')
    return 0


if __name__ == '__main__':
    sys.exit(main())
