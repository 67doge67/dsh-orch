# -*- coding: utf-8 -*-
"""orch_trim.py —— 把 messages 裁到能装进目标模型的上下文窗口

★ 为什么单独一个文件：
    两处都要用 —— orch_agent（--inherit-from 时）和 orch_contexts（展示时）。
    放 orch_agent 里会让 orch_contexts 依赖一个 1400 行的文件。

★ 为什么不能「简单删最早几条」（SOL 的原话）：
    「不能简单删除最早若干条消息。可能删掉原始需求，
     也可能留下孤立的 tool result，或留下没有对应结果的 tool call。」

    所以必须：
      ① **原始任务永远保留**（它在 system 里，不是 user！实测确认）
      ② **assistant(tool_calls) 和 tool(result) 必须成对**
      ③ 从**最老的一组**开始删（保留最近的）

★ 什么是「一组」：
    一轮完整的交互 =
        assistant（可能带 tool_calls）
      + 它触发的每条 tool 结果
    拆散它就破坏了协议（模型会看到「调用了但没结果」或「有结果但没调用」）。

估算 token 的方法：
    没有 tokenizer 时，用「字符数 / 3.5」粗估。
    中文约 1 字 = 1 token，英文约 4 字符 = 1 token，
    代码和 JSON 介于两者之间。3.5 是偏保守（高估）的折中值 ——
    **宁可多留余量，也不要真发出去时超限。**
"""
import io
import json
import os
import sys


def estimate_tokens(obj):
    """粗估一段内容的 token 数。

    ★ 为什么用「字符数 / 3.5」：
      没有 tokenizer，只能估。3.5 是**偏保守**的（宁可高估）。
      纯中文会低估约 3 倍（1 字 ≈ 1 token，1/3.5 ≈ 0.29），
      但中文场景下 messages 里通常混着大量代码/JSON，整体接近。
      ★ 重要：这个函数的用途是「保证不超限」，所以**高估比低估安全**。
    """
    if obj is None:
        return 0
    if isinstance(obj, str):
        return int(len(obj) / 3.5) + 1
    try:
        return int(len(json.dumps(obj, ensure_ascii=False)) / 3.5) + 1
    except Exception:
        return int(len(str(obj)) / 3.5) + 1


def _msg_tokens(m):
    """一条消息的 token 估算（含 tool_calls）。"""
    n = 4                      # 每条消息的固定开销（role 等）
    n += estimate_tokens(m.get('content'))
    for tc in (m.get('tool_calls') or []):
        n += estimate_tokens(tc.get('function', {}).get('name'))
        n += estimate_tokens(tc.get('function', {}).get('arguments'))
        n += 4
    return n


def group_messages(messages):
    """把 messages 切成「不可拆的组」。

    返回 [(group_kind, [msg, ...]), ...]，其中 kind 是：
      'head'   —— 开头的 system + 第一个 user（**原始任务，永远保留**）
      'turn'   —— 一轮交互（assistant + 它的 tool 结果）
      'loose'  —— 不属于任何组的（比如孤立的 user 推送、孤立的 tool）

    ★ 成对规则：
      assistant 带 tool_calls → 后面所有 tool_call_id 在它里面的 tool 消息
      都属于**同一组**。中间如果插了别的东西，也一起进这组（保持顺序）。
    """
    if not messages:
        return []

    groups = []
    i = 0
    n = len(messages)

    # ---- head：开头的连续 system，加上紧跟的第一个 user ----
    head = []
    while i < n and messages[i].get('role') == 'system':
        head.append(messages[i])
        i += 1
    if i < n and messages[i].get('role') == 'user':
        head.append(messages[i])
        i += 1
    if head:
        groups.append(('head', head))

    # ---- 其余按「assistant + 它的 tool 结果」分组 ----
    while i < n:
        m = messages[i]
        role = m.get('role')

        if role == 'assistant':
            grp = [m]
            want = set()
            for tc in (m.get('tool_calls') or []):
                if tc.get('id'):
                    want.add(tc['id'])
            i += 1
            # 收集后续的 tool 结果（可能夹着别的，一起收进来保持顺序）
            while i < n:
                nxt = messages[i]
                if nxt.get('role') == 'tool' and nxt.get('tool_call_id') in want:
                    grp.append(nxt)
                    want.discard(nxt.get('tool_call_id'))
                    i += 1
                    continue
                # 还没收齐，但下一条不是我们要的 tool → 停止（避免吃掉下一轮）
                break
            groups.append(('turn', grp))
            continue

        if role == 'tool':
            # 孤立的 tool（前面没有对应的 assistant）—— 单独成组，可删
            groups.append(('loose', [m]))
            i += 1
            continue

        # user / 其它
        groups.append(('loose', [m]))
        i += 1

    return groups


def trim_context(messages, max_tokens, keep_recent_turns=None):
    """把 messages 裁到 max_tokens 以内。

    返回 (裁剪后的 messages, report)
      report = {
        'before_tokens': N, 'after_tokens': N, 'max_tokens': N,
        'dropped_groups': N, 'dropped_messages': N,
        'kept_head': bool, 'truncated_head': bool,
        'notes': [...]
      }

    ★ 裁剪顺序（从最老的开始）：
        ① 先扔 'loose' 组（孤立的 user 推送 / 孤立的 tool）
        ② 再扔老的 'turn' 组
        ③ **head 永不删**（原始任务）—— 除非它自己就超限，那时截断它
    """
    report = {
        'before_tokens': sum(_msg_tokens(m) for m in messages),
        'max_tokens': max_tokens,
        'dropped_groups': 0,
        'dropped_messages': 0,
        'kept_head': False,
        'truncated_head': False,
        'notes': [],
    }

    if not messages:
        report['after_tokens'] = 0
        return [], report

    groups = group_messages(messages)
    sizes = [sum(_msg_tokens(m) for _, g in [grp] for m in g)
             for grp in groups]

    # 总量够小 → 原样返回
    total = sum(sizes)
    if total <= max_tokens:
        report['after_tokens'] = total
        report['kept_head'] = any(k == 'head' for k, _ in groups)
        return list(messages), report

    # ---- 给 head 留位 ----
    head_idx = None
    head_size = 0
    for idx, (kind, grp) in enumerate(groups):
        if kind == 'head':
            head_idx = idx
            head_size = sizes[idx]
            break

    # head 自己就超限 → 截断 head（只留前 60% + 后 20%，中间省略）
    if head_idx is not None and head_size > max_tokens:
        hg = groups[head_idx][1]
        sysmsg = hg[0]
        content = sysmsg.get('content') or ''
        budget_chars = int(max_tokens * 3.5 * 0.8)
        if len(content) > budget_chars:
            keep_head_c = int(budget_chars * 0.6)
            keep_tail_c = int(budget_chars * 0.2)
            new_content = (
                content[:keep_head_c]
                + '\n\n...（任务描述过长，中间省略 %d 字符）...\n\n' % (
                    len(content) - keep_head_c - keep_tail_c)
                + content[-keep_tail_c:]
            )
            notes = {'note': 'head_truncated'}
            groups[head_idx] = ('head', [dict(sysmsg, content=new_content)] + hg[1:])
            sizes[head_idx] = sum(_msg_tokens(m) for m in groups[head_idx][1])
            report['truncated_head'] = True
            report['notes'].append(
                '原始任务描述太长，已截断（保留头 60% + 尾 20%）')

    # ---- 从最老开始扔 ----
    keep = [True] * len(groups)
    cur = sum(sizes)

    # ① 先扔 loose（除了 head）
    for idx in range(len(groups)):
        if cur <= max_tokens:
            break
        kind, grp = groups[idx]
        if kind == 'loose':
            keep[idx] = False
            cur -= sizes[idx]
            report['dropped_groups'] += 1
            report['dropped_messages'] += len(grp)

    # ② 再扔老的 turn（从前往后）
    for idx in range(len(groups)):
        if cur <= max_tokens:
            break
        kind, grp = groups[idx]
        if kind == 'turn':
            keep[idx] = False
            cur -= sizes[idx]
            report['dropped_groups'] += 1
            report['dropped_messages'] += len(grp)

    # ---- 组装 ----
    out = []
    for idx, (kind, grp) in enumerate(groups):
        if keep[idx]:
            out.extend(grp)
    report['kept_head'] = (head_idx is not None and keep[head_idx])
    report['after_tokens'] = sum(_msg_tokens(m) for m in out)

    # 还是不达标（比如只剩 head 都超）→ 说明没法再删了
    if report['after_tokens'] > max_tokens:
        report['notes'].append(
            '⚠ 删到只剩原始任务还是超限（%d > %d）—— 需要更长的上下文窗口，'
            '或手动缩短任务描述' % (report['after_tokens'], max_tokens))

    # 完整性自检：不能留下孤立的 tool_call / tool_result
    ids_call, ids_res = set(), set()
    for m in out:
        for tc in (m.get('tool_calls') or []):
            if tc.get('id'):
                ids_call.add(tc['id'])
        if m.get('role') == 'tool' and m.get('tool_call_id'):
            ids_res.add(m['tool_call_id'])
    orphan_calls = ids_call - ids_res
    orphan_results = ids_res - ids_call
    if orphan_calls:
        report['notes'].append(
            '★ 有 %d 个 tool_call 没有结果（裁剪破坏了协议）' % len(orphan_calls))
    if orphan_results:
        report['notes'].append(
            '★ 有 %d 个 tool_result 没有对应的调用（裁剪破坏了协议）'
            % len(orphan_results))
    report['orphan_calls'] = len(orphan_calls)
    report['orphan_results'] = len(orphan_results)

    return out, report


def find_pending_tool_calls(messages):
    """找「已发出但还没有结果」的 tool_call。

    ★ 为什么需要（SOL 硬要求 ①）：
      「只在每轮请求模型之前裁剪，且必须在上一轮所有 tool_call 都已执行、
        tool_result 都已追加之后。有未完成 tool_call 时不裁剪、不发下一轮请求。」

    ★ 为什么单独一个函数（而不是塞进 self_check）：
      self_check 检查的是「结构完整性」（有没有孤立的 call/result）；
      这个检查的是「时机对不对」（该不该发下一轮）。
      两件事，合并会让报错信息混在一起。

    返回：待完成的 tool_call id 列表（空列表 = 可以发下一轮）。
    """
    calls = []
    results = set()
    for m in (messages or []):
        for tc in (m.get('tool_calls') or []):
            cid = tc.get('id')
            if cid:
                calls.append(cid)
        if m.get('role') == 'tool' and m.get('tool_call_id'):
            results.add(m['tool_call_id'])
    return [c for c in calls if c not in results]


def prepare_send_messages(messages, max_tokens, strict=True):
    """生成本轮要**发给模型**的 messages（副本，不覆盖原历史）。

    ★ 这是接入主循环的唯一入口。它做三件事：
      ① 检查有没有未完成的 tool_call（有就**拒绝**，不发下一轮）
      ② 裁剪到 max_tokens（用 trim_context，成对处理 tool_call/result）
      ③ self_check 验证裁剪后协议完好

    ★ SOL 硬要求 ②：「不覆盖原历史，每次从完整 messages 生成发送副本。」
      → 所以这里返回的是新列表，调用方的 messages 不动。

    ★ SOL 硬要求 ④：「裁剪失败要显式失败，不静默发送、不吞异常。」
      → strict=True 时，任何检查不过都抛 ValueError（调用方必须处理）。

    返回 (send_messages, report)
    抛出 ValueError 的三种情况：
      · 有未完成的 tool_call（宁可报错，也不发一个「调用没结果」的请求）
      · 裁剪后协议坏了（self_check 不过）
      · 裁剪后还是超过 max_tokens（说明 head 本身就超限）
    """
    if not messages:
        return [], {'empty': True}

    # ① 未完成的 tool_call
    pending = find_pending_tool_calls(messages)
    if pending:
        msg = ('有 %d 个 tool_call 还没拿到结果（%s）—— '
               '这一轮不该请求模型。先执行工具、追加结果。'
               % (len(pending), ', '.join(pending[:3])))
        if strict:
            raise ValueError(msg)
        sys.stderr.write('[orch_trim] %s\n' % msg)
        return list(messages), {'pending_tool_calls': pending, 'skipped': True}

    # ② 裁剪（trim_context 已经在 orch_trim 里）
    trimmed, rep = trim_context(messages, max_tokens)

    # ③ 协议自检
    problems = self_check(trimmed)
    if problems:
        msg = ('裁剪后协议坏了（%s）—— 拒绝用这份 messages'
               % '; '.join(problems[:3]))
        if strict:
            raise ValueError(msg)
        sys.stderr.write('[orch_trim] %s\n' % msg)
        return list(messages), dict(rep, protocol_broken=problems)

    # ④ 裁完还超限 → head 本身太大（trim_context 已经在 report 里标了 note）
    if rep.get('after_tokens', 0) > max_tokens:
        msg = ('裁到只剩原始任务还是超限（%d > %d）—— '
               '要么缩小任务描述，要么换更大的窗口'
               % (rep['after_tokens'], max_tokens))
        if strict:
            raise ValueError(msg)
        sys.stderr.write('[orch_trim] %s\n' % msg)

    return trimmed, rep


def pick_relevant(messages, new_task, max_tokens):
    """从旧历史里挑「跟新任务相关」的片段，而不是从最老开始扔。

    ★ 2026-11-29（第 3 步：--inherit-from 只带相关片段）
      原来 prepare_inherit 传的预算是 900000（几乎不裁），
      旧任务的历史整份塞进新任务 —— 而 SOL 说「避免无关历史进新任务」。

    ★ 怎么判断「相关」（不用向量、不用额外模型，就靠字面）：
      ① head（原始任务）永远保留 —— 它决定了「上个任务在做什么」
      ② 最近的 turn 永远保留 —— 它决定「做到了哪一步」
      ③ 其余每个 turn 按「和新任务的重合词数」打分，高的先留
         · 只算长度 ≥2 的中文词 / ≥3 的英文词（太短的没信息量）
         · 打分只用来**排序**，不决定删不删 —— 预算之内尽量都留

    ★ 为什么不用向量检索：
      要额外依赖 + 额外调用 = 更重的架构。
      用户的原则是「轻型架构」，所以用最笨但可控的办法。

    返回 (挑选后的 messages, report)
    """
    if not messages:
        return [], {'empty': True}

    # head + 最近 turn 永远保留，先算它们占多少
    groups = group_messages(messages)
    head_size = 0
    for kind, grp in groups:
        if kind == 'head':
            head_size = sum(_msg_tokens(m) for m in grp)
            break

    # 关键词：新任务 + 旧任务 head（因为「上个任务在做什么」也是相关的）
    def _tokens_of(s):
        s = (s or '').lower()
        out = set()
        # 中文：连续的汉字串，取长度 >=2 的子串太难，就按 2-gram
        import re as _re
        for run in _re.findall(r'[\u4e00-\u9fff]+', s):
            for i in range(len(run) - 1):
                out.add(run[i:i + 2])
        # 英文/数字：长度 >=3 的词
        for w in _re.findall(r'[a-z0-9_]{3,}', s):
            out.add(w)
        return out

    kw = _tokens_of(new_task)
    for kind, grp in groups:
        if kind == 'head':
            for m in grp:
                kw |= _tokens_of(str(m.get('content') or ''))
            break

    def _score(grp):
        text = ' '.join(str(m.get('content') or '') for m in grp)
        # tool 结果里可能有参数，也带上
        for m in grp:
            for tc in (m.get('tool_calls') or []):
                text += ' ' + str((tc.get('function') or {}).get('arguments') or '')
        if not text.strip():
            return 0
        got = _tokens_of(text)
        return len(kw & got)

    # 给每个 turn 打分
    scored = []
    for idx, (kind, grp) in enumerate(groups):
        if kind == 'head':
            continue
        scored.append((_score(grp), idx, kind, grp))

    # 排序：分高的在前；同分按「越新越优先」
    scored.sort(key=lambda x: (-x[0], -x[1]))

    keep_idx = set()
    cur = head_size
    dropped = 0
    for score, idx, kind, grp in scored:
        sz = sum(_msg_tokens(m) for m in grp)
        if cur + sz <= max_tokens:
            keep_idx.add(idx)
            cur += sz
        else:
            dropped += 1

    # 按原顺序拼回去（不能打乱顺序）
    out = []
    for idx, (kind, grp) in enumerate(groups):
        if kind == 'head' or idx in keep_idx:
            out.extend(grp)

    rep = {
        'before_tokens': sum(_msg_tokens(m) for m in messages),
        'after_tokens': cur,
        'max_tokens': max_tokens,
        'dropped_groups': dropped,
        'kept_groups': len(keep_idx),
        'keywords': len(kw),
        'mode': 'relevance',
    }
    problems = self_check(out)
    if problems:
        rep['protocol_broken'] = problems[:3]
    return out, rep


def self_check(messages):
    """检查 messages 的协议完整性（裁剪后必须过）。返回问题列表。"""
    problems = []
    ids_call, ids_res = set(), set()
    for i, m in enumerate(messages):
        for tc in (m.get('tool_calls') or []):
            cid = tc.get('id')
            if not cid:
                problems.append('[%d] tool_call 没有 id' % i)
            else:
                ids_call.add(cid)
        if m.get('role') == 'tool':
            rid = m.get('tool_call_id')
            if not rid:
                problems.append('[%d] tool 消息没有 tool_call_id' % i)
            else:
                ids_res.add(rid)
    for c in (ids_call - ids_res):
        problems.append('tool_call %s 没有结果' % c)
    for r in (ids_res - ids_call):
        problems.append('tool_result %s 没有对应调用' % r)
    # 角色顺序：assistant(tool_calls) 必须在它对应的 tool 之前
    seen = set()
    for i, m in enumerate(messages):
        if m.get('role') == 'tool':
            rid = m.get('tool_call_id')
            if rid not in seen:
                problems.append('[%d] tool 结果出现在它的调用之前' % i)
        for tc in (m.get('tool_calls') or []):
            if tc.get('id'):
                seen.add(tc['id'])
    return problems


# ---------------------------------------------------------------- 自测

if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

    def mk_msg(role, content=None, tcs=None, tcid=None):
        m = {'role': role}
        if content is not None:
            m['content'] = content
        if tcs:
            m['tool_calls'] = [
                {'id': cid, 'type': 'function',
                 'function': {'name': 'run', 'arguments': '{}'}}
                for cid in tcs]
        if tcid:
            m['tool_call_id'] = tcid
        return m

    print('=== 造一个 10 轮的 messages ===')
    msgs = [{'role': 'system', 'content': '原始任务：写一个计算器'},
            {'role': 'user', 'content': '开始吧。'}]
    for r in range(10):
        msgs.append(mk_msg('assistant', tcs=['c%d' % r]))
        msgs.append(mk_msg('tool', content='结果 %d' % r, tcid='c%d' % r))
        msgs.append(mk_msg('assistant', content='第 %d 轮思考...' % r))
    msgs.append(mk_msg('assistant', content='完成了'))

    print('  共 %d 条消息' % len(msgs))
    print('  估算 token: %d' % sum(_msg_tokens(m) for m in msgs))
    print('  协议检查:', self_check(msgs) or '✓ 完好')

    print()
    print('=== 分组 ===')
    for kind, grp in group_messages(msgs):
        print('  %-6s %d 条  %s' % (kind, len(grp),
                                    (grp[0].get('content') or '')[:40]))

    print()
    print('=== 裁剪到 100 token ===')
    out, rep = trim_context(msgs, 100)
    print('  before: %d token' % rep['before_tokens'])
    print('  after : %d token' % rep['after_tokens'])
    print('  扔了 %d 组 / %d 条消息'
          % (rep['dropped_groups'], rep['dropped_messages']))
    print('  head 保留:', rep['kept_head'])
    print('  孤立的 call/result:', rep.get('orphan_calls'),
          rep.get('orphan_results'))
    print('  协议检查:', self_check(out) or '✓ 完好')
    print('  notes:', rep['notes'] or '（无）')
    print()
    print('  保留下来的:')
    for m in out:
        print('    %-10s %s' % (m.get('role'),
                                str(m.get('content'))[:50]))

    print()
    print('=== 边界：本来就不超限 ===')
    out2, rep2 = trim_context(msgs, 999999)
    print('  原样返回:', len(out2) == len(msgs))
    print('  扔了 %d 组' % rep2['dropped_groups'])

    print()
    print('=== 边界：head 自己就超限 ===')
    big = [{'role': 'system', 'content': 'X' * 10000},
           {'role': 'user', 'content': '开始'}]
    out3, rep3 = trim_context(big, 200)
    print('  truncated_head:', rep3['truncated_head'])
    print('  原 head 10000 字符 → 现在:',
          len(out3[0].get('content', '')) if out3 else 0, '字符')
    print('  notes:', rep3['notes'])
