# orch_status.py 的已知缺陷修复计划

> 来源：2026-11-30 深度思考试验中由 AI 找出的两处问题，均已人工验证。
> 本文件是执行计划，不代替代码。

---

## 缺陷 1：`sys` 未在模块顶层导入（会导致任务永久卡在 running）

### 事实

```
L39-46 的 import 区：
  import contextlib / os / time / uuid / io / json / os / uuid
  ★ 没有 sys

L731  sys.stderr.write(...)      ← 用了 sys

全文 import sys：
  L481  import sys as _s_t0     （局部）
  L778  import sys as _s        （局部）
  L904  import sys              （只在 __main__ 里）
```

### 触发条件

`finish()` / `_finish_locked()` 收到 `_STATUS_TO_STATE` 映射表之外的 status。

### 后果

```
NameError 抛出
→ 任务既没被 pop，状态也没写入
→ 一直卡在 tasks 里，面板永远显示运行中
→ 而且这段在 _file_lock() 里，异常会直接抛给调用方
```

### 修复

**方案 A（最小）：** 顶层 import 区加一行 `import sys`
**方案 B（顺带清理）：** 加顶层 import，并把 L481 / L778 的局部 import 删掉

**建议先用 A**（改动最小，风险最低），B 可以以后再说。

### 验收判据

```python
# 构造一个非法 status 调 finish()，必须是「打警告 + 正常返回」，不是抛 NameError
import orch_status
orch_status.finish(tid='xxx', status='不存在的状态')
# 期望：stderr 出现警告，函数正常返回（或返回 False），不抛异常
```

---

## 缺陷 2：三个函数没有 `_file_lock()`（并发竞态）

### 事实

| 函数 | 行号 | 有锁吗 |
|---|---|---|
| `note()` | L573-581 | ❌ |
| `set_progress()` | L584-599 | ❌ |
| `mark_cancel_requested()` | L857-864 | ❌ |

而用了锁的：L359 / L392 / L514 / L641 / L680（begin / finish / set_state 等）

**★ L669 有注释：**
```
「原来这个函数没有 _file_lock —— 而 begin() 和 set_state() 都有。」
「修法就一行：把整个函数体包进 _file_lock()。」
```
**→ 说明以前修过一次同类漏洞，但漏了这三个。**

### 后果

三个函数都是 `_read() → 改 → _write()` 模式。
多进程并发时，旧快照会覆盖新写入：
```
· 进度和 token 丢失
· 可能把刚被 finish() 移出 tasks 的任务写回去 → 幽灵任务（面板显示运行中但实际已完成）
```

### 修复

每个函数体包进 `with _file_lock():`，函数体缩进一级。
另外 `mark_cancel_requested()` 末尾的 `_write(d)` 改成 `return _write(d)`（保持返回值语义一致）。

### 验收判据

```
① 静态：grep 这三个函数，确认都在 with _file_lock(): 里
② 动态：起两个进程同时调 note()，检查最终 notes 条数 = 预期的总和（不丢）
```

---

## 执行顺序

```
① 先修缺陷 1（最小改动，一行）
   → 跑验收测试
   → 提交

② 再修缺陷 2（三个函数，各加一行 + 缩进）
   → 跑静态检查
   → 跑并发测试
   → 提交
```

**★ 分开两次提交，因为它们是两个独立的问题，回滚时能单独撤。**

---

## 安全边界

- 改之前备份到 `D:\VerityCompat\tmp\`
- 每次改完跑一遍现有测试（`python dev_check.py` 或仓库里的等价入口）
- 不改任何其他逻辑
- 不动 `_STATUS_TO_STATE` 映射表的内容（那是业务规则，不是 bug）
