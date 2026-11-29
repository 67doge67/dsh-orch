# -*- coding: utf-8 -*-
"""panel_page.py —— 编排面板的整页 HTML（2026-11-28 从 orch_panel.py 拆出来）

## 为什么拆

orch_panel.py 原来 1611 行，其中**整整 950 行（L49-998）是一个 PAGE 字符串**：
    PAGE = r'''<!DOCTYPE html> ... </html>'''

真正的 Python 逻辑只有 610 行（用量统计 / token 鉴权 / HTTP Handler / main）。
改一行后端逻辑要在一个 1611 行的文件里翻，中间隔着 950 行 HTML。

## 为什么用 .py 而不是 .html

两个理由：
  · 分发方式不变 —— package.json 的 files 里有 python/，不需要额外加文件
  · 不依赖运行时读文件 —— 不会因为「当前工作目录不对」而读不到页面

## 注意

这个文件里的 PAGE 是**原始字符串**（r'''），所以反斜杠不会被转义。
改 HTML/CSS/JS 直接改它；Python 逻辑在 orch_panel.py。

下面的内容和原来一字不差 —— 拆的时候只搬，没改。
"""

PAGE = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>编排面板</title>
<style>
  :root{
    --bg:#0f1115; --card:#171a21; --card2:#1e222b; --line:#2a2f3a;
    --fg:#e6e9ef; --dim:#8b93a5; --ok:#3dd68c; --bad:#ff6b6b;
    --warn:#f0b429; --run:#4d9fff; --accent:#7c5cff;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--fg);
       font:14px/1.55 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
  .wrap{max-width:1120px;margin:0 auto;padding:22px 18px 60px}
  h1{font-size:19px;margin:0 0 4px;font-weight:600;letter-spacing:.3px}
  .sub{color:var(--dim);font-size:12px;margin-bottom:20px}
  .dot{display:inline-block;width:8px;height:8px;border-radius:50%;
       margin-right:6px;vertical-align:1px}
  .live{background:var(--ok);box-shadow:0 0 8px var(--ok);animation:p 1.6s infinite}
  @keyframes p{0%,100%{opacity:1}50%{opacity:.35}}
  .dead{background:var(--bad)}
  h2{font-size:13px;color:var(--dim);font-weight:600;text-transform:uppercase;
     letter-spacing:.8px;margin:24px 0 10px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:10px;
        padding:14px 16px;margin-bottom:10px}
  .card.running{border-left:3px solid var(--run)}
  .card.pass{border-left:3px solid var(--ok)}
  .card.fail{border-left:3px solid var(--bad)}
  .card.unverified{border-left:3px solid var(--warn)}
  .card.error{border-left:3px solid var(--bad);opacity:.85}
  .card.stale{border-left:3px solid var(--dim);opacity:.6}
  .row{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
  .model{font-weight:600;font-size:15px}
  .tag{font-size:11px;padding:2px 7px;border-radius:5px;background:var(--card2);
       color:var(--dim);border:1px solid var(--line)}
  .tag.kind{color:var(--accent);border-color:#3a3357}
  .tag.run{color:var(--run);border-color:#26405e}
  .tag.ok{color:var(--ok);border-color:#1d4a37}
  .tag.bad{color:var(--bad);border-color:#4a2226}
  .tag.warn{color:var(--warn);border-color:#4a3c1a}
  .task{margin-top:6px;color:#c3c9d6;font-size:13px}
  .meta{margin-top:7px;font-size:12px;color:var(--dim);display:flex;gap:16px;flex-wrap:wrap}
  .notes{margin-top:8px;font-size:12px;color:var(--dim);
         border-top:1px dashed var(--line);padding-top:7px}
  .notes div{padding:1px 0}
  .notes .t{color:#5a6273;margin-right:6px}
  .empty{color:var(--dim);font-size:13px;padding:14px;text-align:center;
         border:1px dashed var(--line);border-radius:10px}
  .bar{height:3px;background:var(--card2);border-radius:2px;overflow:hidden;margin-top:9px}
  .bar i{display:block;height:100%;background:var(--run);
         animation:m 1.8s ease-in-out infinite}
  @keyframes m{0%{width:12%;margin-left:0}50%{width:52%;margin-left:24%}100%{width:12%;margin-left:88%}}
  .err{background:#2a1a1c;border:1px solid #4a2226;color:#ffb3b3;
       padding:10px 12px;border-radius:8px;font-size:12px;margin-bottom:14px}
  .foot{margin-top:28px;font-size:11px;color:#5a6273;text-align:center}
  /* tab */
  .tabs{display:flex;gap:6px;margin:0 0 4px;border-bottom:1px solid var(--line);padding-bottom:0}
  .tab{background:none;border:0;border-bottom:2px solid transparent;color:var(--dim);
       font:13px/1 system-ui,"Segoe UI","Microsoft YaHei",sans-serif;
       padding:9px 14px;cursor:pointer;transition:color .15s,border-color .15s}
  .tab:hover{color:#b6bdcb}
  .tab.on{color:#c4b5fd;border-bottom-color:var(--accent)}
  /* 表单 */
  .form{display:grid;grid-template-columns:1fr 1fr;gap:12px 16px}
  @media (max-width:720px){.form{grid-template-columns:1fr}}
  .form label{display:flex;flex-direction:column;gap:4px;font-size:12px;color:#b6bdcb}
  .form .hint{font-size:11px;color:#5a6273;font-weight:400}
  .form input{background:#12151c;border:1px solid var(--line);border-radius:7px;
              padding:7px 10px;color:var(--fg);font:13px/1.4 system-ui,sans-serif;
              outline:none;transition:border-color .15s}
  .form input:focus{border-color:#5b4b9e}
  .form input::placeholder{color:#454c5c}
  .btn{background:#1e222b;border:1px solid var(--line);border-radius:7px;
       color:#c3c9d6;font:13px/1 system-ui,sans-serif;padding:8px 16px;cursor:pointer;
       transition:all .15s}
  .btn:hover{border-color:#3d4452;color:#e6e9ef}
  .btn.primary{background:#3a2f6b;border-color:#5b4b9e;color:#c4b5fd}
  .btn.primary:hover{background:#4a3d85;color:#ddd6fe}
  .btn:disabled{opacity:.5;cursor:not-allowed}
  .btn.small{font-size:11px;padding:4px 10px}
  .mrow{display:flex;align-items:center;gap:10px;flex-wrap:wrap;
        padding:9px 0;border-bottom:1px solid #1e222b;font-size:13px}
  .mrow:last-child{border-bottom:0}
  .mrow .pid{color:#c4b5fd;font-weight:600;min-width:110px}
  .mrow .url{color:var(--dim);font-size:12px;word-break:break-all;flex:1;min-width:180px}
  .mrow .badge{font-size:11px;padding:1px 7px;border-radius:5px}
  .mrow .badge.ok{color:var(--ok);background:#122a1f}
  .mrow .badge.no{color:#8b93a5;background:#1e222b}
  .mline{padding:7px 0 7px 22px;font-size:12px;color:#a8b0c0;
         border-bottom:1px solid #191d25;display:flex;align-items:center;gap:10px}
  .mline:last-child{border-bottom:0}
  .mline .mid{color:#c3c9d6}
  .mline .dim{color:#5a6273;font-size:11px}
</style>
</head>
<body>

<!-- ★ 2026-11-29 加（退路方案：FAB 拿不到会话 id，让用户自己选） -->
<div id="orch-session-picker" style="
  position:sticky;top:0;z-index:999;background:#12141a;
  border-bottom:1px solid #262a36;padding:6px 12px;
  display:flex;align-items:center;gap:8px;font-size:12px">
  <span style="color:#8b93a5">这个面板看的是：</span>
  <select id="orch-sess-sel" style="
    background:#1c1f27;color:#e6e8ee;border:1px solid #333a48;
    border-radius:6px;padding:3px 8px;font-size:12px;max-width:340px">
    <option value="">全部会话（不分）</option>
  </select>
  <span id="orch-sess-hint" style="color:#6b7280"></span>
</div>
<script>
// ★ 会话选择器（2026-11-29，退路方案）
//
// 为什么不自动切换：
//   FAB 是 DSH 的客户端插件，**拿不到当前会话 id**
//   （dsh-memento 的 client.js 也一样拿不到）。
//   所以让用户自己选 —— 这比假装能自动切换要诚实。
//
// ★ 如果以后 FAB 能拿到 id，只要在 iframe URL 上加 ?session=xxx，
//   这里就会自动选中（下面会读 URL 参数）。
(function () {
  var SEL = document.getElementById('orch-sess-sel')
  var HINT = document.getElementById('orch-sess-hint')
  if (!SEL) return

  // ★ 2026-11-29 加（SOL 建议的折中方案）：
  //   记住上次选的会话 —— 减少重复操作。
  //
  //   ★ 但它**不是**「跟随当前对话」：
  //     FAB 拿不到 DSH 的当前会话 id（客户端插件没这个权限，
  //     dsh-memento 的 client.js 也一样拿不到）。
  //     所以这是**手动筛选**，不是自动跟随。
  //     提示文案必须让用户看清这一点。
  var LAST_KEY = 'dsh.orch.session.v1'

  function curFromUrl() {
    try {
      var q = new URLSearchParams(location.search)
      var v = q.get('session')
      if (v) return v
    } catch (e) { /* ignore */ }
    // URL 里没有 → 用上次记的
    try {
      return window.localStorage.getItem(LAST_KEY) || ''
    } catch (e) { return '' }
  }

  function remember(sess) {
    try {
      if (sess) window.localStorage.setItem(LAST_KEY, sess)
      else window.localStorage.removeItem(LAST_KEY)
    } catch (e) { /* localStorage 不可用就算了 */ }
  }

  function apply(sess) {
    remember(sess)
    try {
      var u = new URL(location.href)
      if (sess) u.searchParams.set('session', sess)
      else u.searchParams.delete('session')
      // 用 replaceState 避免刷新整个页面（保留滚动位置）
      history.replaceState(null, '', u.toString())
      location.reload()
    } catch (e) {
      location.href = sess ? ('?session=' + encodeURIComponent(sess)) : '?'
    }
  }

  SEL.addEventListener('change', function () { apply(SEL.value) })

  // 拉一次汇总填充下拉
  // ★ 2026-11-29 修：token 是**裸字符串**（含 - 号），
  //   原来写 typeof __ORCH_TOKEN__ → 替换后变成 typeof JYV-FBMgH... → 语法错。
  var tok = '__ORCH_TOKEN__'
  fetch('/api/status', { headers: { 'X-Orch-Token': tok }, cache: 'no-store' })
    .then(function (r) { return r.json() })
    .then(function (d) {
      var list = d._sessions || []
      var cur = curFromUrl()
      list.forEach(function (s) {
        var o = document.createElement('option')
        o.value = s.session_id === '(未记会话)' ? '' : s.session_id
        var short = s.session_id === '(未记会话)' ? s.session_id
                  : s.session_id.replace(/^session-/, '').slice(0, 12)
        o.textContent = short + '  (' + s.count + ')'
        if (o.value === cur) o.selected = true
        SEL.appendChild(o)
      })
      if (HINT) {
        // ★ 文案必须诚实：这是手动筛选，不是跟随对话
        HINT.textContent = cur
          ? '（手动筛选，不随对话切换）'
          : '（全部 ' + list.length + ' 个会话混在一起）'
        HINT.title = 'FAB 拿不到 DSH 的当前会话 id，' +
                     '所以只能手动选。选过之后会记住。'
      }
    })
    .catch(function () {
      if (HINT) HINT.textContent = '（取不到会话列表）'
    })
})()
</script>
<div id="panel-ver" style="position:fixed;right:8px;bottom:4px;font:10px/1.2 monospace;color:#3a3355;z-index:999999;pointer-events:none">v2026-11-29-1205</div>
<div class="wrap">
  <h1><span id="livedot" class="dot live"></span>编排面板<span style="font-size:11px;color:#3a4152;font-weight:400;margin-left:10px" title="页面版本标记 —— 看不到「停止」按钮时，对比这个号就知道是不是浏览器缓存了旧页面">v2026-11-29-0100（停止+超时提示版）</span></h1>

    <!-- ★ 2026-11-28 加（的需求）：
         「要把我们的用户面板这里的作用也标出来。就比如说我们用户面板
           可以让用户给模型换位置，他们的工位。也可以切换一些模式。」

         用「工位」这个词 —— 比「岗位槽位」直观。
         放在最顶上，让人一眼知道这个面板能干嘛，
         而不是自己点开四个页签慢慢摸索。 -->
    <div class="card" style="padding:12px 16px;margin:10px 0 14px;
         background:rgba(167,139,250,.06);
         border-color:rgba(167,139,250,.22)">
      <div style="font-size:12px;color:#c4b5fd;margin-bottom:6px">
        这个面板能干什么
      </div>
      <div style="font-size:12px;color:#8b93a5;line-height:1.9">
        · <b style="color:#e6e9ef">给模型换工位</b> ——
          「岗位」页里，每个活（评审员 / 分诊 / …）坐着哪个模型，
          点下拉就能换。选项来自你自己登记过的那批。<br>
        · <b style="color:#e6e9ef">切换模式</b> ——
          「状态」页里两个开关：<b>对话模式</b>（每轮新开 / 连贯记全部历史）、
          <b>自我迭代</b>（叫评审员 / 只把测试输出交给写代码的模型自己判断）。<br>
        · <b style="color:#e6e9ef">登记模型</b> ——
          「模型」页里加一个模型（provider / base / key），
          登记过的才会出现在换工位的下拉里。<br>
        · <b style="color:#e6e9ef">看用量</b> ——
          「用量」页里按模型 / 按小时看 token 花在哪儿了。<br>
        <span style="color:#5a6273">
          ★ 面板是可选的 —— 不想用可以整个删掉，
          命令行全都能干（见 README）。
        </span>
      </div>
    </div>
  <div class="sub">谁在干什么 · <span id="updated">—</span></div>

  <div class="tabs">
    <button class="tab on" data-tab="status"
            title="切换模式（对话模式 / 自我迭代）+ 看正在跑和最近完成的任务">状态</button>
    <button class="tab" data-tab="models"
            title="登记模型：加 provider / base / key，登记过的才能派活">模型</button>
    <button class="tab" data-tab="slots"
            title="给模型换工位：每个活（评审员 / 分诊…）坐着哪个模型">岗位</button>
    <button class="tab" data-tab="usage"
            title="看 token 花在哪儿：按模型 / 按小时 / 输入最大的几次">用量</button>
    <button class="tab" data-tab="settings"
            title="改插件设置：自启 / 默认模式 / 工具开关 / 超时 / 路径">设置</button>
    <button class="tab" data-tab="contexts"
            title="每个 agent 任务的对话历史归档：点开看、删掉、在这基础上继续做">上下文</button>
  </div>

  <div id="err"></div>
  <div id="pending-bar" style="display:none;margin:10px 0;padding:10px 14px;
       background:#1d1a2e;border:1px solid #3a3357;border-radius:9px;
       font-size:12px;color:#c4b5fd"></div>

  <!-- ===== 上下文页（2026-11-29，C 方案） ===== -->
  <div id="page-contexts" style="display:none">
    <div class="card" style="margin-top:10px">
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">
        <b style="font-size:13px">对话历史归档</b>
        <span style="color:var(--dim);font-size:11px">
          每个 agent 任务的完整对话存在 ~/.dsh/orch-contexts/
        </span>
        <span style="flex:1"></span>
        <button class="btn" onclick="ctxLoad()">刷新</button>
      </div>
      <!-- ★ 2026-11-29（用户的要求）：编号要标清楚，而且能直接拿来用 -->
      <div style="display:flex;gap:8px;align-items:center;margin-bottom:8px;flex-wrap:wrap">
        <input id="ctx-search" type="text" placeholder="搜编号 / 模型 / 任务关键词（编号可以只打前几位）"
          oninput="ctxRenderList()"
          style="flex:1;min-width:220px;font-size:12px;padding:6px 8px;background:#0d0a14;color:#d7d3e8;border:1px solid #2a2440;border-radius:6px">
        <span id="ctx-count" style="font-size:11px;color:var(--dim)"></span>
      </div>
      <div style="font-size:11px;color:var(--dim);margin-bottom:8px;line-height:1.7">
        💡 <b>编号就是任务身份证</b>，三种用法：
        ① 点编号复制；
        ② 直接跟我说「<i>用 6ddf85e8 接着做…</i>」；
        ③ 命令行 <code>python orch_contexts.py show &lt;编号&gt;</code>
      </div>
      <div id="ctx-list" style="font-size:12px">加载中…</div>
    </div>
    <div class="card" id="ctx-viewer" style="display:none;margin-top:10px">
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">
        <b style="font-size:13px" id="ctx-title">—</b>
        <span style="flex:1"></span>
        <button class="btn" onclick="ctxContinue(this)"
                style="background:#1e3a2e;border-color:#2f6b4f">
          在这基础上继续做（派 agent）</button>
        <button class="btn" onclick="ctxAskMain()"
                style="background:#2a2140;border-color:#4c3f7a">
          问主模型（生成可粘贴的话）</button>
        <button class="btn" onclick="ctxSelfCheck()"
                style="background:#3a2a1e;border-color:#7a5a3f">
          自检</button>
        <button class="btn" onclick="ctxClose()">关闭</button>
        <button class="btn" id="ctx-more" style="display:none"
                onclick="ctxLoadMore()">载入更多</button>
      </div>
      <div id="ctx-meta" style="font-size:11px;color:var(--dim);
           margin-bottom:10px"></div>
      <div id="ctx-msgs" style="font-size:12px;max-height:60vh;overflow:auto;">
           background:#0f1017;border:1px solid var(--line);border-radius:8px;
           padding:10px"></div>
      <div id="ctx-chat" style="margin-top:14px;border-top:1px solid var(--line);padding-top:12px">
        <div style="font-size:12px;color:var(--dim);margin-bottom:8px">
          跟这个任务的模型聊两句（<b>只读回顾</b>：不读文件、不写文件、不跑命令）
        </div>
        <div id="ctx-chat-log" style="font-size:12px;max-height:32vh;overflow:auto;
             background:#0b0c12;border:1px solid var(--line);border-radius:8px;
             padding:10px;margin-bottom:8px;display:none"></div>
        <div style="display:flex;gap:8px">
          <input id="ctx-chat-in" placeholder="问它点什么…（回车发送）"
                 style="flex:1;background:#0f1017;border:1px solid var(--line);
                        border-radius:8px;padding:10px;color:inherit;font-size:12px"
                 onkeydown="if(event.key==='Enter')ctxChatSend()">
          <button class="btn" onclick="ctxChatSend(this)">发送</button>
        </div>
        <div id="ctx-chat-hint" style="font-size:11px;color:var(--dim);margin-top:6px"></div>
      </div>
      <div id="ctx-prompt-box" style="display:none;margin-top:12px;border-top:1px solid #2a2440;padding-top:10px">
        <div style="font-size:12px;color:#a78bfa;margin-bottom:6px">生成的「带历史的新要求」—— 复制下面这段，粘到主对话里发出去</div>
        <div id="ctx-prompt-info" style="font-size:11px;color:var(--dim);margin-bottom:6px"></div>
      <div id="ctx-prompt-link" style="display:none;margin-bottom:8px;padding:8px;background:#14101f;border:1px solid #2f6b4f;border-radius:6px;font-size:12px">
        <div style="color:#9fe8b8;margin-bottom:6px">✅ 已生成 —— 打开这个链接就能复制（不用碰剪贴板）</div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <a id="ctx-prompt-url" href="#" target="_blank" style="color:#7aa8f0;word-break:break-all;flex:1">—</a>
          <button class="btn" onclick="openPromptLink()" style="background:#1e3a2e;border-color:#2f6b4f">打开</button>
          <button class="btn" onclick="copyPromptLink()">复制链接</button>
        </div>
      </div>
        <textarea id="ctx-prompt-text" readonly
          style="width:100%;height:220px;font:12px/1.5 Consolas,monospace;background:#0d0a14;color:#d7d3e8;border:1px solid #2a2440;border-radius:6px;padding:8px;resize:vertical"></textarea>
        <div style="margin-top:6px">
          <button class="btn" onclick="var t=document.getElementById(&quot;ctx-prompt-text&quot;);t.focus();t.select();try{document.execCommand(&quot;copy&quot;)}catch(e){}">全选并复制</button>
          <button class="btn" onclick="document.getElementById(&quot;ctx-prompt-box&quot;).style.display=&quot;none&quot;">收起</button>
        </div>
      </div>
    </div>
  </div>

  <!-- ===== 状态页 ===== -->
  <div id="page-status">

    <!-- ★ 2026-11-29（的要求）：
         「状态栏就只留正在跑什么，跑完了什么还有停止功能。」
         对话模式 / 自我迭代这些**配置**全挪到「设置」页了 ——
         状态页只负责**看**和**停**，不负责改配置。
         同一个值只留一处 UI，从根上消除「两处不同步」的可能。 -->
    <div class="card" style="padding:10px 16px;margin:12px 0;
         background:#151821;border:1px solid #232833">
      <span style="font-size:11px;color:#5a6273">
        对话模式、自我迭代这些设置在
        <a href="#" onclick="document.querySelector('.tab[data-tab="settings"]').click();return false"
           style="color:#7c5cff">设置页</a>。
        这一页只管看（在跑什么 / 跑完什么）和停。
      </span>
    </div>

    <h2>正在跑 <span id="nrun" style="color:var(--run)"></span></h2>
    <div id="running"></div>
    <h2>最近完成 <span id="nfin" style="color:var(--dim)"></span></h2>
    <div id="finished"></div>

    <!-- ★ 2026-11-29：异步派出的任务单独一块（的要求）
         它们意味着「主对话没在等它」，和「正在跑」语义不同。
         没有异步任务时整块隐藏。 -->
    <div id="async-running" style="display:none">
      <h2 style="color:#60a5fa">异步派出的 <span id="nasync"
          style="color:#60a5fa"></span>
        <span style="font-size:12px;color:#5a6273;font-weight:400">
          主对话没在等它们 —— 完成后看 conclusion</span></h2>
      <div id="async-list"></div>
    </div>
  </div>

  <!-- ===== 模型页 ===== -->
  <div id="page-models" style="display:none">
    <h2>添加一个模型</h2>
    <div class="card" style="padding:16px 18px">
      <div class="form">
        <label>provider 名<span class="hint">小写字母开头，调用时作为 --provider。比如 myapi</span>
          <input id="f-provider" placeholder="myapi" autocomplete="off"></label>
        <label>显示名<span class="hint">你自己看得懂就行</span>
          <input id="f-name" placeholder="我的 API" autocomplete="off"></label>
        <label>baseURL<span class="hint">OpenAI 兼容的地址，通常以 /v1 结尾</span>
          <input id="f-base" placeholder="https://api.example.com/v1" autocomplete="off"></label>
        <label>模型 ID<span class="hint">调 API 时 model 字段的值</span>
          <input id="f-model" placeholder="gpt-4o-mini" autocomplete="off"></label>
        <label>模型显示名<span class="hint">可以留空，默认用模型 ID</span>
          <input id="f-modelname" placeholder="（可留空）" autocomplete="off"></label>
        <label>API Key<span class="hint">存进凭据库，不会明文留在任何 json 里</span>
          <input id="f-key" type="password" placeholder="sk-..." autocomplete="off"></label>
        <label>上下文窗口<span class="hint">可选，数字</span>
          <input id="f-ctx" placeholder="200000" autocomplete="off"></label>
      </div>
      <div style="margin-top:12px">
        <label style="display:flex;flex-direction:column;gap:4px;font-size:12px;color:#b6bdcb">
          用途：拿它干什么<span class="hint">这个模型你打算用来做什么？写给自己看的</span>
          <input id="f-usefor" placeholder="比如：批量整理文档、长文摘要、便宜的初筛" autocomplete="off">
        </label>
      </div>
      <div class="form" style="margin-top:12px">
        <label>擅长<span class="hint">你的判断，可以留空 —— 插件不预设任何模型强弱</span>
          <input id="f-strengths" placeholder="批量处理, 输出格式干净, 便宜" autocomplete="off"></label>
        <label>不适合 / 已知毛病<span class="hint">用几次再回来补；也可以跑 orch_probe 看实测结果</span>
          <input id="f-weaknesses" placeholder="会扇思考, 长篇会跑题" autocomplete="off"></label>
      </div>
      <div style="margin-top:14px;display:flex;gap:10px;align-items:center">
        <button class="btn primary" id="btn-add">添加并自动评估</button>
        <span id="add-msg" style="font-size:12px;color:var(--dim);line-height:1.6"></span>
      </div>
      <div id="auto-comment" style="display:none;margin-top:12px;padding:10px 12px;
           background:#151a24;border-left:2px solid #5b4b9e;border-radius:0 6px 6px 0;
           font-size:12px;color:#c3c9d6;line-height:1.65"></div>
    </div>

    <h2>自定义模型 <span id="ncustom" style="color:var(--accent)"></span></h2>
    <div id="custom-list"></div>

    <h2>内置模型 <span id="nknown" style="color:var(--accent)"></span>
      <span style="font-size:11px;color:#5a6273;font-weight:400">
        · 这些是 llm_chat 内置的 provider 下、已经用过的模型，可以补说明
      </span></h2>
    <div id="known-list"></div>
    <div class="card" style="padding:12px 16px;margin-top:8px">
      <div style="font-size:12px;color:#8b93a5;margin-bottom:8px">
        给内置 provider 下的模型补一条说明（不改连接信息）：
      </div>
      <div class="form">
        <label>provider<span class="hint">如 provider / provider / glm</span>
          <input id="n-provider" placeholder="provider" autocomplete="off"></label>
        <label>模型 ID<span class="hint">如 your-model</span>
          <input id="n-model" placeholder="your-model" autocomplete="off"></label>
        <label>显示名<span class="hint">可选</span>
          <input id="n-name" placeholder="GPT-6.1 Sol" autocomplete="off"></label>
        <label>用途<span class="hint">拿它干什么</span>
          <input id="n-usefor" placeholder="实干：写代码" autocomplete="off"></label>
        <label>擅长<span class="hint">你的判断（插件不预设）</span>
          <input id="n-strengths" placeholder="写代码稳, token 省" autocomplete="off"></label>
        <label>不适合／毛病<span class="hint">你的判断</span>
          <input id="n-weaknesses" placeholder="响应慢" autocomplete="off"></label>
      </div>
      <div style="margin-top:12px;display:flex;gap:10px;align-items:center">
        <button class="btn" id="btn-note">登记说明</button>
        <span id="note-msg" style="font-size:12px;color:var(--dim)"></span>
      </div>
    </div>

    <h2>全部 provider <span id="nbuiltin" style="color:var(--dim)"></span></h2>
    <div id="builtin-list"></div>
  </div>

  <!-- ===== 岗位页 ===== -->
  <div id="page-slots" style="display:none">
    <h2>工位 <span style="font-size:12px;color:#5a6273;font-weight:400">
    每个活坐哪个模型 —— 点下拉换人</span></h2>
  <!-- ★ 2026-11-28 加（用户：「正在跑的时候能不能换」）：
       这是最容易误会的地方，所以写在最前面：
       换「评审员/门禁」立刻生效（每次评审都重读配置），
       但换「干活的模型」不影响已经在跑的那个任务
       —— 它的模型是启动时 --model 定死的。 -->
  <div class="card" style="padding:10px 16px;margin:8px 0 14px;
       background:rgba(240,180,41,.06);border-color:rgba(240,180,41,.22)">
    <div style="font-size:12px;color:#f0b429;margin-bottom:4px">
      改了什么时候生效？
    </div>
    <div style="font-size:12px;color:#8b93a5;line-height:1.8">
      · <b style="color:#e6e9ef">评审员 / 门禁</b> ——
        <b style="color:#4ade80">立刻生效</b>（下一次评审就用新模型，
        因为每次评审都会重新读配置）。<br>
      · <b style="color:#e6e9ef">干活的模型</b> ——
        <b style="color:#f87171">不影响已经在跑的那个任务</b>
        （它的模型在启动时就定死了；下一次派活才用新的）。<br>
      · 想中途换干活的模型：先点「停止」，再重新派一次。
    </div>
    <div id="slots-running" style="font-size:12px;color:#f87171;
         margin-top:6px;display:none"></div>
  </div>
    <div class="sub" style="margin-bottom:12px">
      岗位是固定的，坐这个岗位的人可以随时换。换完立刻生效，不用重启。
    </div>
    <!-- 全局唯一的模型下拉选项（2026-11-28）：
         原来它被放进了每个 slot 的模板里 → 有 N 个槽位就生成 N 个
         同 id="model-options" 的 datalist。HTML 不允许重复 ID，
         浏览器只认第一个 —— 表现就是「下拉里只有一个选项」。 -->
      <div id="slots-list"></div>
  </div>

  <!-- ===== 用量页 ===== -->
  <div id="page-settings" style="display:none">
    <h2>设置 <span style="font-size:12px;color:#5a6273;font-weight:400">
      改完立刻生效（标「要重启」的除外）</span></h2>
    <div id="settings-body">
      <div class="empty">加载中…</div>
    </div>
  </div>

  <div id="page-usage" style="display:none">
    <h2>用量 <span id="usage-day" style="color:var(--dim);font-size:13px"></span></h2>
    <div class="sub" style="margin-bottom:12px">
      数据来自 ~/.dsh/llm-usage.log（llm_chat 每次调用自动记一行）
      · <span id="usage-usdnote" style="color:#f0b429"></span>
    </div>
    <div id="usage-summary" class="card" style="padding:14px 18px;margin-bottom:14px"></div>

    <h2>按模型</h2>
    <div id="usage-models"></div>

    <h2>按小时</h2>
    <div id="usage-hours"></div>

    <h2>输入最大的几次</h2>
    <div id="usage-top"></div>
  </div>

  <div class="foot">数据来自 ~/.dsh/orch-status.json / orch-models.json / orch-slots.json / llm-usage.log</div>
</div>
<script>

// ★ 2026-11-29 加（用户：「闲的没事可能会把一个按钮连着点好几次」）
//
// 通用防连点：点下去立刻 disable，1.5 秒后恢复。
//
// ★ 为什么用「时间窗」而不是「等请求返回」：
//   · 请求返回太快（缓存）时时间窗仍能防住
//   · 请求卡住时也不至于永远 disable
//   · 1.5 秒足够挡住「手抖连点」
//
// ★ 只给「连点会出事」的按钮用：
//   派活（ctxContinue）/ 删除（ctxDel）/ 加模型 / 探测 / 测试
//   刷新、看、关闭、复制这些**不加** —— 它们连点无害，加了反而烦
function guard(btn, ms) {
  if (!btn || btn.disabled) return false;
  ms = ms || 1500;
  var old = btn.innerHTML;
  btn.disabled = true;
  btn.style.opacity = '0.5';
  btn.style.cursor = 'wait';
  setTimeout(function() {
    btn.disabled = false;
    btn.style.opacity = '';
    btn.style.cursor = '';
    // 如果原来有文字变化（比如「派活中…」），恢复它
    if (btn.dataset.guardText) {
      btn.innerHTML = btn.dataset.guardText;
      delete btn.dataset.guardText;
    } else if (old) {
      btn.innerHTML = old;
    }
  }, ms);
  return true;
}

// 便捷：把「派活中…」这类临时文案设进去
function guardWithText(btn, text, ms) {
  if (!guard(btn, ms)) return false;
  if (text) {
    btn.dataset.guardText = btn.innerHTML;
    btn.innerHTML = text;
  }
  return true;
}
// ★ 2026-11-29：页内输入框，**替代 window.prompt()**
//
//   为什么（SOL 的判断，我实测吻合）：
//     Electron 标准实现里 window.prompt() **抛异常**：
//       Error: prompt() is and will not be supported.
//     而 alert() / confirm() 有支持路径 ——
//     所以「自检按钮能弹 alert」不能证明 prompt 能用。
//
//   症状完全吻合：异常在 try 之前抛出 → async 函数返回 rejected Promise →
//     onclick 不处理 → 用户看到「完全没有反应」。
//
//   ★ 用 <dialog> 而不是自己画浮层：自带模态、焦点限制、Escape 取消。
//     它是**页面元素**，不是被禁的那个 window.prompt()。
//
//   ★ 无条件替换，不探测：typeof prompt === 'function' 检测不出「调用即抛」，
//     而 null 是合法的「取消」结果，不能据此弹备用框（用户按取消不该被再问一次）。
//
//   ★ 返回 null 表示取消（和原生 prompt 语义一致，调用处不用改判断逻辑）。
let _askTextBusy = false;

function askText(title, defaultValue) {
  const dlg = document.getElementById('ask-text-dialog');
  const input = document.getElementById('ask-text-input');
  const label = document.getElementById('ask-text-title');
  if (!dlg || !input || !label) {
    // 连 dialog 都没有 —— 抛出去让调用方的 catch 接住，不要静默
    return Promise.reject(new Error('页面上找不到 ask-text-dialog'));
  }
  if (_askTextBusy) return Promise.resolve(null);   // 重复点击不覆盖

  return new Promise(function (resolve, reject) {
    _askTextBusy = true;
    label.textContent = title;
    input.value = (defaultValue == null) ? '' : String(defaultValue);
    dlg.returnValue = 'cancel';

    function onClose() {
      _askTextBusy = false;
      resolve(dlg.returnValue === 'ok' ? input.value : null);
    }
    dlg.addEventListener('close', onClose, { once: true });

    try {
      dlg.showModal();
      input.focus();
      input.select();
    } catch (e) {
      dlg.removeEventListener('close', onClose);
      _askTextBusy = false;
      reject(e);
    }
  });
}


// 所有 /api/ 请求自动带 token（token 由服务端嵌在这个页面里）
const PANEL_TOKEN = '__ORCH_TOKEN__';
const _origFetch = window.fetch;
window.fetch = function (url, opts) {
  opts = opts || {};
  if (String(url).indexOf('/api/') >= 0) {
    opts.headers = Object.assign({}, opts.headers || {},
                                 {'X-Orch-Token': PANEL_TOKEN});
  }
  return _origFetch(url, opts);
};
const STATUS_TEXT = {
  running:'运行中', pass:'通过', fail:'失败', unverified:'未验证',
  error:'出错', stale:'卡住',
  cancelling: '正在停',
  cancelled: '已停止',
};
const STATUS_CLASS = {
  running:'run', pass:'ok', fail:'bad', unverified:'warn',
  error:'bad', stale:''
};
function esc(s){
  return String(s==null?'':s).replace(/[&<>"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
}
function fmtTok(n){
  if(!n) return '0';
  if(n>=1000000) return (n/1000000).toFixed(1)+'M';
  if(n>=1000) return (n/1000).toFixed(1)+'k';
  return String(n);
}
function card(t, isRunning){
  const st = t.status || (isRunning?'running':'?');
  const cls = isRunning?'running':st;
  const badge = `<span class="tag ${STATUS_CLASS[st]||''}">${STATUS_TEXT[st]||st}</span>`;
  const kind = `<span class="tag kind">${esc(t.kind||'')}</span>`
    // ★ 2026-11-29：显示本次是 sync 还是 async
    //   （async 的任务派完就返回了，主对话不等它 —— 必须让人一眼看出来）
    + (t.mode === 'async'
        ? '<span class="tag" style="background:rgba(96,165,250,.15);'
          + 'color:#60a5fa">async</span>'
        : '');
  const prog = t.progress||{};
  const tok = t.tokens||{};
  let meta = [];
  if(isRunning && prog.round) meta.push('第 '+prog.round+' 轮');
  if(isRunning && prog.verify) meta.push('验收 '+(prog.verify==='pending'?'待跑':prog.verify));
  if(t.seconds!=null) meta.push(t.seconds+' 秒');
  if(tok.in||tok.out) meta.push('token '+fmtTok(tok.in)+' / '+fmtTok(tok.out));
  if(t.workdir) meta.push(esc(t.workdir.length>44?t.workdir.slice(0,42)+'…':t.workdir));
  const notes = (t.notes||[]).slice(-4).map(n=>
    `<div><span class="t">${esc((n.at||'').slice(11))}</span>${esc(n.text)}</div>`).join('');
  return `<div class="card ${cls}">
    <div class="row"><span class="model">${esc(t.model||'?')}</span>${badge}${kind}
      <span class="tag">${esc(t.provider||'')}</span></div>
    <div class="task">${esc(t.task||'（无描述）')}</div>
    ${meta.length?`<div class="meta">${meta.map(m=>'<span>'+m+'</span>').join('')}</div>`:''}
    ${isRunning?'<div class="bar"><i></i></div>':''}
    ${isRunning ? (t.cancel_requested
        ? `<div class="meta" style="margin-top:8px">
             <span style="color:#f0b429">⏹ 已请求停止，等它跑完当前这一步…</span>
             <span style="color:#5a6273">${cancelWaitHint(t)}</span>
           </div>`
        : `<div class="meta" style="margin-top:8px">
             <button class="btn small" data-cancel-id="${esc(t.id||'')}"
                     style="font-size:11px;padding:3px 10px">停止</button>
           </div>`) : ''}
    ${notes?`<div class="notes">${notes}</div>`:''}
  </div>`;
}
async function tick(){
  try{
    const r = await fetch('/api/status?t='+Date.now());
    if(!r.ok) throw new Error('HTTP '+r.status);
    const d = await r.json();
    document.getElementById('err').innerHTML = d.error?
      `<div class="err">状态文件读不了：${esc(d.error)}</div>`:'';
    document.getElementById('updated').textContent = (d.updated||'—').replace('T',' ');
    const tasks = d.tasks||{};
    const list = Object.values(tasks);
    // ★ 2026-11-29（的要求 + SOL 步骤 5）：
    //   异步任务**不该混在「正在跑」里** —— 因为它们意味着
    //   「主对话没在等它」，语义完全不同。
    //   分开显示：sync 的进「正在跑」，async 的进「异步派出的」。
    const syncList = list.filter(t => (t.mode||'sync') !== 'async');
    const asyncList = list.filter(t => (t.mode||'sync') === 'async');
    document.getElementById('nrun').textContent =
      syncList.length?`(${syncList.length})`:'';
    document.getElementById('running').innerHTML = syncList.length
      ? syncList.map(t=>card(t,true)).join('')
      : '<div class="empty">现在没有在跑的任务</div>';

    // 异步区：没有异步任务就整块隐藏
    const abox = document.getElementById('async-running');
    if (abox) {
      if (asyncList.length) {
        abox.style.display = '';
        document.getElementById('nasync').textContent = `(${asyncList.length})`;
        document.getElementById('async-list').innerHTML =
          asyncList.map(t=>card(t,true)).join('');
      } else {
        abox.style.display = 'none';
      }
    }
    const fin = (d.finished_recent||[]).slice(0,12);
    document.getElementById('nfin').textContent = fin.length?`(${fin.length})`:'';
    document.getElementById('finished').innerHTML = fin.length
      ? fin.map(t=>card(t,false)).join('')
      : '<div class="empty">还没有完成的任务</div>';
    const dot = document.getElementById('livedot');
    dot.className = 'dot '+(d.updated?'live':'dead');
  }catch(e){
    document.getElementById('livedot').className='dot dead';
    document.getElementById('err').innerHTML =
      `<div class="err">连不上面板服务：${esc(e.message)}</div>`;
  }
}
// ===== tab 切换 =====
let curTab = 'status';
document.querySelectorAll('.tab').forEach(btn => {
  btn.addEventListener('click', () => {
    const t = btn.getAttribute('data-tab');
    curTab = t;
    document.querySelectorAll('.tab').forEach(b =>
      b.classList.toggle('on', b.getAttribute('data-tab') === t));
    document.getElementById('page-status').style.display = t === 'status' ? '' : 'none';
    document.getElementById('page-models').style.display = t === 'models' ? '' : 'none';
    document.getElementById('page-slots').style.display = t === 'slots' ? '' : 'none';
    document.getElementById('page-usage').style.display = t === 'usage' ? '' : 'none';
    document.getElementById('page-settings').style.display = t === 'settings' ? '' : 'none';
    // ★ 2026-11-29 补：加页签时漏了这一行 —— 切到「上下文」时
    //   其他页面全隐藏、而 page-contexts 一直是 display:none → 一片空白。
    document.getElementById('page-contexts').style.display = t === 'contexts' ? '' : 'none';
    if (t === 'models') loadModels();
    if (t === 'slots') loadSlots();
    if (t === 'usage') loadUsage();
    if (t === 'settings') loadSettings();
  });
});

// ===== 对话模式开关 =====
const MODE_DESC = {
  continue: '连贯（默认）：同一件工作内部累积历史 —— 它记得自己上一轮做了什么。'
          + '做完这件工作会自动开新会话，下一件工作是干净的。'
          + '代价：任务内越跑越贵（每轮重发前面全部内容）。',
  fresh: '每轮新开：同一件工作内部也每轮清空，只带「任务 + 目录状态 + 进度条」。'
       + '模型知道做过什么（进度条），但不重发全文。'
       + '只在完全无状态的活上建议用。',
};

// ★ 2026-11-29（的要求）：
//   这里原本有 loadMode / renderMode / loadSelf / paintSelf
//   和「对话模式」「自我迭代」两套按钮的事件绑定 —— 全删了。
//
//   为什么：那些是**配置**，应该在「设置」页改。
//   同一个配置项在两处各有一套 UI，就是「改这边那边不动」的根源
//   （2026-11-29 报的 bug 正是这个）。
//
//   设置页读的是 defaults.contextMode / defaults.reviewSelf，
//   走 /api/config/set，有白名单和类型校验。
//   后端那两个旧端点（/api/context-mode、/api/review-self）留着，
//   不影响任何东西（只是前端不再调它们）。

// ===== 用量 =====
function fmtTok(n) {
  const x = Number(n) || 0;
  if (x >= 1e9) return (x / 1e9).toFixed(2) + 'G';
  if (x >= 1e6) return (x / 1e6).toFixed(1) + 'M';
  if (x >= 1e3) return (x / 1e3).toFixed(1) + 'K';
  return String(x);
}

// ===== 停止任务（2026-11-28 加，用户：「能停」那条）=====
//
// ★ 两个「不是」：
//   · 不是「立刻停」—— agent 要跑完当前这一步（可能是一次 LLM 调用）
//     才会在下一轮开头检查到取消标记。
//   · 点了之后**不能**把任务显示成「已完成」——「请求了」不等于「停了」。
//     这里只把它标成「已请求停止」，真正的状态等 agent 收尾后由
//     orch_deliver 写进 orch-status.json。
//
// ★ 为什么用事件委托而不是 onclick：
//   卡片是每次 tick 重建的，onclick 内联不好维护；
//   而且内联 onclick 在某些 CSP 下会被拦。
async function cancelTask(tid, btn) {
  if (!tid) return;
  if (btn) { btn.disabled = true; btn.textContent = '请求中…'; }
  try {
    const r = await fetch('/api/status/cancel', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: tid}),
    });
    const d = await r.json();
    if (d.ok) {
      if (btn) {
        btn.textContent = '已请求停止';
        btn.style.color = '#f0b429';
      }
    } else {
      if (btn) {
        btn.disabled = false;
        btn.textContent = '停止';
        btn.title = d.msg || '失败';
      }
      alert('停止请求失败：' + (d.msg || ('HTTP ' + r.status)));
    }
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = '停止'; }
    alert('请求失败：' + e.message);
  }
}

// 事件委托：点任何 [data-cancel-id] 都走 cancelTask
document.addEventListener('click', (ev) => {
  const b = ev.target.closest ? ev.target.closest('[data-cancel-id]') : null;
  if (b) {
    ev.preventDefault();
    cancelTask(b.getAttribute('data-cancel-id'), b);
  }
});

// ===== 设置页（2026-11-28 加，用户：「专门加一个设置页」）=====
//
// 设计：
//   · 每一项都由 SETTINGS 这个数组驱动（加一项只改数组，不改渲染逻辑）
//   · 保存走 POST /api/config/set（后端有白名单 + 类型校验）
//   · 「要不要重启」由后端返回，这里照实提示 —— 不让用户以为改了就生效
const SETTINGS = [
  { group: '面板', path: 'panel.autoStart', kind: 'bool',
    label: '跟着 DSH 自启',
    help: '关掉之后，DSH 启动时不会自动拉起面板（要手动跑 python python/orch_panel.py）' },
  { group: '默认行为', path: 'defaults.contextMode', kind: 'enum',
    options: [['continue', '连贯（记全部历史）—— 写代码/迭代用'],
              ['fresh', '每轮新开（省 token）—— 办事用']],
    label: '对话模式', help: 'fresh 会忘掉上一轮读过的内容，写代码任务别用；轮数上限也会跟着变小（8 轮）' },
  { group: '默认行为', path: 'defaults.reviewSelf', kind: 'bool',
    label: '自我迭代（默认关）',
    help: '开 = 不叫评审员，只把测试输出交给写代码的模型自己判断。测试输出要写得很清楚才有意义' },
  { group: '默认行为', path: 'defaults.allowAsync', kind: 'bool',
    label: '允许异步派活（默认关）',
    help: '开 = 可以用 mode:async（派完立刻返回 job_id，任务在后台跑）。关着更安全：异步意味着主对话不等任务，而「派出去的活和这轮对话共同存亡」是这个插件的设计原则。想给长任务用异步时才打开' },
  { group: '工具开关', path: 'tools.enabled', kind: 'tools', restart: true,
    label: '注册哪些工具',
    help: '默认只开 3 个（deliver / agent / vision）。开关改了要重启 DSH 才生效' },
  { group: '超时（秒）', path: 'timeouts.gate', kind: 'int', label: '评审 gate' },
  { group: '超时（秒）', path: 'timeouts.gate_cheap', kind: 'int', label: '便宜评审' },
  { group: '超时（秒）', path: 'timeouts.probe', kind: 'int', label: '探测模型' },
  { group: '超时（秒）', path: 'timeouts.dispatch', kind: 'int', label: '单次派活' },
  { group: '超时（秒）', path: 'timeouts.panel_api', kind: 'int', label: '面板 API' },
  { group: '路径', path: 'paths.python', kind: 'str', restart: true,
    label: 'Python 解释器',
    help: '插件调所有 py 脚本都用它。改了要重启 DSH' },
  { group: '路径', path: 'paths.orchestrator', kind: 'str-or-null', restart: true,
    label: 'orchestrator 目录', help: '留空 = 用插件自带的 python/ 目录。填了就指向别处（老配置可能指向旧目录）' },
  { group: '路径', path: 'paths.gatekeeper_prompt', kind: 'str', restart: true,
    label: '评审员提示词文件' },
];

const ALL_TOOLS = ['dispatch','review','agent','many','models','gate',
                   'deliver','check','pipeline','route','vision'];

async function loadSettings() {
  const box = document.getElementById('settings-body');
  if (!box) return;
  let cfg = {};
  try {
    const r = await fetch('/api/config');
    const j = await r.json();
    cfg = (j && j.config) || {};
  } catch (e) {
    box.innerHTML = '<div class="err">读配置失败：' + esc(e.message) + '</div>';
    return;
  }

  const get = (path) => {
    let cur = cfg;
    for (const p of path.split('.')) {
      if (cur == null) return undefined;
      cur = cur[p];
    }
    return cur;
  };

  // 按 group 分组
  const groups = {};
  for (const s of SETTINGS) {
    (groups[s.group] = groups[s.group] || []).push(s);
  }

  let html = '';
  for (const [gname, items] of Object.entries(groups)) {
    html += `<div class="card" style="padding:14px 18px;margin-bottom:12px">
      <div style="font-size:12px;color:#c4b5fd;margin-bottom:10px">${esc(gname)}</div>`;
    for (const s of items) {
      const v = get(s.path);
      html += `<div style="display:flex;align-items:center;gap:10px;
                        flex-wrap:wrap;margin-bottom:10px">
        <span style="min-width:150px;font-size:12px;color:#b6bdcb">${esc(s.label)}</span>`;
      if (s.kind === 'bool') {
        html += `<select data-cfg="${esc(s.path)}" data-kind="bool"
                  style="background:#12151c;border:1px solid #2a2f3a;
                         border-radius:6px;padding:5px 10px;color:#e6e9ef;font:12px system-ui">
            <option value="true"${v === true ? ' selected' : ''}>开</option>
            <option value="false"${v === false || v == null ? ' selected' : ''}>关</option>
          </select>`;
      } else if (s.kind === 'enum') {
        html += `<select data-cfg="${esc(s.path)}" data-kind="enum"
                  style="background:#12151c;border:1px solid #2a2f3a;
                         border-radius:6px;padding:5px 10px;color:#e6e9ef;
                         font:12px system-ui;min-width:280px">`;
        for (const [val, text] of s.options) {
          html += `<option value="${esc(val)}"${v === val ? ' selected' : ''}>${esc(text)}</option>`;
        }
        html += `</select>`;
      } else if (s.kind === 'tools') {
        const on = Array.isArray(v) ? v : ['deliver','agent','vision'];
        html += `<div style="display:flex;flex-wrap:wrap;gap:10px">`;
        for (const t of ALL_TOOLS) {
          html += `<label style="font-size:12px;color:#8b93a5;display:flex;
                    align-items:center;gap:4px">
            <input type="checkbox" data-tool="${esc(t)}"${on.includes(t) ? ' checked' : ''}>${esc(t)}
          </label>`;
        }
        html += `</div>`;
      } else if (s.kind === 'int') {
        html += `<input data-cfg="${esc(s.path)}" data-kind="int"
                  value="${v == null ? '' : esc(String(v))}" type="number"
                  style="width:110px;background:#12151c;border:1px solid #2a2f3a;
                         border-radius:6px;padding:5px 10px;color:#e6e9ef;font:12px monospace">`;
      } else {
        html += `<input data-cfg="${esc(s.path)}" data-kind="${esc(s.kind)}"
                  value="${v == null ? '' : esc(String(v))}"
                  placeholder="${s.kind === 'str-or-null' ? '（留空 = 用插件自带的）' : ''}"
                  style="min-width:280px;background:#12151c;border:1px solid #2a2f3a;
                         border-radius:6px;padding:5px 10px;color:#e6e9ef;font:12px monospace">`;
      }
      html += `<button class="btn small" data-cfg-save="${esc(s.path)}">保存</button>`;
      if (s.restart) html += `<span style="font-size:11px;color:#f59e0b">要重启 DSH</span>`;
      html += `<span data-cfg-msg="${esc(s.path)}" style="font-size:11px;color:#5a6273"></span>`;
      if (s.help) {
        html += `<div style="flex-basis:100%;font-size:11px;color:#5a6273;
                  line-height:1.6;margin-left:160px">${esc(s.help)}</div>`;
      }
      html += `</div>`;
    }
    html += `</div>`;
  }
  box.innerHTML = html;

  // 保存
  box.querySelectorAll('[data-cfg-save]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const path = btn.getAttribute('data-cfg-save');
      const msg = box.querySelector(`[data-cfg-msg="${path}"]`);
      const el = box.querySelector(`[data-cfg="${path}"]`);
      const def = SETTINGS.find(s => s.path === path);
      let value;
      try {
        if (def.kind === 'tools') {
          value = Array.from(box.querySelectorAll('[data-tool]'))
            .filter(c => c.checked).map(c => c.getAttribute('data-tool'));
        } else if (def.kind === 'bool') {
          value = el.value === 'true';
        } else if (def.kind === 'int') {
          value = parseInt(el.value, 10);
        } else if (def.kind === 'str-or-null') {
          value = el.value.trim() === '' ? null : el.value.trim();
        } else {
          value = el.value;
        }
      } catch (e) {
        if (msg) msg.textContent = '取值失败：' + e.message;
        return;
      }
      btn.disabled = true;
      try {
        const r = await fetch('/api/config/set', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({path: path, value: value}),
        });
        const d = await r.json();
        if (msg) {
          msg.textContent = d.msg || (d.ok ? '已保存' : '失败');
          msg.style.color = d.ok ? '#4ade80' : '#f87171';
        }
        // ★ 2026-11-29（用户报的 bug）：
        //   「对话模式在状态面板和设置里面都有，而且这两个不同步。」
        //
        //   这里改的是 defaults.contextMode（设置页）。
        //   状态页那组「连贯 / 每轮新开」按钮读的是同一个值，
        //   但它不会自己重读 → 用户看到两处不一致，不知道信哪个。
        //
        //   修：保存成功后把状态页也重读一遍。
        //   ⚠ 只重读**同一个 path 影响到的**那部分，别整页重刷：
        //     整页重刷会让用户刚填的其它项跳回旧值（他可能还没点保存）。
        if (d.ok) {
          if (path === 'defaults.contextMode'
              && typeof loadMode === 'function') {
            // loadMode() 已删（对话模式搬到设置页）
          }
        }
      } catch (e) {
        if (msg) { msg.textContent = '请求失败：' + e.message; msg.style.color = '#f87171'; }
      } finally {
        btn.disabled = false;
      }
    });
  });
}


async function loadUsage() {
  try {
    const r = await fetch('/api/usage?t=' + Date.now());
    const d = await r.json();
    if (!d.ok) {
      document.getElementById('usage-summary').innerHTML =
        '<span style="color:#ffb3b3">' + esc(d.msg || '读不到用量') + '</span>';
      return;
    }
    renderUsage(d);
  } catch (e) {
    document.getElementById('usage-summary').innerHTML =
      '<span style="color:#ffb3b3">' + esc(e.message) + '</span>';
  }
}

function renderUsage(d) {
  const sum = d.summary || {};
  document.getElementById('usage-day').textContent = '（' + (d.day || '') + '）';
  document.getElementById('usage-usdnote').textContent = sum.usd_note || '';

  // ---- 汇总 ----
  const ioWarn = sum.in_out_ratio && sum.in_out_ratio > 50;
  document.getElementById('usage-summary').innerHTML = `
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:16px">
      <div><div style="color:#8b93a5;font-size:11px">调用次数</div>
           <div style="font-size:22px;color:#e6e9ef">${sum.calls || 0}</div></div>
      <div><div style="color:#8b93a5;font-size:11px">总 token</div>
           <div style="font-size:22px;color:#c4b5fd">${fmtTok(sum.total)}</div></div>
      <div><div style="color:#8b93a5;font-size:11px">输入 / 输出</div>
           <div style="font-size:15px;color:#b6bdcb">${fmtTok(sum.in)} / ${fmtTok(sum.out)}</div></div>
      <div><div style="color:#8b93a5;font-size:11px">输入输出比</div>
           <div style="font-size:22px;color:${ioWarn ? '#f0b429' : '#3dd68c'}">
             ${sum.in_out_ratio || '—'}${ioWarn ? ' ⚠' : ''}</div>
           ${ioWarn ? '<div style="color:#f0b429;font-size:11px">偏高：可能在重发大上下文</div>' : ''}</div>
      <div><div style="color:#8b93a5;font-size:11px">估算花费</div>
           <div style="font-size:22px;color:#e6e9ef">$${sum.est_usd || 0}</div>
           <div style="color:#5a6273;font-size:11px">估算，非账单</div></div>
    </div>`;

  // ---- 按模型 ----
  const models = d.models || [];
  const maxTok = Math.max(1, ...models.map(m => m.total));
  document.getElementById('usage-models').innerHTML = models.length
    ? '<div class="card" style="padding:12px 18px">' + models.map(m => {
        const pct = Math.max(2, Math.round(m.total / maxTok * 100));
        const bad = m.in_out_ratio && m.in_out_ratio > 50;
        return `<div style="margin:10px 0">
          <div style="display:flex;align-items:center;gap:10px;font-size:13px">
            <span style="color:#c4b5fd;min-width:190px">${esc(m.model)}</span>
            <span style="color:#8b93a5;font-size:12px">${m.calls} 次</span>
            <span style="color:#e6e9ef">${fmtTok(m.total)}</span>
            <span style="color:#5a6273;font-size:11px">in ${fmtTok(m.in)} / out ${fmtTok(m.out)}</span>
            <span style="color:${bad ? '#f0b429' : '#5a6273'};font-size:11px">IO ${m.in_out_ratio || '—'}</span>
            <span style="flex:1"></span>
            <span style="color:#8b93a5;font-size:12px">$${m.est_usd}</span>
          </div>
          <div style="height:6px;background:#1e222b;border-radius:3px;margin-top:4px;overflow:hidden">
            <div style="height:100%;width:${pct}%;background:${bad ? '#f0b429' : '#5b4b9e'};border-radius:3px"></div>
          </div>
        </div>`;
      }).join('') + '</div>'
    : '<div class="empty">今天没有调用记录</div>';

  // ---- 按小时 ----
  const hours = d.hours || [];
  const maxH = Math.max(1, ...hours.map(h => h.total));
  document.getElementById('usage-hours').innerHTML = hours.length
    ? '<div class="card" style="padding:14px 18px">' +
      '<div style="display:flex;align-items:flex-end;gap:4px;height:110px">' +
      hours.map(h => {
        const hp = Math.max(3, Math.round(h.total / maxH * 100));
        return `<div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:3px"
                     title="${h.hour}点：${h.calls} 次 / ${fmtTok(h.total)}">
          <div style="width:100%;height:${hp}px;background:#5b4b9e;border-radius:2px 2px 0 0"></div>
          <div style="font-size:10px;color:#5a6273">${h.hour}</div>
        </div>`;
      }).join('') + '</div></div>'
    : '<div class="empty">没有数据</div>';

  // ---- 输入最大的几次 ----
  const top = d.top_calls || [];
  document.getElementById('usage-top').innerHTML = top.length
    ? '<div class="card" style="padding:10px 18px">' + top.map(t => `
        <div class="mrow" style="border-bottom:1px solid #191d25">
          <span style="color:#8b93a5;min-width:70px">${esc(t.at)}</span>
          <span style="color:#c4b5fd;min-width:180px">${esc(t.model || '')}</span>
          <span style="color:#e6e9ef">in ${fmtTok(t.in)}</span>
          <span style="color:#5a6273;font-size:11px">→ out ${fmtTok(t.out)}</span>
        </div>`).join('') + '</div>'
    : '<div class="empty">没有数据</div>';
}

// ===== 岗位槽位 =====
async function loadSlots() {
  try {
    const r = await fetch('/api/slots?t=' + Date.now());
    const d = await r.json();
    if (!d.ok) return;
    renderSlots(d.slots || {});

    // 有任务在跑时提醒一句 —— 换人对它们不生效（agent 的模型启动时就定死了），
    // 但也不报错、不中断。不说清的话人会以为换了就生效了。
    const box = document.getElementById('slots-running');
    if (box) {
      const n = (d && d.running) || 0;
      if (n > 0) {
        box.style.display = '';
        box.textContent = '⏳ 现在有 ' + n
          + ' 个任务在跑 —— 换人对它们不生效（它们用的是启动时的模型），'
          + '也不会中断或报错。下次派活才用新模型。';
      } else {
        box.style.display = 'none';
        box.textContent = '';
      }
    }
  } catch (e) {
    // ★ 2026-11-28：原来这里是 `catch (e) {}`（静默吞）——
    //   面板读不到工位时，用户会看到一片空白但不知道原因。
    const box = document.getElementById('slots-running');
    if (box) {
      box.style.display = '';
      box.style.color = '#f87171';
      box.textContent = '读工位失败：' + e.message;
    }
  }
}

function renderSlots(slots) {
  // ★ 2026-11-28 加：把「已登记的模型」填进 select（的需求）
  //
  //   数据来源：/api/models 的 data.known = [{provider, model, name}, ...]
  //   选项 value 用 `provider:model` —— 明确无歧义，splitModel 能直接解析。
  //   显示文本用 name（人能读的名字），没有就用 provider:model 本身。
  //
  //   ★ 为什么只填「known」（已登记的）而不是「builtin 全部 provider」：
  //     known 是他**真的配制过、真的能用**的模型；
  //     builtin 只是「这个 provider 支持哪些接口」，不代表他填了 key。
  //     选项里混进一堆没 key 的模型，选了就报错，反而更糟。
  async function fillModelOptions() {
    // 填所有 slot 的 select（每个卡的 select 内容一样，但当前值不同）
    let known = [];
    try {
      const r = await fetch('/api/models');
      const j = await r.json();
      known = (j && j.data && j.data.known) || [];
    } catch (e) {
      known = [];   // 拿不到就只留「手动输入」，不阻断
    }

    document.querySelectorAll('[data-slot-select]').forEach(sel => {
      const name = sel.getAttribute('data-slot-select');
      const inp = document.querySelector('[data-slot-input="' + name + '"]');
      const cur = inp ? (inp.value || '').trim() : '';

      const opts = [];
      const ids = known.map(m => ((m.provider ? m.provider + ':' : '')
                                  + (m.model || '')));

      // ★ 2026-11-28 修（用户：「我这里怎么会有 2 个 6.1SOL，我明明只有一个」）：
      //
      //   老配置里存的是 `gpt-6.1-sol`（不带 provider），
      //   而 known 里登记的是 `mfopenai:gpt-6.1-sol` —— 字符串不一样。
      //   我上一版只做严格相等比较 → 判成「未登记」→ 单独列一行
      //   → 下拉里就出现两个「GPT-6.1 Sol」（一个带 provider、一个不带）。
      //
      //   现在做**宽松匹配**：
      //     当前值 = "gpt-6.1-sol"，known 里有 "mfopenai:gpt-6.1-sol"
      //     → 取冒号后面那半段比，相等就算同一个模型。
      //   匹配上就不再单独列，直接选中 known 那一项（带 provider，更明确）。
      function looseMatch(cur, id) {
        if (cur === id) return true;
        const bare = (s) => String(s || '').split(':').pop();
        return bare(cur) === bare(id);
      }
      const matchedId = ids.find(id => looseMatch(cur, id)) || null;

      if (cur && !matchedId) {
        // 真的没登记过 —— 才单独列一行
        opts.push('<option value="' + esc(cur) + '">' + esc(cur)
                  + '（当前，未登记）</option>');
      }
      for (const m of known) {
        const id = ((m.provider ? m.provider + ':' : '') + (m.model || ''));
        const label = m.name || id;
        opts.push('<option value="' + esc(id) + '">' + esc(label)
                  + '  ·  ' + esc(id) + '</option>');
      }
      // 最后一个：手动输入
      opts.push('<option value="__manual__">✏️ 手动输入…</option>');
      sel.innerHTML = opts.join('');
      // 选中：优先用宽松匹配到的那个（带 provider 的规范写法）
      if (matchedId) {
        sel.value = matchedId;
        if (inp) inp.value = matchedId;   // 一并把隐藏输入框的值规范成带 provider
      } else if (cur) {
        sel.value = cur;
      } else {
        sel.value = '__manual__';
      }

      // 选了「手动输入」→ 显示输入框并聚焦
      sel.addEventListener('change', () => {
        if (sel.value === '__manual__') {
          if (inp) { inp.style.display = ''; inp.focus(); }
        } else {
          if (inp) { inp.style.display = 'none'; inp.value = sel.value; }
        }
      });
      // 初始化：如果是手动模式就显示输入框
      if (sel.value === '__manual__' && inp) inp.style.display = '';
    });
  }


  const box = document.getElementById('slots-list');
  const names = Object.keys(slots);
  if (!names.length) { box.innerHTML = '<div class="empty">没有槽位</div>'; return; }
  box.innerHTML = names.map(n => {
    const s = slots[n];
    return `<div class="card" style="padding:14px 18px;margin-bottom:12px">
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">
        <b style="color:#c4b5fd">${esc(s.label || n)}</b>
        <span class="dim" style="font-size:11px;color:#5a6273">${esc(n)}</span>
        <span style="flex:1"></span>
      </div>
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        <span style="font-size:12px;color:#8b93a5">现在坐着</span>
        <!-- ★ 2026-11-28 改（的需求）：
             「把他已经注册的模型变成一个拉表的，而不是他一个个写名字。
               而是变成选择题那样选选项，根据他自己填的模型来做。」

             用 input + datalist（不是 select）：
               · 下拉能选（选项 = /api/models 的 known，即他自己登记过的模型）
               · 同时**仍然能手填**（想临时试一个没登记过的模型时不用先去登记）
               · 原来的值如果不在列表里，会原样显示，不会丢 -->
        <!-- ★ 2026-11-28 改（用户：「为什么只有一个选项」）：
             原来用 input + datalist —— 那是**输入提示**，不是选择列表。
             浏览器行为：输入框里有值时，下拉只显示**包含该文本**的选项
             → 当前值是 gpt-6.1-sol，下拉里就只剩 gpt-6.1-sol 一个。
            （数据是好的，9 个 option 都生成了 —— 是 datalist 的语义不对）

             现在改成 select：
               · 点开就是全部已登记模型（真正的「选择题」）
               · 最后一个选项是「✏️ 手动输入…」—— 选中后出现输入框，
                 想临时试一个没登记的模型仍然可以
               · 当前值如果不在列表里（老配置），会作为第一个选项保留，不丢 -->
        <select data-slot-select="${esc(n)}"
                style="background:#12151c;border:1px solid #2a2f3a;border-radius:6px;
                       padding:6px 10px;color:#e6e9ef;font:13px monospace;min-width:220px">
        </select>
        <input data-slot-input="${esc(n)}" value="${esc(s.model || '')}"
               placeholder="手动输入 provider:model"
               autocomplete="off"
               style="display:none;background:#12151c;border:1px solid #2a2f3a;
                      border-radius:6px;padding:6px 10px;color:#e6e9ef;
                      font:13px monospace;min-width:220px">
        <button class="btn small" data-slot-save="${esc(n)}">换人</button>
        <span data-slot-msg="${esc(n)}" style="font-size:11px;color:#5a6273"></span>
      </div>
      ${s.fallback ? `<div class="dim" style="margin-top:6px;font-size:11px;color:#5a6273">
        不行时换：${esc(s.fallback)}</div>` : ''}
      ${s.note ? `<div style="margin-top:6px;font-size:12px;color:#8b93a5;line-height:1.6">
        ${esc(s.note)}</div>` : ''}
    </div>`;
  }).join('');

  // 填下拉选项（不 await —— 它失败也不影响 slots 渲染）
  fillModelOptions();

  box.querySelectorAll('[data-slot-save]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const n = btn.getAttribute('data-slot-save');
      const inp = box.querySelector(`[data-slot-input="${n}"]`);
      const msg = box.querySelector(`[data-slot-msg="${n}"]`);
      const sel = box.querySelector(`[data-slot-select="${n}"]`);
      const model = (sel && sel.value && sel.value !== '__manual__')
        ? sel.value.trim()
        : (inp.value || '').trim();
      if (!model) { msg.textContent = '不能为空'; return; }
      btn.disabled = true;
      try {
        const r = await fetch('/api/slots/set', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({name: n, model: model}),
        });
        const d = await r.json();
        msg.style.color = d.ok ? '#3dd68c' : '#ffb3b3';
        msg.textContent = d.msg || '';
        if (d.ok) setTimeout(loadSlots, 600);
      } catch (e) {
        msg.style.color = '#ffb3b3';
        msg.textContent = e.message;
      } finally { btn.disabled = false; }
    });
  });
}

// ===== 模型管理 =====
const testState = {};     // { "provider|model": {status, detail} }
const probeState = {};    // { "provider|model": 探针完整报告 }
const POS_LABEL = {
  expert: '专家层', expert_dirty: '专家层（输出脏）', worker: '办事层',
  weak: '只能做机械活', broken: '不可用（答错基础题）',
  unusable: '配置有问题', unknown: '待测',
};
const TEST_TEXT = {
  ok: '能用', no_key: '没 key', auth_failed: 'key 无效',
  no_model: '模型不存在', quota: '没额度', unreachable: '连不上',
  not_registered: '未注册', error: '出错',
};
async function loadModels() {
  // 顺便查一下有没有评估异常（正常情况是空的）
  fetch('/api/models/pending').then(r => r.json()).then(d => {
    const bar = document.getElementById('pending-bar');
    if (!bar) return;
    const ps = (d && d.pending) || [];
    if (!ps.length) { bar.style.display = 'none'; return; }
    bar.style.display = '';
    bar.innerHTML = `⚠ 有 ${ps.length} 个模型评估没跑成（不是要你去点，是工具故障）：` +
      ps.map(x => `<b>${esc(x.provider)}/${esc(x.model)}</b>`).join('、') +
      `<div style="color:#8b93a5;margin-top:4px">
         网络/环境好了之后点一次「评估」，或者等下次重跑。
       </div>`;
  }).catch(() => {});

  try {
    const r = await fetch('/api/models?t=' + Date.now());
    const d = await r.json();
    if (!d.ok) {
      document.getElementById('add-msg').textContent = '读模型清单失败：' + (d.msg || '');
      return;
    }
    renderCustom(d.data.custom || []);
    renderKnown(d.data.known || []);
    renderBuiltin(d.data.builtin || []);
  } catch (e) {
    document.getElementById('add-msg').textContent = '连不上：' + e.message;
  }
}

function renderCustom(list) {
  const box = document.getElementById('custom-list');
  document.getElementById('ncustom').textContent = list.length ? `(${list.length})` : '';
  if (!list.length) {
    box.innerHTML = '<div class="empty">还没有自定义模型。上面填一个就能加。</div>';
    return;
  }
  box.innerHTML = list.map(c => {
    const models = (c.models || []).map(m => {
      const t = testState[c.id + '|' + m.id];
      const badge = t
        ? `<span class="badge ${t.status === 'ok' ? 'ok' : 'no'}" title="${esc(t.detail || '')}">${TEST_TEXT[t.status] || t.status}</span>`
        : '';
      return `
      <div class="mline" style="align-items:flex-start;flex-wrap:wrap">
        <div style="display:flex;align-items:center;gap:8px;width:100%">
          <span class="mid">${esc(m.id)}</span>
          <span class="dim">${esc(m.name || '')}${m.contextWindow ? ' · ' + fmtTok(m.contextWindow) + ' 上下文' : ''}</span>
          ${badge}
          <span style="flex:1"></span>
          <button class="btn small" data-test="${esc(c.id)}|${esc(m.id)}">测试</button>
          <button class="btn small" data-probe="${esc(c.id)}|${esc(m.id)}">评估</button>
          <button class="btn small" data-del="${esc(c.id)}|${esc(m.id)}">删</button>
        </div>
        ${m.reviewerComment
          ? `<div style="margin-top:5px;padding:7px 10px;background:#151a24;
                          border-left:2px solid #5b4b9e;border-radius:0 6px 6px 0;
                          font-size:12px;color:#c3c9d6;line-height:1.6;width:100%">
               <span style="color:#7c5cff;font-size:11px">主持人的话</span><br>
               ${esc(m.reviewerComment)}
             </div>`
          : ''}
        ${m.useFor ? `<div class="dim" style="padding-left:0;margin-top:3px;color:#8b93a5">用途：${esc(m.useFor)}</div>` : ''}
        ${(m.strengths || []).length ? `<div class="dim" style="color:#3dd68c">擅长：${esc(m.strengths.join('、'))}</div>` : ''}
        ${(m.weaknesses || []).length ? `<div class="dim" style="color:#f0b429">不适合：${esc(m.weaknesses.join('、'))}</div>` : ''}
      </div>`;
    }).join('');
    return `<div class="card" style="padding:12px 16px">
      <div class="mrow" style="border-bottom:0;padding-bottom:4px">
        <span class="pid">${esc(c.id)}</span>
        <span>${esc(c.name || '')}</span>
        <span class="badge ${c.hasKey ? 'ok' : 'no'}">${c.hasKey ? '有 key' : '没 key'}</span>
        <span style="flex:1"></span>
        <button class="btn small" data-del="${esc(c.id)}|">删整个</button>
      </div>
      <div class="url" style="font-size:12px;color:#8b93a5;padding:0 0 6px 22px">${esc(c.baseURL || '')}</div>
      ${models}
    </div>`;
  }).join('');
  box.querySelectorAll('[data-test]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const [prov, model] = btn.getAttribute('data-test').split('|');
      const key = prov + '|' + model;
      btn.disabled = true;
      btn.textContent = '测中…';
      try {
        const r = await fetch('/api/models/test', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({provider: prov, model: model}),
        });
        const d = await r.json();
        testState[key] = {status: d.status || 'error', detail: d.detail || ''};
        if (d.status && d.status !== 'ok') {
          alert(`${model} 不能用：${TEST_TEXT[d.status] || d.status}\n${d.detail || ''}`);
        }
      } catch (e) {
        testState[key] = {status: 'error', detail: e.message};
      } finally {
        btn.disabled = false;
        btn.textContent = '测试';
        renderCustom(list);
      }
    });
  });

  box.querySelectorAll('[data-probe]').forEach(btn => {
    btn.addEventListener('click', () => {
      const [prov, model] = btn.getAttribute('data-probe').split('|');
      runProbe(prov, model, btn, () => renderCustom(list));
    });
  });

  box.querySelectorAll('[data-del]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const [prov, model] = btn.getAttribute('data-del').split('|');
      if (!confirm(model ? `删模型 ${model}？` : `删整个 provider ${prov}（含它的 key）？`)) return;
      // ★ 2026-11-29 防连点（用户：「闲得没事可能连着点好几次」）
      //   ★ 这是模型页签里唯一漏的一个 —— 其它（测试/探测/加模型）本来就有 btn.disabled
      if (!guard(btn, 2000)) return;
      const r = await fetch('/api/models/remove', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({provider: prov, model: model || null}),
      });
      const d = await r.json();
      if (!d.ok) alert('失败：' + d.msg);
      loadModels();
    });
  });
}

async function runProbe(prov, model, btn, onDone) {
  const old = btn.textContent;
  btn.disabled = true; btn.textContent = '评估中…（约 10-60 秒）';
  try {
    const r = await fetch('/api/models/probe', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({provider: prov, model: model, archive: true}),
    });
    const d = await r.json();
    if (!d.ok) { alert('评估失败：' + (d.msg || '')); return; }
    probeState[prov + '|' + model] = d;
    const pos = POS_LABEL[d.position] || d.position;
    const lines = [
      `${prov} / ${model}`,
      `位置：【${pos}】`,
      d.position_why || '',
      '',
      `用途：${d.use_for || ''}`,
      d.strengths && d.strengths.length ? `擅长：${d.strengths.join('、')}` : '',
      d.weaknesses && d.weaknesses.length ? `不适合：${d.weaknesses.join('、')}` : '',
      '',
      `实测：${d.passed}/${d.total_probes} 通过 · 平均 ${d.avg_seconds} 秒/题`,
      '',
      '逐题：',
      ...(d.probes || []).map(x =>
        `  ${x.passed ? '✓' : '·'} ${x.id} ${x.name}  ${x.seconds}s  ${(x.output_head || x.error || '').slice(0, 60)}`),
      '',
      d.archived ? '已自动归档（用途/擅长/不适合都写进去了）' : '归档失败：' + (d.archive_msg || ''),
    ].filter(Boolean);
    alert(lines.join('\n'));
  } catch (e) {
    alert('评估出错：' + e.message);
  } finally {
    btn.disabled = false; btn.textContent = old;
    if (onDone) onDone();
  }
}

function renderKnown(list) {
  const box = document.getElementById('known-list');
  document.getElementById('nknown').textContent = list.length ? `(${list.length})` : '';
  if (!list.length) {
    box.innerHTML = '<div class="empty">还没有给内置模型写过说明。下面填一条。</div>';
    return;
  }
  box.innerHTML = '<div class="card" style="padding:10px 16px">' + list.map(k => {
    const key = k.provider + '|' + k.model;
    const t = testState[key];
    const badge = t ? `<span class="badge ${t.status === 'ok' ? 'ok' : 'no'}" title="${esc(t.detail||'')}">${TEST_TEXT[t.status] || t.status}</span>` : '';
    const posTag = k.position
      ? `<span class="tag" style="color:#c4b5fd;border-color:#3a3357">${POS_LABEL[k.position] || k.position}</span>`
      : '';
    return `<div class="mline" style="align-items:flex-start;flex-wrap:wrap">
      <div style="display:flex;align-items:center;gap:8px;width:100%">
        <span class="mid">${esc(k.provider)} / ${esc(k.model)}</span>
        <span class="dim">${esc(k.name || '')}</span>
        ${posTag}
        ${badge}
        <span style="flex:1"></span>
        <button class="btn small" data-ktest="${esc(k.provider)}|${esc(k.model)}">测试</button>
        <button class="btn small" data-kprobe="${esc(k.provider)}|${esc(k.model)}">评估</button>
      </div>
      ${k.reviewerComment
        ? `<div style="margin-top:6px;padding:8px 10px;background:#151a24;
                        border-left:2px solid #5b4b9e;border-radius:0 6px 6px 0;
                        font-size:12px;color:#c3c9d6;line-height:1.65">
             <span style="color:#7c5cff;font-size:11px">主持人的话</span><br>
             ${esc(k.reviewerComment)}
           </div>`
        : `<div class="dim" style="color:#5a6273;margin-top:4px">
             （没有评估记录 —— 这是自动评估上线前登记的老条目）
           </div>`}
      ${k.useFor ? `<div class="dim" style="color:#8b93a5;margin-top:4px">用途：${esc(k.useFor)}</div>` : ''}
      ${(k.strengths||[]).length ? `<div class="dim" style="color:#3dd68c">擅长：${esc(k.strengths.join('、'))}</div>` : ''}
      ${(k.weaknesses||[]).length ? `<div class="dim" style="color:#f0b429">不适合：${esc(k.weaknesses.join('、'))}</div>` : ''}
    </div>`;
  }).join('') + '</div>';

  box.querySelectorAll('[data-kprobe]').forEach(btn => {
    btn.addEventListener('click', () => {
      const [prov, model] = btn.getAttribute('data-kprobe').split('|');
      runProbe(prov, model, btn, () => {
        // 评估后要重新拉一次（因为归档改了注册表）
        loadModels();
      });
    });
  });

  box.querySelectorAll('[data-ktest]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const [prov, model] = btn.getAttribute('data-ktest').split('|');
      btn.disabled = true; btn.textContent = '测中…';
      try {
        const r = await fetch('/api/models/test', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({provider: prov, model: model}),
        });
        const d = await r.json();
        testState[prov + '|' + model] = {status: d.status || 'error', detail: d.detail || ''};
        if (d.status && d.status !== 'ok') {
          alert(`${model} 不能用：${TEST_TEXT[d.status] || d.status}\n${d.detail || ''}`);
        }
      } catch (e) {
        testState[prov + '|' + model] = {status: 'error', detail: e.message};
      } finally {
        btn.disabled = false; btn.textContent = '测试';
        renderKnown(list);
      }
    });
  });
}

function renderBuiltin(list) {
  const box = document.getElementById('builtin-list');
  document.getElementById('nbuiltin').textContent = list.length ? `(${list.length})` : '';
  if (!list.length) {
    box.innerHTML = '<div class="empty">读不到内置 provider（llm_chat.py 不在预期位置？）</div>';
    return;
  }
  box.innerHTML = '<div class="card" style="padding:10px 16px">' + list.map(b => `
    <div class="mrow">
      <span class="pid">${esc(b.provider)}</span>
      <span class="badge ${b.hasKey ? 'ok' : 'no'}">${b.hasKey ? '有 key' : '没 key'}</span>
      <span class="url">${esc(b.baseURL || '')}</span>
    </div>`).join('') + '</div>';
}

document.getElementById('btn-add').addEventListener('click', async () => {
  const g = id => (document.getElementById(id).value || '').trim();
  const btn = document.getElementById('btn-add');
  const msg = document.getElementById('add-msg');
  const payload = {
    provider: g('f-provider'), name: g('f-name'),
    baseURL: g('f-base'), model: g('f-model'),
    modelName: g('f-modelname'), apiKey: g('f-key'),
    contextWindow: g('f-ctx') ? parseInt(g('f-ctx'), 10) : null,
    useFor: g('f-usefor'),
    strengths: g('f-strengths'),
    weaknesses: g('f-weaknesses'),
  };
  if (!payload.provider || !payload.baseURL || !payload.model) {
    msg.style.color = '#ffb3b3';
    msg.textContent = 'provider / baseURL / 模型 ID 三个必填';
    return;
  }
  btn.disabled = true;
  msg.style.color = '#8b93a5';
  msg.textContent = '加中…';
  try {
    const r = await fetch('/api/models/add', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    const d = await r.json();
    if (d.ok && d.evaluated) {
      // 插件已经自己走完：探针 → 评论 → 归档
      msg.style.color = '#3dd68c';
      msg.innerHTML = d.msg + '<br>'
        + `位置：<b>${d.position_label || d.position}</b> · `
        + `探针 ${d.passed}/${d.total} 通过 · 平均 ${d.avg_seconds} 秒/题`;
      // 把自动生成的评论也显示出来
      const box = document.getElementById('auto-comment');
      if (box) {
        box.style.display = d.comment ? '' : 'none';
        if (d.comment) {
          box.innerHTML = `<span style="color:#7c5cff;font-size:11px">插件自动写的评论</span><br>${esc(d.comment)}`;
        }
      }
    } else if (d.ok) {
      msg.style.color = '#f0b429';
      msg.textContent = d.msg || '加上去了，但自动评估没跑成（不影响使用）';
    } else {
      msg.style.color = '#ffb3b3';
      msg.textContent = d.msg || '失败';
    }
    if (d.ok) {
      document.getElementById('f-key').value = '';   // 清掉 key
      loadModels();
    }
  } catch (e) {
    msg.style.color = '#ffb3b3';
    msg.textContent = '出错了：' + e.message;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById('btn-note').addEventListener('click', async () => {
  const g = id => (document.getElementById(id).value || '').trim();
  const btn = document.getElementById('btn-note');
  const msg = document.getElementById('note-msg');
  const payload = {
    provider: g('n-provider'), model: g('n-model'), name: g('n-name'),
    useFor: g('n-usefor'), strengths: g('n-strengths'), weaknesses: g('n-weaknesses'),
  };
  if (!payload.provider || !payload.model) {
    msg.style.color = '#ffb3b3';
    msg.textContent = 'provider 和模型 ID 必填';
    return;
  }
  btn.disabled = true;
  msg.style.color = '#8b93a5';
  msg.textContent = '登记中…';
  try {
    const r = await fetch('/api/models/note', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    const d = await r.json();
    msg.style.color = d.ok ? '#3dd68c' : '#ffb3b3';
    msg.textContent = d.msg || (d.ok ? '好了' : '失败');
    if (d.ok) loadModels();
  } catch (e) {
    msg.style.color = '#ffb3b3';
    msg.textContent = '出错了：' + e.message;
  } finally {
    btn.disabled = false;
  }
});

// loadMode() 已删（对话模式搬到设置页了）

// 支持 URL hash 直接进某个页（#usage / #models / #slots）
(function () {
  const t = (location.hash || '').replace('#', '');
  if (['models', 'slots', 'usage'].includes(t)) {
    const btn = document.querySelector(`.tab[data-tab="${t}"]`);
    if (btn) btn.click();
  }
})();

tick(); setInterval(tick, 2000);

// ============================================================
// 上下文页（2026-11-29，C 方案）
//   用户：「每一个对话的清理可以在面板那里专门是一个栏。
//   可以让用户点进去看，也可以执行清理任务。」
// ============================================================
let _ctxCur = null
let _ctxItems = [];   // ★ 2026-11-29：缓存列表数据，供搜索筛选
let _ctxRoot = "";
let _ctxOff = 0, _ctxTotal = 0;

function _ctxFmt(bytes) {
  if (!bytes) return "0B";
  const u = ["B", "KB", "MB", "GB"];
  let i = 0, n = bytes;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n + "B" : n.toFixed(1) + u[i]);
}
function _ctxEsc(s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g, function(c) {
    return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c];
  });
}

async function ctxLoad() {
  const box = document.getElementById("ctx-list");
  box.textContent = "加载中…";
  try {
    const r = await fetch("/api/contexts",
      {headers: {"X-Orch-Token": PANEL_TOKEN}});
    const d = await r.json();
    if (!d.ok) { box.textContent = "出错：" + (d.msg || "未知"); return; }
    if (!d.count) {
      box.innerHTML = '<div style="color:var(--dim);padding:16px 0">' +
        "还没有归档。跑过任务后会自动出现在这里。<br>" +
        '<span style="font-size:11px">位置：' + _ctxEsc(d.root) + "</span></div>";
      return;
    }
    // ★ 2026-11-29：把数据存起来，交给 ctxRenderList 渲染
    //   （这样搜索框能实时筛选，不用重新请求）
    _ctxItems = d.items || [];
    _ctxRoot = d.root || "";
    ctxRenderList();
    return;
  } catch (e) { box.textContent = "请求失败：" + e; }
}

// ---- 渲染列表（支持搜索筛选）----
function ctxRenderList() {
  const box = document.getElementById("ctx-list");
  const kwEl = document.getElementById("ctx-search");
  const kw = (kwEl && kwEl.value) || "";
  const k = kw.trim().toLowerCase();
  const cntEl = document.getElementById("ctx-count");
  const all = _ctxItems || [];

  const items = all.filter(function (it) {
    if (!k) return true;
    return (String(it.job_id || "").toLowerCase().indexOf(k) >= 0) ||
           (String(it.model || "").toLowerCase().indexOf(k) >= 0) ||
           (String(it.task_preview || "").toLowerCase().indexOf(k) >= 0) ||
           (String(it.conclusion || "").toLowerCase().indexOf(k) >= 0);
  });

  if (cntEl) {
    cntEl.textContent = k
      ? ("筛出 " + items.length + " / " + all.length)
      : ("共 " + all.length + " 个");
  }

  // ★ 关键：每次都**整个重写** box.innerHTML（不是 += 追加）
  //   第一版我在 renderRow 里往外部 h 累加，结果：
  //     · h 那时还没定义 → undefined
  //     · 而且每刷一次就追加一次 → 越积越长
  if (!items.length) {
    box.innerHTML = '<div style="color:var(--dim);padding:14px 0">'
      + (k ? "没有匹配「" + _ctxEsc(kw) + "」的任务" : "还没有归档")
      + '</div>';
    return;
  }

  // ★ renderRow 必须**返回字符串**，不能往外部变量累加
  function renderRow(it) {
    const jid = _ctxEsc(it.job_id);
    const rows = [
      '<tr style="border-top:1px solid var(--line)">',
      '<td style="padding:6px 4px;font-family:monospace;font-size:11px"',
      ' title="点一下复制编号">',
      '<span onclick="ctxCopyId(\'' + jid + '\')"',
      ' style="cursor:pointer;color:#7aa8f0;border-bottom:1px dashed #4c3f7a">',
      jid, '</span></td>',
      '<td style="font-size:11px">', _ctxEsc(it.model || '?'), '</td>',
      '<td style="font-size:11px;color:var(--dim)">',
      _ctxEsc((it.archived_at || '').replace('T', ' ').slice(5, 16)),
      '</td>',
      '<td style="font-size:11px">', _ctxFmt(it.size_bytes), '</td>',
      '<td style="font-size:11px">', _ctxEsc(it.conclusion || '-'), '</td>',
      '<td style="font-size:11px">',
      _ctxEsc((it.task_preview || '').slice(0, 40)), '</td>',
      '<td style="text-align:right;white-space:nowrap">',
      '<button class="btn" style="padding:2px 8px;font-size:11px"',
      ' onclick="ctxOpen(\'' + jid + '\')">看</button> ',
      '<button class="btn" style="padding:2px 8px;font-size:11px;color:#f87171"',
      ' onclick="ctxDel(\'' + jid + '\', this, this)">删除</button></td>',
      '</tr>'
    ];
    return rows.join('');
  }

  let h = '<table style="width:100%;border-collapse:collapse">';
  h += '<tr style="color:var(--dim);font-size:11px;text-align:left">'
     + '<th style="padding:6px 4px">编号</th><th>模型</th>'
     + '<th>时间</th><th>大小</th><th>结论</th><th>任务</th><th></th></tr>';
  items.forEach(function (it) { h += renderRow(it); });
  h += '</table>';
  h += '<div style="color:var(--dim);font-size:11px;margin-top:8px">'
     + '位置：' + _ctxEsc(_ctxRoot) + '</div>';
  box.innerHTML = h;
}


// ---- 复制编号（剪贴板拿不到就弹页内框）----
function ctxCopyId(jid) {
  const txt = String(jid);
  function fallback() {
    const ta = document.getElementById('ctx-prompt-text');
    const bx = document.getElementById('ctx-prompt-box');
    const inf = document.getElementById('ctx-prompt-info');
    if (ta && bx) {
      bx.style.display = '';
      ta.value = txt;
      if (inf) inf.textContent = '编号：' + txt + '（已选中，Ctrl+C）';
      ta.focus(); ta.select();
      bx.scrollIntoView({block: 'center'});
    } else {
      alert('编号：' + txt);
    }
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(txt).then(
      function () { ctxFlash('已复制编号 ' + txt); },
      fallback);
  } else {
    fallback();
  }
}

// ---- 小提示（不用 alert，避免打断）----
function ctxFlash(msg) {
  let el = document.getElementById('ctx-flash');
  if (!el) {
    el = document.createElement('div');
    el.id = 'ctx-flash';
    el.style.cssText = 'position:fixed;left:50%;bottom:24px;'
      + 'transform:translateX(-50%);background:#1e3a2e;color:#9fe8b8;'
      + 'border:1px solid #2f6b4f;border-radius:8px;padding:8px 16px;'
      + 'font-size:12px;z-index:2147483647;transition:opacity .3s';
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.style.opacity = '1';
  clearTimeout(el._t);
  el._t = setTimeout(function () { el.style.opacity = '0'; }, 1400);
}

async function ctxOpen(jid) {
  _ctxCur = jid; _ctxOff = 0;
  document.getElementById("ctx-viewer").style.display = "";
  document.getElementById("ctx-title").textContent = jid;
  document.getElementById("ctx-msgs").textContent = "加载中…";
  await ctxFetch();
}

async function ctxFetch() {
  const r = await fetch("/api/contexts/show?id=" + encodeURIComponent(_ctxCur) +
                        "&offset=" + _ctxOff,
                        {headers: {"X-Orch-Token": PANEL_TOKEN}});
  const d = await r.json();
  if (!d.ok) {
    document.getElementById("ctx-msgs").textContent = "出错：" + (d.msg || "未知");
    return;
  }
  _ctxTotal = d.total;
  const m = d.meta || {};
  document.getElementById("ctx-meta").innerHTML =
    "模型 <b>" + _ctxEsc(m.model) + "</b> · 轮数 " + _ctxEsc(m.rounds) +
    " · 用时 " + _ctxEsc(m.seconds) + "s · 结论 " + _ctxEsc(m.conclusion || "-") +
    '<br>工作目录 <code style="font-size:10px">' + _ctxEsc(m.workdir || "") + "</code>";
  if (d.messages && d.messages.length) {
    const html = d.messages.map(function(x, i) {
      return _ctxRenderMsg(x, d.offset + i);
    }).join("");
    if (_ctxOff === 0) document.getElementById("ctx-msgs").innerHTML = html;
    else document.getElementById("ctx-msgs").insertAdjacentHTML("beforeend", html);
    _ctxOff += d.messages.length;
  }
  const more = document.getElementById("ctx-more");
  more.style.display = (_ctxOff < _ctxTotal) ? "" : "none";
  more.textContent = "载入更多（" + _ctxOff + " / " + _ctxTotal + "）";
}

function _ctxRenderMsg(m, idx) {
  const role = m.role || "?";
  const colors = {system: "#c4b5fd", user: "#7dd3fc",
                  assistant: "#86efac", tool: "#fbbf24"};
  const color = colors[role] || "#94a3b8";
  let h = '<div style="margin:10px 0 4px;color:' + color +
          ';font-size:11px">[' + idx + "] " + role + "</div>";
  let content = m.content;
  if (content == null) content = "";
  if (typeof content !== "string") content = JSON.stringify(content, null, 2);
  h += '<div style="white-space:pre-wrap;word-break:break-word;' +
       'background:#0b0c12;padding:8px;border-radius:6px;font-size:11px">' +
       _ctxEsc(content.slice(0, 4000));
  if (content.length > 4000) {
    h += "…（还有 " + (content.length - 4000) + " 字符）";
  }
  h += "</div>";
  (m.tool_calls || []).forEach(function(tc) {
    const fn = tc.function || {};
    h += '<div style="margin:4px 0;font-size:10px;color:#fbbf24">→ 调用 ' +
         _ctxEsc(fn.name) + "(" + _ctxEsc(String(fn.arguments || "").slice(0, 300)) + ")</div>";
  });
  return h;
}

function ctxLoadMore() { ctxFetch(); }

function ctxClose() {
  document.getElementById("ctx-viewer").style.display = "none";
  _ctxCur = null;
}


// ---- 聊天（B 方案，纯聊天）----
let _ctxChatId = null, _ctxChatTurns = [];

function _ctxChatRender() {
  const box = document.getElementById("ctx-chat-log");
  if (!_ctxChatTurns.length) { box.style.display = "none"; return; }
  box.style.display = "";
  box.innerHTML = _ctxChatTurns.map(function(t) {
    const me = t.role === "user";
    return '<div style="margin:6px 0">' +
      '<span style="color:' + (me ? "#7dd3fc" : "#86efac") + '">' +
      (me ? "你" : "它") + "：</span>" +
      '<span style="white-space:pre-wrap;word-break:break-word">' +
      _ctxEsc(t.content || "") + "</span></div>";
  }).join("");
  box.scrollTop = box.scrollHeight;
}

async function ctxChatSend(btn) {
  // ★ 2026-11-29 防连点
  if (!guard(btn, 1500)) return;

  const inp = document.getElementById("ctx-chat-in");
  const hint = document.getElementById("ctx-chat-hint");
  const msg = (inp.value || "").trim();
  if (!msg) return;
  if (!_ctxCur) { alert("先点开一个任务"); return; }
  inp.value = "";
  hint.textContent = "思考中…";
  try {
    const r = await fetch("/api/contexts/chat", {
      method: "POST",
      headers: {"X-Orch-Token": PANEL_TOKEN,
                "Content-Type": "application/json"},
      body: JSON.stringify({id: _ctxCur, msg: msg, chat_id: _ctxChatId || ""})
    });
    const d = await r.json();
    if (!d.ok) {
      hint.innerHTML = '<span style="color:#f87171">' +
        _ctxEsc(d.msg || "失败") + "</span>" +
        (d.retryable ? " （可以再发一次）" : "");
      return;
    }
    _ctxChatId = d.chat_id;
    _ctxChatTurns = d.turns || [];
    _ctxChatRender();
    const m = d.meta || {};
    hint.textContent = (d.saved ? "已保存" : "⚠ 没保存成功（关闭页面就没了）") +
      (m.wanted_tools ? " · 模型尝试调用工具但被拦下了" : "") +
      (m.history_chars ? " · 历史 " + m.history_chars + " 字符" : "");
  } catch (e) {
    hint.innerHTML = '<span style="color:#f87171">请求失败：' +
      _ctxEsc(String(e)) + "</span>";
  }
}

// ---- 自检：点了把运行状态写到页面上（不依赖 Console）----
// ★ 为什么需要它：按钮点了没反应，但从代码上看一切正常。
//   用户在 Electron 里不方便开 Console 看报错（还有 allow pasting 限制），
//   所以把「运行时的真相」摊到页面上，一眼就能看到卡在哪。

// ---- 打开 / 复制任务卡链接 ----
function openPromptLink() {
  const a = document.getElementById('ctx-prompt-url');
  if (a && a.href && a.href !== '#') window.open(a.href, '_blank');
}
function copyPromptLink() {
  const a = document.getElementById('ctx-prompt-url');
  if (!a) return;
  const u = a.textContent || a.href;
  // 剪贴板拿不到就选中让用户 Ctrl+C
  const ta = document.getElementById('ctx-prompt-text');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(u).then(
      function () { alert('链接已复制：\n' + u); },
      function () { promptFallbackCopy(u); });
  } else {
    promptFallbackCopy(u);
  }
}
function promptFallbackCopy(u) {
  const ta = document.getElementById('ctx-prompt-text');
  if (ta) { ta.value = u; ta.focus(); ta.select(); }
  alert('剪贴板不可用 —— 链接已放到下面的文本框，Ctrl+A 全选再 Ctrl+C：\n' + u);
}

async function ctxSelfCheck() {
  const info = document.getElementById('ctx-prompt-info');
  const box = document.getElementById('ctx-prompt-box');
  const ta = document.getElementById('ctx-prompt-text');
  if (!box || !info || !ta) {
    alert('页面上找不到 ctx-prompt-box / ctx-prompt-info / ctx-prompt-text');
    return;
  }
  box.style.display = '';
  const L = [];
  L.push('=== 自检 ===');
  L.push('1) 当前选中的任务 (_ctxCur): ' + (_ctxCur || '（空 —— 先点「看」打开一个任务）'));
  L.push('2) PANEL_TOKEN: ' + (typeof PANEL_TOKEN === 'undefined'
        ? '★ 未定义' : '已定义（' + String(PANEL_TOKEN).length + ' 字符）'));
  L.push('3) ctxAskMain 是函数: ' + (typeof ctxAskMain === 'function'));
  L.push('4) _ctxCur 变量的类型: ' + (typeof _ctxCur));
  L.push('5) 页面地址: ' + location.href);

  // 6) 试着真的调一次 API
  if (_ctxCur) {
    try {
      L.push('6) 正在测 /api/contexts/make-prompt ...');
      ta.value = L.join('\n');
      const r = await fetch('/api/contexts/make-prompt', {
        method: 'POST',
        headers: {'X-Orch-Token': PANEL_TOKEN,
                  'Content-Type': 'application/json'},
        body: JSON.stringify({id: _ctxCur, ask: '自检'})
      });
      L.push('   HTTP 状态: ' + r.status);
      const txt = await r.text();
      L.push('   返回前 200 字: ' + txt.slice(0, 200));
      let d = null;
      try { d = JSON.parse(txt); } catch (e) { L.push('   ★ 返回不是 JSON'); }
      if (d) {
        L.push('   ok: ' + d.ok);
        if (d.ok) {
          L.push('   文本长度: ' + (d.text || '').length);
          L.push('   ★ API 是好的 —— 问题在前端显示逻辑');
        } else {
          L.push('   ★ 失败原因: ' + d.msg);
        }
      }
    } catch (e) {
      L.push('   ★ fetch 抛异常: ' + e);
    }
  } else {
    L.push('6) 跳过 API 测试（还没选任务）');
  }
  ta.value = L.join('\n');
  ta.focus();
  ta.select();
  box.scrollIntoView({block: 'center'});
}

async function ctxAskMain() {
  if (!_ctxCur) { alert('先点开一个任务'); return; }
  const ask = await askText(
    '你要让它做什么？（会跟历史一起生成一段话，你粘到主对话里就行）', '');
  if (ask === null) return;   // 用户按了取消
  try {
    const r = await fetch('/api/contexts/make-prompt', {
      method: 'POST',
      headers: {'X-Orch-Token': PANEL_TOKEN, 'Content-Type': 'application/json'},
      body: JSON.stringify({id: _ctxCur, ask: ask || ''})
    });
    const d = await r.json();
    if (!d.ok) { alert('生成失败：' + (d.msg || '未知')); return; }

    // ★ 2026-11-29 改：不再依赖剪贴板，也不再开新窗口。
    //
    //   为什么（用户实测「点了没有能粘贴的东西」）：
    //     · DSH 是 Electron，origin 是 dsh-app://app —— 不是 secure context，
    //       navigator.clipboard 在这些环境里经常直接 reject
    //     · execCommand('copy') 在 Electron 里也常被禁
    //     · window.open() 在 Electron 里可能被拦，用户什么都看不到
    //
    //   所以：**直接在页面上放一个 textarea，内容已经全选**，
    //   用户 Ctrl+C 就行 —— 不依赖任何权限。
    //   同时也顺手试一次剪贴板，成功了也告诉他。
    let copied = false;
    try {
      await navigator.clipboard.writeText(d.text);
      copied = true;
    } catch (e) { /* 静默失败，下面用 textarea 兜底 */ }

    const box = document.getElementById('ctx-prompt-box');
    const ta = document.getElementById('ctx-prompt-text');
    const info = document.getElementById('ctx-prompt-info');
    const linkBox = document.getElementById('ctx-prompt-link');
    const linkA = document.getElementById('ctx-prompt-url');
    // ★ 2026-11-29：把链接显示出来（用户的要求：「把它变成一个链接」）
    //   链接指向 /request/<id>，那个页面自带「全选并复制 / 下载 .md」按钮，
    //   完全不依赖剪贴板 —— 而且在哪都能开（浏览器、Electron、手机）。
    if (linkBox && linkA && d.url) {
      linkA.href = d.url;
      linkA.textContent = location.origin + d.url;
      linkBox.style.display = '';
    }
    if (box && ta) {
      ta.value = d.text;
      box.style.display = '';

      // ★ 关键：focus + select，让用户直接 Ctrl+C
      //   （用 setTimeout 是因为 display 刚改完，布局还没算完，
      //    立刻 select 有时选不中）
      setTimeout(function () {
        ta.focus();
        ta.select();
      }, 30);

      if (info) {
        info.textContent =
          (copied ? '✓ 已复制到剪贴板，也可以直接点下面文本框 Ctrl+C' : '⚠ 剪贴板不可用 —— 请点下面文本框，Ctrl+A 全选再 Ctrl+C')
          + ' · ' + (d.history_chars || 0) + ' 字符历史 / '
          + (d.messages || 0) + ' 条消息'
          + (d.saved_path ? ' · 也存了一份：' + d.saved_path : '');
      }
      box.scrollIntoView({block: 'center'});
    } else {
      // 连文本框都没有（理论上不会）—— 至少弹出来
      alert('生成成功（' + d.text.length + ' 字符），但页面上没找到显示区。\n\n'
            + '文件在：' + (d.saved_path || '（无）'));
    }
  } catch (e) { alert('请求失败：' + e); }
}


async function ctxContinue(btn) {
  // ★ 2026-11-29 防连点（用户：「闲的没事可能会连着点好几次」）
  //   ★ 这个按钮最危险：连点会**连续派两个任务**（起两个 agent 进程，烧两份钱）
  if (!guardWithText(btn, "派活中…", 2000)) return;

  if (!_ctxCur) return;
  // ★ 弹三个输入：新目标 / 验收命令 / 工作目录
  //   SOL 的话：「验收结论绑定具体执行，不能继承旧 verified_pass。」
  const task = await askText(
    "在这基础上继续做什么？（这是新任务，历史只作背景）\n\n" +
    "上次的任务：" + _ctxCur);
  if (!task) return;
  const verify = await askText(
    "验收命令（必填 —— 旧任务的 verified_pass 不会继承）\n\n" +
    "例：python D:/checks/verify.py <workdir>\n" +
    '或：["python","<workdir外的检查脚本>","<workdir>"]');
  if (!verify) { alert("必须填验收命令 —— 新任务要重新验收。"); return; }
  const wd = await askText("工作目录（留空 = 沿用上次的）", "");
  try {
    const r = await fetch("/api/contexts/continue", {
      method: "POST",
      headers: {"X-Orch-Token": PANEL_TOKEN,
                "Content-Type": "application/json"},
      body: JSON.stringify({id: _ctxCur, task: task,
                            verify: verify, workdir: wd || ""})
    });
    const d = await r.json();
    if (!d.ok) { alert("起任务失败：" + (d.msg || "未知")); return; }
    alert("已起新任务（pid " + d.pid + "）\n\n" +
          "模型：" + d.model + "\n工作目录：" + d.workdir + "\n\n" +
          "它会在后台跑，进度看「状态」页签。");
    const sb = document.querySelector('.tab[data-tab="status"]');
    if (sb) sb.click();
  } catch (e) { alert("请求失败：" + e); }
}

async function ctxDel(jid, btn) {
  // ★ 2026-11-29 防连点
  if (!guard(btn, 1500)) return;

  if (!confirm("删除 " + jid + " 的对话历史？删了就找不回来了。")) return;
  try {
    const r = await fetch("/api/contexts/rm", {
      method: "POST",
      headers: {"X-Orch-Token": PANEL_TOKEN,
                "Content-Type": "application/json"},
      body: JSON.stringify({id: jid})
    });
    const d = await r.json();
    if (!d.ok) { alert("删除失败：" + (d.msg || "未知")); return; }
    if (_ctxCur === jid) ctxClose();
    ctxLoad();
  } catch (e) { alert("请求失败：" + e); }
}

// 切到上下文页时自动加载
document.addEventListener("DOMContentLoaded", function() {
  const b = document.querySelector('.tab[data-tab="contexts"]');
  if (b) b.addEventListener("click", function() { setTimeout(ctxLoad, 60); });
});
</script>
<dialog id="ask-text-dialog" style="border:1px solid #4c3f7a;border-radius:8px;background:#14101f;color:#d7d3e8;padding:16px;min-width:420px;max-width:80vw">
  <form method="dialog">
    <p id="ask-text-title" style="margin:0 0 10px;font-size:13px;white-space:pre-wrap"></p>
    <input id="ask-text-input" type="text" style="width:100%;box-sizing:border-box;font:13px/1.5 inherit;background:#0d0a14;color:#d7d3e8;border:1px solid #2a2440;border-radius:6px;padding:8px">
    <p style="text-align:right;margin:12px 0 0">
      <button value="cancel" class="btn">取消</button>
      <button value="ok" type="submit" class="btn" style="background:#1e3a2e;border-color:#2f6b4f">确定</button>
    </p>
  </form>
</dialog>
</body>
</html>
'''
