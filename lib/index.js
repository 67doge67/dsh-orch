/**
 * dsh-orch —— 多模型编排插件
 *
 * 把编排系统的四个能力暴露成 agent 工具：
 * orch_dispatch 派活给一个指定模型，返回它的原话
 * orch_review 审阅回路：A 写 → B 审 → 意见回灌 A（最多 N 轮）
 * orch_check 六步检查链（preflight / impl_usable / discrimination / subtle / coverage / branch）
 * orch_pipeline 完整 pipeline（检查链 + schema 校验），返回结构化 CheckReport
 *
 * 实现方式：这些能力在 python/ 目录的脚本里，
 * 插件只负责用 execFile 调它们，把 stdout 拿回来。
 *
 * 为什么不在 JS 里重写：Python 那边的检查链已经验证过（13/13 终态、9/9 隔离、11/11 schema、
 * 三道 pipeline 全 PASS），重写一遍等于把验证作废。
 */

import { execFile, spawn } from 'node:child_process'
import net from 'node:net'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import fs from 'node:fs'

// ---------------------------------------------------------------------------
// 路径解析：能探测的探测，不能探测的读配置
//
// 设计要求（2026-11-27）：
// 「这里面所有的都是槽位，而不是固定的。
// 因为如果我们把它放到其他环境里面去，或者是其他人用的话，就会出问题。」
//
// 所以解析顺序是：
// ① 环境变量（DSH_ORCH_DIR / DSH_ORCH_PYTHON）—— 显式指定最优先
// ② ~/.dsh/orch-config.json 里的 paths.orchestrator / paths.python
// ③ 从插件自己的位置推断（找相邻的 orchestrator 目录）
// ④ 最后才是本机默认值（只作最后兜底，不再是唯一出路）
//
// 解析不出来时不静默失败 —— 报一个能看懂的错误。
// ---------------------------------------------------------------------------

import os from 'node:os'

// 读某个岗位槽位里坐着谁（orch-config.json 的 slots.<name>.model）
// 配置 / 路径 / 环境检查已经拆到 lib/config.js（2026-11-28）
// 拆的理由：index.js 原来 1545 行，配置和工具注册挤在一起看不懂。
// 拆的约束：只搬代码不改行为 —— 拆前拆后跑了 --live 对比，工具列表一致。
import {
  readSlotModel,
  readOrchConfig,
  resolveOrchDir,
  resolvePython,
  ORCH_DIR,
  PYTHON,
  ENV_PROBLEMS,
  DEFAULT_TIMEOUT_MS,
} from './config.js'

// 下面这段是原来 index.js 里的 config 段（现在在 lib/config.js）：
// readSlotModel / readOrchConfig / ORCH_CONFIG / resolveOrchDir / resolvePython
// ORCH_DIR / PYTHON / checkOrchEnv / ENV_PROBLEMS / DEFAULT_TIMEOUT_MS
// 一个都不在这里了。改配置相关的东西去 lib/config.js。

// DEFAULT_TIMEOUT_MS 现在从 lib/config.js import（2026-11-28 拆文件）

// ---------------------------------------------------------------------------
// 工具函数
// ---------------------------------------------------------------------------

// 进程执行 + 统一收尾已经拆到 lib/process.js（2026-11-28，第二步）
// runProcess / finishProcess 不在这里了。改它们去 lib/process.js。
import { runProcess, finishProcess } from './process.js'
import { registerCheckAndPipeline } from './tools/check.js'
import { registerRoute } from './tools/route.js'
import { registerVision } from './tools/vision.js'
import { registerGate } from './tools/gate.js'
import { registerDispatch } from './tools/dispatch.js'
import { registerReview } from './tools/review.js'
import { registerDeliver } from './tools/deliver.js'
import { registerModels } from './tools/models.js'
import { registerMany } from './tools/many.js'
import { registerAgent } from './tools/agent.js'

// 参数校验已经拆到 lib/validate.js，调模型拆到 lib/model.js（2026-11-28）
// askModel / splitModel / assertNumber / requireFile / requireNotOption /
// checkJudgeTemplate 都不在这里了。改它们去那两个文件。
import {
  assertNumber,
  requireFile,
  requireNotOption,
  checkJudgeTemplate,
} from './validate.js'
import { askModel, splitModel } from './model.js'

// ---------------------------------------------------------------------------
// 插件入口
// ---------------------------------------------------------------------------

export default {
  name: 'dsh-orch',

  apply(ctx) {
    // ★ 2026-11-28：DSH 一启动就拉起面板（67doge67报的「面板不自启」）
    //
    // 根因不是「不能自启」，是三方都不管：apply() / --install / client.js
    // （client.js 是浏览器代码，物理上不能起进程）—— 所以谁也没启动它。
    // 现在：插件加载时起一个 detached 面板进程，client.js 只负责找到它。
    // 三条约束：只起一次（先探端口）/ 失败不抛（不影响工具）/ 可在配置里关。
    startPanelOnce()

 // ctx.tools 需要先 inject 才能用（Cordis 的服务依赖机制）
    ctx.inject(['tools'], (scope) => {
      try {
        registerAllTools(scope)
      } catch (e) {
 // 把「哪个工具、什么原因」说清楚。
 // 不要在这里吞掉 —— 让 cordis 把插件标记为加载失败，
 // 用户才能知道「哦，是这个插件没起来」，而不是「工具神秘消失」。
        const name = e?.toolName ? `（做 ${e.toolName} 时）` : ''
        throw new Error(
          `[dsh-orch] 注册工具失败${name}：${e?.message || e}\n`
          + '  这不是你调用错了 —— 是插件加载阶段就失败了。\n'
          + '  排查：python orch_setup.py（会检查环境）或 python orch_doctor.py'
        )
      }
    })
  },
}

/**
 * 起一个 detached 的面板进程（DSH 一启动就跑）。
 *
 * 三个设计点：
 *   ① **只起一次**：先用 TCP 探一下 8765-8800，有服务在跑就直接返回。
 *      多开 DSH 时不会起一堆面板抢端口。
 *   ② **失败不抛**：面板是可选组件（README 里标了「不想要可以整个删掉」），
 *      它起不来不该影响 11 个工具。只写一行日志。
 *   ③ **可以关**：orch-config.json 里 `panel.autoStart = false` 就不起。
 */
function startPanelOnce() {
  try {
    const home = process.env.DSH_HOME || path.join(os.homedir(), '.dsh')

    // ---- 用户关掉了就别起 ----
    try {
      const cfgPath = path.join(home, 'orch-config.json')
      if (fs.existsSync(cfgPath)) {
        const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'))
        const panel = cfg && cfg.panel
        if (panel && panel.autoStart === false) return
      }
    } catch (e) { /* 读不到配置 → 按默认（起） */ }

    // ★ ORCH_DIR 已经指向包里的 python/ 目录（不是包根），
    //   所以面板脚本是 ORCH_DIR/orch_panel.py，不要再拼一层 python。
    const script = path.join(ORCH_DIR, 'orch_panel.py')
    if (!fs.existsSync(script)) return

    // ---- 已经有面板在跑就不重复起 ----
    // ★ 注意：这个文件是 ESM（用 import），**不能用 require()** ——
    //   原来写 require('node:net') / require('node:child_process')，
    //   在 ESM 里 require 未定义，被 try/catch 静默吞掉，
    //   于是 spawn 从来没执行过（面板永远起不来）。
    //   现在改用顶部的 import。
    const probe = (port) => new Promise((resolve) => {
      const s = new net.Socket()
      const done = (ok) => { try { s.destroy() } catch (e) {} resolve(ok) }
      s.setTimeout(120)
      s.once('connect', () => done(true))
      s.once('timeout', () => done(false))
      s.once('error', () => done(false))
      s.connect(port, '127.0.0.1')
    })

    const ports = []
    for (let p = 8765; p <= 8800; p++) ports.push(p)

    // ★ 2026-11-28 修（实测发现 9 个面板进程同时起来）：
    //
    //   竞态在这里：如果同时有 N 个 DSH 会话调 startPanelOnce()，
    //   N 个都在「探端口」阶段（那时都还没起面板）→ N 个都判「没有」→ N 个都 spawn。
    //   而 orch_panel.py 是「端口被占就往后找」（8765→8776），
    //   于是 9 个进程分别占了 8765-8773，一个都不退出。
    //
    //   这不是理论问题 —— 实测看到 9 个同秒起的进程。
    //
    //   修法：spawn 前抢一个**文件锁**（open(wx) 是原子的）。
    //   抢到的那个负责起，其它的直接返回。
    //   锁文件 60 秒后自动作废（防止上次崩溃留下的锁卡死下次启动）。
    const lockPath = path.join(home, 'orch-panel-start.lock')
    let gotLock = false
    try {
      // 先看锁是不是过期的（超过 60 秒 = 上次崩了，抢过来）
      if (fs.existsSync(lockPath)) {
        const age = Date.now() - fs.statSync(lockPath).mtimeMs
        if (age > 60000) {
          try { fs.unlinkSync(lockPath) } catch (e) {}
        }
      }
      fs.writeFileSync(lockPath, String(process.pid), { flag: 'wx' })
      gotLock = true
    } catch (e) {
      // 锁被别的进程抢到了 → 它负责起，我们不管
      gotLock = false
    }

    Promise.all(ports.map(probe)).then((oks) => {
      if (oks.some(Boolean)) return        // 已经有在跑的，别起第二个
      if (!gotLock) return                 // 锁在别人手里 —— 让它去起
      try {
        const child = spawn(
          PYTHON,
          [script, '--no-browser'],
          {
            detached: true,
            stdio: 'ignore',
            cwd: ORCH_DIR,
            env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
          },
        )
        // 让父进程不因为这个子进程活着而无法退出
        child.unref()
      } catch (e) {
        // 起不来就算了 —— 面板是可选的，不能因为它影响工具
        try {
          console.error('[dsh-orch] 面板没起来（不影响工具）：'
                        + (e && e.message ? e.message : e))
        } catch (e2) { /* 连日志都写不了就彻底放弃 */ }
      }
    }).catch(() => { /* 探测失败也不算错 */ })
  } catch (e) {
    /* startPanelOnce 整体不许抛 —— 它在 apply() 的最前面 */
  }
}


function registerAllTools(ctx) {
 // ---- 环境检查：有问题就 throw，不要静默注册 ----
 //
 // 为什么 throw 而不是 console.warn（2026-11-28 改）：
 // 这三项（ORCH_DIR / orch_agent.py / PYTHON）任何一项失败，
 // 11 个工具全都跑不了。原来只 warn 进 boot.log，
 // 用户在界面上看到的是「插件装好了但工具一个都没有」，
 // 然后开始怀疑是插件坏了、是 DSH 坏了、是自己装错了。
 //
 // throw 之后 cordis 会把插件标记为加载失败，
 // 用户能在插件列表/日志里直接看到「dsh-orch 加载失败：<原因>」。

  // ──────────────────────────────────────────────────────────────
  // tools.enabled：默认只注册 3 个核心工具（2026-11-28 加）
  //
  // 为什么（外部审计的原话）：
  //   「三件事混装——委派、判分评测、模型注册。
  //    你说不清它到底是一个插件还是一个平台。」
  //
  // 现在：默认 deliver / agent / vision，其余 8 个要显式打开。
  // 语义定义见 docs/tools-enabled-spec.md
  // ──────────────────────────────────────────────────────────────
  const DEFAULT_TOOLS = ['deliver', 'agent', 'vision']
  const ALL_TOOLS = ['dispatch', 'review', 'agent', 'many', 'models',
                     'gate', 'route', 'vision', 'deliver', 'check', 'pipeline']

  function readEnabledTools() {
    // 从 orch-config.json 读 tools.enabled；没有就用默认值
    let list = DEFAULT_TOOLS
    try {
      const cfgPath = path.join(
        process.env.DSH_HOME || path.join(os.homedir(), '.dsh'),
        'orch-config.json')
      if (fs.existsSync(cfgPath)) {
        const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'))
        const t = cfg && cfg.tools && cfg.tools.enabled
        if (Array.isArray(t) && t.length) list = t
      }
    } catch (e) {
      // 读配置失败 → 用默认值，不让插件起不来
    }

    // 校验：不认识的短名要 warn（不 throw）
    const unknown = list.filter((n) => !ALL_TOOLS.includes(n))
    if (unknown.length) {
      // eslint-disable-next-line no-console
      console.warn('[dsh-orch] tools.enabled 里有不认识的名字：'
        + unknown.map((x) => JSON.stringify(x)).join(', ')
        + '\n           可用的有：' + ALL_TOOLS.join(', ')
        + '\n           已忽略它们，其余照常注册。')
    }
    return new Set(list.filter((n) => ALL_TOOLS.includes(n)))
  }

  const ENABLED = readEnabledTools()

  // reg(短名, 工具定义) —— 只注册 enabled 的
  // 这是唯一改动点：把 ctx.tools.register({...}) 换成 reg('name', {...})
  const reg = (shortName, def) => {
    if (!ENABLED.has(shortName)) return
    ctx.tools.register(def)
  }

  // 出厂时没开任何工具 → 至少给个提示（不然用户以为插件坏了）
  if (!ENABLED.size) {
    // eslint-disable-next-line no-console
    console.warn('[dsh-orch] tools.enabled 里一个能用的名字都没有，'
      + '不会注册任何工具。\n           默认应该是：'
      + DEFAULT_TOOLS.join(', '))
  }

  if (ENV_PROBLEMS.length) {
    const msg = 'dsh-orch 环境检查失败，工具没有注册：\n'
      + ENV_PROBLEMS.map((m, i) => `  ${i + 1}. ${m}`).join('\n')
      + '\n\n这三项任何一项失败，11 个工具都跑不了 —— 所以这里直接拒绝加载，'
      + '\n而不是注册一堆调用时才失败的壳。'
    throw new Error(msg)
  }
    const labDefault = process.env.DSH_ORCH_LAB || path.join(ORCH_DIR, 'lab')

    // orch_dispatch 已经拆到 lib/tools/dispatch.js（2026-11-28）
    registerDispatch(reg)

    // orch_review 已经拆到 lib/tools/review.js（2026-11-28）
    registerReview(reg, labDefault)

 // -----------------------------------------------------------------
 // 3. orch_check / orch_pipeline —— 检查链
 // -----------------------------------------------------------------
    // orch_check / orch_pipeline 已经拆到 lib/tools/check.js（2026-11-28）
    // 这两个是 makeCheckTool 造出来的，所以连工厂函数一起搬走了。
    registerCheckAndPipeline(reg, labDefault, requireFile)

    // orch_agent 已经拆到 lib/tools/agent.js（2026-11-28）
    registerAgent(reg)

    // orch_many 已经拆到 lib/tools/many.js（2026-11-28）
    registerMany(reg)

    // orch_models 已经拆到 lib/tools/models.js（2026-11-28）
    registerModels(reg)

 // -----------------------------------------------------------------
 // 5.7 orch_gate —— 评审员（门卫）
 //
 // 设计依据（2026-11-27）：
 // 「靠流程来让 AI 知道要干什么事情，而不是全部都机械地来做。
 // 评审员本来每次都是一个新的对话。
 // 他在干这件事情之前，他就有提示词告诉他他要干的事情是什么。」
 //
 // 所以这个工具不判断任何东西 —— 它做的是：
 // 起一个新会话，把 GATEKEEPER-PROMPT.md 作为 system prompt 交给它，
 // 再把产物和「它该干什么」一起给它，收回结论。
 //
 // 为什么这样设计：
 // 不是让「同一个 AI」记住自己是评审员（那会忘），
 // 而是每次新建一个会话 —— 它一上来，职责就在它的上下文里。
    // orch_gate 已经拆到 lib/tools/gate.js（2026-11-28）
    registerGate(reg)

 // -----------------------------------------------------------------
 // 6. orch_route —— 按任务类型与难度推荐模型（只建议，不拦截）
 // -----------------------------------------------------------------
    // orch_route 已经拆到 lib/tools/route.js（2026-11-28）
    registerRoute(reg, requireNotOption)

    // orch_vision 已经拆到 lib/tools/vision.js（2026-11-28）
    registerVision(reg)


    // orch_deliver 已经拆到 lib/tools/deliver.js（2026-11-28）
    registerDeliver(reg)
}
