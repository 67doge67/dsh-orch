<!-- 这个文件从 README.md 拆出来的（2026-11-29），原文保留，只是换了个位置。 -->

> 返回 [README](../README.md)

# 配置

配置文件在 `~/.dsh/orch-config.json`。**第一次运行时会自动生成一份**，可以直接改。

### 每个槽位对模型能力的要求不同（2026-11-28 实测）

**不是随便塞个模型就能用。** 同一个提示词，强弱模型的输出质量差很多：

| 槽位 | 干什么 | 对模型的要求 | 实测证据 |
|---|---|---|---|
| **`judge`**（判断者） | 判「这活能不能直接派出去」 | **必须用能判断的模型**（deepseek-chat / qwen-max 级别） | 「把那个文件改成新版本」：<br>deepseek-chat → 不放行（没说是哪个文件）✓<br>glm-4-flash → 放行（判错了）✗ |
| **`gatekeeper`**（评审员） | 判「这个产物对不对」 | 同上 | — |
| **`executor`**（执行者） | 真干活（写文件、跑命令） | 按活的性质选（代码强/中文强/便宜快） | — |
| **`vision`** / **`video`** | 看图/看视频 | 必须有多模态能力 | — |

**为什么 judge 不能配弱模型（4 个场景 × 3 个模型的实测）：**

```
deepseek-chat   4/4 正确
qwen-max        4/4 正确
glm-4-flash     1/4 正确
```

**glm-4-flash 的错误模式是固定的：不判「缺信息」，一律放行。**
（「弄好看点」它答「放行：任务描述模糊，但不是缺关键信息」）

**规范能帮弱模型做到「不失格」（格式对、不吐空代码块），
但提升不了它的「判断力」** —— 这是两件事，别混。

**一个保守的选择：**
```
judge / gatekeeper  → 别用 flash / turbo / 8b 这一档
executor           → 随便，按活选
```

### 槽位默认是空的（要你填）

**装好之后槽位里一个模型都没有。** 这是故意的：

```
作者机器上的模型名（gpt-6.1-sol / claude-opus-5-5 之类）是私有别名，
在你的环境里不存在。填一个错的名字，比留空更糟 ——
你会看到「模型不存在」，然后花时间怀疑是插件坏了。
```

**一条命令填好**（按你有的 API key 自动选）：

```bash
python orch_setup.py --fill
```

它会：
```
① 检查 ~/.dsh/.credentials.yaml 里哪些 provider 有 key
② 按「通用模型名」填进去（deepseek / glm / qwen / kimi / doubao / gemini）
③ 评审员用强一点的（如 deepseek-reasoner），执行者用便宜的
④ 能看图的才填 vision / video，不能就留空并说明
⑤ 已经有值的槽位不动（不覆盖你的选择）
```

**输出长这样：**
```
检测到 2 个 provider 有 key：deepseek, glm

填好了：
  executor     → deepseek:deepseek-chat
  scout        → deepseek:deepseek-chat
  triage       → deepseek:deepseek-chat
  gatekeeper   → deepseek:deepseek-reasoner

没动的：vision / video（没有能看图的模型，留空）
```

**手动填也行**：改 `~/.dsh/orch-config.json`，或者用面板「岗位」页。

**没填会怎样**：调工具时报「槽位是空的，请配置」——
不会报「模型不存在」那种让你猜的错。

### 槽位：自由定义、可替换、可交换

**槽位不是固定六个。名字随便起，值可以是模型，也可以引用另一个槽位。**

```json
{
  "slots": {
    "executor":  { "model": "deepseek:deepseek-chat" },
    "gatekeeper": { "model": "your-model", "fallback": "your-strong-model" },

    "reviewer":  { "model": "@gatekeeper" },        // 引用：借用评审员那个人
    "coder":     { "model": "your-model" },   // 全新槽位，随便起名
    "backup":    { "model": "@@none" }              // 明确空位（不是没配，是不想用）
  }
}
```

**三种值：**

| 写法 | 含义 | 用在哪 |
|---|---|---|
| `"provider:model"` | 直接指定模型 | 最常用 |
| `"@other_slot"` | 用另一个槽位的人 | **交换/兼任**：让 executor 借用 gatekeeper |
| `"@@none"` | 明确空位 | 临时停用一个岗位 |

**防循环**：`@a → @b → @a` 会被拦住并报错：
```
循环引用：gatekeeper → executor → gatekeeper
```

**加一个新槽位，面板立刻能看到**：
```bash
python -c "import sys; sys.path.insert(0,'<插件>/python');   import orch_config as cfg;   cfg.set_slot('coder', model='your-model', label='专门写代码的')"
```
面板「岗位」页会显示 `coder  your-model`。

**看全部槽位**（含 `@` 解析后的真实模型）：
```bash
python python/orch_slots.py
```

```
gatekeeper     your-model
triage         deepseek:deepseek-chat
executor       deepseek:deepseek-chat
vision         ollama:qwen3-vl:8b
video          ollama:qwen3-vl:8b
coder          your-model
reviewer       @gatekeeper  →  实际用 your-model
```

**代码里怎么用**：
```python
import orch_config as cfg
cfg.slot('executor')        # 解析后的人（自动跟 @引用）
cfg.slots()                 # 全部槽位（含 resolved）
cfg.slot_names()            # 名字列表
cfg.set_slot(name, model=...)   # 改（新槽位也行）
cfg.remove_slot(name)
```

**`orch_slots.py` 现在是兼容层** —— 所有函数都转发给 `orch_config`，
所以老脚本（`orch_slots.get_model('gatekeeper')`）还能跑，但数据只有一份。

### 槽位（换人不用改代码）

```json
{
  "slots": {
    "gatekeeper": { "model": "your-model", "fallback": "your-strong-model" },
    "triage":     { "model": "deepseek:deepseek-chat" },
    "executor":   { "model": "deepseek:deepseek-chat" },
    "scout":      { "model": "deepseek:deepseek-chat" }
  }
}
```

| 槽位 | 谁坐这 | 什么时候用 |
|---|---|---|
| `executor` | 默认干活的人 | `orch_dispatch` / `orch_deliver` 没指定 model 时 |
| `gatekeeper` | 评审员 | `orch_gate` 检查产物的那个人 |
| `triage` | 分诊 | 先判断「值不值得占用专家一次」 |
| `scout` | 侦察兵 | 查资料、摸底 |

**用模型的原则（省钱的默认值）：**
```
简单/日常 → deepseek（便宜、快、国内直连）
普通外部 → fable / sol
真难题   → astra / opus
```

### 路径（能自动探测，通常不用改）

```json
{
  "paths": {
    "orchestrator": null,          // null = 自动用包里的 python/
    "python": null,                // null = 用正在跑的那个解释器
    "gatekeeper_prompt": "GATEKEEPER-PROMPT.md"
  }
}
```

**解析顺序**：环境变量 → 配置文件 → 包内 `python/` → 旁边 `orchestrator/` → 报清晰错误。

也可以直接用环境变量覆盖：`DSH_ORCH_DIR` / `DSH_ORCH_PYTHON`。

---

