# dsh-orch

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
| **常见问题 / 它**不**能干什么** | [docs/faq.md](docs/faq.md) |
| **我要改代码** | [docs/dev.md](docs/dev.md) |
| **这东西可靠吗、谁做的、踩过哪些坑** | [docs/history.md](docs/history.md) |

**还有几份「决策记录」（为什么某件事**没**做）：**

- [docs/scheduling-evidence.md](docs/scheduling-evidence.md) —— 调度投递实测（4.8 分钟排队那条）
- [docs/watchdog-analysis.md](docs/watchdog-analysis.md) —— 为什么不需要独立 watchdog
- [docs/seal-decision.md](docs/seal-decision.md) —— 为什么没做「产物封存」
- [docs/lessons.md](docs/lessons.md) —— 踩过的坑（持续记）
- [docs/CHANGELOG.md](docs/CHANGELOG.md) —— 改动历史
- [docs/tools-enabled-spec.md](docs/tools-enabled-spec.md) —— `tools.enabled` 的规格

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

---


> 每个工具的详细说明见 [docs/tools.md](docs/tools.md)。

## 想确认它没坏（30 秒）

```bash
python orch_doctor.py          # 体检：47 项，全过才算好
python tests/readme_check.py   # 这个 README 和代码有没有说岔
python orch_ui_smoke.py        # 面板的 UI 层（21 项）
```

**要求 Python 3.11+**（CI 只在 3.11 / 3.12 上验证过）。
**详细的自检体系**（三层各自验什么）→ [docs/dev.md](docs/dev.md)。


## License

MIT

---
