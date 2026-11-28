# 本机使用记录（自动统计，不是手写的）

> 由 `orch_history.py` 从本机真实痕迹统计得出。
> 数据来源：`~/.dsh/llm-usage.log`、`~/.dsh/orch-status.json`、
> `~/.dsh/orch-judgments.jsonl`。**不上传、不伪造**。

| 项 | 数值 |
|---|---|
| 使用天数 | **6 天**（2026-11-22 → 2026-11-28） |
| 模型调用次数 | **2815 次** |
| token 合计 | **1,109,151,165**（入 1,105,151,550 / 出 3,999,615） |

> **为什么 token 数字这么大**：这是**累计输入**。
> 每次请求都要带完整对话历史（DSH 的机制），
> 所以 2815 次调用的平均输入是 394,014 token/次 —— 不是重复计数，是每次都重传。
| 交付任务 | **20 次** |
| 判定记录 | **8 条** |

## 用过哪些模型

| 模型 | 调用次数 |
|---|---|
| `deepseek-chat` | 1181 |
| `gpt-6.1-sol` | 517 |
| `gpt-6.2-astra` | 391 |
| `claude-opus-5-5` | 349 |
| `claude-fable-5-1` | 110 |
| `gpt-6.2-sol` | 95 |
| `gpt-6.1-terra` | 55 |
| `glm-5.3-flash` | 26 |
| `qwen-max` | 20 |
| `qwen4-max` | 15 |
| `glm-5.3-flashx` | 14 |
| `claude-fable-5-2` | 9 |

## 交付结果分布（三态）

| 状态 | 次数 |
|---|---|
| `verified_pass` | 20 |

> ★ 这里只统计 `orch-status.json` **还留着的记录**（有上限），
> 不是全部历史 —— 所以别把「全 pass」当成「从没失败过」。
> ★ `unverified` 和 `verified_fail` 分开计数 ——
> 这正是这个插件的核心设计：「活没干好」和「验收器自己坏了」不是一回事。

## 任务类型

- `deliver`：20 次

## 判定记录里的任务分类

- `doc_edit`：5 条
- `code_write`：2 条
- `?`：1 条

规则覆盖率分布：`partial` × 5、`full` × 2、`none` × 1

---

自己跑一遍（数据只在你机器上）：

```bash
python orch_history.py --out my-history.md
```