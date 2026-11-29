// SPDX-License-Identifier: MIT
// client/client.js — dsh-orch 浏览器半侧：编排面板的悬浮入口
//
// 做什么：在聊天界面右下角（Memory 按钮上方）加一个「编排」按钮，
// 点开是一个抽屉，里面 iframe 加载本机的编排面板页面
// （orch_panel.py 起的 http://127.0.0.1:8765/）。
//
// 为什么这么做（而不是完整重写一个 React 面板）：
// 面板的数据来自 ~/.dsh/orch-status.json，那个文件是 Python 侧写的。
// 浏览器直接读不到本地文件，所以要有个 HTTP 服务转发 ——
// orch_panel.py 就是这个服务，它已经在跑了。
// 客户端只负责「按钮 + 抽屉 + iframe」，不碰数据，坏不了主流程。
//
// 参考了 dsh-memento 的做法：
// · window.__ModuleLoader__.load({ id, factory })
// · factory(require) 里 require('react') 取宿主内置 react
// · FAB 不走 slot，自己 document.createElement 挂到 body
// · 位置存 localStorage，可拖动（阈值 4px 区分拖动和点击）

;(function () {
  'use strict'
  if (typeof window === 'undefined' || !window.__ModuleLoader__ || !window.__ModuleLoader__.load) return

  window.__ModuleLoader__.load({
    id: 'dsh-orch',
    factory: function (require) {
 // 宿主内置 react（不强制用，FAB 是纯 DOM）
      let react = null
      try { react = require('react') } catch (e) { /* 没有也能跑 */ }

 // 面板地址（2026-11-28 改）：
//
// 原来写死 8765，但 orch_panel.py 在端口被占时会自动 +1，
// 于是前端显示「服务好像没起来」，其实它在 8766 跑着。
//
// 现在：先试 8765，不通就往后再试几个。
// 探测是异步的，所以先给一个「默认值」，探测成功后更新。
let PANEL_URL = 'http://127.0.0.1:8765/'

// 探测端口范围（2026-11-28 改）：
//   ① 原来只探 8765-8769 五个 —— 要是都被占就瞎了
//   ② 原来探的是 `/api/status`，但它**要 token** → 401 → `r.ok` 是 false
//      → **探测永远失败**，前端一直显示「面板好像没起来」（真 bug）
//   现在：探 `/ping`（免 token，只回 {ok,port}），范围放宽到 8765-8800
// ★ 2026-11-29 改：范围从 8765-8800 收窄到 8765-8776
//
//   为什么（用户看到 Console 里 36 条 ERR_CONNECTION_REFUSED）：
//     orch_panel.py 的端口逻辑是 `range(port, port + 12)` —— 最多 +11
//     （实测那注释写着：「9 个面板进程同时起来，占 8765-8773」）。
//     而这里原来扫到 8800，多扫了 24 个**永远不会有人用的端口**，
//     每次发现都刷一屏红字，用户以为面板挂了。
//
//   ★ 对齐原则：**FAB 扫的范围 = 面板可能占的范围**，多一个都别扫。
//     面板那边如果改了 +12，这边必须同步改 —— 两处写死了同一个假设。
const PANEL_PORT_FROM = 8765
const PANEL_PORT_TO = 8776
const PANEL_PORT_CANDIDATES = (function () {
  const a = []
  for (let p = PANEL_PORT_FROM; p <= PANEL_PORT_TO; p++) a.push(p)
  return a
})()

// 支持用户显式指定（比如面板用 --port 9000 起的）：
//   localStorage 里写 dsh.orch.panel.url = 'http://127.0.0.1:9000/'
// ★ 2026-11-29：这是「强行对齐」的**唯一可靠方式**。
//
//   浏览器的 JS 读不了本地文件，所以 FAB 不可能直接从
//   ~/.dsh/xxx-port.txt 知道面板在哪。但它**能读 localStorage**。
//
//   固定端口只需要在 DSH 界面 Console 里执行一次：
//     localStorage.setItem('dsh.orch.panel.url', 'http://127.0.0.1:8765/')
//
//   之后 discoverPanelUrl 会**先试这个**（L67-75），通了就直接用，
//   根本不会再扫其他端口 —— 红字消失，连接瞬间成功。
function userPanelUrl() {
  try {
    const v = window.localStorage.getItem('dsh.orch.panel.url')
    if (v && /^https?:\/\//.test(v)) {
      return v.endsWith('/') ? v : v + '/'
    }
  } catch (e) { /* localStorage 不可用就忽略 */ }
  return null
}

async function discoverPanelUrl() {
  // ① 用户显式指定的先试
  const forced = userPanelUrl()
  if (forced) {
    try {
      const r = await fetch(forced + 'ping', {
        cache: 'no-store', signal: AbortSignal.timeout(1500),
      })
      if (r.ok) { PANEL_URL = forced; return forced }
    } catch (e) { /* 指定的不通，继续扫 */ }
  }
  // ② 扫端口（并发扫，不然 36 个端口串行要几十秒）
  const results = await Promise.all(PANEL_PORT_CANDIDATES.map(
    async function (p) {
      const u = 'http://127.0.0.1:' + p + '/'
      try {
        const r = await fetch(u + 'ping', {
          cache: 'no-store', signal: AbortSignal.timeout(700),
        })
        if (r.ok) return u
      } catch (e) { /* 这个端口没有 */ }
      return null
    }))
  for (let i = 0; i < results.length; i++) {
    if (results[i]) {
      PANEL_URL = results[i]
      return results[i]
    }
  }
  return null
}
      const FAB_ID = 'orch-fab'
      const DRAWER_ID = 'orch-drawer'
      const POS_KEY = 'dsh.orch.fab.position.v1'
      const MARGIN = 8
      const DRAG_THRESHOLD = 4

      let fab = null
      let drawer = null
      let drawerOpen = false

 // ── 样式 ──────────────────────────────────────────────────
      const CSS = `
 #${FAB_ID} {
          position: fixed;
          right: 16px;
          bottom: 108px;              /* Memory 在 56px，这个放它上面 */
          z-index: 2147483000;
          padding: 7px 13px;
          border: 1px solid #4a3f7a;
          border-radius: 999px;
          background: #14101f;
          color: #a78bfa;
          font: 12px/1.4 system-ui, "Segoe UI", "Microsoft YaHei", sans-serif;
          cursor: grab;
          touch-action: none;
          user-select: none;
          box-shadow: 0 4px 14px rgba(0,0,0,.4);
          display: flex;
          align-items: center;
          gap: 6px;
          transition: border-color .15s, color .15s;
        }
 #${FAB_ID}:hover { border-color: #7c5cff; color: #c4b5fd; }
 #${FAB_ID} .dot {
          width: 7px; height: 7px; border-radius: 50%;
          background: #4a4458; transition: background .2s;
        }
 #${FAB_ID}.live .dot {
          background: #4d9fff;
          box-shadow: 0 0 7px #4d9fff;
          animation: orchPulse 1.6s ease-in-out infinite;
        }
 #${FAB_ID} .n {
          font-size: 11px; color: #6b6480;
        }
        /* ★ 2026-11-29（设计）：
           有任务完成、但用户还没看过 → 小点点变橙色 + 慢闪。
           直到用户打开抽屉（算「检查过了」）才熄灭。
           为什么不做成「变绿/变红」：橙是「要你注意但不紧急」的通用语义，
           绿容易被误读成「一切正常」。 */
#${FAB_ID}.done .dot {
          background: #f59e0b;
          box-shadow: 0 0 8px #f59e0b;
          animation: orchPulse 2.4s ease-in-out infinite;
        }
#${FAB_ID}.done .n { color: #f59e0b; }
        @keyframes orchPulse {
          0%,100% { opacity: 1 } 50% { opacity: .35 }
        }
 #${DRAWER_ID} {
          position: fixed;
          right: 16px;
          bottom: 148px;
          width: min(880px, calc(100vw - 40px));
          height: min(660px, calc(100vh - 200px));
          z-index: 2147483001;
          background: #0f1115;
          border: 1px solid #2a2f3a;
          border-radius: 12px;
          box-shadow: 0 12px 40px rgba(0,0,0,.55);
          display: none;
          overflow: hidden;
          flex-direction: column;
        }
 #${DRAWER_ID}.open { display: flex; }
 #${DRAWER_ID} .head {
          display: flex; align-items: center; gap: 10px;
          padding: 9px 12px;
          border-bottom: 1px solid #2a2f3a;
          background: #171a21;
          font: 12px/1.4 system-ui, "Segoe UI", "Microsoft YaHei", sans-serif;
          color: #8b93a5;
          flex: 0 0 auto;
        }
 #${DRAWER_ID} .head b { color: #e6e9ef; font-weight: 600; font-size: 13px; }
 #${DRAWER_ID} .head .sp { flex: 1; }
 #${DRAWER_ID} .head a, #${DRAWER_ID} .head button {
          font: inherit; color: #8b93a5; background: #1e222b;
          border: 1px solid #2a2f3a; border-radius: 6px;
          padding: 3px 9px; cursor: pointer; text-decoration: none;
        }
 #${DRAWER_ID} .head a:hover, #${DRAWER_ID} .head button:hover {
          color: #e6e9ef; border-color: #3d4452;
        }
 #${DRAWER_ID} iframe {
          flex: 1 1 auto; width: 100%; border: 0; background: #0f1115;
        }
 #${DRAWER_ID} .err {
          padding: 18px 20px;
          font: 13px/1.7 system-ui, "Segoe UI", "Microsoft YaHei", sans-serif;
          color: #ffb3b3;
        }
 #${DRAWER_ID} .err code {
          background: #1e222b; padding: 2px 6px; border-radius: 4px;
          color: #cfe1f7; font-size: 12px;
        }
 #${DRAWER_ID} .err .cmd {
          display: block; margin: 10px 0; padding: 10px 12px;
          background: #161a22; border: 1px solid #2a2f3a; border-radius: 8px;
          color: #a5d6ff; font-family: Consolas, monospace; font-size: 12px;
          user-select: all;
        }
      `

      function installStyle() {
        if (document.getElementById('orch-fab-style')) return
        const tag = document.createElement('style')
        tag.id = 'orch-fab-style'
        tag.textContent = CSS
        document.head.appendChild(tag)
      }

 // ── 位置（localStorage，可拖动）──────────────────────────
      function loadPos() {
        try {
          const raw = window.localStorage.getItem(POS_KEY)
          if (!raw) return null
          const p = JSON.parse(raw)
          if (typeof p.right === 'number' && typeof p.bottom === 'number') return p
        } catch (e) { /* ignore */ }
        return null
      }

      function savePos(right, bottom) {
        try {
          window.localStorage.setItem(POS_KEY, JSON.stringify({ right, bottom }))
        } catch (e) { /* ignore */ }
      }

      function applyPos() {
        if (!fab) return
        const p = loadPos()
        if (p) {
          fab.style.right = p.right + 'px'
          fab.style.bottom = p.bottom + 'px'
        }
      }

 // ── 抽屉 ─────────────────────────────────────────────────
      function buildDrawer() {
        // ★ 2026-11-28：同样的道理 —— 先查 DOM。
        //   插件被加载两次时，也会建出两个 #orch-drawer
        //   （虽然视觉上只看到一个，但 DOM 里是两份，事件会重复绑定）。
        const _existingDrawer = document.getElementById(DRAWER_ID)
        if (_existingDrawer) {
          drawer = _existingDrawer
          return drawer
        }

        if (drawer) return drawer
        drawer = document.createElement('div')
        drawer.id = DRAWER_ID
        drawer.innerHTML = [
          '<div class="head">',
          '  <b>编排面板</b>',
          '  <span class="sp"></span>',
          '  <a href="#" data-orch-panel-link="1">在新标签打开</a>',
          '  <button type="button" data-act="reload">刷新</button>',
          '  <button type="button" data-act="close">关闭</button>',
          '</div>',
        ].join('')
 // iframe 单独建，挂 onload/onerror（这才是真正的「服务在不在」判断）
        attachFrame(drawer)
        drawer.addEventListener('click', (ev) => {
          const t = ev.target
          if (t && t.getAttribute && t.getAttribute('data-act') === 'close') {
            toggleDrawer(false)
            return
          }
          if (t && t.getAttribute && t.getAttribute('data-act') === 'reload') {
            attachFrame(drawer)
            return
          }
 // 点空白处不关闭（里面是 iframe，点不到外层）
        })
        document.body.appendChild(drawer)
 // 点「在新标签打开」时先探测实际端口（2026-11-28）
 // 原来这个 <a> 的 href 用的是模块级 PANEL_URL（初始 8765），
 // 但面板被占时会 +1 —— 链接就会指向错的端口。
  const panelLink = drawer.querySelector('[data-orch-panel-link]')
  if (panelLink) {
    panelLink.addEventListener('click', async (ev) => {
      ev.preventDefault()
      const u = await discoverPanelUrl()
      if (u) window.open(u, '_blank', 'noopener')
      else alert('面板没起来（试过 ' + PANEL_PORT_CANDIDATES.join(' / ') + '）')
    })
  }


        return drawer
      }

      function attachFrame(host) {
        const old = host.querySelector('iframe, .err')
        if (old) old.remove()
        const f = document.createElement('iframe')
        f.title = '编排面板'
          // 先探测实际端口，再加载（2026-11-28）：
          // 面板可能不在 8765（被占时会 +1），所以不能直接塞写死的地址。
          discoverPanelUrl().then((found) => {
            if (!found) {
              // 一个端口都没探到 → 显示提示
              // （2026-11-28 修：原来找 document.getElementById('orch-panel-hint')，
              //  但全文件没有这个元素 —— 提示永远不显示。改成和 showOfflineHintIn 一致。）
              f.remove()
              showOfflineHintIn(host)
              fabBadge(false)
              return
            }
            f.src = PANEL_URL + '?t=' + Date.now()
          })
        f.style.opacity = '0'
        f.addEventListener('load', () => {
          f.style.opacity = '1'
          fabBadge(true)
        })
        f.addEventListener('error', () => {
          f.remove()
          showOfflineHintIn(host)
          fabBadge(false)
        })
        host.appendChild(f)
 // 兜底：3 秒还没 load 就提示（iframe 无响应时 load 可能不触发）
        window.setTimeout(() => {
          if (!host.querySelector('iframe')) return
          if (f.style.opacity === '0') {
 // 还没 load 成功过 —— 给个可点的提示，但不强制移除 iframe
            f.style.opacity = '1'
          }
        }, 3000)
        return f
      }

      // ★ 2026-11-29（设计）：把「已完成未看」标记清掉。
      //   调用时机：用户打开抽屉（= 他看到了）。
      async function markSeen() {
        try {
          const u = await discoverPanelUrl()
          if (!u) return
          // ★ 用 GET 而不是 POST —— 两个原因：
          //   ① 这个端点**故意免 token**（FAB 在 iframe 外面，拿不到 token）
          //   ② 免 token 的分支在 do_GET 里（和 /ping 一起）；
          //      do_POST 第一行就查 token，走 POST 必然 401（实测过）
          //
          //   它「有副作用」用 GET 不严格 RESTful，但：
          //   没有请求体、没有敏感数据、只改一个时间戳 —— 可以接受。
          await fetch(u + 'api/status/seen', { cache: 'no-store' })
          // 立刻把橙色熄掉，不等下一次 refreshBadge（5 秒太久了，用户会以为没生效）
          if (fab) {
            fab.classList.remove('done')
            const el = fab.querySelector('.n')
            if (el) el.textContent = ''
          }
          setTimeout(refreshBadge, 300)
        } catch (e) {
          // 失败不致命（只是橙色没熄），但要说一声
          console.warn('[orch] 标记已读失败：', e)
        }
      }

      function fabBadge(online) {
        if (!fab) return
        fab.dataset.online = online ? '1' : '0'
        if (!online) {
          fab.classList.remove('live')
          const el = fab.querySelector('.n')
          if (el) el.textContent = ''
          fab.title = '编排面板（服务没起来）'
        }
      }

      function showOfflineHintIn(host) {
        if (!host) return
        const f = host.querySelector('iframe')
        if (f) f.remove()
        const hint = document.createElement('div')
        hint.className = 'err'
        hint.innerHTML = [
          '<div>编排面板服务好像没起来（试过 ' + PANEL_PORT_CANDIDATES.join(' / ')
        + ' 这几个端口）。</div>',
        '<div style="margin-top:6px;font-size:12px;opacity:.75">'
        + '起面板：<code>python python/orch_panel.py</code></div>',
          '<div>在终端跑这个就能起来：</div>',
          '<span class="cmd">python orch_setup.py</span>',
          '<div>起好之后点上面的「刷新」。</div>',
        ].join('')
        host.appendChild(hint)
      }

      function toggleDrawer(open) {
        const d = buildDrawer()
        const want = (typeof open === 'boolean') ? open : !drawerOpen
        // ★ 2026-11-29（设计）：打开抽屉 = 「我检查过了」→ 熄灭橙色。
        //   放在**打开**时而不是关闭时：用户打开就是为了看结果，
        //   一打开就该算「看过了」，不用等他关掉。
        if (want) markSeen()
        drawerOpen = want
        if (want) {
 // 抽屉第一次打开、或者上次失败了，就重建 iframe
          if (!d.querySelector('iframe')) attachFrame(d)
          d.classList.add('open')
          refreshBadge()
        } else {
          d.classList.remove('open')
        }
      }

 // ── 状态徽标（有任务在跑就脉冲 + 显示数量）──────────────
      async function refreshBadge() {  // 先确保 PANEL_URL 是对的（2026-11-28 评审指出）：
  //   原来 refreshBadge 直接用模块级 PANEL_URL（初始 8765），
  //   而 discoverPanelUrl 是异步更新的 → 首次调用可能还在探 8765。
  //   同一个跨域问题，badge 说 unknown、iframe 说 offline，两处结论打架。
  // ★ 2026-11-28 修（「面板没起来」的最后一层）：
  //
  //   原来这里 fetch 的是 `/api/status` —— **它要 X-Orch-Token**。
  //   而 token 是服务端嵌进 panel_page.py 的 HTML 里的，
  //   只有 iframe 里的页面拿得到。**外层这个 FAB 拿不到 token。**
  //   → 永远 401 → catch → `data-online = 'unknown'`
  //   → 用户看到 FAB 上永远没有状态、抽屉永远说「服务没起来」
  //
  //   现在改用 `/ping`（免 token，只回 {ok, port, running}）：
  //     ok=true   → 面板在线，running 是正在跑的任务数
  //     请求失败  → 面板真的没起来（这才是离线）
  const u = await discoverPanelUrl()
  if (!u) {
    fab.dataset.online = '0'
    fab.classList.remove('live')
    fab.classList.remove('done')
    fab.title = '编排面板（服务没起来）'
    return
  }
  try {
    const r = await fetch(u + 'ping', { cache: 'no-store' })
    if (!r.ok) throw new Error('HTTP ' + r.status)
    const d = await r.json()
    const n = Number(d && d.running) || 0
    // ★ 2026-11-29（设计）：「有任务完成、但用户还没看过」的数量。
    //   优先级：**未看过的完成 > 正在跑 > 待机**
    //   因为「有东西完成了」更需要你知道，而「在跑」是个持续状态。
    const unseen = Number(d && d.unseen_done) || 0
    fab.dataset.online = '1'
    const el = fab.querySelector('.n')
    if (unseen > 0) {
      // 橙色：有结果等着你看
      fab.classList.remove('live')
      fab.classList.add('done')
      fab.title = '编排面板（' + unseen + ' 个任务已完成，点开看看）'
      if (el) el.textContent = String(unseen)
    } else if (n > 0) {
      // 蓝色脉冲：正在跑
      fab.classList.remove('done')
      fab.classList.add('live')
      fab.title = '编排面板（' + n + ' 个任务在跑）'
      if (el) el.textContent = String(n)
    } else {
      // 灰色：待机
      fab.classList.remove('live')
      fab.classList.remove('done')
      fab.title = '编排面板（在线，没有任务在跑）'
      if (el) el.textContent = ''
    }
  } catch (e) {
    fab.dataset.online = '0'
    fab.classList.remove('live')
    fab.title = '编排面板（连不上）'
  }
}


 // ── FAB ──────────────────────────────────────────────────
      function buildFab() {
        if (fab) return fab

        // ★ 2026-11-28 修（用户：「我这里怎么出现了两个编排按钮？点进去都是一模一样的」）
        //
        //   `if (fab) return fab` 只查**模块级变量**。
        //   如果这个 client plugin 被加载了两次（HMR 热更新没清掉旧实例、
        //   或者宿主把同一个插件实例化了两次），
        //   就会有两个**独立的模块作用域**，`fab` 变量各有一份 →
        //   两个都以为「还没有 FAB」→ 各建一个 → 用户看到两个「编排」按钮。
        //
        //   修法：先查 **DOM**。DOM 是全局的，跨模块实例共享。
        //   已经有 #orch-fab 就复用它，不再新建。
        // 查 DOM 里所有同 id 的元素（getElementById 只返回第一个，
        // 但恶意/重复加载的情况下 DOM 里可能有两份）→ 保留第一个，删掉其余
        const _allFabs = document.querySelectorAll('#' + FAB_ID)
        if (_allFabs.length > 1) {
          for (let i = 1; i < _allFabs.length; i++) {
            try { _allFabs[i].remove() } catch (e) {}
          }
        }
        const _existingFab = document.getElementById(FAB_ID)
        if (_existingFab) {
          fab = _existingFab
          return fab
        }

        fab = document.createElement('div')
        fab.id = FAB_ID
        fab.innerHTML = '<span class="dot"></span><span>编排</span><span class="n"></span>'
        // ★ 版本标记：重启 DSH 后把鼠标悬停在 FAB 上看这个字符串，
        //   就知道加载的是新版还是旧版。
        fab.title = '编排面板 · v2026-11-28-2220（CORS+ping 版）'
        document.body.appendChild(fab)
        applyPos()

 // 拖动 + 点击
        let sx = 0, sy = 0, moved = false, dragging = false, startRight = 16, startBottom = 108

        fab.addEventListener('pointerdown', (ev) => {
          if (ev.button !== 0) return
          dragging = true
          moved = false
          sx = ev.clientX
          sy = ev.clientY
          const cs = window.getComputedStyle(fab)
          startRight = parseFloat(cs.right) || 16
          startBottom = parseFloat(cs.bottom) || 108
          fab.style.cursor = 'grabbing'
          try { fab.setPointerCapture(ev.pointerId) } catch (e) { /* ignore */ }
        })

        fab.addEventListener('pointermove', (ev) => {
          if (!dragging) return
          const dx = ev.clientX - sx
          const dy = ev.clientY - sy
          if (!moved && Math.abs(dx) + Math.abs(dy) > DRAG_THRESHOLD) moved = true
          if (!moved) return
          const right = Math.max(MARGIN, Math.min(window.innerWidth - 80, startRight - dx))
          const bottom = Math.max(MARGIN, Math.min(window.innerHeight - 40, startBottom - dy))
          fab.style.right = right + 'px'
          fab.style.bottom = bottom + 'px'
        })

        fab.addEventListener('pointerup', (ev) => {
          if (!dragging) return
          dragging = false
          fab.style.cursor = 'grab'
          try { fab.releasePointerCapture(ev.pointerId) } catch (e) { /* ignore */ }
          if (moved) {
            const cs = window.getComputedStyle(fab)
            savePos(parseFloat(cs.right) || 16, parseFloat(cs.bottom) || 108)
          } else {
            toggleDrawer()
          }
        })

        fab.addEventListener('pointercancel', () => {
          dragging = false
          fab.style.cursor = 'grab'
        })

 // 每 5 秒刷一次徽标（轻量，只读一个 JSON）
        setInterval(refreshBadge, 5000)
        refreshBadge()
        return fab
      }

 // ── 客户端插件定义 ───────────────────────────────────────
      function apply(ctx) {
        if (typeof document === 'undefined') return
        installStyle()
 // 等 DOM 就绪
        if (document.body) {
          buildFab()
        } else {
          document.addEventListener('DOMContentLoaded', buildFab, { once: true })
        }
 // 窗口缩放时把按钮收回可视区
        window.addEventListener('resize', () => {
          if (!fab) return
          const cs = window.getComputedStyle(fab)
          const r = parseFloat(cs.right) || 16
          const b = parseFloat(cs.bottom) || 108
          fab.style.right = Math.min(r, window.innerWidth - 80) + 'px'
          fab.style.bottom = Math.min(b, window.innerHeight - 40) + 'px'
        })
        // 2026-11-28 修（评测 ⑦ 的尾巴）：
        // 原来这条写死「端口 8765」，但面板被占时会 +1。
        // 日志撒谎比不打印更糟 —— 用户看到「8765」会以为那就是实际端口。
        // 改成：先探一次，探到就报实际端口，探不到就说「还没探到」。
        discoverPanelUrl().then((found) => {
          if (found) {
            console.log('[dsh-orch] 编排面板入口已挂载（实际端口 '
                        + new URL(found).port + '）')
          } else {
            console.log('[dsh-orch] 编排面板入口已挂载（面板服务还没起来，'
                        + '点开时会自动探测 ' + PANEL_PORT_CANDIDATES.join('/')
                        + '）')
          }
        })
      }

      return {
        name: 'orch-client',
        inject: ['slots'],   // 和 memento 一样只写 slots（FAB 不依赖它，但保持接口一致）
        apply,
      }
    },
  })
})()
