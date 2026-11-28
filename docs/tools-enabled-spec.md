# tools.enabled 的语义定义

> 2026-11-28 定的。这是改结构前必须先写清楚的一页纸 —— 评估会议原话：
> **「Day 1 的产出是一页纸，不是代码。」**

---

## 为什么要有这个开关

外部审计的原话：

> **「三件事混装 —— 委派（dispatch/agent）、判分评测（check/pipeline/judge_*）、
> 模型注册与本地面板（models/panel）。你说不清它到底是一个插件还是一个平台。」**

**这个开关就是回答：默认它是个三工具交付器，其余是可选扩展。**

---

## 一、配置写在哪

`~/.dsh/orch-config.json` 顶层加一个字段：

```json
{
  "tools": {
    "enabled": ["deliver", "agent", "vision"]
  },
  "slots": { ... }
}
```

**没有 `tools` 字段时**（老配置 / 刚装）：

```
按默认值处理：["deliver", "agent", "vision"]
不是「全部开启」—— 那条老路走过的坑：陌生人看到 11 个不知道用哪个
```

---

## 二、名字怎么写（这是最容易搞混的一条）

**规则：写短名，不带 `orch_` 前缀，也不带工厂名。**

```
✓ 正确：  "deliver"
✓ 正确：  "check"       ← 工厂生成的，写它展开后的名字
✗ 错误：  "orch_deliver"
✗ 错误：  "makeCheckTool"
```

**为什么这么定：**

```
· 短名是给人看的（用户写配置时不想打 11 个 orch_ 前缀）
· 工厂名是内部实现（makeCheckTool 是个函数，不是工具）
  用户不该知道 orch_check 和 orch_pipeline 是同一个工厂生成的
```

**`orch_check` / `orch_pipeline` 的对应关系：**

| 配置里写 | 注册的工具 |
|---|---|
| `"check"` | `orch_check` |
| `"pipeline"` | `orch_pipeline` |

**完整名单（11 个短名）：**

```
核心 3 个（默认开）
  deliver      orch_deliver      派活 + 验收三态判定
  agent        orch_agent        多轮读写执行（不验证）
  vision       orch_vision       看图/看视频

可选 8 个（默认关）
  dispatch     orch_dispatch     纯问答
  review       orch_review       写→测→审→迭代
  gate         orch_gate         评审员
  many         orch_many         多模型对比
  route        orch_route        只推荐不执行
  models       orch_models       模型注册表
  check        orch_check        快速检查（工厂）
  pipeline     orch_pipeline     完整检查（工厂）
```

---

## 三、未知名字怎么处理（评估会议明确要求）

**评估会议原话：**

> **「用户手改 JSON 加一个工具名，拼错了、或者加了个不存在的工具名，
> `registerAllTools` 会静默跳过还是崩？…… **别做静默跳过。**」**

**决定：**

```
拼错的名字 → console.warn 一条，说清「不认识 X，可用的有：...」，然后继续注册其他
           → 不 throw（一个拼写错误不该让整个插件起不来）
           → 但必须让人在日志里看到
```

**具体输出：**

```
[dsh-orch] tools.enabled 里有不认识的名字："delivr"
           可用的有：dispatch, review, agent, many, models, gate,
                     route, vision, deliver, check, pipeline
           已忽略它，其余照常注册。
```

**为什么 warn 不 throw：**

```
· throw 的代价：一个拼写错误 → 整个插件不加载 → 11 个工具全没
· warn 的代价：少一个工具，但其余能用，而且日志里有提示
· 这符合「失败要可见，但不要因为小错全盘崩」
```

---

## 四、二态还是三态

**评估会议建议三态** `enabled` / `disabled` / `auto`：

```
auto = 依赖探测通过才注册
（比如 orch_vision 需要 ollama 或云端 key，缺了就不注册）
```

**我的决定：第一版做二态，三态留作后续。**

**理由：**

```
· 二态能把 957 行削到 ~200 行，这已经达成主要目标
· 三态要多写依赖探测逻辑（每个工具探测什么？），是另一个工程
· 而且 auto 有个隐患：用户不知道某个工具为什么没出现
  （「我明明装了 ollama 啊」→ 探测逻辑本身成了新的排查点）
```

**但留一个口子：** 如果某个工具**已知必须有依赖**（比如 `vision`），
在它的 `description` 里写清「需要 ollama 或云端 key」。这样二态下的报错也是可读的。

---

## 五、怎么开更多工具（给用户的指引）

```bash
# 方式一：手改配置
# ~/.dsh/orch-config.json
{
  "tools": { "enabled": ["deliver", "agent", "vision", "gate", "route"] }
}

# 方式二：命令行（要做，跟 --fill 一个风格）
python orch_setup.py --enable gate,route

# 方式三：面板（如果 panel 还留着这个功能）
```

**要做的：`--enable` / `--disable` 两个参数，和 `--fill` 一个风格。**

---

## 六、默认值为什么是这 3 个

**不是拍脑袋，是评估会议（假扮第一个用户）的原话：**

> **「我会用 2 个，最多 3 个：`orch_deliver` —— 唯一我真正试过的，也是唯一有明确价值的。
> `orch_vision` —— 看图的，这个我可能真会用。也许 `orch_models` —— 管理凭据。」**
>
> **「剩下 8 个不用的原因：我的活还没复杂到要多个模型接力。」**

**所以：`deliver` / `agent` / `vision` 是「一个人干活」就能用上的三个。**
`models` 没进默认，因为它只在调模型时偶尔需要，不影响第一次体验。

---

## 七、实现时要注意的三件事

### ① 工厂生成的工具怎么进列表

```js
// 现在
ctx.tools.register(makeCheckTool('orch_check'))
ctx.tools.register(makeCheckTool('orch_pipeline'))

// 改成
const SHORT = { 'orch_check': 'check', 'orch_pipeline': 'pipeline' }
// 或者更直接：makeCheckTool 接受短名参数
```

**判据：注册时按短名查 enabled 列表，不是按长名。**

### ② 拆函数，不是加 if

**评估会议原话：**

> **「目标不是『加个 if 包住注册』，是把 957 行拆成 3 个函数。
> 这样即使 enabled 逻辑出问题，回滚只是把 `registerAllTools` 改回『全调』。」**

```js
function registerCoreTools(scope) { /* deliver, agent, vision */ }
function registerOptionalTools(scope) { /* 其余 8 个 */ }
function registerAllTools(scope) {
  const enabled = readEnabledTools()   // 读配置 + 默认值
  if (enabled.has('deliver')) ...      // 或者更简单：按函数分组
}
```

### ③ 验证要做到 22 个组合

```
11 个工具 × enabled/disabled
重点验 3 个场景：
  · 默认配置 → 只有 3 个工具
  · 全开 → 11 个工具
  · 拼错的名字 → warn 不崩，其余正常
```

---

## 八、这个改动会带来什么

**好的：**
```
· registerAllTools 957 → ~200 行（直接少 700+ 行）
· 陌生人只看到 3 个工具，知道先试哪个
· 工具描述 token 从 ~1777 降到 ~500
· 「是插件还是平台」有答案了：默认是交付器，其余可选
```

**要付的代价：**
```
· 用户想用第 4 个工具时，要改配置（多一步）
· 如果忘了开，会在「明明有 gate 工具」的讨论里困惑
  → 缓解：README 写清「默认 3 个，想要多的看这里」
```

---

## 九、不做什么

```
✗ 不为了「能测」去重构 IO 层（评估会议明确警告：目标是精简，不是架构升级）
✗ 不碰 orch_panel.py（1611 行）和 orch_agent.py（1317 行）
   （评估会议：面板等结构稳定后单独排期；agent 改它等于改核心行为）
✗ 不做三态 auto（第一版）
✗ 不删任何工具的实现代码（只是不注册，代码还在，随时能开）
```
