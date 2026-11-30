# 真实压缩的实测数据（2026-11-30）

> 来源：本机 `session-25240da5-...` 在 turn 4764 自动触发的一次压缩。
> 全部数字读自会话事件，不是估算。

---

## 一、那次压缩的完整参数

```
compactionId: e3ad04c3-55da-4fab-b38c-5a337e5d8747
turn:         4764
事件序列:      seq 170509 compaction/start
              seq 170510 compaction/summary
              seq 170512 compaction/end
```

### 1.1 压掉了什么

```
shadowedRange:      166,966 → 169,006
shadowedSeqs:       约 800 个事件
shadowedTokenCount: 295,934 token
```

### 1.2 产出了什么

```
summary 正文:  9,725 字符（约 3,000 token）
maxTokens 配置: 65,536
压缩比:        99 : 1
```

### 1.3 这次调用的成本（★ 最关键的数据）

```json
"usage": {
  "inputTokens":      38,458,
  "outputTokens":      2,927,
  "cacheReadTokens":  512,640,
  "cacheWriteTokens":       0,
  "totalTokens":      554,025
}
```

**★ 摘要请求的实际输入 = 38,458 + 512,640 = 551,098 token。**

---

## 二、由此得出的硬约束：外部模型窗口

**摘要请求一次要装下约 55 万 token（且不分块）。**

| 模型 | 窗口 | 装得下？ |
|---|---|---|
| DeepSeek（当前） | 1,048,576 | ✅ |
| Gemini 3 Flash | 1,000,000 | ✅ |
| GPT-6.2 Astra | 256,000 | ❌ 差一半 |
| Claude Fable 5.1 | 200,000 | ❌ 差 2.5 倍 |

**★ 所以「换个外部模型做摘要」现在只有 Gemini 一个选项。**

**★ 而且这是**这次**的规模。压缩触发点越高（thresholdRatio 越大），
要装的 token 越多，可选模型越少。**

---

## 三、压缩后的上下文变化

```
压缩前:  surfaceTokens 405,444  /  pressureTokens 640,684
压缩后:  surfaceTokens 139,582  /  pressureTokens 267,096

→ surfaceTokens 降 65.6%
→ pressureTokens 降 58.3%
```

**★ 压缩确实有效，机制在正常工作。**

---

## 四、发现的一个可靠性问题

**摘要里有这段：**

```markdown
## Pending Jobs
- Astra (GPT-6.2) is executing the six-step slimming manual against `session-25240da5-...`;
  it was authorized and running at the checkpoint.
- After its report: restart DSH and confirm the session still appears and its history loads.
```

**★ 但 Astra 早就停了，这是几个小时前的状态。**

**官方 README 说摘要指令里要求：**

> preserve still-true facts, drop stale ones, and merge newer information into a single consolidated summary

**→ 实际没有做到「drop stale ones」。**

**★ 这才是「外部辅助总结」真正该解决的问题：
不是换个更强的模型，是让摘要知道哪些已经作废。**

---

## 五、`/compact` 手动压缩：谁能调

### 5.1 源码证据

`command-compact-index.js`：

```js
const result = await ctx.compaction.compactNow(
    invocation.agent,      // ← 需要 UI 命令适配器提供的 agent
    invocation.signal,
    invocation.commandId
);
```

### 5.2 README 原文

> 随附 `dsh` 基础配置把该命令挂载在默认后端旁，因此它通常已经可用。
> **未组合命令适配器的自动化接口只保留自动压缩。**

### 5.3 实测结论

```
沙箱里 sandbox_prompt 发 "/compact"
→ 返回的是模型自己写的「## 会话摘要」
→ 不是命令输出（应该是 "Compacted N history items (~M tokens)."）
→ 证明自动化接口走不到命令适配器
```

| 谁 | 能手动压缩吗 |
|---|---|
| 用户在聊天框打 `/compact` | ✅ 能 |
| agent 通过工具调用 | ❌ 不能（要写插件才有路） |

### 5.4 命令的输出文案（用于验收）

| 情形 | 输出 |
|---|---|
| 成功 | `Compacted N history items (~M tokens).` |
| 无历史可压 | `No compactable history yet.` |
| 有参数 | `Usage: /compact (no arguments)` |
| 正在跑或压缩中 | `Compaction is unavailable because this process has an active compaction, or the agent is not idle.` |
| 历史变了 | `The history selected for compaction changed before it could be replaced. The attempt is recorded in the session log.` |
| 摘要没用 | `Compaction could not produce a useful summary. The attempt is recorded in the session log.` |
| 没干净完成 | `Compaction did not finish cleanly; some session history may have changed. Inspect the current session state before retrying.` |
| 存不下来 | `Compaction finished, but the session could not be saved.` |

---

## 六、如果以后要「agent 也能手动压缩」：插件路线

`ctx.compaction.compactNow(agent, signal, commandId)` 这个 API 存在。
写一个插件暴露成工具即可。要查的接口：

```
· 工具 handler 里 exec.agent 能不能拿到
· compactNow 的返回结构（shadowedSeqs / shadowedTokenCount / summarySeq）
· 取消信号怎么传
· busy 时怎么报
```

**★ 但按 AGENTS.md 第七条，动 DSH 文件前要说清「改哪个 / 为什么 / 坏了怎么退」。**
