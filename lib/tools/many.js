/**
 * dsh-orch / lib/tools/many.js —— orch_many
 *
 * 从 index.js 拆出来（2026-11-28，自动提取，保证 description 一字不差）。
 */

import fs from 'node:fs'
import path from 'node:path'
import { PYTHON, ORCH_DIR } from '../config.js'
import { runProcess, finishProcess } from '../process.js'
import { assertNumber, requireFile, requireNotOption, checkJudgeTemplate } from '../validate.js'
import { askModel, splitModel } from '../model.js'
import { readSlotModel } from '../config.js'

/**
 * 注册 orch_many。
 *
 */
export function registerMany(reg) {
  reg('many', {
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
}
