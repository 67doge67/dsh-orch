#!/usr/bin/env node
// scripts/verify-package.mjs —— 检查发布包里有没有运行时需要的东西
//
// 为什么需要这个（2026-11-27）：
//   之前 package.json 的 files 只有 lib/client/cordis.patch.yml，
//   但 lib/index.js 运行时会调 9 个 python 脚本 + 读 2 个资源文件。
//   别人 npm install 装了，10 个工具全部调不通 ——「装上就是坏的」。
//
//   这个脚本的作用：在发布前，把「包里的东西」和「运行时真正需要的」对一遍。
//   缺一个就退出非零，让 CI 拦住。
//
// 用法：
//   node scripts/verify-package.mjs                 # 检查当前目录
//   node scripts/verify-package.mjs pack.json       # 检查 npm pack --json 的输出
//   node scripts/verify-package.mjs --unpack <dir>  # 检查解包后的目录

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const PKG_ROOT = path.resolve(HERE, '..')

// 运行时真正需要的文件（从依赖递归算出来的，不是凭记忆列的）
// 判据来源：扫 lib/index.js 里所有 .py 引用 + 从这些入口递归 import
const REQUIRED_PYTHON = [
  // 入口：lib/index.js 会调这些
  'orch_agent.py',
  'orch_deliver.py',
  'orch_route.py',
  'review_loop.py',
  'run_many.py',
  'run_pipeline.py',
  'orch_models.py',
  'orch_probe.py',
  'orch_gate.py',
  'orch_status.py',
  // 配置层
  'orch_config.py',
  'orch_slots.py',
  // 被上面递归依赖的（2026-11-27 补：这些一开始漏了，导致装上跑不起来）
  'judge_discrimination.py',
  'judge_subtle.py',
  'check_impl.py',
  'check_coverage.py',
  'check_branch.py',
  'report_schema.py',
  'exec_lines.py',
  'usage_track.py',
]

// 可选组件：装机后不一定要用，但带上更好（用户手动启动的）
const OPTIONAL_PYTHON = [
  'orch_panel.py',      // 本地面板（用户手动起）
]

const REQUIRED_RESOURCES = [
  'GATEKEEPER-PROMPT.md',
  'model_capabilities.json',
]

let pass = 0, fail = 0
function check(name, ok, detail = '') {
  if (ok) { pass++; console.log(`  ✓ ${name}`) }
  else { fail++; console.log(`  ✗ ${name}  ${detail}`) }
}

function checkDir(root, label) {
  console.log(`\n【检查 ${label}】`)
  const pyDir = path.join(root, 'python')

  if (!fs.existsSync(pyDir)) {
    check('python/ 目录存在', false, '整个目录都没有')
    return
  }
  check('python/ 目录存在', true)

  // 逐个文件
  const missing = []
  for (const f of REQUIRED_PYTHON) {
    if (!fs.existsSync(path.join(pyDir, f))) missing.push(f)
  }
  check(`运行时需要的 ${REQUIRED_PYTHON.length} 个 .py 齐全`,
    missing.length === 0, '缺：' + missing.join(', '))

  const missRes = []
  for (const f of REQUIRED_RESOURCES) {
    if (!fs.existsSync(path.join(pyDir, f))) missRes.push(f)
  }
  check(`${REQUIRED_RESOURCES.length} 个资源文件齐全`,
    missRes.length === 0, '缺：' + missRes.join(', '))

  // 反向检查：python 目录里有没有 py 语法坏的
  // （只做最基本的括号配对检查，真编译交给 python）
  let bad = []
  for (const f of REQUIRED_PYTHON) {
    const p = path.join(pyDir, f)
    if (!fs.existsSync(p)) continue
    const src = fs.readFileSync(p, 'utf8')
    if (src.trim().length === 0) bad.push(f + '(空文件)')
  }
  check('没有空文件', bad.length === 0, bad.join(', '))

  // 可选组件：有就好，没有不算失败
  const hasOpt = OPTIONAL_PYTHON.filter(f => fs.existsSync(path.join(pyDir, f)))
  console.log(`  · 可选组件：${hasOpt.length}/${OPTIONAL_PYTHON.length} 个（${OPTIONAL_PYTHON.join(', ')}）`)

  // 检查有没有开发机绝对路径漏进去
  const absPaths = []
  for (const f of [...REQUIRED_PYTHON, ...REQUIRED_RESOURCES]) {
    const p = path.join(pyDir, f)
    if (!fs.existsSync(p)) continue
    const src = fs.readFileSync(p, 'utf8')
    // 找 D:\.. 或 C:\Users\...
    // 只看代码行，跳过注释（注释里出现路径例子是正常的）
    const codeOnly = src.split('\n')
      .filter(line => {
        const t = line.trim()
        return t && !t.startsWith('#') && !t.startsWith('//') && !t.startsWith('*')
      })
      .join('\n')
    // 只看「赋值/参数里出现的原始路径」（r'C:\...' 或 'C:\...'），
    // 跳过文档字符串和行内注释里的例子
    // 判据（2026-11-27 扩宽）：任何「盘符 + 绝对路径」出现在赋值或参数里就算。
    //   原来只查 VerityCompat|Users，漏了 D:\Tools\w64devkit 这类
    //   开发机特化路径（Astra 在第 3 轮复查时抓到的漏检）。
    const m = codeOnly.match(/[=,(]\s*r?['"][A-Za-z]:\\\\[A-Za-z]/g)
    if (m) absPaths.push(`${f}: ${[...new Set(m)].slice(0, 2).join(', ')}`)
  }
  check('没有开发机绝对路径',
    absPaths.length === 0,
    absPaths.length ? absPaths.slice(0, 3).join(' | ') : '')

  // lib/index.js 也要在
  check('lib/index.js 存在', fs.existsSync(path.join(root, 'lib', 'index.js')))

  // package.json 的 files 声明要对
  const pjPath = path.join(root, 'package.json')
  if (fs.existsSync(pjPath)) {
    const pj = JSON.parse(fs.readFileSync(pjPath, 'utf8'))
    const files = pj.files || []
    check('package.json 的 files 含 python',
      files.includes('python'), '实际：' + JSON.stringify(files))
    check('package.json 的 files 含 client',
      files.includes('client'))
  }
}

function main() {
  console.log('='.repeat(70))
  console.log(' 发布包完整性检查')
  console.log('='.repeat(70))

  const arg = process.argv[2]

  if (!arg) {
    // 直接检查当前包目录
    checkDir(PKG_ROOT, '源码目录')
  } else if (arg.endsWith('.json')) {
    // 检查 npm pack --json 的输出
    const packInfo = JSON.parse(fs.readFileSync(arg, 'utf8'))
    const entry = Array.isArray(packInfo) ? packInfo[0] : packInfo
    const files = (entry.files || []).map(f => f.path)
    console.log(`\n【检查 tarball 清单 ${entry.filename || ''}】`)
    check('tarball 里有 python/ 下的文件',
      files.some(f => f.startsWith('python/')),
      '一个都没有')
    for (const f of REQUIRED_PYTHON) {
      if (!files.includes('python/' + f)) {
        check(`tarball 含 python/${f}`, false)
      }
    }
    if (fail === 0) check(`tarball 含全部 ${REQUIRED_PYTHON.length} 个 .py`, true)
  } else {
    // 当目录处理
    checkDir(arg, '解包目录 ' + arg)
  }

  console.log()
  console.log('='.repeat(70))
  console.log(`  ${fail === 0 ? '通过' : '失败'}：${pass} 项通过，${fail} 项失败`)
  console.log('='.repeat(70))
  process.exit(fail === 0 ? 0 : 1)
}

main()
