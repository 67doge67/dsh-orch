# -*- coding: utf-8 -*-
r"""orch_makecheck.py —— 生成一个「能失败」的验收脚本

## 为什么有这个工具

`dsh-orch` 的整套价值压在一个前提上：**你的验收命令是对的**。
但「写一个能失败的验收脚本」这件事劝退了大多数人 ——
这是外部评审反复指出的最大摩擦点：

  「现在用户拿到手的实际体验是：装完发现还要自己写一个
    『能失败的、放 workdir 外的、覆盖 fake/empty/truncated 三种坏法』的验收脚本
    —— 这件事本身就劝退 80% 的人。」
  「内置 3-5 个常见验收模板，让用户 `--verify pytest` 一行起步。
    把『写好尺子』从用户的 homework 变成你的 feature。」

## 但它生成的是**可读、可改的 .py 文件**，不是黑盒检查器

这一点很重要。如果做成「内置一个不透明的检查器」，
就等于把「量尺子的方法」又收回去了 —— 而那正是另一条评审夸的东西：

  「它有个 tests/mutation.py……它对自己用了这招，
    却只把『对验收器做同样的突变』写成了一句口头建议给用户。」

**所以：生成源码给你，你想改随时改。**

## 四种模板

    file      产物文件存在、非空、（可选）行数下限
    json      产物是合法 JSON，且含指定的键
    pytest    workdir 里跑 pytest/单元测试，全绿才算过
    exit0     跑一个你指定的命令，退出码 0 才算过

## 用法

    # 生成
    python orch_makecheck.py file --out D:/checks/v.py --target answer.txt
    python orch_makecheck.py json --out D:/checks/v.py --target out.json --keys "id,name"
    python orch_makecheck.py pytest --out D:/checks/v.py
    python orch_makecheck.py exit0 --out D:/checks/v.py --cmd "python build.py"

    # 生成后**自动验它能不能失败**（这才是重点）
    python orch_makecheck.py file --out D:/checks/v.py --target answer.txt \
        --artifact D:/work/out/answer.txt

    # 也可以只生成不验
    python orch_makecheck.py file --out D:/checks/v.py --target answer.txt --no-verify

## 退出码

    0   生成成功（且验证通过 / 或用户要求跳过验证）
    1   生成成功但**验证没通过**（尺子挡不住坏产物）—— 要改
    2   参数不对 / 写不了文件
"""
import argparse
import io
import os
import subprocess
import sys
import textwrap

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

# 每个模板「能挡住什么、挡不住什么」。生成时就告诉用户，
# 而不是等 selfcheck 跑完才让他困惑。
CAPABILITY = {
    'file': {
        'catches': ['empty（不存在 / 空文件 / 空目录 / 行数不够）'],
        'misses': ['fake（写了别的东西但非空）',
                   'truncate（删一半但还非空）'],
        'why': '因为它不知道「正确内容」长什么样 —— 只有你知道。',
        'harden': '加具体断言：检查关键字 / 必须出现的段落 / 精确行数。',
    },
    'json': {
        'catches': ['empty', 'fake（不是合法 JSON）',
                    '缺必需键（结构不对）'],
        'misses': ['truncate（截断后恰好还是合法 JSON）',
                   '值不对（键在但内容错）'],
        'why': '它只验结构，不验语义。',
        'harden': '给关键字段加取值范围/枚举检查。',
    },
    'pytest': {
        'catches': ['empty', 'fake', 'truncate —— **只要你的测试写对了**'],
        'misses': ['测试本身没覆盖到的行为'],
        'why': '能力上限 = 你测试的质量。',
        'harden': '给测试加边界用例（空输入 / 单元素 / 极值 / 非法类型）。',
    },
    'exit0': {
        'catches': ['命令报错（非 0 退出码）'],
        'misses': ['命令没报错但结果错 —— **全都挡不住**'],
        'why': '只看退出码，不看产物。',
        'harden': '别用这个。换成 file / json / pytest。',
    },
}

HERE = os.path.dirname(os.path.abspath(__file__))
PY_DIR = os.path.join(HERE, 'python')

# ============================================================
# 模板
# ============================================================

T_FILE = '''# -*- coding: utf-8 -*-
"""验收脚本：检查 {target_name} 存在、非空、够长。

由 orch_makecheck.py 生成 —— **这是源码，你可以随便改。**
改完记得跑一次突变测试确认它还会失败：
    python orch_verify_selfcheck.py --verify '["python","<这个文件>","<workdir>"]' \\
        --artifact <产物路径>
"""
import os
import sys

# ★ 你要检查的那个文件，相对于 workdir
TARGET = {target!r}
# ★ 至少多少行（0 = 不检查）
MIN_LINES = {min_lines}


def main(workdir):
    p = os.path.join(workdir, TARGET)
    if not os.path.exists(p):
        print('产物不存在: %s' % p, file=sys.stderr)
        return 1
    if os.path.isdir(p):
        n = sum(len(fs) for _, _, fs in os.walk(p))
        if n == 0:
            print('产物是个空目录: %s' % p, file=sys.stderr)
            return 1
        print('OK（目录里有 %d 个文件）' % n)
        return 0

    size = os.path.getsize(p)
    if size == 0:
        print('产物是空文件: %s' % p, file=sys.stderr)
        return 1

    text = open(p, encoding='utf-8', errors='replace').read()
    lines = [l for l in text.split(chr(10)) if l.strip()]
    if MIN_LINES and len(lines) < MIN_LINES:
        print('产物太短：只有 %d 行非空内容，要求至少 %d 行'
              % (len(lines), MIN_LINES), file=sys.stderr)
        return 1

    print('OK（%d 字节，%d 行非空）' % (size, len(lines)))
    return 0


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('用法: python %s <workdir>' % sys.argv[0], file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
'''

T_JSON = '''# -*- coding: utf-8 -*-
"""验收脚本：检查 {target_name} 是合法 JSON，且含指定的键。

由 orch_makecheck.py 生成 —— **这是源码，你可以随便改。**
"""
import json
import os
import sys

TARGET = {target!r}
# ★ 必须存在的键（嵌套用点号，例如 "data.items"）
REQUIRED = {keys!r}


def get_path(obj, dotted):
    cur = obj
    for part in dotted.split('.'):
        if isinstance(cur, dict):
            if part not in cur:
                return False, None
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except Exception:
                return False, None
        else:
            return False, None
    return True, cur


def main(workdir):
    p = os.path.join(workdir, TARGET)
    if not os.path.exists(p):
        print('产物不存在: %s' % p, file=sys.stderr)
        return 1
    if os.path.getsize(p) == 0:
        print('产物是空文件: %s' % p, file=sys.stderr)
        return 1
    try:
        data = json.load(open(p, encoding='utf-8'))
    except Exception as e:
        print('不是合法 JSON: %s' % e, file=sys.stderr)
        return 1

    missing = []
    for k in REQUIRED:
        ok, _v = get_path(data, k)
        if not ok:
            missing.append(k)
    if missing:
        print('缺这些键: %s' % ', '.join(missing), file=sys.stderr)
        return 1

    print('OK（JSON 合法，%d 个必需键都在）' % len(REQUIRED))
    return 0


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('用法: python %s <workdir>' % sys.argv[0], file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
'''

T_PYTEST = '''# -*- coding: utf-8 -*-
"""验收脚本：在 workdir 里跑测试，全绿才算过。

由 orch_makecheck.py 生成 —— **这是源码，你可以随便改。**

★ 它怎么判定：
  调 pytest（没装就退回 unittest）跑 workdir 里的测试，
  退出码 0 = 通过；非 0 = 失败。
  **测试本身写得太松，这里就挡不住 —— 那是测试的问题，不是这个脚本的问题。**
"""
import os
import subprocess
import sys

# ★ 只跑哪些测试（None = 全部）
PATTERN = {pattern!r}


def run(argv, cwd):
    print('$ %s' % ' '.join(argv))
    try:
        r = subprocess.run(argv, cwd=cwd, timeout=300)
        return r.returncode
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired:
        print('测试超时（300 秒）', file=sys.stderr)
        return 1


def main(workdir):
    argv = [sys.executable, '-m', 'pytest', '-q']
    if PATTERN:
        argv.append(PATTERN)
    code = run(argv, workdir)

    if code is None:
        # pytest 没装 → 退回 unittest discover
        print('（没有 pytest，退回 unittest）')
        argv2 = [sys.executable, '-m', 'unittest', 'discover', '-v']
        code = run(argv2, workdir)
        if code is None:
            print('既没有 pytest 也没有 unittest 可用', file=sys.stderr)
            return 2

    if code == 0:
        print('OK（测试全绿）')
        return 0
    # pytest 的「没找到测试」是退出码 5 —— 那不是通过，是没测到东西
    if code == 5:
        print('没找到任何测试 —— 这不是通过，是没测到东西', file=sys.stderr)
        return 1
    print('测试失败（退出码 %d）' % code, file=sys.stderr)
    return 1


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('用法: python %s <workdir>' % sys.argv[0], file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
'''

T_EXIT0 = '''# -*- coding: utf-8 -*-
"""验收脚本：跑一个命令，退出码 0 才算过。

由 orch_makecheck.py 生成 —— **这是源码，你可以随便改。**

★ 注意：这是最松的模板。
  它只看「命令没报错」，不看「结果对不对」。
  能用 file / json / pytest 就别用这个。
"""
import subprocess
import sys

# ★ 要跑的命令（列表形式，不经 shell）
CMD = {cmd!r}


def main(workdir):
    print('$ %s' % ' '.join(CMD))
    try:
        r = subprocess.run(CMD, cwd=workdir, timeout=300)
    except FileNotFoundError as e:
        print('命令找不到: %s' % e, file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired:
        print('命令超时（300 秒）', file=sys.stderr)
        return 1
    if r.returncode == 0:
        print('OK（退出码 0）')
        return 0
    print('命令失败（退出码 %d）' % r.returncode, file=sys.stderr)
    return 1


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('用法: python %s <workdir>' % sys.argv[0], file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
'''


def build(kind, a):
    """生成脚本内容。返回 (内容, 需要的额外参数说明)。"""
    if kind == 'file':
        return (T_FILE.format(target=a.target, target_name=a.target,
                              min_lines=a.min_lines or 0), None)
    if kind == 'json':
        if not a.keys:
            return None, 'json 模板要 --keys（逗号分隔的必需键）'
        keys = [k.strip() for k in a.keys.split(',') if k.strip()]
        return (T_JSON.format(target=a.target, target_name=a.target,
                              keys=keys), None)
    if kind == 'pytest':
        return (T_PYTEST.format(pattern=a.pattern), None)
    if kind == 'exit0':
        if not a.cmd:
            return None, 'exit0 模板要 --cmd（要跑的命令）'
        import shlex
        cmd = shlex.split(a.cmd, posix=False)
        return (T_EXIT0.format(cmd=cmd), None)
    return None, '未知模板：%s（可选：file / json / pytest / exit0）' % kind


def main():
    ap = argparse.ArgumentParser(
        description='生成一个「能失败」的验收脚本（四种模板）')
    ap.add_argument('kind', nargs='?', default=None,
                    help='file / json / pytest / exit0')
    ap.add_argument('--out', default=None,
                    help='生成到哪个文件（默认 ./check.py）')
    ap.add_argument('--target', default='output.txt',
                    help='[file/json] 要检查的产物（相对 workdir）')
    ap.add_argument('--min-lines', type=int, default=0,
                    help='[file] 至少多少行非空内容（0=不查）')
    ap.add_argument('--keys', default=None,
                    help='[json] 必需键，逗号分隔（嵌套用点号）')
    ap.add_argument('--pattern', default=None,
                    help='[pytest] 只跑匹配的文件，如 "test_*.py"')
    ap.add_argument('--cmd', default=None,
                    help='[exit0] 要跑的命令')
    ap.add_argument('--artifact', default=None,
                    help='给了就顺手验证「这个尺子能失败」'
                         '（需要真实产物路径）')
    ap.add_argument('--no-verify', action='store_true',
                    help='只生成，不验证')
    a = ap.parse_args()

    if not a.kind:
        print(__doc__)
        return 2

    body, err = build(a.kind, a)
    if body is None:
        sys.stderr.write(err + '\n')
        return 2

    out = a.out or os.path.join(os.getcwd(), 'check.py')
    out = os.path.abspath(out)
    try:
        d = os.path.dirname(out)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        io.open(out, 'w', encoding='utf-8', newline='\n').write(body)
    except Exception as e:
        sys.stderr.write('写不了 %s: %s\n' % (out, e))
        return 2

    print('=' * 74)
    print('  已生成验收脚本：%s' % out)
    print('=' * 74)
    print('  模板: %s' % a.kind)
    if a.kind in ('file', 'json'):
        print('  检查: %s' % a.target)
    if a.kind == 'json':
        print('  必需键: %s' % a.keys)
    if a.kind == 'pytest':
        print('  匹配: %s' % (a.pattern or '（全部）'))
    if a.kind == 'exit0':
        print('  命令: %s' % a.cmd)
    print()
    cap = CAPABILITY.get(a.kind) or {}
    print('  ── 这个模板能挡住什么 ─────────────────────────────')
    for c in cap.get('catches') or []:
        print('    ✓ %s' % c)
    for m in cap.get('misses') or []:
        print('    ✗ %s' % m)
    if cap.get('why'):
        print('    原因：%s' % cap['why'])
    if cap.get('harden'):
        print('    要加强：%s' % cap['harden'])
    print()
    print('  ★ 这是源码，你可以随便改。')
    print('  ★ 用它做验收命令（注意放 workdir 外面）：')
    print('      --verify \'["python","%s","<你的 workdir>"]\'' % out.replace('\\', '/'))
    print()

    if a.no_verify or not a.artifact:
        if not a.no_verify:
            print('  （没给 --artifact，跳过「这个尺子能不能失败」的验证）')
            print('   想验的话： --artifact <真实产物路径>')
        return 0

    # ================================================================
    # 自动验证：这个尺子挡不挡得住坏产物
    # ================================================================
    print('=' * 74)
    print('  验证：这个尺子挡不挡得住坏产物')
    print('=' * 74)
    checker = os.path.join(HERE, 'orch_verify_selfcheck.py')
    if not os.path.exists(checker):
        print('  ⚠ 找不到 orch_verify_selfcheck.py，跳过验证')
        return 0

    import json as _json
    spec = _json.dumps([sys.executable, out, ''])
    # 占位 workdir 由 selfcheck 填 —— 但它的 spec 是固定的，
    # 所以这里用 workdir = artifact 所在目录
    art = os.path.abspath(a.artifact)
    wd = art if os.path.isdir(art) else os.path.dirname(art)
    spec = _json.dumps([sys.executable, out, wd])

    r = subprocess.run(
        [sys.executable, '-u', checker, '--verify', spec, '--artifact', art],
        capture_output=True, timeout=600,
        env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    out_txt = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
    for line in out_txt.split('\n'):
        if line.strip() and ('✓' in line or '★' in line or '种坏产物' in line
                             or '基线' in line or '有洞' in line
                             or '尺子够硬' in line):
            print('  ' + line.rstrip()[:96])
    print()
    if r.returncode == 0:
        print('  ✓ 这个尺子够硬：三种坏产物它都能拒绝。')
        print('    现在可以拿它去 orch_deliver 了。')
        return 0
    print('  ★ 这个尺子有洞 —— 刚生成的模板挡不住某些坏产物。')
    print('    打开 %s 看看它漏了什么，按提示补断言。' % out)
    return 1


if __name__ == '__main__':
    sys.exit(main())
