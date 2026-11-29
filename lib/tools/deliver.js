/**
 * dsh-orch / lib/tools/deliver.js —— orch_deliver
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
 * 注册 orch_deliver。
 *
 */
export function registerDeliver(reg) {
  reg('deliver', {
    name: 'orch_deliver',
    description:
      '改文件 + 用你给的验收命令客观判定。返回三态：verified_pass=验收命令返回0（可能是真过，也可能你的尺子太松） / verified_fail=跑完了但确实不过 / unverified=没完成有效验收（验收器坏了/超时/被篡改 —— 这不是失败，是「未验证」）。★ verify 脚本必须放在 workdir 外面（否则被测模型能篡改它伪造通过）。★ 派活优先用它；纯问答才用 orch_dispatch。',
    parameters: {
      task: {
        type: 'string',
        required: true,
        description: '要做什么。三行就够：目标 / 边界（可省）/ 验收。',
      },
      model: {
        type: 'string',
        required: true,
        description: '模型标识，如 provider:model。',
      },
      workdir: {
        type: 'string',
        required: true,
        description: '工作目录（模型只能在这读写，越界会被拒）。',
      },
      verify: {
        type: 'string',
        required: true,
        description:
          '验收命令。推荐 argv 数组的 JSON（shell=False）；也可写命令字符串。★ 脚本要放 workdir 外面。详见 accounts/dsh-orch.md',
      },
      deliverable: {
        type: 'string',
        description: '要交什么（文件路径或描述），只用于报告里显示。',
      },
      fallbackModel: {
        type: 'string',
        description:
          '验收失败后换的模型。只在 verified_fail 时触发。',
      },
      maxSeconds: {
        type: 'number',
        description: '每轮执行上限秒数，默认 1800。',
      },
      maxAttempts: {
        type: 'number',
        description: '最多几轮，默认 2。',
      },
      allow: {
        type: 'string',
        description: '允许模型执行的命令前缀，逗号分隔。默认 "python,g++,gcc,node"。',
      },
      mode: {
        type: 'string',
        enum: ['sync', 'async'],
        description:
          'sync=等结果（默认）；async=立刻返回 job_id（需面板开「允许异步派活」）。',
      },
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: value }],
    },
    async execute(args, exec) {

      exec.signal.throwIfAborted()
      requireNotOption(args.task, 'task')                    // G 同源
      requireNotOption(args.model, 'model')
      requireNotOption(args.fallbackModel, 'fallbackModel')
 // fallbackModel 是可选的；传了空串或纯空白等于没传，但传了「--xxx」要拦
      if (args.fallbackModel !== undefined
          && String(args.fallbackModel).trim() !== ''
          && String(args.fallbackModel).trim().startsWith('--')) {
        throw new Error('fallbackModel 不能是另一个参数名：' + args.fallbackModel)
      }
      assertNumber(args.maxSeconds, 'maxSeconds', { min: 1, max: 86400 })
      assertNumber(args.maxAttempts, 'maxAttempts', { min: 1, max: 5, integer: true })

      const wd = path.isAbsolute(args.workdir)
        ? args.workdir
        : path.join(ORCH_DIR, args.workdir)
      if (fs.existsSync(wd) && !fs.statSync(wd).isDirectory()) {
        throw new Error(`workdir 指向的是文件不是目录: ${wd}`)
      }

      // 2026-11-28 起走 orch_chain.py（事件链）：
      //   链 = route → agent → check →（失败则升级重试）→ 判定
      //   和 orch_deliver.py 功能对齐（retry/防篡改/真项目检查都有），
      //   区别是返回里多了 chain 数组（每一步的过程记录）。
      // ★ 2026-11-29（指出：「如果他不知道有异步，那异步等于没实现」）：
      //
      //   原来这里**永远**走 orch_chain.py，而 chain 没有 async 模式。
      //   我加的 async 只在 orch_deliver.py 里 —— 但工具层根本不调它。
      //   于是「async 实现了，但主模型永远用不到」= 等于没实现。
      //
      //   修法：mode=async 时改调 orch_deliver.py（它有 --mode async）。
      //   ⚠ 代价：走 deliver 就**没有 chain 数组**（过程记录）。
      //     这是有意的权衡 —— async 优先，过程记录在 sync 路径里保留。
      const isAsync = (args.mode === 'async')
      const scriptName = isAsync ? 'orch_deliver.py' : 'orch_chain.py'
      // ★ 2026-11-29 加：把会话 id 传到状态文件（用户：「每个对话的面板
      //   完全独立，这样更能知道这个活是在跟谁派的」）。
      //
      //   exec.agent?.session?.id —— dsh-memento 也用这个写法（98 处）。
      //   取不到时用空串，**不能因此报错**（老宿主可能没这个字段）。
      const sessionId = (exec && exec.agent && exec.agent.session
                         && exec.agent.session.id) || ''
      const argv = [
        PYTHON,
        path.join(ORCH_DIR, scriptName),
        '--task', args.task,
        '--model', args.model,
        '--workdir', wd,
        '--max-seconds', String(args.maxSeconds ?? 1800),
        '--max-attempts', String(args.maxAttempts ?? 2),
      ]
      if (sessionId) argv.push('--session-id', sessionId)
      if (args.verify) argv.push('--verify', args.verify)
      if (args.fallbackModel) argv.push('--fallback-model', args.fallbackModel)
      if (args.allow) argv.push('--allow', args.allow)
      if (isAsync) argv.push('--mode', 'async')
      // 注意：不传 --force-real-repo。
      // 原来 orch_deliver.py 的 execute 也没有透传它（schema 里没这个参数），
      // 为了「行为完全一致」，这里也不加。想用的话从命令行直接跑 chain。

      const r = await runProcess(argv, {
        signal: exec.signal,
 // 超时要算三部分：每轮执行 + 每轮验收 + 余量。
 // 原来只算了执行，验收时间（默认 300 秒 × 轮数）漏了 —— 验收跑得慢就会被误杀。
        timeoutMs: Math.min(
          (args.maxSeconds ?? 1800) * 1000 * (args.maxAttempts ?? 2)
            + 300 * 1000 * (args.maxAttempts ?? 2)
            + 300000,
          14400000,
        ),
      })
 // 退出码语义：
 // 0 = verified_pass 1 = verified_fail 3 = unverified 2 = 参数错
      // ★ 2026-11-28：非 --json 时，别把整坨 JSON 丢给用户 ——
      //   那里面 chain 是几千字符，混在一起看不出「第 2 轮失败」。
      //   先解析出 summary（orch_chain.py 生成的），优先显示它。
      //
      //   为什么放在 finishProcess **之前**：finishProcess 在退出码不对时会
      //   throw，那时也需要 summary 才能说清「哪一步失败」。
      const out = (r.stdout || '').trim()
      let summary = null
      let parsed = null
      if (out.startsWith('{')) {
        try {
          parsed = JSON.parse(out)
          summary = parsed && parsed.summary
        } catch (e) { /* 不是合法 JSON 就按原文处理 */ }
      }

      const res = finishProcess(r, {
        label: 'orch_deliver',
        okCodes: [0, 1, 3],
        json: args.json === true,
      })

      // --json：原样给（调用方要机器可读）
      if (args.json === true) return res

      // 非 --json：给「状态 + 摘要」，比整坨 JSON 有用得多
      if (parsed && typeof res === 'string' && res.startsWith('{')) {
        const st = parsed.status || '(未知)'
        return '状态: ' + st + '\n'
          + (parsed.verdict ? '判定: ' + String(parsed.verdict).slice(0, 300) + '\n' : '')
          + (summary ? '\n经过：\n' + summary + '\n' : '')
          + '\n（要看完整 JSON 用 --json）'
      }
      return res
    },
  })
}
