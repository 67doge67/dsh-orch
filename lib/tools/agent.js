/**
 * dsh-orch / lib/tools/agent.js —— orch_agent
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
 * 注册 orch_agent。
 *
 */
export function registerAgent(reg) {
  reg('agent', {
    name: 'orch_agent',
    description:
      '通用 agent 循环：给模型 7 个工具（read_file / grep / read_result / write_file / list_dir / run_cmd / see_image），'
      + '让它在指定工作目录里自己读文件、自己写、自己跑命令，多轮迭代直到轮数/时间/token 用完。'
      + '和 orch_dispatch 的区别：dispatch 只能一问一答，agent 能真正干活（读规则→写代码→编译→跑测试→迭代）。'
      + '适合：让模型在真实项目里完成一个多步任务、复刻比赛式的迭代过程。',
    parameters: {
      model: {
        type: 'string',
        required: true,
        description: '模型标识，如 "your-model" 或 "provider:model"。',
      },
      task: {
        type: 'string',
        required: true,
        description: '任务描述（作为 system prompt 发给它）。写清目标、约束、可用工具、交付物。',
      },
      workdir: {
        type: 'string',
        required: true,
        description: '工作目录（模型只能在这里读写；路径越界会被拒）。',
      },
      maxRounds: {
        type: 'number',
        description: '最多几轮，默认 40。',
      },
      maxSeconds: {
        type: 'number',
        description: '最多多少秒，默认 1800（30 分钟）。',
      },
      maxTokens: {
        type: 'number',
        description: '输入+输出 token 上限，默认 900000。',
      },
      minSeconds: {
        type: 'number',
        description: '最少跑多少秒。没到时间就说 done 会被推回去继续（官方比赛"做满才许交卷"）。默认 0 = 不限制。',
      },
      maxNudges: {
        type: 'number',
        description: '最多推回去几次，默认 5（防止模型一直说 done 导致死循环）。',
      },
      resume: {
        type: 'boolean',
        description: '从上次的状态文件继续跑（中断后不用从头再来）。默认 false。',
      },
      allow: {
        type: 'string',
        description: '允许 run_cmd 执行的命令前缀，逗号分隔，默认 "python,g++,gcc,node"。',
      },
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: value }],
    },
    async execute(args, exec) {
      exec.signal.throwIfAborted()
      const workdir = path.isAbsolute(args.workdir)
        ? args.workdir
        : path.join(ORCH_DIR, args.workdir)
      if (!fs.existsSync(workdir)) {
        throw new Error(`工作目录不存在: ${workdir}`)
      }
      requireNotOption(args.task, 'task')          // G
      requireNotOption(args.model, 'model')
      assertNumber(args.maxRounds, 'maxRounds', { min: 1, max: 500, integer: true })
      assertNumber(args.maxSeconds, 'maxSeconds', { min: 1, max: 86400 })
      assertNumber(args.maxTokens, 'maxTokens', { min: 1, max: 100000000 })
      assertNumber(args.minSeconds, 'minSeconds', { min: 0, max: 86400 })
      assertNumber(args.maxNudges, 'maxNudges', { min: 0, max: 100, integer: true })
      const argv = [
        PYTHON,
        path.join(ORCH_DIR, 'orch_agent.py'),
        '--model', args.model,
        '--workdir', workdir,
        '--task', args.task,
        '--max-rounds', String(args.maxRounds ?? 40),
        '--max-seconds', String(args.maxSeconds ?? 1800),
        '--max-tokens', String(args.maxTokens ?? 900000),
        '--allow', args.allow || 'python,g++,gcc,node',
      ]
      if (args.minSeconds !== undefined) argv.push('--min-seconds', String(args.minSeconds))
      if (args.maxNudges !== undefined) argv.push('--max-nudges', String(args.maxNudges))
      if (args.resume) argv.push('--resume')
      const r = await runProcess(argv, {
        signal: exec.signal,
        timeoutMs: Math.min((args.maxSeconds ?? 1800) * 1000 + 120000, 3600000),
      })
      return finishProcess(r, { label: 'orch_agent', okCodes: [0, 1] })    // 1 = llm_error，合法终态
    },
  })
}
