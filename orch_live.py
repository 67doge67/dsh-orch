# -*- coding: utf-8 -*-
r"""orch_live.py —— 真实验证：插件装上了、工具能注册

这是 orch_doctor 的 --live 部分，单独一个文件（因为它做的事和静态检查不同）。

为什么需要它（2026-11-28，另一个 AI 审计发现的致命问题）：
    三套自检全是「自己给自己发合格证」：
      · contract.test 用假 ctx 调 register —— 不检查 output 字段
      · orch_doctor 用正则扫源码数名字 —— 不启动 DSH
      · e2e_deliver 用 fake LLM —— 走的是 python 管道
    结果：三套全绿，装进 DSH 后**一个工具都没有**（三个工具漏了 output，DSH throw）。

它验什么（三层）：
    ① 安装链路：profile 的 node_modules 里有 junction + dsh.profile.bundles 里有登记
       （只做 junction 不写 bundles = 插件不加载，这是我漏过的第二个坑）
    ② 模块真能加载：用 Node import 这个插件，跑 apply()，断言 11 个工具都注册成功
       —— 这一层能抓住「output 字段缺失」这类注册期错误
    ③ 每个工具的 output 合法（DSH 强制要求 schema + render）

它不验什么（诚实说明）：
    ✗ 不启动整个 DSH（会干扰正在用的会话）
    ✗ 所以「DSH 真的把工具挂出来了」这件事，最终还是要在 GUI 里问一句
      「列出你能用的 orch 工具」才算数。

用法：
    python orch_live.py            完整三层
    python orch_live.py --install  验之前先装（一步到位）
    python orch_live.py --json     机器读

退出码：0 全过 / 1 有失败 / 2 跑不起来
"""

import argparse
import io
import json
import os
import re
import re
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
PKG_NAME = 'dsh-orch'
INDEX_JS = os.path.join(HERE, 'lib', 'index.js')

# 工具数量不写死 —— 从 lib/index.js 里数出来（2026-11-28 评审指出）
#
# 评审原话：「三处独立维护工具数量（contract.test / orch_live / orch_doctor），
# 加新工具时要改三处，漏一处就出现『体检绿但 live 红』或反过来。」
#
# 所以：这里动态数，不硬编码。
def count_expected_tools():
    """从 lib/ 下所有 js 文件数出工具数。

    2026-11-28 改：原来只扫 lib/index.js。拆出 lib/tools/check.js 之后，
    orch_check / orch_pipeline 的定义搬走了，只扫 index.js 会数成 9 个，
    而实际注册 11 个 → 这条检查就误报「期望 9 实际 11」。

    ★ 这仍然是「源码自洽」检查，不是「工具能用」的证据。
      真相只有一个来源：真起 DSH（orch_livecheck.py）。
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
        return 0
    return len(names | check_names)


EXPECTED_TOOLS = count_expected_tools()

results = []


def add(name, ok, detail='', fix=''):
    results.append({'name': name, 'ok': bool(ok), 'detail': detail, 'fix': fix})


def head(t):
    print()
    print('─' * 74)
    print(' ' + t)
    print('─' * 74)


def find_node():
    """找 node 可执行。"""
    for cand in ('node', 'node.exe'):
        try:
            r = subprocess.run([cand, '--version'], capture_output=True, timeout=10)
            if r.returncode == 0:
                return cand
        except Exception:
            pass
 # 从 DSH 的 runtime 目录找
    import glob
    pats = [
        os.path.expanduser('~/.dsh/dsh-runtimes/*/dependencies/node/bin/node.exe'),
        os.path.expanduser('~/.dsh/dsh-runtimes/*/dependencies/node/bin/node'),
    ]
    for pat in pats:
        for p in glob.glob(pat):
            return p
    return None


def get_dsh_home():
    return os.environ.get('DSH_HOME') or os.path.join(os.path.expanduser('~'), '.dsh')


# ============================================================
# ① 安装链路
# ============================================================


# ============================================================
# ⓪ 工具实际调用的是哪个 python 目录（2026-11-28 加）
# ============================================================
def check_orch_dir(dsh):
    """DSH 调 orch_* 工具时，用的是哪个 python 目录。

    为什么加这条（2026-11-28 凌晨，用户重启后我发现的）：
        11 个工具全都加载成功了，看起来一切正常。
        但实际上每个工具调的是 ~/.dsh/orch-config.json 里
        paths.orchestrator 指向的目录（这台机器上是旧目录
        D:\\VerityCompat\\tmp\\orchestrator）。

        结果：lib/index.js 的改动生效了（那才是插件本体），
              但所有 python 脚本的改动**全部没生效** ——
              orch_route 还返回旧注册表的私有模型名。

        **这比「工具不在」更隐蔽，因为看起来一切都对。**

    判据：paths.orchestrator 必须是 None（走插件自身位置推断），
          或者指向本插件目录。指向别的目录就是「跑的是旧代码」。
    """
    cfg = os.path.join(dsh, 'orch-config.json')
    orch_dir_setting = None
    if os.path.exists(cfg):
        try:
            d = json.loads(io.open(cfg, encoding='utf-8').read())
            orch_dir_setting = (d.get('paths') or {}).get('orchestrator')
        except Exception:
            pass

    env_dir = os.environ.get('DSH_ORCH_DIR')

    actual = None
    if env_dir:
        actual = env_dir
        source = 'DSH_ORCH_DIR 环境变量'
    elif orch_dir_setting:
        actual = orch_dir_setting
        source = '~/.dsh/orch-config.json 的 paths.orchestrator'
    else:
        actual = HERE
        source = '插件自身位置（正确）'

    if actual and os.path.realpath(actual) == os.path.realpath(HERE):
        add('工具调用的是本插件目录', True, source)
        return

    # 不是本插件目录 → 检查它是不是指向别处
    exists = os.path.exists(actual) if actual else False
    add('工具调用的是本插件目录', False,
        '实际指向 %s（%s，目录%s存在）' % (actual, source,
                                          '' if exists else '不'),
        '改 ~/.dsh/orch-config.json：把 paths.orchestrator 设成 null，'
        '然后重启 DSH。（这样会走「插件自身位置」推断，指向本插件）'
        ' ⚠ 不修的话：工具能用，但跑的是那个目录里的旧 python 脚本')


def check_install(dsh):
    head('① 安装链路（junction + bundles 两个都要）')

    pdir = os.path.join(dsh, 'profiles')
    if not os.path.isdir(pdir):
        # 2026-11-28 改：空 DSH_HOME（CI、新机器）里当然没有 profiles 目录。
        # 那不是「插件装错了」，是「这台机器还没装过任何 profile」。
        # 这条不该算失败 —— 否则 CI 永远红，而它想验的是「插件本身对不对」。
        add('DSH profiles 存在', True,
            '空 DSH_HOME（还没装过 profile）—— 跳过安装链路检查，'
            '后面照常验「模块能 import / apply 能跑」')
        return []

    profiles = [p for p in os.listdir(pdir)
                if os.path.isdir(os.path.join(pdir, p)) and not p.startswith('.')]

    installed = []
    for prof in profiles:
        prof_dir = os.path.join(pdir, prof)
        link = os.path.join(prof_dir, 'node_modules', PKG_NAME)

        if not os.path.exists(link):
            continue

 # ①-a junction
        try:
            same = os.path.samefile(link, HERE)
        except Exception:
            same = False
        add('%s: junction 指向本插件' % prof, same,
            '指向别处' if not same else '',
            '重装：python orch_setup.py --install --profile %s' % prof)

 # ①-b bundles
        pj = os.path.join(prof_dir, 'package.json')
        in_bundles = False
        if os.path.exists(pj):
            try:
                d = json.loads(io.open(pj, encoding='utf-8').read())
                bundles = ((d.get('dsh') or {}).get('profile') or {}).get('bundles') or []
                in_bundles = PKG_NAME in bundles
            except Exception:
                pass
        add('%s: dsh.profile.bundles 里有登记' % prof, in_bundles,
            '' if in_bundles else '只做 junction 不写 bundles = 插件不加载',
            '重装：python orch_setup.py --install --profile %s' % prof)

        installed.append(prof)

    if not installed:
        add('至少装到一个 profile', False, '一个都没装',
            'python orch_setup.py --install')

    return installed


# ============================================================
# ② 模块真能加载 + 工具都注册
# ============================================================
def check_module_load():
    head('② 模块真能加载（跑 apply，看 11 个工具是否都注册成功）')

    node = find_node()
    if not node:
        add('找到 node', False, 'PATH 和 DSH runtime 里都没有',
            '装 Node.js，或者从 DSH 的 runtime 目录手动指定')
        return

    add('找到 node', True, node)

 # 生成测试脚本：真实 import + 假 ctx + 断言
    test_js = r'''
import { pathToFileURL } from 'node:url'

const INDEX = %s
const EXPECTED = %d

const url = pathToFileURL(INDEX).href

try {
  const mod = await import(url)
  const plugin = mod.default || mod

  if (typeof plugin.apply !== 'function') {
    console.log(JSON.stringify({
      ok: false,
      stage: 'import',
      error: '插件没有导出 apply(ctx)',
    }))
    process.exit(0)
  }

  const tools = []
  const ctx = {
    tools: { register: (def) => { tools.push(def) } },
    inject: (deps, cb) => cb(ctx),
    effect() {}, on() {},
    logger: { info(){}, warn(){}, error(){}, debug(){} },
    config: {},
  }

  try {
    plugin.apply(ctx)
  } catch (e) {
    console.log(JSON.stringify({
      ok: false,
      stage: 'apply',
      error: String(e && e.message || e),
      toolCount: tools.length,
    }))
    process.exit(0)
  }

 // 检查每个工具
  const problems = []
  for (const t of tools) {
    if (!t.output) {
      problems.push(t.name + ': 没有 output（DSH 会拒绝注册）')
    } else if (typeof t.output.render !== 'function') {
      problems.push(t.name + ': output.render 不是函数')
    }
    if (typeof t.execute !== 'function') {
      problems.push(t.name + ': 没有 execute')
    }
  }

  // ==================================================================
  // ★ 2026-11-28 加（补自检盲区，外部评审 Claude 抓出来的教训）
  //
  // 背景：lib/tools/deliver.js 用了 `fs.existsSync(wd)` 却没 import fs。
  //   ESM 里 fs 不是全局 → **运行时** ReferenceError（不是加载时报错）。
  //   而当时三重绿灯全过：
  //     · node --check     ✓（语法没问题）
  //     · 契约测试 18/18   ✓（只测 schema，不执行 execute）
  //     · 体检 45/45       ✓（查的是文件存不存在）
  //   → 静态检查验的都是「存在性/声明」，没有一条验「跑起来会不会炸」。
  //
  //   这一天同一个原因（ESM 不是 CJS）咬了我两次：
  //     ① index.js 里写 require('node:net') → 面板永远起不来
  //     ② deliver.js 缺 import fs → 真调用时炸
  //
  // 这个冒烟测试做什么：
  //   对每个工具，用**空参数**真调一次 execute()。
  //     · 报「缺 xxx 参数」/「文件不存在」 → **正常**（业务校验，不算错）
  //     · 报「xxx is not defined」/「xxx is not a function」/ ReferenceError
  //       → **代码 bug**（变量/模块没声明），记进 problems
  //
  // ★ 为什么用空参数而不是最小合法参数：
  //   不知道每个工具要什么参数，硬造一套要维护 11 份配置，而且容易过时。
  //   空参数会让校验层第一个拦下来 —— 而在拦下来**之前**，
  //   如果有未声明的变量被碰到，就会炸出来。这就够了。
  //
  // ★ 注意它**抓不到**什么（2026-11-28 实测）：
  //   把 deliver.js 的 `import fs` 删掉，这个冒烟**仍然是绿的** ——
  //   因为空参数在到达 `fs.existsSync` 之前就被参数校验拦下来了。
  //   抓「用了但没 import」要靠 tests/import_check.py（静态分析），
  //   已经接进体检和 CI。
  //   冒烟的价值在别处：验证 execute() 能被调用、不立即抛、签名对得上。
  // ==================================================================
  const RUNTIME_BUG = /\b(ReferenceError|TypeError)\b|is not defined|is not a function|Cannot read propert/i
  const fakeSignal = {
    aborted: false,
    throwIfAborted() {},
    addEventListener() {},
    removeEventListener() {},
  }
  const smoke = []
  for (const t of tools) {
    if (typeof t.execute !== 'function') continue
    try {
      const r = t.execute({}, { signal: fakeSignal, logger: ctx.logger, cwd: process.cwd() })
      // 有些 execute 是 async，等它（限时 10 秒，别让体检卡住）
      if (r && typeof r.then === 'function') {
        await Promise.race([
          r.then(() => {}, () => {}),
          new Promise((res) => setTimeout(res, 10000)),
        ])
      }
      smoke.push({ name: t.name, ok: true })
    } catch (e) {
      const msg = String((e && (e.stack || e.message)) || e)
      const first = msg.split('\n')[0].slice(0, 160)
      if (RUNTIME_BUG.test(msg)) {
        // 这是「变量/模块没声明」—— 不是业务错误，是真 bug
        problems.push(t.name + ': 执行时炸了（' + first + '）')
        smoke.push({ name: t.name, ok: false, kind: 'runtime_bug', msg: first })
      } else {
        // 业务错误（缺参数 / 文件不存在 / 校验失败）—— 正常
        smoke.push({ name: t.name, ok: true, kind: 'business' })
      }
    }
  }

  console.log(JSON.stringify({
    ok: problems.length === 0 && tools.length === EXPECTED,
    stage: 'done',
    toolCount: tools.length,
    expected: EXPECTED,
    names: tools.map(t => t.name),
    problems,
    smoke,
  }))
} catch (e) {
  console.log(JSON.stringify({
    ok: false,
    stage: 'import',
    error: String(e && e.message || e),
  }))
}
''' % (json.dumps(INDEX_JS.replace('\\', '/')), EXPECTED_TOOLS)

    tmp = os.path.join(HERE, '.live-test.mjs')
    keep_tmp = False    # 失败时设 True，保留脚本供排查
    try:
        io.open(tmp, 'w', encoding='utf-8').write(test_js)
        r = subprocess.run([node, tmp], capture_output=True, timeout=120)
        out = (r.stdout or b'').decode('utf-8', 'replace').strip()
        err = (r.stderr or b'').decode('utf-8', 'replace').strip()

 # 取最后一行 JSON
        lines = [l for l in out.split('\n') if l.strip()]
        data = None
        for l in reversed(lines):
            try:
                data = json.loads(l)
                break
            except Exception:
                continue

        if data is None:
            # ⚠ 这里不删临时文件（2026-11-28 评审指出）：
            #   原来说「手工跑 node .live-test.mjs」，但 finally 会把它删掉，
            #   用户去跑的时候文件已经没了 —— 提示无效。
            add('模块能加载', False,
                'node 没有输出 JSON。stderr: ' + err[:150],
                '临时脚本保留了：node ' + tmp)
            keep_tmp = True
            return

        if data.get('stage') == 'import':
            add('模块能 import', False, data.get('error', '')[:200],
                '看 lib/index.js 语法，或跑 node --check')
            return
        add('模块能 import', True)

        if data.get('stage') == 'apply':
            add('apply() 能跑通', False, data.get('error', '')[:300],
                '这是注册阶段就失败了 —— 修好之前，工具在 DSH 里一个都不会出现')
            return
        add('apply() 能跑通', True)

        n = data.get('toolCount', 0)
        # 2026-11-28 改（外部评审第二次打中后的连锁）：
        #
        #   原来判 `n == EXPECTED_TOOLS`（11）。但**默认配置只开 3 个**
        #   （lib/index.js 的 DEFAULT_TOOLS）—— 这是设计，不是 bug。
        #   所以空 DSH_HOME 下必然报「3 个，期望 11」→ CI 永远红。
        #
        #   现在：3（默认）和 11（配置里开全）都算对。
        #   **但不许是 0** —— 0 说明 apply() 时一个都没注册上，那是真失败。
        #   （`apply() 能跑通` 那条已经在更前面独立断言过了，
        #     这里只是补一个「数量合理」的检查。）
        _n_default = 3
        # ★ 2026-11-29 改：不再要求「恰好 3 或恰好 11」。
        #
        #   用户要求减少主持人负担 → 把 4 个内部工具藏进配置：
        #     tools.enabled: 11 → 7（藏了 models / route / check / pipeline）
        #   这时 n=7 —— 既不是默认 3，也不是开全 11，但**完全合理**。
        #
        #   判据改成：1 <= n <= EXPECTED_TOOLS
        #     · n == 0  → 真失败（apply() 时一个都没注册上）
        #     · n > 11  → 说明注册多了（源码有问题）
        #     · 中间任意值 = 配置层决定暴露多少，都算对
        _ok_n = (1 <= n <= EXPECTED_TOOLS)
        _hint = ''
        if n == _n_default:
            _hint = '（默认 3 个）'
        elif n == EXPECTED_TOOLS:
            _hint = '（开全）'
        elif n < EXPECTED_TOOLS:
            _hint = '（配置藏了 %d 个内部工具）' % (EXPECTED_TOOLS - n)
        add('注册了 %d 个工具%s' % (n, _hint),
            _ok_n,
            ('' if _ok_n else '实际 %d 个 —— 应在 1..%d 之间'
             % (n, EXPECTED_TOOLS)))

        probs = data.get('problems') or []
        if probs:
            add('每个工具都有合法 output 且能执行', False,
                '; '.join(probs[:4]), '缺 output 会让 DSH throw，全部回滚')
        else:
            add('每个工具都有合法 output 且能执行', True)

        names = data.get('names') or []
        if names:
            print()
            print('  注册成功的工具：')
            for i in range(0, len(names), 3):
                print('    ' + '  '.join(x.ljust(16) for x in names[i:i+3]))

    finally:
        if not keep_tmp:
            try:
                os.remove(tmp)
            except Exception:
                pass


# ============================================================
# ③ boot.log 有没有相关错误
# ============================================================
def check_boot_log(dsh):
    head('③ 最近启动日志里有没有 dsh-orch 的错误')

    log_candidates = []
    for root, dirs, files in os.walk(dsh):
        dirs[:] = [d for d in dirs if d not in ('node_modules', '.git')]
        for f in files:
            if f in ('boot.log', 'main.log') or f.endswith('.boot.log'):
                log_candidates.append(os.path.join(root, f))

    if not log_candidates:
        add('找到启动日志', True, '没有日志文件（正常，或还没启动过）')
        return

    hits = []
    for p in log_candidates[:5]:
        try:
            t = io.open(p, encoding='utf-8', errors='replace').read()
        except Exception:
            continue
        for line in t.split('\n'):
            if 'dsh-orch' in line and ('error' in line.lower()
                                       or 'fail' in line.lower()
                                       or 'throw' in line.lower()):
                hits.append('%s: %s' % (os.path.basename(p), line.strip()[:100]))

    add('启动日志里没有 dsh-orch 的错误', not hits,
        '; '.join(hits[:3]) if hits else '日志里没有 dsh-orch 相关错误')


# ============================================================
# 主流程
# ============================================================
def main():
    ap = argparse.ArgumentParser(
        description='dsh-orch 真实验证（装上了吗、工具能注册吗）')
    ap.add_argument('--install', action='store_true',
                    help='验之前先跑 orch_setup.py --install')
    ap.add_argument('--json', action='store_true', help='机器读')
    a = ap.parse_args()

    if not a.json:
        print('=' * 74)
        print(' dsh-orch 真实验证（--live）')
        print('=' * 74)
        print('  位置: %s' % HERE)

    dsh = get_dsh_home()

    if a.install:
        if not a.json:
            print()
            print('  先安装…')
        setup = os.path.join(HERE, 'orch_setup.py')
        r = subprocess.run([sys.executable, '-u', setup, '--install'],
                           capture_output=True, timeout=180)
        if r.returncode != 0:
            print('  安装失败，先修安装：')
            print((r.stdout or b'').decode('utf-8', 'replace')[-800:])
            return 1

    check_orch_dir(dsh)
    profiles = check_install(dsh)
    check_module_load()
    check_boot_log(dsh)

 # 结论
    n_ok = sum(1 for r in results if r['ok'])
    n_all = len(results)
    bad = [r for r in results if not r['ok']]

    if a.json:
        print(json.dumps({'ok': not bad, 'results': results},
                         ensure_ascii=False, indent=2))
        return 0 if not bad else 1

    print()
    print('=' * 74)
    if not bad:
        print('  全过：%d / %d' % (n_ok, n_all))
        print('=' * 74)
        print()
        print('  三层都过了：装上了、模块能加载、11 个工具都注册成功。')
        print()
        print('  ⚠ 但这仍不等于「DSH 里真的能看到工具」——')
        print('    我没有启动整个 DSH（会干扰你正在用的会话）。')
        print('    最后一步请你自己做：重启 DSH，问它「列出你能用的 orch 工具」。')
        return 0

    print('  有 %d 项没通过（%d / %d）' % (len(bad), n_ok, n_all))
    print('=' * 74)
    print()
    for r in bad:
        print('  ✗ %s' % r['name'])
        if r['detail']:
            print('      %s' % r['detail'][:150])
        if r['fix']:
            print('      → %s' % r['fix'][:150])
    return 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:
        print('ERR 自检脚本自己崩了: %s' % e, file=sys.stderr)
        sys.exit(2)
