<!-- 这个文件从 README.md 拆出来的（2026-11-29），原文保留，只是换了个位置。 -->

> 返回 [README](../README.md)

# 依赖（装之前必须有）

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


