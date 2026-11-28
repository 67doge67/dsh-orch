/**
 * dsh-orch / lib/tools/route.js —— orch_route
 *
 * 从 index.js 拆出来（2026-11-28，第四个工具文件）。
 *
 * 依赖很少：requireNotOption + config 里的 PYTHON/ORCH_DIR + process 里的两个。
 * 所以这个拆起来最干净。
 */

import path from 'node:path'
import { PYTHON, ORCH_DIR } from '../config.js'
import { runProcess, finishProcess } from '../process.js'

/**
 * 注册 orch_route。
 *
 * @param {Function} reg              注册函数（只注册 enabled 的）
 * @param {Function} requireNotOption 拦截「参数名当值传」的辅助函数
 */
export function registerRoute(reg, requireNotOption) {
  reg('route', {
    name: 'orch_route',
    description:
      '按任务类型与难度推荐一个最合适的模型，返回 推荐/理由/备选/置信度。'
      + '**只建议，不拦截**：推荐结果你可以接受，也可以改用别的模型自己干。'
      + '数据来自 model_capabilities.json（含官方赛排名 + 我们自己的实测成绩）。'
      + '适合：每次要派活前先问一句"这活给谁合适"，避免默认都用同一个模型。',
    parameters: {
      task: {
        type: 'string',
        required: true,
        enum: ['code_write', 'code_review', 'long_task', 'research', 'quick_check'],
        description: '任务类型。',
      },
      difficulty: {
        type: 'string',
        description: '难度：easy / medium / hard / very_hard。'
          + '具体有哪几档由 model_capabilities.json 的 task_routing 决定，'
          + '这里不写死（加档只改那个文件）。'
          + '默认 medium；填了不存在的档，orch_route 会告诉你有哪些。',
      },
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: value }],
    },
    async execute(args, exec) {
      exec.signal.throwIfAborted()
      requireNotOption(args.task, 'task')          // G
      const argv = [
        PYTHON,
        path.join(ORCH_DIR, 'orch_route.py'),
        '--task', args.task,
        '--difficulty', args.difficulty || 'medium',
      ]
      const r = await runProcess(argv, { signal: exec.signal, timeoutMs: 30000 })
      return finishProcess(r, { label: 'orch_route', okCodes: [0, 1] })    // 1 = 无推荐，是正常结果
    },
  })
}
