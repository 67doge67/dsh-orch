# 产物「封存」为什么没做（2026-11-29 决策记录）

## SOL 的建议

> **步骤 3：隔离半成品，建立「封存 / 发布」边界**
> · 改 agent 的产物路径和 verifier 的输入来源
> · 产物必须「封存」之后才允许被验收
> · 封存 = 转到一个只读快照目录，verifier 只看快照，不看活动 workdir

## 查了现有实现，发现「一半已经做了」

**已做的（`orch_verify.py`）：**

```
snapshot_verifier()        ← 跑任务前记下验收器的哈希
check_verifier_untampered()← 三处核哈希
verify_with_tamper_check() ← 跑验收前查一次 + 跑完再查一次
```

**这防的是：「被测模型改验收器来伪造 verified_pass」。**
实测过：产物是错的 '41'，但 verify.py 被篡改后系统判了 PASS。

**没做的（SOL 说的封存）：**
「验收期间**产物**被改」。

## 为什么判断「现在不值得做」

**① 收益是边缘的**

封存能防的场景是：**agent 留下后台进程，在验收期间偷改产物。**

但现有流程里：
- `run_attempt()` 用 `subprocess.run()` **阻塞等 agent 退出**
- agent 退出后，它起的**前台**子进程也结束了
- 只有 agent 用 `run_cmd` 起了**后台**进程（`start /B`、`&`、`nohup`）才可能残留

**这是真实可能，但很边缘。** 而 `run_cmd` 本身有审计日志
（`[AUDIT] ... run_cmd_refused`），异常的后台进程会被记下来。

**② 成本是大的**

封存要做这些事：
- 复制整个 workdir 到快照目录（大 workdir 会很慢、很占空间）
- 改 `run_verify` 让它只看快照（但要处理「验收脚本自己在 workdir 里」的情况）
- 处理「快照目录里的路径 vs 原 workdir 路径」的映射（验收脚本里的相对路径会失效）
- 清理快照（否则磁盘会越用越多）

**③ 现在有更紧的事**

这次目标的重点是：状态机 / 异步 / 停止 / 面板。
封存属于「再加固一层」，不是「缺了就不能用」。

**④ 67doge67不在场 → 保守**

目标里写了：「遇到需要决策的岔路，选保守方案（保持现状 / 默认关闭）」。

## 如果以后要做（设计草案）

```python
def seal_artifacts(workdir, tid):
    """把 workdir 封存成只读快照，返回快照路径。"""
    snap = os.path.join(DSH_HOME, 'orch-seals', tid)
    # 1. 复制（排除 .git / node_modules / 已知的大目录）
    shutil.copytree(workdir, snap,
                    ignore=shutil.ignore_patterns('.git', 'node_modules'))
    # 2. 只读（Windows: 去掉写权限 / 或用 ACL）
    for root, dirs, files in os.walk(snap):
        for f in files:
            os.chmod(os.path.join(root, f), 0o444)
    return snap

# 在 run_attempt 之后、verify 之前：
snap = seal_artifacts(workdir, tid)
_ost.set_state(tid, 'sealing', note_text='产物已封存到 %s' % snap)
v1 = verify_with_tamper_check(a.verify, snap, ...)   # ← 只看快照
_ost.set_state(tid, 'verifying')
```

**要一起处理的三个坑：**
1. **验收脚本里的相对路径** —— 它可能写 `open('a.txt')`，
   verifier 的 `cwd` 指向快照目录就没问题；但写绝对路径的会失效
2. **快照清理** —— 保留 N 天 / N 个，否则磁盘越用越多
3. **大 workdir** —— 1GB 的 workdir 复制一次要几十秒，可能反而拖慢

**所以真要做，得先问67doge67：**
- 「验收期间产物被改」这个风险，你遇到过吗？
- 如果没遇到过，那这个功能是「理论上更安全」，代价是「每次验收都慢一截」

## 结论

**不做。** 记录在这里，67doge67哪天说「我遇到过产物被偷改」，再做。

**目前的安全边界（诚实说）：**

| 防住了 | 没防住 |
|---|---|
| 改验收器糊弄（三处核哈希） | **验收期间产物被后台进程改** |
| 半成品被验收（`cancelled`/`parent_gone` 不验收） | 大 workdir 的封存 |
| 验收器在 workdir 里（隔离检查） | |
