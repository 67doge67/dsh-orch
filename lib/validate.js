/**
 * dsh-orch / lib/validate.js —— 参数校验
 *
 * 从 index.js 拆出来（2026-11-28，第六步）。
 * 这些函数零外部依赖（只用 node 内置），所以是依赖链的最底层。
 *
 * 四个校验函数 + 一个 judge 模板检查：
 *   assertNumber      数值有限性 + 范围
 *   requireFile       文件存在 + 可读
 *   requireNotOption  字符串参数不能以 -- 开头（防 argparse 劫持）
 *   checkJudgeTemplate judge 命令模板里不能有 shell 元字符
 */

import path from 'node:path'
import fs from 'node:fs'

/**
 * 数值参数的有限性 + 范围校验。
 *
 * 为什么：`Math.min(NaN, x)` 还是 NaN，`timeout: NaN` 会让 execFile 行为未定义；
 * 负数会让 Python 侧倒计时立刻结束。这些在传参时拦，比等 Python 报错清楚。
 */
export function assertNumber(value, what,
                              { min = 0, max = Number.MAX_SAFE_INTEGER, integer = false } = {}) {
  if (value === undefined || value === null) return value
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new Error(`${what} 必须是有限的数字，收到：${JSON.stringify(value)}`)
  }
  if (integer && !Number.isInteger(value)) {
    throw new Error(`${what} 必须是整数，收到：${value}`)
  }
  if (value < min || value > max) {
    throw new Error(`${what} 超出范围 [${min}, ${max}]，收到：${value}`)
  }
  return value
}

/** 校验被测文件/测试文件是否存在，给出可操作的错误 */
export function requireFile(baseDir, rel, what) {
  const p = path.isAbsolute(rel) ? rel : path.join(baseDir, rel)
  if (!fs.existsSync(p)) {
    throw new Error(`${what}不存在: ${p}`)
  }
  // 存在但读不了（Windows ACL / Linux chmod 000）时，Python 会抛栈回溯，
  // 用户看不明白。这里提前拦一道。
  try {
    fs.accessSync(p, fs.constants.R_OK)
  } catch {
    throw new Error(`${what}存在但没有读权限: ${p}`)
  }
  return p
}

/**
 * G: 检查字符串参数不会以 `--` 开头。
 *
 * 为什么：这些参数最终会作为 `--task <值>` 传给 Python 的 argparse。
 * 如果值是 `--model evil:xxx 帮我写代码`，argparse 会把 `--model` 当成新选项，
 * 静默改变行为或报「无法识别的参数」。execFile 不过 shell，所以这不是命令注入，
 * 是参数解析被劫持。
 */
export function requireNotOption(value, what) {
  if (typeof value !== 'string') return
  if (value.trimStart().startsWith('--')) {
    throw new Error(
      `${what} 不能以 -- 开头（会被 Python 的 argparse 当成新选项解析）：` +
      `"${value.slice(0, 60)}"`,
    )
  }
}

// K: 只拦「多条命令 / 重定向 / 替换」这类会改变执行语义的字符。
// 注意：这不是完整的 shell 防护 —— 真正的防护是 Python 侧不用 shell=True。
// 这里只做「手滑和意外」的提醒，拦截范围有限。
const JUDGE_DANGER = [
  ';', '&&', '||', '|', '&', '>', '<', '`', '$(', '${', '\n', '\r',
]

/**
 * K: 检查 judge 命令模板里没有明显的 shell 元字符。
 *
 * 为什么：judge 最终走 run_many.py 的 subprocess.run(shell=True)（已确认 L214），
 * 插件层拦不住 Python 怎么执行，但可以在进 Python 之前先挡一道。
 * 不是完整防护（判断不了合法用法里的管道），是给意外/手滑一个提醒。
 */
export function checkJudgeTemplate(cmd) {
  if (typeof cmd !== 'string') return
  const hit = JUDGE_DANGER.filter((ch) => cmd.includes(ch))
  if (hit.length > 0) {
    throw new Error(
      `judge 模板里出现了 shell 元字符 ${JSON.stringify(hit)}：` +
      `"${cmd.slice(0, 80)}"。这个模板会以 shell=True 执行，` +
      '请只写"程序 + 参数"，不要拼多条命令。',
    )
  }
}
