# 同名函数审计（第 3 步）：**5 组全部不等价，不需要去重**

> 2026-11-29。
> **SOL 的话：「同名函数里哪些是真重复？先证明等价再合并。
> 同名 ≠ 重复。特别是 `check_verify_isolation`（涉及验收可信度，
> 错误合并最危险）。不等价的移出本轮。」**

---

## 结论

**扫描出 5 组同名函数，逐一对比后：**没有一组是真重复**。**

**所以第 3 步的正确产出是「一份证明它们不重复的记录」，而不是合并。**

---

## 逐组对比

### ① `check_verify_isolation`

| 位置 | 签名 | 干什么 |
|---|---|---|
| `orch_doctor.py:164` | `(quick=False)` | **体检项**：检查「README/代码里有没有把验收器放 workdir」的规范 |
| `python/orch_verify.py:101` | `(verify_spec, workdir)` | **运行时**：判断这次任务的验收命令能不能被被测模型篡改 |

**→ 完全不同的东西。一个是静态体检，一个是运行时安全检查。**

**★ 这组正是 SOL 警告的「错误合并最危险」的那组 —— 幸好查了。**

### ② `check_python`（**最离谱的一对**）

| 位置 | 签名 | 干什么 |
|---|---|---|
| `orch_setup.py:74` | `()` | 检查 **Python 版本够不够**（MIN_PYTHON / SOFT_PYTHON） |
| `orch_doctor.py:659` | `(quick=False)` | **编译全部 .py 文件**（用 `py_compile` 查语法） |

**→ 一个查版本，一个查语法。名字撞了而已。**

### ③ `find_node`

| 位置 | 搜索顺序 |
|---|---|
| `orch_live.py:102` | ① PATH 里的 `node` / `node.exe`（**并跑 `--version` 验证能执行**）<br>② `~/.dsh/dsh-runtimes/*/dependencies/node/bin/node.exe`（**glob 通配**） |
| `orch_livecheck.py:81` | ① 环境变量 `DSH_NODE` / `NODE`<br>② `shutil.which('node')`<br>③ 写死的 `dsh-primary-runtime` 路径（**只 exists，不验证能跑**） |

**→ 三个差异：**
1. **`orch_livecheck` 支持环境变量，`orch_live` 不支持**
2. **`orch_live` 用 glob 通配 runtimes，`orch_livecheck` 只认 `dsh-primary-runtime`**
3. **`orch_live` 会跑 `--version` 验证，`orch_livecheck` 只查文件存在**

**→ 如果合并，一定会丢掉其中一个的行为。**

### ④ `_providers_with_key`

| 位置 | 签名 |
|---|---|
| `orch_setup.py:401` | `(dsh)` —— 传一个 DSH 对象进去 |
| `python/orch_judge.py:100` | `()` —— 无参，自己找配置 |

**→ 签名不同，数据来源不同。**

### ⑤ `load_key`

| 位置 | 签名 |
|---|---|
| `python/llm_chat_default.py:146` | `(provider, explicit=None)` —— explicit 可显式给 key |
| `python/orch_vision.py:146` | `(provider, key_env)` —— 按「环境变量名」取 |

**→ 一个是「直接给 key」，一个是「给环境变量名」。调用方式完全不同。**

---

## ★ 这一段的教训：**「同名」是重构工具最容易骗人的信号**

**扫描器会告诉你「这 5 个名字出现了两次」—— 听起来像 5 处重复。**

**但真相是：**

| 表面 | 实际 |
|---|---|
| 名字相同 | **职责不同** |
| 「可以合并」 | **合并必然改变行为** |

**判据（SOL 给的）：合并前必须对比六项 —— 输入、返回值、异常、环境依赖、副作用、调用方预期。**

**这次只对比了前两项（输入、返回值），就已经全部不同了。**

---

## 所以第 3 步的产出

**不是代码改动，是这份记录。**

**价值在于：**
1. **以后有人（包括我自己）看到「同名函数」想合并时，这里有证据说「别动」**
2. **`check_verify_isolation` 那一组如果被误合并，会直接影响三态判定的可信度**

---

## 如果以后真要减少重复，正确做法

**不是「合并同名函数」，而是：**

1. **先抽公共逻辑**（比如「找 node」的**基础部分**：PATH + runtime 目录），
   再让两个 `find_node` 各自加自己的**额外策略**（环境变量 / glob / 版本验证）
2. **抽的时候保持各自的搜索顺序不变** —— 顺序本身就是行为的一部分

**这比「合并成一个函数」安全，但工作量也大。当前不值得做。**
