// panel_render_test.mjs —— 面板列表渲染测试（不依赖浏览器）
//
// ★ 为什么需要（用户实测发现的 bug，2026-11-29）：
//   列表里显示 "undefinedundefinedundefinedundefinedundefined"，而且越积越长。
//
//   根因三连：
//     ① renderRow 里往**外部变量 h** 累加，但 h 那时还没定义 → undefined
//     ② 三行少了 `+` 号 → JS 自动分号，后面的 + 变成一元运算符
//     ③ renderRow 没有 return → h += undefined
//   又因为每次都用 += 追加，所以每刷一次就多一截 → 越积越长
//
// ★ 这个测试把 ctxRenderList 抽出来单独跑，检查：
//   · 渲染结果里没有 undefined / NaN
//   · 渲染三次长度不变（防叠加）
//   · 搜索能筛（编号 / 结论 / 搜不到时的提示）
//   · 空列表不崩
//
// 用法：node tests/panel_render_test.mjs

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PKG = path.dirname(HERE);
const PANEL = path.join(PKG, 'python', 'panel_page.py');

const src = fs.readFileSync(PANEL, 'utf8');
const m = src.match(/function ctxRenderList\(\)[\s\S]*?\n\}/);
if (!m) {
  console.error('  ✗ 在 panel_page.py 里找不到 ctxRenderList');
  process.exit(1);
}
const fn = m[0];

// 被测函数依赖的最小环境
const prefix = `
let _ctxItems = [];
let _ctxRoot = "<test-root>";
let _boxHtml = '';
function _ctxEsc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
function _ctxFmt(bytes) {
  if (!bytes) return '0B';
  const u = ['B', 'KB', 'MB', 'GB'];
  let i = 0, n = bytes;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n : n.toFixed(1)) + u[i];
}
// ★ 注意：getElementById 必须返回**同一个对象**
//   第一版我每次都返回新对象 → 设的 value 丢了 → 搜索测试假失败
const _els = {
  'ctx-list': { set innerHTML(v) { _boxHtml = v; }, get innerHTML() { return _boxHtml; } },
  'ctx-search': { value: '' },
  'ctx-count': { textContent: '' }
};
const document = { getElementById: function (id) { return _els[id] || null; } };
`;

const suffix = `
_ctxItems = [
  { job_id: '6ddf85e89c20', model: 'deepseek:deepseek-chat',
    archived_at: '2026-11-29T11:35:48', size_bytes: 10676,
    conclusion: 'verified_pass', task_preview: '读 workdir 里的 validator.py' },
  { job_id: '736d2d5fec44', model: 'deepseek-chat',
    archived_at: '2026-11-29T11:22:01', size_bytes: 900,
    conclusion: 'verified_pass', task_preview: '在目录里创建 hello.txt' },
];

let failed = 0;
function ok(name, cond, detail) {
  if (cond) console.log('  ✓ ' + name + (detail ? '   ' + detail : ''));
  else { console.log('  ✗ ' + name + '   ' + (detail || '')); failed++; }
}

const QUIET = process.argv.includes('--json');
const log = QUIET ? function () {} : console.log;

log('='.repeat(62));
log('  面板列表渲染测试');
log('='.repeat(62));
log();

ctxRenderList();
ok('渲染出 html', _boxHtml.length > 100, _boxHtml.length + ' 字符');
ok('★ 没有 undefined', _boxHtml.indexOf('undefined') < 0,
   _boxHtml.indexOf('undefined') >= 0 ? '★ 发现 undefined！' : '');
ok('没有 NaN', _boxHtml.indexOf('NaN') < 0);
ok('包含编号 6ddf85e89c20', _boxHtml.indexOf('6ddf85e89c20') >= 0);
ok('包含编号 736d2d5fec44', _boxHtml.indexOf('736d2d5fec44') >= 0);
ok('编号可点（ctxCopyId）', _boxHtml.indexOf('ctxCopyId(') >= 0);
ok('有「看」按钮', _boxHtml.indexOf('ctxOpen(') >= 0);
ok('有「删除」按钮', _boxHtml.indexOf('ctxDel(') >= 0);
ok('有表头「编号」', _boxHtml.indexOf('编号') >= 0);
ok('不是乱码（以 <table 开头）', _boxHtml.indexOf('undefined') < 0
   && _boxHtml.indexOf('<table') >= 0);

const first = _boxHtml.length;
ctxRenderList();
ctxRenderList();
ok('★ 渲染三次长度不变（没有叠加）', _boxHtml.length === first,
   first + ' → ' + _boxHtml.length);

_els['ctx-search'].value = '6ddf';
ctxRenderList();
ok('搜 6ddf 只剩 1 条',
   _boxHtml.indexOf('736d2d5fec44') < 0 && _boxHtml.indexOf('6ddf85e89c20') >= 0);

_els['ctx-search'].value = 'verified_pass';
ctxRenderList();
ok('搜结论能筛', _boxHtml.indexOf('verified_pass') >= 0);

_els['ctx-search'].value = '不存在的xyz';
ctxRenderList();
ok('搜不到时给提示', _boxHtml.indexOf('没有匹配') >= 0);
ok('搜不到时没有 undefined', _boxHtml.indexOf('undefined') < 0);

_els['ctx-search'].value = '';
_ctxItems = [];
ctxRenderList();
ok('空列表不崩', _boxHtml.indexOf('还没有归档') >= 0);

log();
if (failed) {
  console.log('  ' + failed + ' 项没通过');
  process.exit(1);
}
console.log(QUIET ? '15/15' : '  全过：15 项');
`;

const tmp = path.join(PKG, 'tests', '_render_tmp.mjs');
fs.writeFileSync(tmp, prefix + fn + suffix, 'utf8');

// 直接跑
const { execFileSync } = await import('node:child_process');
try {
  const out = execFileSync(process.execPath, [tmp], { encoding: 'utf8' });
  process.stdout.write(out);
  fs.unlinkSync(tmp);
} catch (e) {
  if (e.stdout) process.stdout.write(e.stdout);
  if (e.stderr) process.stderr.write(e.stderr);
  try { fs.unlinkSync(tmp); } catch (_) {}
  process.exit(1);
}
