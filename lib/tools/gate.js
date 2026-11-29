/**
 * dsh-orch / lib/tools/gate.js —— orch_gate（评审员 / 门卫）
 *
 * 从 index.js 拆出来（2026-11-28，第八个拆分）。
 */

import path from 'node:path'
import { PYTHON, ORCH_DIR } from '../config.js'
import { runProcess, finishProcess } from '../process.js'
import { requireNotOption } from '../validate.js'

/**
 * 注册 orch_gate。
 *
 * @param {Function} reg 注册函数（只注册 enabled 的）
 */
export function registerGate(reg) {
  reg('gate', {
    name: 'orch_gate',
    description:
      '评审一个产物对不对（起新会话，按固定岗位提示词）。只判对错不判值不值得做。返回 pass / fail / unsure。',
    parameters: {
      artifact: {
        type: 'string',
        required: true,
        description: '要评审的文件或目录。',
      },
      purpose: {
        type: 'string',
        required: true,
        description: '这段产物该干什么。**必填** —— 不知道它该干什么就判不了对错。',
      },
      model: {
        type: 'string',
        description: '模型标识，如 provider:model。',
      },
      context: {
        type: 'string',
        description: '额外背景。',
      },
      timeoutSeconds: {
        type: 'number',
        description: '超时秒数，默认 600。',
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
}
