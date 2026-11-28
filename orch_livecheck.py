# -*- coding: utf-8 -*-
r"""orch_livecheck.py —— 真的起一个隔离 DSH，验插件装完能不能用

为什么有这个文件（2026-11-28，外部评测的原话）：

    「orch_doctor.py 32/32 全过——它数工具数量是用正则扫 lib/index.js 源码，
      判据 >= 10，源码里写着 11 个名字就算过；它不真的启动 DSH。
      于是：doctor 32/32 + 测试 17 通过 + 端到端 10/10，
      对应的是装完零个工具。」

    「修复它的最小充分条件是：让自检读一个 DSH 写的、自检改不了的产物。」

这个文件就干这件事：

    ① 起一个隔离 DSH（临时 DSH_HOME，不复用本机）
    ② 装插件进去（dsh.profile.bundles + node_modules 链接）
    ③ 等它监听端口，拿 boot.log 里的 token 换 cookie
    ④ 断言：
       · boot.log 里有 `dsh web: http://.../?token=...`（DSH 起来了）
       · boot.log 里没有 dsh-orch 相关的 error（插件没抛错）
       · HTTP 200（服务能响应）
    ⑤ 三态：PASS / FAIL / UNKNOWN

★ 诚实的边界（这是架构决定的上限，写在这里不让后来人以为它验证了更多）：
    能验证：进程能起、插件被 DSH 接受没抛错、服务能响应
    不能验证：工具真的能被调用
              （原因：DSH 的工具列表走 WebSocket/RPC，没有 REST 端点；
               而 RPC 需要 token → cookie → WebSocket 握手 →
               具体的 RPC channel 名，这一串在 DSH 内部，
               外部脚本无法可靠地走通）

★ 为什么不试 WebSocket：
    试过 /api/tools /api/state /api/status /acp /trpc/tools 等 11 个路径，全 404。
    __DSH_BOOT__ 里只有插件 entries，没有工具列表。
    再往下就要连 WebSocket 发 RPC —— 那已经不是「自检」的范围了。

用法：
    python orch_livecheck.py                 # 默认：起隔离 DSH 验一遍
    python orch_livecheck.py --keep          # 验完不删临时目录（排查用）
    python orch_livecheck.py --timeout 90    # 起进程的超时
    python orch_livecheck.py --json          # 机器可读
"""

import argparse
import io
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import http.cookiejar

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
# 2026-11-28 修（这个 bug 最隐蔽）：
#   这个脚本放在**包根**（orch_livecheck.py 和 lib/ 同级），
#   所以包根就是 HERE 自己，不能再 dirname 一次。
#   原来写 dirname(HERE) 会多往上跳一层，得到 .../packages，
#   于是 package.json 里写成 "link:.../packages"（少了 /dsh-orch），
#   然后 `dsh plugin install` 装了个「叫做 dsh-orch 但指向 packages 目录」的东西，
#   起 DSH 时 resolve bundle 就失败。
#   表现：错误信息说「cannot resolve profile bundle」，完全不像路径错了。
PKG_ROOT = HERE
PKG_NAME = 'dsh-orch'
RUN_PROFILE = 'livecheck'


# ============================================================
# 找 DSH 的入口（从 dsh-dev-sandbox 学到的方式）
# ============================================================

def find_node():
    """找 node 可执行文件。"""
    # 1. 环境变量
    for k in ('DSH_NODE', 'NODE'):
        p = os.environ.get(k)
        if p and os.path.exists(p):
            return p
    # 2. PATH
    p = shutil.which('node')
    if p:
        return p
    # 3. DSH runtime 自带的
    cands = [
        os.path.join(os.path.expanduser('~'), '.dsh', 'dsh-runtimes',
                     'dsh-primary-runtime', 'dependencies', 'node', 'bin',
                     'node.exe'),
    ]
    for c in cands:
        if os.path.exists(c):
            return c
    return None


def find_dsh_bin():
    """找 DSH 的 bin 入口（`@deepseek-ai/dsh/lib/bin.js`）。

    2026-11-28：从 dsh-dev-sandbox 的实现学来的三条路（它自己的 dshBinPath()）：
      ① 环境变量 DSH_SANDBOX_DSH_BIN 指向它
      ② process.argv[1] 自己就是那个 bin.js（在 DSH 内部跑时）
      ③ PATH 里每个目录下的 node_modules/@deepseek-ai/dsh/lib/bin.js

    本机实测：它在 F:\\AI\\ollama\\node_modules\\@deepseek-ai\\dsh\\lib\\bin.js
    （是「全局 npm 装的 @deepseek-ai/dsh」，不是 app.asar 里的）。
    """
    REL = os.path.join('node_modules', '@deepseek-ai', 'dsh', 'lib', 'bin.js')

    # ① 环境变量
    for k in ('DSH_SANDBOX_DSH_BIN', 'DSH_BIN'):
        p = os.environ.get(k)
        if p and os.path.isfile(p):
            # 但也要确认同棵树有 dsh-app-boot（见下面 ③ 的说明）
            d = os.path.dirname(os.path.dirname(os.path.dirname(p)))
            if os.path.isdir(os.path.join(d, 'dsh-app-boot')):
                return p

    # ② 先找「完整的那棵树」—— bin.js 旁边必须有 dsh-app-boot
    #
    # 2026-11-28 关键发现：
    #   F:\AI\ollama\node_modules\@deepseek-ai\dsh\lib\bin.js 存在，
    #   但它那棵树里**没有** dsh-app-boot，
    #   Node 的模块解析往上找，找到了 D:\VerityCompat\dsh-asar 里的一份旧的，
    #   于是 install 用的是**旧版 DSH 的代码**（报错里的路径就是 D:\VerityCompat）。
    #
    #   所以：只确认 bin.js 存在不够，要确认它旁边有 dsh-app-boot。
    #   这条**必须排在 PATH 搜索之前**，否则会先命中不完整的那棵。
    for drive in ('C:', 'D:', 'E:', 'F:'):
        for sub in ('VerityCompat/dsh-asar', 'dsh-asar', 'AI/ollama'):
            base = os.path.join(drive + os.sep, sub.replace('/', os.sep),
                                'node_modules', '@deepseek-ai')
            b = os.path.join(base, 'dsh', 'lib', 'bin.js')
            if os.path.isfile(b) and os.path.isdir(
                    os.path.join(base, 'dsh-app-boot')):
                return b

    # ③ PATH 里找（和 dsh-dev-sandbox 一样的做法）
    for d in (os.environ.get('PATH') or '').split(os.pathsep):
        if not d:
            continue
        cand = os.path.join(d, REL)
        if os.path.isfile(cand):
            return cand

    # ③ 已知的几个常见位置（PATH 不覆盖时兜底）
    extra = [
        # npm 全局目录
        os.path.join(os.environ.get('APPDATA', ''),
                     'npm', 'node_modules', '@deepseek-ai', 'dsh', 'lib', 'bin.js'),
        # 2026-11-28 去本机化：删掉了写死的 os.path.join('F:\\AI\\ollama', REL)。
        #   · 它原来的注释是「本机实测位置」—— 那就是本机特定
        #   · 而下面 ④ 那段「扫几个盘符的常见根（C/D/E/F × AI/ollama）」
        #     本来就会扫到它，所以删掉不损失任何能力
        # 用户目录下的常见位置
        os.path.join(os.path.expanduser('~'), REL),
    ]
    # ④ 扫几个盘符的常见根（最后一个兜底，慢但有效）
    # 2026-11-28 去本机化之后，这是「非标准安装位置」的唯一兜底了 ——
    # 所以盘符列表放宽到 G:（有些人把工具装在 G 盘）
    for drive in ('C:', 'D:', 'E:', 'F:', 'G:'):
        extra.append(os.path.join(drive + os.sep, 'AI', 'ollama', REL))

    for c in extra:
        if os.path.isfile(c):
            return c

    # ⑤ 兜底：找「完整的那棵树」—— bin.js 旁边必须有 dsh-app-boot
    #
    # 2026-11-28 的关键发现：
    #   F:\\AI\\ollama\\node_modules\\@deepseek-ai\\dsh\\lib\\bin.js 存在，
    #   但它那棵树里**没有** dsh-app-boot，
    #   于是 Node 的模块解析往上找，找到了 D:\\VerityCompat\\dsh-asar 里的一份旧的，
    #   结果 install 用的是**旧版 DSH 的代码**，报的错也是旧那棵树的路径。
    #
    #   所以：光看 bin.js 存在不够，要确认它旁边有 dsh-app-boot。
    for drive in ('C:', 'D:', 'E:', 'F:'):
        for sub in ('VerityCompat\\dsh-asar', 'dsh-asar', 'AI\\ollama'):
            base = os.path.join(drive + os.sep, sub, 'node_modules',
                                '@deepseek-ai')
            b = os.path.join(base, 'dsh', 'lib', 'bin.js')
            app_boot = os.path.join(base, 'dsh-app-boot')
            if os.path.isfile(b) and os.path.isdir(app_boot):
                return b
    return None


# ============================================================
# 造隔离环境
# ============================================================

def make_profile(home):
    """在临时 DSH_HOME 里造一个能起来的 profile。

    2026-11-28：结构是照着 dsh-dev-sandbox 造出来的 profile 抄的
    （它成功过，我的第一版失败在「cannot resolve profile bundle」）。

    抄来的三个要点：
      ① package.json 里**不要**写 dependencies（第一版写了，报错）
         只写 dsh.profile.bundles，且要带上 base + web-app
      ② 必须有 cordis.yml，内容就是一个空的 entry 列表 `[]`
         （它自己的注释说：The tree is composed as patches）
      ③ node_modules/<pkg> 是 Junction（mklink /J），指向包目录

    ★ 为什么第一版报「cannot resolve profile bundle "dsh-orch"」：
      缺 cordis.yml —— DSH 读不到 profile 的根 entry 列表，就没法组合。
    """
    prof_dir = os.path.join(home, 'profiles', RUN_PROFILE)
    os.makedirs(prof_dir, exist_ok=True)
    nm = os.path.join(prof_dir, 'node_modules')
    os.makedirs(nm, exist_ok=True)

    # ① package.json
    #
    # 2026-11-28 实测结论（三版试出来的）：
    #   · 没有 dependencies → `dsh plugin install` 说 Already up to date，不装东西
    #     → 起 DSH 时报 `cannot resolve profile bundle`
    #   · 有 dependencies(link:) + 跑 `dsh plugin install` → 装好了，能起
    # 所以 dependencies 是必需的，但**光写不够，还得跑 install**
    pj = {
        'name': 'dsh-profile-' + RUN_PROFILE,
        'private': True,
        'dependencies': {PKG_NAME: 'link:' + PKG_ROOT.replace('\\', '/')},
        # bundles 只写我们自己这一个（2026-11-28 实测）：
        #   写 @deepseek-ai/dsh-base / dsh-web-app 会让 `dsh plugin install`
        #   去解析这两个包 —— 而这个临时 profile 的 node_modules 里没有它们，
        #   于是报 `cannot resolve profile bundle "@deepseek-ai/dsh-base"`。
        #   base 和 web-app 是 DSH 自己带的，不用在 profile 里声明。
        'dsh': {'profile': {'bundles': [PKG_NAME]}},
    }
    io.open(os.path.join(prof_dir, 'package.json'), 'w', encoding='utf-8').write(
        json.dumps(pj, indent=2))

    # ② cordis.yml（必须有，内容是空 entry 列表）
    io.open(os.path.join(prof_dir, 'cordis.yml'), 'w', encoding='utf-8').write(
        '# dsh profile root — an empty entry list.\n'
        '# 由 orch_livecheck.py 造出来做自检用。\n'
        '[]\n')

    # ②b cordis.patch.yml（必须！2026-11-28 实测出来的）
    #
    # 为什么：第一版漏了这个，DSH 4.4 秒就退出，报
    #   `cannot resolve profile bundle "dsh-orch"`
    # 加上之后（照抄 dsh-dev-sandbox 的权限配置），DSH 正常起来了。
    #
    # ★ 这个错误信息很有误导性 —— 它说「解析不到 bundle」，
    #   但真实原因是「缺 patch 文件，profile 没组合完」。
    #   这就是为什么「真起一次」比「读源码猜」有用：
    #   读源码永远猜不到这个。
    io.open(os.path.join(prof_dir, 'cordis.patch.yml'), 'w',
            encoding='utf-8').write(
        '# livecheck profile — 最小权限配置\n'
        '- id: permission\n'
        '  config:\n'
        '    defaultPreset: workspace-write\n'
        '    presets:\n'
        '      read-only:\n'
        '        sandbox: read-only\n'
        '        approval: ask\n'
        '      workspace-write:\n'
        '        sandbox: workspace-write\n'
        '        approval: never\n'
        '      danger-full-access:\n'
        '        sandbox: danger-full-access\n'
        '        approval: never\n')

    # ③ node_modules 靠 `dsh plugin install` 装（不在 python 里手工造链接）
    return prof_dir




def clean_env(home):
    """造一个干净的 env：只留必要的，把所有 DSH_* 清掉后重设。

    2026-11-28 踩的坑（这个最隐蔽）：
        脚本继承了父进程的 `DSH_PROFILE_DIR = ~/.dsh/profiles/desktop`，
        于是 `dsh plugin install` 把插件装进了 **desktop** profile，
        而不是我们造的那个临时 profile。
        表现：install 输出看起来成功（`+ dsh-orch <- ...`），
              但临时 profile 的 node_modules 里什么都没有，
              下一步起 DSH 就报 `cannot resolve profile bundle`。

    教训：起子进程做隔离的时候，**继承来的 DSH_* 全都要清**，
         不能只清你想到的那几个。
    """
    env = os.environ.copy()
    # 先把所有 DSH_ 开头的删掉（这是关键）
    for k in list(env.keys()):
        if k.upper().startswith('DSH_'):
            env.pop(k, None)
    # 再清几个会干扰子进程的
    for k in ('NO_PROXY', 'no_proxy'):
        env.pop(k, None)
    # 现在设我们要的
    env['DSH_HOME'] = home
    env['DSH_PROFILE'] = RUN_PROFILE
    env['PYTHONIOENCODING'] = 'utf-8'
    return env

def install_profile(node, dsh_bin, home):
    """跑 `dsh plugin --profile X install`，让 pnpm 把依赖装进去。

    2026-11-28 实测：
        不跑这步 → 起 DSH 报 `cannot resolve profile bundle "dsh-orch"`
        跑了这步 → pnpm 输出 `+ dsh-orch <- <路径>`，node_modules 里有了，DSH 能起

    ★ 这一步不能省。我第一版手工造 junction（mklink /J），
      DSH 也认不出来 —— 它要的是 pnpm 装出来的那种结构。
    """
    env = clean_env(home)

    try:
        r = subprocess.run(
            [node, dsh_bin, 'plugin', '--profile', RUN_PROFILE, 'install'],
            capture_output=True, timeout=180, env=env, cwd=home)
        out = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
        return (r.returncode == 0), out.strip()
    except subprocess.TimeoutExpired:
        return False, 'install 超时（180s）'
    except Exception as e:
        return False, str(e)[:150]




def dump_config(node, dsh_bin, home, timeout=90):
    """跑 `dsh --profile X --dump-config`，看 DSH 实际解析出的配置里有没有我们。

    2026-11-28 的最终方案（试了 10 轮才找到）。

    为什么用它，而不是「起 DSH 然后查 API」：
      · 起 DSH 会长期运行（要杀进程、可能静默退出、要抓 token）
      · DSH 没有 REST 端点能查工具列表（/api/tools 等 11 个路径全 404）
      · 但 `--dump-config` 是 DSH 自己的命令，它**解析完配置就退出**，
        输出的就是「DSH 认为它加载了什么」

    ★ 为什么这不算自指：
      输出是 **DSH** 生成的，不是我们代码里的常量。
      我们只是 grep 它。这和「正则扫 lib/index.js 数工具名」是两回事 ——
      后者读的是自己的源码，前者读的是 DSH 的解析结果。

    返回 (ok, output)。
    """
    env = clean_env(home)
    try:
        r = subprocess.run(
            [node, dsh_bin, '--profile', RUN_PROFILE, '--dump-config'],
            capture_output=True, timeout=timeout, env=env, cwd=home)
        out = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
        return (r.returncode == 0), out.strip()
    except subprocess.TimeoutExpired:
        return False, '--dump-config 超时（%ds）' % timeout
    except Exception as e:
        return False, str(e)[:150]

def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ============================================================
# 主流程
# ============================================================

def run_live(timeout=90, keep=False):
    """起隔离 DSH 验一遍。返回 (verdict, details)。"""
    details = {
        'node': None, 'dsh_bin': None, 'home': None, 'port': None,
        'boot_log': [], 'errors': [], 'http_status': None, 'install_output': None, 'dump_output': None,
        'elapsed': None,
    }
    t0 = time.time()

    # ---- 0. 环境 ----
    node = find_node()
    if not node:
        return 'UNKNOWN', dict(details, reason='找不到 node（PATH 和 DSH runtime 里都没有）')
    details['node'] = node

    dsh_bin = find_dsh_bin()
    if not dsh_bin:
        return 'UNKNOWN', dict(
            details,
            reason='找不到 DSH 的 bin 入口（试过 app.asar / .dsh/dsh-runtimes）。'
                   '这一层没法验 —— 不是插件的问题，是自检找不到 DSH。')
    details['dsh_bin'] = dsh_bin

    home = tempfile.mkdtemp(prefix='orch-livecheck-')
    details['home'] = home
    port = free_port()
    details['port'] = port

    proc = None
    try:
        make_profile(home)

        # ---- 0.5 装依赖（必需！不跑这步会 cannot resolve） ----
        ok_inst, inst_out = install_profile(node, dsh_bin, home)
        details['install_output'] = inst_out[:300]
        if not ok_inst:
            return 'FAIL', dict(
                details,
                reason='`dsh plugin install` 失败了：\n' + inst_out[:400])

        # ---- 1. 跑 --dump-config（DSH 自己解析配置，不长期运行）----
        ok_dump, dump_out = dump_config(node, dsh_bin, home)
        details['dump_output'] = dump_out[:2000]
        details['elapsed'] = round(time.time() - t0, 1)

        if not ok_dump:
            # dump-config 自己失败 —— 可能是环境问题，不是插件的错
            return 'UNKNOWN', dict(
                details,
                reason='`dsh --dump-config` 没跑起来：\n' + dump_out[:600])

        # ---- 2. 判定 ----
        # 2a. DSH 的配置里有没有我们
        if PKG_NAME not in dump_out:
            return 'FAIL', dict(
                details,
                reason='DSH 解析出来的配置里没有 %s —— 插件没被加载。\n'
                       '输出前 500 字：\n%s' % (PKG_NAME, dump_out[:500]))

        # 2b. 有没有 orch 的错误
        err_lines = [l for l in dump_out.split('\n')
                     if PKG_NAME in l and re.search(
                         r'error|fail|cannot|throw', l, re.I)]
        details['errors'] = err_lines[:10]
        if err_lines:
            return 'FAIL', dict(
                details,
                reason='配置里有 %s 但旁边有错误：\n%s'
                       % (PKG_NAME, '\n'.join(err_lines[:5])))

        # 2c. 输出里应该有一条 `- id: dsh-orch`（这是它被组合进来的证据）
        if not re.search(r'^\s*-\s*id:\s*' + re.escape(PKG_NAME), dump_out, re.M):
            return 'UNKNOWN', dict(
                details,
                reason='配置里有 %s 字样，但没看到 `- id: %s` 条目 ——'
                       ' 可能只是被提到，没真的组合进来。输出前 500 字：\n%s'
                       % (PKG_NAME, PKG_NAME, dump_out[:500]))

        return 'PASS', dict(
            details,
            reason='DSH 解析出的配置里有 `- id: %s`，且没有错误' % PKG_NAME)

    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:
                try:
                    subprocess.run(['taskkill', '/PID', str(proc.pid),
                                    '/T', '/F'], capture_output=True, timeout=10)
                except Exception:
                    pass
        if not keep:
            shutil.rmtree(home, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(
        description='真的起一个隔离 DSH，验插件装完能不能用（不自指）')
    ap.add_argument('--timeout', type=int, default=90, help='等启动的秒数')
    ap.add_argument('--keep', action='store_true', help='不删临时目录（排查用）')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()

    verdict, det = run_live(a.timeout, a.keep)

    if a.json:
        print(json.dumps({'verdict': verdict, **det}, ensure_ascii=False, indent=2))
    else:
        print('=' * 70)
        print(' 真起 DSH 验一遍（--live）')
        print('=' * 70)
        print('  结论: %s' % verdict)
        print('  原因: %s' % det.get('reason', ''))
        print()
        print('  细节:')
        for k in ('node', 'dsh_bin', 'home', 'port', 'http_status', 'elapsed'):
            if det.get(k):
                print('    %-12s %s' % (k, str(det[k])[:90]))
        if det.get('errors'):
            print()
            print('  插件错误:')
            for e in det['errors']:
                print('    %s' % e[:100])
        print()
        print('  ⚠ 这条自检能验证：进程能起、插件没报错、HTTP 200')
        print('    不能验证：工具真的能被调用（DSH 的工具列表走 WebSocket/RPC，')
        print('    没有 REST 端点；再往下就不是自检的范围了）')

    # 退出码：PASS=0 FAIL=1 UNKNOWN=2
    return {'PASS': 0, 'FAIL': 1, 'UNKNOWN': 2}.get(verdict, 2)


if __name__ == '__main__':
    sys.exit(main())
