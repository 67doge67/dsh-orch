/**
 * dsh-orch / lib/model.js —— 调模型 + 拆模型标识
 *
 * 从 index.js 拆出来（2026-11-28，第七步）。
 *
 *   askModel    调 llm_chat.py 问一个模型，返回原文
 *   splitModel  把 "provider:model" 拆开；不写 provider 时按模型名猜
 */

import path from 'node:path'
import os from 'node:os'
import { PYTHON } from './config.js'
import { runProcess } from './process.js'
import { requireNotOption } from './validate.js'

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
