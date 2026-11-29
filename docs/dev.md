<!-- 这个文件从 README.md 拆出来的（2026-11-29），原文保留，只是换了个位置。 -->

> 返回 [README](../README.md)

# 开发

```bash
node --test tests/contract.test.mjs tests/examples.test.mjs   # 18 个测试
node scripts/verify-package.mjs                                # 发布包检查
python -m compileall -q python                                 # Python 语法
```

**测试会抓什么**（每个都验证过「故意改坏会变红」）：
```
工具数量变了 / 名称集合变了
required 标记变了 / enum 少了值
样例里的参数名不在 schema 里
样例的某个调用块缺必填参数
参数值类型和 schema 不一致
default 里写死了模型名
样例里出现真实 API key 或私有路径
```


# 代码结构（2026-11-28 整理过，不是一坨了）

### JS 侧（`lib/`，插件壳）

```
lib/
  index.js          ~337 行   只做注册调度（原 1545 行）
  config.js         ~140 行  配置 / 路径解析 / 环境检查
  process.js        ~170 行  子进程执行 + 退出码收尾
  validate.js       ~100 行  参数校验（数值范围 / 文件存在 / argparse 劫持）
  model.js          ~345 行  调 llm_chat.py / 拆 provider:model
  tools/
    deliver.js      ~210 行  orch_deliver
    models.js       ~130 行  orch_models
    many.js         ~120 行  orch_many
    agent.js        ~110 行  orch_agent
    dispatch.js     ~110 行  orch_dispatch
    check.js        ~115 行  orch_check / orch_pipeline
    review.js        ~126 行  orch_review
    vision.js        ~80 行  orch_vision
    gate.js          ~80 行  orch_gate
    route.js         ~70 行  orch_route
```

**为什么拆**：`index.js` 从 1545 行拆成了上面的 15 个文件（现在 251 行）—— 之前改一个工具要在里面翻 1000 行。
拆的方法是「只搬代码不改行为」，每拆一块都跑 `--live` 对比工具列表
（`orch_livecheck.py` 真起一次 DSH，看它认不认这个插件）。

### Python 侧（`python/`）

```
python/
  orch_env.py      ~330 行  所有脚本共享的底层（见下）
  orch_verify.py   ~860 行  验收器的一切（隔离/快照/防篡改/三态）
  orch_deliver.py  ~1274 行  派活 + 升级 + 主流程（原 1715 行）
  orch_agent.py   ~1395 行  agent 循环（1170 行时 exec_tool 拆成 5 个函数）
  orch_judge.py   ~1010 行  主持模型判断 + 沉淀库 + 四指标
  orch_chain.py    ~815 行  事件链（repo → route → agent → check → retry → review）
  orch_panel.py    ~1114 行  本地面板的后端逻辑
  panel_page.py    ~1385 行  面板的整页 HTML（拆出去的）
  其余            各 300-740 行（models / probe / vision / gate / config / ...）
```

**`orch_env.py` 提供什么**（2026-11-28 从 8+3 个文件里抽出来的）：

```python
PY / LLM_CHAT / UsageTracker   常量（解释器 / llm_chat.py / 用量追踪）
cxx_dirs()                     找编译器目录（返回列表，不会是 None）
build_env(need_path=True)      造子进程环境（统一清代理、设 UTF-8）
needs_shell(cmd)               命令要不要走 shell
to_argv(cmd)                   拆 argv（拆不开返回 None）
run_command(...)               统一执行入口（审计用可选回调）
resolve_module_file(mod, cwd)  模块名/路径 → 真实文件路径
```

**抽它的理由**：`_env()` 原来在 8 个文件里各写一遍、有 4 种写法，
其中一种（`orch_deliver.py`）有个真 bug：
`CXX_BIN + os.pathsep` 在没装编译器的机器上会 `TypeError` 崩。
抽成一处之后，改一处就全改，而且那个 bug 消失了。

---


# 插件装得上吗（三层验证，每层验下一层）

> ⚠ 这一节讲的是「**插件能不能被 DSH 加载**」；
> 自检体系本身（契约 / 代码 / 用户三层）在[后面那一节](#自检体系三层各自验不同的东西)。
> 两个「三层」定义不同，别混。

### 第一层：真起一次 DSH（跨进程边界）

```bash
python orch_livecheck.py
```

造一个**临时 DSH_HOME**（不复用本机），装这个插件，跑
`dsh --profile X --dump-config`，看输出里有没有 `- id: dsh-orch`。

```
PASS     配置组合成功，没报错
FAIL     插件没被 DSH 接受 / 配置里有错误
UNKNOWN  找不到 node / 找不到 DSH / 超时（不算通过）
```

**为什么用 `--dump-config`**：输出是 DSH 自己生成的，不是我们代码里的常量。
这和「正则扫自己的源码数工具名」是两回事 —— 后者读的是「我以为 DSH 会加载什么」。

### 第二层：体检（47 项）

```bash
python orch_doctor.py           # 47 项，约 12 秒
python orch_doctor.py --quick   # 44 项，5 项报「没验」而非通过
```

其中 **5 项是真跑测试**（不是看文件存在）：

```
[OK] 三态 exit code（8/8）      tests/tristate.py
[OK] 沉淀库读写（23/23）         tests/judge_store.py
[OK] chain 汇总逻辑（22/22）     tests/chain_judge.py
[OK] 验收器隔离（13/13）         tests/verify_isolation.py
[OK] README 和实际一致（7/7）    tests/readme_check.py
```

`--quick` 模式下这 4 项写的是「**没验**」，不是「通过」。

### 第三层：突变测试（验证第二层的测试真的有判别力）

```bash
python tests/mutation.py        # 8 条突变，约 60 秒
```

对每条突变：改一行代码 → 跑对应测试 → **期望它变红** → 恢复。

```
捕获   测试抓到了（有判别力）
盲区   ★ 测试没抓到 —— 这个错如果真被引入，测试不会红
失效   突变配置过期（代码变了，old 文本找不到）
```

**当前状态：捕获 7 / 盲区 1。**

那条盲区是已知的：`orch_deliver.py` 里有两个 `return 3`
（preflight 早退 L1437 / 主流程末尾 L1709），
覆盖 L1709 的现实场景是「验收器超时」，而那个超时硬编码 300 秒，
跑一次要 5 分钟 —— 不适合放进回归测试。
`tests/tristate.py` 的文件头把这件事写清楚了，
`tests/mutation.py` 每次跑都会再提醒一次。

**★ 这一层是最有价值的**：做 `tests/verify_isolation.py` 第一版时，
11 个用例全部通过；但把 `if in_lex or in_real` 改成 `and`
（**真正的安全漏洞**）之后，**11/11 仍然全过**。
补了 junction 用例才抓到。
如果没有突变测试这一步，会以为覆盖全了。

---


# 改代码时该跑什么

```
改了 lib/*.js            → --live + 测试 18 + 体检
改了 python/orch_*.py    → 体检 44 + 实测 orch_chain
改了核心判定逻辑          → 上面全部 + tests/mutation.py
改了验收相关的            → 特别跑 tests/tristate.py + tests/verify_isolation.py
```

```bash
node --test tests/contract.test.mjs tests/examples.test.mjs
node scripts/verify-package.mjs
python orch_doctor.py
python orch_live.py
python tests/e2e_deliver.py
python python/orch_regression.py
```


# 自检体系（三层，各自验不同的东西）

| 层 | 工具 | 验什么 | 数量 |
|---|---|---|---|
| **契约层** | `npm test` | 工具 schema、参数、`output.render` | 18 个 |
| **代码层** | `orch_doctor.py` | 文件在不在、数字漂没漂、import 齐不齐、插件能不能真注册 | **47 项** |
| **用户层** | `orch_ui_smoke.py` | **三种 origin 下的读写 + 页签结构 + 调用名交叉检查** | **20 项** |

### 为什么需要「用户层」（`orch_ui_smoke.py`）

2026-11-28 一天之内，单靠「点几下按钮」挖出 6 个 bug ——
**46 项体检 + 18 个测试 + CI 全程绿，一个都没抓到**：

| bug | 为什么静态检查放过它 |
|---|---|
| 没人启动面板 | 只有「装上去看」才发现 |
| CORS 拒绝（GET） | 代码里 `host == 127.0.0.1` 写得没错，错的是**假设** |
| FAB 徽标 fetch 要 token 的端点 | 同上 |
| `oslots.set_slot` 不存在 | 没有测试调用那条路径 |
| 防 CSRF 检查不认 `dsh-app://app` | 和 CORS 是同一个假设的第二个入口 |
| 页签按钮插错位置（界面坏了 API 全对） | 不读 HTML 结构就发现不了 |

**共同点：不是「代码写错了」，是「对环境的假设错了」。**

★ 最典型的一条：**DSH 桌面版（Electron）的 origin 是 `dsh-app://app`**，
不是 `http://127.0.0.1:xxxx`。而所有检查都只验证了后者。

`orch_ui_smoke.py` 做的就是把这个假设**变成可执行的检查**：

```bash
python orch_ui_smoke.py        # 人读
python orch_ui_smoke.py --json # 机器读（CI 和体检用这个）
```

它**不开真浏览器**（不需要 Playwright）—— 一个带正确 `Origin` 头的 HTTP 请求就够。

**仍然只能靠人做的两件事：** ① 装上去看面板起没起 ② 点每个按钮看渲染对不对。

---

# 发版节奏（2026-11-29 定）

## 原则：**不频繁发版**

**67doge67的判断**：「1.0.0 到 1.0.1 之间是过了好久才发布的。」

**所以：修一个 bug 就发一版 = 错。**
**main 上随时可以有「比最新 tag 新的」commit —— 那是正常的。**

## 什么时候发版

**满足**任意一条**才发：**

| 条件 | 例子 |
|---|---|
| **攒了 5 个以上有意义的修复** | 修 JS 语法错、修状态不同步、修自检污染… |
| **有意改变外部行为的新功能** | 加了 `mode:"async"`、加了橙色小点点 |
| **有用户会踩到的破坏性变化** | 配置项改名、CLI 参数变了 |
| **67doge67明确说要发** | —— |

**不满足就别发。** 一个 typo 修复、一次文档补正，不值得一版。

## 发版做什么（四步，都要）

```
① package.json 的 version 改掉
② docs/CHANGELOG.md 开头加一段（按「新功能 / 可靠性 / 文档 / 面板 / 测试 / 踩的坑」分类）
③ git tag -a vX.Y.Z -F <说明文件>
④ git push origin main && git push origin vX.Y.Z
```

**⚠ tag 一旦在 GitHub 上发了 Release，就**不要**再 force 移动它。**
（还没发 Release 时可以移 —— 2026-11-29 就移过两次，因为用户在调整说明。）

## 版本号怎么定

- **X.Y.Z 的 Z**：修 bug、改文档 → **不单独发**
- **Y**：加功能（向后兼容）→ 值得发
- **X**：破坏性变化 → 必须发，且写清迁移

## 当前状态（2026-11-29）

```
已发布：v1.0.1（01128d9）
main  ：比 tag 新 —— 攒着
```

**下次发的条件**：再攒几个修复，或者有67doge67关切的改动。
