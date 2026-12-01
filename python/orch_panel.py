# -*- coding: utf-8 -*-
"""orch_panel.py —— 编排状态面板（本地 HTTP）

做什么：起一个本地网页，实时显示
  · 正在跑的任务：派给了哪个模型、第几轮、验收状态
  · 最近完成的：模型、结果、用时、token
  · 卡住的（stale）

用法：
    python orch_panel.py                # 起在 8765，自动开浏览器
    python orch_panel.py --port 9000
    python orch_panel.py --once         # 只打印一次状态，不起服务

为什么不做成 DSH 客户端插件：那个要走宿主 API，我没探到可参考的例子，
而且改动要 rebuild + 刷新。这个方案不依赖 DSH 内部，坏了也不影响主流程。
"""
import argparse
import io
import re
import json
import os
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# ★ 2026-11-29（C 方案）：orch_contexts.py 在 PKG 根（HERE 的上一级）
#   —— 所以还要把上一级也加进来，否则 import orch_contexts 会失败。
sys.path.insert(0, os.path.dirname(HERE))
import orch_status as ost  # noqa: E402

try:
    import orch_models as omod  # noqa: E402
except Exception:
    omod = None

try:
    import orch_probe as oprobe  # noqa: E402
except Exception:
    oprobe = None

try:
    import orch_slots as oslots  # noqa: E402
except Exception:
    oslots = None

# 编排面板的整页 HTML 已经拆到 panel_page.py（2026-11-28）
#
# 拆的理由：那 950 行是一个 PAGE 字符串，改一行后端逻辑要隔着它翻。
# 拆的时候只搬没改 —— 页面内容在 panel_page.py 里一字不差。
from panel_page import PAGE


# ---------------------------------------------------------------------------
# 用量统计（读 ~/.dsh/llm-usage.log）
#
# 要求：「我们调用的模型里面哪个用了多少 token，放到用户界面那里」
#
# 数据来自 llm_chat.py 的 _log_usage()，每次调用记一行：
#   {at, provider, model, in, out, total}
# 这是唯一的账本 —— 所以面板直接读它，不另造数据。
# ---------------------------------------------------------------------------

# ⚠ 这些是**实测反推**的每百万 token 混合单价（美元），不是官方价。
#   反推方法：拿 modelflare 后台的真实账单 ÷ 本日志的 token 数。
#   为什么要标明：官方价算出来的数会比实际大几十倍（渠道折扣），
#   拿来给用户看会吓人。而且输入/输出/缓存单价不同，这里只能给混合值。
#   要精确：直接看你后台账单。
PRICE_PER_M = {
    'your-strong-model': 0.029,      # 实测 $29.47 / 1014.8M
    'your-model': 0.84,      # 实测 $0.504 / 0.6M（样本小，不可靠）
    'claude-fable-5-2': 0.84,
    'your-strong-model': 0.166,        # 实测 $4.51 / 27.1M
    'your-model': 0.011,          # 实测 $0.177 / 16.2M
    'your-model': 0.015,
    'your-model': 0.001,
    'your-model': 0.002,
}
PRICE_IS_ESTIMATE = True


def _usage_log_path():
    return os.path.join(os.path.expanduser('~'), '.dsh', 'llm-usage.log')


def load_usage(day=None, model=None, limit_days=7):
    """读用量日志。day 形如 '11-27'，省略=今天。"""
    import collections
    p = _usage_log_path()
    if not os.path.exists(p):
        return {'ok': False, 'msg': '没有 llm-usage.log', 'rows': []}
    if day is None:
        day = time.strftime('%m-%d')
    rows = []
    try:
        with io.open(p, encoding='utf-8', errors='replace') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                at = str(o.get('at') or '')
                if at[5:10] != day:
                    continue
                if model and o.get('model') != model:
                    continue
                rows.append(o)
    except Exception as e:
        return {'ok': False, 'msg': str(e)[:120], 'rows': []}

    # 按模型汇总
    by_model = collections.OrderedDict()
    for r in rows:
        m = r.get('model') or '?'
        d = by_model.setdefault(m, {'model': m, 'calls': 0, 'in': 0, 'out': 0,
                                    'total': 0})
        d['calls'] += 1
        d['in'] += (r.get('in') or 0)
        d['out'] += (r.get('out') or 0)
        d['total'] += (r.get('total') or 0)
    for d in by_model.values():
        d['est_usd'] = round(d['total'] / 1e6 * PRICE_PER_M.get(d['model'], 0.5), 4)
        # 输入/输出比 —— 这个数大得离谱就说明在重发大上下文
        d['in_out_ratio'] = round(d['in'] / d['out'], 1) if d['out'] else None

    models = sorted(by_model.values(), key=lambda x: -x['total'])

    # 按小时
    by_hour = collections.Counter()
    tok_hour = collections.Counter()
    for r in rows:
        h = str(r.get('at') or '')[11:13]
        if h:
            by_hour[h] += 1
            tok_hour[h] += (r.get('total') or 0)
    hours = [{'hour': h, 'calls': by_hour[h], 'total': tok_hour[h]}
             for h in sorted(by_hour)]

    # 最贵的几次
    top = sorted(rows, key=lambda r: -(r.get('in') or 0))[:8]
    top_out = [{'at': str(r.get('at') or '')[11:], 'model': r.get('model'),
                'in': r.get('in'), 'out': r.get('out')} for r in top]

    tot_in = sum((r.get('in') or 0) for r in rows)
    tot_out = sum((r.get('out') or 0) for r in rows)
    tot = sum((r.get('total') or 0) for r in rows)

    return {
        'ok': True,
        'day': day,
        'summary': {
            'calls': len(rows),
            'in': tot_in,
            'out': tot_out,
            'total': tot,
            'est_usd': round(sum(d['est_usd'] for d in models), 4),
            'in_out_ratio': round(tot_in / tot_out, 1) if tot_out else None,
            'usd_is_estimate': True,
            'usd_note': '估算值（按实测混合单价反推）；精确数字看你渠道后台账单',
        },
        'models': models,
        'hours': hours,
        'top_calls': top_out,
        'rows': [],          # 不返回全部原始行，太大
    }



# ---------------------------------------------------------------------------
# 面板访问 token（2026-11-27 按 Opus 的评估加）
#
# 为什么必须有：Origin 校验是补丁，token 是边界。
#   · DNS rebinding 能让攻击者的页面直接读 GET 端点（同源请求不带 Origin）
#   · 「没有 Origin 就放行」这个口子是为了 curl，但也给了 rebinding 机会
#   · 以后往上加任何端点（触发派活、读报告）都会继承同一个洞
#
# 做法：
#   启动时生成随机 token，写到 ~/.dsh/orch-panel-token（仅本用户可读）
#   所有 /api/ 请求要求 X-Orch-Token 头匹配
#   页面本身（GET /）不带 token 也能打开 —— 但页面里的 JS 会从 HTML 里拿到
#   因为页面只在本机可达，把 token 嵌进 HTML 是安全的
# ---------------------------------------------------------------------------

TOKEN_FILE = os.path.join(os.path.expanduser('~'), '.dsh', 'orch-panel-token')


# ---------------------------------------------------------------------------
# 源码版本新鲜度检查（2026-11-29 加，Astra 说这是最紧迫的）
#
# ★ 问题：改了 .py 忘了重启 panel → 跑的永远是旧的。
#   今天踩了 4 次：
#     · 改完 page.py 没重启进程
#     · 两个 orch_panel 进程，新的没占端口
#     · .pyc 比源码新
#     · 改了 HTML 但没重启
#
# ★ Astra 的诊断：
#   「restart_panel.py 存在但经常忘记调用，说明它只是一个工具，不是流程约束。」
#   「更有效的做法是让面板请求入口检查代码版本。」
#
# ★ 实现：用 (mtime, size) 算指纹 —— **不读文件内容**，成本接近 0。
#   mtime 变了就说明源码改过，这已经足够判断「该重启了」。
# ---------------------------------------------------------------------------

def _source_fingerprint():
    """算所有 .py 的指纹（mtime + size）。不读文件内容。"""
    import hashlib
    h = hashlib.sha256()
    py_dir = os.path.dirname(os.path.abspath(__file__))
    try:
        names = sorted(os.listdir(py_dir))
    except OSError:
        return ''
    for name in names:
        if not name.endswith('.py'):
            continue
        p = os.path.join(py_dir, name)
        try:
            st = os.stat(p)
        except OSError:
            continue
        h.update(name.encode('utf-8', 'replace'))
        h.update(b'|%d|%d\n' % (int(st.st_mtime), st.st_size))
    return h.hexdigest()[:16]


# 进程启动时算一次
_BOOT_FP = _source_fingerprint()

# 缓存：2 秒内不重复 stat（避免每个请求都算）
_FP_CACHE = {'at': 0.0, 'fp': _BOOT_FP}


def _current_fp():
    """当前源码指纹（缓存 2 秒）。"""
    import time as _t
    now = _t.time()
    if now - _FP_CACHE['at'] < 2.0:
        return _FP_CACHE['fp']
    _FP_CACHE['fp'] = _source_fingerprint()
    _FP_CACHE['at'] = now
    return _FP_CACHE['fp']


def _is_stale():
    """源码改过但没重启？返回 (stale, boot_fp, current_fp)。"""
    cur = _current_fp()
    return (_BOOT_FP != cur, _BOOT_FP, cur)


# ---------------------------------------------------------------------------
# ★ 2026-12-01：stale 时自愈（府主说「让它变得可靠一些」）
#
# 原来的行为：检测到源码变了 → 503「请手动跑 restart_panel.py」
# 问题：没人会记得跑。面板就一直「没了」，只显示一行错误，
#       而 restart_panel.py 注释里自己写着「今天踩了 4 次同一个坑」。
#
# 现在的行为：检测到 stale → 自己重启一次 → 告诉前端等几秒刷新。
#
# 三条防呆（不这样做会变成新故障）：
#   1. 冷却 60 秒：重启失败（端口被占/脚本坏了）时不会无限循环
#   2. 延迟 1.5 秒再动手：restart_panel.py 会先杀掉本进程，
#      不延迟的话这条 503 还没发出去连接就被自己掐断了
#   3. detached：新进程不跟着本进程一起死
# ---------------------------------------------------------------------------
_AUTORESTART_STATE = os.path.join(os.path.expanduser('~'), '.dsh',
                                  'orch-panel-autorestart.json')
_AUTORESTART_COOLDOWN = 60.0
_autorestart_lock = threading.Lock()


def _try_autorestart(boot_fp, cur_fp):
    """stale 时重启面板一次。返回 (did, 给前端看的一句话)。"""
    import subprocess
    now = time.time()
    with _autorestart_lock:
        last, n = 0.0, 0
        try:
            with io.open(_AUTORESTART_STATE, encoding='utf-8') as f:
                st = json.load(f)
            last = float(st.get('at') or 0)
            n = int(st.get('count') or 0)
        except Exception:
            pass
        waited = now - last
        if last and waited < _AUTORESTART_COOLDOWN:
            return False, ('冷却中（%.0f 秒前刚自愈过一次，再等 %.0f 秒）'
                           % (waited, _AUTORESTART_COOLDOWN - waited))
        try:
            os.makedirs(os.path.dirname(_AUTORESTART_STATE), exist_ok=True)
            with io.open(_AUTORESTART_STATE, 'w', encoding='utf-8') as f:
                json.dump({'at': now, 'count': n + 1, 'boot_fp': boot_fp,
                           'current_fp': cur_fp, 'pid': os.getpid()},
                          f, ensure_ascii=False)
        except Exception:
            pass

    script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          'restart_panel.py')
    if not os.path.exists(script):
        return False, 'restart_panel.py 不存在，只能手动重启'
    # 延迟 1.5 秒：让这条 503 先写完，再让 restart_panel 杀掉本进程
    code = ('import sys, time, subprocess\n'
            'time.sleep(1.5)\n'
            'subprocess.call([sys.executable, %r],\n'
            '                stdout=subprocess.DEVNULL,\n'
            '                stderr=subprocess.DEVNULL)\n' % script)
    try:
        flags = 0
        for _nm in ('CREATE_NO_WINDOW', 'DETACHED_PROCESS',
                    'CREATE_NEW_PROCESS_GROUP'):
            flags |= getattr(subprocess, _nm, 0)
        subprocess.Popen([sys.executable, '-c', code],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         creationflags=flags, close_fds=True)
        return True, '已在后台自动重启，约 5-15 秒后刷新页面即可'
    except Exception as e:
        return False, '启动重启失败: %s' % str(e)[:80]


def _stale_reply(handler, boot_fp, cur_fp):
    """两处 stale 检查共用的回应：先自愈，自愈不了才让人动手。"""
    did, note = _try_autorestart(boot_fp, cur_fp)
    handler._json({
        'ok': False,
        'stale': True,
        'auto_restart': did,
        'error': ('源码已改动 → ' + note) if did else (
            '源码已改动，面板还是旧进程。' + note +
            ' 手动重启：python python/restart_panel.py'),
        'boot_fp': boot_fp,
        'current_fp': cur_fp,
    }, 503)


def _load_or_make_token():
    """读已有 token；没有就生成一个。每次启动都用同一个（不用每次刷新页面）。"""
    import secrets
    try:
        if os.path.exists(TOKEN_FILE):
            t = io.open(TOKEN_FILE, encoding='utf-8').read().strip()
            if len(t) >= 16:
                return t
    except Exception:
        pass
    t = secrets.token_urlsafe(24)
    try:
        os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
        with io.open(TOKEN_FILE, 'w', encoding='utf-8') as f:
            f.write(t)
        # 收紧权限（Windows 上 chmod 效果有限，但 Linux/Mac 有效）
        try:
            os.chmod(TOKEN_FILE, 0o600)
        except Exception:
            pass
    except Exception:
        pass
    return t


PANEL_TOKEN = _load_or_make_token()


# ============================================================================
# ★ 2026-11-29：任务卡（「变成一个链接」）
# ============================================================================

def _requests_dir():
    """任务卡存放在哪。固定目录，用户能找到。"""
    home = os.environ.get('DSH_HOME') or os.path.join(
        os.path.expanduser('~'), '.dsh')
    d = os.path.join(home, 'orch-requests')
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def _ftime(path):
    """文件的修改时间（人看的格式）。"""
    try:
        return time.strftime('%Y-%m-%d %H:%M',
                             time.localtime(os.path.getmtime(path)))
    except Exception:
        return ''


def _request_page_html(rid, body):
    """把任务卡渲染成一个「打开就能复制」的页面。

    为什么不直接交给用户的文本：
      · Electron 里剪贴板不可用（不是 secure context）
      · 但**一个普通链接**在哪都能开（浏览器 / Electron / 手机）
      · 页面里放了已选中的 textarea + 「全选并复制」+「下载 .md」
    """
    import html as _h
    esc = _h.escape(body)
    return (
        '<!DOCTYPE html><html lang="zh-CN"><head>'
        '<meta charset="utf-8"><title>任务卡 ' + _h.escape(rid) + '</title>'
        '<style>'
        'body{background:#0d0a14;color:#d7d3e8;'
        'font:14px/1.6 system-ui,"Microsoft YaHei";margin:0;padding:20px}'
        'h2{font-size:15px;color:#a78bfa;margin:0 0 4px}'
        '.hint{font-size:12px;color:#8a85a8;margin-bottom:10px}'
        'textarea{width:100%;height:62vh;font:12px/1.6 Consolas,monospace;'
        'background:#14101f;color:#d7d3e8;border:1px solid #2a2440;'
        'border-radius:6px;padding:10px;box-sizing:border-box}'
        'button{margin-right:8px;padding:6px 14px;background:#1e3a2e;'
        'color:#9fe8b8;border:1px solid #2f6b4f;border-radius:6px;'
        'cursor:pointer;font-size:13px}'
        'button.gray{background:#1a1726;color:#a8a2c0;border-color:#2a2440}'
        'a{color:#7aa8f0}'
        '</style></head><body>'
        '<h2>任务卡 · ' + _h.escape(rid) + '</h2>'
        '<div class="hint">复制下面这段，粘到主对话里发出去。'
        '内容已选中 —— 直接 Ctrl+C 也行。</div>'
        '<div style="margin-bottom:8px">'
        '<button onclick="cp()">全选并复制</button>'
        '<button class="gray" onclick="sl()">只全选</button>'
        '<button class="gray" onclick="dl()">下载 .md</button>'
        '<a href="/requests" style="margin-left:12px;font-size:12px">'
        '← 所有任务卡</a>'
        '</div>'
        '<textarea id="ta" readonly>' + esc + '</textarea>'
        '<script>'
        'var _t=document.getElementById("ta");'
        'function sl(){_t.focus();_t.select()}'
        'function cp(){_t.focus();_t.select();'
        'try{document.execCommand("copy")}catch(e){}'
        'alert("已复制（如果没成功，请手动 Ctrl+C）")}'
        'function dl(){var b=new Blob([_t.value],{type:"text/markdown"});'
        'var a=document.createElement("a");'
        'a.href=URL.createObjectURL(b);'
        'a.download="' + _h.escape(rid) + '.md";a.click()}'
        'setTimeout(function(){_t.focus();_t.select()},120);'
        '</script></body></html>')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass       # 静音

    # ------------------------------------------------------------------
    # CORS 与来源校验（2026-11-27 加）
    #
    # 为什么不能是 `*`：
    #   面板有 /api/models/add、/api/slots/set 这些能改配置的端点。
    #   Allow-Origin: * 意味着任意网页都能读它们；没有来源校验意味着任意网页能 POST。
    #   攻击场景：用户打开恶意网页 → 它 fetch 127.0.0.1:8765 加一个指向攻击者的模型
    #            → 之后派的活全发到那边去。
    #
    # 为什么不能写死 origin：
    #   DSH 的端口每次重启都变（58285 / 65244 / …）。
    #   所以判据是「本机来源」：127.0.0.1 / localhost 的任意端口。
    # ------------------------------------------------------------------
    # ★ 2026-11-28 修（DSH 桌面版的 origin 是 dsh-app://app）：
    #
    #   原来只认 http(s)://127.0.0.1|localhost|::1 —— 那是 Web 版的来源。
    #   而 **DSH 桌面版（Electron）的 origin 是 `dsh-app://app`**，
    #   自定义协议，永远不匹配这个正则。
    #
    #   后果：面板上**所有写操作**（换人 / 加模型 / 改配置）在桌面版里全是 403：
    #     {"ok": false, "msg": "拒绝：这个请求不是从本机页面发起的
    #                           （Origin=dsh-app://app）"}
    #   而 CORS 也是同一个正则 → 连读都要被拦。
    #
    #   这个正则从 2026-11-27 加进来时，我只在浏览器里测过，
    #   没在 DSH 桌面版里测 —— 所以「面板从来没能真正改过任何东西」。
    #
    #   现在两种 origin 都认：
    #     https?://127.0.0.1|localhost|::1|127.0.0.1   （Web 版，端口不限）
    #     dsh-app://任意                                 （DSH 桌面版）
    LOCAL_ORIGIN_RE = re.compile(
        r'^(?:https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?'
        r'|dsh-app://[A-Za-z0-9._-]+)$')

    def _origin_ok(self):
        """请求来源是不是本机页面。没有 Origin 头的（curl/同源）放行。"""
        origin = self.headers.get('Origin')
        if not origin:
            return True          # 非浏览器请求（curl、同源 fetch）没有 Origin
        return bool(self.LOCAL_ORIGIN_RE.match(origin))

    def _token_ok(self):
        """请求带的 token 对不对。/api/ 一律要求。"""
        got = self.headers.get('X-Orch-Token') or ''
        if got == PANEL_TOKEN:
            return True
        # 兼容：页面通过 ?token=xxx 传（iframe 首次加载用）
        if '?' in self.path:
            q = self.path.split('?', 1)[1]
            for kv in q.split('&'):
                if kv.startswith('token='):
                    if kv[6:] == PANEL_TOKEN:
                        return True
        return False

    def _cors(self):
        origin = self.headers.get('Origin')
        if origin and self.LOCAL_ORIGIN_RE.match(origin):
            # 只对认定的本机来源回显它，不用 *
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Vary', 'Origin')
        elif not origin:
            # 没有 Origin 的请求（curl）不需要 CORS 头
            pass
        # 外来 Origin：什么都不发 → 浏览器自己会拦
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        # 不允许携带 cookie（面板也不需要）
        self.send_header('Access-Control-Allow-Credentials', 'false')

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def _cors_headers(self):
        """给响应加 CORS 头 —— **只允许本机来源**。

        ★ 2026-11-28 修（这个 bug 从第一天就存在，今天才找到：
          「面板没起来」的真正原因不是服务没跑，也不是 client.js 旧了，是 **CORS**）

        现象链：
          DSH GUI 在 http://127.0.0.1:57827
          面板在   http://127.0.0.1:8765
          → **端口不同 = 跨域**
          → 面板的响应里没有 Access-Control-Allow-Origin
          → 浏览器拒绝把响应交给 JS（fetch 直接 reject）
          → client.js 的 catch 分支 → discoverPanelUrl() 返回 null
          → 抽屉永远显示「编排面板服务好像没起来（试过 8765…8800）」
          → 而面板其实一直在跑（Python 侧 /ping 返回 200）

        ★ 为什么不能写 `*`：
          `/api/` 下面的东西要 X-Orch-Token。如果允许任意来源，
          恶意网页（用户访问的任何站点）就能读到你面板里的配置和用量。
          **只回「127.0.0.1 / localhost / ::1 的任意端口」** ——
          那正好是 DSH GUI 所在的位置（端口每次重启都变，所以不能写死）。

        返回一个 (name, value) 列表。
        """
        origin = self.headers.get('Origin') or ''
        allowed = ''
        if origin:
            try:
                from urllib.parse import urlparse
                u = urlparse(origin)
                scheme = (u.scheme or '').lower()
                host = (u.hostname or '').lower()

                # ★ 2026-11-28 修（从的 DevTools Console 截图看到的决定性证据）：
                #
                #   报错原文：
                #     Access to fetch at 'http://127.0.0.1:8765/ping'
                #     from origin **'dsh-app://app'**
                #     has been blocked by CORS policy:
                #     No 'Access-Control-Allow-Origin' header is present
                #
                #   ★ **DSH 桌面版的 origin 是 `dsh-app://app`**（Electron 自定义协议），
                #     不是 http://127.0.0.1:xxx！
                #
                #   我原来的判断是 `host in ('127.0.0.1','localhost','::1')` ——
                #   `dsh-app://app` 的 hostname 是 `app`，**全都不匹配**
                #   → 返回空 → 没有 CORS 头 → 浏览器拒绝
                #   → 服务器其实返回了 200（Network 里是 `200 (OK)`），
                #     但 JS 拿不到 → `net::ERR_FAILED`
                #
                #   而 Web 版（浏览器打开 http://127.0.0.1:端口）的 origin 是 http，
                #   所以两种都要允许。
                if scheme == 'dsh-app':
                    # DSH 桌面版本体 —— 它就是宿主，允许它没有任何额外风险
                    allowed = origin
                elif host in ('127.0.0.1', 'localhost', '::1'):
                    # Web 版 / 本地浏览器（端口不限，DSH GUI 端口每次重启都变）
                    allowed = origin
            except Exception:
                allowed = ''
        if not allowed:
            return []
        return [
            ('Access-Control-Allow-Origin', allowed),
            ('Vary', 'Origin'),
            ('Access-Control-Allow-Methods', 'GET, POST, OPTIONS'),
            ('Access-Control-Allow-Headers',
             'Content-Type, X-Orch-Token'),
            ('Access-Control-Max-Age', '600'),
        ]

    def do_OPTIONS(self):
        """CORS 预检（浏览器在发带自定义头的 POST 之前会先问一声）。"""
        self.send_response(204)
        for k, v in self._cors_headers():
            self.send_header(k, v)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self._cors()
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        for _k, _v in self._cors_headers():
            self.send_header(_k, _v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        # 来源校验：外来页面不能改配置（2026-11-27 加）
        # ★ 2026-11-29：POST 是「做事」，更要检查新鲜度
        if not self.path.startswith('/ping'):
            _st, _bf, _cf = _is_stale()
            if _st:
                # ★ 2026-12-01：不再一律喊人，先自己重启一次
                _stale_reply(self, _bf, _cf)
                return
        stale_post_done = True
        if not self._origin_ok():
            self._json({'ok': False,
                        'msg': '拒绝：这个请求不是从本机页面发起的（Origin=%s）'
                               % self.headers.get('Origin')}, 403)
            return
        # token 校验：这才是真正的边界（Origin 只是补丁）
        if not self._token_ok():
            self._json({'ok': False,
                        'msg': '缺少或错误的 X-Orch-Token（见 ~/.dsh/orch-panel-token）'}, 401)
            return
        try:
            n = int(self.headers.get('Content-Length') or 0)
            # 负数直接拒：rfile.read(-1) 会读到 EOF，把线程挂住
            # （ThreadingHTTPServer 一请求一线程，慢速发这种能打满）
            if n < 0:
                self._json({'ok': False, 'msg': 'Content-Length 不能为负'}, 400)
                return
            # 请求体上限 1 MB —— 面板的 POST 都是小 JSON，
            # 给一个巨大 body 让它读满内存是白送的攻击面
            if n > 1024 * 1024:
                self._json({'ok': False, 'msg': '请求体太大（%d 字节，上限 1 MB）' % n}, 413)
                return
            raw = self.rfile.read(n) if n else b'{}'
            data = json.loads(raw.decode('utf-8') or '{}')
        except Exception as e:
            self._json({'ok': False, 'msg': '读不了请求: %s' % str(e)[:80]}, 400)
            return

        if not omod:
            self._json({'ok': False, 'msg': 'orch_models 没加载（缺 PyYAML？）'}, 500)
            return

        try:
            if self.path.startswith('/api/context-mode'):
                try:
                    import orch_config as _c
                    ok, msg = _c.set_context_mode(data.get('mode', ''))
                    self._json({'ok': ok, 'msg': msg,
                                'mode': _c.context_mode() if ok else None})
                except Exception as e:
                    self._json({'ok': False, 'msg': str(e)[:120]}, 500)
                return
            if self.path.startswith('/api/review-self'):
                try:
                    import orch_config as _c
                    ok, msg = _c.set_review_self(bool(data.get('self')))
                    self._json({'ok': ok, 'msg': msg,
                                'self': _c.review_self() if ok else None})
                except Exception as e:
                    self._json({'ok': False, 'msg': str(e)[:120]}, 500)
                return
            if self.path.startswith('/api/models/add'):
                ok, msg = omod.add_model(
                    desc=data.get('provider', ''),
                    name=data.get('name', ''),
                    base_url=data.get('baseURL', ''),
                    model_id=data.get('model', ''),
                    api_key=data.get('apiKey', ''),
                    model_name=data.get('modelName', ''),
                    context_window=data.get('contextWindow') or None,
                    note=data.get('note', ''),
                )
                if ok:
                    # 加完直接走完全流程：探针 → 机械生成评论 → 归档。
                    # 为什么同步做：项目负责人要「加进去就被评估、自动归位」。
                    # 让用户等一下（快模型 5 秒，慢的 60-100 秒），
                    # 比「加完显示待评估、还要人来评」强。
                    prov = data.get('provider', '')
                    mdl = data.get('model', '')
                    base = data.get('baseURL') or None
                    try:
                        if oprobe:
                            rep = oprobe.probe_model(
                                prov, mdl, base=base,
                                timeout=data.get('probeTimeout') or 180)
                            ok_a, msg_a = oprobe.archive(rep, is_builtin=False)
                            self._json({
                                'ok': True,
                                'msg': msg + ' · 已自动评估',
                                'evaluated': True,
                                'position': rep.get('position'),
                                'position_label': oprobe.POSITION_LABEL.get(
                                    rep.get('position'), rep.get('position')),
                                'passed': rep.get('passed'),
                                'total': rep.get('total_probes'),
                                'avg_seconds': rep.get('avg_seconds'),
                                'comment': oprobe.auto_comment(rep),
                                'archived': ok_a,
                                'archive_msg': msg_a,
                            })
                            return
                    except Exception as e:
                        # 探针挂了不能把「加模型」本身搞成失败 —— 模型已经加进去了。
                        # 但要标出来，方便之后重跑一次评估。
                        self._json({
                            'ok': True,
                            'msg': msg + ' · 自动评估失败，需要手动跑一次评估',
                            'evaluated': False,
                            'eval_error': str(e)[:200],
                        })
                        return
                self._json({'ok': ok, 'msg': msg})
                return
            # ★ 2026-11-29（C 方案）：删除某个上下文归档
            # ★ 2026-11-29（C 方案）：在这基础上继续做
            #
            #   用户的判断：「独立 agent 对话也是有价值的。
            #   毕竟这样就不用让新一轮零记忆地重新读一遍要求。」
            #
            #   ★ 起的是一个**新任务**（新 job_id / 新预算 / 新验收），
            #     旧历史只是背景。所以这里**必须**拿到新的 verify。
            # ★ 2026-11-29（B 方案）：跟历史任务聊两句（纯聊天，不执行工具）
            #
            #   用户：「但是没有单独在那里面和他进行对话的能力。」
            #
            #   ★★ 安全边界（SOL 的原话）：
            #     「不是只在提示词里写『不要用工具』，
            #      而是请求侧禁用、后端也不调度执行。」
            #   → orch_chat.call_chat_llm **不传 --tools-file**（已实测确认
            #     llm_chat.py 不传就不带工具），而且这个文件里没有任何执行器。
            # ★ 2026-11-29：生成「带历史的任务卡」（给用户粘到主对话里）
            #
            #   用户的判断：「点一下那个按钮，它会自动生成一个东西，
            #   直接把那个东西复制到对话框里面，直接发过去。
            #   就能让主模型明确的明白需求。」
            #
            #   ★ 为什么不做成「自动发到主对话」：DSH 没有「往会话里注入消息」
            #     的 API（AGENTS.md 也明确禁止注入 —— 实测两次把会话撞崩）。
            #     所以只能生成文本，让用户粘一下。
            if self.path.startswith('/api/contexts/make-prompt'):
                try:
                    import orch_contexts as _oc6
                    # ★ 注意：messages_to_history_text 在 orch_chat 里，
                    #   不在 orch_trim 里 —— 我第一版 import 错了，
                    #   体检抓到了（「orch_trim 的方法都存在」失败）。
                    import orch_chat as _chat6
                    _jid = str(data.get('id') or '').strip()
                    _ask = str(data.get('ask') or '').strip()
                    if not _jid:
                        self._json({'ok': False, 'msg': '缺少 id'}, 400)
                        return
                    _rows = _oc6.scan()
                    _hit = [r for r in _rows
                            if r[1] == _jid or r[1].startswith(_jid)]
                    if not _hit:
                        self._json({'ok': False,
                                    'msg': '找不到 %s' % _jid}, 404)
                        return
                    _d, _found, _meta, _sz, _age = _hit[0]
                    _mp = os.path.join(_d, 'messages.json')
                    _msgs = []
                    if os.path.exists(_mp):
                        _raw = json.loads(io.open(_mp, encoding='utf-8').read())
                        _msgs = _raw.get('messages') or []
                    # 转成「历史事件文本」+ 按相关度挑（复用现成的）
                    _hist, _rep = _chat6.messages_to_history_text(_msgs)
                    # 拼成一段可粘贴的话
                    # ★ 2026-11-29（用户的要求，第二次修改）：
                    #   「任务卡极简。因为你又不用干这件事。
                    #     是外包工才要干具体干这个工作。」
                    #
                    #   → 任务卡**不再塞历史**。只给：
                    #       · 编号（按需自己去查）
                    #       · 用的什么模型
                    #       · 上次一句话结论
                    #       · 这次要做什么（用户填的）
                    #
                    #   ★ 为什么这样对：
                    #     主模型是**调度**，不是执行。读完整历史纯属浪费 ——
                    #     真要知道细节，用编号去查（orch_contexts.py show <id>）
                    #     就够了，而且查的是**当时**那份，不会串。
                    #
                    #   ★ 历史仍然完整保存在归档里（~/.dsh/orch-contexts/<id>/），
                    #     只是**不进任务卡**。
                    _L = []
                    _L.append('【续做任务】')
                    _L.append('')
                    _L.append('编号：%s' % _found)
                    _L.append('模型：%s' % (_meta.get('model') or '?'))
                    if _meta.get('workdir'):
                        _L.append('目录：%s' % _meta['workdir'])
                    _L.append('上次：%s' % (_meta.get('conclusion') or '?'))
                    _L.append('')
                    _L.append('要求：')
                    _L.append(_ask if _ask else '（这里填你要它做什么）')
                    _L.append('')
                    _L.append('---')
                    _L.append('（这是给你做判断用的。如果只是接着派活，'
                              '面板上「在这基础上继续做」更直接，不用经过你。）')
                    _L.append('（要看那个任务的细节：'
                              'python orch_contexts.py show %s）' % _found)
                    _L.append('（历史不进这张卡，共 %d 条消息 / 归档在 %s）'
                              % (len(_msgs), _found))
                    _text = chr(10).join(_L)
                    # ★ 2026-11-29：写到**固定目录**并存成可访问的条目
                    #   用户的要求：「把它变成一个链接，内容生成在一个固定的文件夹里面。」
                    #   → 存到 ~/.dsh/orch-requests/<id>.md，返回 /request/<id>
                    _reqdir = os.path.join(
                        os.environ.get('DSH_HOME') or
                        os.path.join(os.path.expanduser('~'), '.dsh'),
                        'orch-requests')
                    try:
                        os.makedirs(_reqdir, exist_ok=True)
                    except Exception:
                        pass
                    import time as _tm
                    _rid = '%s-%s' % (_found, _tm.strftime('%Y%m%d-%H%M%S'))
                    _out = os.path.join(_reqdir, _rid + '.md')
                    try:
                        io.open(_out, 'w', encoding='utf-8').write(_text)
                    except Exception:
                        _out = None
                    _url = '/request/%s' % _rid
                    self._json({'ok': True, 'text': _text,
                                'saved_path': _out,
                                'url': _url,
                                'request_id': _rid,
                                'history_chars': _rep.get('total_chars'),
                                'messages': len(_msgs)})
                except Exception as _e_mp:
                    self._json({'ok': False,
                                'msg': '生成失败：%s' % str(_e_mp)[:200]}, 500)
                return

            if self.path.startswith('/api/contexts/chat'):
                try:
                    import orch_chat as _ch
                    import orch_contexts as _oc5
                    import uuid as _uuid
                    _jid = str(data.get('id') or '').strip()
                    _msg = str(data.get('msg') or '').strip()
                    _chat_id = str(data.get('chat_id') or '').strip()
                    if not _jid or not _msg:
                        self._json({'ok': False,
                                    'msg': '缺少 id 或 msg'}, 400)
                        return
                    # 读归档
                    _rows = _oc5.scan()
                    _hit = [r for r in _rows
                            if r[1] == _jid or r[1].startswith(_jid)]
                    if not _hit:
                        self._json({'ok': False,
                                    'msg': '找不到 %s' % _jid}, 404)
                        return
                    _d, _found, _meta, _sz, _age = _hit[0]
                    _mp = os.path.join(_d, 'messages.json')
                    if not os.path.exists(_mp):
                        self._json({'ok': False,
                                    'msg': '这个归档没有 messages.json'}, 404)
                        return
                    _raw = json.loads(io.open(_mp, encoding='utf-8').read())
                    _msgs = _raw.get('messages') or []
                    # 转成「历史事件文本」（不是原样发，SOL 的要求）
                    _hist, _rep = _ch.messages_to_history_text(_msgs)
                    # 之前的聊天轮次（同一个 chat_id 就接着聊）
                    if not _chat_id:
                        _chat_id = _uuid.uuid4().hex[:12]
                    _prev = _ch.load_chat(_found, _chat_id) or {}
                    _turns = _prev.get('turns') or []
                    # 组装（纯文本，无任何 tool 字段）
                    _req = _ch.build_chat_messages(
                        _hist, _ch.build_chat_system(_meta.get(
                            'task_preview') or ''),
                        _turns, _msg)
                    # 模型：默认沿用归档里的
                    _model = _ch.normalize_model_spec(
                        _meta.get('model') or 'deepseek:deepseek-chat')
                    import orch_agent as _oa2
                    _prov, _m = _oa2.split_model(_model)
                    _ans, _err, _cmeta = _ch.call_chat_llm(
                        _prov, _m, _req)
                    if _err:
                        # 不静默：失败要让人看见并重试
                        self._json({'ok': False, 'msg': _err,
                                    'retryable': True}, 500)
                        return
                    # 存聊天（不碰 messages.json）
                    import time as _t2
                    _now = _t2.strftime('%Y-%m-%dT%H:%M:%S')
                    _turns = _turns + [
                        {'role': 'user', 'content': _msg, 'at': _now},
                        {'role': 'assistant', 'content': _ans, 'at': _now},
                    ]
                    _saved = _ch.save_chat(_found, _chat_id, _turns)
                    self._json({
                        'ok': True, 'chat_id': _chat_id,
                        'answer': _ans, 'turns': _turns,
                        'saved': bool(_saved),
                        'meta': {'wanted_tools': _cmeta.get('wanted_tools'),
                                 'seconds': _cmeta.get('seconds'),
                                 'history_chars': _rep.get('total_chars'),
                                 'history_omitted': _rep.get('omitted_items')},
                    })
                except Exception as _e_chat:
                    self._json({'ok': False,
                                'msg': '聊天失败：%s' % str(_e_chat)[:200]},
                                500)
                return

            if self.path.startswith('/api/contexts/continue'):
                try:
                    import subprocess as _sp
                    _jid = str(data.get('id') or '').strip()
                    _task = str(data.get('task') or '').strip()
                    _verify = str(data.get('verify') or '').strip()
                    _workdir = str(data.get('workdir') or '').strip()
                    if not _jid:
                        self._json({'ok': False, 'msg': '缺少 id'}, 400)
                        return
                    if not _task:
                        self._json({'ok': False, 'msg': '缺少新目标'}, 400)
                        return
                    # ★ 强制要求新验收（不继承旧任务的 verified_pass）
                    if not _verify:
                        self._json({'ok': False,
                                    'msg': '必须填验收命令 —— '
                                           '旧任务的 verified_pass 不会继承'}, 400)
                        return
                    import orch_contexts as _oc4
                    _rows = _oc4.scan()
                    _hit = [r for r in _rows
                            if r[1] == _jid or r[1].startswith(_jid)]
                    if not _hit:
                        self._json({'ok': False,
                                    'msg': '找不到 %s' % _jid}, 404)
                        return
                    _meta = _hit[0][2] or {}
                    # 工作目录：不给就沿用旧任务的
                    if not _workdir:
                        _workdir = _meta.get('workdir') or ''
                    if not _workdir:
                        self._json({'ok': False,
                                    'msg': '缺少工作目录（旧归档里也没记）'}, 400)
                        return
                    # 模型：默认沿用旧的
                    import orch_chat as _chc
                    _model = _chc.normalize_model_spec(
                        _meta.get('model') or 'deepseek:deepseek-chat')
                    # 验收命令：如果是字符串，包成 argv JSON 交给 --verify
                    import json as _j5
                    _vspec = _verify
                    if not _vspec.strip().startswith('['):
                        _vspec = _j5.dumps(_verify.split(), ensure_ascii=False)
                    _argv = [
                        sys.executable,
                        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     'orch_deliver.py'),
                        '--task', _task,
                        '--workdir', _workdir,
                        '--model', _model,
                        '--inherit-from', _jid,
                        '--verify', _vspec,
                        '--mode', 'async',
                    ]
                    # ★ detached：面板关掉也不影响任务跑完
                    _flags = 0
                    if os.name == 'nt':
                        _flags = 0x00000008 | 0x00000200  # DETACHED | NEW_GROUP
                    _log_dir = os.path.join(
                        os.environ.get('DSH_HOME') or
                        os.path.join(os.path.expanduser('~'), '.dsh'),
                        'orch-async-logs')
                    try:
                        os.makedirs(_log_dir, exist_ok=True)
                    except Exception:
                        pass
                    _proc = _sp.Popen(_argv, stdout=_sp.DEVNULL,
                                      stderr=_sp.DEVNULL,
                                      stdin=_sp.DEVNULL,
                                      creationflags=_flags,
                                      close_fds=True)
                    self._json({'ok': True,
                                'msg': '已起新任务（继承 %s 的历史）' % _jid,
                                'pid': _proc.pid,
                                'inherit_from': _jid,
                                'model': _model,
                                'workdir': _workdir})
                except Exception as _e_ct:
                    self._json({'ok': False,
                                'msg': '起任务失败：%s' % str(_e_ct)[:200]}, 500)
                return

            if self.path.startswith('/api/contexts/rm'):
                try:
                    import shutil as _sh
                    import orch_contexts as _oc3
                    _jid = str(data.get('id') or '').strip()
                    if not _jid:
                        self._json({'ok': False, 'msg': '缺少 id'}, 400)
                        return
                    _rows = _oc3.scan()
                    _hit = [r for r in _rows
                            if r[1] == _jid or r[1].startswith(_jid)]
                    if not _hit:
                        self._json({'ok': False,
                                    'msg': '找不到 %s' % _jid}, 404)
                        return
                    _d = _hit[0][0]
                    _sh.rmtree(_d)
                    self._json({'ok': True, 'msg': '已删除 %s' % _jid,
                                'job_id': _hit[0][1]})
                except Exception as _e_rm:
                    # 不静默：删不掉必须让人看见
                    self._json({'ok': False,
                                'msg': str(_e_rm)[:200]}, 500)
                return

            if self.path.startswith('/api/status/cancel'):
                # ★ 2026-11-28 加（用户：「能停」那条）
                #
                # 请求停止一个正在跑的任务。分两步：
                #   ① 写标记文件（这是**信号**，agent 靠它停）
                #   ② 在 orch-status.json 标 cancel_requested（这是**展示**）
                #
                # ★ 注意：这里**不**把任务改成最终状态 ——
                #   「请求了」不等于「真的停了」（SOL 特别强调过）。
                #   任务真正停下时，agent 会写 stop_reason=cancelled，
                #   那时才由 orch_deliver 调用 finish()。
                import orch_status as _st_c
                _cid = str(data.get('id') or '').strip()

                if not _cid:
                    self._json({'ok': False, 'msg': '缺少 id'}, 400)
                    return
                # 校验格式：任务 id 是 12 位小写 hex（uuid4().hex[:12]）
                import re as _re_c
                if not _re_c.fullmatch(r'[0-9a-f]{12}', _cid):
                    self._json({'ok': False,
                                'msg': 'id 格式不对（要 12 位小写 hex）'}, 400)
                    return

                # 任务存在吗（不在跑就不接受 —— 免得给已经结束的任务留个标记）
                _d = _st_c._read()
                _running = (_d.get('tasks') or {})
                if _cid not in _running:
                    self._json({'ok': False,
                                'msg': '这个任务不在跑（可能已经结束）'}, 404)
                    return

                try:
                    _first = _st_c.request_cancel(_cid)
                except Exception as _e:
                    # 写标记失败必须让前端知道 —— 不能显示「已请求停止」而实际没写
                    self._json({'ok': False,
                                'msg': '写取消标记失败：%s' % str(_e)[:120]}, 500)
                    return

                # ★ 2026-11-29（SOL 步骤 4）：
                #   「停止请求先进入 cancelling，确认本地进程树退出后才显示 cancelled」
                #
                #   现在：点了停止 → state='cancelling'（面板显示「正在停」）
                #   agent 收到标记 → 下一轮 break → finish('cancelled')
                #   → state 变成 'cancelled'（这才叫真的停了）
                #
                #   ★ 关键：这里**不**把 state 直接设成 cancelled ——
                #     「请求了」不等于「停了」。
                #     而且 set_state 的条件更新规则会拒绝「终态改非终态」，
                #     所以如果任务刚好在这一瞬间完成了，取消请求会被拒（正确）。
                _ok_c, _msg_c = _st_c.set_state(
                    _cid, 'cancelling',
                    note_text='用户点了停止（等 agent 收尾）')
                if not _ok_c:
                    # 任务可能刚好完成了 —— 说明清楚，但不算错误
                    self._json({
                        'ok': True, 'id': _cid, 'first': bool(_first),
                        'cancelling': False,
                        'msg': '取消标记已写，但状态改不动（%s）——'
                               '可能这个任务刚完成。' % _msg_c,
                    })
                    return

                _st_c.mark_cancel_requested(_cid)

                self._json({
                    'ok': True,
                    'id': _cid,
                    'first': bool(_first),
                    'msg': ('已请求停止，等它跑完当前这一步就会停'
                            if _first else '之前已经请求过了，还在等它收尾'),
                })
                return
            if self.path.startswith('/api/config/set'):
                # ★ 2026-11-28 加（用户：「给我们的面板专门加一个设置页呗」）
                #
                # 只允许改**白名单里的路径** —— 不是「任意 JSON 路径都能写」。
                # 理由：
                #   · version 是配置结构版本，改错了 migration 会乱
                #   · panel.port 改错会让面板下次起在别的端口，抽屉找不到
                #   · slots 有专门的 /api/slots/set（会校验模型是否存在）
                #
                # 每一项都写清「改了要不要重启」，因为有几项是**加载时读一次**的。
                import orch_config as _c
                path_ = str(data.get('path') or '')
                val = data.get('value')

                ALLOWED = {
                    # 面板
                    'panel.autoStart': ('bool', False),
                    # 默认行为
                    'defaults.contextMode': ('enum:fresh,continue', False),
                    'defaults.reviewSelf': ('bool', False),
                    # ★ 2026-11-29：async 模式的总开关（默认 false）
                    'defaults.allowAsync': ('bool', False),
                    # 工具开关（⚠ 改了要重启 DSH）
                    'tools.enabled': ('list', True),
                    # 超时（秒）
                    'timeouts.gate': ('int', False),
                    'timeouts.gate_cheap': ('int', False),
                    'timeouts.probe': ('int', False),
                    'timeouts.dispatch': ('int', False),
                    'timeouts.panel_api': ('int', False),
                    # 路径
                    'paths.python': ('str', True),
                    'paths.orchestrator': ('str-or-null', True),
                    'paths.gatekeeper_prompt': ('str', True),
                }

                if path_ not in ALLOWED:
                    self._json({'ok': False,
                                'msg': '不允许改这一项：%s（可改的见设置页）'
                                       % path_}, 400)
                    return

                kind, need_restart = ALLOWED[path_]

                # ---- 按类型校验 ----
                ok_v, err = True, ''
                if kind == 'bool':
                    if not isinstance(val, bool):
                        ok_v, err = False, '要 true / false'
                elif kind.startswith('enum:'):
                    allowed_vals = kind[5:].split(',')
                    if val not in allowed_vals:
                        ok_v, err = False, '只能是 %s' % ' / '.join(allowed_vals)
                elif kind == 'int':
                    try:
                        val = int(val)
                        if val < 0 or val > 86400:
                            ok_v, err = False, '要在 0–86400 之间'
                    except Exception:
                        ok_v, err = False, '要一个整数（秒）'
                elif kind == 'list':
                    if not isinstance(val, list) or not val:
                        ok_v, err = False, '要一个非空数组'
                    else:
                        KNOWN = ['dispatch', 'review', 'agent', 'many',
                                 'models', 'gate', 'route', 'vision',
                                 'deliver', 'check', 'pipeline']
                        bad = [x for x in val if x not in KNOWN]
                        if bad:
                            ok_v, err = False, '不认识的工具：%s' % ', '.join(bad)
                elif kind == 'str-or-null':
                    if val is not None and not isinstance(val, str):
                        ok_v, err = False, '要字符串或 null'
                else:  # str
                    if not isinstance(val, str):
                        ok_v, err = False, '要字符串'

                if not ok_v:
                    self._json({'ok': False, 'msg': '%s：%s' % (path_, err)}, 400)
                    return

                # ---- 写入 ----
                cfg = _c.load()
                parts = path_.split('.')
                cur = cfg
                for part in parts[:-1]:
                    if not isinstance(cur.get(part), dict):
                        cur[part] = {}
                    cur = cur[part]
                cur[parts[-1]] = val
                _c.save(cfg)

                self._json({
                    'ok': True,
                    'msg': '%s 已改成 %s%s'
                           % (path_, ('%r' % val),
                              '（**要重启 DSH 才生效**）' if need_restart else ''),
                    'needRestart': need_restart,
                })
                return
            if self.path.startswith('/api/slots/set'):
                if not oslots:
                    self._json({'ok': False, 'msg': 'orch_slots 没加载'}, 500)
                    return
                # ★ 2026-11-28 修（用户报的：「每次点换人都报内部错误」）：
                #
                #   原来调的是 `oslots.set_slot(...)` —— **这个名字不存在**。
                #   orch_slots.py 是 orch_config 的兼容层，它导出的名字是：
                #       get_model / get_fallback / **set_model** / list_slots
                #   真正叫 set_slot 的是 orch_config.py（兼容层没转发这个名字）。
                #
                #   所以「换人」按钮 100% 失败，报
                #       module 'orch_slots' has no attribute 'set_slot'
                #   —— 和截图一致。
                #
                #   ★ 为什么一直没被发现：torch_doctor / e2e_deliver 那些自检
                #     都不走面板的这条路径（它们直接调 orch_deliver），
                #     46 项体检也覆盖不到「面板某个按钮能不能用」。
                #
                #   修法：用兼容层真实存在的 set_model（它内部转给 _cfg.set_slot）。
                ok, msg = oslots.set_model(
                    data.get('name', ''),
                    model=data.get('model'),
                    fallback=data.get('fallback'),
                )
                self._json({'ok': ok, 'msg': msg})
                return
            if self.path.startswith('/api/models/review'):
                ok, msg = omod.set_review(
                    provider=data.get('provider', ''),
                    model_id=data.get('model', ''),
                    position=data.get('position', ''),
                    comment=data.get('comment', ''),
                    use_for=data.get('useFor'),
                    strengths=data.get('strengths'),
                    weaknesses=data.get('weaknesses'),
                    needs_review=bool(data.get('needsReview')),
                )
                self._json({'ok': ok, 'msg': msg})
                return
            if self.path.startswith('/api/models/probe'):
                if not oprobe:
                    self._json({'ok': False, 'msg': 'orch_probe 没加载'}, 500)
                    return
                prov = data.get('provider', '')
                mdl = data.get('model', '')
                base = data.get('base') or None
                # 自定义模型要用它自己的 baseURL
                try:
                    args = omod.get_call_args(prov, mdl)
                    if args and args.get('base'):
                        base = args['base']
                except Exception:
                    pass
                rep = oprobe.probe_model(prov, mdl, base=base,
                                         timeout=data.get('timeout') or 180)
                if data.get('archive'):
                    ok_a, msg_a = oprobe.archive(rep, is_builtin=(base is None))
                    rep['archived'] = ok_a
                    rep['archive_msg'] = msg_a
                rep['ok'] = True
                self._json(rep)
                return
            if self.path.startswith('/api/models/note'):
                ok, msg = omod.note_builtin_model(
                    provider=data.get('provider', ''),
                    model_id=data.get('model', ''),
                    name=data.get('name', ''),
                    use_for=data.get('useFor', ''),
                    strengths=data.get('strengths'),
                    weaknesses=data.get('weaknesses'),
                    context_window=data.get('contextWindow') or None,
                )
                self._json({'ok': ok, 'msg': msg})
                return
            if self.path.startswith('/api/models/remove_note'):
                ok, msg = omod.remove_builtin_model(
                    data.get('provider', ''), data.get('model', ''))
                self._json({'ok': ok, 'msg': msg})
                return
            if self.path.startswith('/api/models/test'):
                st, detail = omod.test_model(
                    data.get('provider', ''), data.get('model', ''))
                self._json({'ok': True, 'status': st, 'detail': detail})
                return
            if self.path.startswith('/api/models/remove'):
                ok, msg = omod.remove_model(
                    data.get('provider', ''), data.get('model') or None)
                self._json({'ok': ok, 'msg': msg})
                return
            self._json({'ok': False, 'msg': '未知路径'}, 404)
        except Exception as e:
            self._json({'ok': False, 'msg': '内部错误: %s' % str(e)[:120]}, 500)

    # =====================================================================
    # ★ 2026-11-29：任务卡页面（用户要求：「把它变成一个链接」）
    #
    #   为什么不在 do_GET 里写一大坨：
    #     do_GET 已经 200+ 行，再塞 100 行进去没法读。
    #     而且我第一版就是直接往里塞，缩进错了一级 —— 语法直接坏。
    #     抽成方法后：do_GET 里只有 4 行判断，逻辑在这里。
    #
    #   安全性：文件名只允许 [A-Za-z0-9_-]，**不含路径分隔符**
    #     → ../../etc/passwd 这种会被挡在字符检查那一步。
    # =====================================================================
    def _html_page(self, body, code=200):
        """发一段 HTML。

        ★ 2026-11-29 补：我之前写 /request 路由时直接调了 self._html_page()，
          但**这个方法根本不存在** —— 类里只有 _json()。
          结果：AttributeError → 连接被直接断开 →
          浏览器看到 ERR_EMPTY_RESPONSE / RemoteDisconnected。

          ★ 这正是「用户点一下才发现」的那一类错：
            单元测试调 _request_page_html() 是好的（那是模块级函数），
            但**类方法不存在**这件事只有真发一次请求才暴露。

          写法照抄 do_GET 里发首页那段（L1496-1505），保持一致：
            send_response → _cors() → Content-Type → 禁缓存 → Content-Length → write
        """
        try:
            data = body.encode('utf-8') if isinstance(body, str) else body
            self.send_response(code)
            self._cors()
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control',
                             'no-store, no-cache, must-revalidate')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Expires', '0')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            # 浏览器提前断开 —— 正常情况，不当错误
            pass

    def _serve_request(self):
        """处理 /request/<id>：把存好的任务卡渲染成一个可复制的页面。"""
        _rid = self.path[len('/request/'):].split('?')[0]
        if not _rid or not all(c.isalnum() or c in '-_' for c in _rid):
            self._html_page('<h3>无效的请求 ID</h3>'
                            '<p><a href="/requests">看所有任务卡</a></p>')
            return
        _rd = _requests_dir()
        _fp = os.path.join(_rd, _rid + '.md')
        if not os.path.exists(_fp):
            self._html_page('<h3>没有这个任务卡</h3>'
                            '<p>可能已经被删了，或者链接过期。</p>'
                            '<p><a href="/requests">看所有任务卡</a></p>')
            return
        try:
            _body = io.open(_fp, encoding='utf-8', errors='replace').read()
        except Exception as _e:
            self._html_page('<h3>读不了这个文件</h3><pre>%s</pre>'
                            % str(_e)[:300])
            return
        self._html_page(_request_page_html(_rid, _body))

    def _serve_requests(self):
        """处理 /requests：列出所有任务卡（方便回头找）。"""
        _rd = _requests_dir()
        _items = []
        if os.path.isdir(_rd):
            _fs = sorted(os.listdir(_rd), reverse=True)[:300]
            for _f in _fs:
                if _f.endswith('.md'):
                    _id = _f[:-3]
                    try:
                        _sz = os.path.getsize(os.path.join(_rd, _f))
                        _tm = _ftime(os.path.join(_rd, _f))
                    except OSError:
                        _sz, _tm = 0, ''
                    _items.append(
                        '<li><a href="/request/%s">%s</a>'
                        '  <span style="color:#8a85a8;font-size:11px">'
                        '%s · %d 字节</span></li>'
                        % (_id, _id, _tm, _sz))
        self._html_page(
            '<h3>任务卡（%d 个）</h3>'
            '<p style="color:#8a85a8;font-size:12px">'
            '目录：%s</p>'
            '<ul>%s</ul><p><a href="/">回面板</a></p>'
            % (len(_items), _rd,
               ''.join(_items) or '<li>（还没有任务卡）</li>'))


    def do_GET(self):
        # ★ 2026-11-29：任务卡页面（用户要求：「把它变成一个链接」）
        # ★ 2026-11-29：源码改过但没重启 → 拒绝（Astra 说这是最紧迫的）
        #   跳过 /ping 和 /panel-version（否则你连「它是不是旧了」都查不到）
        # ★ 2026-11-29 修（用户反馈「面板只剩一个美化按钮」）：
        #
        #   症状：浏览器拿到 503 JSON 而不是页面，看起来像面板坏了。
        #   根因是「改了源码没重启」，但**闸门拦得太宽**。
        #
        #   Astra 说的「拒绝处理请求」应该只管「做事」那类（POST / 改状态的 API）。
        #   「看页面」被拦，等于医生生病时连自己的病历都看不了。
        #
        #   → 页面类放行，API 类仍拦。
        _is_page = (self.path in ('/', '/index.html')
                    or self.path.startswith('/request/')
                    or self.path.startswith('/requests')
                    or self.path.startswith('/static/'))
        if (not _is_page
                and not self.path.startswith(('/ping', '/panel-version'))):
            _st, _bf, _cf = _is_stale()
            if _st:
                # ★ 2026-12-01：先自愈，重启不了才让人动手
                _stale_reply(self, _bf, _cf)
                return
        stale_check_done = True
        if self.path.startswith('/request/'):
            self._serve_request()
            return
        if self.path.startswith('/requests'):
            self._serve_requests()
            return

        # ===================================================================
        # /ping —— 不需要 token 的存活探测（2026-11-28 加）
        #
        # 为什么需要它（这是个真 bug，评审指出的「端口对不上」下面是更深的坑）：
        #   client.js 原来探 `/api/status`，但 `/api/` 一律要 X-Orch-Token
        #   → 不带 token 拿到 401
        #   → client 的 `if (r.ok)` 对 401 是 false
        #   → **探测永远失败**，前端一直显示「面板好像没起来」
        #   → 而面板其实好好跑着（本地实测：/api/status 返回 401，
        #     但 / 返回 200）
        #
        # 所以给一个「只要能连通就回 200」的端点。它**故意不含任何数据**，
        # 只回 {ok, port}，所以不需要 token（没有信息可泄露）。
        # ===================================================================
        # ★ 2026-11-29（设计）：用户「检查过了」→ 熄灭橙色小点点
        #
        # ★ 为什么**故意免 token**（和 /ping 一样）：
        #   这个请求来自 **DSH 页面里的 FAB**，而 token 是服务端嵌进
        #   panel_page.py 的 HTML 里的 —— 只有 iframe 里的页面拿得到，
        #   外层 FAB 拿不到（client.js 里那段注释写清了）。
        #
        #   安全评估：这个端点只做一件事 —— 「把已读时间推到最新」。
        #   · 不返回任何数据（只回 ok）
        #   · 不泄露配置、不泄露任务内容
        #   · 最坏情况：恶意网页让橙色熄灭（烦人，但无信息损失）
        #   → 和 /ping 同级，可以免 token。
        if self.path.split('?')[0] == '/api/status/seen':
            try:
                import orch_status as _os3
                _os3.mark_all_seen()
                _body_s = json.dumps(
                    {'ok': True, 'msg': '已标记为看过'},
                    ensure_ascii=False).encode('utf-8')
                _code = 200
            except Exception as e:
                _body_s = json.dumps(
                    {'ok': False, 'msg': str(e)[:120]},
                    ensure_ascii=False).encode('utf-8')
                _code = 500
            self.send_response(_code)
            self.send_header('Content-Type',
                             'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(_body_s)))
            self.send_header('Cache-Control', 'no-store')
            for _k, _v in self._cors_headers():
                self.send_header(_k, _v)
            self.end_headers()
            self.wfile.write(_body_s)
            return
        if self.path.split('?')[0] == '/ping':
            # ★ 2026-11-28 加 running：让**外层的 FAB 徽标**能显示状态。
            #
            # 为什么加在这里而不是让它读 /api/status：
            #   client.js（DSH 页面里的 FAB）**没有 token 机制** ——
            #   token 是服务端嵌进 panel_page.py 的 HTML 里的，
            #   只有 iframe 里的页面能拿到。外层 FAB 拿不到。
            #   所以 FAB 去 fetch /api/status 永远 401 → catch →
            #   data-online 永远是 "unknown"（实测截图确认）。
            #
            # /ping 是免 token 的（只回 ok/port），加一个 running 计数
            # 不会泄露任何配置 —— 只是「有几个任务在跑」这个数字。
            try:
                _running = 0
                try:
                    # ★ 2026-11-28 修（orch_ui_smoke.py 抓到的）：
                    #   原来这里写 `_os_.all_tasks()` —— **orch_status 没有这个函数**
                    #   （它有 begin / finish / note / set_progress / cleanup_stale）。
                    #   靠 hasattr 兜住了不会崩，但 running 永远 0，
                    #   FAB 徽标就永远不亮。
                    #
                    #   正确做法：直接读 STATUS_FILE 里的 tasks
                    #   （tasks 里 status 是 'running' 的就是在跑的）。
                    import orch_status as _os_
                    _d = {}
                    p = getattr(_os_, 'STATUS_FILE', None)
                    if p and os.path.exists(p):
                        _d = json.loads(io.open(p, encoding='utf-8').read())
                    _tasks = (_d.get('tasks') or {})
                    _running = sum(
                        1 for v in _tasks.values()
                        if isinstance(v, dict)
                        and v.get('status') in ('running', 'pending'))
                except Exception:
                    _running = 0
                # ★ 2026-11-29（设计）：
                #   「有任务完成，只要有一个完成，小点点就变成橙色。
                #    直到被用户检查之后，才变回正在跑 / 待机的颜色。」
                #
                #   unseen_done = 「完成了但用户还没看过的」数量。
                #   FAB 拿到它 > 0 就把小点点染成橙色。
                # ★ 2026-11-29 加（用户：「每个对话的面板完全独立」）：
                #   ?session=xxx → 只统计这个会话的（黄点只亮本对话的）
                #   不带         → 统计全部（兼容）
                try:
                    from urllib.parse import urlparse as _up2, parse_qs as _pq2
                    _q2 = _pq2(_up2(self.path).query or '')
                    _sess = (_q2.get('session') or [''])[0].strip()
                except Exception:
                    _sess = ''
                _unseen = 0
                try:
                    import orch_status as _os2
                    _unseen = _os2.count_unseen_done(_sess)
                except Exception:
                    _unseen = 0
                _body = json.dumps(
                    {'ok': True, 'port': self.server.server_address[1],
                     'running': _running, 'unseen_done': _unseen},
                    ensure_ascii=False).encode('utf-8')
            except Exception:
                _body = b'{"ok": true}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(_body)))
            self.send_header('Cache-Control', 'no-store')
            # ★ CORS：/ping 是客户端用来「发现面板在哪」的，
            #   它必须能被 DSH GUI（不同端口）读到，否则客户端永远拿不到。
            for _k, _v in self._cors_headers():
                self.send_header(_k, _v)
            self.end_headers()
            self.wfile.write(_body)
            return

        # /api/ 一律要 token —— 这条挡住 DNS rebinding 的 GET 读取
        # （页面本身 GET / 不要 token，因为它只在本机可达，token 嵌在 HTML 里）
        if self.path.startswith('/api/') and not self._token_ok():
            self._json({'ok': False,
                        'msg': '缺少或错误的 X-Orch-Token。这个令牌在 '
                               '~/.dsh/orch-panel-token，页面加载时会自动带上。'}, 401)
            return
        if self.path.startswith('/api/config'):
            try:
                import orch_config as _c
                cfg = _c.load()
                self._json({'ok': True, 'config': cfg,
                            'detected': {
                                'orch_dir': _c.ORCH_DIR,
                                'python': _c.PYTHON,
                                'dsh_home': _c.DSH_HOME,
                                'llm_chat': _c.LLM_CHAT,
                                'llm_exists': os.path.exists(_c.LLM_CHAT),
                                'port': _c.port(),
                                'config_file': _c.CONFIG_FILE,
                                'config_exists': os.path.exists(_c.CONFIG_FILE),
                            }})
            except Exception as e:
                self._json({'ok': False, 'msg': str(e)[:150]}, 500)
            return
        if self.path.startswith('/api/context-mode'):
            try:
                import orch_config as _c
                self._json({'ok': True, 'mode': _c.context_mode()})
            except Exception as e:
                self._json({'ok': False, 'msg': str(e)[:120]}, 500)
            return
        if self.path.startswith('/api/review-self'):
            try:
                import orch_config as _c
                self._json({'ok': True, 'self': _c.review_self()})
            except Exception as e:
                self._json({'ok': False, 'msg': str(e)[:120]}, 500)
            return
        if self.path.startswith('/api/usage'):
            try:
                # 支持 ?day=11-27 和 ?model=xxx
                q = {}
                if '?' in self.path:
                    for kv in self.path.split('?', 1)[1].split('&'):
                        if '=' in kv:
                            k, v = kv.split('=', 1)
                            q[k] = v
                data = load_usage(day=q.get('day'), model=q.get('model'))
                self._json(data)
            except Exception as e:
                self._json({'ok': False, 'msg': str(e)[:150]}, 500)
            return
        if self.path.startswith('/api/slots/names'):
            import orch_config as _c
            self._json({'ok': True, 'names': _c.slot_names()})
            return
        if self.path.startswith('/api/slots'):
            if not oslots:
                self._json({'ok': False, 'msg': 'orch_slots 没加载'}, 500)
                return
            try:
                # ★ 2026-11-28 加（用户：「干活的时候被换了会有什么后果」）：
                #
                #   实测结论：换槽位**不会**让正在跑的任务报错或中断 ——
                #   因为 agent 的模型是启动时 --model 定死的，它根本不看槽位。
                #
                #   但用户会误以为「我换了，它现在用新的了」。
                #   所以这里把「现在有几个任务在跑」一起返回，
                #   让前端能说一句：「有 N 个任务在跑，换人对它们不生效」。
                _running_n = 0
                try:
                    _d = ost._read() if ost else {}
                    _running_n = len(_d.get('tasks') or {})
                except Exception:
                    _running_n = 0
                self._json({'ok': True,
                            'slots': oslots.list_slots(),
                            'running': _running_n})
            except Exception as e:
                self._json({'ok': False, 'msg': str(e)[:120]}, 500)
            return
        if self.path.startswith('/api/models/pending'):
            if not omod:
                self._json({'ok': False, 'msg': 'orch_models 没加载'}, 500)
                return
            try:
                self._json({'ok': True, 'pending': omod.list_pending()})
            except Exception as e:
                self._json({'ok': False, 'msg': str(e)[:120]}, 500)
            return
        if self.path.startswith('/api/models'):
            if not omod:
                self._json({'ok': False, 'msg': 'orch_models 没加载'}, 500)
                return
            try:
                self._json({'ok': True, 'data': omod.list_models()})
            except Exception as e:
                self._json({'ok': False, 'msg': str(e)[:120]}, 500)
            return
        # ★ 2026-11-29（C 方案）：上下文归档的 API
        #
        #   用户的原话：「每一个对话的清理可以在面板那里专门是一个栏。
        #   可以让用户点进去看，也可以执行清理任务。」
        #
        #   复用 orch_contexts 的逻辑，不重写（那边有 12 个场景的测试）。
        if self.path.startswith('/api/contexts/show'):
            # 看某一个的完整对话
            try:
                import orch_contexts as _oc
                from urllib.parse import urlparse, parse_qs
                _q = parse_qs(urlparse(self.path).query)
                _jid = (_q.get('id') or [''])[0].strip()
                if not _jid:
                    self._json({'ok': False, 'msg': '缺少 id'}, 400)
                    return
                _rows = _oc.scan()
                _hit = [r for r in _rows
                        if r[1] == _jid or r[1].startswith(_jid)]
                if not _hit:
                    self._json({'ok': False, 'msg': '找不到 %s' % _jid}, 404)
                    return
                _d, _found, _meta, _sz, _age = _hit[0]
                _mp = os.path.join(_d, 'messages.json')
                _msgs = []
                if os.path.exists(_mp):
                    _raw = json.loads(io.open(_mp, encoding='utf-8').read())
                    _msgs = _raw.get('messages') or []
                # ★ 只返回前 200 条 —— 一个任务可能几百条，
                #   全塞进浏览器会卡。多的用 offset 翻页。
                _off = int((_q.get('offset') or ['0'])[0] or 0)
                _page = _msgs[_off:_off + 200]
                self._json({
                    'ok': True, 'job_id': _found, 'meta': _meta,
                    'total': len(_msgs), 'offset': _off,
                    'messages': _page,
                })
            except Exception as _e_ctx:
                self._json({'ok': False, 'msg': str(_e_ctx)[:200]}, 500)
            return

        if self.path.startswith('/api/contexts'):
            # 列所有归档（不带 messages，只有 meta —— 列表页不需要正文）
            try:
                import orch_contexts as _oc2
                _rows = _oc2.scan()
                _items = []
                for _d, _jid, _meta, _sz, _age in _rows[:200]:
                    _it = dict(_meta) if _meta else {}
                    _it['job_id'] = _jid
                    _it['size_bytes'] = _sz
                    _it['age_seconds'] = int(_age)
                    _items.append(_it)
                self._json({'ok': True, 'items': _items,
                            'count': len(_items),
                            'root': _oc2.contexts_root()})
            except Exception as _e_cl:
                self._json({'ok': False, 'items': [],
                            'msg': str(_e_cl)[:200]}, 500)
            return

        if self.path.startswith('/api/status'):
            try:
                ost.cleanup_stale()
                d = ost._read()
                # ★ 2026-11-29 加（用户：「每个对话的面板完全独立，
                #   这样更能知道这个活是在跟谁派的」）：
                #
                #   ?session=xxx → 只返回这个会话的任务
                #   不带 session → 原样返回全部（**完全兼容现有行为**）
                #
                #   ★ 为什么要这个：面板是**一个** HTTP 服务（8765），
                #     它不知道「这次请求是哪个对话发来的」——
                #     所以只能靠调用方（FAB）把会话 id 拼在 URL 里。
                try:
                    from urllib.parse import urlparse as _up, parse_qs as _pq
                    _q = _pq(_up(self.path).query or '')
                    _want_sess = (_q.get('session') or [''])[0].strip()
                except Exception:
                    _want_sess = ''
                if _want_sess:
                    def _match(x):
                        # 老记录没有 session_id 字段 → 归为「旧任务」，
                        # 不在任何会话里显示（避免混进每个对话）
                        return str((x or {}).get('session_id') or '') == _want_sess
                    _tasks = d.get('tasks') or {}
                    d['tasks'] = {k: v for k, v in _tasks.items() if _match(v)}
                    _fin = d.get('finished_recent') or []
                    d['finished_recent'] = [x for x in _fin if _match(x)]
                    # 告诉前端「这次是过滤过的」
                    d['_filtered_by_session'] = _want_sess
                # ★ 2026-11-29 加（退路方案）：不带 session 时给出会话汇总，
                #   页面顶部的下拉靠它渲染。
                #   ★ 为什么需要：FAB 拿不到当前会话 id（客户端插件没这个权限），
                #     所以只能让用户自己选。
                if not _want_sess:
                    try:
                        _cnt = {}
                        for _x in ((d.get('tasks') or {}).values()):
                            _s = str((_x or {}).get('session_id') or '')
                            _cnt[_s] = _cnt.get(_s, 0) + 1
                        for _x in (d.get('finished_recent') or []):
                            _s = str((_x or {}).get('session_id') or '')
                            _cnt[_s] = _cnt.get(_s, 0) + 1
                        d['_sessions'] = [
                            {'session_id': k or '(未记会话)',
                             'count': v}
                            for k, v in sorted(_cnt.items(),
                                               key=lambda kv: -kv[1])]
                    except Exception:
                        d['_sessions'] = []
                payload = json.dumps(d, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self._cors()
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except Exception as e:
                body = json.dumps({'error': str(e)[:200], 'tasks': {},
                                   'finished_recent': []}).encode('utf-8')
                self.send_response(500)
                self._cors()
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(body)
            return
        # 首页
        # 把 token 嵌进页面（页面只在本机可达，所以这样是安全的）
        body = PAGE.replace('__ORCH_TOKEN__', PANEL_TOKEN).encode('utf-8')
        self.send_response(200)
        self._cors()
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def print_once():
    # ★ 2026-11-29（async 竞态修正）：
    #   abandoned 清理**只在这里跑**（启动时一次），不放在 /api/status 里。
    #   原因：/api/status 每 2 秒被轮询，async 子进程刚退出、还没 finish()
    #   的窗口会被撞上 → 「成功完成」被误判成「生产中断」。
    #   启动时跑一次就够：僵尸任务是上次实例遗留的，不会在运行期间突然出现。
    try:
        _n_ab, _ = ost.cleanup_abandoned()
        if _n_ab:
            print('  （清理了 %d 个 abandoned 任务）' % _n_ab)
    except Exception as _e_ab:
        print('  ⚠ abandoned 清理失败: %s' % str(_e_ab)[:100])
    ost.cleanup_stale()
    d = ost._read()
    print('=' * 66)
    print(' 编排面板 · 状态快照')
    print('=' * 66)
    print(' 更新于: %s' % d.get('updated'))
    print()
    tasks = d.get('tasks') or {}
    print(' 正在跑: %d 个' % len(tasks))
    for t in tasks.values():
        p = t.get('progress') or {}
        print('   %-22s [%s] 第%s轮 验收=%s' % (
            t.get('model'), t.get('kind'), p.get('round'), p.get('verify')))
        print('     %s' % (t.get('task') or '')[:70])
    print()
    fin = (d.get('finished_recent') or [])[:10]
    print(' 最近完成: %d 条' % len(fin))
    for t in fin:
        print('   %-22s %-12s %ss  %s' % (
            t.get('model'), t.get('status'),
            t.get('seconds'), (t.get('task') or '')[:44]))
    print('=' * 66)


def main():
    _default_port = 8765
    try:
        import orch_config as _c
        _default_port = int((_c.load().get('panel') or {}).get('port') or 8765)
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=_default_port)
    ap.add_argument('--once', action='store_true', help='只打印一次')
    ap.add_argument('--no-browser', action='store_true')
    a = ap.parse_args()

    if a.once:
        print_once()
        return 0

    # ★ 2026-11-28 修（实测发现 9 个面板进程同时起来，占 8765-8773）：
    #
    #   原来的逻辑是「端口被占就往后找」（8765→8776），
    #   本意是「让面板总能起来」。但配上 startPanelOnce 的竞态：
    #   N 个会话同时探端口（都发现空闲）→ N 个都 spawn
    #   → N 个进程各自往后找到一个空端口 → **一个都不退出**。
    #
    #   实测：9 个同秒起的进程。用户连到哪个看运气。
    #
    #   修法：起之前先看「是不是已经有一个面板在跑了」。
    #   已经有 → 直接退出（退出码 0，因为这不是错误，是「没必要再起一个」）。
    #
    #   ★ 怎么判断「已经有一个」：**原子抢锁**（不是先看后做 —— 那还有窗口）。
    #
    #   实测过两版：
    #     第一版「读 port 文件 + ping /ping」→ 5 个同时起，5 个全活
    #       （因为检查的时候第一个还没写完 port 文件，窗口期漏过去了）
    #     第二版（本版）「open(lock, 'wx') 原子创建」→ 只有一个能成功
    #
    #   open(path, 'x') 是 O_CREAT|O_EXCL —— 操作系统保证原子，
    #   两个进程同时抢，只有一个拿到，另一个立刻 FileExistsError。
    #
    #   ★ 锁必须能自己解开，否则上次崩溃留下的锁会让面板永远起不来：
    #     · 锁里写 pid + 时间
    #     · 超过 120 秒 → 当过期，删掉重抢
    #     · 起服务成功后写 orch-panel.port（真正的端口号）
    #     · 进程退出时删锁（atexit）
    try:
        import orch_config as _cfg_p
        _lock = os.path.join(_cfg_p.DSH_HOME, 'orch-panel.lock')
        _got = False
        # 先处理过期锁
        try:
            if os.path.exists(_lock):
                _age = time.time() - os.path.getmtime(_lock)
                if _age > 120:
                    os.remove(_lock)
                    print('清掉过期锁（%.0f 秒前留下的）' % _age)
        except Exception:
            pass
        try:
            with io.open(_lock, 'x', encoding='utf-8') as _f:
                _f.write('%d\n%s' % (os.getpid(),
                                      time.strftime('%Y-%m-%dT%H:%M:%S')))
            _got = True
        except FileExistsError:
            _got = False


        if not _got:
            # 抢不到锁 —— 但要区分「真的有活在跑的」和「锁是死的」
            _old_port = ''
            try:
                _pf = os.path.join(_cfg_p.DSH_HOME, 'orch-panel.port')
                if os.path.exists(_pf):
                    _old_port = io.open(_pf, encoding='utf-8').read().strip()
            except Exception:
                pass
            if _old_port.isdigit():
                import urllib.request as _ur
                _op = urllib.request.build_opener(
                    urllib.request.ProxyHandler({}))
                try:
                    with _op.open('http://127.0.0.1:%s/ping' % _old_port,
                                  timeout=1.5) as _r:
                        if _r.status == 200:
                            print('已有面板在跑：http://127.0.0.1:%s/'
                                  '（这次不再起第二个）' % _old_port)
                            return 0
                except Exception:
                    pass
            # 锁在但连不上 → 可能是别的进程正在启动中，等它一会儿再说
            print('另一个面板正在启动（锁被占用），这次不重复起')
            return 0

        # 抢到锁了 —— 注册退出时清理
        import atexit
        def _cleanup_lock():
            try:
                os.remove(_lock)
            except Exception:
                pass
        atexit.register(_cleanup_lock)
    except Exception as _e:
        # 锁机制本身坏了不应该让面板起不来 —— 打出来，继续起
        print('⚠ 单实例锁失败（可能起多个面板）：%s' % str(_e)[:100])

    # 端口被占就往后找
    srv = None
    port = a.port
    for try_port in range(a.port, a.port + 12):
        try:
            srv = ThreadingHTTPServer(('127.0.0.1', try_port), Handler)
            port = try_port
            break
        except OSError:
            continue
    if srv is None:
        print('ERR 端口都被占了（试了 %d..%d）' % (a.port, a.port + 11))
        return 1

    # 把实际端口写出来（2026-11-28 加）：
    #   8765 被占时会自动往后找，前端就不能写死 8765。
    #   写一个文件，给 orch_setup / orch_doctor / 用户自己看。
    try:
        import orch_config as _cfg2
        _port_file = os.path.join(_cfg2.DSH_HOME, 'orch-panel.port')
        io.open(_port_file, 'w', encoding='utf-8').write(str(port))
    except Exception:
        pass

    url = 'http://127.0.0.1:%d/' % port
    print('=' * 66)
    print(' 编排面板已启动')
    print('=' * 66)
    print('  地址: %s' % url)
    print('  状态文件: %s' % ost.STATUS_FILE)
    print()
    print('  Ctrl+C 停止（不影响正在跑的任务）')
    print('=' * 66)

    if not a.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('\n停止。')
    finally:
        srv.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
