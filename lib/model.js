/**
 * dsh-orch / lib/model.js —— 调模型 + 拆模型标识
 *
 * 从 index.js 拆出来（2026-11-28，第七步）。
 *
 *   askModel    调 llm_chat.py 问一个模型，返回原文
 *   splitModel  把 "provider:model" 拆开；不写 provider 时按模型名猜
 */

import fs from 'node:fs'
import net from 'node:net'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import os from 'node:os'
import { PYTHON, readOrchConfig } from './config.js'
import { runProcess } from './process.js'
import { requireNotOption } from './validate.js'

/**
 * 检查代理环境变量，返回要传给 llm_chat 的环境变量补丁。
 *
 * ★ 2026-11-28 加（外部评审 Claude 指出的 #2）：
 *
 *   评审原话：
 *     「process.js 里清掉了所有代理变量，但 lessons.md 第四节里写到
 *      llm_chat.py 里的 Gemini/openrouter 仍然会走代理 —— 两边行为不一致。
 *      这是一个悄无声息的失败场景：用户代理没开 → 所有云端 LLM 请求超时
 *      → 报错信息指向 LLM，而不是指向代理。」
 *
 *   ★ 这正好撞上67doge67 AGENTS.md 里那条：
 *     「代理没开导致调用失败，**属正常**，不当作故障排查」
 *     —— 所以我不该去「修好代理」，而该**把原因说清楚**。
 *
 *   做什么：
 *     ① 读到 HTTP_PROXY / HTTPS_PROXY / ALL_PROXY（大小写都看）
 *     ② 从里面抠出 `host:port`，用 socket 探一下（800ms）
 *     ③ 不通 → 返回一个「删掉这些变量」的补丁 + 一句要打印的警告
 *     ④ 通了 / 没配 → 返回空补丁（不动）
 *
 *   为什么返回补丁而不是直接改 process.env：
 *     直接改会影响同一进程里别的调用。补丁只作用于这一次子进程的 env。
 */
export async function checkProxy() {
  const keys = ['HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY',
                'http_proxy', 'https_proxy', 'all_proxy']
  const found = []
  for (const k of keys) {
    const v = process.env[k]
    if (v && v.trim()) found.push([k, v.trim()])
  }
  if (!found.length) return { patch: {}, warn: null }

  // 从 URL 里抠 host:port
  const parse = (v) => {
    try {
      const u = new URL(v.includes('://') ? v : 'http://' + v)
      const port = u.port || (u.protocol === 'https:' ? '443' : '80')
      return { host: u.hostname, port: Number(port) }
    } catch (e) {
      return null
    }
  }

  // const net = require('node:net')
  const probe = ({ host, port }) => new Promise((resolve) => {
    const s = new net.Socket()
    const done = (ok) => { try { s.destroy() } catch (e) {} resolve(ok) }
    s.setTimeout(800)
    s.once('connect', () => done(true))
    s.once('timeout', () => done(false))
    s.once('error', () => done(false))
    s.connect(port, host)
  })

  // 去重：HTTP_PROXY / HTTPS_PROXY / http_proxy / https_proxy 常指向同一个地址，
  // 不去重的话警告里会重复四遍（实测过）。
  const seen = new Set()
  const targets = found
    .map(([, v]) => parse(v))
    .filter(Boolean)
    .filter((t) => {
      const k = t.host + ':' + t.port
      if (seen.has(k)) return false
      seen.add(k)
      return true
    })
  if (!targets.length) return { patch: {}, warn: null }

  // 所有代理地址都不通 → 清掉（这一次调用不走代理）
  //
  // ★ 2026-11-28 修：这里原来是返回 `{ pending: Promise }`，
  //   但调用处是 `await checkProxy()` —— 拿到的对象上没有 warn 字段，
  //   于是「代理不通」这个判断**永远不生效**（实测：配了 127.0.0.1:1 也不 warn）。
  //   改成 async + 直接 await，返回值形态才一致。
  const oks = await Promise.all(targets.map((t) => probe(t)))
  if (oks.some(Boolean)) return { patch: {}, warn: null }

  const patch = {}
  const names = []
  for (const [k] of found) {
    patch[k] = undefined        // undefined = 从子进程 env 里删掉
    names.push(k)
  }
  return {
    patch,
    warn: '[dsh-orch] 代理 ' + targets.map((t) => t.host + ':' + t.port).join(', ')
      + ' 没有响应 → 这次调用**直连**（已临时清掉 ' + names.join('/') + '）。\n'
      + '  如果模型调用因此失败，那是网络问题，不是模型问题 —— 先确认代理有没有开。',
  }
}


/** 调 llm_chat.py 问一个模型，返回原文 */
export async function askModel({ provider, model, prompt, system, maxTokens, signal }) {
  // 路径优先取环境变量，缺了用绝对路径兜底。
  // （原来上面还有一行按相对路径算的 ORCH_DIR/../../.dsh/tools/llm_chat.py，
  // 算出来是 D:\VerityCompat\.dsh\... 这个不存在的路径，而且下一行立刻被覆盖——
  // 纯死代码，已删除。）
  // G 的同源漏洞：askModel 被 orch_many / orch_agent 间接调用时，
  // prompt 以 `--` 开头同样会劫持 argparse。这里补上检查。
  requireNotOption(prompt, 'prompt')
  if (system) requireNotOption(system, 'system')

  // ★ 2026-11-28 改（外部评审第二次打中的地方）：
  //
  //   原来这里是二级查找：
  //     process.env.DSH_LLM_CHAT || <DSH_HOME>/tools/llm_chat.py
  //   问题：**空 DSH_HOME 时那个文件不存在**，于是 JS 侧调模型这条路是死的
  //   （Python 侧 orch_env.py 早就加了第三级兜底，JS 侧漏了）。
  //
  //   而且注释还写着「DSH 自带这个文件」—— 那是错的，
  //   评审在 app.asar 里搜 `llm_chat` 是 0 次。
  //
  //   现在三级（和 orch_env.py 一致）：
  //     ① DSH_LLM_CHAT 环境变量
  //     ② <DSH_HOME>/tools/llm_chat.py（用户自己的）
  //     ③ 插件自带的 python/llm_chat_default.py（只 OpenAI 兼容）
  const { existsSync } = fs
  const explicit = process.env.DSH_LLM_CHAT
  const userScript = path.join(
    process.env.DSH_HOME || path.join(os.homedir(), '.dsh'),
    'tools', 'llm_chat.py')
  // 插件自带的位置：lib/model.js 的上一级是包根，再进 python/
  //
  // ★ 2026-11-28 修（外部评审指出）：原来用 `new URL(import.meta.url).pathname`，
  //   它在 Windows 上有两个坑：
  //     ① 返回 `/C:/Users/...`（带前导斜杠）
  //     ② **中文 / 空格 / 特殊字符会被 URL-encode 成 `%20` 之类**
  //        → 路径里带中文（比如 `D:/我的项目/...`）就找不到文件
  //   `fileURLToPath` 是 Node 官方给的正确转换，两件事都替你做掉。
  const bundled = path.join(
    path.dirname(fileURLToPath(import.meta.url)),
    '..', 'python', 'llm_chat_default.py')

  let llmChat = explicit && existsSync(explicit) ? explicit : null
  if (!llmChat) {
    llmChat = existsSync(userScript) ? userScript : null
  }
  if (!llmChat) {
    llmChat = existsSync(bundled) ? bundled : userScript   // 都没有就报原来那个路径
  }

  const args = [PYTHON, llmChat]

  // ★ 2026-11-28：provider 可能是 null（splitModel 不知道这个模型属于哪家，
  //   而 orch-config.json 里也没配 providerAliases）。
  //   这时**不能**硬塞一个 `--provider provider`（那会报「ERR 未知 provider」），
  //   要在这里说清楚该怎么配。
  if (!provider) {
    throw new Error(
      `${model} 调不了：不知道它该用哪个 provider。\n`
      + `模型的 provider 有两种给法：\n`
      + `  ① 显式写全：provider:model（例：mfopenai:gpt-6.1-sol）\n`
      + `  ② 在 ~/.dsh/orch-config.json 里配 providerAliases，例如：\n`
      + `       "providerAliases": {\n`
      + `         "gpt": "mfopenai",\n`
      + `         "claude": "mfclaude",\n`
      + `         "default": "mfopenai"\n`
      + `       }\n`
      + `为什么要让你填：provider 名各机器不同（尤其中转站），`
      + `写死的表半年就过期 —— 和「模型强弱不预设」同一条理由。`)
  }
  args.push('--provider', provider, '--model', model)

  // llm_chat_default.py（插件自带的那个）**要求显式给 --base** ——
  // 它不预设任何厂商地址（厂商地址会变，写死的表半年就成负债）。
  //
  // ★ 2026-11-28 修（外部评审指出「就算接上了也过不去」）：
  //   原来只在 DSH_LLM_BASE 存在时才传 --base。
  //   于是「用自带适配器 + 没设 DSH_LLM_BASE」→ 适配器报「缺 base」→ 退出码 2
  //   → 用户看到一个「退出码 2」，但**不知道是因为没设 base**。
  //
  //   现在：如果用的是自带适配器而且没设 DSH_LLM_BASE，**在这里就报清楚**，
  //   不让它跑到子进程里再变成一个难懂的退出码。
  const usingBundled = (llmChat === bundled)
  if (process.env.DSH_LLM_BASE) {
    args.push('--base', process.env.DSH_LLM_BASE)
  } else if (usingBundled) {
    throw new Error(
      `${model} 调不了：你现在用的是插件自带的 LLM 适配器`
      + `（python/llm_chat_default.py），它**要求显式给 base URL**。\n`
      + `两个办法：\n`
      + `  ① 设环境变量 DSH_LLM_BASE=https://你的服务/v1\n`
      + `  ② 放一个自己的 ${userScript}（支持任何协议，不需要 --base）\n`
      + `为什么要显式给：厂商的 base URL 会变，写死的表半年就成负债。`)
  }
  // 用 ?? 不用 ||：显式传 0 时不能悄悄换成默认值
  args.push('--max-tokens', String(maxTokens ?? 2000))
  if (system) args.push('--system', system)
  args.push('--ask', prompt)

  // ★ 2026-11-28：调之前先看一眼代理（见 checkProxy 的注释）
  const px = await checkProxy()
  if (px.warn) {
    // 打到 stderr，让用户能看到「为什么这次直连了」
    console.error(px.warn)
  }

  const r = await runProcess(args, {
    signal,
    timeoutMs: 6 * 60 * 1000,
    env: (px.patch && Object.keys(px.patch).length) ? px.patch : undefined,
  })
  const out = (r.stdout || '').trim()
  const err = (r.stderr || '').trim()
  // 部分结果最多交这么多，不然流式输出真的可能把调用方上下文撑爆
  const PARTIAL_CAP = 10000

  // llm_chat.py 的退出码（查过源码，2026-11-27）：
  // 0 = 成功 1 = API 调用失败 2 = 参数错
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
 * 拆分 "provider:model"。
 *
 * @param spec 模型标识
 * @param unknownPrefixes 可选：传一个 Set 进来，没认出来的前缀会被记进去。
 * 必须由调用方自己 new，**不能用模块级共享的** ——
 * 并发两个 orch_dispatch 时，一个会清掉另一个的记录。
 */
export function splitModel(spec, unknownPrefixes) {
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

  // ★ 2026-11-28 修（外部评审第三次打中的地方）：
  //
  //   原来这三处 return 的是 `provider: 'provider'` ——
  //   **`'provider'` 是一个占位符字面量，不是一个真的 provider 名。**
  //   它会被传给 `llm_chat.py --provider provider` → 报
  //       ERR 未知 provider，且没有 --base（退出码 2）
  //
  //   实测对照（我跑的）：
  //     --provider provider  --model gpt-6.1-sol  → ERR 未知 provider（exit 2）
  //     --provider mfopenai  --model gpt-6.1-sol  → Hi! How can I help?（exit 0）
  //   而 `llm_chat.py --provider` 的默认值是 `'deepseek'`，它**不会自己猜**。
  //
  //   这是「公开版清空本机痕迹」时把 `mfopenai` / `mfclaude` 替换成 `provider`
  //   留下的 —— 本意是「占位、你自己填」，但代码路径上它是个死字符串。
  //
  //   修法：读 `~/.dsh/orch-config.json` 的 `providerAliases` 映射。
  //     例：{ "gpt": "mfopenai", "claude": "mfclaude", "default": "mfopenai" }
  //   没配也**不编一个名字**，而是返回 provider: null ——
  //   让 askModel 报一句「我不知道这个模型该用哪个 provider」，
  //   而不是让用户去猜「ERR 未知 provider」是什么意思。
  const alias = readProviderAliases()

  // 只认前缀。用 includes 的话，deepseek-opus-tuned / glm-fable-lite
  // 这类名字会被误送 provider，报的还是「模型不存在」这种误导性错误。
  if (m.startsWith('claude') || m.startsWith('opus') || m.startsWith('fable')) {
    return { provider: alias('claude'), model: spec }
  }
  if (m.startsWith('glm')) return { provider: 'glm', model: spec }
  if (m.startsWith('deepseek')) return { provider: 'deepseek', model: spec }
  if (m.startsWith('gemini')) return { provider: 'gemini', model: spec }
  if (m.startsWith('qwen')) return { provider: 'qwen', model: spec }
  // gpt-* 本来就是 gpt 家那家的主力，算已知，不该报警
  if (m.startsWith('gpt')) return { provider: alias('gpt'), model: spec }
  // 兜底：不认识的记下来提醒一句 ——
  // 否则用户只会看到 provider 返回的「模型不存在」，
  // 不知道为什么 gemini / qwen / yi 这些被送去了某个默认 provider
  if (unknownPrefixes instanceof Set) unknownPrefixes.add(m.split('-')[0])
  return { provider: alias('default'), model: spec }
}


/**
 * 从 ~/.dsh/orch-config.json 读 `providerAliases`。
 *
 * 例：
 *   "providerAliases": { "gpt": "mfopenai", "claude": "mfclaude",
 *                        "default": "mfopenai" }
 *
 * 返回一个函数：给了 key 就取对应的；没有就取 default；都没有就 null。
 *
 * ★ 为什么不写死一张「模型前缀 → 厂商」的表：
 *   和「模型强弱不预设」同一条理由 —— 厂商的 provider 名会变
 *   （尤其走中转站的），写死的表半年就成负债。
 *   用户在自己机器上填一次，比我们猜一百次准。
 */
function readProviderAliases() {
  let map = {}
  try {
    if (typeof readOrchConfig === 'function') {
      const cfg = readOrchConfig() || {}
      const a = cfg.providerAliases
      if (a && typeof a === 'object') map = a
    }
  } catch (e) { /* 读不到就当没配 */ }
  return function (key) {
    const v = map[key]
    if (typeof v === 'string' && v.trim()) return v.trim()
    return null
  }
}
