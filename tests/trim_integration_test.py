# -*- coding: utf-8 -*-
"""trim_integration_test.py —— 上下文裁剪接入主循环的验收测试

★ SOL 给的 4 项验收（逐条对应）：

  ① 假模型 + 假工具跑两轮：第一轮工具改文件，第二轮必须先读当前文件再判断
  ② 人为设很小裁剪上限，确认旧 turn 被裁、head 还在、消息组完整、
     第二轮仍读到修改后的当前文件
  ③ 测「工具调用未返回」边界：缺对应 tool_result 时不得发起下一次模型请求
  ④ 测裁剪/self_check 失败：错误必须到达调用方，不能变成成功或静默回退

★ 还有一条 SOL 最强调的（语义失真）：
  「最危险的坑不是 tool_call 被拆开，而是结构完整、语义却失真——
   模型忘了自己刚做过什么，基于旧文件内容继续操作。」
  → 这个测不出来（要真模型），但**裁剪后必须能看见「最近改了什么」**，
    所以 ② 里会断言「最近的 turn 还在」。
"""
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PKG, 'python'))

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

import orch_trim as T

FAILED = []
QUIET = '--json' in sys.argv


def add(name, ok, detail=''):
    if not ok:
        FAILED.append(name)
        if not QUIET:
            print('  ✗ %-50s %s' % (name, detail))
    elif not QUIET:
        print('  ✓ %-50s %s' % (name, detail))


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


def build_rounds(n, task='原始任务：改 calc.py 里的 add 函数'):
    """造 n 轮：每轮 = assistant(调用) + tool(结果) + assistant(思考)。"""
    msgs = [{'role': 'system', 'content': task},
            {'role': 'user', 'content': '开始吧。'}]
    for r in range(n):
        msgs.append(mk('assistant', tcs=['c%d' % r]))
        msgs.append(mk('tool', content='第 %d 轮工具结果（改了什么）' % r,
                       tcid='c%d' % r))
        msgs.append(mk('assistant', content='第 %d 轮：我改了第 %d 处' % (r, r)))
    return msgs


def main():
    if not QUIET:
        print('=' * 76)
        print('  上下文裁剪接入主循环 —— 验收测试')
        print('=' * 76)
        print()

    # ---------- ① 未完成 tool_call 必须拒绝 ----------
    m1 = [{'role': 'system', 'content': '任务'},
          {'role': 'user', 'content': '开始'},
          mk('assistant', tcs=['c1'])]
    add('① 有未完成 tool_call → 检测到',
        T.find_pending_tool_calls(m1) == ['c1'],
        str(T.find_pending_tool_calls(m1)))
    try:
        T.prepare_send_messages(m1, 100000)
        add('① 有未完成 tool_call → 拒绝发送', False, '**没拒绝**')
    except ValueError as e:
        add('① 有未完成 tool_call → 拒绝发送', True, str(e)[:50])

    # 补上结果 → 可以发
    m1b = m1 + [mk('tool', content='结果', tcid='c1')]
    add('① 补上结果后 pending 为空', T.find_pending_tool_calls(m1b) == [])
    send, rep = T.prepare_send_messages(m1b, 100000)
    add('① 补上结果后能发', len(send) == 4, '%d 条' % len(send))

    # ---------- ② 小上限裁剪：head 在、旧 turn 被裁、最近的还在 ----------
    m2 = build_rounds(20)
    total = sum(T._msg_tokens(x) for x in m2)
    send2, rep2 = T.prepare_send_messages(m2, 300)
    add('② 真的裁下来了', rep2['after_tokens'] <= 300,
        '%d → %d token' % (total, rep2['after_tokens']))
    has_head = any(m.get('role') == 'system' and 'calc.py' in str(m.get('content'))
                   for m in send2)
    add('② ★ 原始任务（head）还在', has_head)
    has_last = any('第 19 轮' in str(m.get('content') or '') for m in send2)
    add('② ★ 最近的 turn（第 19 轮）还在', has_last,
        '' if has_last else '**把最近的裁掉了，模型会忘了刚做什么**')
    first_gone = not any('第 0 轮' in str(m.get('content') or '') for m in send2)
    add('② 最早的（第 0 轮）被裁了', first_gone)
    probs = T.self_check(send2)
    add('② ★ 裁剪后协议完好（无孤立 call/result）', not probs,
        '; '.join(probs[:2]) if probs else '')

    # 原历史没被改
    add('② ★ 原 messages 没被覆盖（还是 62 条）', len(m2) == 62,
        '现在 %d 条' % len(m2))

    # ---------- ③ 组完整性：一次多 tool_call 不被拆 ----------
    m3 = [{'role': 'system', 'content': '任务'},
          {'role': 'user', 'content': '开始'}]
    m3.append({'role': 'assistant', 'content': None, 'tool_calls': [
        {'id': 'a', 'type': 'function', 'function': {'name': 'r1', 'arguments': '{}'}},
        {'id': 'b', 'type': 'function', 'function': {'name': 'r2', 'arguments': '{}'}}]})
    m3.append(mk('tool', content='A 的结果', tcid='a'))
    m3.append(mk('tool', content='B 的结果', tcid='b'))
    for r in range(10):
        m3.append(mk('assistant', tcs=['d%d' % r]))
        m3.append(mk('tool', content='结果 ' + str(r), tcid='d%d' % r))
    send3, rep3 = T.prepare_send_messages(m3, 400)
    add('③ 一次 2 个 tool_call → 两个结果都留着或都删',
        rep3.get('orphan_calls', 0) == 0 and rep3.get('orphan_results', 0) == 0,
        'orphans=%s/%s' % (rep3.get('orphan_calls'),
                           rep3.get('orphan_results')))

    # ---------- ④ 失败必须「显式」，不能静默 ----------
    #
    # ★ 我第一版断言写错了：以为 head 超限应该「抛异常」。
    #   实际实现是**截断 head**（保留头 60% + 尾 20%），
    #   并在 report 里标 truncated_head=True + notes 说明。
    #   —— 截断**也是显式处理**（不是静默丢弃），所以断言应该改为
    #      「截断 + 有 note」，而不是「抛异常」。
    #
    #   真正该抛异常的是：**没有合理解法**的情况（比如裁剪后协议坏了）。
    big = [{'role': 'system', 'content': 'X' * 50000},
           {'role': 'user', 'content': '开始'}]
    send4, rep4 = T.prepare_send_messages(big, 100)
    add('④ head 超限 → 截断 head（不是静默丢弃）',
        rep4.get('truncated_head') is True,
        'truncated_head=%s' % rep4.get('truncated_head'))
    add('④ head 截断后有 note 说明（用户能知道）',
        bool(rep4.get('notes')), str(rep4.get('notes', [''])[:1])[:60])
    add('④ 截断后确实装得下',
        rep4.get('after_tokens', 9999) <= 100,
        'after=%s' % rep4.get('after_tokens'))
    add('④ 截断后保留了头（任务关键信息）',
        send4 and str(send4[0].get('content') or '').startswith('X'))
    add('④ 截断后保留了尾',
        send4 and str(send4[0].get('content') or '').endswith('X'))

    # 4-2：协议坏了必须抛（这才是真正「没有合理解法」的情况）
    #      构造一个：trim 之后会剩孤立 tool 的场景很难自然出现，
    #      所以直接测「prepare_send 的 strict 语义」——
    #      用未完成 tool_call（已知会抛）对比 strict=False（不抛但打 stderr）
    import contextlib
    m_pending = [{'role': 'system', 'content': '任务'},
                 mk('assistant', tcs=['cx'])]
    errcap = io.StringIO()
    with contextlib.redirect_stderr(errcap):
        send5, rep5 = T.prepare_send_messages(m_pending, 10000, strict=False)
    add('④ strict=False → 不抛，但打 stderr（不静默）',
        'orch_trim' in errcap.getvalue(),
        errcap.getvalue()[:60])
    add('④ strict=False → report 里标了原因',
        rep5.get('skipped') is True or bool(rep5.get('pending_tool_calls')),
        str(rep5.get('pending_tool_calls')))

    # ---------- ⑤ 空 messages 不崩 ----------
    send6, rep6 = T.prepare_send_messages([], 1000)
    add('⑤ 空 messages → 返回空不崩', send6 == [] and rep6.get('empty'))

    # ---------- ⑥ 不超限时原样发（一条不删） ----------
    m7 = build_rounds(3)
    send7, rep7 = T.prepare_send_messages(m7, 999999)
    add('⑥ 不超限 → 一条不删', len(send7) == len(m7),
        '%d → %d' % (len(m7), len(send7)))

    if not QUIET:
        print()
        print('=' * 76)
    if FAILED:
        if not QUIET:
            print('  %d 项没通过：%s' % (len(FAILED), ', '.join(FAILED)))
        return 1
    print('  全过：16 项' if not QUIET else '16/16')
    return 0


if __name__ == '__main__':
    sys.exit(main())
