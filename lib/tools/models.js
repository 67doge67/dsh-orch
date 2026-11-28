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
}
