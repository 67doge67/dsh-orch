# C 方案完成记录（2026-11-29）

> 用户的话：
> 「每一个对话的清理可以在面板那里专门是一个栏。可以让用户点进去看，
>   也可以执行清理任务。当然，如果能让用户能在里面继续进行对话的能力就更好。」
> 「我想说的是 C。因为我觉得独立 agent 对话也是有价值的。
>   毕竟这样就不用让新一轮零记忆地重新读一遍要求。」

---

## 四步全部完成

| 步 | 内容 | 提交 | 验证 |
|---|---|---|---|
| **1 前半** | 归档：`archive_context()` 写到 `~/.dsh/orch-contexts/<job_id>/` | `9479bc3` | 单元测试（tool_call 成对 / 空 messages 不归档 / 无 job_id 用时间戳兜底） |
| **1a** | 命令行 `orch_contexts.py`（list/show/rm/prune/export/size） | `4b1264f` | 12 个场景全过 |
| **1b API** | `/api/contexts` · `/show` · `/rm` | `27c7f69` | 14 项（含 401/404/400 边界） |
| **1b UI** | 面板「上下文」页签（列表 + 分页查看 + 删除） | `d06663d` | UI 冒烟 26/26 |
| **2** | 裁剪 `orch_trim.py`（group / trim / self_check） | `c775d44` | 21 项（**0 孤立 call/result**） |
| **3** | `--inherit-from` 接线（agent + deliver 两侧） | `8b971c0` | 7 项接线检查 |
| **3 验证** | 端到端：模型答出「紫罗兰协议」 | `d265575` | 真跑一次，`answer.txt = 紫罗兰协议` |
| **4** | 面板「在这基础上继续做」按钮 | `2fe5059` + `457d98b` | 11 项（含边界 + 孤儿清理） |

**全套：测试 10/10 · 端到端 10/10 · 三态 8/8 · 裁剪 21/21 · 体检 47/47 · README 7/7 · UI 冒烟 27/27**

---

## SOL 的 5 个坑，逐条落实在哪

| 坑 | 落实 |
|---|---|
| ① **messages ≠ 事务日志**（重跑会重复副作用） | **不做 A（恢复）**。C 起的是**新任务**，旧历史只当背景。`ctxContinue` 提示语明确说「这是新任务，历史只作背景」 |
| ② **保存得下 ≠ 请求发得进去** | `orch_trim.trim_context`：head 永不删、tool_call/result 成对、从最老开始扔、head 自己超限才截断（保留头 60% + 尾 20%） |
| ③ **workdir 变了不是快照** | `meta.json` 记 workdir；面板「继续做」默认沿用但**可改**；提示语写「历史只作背景」 |
| ④ **模型变了协议不兼容** | 模型可换（默认沿用旧的）；裁剪后 `self_check` 保协议 |
| ⑤ **纯聊天必须真正禁用工具** | **没做 B（纯聊天）** —— 四步里没有这一步，所以这个坑绕开了 |

---

## 三个关键设计（都有「为什么」）

### ① 归档不放 workdir

**因为 workdir 里有被测模型在写 —— 它能删能改。归档必须放模型碰不到的地方。**

### ② 按 job_id 分目录

**现在 `.orch_agent_state.json` 是所有任务共用一个文件 → 只留最后一次。
分目录后不同任务互不覆盖。**

### ③ 「继续做」起的是**新任务**（强制新验收）

**旧任务的 `verified_pass` **绝不继承**。缺 `--verify` 直接 400：
「必须填验收命令 —— 旧任务的 verified_pass 不会继承」。**

---

## 端到端证据（最关键的一条）

```
造一个「上一个任务」的归档：
  system: '原始任务：写一个计算器模块 calc.py，项目代号定为「紫罗兰协议」'
  assistant: '已完成。calc.py 里有 add(a, b) 和 sub(a, b)。项目代号：紫罗兰协议。'
  meta.conclusion: verified_pass

用 --inherit-from 跑一个新任务：
  任务: '上一个任务里这个项目的代号（四个字）是什么？写进 answer.txt'

结果：
  继承上下文：3 条 → 3 条，39 → 39 token
  执行 exit=0 停止原因=no_tool_calls 轮数=2 用时=1.7s
  最终：✓ verified_pass
  ★ answer.txt = '紫罗兰协议'   ← 模型从旧历史里读出来的
  ★ 新 job_id = 441deae3c22d（和旧的 prev00000001 不同）
  ★ 新任务重新验收，没有继承旧的 verified_pass
```

---

## 做完之后怎么用

### 命令行
```bash
cd packages/dsh-orch
python orch_contexts.py list          # 列所有归档
python orch_contexts.py show <id>     # 看完整对话
python orch_contexts.py rm <id>       # 删
python orch_contexts.py prune --keep 50
```

### 面板
```
面板 → 「上下文」页签
  → 列表 → 点「看」看完整对话（分页）
  → 点「删除」删掉
  → 点「在这基础上继续做」→ 填新目标 + 验收命令 → 起新任务
```

### 命令行带历史起新任务
```bash
python python/orch_deliver.py   --task "在刚才基础上再加一个导出功能"   --workdir <同上>   --model deepseek:deepseek-chat   --inherit-from <旧 job_id>   --verify '["python","D:/checks/verify.py","<workdir>"]'
```

---

## 还没做的（明确不做，不是漏了）

| 项 | 为什么不做 |
|---|---|
| **A：恢复未完成的任务** | SOL：「『读回 messages 就完成恢复』是想当然。」需要 checkpoint（识别哪些工具调用已执行、幂等键），风险高、收益低（大部分任务做完了） |
| **B：纯聊天（无工具）** | 用户选的是 C，不需要。真要做得处理「请求侧禁用工具」 |
| **D：会话层** | C 已经满足「不用零记忆重读要求」，不需要完整会话系统 |

---

## 踩过的坑（值得记）

| 坑 | 教训 |
|---|---|
| **假 agent 测不出 `archive_context`** | 测「某函数是否被调用」不能用「替换它的替代品」 |
| **`a.max_tokens` 不存在** | `orch_deliver` 只有 `--max-seconds`。**接线阶段看不出，只有真跑才暴露** |
| **临时 DSH_HOME 导致 llm_error** | `orch_config.LLM_CHAT = DSH_HOME/tools/llm_chat.py`，临时 home 要复制 `tools/` + 凭据 |
| **`if n1 and n2 and n3`** | 一个不匹配就整体不写入 → 改成每步独立判断 |
| **`'ctxContinue' not in t` 判断太宽** | 按钮文本里已经有它了 → 要判断**定义形态**（`'function ctxContinue('`） |
| **PowerShell here-string 搞坏 Python** | 三引号 + 括号会被吃掉。**写文件前先 `ast.parse`** 救了两次 |
| **写死示例路径 `D:/checks/verify.py`** | 体检会查「没有写死的机器路径」→ 用 `<workdir外的检查脚本>` 占位 |
| **没确认全绿就提交** | 体检 46/47 时我提交了 → 违反了「全绿才提交」的规矩 |
