/**
 * dsh-orch / lib/tools/check.js —— orch_check 和 orch_pipeline
 *
 * 从 index.js 的 registerAllTools 里拆出来的第一个工具文件（2026-11-28）。
 *
 * 为什么这两个先拆：它们是同一个工厂函数 makeCheckTool 造出来的，
 * 而且只依赖三个外部东西（reg / labDefault / requireFile），都能通过参数传进来。
 *
 * 拆的约束（照评估会议的要求）：
 *   · 只搬代码不改行为
 *   · 拆前拆后跑 --live 对比，工具列表必须一致（11 个还是 11 个）
 */

import path from 'node:path'
import { PYTHON, ORCH_DIR } from '../config.js'
import { runProcess, finishProcess } from '../process.js'

// 检查类工具的公共参数
const checkParams = {
  test: {
    type: 'string',
    required: true,
    description: '测试文件（相对 lab 目录，或绝对路径）。',
  },
  impl: {
    type: 'string',
    description: '被测模块名，默认 add。支持 "project.utils" 这种点形式。',
  },
  lab: {
    type: 'string',
    description: '工作目录，默认 orchestrator/lab。',
  },
  json: {
    type: 'boolean',
    description: 'true 时只返回 JSON 报告（给程序读），false 时返回可读摘要。',
  },
}

/**
 * 造一个检查类工具。
 *
 * @param {string}   toolName         工具全名（orch_check / orch_pipeline）
 * @param {string}   description      给模型看的描述
 * @param {boolean}  needRegisterSteps true 时加 --full
 * @param {string}   labDefault       lab 目录的默认值
 * @param {Function} requireFile      检查文件存在的辅助函数
 */
const makeCheckTool = (toolName, description, needRegisterSteps,
                       labDefault, requireFile) => ({
  name: toolName,
  description,
  parameters: checkParams,
  output: {
    schema: { type: 'string' },
    render: (_args, value) => [{ type: 'text', text: value }],
  },
  async execute(args, exec) {
    exec.signal.throwIfAborted()
    const lab = args.lab || labDefault
    const argv = [
      PYTHON,
      path.join(ORCH_DIR, 'run_pipeline.py'),
      '--test', args.test,
      '--impl', args.impl || 'add',
      '--lab', lab,
    ]
    if (needRegisterSteps) argv.push('--full')
    if (args.json) argv.push('--json')

    // F：提前查文件，给出可操作的中文错误，而不是等 Python 抛栈回溯
    requireFile(lab, args.test, '测试文件')

    const r = await runProcess(argv, {
      signal: exec.signal,
      env: { ORCH_OUT: ORCH_DIR },
    })
    // 1 = 检查不通过，是正常结果；--json 时保持纯 stdout 别被 stderr 破坏
    return finishProcess(r, {
      label: 'run_pipeline', okCodes: [0, 1], json: args.json === true,
    })
  },
})

/**
 * 注册 orch_check 和 orch_pipeline。
 *
 * @param {Function} reg          注册函数（只注册 enabled 的）
 * @param {string}   labDefault   默认 lab 目录
 * @param {Function} requireFile  检查文件是否存在的辅助函数
 */
export function registerCheckAndPipeline(reg, labDefault, requireFile) {
  reg('check', makeCheckTool(
    'orch_check',
    '快速检查（三步）：preflight（测试语法+有断言+真的 import 了被测模块）+ '
    + 'impl_usable（被测代码能编译能导入）+ discrimination（空实现必须红、哑实现必须产生失败）。'
    + '适合每轮改完立刻验一下，比较快。',
    false,
    labDefault,
    requireFile,
  ))

  reg('pipeline', makeCheckTool(
    'orch_pipeline',
    '检查「这份实现配这份测试」合不合格。分五步，但**不是每次都跑全**：'
    + '①②③ 每轮都跑：preflight（测试语法+有断言）+ impl_usable（实现能导入）'
    + '+ discrimination（空实现必须红、哑实现必须失败）。'
    + '④⑤ 只在「题目注册 / 测试变更」时跑：subtle（五种错误变体）+ coverage/branch。'
    + '⚠ subtle 那一步的「五种变体」是针对特定题型硬编码的'
    + '（当前只覆盖 parse_duration 那类时间解析题），换别的题型这一步不适用，别指望它。'
    + '不加 full 时只跑 ①②③（快）；加 full 才强制跑全部五步。',
    true,
    labDefault,
    requireFile,
  ))
}
