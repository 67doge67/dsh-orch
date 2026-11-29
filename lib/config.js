/**
 * dsh-orch / lib/config.js —— 配置、路径解析、启动环境检查
 *
 * 这个文件从 index.js 拆出来（2026-11-28），原因：
 *   index.js 原来 1545 行，配置/路径/工具注册/业务逻辑全挤在一起。
 *   拆成 config.js（本文件）+ process.js（进程执行）+ index.js（注册）
 *   之后每一块都能单独看懂了。
 *
 * 拆的时候只搬代码，不改行为 —— 拆前拆后跑了 --live 对比（工具列表一致）。
 *
 * 设计要点（照抄原注释，2026-11-27 的要求）：
 *   1. 「这里面所有的都是槽位，而不是固定的。因为如果我们把它放到其他环境
 *      里面去，或者是其他人用的话，就会出问题。」
 *   2. 所以解析顺序：环境变量 → 配置文件 → 插件自身位置 → 最后才默认值
 *   3. 解析不出来时不静默失败 —— 报一个能看懂的错误
 */

import path from 'node:path'
import { fileURLToPath } from 'node:url'
import fs from 'node:fs'
import os from 'node:os'

// 读某个岗位槽位里坐着谁（orch-config.json 的 slots.<name>.model）
export function readSlotModel(name) {
  try {
    const cfg = readOrchConfig()
    const slot = (cfg.slots || {})[name] || {}
    return slot.model || null
  } catch (e) {
    return null
  }
}

export function readOrchConfig() {
  try {
    const home = process.env.DSH_HOME || path.join(os.homedir(), '.dsh')
    const f = path.join(home, 'orch-config.json')
    if (!fs.existsSync(f)) return {}
    return JSON.parse(fs.readFileSync(f, 'utf8')) || {}
  } catch (e) {
    return {}
  }
}

const ORCH_CONFIG = readOrchConfig()

export function resolveOrchDir() {
  // ① 环境变量
  if (process.env.DSH_ORCH_DIR) return process.env.DSH_ORCH_DIR

  // ② 配置文件（用户明确指定过的）
  const fromCfg = (ORCH_CONFIG.paths || {}).orchestrator
  if (fromCfg && fs.existsSync(fromCfg)) return fromCfg

  let here = ''
  try {
    here = path.dirname(fileURLToPath(import.meta.url))
  } catch (e) {
    here = path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'))
  }

  // ③ 包内 python/（★ 发布形态就该走这条）
  // 插件结构：dsh-orch/lib/config.js + dsh-orch/python/*.py
  // 所以从 lib/ 往上一级就是包根，再进 python/
  const pkgPython = path.join(here, '..', 'python')
  try {
    if (fs.existsSync(path.join(pkgPython, 'orch_agent.py'))) {
      return path.resolve(pkgPython)
    }
  } catch (e) { /* ignore */ }

  // ④ 旁边的 orchestrator/（开发机布局，保留兼容）
  const candidates = [
    path.join(here, '..', 'orchestrator'),
    path.join(here, '..', '..', 'orchestrator'),
    path.join(here, '..', '..', '..', 'orchestrator'),
  ]
  for (const c of candidates) {
    try {
      if (fs.existsSync(path.join(c, 'orch_agent.py'))) return path.resolve(c)
    } catch (e) { /* ignore */ }
  }

  // ⑤ 找不到就返回空 —— 由 checkOrchEnv() 报清晰错误，不再退回硬编码路径
  // （以前退回 D:\VerityCompat\tmp\orchestrator，在别人的机器上必然失败，
  // 而且报错是「找不到文件」，看不出是路径解析的问题）
  return ''
}

export function resolvePython() {
  // ① 环境变量
  if (process.env.DSH_ORCH_PYTHON) return process.env.DSH_ORCH_PYTHON
  // ② 配置文件
  const fromCfg = (ORCH_CONFIG.paths || {}).python
  if (fromCfg && fs.existsSync(fromCfg)) return fromCfg
  // ③ 常见位置
  //
  // ★ 2026-11-29 改（外部评审指出）：
  //   原来这个列表是**无条件**的，Linux/macOS 上也会走 'python.exe'。
  //   而 'python.exe' 不含 path.sep → 下面的判断认为「这是个命令名」→ 直接返回
  //   → spawn('python.exe') 在 Linux 上 ENOENT。
  //
  //   实测依据（评审原话）：
  //     「我在 Linux 下跑 tests/contract.test.mjs：11 项里挂 1 项，spawn python.exe ENOENT」
  //
  // ★ 为什么 Windows 分支保留 'python.exe' 在 'python' 前面：
  //   Windows 上 `python` 可能是 WindowsApps 的 stub（exit 9009），
  //   `python.exe` 才是真解释器。这个顺序是有原因的，不动。
  const home = os.homedir()
  const isWin = process.platform === 'win32'
  const guesses = isWin
    ? [
        path.join(home, '.dsh', 'tools', 'python313', 'python.exe'),
        path.join(home, 'AppData', 'Local', 'Programs', 'Python', 'Python313', 'python.exe'),
        path.join(home, 'AppData', 'Local', 'Programs', 'Python', 'Python312', 'python.exe'),
        'python.exe',
        'python',
      ]
    : [
        path.join(home, '.dsh', 'tools', 'python313', 'bin', 'python3'),
        'python3',
        'python',
      ]
  for (const g of guesses) {
    try {
      if (!g.includes(path.sep) || fs.existsSync(g)) return g
    } catch (e) { /* ignore */ }
  }
  return 'python'
}

// 启动时算一次（原来是在 index.js 里算的，拆出来之后仍在这里算）
export const ORCH_DIR = resolveOrchDir()
export const PYTHON = resolvePython()

// 启动时检查一次：路径不对的话，报清晰错误而不是等到第一次调用才莫名失败
function checkOrchEnv() {
  const problems = []
  if (!ORCH_DIR) {
    problems.push('找不到插件自带的 python/ 目录。\n'
      + '  这通常说明安装不完整（python/ 没被打进包里），或者是开发布局。\n'
      + '  解法：① 设环境变量 DSH_ORCH_DIR 指向含 orch_agent.py 的目录'
      + ' ② 在 ~/.dsh/orch-config.json 写 paths.orchestrator'
      + ' ③ 重装一次，确认包里有 python/')
  } else if (!fs.existsSync(ORCH_DIR)) {
    problems.push(`找不到 orchestrator 目录：${ORCH_DIR}\n`
      + `  设环境变量 DSH_ORCH_DIR，或在 ~/.dsh/orch-config.json 里写 paths.orchestrator`)
  } else if (!fs.existsSync(path.join(ORCH_DIR, 'orch_agent.py'))) {
    problems.push(`${ORCH_DIR} 里没有 orch_agent.py —— 这个目录可能不对`)
  }
  if (PYTHON.includes(path.sep) && !fs.existsSync(PYTHON)) {
    problems.push(`找不到 Python：${PYTHON}\n`
      + `  设环境变量 DSH_ORCH_PYTHON，或在 ~/.dsh/orch-config.json 里写 paths.python`)
  }
  return problems
}

export const ENV_PROBLEMS = checkOrchEnv()

export const DEFAULT_TIMEOUT_MS = 10 * 60 * 1000
