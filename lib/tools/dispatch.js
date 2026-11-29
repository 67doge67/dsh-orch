/**
 * dsh-orch / lib/tools/dispatch.js —— orch_dispatch
 *
 * 从 index.js 拆出来（2026-11-28，自动提取，保证 description 一字不差）。
 */

import path from 'node:path'
import { PYTHON, ORCH_DIR } from '../config.js'
import { runProcess, finishProcess } from '../process.js'
import { assertNumber, requireFile, requireNotOption, checkJudgeTemplate } from '../validate.js'
import { askModel, splitModel } from '../model.js'
import { readSlotModel } from '../config.js'

/**
 * 注册 orch_dispatch。
 *
 */
export function registerDispatch(reg) {
  reg('dispatch', {
    name: 'orch_dispatch',
    description:
      '一句话的判断/建议/挑错，不碰文件。需要改文件用 orch_agent 或 orch_deliver。',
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
          // ★ 2026-11-28 修（外部评审第二次打中的契约 bug）：
          //   output.schema 是 `{ type: 'string' }`，但这里原来 `return [{...}]`
          //   返回**数组** → DSH 校验输出时报
          //     Error: tool "orch_dispatch" returned invalid output:
          //            "value" must be a string
          //   → 那句好心提示（「去配 executor 槽位」）用户**永远看不到**，
          //     第一次用的人只会撞一个类型错误。
          //   现在返回字符串，和 schema 对齐。
          return '没有指定 model，而且 orch-config.json 里也没有 slots.executor。\n'
            + '两种解法：\n'
            + '  ① 显式传 model（如 provider:model）\n'
            + '  ② 在面板的「岗位」页给 executor 槽位指定一个模型。'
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
}
