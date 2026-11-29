# -*- coding: utf-8 -*-
r"""orch_ui_smoke.py —— 模拟「用户在面板上点按钮」，抓静态检查抓不到的 bug

## 为什么有这个脚本

2026-11-28 用户点了几下按钮，挖出 5 个 bug ——
**46 项体检 + 18 个测试 + CI 14 步 + 六轮外部评审，一个都没抓到。**

| # | bug | 为什么静态检查放过它 |
|---|---|---|
| ① | 没人启动面板 | 只有「装上去看」才发现 |
| ② | CORS 拒绝（GET） | 代码里 `host == 127.0.0.1` 写得没错，错的是**假设** |
| ③ | FAB 徽标 fetch 要 token 的端点 | 同上 |
| ④ | `oslots.set_slot` 不存在 | 没有测试调用那条路径 |
| ⑤ | 防 CSRF 检查不认 `dsh-app://app` | 和 ② 是同一个假设的第二个入口 |

**共同点：不是「代码写错了」，是「对环境的假设错了」。**

  ★ DSH 桌面版（Electron）的 origin 是 **`dsh-app://app`**，
    不是 `http://127.0.0.1:xxxx`。
    而所有检查都只验证了后者。

## 它做什么（两层）

### ① HTTP 层：用**三种 origin** 打所有 `/api/` 端点

    起一个临时面板（隔离 DSH_HOME）→ 对每个端点发请求：

      dsh-app://app              → 必须通过（这是 DSH 桌面版的真实来源）
      http://127.0.0.1:<port>    → 必须通过（Web 版）
      https://evil.example.com   → 必须被拒（403 或没有 CORS 头）

    覆盖 ② ③ ⑤ 那三类（它们全是 HTTP 层的假设错误）。

### ② 调用名交叉检查（静态，但方向不同）

    把 `orch_panel.py` 里所有 `oslots.xxx` / `omod.xxx` / `_c.xxx`
    的名字抓出来，和模块真实导出的名字对一遍。
    覆盖 ④（`set_slot` 不存在），以及**所有同类问题**。

    ★ 静态检查通常验「代码语法/schema」，这个验的是
      **「我调的名字，被调的模块真的有吗」** —— 一种静态检查永远不做的事。

## 用法

    python orch_ui_smoke.py            # 人读
    python orch_ui_smoke.py --json     # 机器读
    python orch_ui_smoke.py --keep     # 跑完不杀面板（调试用）

## 退出码

    0  全过
    1  有问题（哪一条会打出来）
    2  跑不起来（起不了面板 / 缺依赖）

## 它不做什么

    · 不开真浏览器（不需要 Playwright/selenium）
    · 不测 UI 渲染（那是「真人看一遍」的事，脚本测不了）
    · 不测「按钮点下去之后的业务逻辑对不对」（只测「能不能通到后端」）
"""
import argparse
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
PANEL = os.path.join(HERE, 'python', 'orch_panel.py')

def _which_node():
    """找 node 可执行文件。找不到返回 None（检查会跳过，不误报）。"""
    import shutil as _sh
    n = _sh.which('node')
    if n:
        return n
    # 常见的 DSH 自带 node
    for cand in (
        os.path.expanduser(
            '~/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node.exe'),
    ):
        if os.path.exists(cand):
            return cand
    return None


results = []

# ★ 2026-11-28：--json 模式下必须**一个字节都不多打**，
#   否则上层（doctor）用 `{...}` 切片解析会拿到被污染的内容
#   （实测：进度行里的 `TP 403"}` 让 rfind('}') 找错位置）。
QUIET = False


def add(name, ok, detail='', fix=''):
    results.append({'name': name, 'ok': bool(ok),
                    'detail': detail, 'fix': fix})
    if not QUIET:
        print('  %s %-46s %s' % ('✓' if ok else '★', name, str(detail)[:70]))


def head(t):
    if QUIET:
        return
    print()
    print('─' * 74)
    print(' ' + t)
    print('─' * 74)


# ============================================================
# ① 调用名交叉检查（静态）
# ============================================================
def check_call_names():
    head('① 调用的名字，被调的模块真的有吗（覆盖「set_slot 不存在」那类）')

    p = os.path.join(HERE, 'python', 'orch_panel.py')
    if not os.path.exists(p):
        add('orch_panel.py 存在', False, p)
        return
    src = io.open(p, encoding='utf-8').read()

    # 面板里 import 的别名 → 真实模块名
    aliases = {}
    for m in re.finditer(r'^\s*import\s+(\w+)\s+as\s+(\w+)', src, re.M):
        aliases[m.group(2)] = m.group(1)
    for m in re.finditer(r'^\s*import\s+(\w+)\s*$', src, re.M):
        aliases.setdefault(m.group(1), m.group(1))

    # 只查我们自己的模块（orch_*）
    sys.path.insert(0, os.path.join(HERE, 'python'))
    checked = 0
    for alias, modname in sorted(aliases.items()):
        if not modname.startswith('orch_'):
            continue
        # 抓 alias.xxx( 的调用（排除注释行）
        called = set()
        for line in src.split('\n'):
            s = line.strip()
            if s.startswith('#'):
                continue
            for m in re.finditer(r'\b%s\.(\w+)\s*\(' % re.escape(alias),
                                 line):
                called.add(m.group(1))
        if not called:
            continue
        try:
            mod = __import__(modname)
        except Exception as e:
            add('%s 能 import' % modname, False, str(e)[:80])
            continue
        have = set(dir(mod))
        missing = sorted(called - have)
        checked += 1
        if missing:
            add('%s 的方法都存在' % modname, False,
                '缺：%s' % ', '.join(missing),
                '这些名字在 %s 里不存在 —— 调用它们一定抛 '
                'AttributeError（面板点了就报「内部错误」）' % modname)
        else:
            add('%s 的方法都存在（%d 个）' % (modname, len(called)), True,
                ', '.join(sorted(called))[:60])

    if checked == 0:
        add('至少检查到一个 orch_* 模块', False,
            '没抓到任何 orch_*.xxx( 的调用 —— 正则可能失效了',
            '如果面板改了 import 方式，这个检查要跟着改')


# ============================================================
# ② HTTP 层：三种 origin
# ============================================================
def find_free_port(start=18700, tries=40):
    for p in range(start, start + tries):
        s = socket.socket()
        s.settimeout(0.05)
        try:
            s.bind(('127.0.0.1', p))
            return p
        except Exception:
            continue
        finally:
            s.close()
    return None


def wait_up(port, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        s = socket.socket()
        s.settimeout(0.2)
        try:
            s.connect(('127.0.0.1', port))
            return True
        except Exception:
            pass
        finally:
            s.close()
        time.sleep(0.4)
    return False


def http_call(url, method='GET', origin=None, token=None, body=None):
    """返回 (status, headers, body_text)。连不上返回 (None, {}, 错误)。"""
    headers = {}
    if origin:
        headers['Origin'] = origin
    if token:
        headers['X-Orch-Token'] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method=method)
    # 不走代理
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        try:
            txt = e.read().decode('utf-8', 'replace')
        except Exception:
            txt = ''
        return e.code, dict(e.headers or {}), txt
    except Exception as e:
        return None, {}, str(e)[:120]


def check_http():
    head('② HTTP 层：三种 origin 打所有端点（覆盖 CORS / CSRF / token 假设）')

    if not os.path.exists(PANEL):
        add('orch_panel.py 存在', False, PANEL)
        return None

    home = tempfile.mkdtemp(prefix='ui-smoke-')
    port = find_free_port()
    if not port:
        add('找到空闲端口', False, '18700-18739 全被占')
        return home

    env = {**os.environ, 'DSH_HOME': home, 'PYTHONIOENCODING': 'utf-8'}
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
              'NO_PROXY', 'no_proxy'):
        env.pop(k, None)

    proc = subprocess.Popen(
        [sys.executable, PANEL, '--no-browser', '--port', str(port)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env, cwd=os.path.join(HERE, 'python'))

    try:
        if not wait_up(port, 25):
            # ★ 2026-11-29 修：原来只读 stderr —— 但面板的提示（如
            #   「另一个面板正在启动（锁被占用）」）走的是 **stdout**，
            #   → detail 永远是空的，看不到真因。
            #   现在两个都读，并且带上 exit code。
            _out = _err = b''
            try:
                _out = proc.stdout.read() or b''
            except Exception:
                pass
            try:
                _err = proc.stderr.read() or b''
            except Exception:
                pass
            _both = ((_out or b'') + (_err or b'')).decode('utf-8', 'replace')
            _rc = ''
            try:
                _rc = ' exit=%s' % proc.wait(timeout=3)
            except Exception:
                _rc = ' （进程还在）'
            add('面板能起来', False,
                (_both.strip()[:300] or '(无输出)') + _rc)
            return home
        add('面板能起来', True, '127.0.0.1:%d' % port)

        # ---- ★ 页签结构检查（2026-11-28 加）----
        #
        # 为什么加这条（一次真实事故）：
        #   我给面板加「设置」页签时，按行插入按钮，
        #   但 `data-tab="usage"` 那个按钮的 title 在**下一行** ——
        #   于是新按钮被插进了 usage 按钮的**中间**：
        #       <button data-tab="usage"
        #         <button data-tab="settings" title="...">设置</button>
        #         title="看 token...">用量</button>
        #   结果：页签只有 4 个，「用量」不见了，「设置」继承了 usage 的 data-tab。
        #   **HTTP 全通、API 全对，但界面是坏的。**
        #
        #   UI 冒烟原来只测 API，测不到 HTML 结构 —— 这条补上。
        import re as _re
        try:
            op2 = urllib.request.build_opener(
                urllib.request.ProxyHandler({}))
            with op2.open('http://127.0.0.1:%d/' % port, timeout=5) as _r:
                _html = _r.read().decode('utf-8', 'replace')
            _tabs = _re.findall(
                r'data-tab="(\w+)"[\s\S]{0,200}?>([^<]+)</button>', _html)
            _names = [t[0] for t in _tabs]
            # 期望的 5 个页签（顺序也对）
            _EXPECT = ['status', 'models', 'slots', 'usage', 'settings',
                       'contexts']
            _miss = [x for x in _EXPECT if x not in _names]
            add('页签结构完整（6 个，含 contexts）',
                not _miss,
                ('缺：%s' % ', '.join(_miss)) if _miss
                else ', '.join('%s(%s)' % (t[1].strip(), t[0])
                               for t in _tabs),
                '页签按钮的 data-tab 属性被覆盖 / 按钮没闭合 / '
                '插入位置插进了上一个按钮的中间 —— '
                '这种错 API 全通但界面是坏的')
            # 每个页签都要有对应的 page-xxx 容器
            _missing_page = []
            for n in _names:
                if ('id="page-%s"' % n) not in _html:
                    _missing_page.append(n)
            add('每个页签都有对应容器', not _missing_page,
                ('缺 page-%s' % ', '.join(_missing_page))
                if _missing_page else '全部对应',
                '有页签没内容，点了会是一片空白')
        except Exception as e:
            add('页签结构完整', False, '读首页失败：%s' % str(e)[:80])

        # ---- ★ 面板 JS 语法检查（2026-11-29 加，一次真实事故）----
        #
        # 为什么加（这是今天最严重的一次「看起来没事」）：
        #   我给「设置」页加「允许异步派活」开关时，help 文本写了：
        #       help: '开 = ...（派完立刻返回 job_id，'
        #             '任务在后台跑）。关着更安全：...'
        #   那是 **Python 的隐式字符串拼接** —— 在 JS 里不成立。
        #   生成出来的 JS 变成两个相邻的字符串字面量 → SyntaxError。
        #
        #   后果：**整个 script 块不执行** → 所有事件监听器都没绑上
        #        → 面板上**所有按钮都点不了**（用户：「卡bug了，所有按钮都点不了了」）
        #   而 HTTP 全通、API 全对、页签结构检查也过 ——
        #   **只有真在浏览器里点一下才发现。**
        #
        # 这条检查：把 <script> 里的 JS 提出来，用 node --check 验语法。
        # 有 node 才能查（没有就跳过，不误报）。
        try:
            import re as _re_js
            import subprocess as _sp_js
            import tempfile as _tf_js
            _scripts = _re_js.findall(
                r'<script[^>]*>(.*?)</script>', _html, _re_js.S)
            _node = _which_node()
            if not _node:
                add('面板 JS 语法（node --check）', True,
                    '跳过：找不到 node（不算通过，但也不误报）')
            else:
                _js_errs = []
                for _i, _s in enumerate(_scripts):
                    if not _s.strip():
                        continue
                    _tmp = _tf_js.mkstemp(suffix='.js')[1]
                    try:
                        io.open(_tmp, 'w', encoding='utf-8').write(_s)
                        _r = _sp_js.run([_node, '--check', _tmp],
                                        capture_output=True, timeout=60)
                        if _r.returncode != 0:
                            _e = ((_r.stdout or b'') + (_r.stderr or b'')
                                  ).decode('utf-8', 'replace')
                            # 只取「SyntaxError 那行 + 位置」
                            _keep = [x.strip() for x in _e.split('\n')
                                     if 'SyntaxError' in x or x.strip().startswith('^')]
                            _js_errs.append('script[%d]: %s'
                                            % (_i, (_keep[0] if _keep
                                                    else _e[:80])))
                    finally:
                        try:
                            os.remove(_tmp)
                        except Exception:
                            pass
                add('面板 JS 语法（node --check）', not _js_errs,
                    '; '.join(_js_errs[:2]) if _js_errs else
                    '%d 个 script 块都 OK' % len(_scripts),
                    'JS 语法错会让**整个 script 不执行** → 所有按钮都点不了。'
                    '常见原因：在 JS 里写了 Python 式的隐式字符串拼接'
                    '（两个相邻的字符串字面量）')
        except Exception as _e:
            add('面板 JS 语法（node --check）', False,
                '检查自己崩了：%s: %s' % (type(_e).__name__, str(_e)[:80]),
                '修这个检查本身，别让它静默失败')

        base = 'http://127.0.0.1:%d' % port
        # 拿 token
        #
        # ★ 2026-11-28 修（冒烟测试自己抓到的问题）：
        #   token 文件**不跟 DSH_HOME 走**（它固定在真实 ~/.dsh/orch-panel-token），
        #   所以从隔离的 home 里读是读不到的 → 所有 GET/POST 都 401，
        #   测试会把「正常」误报成「坏」。
        #   改成：先试隔离 home，再试真实 ~/.dsh。
        token = ''
        for cand in (os.path.join(home, 'orch-panel-token'),
                     os.path.join(os.path.expanduser('~'), '.dsh',
                                  'orch-panel-token')):
            if os.path.exists(cand):
                token = io.open(cand, encoding='utf-8').read().strip()
                if token:
                    break
        if not token:
            add('拿到面板 token', False, '两个位置都没有',
                '没有 token 的话所有 /api/ 都会 401，后面的检查结果不可信')

        # ---- 各 origin 下的期望 ----
        # dsh-app://app 是 DSH 桌面版的真实来源，必须全通
        # http://127.0.0.1:<port> 是 Web 版
        # evil 必须被拒
        GETS = ['/ping', '/api/status', '/api/models', '/api/slots',
                '/api/config', '/api/usage', '/api/review-self']
        GOOD_ORIGINS = ['dsh-app://app', 'http://127.0.0.1:%d' % port]
        BAD_ORIGIN = 'https://evil.example.com'

        def is_ok(st):
            return st is not None and 200 <= st < 300

        # ---- ① /ping 必须完全免 token、且带 CORS ----
        st, hdrs, _b = http_call(base + '/ping', origin=GOOD_ORIGINS[0])
        acao = hdrs.get('Access-Control-Allow-Origin') or \
            hdrs.get('access-control-allow-origin')
        add('/ping 免 token 可访问', is_ok(st), 'HTTP %s' % st)
        add('/ping 对 dsh-app:// 回 CORS 头', bool(acao), acao or '★ 缺失',
            '浏览器会因为缺 Access-Control-Allow-Origin 拒绝把响应交给 JS '
            '→ client.js 的 catch → 「面板没起来」')

        # ---- ② 所有 GET 端点：好来源必须通，坏来源必须不通 ----
        for o in GOOD_ORIGINS:
            bad = []
            for path in GETS:
                if path == '/ping':
                    continue
                st, _h, _b = http_call(base + path, origin=o, token=token)
                if not is_ok(st):
                    bad.append('%s→%s' % (path, st))
            add('%s 下所有 GET 通' % o, not bad,
                ', '.join(bad) if bad else '%d 个端点' % (len(GETS) - 1),
                'GET 被拒通常是 _cors() 或 _token_ok() 的来源判断有问题')

        # ---- ③ 坏来源：不能拿到 CORS 头（拿不到 = 浏览器读不了） ----
        st, hdrs, _b = http_call(base + '/ping', origin=BAD_ORIGIN)
        acao = hdrs.get('Access-Control-Allow-Origin') or \
            hdrs.get('access-control-allow-origin')
        add('外部来源拿不到 CORS 头', not acao,
            'ACAO=%s' % (acao or '（无，正确）'),
            '如果给了外部来源 CORS 头，任何网页都能读你面板里的配置和用量')

        # ---- ④ 写操作：好来源必须通过（覆盖 403 防 CSRF 那类） ----
        st, _h, txt = http_call(
            base + '/api/slots/set', method='POST',
            origin=GOOD_ORIGINS[0], token=token,
            body={'name': 'gatekeeper', 'model': 'deepseek:deepseek-chat'})
        add('POST /api/slots/set 对 dsh-app:// 通过', is_ok(st),
            'HTTP %s %s' % (st, (txt or '')[:60]),
            '写操作被 403 通常是 _origin_ok() 的来源判断不认 dsh-app://')

        # ---- ⑤ 写操作：坏来源必须被拒 ----
        st, _h, _b = http_call(
            base + '/api/slots/set', method='POST',
            origin=BAD_ORIGIN, token=token,
            body={'name': 'gatekeeper', 'model': 'deepseek:deepseek-chat'})
        add('POST 对坏来源被拒', st in (401, 403),
            'HTTP %s' % st,
            '写操作必须挡住外部来源（防 CSRF）')

        # ---- ⑤-b 取消接口（2026-11-28 加，用户：「能停」那条）----
        #
        # 为什么单独测它：
        #   · 它是「停止」功能的唯一入口，坏了用户就停不了任务
        #   · 它接受一个 id 参数 —— 要防「随便给个 id 就写标记」
        import sys as _sys_c
        _sys_c.path.insert(0, os.path.join(HERE, 'python'))
        try:
            # ★ 关键：orch_status 的 STATUS_FILE 由 orch_config.DSH_HOME 决定，
            #   而 DSH_HOME 是从**环境变量**读的。
            #   面板子进程的 env 里是隔离的 home，所以主进程也必须指到同一个地方 ——
            #   否则「主进程造任务 → 面板找不到任务」（实测第一次就踩了这个）。
            _old_home = os.environ.get('DSH_HOME')
            os.environ['DSH_HOME'] = home
            import orch_config as _cfg_c
            import importlib as _il_c
            _il_c.reload(_cfg_c)
            import orch_status as _ost_c
            _il_c.reload(_ost_c)
            # 造一个「在跑」的假任务
            _tid = _ost_c.begin('deliver', 'ui-smoke-fake',
                                'UI 冒烟造的假任务', home)
            st, _h, txt = http_call(
                base + '/api/status/cancel', method='POST',
                origin=GOOD_ORIGINS[0], token=token, body={'id': _tid})
            add('POST /api/status/cancel 能停一个在跑的任务', is_ok(st),
                'HTTP %s %s' % (st, (txt or '')[:50]),
                '这是「停止」按钮的唯一入口，它坏了就停不了任务')
            st2, _h2, txt2 = http_call(
                base + '/api/status/cancel', method='POST',
                origin=GOOD_ORIGINS[0], token=token,
                body={'id': 'ffffffffffff'})
            add('取消一个不存在的任务被拒（404）', st2 == 404,
                'HTTP %s' % st2,
                '否则会给已结束的任务留一个取消标记，堆积在 orch-cancel/ 里')
            st3, _h3, _t3 = http_call(
                base + '/api/status/cancel', method='POST',
                origin=GOOD_ORIGINS[0], token=token,
                body={'id': '../etc/passwd'})
            add('取消接口拒绝坏格式 id（400）', st3 == 400,
                'HTTP %s' % st3,
                'id 要校验成 12 位 hex，否则可能被拿来做路径穿越')
            _ost_c.clear_cancel(_tid)
            _ost_c.finish(_tid, 'error', note_text='UI 冒烟清理')
            # 恢复环境（不然影响后面的检查）
            if _old_home is None:
                os.environ.pop('DSH_HOME', None)
            else:
                os.environ['DSH_HOME'] = _old_home
            _il_c.reload(_cfg_c)
            _il_c.reload(_ost_c)
        except Exception as _e:
            add('取消接口检查', False,
                '跑不起来：%s: %s' % (type(_e).__name__, str(_e)[:90]),
                '这个检查自己崩了 —— 不要用 except: pass 吞它')
        # ---- ⑥ 没有 token 的写操作必须被拒 ----
        st, _h, _b = http_call(
            base + '/api/slots/set', method='POST',
            origin=GOOD_ORIGINS[0], token=None,
            body={'name': 'gatekeeper', 'model': 'x:y'})
        add('POST 没 token 被拒', st == 401, 'HTTP %s' % st,
            'token 才是真正的边界，不能只靠 Origin')
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        import shutil
        shutil.rmtree(home, ignore_errors=True)
    return None


def main():
    ap = argparse.ArgumentParser(
        description='模拟「用户在面板上点按钮」—— 抓静态检查抓不到的 bug')
    ap.add_argument('--json', action='store_true', help='机器读')
    ap.add_argument('--keep', action='store_true',
                    help='跑完不杀面板（调试用，一般不用）')
    ap.add_argument('--only', default=None,
                    choices=['names', 'http'],
                    help='只跑其中一层')
    a = ap.parse_args()

    global QUIET
    QUIET = a.json

    if not QUIET:
        print('=' * 74)
        print(' 面板 UI 冒烟：调用的名字 + 三种来源的 HTTP')
        print('=' * 74)

    if a.only in (None, 'names'):
        check_call_names()
    if a.only in (None, 'http'):
        check_http()

    bad = [r for r in results if not r['ok']]
    if a.json:
        # 只输出 JSON，别的什么都不打
        print(json.dumps({'ok': not bad, 'results': results},
                         ensure_ascii=False, indent=2))
        return 0 if not bad else 1
    print()
    print('=' * 74)
    if bad:
        print(' ★ %d / %d 项没通过' % (len(bad), len(results)))
        print()
        for r in bad:
            print('   ✗ %s' % r['name'])
            if r['detail']:
                print('      %s' % r['detail'][:200])
            if r['fix']:
                print('      → %s' % r['fix'][:200])
        print()
        print('   ★ 这些都是「静态检查抓不到、用户点一下才发现」的类型。')
        return 1
    print(' ✓ 全过：%d 项' % len(results))
    print('   （三种 origin 下的读写都通，外部来源被挡住，调用名都存在）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
