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
      "什么时候用：需要模型实际改文件，并由你指定的验收命令客观判定交付结果时，用这个工具。\n"
      + "\n"
      + "四个必填字段：\n"
      + "· task：具体目标、边界和交付物，写到能被验收判定。\n"
      + "· model：你环境中可用的模型标识，可写 provider:model（见 orch_models 列出现有模型）。\n"
      + "· workdir：任务工作目录，绝对路径或相对 orchestrator 目录；不存在会自动创建。\n"
      + "  请用独立任务目录，不要直接用真项目。\n"
      + "· verify：验收命令。推荐写成 JSON argv 数组的字符串（不是直接传数组），以 shell=False 执行。\n"
      + "  验收脚本放 workdir 外，用参数传入 workdir —— 这样模型改不到它。\n"
      + "\n"
      + "最小例子：\n"
      + "```json\n"
      + "{\n"
      + "  \"task\": \"在 workdir 创建 calc.py，提供 add(a,b)，对整数返回精确的和；不打印、不读输入。\",\n"
      + "  \"model\": \"deepseek:deepseek-chat\",\n"
      + "  \"workdir\": \"D:/work/calc-task\",\n"
      + "  \"verify\": \"[\\\"python\\\",\\\"D:/checks/verify_calc.py\\\",\\\"D:/work/calc-task\\\"]\"\n"
      + "}\n"
      + "```\n"
      + "（verify_calc.py 里 import 被测文件并 assert，见 README「验收命令怎么写」）\n"
      + "\n"
      + "★ 三态返回 —— 这是本工具存在的理由，不要只看 ok/not ok：\n"
      + "· verified_pass：验收命令退出码 0。按此验收范围交付。\n"
      + "· verified_fail：验收执行了，退出码非 0。按失败输出修，再验。\n"
      + "  配 fallbackModel 时可换模型重跑，受 maxAttempts 限制。\n"
      + "· unverified：验收器本身跑不了（路径错/超时/JSON 错）。\n"
      + "  ⚠ 这不能当成功，也不能当产物失败 —— 先修验收器，不要升级模型。\n"
      + "  这就是「验收器坏了」和「活没干好」的区别，别混。\n"
      + "\n"
      + "【安全边界】这不是沙箱。它防模型失误和偷懒，不防蓄意对抗\n"
      + "（模型和你在同一用户、同一权限、同一台机器上执行）。\n"
      + "完整的「防什么、不防什么、verified_pass 到底证明了什么」见 README 的\n"
      + "「orch_deliver 的安全边界」一节 —— 用这个工具前值得读一遍。",
    parameters: {
      task: {
        type: 'string',
        required: true,
        description: '要做什么。写清楚规格、边界、交付物形态。',
      },
      model: {
        type: 'string',
        required: true,
        description: '主模型标识，填写当前环境中可用的模型名；可写 provider:model。',
      },
      workdir: {
        type: 'string',
        required: true,
        description: '工作目录（绝对路径，或相对 orchestrator 目录）。不存在会自动建。',
      },
      verify: {
        type: 'string',
        required: true,
        description:
          '验收命令。**推荐写成 argv 数组的 JSON**，例如 '
          + '`["python","-c","import calc; assert calc.add(2,3)==5"]`。'
          + '这样走 shell=False，最安全。'
          + '也可以写普通命令字符串（会被拆成 argv，仍不过 shell）。'
          + '\n\n'
          + '**重要：验收脚本不要放在 workdir 里。** 被测模型能写 workdir，'
          + '它可以把验收脚本改成「永远 exit 0」来伪造 verified_pass。'
          + '（实测复现过：产物是错的 41，但 verify.py 被篡改后系统判了 PASS。）'
          + '正确做法：验收脚本放在 workdir 外面，用参数把 workdir 路径传给它，'
          + '例如 `["python","D:/checks/verify_calc.py","D:/work/my_task"]`。'
          + '如果检测到验收命令引用了 workdir 内的文件，会打印警告，'
          + '且报告里 verify_isolation.safe 会是 false。'
          + '\n\n'
          + '注意：验收程序不存在 / 超时 / JSON 写坏，会返回 unverified，不会当成功。',
      },
      deliverable: {
        type: 'string',
        description: '要交什么（文件路径或描述），只用于报告里显示。',
      },
      fallbackModel: {
        type: 'string',
        description:
          '验收失败后换哪个模型重跑一次。不给就不升级。'
          + '只在 verified_fail 时触发 —— unverified 不升级（换模型修不好验收器）。',
      },
      maxSeconds: {
        type: 'number',
        description: '每轮执行上限秒数，默认 1800。',
      },
      maxAttempts: {
        type: 'number',
        description: '最多几轮，默认 2（主模型 + 一次升级）。',
      },
      allow: {
        type: 'string',
        description: '允许模型执行的命令前缀，逗号分隔。默认 "python,g++,gcc,node"。',
      },
      mode: {
        type: 'string',
        enum: ['sync', 'async'],
        description:
          'sync（默认）：等任务跑完、拿到三态结论再返回。'
          + '**这一轮对话要等它。**\n'
          + 'async：立刻返回 job_id，任务在 detached 子进程里跑。'
          + '**这一轮对话不用等它**（但结论也不会自动回来）。\n'
          + '⚠ async 需要面板「设置」页打开「允许异步派活」，否则会被拒绝。',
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
      // ★ 2026-11-29（67doge67指出：「如果他不知道有异步，那异步等于没实现」）：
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
      const argv = [
        PYTHON,
        path.join(ORCH_DIR, scriptName),
        '--task', args.task,
        '--model', args.model,
        '--workdir', wd,
        '--max-seconds', String(args.maxSeconds ?? 1800),
        '--max-attempts', String(args.maxAttempts ?? 2),
      ]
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
