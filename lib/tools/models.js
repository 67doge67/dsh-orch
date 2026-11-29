/**
 * dsh-orch / lib/tools/models.js —— orch_models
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
 * 注册 orch_models。
 *
 */
export function registerModels(reg) {
  reg('models', {
    name: 'orch_models',
    description:
      '模型注册表：list 看全部 / pending 看异常 / probe 重测 / review 改评论。派活前想确认模型能干什么用它。',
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
}
