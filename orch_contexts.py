# -*- coding: utf-8 -*-
"""orch_contexts.py —— 管理 agent 任务的对话历史归档

用户的话：「每一个对话的清理可以在面板那里专门是一个栏。
可以让用户点进去看，也可以执行清理任务。」

这个文件是**命令行版**（面板版以后再加）。
归档由 orch_agent.py 的 archive_context() 在任务结束时写入：

    ~/.dsh/orch-contexts/<job_id>/
      ├─ meta.json      几百字节（列表页只读这个）
      └─ messages.json  完整对话

用法：
    python orch_contexts.py list                    列出所有归档
    python orch_contexts.py list --model deepseek   只看某个模型的
    python orch_contexts.py show <job_id>           打印完整对话
    python orch_contexts.py show <job_id> --json    输出原始 JSON
    python orch_contexts.py rm <job_id>             删一个
    python orch_contexts.py rm --older-than 7d      删 7 天前的
    python orch_contexts.py prune --keep 50         只留最近 50 个
    python orch_contexts.py export <job_id> out.md  导出成可读 markdown
    python orch_contexts.py size                    看总共占多少空间

★ 所有删除都会先列出「要删什么」，加 --yes 才真删。
"""
import argparse
import io
import json
import os
import shutil
import sys
import time

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass


def contexts_root():
    """归档根目录。和 orch_agent._contexts_root() 保持一致。"""
    try:
        import orch_config as _c
        home = _c.DSH_HOME
    except Exception:
        home = os.environ.get('DSH_HOME') or os.path.join(
            os.path.expanduser('~'), '.dsh')
    return os.path.join(home, 'orch-contexts')


def _read_meta(d):
    p = os.path.join(d, 'meta.json')
    if not os.path.exists(p):
        return {}
    try:
        return json.loads(io.open(p, encoding='utf-8').read())
    except Exception:
        return {}


def _dir_size(d):
    total = 0
    for root, dirs, fs in os.walk(d):
        for f in fs:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _fmt_size(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024:
            return '%.1f%s' % (n, unit) if unit != 'B' else '%d%s' % (n, unit)
        n /= 1024.0
    return '%.1fTB' % n


def _age_seconds(meta, d):
    """取「多久以前」。优先用 meta.archived_at，退而用目录 mtime。"""
    ts = None
    a = meta.get('archived_at')
    if a:
        try:
            ts = time.mktime(time.strptime(a, '%Y-%m-%dT%H:%M:%S'))
        except Exception:
            ts = None
    if ts is None:
        try:
            ts = os.path.getmtime(d)
        except OSError:
            ts = time.time()
    return max(0.0, time.time() - ts)


def scan():
    """扫所有归档，返回 [(dir_path, job_id, meta, size, age_s)]，新的在前。"""
    root = contexts_root()
    if not os.path.isdir(root):
        return []
    out = []
    for name in os.listdir(root):
        d = os.path.join(root, name)
        if not os.path.isdir(d):
            continue
        meta = _read_meta(d)
        out.append((d, name, meta, _dir_size(d), _age_seconds(meta, d)))
    out.sort(key=lambda x: x[4])       # age 小的（新的）在前
    return out


def parse_age(s):
    """'7d' → 7*86400；'12h' → 12*3600；'30m'；纯数字 = 天"""
    s = (s or '').strip().lower()
    if not s:
        return None
    unit = s[-1]
    num = s[:-1] if unit.isalpha() else s
    try:
        v = float(num)
    except ValueError:
        return None
    mult = {'d': 86400, 'h': 3600, 'm': 60, 's': 1}.get(unit, 86400)
    return v * mult


# ---------------------------------------------------------------- list

def cmd_list(args):
    rows = scan()
    if args.model:
        rows = [r for r in rows
                if args.model.lower() in str(r[2].get('model', '')).lower()]
    if args.older_than:
        sec = parse_age(args.older_than)
        if sec:
            rows = [r for r in rows if r[4] >= sec]
            print('（只列超过 %s 的）' % args.older_than)

    if not rows:
        print('没有归档。（跑过任务后会自动出现在这里）')
        return 0

    print('%-14s %-24s %-19s %8s %6s %-13s %s'
          % ('job_id', '模型', '归档时间', '大小', '轮数', '结论', '任务'))
    print('-' * 130)
    total = 0
    for d, jid, meta, size, age in rows[:args.limit]:
        total += size
        print('%-14s %-24s %-19s %8s %6s %-13s %s'
              % (jid[:14],
                 str(meta.get('model', '?'))[:24],
                 str(meta.get('archived_at', '?'))[:19],
                 _fmt_size(size),
                 meta.get('rounds', '?'),
                 str(meta.get('conclusion') or '-')[:13],
                 str(meta.get('task_preview', ''))[:40]))
    if len(rows) > args.limit:
        print('... 还有 %d 个（用 --limit 看更多）' % (len(rows) - args.limit))

    all_size = sum(r[3] for r in rows)
    print('-' * 130)
    print('共 %d 个，%s' % (len(rows), _fmt_size(all_size)))
    print()
    print('看一个: python orch_contexts.py show <job_id>')
    print('删一个: python orch_contexts.py rm <job_id>')
    return 0


# ---------------------------------------------------------------- show

def _render_messages(msgs, show_tools=True):
    """把 messages 渲染成人能读的样子。"""
    out = []
    for i, m in enumerate(msgs):
        role = m.get('role') or '?'
        content = m.get('content') or ''
        tcs = m.get('tool_calls') or []
        if role == 'system':
            out.append('── [%d] system ──' % i)
            out.append(content)
        elif role == 'user':
            out.append('── [%d] 用户 ──' % i)
            out.append(content)
        elif role == 'assistant':
            out.append('── [%d] 模型 ──' % i)
            if content:
                out.append(content)
            if show_tools:
                for tc in tcs:
                    fn = (tc.get('function') or {})
                    out.append('  → 工具调用: %s(%s)'
                               % (fn.get('name'),
                                  str(fn.get('arguments'))[:200]))
        elif role == 'tool':
            if show_tools:
                out.append('── [%d] 工具结果 (%s) ──'
                           % (i, m.get('tool_call_id', '?')))
                out.append('  ' + str(content)[:500].replace('\n', '\n  '))
        else:
            out.append('── [%d] %s ──' % (i, role))
            out.append(str(content)[:400])
        out.append('')
    return '\n'.join(out)


def cmd_show(args):
    rows = scan()
    hit = [r for r in rows if r[1] == args.job_id or r[1].startswith(args.job_id)]
    if not hit:
        print('找不到 %r 这个归档。用 list 看看有哪些。' % args.job_id)
        return 2
    d, jid, meta, size, age = hit[0]

    if args.json:
        p = os.path.join(d, 'messages.json')
        if os.path.exists(p):
            sys.stdout.write(io.open(p, encoding='utf-8').read())
        return 0

    print('=' * 70)
    print('  %s' % jid)
    print('=' * 70)
    for k in ('model', 'provider', 'workdir', 'stop_reason', 'rounds',
              'seconds', 'tokens', 'conclusion', 'messages_count',
              'messages_bytes', 'archived_at'):
        v = meta.get(k)
        if v is not None:
            print('  %-18s %s' % (k, str(v)[:70]))
    print('=' * 70)
    print()

    p = os.path.join(d, 'messages.json')
    if not os.path.exists(p):
        print('★ messages.json 不见了（目录还在，可能被删了一半）')
        return 1
    try:
        data = json.loads(io.open(p, encoding='utf-8').read())
    except Exception as e:
        print('★ messages.json 解析失败: %s' % str(e)[:120])
        return 1
    msgs = data.get('messages') or []
    print('共 %d 条消息' % len(msgs))
    print()
    print(_render_messages(msgs, show_tools=not args.no_tools))
    return 0


# ---------------------------------------------------------------- rm / prune

def _confirm(prompt, yes):
    if yes:
        return True
    try:
        ans = input(prompt + ' [y/N] ').strip().lower()
    except EOFError:
        return False
    return ans in ('y', 'yes')


def cmd_rm(args):
    rows = scan()
    targets = []

    if args.job_id:
        hit = [r for r in rows
               if r[1] == args.job_id or r[1].startswith(args.job_id)]
        if not hit:
            print('找不到 %r' % args.job_id)
            return 2
        targets = hit[:1]
    elif args.older_than:
        sec = parse_age(args.older_than)
        if not sec:
            print('看不懂 --older-than %r（用 7d / 12h / 30m）' % args.older_than)
            return 2
        targets = [r for r in rows if r[4] >= sec]
    else:
        print('要么给 <job_id>，要么给 --older-than')
        return 2

    if not targets:
        print('没有要删的。')
        return 0

    print('要删 %d 个：' % len(targets))
    for d, jid, meta, size, age in targets:
        print('  %-14s %8s  %s'
              % (jid[:14], _fmt_size(size),
                 str(meta.get('task_preview', ''))[:50]))
    total = sum(r[3] for r in targets)
    print('合计 %s' % _fmt_size(total))

    if not _confirm('\n确认删除？', args.yes):
        print('取消。')
        return 0

    ok = 0
    for d, jid, meta, size, age in targets:
        try:
            shutil.rmtree(d)
            ok += 1
        except Exception as e:
            # 不静默 —— 删不掉必须说
            sys.stderr.write('  ★ 删不掉 %s: %s\n' % (jid, str(e)[:100]))
    print('删了 %d / %d 个' % (ok, len(targets)))
    return 0 if ok == len(targets) else 1


def cmd_prune(args):
    """只留最近 N 个，其余删掉。"""
    rows = scan()
    keep = max(0, args.keep)
    if len(rows) <= keep:
        print('只有 %d 个归档（阈值 %d），不用清。' % (len(rows), keep))
        return 0
    targets = rows[keep:]
    print('保留最近 %d 个，要删 %d 个：' % (keep, len(targets)))
    for d, jid, meta, size, age in targets[:20]:
        days = age / 86400.0
        print('  %-14s %8s  %.1f 天前  %s'
              % (jid[:14], _fmt_size(size), days,
                 str(meta.get('task_preview', ''))[:40]))
    if len(targets) > 20:
        print('  ... 还有 %d 个' % (len(targets) - 20))
    total = sum(r[3] for r in targets)
    print('合计 %s' % _fmt_size(total))

    if not _confirm('\n确认删除？', args.yes):
        print('取消。')
        return 0

    ok = 0
    for d, jid, meta, size, age in targets:
        try:
            shutil.rmtree(d)
            ok += 1
        except Exception as e:
            sys.stderr.write('  ★ 删不掉 %s: %s\n' % (jid, str(e)[:100]))
    print('删了 %d / %d 个' % (ok, len(targets)))
    return 0 if ok == len(targets) else 1


# ---------------------------------------------------------------- export

def cmd_export(args):
    rows = scan()
    hit = [r for r in rows if r[1] == args.job_id or r[1].startswith(args.job_id)]
    if not hit:
        print('找不到 %r' % args.job_id)
        return 2
    d, jid, meta, size, age = hit[0]
    p = os.path.join(d, 'messages.json')
    if not os.path.exists(p):
        print('★ messages.json 不见了')
        return 1
    data = json.loads(io.open(p, encoding='utf-8').read())
    msgs = data.get('messages') or []

    lines = ['# 任务回顾：%s' % jid, '']
    lines.append('| 项 | 值 |')
    lines.append('|---|---|')
    for k in ('model', 'provider', 'workdir', 'rounds', 'seconds',
              'stop_reason', 'conclusion', 'archived_at'):
        v = meta.get(k)
        if v is not None:
            lines.append('| %s | `%s` |' % (k, str(v)[:120]))
    lines.append('| 消息数 | %d |' % len(msgs))
    lines.append('')
    lines.append('---')
    lines.append('')
    lines.append(_render_messages(msgs, show_tools=not args.no_tools))

    out = args.out or (jid + '.md')
    io.open(out, 'w', encoding='utf-8', newline='\n').write('\n'.join(lines))
    print('导出到 %s（%d 条消息）' % (out, len(msgs)))
    return 0


# ---------------------------------------------------------------- size

def cmd_size(args):
    rows = scan()
    if not rows:
        print('没有归档。')
        return 0
    total = sum(r[3] for r in rows)
    print('共 %d 个归档，合计 %s' % (len(rows), _fmt_size(total)))
    # 按模型分
    by = {}
    for d, jid, meta, size, age in rows:
        m = str(meta.get('model', '?'))
        a = by.setdefault(m, [0, 0])
        a[0] += 1
        a[1] += size
    print()
    print('%-30s %6s %10s' % ('模型', '个数', '占用'))
    print('-' * 50)
    for m, (n, sz) in sorted(by.items(), key=lambda x: -x[1][1]):
        print('%-30s %6d %10s' % (m[:30], n, _fmt_size(sz)))
    return 0


def main():
    ap = argparse.ArgumentParser(
        description='管理 agent 任务的对话历史归档')
    sub = ap.add_subparsers(dest='cmd')

    p = sub.add_parser('list', help='列出所有归档')
    p.add_argument('--model', default='', help='只看某个模型（子串匹配）')
    p.add_argument('--older-than', default='', help='只看超过这么久的（7d）')
    p.add_argument('--limit', type=int, default=50)
    p.set_defaults(func=cmd_list)

    p = sub.add_parser('show', help='打印完整对话')
    p.add_argument('job_id')
    p.add_argument('--json', action='store_true', help='输出原始 JSON')
    p.add_argument('--no-tools', action='store_true',
                   help='不显示工具调用和结果（只看对话）')
    p.set_defaults(func=cmd_show)

    p = sub.add_parser('rm', help='删一个 / 删一批')
    p.add_argument('job_id', nargs='?')
    p.add_argument('--older-than', default='', help='删超过这么久的（7d）')
    p.add_argument('--yes', action='store_true', help='不问，直接删')
    p.set_defaults(func=cmd_rm)

    p = sub.add_parser('prune', help='只留最近 N 个')
    p.add_argument('--keep', type=int, default=50)
    p.add_argument('--yes', action='store_true')
    p.set_defaults(func=cmd_prune)

    p = sub.add_parser('export', help='导出成可读 markdown')
    p.add_argument('job_id')
    p.add_argument('out', nargs='?')
    p.add_argument('--no-tools', action='store_true')
    p.set_defaults(func=cmd_export)

    p = sub.add_parser('size', help='看总占用（按模型分）')
    p.set_defaults(func=cmd_size)

    a = ap.parse_args()
    if not getattr(a, 'func', None):
        ap.print_help()
        return 1
    return a.func(a)


if __name__ == '__main__':
    sys.exit(main())
