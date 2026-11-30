# dsh-orch

> **当前版本：v1.0.5**（工具输出可逆压缩 + schema 规则修复）

**DSH（DeepSeek Harness）插件 —— 一条流水线，不是一个工具箱。**

你只提交一个任务（一个申请），它自己按顺序跑完：

```
orch_deliver(task, verify)
      │
      ├─ ① 派活      选模型 → 把任务发给它（GPT / Claude / DeepSeek 都行）
      ├─ ② 验收      在 workdir 外跑你指定的验收命令
      ├─ ③ 判定      三态：verified_pass / verified_fail / unverified
      ├─ ④ 重试      fail 时换模型再来一次（可选）
      └─ ⑤ 评审      要的话再起一个会话看产物对不对（可选）
      ↓
   一条结论 + 一份执行记录
```

**它不是一个「11 个工具让你挨个挑」的集合 —— 那 11 个是这条线上的零件。**
默认只注册 3 个（`orch_deliver` / `orch_agent` / `orch_vision`），
**你真正要用的就一个 `orch_deliver`**。其余 8 个是链的内部环节和逃生舱，
打开 `tools.enabled` 才出现（什么时候需要它们，见下面「另外 8 个什么时候用」）。

> 和上一版最大的区别就在这里：上一版是**一堆工具**（每个都要你自己拼流程），
> 这一版是**一条流水线**（提交一个申请，它自己走完）。

## 先把两个「跨平台」说清楚

**这个词在这个项目里只有一个意思：跨 AI 供应商。**

| 说法 | 指什么 | 这个项目承诺了吗 |
|---|---|---|
| **跨 AI 供应商** | **同一套流程里，派活用 DeepSeek、评审用 GPT、兜底用 Claude、本地用 Ollama、分诊用智谱** | **✅ 承诺，而且是核心设计** |
| **跨操作系统** | **Windows / Linux / macOS 都能跑** | **❌ 没承诺 —— Windows 优先** |

**跨 AI 供应商是这么落实的**（`~/.dsh/orch-config.json` 的 `slots`，每个 slot 都有 `fallback`）：

```
gatekeeper  评审    GPT-6.1 Sol      →  Claude Opus 5.5
executor    执行    DeepSeek Chat    →  DeepSeek
vision      看图    Ollama qwen3-vl  →  Claude Fable 5.1
video       看视频  Ollama qwen3-vl  →  Claude Fable 5.1
triage      分诊    DeepSeek         →  GPT-6.1 Terra
scout       侦察    DeepSeek         →  GLM-5.3-Flash
```

**一家倒了自动换另一家 —— 这才是「跨平台」在这里的意思，跟操作系统无关。**

**关于操作系统：Windows 优先。** 代码里有 `python.exe` 硬编码（17 处）、
`win32` / `platform.*` 判断（11 处）、以及按 Windows 约定的默认路径。
路径拼接用的是 `path.join`（这点是可移植的），但要真正支持 Linux 需要一次专门的移植，
不是开一个 ubuntu CI job 就能兑现的。**所以 CI 只跑 Windows。**




## 📖 找不到东西？看这里

| 你想… | 去哪 |
|---|---|
| **先跑起来** | 下面「3 分钟跑通」 |
| **搞懂它为什么要这么设计** | [docs/why.md](docs/why.md) |
| **装之前缺什么（Python / node / model）** | [docs/deps.md](docs/deps.md) |
| **怎么装** | [docs/install.md](docs/install.md) |
| **怎么配模型 / 配置项全集** | [docs/config.md](docs/config.md) |
| **`orch_deliver` 到底怎么用、安全边界在哪** | [docs/deliver.md](docs/deliver.md) |
| **11 个工具分别干什么** | [docs/tools.md](docs/tools.md) |
| **那个面板（FAB / 抽屉 / 状态页）** | [docs/panel.md](docs/panel.md) |
| **异步派活（mode:"async"）/ 橙色小点点** | [docs/async.md](docs/async.md) |
| **看历史任务说过什么 / 删掉它 / 带历史继续做 / 跟它聊两句** | [docs/context-C-done.md](docs/context-C-done.md) |
| **常见问题 / 它不能干什么** | [docs/faq.md](docs/faq.md) |
| **我要改代码** | [docs/dev.md](docs/dev.md) |
| **这东西可靠吗、谁做的、踩过哪些坑** | [docs/history.md](docs/history.md) |

**还有几份「决策记录」（为什么某件事没做）：**

- [docs/scheduling-evidence.md](docs/scheduling-evidence.md) —— 调度投递实测（4.8 分钟排队那条）
- [docs/watchdog-analysis.md](docs/watchdog-analysis.md) —— 为什么不需要独立 watchdog
- [docs/seal-decision.md](docs/seal-decision.md) —— 为什么没做「产物封存」
- [docs/lessons.md](docs/lessons.md) —— 踩过的坑（持续记）
- [docs/CHANGELOG.md](docs/CHANGELOG.md) —— 改动历史
- [docs/tools-enabled-spec.md](docs/tools-enabled-spec.md) —— `tools.enabled` 的规格
- [docs/main-split-log.md](docs/main-split-log.md) —— 为什么 `main` 拆到 586 行就停（剩余块全耦合）
- [docs/dup-functions-audit.md](docs/dup-functions-audit.md) —— 5 组同名函数为什么**不合并**
- [docs/behavior-baseline.md](docs/behavior-baseline.md) —— 三态触发的 10 个场景 + 事件轨迹（重构的安全网）
- [docs/optimization-summary.md](docs/optimization-summary.md) —— 代码优化的整体结论：证明不用改比改一堆更有价值

## 3 分钟跑通

**先确认这三样（缺一样都会卡在第 ④ 步）：**

- [ ] **Node ≥ 20，Python ≥ 3.11**（`node -v` / `python --version`）
- [ ] **一个能用的 LLM endpoint**（自带适配器要 `DSH_LLM_BASE`，或你自己的 `llm_chat.py`）
- [ ] **一个能写的目录**用来放验收脚本（**必须在 workdir 外面**）


```bash
# ① 装（就一个硬依赖）
pip install pyyaml

# ② 拿到代码
git clone https://github.com/67doge67/dsh-orch.git
cd dsh-orch

# ③ 装进 DSH（会自动部署 LLM 适配器到 ~/.dsh/tools/llm_chat.py）
python orch_setup.py --install --fill
```

```bash
# ④ 告诉它怎么连模型（必做，二选一）
set DSH_LLM_BASE=https://你的服务/v1       # 自带适配器只支持 OpenAI 兼容
# 或者：放一个自己的 ~/.dsh/tools/llm_chat.py（支持任何协议）

# ⑤ 写一个「能失败」的验收脚本（放在 workdir 外面）
#    —— 这一步决定这套东西有没有用，详见下面「⚠ 前提」
```

**然后在 DSH 里说一句话就行：**

> 用 orch_deliver 把 X 做成 Y，验收跑 `python D:/checks/v.py D:/work/out`

**⑤ 那一步不用自己从零写 —— 有四种模板：**

```bash
# 产物是个文件（检查存在、非空、行数）
python orch_makecheck.py file --out D:/checks/v.py --target answer.txt \
    --artifact D:/work/out/answer.txt

# 产物是 JSON（检查合法 + 必需键）
python orch_makecheck.py json --out D:/checks/v.py --target out.json --keys "id,name"

# 有测试（最硬的模板：能挡住三种坏产物）
python orch_makecheck.py pytest --out D:/checks/v.py --artifact D:/work/out

# 只查命令退出码（最松，能不用就别用）
python orch_makecheck.py exit0 --out D:/checks/v.py --cmd "python build.py"
```

**它会做三件事：**
1. **生成一个可读、可改的 `.py` 文件**（不是黑盒检查器 —— 你想改随时改）
2. **告诉你这个模板能挡住什么、挡不住什么**（file 挡不住「内容写错」，
   因为只有你知道正确答案）
3. **自动跑一次突变测试**，确认这个尺子真的会失败

```
── 这个模板能挡住什么 ──
  ✓ empty
  ✓ fake
  ✓ truncate —— 只要你的测试写对了
  ✗ 测试本身没覆盖到的行为
  原因：能力上限 = 你测试的质量。

【验证】
  ✓ empty      验收器变红（正确）
  ✓ fake       验收器变红（正确）
  ✓ truncate   验收器变红（正确）
  ✓ 你的尺子够硬
```

★ **第 2 点很关键**：`file` 模板只能挡住「空」，
挡不住「写了个假内容」和「只写了一半」—— 因为它不知道正确答案长什么样。
**与其让你以为它够硬，不如一开始就说清它的边界。**
要更硬的尺子，用 `pytest` 模板（把断言写进测试）。

**装完想确认真的装上了：**

```bash
python orch_live.py        # 四层检查：装没装对 / 代码能不能跑 / 启动有没有错 / 用的是哪个目录
```

看到 `apply() 能跑通` 是 ✓ 就成了。



## 历史对话（每个任务跑完说的话都在）

**每个 agent 任务跑完，完整对话自动存到 `~/.dsh/orch-contexts/<job_id>/`。**

**★ 为什么不放 workdir：** 那里有被测模型在写 —— 它能删能改。

### 面板里

**面板第 6 个页签「上下文」：**

| 能做什么 | 怎么做 |
|---|---|
| **看**它当时说了什么 | 列表 → 点「看」（分页 200 条，工具调用单独一行） |
| **删**掉它 | 点「删除」（二次确认） |
| **带历史继续做**（新任务） | 点「在这基础上继续做」→ 填新目标 + **新的验收命令** |
| **跟它聊两句**（不执行工具） | 查看器下面的聊天框 |

**★「继续做」和「聊天」的区别：**

| | 执行工具 | 用途 |
|---|---|---|
| **继续做** | ✅ 能读能写能跑命令 | 在原有成果上加新功能 |
| **聊两句** | ❌ **完全不执行** | 问它「你当时为什么这样改」 |

### 命令行里

```bash
python orch_contexts.py list                  # 列表
python orch_contexts.py show <job_id>         # 看完整对话
python orch_contexts.py rm <job_id>           # 删
python orch_contexts.py rm --older-than 7d    # 删一批
python orch_contexts.py prune --keep 50       # 只留最近 50 个
python orch_contexts.py export <job_id> out.md  # 导出成可读 markdown
python orch_contexts.py size                  # 占多少（按模型分）
```

### 带历史起新任务（命令行）

```bash
python orch_deliver.py --inherit-from <旧job_id> \
  --task "在刚才基础上再加一个导出功能" \
  --workdir <同上> \
  --verify '["python","<检查脚本>","<workdir>"]'
```

**★ 两条硬规矩：**

1. **旧任务的 `verified_pass` 绝不继承** —— 没给 `--verify` 会直接 `exit 2`
2. **加了一条 system 标记**：「以下是上一个任务的历史，那个任务**已经结束**了。
   不要试图完成它未完成的事，也不要重放它里面的工具调用。」

**★ 裁剪：** 旧历史可能几十万 token，用 `orch_trim.trim_context` 裁到预算内 ——
**成对处理 `tool_call` / `tool_result`**（不会留下孤立的调用或结果），
原始任务描述**永不删**（它自己超限才截断）。

## 上下文压力（v1.0.3）

**每个工位只背自己该背的上下文。**

### ★ 核心原则：一开始就少读，而不是读完再删

这是 v1.0.3 最重要的一条，来自外部评审（GPT-6.1-SOL）：

> **「内容在第一次读取时就少进上下文，而不是完整进入以后再付费判断怎么删。」**

**为什么这条比「裁剪已读内容」强：**

| | 读完再挑（没做） | 一开始就少读（做了） |
|---|---|---|
| 什么时候省 | 已经花完 token 才省 | **一开始就不花** |
| 会不会砍错 | **可能**（判「哪部分有用」不可靠） | **不会**（模型自己知道要哪段） |
| 能不能回退 | 不能（删了就没了） | **能**（再读一段就行） |
| 可测性 | 测不出「砍对没砍对」 | 能测（模型拿不拿得到需要的） |

**SOL 还否掉了一个方案：按模型的 `reasoning` 挑该留哪几行。**

理由（我实测验证过）：

> **「『未在 reasoning 中出现』不能推出『可安全删除』。」**
> **「提到第 10 行，不代表第 20 行的边界条件没用。」**

- `deepseek-chat` 的 reasoning 是**空字符串**（普通模型不给）
- `deepseek-reasoner` 给，但内容是「在推理答案」，不是「要抓原文哪部分」

### 具体怎么做到「一开始就少读」

| 机制 | 作用 |
|---|---|
| **`read_file` 默认只读 400 行** | 不再默认读全文；明确告诉你「未返回第 401-500 行」+ 怎么继续读 |
| **`grep(pattern, path)`** | **先定位再精确读**。返回「文件:行号: 内容」，最多 80 条 |
| **`read_result(result_id, ...)`** | 大结果存了快照，按行范围取回（只读存档，**绝不重跑工具**） |
| **大结果自动存档** | 超 6000 字符 → 上下文里只留 `result_id: r1` 引用块 |

**真实验证（不是估计）：**

> 让模型读一个 **913 行**的文件回答 3 个问题。
> 结果：**`grep` 用了 4 次，`read_file` 只读了 70 行**（第 340-409），答案全对。
>
> 如果不用 `grep` + 默认只读 400 行，模型会整份读 913 行（约 6,100 token × 10 轮 = 61,000）。
> 实际累计输入 **23,502 token**。

### 其余五个位置的优化

| 位置 | 优化 |
|---|---|
| **派活执行（agent 主循环）** | 默认裁到 **110K token**（`--max-ctx-tokens` 可调）。★ 有未完成 `tool_call` 时**拒绝发送**，不裁半个调用 |
| **评审员**（`ARTIFACT_BUDGET`） | 产物超过 200K 字符 → 给「文件清单 + 每文件开头」，不给全文。实测 **560KB → 3.4KB（降 99.4%）** |
| **历史继承** | `--inherit-from` 按「和新任务的重合词」挑片段，默认预算 60000。实测：相关片段留 5/5，无关留 0/5 |
| **`read_file`** | 默认只读 400 行，明确声明「未返回哪几段 + 怎么继续读」 |
| **大工具结果** | 超 6000 字符 → 存快照，上下文里只留 `result_id: r1` 引用块 |
| **插件自己** | 工具描述压了 **77%**（2,215 → 551 字符）；参数描述压了 **72%** |
| **并发写状态** | _file_lock() 保护 egin() / set_state() / inish()。实测：有锁 15 轮 0 丢失，没锁丢 8 轮 |
| **状态写入者** | 每次写都记 _writer（pid + proc_started + prev_pid），task 带 written_by。怀疑被覆盖时调 orch_status.who_wrote() |

**★ 裁剪失败的规则：显式失败，不静默。**

`self_check` 不过 / head 超限 / 有未完成 `tool_call` → **报错并停止**，不发明文未裁的请求。

**怎么看省了多少：**

```bash
python orch_cost.py       # 按角色 / 按模型 / 按天 三张 Token 表
```

**只看 Token，不算钱** —— 走代理和走官方单价能差 100 倍，价格不是客观指标，Token 才是。

**详细说明**（裁什么、怎么判「相关」、SOL 的四条硬要求）→
`~/.dsh/accounts/dsh-orch.md`（这是**按需读**的知识仓库，平时不占上下文）

---

## 面板（点按钮就能执行，v1.0.3）

```bash
python python/orch_panel.py        # → http://127.0.0.1:8765/
```

**⚠ 改了 `panel_page.py` 之后必须用这个重启**（杀所有进程 + 清 `.pyc` + 验证页面长度）：

```bash
python python/restart_panel.py
```

### 六个页签

| 页签 | 干什么 |
|---|---|
| **状态** | 当前有哪些任务、跑到哪一步、结论是什么。**默认页** |
| **模型** | 模型注册表（谁能用、单价、上下文窗口） |
| **岗位** | 分诊 / 执行 / 评审 / 判官各用哪个模型（可以随时换） |
| **用量** | 每天多少 token、按角色/模型分开看（**只看 token 不看钱**） |
| **设置** | 端口、工具开关、各类默认值 |
| **★ 上下文** | **历史记录** —— 每个任务跑完的完整对话都在这里 |

### 上下文页签（历史记录）能做什么

| 能做什么 | 怎么做 |
|---|---|
| **看**它当时说了什么 | 列表 → 点「看」（分页 200 条，工具调用单独一行） |
| **删**掉它 | 点「删除」（二次确认） |
| **带历史继续做**（新任务） | 点「在这基础上继续做」→ 填新目标 + **新的验收命令** |
| **跟它聊两句**（不执行工具） | 查看器下面的聊天框 |
| **搜索** | 编号前几位 / 模型名 / 任务关键词 / 结论都能筛 |

**★ 存哪：** `~/.dsh/orch-contexts/<job_id>/`
**★ 为什么不放 workdir：** 那里有被测模型在写 —— 它能删能改。

**★「继续做」和「聊天」的区别：**

| | 执行工具 | 用途 |
|---|---|---|
| **继续做** | ✅ 能读能写能跑命令 | 在原有成果上加新功能 |
| **聊两句** | ❌ **完全不执行** | 问它「你当时为什么这样改」 |

### 三个按钮

| 按钮 | 干什么 | 经过主模型吗 |
|---|---|---|
| **在这基础上继续做（派 agent）** | 拿旧任务直接派活，agent 自己 `--inherit-from` 读历史 | **❌ 不经过，零损耗** |
| **问主模型（生成可粘贴的话）** | 生成一张 **261 字符**极简任务卡（只给编号，不塞历史） | ✅ 但只几十字 |
| **自检** | 页面内诊断，不依赖 Console | — |

**判据：** 要**执行** → 左边那个；要**判断/决策** → 右边那个。

### 任务卡

极简，就这些：

```
【续做任务】
编号：736d2d5fec44
模型：deepseek-chat
目录：C:\...\work
上次：verified_pass

要求：（你填的）

---
（要看细节：python orch_contexts.py show 736d2d5fec44）
```

**也能存成链接**（`/request/<编号>-<时间戳>`）—— 打开是独立页面，
有「全选并复制」「下载 .md」。内容存在 `~/.dsh/orch-requests/`。

**为什么用链接而不是剪贴板：** Electron 的 `dsh-app://` 不是 secure context，
剪贴板 API 拿不到；但**一个普通链接在哪都能开**。

### 编号（job_id）

**编号就是任务身份证，三种用法：**

1. **面板里点编号** → 复制（底部飘一句「已复制编号 xxx」）
2. **直接跟我说**：「用 `6ddf85e8` 接着做 XXX」
3. **命令行**：`python orch_contexts.py show 6ddf85e8`

**面板里还有搜索框** —— 编号前几位 / 模型名 / 任务关键词 / 结论都能筛。
**右下角有版本角标**，一眼确认是不是新版。

---

## 11 个工具速查

**按你要做的事选**（完整的可复制样例在 `examples/tool-calls.json`）：

```
要一句话的判断/建议/挑错，不碰文件      → orch_dispatch
让它在目录里把活干完，不验证对不对      → orch_agent
让它干完，并且告诉我到底行不行          → orch_deliver   ★ 默认推荐
写代码 + 跑测试 + 另一模型审 + 迭代修    → orch_review
只让模型读代码说对不对，不跑测试        → orch_gate
同一任务给多个模型，比谁做得好          → orch_many
只想知道这活该派给谁                    → orch_route
管模型清单 / 跑探针 / 写评估            → orch_models
检查「这份实现配这份测试」合不合格        → orch_check（快）/ orch_pipeline（全）
看图 / 看视频（真的把像素送进去）        → orch_vision
```

**最容易搞混的两个：**
- `orch_agent` 会读写执行，但**不管对不对**（模型说 done 就停）
- `orch_deliver` 会跑你给的验收命令并给三态结论 —— **要「到底行不行」的答案就用它**

**`orch_agent` 内部的 7 个子工具**（v1.0.3 加了后三个）：

| 子工具 | 干什么 |
|---|---|
| `read_file` | 读文件一段。**默认只读 400 行**，会明确告诉你「未返回哪几行、怎么继续读」 |
| `write_file` | 写文件（覆盖） |
| `list_dir` | 列目录 |
| `run_cmd` | 跑命令（限白名单前缀） |
| `see_image` | 看图 |
| **`grep`** | **按行号定位**，不用读整个文件（v1.0.3 新增） |
| **`read_result`** | **取回被移出上下文的大结果**（v1.0.3 新增） |

> 为什么要 `grep` 和「默认只读 400 行」：**让模型一开始就少读**。
> 实测：一个 913 行的文件，模型用 `grep` 定位后只读了 70 行就答对了。

---


> 每个工具的详细说明见 [docs/tools.md](docs/tools.md)。

## 想确认它没坏（30 秒）

```bash
python orch_doctor.py              # 体检：47 项，全过才算好
python tests/readme_check.py       # 这个 README 和代码有没有说岔
python orch_ui_smoke.py            # 面板的 UI 层（33 项）
node tests/panel_render_test.mjs   # 面板列表渲染（15 项，不需要浏览器）
node --test tests/contract.test.mjs  # 工具契约（10 项）
python tests/e2e_deliver.py        # 端到端交付（10 项）
node scripts/verify-package.mjs    # 打包检查（8 项：文件齐不齐、exports 对不对）
python dev_check.py               # 提交前秒级闸门（1.3 秒，不通过不许提交）
python tests/regression_3bugs_test.py   # 4 个 bug 的回归（7 项）
```

**全套 12 个套件都绿才算好。**

**要求 Python 3.11+**（CI 只在 3.11 / 3.12 上验证过）。
**详细的自检体系**（三层各自验什么）→ [docs/dev.md](docs/dev.md)。

---

---

## 框架税：先量再减（v1.0.4）

**主题：让框架尽量不影响模型的能力。**

用户的原话：
> 「我们给的框架尽量不要影响任何模型的能力。本地跑的同一 AI 和在他官方的工作台里跑的，
> 质量差距要很大。我想的是，如果能尽量减少，就是最好的。」

### 先量（3 个测量工具）

| 工具 | 做什么 |
|---|---|
| **`tests/framework_tax_tasks.py`** | 6 个冻结任务（4 类 + 2 个超限场景），每个都验证过「未修版本必定失败」 |
| **`tests/a0_bare_api.py`** | **A0 组**：裸 API（无工具、无循环、无框架） |
| **`tests/measure_rounds.py`** | 用**任务自带的原文**跑 N 次，报轮数/耗时/token 的**中位数和范围** |
| `tests/measure_meta_tax.py` | 量工具结果里的元信息占比 |

**★ 为什么要 A0 组：** 只测「框架快不快」不够，还要知道「模型自己能不能做」。
如果 A0 也能做，那框架就是纯开销；如果 A0 做不到而 B 做到了，框架才有价值。

### 6 个任务的结果

| 任务 | 文件规模 | A0（裸 API） | B（框架） | 关系 |
|---|---|---|---|---|
| T1 单文件改 | 15 行 | ✅ 0.7s | ✅ 4.8s | A0 快 6.9× |
| T2 跨文件改 | 20 行 | ✅ 0.9s | ✅ 7.7s | A0 快 8.6× |
| T3 修 bug | 19 行 | ✅ 1.2s | ✅ 7.9s | A0 快 6.6× |
| T4 跑测试 | 68 行 | ✅ 1.1s | ✅ 4.2s | A0 快 3.8× |
| T5 大文件 | 1,209 行 | ✅ 15.8s | ✅ 24.0s | A0 快 1.5× |
| **T6 超大文件** | **30,008 行 / 418KB** | ❌ **崩了** | ✅ **10.5s** | **B 唯一能干的** |

**★ T6 的崩溃是**传输错误**（`WinError 206`：prompt 418KB 超了 Windows 命令行限制），
不是「模型做不出来」。A0 改 stdin 后不崩了，但**输出 30,008 行完整文件超 max_tokens** ——
这是「输出完整文件」这个要求本身的结构性限制。**

**结论：小任务上框架是纯开销（A0 快 3.8-8.6 倍，质量相同）；
超限场景下 A0 结构性地做不到（B 能做到）。**

### 再减（每一项都有对照实验）

| 项 | 改前 | 改后 | 验证 |
|---|---|---|---|
| **元信息** | 57 字符（21.6%） | **0 字符** | 4 任务复查 |
| **短内联放行** | T1 8 轮 / 7.4s | **4 轮 / 4.0s** | 各跑 3 次中位数 |
| **藏 4 个内部工具** | 806 token | **625 token** | 实测 |
| **通过率** | 12/12 | **12/12** | **没降** |

**短内联放行的证据链：** 最近 14 次运行里 `run_cmd` 22 次，其中 **`python -c` 15 次（68%）**。
每次被拒就浪费「写文件 + 跑 + 删」两步。现在 ≤200 字符的内联放行，长的仍要求写文件。

**藏了哪 4 个：** `tools.enabled` 11 → 7。
藏着的是 `models` / `route` / `check` / `pipeline` —— 它们是**内部工具**，
主持人很少直接调（`orch_models` / `orch_route` 是 Python 模块 import，不是工具调用）。

---

---

## 工具输出压缩（v1.0.5）

**用户的原话：**
> 「谈工具这个只是一部分。更多的优化还是在其他地方。」

**他说得对。今天量出来的：**

| 项 | 实测 |
|---|---|
| **模型请求时间占比** | **98.3%** |
| 工具执行 + 本地处理 | 合计 0.1 秒 |
| 工具定义（11 个） | 694 token（固定） |

**→ 真正的成本是「每轮都带完整历史」+「轮数」，不是工具定义。**

**工具调用分布（最近 20 次）：`run_cmd` 52 次（35%）、`read_file` 42 次、`write_file` 35 次。**

### 改前（问题在哪）

```python
if len(out) > MAX_CMD_OUT:
    out = out[:MAX_CMD_OUT] + '\n…（已截断）'
```

**→ **只留前 6000 字符。如果失败堆栈在末尾，全丢。****

### 改后：三个函数

| 函数 | 做什么 |
|---|---|
| `_merge_repeat_lines(text, min_repeat=3)` | 连续相同行合并：`OK\nOK\n…×50` → `OK   ×50（连续重复，已合并）` |
| `_is_err_line(line)` | 匹配 `error` / `failed` / `failure` / `traceback` / `assert` / `exception` / `warning` / `denied` / `not found` / `no such file` / 错误 / 失败 / 异常 / 找不到 |
| `_compress_cmd_output(cmd, out, rc, max_chars=2000, head=12, tail=12)` | 先合并重复行；还超 2000 → 留「头 12 行 + 所有失败行（最多 30）+ 尾 12 行」+ 标 `[跳过 N 行]` |

**审计也改了：记 `out_len_raw`（原始）+ `out_len_sent`（发出的），能对账。**

### 实测（`tests/test_cmd_compress.py`）

| 场景 | 原始 | 压缩 | 省 | 关键信息 |
|---|---|---|---|---|
| **pytest 全过**（14 条 PASSED） | 636 | **636** | **0%**（没超阈值，不压） | ✓ |
| **长输出 + 失败堆栈在末尾** | 6,816 | **794** | **88%** | **Traceback / ValueError / FAILED 全保住** ✓ |
| **50 个重复 OK** | 149 | **18** | 88% | 合并 `×50` ✓ |
| **短输出** | 12 | **12** | 0% | 不动 ✓ |
| **合计** | **7,610** | **1,457** | **80.9%** | **✓** |

### 为什么这个改法安全（SOL 的判断）

**它的原话：**
> **「做『可逆的机械压缩』，不要做不可逆的语义删减。」**

**它还纠正了我一个错误想法：**
> **「『全过只留汇总』不是永远安全。」**

**5 种例外：** 某个测试被 skip / 有 warning 但退出码 0 / 测试名本身带信息 / 实际跑的不是预期目录。

**→ 所以压缩只做两件机械事：合并重复行 + 留头尾和失败行。不做「判断哪条重要」。**

### ★ `enum` + `required` 冲突（v1.0.5 修）

**报错：**
```
Auto review of tool "orch_route" failed; its body was not executed;
auto-review: the pending native tool schema is missing or ambiguous
```

**根因：** DSH **不接受一个参数同时有 `required: true` 和 `enum`**（判 `ambiguous`）。

**修法：** 删 `required: true`，把「必填」写进 description。
`enum` 本身已经把范围限死了，`required` 是多余的。

**影响：`route.js`（`task`）· `models.js`（`action`）**

**★ 我一开始误判成「DSH 没重启」。重启后工具被藏了，报错消失 —— 但根因还在。**

---

## 模型外闸门（v1.0.4）

**设计依据（Astra 的判断）：**
> 「当前最紧迫的问题不是工具数量，而是**『已有保护措施没有进入强制路径』**。」
> 「restart_panel.py 存在但经常忘记调用，说明它**只是一个工具，不是流程约束**。」

| 闸门 | 做什么 | 成本 |
|---|---|---|
| **版本新鲜度** | 源码改过但没重启 → HTTP 503 + 明确提示。**只拦 API，页面放行** | 接近 0（只 stat） |
| **pre-commit** | `dev_check.py`：`ast.parse` + `node --check` + TOOLS 注册 + README 契约，**不通过不许提交** | **1.3 秒** |
| **验收器自检** | `orch_deliver --selfcheck`：任务 `verified_pass` 后，验一下「这个 pass 可信吗」 | 一次自检 |

**★ 版本闸门为什么只拦 API：**
拦 GET `/` 会让浏览器拿到 503 JSON 而不是页面 —— 用户报过「面板只剩一个美化按钮」。

**★ 验收器自检为什么放在「任务成功后」：**
它自己会先跑一次基线「原样应该 verified_pass」。任务还没跑时产物是坏的，基线不过，自检直接放弃。

---

## 派活模板（v1.0.4）

**主审（主持人）的原话：**
> 「真正的压力是**把活说清楚**，这跟框架没关系，是外包本身的成本。
> 所以如果只让我改一件事，我不会改 token，会改**『派活时那句任务描述有没有模板』**。」

```bash
python orch_task_template.py
```

```
目标：最后要变成什么？
边界：哪些不能改？（可省略）
验收：看见什么算完成？
```

**★ 三行就够。不做成闸门，不要求填表。**
`orch_deliver` 的 `task` 参数描述也改成了「三行就够：目标 / 边界（可省）/ 验收」。

## 其他工具（按需用）

### ★ `orch_verify_selfcheck.py` —— 检查「你的验收器挡不挡得住坏产物」

**这是整套东西最重要的一个自检**，因为 `verified_pass` 只代表
「**你写的那个命令**退出码 0」。如果你的验收脚本太松
（断言写太浅 / 只测 happy path / 甚至 `sys.exit(0)`），
它会老老实实报 pass，而产物可能是错的。

**插件不防这个，也防不了** —— 只有你能验证你自己的尺子。**但这件事可以机械化：**

```bash
python orch_verify_selfcheck.py --artifact D:/work/answer.txt \
       --verify '["python","D:/checks/v.py","D:/work/answer.txt"]'
```

**它做五步：**
1. 备份你的产物
2. 换成「明确的坏版本」（空 / 错 / 部分 —— 三种各测一轮）
3. 跑你的验收命令
4. **期望它变红**
5. 恢复你的产物

**如果某轮它绿了** → 你的尺子挡不住这种错，**那种情况下 `verified_pass` 不可信**。

**配套：** `tests/mutation.py` 对插件**自己**的测试做同样的事（8 条突变，约 60 秒）。

---

### `orch_history.py` —— 历史对话的导出/对比

```bash
python orch_history.py <编号>              # 导出成可读 markdown
python orch_history.py <编号> --stats      # 只看统计（轮数/工具调用/token）
```

**和 `orch_contexts.py` 的区别：**
- `orch_contexts.py` 管**归档文件**（list / show / rm / prune / export / size）
- `orch_history.py` 偏**阅读和对比**（导出、统计）

---

### `orch_publish.py` —— 发布检查（打 tag 前跑）

```bash
python orch_publish.py --dry-run    # 只看会做什么
python orch_publish.py              # 真跑
```

**检查什么：** 版本号一致 / CHANGELOG 有对应条目 / release notes 存在 /
测试全绿 / 工作区干净。

**★ 它的价值：** 把「发布前该做的事」从记忆变成检查清单。
今天重打 tag 三次，如果有这个就不会漏。

---

### `orch_livecheck.py` —— 实时检查的独立入口

```bash
python orch_livecheck.py                   # 单次
python orch_livecheck.py --json            # 输出 JSON（给脚本用）
python orch_livecheck.py --timeout 60      # 单次检查超时秒数
python orch_livecheck.py --keep 5          # 保留最近几份结果
```

**和 `orch_live.py` 的关系：** `orch_live.py` 是主入口（能装成常驻服务），
`orch_livecheck.py` 是**一次性的检查器**（不想装服务时用）。


## License

MIT

---
