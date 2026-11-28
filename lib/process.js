/**
 * dsh-orch / lib/process.js —— 子进程执行 + 统一收尾
 *
 * 从 index.js 拆出来（2026-11-28，第二步；第一步是 lib/config.js）。
 * 只搬代码不改行为 —— 拆前后跑 --live 对比，工具列表一致。
 *
 * 两个函数：
 *   runProcess  跑一个子进程，返回 { code, stdout, stderr, timedOut, ... }
 *   finishProcess  把结果按「退出码语义」收尾成人类可读的字符串，或者抛出
 */

import { execFile } from 'node:child_process'
import { ORCH_DIR, DEFAULT_TIMEOUT_MS } from './config.js'

/** 跑一个子进程，返回 { code, stdout, stderr } */
export function runProcess(argv, opts = {}) {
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
        // 超时 → err.code = null, err.killed = true, err.signal = 'SIGTERM'
        // maxBuffer → err.code = 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER'
        // 外部 kill → err.killed = true
        // 启动失败 → err.code = 'ENOENT' 等，err.signal 为 undefined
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
 * review_loop.py 0=完成 2=参数错 3=有效终态(未解决)
 * run_pipeline.py 0=通过 1=检查不通过 ← 1 是正常结果
 * orch_agent.py 0=完成 1=llm_error ← 1 是合法终态：报告已打印、记录已落盘
 * run_many.py 0=完成 2=参数错
 * orch_route.py 0=有推荐 1=无推荐 ← 1 是正常结果
 *
 * 超时 / 输出超限不抛错：那种情况进程已经跑起来了，stdout 里是真实的部分结果
 * （比如 orch_agent 跑满 29 分钟、完成 38 轮），抛错等于把那些全丢掉。
 * 改成「返回部分结果 + [TIMEOUT] 标记」，让调用方自己判断够不够用。
 */
export function finishProcess(r, options) {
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
  // 注意：不能用 `!out && err`，那会误伤「结果写在 stderr」的正常脚本
  if (!out && !err) {
    throw new Error(`${label} 退出码 ${r.code} 但没有任何输出`)
  }

  // ④ JSON 模式：只返回 stdout，一个字符都不掺。
  // stderr 是诊断日志，拼进去会让 JSON 解析失败（上一版我写错过一次）。
  // 也不回退 stderr —— 那不是 JSON，交出去只会让调用方解析失败得更晚。
  // stdout 为空就是有问题，明确报错。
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
