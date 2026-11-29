# 43 个入口的审计结论（2026-11-29）

## 一句话结论

> **43 个可运行入口是 43 个不同职责。没有重复，没有死代码，不该合并。**

**→ 第三方评审「22 个 CLI 合并到 3-4 个」的**前提就不成立**（实际 43 个，而且不是一个类别）。**

**→ Astra 的反驳成立：「43 个可运行脚本不等于 43 个面向用户或模型的 CLI。」**

---

## 数据（可复现）

**扫描脚本：`D:\VerityCompat\tmp\audit_refs_v2.py`**

```
扫了 135 个文件（.py / .js / .mjs / .yml / .md / .json）
总入口: 43
零引用: 0 个
```

**每个入口都有引用者（`import` / `from X import` / `'X.py'` 字符串 / CI 配置 / 文档）。**

**最多的：**
- `python/orch_config.py`（471 行）→ **51 处 / 22 个文件**
- `python/orch_agent.py`（2,159 行）→ **49 处 / 30 个文件**
- `orch_setup.py`（996 行）→ **48 处 / 20 个文件**

**最少的：**
- `orch_task_template.py`（59 行）→ **3 处 / 3 个文件**（README + CHANGELOG + release notes）

---

## ★ 我在这轮判断中错了 4 次（全部同一个原因）

| # | 我的判断 | 错在哪 |
|---|---|---|
| 1 | `orch_live.py` 和 `orch_livecheck.py` 重复 | **只看名字**。实际：一个验「工具能注册吗」（import+apply），一个真起隔离 DSH 验「装完能不能用」 |
| 2 | `orch_history.py` 和 `orch_cost.py` 重复 | **只看名字**。实际：一个统计「做了什么事」，一个统计「花了多少 token」（3,864 条记录） |
| 3 | 12 个内部子模块的 `__main__` 是冗余 | **没看内容**。实际：243 行诊断能力（`orch_status` 59 行自测、`orch_trim` 72 行） |
| 4 | `usage_track.py` 是死代码 | **搜索规则太窄**。我搜 `import usage_track`，实际写法是 `from usage_track import` |

**共同点：拿**不完整的机械证据**下了**确定结论**。**

---

## ★ 正确的做法（这次用的，以后照这个）

### 自检搜索规则，再出结论

**在跑全量审计前，先做两个对照：**

```python
# 阳性对照：已知被用的东西，必须能搜到
pos = find_refs('usage_track')
assert any('orch_env' in f for f in pos_files)   # orch_env.py 确实 from usage_track import

# 阴性对照：不存在的名字，必须搜不到
neg = find_refs('zzz_not_exist_xyz')
assert len(neg) == 0
```

**这次两个对照都过了，才敢输出「0 个零引用」这个结论。**

### 引用搜索要覆盖 5 种写法

```python
pats = [
    r'^\s*import\s+X\b',
    r'^\s*from\s+X\s+import\b',          # ← 第 4 次误判就是漏了这个
    r'^\s*import\s+X\s+as\b',
    r"import_module\(\s*['\"]X['\"]",
    r'X\.py',                              # subprocess / 配置清单 / 文档
]
```

**只搜 `import X` 会漏掉 `from X import` —— 而 Python 里后者更常见。**

### 判断「用途」要读它自己的描述

**每个文件至少取三样（按优先级）：**

1. **模块 docstring**（第一句）
2. **`argparse.ArgumentParser(description=...)`**
3. **`main()` 的 docstring**

**→ 这些是**它自己说的**，不是我看名字猜的。**

**43 个读完，没有任何两个描述相同。**

---

## 那「结构层」的问题在哪？

**不在入口数。在这四个文件：**

| 文件 | 行数 | 占 `python/`（19,858 行）的比例 |
|---|---|---|
| `python/orch_agent.py` | **2,159** | 10.9% |
| `python/orch_panel.py` | **1,909** | 9.6% |
| `python/orch_deliver.py` | **1,665** | 8.4% |
| `orch_doctor.py` | **1,644** | 8.3% |
| **合计** | **7,377** | **37.1%** |

**→ 这 4 个才是「厚内核」。入口数是被它们撑出来的表象。**

---

## Astra 给的四个判据（真正该用的）

| # | 判据 | 现在能测吗 |
|---|---|---|
| ① | **首次成功率与耗时**（干净环境 → 第一条交付） | ⚠️ 没测过 |
| ② | **关键工作流可靠性**（按三态统计） | ✅ 有 `e2e_three_states.py`（6/6） |
| ③ | **变更负担**（加 provider / 改验收规则 / 修重试 bug，各动几个文件） | ⚠️ **没测过 ← 这是最该做的** |
| ④ | **复杂度与独立性**（实际调用者、共享依赖） | ✅ 这轮做完了 |

**→ 「变更负担」是最能回答「结构是否在变坏」的指标，也是最该做的一件事。**

---

## 怎么复现这次的审计

```bash
python D:\VerityCompat\tmp\audit_refs_v2.py
```

**它会先跑自检（阳性/阴性对照），过了才输出 43 个入口的引用统计。**

**★ 如果它自检不过，说明搜索规则又坏了 —— 这时**不要相信它的结论**。**
