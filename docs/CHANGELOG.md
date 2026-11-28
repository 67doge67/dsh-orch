# 变更记录

## v1.0.1 —— 2026-11-29：任务生命周期可靠化 + 逐任务异步

> 从 `v1.0.0` 到这一版，一共 12 个 commit。
> 主线是一条：**让「派出去的活」这件事变得可观测、可停止、可异步、可追溯。**
>
> 每一处都是府主实际用出来的问题或明确要求，没有一条是「我觉得应该有」。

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

**★ 一条硬约定（府主定的）：它**不会自己消失**，直到你点进去看。**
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

**判据分两层**（第二层是府主追问才发现要加的）：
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

**现象**（府主报的）：跑完的任务会**反复冒出来**，像是又从没结束过。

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
| 6 | 「不会自己消失」只查了「谁改状态」，没查「谁删数据」 | 府主追问后补的 |

---

## 2026-11-28 凌晨：从「能跑但脆弱」推到「陌生人装上能用」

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
