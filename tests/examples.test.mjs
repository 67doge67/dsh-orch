// tests/examples.test.mjs —— 样例文件要跟真实 schema 对得上
//
// 为什么要有这个：
//   examples/tool-calls.json 是给用户抄的。如果它跟 schema 不一致，
//   用户抄了就会失败 —— 比没有样例更糟（浪费了他们的信任）。
//
//   这个测试把「样例里出现的参数名」和「schema 里定义的参数名」对一遍。

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const PKG_ROOT = path.resolve(HERE, '..')
const EXAMPLES_PATH = path.join(PKG_ROOT, 'examples', 'tool-calls.json')

function makeFakeCtx() {
  const registered = []
  const ctx = {
    tools: { register(def) { registered.push(def); return () => {} } },
    inject(_d, cb) { cb(ctx) },
    effect() {}, on() {},
    logger: { info() {}, warn() {}, error() {}, debug() {} },
    config: {},
  }
  return { ctx, registered }
}

// 契约要验「全部 11 个工具」，但 2026-11-28 之后默认只注册 3 个。
// 所以这里造临时 DSH_HOME + 全开配置，跑完恢复。
// （CI 挂了三次才发现：本地有自己的 orch-config.json 全开，所以看不出来）
const ALL_TOOLS = ['dispatch', 'review', 'agent', 'many', 'models',
  'gate', 'route', 'vision', 'deliver', 'check', 'pipeline']

async function loadTools() {
  const os = await import('node:os')
  const savedHome = process.env.DSH_HOME
  const tmpHome = fs.mkdtempSync(os.tmpdir() + '/orch-examples-')
  fs.mkdirSync(tmpHome + '/tools', { recursive: true })
  fs.writeFileSync(tmpHome + '/tools/llm_chat.py', '# fake\n')
  fs.writeFileSync(tmpHome + '/orch-config.json',
    JSON.stringify({ tools: { enabled: ALL_TOOLS } }, null, 2))
  process.env.DSH_HOME = tmpHome

  try {
    const entry = pathToFileURL(path.join(PKG_ROOT, 'lib', 'index.js')).href
    const mod = await import(entry)
    const plugin = mod.default || mod
    const { ctx, registered } = makeFakeCtx()
    plugin.apply(ctx)
    return registered
  } finally {
    if (savedHome === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = savedHome
    try { fs.rmSync(tmpHome, { recursive: true, force: true }) } catch (e) {}
  }
}

// 样例里的「元字段」—— 这些**不是调用参数**，walk 时不该当成参数名检查
const META_KEYS = new Set([
  '_about', '_note', '_caveat', 'purpose', 'side_effect', 'returns',
  '_path', '_content', '_note',
  // 说明块：里面写的是「返回长什么样」，不是调用参数
  'returns_three_states', 'verify_script_example',
])

// 「包装块」—— 这些键**包着一个调用参数对象**，walk 必须进去检查里面的键。
// ⚠ 这里踩过坑：最初把 example/minimal 也放进 META_KEYS，导致 walk 直接跳过，
//    「样例参数名检查」实际上一个都没检查（Sol 在阶段 3 验收时发现的）。
const WRAPPER_KEYS = new Set([
  'minimal', 'with_model', 'omit_model_uses_slot', 'example', 'list',
  'pending', 'probe', 'review', 'easy', 'hard', 'with_fallback',
])

test('examples/tool-calls.json 存在且是合法 JSON', () => {
  assert.ok(fs.existsSync(EXAMPLES_PATH),
    'examples/tool-calls.json 必须存在（用户要抄它）')
  const raw = fs.readFileSync(EXAMPLES_PATH, 'utf8')
  assert.doesNotThrow(() => JSON.parse(raw), '样例文件必须是合法 JSON')
})

test('样例覆盖全部 11 个工具（一个不少）', async () => {
  const examples = JSON.parse(fs.readFileSync(EXAMPLES_PATH, 'utf8'))
  const tools = await loadTools()
  const toolNames = tools.map(t => t.name)

  const missing = toolNames.filter(n => !(n in examples))
  assert.deepEqual(missing, [],
    `这些工具没有样例：${missing.join(', ')}\n用户不知道怎么调它们`)
})

test('样例里的参数名都在 schema 里定义过', async () => {
  const examples = JSON.parse(fs.readFileSync(EXAMPLES_PATH, 'utf8'))
  const tools = await loadTools()
  const byName = Object.fromEntries(tools.map(t => [t.name, t]))

  const problems = []

  for (const [toolName, spec] of Object.entries(examples)) {
    if (toolName === '_about') continue
    const tool = byName[toolName]
    if (!tool) {
      problems.push(`${toolName}：工具不存在（样例写了但没注册）`)
      continue
    }
    const validParams = new Set(Object.keys(tool.parameters || {}))

    // 递归找出这个工具样例里所有「看起来像参数」的键
    let checkedParams = 0

    function walk(obj, trail, insideWrapper) {
      if (!obj || typeof obj !== 'object') return
      // 数组：进去看每个元素（原来直接 return 导致 full: [true] 这种漏掉）
      if (Array.isArray(obj)) {
        for (const v of obj) walk(v, trail, insideWrapper)
        return
      }
      for (const [k, v] of Object.entries(obj)) {
        // 真·元字段：跳过
        if (META_KEYS.has(k) || k.startsWith('_')) continue

        // 包装块：进去继续检查里面的键，但不把包装名当参数
        if (WRAPPER_KEYS.has(k)) {
          walk(v, trail ? `${trail}.${k}` : k, true)
          continue
        }

        // 在包装块里的**任何**键 = 调用参数，必须在 schema 里。
        // ⚠ 原来只查标量（string/number/boolean），导致 full: [true] 这种漏掉。
        if (insideWrapper) {
          checkedParams++
          if (!validParams.has(k)) {
            problems.push(`${toolName}.${k}：schema 里没有这个参数（样例抄了会失败）`)
          }
        }
        walk(v, trail ? `${trail}.${k}` : k, insideWrapper)
      }
    }
    walk(spec, toolName, false)

    // 如果一个工具一个参数都没检查到，说明样例格式又跑偏了
    if (checkedParams === 0) {
      problems.push(`${toolName}：一个调用参数都没检查到（样例的包装块名变了？）`)
    }
  }

  assert.deepEqual(problems, [],
    `样例和 schema 不一致（用户抄了会失败）：\n  ${problems.join('\n  ')}`)
})

test('每个调用参数块内部，必填参数都必须齐', async () => {
  const examples = JSON.parse(fs.readFileSync(EXAMPLES_PATH, 'utf8'))
  const tools = await loadTools()
  const byName = Object.fromEntries(tools.map(t => [t.name, t]))
  const problems = []

  for (const [toolName, spec] of Object.entries(examples)) {
    if (toolName === '_about') continue
    const t = byName[toolName]
    if (!t) continue

    const required = Object.entries(t.parameters || {})
      .filter(([, p]) => p && p.required === true)
      .map(([k]) => k)
    if (!required.length) continue

    // 遍历每个「包装块」（example / minimal / with_fallback / ...），
    // 每一块都是一次独立调用，必填参数必须齐 —— 不能靠别的块补齐
    for (const wk of WRAPPER_KEYS) {
      const block = spec[wk]
      if (!block || typeof block !== 'object' || Array.isArray(block)) continue
      // 说明块（返回形态）不是调用，跳过
      if (META_KEYS.has(wk)) continue

      const missing = required.filter(r => !(r in block))
      if (missing.length) {
        problems.push(
          `${toolName}.${wk}：缺必填参数 ${missing.join(', ')}`
          + `（这一块单独复制去用会失败）`)
      }
    }
  }

  assert.deepEqual(problems, [],
    `样例的调用块漏了必填参数：\n  ${problems.join('\n  ')}`)
})

test('每个工具样例都标了 side_effect', async () => {
  const examples = JSON.parse(fs.readFileSync(EXAMPLES_PATH, 'utf8'))
  const tools = await loadTools()
  const missing = []
  for (const t of tools) {
    const spec = examples[t.name]
    if (!spec) continue
    if (!spec.side_effect) missing.push(t.name)
  }
  assert.deepEqual(missing, [],
    `这些工具样例没标 side_effect：${missing.join(', ')}\n`
    + '用户不知道调了会发生什么（会不会改文件、执行命令、花钱）')
})

test('side_effect 的取值在允许集合里', async () => {
  const examples = JSON.parse(fs.readFileSync(EXAMPLES_PATH, 'utf8'))
  const VALID = new Set(['none', 'local', 'exec', 'network'])
  const bad = []
  for (const [name, spec] of Object.entries(examples)) {
    if (name === '_about') continue
    const se = spec.side_effect
    if (!se) continue
    // 单个值或数组（一个工具可能同时有 exec 和 network）
    const vals = Array.isArray(se) ? se : [se]
    for (const v of vals) {
      if (!VALID.has(v)) bad.push(`${name}: ${v}`)
    }
  }
  assert.deepEqual(bad, [], `side_effect 取值不合法：${bad.join(', ')}`)
})

test('参数值类型和 schema 声明一致', async () => {
  const examples = JSON.parse(fs.readFileSync(EXAMPLES_PATH, 'utf8'))
  const tools = await loadTools()
  const byName = Object.fromEntries(tools.map(t => [t.name, t]))
  const problems = []

  const TYPE_OK = {
    string: v => typeof v === 'string',
    number: v => typeof v === 'number' && Number.isFinite(v),
    boolean: v => typeof v === 'boolean',
    array: v => Array.isArray(v),
    object: v => v && typeof v === 'object' && !Array.isArray(v),
  }

  function walk(obj, toolName, trail) {
    if (!obj || typeof obj !== 'object') return
    if (Array.isArray(obj)) { obj.forEach(x => walk(x, toolName, trail)); return }

    const params = byName[toolName]?.parameters || {}
    for (const [k, v] of Object.entries(obj)) {
      if (META_KEYS.has(k) || k.startsWith('_')) continue
      if (WRAPPER_KEYS.has(k)) { walk(v, toolName, k); continue }

      const pdef = params[k]
      if (pdef && pdef.type && TYPE_OK[pdef.type]) {
        if (!TYPE_OK[pdef.type](v)) {
          problems.push(`${toolName}.${k}：schema 声明 ${pdef.type}，样例里是 ${JSON.stringify(v).slice(0, 30)}`)
        }
      }
      walk(v, toolName, k)
    }
  }
  for (const [name, spec] of Object.entries(examples)) {
    if (name === '_about') continue
    if (!byName[name]) continue
    walk(spec, name, name)
  }

  assert.deepEqual(problems, [],
    `样例的值类型和 schema 不一致：\n  ${problems.join('\n  ')}`)
})

test('样例里没有真实 API key 或私有绝对路径', () => {
  const raw = fs.readFileSync(EXAMPLES_PATH, 'utf8')
  // 常见 key 前缀
  const keyPatterns = [/sk-[A-Za-z0-9]{20,}/, /Bearer\s+[A-Za-z0-9._-]{20,}/]
  for (const p of keyPatterns) {
    assert.ok(!p.test(raw), `样例里疑似有真实 key：${p}`)
  }
  // 开发机私有路径
  assert.ok(!/C:\\\\Users\\\\10069/.test(raw), '样例里不该有开发机绝对路径')
})
