# -*- coding: utf-8 -*-
"""llm_chat_default.py —— 插件自带的 LLM 适配器（只 OpenAI 兼容）

## 为什么有这个文件

`dsh-orch` 的每个环节（派活、判断、评审）都要调一次模型。原来那一步依赖
`<DSH_HOME>/tools/llm_chat.py` —— 那是**用户自己准备的**脚本，不随插件分发。

结果：装完插件、配好 key 之后，第一次跑会报
    「llm_chat.py 不存在」
然后用户要去翻 README 找骨架、复制、改路径。

这个文件就是那个骨架 —— 而且**能真的跑**。

## 它支持什么

只支持 **OpenAI 兼容接口**（`<base>/chat/completions`）。
项目负责人 2026-11-28 定的：「只带一个 openai 兼容接口。
因为我们本来就用的是 DSH 插件，又不是其他插件。」

换句话说：DeepSeek / OpenAI / Ollama / vLLM / LM Studio / 各种中转站，
只要它们讲 OpenAI 那套协议，这个适配器就能用。
讲别的协议（比如 Anthropic 的 /messages）的，**不猜、不兼容、不偷偷降级** ——
直接报错，让你自己写一个放到 `<DSH_HOME>/tools/llm_chat.py`。

## ★ 它不预设任何厂商地址

这是刻意的（和「模型强弱不能定死」同一条理由）：
厂商的 base URL 三个月可能变一次，写死的表半年就成负债。

所以 base 的来源只有两个，都要求**你明确给**：
    ① 命令行 `--base https://...`
    ② 环境变量 `DSH_LLM_BASE`
都没有就报错，并告诉你怎么给。

（对比：key 是**可以**从 `~/.dsh/.credentials.yaml` 的 `refs` 里读的 ——
 因为那是「你的凭据」，不是「厂商的地址」，不存在过期问题。）

## 接口

和 `<DSH_HOME>/tools/llm_chat.py` 保持兼容（orch_* 那些脚本按这个调）：

    # 单轮
    python llm_chat_default.py --provider deepseek --model deepseek-chat \
        --base https://api.deepseek.com/v1 --ask "你好"

    # 多轮（from orch_agent 等）
    python llm_chat_default.py --provider X --model Y --base Z \
        --messages-file msgs.json --system "你是..." --max-tokens 4000

    # 要 tool_calls（orch_agent 的多轮迭代靠这个）
    python llm_chat_default.py ... --tools-file tools.json --full-json

参数：
    --provider       provider 名（只用来找 key 和打日志，不影响请求形状）
    --model          模型 ID
    --base           OpenAI 兼容的 base URL（如 https://api.deepseek.com/v1）
    --ask            单轮提问（和 --messages-file 二选一）
    --messages-file  多轮消息 JSON 文件（[{"role":..,"content":..}, ...]）
    --system         系统提示词
    --max-tokens     最大输出 token
    --temperature    温度
    --timeout        超时秒数
    --key            显式给 key（不给就从环境变量 / credentials.yaml 读）
    --json           把完整响应 JSON 打到 stdout
    --full-json      把编排器需要的字段打到 stderr（FULLJSON 行）
    --tools-file     工具定义 JSON 文件（OpenAI tools 格式）
    --providers      只列出能用的 provider（读 credentials.yaml 的 refs）
    --no-usage-log   不写用量日志

退出码：
    0  成功
    1  调用失败（网络 / API 报错）
    2  参数不对（缺 base / 缺 key / 文件读不了）

## 用量日志

和 llm_chat.py 一样写到 `<DSH_HOME>/llm-usage.log`（一行一个 JSON）。
面板的「用量」页读的就是它。不想记就加 `--no-usage-log`。
"""
import argparse
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass


def dsh_home():
    """DSH_HOME 环境变量，没有就用 ~/.dsh。"""
    h = os.environ.get('DSH_HOME')
    if h and os.path.isdir(h):
        return h
    return os.path.join(os.path.expanduser('~'), '.dsh')


def credentials_path():
    return os.path.join(dsh_home(), '.credentials.yaml')


def read_credential_refs():
    """读 credentials.yaml 里的 refs（键名 → 值），**绝不打印值**。

    没有 yaml 库时退回一个保守的行解析器 —— 只认最简单的 `  KEY: value`。
    返回 {} 表示读不到（不报错，让调用方决定怎么提示）。
    """
    p = credentials_path()
    if not os.path.exists(p):
        return {}
    try:
        import yaml
        d = yaml.safe_load(io.open(p, encoding='utf-8')) or {}
        return dict(d.get('refs') or {})
    except Exception:
        pass
    # 兜底：只解析 refs: 下面的 `  NAME: value` 行
    refs = {}
    try:
        lines = io.open(p, encoding='utf-8', errors='ignore').read().split('\n')
    except Exception:
        return {}
    in_refs = False
    for line in lines:
        s = line.rstrip()
        if s.startswith('refs:'):
            in_refs = True
            continue
        if in_refs:
            if s and not s.startswith(' '):
                break
            m = re.match(r'^\s+([A-Za-z_][\w\-]*):\s*(.+?)\s*$', s)
            if m:
                v = m.group(2).strip().strip('"').strip("'")
                if v and not v.startswith('#'):
                    refs[m.group(1)] = v
    return refs


def load_key(provider, explicit=None):
    """找 key。顺序：--key → 环境变量 → credentials.yaml 的 refs。

    和 llm_chat.py 的顺序一致（这样两者可以互换）。
    """
    if explicit and explicit.strip():
        return explicit.strip(), '--key'

    envname = (provider or '').upper() + '_API_KEY'
    v = os.environ.get(envname)
    if v and v.strip():
        return v.strip(), 'env:%s' % envname

    refs = read_credential_refs()
    if refs.get(envname):
        return str(refs[envname]).strip(), 'credentials:%s' % envname
    # 大小写 / 别名兜底
    for k, vv in refs.items():
        if k.upper() == envname and vv:
            return str(vv).strip(), 'credentials:%s' % k
    return None, None


def resolve_base(args):
    """base 只有两个来源，都必须明确给（不预设任何厂商地址）。"""
    if args.base and args.base.strip():
        return args.base.strip(), '--base'
    v = os.environ.get('DSH_LLM_BASE')
    if v and v.strip():
        return v.strip(), 'env:DSH_LLM_BASE'
    return None, None


def build_messages(args):
    """--ask / --messages-file → messages 数组。"""
    msgs = []
    if args.messages_file:
        p = args.messages_file
        if not os.path.exists(p):
            sys.stderr.write('messages 文件不存在: %s\n' % p)
            sys.exit(2)
        raw = io.open(p, encoding='utf-8').read()
        try:
            loaded = json.loads(raw)
        except Exception as e:
            sys.stderr.write('messages 文件不是合法 JSON: %s\n' % e)
            sys.exit(2)
        if isinstance(loaded, dict) and 'messages' in loaded:
            loaded = loaded['messages']
        if not isinstance(loaded, list):
            sys.stderr.write('messages 文件应该是数组\n')
            sys.exit(2)
        msgs = [m for m in loaded if isinstance(m, dict) and 'role' in m]
    elif args.ask:
        msgs = [{'role': 'user', 'content': args.ask}]
    else:
        sys.stderr.write('要么给 --ask，要么给 --messages-file\n')
        sys.exit(2)

    if args.system and not any(m.get('role') == 'system' for m in msgs):
        msgs = [{'role': 'system', 'content': args.system}] + msgs
    return msgs


def load_tools(path):
    if not path:
        return None
    if not os.path.exists(path):
        sys.stderr.write('tools 文件不存在: %s\n' % path)
        sys.exit(2)
    try:
        d = json.loads(io.open(path, encoding='utf-8').read())
    except Exception as e:
        sys.stderr.write('tools 文件不是合法 JSON: %s\n' % e)
        sys.exit(2)
    if isinstance(d, dict) and 'tools' in d:
        d = d['tools']
    return d


def log_usage(provider, model, resp):
    """写 <DSH_HOME>/llm-usage.log（一行一个 JSON）——面板读它。"""
    try:
        u = (resp or {}).get('usage') or {}
        if not u:
            return
        rec = {
            'at': _now_iso(),
            'provider': provider,
            'model': model,
            'in': u.get('prompt_tokens'),
            'out': u.get('completion_tokens'),
            'total': u.get('total_tokens'),
        }
        p = os.path.join(dsh_home(), 'llm-usage.log')
        with io.open(p, 'a', encoding='utf-8', newline='\n') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    except Exception:
        pass          # 记账失败不能影响调用


def _now_iso():
    import datetime
    return datetime.datetime.now().astimezone().replace(
        microsecond=0).isoformat()


def send(base, key, args, msgs, tools):
    """POST <base>/chat/completions。返回解析后的 dict。"""
    url = base.rstrip('/') + '/chat/completions'
    body = {
        'model': args.model,
        'messages': msgs,
        'max_tokens': args.max_tokens,
    }
    if args.temperature is not None:
        body['temperature'] = args.temperature
    if tools:
        body['tools'] = tools
        body['tool_choice'] = 'auto'

    data = json.dumps(body).encode('utf-8')
    headers = {
        'Content-Type': 'application/json',
        'User-Agent': 'dsh-orch/llm_chat_default',
    }
    if key:
        headers['Authorization'] = 'Bearer ' + key

    req = urllib.request.Request(url, data=data, method='POST',
                                 headers=headers)
    # 代理：只在用户显式设了才用；默认清掉，避免国内直连被卡
    proxy = os.environ.get('DSH_LLM_PROXY')
    if proxy:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
    else:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=args.timeout) as r:
            return json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        detail = ''
        try:
            detail = e.read().decode('utf-8', 'replace')[:800]
        except Exception:
            pass
        sys.stderr.write('HTTP %d from %s\n%s\n' % (e.code, url, detail))
        sys.exit(1)
    except urllib.error.URLError as e:
        sys.stderr.write('连不上 %s: %s\n' % (url, e.reason))
        sys.exit(1)
    except Exception as e:
        sys.stderr.write('调用失败: %s: %s\n' % (type(e).__name__, str(e)[:300]))
        sys.exit(1)


def main():
    ap = argparse.ArgumentParser(
        description='LLM 适配器（只 OpenAI 兼容；插件自带兜底版）')
    ap.add_argument('--provider', default='openai',
                    help='provider 名（只用来找 key 和打日志）')
    ap.add_argument('--model', default=None, help='模型 ID')
    ap.add_argument('--base', default=None,
                    help='OpenAI 兼容 base URL，如 https://api.deepseek.com/v1'
                         '（也可用环境变量 DSH_LLM_BASE）')
    ap.add_argument('--ask', default=None, help='单轮提问')
    ap.add_argument('--messages-file', default=None, help='多轮消息 JSON 文件')
    ap.add_argument('--system', default=None, help='系统提示词')
    ap.add_argument('--max-tokens', type=int, default=2000)
    ap.add_argument('--temperature', type=float, default=None)
    ap.add_argument('--timeout', type=int, default=180)
    ap.add_argument('--key', default=None, help='显式给 key（一般不用）')
    ap.add_argument('--json', action='store_true', help='完整响应打到 stdout')
    ap.add_argument('--full-json', action='store_true',
                    help='把编排器需要的字段打到 stderr（FULLJSON 行）')
    ap.add_argument('--tools-file', default=None, help='工具定义 JSON 文件')
    ap.add_argument('--providers', action='store_true',
                    help='列出凭据里有哪些 provider（只看名字）')
    ap.add_argument('--no-usage-log', action='store_true')
    args = ap.parse_args()

    # ---------- --providers：只看名字，不打印任何值 ----------
    if args.providers:
        refs = read_credential_refs()
        names = []
        for k in refs:
            m = re.match(r'^(.+)_API_KEY$', k.upper())
            if m:
                names.append(m.group(1).lower())
        if args.json:
            print(json.dumps({'providers': sorted(set(names)),
                              'credentials': credentials_path()},
                             ensure_ascii=False))
        else:
            if names:
                print('凭据里能用的 provider（从 %s 的 refs 读）:'
                      % credentials_path())
                for n in sorted(set(names)):
                    print('  %s' % n)
            else:
                print('没在 %s 的 refs 里找到 *_API_KEY'
                      % credentials_path())
                print('加一条：refs:\\n  YOURPROVIDER_API_KEY: sk-xxx')
        return 0

    if not args.model:
        sys.stderr.write('缺 --model\n')
        return 2

    base, base_src = resolve_base(args)
    if not base:
        sys.stderr.write(
            '缺 base URL —— 这个适配器**不预设任何厂商地址**。\n'
            '给一个（二选一）：\n'
            '  --base https://api.deepseek.com/v1\n'
            '  export DSH_LLM_BASE=https://api.deepseek.com/v1\n'
            '（为什么要显式给：厂商地址会变，写死的表半年就成负债）\n')
        return 2

    key, key_src = load_key(args.provider, args.key)
    if not key:
        sys.stderr.write(
            '没找到 %s 的 key。三个办法（任选）：\n'
            '  ① --key sk-xxx\n'
            '  ② 环境变量 %s_API_KEY\n'
            '  ③ %s 的 refs 里加一条：\n'
            '       %s_API_KEY: sk-xxx\n'
            % (args.provider, args.provider.upper(), credentials_path(),
               args.provider.upper()))
        return 2

    msgs = build_messages(args)
    tools = load_tools(args.tools_file)

    resp = send(base, key, args, msgs, tools)

    if not args.no_usage_log:
        log_usage(args.provider, args.model, resp)

    # ---------- 输出 ----------
    choice = ((resp.get('choices') or [{}])[0]) or {}
    msg = choice.get('message') or {}
    text = msg.get('content')
    tool_calls = msg.get('tool_calls') or []

    if args.full_json:
        # orch_agent 读 stderr 的 FULLJSON 行拿 tool_calls
        packed = {
            'content': text,
            'tool_calls': tool_calls,
            'finish_reason': choice.get('finish_reason'),
            'usage': resp.get('usage') or {},
            'model': resp.get('model') or args.model,
        }
        sys.stderr.write('FULLJSON ' + json.dumps(packed, ensure_ascii=False) + '\n')

    if args.json:
        print(json.dumps(resp, ensure_ascii=False, indent=1))
    else:
        if text is not None:
            print(text)
        elif tool_calls:
            # 只有工具调用、没有文字：打一个简短标记（别让调用方以为空响应）
            print('[tool_calls] %d 个' % len(tool_calls))
    return 0


if __name__ == '__main__':
    sys.exit(main())
