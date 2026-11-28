/**
 * dsh-orch / lib/tools/review.js —— orch_review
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
 * 注册 orch_review。
 *
 * @param {*} labDefault
 */
export function registerReview(reg, labDefault) {
  reg('review', {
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
}
