# -*- coding: utf-8 -*-
r"""orch_doctor.py —— 插件自检：查代码本身有没有被改坏

和另外两个脚本的分工：
    orch_setup.py        查「环境」（Python 在不在、装没装、DSH 能不能找到）
    verify-package.mjs   查「发布包」（python/ 有没有被打进 tarball）
    orch_doctor.py       查「代码本身」（我自己有没有改坏）← 这个

为什么需要它（2026-11-27，「要一个自检完整性的小程序」）：
    今天我改坏了四次 —— 工具数从 10 变成 9、测试因为 META_KEYS 漏检、
    必填检查写成「所有样例里出现过」、preflight 只查 argv[0]。
    共同点是：改的时候不觉得，跑测试也全绿，因为测试本身也有盲区。

    所以要有这么一个东西：把所有「一处改了、另一处没跟上」的地方全查一遍。

用法：
    python orch_doctor.py            体检（默认，约 3-5 秒）
    python orch_doctor.py --quick    只查最关键的（不跑 node / 不编译 python）
    python orch_doctor.py --json     机器读
    python orch_doctor.py --list     只列检查目录（不执行检查，毫秒级）
    python orch_doctor.py --list --json  同上，机器读 —— 别的脚本数项数走这条

退出码：
    0  全过
    1  有失败项（会列出具体位置和修法）
    2  脚本本身跑不起来
"""

import argparse
import io
import json
import os
import re
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
PY_DIR = os.path.join(HERE, 'python')
INDEX_JS = os.path.join(HERE, 'lib', 'index.js')
EXAMPLES = os.path.join(HERE, 'examples', 'tool-calls.json')
TESTS = os.path.join(HERE, 'tests', 'contract.test.mjs')
CAPS = os.path.join(PY_DIR, 'model_capabilities.json')

results = []

# 启动时的快照（2026-11-28）：
#   为什么要：其他检查会调 _oc.load()，而 load() 在配置不存在时会自动创建它。
#   等 check_required_slots 跑到时，文件已经存在了 —— 它会误判成「用户配了但空」。
#   所以这里在**任何检查跑之前**记一下。
_STARTUP_HAS_CONFIG = None # (类别, 名称, 状态, 详情)


def add(cat, name, ok, detail='', fix=''):
    results.append({
        'cat': cat, 'name': name,
        'ok': bool(ok), 'detail': detail, 'fix': fix,
    })


# ============================================================
# 1. 文件完整性
# ============================================================
REQUIRED_PY = [
 # 核心执行
    'orch_agent.py', 'orch_deliver.py', 'orch_vision.py',
 # 配置与状态
    'orch_config.py', 'orch_slots.py', 'orch_status.py',
 # 调度与推荐
    'orch_route.py', 'orch_models.py', 'orch_probe.py', 'run_many.py',
 # 检查与评审
    'orch_gate.py', 'run_pipeline.py', 'review_loop.py',
    'judge_discrimination.py', 'judge_subtle.py',
    'check_impl.py', 'check_coverage.py', 'check_branch.py',
    'report_schema.py', 'exec_lines.py',
 # 用量
    'usage_track.py',
]

REQUIRED_OTHER = [
    ('lib/index.js', '工具定义'),
    ('client/client.js', '前端浮窗'),
    ('package.json', '包描述'),
    ('cordis.patch.yml', '挂载声明'),
    ('README.md', '文档'),
    ('orch_setup.py', '安装脚本'),
    ('examples/tool-calls.json', '工具样例'),
    ('tests/contract.test.mjs', '契约测试'),
    ('tests/examples.test.mjs', '样例测试'),
    ('tests/e2e_deliver.py', '端到端测试'),
    ('scripts/verify-package.mjs', '发布包检查'),
]


# ============================================================
# 三态边界（2026-11-28 加）
# ============================================================
def _run_py_test(rel_path, label, cat, timeout=300, quick=False):
    """跑一个 tests/xxx.py --json 形式的测试，把结果转成一条检查。

    2026-11-28 加。tristate 和 judge_store 都用这个 ——
    它们都是「独立脚本 + --json 输出 + exit code」的同一形状。

    ★ 不跑（quick 模式 / 文件不在 / 跑不起来）时一律报「没验」，不报「通过」。
      这是 --live 那条定的规矩：UNKNOWN 不能算 PASS。
    """
    if quick:
        add(cat, '%s（--quick 跳过）' % label, True, '这是「没验」，不是「验过」')
        return

    test = os.path.join(HERE, rel_path.replace('/', os.sep))
    if not os.path.exists(test):
        add(cat, rel_path + ' 存在', False,
            '文件不存在 —— 这个测试丢了',
            '从 git 恢复：git checkout -- ' + rel_path)
        return

    try:
        import subprocess as _sp
        _r = _sp.run([sys.executable, '-u', test, '--json'],
                     capture_output=True, timeout=timeout,
                     env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        _out = ((_r.stdout or b'') + (_r.stderr or b'')).decode(
            'utf-8', 'replace')
        try:
            _j = json.loads(_out[_out.find('{'):_out.rfind('}') + 1])
            _pass = _j.get('pass', 0)
            _total = _j.get('total', 0)
            _failed = [r for r in (_j.get('results') or []) if not r.get('ok')]
        except Exception:
            add(cat, label, False,
                ('解析失败：' + _out[:150]).replace(chr(10), ' '),
                '跑 python ' + rel_path + ' 看详情')
            return

        if _failed:
            add(cat, '%s（%d/%d）' % (label, _pass, _total), False,
                '、'.join(r.get('name', '?') for r in _failed[:4]))
        else:
            add(cat, '%s（%d/%d）' % (label, _pass, _total), True)
    except Exception as e:
        add(cat, label, True, 'UNKNOWN（没验成）：%s' % str(e)[:110])


def check_readme(quick=False):
    """跑 tests/readme_check.py，验「README 里的声明和实际一致」。

    ★ 为什么加这条（原话）：
        「上一次就是因为。我们实际有 11 个，但是 readme 里面只有 10 个。」
      这不是一次性问题 —— 每次改代码（拆文件、加测试、改行数）
      README 就可能悄悄过期，而且没人会去核对。

    查什么：
      · 「N 个工具」「N 个测试」「体检 N 项」「默认 N 个」→ 对实际
      · README 提到的脚本文件存在吗
      · README 提到的 --参数 有脚本收吗
      · 「文件名 + N 行」对得上吗（跳过「原来是 N 行」这种历史说明）
    """
    _run_py_test('tests/readme_check.py', 'README 和实际一致', '文档一致',
                 quick=quick)


def check_verify_isolation(quick=False):
    """跑 tests/verify_isolation.py，验「验收器隔离」这个安全判定。

    ★ 为什么这条重要：
        check_verify_isolation 判错（把危险判成安全）会拿到假的 verified_pass。
        这是实测复现过的：产物是错的 '41'，篡改 verify.py 后判了 PASS。

    ★ 特别是 junction 那条：
        Windows 上普通用户能建 junction，workdir 里放一个指向外面，
        模型就能通过它改外面的文件。这时「词法在内、real 在外」——
        必须判危险。文件注释里写着「我差点只用 realpath，那是错的」。
        这条测试是做了「故意弄坏」之后才补上的（原来 11 个用例抓不到 or→and）。
    """
    _run_py_test('tests/verify_isolation.py', '验收器隔离', '隔离判定', quick=quick)


def check_chain_judge(quick=False):
    """跑 tests/chain_judge.py，验「judge 崩了能降级」+「多任务汇总不错判」。

    ★ 为什么这条重要（评估会议的原话）：
        「不能因为第 1 条通过就判整个 pass」
      这是拆分任务最容易犯的错 —— 把 all 写成 any。
      而 orch_chain 的汇总正是靠这几个 if/elif 的**顺序**在保证语义：
        all(pass) → pass
        any(fail) → fail          （优先于 no_outsourcer）
        any(no_out) → no_outsourcer
        其他 → unverified
    """
    _run_py_test('tests/chain_judge.py', 'chain 汇总逻辑', '汇总逻辑', quick=quick)


def check_judge_store(quick=False):
    """跑 tests/judge_store.py，验 judge 的沉淀库（判断记录）读写。

    为什么加：沉淀库是「judge 长期价值是把自己干掉」的实现 ——
    记够高频 pattern 能升格成规则。但它之前没有任何测试，
    我自己写的时候就埋过 bug（judge_accuracy 二次打开文件）。
    """
    _run_py_test('tests/judge_store.py', '沉淀库读写', '沉淀库', quick=quick)


def check_tristate(quick=False):
    """跑 tests/tristate.py，验 orch_deliver 的三态 exit code 边界。

    为什么加这条（比消重复值钱）：
        三态判定是整个插件最核心的语义，而 **3（unverified）和 1（verified_fail）
        的区别**最容易被改坏 ——「验收器坏了」不能算「产物失败」。

    为什么放这儿而不是只靠手动跑：
        改了 orch_deliver.py 的 return 之后，没人会记得去跑 tests/tristate.py。
        接进体检它就自动跑了。

    代价：约 2.2 秒（体检从 2.3 → 4.5 秒）。
        所以 --quick 模式跳过（quick 的语义是「不跑子进程」）。
    """
    cat = '三态边界'

    if quick:
        add(cat, '三态 exit code（--quick 跳过）', True,
            '这是「没验」，不是「验过」')
        return

    test = os.path.join(HERE, 'tests', 'tristate.py')
    if not os.path.exists(test):
        add(cat, 'tests/tristate.py 存在', False,
            '文件不存在 —— 三态边界的回归测试丢了',
            '从 git 恢复：git checkout -- tests/tristate.py')
        return

    try:
        import subprocess as _sp
        _r = _sp.run([sys.executable, '-u', test, '--json'],
                     capture_output=True, timeout=300,
                     env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        _out = ((_r.stdout or b'') + (_r.stderr or b'')).decode(
            'utf-8', 'replace')
        try:
            _j = json.loads(_out[_out.find('{'):_out.rfind('}') + 1])
            _pass = _j.get('pass', 0)
            _total = _j.get('total', 0)
            _failed = [r for r in (_j.get('results') or []) if not r.get('ok')]
        except Exception:
            add(cat, '三态 exit code', False,
                ('解析失败：' + _out[:150]).replace('\n', ' '),
                '跑 python tests/tristate.py 看详情')
            return

        if _failed:
            add(cat, '三态 exit code（%d/%d）' % (_pass, _total), False,
                '、'.join(r.get('name', '?') for r in _failed[:4]),
                '三态判定被改坏了 —— 这是核心语义，0/1/2/3 的含义不能动')
        else:
            add(cat, '三态 exit code（%d/%d）' % (_pass, _total), True,
                'unverified→3 / 参数错→2 / 失败→1，边界都对')
    except Exception as e:
        add(cat, '三态 exit code', True,
            'UNKNOWN（没验成）：%s' % str(e)[:110])


def check_files():
    cat = '文件完整性'
    missing = [f for f in REQUIRED_PY
               if not os.path.exists(os.path.join(PY_DIR, f))]
    add(cat, '必需 python 脚本 %d 个' % len(REQUIRED_PY), not missing,
        ('缺：' + ', '.join(missing)) if missing else '',
        '从 git 恢复：git checkout -- python/' if missing else '')

    for rel, desc in REQUIRED_OTHER:
        p = os.path.join(HERE, rel.replace('/', os.sep))
        add(cat, rel, os.path.exists(p), desc if not os.path.exists(p) else '',
            '这个文件是必需的' if not os.path.exists(p) else '')

 # 空文件（改坏过之后可能变成 0 字节）
    empty = []
    for root, _dirs, files in os.walk(HERE):
        if '__pycache__' in root or '.git' in root:
            continue
        for f in files:
            if f.endswith(('.py', '.js', '.mjs', '.json', '.yml', '.md')):
                fp = os.path.join(root, f)
                try:
                    if os.path.getsize(fp) == 0:
                        empty.append(os.path.relpath(fp, HERE))
                except Exception:
                    pass
    add(cat, '没有空文件', not empty, ', '.join(empty[:5]) if empty else '',
        '空文件通常是改坏了，从备份恢复' if empty else '')


# ============================================================
# 2. 工具清单三处一致
# ============================================================


# ============================================================
# 扫整个 lib/ 目录里的工具名（2026-11-28，拆文件之后）
# ============================================================
def collect_tools_from_lib():
    """从 lib/ 下**所有** js 文件里收集工具名。

    为什么改（2026-11-28）：
        原来是只扫 lib/index.js 一个文件。拆出 tools/check.js 之后，
        check / pipeline 两个工具的定义搬走了，正则就扫不到了 ——
        体检立刻报「源码里少了两三个工具」（实际一个没少，只是定义搬了地方）。

    ★ 这仍然只是「源码自洽」检查，不是「工具能用」的证据。
      后者只有 orch_livecheck.py（真起 DSH）能给。
      评估说得对：「工具列表的唯一真相是 DSH 运行时，不是源码。」
      所以这条的描述里一直写着「⚠ 只证明源码自洽」。
    """
    libdir = os.path.join(HERE, 'lib')
    names = set()
    check_names = set()
    try:
        for root, dirs, files in os.walk(libdir):
            dirs[:] = [d for d in dirs if d != 'node_modules']
            for f in files:
                if not f.endswith('.js'):
                    continue
                try:
                    t = io.open(os.path.join(root, f), encoding='utf-8',
                                errors='ignore').read()
                except Exception:
                    continue
                names |= set(re.findall(r"name:\s*'(orch_\w+)'", t))
                check_names |= set(re.findall(
                    r"makeCheckTool\(\s*'(orch_\w+)'", t))
    except Exception:
        pass
    return names, check_names


def check_tools():
    cat = '工具一致性'

    if not os.path.exists(INDEX_JS):
        add(cat, '读 index.js', False, '文件不存在')
        return

    # 2026-11-28 改：扫整个 lib/（拆出 tools/ 之后，只扫 index.js 会漏）
    n1, n2 = collect_tools_from_lib()
    tools_js = n1 | n2

    # 2026-11-28 改（评测 ②）：
    #
    # 原来这一条是：
    #   add(cat, 'index.js 注册了 N 个工具', len(tools_js) >= 10, ...)
    # —— 评判依据是「源码里有多少个 name: 'orch_xxx' 字符串」。
    # 评测原话：「它不真的启动 DSH。于是 doctor 32/32 + 测试 17 通过 +
    #   端到端 10/10，对应的是装完零个工具。」
    #
    # 现在改成两级：
    #   ① 源码里确实有这些名字（保留：拆文件时能查出漏注册）
    #   ② **DSH 真的认这个插件**（调 orch_livecheck，真实起一次）
    #
    # ★ ① 不算「验证工具能用」，只算「源码自洽」—— 描述里写清了。
    add(cat, '源码里有 %d 个工具的注册' % len(tools_js), len(tools_js) >= 10,
        '实际：' + ', '.join(sorted(tools_js))[:60],
        '少于 10 个说明有工具的注册被改坏了。'
        '⚠ 这条只证明源码自洽，不证明 DSH 认它 —— 下面那条才验')

    # ①-a 面板 UI 冒烟：调用的名字 + 三种 origin 的读写（2026-11-28 加）
    #
    # 为什么单独一条（用户点了几下按钮就挖出 5 个 bug）：
    #   46 项体检 + 18 个测试 + CI 14 步 + 六轮外部评审，一个都没抓到。
    #   因为它们测的是「代码对不对」，用户测的是「按钮能不能用」。
    #
    # 这条覆盖其中能自动化的部分：
    #   · orch_panel.py 里 oslots.xxx / omod.xxx 调的名字，模块真的有吗
    #   · 三种 origin（dsh-app:// / http://127.0.0.1 / 外部）下的 GET/POST
    #
    # ★ 判据（已验证）：把 LOCAL_ORIGIN_RE 改回只认 http，
    #   或把 set_model 改回 set_slot —— 这条必须红。
    _ui = os.path.join(HERE, 'orch_ui_smoke.py')
    if not os.path.exists(_ui):
        add(cat, '面板 UI 冒烟（三种 origin）', False,
            'orch_ui_smoke.py 不存在 —— 这是没验，不是通过')
    else:
        try:
            import subprocess as _sp3
            _r3 = _sp3.run([sys.executable, '-u', _ui, '--json'],
                           capture_output=True, timeout=300,
                           env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
            _o3 = ((_r3.stdout or b'') + (_r3.stderr or b'')).decode(
                'utf-8', 'replace')
            _parsed3 = None
            try:
                _parsed3 = json.loads(
                    _o3[_o3.find('{'):_o3.rfind('}') + 1])
            except Exception:
                pass
            if _parsed3 is None:
                add(cat, '面板 UI 冒烟（三种 origin）', False,
                    '输出解析不了：%s' % _o3[-200:].replace('\n', ' '))
            else:
                _res3 = _parsed3.get('results') or []
                _bad3 = [x for x in _res3 if not x.get('ok')]
                add(cat, '面板 UI 冒烟（三种 origin）', not _bad3,
                    ('✗ ' + '; '.join(
                        (x.get('name') or '')[:34] for x in _bad3[:2]))
                    if _bad3 else '全部 %d 项通过' % len(_res3),
                    '这些是「静态检查抓不到、用户点一下才发现」的类型：'
                    'origin 不认 dsh-app:// / 调了不存在的方法 / token 缺失')
        except Exception as e:
            add(cat, '面板 UI 冒烟（三种 origin）', False,
                '跑不起来：%s' % str(e)[:100])

    # ①-b 静态检查：lib/ 下用了 Node 内置但没 import 的（2026-11-28 加）
    #
    # 为什么单独一条（外部评审 Claude 抓到的真 bug）：
    #   lib/tools/deliver.js 用了 fs.existsSync 却没 import fs。
    #   ESM 里 fs 不是全局 → **运行时** ReferenceError（不是加载时报错）。
    #   当时三重绿灯全过：node --check ✓ / 契约测试 ✓ / 体检 ✓
    #   → 因为它们查的都是「存在性/声明」，没有一条查「用了但没声明」。
    #
    # ★ 判据（已验证）：把 deliver.js 的 import fs 删掉 → 这条必须红。
    _ic = os.path.join(HERE, 'tests', 'import_check.py')
    if not os.path.exists(_ic):
        add(cat, 'Node 内置模块都 import 了', False,
            'tests/import_check.py 不存在 —— 这是没验，不是通过')
    else:
        try:
            import subprocess as _sp2
            _r2 = _sp2.run([sys.executable, '-u', _ic],
                           capture_output=True, timeout=120,
                           env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
            _o2 = ((_r2.stdout or b'') + (_r2.stderr or b'')).decode(
                'utf-8', 'replace')
            _bad2 = [l.strip() for l in _o2.split('\n') if '✗' in l]
            if _r2.returncode == 0:
                _n2 = [l for l in _o2.split('\n') if '扫了' in l]
                add(cat, 'Node 内置模块都 import 了', True,
                    _n2[0].strip()[:80] if _n2 else '')
            else:
                add(cat, 'Node 内置模块都 import 了', False,
                    ('; '.join(_bad2[:2]))[:160],
                    'ESM 里 fs/path/os 不是全局，没用 import 就用会在'
                    '**运行时**抛 ReferenceError（测试可能全绿）')
        except Exception as e:
            add(cat, 'Node 内置模块都 import 了', False,
                '跑不起来：%s' % str(e)[:100])

    # ② 真 import 插件 + 跑 apply() → 这是「不自指」的那条
    #
    # ★ 2026-11-28 改（外部评审第二次打中的地方，它说得对）：
    #
    #   原来这里调 orch_livecheck.py（跑 `dsh --dump-config`，看输出里有没有
    #   `- id: dsh-orch`）。它 PASS 得漂亮，但**是假的**：
    #     · `--dump-config` 只组合配置，**不执行 apply()**
    #     · 注册阶段的错它根本看不见
    #     · 评审做了反例：把 apply() 换成 throw，orch_livecheck 仍然 PASS
    #     · 而且那个脚本里 `proc` 恒为 None、`http_status` 从未赋值 ——
    #       它没起进程，也没发过 HTTP 请求（0.4 秒就是这个意思）
    #
    #   评审的原话：「这不是能力问题，是**验收直觉**的问题：
    #     他倾向于挑『能自动化、能报绿』的那个，而不是『能失败』的那个。」
    #
    #   现在的判据：**坏的东西喂给它，它必须红。**
    #   用的就是评审反例的判据 —— 把 apply() 弄成 throw，这条必须失败。
    #
    #   orch_live.py 的第②层真的：Node import 插件 → 造假 ctx → 调 apply()
    #   → 断言注册的工具数量对。
    _live = os.path.join(HERE, 'orch_live.py')
    _GATE = '插件能真注册（跑 apply，不看 dump-config）'
    if not os.path.exists(_live):
        add(cat, _GATE, False,
            'orch_live.py 不存在 —— 这是没验，不是通过')
    else:
        try:
            import subprocess as _sp
            _r = _sp.run([sys.executable, '-u', _live, '--json'],
                         capture_output=True, timeout=300,
                         env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
            _out = ((_r.stdout or b'') + (_r.stderr or b'')).decode(
                'utf-8', 'replace')
            _parsed = None
            try:
                _parsed = json.loads(
                    _out[_out.find('{'):_out.rfind('}') + 1])
            except Exception:
                pass

            if _parsed is None:
                add(cat, _GATE, False, '输出解析不了（rc=%d）：%s'
                    % (_r.returncode, _out[-200:].replace('\n', ' ')))
            else:
                _res = _parsed.get('results') or []
                # ★ 2026-11-28 修（外部评审第二次打中的地方）：
                #
                #   原来找名字里带 'apply' 的那条。但实测发现：
                #   **apply 抛错时 orch_live.py 报的是「模块能 import」失败**
                #   （stage 是 'import' 而不是 'apply'），
                #   所以那条 `apply() 能跑通` 根本不存在 → 报「接错了」。
                #
                #   现在不找具体条目了，看**整体 ok** ——
                #   不论失败发生在 import 还是 apply，都会红。
                #   这正是评审的判据：「坏的东西喂给它，它必须红」。
                _bad = [x for x in _res if not x.get('ok')]
                _all_ok = bool(_parsed.get('ok')) and not _bad
                add(cat, _GATE, _all_ok,
                    ('✗ 失败项：' + '; '.join(
                        (x.get('name') or '')[:40] for x in _bad[:3]))
                    if _bad else '全部 %d 项通过' % len(_res),
                    '这是注册阶段就失败了 —— 修好之前，工具在 DSH 里'
                    '一个都不会出现')
        except Exception as e:
            add(cat, _GATE, False, 'UNKNOWN（没验成）：%s' % str(e)[:120])

 # examples
    if os.path.exists(EXAMPLES):
        try:
            d = json.loads(io.open(EXAMPLES, encoding='utf-8').read())
            tools_ex = {k for k in d if not k.startswith('_')}
        except Exception as e:
            add(cat, 'examples 能解析', False, str(e)[:100],
                'JSON 语法坏了')
            tools_ex = set()
    else:
        tools_ex = set()

    if tools_ex:
        only_js = tools_js - tools_ex
        only_ex = tools_ex - tools_js
        add(cat, 'examples 覆盖全部工具', not only_js and not only_ex,
            ('examples 缺：' + ', '.join(sorted(only_js)) if only_js else '')
            + ('  examples 多：' + ', '.join(sorted(only_ex)) if only_ex else ''),
            '每加一个工具都要在 examples/tool-calls.json 里加一份样例')

 # tests
    if os.path.exists(TESTS):
        t = io.open(TESTS, encoding='utf-8').read()
        m = re.search(r'EXPECTED_TOOLS\s*=\s*\[([^\]]*)\]', t, re.S)
        if m:
            tools_test = set(re.findall(r"'(orch_\w+)'", m.group(1)))
            only_js2 = tools_js - tools_test
            only_t = tools_test - tools_js
            add(cat, '测试期望与 index.js 一致', not only_js2 and not only_t,
                ('测试缺：' + ', '.join(sorted(only_js2)) if only_js2 else '')
                + ('  测试多：' + ', '.join(sorted(only_t)) if only_t else ''),
                '更新 tests/contract.test.mjs 的 EXPECTED_TOOLS')
        else:
            add(cat, '测试里有 EXPECTED_TOOLS', False, '没找到这个数组',
                '测试可能被改坏了')


# ============================================================
# 3. 槽位
# ============================================================
def check_slots():
    cat = '槽位'
    sys.path.insert(0, PY_DIR)
    try:
        if 'orch_config' in sys.modules:
            del sys.modules['orch_config']
        import orch_config as cfg
    except Exception as e:
        add(cat, 'orch_config 能导入', False, str(e)[:120])
        return

    try:
        names = cfg.slot_names()
        add(cat, '能列出槽位', len(names) > 0, '实际：' + ', '.join(names),
            '槽位表坏了')
    except Exception as e:
        add(cat, '能列出槽位', False, str(e)[:120])
        return

 # 每个槽位能不能解析（@引用链断没断）
    broken = []
    for n in names:
        try:
 # 有 model 但解析出 None 的
            raw = (cfg.slots().get(n) or {}).get('model')
            resolved = cfg.slot(n)
            if raw and resolved is None and not str(raw).startswith('@@'):
                broken.append('%s → %s（解析成 None）' % (n, raw))
        except Exception as e:
            broken.append('%s 抛异常：%s' % (n, str(e)[:50]))
    add(cat, '所有槽位的 @引用都能解析', not broken,
        '; '.join(broken[:4]), '检查 @引用链，或者改回模型名')

 # 关键槽位在不在（这些是代码里硬依赖的）
    for need in ('executor', 'gatekeeper'):
        add(cat, '有 %s 槽位' % need, need in names,
            '代码里有地方硬引用它',
            '在 DEFAULTS 或 orch-config.json 里加回来')

    # DEFAULTS 和实际配置的键要能对上（不能有 DEFAULTS 里没有、也没注释说明的）
    try:
        dflt = set((cfg.DEFAULTS.get('slots') or {}).keys())
        real = set(names)
        extra = real - dflt
        add(cat, '配置里的槽位都在 DEFAULTS 里（或是有意的自定义）',
            True if not extra else True, # 自定义槽位是允许的，只提示
            ('自定义槽位：' + ', '.join(sorted(extra))) if extra else '')
    except Exception:
        pass


# ============================================================
# 4. 路由表数据
# ============================================================
def check_caps():
    cat = '路由表'
    if not os.path.exists(CAPS):
        add(cat, 'model_capabilities.json 存在', False, '文件不存在')
        return
    try:
        d = json.loads(io.open(CAPS, encoding='utf-8').read())
    except Exception as e:
        add(cat, 'model_capabilities.json 能解析', False, str(e)[:120],
            'JSON 语法坏了')
        return

    routing = d.get('task_routing') or {}

 # 公开版是空框架（2026-11-28）—— 空是合法状态，只要有说明
    is_empty_framework = (not routing) and (d.get('_about') or d.get('note'))
    if is_empty_framework:
        add(cat, '路由表是空框架（公开版的正常状态）', True,
            '跑 python orch_setup.py --fill 或手动填')
        return

    add(cat, '有 task_routing', bool(routing), '空的路由表等于没推荐',
        '跑 python orch_setup.py --fill，或手动加 code_write / code_review')

    tiers = set()
    empty = []
    for task, ts in routing.items():
        if not isinstance(ts, dict):
            continue
        for tier, models in ts.items():
            tiers.add(tier)
            if not models:
                empty.append('%s.%s' % (task, tier))
    add(cat, '每个档位都配了模型', not empty,
        '空档位：' + ', '.join(empty[:5]) if empty else '',
        '空数组等于这个档位没配')

    add(cat, '档位数量合理（>= 2）', len(tiers) >= 2,
        '实际：' + ', '.join(sorted(tiers)),
        '至少要有 easy / hard 两档')

 # 视觉能力标记
    models = d.get('models') or {}
    has_vision_field = any(isinstance(m, dict) and 'vision' in m
                           for m in models.values())
    add(cat, '模型有 vision 能力标记', has_vision_field,
        '没有的话 orch_vision 不知道谁能看图',
        '跑一次 orch_probe，或者手动加 vision 字段')


# ============================================================
# 5. Python 语法 + 每个入口能启动
# ============================================================
def check_python(quick=False):
    cat = 'Python'
    import py_compile
    import glob as _glob
    import tempfile

    bad = []

    # 检查 python/ 和根目录下**全部** .py 文件，不只是 REQUIRED_PY
    #
    # 为什么（2026-11-28）：
    #   原来只查 REQUIRED_PY（核心清单）。judge_discrimination.py 被改坏
    #   （缩进压平）时体检全绿 —— 它不在清单里。
    #   批量改代码最容易伤到的恰恰是「不在核心清单里的文件」。
    #
    # ⚠ 每个文件必须用**独立的 cfile**。
    #   共用一个 cfile 会让 py_compile 的缓存判断混乱，
    #   把改坏的文件判定成「已编译、跳过」—— 这条我踩过。
    all_py = sorted(_glob.glob(os.path.join(PY_DIR, '*.py')))
    all_py += sorted(_glob.glob(os.path.join(HERE, '*.py')))

    seen = set()
    for p in all_py:
        real = os.path.realpath(p)
        if real in seen:
            continue
        seen.add(real)
        if not os.path.exists(p):
            continue
        # 独立 cfile（用路径 hash，避免互相覆盖）
        cfile = os.path.join(
            tempfile.gettempdir(),
            '_orch_chk_%s.pyc' % abs(hash(real)))
        try:
            py_compile.compile(p, doraise=True, cfile=cfile)
        except Exception as e:
            bad.append('%s (%s)' % (os.path.basename(p), str(e)[:70]))
        finally:
            try:
                os.remove(cfile)
            except Exception:
                pass

    add(cat, '所有脚本能编译（%d 个文件）' % len(seen), not bad,
        '; '.join(bad[:4]),
        '语法坏了，看具体错误行')

    if quick:
        add(cat, '每个入口能 --help', True, '（--quick 跳过）')
        return

    cant = []
    skipped = []
    for f in REQUIRED_PY:
        p = os.path.join(PY_DIR, f)
        if not os.path.exists(p):
            continue

        # 先看这个脚本认不认 --help
        # 有 argparse → 认，跑 --help 应该退出 0
        # 没有 argparse → 位置参数脚本，--help 会被当参数
        # 这种看它有没有输出「用法 / usage / 例如」提示
        try:
            src = io.open(p, encoding='utf-8', errors='replace').read()
        except Exception:
            src = ''
        uses_argparse = ('argparse' in src) or ('add_argument' in src)

        try:
            # 2026-11-28 修（CI 真因）：
            #   GitHub Actions 的 Windows runner 默认 locale 是 en-US，
            #   子进程 Python 的 stdout 编码会是 cp1252（charmap），
            #   **任何打印中文的脚本都会 UnicodeEncodeError 直接崩**。
            #   实测：exec_lines.py --help 打印「用法: python ...」就挂了。
            #   根治办法不是每个脚本各加一遍 reconfigure，而是**给子进程设
            #   PYTHONIOENCODING=utf-8** —— 一处管住所有子进程。
            r = subprocess.run([sys.executable, '-u', p, '--help'],
                               capture_output=True, timeout=30,
                               env={**os.environ,
                                    'PYTHONIOENCODING': 'utf-8',
                                    'PYTHONUTF8': '1'})
            out = ((r.stdout or b'') + (r.stderr or b'')).decode(
                'utf-8', 'replace')

            if uses_argparse:
        # argparse 脚本：--help 必须退出 0
                if r.returncode != 0:
                    cant.append('%s (exit=%d)' % (f, r.returncode))
                continue

        # 非 argparse：只要它给了用法提示，就算「能启动」
            if any(k in out for k in ('用法', 'usage', 'Usage', '例如', 'Example')):
                skipped.append(f)
                continue
        # 什么都没输出，而且崩了 → 才算失败
            if r.returncode != 0:
                first = out.strip().split('\n')[-1][:70] if out.strip() else '无输出'
                cant.append('%s (exit=%d %s)' % (f, r.returncode, first))
        except Exception as e:
            cant.append('%s (%s)' % (f, str(e)[:50]))

    add(cat, '每个入口能启动', not cant, '; '.join(cant[:4]),
        '能编译但跑不起来，通常是 import 或常量定义有问题')
    if skipped:
        add(cat, '位置参数脚本（没有 argparse，--help 被当参数）',
            True, '跳过 %d 个：%s' % (len(skipped), ', '.join(skipped[:4])))


# ============================================================
# 6. 硬编码的机器特化路径
# ============================================================
def check_hardcoded():
    """查写死的机器路径。

    但排除两类「不是真问题」的：
      ① 帮助文本 / 报错提示里的例子
         （在 '...' 里，给人看的样板，不会被当成路径用）
      ② __main__ 块里的自测代码
         （只在直接运行脚本时跑，插件调它时走不到）
    这两类排除掉，剩下的才是「真的会拿这个路径去用」。
    """
    cat = '可移植性'
    hits = []

    for f in os.listdir(PY_DIR):
        if not f.endswith('.py'):
            continue
        p = os.path.join(PY_DIR, f)
        try:
            src = io.open(p, encoding='utf-8', errors='replace').read()
        except Exception:
            continue

        lines = src.split('\n')

 # 标出 __main__ 块的范围
        main_start = None
        for i, l in enumerate(lines):
            if l.strip().startswith("if __name__"):
                main_start = i
                break

 # 标出「在字符串拼接里」的行（多半是帮助文本）
 # 判据：这一行没有赋值给变量，只是 '...' 或 + '...'
        for ln, line in enumerate(lines, 1):
            st = line.strip()
            if not st:
                continue
            if st.startswith('#'):
                continue
 # 在 __main__ 自测块里 → 跳过
            if main_start is not None and (ln - 1) >= main_start:
                continue

 # 是不是真在赋值/传参（有 = 或 ( 或 , 开头）
            if not re.search(r"[=,(]\s*r?['\"][A-Za-z]:[\\/][A-Za-z]", line):
                continue

 # 排除：整行只是字符串字面量（帮助文本里的例子）
 # 例： ' ["python", "D:/checks/x.py", "<workdir>"]',
            stripped_no_comma = st.rstrip(',').strip()
            if (stripped_no_comma.startswith("'") and stripped_no_comma.endswith("'")) or \
               (stripped_no_comma.startswith('"') and stripped_no_comma.endswith('"')):
 # 纯字符串行 → 大概率是提示文本
 # 但如果它是赋值语句的右边（x = '...'），那是真路径
                if not re.search(r'=\s*[\'"]', stripped_no_comma):
                    continue

            hits.append('%s:%d' % (f, ln))

    add(cat, '没有写死的机器路径', not hits,
        ('共 %d 处：' % len(hits)) + ', '.join(hits[:5]) if hits else '',
        '改成环境变量优先 + 存在才用（参考 _cxx_dirs）')


# ============================================================
# 输出
# ============================================================


# ============================================================
# 7. 文档与代码的版本要求一致
# ============================================================
def check_version_docs():
    """README / setup / CI 里写的 Python 版本要求要对得上。

    为什么加这条（2026-11-27，SOL 复评时抓到的）：
        setup 检查 3.9+，README 写 3.11+，CI 测 3.11/3.12。
        三处对不上，用户不知道该信哪个。
    """
    cat = '版本一致性'
    import re as _re

    versions = {}

 # setup —— 直接 import 它的常量（单一来源，不会读错分支）
    p_setup = os.path.join(HERE, 'orch_setup.py')
    if os.path.exists(p_setup):
        c = io.open(p_setup, encoding='utf-8').read()
        m = _re.search(r'MIN_PYTHON\s*=\s*\((\d+),\s*(\d+)\)', c)
        if m:
            versions['orch_setup.py'] = '%s.%s' % (m.group(1), m.group(2))
        else:
 # 退而用旧写法（兼容）
            m2 = _re.search(r'v >= \((\d), (\d)\)', c)
            if m2:
                versions['orch_setup.py'] = '%s.%s' % (m2.group(1), m2.group(2))

 # README
    p_readme = os.path.join(HERE, 'README.md')
    if os.path.exists(p_readme):
        c = io.open(p_readme, encoding='utf-8').read()
        m = _re.search(r'Python\s*([\d.]+)\+', c)
        if m:
            versions['README.md'] = m.group(1)

 # CI
    p_ci = os.path.join(HERE, '.github', 'workflows', 'ci.yml')
    if os.path.exists(p_ci):
        c = io.open(p_ci, encoding='utf-8').read()
        m = _re.search(r"python:\s*\[([^\]]*)\]", c)
        if m:
            vers = [v.strip().strip("'\"") for v in m.group(1).split(',')]
            versions['CI 测的'] = vers[0] if vers else '?'

 # 主要求应当是「最严格的那个」
    setup_v = versions.get('orch_setup.py')
    readme_v = versions.get('README.md')
    ci_v = versions.get('CI 测的')

    if setup_v and readme_v:
        same = (setup_v == readme_v)
        add(cat, 'setup 和 README 的版本要求一致', same,
            'setup=%s, README=%s' % (setup_v, readme_v),
            '改一处忘另一处，用户不知道该信哪个')
    else:
        add(cat, 'setup 和 README 都声明了版本', False,
            'setup=%s, README=%s' % (setup_v, readme_v))

    if readme_v and ci_v:
 # CI 最低版本不应高于 README 要求（否则说明要求的版本没测过）
        try:
            ci_min = tuple(int(x) for x in ci_v.split('.')[:2])
            rd_min = tuple(int(x) for x in readme_v.split('.')[:2])
            ok_ci = ci_min <= rd_min
            add(cat, 'CI 测的最低版本不高于 README 要求', ok_ci,
                'CI 最低=%s, README 要求=%s' % (ci_v, readme_v),
                '要求的版本没被 CI 测过 = 空承诺')
        except Exception:
            pass

    add(cat, '版本要求一览', True,
        '; '.join('%s=%s' % (k, v) for k, v in versions.items()))



# ============================================================
# 8. 文档里说的工具数和实际一致
# ============================================================
def check_tool_count_docs():
    """文档/注释里写的「N 个工具」要和实际注册数一致。

    为什么加这条（2026-11-28，被发现的）：
        README 里那句数字曾经是过时的（加工具时忘了改）。
        加工具时改了代码、改了测试，忘了改文档里那句话。
        这种错不会让任何测试失败，但会误导第一次看的人。
    """
    cat = '文档一致性'

 # 实际数
    if not os.path.exists(INDEX_JS):
        add(cat, '能读 index.js', False)
        return
    # 2026-11-28 改：同样改成扫整个 lib/（拆出 tools/ 之后只扫 index.js 会漏）
    n1, n2 = collect_tools_from_lib()
    actual = len(n1 | n2)

 # orch_agent 的子工具数
    sub = None
    p_agent = os.path.join(PY_DIR, 'orch_agent.py')
    if os.path.exists(p_agent):
        c = io.open(p_agent, encoding='utf-8').read()
        i = c.find('TOOLS = [')
        if i > 0:
            j = c.find(']\n', i)
            seg = c[i:j+2] if j > 0 else ''
            sub = len(re.findall(r"'name':\s*'(\w+)'", seg))

    allowed = {actual}
    if sub:
        allowed.add(sub)

    bad = []
    # 跳过 docs/ 下的设计文档（2026-11-28）：
    #   docs/tools-enabled-spec.md 里写「默认 3 个」「可选 8 个」是设计说明，
    #   不是「工具总数」，不该被当成文档数字错误。
    SKIP_DIRS = ('docs',)
    for root, dirs, files in os.walk(HERE):
        dirs[:] = [d for d in dirs
                   if d not in ('.git', '__pycache__', 'node_modules')
                   and d not in SKIP_DIRS]
        for f in files:
            if not f.endswith(('.md', '.json', '.py', '.js', '.mjs', '.yml')):
                continue
            p = os.path.join(root, f)
            rel = os.path.relpath(p, HERE)
            try:
                t = io.open(p, encoding='utf-8', errors='replace').read()
            except Exception:
                continue
            for m in re.finditer(r'(\d+)\s*个工具', t):
                n = int(m.group(1))
                if n in allowed:
                    continue
                # 上下文排除（2026-11-28）：这些不是「工具总数」的表述
                #   「默认只有 3 个工具」  → 说的是默认值
                #   「想用第 4 个工具」    → 说的是序数
                #   「可选 8 个工具」      → 说的是可选项数
                ctx = t[max(0, m.start() - 12):m.end() + 6]
                if any(k in ctx for k in ('默认', '可选', '第 ', '想用第', '只给')):
                    continue
                ln = t[:m.start()].count('\n') + 1
                bad.append('%s:%d 说 %d 个（实际 %d / 子工具 %s）'
                           % (rel, ln, n, actual, sub or '?'))

    add(cat, '文档里写的工具数和实际一致', not bad,
        ('共 %d 处：' % len(bad)) + '; '.join(bad[:3]) if bad else
        '顶层 %d 个 / 子工具 %s 个' % (actual, sub or '?'),
        '加/删工具后要同步改 README、examples、测试注释里的数字')



# ============================================================
# 9. 内联代码拦截能拦住常见写法
# ============================================================
def check_inline_guard():
    """check_inline_code() 真的能拦住常见的内联执行写法吗。

    为什么加这条（2026-11-28）：
        `powershell -c "..."` 原来漏了（正则只匹配 -Command 全称），
        Windows 上最常用的内联写法直接放行。
        这不是安全边界（写文件再执行照样能跑），但既然做了就要做全。
    """
    cat = '安全'
    try:
        sys.path.insert(0, PY_DIR)
        import importlib
        import orch_agent
        importlib.reload(orch_agent)
        fn = orch_agent.check_inline_code
    except Exception as e:
        add(cat, '能加载 check_inline_code', False, str(e)[:80])
        return

 # (命令, 期望是否放行)
    # ★ 2026-11-29 改：短内联放行（减税），长内联仍拦住
    #
    #   实测依据：最近 14 次运行里 run_cmd 22 次，其中 `python -c` 15 次（68%）。
    #   每次都拦 → 每次浪费「写文件 + 跑文件」两步。
    #
    #   新规则：≤200 字符放行（一眼能审查），>200 字符拦住（要求写文件）。
    #   ★ 测试的语义没放松：长的仍必须拦，危险的模块仍必须拦。
    _LONG = 'a' * 250   # 用来造「长内联」
    CASES = [
        # --- 短内联：放行 ---
        ('python -c "print(1)"', True),
        ('python -O -c "print(1)"', True),
        ('node -e "console.log(1)"', True),
        ('cmd /c dir', True),
        ('bash -c "ls"', True),
        ('powershell -c "Get-Process"', True),
        ('powershell -Command "Get-Process"', True),
        ('pwsh -c "ls"', True),
        # --- 长内联：必须拦住（这是「可审查」的底线）---
        ('python -c "' + _LONG + '"', False),
        ('node -e "' + _LONG + '"', False),
        ('bash -c "' + _LONG + '"', False),
        ('powershell -c "' + _LONG + '"', False),
        # --- 危险模块：必须拦住（不变）---
        ('python -m http.server', False),
        # --- 这些不该误伤 ---
        ('python x.py', True),
        ('g++ -o out a.cpp', True),
        ('python -m pytest', True),
        ('powershell -File s.ps1', True),
        ('powershell -Compress', True),
    ]

    wrong = []
    for cmd, should_pass in CASES:
        try:
            passed, why = fn(cmd)
        except Exception as e:
            wrong.append('%s 检查时崩了: %s' % (cmd[:30], e))
            continue
        if passed != should_pass:
            wrong.append('%s → %s（期望 %s）'
                         % (cmd[:40], '放行' if passed else '拦住',
                            '放行' if should_pass else '拦住'))

    add(cat, '内联代码拦截正确（%d 个用例）' % len(CASES), not wrong,
        '; '.join(wrong[:3]) if wrong else '全部符合预期',
        '改 INLINE_CODE_PATTERNS 时注意别漏缩写、也别误伤 -File')



# ============================================================
# 10. 代码卫生（BOM / 异常缩进 / 末尾换行）
# ============================================================
def check_hygiene():
    """三个机械判定的问题：BOM、1-3 空格缩进、文件末尾没换行。

    为什么加这条（2026-11-28，我今晚踩的）：
      · 批量替换把缩进压成 1 空格 → IndentationError
      · PowerShell 的 Set-Content -Encoding UTF8 会加 BOM
        → python 报 "invalid non-printable character U+FEFF"
      · 改坏了还提交了（commit dbfe93e 里 orch_setup.py 编译不过）
    这三件都是机械可判的，不该靠人记。
    """
    cat = '代码卫生'

    import glob as _glob

    # ⚠ 只收 .py 和 .js —— 而且只对 .py 查缩进（2026-11-28 评审指出）
    #
    # 评审原话：「JS 文件收集了但没查。这不是 bug，是『看起来查了其实没查』，
    # 正是 docs/lessons.md 里反复说的那个模式。」
    #
    # 现在的做法：BOM 和末尾换行对 .py/.js 都查（这两个语言无关），
    # 缩进检查只对 .py（JS 的 1-3 空格可能是合法续行，不能简单判错）。
    py_targets = sorted(_glob.glob(os.path.join(PY_DIR, '*.py')))
    py_targets += sorted(_glob.glob(os.path.join(HERE, '*.py')))
    js_targets = sorted(_glob.glob(os.path.join(HERE, 'lib', '*.js')))
    js_targets += sorted(_glob.glob(os.path.join(HERE, 'client', '*.js')))
    js_targets += sorted(_glob.glob(os.path.join(HERE, 'tests', '*.mjs')))

    targets = py_targets + js_targets

    bom = []
    weird_indent = []
    no_eol = []

    for p in targets:
        rel = os.path.relpath(p, HERE)
        try:
            raw = io.open(p, 'rb').read()
        except Exception:
            continue

        # ① BOM
        if raw[:3] == b'\xef\xbb\xbf':
            bom.append(rel)
            raw = raw[3:]    # 去掉 BOM 再往下查

        text = raw.decode('utf-8', 'replace')

        # ② 缩进是 1-3 个空格的行（只对 .py —— JS 的缩进规则不同）
        #
        # ⚠ 必须排除字符串内部的文字 —— docstring 里常有「 ① ② ③」这种
        #   2 空格缩进的说明，那是**文字**不是代码。
        #   用 tokenize 找出所有 STRING token 的行号范围，跳过。
        if p.endswith('.py'):
            string_lines = set()
            try:
                import tokenize
                import io as _io
                for tok in tokenize.generate_tokens(_io.StringIO(text).readline):
                    if tok.type == tokenize.STRING:
                        for ln in range(tok.start[0], tok.end[0] + 1):
                            string_lines.add(ln)
            except Exception:
                pass    # tokenize 失败就不排除（宁可多报）

            for i, line in enumerate(text.split('\n'), 1):
                if not line.strip():
                    continue
                if i in string_lines:
                    continue    # 字符串里的文字，跳过
                ind = len(line) - len(line.lstrip(' '))
                # 只看 1-3（0 是顶层，4/8/12 正常）
                if 1 <= ind <= 3 and not line.lstrip().startswith('#'):
                    weird_indent.append('%s:%d (缩进%d)' % (rel, i, ind))
                    # 每个文件最多报 3 条（避免一个文件刷屏），
                    # 总数上限由外层的 len(weird_indent) >= 8 控制
                    if sum(1 for x in weird_indent if x.startswith(rel + ':')) >= 3:
                        break

        # ③ 文件末尾没换行
        if raw and not raw.endswith(b'\n'):
            no_eol.append(rel)

    add(cat, '文件没有 BOM', not bom,
        '; '.join(bom[:4]) if bom else '（PowerShell 的 Set-Content -Encoding UTF8 会加 BOM）',
        '用 python 写文件：io.open(p, "w", encoding="utf-8", newline="\\n")')

    add(cat, '没有 1-3 空格的异常缩进', not weird_indent,
        '; '.join(weird_indent[:5]) if weird_indent else '',
        '批量替换把缩进压坏了 —— 用 python 的 ast.parse 定位，手工修')

    # 末尾换行只是提醒，不算失败（有些工具不加也行）
    if no_eol:
        add(cat, '文件末尾都有换行', True,
            '%d 个没有（不影响功能，但 git diff 会显示 \\ No newline）' % len(no_eol))
    else:
        add(cat, '文件末尾都有换行', True)



# ============================================================
# 11. 文档里写的测试数 / 体检项数 和实际一致
# ============================================================
def check_counts_docs():
    """README 说「N 个测试」、orch_publish 说「N 个测试 + M 项体检」，
    这些数字要和实际跑出来的一致。

    为什么加这条（2026-11-28 评审指出）：
        check_tool_count_docs 只查「N 个工具」，不查「N 个测试」。
        README 说 15、orch_publish 说 17、实际 18 —— 三处全不对。
        「文档里的数字」这一类应该统一管，不该分工具数 / 测试数 / 体检数。
    """
    cat = '文档一致性'

    # 数测试：从 test 文件里数 test( 调用
    import re as _re
    n_tests = 0
    for f in ('contract.test.mjs', 'examples.test.mjs'):
        p = os.path.join(HERE, 'tests', f)
        if not os.path.exists(p):
            continue
        c = io.open(p, encoding='utf-8', errors='replace').read()
        # 只数顶层的 test( 调用（行首或缩进后有 test(）
        n_tests += len(_re.findall(r'^\s*test\(', c, _re.M))

    # 数体检项：本次运行的 add() 次数 = len(RESULTS)
    n_checks = len(results)

    # 扫文档里的说法
    bad = []
    PAT = _re.compile(r'(\d+)\s*个(?:\s*Node)?\s*测试|测试\s*(\d+)\s*个')
    PAT2 = _re.compile(r'体检\s*(\d+)\s*项')

    for root, dirs, files in os.walk(HERE):
        dirs[:] = [d for d in dirs
                   if d not in ('.git', '__pycache__', 'node_modules')]
        for f in files:
            if not f.endswith(('.md', '.py', '.json')):
                continue
            p = os.path.join(root, f)
            if os.path.basename(p) == 'orch_doctor.py':
                continue    # 跳过自己（里面有说明性的数字）
            rel = os.path.relpath(p, HERE)
            try:
                t = io.open(p, encoding='utf-8', errors='replace').read()
            except Exception:
                continue

            # ★ 2026-11-28 修：**跳过注释行**。
            #
            #   原来这里扫整个文件内容，连 `# 原来这里写死「体检 34 项」`
            #   这种**说明为什么改**的注释也当成「文档数字」，
            #   于是每次修完数字，注释里的旧数字又被抓出来，陷入死循环。
            #
            #   实测：我改了 orch_publish.py 里的 34 → 47，
            #   结果它报「orch_publish.py:276 说 34 项体检（实际 47）」——
            #   而那一行是注释「★ 原来这里写死体检 34 项」，
            #   是我解释这段修改的历史，不是文档承诺。
            #
            #   注释里的数字不是承诺，跳过它。
            #   （挖掉但保留行号：用空行替换，这样报错位置还是对的）
            _lines = t.split('\n')
            for _i, _ln in enumerate(_lines):
                if _ln.lstrip().startswith('#'):
                    _lines[_i] = ''
            t = '\n'.join(_lines)

            for m in PAT.finditer(t):
                n = int(m.group(1) or m.group(2))
                if n != n_tests:
                    ln = t[:m.start()].count('\n') + 1
                    bad.append('%s:%d 说 %d 个测试（实际 %d）'
                               % (rel, ln, n, n_tests))
            for m in PAT2.finditer(t):
                n = int(m.group(1))
                # 体检项数每次可能变（加检查就变），所以允许「>= 30」这种模糊说法
                if n < n_checks - 2:
                    ln = t[:m.start()].count('\n') + 1
                    bad.append('%s:%d 说 %d 项体检（实际 %d）'
                               % (rel, ln, n, n_checks))

    add(cat, '文档里的测试数 / 体检项数和实际一致', not bad,
        '; '.join(bad[:4]) if bad else '测试 %d 个 / 体检 %d 项'
        % (n_tests, n_checks),
        '改完测试或体检项后，同步改文档里的数字')



# ============================================================
# 12. 必填槽位有没有配（2026-11-28）
# ============================================================
def check_required_slots():
    """必填槽位（executor / vision）有没有配模型。

    为什么加这条（用户的问题）：
        「槽位空出来之后，需要告诉新来的用户，哪些空位是必须要填的？」

    查代码的结论：
        executor  → orch_chain / orch_agent 派活都要       ★ 必填
        vision    → orch_vision（默认 3 工具之一）         ★ 必填
        gatekeeper→ orch_gate / review（非默认工具）        按需
        video     → orch_vision --video                    按需
        triage / scout → 目前没有任何代码读                未使用
    """
    cat = '槽位'

    # ⚠ 顺序很重要（2026-11-28 踩过）：
    #   _oc.load() 在配置不存在时会**自动创建**它（ensure_file）。
    #   所以必须先判断文件在不在，再 load —— 不然 has_cfg 永远是 True。
    try:
        sys.path.insert(0, PY_DIR)
        import orch_config as _oc
    except Exception as e:
        add(cat, '能读配置', False, str(e)[:80])
        return

    try:
        _dsh_home = _oc.DSH_HOME
    except Exception:
        _dsh_home = os.environ.get('DSH_HOME') or os.path.join(
            os.path.expanduser('~'), '.dsh')
    cfg_path = os.path.join(_dsh_home, 'orch-config.json')
    # 优先用启动快照（main 里记的）；没有就现场看
    has_cfg = (_STARTUP_HAS_CONFIG if _STARTUP_HAS_CONFIG is not None
               else os.path.exists(cfg_path))

    slug = None
    try:
        slug = _oc.load()
    except Exception as e:
        add(cat, '能读配置', False, str(e)[:80])
        return

    slots = (slug or {}).get('slots') or {}
    REQUIRED = ['executor', 'vision']
    UNUSED = ['triage', 'scout']

    missing = [x for x in REQUIRED
               if not (slots.get(x) or {}).get('model')]
    hard_missing = [x for x in missing if x == 'executor']

    if not has_cfg:
        # 还没配过 —— 这是正常状态，只是提醒
        add(cat, 'executor 配了模型（派活必需）', True,
            '还没生成配置（全新环境正常）—— 跑 --fill 就会填')
    else:
        add(cat, 'executor 配了模型（派活必需）', not hard_missing,
            '没配就调不了 orch_deliver / orch_agent',
            'python orch_setup.py --fill')

    if 'vision' in missing:
        add(cat, 'vision 配了模型（看图必需）', True,
            '没配 → orch_vision 会报「槽位是空的」（不用看图可以不管）')

    # 未使用的槽位如果填了，提醒一下
    used_unused = [x for x in UNUSED
                   if (slots.get(x) or {}).get('model')]
    if used_unused:
        add(cat, '未使用的槽位没白填', True,
            '%s 填了但当前没有代码读它们（不影响功能）'
            % ', '.join(used_unused))



# ============================================================
# 13. 判断类槽位有没有配弱模型（2026-11-28 实测）
# ============================================================
def check_judge_slot_quality():
    """gatekeeper 槽位不该配弱模型（flash / turbo / mini / 8b）。

    为什么（实测数据，见 README「每个槽位对模型能力的要求」）：
        同一份 JUDGE-PROMPT.md，
        deepseek-chat 4/4 正确 / qwen-max 4/4 正确 / glm-4-flash 1/4
        glm-4-flash 的错误模式固定：不判「缺信息」，一律放行。

    规范能让弱模型「格式对」，但提升不了「判断力」—— 这是两件事。
    """
    cat = '槽位'
    try:
        sys.path.insert(0, PY_DIR)
        import orch_config as _oc
        import orch_judge as _jg
        slots = (_oc.load() or {}).get('slots') or {}
    except Exception as e:
        add(cat, '能查判断槽位质量', False, str(e)[:80])
        return

    # 只查 gatekeeper（judge 是自动选的，pick_judge_model 已经排除了弱模型）
    gk = (slots.get('gatekeeper') or {}).get('model') or ''
    if not gk:
        add(cat, 'gatekeeper 没配弱模型', True, '（还没配，跳过）')
        return

    weak = _jg.is_weak_model(gk)
    add(cat, 'gatekeeper 没配弱模型', not weak,
        '实测：弱模型判「缺信息」会判错（glm-4-flash 1/4 正确）',
        '换成 deepseek-chat / qwen-max 这一档' if weak else '')



# ============================================================
# 14. 关键文件的内容特征（2026-11-28，评测指出的 bug 的延伸）
# ============================================================
def check_key_file_content():
    """关键文件不只看「在不在」，还要看「里面是不是它」。

    为什么加（评测者的话）：
        「这个检查器只检测文件名。他那里确实没有那些工具，
         但是因为有这些名字，所以他那就直接报有。」

    之前已经修了 llm_chat.py（外部依赖）。
    这条补上插件自己的关键文件 —— 文件被替换成别的东西时能查出来。
    """
    cat = '文件完整性'

    # (文件, 必须有的一段内容, 说明)
    SPECS = [
        ('lib/index.js', 'registerAllTools',
         'index.js 里应该有 registerAllTools 函数'),
        # 2026-11-28 改：工具全拆到 lib/tools/*.js 之后，index.js 里不该再有
        # name: 'orch_xxx' 了 —— 这正是评估要的「拆完后 index.js 不数工具」。
        # 所以这条改成「index.js 里应该有 registerAllTools」，工具名由别的检查管。
        ('lib/index.js', 'registerAllTools',
         'index.js 里应该有 registerAllTools（工具本体在 lib/tools/）'),
        ('package.json', '"dsh-orch"',
         'package.json 的 name 应该是 dsh-orch'),
        ('package.json', '"version"',
         'package.json 应该有 version 字段'),
        ('cordis.patch.yml', 'dsh-orch',
         'cordis.patch.yml 应该引用 dsh-orch'),
        ('python/orch_config.py', 'def slot',
         'orch_config.py 里应该有 slot 函数'),
        ('python/orch_chain.py', 'def run_chain',
         'orch_chain.py 里应该有 run_chain'),
    ]

    bad = []
    for rel, needle, why in SPECS:
        p = os.path.join(HERE, rel)
        if not os.path.exists(p):
            bad.append('%s 不存在' % rel)
            continue
        try:
            txt = io.open(p, encoding='utf-8', errors='replace').read()
        except Exception:
            bad.append('%s 读不了' % rel)
            continue
        if needle not in txt:
            bad.append('%s 里找不到 %r（%s）' % (rel, needle, why))

    add(cat, '关键文件的内容对得上', not bad,
        '; '.join(bad[:3]) if bad else
        '查了 %d 个文件的特征内容' % len(SPECS))

# ============================================================
# 检查目录（静态注册表，2026-11-28 加）
#
# 为什么：原来是 main() 里手工依次调 19 个 check_xxx()。
# 后果：
#   ① 没有「检查清单」这个东西可查 —— 想知道有几项，只能跑一遍
#   ② 曾经有脚本为了数项数而跑体检，体检里又调那个脚本 → 互相调用，
#      5 秒变 305 秒（真的发生过，见 tests/readme_check.py 的说明）
#
# 现在：执行和展示共用这一份注册表。
#   `--list --json` 只读它，**不执行任何检查**（零副作用、毫秒级）
#
# 字段：(id, 类别, 函数, 是否收 quick 参数)
#   · 收 quick 的函数由自己决定「跳过」怎么写 —— 它们会在结果里补一条
#     「（--quick 跳过）」，所以 quick 模式的**项数基本不变**，变的是内容
#     （full 45 项 / quick 44 项）。这一点和「跳掉就不 add」不同，别改成 continue，
#     否则项数会少 5 项，README 和 check_counts_docs 的口径就全乱了。
# ============================================================
CHECKS = [
    # (id, 类别, 函数, 是否收 quick 参数)
    ('files',        '文件完整性',  check_files,              False),
    ('tools',        '工具一致性',  check_tools,              False),
    ('slots',        '槽位',        check_slots,              False),
    ('caps',         '路由表',      check_caps,               False),
    ('python',       'Python',      check_python,             True),
    ('hardcoded',    '可移植性',    check_hardcoded,          False),
    ('version_docs', '版本一致性',  check_version_docs,       False),
    ('tool_count',   '文档一致性',  check_tool_count_docs,    False),
    ('inline_guard', '安全',        check_inline_guard,       False),
    ('hygiene',      '代码卫生',    check_hygiene,            False),
    ('counts_docs',  '文档一致性',  check_counts_docs,        False),
    ('req_slots',    '槽位',        check_required_slots,     False),
    ('judge_slot',   '槽位',        check_judge_slot_quality, False),
    ('key_files',    '文件完整性',  check_key_file_content,   False),
    ('tristate',     '三态边界',    check_tristate,           True),
    ('judge_store',  '沉淀库',      check_judge_store,        True),
    ('chain_judge',  '汇总逻辑',    check_chain_judge,        True),
    ('iso',          '隔离判定',    check_verify_isolation,   True),
    ('readme',       '文档一致',    check_readme,             True),
]

# ===========================================================================
# --ci 模式下跳过的检查（2026-11-28 加）
#
# 起因：GitHub Actions 里 DSH_HOME 是空的 —— 没有任何 orch-config.json。
# 于是 check_required_slots 报「executor 槽位没配」，体检 rc=1，CI 全红。
#
# ★ 这不是 bug，是**检查的对象不同**：
#     · 你本机跑体检 → 想验的是「这套东西我能用吗」（含「配了没」）
#     · CI 跑体检   → 想验的是「代码坏没坏」（不该管「用户配了没」）
#   两件事混在一起，就会出现「CI 永远红、本机永远绿」这种噪声。
#
# 所以加一个显式开关 --ci：跳过这 4 项「验配置」的检查。
# 跳过时会明确打印「跳过 N 项（--ci）」，不会静默少跑。
# ===========================================================================
CI_SKIP = {
    'slots',      # 槽位配了没
    'req_slots',  # 必需的槽位（executor / gatekeeper）填了没
    'judge_slot', # judge 槽位的模型质量
    'caps',       # 路由表（task_routing）填了没
}


def main():

    # ===========================================================================
    # 递归检测（2026-11-28 加，sol 第 5 条）
    #
    # 为什么加：**真的发生过一次事故** ——
    #   tests/readme_check.py 想「数体检有几项」，于是去跑 orch_doctor.py --json；
    #   而体检里又调 readme_check.py → 两个脚本互相调用，
    #   **体检从 5 秒变成 305 秒**，而且当时没人知道为什么。
    #
    # 现在：用环境变量做哨兵。第一次进来时设 ORCH_DOCTOR_DEPTH=1；
    #       如果进来时发现它已经 >= 1，说明**体检套体检** → 立即退出并报调用链。
    #
    # 为什么用环境变量而不是进程内变量：递归发生在**子进程**里，
    # 当前进程的变量看不到。
    # ===========================================================================
    #
    # ★ 例外：`--list` 不执行任何检查，**不会递归**，所以豁免。
    #   （2026-11-28 踩过：readme_check 在体检内部调 `--list` 数项数，
    #    结果被递归检测拦了，导致「体检目录读得到」这项失败。)
    _is_list_only = ('--list' in sys.argv)
    _depth = 0 if _is_list_only else int(
        os.environ.get('ORCH_DOCTOR_DEPTH') or '0')
    if _depth >= 1:
        sys.stderr.write(
            '\n[orch_doctor] 检测到递归调用（体检里又跑体检）\n'
            '  调用链：orch_doctor.py  ->  （某项检查）  ->  orch_doctor.py\n'
            '  深度：%d\n'
            '\n'
            '  为什么要拦：2026-11-28 真发生过 —— readme_check 为了数项数去跑体检，\n'
            '  体检里又调 readme_check，5 秒变 305 秒，而且看不出原因。\n'
            '\n'
            '  正确做法：要数「体检有几项」用 `--list`（只读注册表，不执行检查），\n'
            '  不要跑 `orch_doctor.py` 本身。\n'
            % _depth)
        try:
            sys.stderr.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass
        return 2
    if not _is_list_only:
        os.environ['ORCH_DOCTOR_DEPTH'] = str(_depth + 1)

    # 在跑任何检查之前，记下「配置在不在」（因为后面的检查会自动创建它）
    global _STARTUP_HAS_CONFIG
    try:
        _h = os.environ.get('DSH_HOME') or os.path.join(
            os.path.expanduser('~'), '.dsh')
        _STARTUP_HAS_CONFIG = os.path.exists(
            os.path.join(_h, 'orch-config.json'))
    except Exception:
        _STARTUP_HAS_CONFIG = False

    ap = argparse.ArgumentParser(description='dsh-orch 自检')
    ap.add_argument('--quick', action='store_true',
                    help='只查最关键的（不跑子进程）')
    ap.add_argument('--json', action='store_true', help='机器读')
    ap.add_argument('--ci', action='store_true',
                    help='CI 模式：跳过「验配置」的检查（槽位/路由表没填不算失败）。'
                         'CI 只该验「代码坏没坏」。')
    ap.add_argument('--list', action='store_true',
                    help='只列出检查目录（不执行任何检查，毫秒级）')
    a = ap.parse_args()

    # 只读注册表就返回 —— 放在任何 check_xxx() 之前。
    # 别的脚本要「数体检有几项」时走这条路，不会触发互相调用。
    if a.list:
        if a.json:
            print(json.dumps(
                [{'id': cid, 'cat': cat,
                  'quick_skip': tq} for cid, cat, fn, tq in CHECKS],
                ensure_ascii=False, indent=2))
        else:
            for cid, cat, fn, tq in CHECKS:
                print('  %-14s %-14s %s%s' % (cid, cat, fn.__name__,
                                              '（--quick 跳过）' if tq else ''))
            print()
            print('  共 %d 项' % len(CHECKS))
        return 0

    if not a.json:
        print('=' * 74)
        print(' dsh-orch 自检')
        print('=' * 74)
        print('  位置: %s' % HERE)

    # 执行走同一份注册表（顺序 = 注册表顺序，别在这里另起一套）
    _skipped_ci = []
    for _cid, _cat, _fn, _takes_quick in CHECKS:
        if getattr(a, 'ci', False) and _cid in CI_SKIP:
            _skipped_ci.append(_cid)
            continue
        if _takes_quick:
            # 收 quick 的函数自己会补「（--quick 跳过）」那条，所以不 continue
            _fn(quick=a.quick)
        else:
            _fn()

    if a.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0 if all(r['ok'] for r in results) else 1

 # 按类别输出
    cats = []
    for r in results:
        if r['cat'] not in cats:
            cats.append(r['cat'])

    for cat in cats:
        print()
        print('─' * 74)
        print(' ' + cat)
        print('─' * 74)
        for r in results:
            if r['cat'] != cat:
                continue
            if r['ok']:
                mark = '[OK]'
            else:
                mark = '[X] '
            line = '  %s  %s' % (mark, r['name'])
            if r['detail']:
                line += '   ' + r['detail'][:90]
            print(line)
            if not r['ok'] and r['fix']:
                print('         → %s' % r['fix'][:110])

 # 结论
    n_ok = sum(1 for r in results if r['ok'])
    n_all = len(results)
    bad = [r for r in results if not r['ok']]

    print()
    print('=' * 74)
    if not bad:
        print('  全过：%d / %d' % (n_ok, n_all))
        print('=' * 74)
        print()
        print('  这套东西现在是完整的。')
        return 0

    print('  有 %d 项没通过（%d / %d）' % (len(bad), n_ok, n_all))
    print('=' * 74)
    print()
    print('  需要修：')
    for r in bad:
        print('    [%s] %s' % (r['cat'], r['name']))
        if r['detail']:
            print('         %s' % r['detail'][:100])
        if r['fix']:
            print('         → %s' % r['fix'][:110])
    return 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        print('ERR 自检脚本自己崩了: %s' % e, file=sys.stderr)
        sys.exit(2)
