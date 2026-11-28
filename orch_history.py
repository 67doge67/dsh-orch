# -*- coding: utf-8 -*-
r"""orch_history.py —— 把「我用过多少次」从本地痕迹里统计出来

## 为什么有这个工具

外部评审（GPT-6.2 Astra）对整个仓库的总结是：

  「整体看，dsh-orch 是个思路实用、工程意识不错，但当前仍**偏早期**的
    多模型编排插件。」

「偏早期」的客观依据之一是 **0 star / 0 fork / 没人用过**。

但**我们自己在用** —— 只是那些使用痕迹散在三个文件里，
外人看不到，我们自己也说不清「到底用了多少次」。

## 它读什么（都是本机真实痕迹，不联网、不伪造）

    ~/.dsh/llm-usage.log        每次调模型的记录（时间/厂商/模型/token）
    ~/.dsh/orch-status.json     每次交付的执行状态（kind/model/status）
    ~/.dsh/orch-judgments.jsonl 每次判定的分类记录（task_class/覆盖率）

## 它输出什么

    · 用了多少天、多少次模型调用、多少 token
    · 哪些模型、哪些厂商
    · 交付任务里三态的分布（pass / fail / unverified）
    · 判定记录里任务类型的分布

## 用法

    python orch_history.py                    # 人读
    python orch_history.py --json             # 机器读
    python orch_history.py --out history.md   # 写成 markdown（可贴进仓库）
    python orch_history.py --days 7           # 只看最近 7 天

## 它不做什么

    · **不上传任何东西**（只读本机文件，只写你指定的 --out）
    · 不伪造记录（读不到就明说「没有记录」）
    · 不把任务原文贴出来（那是你的隐私 —— 只统计数量，不打印 task 字段）
"""
import argparse
import io
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HOME = os.environ.get('DSH_HOME') or os.path.join(
    os.path.expanduser('~'), '.dsh')

USAGE = os.path.join(HOME, 'llm-usage.log')
STATUS = os.path.join(HOME, 'orch-status.json')
JUDGE = os.path.join(HOME, 'orch-judgments.jsonl')


def read_usage():
    """读 llm-usage.log（每行一个 JSON）。返回 (记录列表, 是否读到)。"""
    if not os.path.exists(USAGE):
        return [], False
    out = []
    for line in io.open(USAGE, encoding='utf-8', errors='ignore'):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out, True


def read_status():
    """读 orch-status.json（tasks + finished_recent）。"""
    if not os.path.exists(STATUS):
        return [], False
    try:
        d = json.load(io.open(STATUS, encoding='utf-8'))
    except Exception:
        return [], True
    runs = []
    for k, v in (d.get('tasks') or {}).items():
        runs.append(v)
    runs.extend(d.get('finished_recent') or [])
    return runs, True


def read_judgments():
    """读 orch-judgments.jsonl。"""
    if not os.path.exists(JUDGE):
        return [], False
    out = []
    for line in io.open(JUDGE, encoding='utf-8', errors='ignore'):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out, True


def parse_ts(s):
    """容错解析时间戳（几种格式都试）。"""
    if not s:
        return None
    s = str(s).strip().replace('T', ' ')
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            return datetime.strptime(s[:len(fmt) + 2], fmt)
        except Exception:
            continue
    try:
        return datetime.fromisoformat(str(s))
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description='统计本机的 orch 使用痕迹')
    ap.add_argument('--json', action='store_true', help='机器读')
    ap.add_argument('--out', default=None, help='写成 markdown 到哪个文件')
    ap.add_argument('--days', type=int, default=0,
                    help='只看最近 N 天（0 = 全部）')
    a = ap.parse_args()

    usage, has_usage = read_usage()
    runs, has_status = read_status()
    judges, has_judge = read_judgments()

    # ---- 时间过滤 ----
    cutoff = None
    if a.days > 0:
        cutoff = datetime.now() - timedelta(days=a.days)

    def keep(s):
        t = parse_ts(s)
        if t is None:
            return True          # 解析不了就留着
        return cutoff is None or t >= cutoff

    usage = [u for u in usage if keep(u.get('at'))]
    runs = [r for r in runs if keep(r.get('finished') or r.get('started')
                                    or r.get('at'))]
    judges = [j for j in judges if keep(j.get('ts'))]

    # ---- 统计 ----
    models = Counter()
    providers = Counter()
    tok_in = tok_out = 0
    days = set()
    for u in usage:
        models[u.get('model') or '?'] += 1
        providers[u.get('provider') or '?'] += 1
        try:
            tok_in += int(u.get('in') or 0)
            tok_out += int(u.get('out') or 0)
        except Exception:
            pass
        t = parse_ts(u.get('at'))
        if t:
            days.add(t.strftime('%Y-%m-%d'))

    kinds = Counter(r.get('kind') or '?' for r in runs)
    # 三态分布（status 字段可能是 verified_pass / verified_fail / ...）
    states = Counter()
    for r in runs:
        s = r.get('status') or r.get('state') or '?'
        # 把 'verified_pass' / 'pass' 归成一类
        s = str(s)
        if 'pass' in s:
            states['verified_pass'] += 1
        elif 'fail' in s:
            states['verified_fail'] += 1
        elif 'unverified' in s:
            states['unverified'] += 1
        elif 'error' in s:
            states['error'] += 1
        else:
            states[s] += 1

    classes = Counter(j.get('task_class') or '?' for j in judges)
    cov = Counter(j.get('rule_coverage') or '?' for j in judges)

    stats = {
        'home': HOME,
        'has_usage': has_usage,
        'has_status': has_status,
        'has_judge': has_judge,
        'days_active': len(days),
        'first_day': min(days) if days else None,
        'last_day': max(days) if days else None,
        'llm_calls': len(usage),
        'tokens_in': tok_in,
        'tokens_out': tok_out,
        'tokens_total': tok_in + tok_out,
        'models': dict(models.most_common(12)),
        'providers': dict(providers.most_common()),
        'runs': len(runs),
        'run_kinds': dict(kinds.most_common()),
        'run_states': dict(states.most_common()),
        'judgments': len(judges),
        'task_classes': dict(classes.most_common()),
        'rule_coverage': dict(cov.most_common()),
    }

    if a.json:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0

    # ---- markdown ----
    md = []
    md.append('# 本机使用记录（自动统计，不是手写的）\n')
    md.append('> 由 `orch_history.py` 从本机真实痕迹统计得出。')
    md.append('> 数据来源：`~/.dsh/llm-usage.log`、`~/.dsh/orch-status.json`、')
    md.append('> `~/.dsh/orch-judgments.jsonl`。**不上传、不伪造**。\n')
    md.append('> ⚠ **这些记录不分版本** —— 它是这台机器上用这个工具的**全部**调用记录，')
    md.append('> 混着早期版本。所以它证明的是「这个工具在这台机器上被长期用过」，')
    md.append('> 不是「当前这个 commit 被用了 N 次」。\n')

    if not (has_usage or has_status or has_judge):
        md.append('**这台机器上没有 orch 的使用记录**（三个数据文件都不存在）。\n')
        md.append('用过一次之后再看就有了。')
        txt = '\n'.join(md)
        print(txt if not a.out else '')
        if a.out:
            io.open(a.out, 'w', encoding='utf-8', newline='\n').write(txt)
            print('已写 %s' % a.out)
        return 0

    md.append('| 项 | 数值 |')
    md.append('|---|---|')
    md.append('| 使用天数 | **%d 天**%s |' % (
        stats['days_active'],
        '（%s → %s）' % (stats['first_day'], stats['last_day'])
        if stats['first_day'] else ''))
    md.append('| 模型调用次数 | **%d 次** |' % stats['llm_calls'])
    md.append('| token 合计 | **%s**（入 %s / 出 %s） |' % (
        '{:,}'.format(stats['tokens_total']),
        '{:,}'.format(stats['tokens_in']),
        '{:,}'.format(stats['tokens_out'])))
    md.append('')
    if stats['llm_calls']:
        avg = stats['tokens_total'] // max(1, stats['llm_calls'])
        md.append('> **为什么 token 数字这么大**：这是**累计输入**。')
        md.append('> 每次请求都要带完整对话历史（DSH 的机制），')
        md.append('> 所以 %d 次调用的平均输入是 %s token/次 —— 不是重复计数，是每次都重传。'
                  % (stats['llm_calls'], '{:,}'.format(avg)))
    md.append('| 交付任务 | **%d 次** |' % stats['runs'])
    md.append('| 判定记录 | **%d 条** |' % stats['judgments'])
    md.append('')

    if stats['models']:
        md.append('## 用过哪些模型\n')
        md.append('| 模型 | 调用次数 |')
        md.append('|---|---|')
        for m, n in stats['models'].items():
            md.append('| `%s` | %d |' % (m, n))
        md.append('')

    if stats['run_states']:
        md.append('## 交付结果分布（三态）\n')
        md.append('| 状态 | 次数 |')
        md.append('|---|---|')
        for s, n in stats['run_states'].items():
            md.append('| `%s` | %d |' % (s, n))
        md.append('')
        md.append('> ★ 这里只统计 `orch-status.json` **还留着的记录**（有上限），')
        md.append('> 不是全部历史 —— 所以别把「全 pass」当成「从没失败过」。')
        md.append('> ★ `unverified` 和 `verified_fail` 分开计数 ——')
        md.append('> 这正是这个插件的核心设计：「活没干好」和「验收器自己坏了」不是一回事。\n')

    if stats['run_kinds']:
        md.append('## 任务类型\n')
        for k, n in stats['run_kinds'].items():
            md.append('- `%s`：%d 次' % (k, n))
        md.append('')

    if stats['task_classes']:
        md.append('## 判定记录里的任务分类\n')
        for k, n in stats['task_classes'].items():
            md.append('- `%s`：%d 条' % (k, n))
        if stats['rule_coverage']:
            md.append('')
            md.append('规则覆盖率分布：' + '、'.join(
                '`%s` × %d' % (k, v) for k, v in stats['rule_coverage'].items()))
        md.append('')

    md.append('---\n')
    md.append('自己跑一遍（数据只在你机器上）：\n')
    md.append('```bash')
    md.append('python orch_history.py --out my-history.md')
    md.append('```')

    txt = '\n'.join(md)
    if a.out:
        io.open(a.out, 'w', encoding='utf-8', newline='\n').write(txt)
        print('已写 %s（%d 字符）' % (a.out, len(txt)))
        print()
        print(txt[:1500])
    else:
        print(txt)
    return 0


if __name__ == '__main__':
    sys.exit(main())
