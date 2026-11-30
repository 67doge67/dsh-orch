# 当前状态 · 恢复入口

> **这份文件的目的**：任何人（包括新的会话）只读这一份，就能知道「现在做到哪、下一步做什么、坏了怎么回」。
> 最后更新：2026-11-30 16:20（Asia/Shanghai）

---

## 一、用户当前的目标与优先级

**主目标：能安全地重新开启深度思考。**

原话（2026-11-30）：
> 「还有我们先前的记忆步骤，我觉得才是目前要放在第一的事情。因为这关系着，你能不能继续开深度思考？」

> 「O. 那么可以定目标，你自己推荐下去了，然后随时问。」

**用户当前的工作方式**：
- 深度思考**关闭**（因为开着会空转：反复规划不动手，写不出正文）
- 判断类的事外包给 SOL（见 `~/.dsh/AGENTS.md` 第十二节，临时条款）

---

## 二、已确认的事实（每条都有证据位置）

### 2.1 会话与上下文

| 事实 | 证据 |
|---|---|
| 会话文件 143 MB（压缩）/ 456 MB（解压）/ 169,000+ 事件 | `.dsh/sessions/--C-Users-10069-...--/session-25240da5-.../session.v4.jsonl.zstd` |
| `data.stream` 字段占约 200 MB 未压缩 | 体检报告 `C:\Users\10069\Desktop\session体检报告.md` |
| **`data.stream` 不进上下文**，只被 `streamUsage()` 用来算 token 统计，且有 `data.usage` fallback | `app.asar` 里 `data.stream` 共 34 处，唯一消费点是 `summarizeWithLlm` 附近的 `streamUsage(event.data.stream) ?? state.sample` |
| `pressureTokens` = 514,543，`contextWindow` = 1,048,576（49%） | `~/.dsh/storages/session_projcache/sessions/session-25240da5-....json` 的 `rows.contextPressure.val` |
| `pressureTokens` 是「上次请求的实际 prompt 大小」，不是压缩阈值 | `app.asar` 里 zod schema 的 describe 原文 |

### 2.1.1 ★ 上下文的真实构成（2026-11-30 实测，从 projcache 的 contextBreakdown 读）

```
sessionStats:
  turns  4,757 轮
  steps 22,374 步
  cacheReadTokens 10,604,847,488  ≈ 106 亿（缓存命中率 99.6%）
  uncachedInputTokens 45,406,295

contextBreakdown.breakdown（原始值）:
  systemTokens    4,142
  toolsTokens    28,907
  messageTokens 401,302
  ─────────────────────
  三项合计       434,351    ★ 互相之间是否重叠未确认

contextBreakdown.surfaceTokens      405,444
contextPressure.surfaceTokens       402,502   ← 两个 surfaceTokens 都不一样
contextPressure.pressureTokens      640,684   ← 今天早些是 514,543，在涨
contextPressure.contextWindow     1,048,576
→ 压缩阈值 838,861（距 pressureTokens 还差约 19.8 万）
```

**★★ 统计口径没对齐，不能直接算百分比：**

```
① 三项加起来 434,351 > surfaceTokens 405,444（超 28,907）
   → 说明正文字段之间可能有重叠，或者分母不是 surfaceTokens
② contextBreakdown.surfaceTokens(405,444) ≠ contextPressure.surfaceTokens(402,502)
③ pressureTokens(640,684) 又比两者都大
   → 说明 pressureTokens 是「提供方报的 prompt 大小」，含缓存读写，和上面两个不是同一口径
```

**所以能说的只有（不带百分比）：**

```
messageTokens 401,302 是三项里最大的一个
toolsTokens    28,907
systemTokens    4,142
```

**★ 据此判断「历史消息是上下文主体」这个方向仍然成立，但具体占比不写死。**

**★ 更正记录：我 2026-11-30 曾在本文件写过「messageTokens 占 97.8%」，
那是用错分母（用 surfaceTokens 除三项之和）算出来的。
SOL 指出后已改为不给百分比。**

### 2.2 官方 compaction

| 事实 | 证据 |
|---|---|
| 有 4 个包：`dsh-compaction` / `-basic` / `-image-offload` / `-tool-result-pruner` | app.asar 内包清单 |
| **都没有作为 bundle 安装在 profile 里** | `~/.dsh/profiles/desktop/package.json` 的 bundles 列表（24 个，0 个 compaction） |
| 但压缩一直在跑（49 个 summary / 100 个 prune 事件） | 会话事件统计 |
| 默认 `thresholdRatio: 0.8`，`headroomTokens: 65536`，`retainRatio: 0.16`，`maxTokens: 65536` | 提取的 README：`D:\VerityCompat\tmp\asar-extract\compaction-basic-README.zh.md` |
| 触发阈值 = `floor(min(W × ratio, W − O − headroomTokens))` | 同上 |
| 支持 `summarizationProvider` / `summarizationModel` 指定外部模型 | 提取的源码：`compaction-basic-index.js` 里的 `configured` 构造 |
| **摘要请求不分块**：把整个 `input.messages` 一次塞进去 | 同上：`const messages = [...input.messages, {...COMPACTION_INSTRUCTION}]` |
| `tool-result-pruner` 只在压缩触发后才运行，低于阈值绝不触碰 | README 原文 |

### 2.3 orch 会话隔离

| 事实 | 证据 |
|---|---|
| 工具层能拿到 sessionId，新记录写对了 | 实测：`orch_deliver` 派活后 `orch-status.json` 里 `session_id: "session-25240da5-5fc4-4798-93fa-5c42bfa66763"` |
| 21 条老记录 `session_id: None`（11-29 前） | 同上 |
| `/api/status` 不带 `?session=` → 返回全部 21 条；带 → 返回 1 条 | 实测 HTTP 请求（带 `X-Orch-Token`） |
| `orch_status.py` L343-344 的过滤逻辑是 `if session_id and ...` | 源码 |

### 2.5 ★ DSH 会话加载的两条校验（2026-11-30 沙箱实测，之前不知道）

| 校验 | 错误证据 |
|---|---|
| **会话文件路径的 slug 必须由文件头 `cwd` 推导出来** | 把主环境的会话复制进沙箱工作区 slug 下 → `corrupt session log: header id ... and cwd identify "...\--C-Users-10069-Documents-deepseek-harness-default-workspace--\..."` |
| **会话绑定的 agent preset 必须被当前 runner 支持** | 按 cwd 重建 slug 目录后 → `session ... runs under agent preset "standard", which the one-shot runner does not compose` |

**★ 这两条解释了「把会话搬到别的目录/实例」为什么必失败。**
**也提示：任何「改写会话文件」的操作，如果动了路径或 preset 相关字段，都可能被判 corrupt。**

### 2.4 环境与工具

| 事实 | 证据 |
|---|---|
| DSH GUI 端口每次重启都变 | 今天见过 51777 / 60711 / 50950 / 58587 / 55249 |
| orch 面板端口 8765，需要 `X-Orch-Token`（在 `~/.dsh/orch-panel-token`） | 实测 |
| **`restart_panel.py` 有 bug**：清 `__pycache__` 失败时 exit -1，导致新进程没启动 | 实测：跑了之后 `/ping` 连不上，手动 `orch_panel.py` 才起来 |
| 面板有 stale 检测：源码指纹变了会返回 503 而不是用旧代码 | 实测：`{"stale": true, "boot_fp": "...", "current_fp": "..."}` |

---

## 三、未验证的假设（明确标「未验证」）

| 假设 | 状态 | 怎么验 |
|---|---|---|
| **会话大小导致空转** | **未验证。SOL 判断「证据不足」** | P2 四组对照 |
| **上下文压力导致空转** | **未验证。49% 用量，不算极端** | 同上 |
| **清理记忆能解决空转** | **未验证。尚无任何证据** | 同上 |
| **开思考必然空转** | **有反例**：今天下午关掉再开回来，低思考/平常档都正常过 | 需要复现试验 |
| **`data.stream` 影响本地性能（解析慢），但不影响模型输入** | **部分验证**：不进上下文已确认；解析耗时未测 | 可测解压+解析耗时 |

---

## 四、下一步唯一行动

**按 P0 → P1 → P2 顺序执行**（已写成 goal `goal-d6f6377f-7d48-42a5-9692-bb01a597e3d2`）：

```
✅ P0  写记忆包（本文件 + thinking-trial.md）        —— 已完成，且已用新会话验证
✅ P1  修 restart_panel.py                          —— 已完成，模拟清缓存失败验收通过
🔄 P2  试开深度思考                                  —— 沙箱三组已做，卡在「真实环境那一步」
```

### P2 当前状态（2026-11-30 16:30）

**已做（沙箱 `sbx-14ad01`，`deepseek-flash`）：**

| 组 | 思考 | 上下文 | 结果 |
|---|---|---|---|
| 短 × 默认 | 关 | 短 | ✅ 完成 242 字 |
| 短 × high | 开 | 短 | ✅ 完成 229 字 |
| 加长 × high | 开 | 约 11 万 token | ✅ 完成 211 字 |

**★ 三次都找到同一个真 bug（`orch_status.py` L731 缺 `import sys`），我已独立验证。**

**做不了（工具硬限制，见 thinking-trial.md 6.2.1）：** 长会话两组 —— 主环境的会话搬不进沙箱。

**卡在哪：** P2 的最后一步「在真实环境开思考试一次」**需要用户切换思考开关**，我无法自己完成。

**用户回来后要做的：**

```
开一个新会话 → 开深度思考 → 跑这个任务：
  读 orch_status.py，指出一个问题带行号，300 字内，不改文件，不要输出计划
→ 看几分钟内能不能给出答案
→ 结果记进 thinking-trial.md 的 6.4 节
```

**明确不做**：原始内容删除、orch 摘要流水线、完整记忆改造。那是 P3-P5，等 P2 有结论再定。

---

## 五、失败后的恢复步骤

### 5.1 如果 DSH 起不来

```
① 检查 ~/.dsh/profiles/desktop/cordis.patch.yml 语法（python -c "import yaml; yaml.safe_load(open(...))"）
② 备份在 D:\VerityCompat\tmp\cordis-before-loopguard.bak（2026-11-30 版）
③ 还有 D:\VerityCompat\tmp\prof-cordis.patch.yml.bak-20261130
```

**★ 已知事故记录**：2026-11-30 用 `plugin_manager set_plugin` 关 loop-guard 时，它**重写了整个 cordis.patch.yml**，把 `llm-pi-ai` / `talk` / `agent-default-model` 全丢了。恢复用的是插件自动留的 `cordis.patch.yml.bak-1795950228672`（3,217 字节）。

**→ 教训：任何 `plugin_manager` 操作前，先备份 `cordis.patch.yml`，操作后立刻 diff。**

### 5.2 如果 orch 面板 503

```
① 先看返回体是不是 {"stale": true}
② 是 → 源码变了，重启面板：python python/orch_panel.py
   （★ 不要用 restart_panel.py，它有 bug）
③ 不是 stale → 看具体错误
```

### 5.3 如果会话从列表消失

**★ 已知的两次失败**（2026-11-25 / 2026-11-30）都是因为替换了 `session.v4.jsonl.zstd` 但没处理好 `projcache`。

**当时的状态**：缓存存在但 seq 和文件对不上；删缓存又不会自动重建。

**现在的做法**：**不要动会话文件。** 如果需要瘦身，等 P3-P5 有结论。

### 5.4 如果循环/空转

```
① 关掉深度思考（立即可用）
② 如果关着还在循环，启用 loop-guard：plugin_manager set_plugin target="include:loop-guard" enabled=true
   （记得先备份 cordis.patch.yml）
③ AGENTS.md 第十一节「防空转」给了判据：这一轮有没有产出新的、可核对的事实
```

---

## 六、关键文件位置

```
记忆包        packages/dsh-orch/docs/recovery/current-state.md（本文件）
              packages/dsh-orch/docs/recovery/thinking-trial.md
会话隔离文档  packages/dsh-orch/docs/session-isolation.md
CI 文档       packages/dsh-orch/docs/ci-ubuntu-fail.md
体检报告      C:\Users\10069\Desktop\session体检报告.md
摘录的源码    D:\VerityCompat\tmp\asar-extract\（compaction-basic 的 README 和 index.js）
projcache 说明 D:\VerityCompat\tmp\会话瘦身-必须同时删projcache.md（★ 这份的结论是错的，见下）
```

**★ 重要更正**：`会话瘦身-必须同时删projcache.md` 里写的「必须删 projcache」是**错的**。
五组沙箱实验（B/D 组）证明：删了缓存后 DSH **不会重建**，会话会从列表消失。
正确做法是保留缓存、把 seq 对齐 —— 但 SOL 指出「对齐 seq 可能掩盖不一致」，所以**不再推荐**。
