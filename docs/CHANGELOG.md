# 变更记录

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
