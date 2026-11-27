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
<div class="wrap">
  <h1><span id="livedot" class="dot live"></span>编排面板</h1>
  <div class="sub">谁在干什么 · <span id="updated">—</span></div>

  <div class="tabs">
    <button class="tab on" data-tab="status">状态</button>
    <button class="tab" data-tab="models">模型</button>
    <button class="tab" data-tab="slots">岗位</button>
    <button class="tab" data-tab="usage">用量</button>
  </div>

  <div id="err"></div>
  <div id="pending-bar" style="display:none;margin:10px 0;padding:10px 14px;
       background:#1d1a2e;border:1px solid #3a3357;border-radius:9px;
       font-size:12px;color:#c4b5fd"></div>

  <!-- ===== 状态页 ===== -->
  <div id="page-status">

    <!-- 对话模式开关（项目负责人要求：界面能切） -->
    <div class="card" style="padding:14px 18px;margin:12px 0">
      <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
        <span style="font-size:13px;color:#b6bdcb">对话模式</span>
        <div id="mode-switch" style="display:flex;gap:0;border:1px solid var(--line);
             border-radius:8px;overflow:hidden">
          <button class="mode-btn" data-mode="fresh"
                  style="border:0;background:none;color:#8b93a5;font:12px system-ui;
                         padding:7px 14px;cursor:pointer;transition:all .15s">
            每轮新开
          </button>
          <button class="mode-btn" data-mode="continue"
                  style="border:0;border-left:1px solid var(--line);background:none;
                         color:#8b93a5;font:12px system-ui;padding:7px 14px;
                         cursor:pointer;transition:all .15s">
            连贯（记全部历史）
          </button>
        </div>
        <span id="mode-msg" style="font-size:11px;color:#5a6273"></span>
      </div>
      <div style="margin-top:6px;font-size:11px;color:#5a6273">
        注：任务之间本来就是新会话 —— 每派一件工作都是独立进程，
        做完自动干净开始，不用切换。
      </div>
      <div id="mode-desc" style="margin-top:8px;font-size:12px;
           color:#8b93a5;line-height:1.65"></div>
    </div>

    <h2>正在跑 <span id="nrun" style="color:var(--run)"></span></h2>
    <div id="running"></div>
    <h2>最近完成 <span id="nfin" style="color:var(--dim)"></span></h2>
    <div id="finished"></div>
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
        <label>擅长<span class="hint">逗号分隔，可以留空</span>
          <input id="f-strengths" placeholder="批量处理, 输出格式干净, 便宜" autocomplete="off"></label>
        <label>不适合 / 已知毛病<span class="hint">逗号分隔，用几次再回来补</span>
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
        <label>擅长<span class="hint">逗号分隔</span>
          <input id="n-strengths" placeholder="写代码稳, token 省" autocomplete="off"></label>
        <label>不适合／毛病<span class="hint">逗号分隔</span>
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
    <h2>岗位槽位</h2>
    <div class="sub" style="margin-bottom:12px">
      岗位是固定的，坐这个岗位的人可以随时换。换完立刻生效，不用重启。
    </div>
    <div id="slots-list"></div>
  </div>

  <!-- ===== 用量页 ===== -->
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
  error:'出错', stale:'卡住'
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
  const kind = `<span class="tag kind">${esc(t.kind||'')}</span>`;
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
    document.getElementById('nrun').textContent = list.length?`(${list.length})`:'';
    document.getElementById('running').innerHTML = list.length
      ? list.map(t=>card(t,true)).join('')
      : '<div class="empty">现在没有在跑的任务</div>';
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
    if (t === 'models') loadModels();
    if (t === 'slots') loadSlots();
    if (t === 'usage') loadUsage();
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

async function loadMode() {
  try {
    const r = await fetch('/api/context-mode');
    const d = await r.json();
    if (d.ok) renderMode(d.mode);
  } catch (e) {}
}

function renderMode(mode) {
  document.querySelectorAll('.mode-btn').forEach(b => {
    const on = b.getAttribute('data-mode') === mode;
    b.style.background = on ? '#3a2f6b' : 'none';
    b.style.color = on ? '#c4b5fd' : '#8b93a5';
    b.style.fontWeight = on ? '600' : '400';
  });
  const d = document.getElementById('mode-desc');
  if (d) d.textContent = MODE_DESC[mode] || '';
}

document.querySelectorAll('.mode-btn').forEach(btn => {
  btn.addEventListener('click', async () => {
    const mode = btn.getAttribute('data-mode');
    const msg = document.getElementById('mode-msg');
    try {
      const r = await fetch('/api/context-mode', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({mode: mode}),
      });
      const d = await r.json();
      if (d.ok) {
        renderMode(d.mode);
        msg.style.color = '#3dd68c';
        msg.textContent = '已切换，下次派活生效';
        setTimeout(() => { msg.textContent = ''; }, 3000);
      } else {
        msg.style.color = '#ffb3b3';
        msg.textContent = d.msg || '切换失败';
      }
    } catch (e) {
      msg.style.color = '#ffb3b3';
      msg.textContent = e.message;
    }
  });
});

// ===== 用量 =====
function fmtTok(n) {
  const x = Number(n) || 0;
  if (x >= 1e9) return (x / 1e9).toFixed(2) + 'G';
  if (x >= 1e6) return (x / 1e6).toFixed(1) + 'M';
  if (x >= 1e3) return (x / 1e3).toFixed(1) + 'K';
  return String(x);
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
  } catch (e) {}
}

function renderSlots(slots) {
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
        <input data-slot-input="${esc(n)}" value="${esc(s.model || '')}"
               style="background:#12151c;border:1px solid #2a2f3a;border-radius:6px;
                      padding:6px 10px;color:#e6e9ef;font:13px monospace;min-width:220px">
        <button class="btn small" data-slot-save="${esc(n)}">换人</button>
        <span data-slot-msg="${esc(n)}" style="font-size:11px;color:#5a6273"></span>
      </div>
      ${s.fallback ? `<div class="dim" style="margin-top:6px;font-size:11px;color:#5a6273">
        不行时换：${esc(s.fallback)}</div>` : ''}
      ${s.note ? `<div style="margin-top:6px;font-size:12px;color:#8b93a5;line-height:1.6">
        ${esc(s.note)}</div>` : ''}
    </div>`;
  }).join('');

  box.querySelectorAll('[data-slot-save]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const n = btn.getAttribute('data-slot-save');
      const inp = box.querySelector(`[data-slot-input="${n}"]`);
      const msg = box.querySelector(`[data-slot-msg="${n}"]`);
      const model = (inp.value || '').trim();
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

loadMode();

// 支持 URL hash 直接进某个页（#usage / #models / #slots）
(function () {
  const t = (location.hash || '').replace('#', '');
  if (['models', 'slots', 'usage'].includes(t)) {
    const btn = document.querySelector(`.tab[data-tab="${t}"]`);
    if (btn) btn.click();
  }
})();

tick(); setInterval(tick, 2000);
</script>
</body>
</html>
'''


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
    LOCAL_ORIGIN_RE = re.compile(
        r'^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$')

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

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self._cors()
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        # 来源校验：外来页面不能改配置（2026-11-27 加）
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
            if self.path.startswith('/api/slots/set'):
                if not oslots:
                    self._json({'ok': False, 'msg': 'orch_slots 没加载'}, 500)
                    return
                ok, msg = oslots.set_slot(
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

    def do_GET(self):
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
                self._json({'ok': True, 'slots': oslots.list_slots()})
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
        if self.path.startswith('/api/status'):
            try:
                ost.cleanup_stale()
                d = ost._read()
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
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def print_once():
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
    # 端口默认从配置读（orch-config.json 的 panel.port），不写死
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
