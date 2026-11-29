# SOL 关于「独立 watchdog」的建议，在这里不适用（2026-11-29 实测）

## SOL 说的

> **「『每 3 轮检查一次』不能保证墙钟 6 秒上界 —— LLM 请求或工具卡住时
> 很久不进入下一轮。需要独立 watchdog。」**

## 查了代码，这个担心已被另一层覆盖

`orch_deliver.run_attempt()` 里：

```python
p = subprocess.run(
    argv,
    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    env=build_env(), cwd=workdir,
    timeout=max_seconds + timeout_pad,      # ← 硬超时（默认 max_seconds + 120 秒）
)
```

**所以「agent 卡死不返回」这件事有明确上界：`max_seconds + 120` 秒后
`subprocess.run` 抛 `TimeoutExpired` → 杀掉 → 返回。**

## 但 SOL 的担心**部分成立**，只是性质不同

要分两个问题看：

| 问题 | 有没有上界 | 谁兜的 |
|---|---|---|
| **agent 完全不返回**（卡死） | ✅ 有（`max_seconds + 120` 秒） | `subprocess.run(timeout=)` |
| **用户点停止后多久生效** | ⚠️ 只到「一个 LLM 调用时长」 | agent 每 3 轮检查 |

**第二个是真的，而且比预估严重**：

`orch_agent.call_llm(..., timeout=600)` —— **默认 10 分钟**。
所以 agent 卡在一次 LLM 调用里时，用户的停止请求最长要等 **10 分钟**。

**已改成 300 秒（5 分钟）** —— 理由：Opus 一次调用通常 30–90 秒，
5 分钟够用；10 分钟会让用户以为按钮失灵。再短会误杀慢模型。

## 结论：不做「独立 watchdog」，但要把真实上界写进文档

**独立 watchdog**（另一个进程盯着，超时就杀）**在这里是重复建设**：
- `subprocess.run` 已经在做同样的事
- 再加一层只会让「谁杀的」变模糊（排查时更难）

**但必须诚实地说清两个上界：**

1. **任务最长耗时** = `max_seconds + 120` 秒（`timeout_pad`）
2. **点停止后最长延迟** ≈ 单次 LLM 调用时长（通常几秒到 90 秒）

**第 2 条要写进 README**，不能让人以为「点了就立刻停」。

## 如果以后真要缩短第 2 条

可行办法（都不做，记下来备查）：
- 让 agent 的 LLM 调用带**更短的超时**（现在是多少？查 `call_llm(timeout=600)`）
- 把 `timeout` 调小（但会误杀慢模型）
- 在 `call_llm` 的子进程上加「每 2 秒查一次取消标记」的轮询
  （代价：LLM 调用是 `subprocess.run` 阻塞的，要改成 `Popen` + 轮询输出）

**★ 保守选择：不改。** 因为：
- 现在的行为是「最多等一次 LLM 调用」，不是「永远卡住」
- 改 `call_llm` 的阻塞方式风险大（那是核心路径）
- 67doge67不在场，选保守


---

# ⚠ 更正（写这篇时漏了一个数字）

**上面说「上界 ≈ 单次 LLM 调用时长，通常几秒到 90 秒」是错的。**

查了 `orch_agent.call_llm` 的签名：

```python
def call_llm(provider, model, messages, tools, max_tokens=8000, timeout=600)
```

**`timeout=600` = 10 分钟。**

所以真实情况是：

| 场景 | 实际上界 |
|---|---|
| 任务最长耗时 | `max_seconds + 120` 秒（可配） |
| **点停止后最长延迟** | **最长 10 分钟**（一次 LLM 调用的 timeout） |

**已改成 300 秒（5 分钟）** —— 折中。

**想再短的话，可选项（都不做）：**
- 把 `timeout` 调到 180：会误杀 Opus/Fable 的慢调用
- 把 `call_llm` 的 `subprocess.run` 改成 `Popen` + 轮询（每 2 秒查取消标记）：
  能真正做到「2 秒内响应停止」，但那是**核心路径**改动，风险大

**67doge67不在场 → 选保守（只改默认值，不动阻塞方式）。**
