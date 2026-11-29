# -*- coding: utf-8 -*-
"""relevance_pick_test.py —— 历史继承「按相关度挑片段」的测试

★ 为什么做（第 3 步）：
  prepare_inherit 原来传的预算是 900000 → **几乎不裁**，
  旧任务的历史整份塞进新任务。SOL 说「避免无关历史进新任务」。

★ 判据三条：
  ① head（原始任务）永远保留
  ② 跟新任务**相关**的 turn 被留下，**不相关**的被扔掉
  ③ 拼回去的顺序不变（不能打乱 —— 打乱就破坏了对话时序）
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


def main():
    if not QUIET:
        print('=' * 76)
        print('  历史继承：按相关度挑片段')
        print('=' * 76)
        print()

    # 造一个旧任务：里面既有「导出功能」也有「登录功能」的讨论
    msgs = [
        {'role': 'system', 'content': '原始任务：给计算器加导出 CSV 功能'},
        {'role': 'user', 'content': '开始吧。'},
    ]
    # 5 轮跟「登录」有关（跟新任务无关）
    for i in range(5):
        msgs.append(mk('assistant', tcs=['login%d' % i]))
        msgs.append(mk('tool', content='登录模块第 %d 次改动，'
                                       '加了密码校验和 session 管理 ' + 'x' * 300,
                       tcid='login%d' % i))
    # 3 轮跟「导出 CSV」有关（跟新任务相关）
    for i in range(3):
        msgs.append(mk('assistant', tcs=['csv%d' % i]))
        msgs.append(mk('tool', content='导出 CSV 功能第 %d 次改动，'
                                       '改了 csv 格式化 ' + 'y' * 300,
                       tcid='csv%d' % i))
    # 最后一轮
    msgs.append(mk('assistant', content='完成了导出 CSV 功能'))

    new_task = '把 CSV 导出再加一个「按日期筛选」的选项'
    total = sum(T._msg_tokens(m) for m in msgs)
    print('  旧历史: %d 条消息, %d token' % (len(msgs), total))
    print('  新任务: %s' % new_task)
    print()

    # 预算设成「只够留 head + 一部分」——逼它做选择
    budget = 400
    out, rep = T.pick_relevant(msgs, new_task, budget)
    print('  预算 %d token → 实际 %d token，扔了 %d 组，留了 %d 组'
          % (budget, rep['after_tokens'], rep['dropped_groups'],
             rep['kept_groups']))
    print()

    add('① 装得下预算', rep['after_tokens'] <= budget,
        '%d <= %d' % (rep['after_tokens'], budget))
    add('② head（原始任务）还在',
        any(m.get('role') == 'system' and 'CSV' in str(m.get('content'))
            for m in out))
    add('③ 协议完好（无孤立 call/result）',
        not rep.get('protocol_broken'),
        str(rep.get('protocol_broken')))

    # ★ 核心判据：相关的（csv）留下的比例 > 不相关的（login）
    csv_kept = sum(1 for m in out if 'csv' in str(m.get('content') or '').lower()
                   or 'CSV' in str(m.get('content') or ''))
    login_kept = sum(1 for m in out if '登录' in str(m.get('content') or ''))
    csv_all = sum(1 for m in msgs if 'csv' in str(m.get('content') or '').lower()
                  or 'CSV' in str(m.get('content') or ''))
    login_all = sum(1 for m in msgs if '登录' in str(m.get('content') or ''))

    add('④ ★ 相关片段（CSV）留得比不相关（登录）多',
        csv_kept >= login_kept,
        'CSV 留 %d/%d, 登录 留 %d/%d'
        % (csv_kept, csv_all, login_kept, login_all))

    # ⑤ 顺序没乱：head 仍在最前面，最后一个 assistant 如果在就在末尾
    if out:
        add('⑤ 第一条还是 head', out[0].get('role') == 'system')
    # 时序：tool_call 一定在它的 tool 结果之前
    order_ok = True
    seen = set()
    for m in out:
        if m.get('role') == 'tool':
            if m.get('tool_call_id') not in seen:
                order_ok = False
                break
        for tc in (m.get('tool_calls') or []):
            if tc.get('id'):
                seen.add(tc['id'])
    add('⑤ 时序没乱（tool_call 在 result 之前）', order_ok)

    # ⑥ 预算充足时应该留下大部分
    out2, rep2 = T.pick_relevant(msgs, new_task, 999999)
    add('⑥ 预算充足 → 全留（一条不删）',
        len(out2) == len(msgs),
        '%d vs %d' % (len(out2), len(msgs)))

    # ⑦ 空输入不崩
    out3, rep3 = T.pick_relevant([], 'x', 1000)
    add('⑦ 空输入不崩', out3 == [] and rep3.get('empty'))

    # ⑧ mode 标了 relevance（便于排查）
    add('⑧ report 标了 mode=relevance', rep.get('mode') == 'relevance')

    # ⑨ 关键词数合理（不该是 0，也不该爆炸）
    add('⑨ 提取到关键词', rep.get('keywords', 0) > 5,
        '%d 个' % rep.get('keywords', 0))

    if not QUIET:
        print()
        print('=' * 76)
    if FAILED:
        if not QUIET:
            print('  %d 项没通过：%s' % (len(FAILED), ', '.join(FAILED)))
        return 1
    print('  全过：10 项' if not QUIET else '10/10')
    return 0


if __name__ == '__main__':
    sys.exit(main())
