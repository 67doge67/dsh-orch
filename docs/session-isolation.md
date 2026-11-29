# 面板按会话隔离 —— 现状与限制（2026-11-29）

## 用户的要求

> 「每一个对话点进去那个编排的面板，他是完全独立的。
>   因为这样更能知道你这个活是在跟谁派的？」
>
> 「那么面板能做到随着对话窗口而自动切换吗？
>   就是他每次重新打开的时候，它会自动刷新一遍。」

**拆成两条：**

| # | 要求 | 状态 |
|---|---|---|
| **1** | **每个对话只看自己派的活** | ✅ **达成**（手动选择） |
| **2** | **每次重新打开自动刷新/切换** | ❌ **做不到**（技术限制，见下） |

---

## 已做的（4 个 commit）

| commit | 内容 |
|---|---|
| `8c1acdb` | 阶段 1：任务记下 `session_id`（含一个意外发现，见下） |
| `c37cb4d` | 阶段 2a：`/api/status?session=xxx` 按会话过滤 |
| `bbede0f` | 阶段 2b：`/ping` 的 `unseen_done` 按会话算 |
| `a482f5d` + `506d948` | 阶段 2c：面板顶部会话选择器（+ 修 token 引用 bug） |
| `a2d7b76` | 记住上次选择 + 文案说清「这是手动筛选」 |

### 数据怎么来的

```
工具 handler: async execute(args, exec)
              → exec.agent?.session?.id
              → 传给 python 的 --session-id
              → orch_status.begin() 写进任务记录
```

**环境变量 `DSH_SESSION_ID` 也一路传到底**（实测：插件进程 → 子进程 → 验收命令，三层都有）。

### 面板怎么用

- **带 `?session=xxx`** → 只返回该会话的任务
- **不带** → 原样返回全部（**完全兼容旧行为**）
- **页面顶部**有一个下拉：列出所有会话 + 各自的任数量
- **选过之后会记住**（`localStorage`，key `dsh.orch.session.v1`）
- **URL 里有 `?session=` 时优先用它** —— 所以以后 FAB 能拿到 id 就直接接上，不用改后端

---

## ★ 意外发现的一个既有缺陷

**`orch_chain.py` 原来完全不写状态**（`grep orch_status python/orch_chain.py` → 0 处）。

**而 `deliver.js` 的默认路径（`mode != 'async'`）就走 chain。**

**→ 意味着：默认（sync）派的任务，面板上根本看不到。**

**已补上 `begin()` / `finish()`，三态语义只做名字映射不改语义：**

```
verified_pass → pass
verified_fail → fail
unverified    → unverified（原样）
```

---

## ★★ 做不到的：自动跟随对话切换

### 为什么

**FAB（DSH 客户端插件）拿不到当前会话 id。**

已查证：

| 查了什么 | 结果 |
|---|---|
| `dsh-memento` 的 `client/client.js`（57KB） | `grep -i session` → **4 处，全是 UI 文案**，没有 API |
| `client.js` 的加载方式 | `window.__ModuleLoader__.load({id, factory})`，`factory(require)` **只能 `require('react')`** |
| `app.asar`（203MB）想读 web 路由 | **header 解析失败**（按 8 字节 header size + JSON 读，读出来的不是 JSON） |

### SOL 的判断

> 「单靠面板请求或共享端口没有救：服务端收到的都是浏览器向
>  `127.0.0.1:8765` 发来的普通 HTTP 请求；端口本身不包含『当前 DSH 对话』的身份。
>  `Referer`、浏览器标签状态等也不应当作可靠身份来源。」

**它还指出一个半可行的方向，但也不可靠：**

> 「由拿到 `exec` 的工具执行时写入一个『最近会话』状态。
>  但后一种只能表示『最近执行过工具的会话』，不能保证等于用户当前正在看的对话；
>  用户切换对话后，若没有新的工具调用，状态会过期。」

**→ 所以没用。**

### SOL 建议的验证方法（还没做）

**不用改代码、不用重启 —— 用 DevTools Console：**

```js
// 在对话 A 跑一次，切到对话 B 再跑一次，比较
({href: location.href, pathname: location.pathname,
  search: location.search, hash: location.hash})
```

```js
Object.keys(window).filter(k => /dsh|session|conversation|chat/i.test(k))
Object.keys(localStorage)
Object.keys(sessionStorage)
```

**如果 URL 或 `window` 里有个值随对话变化、而且像 session id → 自动切换就能做。**

**注意：Console 的执行上下文必须是 DSH 主页面，不是面板 iframe。**

---

## ★ 为什么不假装「已完成」

**SOL 说得对：**

> 「用户切到另一个 DSH 对话后打开抽屉，
>  如果仍显示上一个对话的任务，就没有满足原诉求。
>  手动选择能解决『任务可见』，但不能称为『每个对话自动独立』。
>  个人项目里可先交付手动版，但要把它标成明确的**功能退化**，
>  而不是认为需求已完全满足。」

**所以：**

- **提示文案写的是「（手动筛选，不随对话切换）」，不是「只看这个会话」**
- **文档标题写的是「现状与限制」，不是「已实现」**

**如果以后找到自动的办法，改一处就行：FAB 打开抽屉时在 iframe URL 上加 `?session=xxx`。后端和页面都已经支持。**

---

## 还有一个待办

**改 `lib/tools/deliver.js` 后需要**重启 DSH** 才生效。**

**重启后派一个活儿，`~/.dsh/orch-status.json` 里应该出现真实的 `session_id`，下拉里也能看到会话分组。**

**在此之前，31 条老记录都归在「(未记会话)」里。**

---

## 怎么验证现在能用了

```bash
# 1. 重启 DSH（让 lib/tools/deliver.js 的改动生效）
# 2. 在某个对话里派一个活儿（用 orch_deliver，不要用 orch_dispatch —— 后者不写状态）
# 3. 查状态文件
python -c "import json,io,os; d=json.load(io.open(os.path.expanduser('~/.dsh/orch-status.json'),encoding='utf-8')); print([(t.get('session_id'),t.get('status')) for t in (d.get('finished_recent') or [])[:3]])"
# 4. 打开面板，顶部下拉里应该能看到那个会话
```
