/**
 * dsh-orch —— 多模型编排插件
 *
 * 把编排系统的四个能力暴露成 agent 工具：
 *   orch_dispatch  派活给一个指定模型，返回它的原话
 *   orch_review    审阅回路：A 写 → B 审 → 意见回灌 A（最多 N 轮）
 *   orch_check     六步检查链（preflight / impl_usable / discrimination / subtle / coverage / branch）
 *   orch_pipeline  完整 pipeline（检查链 + schema 校验），返回结构化 CheckReport
 *
 * 实现方式：这些能力在 python/ 目录的脚本里，
 * 插件只负责用 execFile 调它们，把 stdout 拿回来。
 *
 * 为什么不在 JS 里重写：Python 那边的检查链已经验证过（13/13 终态、9/9 隔离、11/11 schema、
 * 三道 pipeline 全 PASS），重写一遍等于把验证作废。
 */

import { execFile } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import fs from 'node:fs'

// ---------------------------------------------------------------------------
// 路径解析：能探测的探测，不能探测的读配置
//
// 设计要求（2026-11-27）：
//   「这里面所有的都是槽位，而不是固定的。
//     因为如果我们把它放到其他环境里面去，或者是其他人用的话，就会出问题。」
//
// 所以解析顺序是：
//   ① 环境变量（DSH_ORCH_DIR / DSH_ORCH_PYTHON）—— 显式指定最优先
//   ② ~/.dsh/orch-config.json 里的 paths.orchestrator / paths.python
//   ③ 从插件自己的位置推断（找相邻的 orchestrator 目录）
//   ④ 最后才是本机默认值（只作最后兜底，不再是唯一出路）
//
// 解析不出来时不静默失败 —— 报一个能看懂的错误。
// ---------------------------------------------------------------------------

import os from 'node:os'

// 读某个岗位槽位里坐着谁（orch-config.json 的 slots.<name>.model）
function readSlotModel(name) {
  try {
    const cfg = readOrchConfig()
    const slot = (cfg.slots || {})[name] || {}
    return slot.model || null
  } catch (e) {
    return null
  }
}

function readOrchConfig() {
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

function resolveOrchDir() {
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
  //    插件结构：dsh-orch/lib/index.js + dsh-orch/python/*.py
  //    所以从 lib/ 往上一级就是包根，再进 python/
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
  //    （以前退回 D:\VerityCompat\tmp\orchestrator，在别人的机器上必然失败，
  //     而且报错是「找不到文件」，看不出是路径解析的问题）
  return ''
}

function resolvePython() {
  // ① 环境变量
  if (process.env.DSH_ORCH_PYTHON) return process.env.DSH_ORCH_PYTHON
  // ② 配置文件
  const fromCfg = (ORCH_CONFIG.paths || {}).python
  if (fromCfg && fs.existsSync(fromCfg)) return fromCfg
  // ③ 常见位置（Windows 优先）
  const home = os.homedir()
  const guesses = [
    path.join(home, '.dsh', 'tools', 'python313', 'python.exe'),
    path.join(home, 'AppData', 'Local', 'Programs', 'Python', 'Python313', 'python.exe'),
    path.join(home, 'AppData', 'Local', 'Programs', 'Python', 'Python312', 'python.exe'),
    'python.exe',
    'python',
  ]
  for (const g of guesses) {
    try {
      if (!g.includes(path.sep) || fs.existsSync(g)) return g
    } catch (e) { /* ignore */ }
  }
  return 'python'
}

const ORCH_DIR = resolveOrchDir()
const PYTHON = resolvePython()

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

const ENV_PROBLEMS = checkOrchEnv()

const DEFAULT_TIMEOUT_MS = 10 * 60 * 1000

// ---------------------------------------------------------------------------
// 工具函数
// ---------------------------------------------------------------------------

/** 跑一个子进程，返回 { code, stdout, stderr } */
function runProcess(argv, opts = {}) {
  return new Promise((resolve, reject) => {
    // 外部取消标记：用来区分「超时被杀」和「我们主动取消」
    let abortedByUs = false
    const onAbort = () => {
      abortedByUs = true
      try { child.kill() } catch { /* ignore */ }
    }
    const cleanup = () => {
      if (opts.signal) {
        try { opts.signal.removeEventListener('abort', onAbort) } catch { /* ignore */ }
      }
    }

    const child = execFile(
      argv[0],
      argv.slice(1),
      {
        cwd: opts.cwd || ORCH_DIR,
        timeout: opts.timeoutMs || DEFAULT_TIMEOUT_MS,
        maxBuffer: 16 * 1024 * 1024,
        env: {
          ...process.env,
          PYTHONIOENCODING: 'utf-8',
          PYTHONUTF8: '1',
          // 清掉代理：国内 provider 直连。四种常见拼法都清，
          // 另外 ALL_PROXY / NO_PROXY 也清——不然它们仍会从 process.env 漏进来
          HTTP_PROXY: '',
          HTTPS_PROXY: '',
          http_proxy: '',
          https_proxy: '',
          ALL_PROXY: '',
          all_proxy: '',
          NO_PROXY: '',
          no_proxy: '',
          ...(opts.env || {}),
        },
        windowsHide: true,
      },
      (err, stdout, stderr) => {
        cleanup()
        const base = { stdout: stdout || '', stderr: stderr || '' }
        if (!err) {
          resolve({ ...base, code: 0, timedOut: false, bufferOverflow: false, aborted: false })
          return
        }
        if (typeof err.code === 'number') {
          // 子进程正常退出，只是退出码非 0
          resolve({ ...base, code: err.code, timedOut: false, bufferOverflow: false, aborted: false })
          return
        }
        // err.code 不是数字：可能是超时被杀 / maxBuffer 超限 / 外部取消 / 真的启动失败。
        // 实测（2026-11-27）：
        //   超时       → err.code = null,  err.killed = true, err.signal = 'SIGTERM'
        //   maxBuffer  → err.code = 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER'
        //   外部 kill  → err.killed = true
        //   启动失败    → err.code = 'ENOENT' 等，err.signal 为 undefined
        const isBuffer = err.code === 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER'
        const isKilled = err.killed === true || err.signal === 'SIGTERM' || err.signal === 'SIGKILL'
        if (isBuffer || isKilled) {
          // 「跑起来了但没跑完」——已有输出照常交出去，由 finishProcess 决定怎么呈现
          resolve({
            ...base,
            code: -1,
            timedOut: isKilled && !abortedByUs,
            bufferOverflow: isBuffer,
            aborted: abortedByUs,
          })
          return
        }
        // 真正的启动失败（找不到 python / ENOENT 等）
        reject(new Error(`启动失败: ${err.message}`))
      },
    )

    if (opts.signal) {
      if (opts.signal.aborted) onAbort()
      else opts.signal.addEventListener('abort', onAbort, { once: true })
    }
  })
}

/**
 * 统一收尾：退出码 + 输出。
 *
 * 为什么不能只看 stdout：Python 以非零码退出、但已打印半截 stdout 时，
 * 「有输出」会被误判成「成功」，把半截结果当完整结果交出去。
 *
 * 各脚本退出码语义（逐个查过源码，2026-11-27）：
 *   review_loop.py   0=完成  2=参数错  3=有效终态(未解决)
 *   run_pipeline.py  0=通过  1=检查不通过      ← 1 是正常结果
 *   orch_agent.py    0=完成  1=llm_error       ← 1 是合法终态：报告已打印、记录已落盘
 *   run_many.py      0=完成  2=参数错
 *   orch_route.py    0=有推荐 1=无推荐          ← 1 是正常结果
 *
 * 超时 / 输出超限不抛错：那种情况进程已经跑起来了，stdout 里是真实的部分结果
 * （比如 orch_agent 跑满 29 分钟、完成 38 轮），抛错等于把那些全丢掉。
 * 改成「返回部分结果 + [TIMEOUT] 标记」，让调用方自己判断够不够用。
 */
function finishProcess(r, options) {
  // 对象参数：位置参数太容易传错（label/okCodes 顺序反了不会报错，但逻辑全错）
  if (options === null || typeof options !== 'object' || Array.isArray(options)) {
    throw new Error('finishProcess 第二个参数必须是对象 { label, okCodes?, json? }')
  }
  const { label, okCodes = [0], json = false } = options
  if (typeof label !== 'string' || label === '') {
    throw new Error('finishProcess 需要 label（脚本名，用于错误消息）')
  }
  if (!Array.isArray(okCodes) || okCodes.length === 0) {
    throw new Error('finishProcess 的 okCodes 必须是非空数组')
  }
  const out = (r.stdout || '').trim()
  const err = (r.stderr || '').trim()

  // ① 超时 / 输出超限：返回部分结果，不抛
  if (r.timedOut || r.bufferOverflow) {
    const tag = r.timedOut ? 'TIMEOUT' : 'BUFFER_OVERFLOW'
    const why = r.timedOut
      ? '跑满时间上限被杀'
      : '输出超过 maxBuffer 上限被截断'
    const body = out || err || '（没有任何输出）'
    return `[${tag}] ${label} ${why}，以下是已经产出的部分结果：\n` + body
  }
  if (r.aborted) {
    throw new Error(`${label} 被取消（调用方主动中断）`)
  }

  // ② 退出码不在允许列表
  if (!okCodes.includes(r.code)) {
    const detail = err || out || '（无任何输出）'
    throw new Error(
      `${label} 退出码 ${r.code}（允许 ${okCodes.join('/')}）: ${detail.slice(0, 600)}`,
    )
  }

  // ③ 退出码合法，但 stdout 和 stderr 都是空的 —— 这才是真没结果
  //    注意：不能用 `!out && err`，那会误伤「结果写在 stderr」的正常脚本
  if (!out && !err) {
    throw new Error(`${label} 退出码 ${r.code} 但没有任何输出`)
  }

  // ④ JSON 模式：只返回 stdout，一个字符都不掺。
  //    stderr 是诊断日志，拼进去会让 JSON 解析失败（上一版我写错过一次）。
  //    也不回退 stderr —— 那不是 JSON，交出去只会让调用方解析失败得更晚。
  //    stdout 为空就是有问题，明确报错。
  if (json) {
    if (!out) {
      throw new Error(
        `${label} 声明了 --json 但 stdout 为空（退出码 ${r.code}）`
        + (err ? `，stderr 有内容: ${err.slice(0, 300)}` : ''),
      )
    }
    return out
  }
  // 默认：stdout 为主，stderr 附在后面
  return out ? (err ? `${out}\n[stderr] ${err.slice(0, 500)}` : out) : err
}

/** 调 llm_chat.py 问一个模型，返回原文 */
async function askModel({ provider, model, prompt, system, maxTokens, signal }) {
  // 路径优先取环境变量，缺了用绝对路径兜底。
  // （原来上面还有一行按相对路径算的 ORCH_DIR/../../.dsh/tools/llm_chat.py，
  //   算出来是 D:\VerityCompat\.dsh\... 这个不存在的路径，而且下一行立刻被覆盖——
  //   纯死代码，已删除。）
  // G 的同源漏洞：askModel 被 orch_many / orch_agent 间接调用时，
  // prompt 以 `--` 开头同样会劫持 argparse。这里补上检查。
  requireNotOption(prompt, 'prompt')
  if (system) requireNotOption(system, 'system')

  const llmChat = process.env.DSH_LLM_CHAT
    // 不写死开发机路径（2026-11-27 修）：用 DSH_HOME 推导，
    // DSH 自带这个文件。别人机器上空着 $DSH_HOME 也能算出来。
    || path.join(process.env.DSH_HOME || path.join(os.homedir(), '.dsh'),
                 'tools', 'llm_chat.py')
  const args = [PYTHON, llmChat]

  args.push('--provider', provider, '--model', model)
  // 用 ?? 不用 ||：显式传 0 时不能悄悄换成默认值
  args.push('--max-tokens', String(maxTokens ?? 2000))
  if (system) args.push('--system', system)
  args.push('--ask', prompt)

  const r = await runProcess(args, { signal, timeoutMs: 6 * 60 * 1000 })
  const out = (r.stdout || '').trim()
  const err = (r.stderr || '').trim()
  // 部分结果最多交这么多，不然流式输出真的可能把调用方上下文撑爆
  const PARTIAL_CAP = 10000

  // llm_chat.py 的退出码（查过源码，2026-11-27）：
  //   0 = 成功  1 = API 调用失败  2 = 参数错
  // 错误一律打到 stderr，格式是 `ERR <原因>`。
  if (r.timedOut || r.bufferOverflow) {
    // 超时 / 输出超限都不抛错：流式输出可能已经拿到大半，丢掉可惜
    const raw = out || err
    const cut = raw.length > PARTIAL_CAP
    const tag = r.timedOut ? 'TIMEOUT' : 'BUFFER_OVERFLOW'
    return `[${tag}] ${model} 未跑完，以下是已经拿到的部分回复`
      + (cut ? `（前 ${PARTIAL_CAP} 字，共 ${raw.length} 字）：\n` : '：\n')
      + raw.slice(0, PARTIAL_CAP)
      + (cut ? '\n...（后面还有，已截断）' : '')
  }
  if (r.aborted) {
    throw new Error(`${model} 调用被取消`)
  }
  if (r.code !== 0) {
    const detail = err || out || '（无输出）'
    throw new Error(`${model} 调用失败（退出码 ${r.code}）: ${detail.slice(0, 500)}`)
  }
  if (!out) {
    throw new Error(`${model} 无输出（退出码 0）: ${err.slice(0, 300) || '（stderr 也是空的）'}`)
  }
  return out
}

/**
 * 数值参数的有限性 + 范围校验。
 *
 * 为什么：`Math.min(NaN, x)` 还是 NaN，`timeout: NaN` 会让 execFile 行为未定义；
 * 负数会让 Python 侧倒计时立刻结束。这些在传参时拦，比等 Python 报错清楚。
 */
function assertNumber(value, what, { min = 0, max = Number.MAX_SAFE_INTEGER, integer = false } = {}) {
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

/** 把 "provider:model" 拆开；不写 provider 时按模型名猜 */
/**
 * 拆分 "provider:model"。
 *
 * @param spec           模型标识
 * @param unknownPrefixes 可选：传一个 Set 进来，没认出来的前缀会被记进去。
 *                        必须由调用方自己 new，**不能用模块级共享的** ——
 *                        并发两个 orch_dispatch 时，一个会清掉另一个的记录。
 */
function splitModel(spec, unknownPrefixes) {
  if (spec.includes(':')) {
    const parts = spec.split(':')
    if (parts.length !== 2 || parts[0] === '' || parts[1] === '') {
      throw new Error(
        `模型标识格式错误，应为 "provider:model"（两边都不能空、只能一个冒号）: "${spec}"`,
      )
    }
    return { provider: parts[0], model: parts[1] }
  }
  const m = spec.toLowerCase()
  // 只认前缀。用 includes 的话，deepseek-opus-tuned / glm-fable-lite
  // 这类名字会被误送 provider，报的还是「模型不存在」这种误导性错误。
  if (m.startsWith('claude') || m.startsWith('opus') || m.startsWith('fable')) {
    return { provider: 'provider', model: spec }
  }
  if (m.startsWith('glm')) return { provider: 'glm', model: spec }
  if (m.startsWith('deepseek')) return { provider: 'deepseek', model: spec }
  if (m.startsWith('gemini')) return { provider: 'gemini', model: spec }
  if (m.startsWith('qwen')) return { provider: 'qwen', model: spec }
  // gpt-* 本来就是 provider 家的主力，算已知，不该报警
  if (m.startsWith('gpt')) return { provider: 'provider', model: spec }
  // 兜底：不认识的都送 provider，但记下来提醒一句 ——
  // 否则用户只会看到 provider 返回的「模型不存在」，
  // 不知道为什么 gemini / qwen / yi 这些被送去了 OpenAI
  if (unknownPrefixes instanceof Set) unknownPrefixes.add(m.split('-')[0])
  return { provider: 'provider', model: spec }
}

/** 校验被测文件/测试文件是否存在，给出可操作的错误 */
function requireFile(baseDir, rel, what) {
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
function requireNotOption(value, what) {
  if (typeof value !== 'string') return
  if (value.trimStart().startsWith('--')) {
    throw new Error(
      `${what} 不能以 -- 开头（会被 Python 的 argparse 当成新选项解析）：` +
      `"${value.slice(0, 60)}"`,
    )
  }
}

/**
 * K: 检查 judge 命令模板里没有明显的 shell 元字符。
 *
 * 为什么：judge 最终走 run_many.py 的 subprocess.run(shell=True)（已确认 L214），
 * 插件层拦不住 Python 怎么执行，但可以在进 Python 之前先挡一道。
 * 不是完整防护（判断不了合法用法里的管道），是给意外/手滑一个提醒。
 */
// 只拦「多条命令 / 重定向 / 替换」这类会改变执行语义的字符。
// 注意：这不是完整的 shell 防护 —— 真正的防护是 Python 侧不用 shell=True。
// 这里只做「手滑和意外」的提醒，拦截范围有限。
const JUDGE_DANGER = [
  ';', '&&', '||', '|', '&', '>', '<', '`', '$(', '${', '\n', '\r',
]
function checkJudgeTemplate(cmd) {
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

// ---------------------------------------------------------------------------
// 插件入口
// ---------------------------------------------------------------------------

export default {
  name: 'dsh-orch',

  apply(ctx) {
    // ctx.tools 需要先 inject 才能用（Cordis 的服务依赖机制）
    ctx.inject(['tools'], (scope) => {
      try {
        registerAllTools(scope)
      } catch (e) {
        // 把「哪个工具、什么原因」说清楚。
        // 不要在这里吞掉 —— 让 cordis 把插件标记为加载失败，
        // 用户才能知道「哦，是这个插件没起来」，而不是「工具神秘消失」。
        const name = e?.toolName ? `（做 ${e.toolName} 时）` : ''
        throw new Error(
          `[dsh-orch] 注册工具失败${name}：${e?.message || e}\n`
          + '  这不是你调用错了 —— 是插件加载阶段就失败了。\n'
          + '  排查：python orch_setup.py（会检查环境）或 python orch_doctor.py'
        )
      }
    })
  },
}

function registerAllTools(ctx) {
  // ---- 环境检查：有问题就 throw，不要静默注册 ----
  //
  // 为什么 throw 而不是 console.warn（2026-11-28 改）：
  //   这三项（ORCH_DIR / orch_agent.py / PYTHON）任何一项失败，
  //   11 个工具全都跑不了。原来只 warn 进 boot.log，
  //   用户在界面上看到的是「插件装好了但工具一个都没有」，
  //   然后开始怀疑是插件坏了、是 DSH 坏了、是自己装错了。
  //
  //   throw 之后 cordis 会把插件标记为加载失败，
  //   用户能在插件列表/日志里直接看到「dsh-orch 加载失败：<原因>」。
  if (ENV_PROBLEMS.length) {
    const msg = 'dsh-orch 环境检查失败，工具没有注册：\n'
      + ENV_PROBLEMS.map((m, i) => `  ${i + 1}. ${m}`).join('\n')
      + '\n\n这三项任何一项失败，11 个工具都跑不了 —— 所以这里直接拒绝加载，'
      + '\n而不是注册一堆调用时才失败的壳。'
    throw new Error(msg)
  }
    const labDefault = process.env.DSH_ORCH_LAB || path.join(ORCH_DIR, 'lab')

    // -----------------------------------------------------------------
    // 1. orch_dispatch —— 派活给一个模型
    // -----------------------------------------------------------------
    ctx.tools.register({
      name: 'orch_dispatch',
      description:
        "【我要做什么 → 用哪个工具】（省略 orch_ 前缀）\n"
        + "\n"
        + "  要一句话的判断/建议/挑错，不碰文件      → dispatch   （纯问答，最轻）\n"
        + "  让它在目录里把活干完，不验证对不对      → agent      （多轮读写执行）\n"
        + "  让它干完，并且告诉我到底行不行          → deliver    （★ 默认推荐：带验收）\n"
        + "  写代码 + 跑测试 + 另一模型审 + 迭代修    → review     （A/B 迭代）\n"
        + "  只让模型读代码说对不对，不跑测试        → gate       （评审员，新会话）\n"
        + "  同一任务给多个模型，比谁做得好          → many       （各拿独立目录）\n"
        + "  只想知道这活该派给谁                    → route      （只推荐，不执行）\n"
        + "  管模型清单 / 跑探针 / 写评估            → models     （注册表）\n"
        + "  检查「这份实现配这份测试」合不合格        → check（快）/ pipeline（全，带覆盖率）\n"
        + "\n"
        + "【三条最常见的路径】\n"
        + "  · 改文件并确认改对了 → deliver（task + model + workdir + verify）\n"
        + "  · 只想问一句 → dispatch（prompt，model 可省，走 executor 槽位）\n"
        + "  · 拿到别人的代码想验一遍 → gate（读代码判对错）或 check（跑测试）\n"
        + "\n"
        + "【区分 exec 的两个】agent 会读写执行但不管对不对；deliver 会跑你给的验收命令并给三态结论。\n"
        + "  需要「到底行不行」的答案时用 deliver，不要用 agent。\n"
        + "\n"
        + "tool-calls.json 里有 11 个工具的完整可复制样例（examples/tool-calls.json）。",
      parameters: {
        model: {
          type: 'string',
          description: '模型标识。可以写 "provider:model"（如 provider:model），'
            + '也可以只写模型名让插件猜 provider。'
            + '**省略时用 orch-config.json 的 slots.executor**（默认是 DeepSeek）；'
            + '槽位也没有就报错，不会偷偷猜一个。',
        },
        prompt: {
          type: 'string',
          required: true,
          description: '要问它的完整问题。要给足上下文，不要只发一句“帮我写代码”。',
        },
        system: {
          type: 'string',
          description: '系统提示词（可选）。比如“你是严苛的代码评审，只列缺陷”。',
        },
        maxTokens: {
          type: 'number',
          description: '最大输出 token，默认 2000。',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args, exec) {

        exec.signal.throwIfAborted()
        const unknownPrefixes = new Set()             // J：局部，并发互不污染

        // model 可以省略：省略时读 executor 槽位（orch-config.json 的 slots.executor）
        let modelSpec = args.model
        if (!modelSpec) {
          modelSpec = readSlotModel('executor')
          if (!modelSpec) {
            return [{
              type: 'text',
              text: '没有指定 model，而且 orch-config.json 里也没有 slots.executor。\n'
                + '两种解法：① 显式传 model（如 provider:model）'
                + ' ② 在面板的「岗位」页给 executor 槽位指定一个模型。',
            }]
          }
        }
        const { provider, model } = splitModel(modelSpec, unknownPrefixes)
        requireNotOption(args.prompt, 'prompt')       // G
        const text = await askModel({
          provider,
          model,
          prompt: args.prompt,
          system: args.system,
          maxTokens: args.maxTokens,
          signal: exec.signal,
        })
        // J：模型名前缀没认出来时提醒一句——否则用户只会看到「模型不存在」
        if (unknownPrefixes.size > 0) {
          return text + `\n\n[提示] 模型名前缀 ${JSON.stringify([...unknownPrefixes])} `
            + '没认出来，默认按 provider 发送。如果实际不在这家，'
            + '请写成 `provider:model` 明确指定（例如 gemini:xxx、qwen:xxx）。'
        }
        return text
      },
    })

    // -----------------------------------------------------------------
    // 2. orch_review —— 审阅回路
    // -----------------------------------------------------------------
    ctx.tools.register({
      name: 'orch_review',
      description:
        '什么时候用：需要模型写代码、跑测试，再由另一模型独立审阅并迭代时，用这个审阅回路（最多 N 轮）。'
        + '需要提供一个测试文件（裁判）和一个被测模块名。'
        + '返回：终态（complete / unresolved / INVALID_JUDGE / protocol_error）+ 轮数 + 事件流路径。',
      parameters: {
        task: {
          type: 'string',
          required: true,
          description: '任务描述（写清楚规格、边界、错误处理——这直接决定第一轮能不能过）。',
        },
        test: {
          type: 'string',
          required: true,
          description: '测试文件（相对 lab 目录，或绝对路径）。必须是能跑的 unittest 文件。',
        },
        impl: {
          type: 'string',
          description: '被测模块名，默认 add。支持 "project.utils" 这种点形式。',
        },
        aModel: {
          type: 'string',
          description: '写代码的模型，默认 provider:model。',
        },
        bModel: {
          type: 'string',
          description: '审阅的模型，默认 provider:strong-model。',
        },
        rounds: {
          type: 'number',
          description: '最多几轮，默认 3。',
        },
        lab: {
          type: 'string',
          description: '工作目录，默认 orchestrator/lab。',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args, exec) {
        exec.signal.throwIfAborted()
        const lab = args.lab || labDefault
        requireNotOption(args.task, 'task')          // G
        requireFile(lab, args.test, '测试文件')       // F
        // G 的补充：这些也会进 argparse，以 -- 开头同样会劫持
        requireNotOption(args.impl, 'impl')
        requireNotOption(args.aModel, 'aModel')
        requireNotOption(args.bModel, 'bModel')
        assertNumber(args.rounds, 'rounds', { min: 1, max: 50, integer: true })
        const argv = [
          PYTHON,
          path.join(ORCH_DIR, 'review_loop.py'),
          '--task', args.task,
          '--test', args.test,
          '--impl', args.impl || 'add',
          '--a', args.aModel || 'provider:model',
          '--b', args.bModel || 'provider:strong-model',
          '--rounds', String(args.rounds ?? 3),
          '--tag', `plug-${Date.now()}`,
        ]
        const r = await runProcess(argv, {
          signal: exec.signal,
          env: { ORCH_LAB: lab, ORCH_OUT: ORCH_DIR },
        })
        return finishProcess(r, { label: 'review_loop', okCodes: [0, 3] })   // 3 = 有效终态（未解决）
      },
    })

    // -----------------------------------------------------------------
    // 3. orch_check / orch_pipeline —— 检查链
    // -----------------------------------------------------------------
    const checkParams = {
      test: {
        type: 'string',
        required: true,
        description: '测试文件（相对 lab 目录，或绝对路径）。',
      },
      impl: {
        type: 'string',
        description: '被测模块名，默认 add。支持 "project.utils" 这种点形式。',
      },
      lab: {
        type: 'string',
        description: '工作目录，默认 orchestrator/lab。',
      },
      json: {
        type: 'boolean',
        description: 'true 时只返回 JSON 报告（给程序读），false 时返回可读摘要。',
      },
    }

    const makeCheckTool = (toolName, description, needRegisterSteps) => ({
      name: toolName,
      description,
      parameters: checkParams,
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args, exec) {
        exec.signal.throwIfAborted()
        const lab = args.lab || labDefault
        const argv = [
          PYTHON,
          path.join(ORCH_DIR, 'run_pipeline.py'),
          '--test', args.test,
          '--impl', args.impl || 'add',
          '--lab', lab,
        ]
        if (needRegisterSteps) argv.push('--full')
        if (args.json) argv.push('--json')

        // F：提前查文件，给出可操作的中文错误，而不是等 Python 抛栈回溯
        requireFile(lab, args.test, '测试文件')

        const r = await runProcess(argv, {
          signal: exec.signal,
          env: { ORCH_OUT: ORCH_DIR },
        })
        // 1 = 检查不通过，是正常结果；--json 时保持纯 stdout 别被 stderr 破坏
        return finishProcess(r, { label: 'run_pipeline', okCodes: [0, 1], json: args.json === true })
      },
    })

    ctx.tools.register(makeCheckTool(
      'orch_check',
      '快速检查（三步）：preflight（测试语法+有断言+真的 import 了被测模块）+ '
      + 'impl_usable（被测代码能编译能导入）+ discrimination（空实现必须红、哑实现必须产生失败）。'
      + '适合每轮改完立刻验一下，比较快。',
      false,
    ))

    ctx.tools.register(makeCheckTool(
      'orch_pipeline',
      '检查「这份实现配这份测试」合不合格。分五步，但**不是每次都跑全**：'
      + '①②③ 每轮都跑：preflight（测试语法+有断言）+ impl_usable（实现能导入）'
      + '+ discrimination（空实现必须红、哑实现必须失败）。'
      + '④⑤ 只在「题目注册 / 测试变更」时跑：subtle（五种错误变体）+ coverage/branch。'
      + '⚠ subtle 那一步的「五种变体」是针对特定题型硬编码的'
      + '（当前只覆盖 parse_duration 那类时间解析题），换别的题型这一步不适用，别指望它。'
      + '不加 full 时只跑 ①②③（快）；加 full 才强制跑全部五步。',
      true,
    ))

    // -----------------------------------------------------------------
    // 4. orch_agent —— 带工具的 agent 循环（多轮迭代）
    // -----------------------------------------------------------------
    ctx.tools.register({
      name: 'orch_agent',
      description:
        '通用 agent 循环：给模型 5 个工具（read_file / write_file / list_dir / run_cmd / see_image），'
        + '让它在指定工作目录里自己读文件、自己写、自己跑命令，多轮迭代直到轮数/时间/token 用完。'
        + '和 orch_dispatch 的区别：dispatch 只能一问一答，agent 能真正干活（读规则→写代码→编译→跑测试→迭代）。'
        + '适合：让模型在真实项目里完成一个多步任务、复刻比赛式的迭代过程。',
      parameters: {
        model: {
          type: 'string',
          required: true,
          description: '模型标识，如 "your-model" 或 "provider:model"。',
        },
        task: {
          type: 'string',
          required: true,
          description: '任务描述（作为 system prompt 发给它）。写清目标、约束、可用工具、交付物。',
        },
        workdir: {
          type: 'string',
          required: true,
          description: '工作目录（模型只能在这里读写；路径越界会被拒）。',
        },
        maxRounds: {
          type: 'number',
          description: '最多几轮，默认 40。',
        },
        maxSeconds: {
          type: 'number',
          description: '最多多少秒，默认 1800（30 分钟）。',
        },
        maxTokens: {
          type: 'number',
          description: '输入+输出 token 上限，默认 900000。',
        },
        minSeconds: {
          type: 'number',
          description: '最少跑多少秒。没到时间就说 done 会被推回去继续（官方比赛"做满才许交卷"）。默认 0 = 不限制。',
        },
        maxNudges: {
          type: 'number',
          description: '最多推回去几次，默认 5（防止模型一直说 done 导致死循环）。',
        },
        resume: {
          type: 'boolean',
          description: '从上次的状态文件继续跑（中断后不用从头再来）。默认 false。',
        },
        allow: {
          type: 'string',
          description: '允许 run_cmd 执行的命令前缀，逗号分隔，默认 "python,g++,gcc,node"。',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args, exec) {
        exec.signal.throwIfAborted()
        const workdir = path.isAbsolute(args.workdir)
          ? args.workdir
          : path.join(ORCH_DIR, args.workdir)
        if (!fs.existsSync(workdir)) {
          throw new Error(`工作目录不存在: ${workdir}`)
        }
        requireNotOption(args.task, 'task')          // G
        requireNotOption(args.model, 'model')
        assertNumber(args.maxRounds, 'maxRounds', { min: 1, max: 500, integer: true })
        assertNumber(args.maxSeconds, 'maxSeconds', { min: 1, max: 86400 })
        assertNumber(args.maxTokens, 'maxTokens', { min: 1, max: 100000000 })
        assertNumber(args.minSeconds, 'minSeconds', { min: 0, max: 86400 })
        assertNumber(args.maxNudges, 'maxNudges', { min: 0, max: 100, integer: true })
        const argv = [
          PYTHON,
          path.join(ORCH_DIR, 'orch_agent.py'),
          '--model', args.model,
          '--workdir', workdir,
          '--task', args.task,
          '--max-rounds', String(args.maxRounds ?? 40),
          '--max-seconds', String(args.maxSeconds ?? 1800),
          '--max-tokens', String(args.maxTokens ?? 900000),
          '--allow', args.allow || 'python,g++,gcc,node',
        ]
        if (args.minSeconds !== undefined) argv.push('--min-seconds', String(args.minSeconds))
        if (args.maxNudges !== undefined) argv.push('--max-nudges', String(args.maxNudges))
        if (args.resume) argv.push('--resume')
        const r = await runProcess(argv, {
          signal: exec.signal,
          timeoutMs: Math.min((args.maxSeconds ?? 1800) * 1000 + 120000, 3600000),
        })
        return finishProcess(r, { label: 'orch_agent', okCodes: [0, 1] })    // 1 = llm_error，合法终态
      },
    })

    // -----------------------------------------------------------------
    // 5. orch_many —— 并发派活给多个模型
    // -----------------------------------------------------------------
    ctx.tools.register({
      name: 'orch_many',
      description:
        '同一个任务并发派给多个模型：每个模型拿一份独立的工作目录副本（互不干扰），'
        + '并行跑完，最后出一张对比表（停止原因 / 轮数 / 用时 / token / 花费 / 产物大小）。'
        + '可选 judge：一个命令模板，{workdir} 会替换成各模型的工作目录，'
        + '从输出里抓 score= / 胜率 % 做客观打分并排名次。'
        + '适合：同一道题让几个模型各写一版，用客观量比强弱（相当于官方比赛的陪练）。',
      parameters: {
        task: {
          type: 'string',
          required: true,
          description: '任务描述（所有模型拿到同一份）。',
        },
        models: {
          type: 'string',
          required: true,
          description: '逗号分隔的模型列表，如 "your-model,your-model,your-strong-model"。',
        },
        outRoot: {
          type: 'string',
          required: true,
          description: '输出根目录（每个模型一个子目录）。',
        },
        base: {
          type: 'string',
          description: '基础工作目录：会复制给每个模型。不给就是空目录。',
        },
        maxRounds: {
          type: 'number',
          description: '每个模型最多几轮，默认 40。',
        },
        maxSeconds: {
          type: 'number',
          description: '每个模型最多多少秒，默认 1800。',
        },
        minSeconds: {
          type: 'number',
          description: '每个模型最少跑多少秒（没到不许收工），默认 0。',
        },
        judge: {
          type: 'string',
          description: '对比脚本命令模板，{workdir} 会被替换。例如 "python match.py duel player.cpp strong --games 40"。',
        },
        allow: {
          type: 'string',
          description: '允许 run_cmd 执行的命令前缀，默认 "python,g++,gcc"。',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args, exec) {

        exec.signal.throwIfAborted()
        const outRoot = path.isAbsolute(args.outRoot)
          ? args.outRoot
          : path.join(ORCH_DIR, args.outRoot)
        requireNotOption(args.task, 'task')          // G
        requireNotOption(args.models, 'models')
        if (args.judge) checkJudgeTemplate(args.judge)  // K
        assertNumber(args.maxRounds, 'maxRounds', { min: 1, max: 500, integer: true })
        assertNumber(args.maxSeconds, 'maxSeconds', { min: 1, max: 86400 })
        assertNumber(args.minSeconds, 'minSeconds', { min: 0, max: 86400 })
        // base 不存在时，所有模型都会在第 0 轮复制失败 —— 提前拦
        if (args.base) {
          const basePath = path.isAbsolute(args.base)
            ? args.base : path.join(ORCH_DIR, args.base)
          if (!fs.existsSync(basePath)) {
            throw new Error(`基础工作目录不存在: ${basePath}`)
          }
        }
        const argv = [
          PYTHON,
          path.join(ORCH_DIR, 'run_many.py'),
          '--task', args.task,
          '--models', args.models,
          '--out-root', outRoot,
          '--max-rounds', String(args.maxRounds ?? 40),
          '--max-seconds', String(args.maxSeconds ?? 1800),
          '--allow', args.allow || 'python,g++,gcc',
        ]
        if (args.base) {
          argv.push('--base', path.isAbsolute(args.base)
            ? args.base : path.join(ORCH_DIR, args.base))
        }
        if (args.minSeconds !== undefined) argv.push('--min-seconds', String(args.minSeconds))
        if (args.judge) argv.push('--judge', args.judge)

        const r = await runProcess(argv, {
          signal: exec.signal,
          timeoutMs: Math.min((args.maxSeconds ?? 1800) * 1000 + 600000, 7200000),
        })
        return finishProcess(r, { label: 'run_many', okCodes: [0] })  // run_many.py 只有 0 是成功，2 是参数错
      },
    })

    // -----------------------------------------------------------------
    // 5.5 orch_models —— 模型注册表（主持人评估 / 归档）
    //
    // 为什么要有这个工具，而不是只在 AGENTS.md 里写一句「记得评估」：
    //   写提示层的规矩，AI 可以不理；写成工具，AI 要用模型就必须面对它。
    //   这就是「把职责变成流程」的落点 —— 流程在代码里，不在记忆里。
    // -----------------------------------------------------------------
    ctx.tools.register({
      name: 'orch_models',
      description:
        "什么时候用：要查看模型用途、定位异常或修正自动评估时，用模型注册表；不是新增模型后的必做人工流程。\n"
        + "新模型加入 → 插件自动跑探针 → 自动生成位置、用途和评论 → 自动保存到注册表。正常完成后可直接查看使用，无需手动确认或另做保存动作。\n"
        + "若探针未跑起来或老条目缺评论 → pending 列出异常；修复配置/连接问题后可 probe 补测，缺评论可 review 补写。\n"
        + "\n"
        + "action 怎么选：\n"
        + "· list：看全部模型（内置 + 自定义），返回位置、用途和评论。调用：{\"action\":\"list\"}。\n"
        + "· pending：只列异常（探针没跑起来 / 老条目缺评论），正常应为空；不是所有新模型的待办清单。调用：{\"action\":\"pending\"}。\n"
        + "· probe：自动评估的位置明显不对、想重测时用，也可在异常修复后补测；需 action、provider、model，返回探针结果。\n"
        + "· review：自动评论说得不准、想修改时用，也可补老条目评论；需 action、provider、model、comment，可加 position / useFor / strengths / weaknesses。保存评估，不重跑探针。\n"
        + "comment 要写清什么情况该用、什么情况别用及具体限制，不要只贴标签。\n"
        + "位置：expert（能判断能挑错）/ expert_dirty（短答行，长文要筛）/ worker（按规格执行）/ weak（只能机械活）/ broken（不可用）/ unusable（配置问题）。",
      parameters: {
        action: {
          type: 'string',
          required: true,
          enum: ['list', 'pending', 'probe', 'review'],
          description: '要做什么。',
        },
        provider: {
          type: 'string',
          description: 'provider 名（provider / provider / glm / 自定义的）。probe 和 review 必填。',
        },
        model: {
          type: 'string',
          description: '模型 ID（如 your-model）。probe 和 review 必填。',
        },
        position: {
          type: 'string',
          enum: ['expert', 'expert_dirty', 'worker', 'weak', 'broken', 'unusable'],
          description: 'review 时给的位置。',
        },
        comment: {
          type: 'string',
          description: 'review 时的人类评论（一段话，不是标签）。**review 必填**。',
        },
        useFor: {
          type: 'string',
          description: 'review 时：拿它干什么（一句话）。',
        },
        strengths: {
          type: 'string',
          description: 'review 时：擅长什么，逗号分隔。',
        },
        weaknesses: {
          type: 'string',
          description: 'review 时：不适合什么 / 有什么坑，逗号分隔。',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args, exec) {
        exec.signal.throwIfAborted()
        const action = String(args.action || 'list')

        // 查清单 / 查待评估 —— 直接跑 python
        if (action === 'list' || action === 'pending') {
          const r = await runProcess([PYTHON, path.join(ORCH_DIR, 'orch_models.py'), action], {
            signal: exec.signal,
            timeoutMs: 60000,
          })
          return finishProcess(r, { label: 'orch_models_' + action, okCodes: [0] })
        }

        // 跑探针
        if (action === 'probe') {
          requireNotOption(args.provider, 'provider')
          requireNotOption(args.model, 'model')
          const r = await runProcess([
            PYTHON,
            path.join(ORCH_DIR, 'orch_probe.py'),
            '--provider', args.provider,
            '--model', args.model,
          ], { signal: exec.signal, timeoutMs: 900000 })   // 探针要跑 5 个题，给足时间
          return finishProcess(r, { label: 'orch_probe', okCodes: [0] })
        }

        // 写评估
        if (action === 'review') {
          requireNotOption(args.provider, 'provider')
          requireNotOption(args.model, 'model')
          if (!args.comment) {
            return [{
              type: 'text',
              text: 'review 必须给 comment。\n'
                + '写「什么情况该用它、什么情况别用、有什么坑」—— 一段人话。\n'
                + '判据：没参与过的会话读完能决定该不该用。只贴标签不算数。',
            }]
          }
          const argv = [
            PYTHON,
            path.join(ORCH_DIR, 'orch_models.py'),
            'review',
            '--provider', args.provider,
            '--model', args.model,
            '--comment', args.comment,
          ]
          if (args.position) argv.push('--position', args.position)
          if (args.useFor) argv.push('--use-for', args.useFor)
          if (args.strengths) argv.push('--strengths', args.strengths)
          if (args.weaknesses) argv.push('--weaknesses', args.weaknesses)

          const r = await runProcess(argv, { signal: exec.signal, timeoutMs: 60000 })
          return finishProcess(r, { label: 'orch_review_model', okCodes: [0, 1] })
        }

        return [{ type: 'text', text: '未知 action：' + action }]
      },
    })

    // -----------------------------------------------------------------
    // 5.7 orch_gate —— 评审员（门卫）
    //
    // 设计依据（2026-11-27）：
    //   「靠流程来让 AI 知道要干什么事情，而不是全部都机械地来做。
    //     评审员本来每次都是一个新的对话。
    //     他在干这件事情之前，他就有提示词告诉他他要干的事情是什么。」
    //
    // 所以这个工具不判断任何东西 —— 它做的是：
    //   起一个新会话，把 GATEKEEPER-PROMPT.md 作为 system prompt 交给它，
    //   再把产物和「它该干什么」一起给它，收回结论。
    //
    // 为什么这样设计：
    //   不是让「同一个 AI」记住自己是评审员（那会忘），
    //   而是每次新建一个会话 —— 它一上来，职责就在它的上下文里。
    // -----------------------------------------------------------------
    ctx.tools.register({
      name: 'orch_gate',
      description:
        '评审员（门卫）：起一个新会话，按固定的岗位提示词检查一个产物对不对。'
        + '\n\n**它只判「对不对」，不判「值不值得做」。**'
        + '\n查三样：① 能不能跑 ② 有没有明显错误 ③ 边界处理了吗'
        + '\n\n返回三态：`pass`（通过）/ `fail`（不通过，附具体理由）/ `unsure`（评审员判断不了）'
        + '\n\n**purpose 必填** —— 不说清「这段产物该干什么」，评审员没法判断它做对没有。'
        + '\n\n评审员是固定岗位（GATEKEEPER-PROMPT.md），默认用 your-strong-model。'
        + '\n它不通过时会指出「具体哪一条不行」，能直接改；只说「感觉不对」不算有效评审。'
        + '\n\n适合：交活之前先过一道；或者拿到别人的产物想验一遍。',
      parameters: {
        artifact: {
          type: 'string',
          required: true,
          description: '要评审的文件路径（或目录，会读里面的源码文件）。',
        },
        purpose: {
          type: 'string',
          required: true,
          description: '这段产物该干什么。**必填** —— 不知道它该干什么就判不了对错。',
        },
        model: {
          type: 'string',
          description: '评审员模型，默认 your-strong-model（强模型）。也可以用 provider:model 指定。',
        },
        context: {
          type: 'string',
          description: '额外背景（比如「这是给谁用的」「已经知道有什么限制」）。',
        },
        timeoutSeconds: {
          type: 'number',
          description: '超时秒数，默认 600。Opus 慢，实测单次约 140 秒。',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args, exec) {
        exec.signal.throwIfAborted()
        requireNotOption(args.artifact, 'artifact')
        requireNotOption(args.purpose, 'purpose')

        const argv = [
          PYTHON,
          path.join(ORCH_DIR, 'orch_gate.py'),
          '--artifact', args.artifact,
          '--purpose', args.purpose,
          '--json',
          '--timeout', String(args.timeoutSeconds || 600),
        ]
        if (args.model) argv.push('--model', args.model)
        if (args.context) argv.push('--context', args.context)

        const r = await runProcess(argv, {
          signal: exec.signal,
          timeoutMs: ((args.timeoutSeconds || 600) + 120) * 1000,
        })
        // 退出码：0 通过 / 1 不通过 / 2 判断不了 / 3 评审员自己出错
        // 这四种都是「正常返回」，所以都算 okCodes
        return finishProcess(r, { label: 'orch_gate', okCodes: [0, 1, 2, 3] })
      },
    })

    // -----------------------------------------------------------------
    // 6. orch_route —— 按任务类型与难度推荐模型（只建议，不拦截）
    // -----------------------------------------------------------------
    ctx.tools.register({
      name: 'orch_route',
      description:
        '按任务类型与难度推荐一个最合适的模型，返回 推荐/理由/备选/置信度。'
        + '**只建议，不拦截**：推荐结果你可以接受，也可以改用别的模型自己干。'
        + '数据来自 model_capabilities.json（含官方赛排名 + 我们自己的实测成绩）。'
        + '适合：每次要派活前先问一句"这活给谁合适"，避免默认都用同一个模型。',
      parameters: {
        task: {
          type: 'string',
          required: true,
          enum: ['code_write', 'code_review', 'long_task', 'research', 'quick_check'],
          description: '任务类型。',
        },
        difficulty: {
          type: 'string',
          description: '难度：easy / medium / hard / very_hard。'
            + '具体有哪几档由 model_capabilities.json 的 task_routing 决定，'
            + '这里不写死（加档只改那个文件）。'
            + '默认 medium；填了不存在的档，orch_route 会告诉你有哪些。',
          description: '难度，默认 medium。',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args, exec) {
        exec.signal.throwIfAborted()
        requireNotOption(args.task, 'task')          // G
        const argv = [
          PYTHON,
          path.join(ORCH_DIR, 'orch_route.py'),
          '--task', args.task,
          '--difficulty', args.difficulty || 'medium',
        ]
        const r = await runProcess(argv, { signal: exec.signal, timeoutMs: 30000 })
        return finishProcess(r, { label: 'orch_route', okCodes: [0, 1] })    // 1 = 无推荐，是正常结果
      },
    })

    // -----------------------------------------------------------------
    // 11. orch_vision —— 看图 / 看视频（插件自带的视觉管道）
    // -----------------------------------------------------------------
    //
    // 为什么单独一个工具，不塞进 dispatch（2026-11-27 的需求）：
    //   「专门的看视频、看图片的栏位。这样可以让专门看视频看图片的
    //     本地 AI 省钱，或者是更高级的 AI 来完成。」
    //
    //   能不能看图是硬条件（不能看的模型会直接报错），不是「不太行」。
    //   而且 token 计价完全不同：一张图几百到几千，一段视频要抽帧再乘。
    //
    // 不依赖 DSH 的 llm_chat.py（要求：「能保证稳定可靠，全依赖插件就行」）：
    //   llm_chat 根本不支持图片（实测 image_url / base64 / image 出现 0 次），
    //   而且它是 DSH 的东西，会变。所以这条管道自己实现。
    //
    // 实测（2026-11-27）：
    //   · 本地 qwen3-vl:8b 看 200x120 红底白字「42」→ 1.0 秒答对
    //   · 看 5.1 秒 Minecraft 视频（4 帧）→ 12.7 秒认出苦力怕
    ctx.tools.register({
      name: 'orch_vision',
      description:
        '看图 / 看视频。给图片路径或视频路径，它用视觉模型描述或回答问题。\n'
        + '\n'
        + '【和 orch_dispatch 的区别】dispatch 只发文字，图发不进去；'
        + '这个工具才是真的把像素送进模型。\n'
        + '\n'
        + '【模型从哪来】读 orch-config.json 的槽位：\n'
        + '  · 图 → slots.vision（默认 ollama:qwen3-vl:8b，本地免费）\n'
        + '  · 视频 → slots.video（同上）\n'
        + '  想让更准的模型看，在面板「岗位」页把槽位换掉，'
        + '或者这次显式传 model。\n'
        + '\n'
        + '【视频是抽帧后看的】不是真「看懂视频流」：'
        + '默认抽 4 帧（每帧 800px），再当多张图送给模型。'
        + '长视频建议加 --frames，但超过 8 帧请求体可能过大。\n'
        + '\n'
        + '【不保证什么】它不是 OCR——小字可能认不准；'
        + '也不是视频理解——抽帧会漏掉帧之间的动作。'
        + '要精确读字用专门的 OCR，要理解动作要自己多抽几帧。',
      parameters: {
        image: {
          type: 'string',
          description: '图片路径（PNG/JPG/WebP）。和 video 二选一或都给。',
        },
        video: {
          type: 'string',
          description: '视频路径。会自动用 ffmpeg 抽帧。',
        },
        task: {
          type: 'string',
          description: '要它回答什么。不给的话，图默认「描述这张图里有什么」，'
            + '视频默认「这段视频里发生了什么」。',
        },
        frames: {
          type: 'number',
          description: '视频抽几帧，默认 4。超过 8 帧请求体可能过大（会 400）。',
        },
        model: {
          type: 'string',
          description: '覆盖槽位，写成 provider:model（如 ollama:qwen3-vl:8b、'
            + 'gemini:gemini-3-flash）。省略就用槽位里的。',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args, exec) {
        const argv = [PYTHON, path.join(ORCH_DIR, 'orch_vision.py')]
        if (args.image) argv.push('--image', String(args.image))
        if (args.video) argv.push('--video', String(args.video))
        if (args.task) argv.push('--task', String(args.task))
        if (args.frames) argv.push('--frames', String(args.frames))
        if (args.model) argv.push('--model', String(args.model))
        const r = await runProcess(argv, {
          signal: exec.signal,
          timeoutMs: 600000,        // 视频抽帧 + 推理，给 10 分钟
        })
        return finishProcess(r, { label: 'orch_vision', okCodes: [0] })
      },
    })


    // -----------------------------------------------------------------
    // 8. orch_deliver —— 带验收合同的一次失败升级闭环
    // -----------------------------------------------------------------
    //
    // 为什么要这个工具（四家双向评审的结论）：
    //   orch_agent 能让模型多轮迭代，但**跑完只能看它自己说 done**。
    //   最容易失守的不是「模型选弱了」，而是：
    //     答案很好看、但产物没落地 / 局部都通过、合起来不能跑。
    //
    // 三态判断（Astra 强调的）：
    //   通过    verified_pass   验收命令退出码 0
    //   失败    verified_fail   验收命令退出码非 0
    //   未验证  unverified      验收命令本身跑不了/超时/没配
    //                           → 明说「未验证」，不当成功，也不无限重试
    //   「验收器坏了」和「活没干好」是两回事，重试对前者没用。
    ctx.tools.register({
      name: 'orch_deliver',
      description:
        "什么时候用：需要模型实际改文件，并由你指定的验收命令客观判定交付结果时，用这个工具。\n"
        + "\n"
        + "四个必填字段：\n"
        + "· task：具体目标、边界和交付物，写到能被验收判定。\n"
        + "· model：你环境中可用的模型标识，可写 provider:model；下方模型名仅为例子，可替换为已配置模型。\n"
        + "· workdir：任务工作目录，绝对路径或相对 orchestrator 目录；不存在会自动创建，请用独立任务目录，不要直接用真项目。\n"
        + "· verify：验收命令字符串，推荐字符串内容为 JSON argv 数组（不是直接传数组），以 shell=False 执行。验收脚本放在 workdir 外，用参数传入 workdir。\n"
        + "\n"
        + "完整例子（Windows，需 python 可执行及已配置的示例模型）：先在 workdir 外创建 D:/checks/verify_calc.py，内容如下；无需预建任务目录。\n"
        + "```python\n"
        + "import importlib.util\n"
        + "import sys\n"
        + "from pathlib import Path\n"
        + "spec = importlib.util.spec_from_file_location(\"calc\", Path(sys.argv[1]) / \"calc.py\")\n"
        + "calc = importlib.util.module_from_spec(spec)\n"
        + "spec.loader.exec_module(calc)\n"
        + "for a, b in [(2, 3), (-2, 3), (0, 0), (-7, -8), (10**30, 1)]:\n"
        + "    assert calc.add(a, b) == a + b, (a, b)\n"
        + "```\n"
        + "然后将以下完整 JSON 作为 orch_deliver 的调用参数（verify 的值是序列化 argv 的字符串）：\n"
        + "```json\n"
        + "{\n"
        + "  \"task\": \"在工作目录创建 calc.py，提供 add(a, b)，对整数返回精确的和；支持负数、零和大整数，不打印、不读输入。\",\n"
        + "  \"model\": \"provider:model\",\n"
        + "  \"workdir\": \"D:/work/calc-task\",\n"
        + "  \"verify\": \"[\\\"python\\\",\\\"D:/checks/verify_calc.py\\\",\\\"D:/work/calc-task\\\"]\"\n"
        + "}\n"
        + "```\n"
        + "\n"
        + "三态返回及处理：\n"
        + "· verified_pass：验收命令退出码 0；可按此验收范围交付，但仍需留意下方安全边界及报告 warnings。\n"
        + "· verified_fail：验收已执行，退出码非 0；按失败输出修复再验。配置 fallbackModel 时可换模型重跑一次，受 maxAttempts 限制；不配则不升级。\n"
        + "· unverified：验收器无法运行、超时或配置/JSON 有误；不能当作成功或产物失败。先修复路径、依赖、命令或验收器再重跑，不升级模型。\n"
        + "若工具直接报参数或启动错误，先按错误修正配置；若返回 [TIMEOUT] / [BUFFER_OVERFLOW]，只有部分结果，不能当作完整验收通过。\n"
        + "\n"
        + "【这个工具防什么、不防什么】防：模型失误、偷懒、把没做完的说成做完了、改验收器糊弄过去。不防：蓄意对抗。模型和编排器是同一用户、同一权限、在宿主机上执行，它能改文件、删记录、杀掉自己的子进程，任何「本机自证」都挡不住。（这一点试过三种做法都被证明无效：审计换路径、改 stdout、换 JSON+磁盘副本，每次都被指出只是把伪造入口挪了个位置。不再尝试用本机手段阻止。）\n"
        + "\n"
        + "【verified_pass 证明什么】证明：你指定的那条验收命令，在 agent 主进程退出后、用调度器指定的验收器，在工作目录上跑，退出码是 0。不证明：产物内容一定对（验收漏测就会漏判）；只改了记录里那些文件（截断、后台进程、TOCTOU 都会让记录和实际改动脱节）；环境没被破坏；这段代码安全。\n"
        + "\n"
        + "【能保证的】· 改验收脚本伪造通过 → 挡住（验收器默认必须在 workdir 外，跑前/验收前/跑后三次核哈希）· 记录成功写入且进入可读取副本的动作：跑了的命令、被拒绝的命令、超时、写到 workdir 外的路径（注意：run_cmd 内部再派生的进程做的动作不在记录范围内）· 在真项目里跑 → 默认拦住\n"
        + "\n"
        + "【不能保证的 —— 请不要这样用】· 不能保证「它作弊你会知道」。JSON 和磁盘副本都在模型的权限范围内，两份都能被改；「两份一致」只说明两份同权限的文件当时内容相同，不说明没被改过· 不能保证「验收结果不可伪造」。模型能改验收器依赖的任何东西（conftest / pytest.ini / 依赖包都不在保护范围内）、能留后门、能干扰被测文件· 不能保证「agent 崩了是真崩」。主动制造崩溃来抹痕迹是可能的，从记录上区分不了· 不是安全沙箱：run_cmd 在宿主机执行，能读凭据、删文件、联网。结束的只是 agent 主进程，模型启动的后台进程可能仍在运行· 动态路径（open(x) / 拼接 / 环境变量展开）写到外面 —— 静态抽取抓不到· 内联代码拦截只减少手滑，模型写个 evil.py 再执行照样跑\n"
        + "\n"
        + "【记录可能不完整 —— 看这几个字段】integrity: complete（两份都有且一致）/ inconsistent（不一致）/ json_only / disk_only / both_missing。只有 complete 时 events_trusted 才是 true。acceptance_reliability=partial 表示文件快照被截断，「除了这些没改别的」这个结论不可信。warnings 是 [{code, msg}] 结构，可以直接用 code 分支。\n"
        + "\n"
        + "【要真隔离，只有一条路】让模型跑在另一个用户或另一台机器上（需要管理员权限或第二台机器）。本机同权限下做不到，换路径/加哈希/换通道都不解决。",
      parameters: {
        task: {
          type: 'string',
          required: true,
          description: '要做什么。写清楚规格、边界、交付物形态。',
        },
        model: {
          type: 'string',
          required: true,
          description: '主模型标识，填写当前环境中可用的模型名；可写 provider:model。',
        },
        workdir: {
          type: 'string',
          required: true,
          description: '工作目录（绝对路径，或相对 orchestrator 目录）。不存在会自动建。',
        },
        verify: {
          type: 'string',
          required: true,
          description:
            '验收命令。**推荐写成 argv 数组的 JSON**，例如 '
            + '`["python","-c","import calc; assert calc.add(2,3)==5"]`。'
            + '这样走 shell=False，最安全。'
            + '也可以写普通命令字符串（会被拆成 argv，仍不过 shell）。'
            + '\n\n'
            + '**重要：验收脚本不要放在 workdir 里。** 被测模型能写 workdir，'
            + '它可以把验收脚本改成「永远 exit 0」来伪造 verified_pass。'
            + '（实测复现过：产物是错的 41，但 verify.py 被篡改后系统判了 PASS。）'
            + '正确做法：验收脚本放在 workdir 外面，用参数把 workdir 路径传给它，'
            + '例如 `["python","D:/checks/verify_calc.py","D:/work/my_task"]`。'
            + '如果检测到验收命令引用了 workdir 内的文件，会打印警告，'
            + '且报告里 verify_isolation.safe 会是 false。'
            + '\n\n'
            + '注意：验收程序不存在 / 超时 / JSON 写坏，会返回 unverified，不会当成功。',
        },
        deliverable: {
          type: 'string',
          description: '要交什么（文件路径或描述），只用于报告里显示。',
        },
        fallbackModel: {
          type: 'string',
          description:
            '验收失败后换哪个模型重跑一次。不给就不升级。'
            + '只在 verified_fail 时触发 —— unverified 不升级（换模型修不好验收器）。',
        },
        maxSeconds: {
          type: 'number',
          description: '每轮执行上限秒数，默认 1800。',
        },
        maxAttempts: {
          type: 'number',
          description: '最多几轮，默认 2（主模型 + 一次升级）。',
        },
        allow: {
          type: 'string',
          description: '允许模型执行的命令前缀，逗号分隔。默认 "python,g++,gcc,node"。',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args, exec) {

        exec.signal.throwIfAborted()
        requireNotOption(args.task, 'task')                    // G 同源
        requireNotOption(args.model, 'model')
        requireNotOption(args.fallbackModel, 'fallbackModel')
        // fallbackModel 是可选的；传了空串或纯空白等于没传，但传了「--xxx」要拦
        if (args.fallbackModel !== undefined
            && String(args.fallbackModel).trim() !== ''
            && String(args.fallbackModel).trim().startsWith('--')) {
          throw new Error('fallbackModel 不能是另一个参数名：' + args.fallbackModel)
        }
        assertNumber(args.maxSeconds, 'maxSeconds', { min: 1, max: 86400 })
        assertNumber(args.maxAttempts, 'maxAttempts', { min: 1, max: 5, integer: true })

        const wd = path.isAbsolute(args.workdir)
          ? args.workdir
          : path.join(ORCH_DIR, args.workdir)
        if (fs.existsSync(wd) && !fs.statSync(wd).isDirectory()) {
          throw new Error(`workdir 指向的是文件不是目录: ${wd}`)
        }

        const argv = [
          PYTHON,
          path.join(ORCH_DIR, 'orch_deliver.py'),
          '--task', args.task,
          '--model', args.model,
          '--workdir', wd,
          '--verify', args.verify,
          '--max-seconds', String(args.maxSeconds ?? 1800),
          '--max-attempts', String(args.maxAttempts ?? 2),
        ]
        if (args.deliverable) argv.push('--deliverable', args.deliverable)
        if (args.fallbackModel) argv.push('--fallback-model', args.fallbackModel)
        if (args.allow) argv.push('--allow', args.allow)

        const r = await runProcess(argv, {
          signal: exec.signal,
          // 超时要算三部分：每轮执行 + 每轮验收 + 余量。
          // 原来只算了执行，验收时间（默认 300 秒 × 轮数）漏了 —— 验收跑得慢就会被误杀。
          timeoutMs: Math.min(
            (args.maxSeconds ?? 1800) * 1000 * (args.maxAttempts ?? 2)
              + 300 * 1000 * (args.maxAttempts ?? 2)
              + 300000,
            14400000,
          ),
        })
        // 退出码语义：
        //   0 = verified_pass   1 = verified_fail   3 = unverified   2 = 参数错
        return finishProcess(r, {
          label: 'orch_deliver',
          okCodes: [0, 1, 3],
          json: args.json === true,
        })
      },
    })
}
