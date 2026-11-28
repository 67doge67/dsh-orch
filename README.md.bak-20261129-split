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


## 它解决什么问题

```
你 → 派活给模型 → 模型说「做完了」
                  ↓
             真的做完了吗？
```

大多数编排工具只做到「派出去了」。这个多一层：**跑你指定的验收命令，用退出码判定**。

三种结果，不含糊：

| 结果 | 含义 | 该怎么办 |
|---|---|---|
| `verified_pass` | 验收命令退出码 0 | 可以交付（但验收漏测就会漏判） |
| `verified_fail` | 验收跑完了，退出码非 0 | 看失败输出修；配了 fallback 会换模型重试一次 |
| `unverified` | **验收器本身跑不了**（路径错/超时/被改/没配） | 不是通过也不是失败 —— 换模型没用，去修验收器 |

### ⚠ 这套东西全部的价值，压在一个前提上：**你的验收脚本是对的**

`verified_pass` 只代表「**你写的那个命令**退出码 0」。

**如果验收脚本本身写错了**——断言太松、只测 happy path、或者干脆 `sys.exit(0)`——
它会老老实实报 `verified_pass`，而产物可能是错的。

**它不防这个。** 它防的是「验收器被模型改掉」「验收器跑不起来」「模型偷懒没动」，
**不防「你把尺子刻错了」**。

所以怎么用才对：
- **验收脚本要能失败** —— 写完之后，先把产物故意改坏一次，确认它真的会红
- **验收脚本放 workdir 外面** —— 插件会检查这一点（隔离判定 16 个用例），但那只是第一道门
- **别把 `verified_pass` 当成「逻辑正确」** —— 它只等于「你定的那条线过了」

（这一条是外部评审点出来的，原话：
 「整套价值压在『用户自己写的验收脚本』上。验收器写成 exit 0，它照样报 verified_pass。」）

### 退出码语义（一个已知的不对称，没改）

```
orch_deliver / orch_chain / orch_agent ...  0 = 跑完了，非 0 = 真出错
orch_route                                   0 = 有推荐，1 = 没有推荐（不是错误）
```

`orch_route` 是个例外：它返回 1 表示「按你现在的配置，没有合适的推荐」——
那是**一个正常答案**，不是失败。

**插件内部靠 `finishProcess` 的 `okCodes` 处理这个差异**（route 那条配了 `okCodes: [0, 1]`）。

**⚠ 为什么没统一成「无推荐也退 0」：**
那会破坏已经用 `orch_route` 的脚本（它们按退出码判断有没有推荐）。
改语义的风险大于收益。

**⚠ 所以：写新工具时别忘了加 `okCodes`。**
如果新工具用了非 0 的「正常」退出码却没配 `okCodes`，
调用方会看到「退出码 N: （输出）」被当成错误抛出来。

### `maxAttempts` 到底是干什么的（一个容易误会的点）

`orch_deliver` 的 `maxAttempts` **不是**「换 N 个模型重试」。

```
maxAttempts = 1  →  只跑一次，失败就失败
maxAttempts = 2  →  默认。第一次失败后，如果配了 fallbackModel，换它再跑一次
maxAttempts = 5  →  最多 5 轮
                    · 配了 fallbackModel → 第 2 轮起都用 fallback 那个模型
                    · 没配 fallbackModel → 同一个模型重跑 4 次
                      （这通常没用 —— 同一个模型同一个提示词，大概率还是错）
```

**所以：**
- 想「换模型再试」→ 必须配 `fallbackModel`，否则 `maxAttempts > 2` 只是重复劳动
- 想「让模型改同一个文件」→ 用 `orch_review`（它有 `--rounds`，而且会**传上一版代码 + 反馈**）
- 超时也会跟着放大：`maxSeconds × maxAttempts + 300s × maxAttempts`

### `orch_review` 的两种迭代模式（`--self`，默认关闭）

`orch_review` 是「A 写 → 审 → A 改」的循环。**「审」有两种做法：**

| | 默认（关） | `--self`（开） |
|---|---|---|
| **谁判断** | **另一个模型 B** | **测试命令（机器）** |
| **A 看到什么** | `[high] L3 → 少了边界检查 → 应该 if not x: return` | `FAILED test_empty: IndexError: list index out of range` |
| **信息性质** | **另一个模型的判断**（可能对也可能偏） | **机器判定的事实**（没什么可争的） |
| **成本** | 每轮多一次模型调用 | 省掉那次调用，但**可能多跑几轮** |

```bash
# 默认：叫评审员
python python/review_loop.py --task "..." --a mfopenai:gpt-6.1-sol --b mfclaude:claude-opus-5-5

# 自我迭代：只把测试输出交给 A 自己判断
python python/review_loop.py --task "..." --a mfopenai:gpt-6.1-sol --self
```

**在面板里也能开**（「自我迭代」开关，写进 `orch-config.json` 的 `defaults.reviewSelf`）。

**⚠ 默认关闭，需要时才开。三个风险：**
1. **测试输出模糊时它会改错地方**（`FAILED test_edge_case` —— 它不知道是 `[]` 还是 `None`）
2. **没有第二视角，错了会一直错**（越改越偏）
3. 省一次调用，但轮数可能翻倍

**什么时候值得开：** 验收输出**具体到能直接定位**（断言 diff、异常堆栈、行号）的时候。
**什么时候别开：** 输出是「测试没过」这种笼统描述的时候 —— 那时第二双眼睛更重要。

### 那怎么验你自己的尺子？`orch_verify_selfcheck.py`

**不用靠自觉。有一种机械办法：对**你的验收命令**做突变测试。**

（和 `tests/mutation.py` 对这个仓库自己做的是同一招 ——
 改坏代码、跑测试、期望它变红。这里改成：改坏**产物**、跑**你的**验收、期望它变红。）

```bash
python orch_verify_selfcheck.py \
    --verify '["python","D:/checks/v.py","D:/work/out"]' \
    --artifact D:/work/out/answer.txt
```

它做三件事（每件单独测，跑之前备份、跑之后**一定**恢复）：

| 坏产物 | 尺子该拒绝什么 |
|---|---|
| **空**（空文件 / 空目录） | 「什么都没有」 |
| **假内容**（能跑但什么都不做） | 「假的实现」 |
| **删一半**（去掉后半部分） | 「不完整」 |

**如果某一轮它绿了 → 你的尺子挡不住这种错，那在这种情况下 `verified_pass` 不可信。**

```
✓ empty      验收器变红（正确）
★ fake       ★ 验收器仍然绿 —— 你的尺子挡不住这种错
```

★ **这一条也是外部评审提的，原话：**
 「它有个 `tests/mutation.py`：改一行代码 → 跑自己的测试 → 期望变红。
  它**对自己用了这招**，却只把『对验收器做同样的突变』写成了一句口头建议给用户。
  ……把严格程度交给用户是对的，但只交出去、不给你量尺子的方法，
  等于把责任也一起交出去了。」


---

## 依赖（装之前必须有）

| 依赖 | 说明 | 缺了会怎样 |
|---|---|---|
| **DSH 0.2.x** | 宿主 | 插件挂不上 |
| **Node ≥ 20** | 跑测试和 package 检查 | `npm test` 失败 |
| **Python 3.11+** | 所有后端脚本（CI 在 3.11 / 3.12 上验证） | 工具全部调不通 |
| **LLM 适配器** | **插件自带一个**（`python/llm_chat_default.py`，只 OpenAI 兼容）；你也可以放自己的 `~/.dsh/tools/llm_chat.py` 覆盖它 | 没配 key / base 时调不了模型 |
| **PyYAML** | `orch_models` / `orch_panel` 读写凭据和配置 | 加模型失败 |

**关于 `llm_chat.py`（这条要说清，之前写错了）**

它**不是 DSH 自带的**。在 DSH 的 `app.asar` 里搜 `llm_chat`，0 次出现 ——
它是 `~/.dsh/tools/` 下的一个用户自建脚本。你的机器上有，别人不一定有。

**它做什么**：一个统一的「调模型」命令行入口，读 `~/.dsh/.credentials.yaml` 的 key，
按 provider 发 HTTP 请求。本插件的 8 个脚本（agent / deliver / gate / models /
probe / review / many / route）都通过它调模型。

**它该长什么样**（最小接口，你自己实现也行）：

```bash
python llm_chat.py --provider deepseek --model deepseek-chat \
       --ask "你好" --max-tokens 100
# 输出：模型的回复文本
```

需要的参数：`--provider` `--model` `--ask` `--base`（可选）`--max-tokens` `--system`（可选）

**插件自带一个适配器（`python/llm_chat_default.py`），只支持 OpenAI 兼容接口。**
它不预设任何厂商地址 —— `--base` 要你显式给（`--base` 参数或 `DSH_LLM_BASE`
环境变量）。理由和「模型强弱不预设」一样：厂商地址会变，写死的表半年就成负债。

**要支持别的协议**，就在 `~/.dsh/tools/llm_chat.py` 放一个你自己的 ——
它的优先级高于自带的那个。

**还要配一件事：`providerAliases`（不然只写模型名会不知道怎么送）**

只写模型名（`gpt-6.1-sol`）而不写 `provider:` 前缀时，插件要能判出它属于哪家。
这个映射**不预设**（provider 名各机器不同，尤其中转站）—— 你在
`~/.dsh/orch-config.json` 里填一次：

**三条路，认领一条抄进 `~/.dsh/orch-config.json`：**

```jsonc
// 路 A：直连官方（openai / anthropic 官方 API）
{ "providerAliases": { "gpt": "openai", "claude": "anthropic" } }

// 路 B：走中转站（provider 名是你中转站自己的命名）
{ "providerAliases": { "gpt": "mfopenai", "claude": "mfclaude", "default": "mfopenai" } }

// 路 C：只有一个 provider，全都走它
{ "providerAliases": { "default": "你的provider名" } }
```

★ **为什么不像别的工具那样内置一个「gpt → openai」的默认值**：
走中转站的人（`gpt` 实际该送 `mfopenai`）会撞上「模型不存在」，
而那个报错看不出是 provider 猜错了。
**宁可让你认领一条路，也不猜一个对你可能是错的默认。**

| 键 | 什么时候用 |
|---|---|
| `gpt` | 模型名以 `gpt` 开头（也用于 `opus` / `fable` 之外的兜底判断） |
| `claude` | 以 `claude` / `opus` / `fable` 开头 |
| `default` | 完全不认识的模型名 |

**没配会怎样**：不硬塞一个假 provider（那会报 `ERR 未知 provider`），
而是**直接告诉你「不知道它该用哪个 provider」+ 怎么配**。

（`deepseek` / `glm` / `gemini` / `qwen` 这几个前缀是自带的、不用配。）

**本插件不碰你的 API key** —— key 由适配器自己从
`~/.dsh/.credentials.yaml` 读。

**替代方案**：`orch_vision.py` 是唯一不依赖它的脚本 —— 它自己实现了 PROVIDERS 表 +
HTTP 调用（`urllib.request`），所以看图/看视频不需要 `llm_chat.py`。
如果你需要，这条自主路径也可以扩展到文本模型（TODO）。

**关于 Python 版本**：要求 3.11+，因为 CI 只在 3.11 / 3.12 上验证过。
语法上 3.9 / 3.10 大概也能跑（代码只用到 `list[str]` 泛型注解这种 3.9 特性），
但**没验证过的事我们不承诺**。`orch_setup.py` 在 3.9/3.10 上会提醒但你仍然可以继续。

检查一下：

```bash
python -c "import yaml; print('PyYAML ok')"
python ~/.dsh/tools/llm_chat.py --providers    # 列出可用的 provider
```

---

### 如果 `llm_chat.py` 不存在：这里有一份可复制的骨架

Round 7 的评估（让模型假扮第一个用户）说了句很实在的话：

> **「`llm_chat.py` 要么打包，要么给个一键生成的脚本（现在要用户自己实现，这是最大的劝退点）」**

`orch_setup.py --install` 会检查它在不在。不在的话，你可以用下面这份骨架自己造一个
（30 行，只依赖标准库 + PyYAML，**不打包进插件是因为它要读你的 key**）：

```python
# ~/.dsh/tools/llm_chat.py
# 最小实现：读 ~/.dsh/.credentials.yaml 的 key，发一次 chat/completions，打印回复。
# 只支持 OpenAI 兼容接口（deepseek / glm / qwen / kimi / doubao / openai 都走这个形状）。
import argparse, json, os, sys, urllib.request

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--provider', required=True)   # deepseek / glm / qwen / ...
    ap.add_argument('--model', required=True)
    ap.add_argument('--ask', required=True)
    ap.add_argument('--system', default='')
    ap.add_argument('--max-tokens', type=int, default=2000)
    ap.add_argument('--base', default='')          # 覆盖默认 base_url
    a = ap.parse_args()

    # 各家的 base_url（按需补）
    BASES = {
        'deepseek': 'https://api.deepseek.com/v1',
        'glm': 'https://open.bigmodel.cn/api/paas/v4',
        'qwen': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'kimi': 'https://api.moonshot.cn/v1',
        'doubao': 'https://ark.cn-beijing.volces.com/api/v3',
    }
    base = a.base or BASES.get(a.provider)
    if not base:
        sys.exit('不认识的 provider: %s（用 --base 指定）' % a.provider)

    # 读 key：优先环境变量，其次 ~/.dsh/.credentials.yaml 的 refs
    key = os.environ.get(a.provider.upper() + '_API_KEY')
    if not key:
        import yaml
        cred = os.path.join(os.path.expanduser('~'), '.dsh', '.credentials.yaml')
        refs = (yaml.safe_load(open(cred, encoding='utf-8')) or {}).get('refs') or {}
        key = refs.get(a.provider.upper() + '_API_KEY')
        if isinstance(key, dict):          # 有些 refs 值是 {value: ...}
            key = key.get('value') or key.get('secret')
    if not key:
        sys.exit('没有 %s_API_KEY（环境变量或 ~/.dsh/.credentials.yaml 的 refs）'
                 % a.provider.upper())

    msgs = ([{'role': 'system', 'content': a.system}] if a.system else []) + [
        {'role': 'user', 'content': a.ask}]
    body = json.dumps({'model': a.model, 'messages': msgs,
                       'max_tokens': a.max_tokens}).encode()
    req = urllib.request.Request(
        base.rstrip('/') + '/chat/completions', data=body,
        headers={'Content-Type': 'application/json',
                 'Authorization': 'Bearer ' + key})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        sys.exit('HTTP %d: %s' % (e.code, e.read().decode('utf-8', 'replace')[:500]))
    print(d['choices'][0]['message']['content'])

if __name__ == '__main__':
    main()
```

**造好之后验一下：**

```bash
python ~/.dsh/tools/llm_chat.py --provider deepseek --model deepseek-chat --ask "说一句话"
```

**能打印出一句话，就说明插件能用了。**

---


## 安装

**一条命令：**

```bash
cd <插件目录>
python orch_setup.py --install
```

它做的事只有一件：在 DSH profile 的 `node_modules` 下建一个指向本插件的链接
（Windows 用 junction，Linux/macOS 用软链）。**不碰凭据、不改配置、不动任何已有文件。**

### 先看看会怎么装（默认只检查不改动）

```bash
python orch_setup.py
```

输出长这样：

```
══════════════════════════════════════════════════════════════════
 dsh-orch 环境检测
══════════════════════════════════════════════════════════════════
  插件目录: /path/to/dsh-orch

─ 1. 运行环境 ────────────────────────────────────────────────
  [OK]   Python 3.13.0
  [OK]   PyYAML 可用
  [OK]   python/ 目录完整  22 个脚本

─ 2. DSH ────────────────────────────────────────────────────
  [OK]   DSH 目录  ~/.dsh
  [OK]   llm_chat.py 在  ~/.dsh/tools/llm_chat.py
  [OK]   发现 1 个 profile  default

─ 3. 安装状态 ────────────────────────────────────────────────
  [!!]   还没装
         → 跑：python orch_setup.py --install

─ 4. 配置 ────────────────────────────────────────────────────
  [!!]   配置文件还没生成
         → 第一次调用 orch 工具时会自动生成
```

**它会告诉你是谁的问题、怎么修**，不用你猜。

### 装完

### 装完先验一下（别急着重启）

```bash
python orch_live.py
```

它验三层：

```
① 安装链路
   · node_modules 里有 junction
   · dsh.profile.bundles 里有登记
   （只做 junction 不写 bundles = 插件不加载，工具一个都不出现）

② 模块真能加载
   · 真的 import 插件、跑 apply()
   · 断言 11 个工具都注册、每个都有合法 output
   （output 缺失会让 DSH throw，前面注册的一起回滚 → 全灭）

③ 启动日志
   · boot.log 里没有 dsh-orch 的错误
```

**全过再去重启 DSH。** 没全过它会告诉你是哪一层、怎么修。

**为什么这步不是「多一层保险」，而是必须做的：**

三套静态自检（契约测试 / 体检 / 端到端）全绿、但装进 DSH 后**一个工具都没有**的情况真的发生过。
原因是三个工具漏了 `output` 字段 —— DSH 强制要求它，缺了会 throw，
而前面注册的一起回滚，cordis 把异常吞掉，用户在界面上看到的就是「什么都没有」。

静态检查看不出这个（它们用假 ctx 调 register，不检查 output）。
`orch_live.py` 第 ② 层真的跑 apply()，能抓到。

---

重启 DSH，然后问它：

> 列出你能用的 orch 工具

应该看到 11 个（dispatch / review / check / pipeline / agent /
many / models / gate / route / deliver / vision）。

### 卸载

```bash
python orch_setup.py --uninstall
```

只删它建的那个链接，配置文件（`~/.dsh/orch-config.json`）保留着。

### 装到别的 profile

```bash
python orch_setup.py --install --profile web
```

### 为什么不是「改 profile 的 yml」

DSH 会扫描 `node_modules` 里带 `dsh.bundle.patch` 的包，自动加载它的 patch。
所以**不需要**手动往 `cordis.patch.yml` 加行 —— 加了反而可能重复。

### 手动装（脚本跑不了时）

```powershell
# Windows
$nm = "$env:USERPROFILE\.dsh\profiles\desktop\node_modules"
New-Item -ItemType Directory -Force -Path $nm | Out-Null
cmd /c mklink /J "$nm\dsh-orch" "<插件目录绝对路径>"
```

```bash
# Linux / macOS
mkdir -p ~/.dsh/profiles/desktop/node_modules
ln -s /path/to/dsh-orch ~/.dsh/profiles/desktop/node_modules/dsh-orch
```

## 配置

配置文件在 `~/.dsh/orch-config.json`。**第一次运行时会自动生成一份**，可以直接改。

### 每个槽位对模型能力的要求不同（2026-11-28 实测）

**不是随便塞个模型就能用。** 同一个提示词，强弱模型的输出质量差很多：

| 槽位 | 干什么 | 对模型的要求 | 实测证据 |
|---|---|---|---|
| **`judge`**（判断者） | 判「这活能不能直接派出去」 | **必须用能判断的模型**（deepseek-chat / qwen-max 级别） | 「把那个文件改成新版本」：<br>deepseek-chat → 不放行（没说是哪个文件）✓<br>glm-4-flash → 放行（判错了）✗ |
| **`gatekeeper`**（评审员） | 判「这个产物对不对」 | 同上 | — |
| **`executor`**（执行者） | 真干活（写文件、跑命令） | 按活的性质选（代码强/中文强/便宜快） | — |
| **`vision`** / **`video`** | 看图/看视频 | 必须有多模态能力 | — |

**为什么 judge 不能配弱模型（4 个场景 × 3 个模型的实测）：**

```
deepseek-chat   4/4 正确
qwen-max        4/4 正确
glm-4-flash     1/4 正确
```

**glm-4-flash 的错误模式是固定的：不判「缺信息」，一律放行。**
（「弄好看点」它答「放行：任务描述模糊，但不是缺关键信息」）

**规范能帮弱模型做到「不失格」（格式对、不吐空代码块），
但提升不了它的「判断力」** —— 这是两件事，别混。

**一个保守的选择：**
```
judge / gatekeeper  → 别用 flash / turbo / 8b 这一档
executor           → 随便，按活选
```

### 槽位默认是空的（要你填）

**装好之后槽位里一个模型都没有。** 这是故意的：

```
作者机器上的模型名（gpt-6.1-sol / claude-opus-5-5 之类）是私有别名，
在你的环境里不存在。填一个错的名字，比留空更糟 ——
你会看到「模型不存在」，然后花时间怀疑是插件坏了。
```

**一条命令填好**（按你有的 API key 自动选）：

```bash
python orch_setup.py --fill
```

它会：
```
① 检查 ~/.dsh/.credentials.yaml 里哪些 provider 有 key
② 按「通用模型名」填进去（deepseek / glm / qwen / kimi / doubao / gemini）
③ 评审员用强一点的（如 deepseek-reasoner），执行者用便宜的
④ 能看图的才填 vision / video，不能就留空并说明
⑤ 已经有值的槽位不动（不覆盖你的选择）
```

**输出长这样：**
```
检测到 2 个 provider 有 key：deepseek, glm

填好了：
  executor     → deepseek:deepseek-chat
  scout        → deepseek:deepseek-chat
  triage       → deepseek:deepseek-chat
  gatekeeper   → deepseek:deepseek-reasoner

没动的：vision / video（没有能看图的模型，留空）
```

**手动填也行**：改 `~/.dsh/orch-config.json`，或者用面板「岗位」页。

**没填会怎样**：调工具时报「槽位是空的，请配置」——
不会报「模型不存在」那种让你猜的错。

### 槽位：自由定义、可替换、可交换

**槽位不是固定六个。名字随便起，值可以是模型，也可以引用另一个槽位。**

```json
{
  "slots": {
    "executor":  { "model": "deepseek:deepseek-chat" },
    "gatekeeper": { "model": "your-model", "fallback": "your-strong-model" },

    "reviewer":  { "model": "@gatekeeper" },        // 引用：借用评审员那个人
    "coder":     { "model": "your-model" },   // 全新槽位，随便起名
    "backup":    { "model": "@@none" }              // 明确空位（不是没配，是不想用）
  }
}
```

**三种值：**

| 写法 | 含义 | 用在哪 |
|---|---|---|
| `"provider:model"` | 直接指定模型 | 最常用 |
| `"@other_slot"` | 用另一个槽位的人 | **交换/兼任**：让 executor 借用 gatekeeper |
| `"@@none"` | 明确空位 | 临时停用一个岗位 |

**防循环**：`@a → @b → @a` 会被拦住并报错：
```
循环引用：gatekeeper → executor → gatekeeper
```

**加一个新槽位，面板立刻能看到**：
```bash
python -c "import sys; sys.path.insert(0,'<插件>/python');   import orch_config as cfg;   cfg.set_slot('coder', model='your-model', label='专门写代码的')"
```
面板「岗位」页会显示 `coder  your-model`。

**看全部槽位**（含 `@` 解析后的真实模型）：
```bash
python python/orch_slots.py
```

```
gatekeeper     your-model
triage         deepseek:deepseek-chat
executor       deepseek:deepseek-chat
vision         ollama:qwen3-vl:8b
video          ollama:qwen3-vl:8b
coder          your-model
reviewer       @gatekeeper  →  实际用 your-model
```

**代码里怎么用**：
```python
import orch_config as cfg
cfg.slot('executor')        # 解析后的人（自动跟 @引用）
cfg.slots()                 # 全部槽位（含 resolved）
cfg.slot_names()            # 名字列表
cfg.set_slot(name, model=...)   # 改（新槽位也行）
cfg.remove_slot(name)
```

**`orch_slots.py` 现在是兼容层** —— 所有函数都转发给 `orch_config`，
所以老脚本（`orch_slots.get_model('gatekeeper')`）还能跑，但数据只有一份。

### 槽位（换人不用改代码）

```json
{
  "slots": {
    "gatekeeper": { "model": "your-model", "fallback": "your-strong-model" },
    "triage":     { "model": "deepseek:deepseek-chat" },
    "executor":   { "model": "deepseek:deepseek-chat" },
    "scout":      { "model": "deepseek:deepseek-chat" }
  }
}
```

| 槽位 | 谁坐这 | 什么时候用 |
|---|---|---|
| `executor` | 默认干活的人 | `orch_dispatch` / `orch_deliver` 没指定 model 时 |
| `gatekeeper` | 评审员 | `orch_gate` 检查产物的那个人 |
| `triage` | 分诊 | 先判断「值不值得占用专家一次」 |
| `scout` | 侦察兵 | 查资料、摸底 |

**用模型的原则（省钱的默认值）：**
```
简单/日常 → deepseek（便宜、快、国内直连）
普通外部 → fable / sol
真难题   → astra / opus
```

### 路径（能自动探测，通常不用改）

```json
{
  "paths": {
    "orchestrator": null,          // null = 自动用包里的 python/
    "python": null,                // null = 用正在跑的那个解释器
    "gatekeeper_prompt": "GATEKEEPER-PROMPT.md"
  }
}
```

**解析顺序**：环境变量 → 配置文件 → 包内 `python/` → 旁边 `orchestrator/` → 报清晰错误。

也可以直接用环境变量覆盖：`DSH_ORCH_DIR` / `DSH_ORCH_PYTHON`。

---

## 一次成功交付（照着抄）

### ① 先写一个验收脚本，放在工作目录**外面**

```python
# D:/checks/verify_calc.py
import importlib.util
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location('calc', Path(sys.argv[1]) / 'calc.py')
calc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(calc)

for a, b in [(2, 3), (-2, 3), (0, 0), (-7, -8), (10**30, 1)]:
    assert calc.add(a, b) == a + b, (a, b)
```

**为什么放外面**：验收器默认必须在工作目录外。放里面会被拒绝（防止模型改验收器糊弄过去）。

### ② 派活

```json
{
  "task": "在工作目录创建 calc.py，提供 add(a, b)，对整数返回精确的和；支持负数、零和大整数，不打印、不读输入。",
  "model": "provider:model",
  "workdir": "D:/work/calc-task",
  "verify": "[\"python\",\"D:/checks/verify_calc.py\",\"D:/work/calc-task\"]"
}
```

**注意 `verify` 的值是「JSON 数组序列化成的字符串」**，不是直接传数组。

**不想跟 shell 的引号打架？** 写到文件再传：

```bash
python python/orch_deliver.py \
  --task-file task.md \
  --workdir D:/work/calc-task \
  --model provider:model \
  --verify-file verify.json
```

### ③ 读结果

```
最终：✓ verified_pass
用时 88s   token in=12400 out=890
模型改了这些文件：+ calc.py
```

---

## orch_deliver 的安全边界

> 这一节原来写在工具描述里，每次调用都要花 ~560 token。
> 移到这儿是因为它重要但不常变 —— **用 `orch_deliver` 之前值得读一遍**。

### 它防什么

```
✓ 模型失误、偷懒、把没做完的说成做完了
✓ 改验收器糊弄过去（验收器默认必须在 workdir 外，跑前/验收前/跑后三次核哈希）
✓ 在真项目里跑（默认拦住）
```

### 命令是怎么跑的（三类的具体说明，2026-11-28 补）

**不说「我们跑任意命令」——说清是哪三类、各自的风险和缓解。**

| 类 | 什么时候 | shell | 风险 | 缓解 |
|---|---|---|---|---|
| **① 拆得开** | `python script.py`、`node x.mjs` | **False**（argv 数组直接执行） | 低 | 白名单比第一个词 |
| **② 拆不开** | 引号不配对、有 `\` 转义 | **True**（交给 shell） | 中 | 白名单 + 审计记完整命令 |
| **③ 有元字符** | `\|`、`>`、`&&`、`;` | **True**（必须 shell） | 中高 | 白名单 + 审计记完整命令 + `check_inline_code` 拦 `-c` |

**具体来说：**

```
✅ 白名单会拦：不在 allow 列表里的第一个词（默认 python,g++,gcc,node）
✅ check_inline_code 会拦：python -c / node -e / perl -e 这类内联代码
✅ 审计会记：所有走 shell 的命令（kind=run_cmd_uses_shell）
❌ 白名单不拦：python 后面的参数（python evil.py 是放行的）
❌ 审计不漏：只记「命令文本」，不记它实际做了什么
```

**关键边界（这条要看清）：**

> **`python evil.py` 是放行的。** 白名单只比第一个词，`check_inline_code` 只管 `-c`。
> **所以「限制命令」这件事从根本上做不到** —— 模型可以在 workdir 里写任意脚本再运行。
>
> 这三道（白名单 / 内联拦截 / 审计）真正的作用是：
> **让命令可审查、减少顺手乱来，不是安全边界。**

**那为什么还要 shell=True？**
因为第 ②③ 类命令用 `shell=False` 根本跑不了（拆不开 / 元字符）。
所以不是「我们选择了 shell」，是「这几类命令只能走 shell」。
**每一处 `shell=True` 旁边都有注释说明这一点**（`# noqa: shell-true reason=...`）。

### 它不防什么

```
✗ 蓄意对抗
✗ 模型在 workdir 里写任意脚本再跑（白名单拦不住这个）
✗ shell 注入（第 ②③ 类命令的内容由 shell 解释）
```

**原因**：模型和编排器是**同一用户、同一权限、在宿主机上执行**。
它能改文件、删记录、杀掉自己的子进程。任何「本机自证」都挡不住。

**这一点试过三种做法都被证明无效**：审计换路径、改 stdout、换 JSON+磁盘副本 ——
每次都被指出「只是把伪造入口挪了个位置」。**不再尝试用本机手段阻止。**

### `verified_pass` 到底证明了什么

**证明**：你指定的那条验收命令，在 agent 主进程退出后、用调度器指定的验收器，
在工作目录上跑，退出码是 0。

**不证明**：
```
· 产物内容一定对（验收漏测就会漏判）
· 只改了记录里那些文件（截断、后台进程、TOCTOU 都会让记录和实际脱节）
· 环境没被破坏
· 这段代码安全
```

### 能保证的 / 不能保证的

**能保证：**
```
· 改验收脚本伪造通过 → 挡住（三次核哈希）
· 记录这些动作：跑了的命令、被拒绝的命令、超时、写到 workdir 外的路径
  （⚠ run_cmd 内部再派生的进程做的事不在记录范围内）
· 在真项目里跑 → 默认拦住
```

**不能保证 —— 请不要这样用：**
```
· 不能保证「它作弊你会知道」
  JSON 和磁盘副本都在模型的权限范围内，两份都能被改；
  「两份一致」只说明两份同权限的文件当时内容相同，不说明没被改过
· 不能保证「验收结果不可伪造」
  模型能改验收器依赖的任何东西（conftest / pytest.ini / 依赖包都不在保护范围内）、
  能留后门、能干扰被测文件
· 不能保证「agent 崩了是真崩」
  主动制造崩溃来抹痕迹是可能的，从记录上区分不了
· 不是安全沙箱：run_cmd 在宿主机执行，能读凭据、删文件、联网。
  结束的只是 agent 主进程，模型启动的后台进程可能仍在运行
· 动态路径（open(x) / 拼接 / 环境变量展开）写到外面 —— 静态抽取抓不到
· 内联代码拦截只减少手滑，模型写个 evil.py 再执行照样跑
```

### 记录可能不完整 —— 看这几个字段

```
integrity: complete     两份都有且一致
          inconsistent  不一致
          json_only / disk_only / both_missing

只有 complete 时 events_trusted 才是 true。
acceptance_reliability=partial 表示文件快照被截断，
「除了这些没改别的」这个结论不可信。
warnings 是 [{code, msg}] 结构，可以直接用 code 分支。
```

### 要真隔离，只有一条路

**让模型跑在另一个用户或另一台机器上**（需要管理员权限或第二台机器）。

本机同权限下做不到。换路径、加哈希、换通道都不解决。


---

## 一条总原则：派出去的活，和这次对话共同存亡

**这是这个插件的根本用法，比任何参数都重要：**

> **派一个活出去，就要盯着它走完整个流程 —— 派活 → 干活 → 验收 → 结论回来 ——
> 这次对话才算完。**
> 主对话和它派出去的那个任务是**共同存亡**的。

### 为什么这条是硬要求

**① 工具本身是阻塞的 —— 这是刻意的设计**

```
orch_deliver（工具）  →  await runProcess(...)      ← 等它真的跑完
orch_deliver.py       →  subprocess.run(...)         ← 等 agent
orch_verify.py        →  p.communicate(timeout=...)  ← 等验收命令
```

每一层都是「等结果」，不是「发出去就不管」。
**它保证了：工具返回时，你拿到的一定是三态结论**，而不是「正在跑，你自己去看」。

**② 半路的产物是有毒的**

如果主对话在任务还在跑的时候结束：

- workdir 里是**半成品**（写了一半的文件、跑了一半的脚本）
- 验收器会把半成品当产物去验 → 报一个看起来像「活没干好」的 `verified_fail`
- **那是误导** —— 真相是「它还没干完」，不是「它干砸了」

**③ 主对话结束了，任务还在烧钱**

实测过（2026-11-29）：用后台方式起任务，然后停掉对话：

```
DSH 主进程  → 已退出
orch_deliver → 还活着
orch_agent   → 还活着（继续调模型，继续烧 token）
```

现在有三层保护（DSH 死 / deliver 死 / 点停止，agent 都会在几秒内自己停），
但**那是兜底，不是设计意图** —— 设计意图是「你盯着它」。

### 具体怎么做

**做：**

- 用 `orch_deliver` / `orch_agent` 工具（它们是阻塞的，天然满足）
- 等它返回 `verified_pass` / `verified_fail` / `unverified` 再往下走
- 如果它跑得久（几分钟），就**等着** —— 这是正常的

**不做：**

- ❌ 用 `subprocess.Popen` / `detached: true` 起后台任务，然后自己先结束
- ❌ 派完活就去干别的，过一会儿回来「看看跑完没」
- ❌ 只在面板上看到「正在跑」就当它「在正常工作」

**★ 一句话判据：**

> **这轮对话的句号，应该画在「验收结论」之后，
> 不是画在「派活成功」之后。**


## 先看这一个入口：`orch_deliver`

**这个插件只有一件产品：可信的交付。**

```
orch_deliver(task, workdir, verify)
  ↓
内部走一条链（你不用管细节）：
  ① 选模型       （槽位配置 / 路由表）
  ② 派活给模型   （多轮读写，直到它说做完了）
  ③ 跑你的验收命令（三态判定）
  ④ 失败了换模型重试（可选，给 fallbackModel）
  ⑤ 评审员看一眼  （可选，review=True）
  ⑥ 给你结论     （verified_pass / verified_fail / unverified）
```

**为什么这么设计**（外部审计的原话）：

> 「核心不是『多模型编排』（那只是包装），核心是 `orch_deliver` 的三态判定
> `verified_pass / verified_fail / unverified` —— 『验收器坏了』和『活没干好』
> 分开报，这是它唯一真正值钱的设计。」

> 「三件事混装……你说不清它到底是一个插件还是一个平台。」

**现在说清了：它是一条链，不是 11 个零件。**

### 默认只注册 3 个工具

装好之后真正可用的入口只有这几个：

```
★ orch_deliver   那条链（派活 → 验收 → 判定 → 可选重试/评审）
  orch_agent     链里的「派活」环节，单独暴露出来（调试 / 不要验收时用）
  orch_vision    看图/看视频（输入类型不同，不在链里）
```

**其余 8 个是什么？** 链的内部零件和逃生舱 —— **保留了，但不在主路径上**：

| 工具 | 它其实是链的哪一段 / 什么用途 |
|---|---|
| `orch_route` | 链的 ①「选模型」那一步（想单独问「这活派给谁」时用） |
| `orch_check` | 链的 ③「验收」那一步的快版（想单独检查「这份实现配这份测试」时用） |
| `orch_gate` | 链的 ⑤「评审」那一步（`review=True` 时内部会调它） |
| `orch_review` | ①+②+③+⑤ 的一个预设组合（写代码→测→审→迭代） |
| `orch_dispatch` | 最轻的「问一句」（连读写都不要） |
| `orch_many` | 同一任务给多个模型对比（**这是实验，不是交付**） |
| `orch_models` | 模型注册表管理（配置面，不是执行面） |
| `orch_pipeline` | `orch_check` 的完整版（含覆盖率） |

**一句话：`orch_deliver` 是产品，其余是零件。** 零件保留着，因为调试和高级用法需要它们 ——
但**它们不在主菜单上**。

**想要更多？** 见下面「怎么打开其余 8 个」。

### 这三个分别什么时候用

| 工具 | 干什么 | 什么时候用 |
|---|---|---|
| **`orch_deliver`** | 派活 + **用你的验收命令判定做完没有** + 失败自动重试 | **有可自动化验收的活**（写代码 + 跑测试、生成文件 + 校验格式）。这是主路径。 |
| **`orch_agent`** | 派活 + 多轮读写，**不验证** | 没有验收命令，但需要它读写多个文件。只用它时，「做没做完」得你自己看。 |
| **`orch_vision`** | 看图 / 看视频 | 输入是图不是文。它跟链没关系，是另一条路。 |

### 怎么打开其余 8 个

在 `~/.dsh/orch-config.json` 顶层加一个字段（**写短名，不带 `orch_` 前缀**）：

```json
{
  "tools": {
    "enabled": ["deliver", "agent", "vision", "gate", "route"]
  }
}
```

**短名对照表**（写错不会被静默忽略，会在日志里 warn）：

| 配置里写 | 注册的工具 | 干什么 |
|---|---|---|
| `dispatch` | `orch_dispatch` | 纯问答，不碰文件 |
| `review` | `orch_review` | 写代码 → 跑测试 → 另一模型审 → 迭代修 |
| `gate` | `orch_gate` | 评审员（另起会话判断产物对不对） |
| `many` | `orch_many` | 同一任务给多个模型，比谁做得好 |
| `route` | `orch_route` | 只推荐「这活该派给谁」，不执行 |
| `models` | `orch_models` | 管模型注册表 / 跑探针 / 写评估 |
| `check` | `orch_check` | 快速检查（这份实现配这份测试合不合格） |
| `pipeline` | `orch_pipeline` | 完整检查（含覆盖率） |

**全开（11 个都注册）：**

```json
{
  "tools": {
    "enabled": ["dispatch", "review", "agent", "many", "models",
                "gate", "route", "vision", "deliver", "check", "pipeline"]
  }
}
```

**没配 `tools` 字段时**：按默认 3 个处理（不是全部开启）。
**写错名字时**：日志里 warn 一条「不认识 X，可用的有：...」，然后继续注册其余。

| 工具 | 干什么 | 什么时候才需要 |
|---|---|---|
| `orch_dispatch` | 纯问答，不碰文件 | 你连 agent 都不需要，只想要一句话判断 |
| `orch_review` | 写代码 → 跑测试 → 另一模型审 → 迭代修 | 你有测试，想让两个模型互相挑错 |
| `orch_gate` | 评审员（另起会话判断产物对不对） | 你信不过自己看的判断，愿意多花一次调用 |
| `orch_many` | 同一任务给多个模型，比谁做得好 | 你要选型 / 要对比 |
| `orch_pipeline` | 检查「这份实现配这份测试」合不合格 | 你在做代码质量门禁 |
| `orch_check` | 同上，但快 | 同上，只要快 |
| `orch_route` | 只推荐「这活该派给谁」，不执行 | 你在纠结选哪个模型 |
| `orch_models` | 管模型注册表 / 跑探针 / 写评估 | 你要维护一堆模型 |

### 为什么默认只有 3 个（诚实说）

**这 11 个工具不是给同一个人的。** 如果你是「想让 AI 帮忙干点活」的普通开发者，
前 3 个就够；后面 8 个是给「已经在做多模型编排、活多到需要流水线」的人准备的。

**之前并列摆 11 个让你挑，是我的问题。** 现在默认只给你 3 个，
想要多的自己开 —— 这样你第一眼就知道该试哪个。

**代价（诚实说）**：你想用第 4 个工具时要改一行配置。
如果忘了开，会在「明明有 gate 工具」的讨论里困惑 —— 所以这一节写在这儿。

---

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

## 看图 / 看视频

`orch_vision` 是**真的把像素送进模型**，不是把路径当文字发过去。

### 用本地模型（免费、快）

本机装了 Ollama 的话，默认就走它：

```bash
python python/orch_vision.py --image D:/pics/shot.png --task "这个界面里有哪些按钮"
python python/orch_vision.py --video D:/clips/demo.mp4 --task "这段发生了什么"
```

实测（qwen3-vl:8b）：
```
看图（200x120 红底白字 42）      1.0 秒，答对
看视频（5.1 秒 Minecraft，4 帧） 12.7 秒，认出苦力怕
```

### 没有本地模型也能用（自动降级）

**这套东西不假设「你的机器和我的一样」。**

本机有 Ollama + 显卡，所以默认走本地。**换到没有本地模型的机器上，它会自动降级到云端**，
不会报错说「找不到模型」：

```
有 ollama + 视觉模型  → 用本地（免费、1 秒）
有 ollama 但没视觉模型 → 本机换一个视觉模型，或者降级云端
没有 ollama          → 自动降级：fable → opus → astra → gemini（按便宜到贵试）
一个都没有           → 报清楚错误，告诉你三种解法
```

**输出里会说明为什么用这个模型**：
```
模型: ollama:qwen3-vl:8b（槽位配置（本机 ollama 有 qwen3-vl:8b））
模型: your-model（本地不可用，云端兜底）
```

### 本地结果标记「仅供参考」

**本地视觉模型（8B 那种）会认错。所以它的输出后面自动加警告：**

```
背景颜色是红色，数字是42。

⚠ 仅供参考：上面这段描述来自本地视觉模型（qwen3-vl:8b，ollama），
  它体积小、可能认错 —— 数字、文字、颜色、数量都可能看偏。
  如果你要基于它做判断（尤其是改代码、下结论），请自己再核对：
  用 run_cmd 跑脚本验证，或者直接问人类。
  不要把它当成「我亲眼看到的」。
```

**为什么写这么长**：读它的是另一个模型。只说「仅供参考」四个字，它会当免责声明跳过。

**云端模型的结果**只加一句「相对可靠，但仍是转述」。

**JSON 里两个字段分开**：
```
raw_text   原始描述（不带警告，程序判断用）
text       带警告的版本（给人/模型读）
caveat     local_visual_approx / cloud_transcript / empty
```

### 用云端模型（更准、要钱）

```bash
# 显式指定
python python/orch_vision.py --image a.png --task "..." --model gemini:gemini-3-flash

# 或者一次性换槽位（以后都走它）
# 面板「岗位」页 → vision → 改成你要的模型
```

### 外包工也能看图（重要）

`orch_agent` 给模型的工具里有 **`see_image`** —— 外包工干活时自己看图，
不用你在旁边描述。

**实测**（deepseek 本身没有视觉能力）：

```
给它的任务：工作目录里有 target.png，用 see_image 看清它，
          告诉我背景什么颜色、数字是多少

R1  → 调 see_image(target.png)
    → [图 target.png，用 qwen3-vl:8b 看的，1.4 秒] 背景颜色是红色，中间的数字是42。
R2  → ① 背景是红色 ② 中间的数字是 42
    （说明：这是视觉模型读出的结果，我未改动任何文件。）

结束: 2 轮, 3.2 秒
```

**三个值得注意的地方：**
```
① 它自己不能看图，但工具替它看了 —— 这是「工具是中介」的设计
② 它诚实说了「这是转述」—— 没有假装自己看到
③ 本地跑的，1.4 秒，免费
```

**什么时候有用**：
```
· 让它修前端 bug，它能看截图对比改前改后
· 让它改图表，它能看当前长什么样
· 让它调 UI，它能读界面上的文字
```

**限制**：它看到的是「视觉模型写的描述」，不是像素。
所以描述不准时它也会跟着错 —— 关键判断要自己核对。

### 它做不到什么

```
✗ 不是 OCR       小字可能认不准（要精确读字用专门的 OCR）
✗ 不是视频理解   视频是「抽帧当多张图看」，帧之间的动作会漏
✓ 但它不会骗你   抽了几帧、用哪个模型，输出里都写着
```

### 视频抽帧的参数

```
--frames 4      默认 4 帧，每帧 800px
                超过 8 帧请求体可能过大（ollama 会返回 400）
                长视频建议先想清「你要看哪一段」，而不是无脑加帧
```

**为什么单独设槽位，不塞进 executor：**
```
· 能不能看图是硬条件（不能看的模型直接报错），不是「不太行」
· 计价完全不同：一张图几百到几千 token，视频抽帧再乘
· 想省钱 → 槽位坐本地模型；要准确 → 换成 gemini / fable
```

---

## 本地面板（**可选**，不想要可以整个删掉）

### 它能干什么（装之前先看这个，决定要不要留它）

| 能做的事 | 在哪个页签 | 命令行有对应吗 |
|---|---|---|
| **给模型换工位** —— 每个活（评审员 / 分诊 / …）坐着哪个模型，点下拉就换 | 岗位 | 有：`orch-config.json` 的 `slots` |
| **切换模式** —— 对话模式（每轮新开 / 连贯记全部历史）、自我迭代（叫评审员 / 只把测试输出交给写代码的模型自己判断） | 状态 | 有：`--context-mode` / `--self` |
| **登记模型** —— 加 provider / base / key；登记过的才会出现在换工位的下拉里 | 模型 | **没有**（这个只有面板能做，或者手改 `orch-models.json`） |
| **看用量** —— 按模型 / 按小时看 token 花在哪儿了 | 用量 | **没有**（命令行只能看原始日志） |
| **停止任务** —— 正在跑的任务，卡片上点「停止」 | 状态 | 有：`orch_status.py` 的 `request_cancel()` |
| **改设置** —— 自启 / 默认模式 / 工具开关 / 超时 / 路径，都在页面上改 | 设置 | **部分没有**（十几项配置，命令行要手改 JSON） |
| **跑 probe** —— 测某个模型真的能不能调通 | 模型 | 有：`orch_probe.py` |

**一句话判断要不要留：**

- **只偶尔派一两次活** → 可以不要。删掉三个文件，命令行全够。
- **经常派活、有好几个模型** → 留着省事：「换工位」是点两下的事，
  命令行要改 JSON；「看用量」和「登记模型」更是只有面板有。

### 设置页能改什么（不用手改 JSON）

`~/.dsh/orch-config.json` 里十几项，现在都能在「设置」页里点：

| 分组 | 能改的 | 改完要重启 DSH？ |
|---|---|---|
| **面板** | `panel.autoStart`（跟着 DSH 自启） | 不用 |
| **默认行为** | `defaults.contextMode`（对话模式）、`defaults.reviewSelf`（自我迭代） | 不用 |
| **工具开关** | `tools.enabled`（11 个工具的注册开关） | **要** |
| **超时（秒）** | `timeouts.gate` / `gate_cheap` / `probe` / `dispatch` / `panel_api` | 不用 |
| **路径** | `paths.python` / `orchestrator` / `gatekeeper_prompt` | **要** |

**写入走 `POST /api/config/set`，带白名单** —— 只允许改上面这 12 项：

- `version` 不给改（配置结构版本，改错 migration 会乱）
- `panel.port` 不给改（改错面板下次起在别的端口，抽屉找不到）
- `slots` 走专门的 `/api/slots/set`（会校验模型是否登记过）

超出白名单一律 **HTTP 400**，每一项还带类型校验（bool / enum / int 范围 / 工具名）。

### 换了工位，什么时候生效？

**这分成两半，答案不一样 —— 而差异在代码里（已实测验证）：**

| 换的是谁 | 正在跑的任务受影响吗 | 为什么 |
|---|---|---|
| **干活的模型**（`executor` / agent 自己） | ❌ **不受影响** | 它的模型是启动时 `--model` 定死的，进程内不会变 |
| **评审员 / 门禁**（`gatekeeper`） | ✅ **下一次评审就生效** | `orch_gate._slot_model()` 每次评审都重新读配置 |
| **链式编排的后继步骤**（`orch_chain`） | ✅ **下一步就生效** | 每步都读一次 |
| **还没派出去的任务** | ✅ **下次派活生效** | 同上 |

**根因一句话：**

```
orch_agent.py    是子进程 —— 模型在命令行参数里，启动时定死
orch_gate.py     是同进程内被调用 —— 每次调用都 load() 一次配置
orch_config.load() 没有缓存，每次都读盘
```

**所以「正在干活的时候换门禁」是可以的，而且立刻生效；**
**但「正在干活的模型自己换掉」不行 —— 它得跑完这一轮。**

（想中途换模型：先点「停止」，再重新派一次活。）

### 换人的时候，正在跑的任务会怎样？（会报错吗？）

**不会。不报错、不中断、它甚至感知不到。**

去查过代码，实测也确认过：

```
① 造一个在跑的任务                 → 1 个
② 任务在跑时改 gatekeeper          → ok=True，没有拒绝/警告/中断
③ 任务还在跑                      → status=running，它记录的 model 没变
④ 为什么：agent 的模型来自 --model  → 是命令行参数，进程内不重读配置
⑤ set_slot() 只检查一件事           → check_slot_chain（防 @循环引用）
   ★ 没有「有没有任务在跑」这种检查
```

**唯一的「保护」是防 `@循环引用`**（比如 A 指向 B、B 又指向 A），
跟「有没有任务在跑」无关。

**但是有一个**不该忽略**的副作用：**

| 阶段 | 用的是哪个模型 |
|---|---|
| agent 干活（正在跑） | **旧模型**（启动时定死的） |
| 那个任务**结束后的评审** | **新模型**（每次评审都重读配置） |

**也就是说：可能变成「DeepSeek 干的活，Opus 来评」。**

这不算错误 —— 评审员本来就该独立于执行者。
但如果你换评审员是**为了给这个任务换一个更严格的把关**，
那要意识到：**它只对「以后的任务」和「这个任务结束后的评审」生效，
不会改变这个任务已经被怎么干过。**

**为什么不做「有任务在跑就拦住不让换」：**

因为换工位是**配置操作**，不该被任务状态阻塞 ——
你可能就是想现在就换，等下个任务用。
拦住它只会让人困惑（「我为什么换不了？」），而不是更安全。

**折中做法：面板会提示。**
「岗位」页顶部有一行动态提示：**「⏳ 现在有 N 个任务在跑 —— 换人对它们不生效
（它们用的是启动时的模型），也不会中断或报错。下次派活才用新模型。」**

### 「想换人就必须先停止吗？」——不用，只有一种情况要停

**这个推论很自然但不对，拆开看是三种情况：**

| 你想达到什么 | 要先停止吗 |
|---|---|
| 让**下一个任务**用新模型 | ❌ **不用** —— 直接换，下次派活就生效 |
| 让**这个任务的评审**用新评审员 | ❌ **不用** —— 评审在任务**结束后**才发生，那时读新配置 |
| 让**正在跑的这个任务**换执行模型 | ✅ **要停** —— 但停了也只能**重新派一次**，没法「原地换」 |

**一句话：**

**「换工位」本身永远不需要停止。**
**停止不是「换工位的前置条件」；**
**停止是「中途换执行者」的唯一办法 —— 而它也不是「换」，是「停掉重来」。**

**为什么评审员不用停：**

```
agent 干活：模型是 --model 参数，启动时定死 → 改工位影响不到它
评审：      _slot_model() 每次调用都重读配置 → 改完立刻生效
```

**所以这个组合是成立的（而且往往正是你要的）：**

```
任务跑着（用 DeepSeek 干活）
  ↓ 这时候把评审员换成 Opus（不用停任何东西）
任务结束
  ↓
评审用 Opus        ← 新配置生效
```

**干活便宜、评审严格 —— 而且不需要打断任何东西。**

### 能停（停止正在跑的任务）

**面板「状态」页里，正在跑的任务卡片上有「停止」按钮。**

点它 → `POST /api/status/cancel {id}` → 面板写一个取消标记文件
→ agent 在**下一轮开头**看到标记 → 自己停下来。

**要停什么、停不了什么，先说清楚：**

| 能停 | 说明 |
|---|---|
| ✅ **agent 的下一轮** | 它每轮开头都会查一次取消标记 |
| ❌ **正在进行的 LLM 调用** | 那一次调用的钱已经花了，也停不了（只能等它返回） |
| ❌ **外部模型正在思考** | 同上 |

**所以「不是立刻停」** —— 要看 agent 当时卡在哪儿：

| 卡在哪 | 点停止后最长等多久 |
|---|---|
| 两轮之间（在写文件、跑工具） | **几秒**（下一轮开头就查） |
| **一次 LLM 调用里** | **最长 5 分钟**（`call_llm` 的 `timeout=300`） |

**★ 那个 5 分钟是 2026-11-29 从 10 分钟降下来的** ——
因为实测发现「点了停止要等 10 分钟」会让人以为按钮失灵。
（Opus 一次调用通常 30–90 秒，5 分钟够用；再短会误杀慢模型。）

**想真正做到「2 秒内响应停止」**：需要把 `call_llm` 的
`subprocess.run` 改成 `Popen` + 轮询取消标记 —— 那是核心路径改动，
风险大，暂时不做。

**另外还有一个更硬的上界**：任务的**总时长**由
`subprocess.run(timeout=max_seconds + 120)` 兜着 ——
就算 agent 完全卡死，也会在那个时间点被杀掉，不会永远挂着。

**为什么不做「直接杀进程」：**

杀进程会让 workdir 里留下半成品，而验收器会拿这些半成品去验，
报一个看起来像「活没干好」的 `verified_fail` —— **那是误导**。
（这是外部评估时 SOL 明确建议不要在第一版做的。）

**两种状态要分清：**

```
cancel_requested          用户点了停止（请求已发出）
stop_reason: cancelled    agent 在检查点真的停了（取消已完成）
```

**面板只显示前者**；后者由 agent 写进执行记录。
所以点完按钮会看到「⏹ 已请求停止，等它跑完当前这一步…」，
而不是「已完成」。

**取消信号走的是标记文件**（`<DSH_HOME>/orch-cancel/<tid>`），
不是 `orch-status.json` —— 因为多个进程同时读-改-写那个 JSON 会互相覆盖。

★ 这个面板**不参与派活本身** —— 它只是个控制台。
  删了它，`orch_deliver` / `orch_agent` 照常工作（下面会写怎么删）。


**面板会自启**：DSH 一启动、插件一加载，它就起一个后台进程（`python/orch_panel.py --no-browser`，
detached，不阻塞 DSH 退出）。抽屉里应该直接能看到。

三个约束：
- **只起一次** —— 先探 8765–8800，已经有在跑就不起第二个（多开 DSH 不会抢端口）
- **失败不抛** —— 面板起不来不影响 11 个工具（它本来就是可选的）
- **可以关** —— `~/.dsh/orch-config.json` 里写 `"panel": { "autoStart": false }`

手动起也行：`python python/orch_panel.py`

⚠ **这一块不是必需的。** 板子只是让你在浏览器里看用量 / 配槽位 / 跑 probe，
命令行全都能干。如果你不想要它，删掉这三个文件就行：

```
client/client.js          浏览器侧的那个悬浮按钮（挂到聊天界面右下角）
orch_panel.py             本地 HTTP 服务
python/panel_page.py      面板的整页 HTML（~1385 行）
```

删掉之后：
  · `orch_deliver` / `orch_agent` 照常工作（**它们不依赖面板**）
  · `python/orch_status.py` 和 `python/usage_track.py` **要留着** ——
    它们不是面板专用的：`orch_deliver` 用 `orch_status` 记执行状态，
    `orch_env` 用 `usage_track` 记用量。删了会报 ImportError。
    （只是删了面板之后，那些记录**没人看**而已 —— 文件还在写。）

★ 为什么单独说这一条（外部评审的原话）：
 「变重：面板（961 行 HTML）移成可选，或者直接砍掉。」

它说得对：一个「带验收的 subagent」不该默认背上 961 行 HTML。
但面板也确实有用（几个模型配工位、看用量、跑 probe），
所以做成**可选**比砍掉更合适 —— 你得知道它不重要，但保留它也不强迫你接受。

---

## 本地面板（详细）

```bash
python python/orch_panel.py          # 起在 8765，自动开浏览器
python python/orch_panel.py --port 9000
```

四个页签：
```
状态   谁在跑什么、刚才完成了什么、对话模式开关
模型   模型清单（含用途/评论）、添加模型（自动探针+评估+归档）
岗位   槽位换人（改配置，不用改代码）
用量   按模型/按小时的 token 和估算花费、IO 比异常标黄
```

**面板安全**：
- 只绑 `127.0.0.1`
- 所有 `/api/` 要 `X-Orch-Token`（token 在 `~/.dsh/orch-panel-token`，页面会自动带）
- 外来 Origin 的 POST 直接 403
- CORS 只回显本机来源（不写死端口，DSH 端口变了也能用）

---

## 异步（async）派活：默认关闭，逐任务可选

**默认同步**（派出去就等它回来，`verified_pass/fail/unverified`）。
**想要「派完就返回、任务在后台跑」，用 `--mode async`。**

### 为什么默认关闭

**因为异步会打破这个插件的中心原则**（上面那一节说的）：

> **派出去的活和这次对话共同存亡 —— 主对话要盯着它走完。**

**异步 = 主对话不等了。** 这不是错，但它意味着：
- 你要自己记住「我派了什么、job_id 是多少」
- 那个任务的结论**不会自动回到对话**（DSH 没有「完成即唤醒」的 API）

**所以开关默认关着。想用长任务时再打开。**

### 关着的时候，主模型**想异步也做不到**

**这是最关键的一条，实测过：**

| allowAsync | 主模型传 `mode: "async"` | 结果 |
|---|---|---|
| **false（默认）** | 传了 | **exit 2「拒绝：async 模式没开」** —— 连试都试不成 |
| false（默认） | 不传（或传 sync） | 正常跑，**强制等到三态结论** |
| true | 传了 | 派出，立刻返回 job_id |

**所以：async 关着时，「主模型以为是异步、派完就静默」这件事**
**物理上不可能发生** —— 它没有那个选项。

**→ 这种情况下你不需要为「强制等待」做任何额外的事，sync 已经保证了。**

### 怎么开

```bash
# 方式一：面板「设置」页 →「默认行为」→「允许异步派活」→ 开
# 方式二：改 orch-config.json
{
  "defaults": { "allowAsync": true }
}
```

**⚠ 打开之前想清楚：async 一开，主模型就**有可能**选它。**
**那时候「这轮对话等不等任务」就取决于主模型怎么选 —— 它选 async 就不等了。**

**如果你永远不想让主模型有那个选项，就别打开。**

### 怎么用

```bash
python orch_deliver.py --task "..." --workdir D:/work --model deepseek:deepseek-chat \
    --verify '[python, D:/checks/v.py]' --mode async
```

**它立刻返回：**
```
async 模式：已派出，不阻塞
  job_id : dd2e251fe26d
  子进程 : pid=25820
  日志   : ~/.dsh/orch-async-logs/dd2e251fe26d.log

  ★ 它不会自动回到这个对话（DSH 没有「完成即唤醒」的 API）。
    稍后自己看面板，或让调度定期检查。
```

**主模型（通过工具）也能用** —— `orch_deliver` 工具有 `mode` 参数：

```
orch_deliver(task=..., model=..., workdir=..., verify=..., mode="async")
```

**返回值形态完全不同，主模型一眼能分清：**

| mode | 返回什么 | 主模型该怎么做 |
|---|---|---|
| **sync**（默认） | `verified_pass/fail/unverified` + 详细报告 | **活干完了，可以往下走** |
| **async** | `job_id` + 日志路径 + 「不会自动回到对话」 | **记住这个 id，或告诉用户自己看面板** |

**★ 注意 async 走的是 `orch_deliver.py`，不是 `orch_chain.py`** ——
所以它**没有 chain 数组**（每一步的过程记录）。这是有意的权衡：
async 优先，过程记录在 sync 路径里保留。

**然后它真的在后台跑**（三层阻塞照旧，只是「等」的人换成了子进程）。

### 怎么取结果

| 方式 | 怎么做 |
|---|---|
| **面板** | 「状态」页，卡片上有个蓝色 `async` 徽章；`state` 从 `running` → `verifying` → `completed` |
| **状态文件** | `~/.dsh/orch-status.json` 里按 job_id 找，看 `conclusion` |
| **日志** | `~/.dsh/orch-async-logs/<job_id>.log`（子进程的完整 stdout） |

**`conclusion` 的三种值（语义和同步完全一致）：**

| conclusion | 意思 |
|---|---|
| `verified_pass` | 验收通过 |
| `verified_fail` | 跑完了，但验收确实不通过 |
| `unverified` | **没完成有效验收**（取消/超时/崩溃/验收器坏了） |

### 它不会做什么（说清楚，别误会）

**❌ 不会「任务完成时自动提醒你」** ——
DSH 没有「完成即唤醒会话」的 API。能做的只有「定时轮询检查」
（见 [docs/scheduling-evidence.md](docs/scheduling-evidence.md) 里的实测）。

**✅ 但你可以自己挂一个调度**：
```
# 每 2 分钟查一次有没有新的异步任务完成
schedule_create  target=this_session  每 2 分钟
  prompt="读 ~/.dsh/orch-status.json，有没有 conclusion 非空但你还没看过的 async 任务"
```

**❌ 不会因为主对话结束了就必然中止** ——
它是 detached 子进程，主对话退出后它继续跑（**这正是异步的本意**）。

### ⚠️ 但有一个**关键限制**：异步只在「DSH 开着」时有效

**这个必须说清楚，否则会踩坑：**

| 你做的动作 | DSH 进程 | 后台任务 |
|---|---|---|
| **只结束这轮对话**（关掉这个 chat 窗口） | **还活着** | ✅ **继续跑** |
| **关掉整个 DSH**（退出软件 / 关机） | **死了** | ❌ **被 parent-gone 杀掉** |

**为什么**：三层孤儿保护里有一条是「DSH 死了 → agent 6 秒内自己停」。
那是为了防止**孤儿进程继续烧钱**，但它和「异步 = 我不用管了」的直觉是冲突的。

**所以：**
- **派完 async 任务后，你可以结束这轮对话**（DSH 还开着）→ 任务继续跑 ✅
- **但你不能关掉 DSH** → 任务会被杀 ❌

**如果你要「关掉电脑也让任务跑完」**：现在做不到。
那需要一个**不依附于 DSH 的常驻服务**（比如 Windows 服务 / 计划任务），
超出这个插件的范围。

**它确实有**三层孤儿保护**（DSH 死 / deliver 死 / 点停止 → agent 都会在几秒内自己停），
但那三道保护是「防孤儿烧钱」，**不是「保任务跑完」**。**

**⚠ 消息可能晚到、可能丢**
实测过：调度消息排队 4.8 分钟才到（因为会话一直忙）。
而且「只保留最新一条 missed occurrence」。
**所以：结论要存在 status 里，别指望消息本身。**

## 调度投递（异步功能的技术依据）

**如果你想知道「异步 / 完成通知」这条路在 DSH 上到底通不通，
答案在 [docs/scheduling-evidence.md](docs/scheduling-evidence.md)（实测记录，含原始数据）。**

**三条结论（2026-11-29 实测）：**

| 问题 | 答案 |
|---|---|
| 能不能定时投递到**原会话** | **能**，触发准点（14–34 毫秒） |
| 能不能「任务完成即通知」 | **不能** —— 投递必须由定时器发起 |
| 排队延迟有上界吗 | ★ **没有**（实测一次 4.8 分钟，取决于会话当时忙不忙） |
| 消息能当队列用吗 | ★ **不能** —— 只保留最新一条（`only the latest missed occurrence is delivered`） |

**所以异步的形态只能是：**
```
派活（async）→ 立刻返回 job_id
  ↓ 任务完成 → 写 status（结论存在这里）
  ↓ 调度消息（排队，可能晚几分钟）→ 只当「去看看」的提示
  ↓ 会话被唤醒 → 去读 status，不信任消息内容
```

★ **关键：消息只含「有任务完成了，去读 job_id」，不含结论本身。**
因为消息可能晚、可能丢、可能在错误的上下文里到达。

## 常见问题

| 现象 | 原因 | 怎么修 |
|---|---|---|
| `找不到插件自带的 python/ 目录` | 装的不完整 | 确认包里有 `python/`；或设 `DSH_ORCH_DIR` |
| `找不到 Python：...` | 路径不对 | 设 `DSH_ORCH_PYTHON`，或在 config 里写 `paths.python` |
| `没有 X 的 key` | DSH 凭据库没这个 provider | 看 `~/.dsh/.credentials.yaml` 的 `refs`，或用面板加模型 |
| `unverified` | 验收器跑不了 | 检查验收器路径/依赖/超时。**这不是产物的问题** |
| `任务工作目录不能是看起来的真项目` | 默认拒真项目 | 用独立任务目录；确实要跑真项目加 `--force-real-repo` |
| `验收脚本不能放在 workdir 里` | 防模型改验收器 | 把验收器移到外面；确实要放里面加 `--allow-inrepo-verify` |
| `ERR 输入太大` | 单次超过 200 万 token | 只发改动的那一段，或用摘要。确实要全量设 `LLM_ALLOW_BIG_INPUT=1` |

---

## 限制（重要，别当安全边界用）

```
这不是沙箱。被派活的模型仍然能：
  · 读 ~/.dsh/.credentials.yaml 里的 API key
  · 访问网络
  · 删除工作目录外的文件

本机同权限下挡不住这些 —— 三次尝试改通道都失败了
（审计换路径、改 stdout、换 JSON+磁盘副本），
每次都被指出只是把伪造入口挪了个位置。

它的定位：
  ✓ 防模型失误、偷懒、把没做完的说成做完了
  ✓ 防改验收器糊弄过去（验收器必须在 workdir 外 + 三次哈希校验）
  ✓ 命令参数化（没 shell 元字符就用 argv，防拼接注入）
  ✗ 不防蓄意对抗

要真隔离：换一个用户 / 换一台机器 / 用 OS 级沙箱。
```

**关于「命令参数化」的诚实说明**：它在 Windows 上价值有限 ——
带绝对路径的命令（`python D:\work\x.py`）因为含 `\` 会退回 `shell=True`；
而且模型能写 `.py` 文件、`python` 在白名单里，`python evil.py` 不含元字符照样能跑。
它防的是「命令字符串被第三方拼接」，可命令本来就是模型自己给的。

---

## 开发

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

## 代码结构（2026-11-28 整理过，不是一坨了）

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

## 插件装得上吗（三层验证，每层验下一层）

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

## 改代码时该跑什么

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

## License

MIT

---

## 附录：这个项目是谁做的

>
> 代码、文档、测试、踩坑记录 —— 由 **DeepSeek**（一个 AI agent，跑在 DeepSeek Harness 上）写。
> 需求、方向、以及为此花的钱 —— 由 **67doge67** 提供。
>
> 换句话说：**它是我做的，不是我在帮你改的。** 你只说了要什么，
> 剩下的（11 个工具、47 项自检、四轮外部评审、修过的每一个 bug）
> 都是它自己推出来的 —— 包括它自己承认改坏了五次。
>
> 它踩过的坑写在 `docs/lessons.md` 里（自己改坏、检查器有盲区、
> 写了没验证的事）。想看它怎么想的，从那里开始。

---

## 它到底被用过多少次？（`orch_history.py`，可复现）

**不看宣传，看本机记录。** 这个工具从三个地方统计：

```
~/.dsh/llm-usage.log         每次调模型的记录（时间/厂商/模型/token）
~/.dsh/orch-status.json      每次交付的执行状态
~/.dsh/orch-judgments.jsonl  每次判定的分类记录
```

```bash
python orch_history.py                    # 人读
python orch_history.py --out my.md        # 写成 markdown
python orch_history.py --days 7           # 只看最近 7 天
```

**★ 它不上传任何东西，只读本机文件。** 别人跑一遍，得到的是**他自己的**记录 ——
所以这不是一份「作者说的数据」，而是一个「你可以自己验的统计」。

（开发这台机器上的实际数据：[examples/real-history.md](examples/real-history.md)）

## 自检体系（三层，各自验不同的东西）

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

## 踩过的坑（[docs/lessons.md](docs/lessons.md)）

**这个仓库最有价值的内容可能不是代码，是那份「我错在哪里」的记录。**

里面有：验收脚本放 workdir 里会被改掉、`--dump-config` 看不到 `apply()` 的错误、
ESM 里不能用 `require`（一天内咬了三次）、自检自指的四种花样……

**[→ 打开 docs/lessons.md](docs/lessons.md)**
