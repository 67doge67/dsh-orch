# -*- coding: utf-8 -*-
"""trim_test.py —— 上下文裁剪的测试

★ 为什么这个测试重要（SOL 的原话）：
    「不能简单删除最早若干条消息。可能删掉原始需求，
     也可能留下孤立的 tool result，或留下没有对应结果的 tool call。」

  所以判据是三条：
    ① 原始任务（system）永远在
    ② 裁剪后**没有孤立的 tool_call / tool_result**
    ③ 真的能装进 max_tokens

★ 为什么单独一个文件而不是塞进 tristate.py：
    这块逻辑和「三态判定」是两件事，混在一起以后不好定位。
"""
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PKG, 'python'))

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

import orch_trim as T

FAILED = []
_QUIET = '--json' in sys.argv


def add(name, ok, detail=''):
    if not ok:
        FAILED.append(name)
        if not _QUIET:
            print('  ✗ %-48s %s' % (name, detail))
    elif not _QUIET:
        print('  ✓ %-48s %s' % (name, detail))


def mk(role, content=None, tcs=None, tcid=None):
    m = {'role': role}
    if content is not None:
        m['content'] = content
    if tcs:
        m['tool_calls'] = [{'id': c, 'type': 'function',
                            'function': {'name': 'run', 'arguments': '{}'}}
                           for c in tcs]
    if tcid:
        m['tool_call_id'] = tcid
    return m


def build_rounds(n):
    """造 n 轮：每轮 = assistant(调用) + tool(结果) + assistant(思考)。"""
    msgs = [{'role': 'system', 'content': '原始任务：写一个计算器'},
            {'role': 'user', 'content': '开始吧。'}]
    for r in range(n):
        msgs.append(mk('assistant', tcs=['c%d' % r]))
        msgs.append(mk('tool', content='结果 %d' % r, tcid='c%d' % r))
        msgs.append(mk('assistant', content='第 %d 轮思考' % r))
    msgs.append(mk('assistant', content='完成了'))
    return msgs


def main():
    if not _QUIET:
        print('=' * 72)
        print('  上下文裁剪测试')
        print('=' * 72)
        print()

    # ---------- ① 不超限时原样返回 ----------
    m1 = build_rounds(5)
    out, rep = T.trim_context(m1, 999999)
    add('不超限 → 原样返回（一条不删）',
        len(out) == len(m1) and rep['dropped_groups'] == 0,
        '%d → %d 条' % (len(m1), len(out)))

    # ---------- ② 超限时真的裁下来 ----------
    m2 = build_rounds(30)
    total = rep0 = sum(T._msg_tokens(x) for x in m2)
    out2, rep2 = T.trim_context(m2, 200)
    add('超限 → 真的裁到 budget 内',
        rep2['after_tokens'] <= 200,
        '%d → %d token（budget 200）' % (total, rep2['after_tokens']))
    add('裁剪后的 messages 变少了',
        len(out2) < len(m2),
        '%d → %d 条' % (len(m2), len(out2)))

    # ---------- ③ ★ 原始任务永远保留 ----------
    has_sys = any(m.get('role') == 'system'
                  and '计算器' in str(m.get('content') or '')
                  for m in out2)
    add('★ 原始任务（system）保留了', has_sys,
        'find "计算器" in first system msg' if has_sys else '**任务描述丢了**')
    add('head 标记为保留', rep2['kept_head'])

    # ---------- ④ ★ 没有孤立的 tool_call / tool_result ----------
    probs = T.self_check(out2)
    add('★ 协议完好（无孤立 call/result）', not probs,
        '; '.join(probs[:3]) if probs else 'self_check 通过')
    add('孤立的 tool_call 数 = 0', rep2.get('orphan_calls') == 0,
        'orphan_calls=%s' % rep2.get('orphan_calls'))
    add('孤立的 tool_result 数 = 0', rep2.get('orphan_results') == 0,
        'orphan_results=%s' % rep2.get('orphan_results'))

    # ---------- ⑤ 保留的是「最近的」，不是「最早的」 ----------
    # 最后一轮的特征是 '完成了'，它必须还在
    tail_ok = any('完成了' in str(m.get('content') or '') for m in out2)
    add('保留最后一轮（"完成了"还在）', tail_ok,
        'tail assistant 保留' if tail_ok else '**把结尾删了**')
    # 第一轮思考（'第 0 轮思考'）应该被删掉
    first_gone = not any('第 0 轮思考' in str(m.get('content') or '')
                         for m in out2)
    add('最早的一轮被删掉了（"第 0 轮思考"不在）', first_gone,
        '' if first_gone else '**该删的没删**')

    # ---------- ⑥ head 自己就超限 → 截断 head ----------
    big = [{'role': 'system', 'content': 'X' * 20000},
           {'role': 'user', 'content': '开始'}]
    out3, rep3 = T.trim_context(big, 300)
    add('head 超限 → 标记 truncated_head', rep3['truncated_head'])
    sys_len = len(str(out3[0].get('content') or '')) if out3 else 0
    add('head 被截短了（20000 → 更短）', sys_len < 20000,
        '%d 字符' % sys_len)
    add('head 截断后有 note 说明', bool(rep3['notes']),
        str(rep3['notes'][:1]))
    # 截断后头尾都还在
    c3 = str(out3[0].get('content') or '') if out3 else ''
    add('head 截断后保留了头', c3.startswith('X'))
    add('head 截断后保留了尾', c3.endswith('X'))

    # ---------- ⑦ 边界：空 messages ----------
    out4, rep4 = T.trim_context([], 1000)
    add('空 messages → 返回空，不崩', out4 == [] and rep4['after_tokens'] == 0)

    # ---------- ⑧ 边界：只有 head ----------
    only_head = [{'role': 'system', 'content': '短任务'},
                 {'role': 'user', 'content': '开始'}]
    out5, rep5 = T.trim_context(only_head, 1000)
    add('只有 head → 原样返回', len(out5) == 2)

    # ---------- ⑨ 边界：孤立的 tool（前面没有调用）----------
    orphan = [{'role': 'system', 'content': '任务'},
              {'role': 'tool', 'tool_call_id': 'nope', 'content': '孤儿结果'},
              {'role': 'assistant', 'content': 'x' * 2000}]
    out6, rep6 = T.trim_context(orphan, 200)
    add('孤立 tool → 被当作可删的 loose 组',
        rep6['dropped_groups'] >= 1,
        'dropped %d 组' % rep6['dropped_groups'])

    # ---------- ⑩ 一次多 tool_calls 的轮次不能被拆 ----------
    multi = [{'role': 'system', 'content': '任务'},
             {'role': 'user', 'content': '开始'}]
    multi.append({'role': 'assistant', 'content': None, 'tool_calls': [
        {'id': 'a', 'type': 'function',
         'function': {'name': 'r1', 'arguments': '{}'}},
        {'id': 'b', 'type': 'function',
         'function': {'name': 'r2', 'arguments': '{}'}}]})
    multi.append({'role': 'tool', 'tool_call_id': 'a', 'content': 'A 结果'})
    multi.append({'role': 'tool', 'tool_call_id': 'b', 'content': 'B 结果'})
    multi.append({'role': 'assistant', 'content': 'y' * 3000})
    out7, rep7 = T.trim_context(multi, 400)
    add('一次 2 个 tool_call → 两个结果都留着或都删',
        rep7.get('orphan_calls') == 0 and rep7.get('orphan_results') == 0,
        'orphans=%s/%s' % (rep7.get('orphan_calls'),
                           rep7.get('orphan_results')))

    # ---------- ⑪ estimate_tokens 的合理性 ----------
    n_cn = T.estimate_tokens('中' * 1000)
    n_en = T.estimate_tokens('a' * 1000)
    add('estimate_tokens 对中文不低估（1000 字 ≥ 200）', n_cn >= 200,
        '%d' % n_cn)
    add('estimate_tokens 对英文也合理（1000 字符 约 286）',
        200 <= n_en <= 400, '%d' % n_en)

    if not _QUIET:
        print()
        print('=' * 72)
    if FAILED:
        print('  %d / 11 项没通过：' % len(FAILED))
        for x in FAILED:
            print('    ✗ %s' % x)
        return 1
    print('  全过：11 项' if not _QUIET else '11/11')
    return 0


if __name__ == '__main__':
    sys.exit(main())
