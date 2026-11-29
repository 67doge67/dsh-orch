// tests/contract.test.mjs —— 工具注册契约测试
//
// 为什么要有这个（2026-11-27）：
//   插件是个 ESM 模块，apply(ctx) 里往 ctx.tools.register() 注册 11 个工具。
//   这些工具的名字、required 字段、enum 是「用户看到的契约」——
//   改坏一个，宿主会拒调用或者把无效参数传给 Python，而且没人会发现。
//
//   这个测试用假的 ctx 捕获注册，把契约钉死。
//
// 跑法：node --test tests/
// 依赖：无（只用 node 内置）

import { test } from 'node:test'
import assert from 'node:assert/strict'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const PKG_ROOT = path.resolve(HERE, '..')

// 期望的工具清单（顺序无关，但集合必须精确相等）
const EXPECTED_TOOLS = [
  'orch_dispatch',
  'orch_review',
  'orch_check',
  'orch_pipeline',
  'orch_agent',
  'orch_many',
  'orch_models',
  'orch_gate',
  'orch_route',
  'orch_deliver',
  'orch_vision',
]

// 每个工具必须有的参数（名字 -> 是否 required）
// 只钉最关键的几个，不是全量 schema —— 全钉会让测试变成实现的复印机
// 每个工具必须有的参数（名字 -> 是否 required）
// 2026-11-27 补全：之前只钉了部分字段（SOL 在阶段 3 验收时指出）
// 判据是「用户抄错这个字段会直接失败」的那些，不是全量抄 schema
const REQUIRED_PARAMS = {
  orch_dispatch: { prompt: true, model: false },
  orch_review:   { task: true, test: true, impl: false, aModel: false, bModel: false },
  orch_agent:    { model: true, task: true, workdir: true },
  orch_many:     { task: true, models: true, outRoot: true },
  // ★ 2026-11-29 改：action 有 enum，DSH 不接受 enum + required 并存（判 ambiguous）
//   所以 required 从 true 改成 false，「必填」写进 description。
orch_models:   { action: false, provider: false, comment: false },
  orch_gate:     { artifact: true, purpose: true, model: false },
  // ★ 2026-11-29 改：task 有 enum，同上
orch_route:    { task: false },
  orch_deliver:  { task: true, workdir: true },
}

// 每个工具必须有的 enum（钉住取值，防止改坏）
const REQUIRED_ENUMS = {
  orch_models: {
    action: ['list', 'pending', 'probe', 'review'],
    position: ['expert', 'expert_dirty', 'worker', 'weak', 'broken', 'unusable'],
  },
  orch_route: {
    task: ['code_write', 'code_review', 'long_task', 'research', 'quick_check'],
    // difficulty 故意不钉 enum（2026-11-27）：
    //   档位是数据（model_capabilities.json），不是代码。
    //   钉了 enum 就等于把数据抄进测试，加一档要改三处。
  },
}

// ---------------------------------------------------------------------------
// 假 ctx：捕获所有 tools.register 的调用
// ---------------------------------------------------------------------------
function makeFakeCtx() {
  const registered = []
  const ctx = {
    tools: {
      register(def) {
        registered.push(def)
        return () => {}
      },
    },
    // plugin 用了 ctx.inject(['tools'], cb)
    inject(_deps, cb) {
      cb(ctx)
    },
    effect() {},
    on() {},
    logger: { info() {}, warn() {}, error() {}, debug() {} },
    config: {},
  }
  return { ctx, registered }
}

// ---------------------------------------------------------------------------
// 加载插件并收集注册
// ---------------------------------------------------------------------------
// 契约测试要验「11 个工具全部注册」，但 2026-11-28 之后默认只注册 3 个
// （tools.enabled 默认 deliver/agent/vision）。
// 所以这里先造一个临时 DSH_HOME + 全开配置，跑完恢复。
//
// ⚠ 这段是 2026-11-28 加的：CI 挂了三次才发现 —— 我改了默认行为，
//    测试还断言 11 个，本地因为有自己的 orch-config.json（全开）所以看不出来。
const ALL_TOOLS = ['dispatch', 'review', 'agent', 'many', 'models',
  'gate', 'route', 'vision', 'deliver', 'check', 'pipeline']

async function loadTools() {
  const fs = await import('node:fs')
  const os = await import('node:os')

  // 造临时 DSH_HOME，写全开配置
  const savedHome = process.env.DSH_HOME
  const tmpHome = fs.mkdtempSync(os.tmpdir() + '/orch-contract-')
  fs.mkdirSync(tmpHome + '/tools', { recursive: true })
  fs.writeFileSync(tmpHome + '/tools/llm_chat.py', '# fake\n')
  fs.writeFileSync(tmpHome + '/orch-config.json',
    JSON.stringify({ tools: { enabled: ALL_TOOLS } }, null, 2))
  process.env.DSH_HOME = tmpHome

  try {
    // Windows 上 import() 必须用 file:// URL，不能直接吃绝对路径
    const entry = pathToFileURL(path.join(PKG_ROOT, 'lib', 'index.js')).href
    const mod = await import(entry)
    const plugin = mod.default || mod
    const { ctx, registered } = makeFakeCtx()

    assert.equal(typeof plugin.apply, 'function', '插件必须导出 apply(ctx)')
    plugin.name && assert.equal(typeof plugin.name, 'string', '插件 name 应该是字符串')

    plugin.apply(ctx)

    // 有些注册可能通过 makeCheckTool 这类工厂，最终也调 ctx.tools.register
    // 所以 registered 里应该有全部 11 个（因为配置全开了）
    return registered
  } finally {
    // 恢复 + 清理
    if (savedHome === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = savedHome
    try {
      fs.rmSync(tmpHome, { recursive: true, force: true })
    } catch (e) { /* 清不掉就算了 */ }
  }
}

// ---------------------------------------------------------------------------
// 测试
// ---------------------------------------------------------------------------

test('工具数量是 11 个（一个不多一个不少）', async () => {
  const tools = await loadTools()
  const names = tools.map(t => t.name).filter(Boolean)

  assert.equal(names.length, 11,
    `应该注册 11 个工具，实际 ${names.length} 个：${names.join(', ')}`)

  // 精确集合相等（不是「包含」——多了少了都要报）
  const actual = [...names].sort()
  const expected = [...EXPECTED_TOOLS].sort()
  assert.deepEqual(actual, expected,
    `工具集合不匹配\n  期望: ${expected.join(', ')}\n  实际: ${actual.join(', ')}`)
})

test('每个工具都有 description 和 parameters', async () => {
  const tools = await loadTools()
  for (const t of tools) {
    assert.ok(t.name, '工具必须有 name')
    assert.equal(typeof t.description, 'string',
      `${t.name} 的 description 必须是字符串`)
    assert.ok(t.description.length > 30,
      `${t.name} 的 description 太短（${t.description?.length} 字符）—— 用户看不懂它是干什么的`)
    assert.equal(typeof t.parameters, 'object',
      `${t.name} 必须有 parameters 对象`)
    assert.equal(typeof t.execute, 'function',
      `${t.name} 必须有 execute 函数`)
  }
})


test('★ 每个工具都必须有合法的 output（DSH 强制要求，缺一个全部注册失败）', async () => {
  const tools = await loadTools()
  const problems = []

  for (const t of tools) {
    // DSH 源码的检查（app.asar 里搜 "must declare output"）：
    //   throw new TypeError(`tool "${name}" must declare output { schema, render, presentationMeta? }`)
    // 意思是 output 必须是对象，且 render 必须是函数。
    const o = t.output
    if (o === undefined || o === null) {
      problems.push(`${t.name}: 没有 output —— 会导致全部工具注册失败`)
      continue
    }
    if (typeof o !== 'object' || Array.isArray(o)) {
      problems.push(`${t.name}: output 应该是对象，实际 ${typeof o}`)
      continue
    }
    if (typeof o.render !== 'function') {
      problems.push(`${t.name}: output.render 必须是个函数`)
    }
    if (o.presentationMeta !== undefined && typeof o.presentationMeta !== 'function') {
      problems.push(`${t.name}: output.presentationMeta 如果写了必须是函数`)
    }
  }

  assert.deepEqual(problems, [],
    `有工具缺 output，DSH 会拒绝注册它（而且前面的会一起回滚，等于全灭）：\n  `
    + problems.join('\n  '))
})

test('关键参数存在，且 required 标记正确', async () => {
  const tools = await loadTools()
  const byName = Object.fromEntries(tools.map(t => [t.name, t]))

  for (const [toolName, params] of Object.entries(REQUIRED_PARAMS)) {
    const t = byName[toolName]
    assert.ok(t, `找不到工具 ${toolName}`)

    for (const [paramName, shouldBeRequired] of Object.entries(params)) {
      const p = t.parameters[paramName]
      assert.ok(p, `${toolName} 缺少参数 ${paramName}`)

      const isRequired = p.required === true
      assert.equal(isRequired, shouldBeRequired,
        `${toolName}.${paramName} 的 required 应该是 ${shouldBeRequired}，实际 ${isRequired}\n`
        + `  （改了这里会导致 schema 校验和实现不一致，用户按新契约调用会被拒）`)
    }
  }
})

test('所有钉住的 enum 都完整（逐个工具逐个参数）', async () => {
  const tools = await loadTools()
  const byName = Object.fromEntries(tools.map(t => [t.name, t]))
  const problems = []

  for (const [toolName, params] of Object.entries(REQUIRED_ENUMS)) {
    const t = byName[toolName]
    if (!t) { problems.push(`${toolName}：工具不存在`); continue }

    for (const [pname, expected] of Object.entries(params)) {
      const actual = t.parameters[pname]?.enum
      if (!Array.isArray(actual)) {
        problems.push(`${toolName}.${pname}：缺少 enum（期望 ${expected.join('/')}）`)
        continue
      }
      const a = [...actual].sort()
      const e = [...expected].sort()
      if (JSON.stringify(a) !== JSON.stringify(e)) {
        problems.push(`${toolName}.${pname}：期望 ${e.join('/')}，实际 ${a.join('/')}`)
      }
    }
  }

  assert.deepEqual(problems, [],
    `枚举不匹配（改了会导致合法值被拒或非法值被放行）：\n  ${problems.join('\n  ')}`)
})

test('难度档位来自数据文件，不是写死在代码里', async () => {
  const fs = await import('node:fs')
  const capPath = path.join(PKG_ROOT, 'python', 'model_capabilities.json')

  assert.ok(fs.existsSync(capPath),
    'model_capabilities.json 必须存在（档位从它读）')

  const cap = JSON.parse(fs.readFileSync(capPath, 'utf8'))
  const routing = cap.task_routing || {}

  // 公开版的注册表是空框架（作者把私有数据清掉了）。
  //   → 空是合法状态，只要结构对、有说明就行。
  //   → 填了数据就要检查数据完整性。
  const isEmpty = Object.keys(routing).length === 0

  if (isEmpty) {
    // 空表必须是「有意的空」，不是「忘了填」
    assert.ok(cap.models && typeof cap.models === 'object',
      '空表时 models 字段必须存在（空对象）')
    assert.ok(cap._about || cap.note,
      '空表必须带说明（_about 或 note），否则别人不知道该填什么')
    return    // 空表通过
  }

  // 有数据 → 检查完整性
  const tiers = new Set()
  for (const tiersObj of Object.values(routing)) {
    if (tiersObj && typeof tiersObj === 'object') {
      for (const k of Object.keys(tiersObj)) tiers.add(k)
    }
  }
  assert.ok(tiers.size >= 1,
    `有 task_routing 就至少要有一档难度，实际 ${[...tiers].join('/') || '无'}`)

  // 每一档下面都得有模型（空数组 = 没配）
  for (const [task, tiersObj] of Object.entries(routing)) {
    for (const [tier, models] of Object.entries(tiersObj || {})) {
      assert.ok(Array.isArray(models),
        `${task}.${tier} 应该是模型数组，实际 ${typeof models}`)
      assert.ok(models.length > 0,
        `${task}.${tier} 是空数组 —— 这个档等于没配`)
    }
  }
})

test('orch_route 的 difficulty 不是 enum（档位由数据决定）', async () => {
  const tools = await loadTools()
  const t = tools.find(x => x.name === 'orch_route')
  assert.ok(t, '找不到 orch_route')

  const p = t.parameters.difficulty
  assert.ok(p, 'orch_route 必须有 difficulty 参数')

  // 不能是 enum：写死 enum 意味着加一档要改 JS 源码
  // Node 的 assert 没有 notOk（那是 chai），用 ok(!x)
  assert.ok(!p.enum,
    'difficulty 不该有 enum —— 档位是数据（model_capabilities.json），\n'
    + '  写死 enum 会让「加一个难度档」变成「改三个文件」')
})

test('没有工具把模型名写死在 default 里', async () => {
  const tools = await loadTools()
  const MODEL_NAMES = [
    'your-model', 'your-strong-model', 'your-strong-model',
    'your-model', 'your-model', 'your-model',
  ]

  for (const t of tools) {
    for (const [pname, pdef] of Object.entries(t.parameters || {})) {
      if (!pdef || typeof pdef !== 'object') continue
      const dv = pdef.default
      if (typeof dv === 'string') {
        for (const mn of MODEL_NAMES) {
          assert.notEqual(dv, mn,
            `${t.name}.${pname} 的 default 写死了模型名 ${mn}\n`
            + `  这会让人以为「不填就是这个模型」，但实际该从槽位读`)
        }
      }
    }
  }
})

test('orch_dispatch 的 model 不是必填（应该走 executor 槽位）', async () => {
  const tools = await loadTools()
  const t = tools.find(x => x.name === 'orch_dispatch')
  assert.ok(t, '找不到 orch_dispatch')

  const p = t.parameters.model
  assert.ok(p, 'orch_dispatch 必须有 model 参数')

  assert.notEqual(p.required, true,
    'orch_dispatch 的 model 不该是 required —— 省略时应该读 slots.executor\n'
    + '  （2026-11-27 改的：配置里有 executor 槽位，schema 写 required 就自相矛盾）')
})

test('工具名符合 orch_ 前缀（防止误注册别的工具）', async () => {
  const tools = await loadTools()
  for (const t of tools) {
    assert.ok(t.name.startsWith('orch_'),
      `工具名 ${t.name} 没有 orch_ 前缀 —— 可能误注册了别人的工具`)
  }
})
