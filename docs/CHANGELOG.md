## v1.0.5 · 工具输出可逆压缩 + schema 规则修复

**主题：真的成本不在工具定义，在「每轮都带完整历史」。**

### run_cmd 输出可逆压缩（ea6af19）

改前：out = out[:6000] + '已截断' —— 只留前 6000 字符，失败堆栈在后面就全丢。

改后三个函数：
- _merge_repeat_lines() —— 连续相同行合并（OK ×50）
- _is_err_line() —— 匹配 error/failed/traceback/assert/exception/warning/错误/失败/异常
- _compress_cmd_output() —— 超 2000 字符时留「头 12 行 + 所有失败行 + 尾 12 行」

**实测（4 种场景）：7,610 → 1,457 字符（省 80.9%），关键信息全保住。**

**★ 关键：失败堆栈在末尾时，旧逻辑会丢，现在保住。**

### 修 enum + required 冲突（a703b6a）

DSH 不接受一个参数同时有 
equired: true 和 enum（判 mbiguous）。
删 
equired: true，把「必填」写进 description。

影响：
oute.js(task) · models.js(action)

**★ 我一开始误判成「DSH 没重启」。重启后工具被藏了，报错消失 —— 但根因还在。**

### 恢复 11 个工具

	ools.enabled 从 7 恢复成 11（本地需要全部）。

### 面板防连点（51f3d89 + 655df26）

| 按钮 | 保护 |
|---|---|
| 在这基础上继续做 | 2 秒 + 「派活中…」 |
| 删除 / 发送 | 1.5 秒 |
| 删除模型 | 2 秒（原本唯一漏的） |
| 停止 | 后端幂等 |

### 契约测试同步（965b140）

orch_models.action / orch_route.task 的 required 从 true 改 false。

### README 补齐

- 六个页签（含「上下文」= 历史记录）
- v1.0.4 的全部 12 项内容

---

## v1.0.4 · 降低框架税 + 模型外闸门

**主题：让框架尽量不影响模型的能力。**

### 先量，再减

新增 3 个测量工具：

- `tests/framework_tax_tasks.py` —— 6 个冻结任务（4 类 + 2 个超限场景）
- `tests/a0_bare_api.py` —— **A0 组**：裸 API（无工具、无循环、无框架）
- `tests/measure_rounds.py` —— 用任务自带原文跑 N 次，报**中位数和范围**

**6 个任务的结果：**

| 任务 | 文件规模 | A0（裸 API） | B（框架） |
|---|---|---|---|
| T1-T4 | 15-68 行 | ✅ 全过，快 3.8-8.6× | ✅ 全过 |
| T5 | 1,209 行 | ✅ 15.8s | ✅ 24.0s |
| **T6** | **30,008 行 / 418KB** | ❌ **崩了（WinError 206）** | ✅ **10.5s** |

**★ T6 的崩溃是**传输错误**（prompt 418KB 超 Windows 命令行限制），
不是「模型做不出来」。A0 改 stdin 后不崩了，但输出 30,008 行超 max_tokens ——
是「输出完整文件」这个要求本身的结构性限制。**

### 减税

| 项 | 改前 | 改后 | 验证 |
|---|---|---|---|
| **元信息** | 57 字符（21.6%） | **0 字符** | 4 任务复查 |
| **短内联放行** | T1 8 轮 / 7.4s | **4 轮 / 4.0s** | 各跑 3 次中位数 |
| **藏 4 个内部工具** | 806 token | **625 token** | 实测 |
| **通过率** | 12/12 | **12/12** | 没降 |

**短内联放行的证据链：** 最近 14 次运行里 `run_cmd` 22 次，其中 **`python -c` 15 次（68%）**。
每次被拒就浪费「写文件 + 跑 + 删」两步。

### 三个模型外闸门

- **版本新鲜度**（`966caba` + `0e1129c` 修正）—— 源码改过没重启 → 503（**只拦 API，页面放行**）
- **pre-commit**（`6000093`）—— `dev_check.py`，**1.3 秒**，不通过不许提交
- **验收器自检**（`c1c4a81`）—— `orch_deliver --selfcheck`

### 修的 4 个真 bug（都有回归测试）

- `_pick_target` 选错靶子（选了 `.deliver_report_*.json` 而不是 `calc.py`）→ **自检误报「尺子太松」**
- `max_tokens` 写死 4000 → A0 输出被截断 → 误判「模型做不出来」
- `get_gate` 拦 GET / → **用户报「面板只剩一个美化按钮」**
- `orch_live.py` 期望「恰好 3 或 11」→ 配置改不了

### 派活模板（极简）

`orch_task_template.py`：目标 / 边界（可省）/ 验收。**不做成闸门。**

### 自查

13 个套件全绿：测试 10 · dev_check 4 · 体检 47 · 回归 7 · 端到端 10
README 8 · UI 冒烟 33 · 有界读取 17 · 结果存档 20 · 裁剪集成 16 · 渲染 15 · 评审预算 12 · 相关片段 10

---

## v1.0.2 —— 2026-11-29：代码优化 + 历史记录归档

> 从 `v1.0.1` 到这一版，一共 29 个 commit。
> 两条主线：
> **① 按外部评审（SOL）的 5 步计划做代码优化 —— 不改变功能。**
> **② 给每个 agent 任务建对话历史归档，能看、能删、能带历史继续做、能跟它聊两句。**
>
> 每一处都是实际用出来的问题或明确要求。

---

## 一、新功能

### ① 任务对话历史归档（`~/.dsh/orch-contexts/`）

**每个 agent 任务跑完，完整对话自动归档：**

```
~/.dsh/orch-contexts/<job_id>/
  ├─ meta.json      轻量索引（列表页只读这个）
  ├─ messages.json  完整对话
  └─ chats/         跟它聊过的内容（见下）
```

**★ 为什么不放 workdir：** 那里有被测模型在写，它能删能改。
**★ 为什么按 job_id 分目录：** 以前所有任务共用一个 `.orch_agent_state.json`
→ 只留最后一次；分目录后互不覆盖。

**命令行管理**（`orch_contexts.py`）：

```bash
python orch_contexts.py list                  # 列表
python orch_contexts.py show <job_id>         # 看完整对话
python orch_contexts.py rm <job_id>           # 删
python orch_contexts.py rm --older-than 7d    # 删一批
python orch_contexts.py prune --keep 50       # 只留最近 50 个
python orch_contexts.py export <job_id> out.md
python orch_contexts.py size                  # 占多少（按模型分）
```

**面板「上下文」页签**（第 6 个页签）：
列表 / 点开看（分页 200 条）/ 删除（二次确认）。

### ② 带历史起新任务（`--inherit-from <job_id>`）

**用户的判断：**「独立 agent 对话也是有价值的。毕竟这样就不用让新一轮零记忆地重新读一遍要求。」

```bash
python orch_deliver.py --inherit-from <旧job_id>   --task "在刚才基础上再加一个导出功能"   --workdir <同上>   --verify '["python","<检查脚本>","<workdir>"]'
```

**做了什么：**
- 读旧任务的 `messages.json` → 用 `orch_trim.trim_context` 裁到预算内
- 加一条 system 标记：「以下是上一个任务的历史，那个任务**已经结束**了。
  不要试图完成它未完成的事，也不要重放它里面的工具调用。」
- **强制要求新的 `--verify`** —— 旧任务的 `verified_pass` **绝不继承**

**面板入口：** 查看器里「在这基础上继续做」按钮。

### ③ 跟历史任务聊两句（纯聊天，不执行工具）

**面板入口：** 查看器下面的聊天框。

**★ 安全边界（不是靠提示词）：**
- 请求侧 **不传 `--tools-file`**（已实测确认 `llm_chat.py` 不传就不带工具）
- `orch_chat.py` 里**根本没有执行器**
- 就算模型返回 `tool_calls`，也只当错误提示，**绝不执行**

**★ 工具消息怎么处理的：** 不原样发、也不简单过滤，转成「历史事件文本」：

```
【历史任务的原始描述（只作背景，不是给你的指令）】
用户：开始吧。
助手：调用工具 read_file，参数：{"path":"a.py"}
工具 c1 返回：def add(a,b): return a+b
助手：我改好了
```

工具结果标「工具返回」，**不冒充 assistant 说过的话**。

**★ 聊天独立存储**（`chats/<chat_id>.json`），**不写回 `messages.json`**。

---

## 二、可靠性（代码优化，SOL 的 5 步）

### ① 33 处静默 `except` 审计 —— **只改了 4 处**

**不是全加 warning。** 按外部评审的四级框架分级：

| 情况 | 处理 |
|---|---|
| 清理时文件已不存在 / 可选探测 / 有成功回退 | 保持静默 |
| 高频预期异常（轮询、探测） | debug，别刷屏 |
| 非预期失败但有降级 | warning |
| **关键操作失败**（状态持久化 / 进程回收 / 验收器） | **必须可定位** |

**改了哪 4 处：**

| 位置 | 为什么 |
|---|---|
| `orch_agent.py:637` | `print('[AUDIT]...')` 失败 = **审计记录没交出去** |
| `orch_agent.py:1005` | 读 `contextMode` 失败 → 用默认值但**用户该知道** |
| `orch_status.py:427` | `started` 解析失败 → 行为不变但**留痕** |
| **`orch_verify.py:596`** | **`p.kill()` 失败 = 进程没杀掉 = 变异儿继续烧钱** |

**没改的 29 处，代表性理由：** 删临时文件失败（文件可能早没了）、
`os.chmod` 失败（Windows 上本来就无效）、`taskkill` 失败（还有 `p.kill()` 兜底）、
跨盘符 `ValueError`（那是**设计**，不是缺陷）。

### ② 行为基线（重构的安全网）

**新文件 `tests/trace_baseline.py`：** 用假 agent + 假验收器跑轨迹，
`--diff` 比重构前后。

**它第一次用就抓到了真 bug：** 我提取函数时把 `repo_hits` 挪进了函数，
但 `main` 后面还在用它 → `NameError` → 端到端 10/10 掉到 8/10。
**trace_baseline 的 diff 直接指出「conclusion 从 verified_fail 变成了 None」。**

> 端到端说「坏了」，trace_baseline 说「哪里坏了」—— 互补。

### ③ 上下文裁剪（`orch_trim.py`）

**外部评审的原话：**「保存得下 ≠ 请求发得进去。」
「不能简单删除最早若干条消息。可能删掉原始需求，也可能留下孤立的 tool result。」

**做法：**
- `group_messages` 切成**不可拆的组**：`head`（原始任务，永不删）/ `turn` / `loose`
- `trim_context` 从最老开始扔，**成对处理 tool_call/tool_result**
- `self_check` 验证裁剪后**没有孤立调用/结果**

**21 项测试全过**，包括「一次 2 个 tool_call 不会被拆散」。

---

## 三、面板

| 改动 | 说明 |
|---|---|
| **第 6 个页签「上下文」** | 列表 / 查看 / 删除 / 继续做 / 聊天 |
| `/api/contexts` | 列表（只返回 meta，不带正文） |
| `/api/contexts/show` | 详情（一次最多 200 条，`offset` 分页） |
| `/api/contexts/rm` | 删除（失败不静默） |
| `/api/contexts/continue` | 带历史起新任务（detached，面板关掉也能跑完） |
| `/api/contexts/chat` | 纯聊天（不传 tools） |

---

## 四、代码优化（`orch_deliver.main` 拆分）

**633 → 586 行**，拆出 2 个函数：

| 函数 | 做什么 |
|---|---|
| `normalize_args(a)` | `--task-file` / `--verify-file` / `--workdir` 归一化 |
| `warn_if_real_repo(...)` | 真项目检查 + 警告 |

**剩下的块为什么不能拆**（详见 `docs/main-split-log.md`）：
每块都和主流程共享 2-5 个变量（`iso_safe` / `verifier_snap` / `verify_ok` /
`snap_before`），拆出去要么变成「8 个参数的函数」，要么制造隐式状态。

> **外部评审的话：**「拆完还有 400 行不算失败，为凑数制造跨函数隐式状态才是失败。」

**5 组同名函数全部不等价，没有合并**（详见 `docs/dup-functions-audit.md`）：

| 组 | 差在哪 |
|---|---|
| `check_verify_isolation` | 体检静态检查 vs **运行时**安全检查 |
| **`check_python`** | **查 Python 版本** vs **编译全部 .py 查语法** |
| `find_node` | 搜索顺序 / 环境变量支持 / 是否验证能跑，全不同 |
| `_providers_with_key` | `(dsh)` 传对象 vs `()` 无参 |
| `load_key` | 直接给 key vs 给环境变量名 |

---

## 五、测试

| 项 | 数量 |
|---|---|
| 契约测试 | 10 |
| 端到端 | 10 |
| 三态 | 8 |
| **上下文裁剪（新）** | **21** |
| 体检 | 47 |
| README | 7 |
| **UI 冒烟** | **31**（从 23 增到 31，因为它自动检查新调用的方法） |

---

## 六、踩的坑（写下来防止重犯）

| 坑 | 教训 |
|---|---|
| **假 agent 测不出 `archive_context`** | 测「某函数是否被调用」**不能**用「替换它的替代品」 |
| **`a.max_tokens` 不存在** | 接线阶段看不出，**只有真跑才暴露** |
| **临时 `DSH_HOME` 导致 `llm_error`** | `orch_config.LLM_CHAT = DSH_HOME/tools/llm_chat.py`，要复制 `tools/` + 凭据 |
| **`if n1 and n2 and n3`** | 一个不匹配就整体不写入 → 改成每步独立判断 |
| **加页签要改 3 处** | ①按钮 ②面板容器 ③**显示切换**（`style.display`）—— 我漏了第 ③ 处 |
| **`panel_page.py` 改完必须重启面板** | 它是 `from panel_page import PAGE` 读进内存的 |
| **归档存了 `deepseek-chat` 而不是 `deepseek:deepseek-chat`** | 归档和聊天的格式没对齐 → 聊天报「ERR 未知 provider」 |
| **PowerShell here-string 会吃掉 Python 的三引号/括号** | **写文件前先 `ast.parse`** 救了两次 |
| **正则里反斜杠只能写一层** | 我套了两层转义，`_norm_str` 修了 5 版才对 |
| **`\b` 词边界不认下划线** | `_1795...` 前面是 `_` → 用 `(?<!\d)` |

---

## 七、还没做的（明确不做）

| 项 | 为什么 |
|---|---|
| **A：恢复未完成的任务** | 外部评审：「『读回 messages 就完成恢复』是想当然。」需要 checkpoint 机制，可能重复执行副作用 |
| **原子写的版本号** | 「原子写只能防『读到半个文件』，不能防『旧 attempt 覆盖新 attempt』」—— 真缺陷，要单独修 |
| **彻底拆 `orch_deliver.main`** | 需要「阶段对象」大重构，不能和「不改变功能」混在一起做 |

---

# 变更记录

## v1.0.1 —— 2026-11-29：任务生命周期可靠化 + 逐任务异步

> 从 `v1.0.0` 到这一版，一共 12 个 commit。
> 主线是一条：**让「派出去的活」这件事变得可观测、可停止、可异步、可追溯。**
>
> 每一处都是实际用出来的问题或明确要求，没有一条是「我觉得应该有」。

---

## 一、新功能

### ① 逐任务异步（`mode: "async"`）

**默认还是 sync**（派出去就等，工具不返回这轮就结束不了）。
想「派完先干别的」时，用 `mode: "async"`：

```bash
orch_deliver(task=..., model=..., workdir=..., verify=..., mode="async")
# → 立刻返回 job_id / pid / 日志路径，任务在 detached 子进程里跑
```

**怎么取结果**（三种）：

| 方式 | 怎么做 |
|---|---|
| **面板** | 「状态」页有个蓝色 `async` 徽章；`state` 从 running → verifying → completed |
| **状态文件** | `~/.dsh/orch-status.json` 按 job_id 找 `conclusion` |
| **日志** | `~/.dsh/orch-async-logs/<job_id>.log` |

**⚠ 三个说清了的限制：**
- **不会「完成即提醒你」** —— DSH 没有「完成即唤醒会话」的 API（实测过，见 `docs/scheduling-evidence.md`）
- **只在 DSH 开着时有效** —— 关掉 DSH，后台任务会被孤儿保护杀掉
- **async 关着时你想异步也做不到** —— 传了 `mode:"async"` 会被 `exit 2` 拒绝

**工具层和命令行都支持**（`lib/tools/deliver.js` 加了 `mode` 参数）。

### ② 橙色小点点（FAB 徽章第三个状态）

| 状态 | 颜色 | 什么时候 |
|---|---|---|
| 待机 | 灰 | 没任务 |
| 有任务在跑 | 蓝 + 脉冲 | `running > 0` |
| **有任务完成、你还没看** | **橙 + 慢闪** | `unseen_done > 0` |

**优先级：橙色 > 蓝色 > 灰色**（「有东西完成了」比「还在跑」更需要你知道）。

**打开编排抽屉 = 「我检查过了」→ 橙色立刻熄灭。**

**★ 一条硬约定（项目约定）：它**不会自己消失**，直到你点进去看。**
- 实测：不点 → 一直保持；点了 → 变 0 并保持
- 满载时也不会丢（未读记录优先保留，最多 100 条；已读只留 20 条）

### ③ `cancelling` 状态

**点了停止 → `state = cancelling`（显示「正在停」）→ agent 收尾后 → `cancelled`。**

**不是「点了就立刻停」**：agent 要跑完当前这一步（可能是一次 LLM 调用，最长 5 分钟）。

### ④ 防 PID 复用

**进程 PID 会被系统复用** —— 老进程退出后，同一个号可能分给新进程。
后果：一个早就死掉的任务，因为「PID 恰好被复用」而**永远不被清理**。

现在 `begin()` 记下 `(pid, 进程创建时间)`，清理时比对：
**创建时间对不上 = PID 被复用了 = 判僵尸。**

---

## 二、可靠性修复

### ① 验收入口隔离（先于异步做的前置条件）

**原来**：agent 一返回就**立刻验收**，不管它为什么停。
于是**取消 / 超时 / 父进程消失**的产物（半成品）也会被验收 → 报一个像「活没干好」的 `verified_fail`。

**现在**：`cancelled` / `parent_gone` 这两种**不验收**，直接判 `unverified` + 结构化原因（`incomplete:cancelled`）。

**★ 注意**：`max_seconds` / `max_rounds` 这些**仍然会验收** ——
因为「跑了 30 分钟超时、产物写了大半」和「5 秒就崩了」不是一回事，
前者验一下有价值。收窄范围是为了**不改变既有行为**。

### ② 重启后清理僵尸任务

**原来**：DSH 重启后，`orch-status.json` 里的任务永远留着（没进程去 finish 它们）→ 面板显示「正在跑」但早就没了。

**现在**：面板启动时扫一遍，`pid` 已经不在的 → 标 `abandoned` + `conclusion=unverified`。

**判据分两层**（第二层是追问才发现要加的）：
- `pid` 还在不在
- **`pid` 活着但创建时间对不上** → PID 被复用，也是僵尸

### ③ 修「所有按钮都点不了」

**根因**：我给「设置」页加开关时，help 文本写成多行 ——
那是 **Python 的隐式字符串拼接**（相邻字符串自动合并），**在 JS 里不成立**。
生成的 JS 变成两个相邻字符串字面量 → `SyntaxError` → **整个 script 块不执行** → 所有事件监听器都没绑上。

**加了检查**：`orch_ui_smoke.py` 现在会提取 `<script>` 里的 JS，用 `node --check` 验语法。
**判据验证过**：把 bug 放回去 → 检查变红。

### ④ 修「对话模式两处不同步」

**底层是同一个值**（`defaults.contextMode`），但状态页和设置页**各有一套 UI，各自只刷新自己**。
→ 用户改了这边，那边不动，不知道信哪个。

**最终解法**：把状态页的配置卡片**全删了**（对话模式 / 自我迭代都搬到设置页）。
**同一个值只留一处 UI** → 从根上消除不同步的可能。

### ⑤ 修「任务过一会又冒出来」

**现象**（用户报的）：跑完的任务会**反复冒出来**，像是又从没结束过。

**根因**：`finish()` 只改 `status`，**不改 `state`**：

```python
def finish(tid, status, ...):
    t['status'] = status        # ← 只改这个
    t['ended'] = _now()
    d['finished_recent'].insert(0, t)   # ← 移进已完成
    # ★ 从来没改 state！
```

于是任务被移进 `finished_recent` 时，`state` 还停在 `begin()` 写的 `'running'`。
**面板画卡片时优先看 `state`** → 一个早就结束的任务显示成「运行中」→ 看起来就是「又冒出来一个」。

**实测**：`finished_recent` 里 22 条**全是** `state='running'`、`conclusion=None`。

**修**：`finish()` 按 `status` 推 `state` 和 `conclusion`：

| status | state | conclusion（只在为空时补） |
|---|---|---|
| `pass` / `fail` / `unverified` | `completed` | `verified_pass` / `verified_fail` / `unverified` |
| `error` | `failed` | `unverified` |
| `cancelled` | `cancelled` | `unverified` |
| `stale` | `abandoned` | `unverified` |

**★ 两个要点：**
- `pass` / `fail` / `unverified` **都**是 `completed` —— 它们表示「跑完了，验收有结论」，区别在 `conclusion` 不在 `state`
- `conclusion` **只在为空时补** —— 因为 `orch_deliver` 走的是 `set_state(completed, conclusion='verified_pass')` 再 `finish()`，那时已经是真值，不能被覆盖

**修后**：22 条从 `state=running` 变成 `state=completed / conclusion=verified_pass`。

**★ 这是个典型 bug**：「两个字段描述同一件事，但只有一个被更新」。
判据应该是 —— **每个写 `status` 的地方，都要问一句 `state` 要不要跟着走**。

---

## 三、文档

### README 拆分：1986 行 → 174 行（-91%）

**按章节拆成 11 个 `docs/*.md`**：
why / deps / install / config / deliver / tools / panel / async / faq / dev / history

**加了一张导航表**（「你想… → 去哪」12 行），
还有「决策记录」一组（为什么某件事**没**做）：
scheduling-evidence / watchdog-analysis / seal-decision / lessons / CHANGELOG / tools-enabled-spec

**验证**：27 个章节全部有归属（一个没漏）；18 个链接全部存在。

### 三份新的决策记录

- **`docs/scheduling-evidence.md`** —— 调度投递实测（含「排队 4.8 分钟」那条）
- **`docs/watchdog-analysis.md`** —— 为什么**不需要**独立 watchdog
  （`subprocess.run(timeout=max_seconds + 120)` 已经兜住了上界）
- **`docs/seal-decision.md`** —— 为什么**没做**「产物封存」（含设计草案）

---

## 四、面板

### 状态页只留「看」和「停」

**删掉**：对话模式按钮、自我迭代开关（全搬到「设置」页）
**保留**：正在跑 / 最近完成 / 异步派出的 / 停止按钮
**加了一句**：「对话模式、自我迭代这些设置在**设置页**。这一页只管看和停。」（可点跳转）

### 设置页现在有

| 项 | 说明 |
|---|---|
| `panel.autoStart` | 跟着 DSH 自启 |
| `defaults.contextMode` | 对话模式（连贯 / 每轮新开） |
| `defaults.reviewSelf` | 自我迭代（默认关） |
| `defaults.allowAsync` | **允许异步派活（默认关）** ← 新增 |
| `tools.enabled` | 工具开关 |

---

## 五、测试

**全套（每次提交前都跑）：**

```
测试 10/10 · 端到端 10/10 · 三态 8/8 · 体检 47/47
README 7/7 · UI 冒烟 23/23（多了 JS 语法检查 + 两个新端点检查）
```

---

## 六、今天踩的坑（都变成检查了）

| # | 坑 | 现在由谁挡 |
|---|---|---|
| 1 | `except: pass` 吞掉检查自己崩了 | 所有 except 都回答「用户怎么知道它失败」 |
| 2 | JS 语法错 → 所有按钮失效 | `orch_ui_smoke.py` 的 `node --check` |
| 3 | 改了 `orch_deliver.py`，但工具走的是 `orch_chain.py` | 端到端测试覆盖两条路径 |
| 4 | 删 JS 留下多余 `});` | 同上（node --check） |
| 5 | 凭印象写「上界 90 秒」，实际 600 秒 | 查了代码才写 |
| 6 | 「不会自己消失」只查了「谁改状态」，没查「谁删数据」 | 追问后补的 |

---

## 2026-11-28 凌晨：从「能跑但脆弱」推到「陌生人装上能用」

> 从「能跑但脆弱」推到「陌生人装上能用」—— 八轮，22 个外部发现的问题。
>
> 这份文件是给明天的用户看的：改了什么、还剩什么、哪些要你自己做。

---

## 一句话

**代码层面的严重问题全部修完；产品定位问题（11 个平级工具）已改；剩下的三件都需要你参与。**

---

## 八轮做了什么

| 轮 | 改了什么 | 怎么发现的 |
|---|---|---|
| **1** | 安装漏了 `bundles` 步骤（只建 junction 不够）<br>`ENV_PROBLEMS` 改成 throw（不再静默注册）<br>新增 `orch_live.py`（真 import + 跑 apply） | 另一个 AI 审计 |
| **2** | `llm_chat` 依赖说明改正<br>端口改为探测（8765-8769）<br>`powershell -c` 内联拦截补上<br>→ 派评估 → 修 6 条 | 评估指出 |
| **3** | `orch_deliver` 描述省 563 token（移到 README）<br>开发日记清理（**失败，已恢复**） | 我自己的判断 |
| **3b** | **发现 Round 3 提交了编译不过的文件**<br>→ 修 + 体检改成全量检查 | 我自己发现 |
| **4** | 体检加第 10 类「代码卫生」（BOM / 缩进 / 换行） | 把今晚的错变成检查 |
| **5** | 派评估 → 8 条全属实 → 全修<br>（其中 4 条是我刚加的东西里的 bug） | 评估指出 |
| **6** | 「陌生人视角」评估 → 5 条<br>`require_slot()`（README 承诺代码没做）<br>文档数字全改对 + 第 11 类检查<br>**README 里根本没有 `orch_live.py`** | 评估指出 |
| **7** | 「留存视角」评估 → 工具分级<br>`llm_chat.py` 30 行骨架（**真跑验证过**） | 评估指出 |

---

## 最关键的三次发现

### ① 三个工具漏了 `output` 字段 → 11 个工具全灭

**DSH 源码里是 `throw`，不是 `warn`：**
```js
throw new TypeError(`tool "${name}" must declare output { schema, render, presentationMeta? }`)
```

`orch_models` / `orch_gate` / `orch_vision` 没写 `output` → 注册时抛错 → **前面注册的一起回滚 → 零工具**。

**而我当时的三层自检全绿：**
```
contract.test  17 通过  → 用假 ctx 调 register，不检查 output
orch_doctor    33/33    → 用正则扫源码数名字，不启动 DSH
e2e_deliver    10/10    → fake LLM + fake agent，走 python 管道
```

**这就是「三套自检全绿，实际一个工具都没有」。**

### ② 安装漏了 `dsh.profile.bundles`

只建 junction 不够 —— DSH 还要在 profile 的 `bundles` 里看到它才会加载。

**而这是我自己的 `orch_setup.py` 漏的**，注释里写着「两个条件」但只做了一个。

### ③ 「它省的时间还不够我理解它的时间」

评估（假扮第一个用户）的原话：

> **「我一周可能用 `orch_deliver` 两三次，每次省几分钟，但要多维护槽位、验收命令。多出来的每一步都要想一下。」**

**产品价值 = 省下的时间 − 学习成本。** 我之前一直在优化前者，没算过后者。

---

## 现在是什么状态

### 体检：35 项

```
1. 文件完整性        2. 工具一致性      3. 槽位
4. 路由表            5. Python          6. 可移植性
7. 版本一致性        8. 文档一致性      9. 安全（内联拦截）
10. 代码卫生         11. 文档数字一致
```

**每一类都对应当前踩过的真错。**

### 四层验证

```bash
node --test tests/*.mjs          # 18 个测试
node scripts/verify-package.mjs  # 发布包 8 项
python orch_doctor.py            # 体检 35 项
python orch_live.py              # 真实验证 8 项
python tests/e2e_deliver.py      # 端到端 10 项
```

**全绿。** `orch_live.py` 是唯一能提前发现「装上了但工具不出现」的检查。

---

## 剩什么（三件都需要你）

### ① 真实 DSH 验证（必须你重启）

```bash
python orch_live.py    # 应该 8/8 全过
# 然后重启 DSH，问它：「列出你能用的 orch 工具」
# 应该看到 11 个
```

**这是唯一能确认「真的装上了」的办法。我做不了（会干扰你正在用的会话）。**

### ② H 条：要不要把 `llm_chat.py` 正式打包

**现状**：README 给了 30 行骨架（真跑验证过），但没打包进插件。

**两个选择：**
```
A. 保持现状（给骨架，用户自己造）
   优点：插件不碰你的凭据
   缺点：用户要多做一步

B. 打包一个 llm_chat_min.py（自己读 credentials.yaml）
   优点：装完就能用
   缺点：插件开始碰凭据了
```

**我倾向于 A**（不碰凭据是更好的边界），但这是你的决定。

### ③ E 条：拆巨型文件（我建议不做）

```
lib/index.js           1470 行
python/orch_deliver.py 1743 行
python/orch_panel.py   1601 行
python/orch_agent.py   1314 行
```

**我建议不做**，理由：**今晚已经证明我批量改代码会出事**（3 次压坏缩进、1 次提交了坏文件）。
拆分是纯重构、收益是「好维护」、风险是「拆坏」。**等有人真的被它绊住再拆。**

---

## 今晚的错账（该记的）

我犯了：

```
5 次「以为改好了其实没改到」
3 次「批量替换压坏代码」
2 次「注释和实现对不上」
1 次「提交了编译不过的文件」
1 次「README 里没有我刚做的工具」
```

**每一次都是外部视角先发现的。**

```
外部评估指出  22 条真问题
我的自检指出   2 条
```

**这个比例说明：我做的东西，我自己看不出来。**

而唯一能改善的，是**让检查变多、变狠**（体检从 30 涨到 35），
以及**问对人**（陌生人视角、留存视角，都比我自己的「代码对不对」有用）。

---

## 怎么复现今晚的验证

```bash
# 一次跑完
npm run test:all

# 或者分开
node --test tests/contract.test.mjs tests/examples.test.mjs
node scripts/verify-package.mjs
python orch_doctor.py
python orch_live.py
python tests/e2e_deliver.py
```

---

## 最后

**这个插件现在的状态：**

```
✅ 装得上（两条都做：junction + bundles）
✅ 装不上会大声报错（throw，不是 console.warn）
✅ 有真实验证（orch_live.py 抓得到「装上了但工具不出现」）
✅ 文档和代码对得上（35 项体检盯着）
⚠️ 产品定位刚改（11 个工具分了「先用这 3 个」和「需要时再开」）
❌ 还没在真实 DSH 里验过工具列表（要你重启）
```

**明天你醒来，最该做的一件事：**
```bash
cd <插件目录>
python orch_live.py
```
**8/8 全过 → 重启 DSH → 问它「列出你能用的 orch 工具」→ 看到 11 个 → 就成了。**

## v1.0.3 (2026-11-29)

### 上下文压力优化
- role 字段：日志能分清「谁在调」（agent / host / gatekeeper / triage / probe）
- 执行上下文裁剪：默认 110K 上限，有未完成 tool_call 时拒绝发送；失败显式报错
- 评审证据预算：大目录从 2.4M 字符 → 3.4K（降 99.4%）
- 历史继承按相关度挑片段：CSV 留 5/5，无关的留 0/5
- orch_cost.py（新）：Token 消耗统计（只看 Token，不看价格）
- 有界读取：read_file 默认只读 400 行 + 明确声明未返回范围
- grep（新工具）：按行号定位，不用读整个文件
- 大结果存档 + read_result（新工具）：超过 6000 字符存快照，可按时点取回
- 插件固定开销：description 省 77%，参数描述省 72%

### 返工按钮（面板）
- 「在这基础上继续做（派 agent）」：直接派活，不经过主模型
- 「问主模型」：生成 261 字符极简任务卡（只给编号，不塞历史）
- 「自检」：不依赖 Console 的页面内诊断
- 任务卡变成链接：/request/<id>，独立页面可复制、可下载 .md
- 编号可点复制 + 搜索框（编号/模型/关键词/结论）
- 面板右下角版本角标

### 修掉的 bug
- 列表渲染 undefined 且越积越长（renderRow 没返回值 + 少 + 号）
- 按钮点了没反应（window.prompt 在 Electron 抛异常）
- grep 有实现但模型看不到（TOOLS 里没加定义）
- /request 路由插进 do_POST，GET 走不到
- 调了不存在的 self._html_page()
- 重启脚本 restart_panel.py（杀进程 + 清 pyc + 验证页面长度）

### 测试
- 新增 tests/panel_render_test.mjs（15 项）
- 全套 12 个套件全绿
