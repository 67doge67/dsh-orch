# CI 在 Ubuntu 上挂「judge 回归集」—— 未查明（2026-11-29）

## 现象

```
windows-latest · node 20/22 · py 3.11/3.12   →  success（4 个全过）
ubuntu-latest  · node 20/22 · py 3.11/3.12   →  failure（4 个全挂）
```

**失败步骤：** `judge 回归集`

```bash
python python/orch_regression.py --set tests/judge-regression.json
```

**结果：** `exit code 1`（本地 Windows 是 `10 / 10 通过`）

---

## 已排除的可能（每条都实测过）

| # | 假设 | 排除方法 | 结果 |
|---|---|---|---|
| 1 | **缺 API key** | 清掉所有 `*API_KEY` / provider 相关环境变量，本地重跑 | **仍 10/10 通过** → 不是 key |
| 2 | **文件遍历顺序不同** | 读 `orch_signals.fingerprint()`，它对 `files` 做了 `sorted()` | 已排序 → 不是顺序 |
| 3 | **CRLF 换行符** | 按字节读 `tests/judge-regression.json` | `b'\r\n' not in raw` → 是 LF only |
| 4 | **硬编码 Windows 路径** | grep `orch_regression.py` / `orch_signals.py` 的 `[A-Z]:\\` / `os.sep` / `.exe` | **0 处** |
| 5 | **`expect` 里有指纹，跨平台必然不同** | 读 `judge-regression.json` 的 `expect` 字段集合 | 只有 `task_class` / `rule_coverage` / `has_test_cmd` / `should_split` / `verify_kind` / `_why`，**没有指纹** |
| 6 | **`verify_kind` 跨平台不同** | 读 `check_case()`（L72） | 它**只检查** `task_class` / `rule_coverage` / `has_test_cmd`，`verify_kind` **根本没被比** |

---

## 还没查的（因为没有手段）

**CI 日志抓不到：**

```
GET /repos/.../actions/jobs/<id>/logs  →  HTTP 403
  "Server failed to authenticate the request"
```

**原因：GitHub 的 log 端点会 302 到 Azure，重定向后**不能带 Authorization 头**。
我没写「先拿 Location、再不带 auth 抓」那套。**

### 两条可行的路（给未来的自己）

**路 1：临时 workflow，把输出打到 annotation**

```yaml
- name: 调试 judge 回归集
  if: failure()
  shell: bash
  run: |
    python python/orch_regression.py --set tests/judge-regression.json --verbose --json 2>&1 | tail -60
    # GitHub 会把最后几行放进失败摘要
```

**`--verbose --json` 能打印每条 case 的实际值，直接看出哪条不对。**

**路 2：WSL 跑一次**

```bash
wsl bash -lc "cd /mnt/c/Users/10069/Documents/deepseek-harness/default-workspace/packages/dsh-orch && python3 python/orch_regression.py --set tests/judge-regression.json --verbose"
```

**两条都不需要重启 DSH。**

---

## 为什么加 ubuntu-latest 这件事本身是对的

**加之前：** CI 只有 Windows，**4 个 job 全绿**（其实是「插件自检」挂，但那是我自己造的双锁打架，修了就绿了）。

**加之后：** 立刻暴露一个**只在 Linux 出现**的问题。

**→ 这正是外部评审说的「跨平台是纸面承诺」在起作用。**

**★ 但也要说清：这个失败**不影响 Windows 用户**（本项目目前只有 Windows 用户）。**
**它是「承诺不实」的证据，不是「当下坏掉」的证据。**

---

## 判断它要紧不要紧

| 问 | 答 |
|---|---|
| **影响现在用吗** | ❌ 不影响（Windows 全过） |
| **影响 README 的「跨平台」说法吗** | ✅ 影响（说了支持 Linux，实际 CI 红） |
| **要不要现在修** | ⚠️ 不急着修，但**不该假装它绿** |

**处理方式（选一个）：**
1. **留着红，写进文档**（诚实，但 CI 一直是红的看着难受）
2. **临时把 ubuntu 从 matrix 拿掉，等修好再加**（诚实，但退回「纸面承诺」）
3. **查清再修**（最好，但要 Linux 环境）

**我倾向 1 —— 留着红，因为「红着」比「假绿」好。**
