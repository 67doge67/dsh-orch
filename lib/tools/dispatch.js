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
