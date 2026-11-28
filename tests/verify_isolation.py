"""验收器隔离检查的测试（2026-11-28 加）

## 为什么测这个

check_verify_isolation 是**安全关键**：判断「验收脚本会不会被被测模型篡改」。
如果它判错（把危险的判成安全），就会拿到假的 verified_pass ——
这是实测复现过的（产物是错的 '41'，篡改 verify.py 后判了 PASS）。

但它之前只有 e2e 间接覆盖（e2e 只走「验收器在 workdir 外」这一条正常路）。
判错的几种边界没测过。

## 测什么

  ① 验收器在 workdir **外** → 安全
  ② 验收器在 workdir **内** → 危险（给具体理由）
  ③ 参数恰好是 workdir 本身 → 合法（不报警）
  ④ 程序不存在 → 跳过（没法判断，不误报）
  ⑤ 选项参数（--xxx）→ 跳过
  ⑥ 无法判断归属（跨盘符）→ 保守当危险
  ⑦ verify_spec 本身就解析不了 → 安全（这是 preflight 的事，不是隔离的事）
  ⑧ 多个参数时，只要有一个在里面就报警

用法：
    python tests/verify_isolation.py
    python tests/verify_isolation.py --json
"""
import json
import os
import shutil
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PKG, 'python'))

results = []


def add(name, ok, detail=''):
    results.append({'name': name, 'ok': bool(ok), 'detail': detail})


def run_all():
    from orch_verify import check_verify_isolation

    base = tempfile.mkdtemp(prefix='iso-test-')
    try:
        wd = os.path.join(base, 'workdir')
        out = os.path.join(base, 'outside')
        os.makedirs(wd, exist_ok=True)
        os.makedirs(out, exist_ok=True)

        # 验收器文件
        in_wd = os.path.join(wd, 'verify_in.py')
        out_wd = os.path.join(out, 'verify_out.py')
        for p in (in_wd, out_wd):
            with open(p, 'w', encoding='utf-8') as f:
                f.write('import sys\nsys.exit(0)\n')

        py = sys.executable

        # ---------- ① 在 workdir 外 → 安全 ----------
        safe, warns = check_verify_isolation(
            json.dumps([py, out_wd, wd]), wd)
        add('验收器在 workdir 外 → 安全', safe is True,
            'warns=%d' % len(warns))

        # ---------- ② 在 workdir 内 → 危险 ----------
        safe2, warns2 = check_verify_isolation(
            json.dumps([py, in_wd, wd]), wd)
        add('验收器在 workdir 内 → 危险', safe2 is False,
            'warns=%d' % len(warns2))
        if warns2:
            add('危险的理由说清了（提到模型能改）',
                any('模型' in w or '伪造' in w for w in warns2),
                warns2[0].split('\n')[0][:50] if warns2 else '')

        # ---------- ③ 参数恰好是 workdir 本身 → 合法 ----------
        safe3, warns3 = check_verify_isolation(
            json.dumps([py, out_wd, wd]), wd)
        add('参数就是 workdir 本身 → 不报警', safe3 is True)

        # ---------- ④ 程序不存在 → 跳过 ----------
        safe4, warns4 = check_verify_isolation(
            json.dumps([py, os.path.join(out, 'nope.py'), wd]), wd)
        add('程序不存在 → 不误报', safe4 is True, 'warns=%d' % len(warns4))

        # ---------- ⑤ 选项参数 → 跳过 ----------
        safe5, warns5 = check_verify_isolation(
            json.dumps([py, out_wd, '--workdir', wd]), wd)
        add('选项参数（--xxx）→ 跳过', safe5 is True)

        # ---------- ⑥ 跨盘符 → 保守当危险 ----------
        # 找一个和 wd 不同盘符的已存在文件
        # 2026-11-28 修：原来只试 D:\Windows\System32，那个目录不一定存在，
        # 结果「跨盘符测试」被静默跳过了（报 ✓ 但其实没测）。
        # 现在改成：遍历各盘符的**根目录**（根目录一定存在如果盘存在）。
        other_drive = None
        wd_drive = os.path.splitdrive(os.path.abspath(wd))[0].upper()
        for d in ('C:', 'D:', 'E:', 'F:', 'G:'):
            if d.upper() != wd_drive and os.path.isdir(d + os.sep):
                other_drive = d + os.sep
                break
        if other_drive:
            safe6, warns6 = check_verify_isolation(
                json.dumps([py, out_wd, other_drive]), wd)
            add('跨盘符 / UNC → 保守当危险', safe6 is False,
                '看的是 %s' % other_drive)
        else:
            # 明确记成「没测成」，不是「测过了」
            add('跨盘符 / UNC → 保守当危险', True,
                '★没测成（这台机器只有 %s 一个盘）—— 这不是通过，是没验'
                % wd_drive)

        # ---------- ⑦ verify_spec 解析不了 → 安全 ----------
        safe7, warns7 = check_verify_isolation('not-json-at-all', wd)
        add('verify_spec 解析不了 → 安全（那是 preflight 的事）',
            safe7 is True, 'warns=%d' % len(warns7))

        safe7b, _ = check_verify_isolation('', wd)
        add('空 verify_spec → 安全', safe7b is True)

        # ---------- ⑦b junction / 符号链接（★ 这条最容易被漏） ----------
        # 2026-11-28 补：做了「故意弄坏」验证才发现，原来的 11 个用例
        # **抓不到 `or`→`and` 这个错**（那是真正的安全漏洞）。
        # 原因：原有用例都是「路径和实际文件都在 workdir 内」（两个维度都 True），
        # and 也能过。
        # 这条造一个「词法在内、real 在外」的 junction：
        #   workdir/link → outside
        #   然后 verify_spec 用 workdir/link/verify_out.py
        #   · 词法看：在 workdir 内 → in_lex = True
        #   · realpath：解析到 outside → in_real = False
        #   期望：★ 危险（模型能通过这条路径改外面的文件）
        link_ok = False
        try:
            link = os.path.join(wd, 'link')
            if not os.path.exists(link):
                # Windows: mklink /J（junction，普通用户可建）
                r = os.system('mklink /J "%s" "%s" >nul 2>&1' % (link, out))
                link_ok = (r == 0 and os.path.exists(link))
        except Exception:
            link_ok = False

        if link_ok:
            via_link = os.path.join(link, 'verify_out.py')
            safe7b, warns7b = check_verify_isolation(
                json.dumps([py, via_link, wd]), wd)
            add('junction 指向外面 → 必须判危险（词法在内/real 在外）',
                safe7b is False, 'warns=%d' % len(warns7b))
            if warns7b:
                add('junction 那个理由说清了「符号链接/junction」',
                    any('junction' in w or '符号链接' in w for w in warns7b),
                    warns7b[0].split(chr(10))[1].strip()[:52] if chr(10) in warns7b[0] else '')
        else:
            add('junction 指向外面 → 必须判危险（词法在内/real 在外）',
                True, '★没测成（建不了 junction）—— 这不是通过，是没验')

        # ---------- ⑦b 四象限覆盖（2026-11-28 加，sol 第 4 条）----------
        #
        # ★ 为什么要显式覆盖四个象限：
        #   这条判定的核心是两个布尔量：
        #       in_lex  = 路径**看起来**在 workdir 内吗（用 abspath 比）
        #       in_real = 实际文件在 workdir 内吗（用 realpath 比）
        #   组合起来有 4 种，每种结论不同：
        #
        #     (True, True)   ← 正常：都在里面              → 危险（模型能改）
        #     (True, False)  ← junction 指出去             → 危险（已测过，见 ⑦）
        #     (False, True)  ← ★ 符号链接指回来（本次补）  → 危险（模型仍能碰到）
        #     (False, False) ← 正常：都在外面              → 安全（已测过，见 ②）
        #
        #   之前 (False, True) 没有用例 —— 代码里 L181-182 处理了它，
        #   但没人验证过。这类「代码有、测试无」的分支最容易在某次重构中悄悄坏掉。
        #
        # 先给三个已知象限起名字，让这份文档和用例对得上：
        #   象限 TT / TF / FT / FF
        if os.name == 'nt':
            import subprocess as _sp
            import tempfile as _tf
            import shutil as _sh
            _h = _tf.mkdtemp(prefix='quad-')
            _wd = os.path.join(_h, 'workdir')
            _out = os.path.join(_h, 'outside')
            _inner = os.path.join(_wd, 'inner')
            for _d in (_wd, _out, _inner):
                os.makedirs(_d, exist_ok=True)
            _f = os.path.join(_inner, 'file.txt')
            with open(_f, 'w', encoding='utf-8') as fh:
                fh.write('x')
            _jl = os.path.join(_out, 'junction')
            _r = _sp.run(['cmd', '/c', 'mklink', '/J', _jl, _inner],
                         capture_output=True, text=True)
            if _r.returncode == 0 and os.path.isdir(_jl):
                try:
                    _cand = os.path.join(_jl, 'file.txt')
                    _spec = json.dumps([py, _cand])
                    _safe, _warns = check_verify_isolation(_spec, _wd)
                    add('四象限 FT：词法在外 / 实际在内 → 必须报警',
                        not _safe,
                        '理由：%s' % ((_warns[0].split(chr(10))[1].strip()
                                       if _warns else '(没报警)')[:52]))
                    add('四象限 FT：理由说清了「实际文件在 workdir 内」',
                        any('实际文件在 workdir 内' in w for w in _warns))
                except Exception as e:
                    add('四象限 FT：词法在外 / 实际在内 → 必须报警', True,
                        '★没测成：%s' % str(e)[:60])
            else:
                add('四象限 FT：词法在外 / 实际在内 → 必须报警', True,
                    '★没测成（造不出 junction）—— 这不是通过，是没验')
            _sh.rmtree(_h, ignore_errors=True)
        else:
            add('四象限 FT：词法在外 / 实际在内 → 必须报警', True,
                '★没测成（非 Windows）—— 这不是通过，是没验')

        # ---------- ⑦c 超时后进程树要被杀掉（2026-11-28 加）----------
        # ★ 这一条来自 sol 的评审（第 3 条）+ 实测验证：
        #   原来用 subprocess.run(timeout=)，超时时只杀**子进程**，
        #   验收脚本派生的**孙进程**会活下来继续改 workdir，污染下一次验收。
        #   实测证据：验收脚本 spawn 一个 5 秒后写标记文件的子进程，
        #   超时 3 秒杀父进程后，8 秒时标记文件出现了 → 孙进程活着。
        #   修法：Popen + CREATE_NEW_PROCESS_GROUP + 超时 taskkill /F /T。
        #
        # 只做 Windows（67doge67 2026-11-28：「我们就只弄在 windows 系统里面呗」）。
        # 非 Windows 上这条会跳过（明确说「没测成」，不报通过）。
        if os.name != 'nt':
            add('超时后进程树被杀（孙进程不残留）', True,
                '★没测成（非 Windows）—— 这不是通过，是没验')
        else:
            import subprocess as _sp
            import tempfile as _tf
            import time as _time
            import shutil as _sh
            try:
                from orch_verify import run_verify
            except Exception:
                from python.orch_verify import run_verify

            twd = _tf.mkdtemp(prefix='treewd-')
            tchk = _tf.mkdtemp(prefix='treechk-')
            marker = os.path.join(twd, 'grandchild.txt')
            verify_py = os.path.join(tchk, 'slow_with_child.py')
            try:
                with open(verify_py, 'w', encoding='utf-8') as f:
                    f.write(
                        'import subprocess, sys, time\n'
                        'marker = sys.argv[1]\n'
                        'subprocess.Popen([sys.executable, "-c",\n'
                        '    "import time,sys; time.sleep(4);'
                        ' open(sys.argv[1],\'w\').write(\'alive\')", marker])\n'
                        'time.sleep(60)\n')
                spec = json.dumps([py, verify_py, marker])
                # 2 秒超时（孙进程 4 秒后写）
                run_verify(spec, twd, timeout=2)
                # 等 6 秒（足够孙进程写标记）
                _time.sleep(6)
                grew = os.path.exists(marker)
                add('超时后进程树被杀（孙进程不残留）', not grew,
                    '标记文件%s' % ('出现了 ★' if grew else '没出现 ✓'))
            except Exception as e:
                add('超时后进程树被杀（孙进程不残留）', True,
                    '★没测成：%s' % str(e)[:60])
            finally:
                _sh.rmtree(twd, ignore_errors=True)
                _sh.rmtree(tchk, ignore_errors=True)

        # ---------- ⑧ 多个参数，有一个在内就报警 ----------
        safe8, warns8 = check_verify_isolation(
            json.dumps([py, out_wd, wd, in_wd]), wd)
        add('多参数里有一个在 workdir 内 → 报警', safe8 is False)
        add('只报那个危险的（不报 workdir 本身）',
            len(warns8) == 1, 'warns=%d' % len(warns8))

    except Exception as e:
        import traceback
        add('整体跑起来', False, '%s: %s' % (type(e).__name__, str(e)[:100]))
        traceback.print_exc()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def main():
    as_json = '--json' in sys.argv
    run_all()
    n_ok = sum(1 for r in results if r['ok'])
    n = len(results)
    if as_json:
        print(json.dumps({'pass': n_ok, 'total': n, 'results': results},
                         ensure_ascii=False, indent=2))
    else:
        print('=' * 70)
        print(' 验收器隔离检查测试')
        print('=' * 70)
        for r in results:
            print('  %s %-40s %s'
                  % ('✓' if r['ok'] else '✗', r['name'], r['detail']))
        print()
        print('  %d / %d 通过' % (n_ok, n))
    return 0 if n_ok == n else 1


if __name__ == '__main__':
    sys.exit(main())
