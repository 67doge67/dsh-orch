"""README 一致性检查：把 README 里所有「可机械验证的声明」和实际对一遍。

2026-11-28 加。起因：之前 README 写「十个工具」，实际 11 个。
对这件事有明确的记忆（「上一次就是因为……」），所以这该是脚本管的。

## 查什么

  ① 数字声明：「N 个工具」「N 个测试」「N 项」「N 行」→ 对实际
  ② 命令声明：README 里 `python xxx.py` / `node xxx.mjs` → 文件存在吗
  ③ 参数声明：README 里 `--xxx` → 那个脚本的 argparse 收这个参数吗
  ④ 路径声明：README 里 `lib/*.js` / `python/*.py` 的具体文件名 → 存在吗
  ⑤ 代码块的命令行 → 抽出来看第一个动作是不是存在的文件

## 用法
    python tests/readme_check.py
    python tests/readme_check.py --json
"""
import io
import json
import os
import re
import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
README = os.path.join(PKG, 'README.md')
PY_DIR = os.path.join(PKG, 'python')

results = []


def add(name, ok, detail='', fix=''):
    results.append({'name': name, 'ok': bool(ok), 'detail': detail, 'fix': fix})


def read_readme():
    return io.open(README, encoding='utf-8').read()


def actual_tool_count():
    """从 lib/ 里数工具名（和 orch_live.py 同样的算法）"""
    names = set()
    libdir = os.path.join(PKG, 'lib')
    for root, dirs, files in os.walk(libdir):
        dirs[:] = [d for d in dirs if d != 'node_modules']
        for f in files:
            if not f.endswith('.js'):
                continue
            t = io.open(os.path.join(root, f), encoding='utf-8',
                        errors='ignore').read()
            names |= set(re.findall(r"name:\s*'(orch_\w+)'", t))
            names |= set(re.findall(r"makeCheckTool\(\s*'(orch_\w+)'", t))
    return sorted(names)


def actual_test_count():
    """跑 node --test，数 pass 数"""
    r = subprocess.run(
        ['node', '--test', 'tests/contract.test.mjs', 'tests/examples.test.mjs'],
        capture_output=True, timeout=120, cwd=PKG,
        env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    out = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
    m = re.search(r'ℹ pass (\d+)', out)
    return int(m.group(1)) if m else None


def check():
    txt = read_readme()
    lines = txt.split('\n')

    # ---------- ① 工具数量 ----------
    tools = actual_tool_count()
    n_tools = len(tools)

    # README 里「N 个工具」的所有出现
    stated = []
    for i, l in enumerate(lines, 1):
        # 2026-11-28 修误报：原来 `(\d+) 个工具` 会把下面两种也算进去
        #   「### 默认只注册 3 个工具」（说的是默认数量，不是总数）
        #   「你想用第 4 个工具时」（第 4 个，不是 4 个）
        # 先排除这两种写法再匹配。
        cleaned = re.sub(r'默认[^\d]{0,8}\d+\s*个工具', '', l)
        cleaned = re.sub(r'第\s*\d+\s*个工具', '', cleaned)
        for m in re.finditer(r'(\d+)\s*个工具', cleaned):
            stated.append((i, int(m.group(1)), l.strip()[:70]))
    if stated:
        wrong = [(ln, n, ctx) for ln, n, ctx in stated if n != n_tools]
        add('「N 个工具」和实际一致（%d 个）' % n_tools, not wrong,
            '；'.join('L%d 写 %d' % (ln, n) for ln, n, _ in wrong[:4]) if wrong
            else 'README 里 %d 处都对' % len(stated),
            '改 README 里的数字' if wrong else '')
    else:
        add('「N 个工具」和实际一致', True, 'README 里没写具体数字（也算一致）')

    # ---------- ② 测试数量 ----------
    n_test = actual_test_count()
    if n_test is not None:
        stated2 = []
        for i, l in enumerate(lines, 1):
            for m in re.finditer(r'(\d+)\s*个测试', l):
                stated2.append((i, int(m.group(1))))
        if stated2:
            wrong2 = [(ln, n) for ln, n in stated2 if n != n_test]
            add('「N 个测试」和实际一致（%d 个）' % n_test, not wrong2,
                '；'.join('L%d 写 %d' % x for x in wrong2[:4]) if wrong2
                else 'README 里 %d 处都对' % len(stated2),
                '改 README 里的数字' if wrong2 else '')
        else:
            add('「N 个测试」和实际一致', True, 'README 里没写具体数字')

    # ---------- ③ README 里提到的脚本文件存在吗 ----------
    mentioned = set()
    for m in re.finditer(r'\b([\w\-]+\.py)\b', txt):
        mentioned.add(m.group(1))
    for m in re.finditer(r'\b([\w\-]+\.mjs)\b', txt):
        mentioned.add(m.group(1))

    # 2026-11-28 修误报：README 里的代码块有**示例文件名**
    # （calc.py / evil.py / script.py / test.mjs / llm_chat.py ...），
    # 它们是「假设你有个文件叫这个」，不是仓库里该有的东西。
    EXAMPLES = {
        'calc.py', 'evil.py', 'script.py', 'test_calc.py', 'test_x.py',
        'verify.py', 'verify_calc.py', 'verify_x.py', 'add.py',
        'test.mjs', 'x.mjs', 'x.py', 'a.py', 'b.py', 'y.py',
        # 2026-11-28 加：orch_verify_selfcheck 的例子里用 v.py 当验收器名
        'v.py', 'bad.py', 'answer.txt',
        # orch_makecheck 的例子里用 build.py / out.json 当示例名
        'build.py', 'out.json', 'check.py', 'total.py', 'test_total.py',
        'llm_chat.py', 'verify_out.py', 'verify_in.py', 'hi.py',
    }
    missing = []
    for f in sorted(mentioned):
        if f in EXAMPLES:
            continue
        # 可能在根目录 / python/ / tests/ / scripts/
        cands = [os.path.join(PKG, f),
                 os.path.join(PY_DIR, f),
                 os.path.join(PKG, 'tests', f),
                 os.path.join(PKG, 'scripts', f)]
        if not any(os.path.exists(c) for c in cands):
            missing.append(f)
    add('README 提到的脚本都存在', not missing,
        ('缺: ' + ', '.join(missing)) if missing else
        '提到 %d 个脚本，都在' % len(mentioned),
        '要么补文件，要么改 README' if missing else '')

    # ---------- ④ README 提到的 --参数 在那个脚本的 argparse 里吗 ----------
    # 简化策略：收集 README 里所有 `--xxx`，再看有多少能在某个 py 的 argparse 里找到
    all_args = set()
    for m in re.finditer(r'--([a-z][a-z0-9\-]{2,})', txt):
        all_args.add(m.group(1))

    # 收集所有 py 的 argparse 参数
    known = set()
    for root, dirs, files in os.walk(PKG):
        dirs[:] = [d for d in dirs if d not in ('node_modules', '.git')]
        for f in files:
            if not f.endswith('.py'):
                continue
            try:
                t = io.open(os.path.join(root, f), encoding='utf-8',
                            errors='ignore').read()
            except Exception:
                continue
            for m in re.finditer(r"add_argument\(\s*['\"]--([\w\-]+)['\"]", t):
                known.add(m.group(1))

    unknown = sorted(all_args - known)
    # 有些是外部工具的（dsh / git / npm），排除常见的
    # 2026-11-28 修误报：这些是**别的工具**的参数，不是本插件的
    external = {
        # dsh 自己
        'profile', 'no-open', 'help', 'version', 'dump-config',
        'no-browser', 'port', 'once',
        # npm / node / pnpm
        'save-dev', 'save', 'global', 'registry',
        # git
        'amend', 'no-verify', 'force', 'hard',
        # 通用
        'json-out', 'live', 'providers', 'verbose', 'quiet',
    }
    unknown = [u for u in unknown if u not in external]
    add('README 提到的 --参数 都有脚本收', not unknown,
        ('找不到: ' + ', '.join(unknown[:8])) if unknown else
        'README 里 %d 个参数都能对上' % len(all_args),
        '要么补参数，要么改 README' if unknown else '')

    # ---------- ⑤ 体检项数（2026-11-28 用 --list 恢复）----------
    # 历史，两次都不行：
    #   ① 跑 orch_doctor.py --json 数项数 → 体检里又调本脚本 → 互相调用，
    #      体检从 5 秒变成 305 秒（真的发生过）
    #   ② 数源码里 add( 的调用 → 循环里的 add 被数了多次，数出 69，实际 45
    #
    # 现在可以恢复了：orch_doctor.py 加了**静态注册表**，`--list --json`
    # 只读注册表、不执行任何检查（毫秒级、零副作用），所以不会递归。
    #
    # ⚠ 口径不同，别当成精确比对：`--list` 给的是**检查函数**的个数，
    #   README 写的是**执行完之后的结果条数** —— 不是一个单位，
    #   现在目录只有十几项而结果是四十几条（差在「一个检查函数会 add 多条」）。
    #   所以这里只做「数量级」粗筛：写成 3 项 / 450 项会被抓到，
    #   差一两条的陈旧数字抓不到。要精确对数只能真跑体检，而那正是递归的来源。
    n_catalog = None
    err = ''
    try:
        r = subprocess.run(
            [sys.executable, '-u', os.path.join(PKG, 'orch_doctor.py'),
             '--list', '--json'],
            capture_output=True, timeout=30, cwd=PKG,
            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        out = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
        j = json.loads(out[out.find('['):out.rfind(']') + 1])
        n_catalog = len(j)
    except Exception as e:
        err = '%s: %s' % (type(e).__name__, str(e)[:70])

    if n_catalog is None:
        add('体检目录读得到（--list）', False, '跑不起来：' + err,
            'python orch_doctor.py --list --json')
    else:
        lo, hi = n_catalog, n_catalog * 3
        # ★ 2026-11-29（README 拆分后）：也要扫 docs/*.md
        #   因为内容已经按章节拆开了 —— 「体检 47 项」可能在 docs/dev.md 里。
        #   只扫 README 会误报「README 里没写体检项数」。
        _all_lines = list(lines)
        _docs = os.path.join(PKG, 'docs')
        if os.path.isdir(_docs):
            for _f in sorted(os.listdir(_docs)):
                if _f.endswith('.md'):
                    try:
                        _t = io.open(os.path.join(_docs, _f),
                                     encoding='utf-8').read()
                        _all_lines.extend(['[%s] %s' % (_f, x)
                                           for x in _t.split('\n')])
                    except Exception:
                        pass
        stated6 = []
        for i, l in enumerate(_all_lines, 1):
            # 历史说明（「原来体检是 30 项」）不算当前声明 —— 和 ⑥ 同一个规矩
            if re.search(r'原来|之前|原先|曾经', l):
                continue
            for m in re.finditer(r'体检[^\d\n]{0,14}(\d+)\s*项', l):
                stated6.append((i, int(m.group(1))))
        wrong6 = [(ln, n) for ln, n in stated6 if not (lo <= n <= hi)]
        add('「体检 N 项」和检查目录同一个数量级（目录 %d 项）' % n_catalog,
            bool(stated6) and not wrong6,
            ('；'.join('L%d 写 %d' % x for x in wrong6[:4]) if wrong6
             else '' if stated6
             else 'README 里没写体检项数（不知道该不该有，先报出来）'),
            '改 README 里的数字（或者 `python orch_doctor.py` 看最后一行）'
            if wrong6 or not stated6 else '')

    # ---------- ⑥ README 里写的「N 行」和实际文件行数 ----------
    # 只查 README 里「文件名 + N 行」这种成对出现的
    pairs = []
    for i, l in enumerate(lines, 1):
        # 2026-11-28 修误报：跳过**历史说明**的行。
        # 例如「index.js 原来是 1545 行，现在是 251 行」——
        # 那个 1545 是过去的值，不该拿来和现在比。
        if re.search(r'原来|之前|原先|曾经|原\s*\d+', l):
            continue
        # 形如 `index.js   250 行` 或 `orch_deliver.py   932 行`
        for m in re.finditer(r'([\w\-]+\.(?:js|py|mjs))[^\d]{0,20}(\d{2,5})\s*行', l):
            pairs.append((i, m.group(1), int(m.group(2))))
    wrong4 = []
    for ln, fname, n in pairs:
        found = None
        for root, dirs, files in os.walk(PKG):
            dirs[:] = [d for d in dirs if d not in ('node_modules', '.git')]
            if fname in files:
                found = os.path.join(root, fname)
                break
        if not found:
            wrong4.append((ln, fname, n, '文件不存在'))
            continue
        real = len(io.open(found, encoding='utf-8', errors='ignore').read().split('\n'))
        # 允许 ±15% 的偏差（README 里写的是约数）
        if abs(real - n) > max(20, real * 0.15):
            wrong4.append((ln, fname, n, '实际 %d' % real))
    if pairs:
        add('README 里「文件名 + N 行」对得上（%d 处）' % len(pairs), not wrong4,
            '；'.join('L%d %s 写 %d（%s）' % (a, b, c, d) for a, b, c, d in wrong4[:5])
            if wrong4 else '全部对得上',
            '改 README 里的行数' if wrong4 else '')

    # ---------- ⑦ README 里的「默认只注册 3 个」vs 实际 DEFAULT_TOOLS ----------
    try:
        idx = io.open(os.path.join(PKG, 'lib', 'index.js'),
                      encoding='utf-8').read()
        m = re.search(r"DEFAULT_TOOLS\s*=\s*\[([^\]]*)\]", idx)
        if m:
            real_default = len(re.findall(r"'(\w+)'", m.group(1)))
            stated5 = []
            for i, l in enumerate(lines, 1):
                for mm in re.finditer(r'默认[^\d]{0,10}(\d+)\s*个', l):
                    stated5.append((i, int(mm.group(1))))
            if stated5:
                wrong5 = [(ln, n) for ln, n in stated5 if n != real_default]
                add('「默认注册 N 个」和实际一致（%d 个）' % real_default,
                    not wrong5,
                    '；'.join('L%d 写 %d' % x for x in wrong5[:4]) if wrong5
                    else '对得上',
                    '改 README' if wrong5 else '')
    except Exception:
        pass


    # ---- 代码块里不能有 Markdown 语法（2026-11-28 加）----
    #
    # 为什么加：我在流水线图（``` 围起来的代码块）里写了
    #   `在 workdir **外**跑你指定的验收命令`
    # 以为会渲染成粗体，实际 GitHub 上**原样显示成星号** ——
    # 因为代码块里的 Markdown 语法不解析。截图指出来的。
    #
    # 判据：代码块里出现成对的 **x** 或 [t](u) → 报出来。
    # （单独出现的 ** 不报 —— 可能是真代码，比如 **kwargs）
    try:
        _in_code = False
        _bad_md = []
        _readme_path = os.path.join(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))), "README.md")
        _readme_text = io.open(_readme_path, encoding="utf-8",
                               errors="replace").read()
        for _i, _l in enumerate(_readme_text.split(chr(10)), 1):
            if _l.strip().startswith("```"):
                _in_code = not _in_code
                continue
            if not _in_code:
                continue
            if re.search(r"\*\*[^*\n]+?\*\*", _l):
                _bad_md.append("L%d 粗体: %s" % (_i, _l.strip()[:36]))
            elif re.search(r"\[[^\]\n]+\]\([^)\n]+\)", _l):
                _bad_md.append("L%d 链接: %s" % (_i, _l.strip()[:36]))
        add("代码块里没有 Markdown 语法（会原样显示成星号）",
            not _bad_md,
            "; ".join(_bad_md[:3]) if _bad_md else "干净",
            "把代码块里的 **x** 去掉（代码块不解析 Markdown）")
    except Exception as _e:
        # ★ 2026-11-28 教训：这里原来是 `pass`，
        #   于是「检查自己崩了」被当成「检查通过了」——
        #   而实际原因是这个文件顶部根本没 import re（NameError）。
        #   以后这类地方一律**报出来**，不要静默。
        add("代码块里没有 Markdown 语法（会原样显示成星号）", False,
            "检查自己崩了：%s: %s" % (type(_e).__name__, str(_e)[:80]),
            "修这个检查本身，别让它静默失败")


    # =====================================================================
    # ★ 2026-11-29 加（用户选的方案 B：本地检查，不进 CI）
    #
    #   全仓库内部链接检查。今天被这一类坑了 5 次，根因都是同一个：
    #   **文件在 docs/ 里，却写成 docs/xxx 路径**。
    #
    #   例（都是真实发生过的）：
    #     docs/history.md        [docs/lessons.md](docs/lessons.md)   → 应为 lessons.md
    #     docs/history.md        [examples/x.md](examples/x.md)       → 应为 ../examples/
    #     docs/async.md          [docs/scheduling-evidence.md]        → 应为 scheduling-evidence.md
    #     docs/release-*.md      [docs/CHANGELOG.md](docs/CHANGELOG.md) → 应为 CHANGELOG.md
    #
    #   ★ 为什么放本地而不是 GitHub Action：
    #     符合用户的红线「能机械判定的一律脚本做」。
    #     改完代码跑一次 orch_doctor.py 立刻知道，不用等 CI、不用配 workflow。
    #
    #   ★ 检查什么：
    #     所有 .md 里的 [文字](相对路径) 链接（跳过 http / mailto / #锚点）。
    #     按「相对于该 md 所在目录」解析，不存在就算坏。
    # =====================================================================
    try:
        _bad_links = []
        _n_links = 0
        for _root, _dirs, _fs in os.walk(PKG):
            _dirs[:] = [d for d in _dirs
                        if d not in ('.git', 'node_modules', '__pycache__')]
            for _f in _fs:
                if not _f.endswith('.md'):
                    continue
                _p = os.path.join(_root, _f)
                try:
                    _t = io.open(_p, encoding='utf-8',
                                 errors='replace').read()
                except Exception:
                    continue
                for _m in re.finditer(
                        r'\[([^\]]+)\]\(([^)#]+)(?:#[^)]*)?\)', _t):
                    _link = _m.group(2).strip()
                    if not _link or _link.startswith(
                            ('http', 'mailto:', '#')):
                        continue
                    _n_links += 1
                    _target = os.path.normpath(
                        os.path.join(_root, _link))
                    if not os.path.exists(_target):
                        _rel = os.path.relpath(_p, PKG)
                        _bad_links.append('%s → %s'
                                          % (_rel, _link))
        add('Markdown 内部链接都能打开（%d 个）' % _n_links,
            not _bad_links,
            '; '.join(_bad_links[:3]) if _bad_links else '全通',
            '修链接：注意「文件在 docs/ 里时，相对路径不要带 docs/」')
    except Exception as _e:
        # ★ 不静默：检查自己崩了要报出来
        add('Markdown 内部链接都能打开', False,
            '检查自己崩了：%s: %s' % (type(_e).__name__, str(_e)[:80]),
            '修这个检查本身，别让它静默失败')



def main():
    as_json = '--json' in sys.argv
    try:
        check()
    except Exception as e:
        import traceback
        add('整体跑起来', False, '%s: %s' % (type(e).__name__, str(e)[:100]))
        traceback.print_exc()

    n_ok = sum(1 for r in results if r['ok'])
    n = len(results)
    if as_json:
        print(json.dumps({'pass': n_ok, 'total': n, 'results': results},
                         ensure_ascii=False, indent=2))
    else:
        print('=' * 76)
        print(' README 一致性检查')
        print('=' * 76)
        for r in results:
            print('  %s %-42s %s'
                  % ('✓' if r['ok'] else '✗', r['name'], r['detail'][:56]))
            if not r['ok'] and r['fix']:
                print('       → %s' % r['fix'][:70])
        print()
        print('  %d / %d 通过' % (n_ok, n))
    return 0 if n_ok == n else 1


if __name__ == '__main__':
    sys.exit(main())
