# -*- coding: utf-8 -*-
r"""orch_verify_selfcheck.py —— 检查「你的验收器挡不挡得住坏产物」

## 为什么有这个脚本

`dsh-orch` 的整套价值压在一个前提上：**你的验收命令是对的**。

`verified_pass` 只代表「你写的那个命令退出码 0」。
如果你的验收脚本本身太松（断言写太浅、只测 happy path、甚至 `sys.exit(0)`），
它会老老实实报 `verified_pass`，而产物可能是错的。

**插件不防这个，也防不了** —— 只有你能验证你自己的尺子。

但这个「验证」可以机械化，不用靠自觉。

## 它做什么

对**你自己的**验收命令做突变测试（和 `tests/mutation.py` 对自己做的是一回事）：

    ① 备份你的产物
    ② 换成「明确的坏版本」
    ③ 跑你的验收命令
    ④ **期望它变红**
    ⑤ 恢复你的产物

如果某一轮它**绿了**，说明：

    ★ 你的尺子挡不住这种错 —— 那在这种情况下 verified_pass 不可信。

三种坏版本（每一轮单独测）：

    · 空      空文件 / 空目录        —— 尺子该拒绝「什么都没有」
    · 假内容  能跑但什么都不做的东西  —— 尺子该拒绝「假的实现」
    · 删一半  去掉后半部分            —— 尺子该拒绝「不完整」

## 用法

    # 产物是单个文件
    python orch_verify_selfcheck.py \
        --verify '["python","D:/checks/v.py","D:/work/out"]' \
        --artifact D:/work/out/answer.txt \
        --workdir D:/work/out

    # 产物是一个目录（脚本会拿目录里第一个文件当靶子）
    python orch_verify_selfcheck.py \
        --verify '["python","D:/checks/v.py"]' \
        --artifact D:/work/out \
        --workdir D:/work/out

    # 只测一种
    python orch_verify_selfcheck.py ... --kinds empty,truncate

## 退出码

    0   三种坏版本**全部**让验收器变红（尺子够硬）
    1   至少有一种没让验收器变红（尺子有洞）
    2   参数不对 / 跑不起来

## 它不做什么

    · 不改你的验收命令（只跑它）
    · 不改你的产物内容以外的东西
    · **跑之前一定备份、跑之后一定恢复**（包括异常退出）
    · 不做「语义级的坏产物」（比如「逻辑正确但性能差」）——
      那种只有你能判断，机器造不出来
"""
import argparse
import io
import json
import os
import shutil
import sys
import tempfile
import time

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
# orch_verify.py 在 python/ 子目录里（插件根目录只放入口脚本）
PY_DIR = os.path.join(HERE, 'python')
for _p in (HERE, PY_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

results = []


def add(kind, ok, detail=''):
    results.append({'kind': kind, 'ok': bool(ok), 'detail': detail})
    print('  %s %-10s %s' % ('✓' if ok else '★', kind, detail[:88]))


def _run_verify(spec, workdir, timeout):
    """调 orch_verify.run_verify —— 和插件内部走同一条路。"""
    import orch_verify
    return orch_verify.run_verify(spec, workdir, timeout=timeout)


def _pick_target(artifact):
    """产物可能是文件，也可能是目录 —— 返回一个可改写的文件路径。

    目录的情况：拿目录里一个**源码文件**当靶子。
    （只测一个文件不等于测全目录，但比不测强，而且不会破坏一堆东西）

    ★ 2026-11-29 修（实测出来的 bug）：
      原来按 `sorted(files)` 拿第一个「能当文本读」的文件。
      但 orch_deliver 跑完会在 workdir 里写
        .deliver_report_deepseek_deepseek-chat_xxx.json
      因为 '.' < 'c' 排在 calc.py 前面 → 它改的是那个 JSON 报告，
      不是真正的产物 → 三种突变全部「仍绿」→ 误判「你的尺子挡不住」。

      现在：
        ① 跳过以 '.' 开头的隐藏文件（报告、缓存、git 相关）
        ② **优先**源码文件（.py/.js/.ts/... ），而不是任意文本
        ③ 没源码才退回「第一个非隐藏文本文件」
    """
    if os.path.isfile(artifact):
        return artifact
    if not os.path.isdir(artifact):
        return None

    SRC_EXT = ('.py', '.js', '.mjs', '.ts', '.tsx', '.jsx', '.go',
               '.rs', '.java', '.c', '.h', '.cpp', '.hpp', '.cs',
               '.rb', '.php', '.sh', '.ps1', '.sql', '.lua', '.kt')

    cand_src = []
    cand_any = []
    for root, dirs, files in os.walk(artifact):
        dirs[:] = [d for d in dirs if d not in ('.git', '__pycache__',
                                                'node_modules', '.orch-audit')]
        for f in sorted(files):
            # ① 跳过隐藏文件
            if f.startswith('.'):
                continue
            p = os.path.join(root, f)
            try:
                io.open(p, encoding='utf-8', errors='ignore').read(4096)
            except Exception:
                continue
            # ② 源码优先
            if f.lower().endswith(SRC_EXT):
                cand_src.append(p)
            else:
                cand_any.append(p)

    if cand_src:
        return sorted(cand_src)[0]
    if cand_any:
        return sorted(cand_any)[0]
    return None


def main():
    ap = argparse.ArgumentParser(
        description='检查「你的验收器挡不挡得住坏产物」'
                    '（对验收命令做突变测试）')
    ap.add_argument('--verify', required=True,
                    help='你的验收命令（JSON 数组或字符串，和 orch_deliver 一样）')
    ap.add_argument('--artifact', required=True,
                    help='产物在哪（单个文件或目录）')
    ap.add_argument('--workdir', default=None,
                    help='验收命令的工作目录（默认 = artifact 所在目录）')
    ap.add_argument('--kinds', default='empty,fake,truncate',
                    help='测哪几种坏版本（默认全测）')
    ap.add_argument('--timeout', type=int, default=120)
    ap.add_argument('--json', action='store_true', help='机器读')
    a = ap.parse_args()

    # ---------- 解析参数 ----------
    art = os.path.abspath(a.artifact)
    if not os.path.exists(art):
        sys.stderr.write('产物不存在: %s\n' % art)
        return 2
    wd = a.workdir or (art if os.path.isdir(art) else os.path.dirname(art))
    if not os.path.isdir(wd):
        sys.stderr.write('workdir 不存在: %s\n' % wd)
        return 2

    target = _pick_target(art)
    if not target:
        sys.stderr.write(
            '没找到可当靶子的文本文件（产物是 %s）\n'
            '提示：--artifact 可以指向具体那个文件\n' % art)
        return 2

    kinds = [k.strip() for k in a.kinds.split(',') if k.strip()]
    valid = {'empty', 'fake', 'truncate'}
    bad_kinds = [k for k in kinds if k not in valid]
    if bad_kinds:
        sys.stderr.write('未知的 kinds: %s（可选：%s）\n'
                         % (', '.join(bad_kinds), ', '.join(sorted(valid))))
        return 2

    print('=' * 76)
    print(' 验收器自检：你的尺子挡不挡得住坏产物')
    print('=' * 76)
    print('  验收命令: %s' % a.verify[:90])
    print('  产物靶子: %s' % target)
    print('  工作目录: %s' % wd)
    print('  测哪几种: %s' % ', '.join(kinds))
    print()

    # ---------- 先跑一次「原样」—— 它必须是绿的，否则后面没意义 ----------
    t0 = time.time()
    r0 = _run_verify(a.verify, wd, a.timeout)
    print('  【基线】原样跑一次 → %s（%.1f 秒）'
          % (r0.get('status'), time.time() - t0))
    if r0.get('status') != 'verified_pass':
        print()
        print('  ★ 原样就不过 —— 那说明你的产物/验收命令现在就有问题。')
        print('    先把它们弄成绿的，再来测「尺子硬不硬」。')
        print('    详情：%s' % (r0.get('reason') or
                               (r0.get('stderr') or '')[:200]))
        return 2
    print('  → 基线绿，可以开始突变')
    print()

    # ---------- 备份 ----------
    orig_bytes = io.open(target, 'rb').read()
    bak = os.path.join(tempfile.gettempdir(),
                       'selfcheck-%d.bak' % os.getpid())
    io.open(bak, 'wb').write(orig_bytes)
    print('  已备份原产物（%d 字节）到 %s' % (len(orig_bytes), bak))
    print()

    def restore():
        io.open(target, 'wb').write(orig_bytes)

    # ---------- 逐个 kinds ----------
    try:
        for kind in kinds:
            if kind == 'empty':
                io.open(target, 'w', encoding='utf-8', newline='\n').write('')
            elif kind == 'fake':
                # 「能跑但什么都不做」的文本版本：
                # 如果原文件像 Python，就写成 assert True；否则写一句 ok
                if target.endswith('.py'):
                    io.open(target, 'w', encoding='utf-8',
                            newline='\n').write(
                        '# 自检用的假实现：什么都不做，但语法正确\n'
                        'def _nothing(*a, **k):\n'
                        '    return None\n')
                else:
                    io.open(target, 'w', encoding='utf-8',
                            newline='\n').write('ok\n')
            elif kind == 'truncate':
                half = orig_bytes[:max(1, len(orig_bytes) // 2)]
                io.open(target, 'wb').write(half)

            r = _run_verify(a.verify, wd, a.timeout)
            st = r.get('status')
            # 期望：verified_fail（尺子拒绝了）
            # 格外注意：unverified 也不算「挡住」—— 那是验收器自己出事
            ok = (st == 'verified_fail')
            if ok:
                add(kind, True, '验收器变红（正确）')
            elif st == 'verified_pass':
                add(kind, False,
                    '★ 验收器**仍然绿** —— 你的尺子挡不住这种错')
            else:
                add(kind, False,
                    '验收器报 %s（既不是拒绝也不是通过）—— 检查你的验收器'
                    % st)
            restore()
    finally:
        # 无论如何都恢复（这条比什么都重要）
        try:
            restore()
        except Exception:
            pass
        try:
            os.remove(bak)
        except Exception:
            pass

    # ---------- 结论 ----------
    n_ok = sum(1 for x in results if x['ok'])
    n_all = len(results)
    print()
    print('=' * 76)
    if a.json:
        print(json.dumps({'ok': n_ok == n_all, 'results': results},
                         ensure_ascii=False, indent=2))
        return 0 if n_ok == n_all else 1

    print('  %d / %d 种坏产物被你的验收器挡住了' % (n_ok, n_all))
    if n_ok == n_all:
        print()
        print('  ✓ 你的尺子够硬：这三种明显的坏产物它都能拒绝。')
        print('    （这不代表它挡得住「逻辑正确但不对」的产物 ——'
              '那种只有你能判断）')
    else:
        bad = [x['kind'] for x in results if not x['ok']]
        print()
        print('  ★ 有洞：%s' % ', '.join(bad))
        print()
        print('    意思是：如果模型交了一个「%s」的产物，'
              % ' / '.join(bad))
        print('    你的验收器会报 verified_pass —— 而它其实是坏的。')
        print()
        print('    怎么补：')
        if 'empty' in bad:
            print('      · 空：验收器至少要检查「产物存在且非空」')
        if 'fake' in bad:
            print('      · 假内容：验收器要有**具体断言**'
                  '（不能只检查「能跑」）')
        if 'truncate' in bad:
            print('      · 删一半：验收器要检查**完整性**'
                  '（关键字段/全部输出/文件数）')
    print('=' * 76)
    return 0 if n_ok == n_all else 1


if __name__ == '__main__':
    sys.exit(main())
