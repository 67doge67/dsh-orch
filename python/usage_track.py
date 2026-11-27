# -*- coding: utf-8 -*-
"""usage_track.py —— 从 ~/.dsh/llm-usage.log 统计 token 与花费

为什么这样做：llm_chat.py 每次调用都会往 llm-usage.log 追加一行
  {"at": "2026-11-26 23:38:13", "provider": "mfopenai", "model": "gpt-6.1-sol",
   "in": 99550, "out": 77, "total": 99627}
但 --full-json 的 FULLJSON 行里**不含 usage**（只含 finish_reason/content/tool_calls），
所以 orch_agent 之前一直读到 in=0 out=0。

修法：调用前后数日志行数，只统计新增的那几行 —— 不用改 llm_chat.py。

用法：
    t = UsageTracker()
    ... 干活 ...
    print(t.summary())
"""
import io
import json
import os
import sys

LOG = os.path.join(os.path.expanduser('~'), '.dsh', 'llm-usage.log')

# 单价（美元 / 1M token）——走自己代理渠道的实际价格，不是官方价
# 来源：memory 里记的「模型API成本（关键基数）」
PRICES = {
    # model 前缀匹配 → (输入单价, 输出单价)，单位 美元/1M token
    'gpt-6.1-terra': (0.015, None),
    'gpt-6.2-sol': (0.03, None),
    'gpt-6.1-sol': (0.03, None),
    'gpt-6-sol': (0.03, None),
    'gpt-6.2-astra': (0.03, None),
    'gpt-6-astra': (0.03, None),
    'gpt': (0.03, None),          # 兜底：GPT 系按 6.2-sol 的价格
    'claude': (None, None),       # Claude 走另一个渠道，价格待补
    'gemini': (None, None),       # Gemini 15%-50% 官方价，波动大
    'glm': (None, None),
    'grok': (None, None),
}
# 输出单价没单独记，GPT 系代理通常输入输出同价（按同价估）


def _price_of(model):
    """返回 (in_price, out_price)，单位 美元/1M；未知返回 (None, None)"""
    m = (model or '').lower()
    # 最长前缀优先
    for k in sorted(PRICES, key=len, reverse=True):
        if m.startswith(k):
            pin, pout = PRICES[k]
            return pin, (pout if pout is not None else pin)
    return None, None


class UsageTracker(object):
    """记下开始时的日志位置，之后只统计新增的部分"""

    def __init__(self, log_path=None):
        self.path = log_path or LOG
        self.start_line = self._count_lines()
        self.start_size = self._size()

    def _count_lines(self):
        if not os.path.exists(self.path):
            return 0
        try:
            with io.open(self.path, 'r', encoding='utf-8', errors='replace') as f:
                return sum(1 for _ in f)
        except Exception:
            return 0

    def _size(self):
        try:
            return os.path.getsize(self.path)
        except Exception:
            return 0

    def records(self):
        """读新增的记录行"""
        if not os.path.exists(self.path):
            return []
        out = []
        try:
            with io.open(self.path, 'r', encoding='utf-8', errors='replace') as f:
                for i, line in enumerate(f):
                    if i < self.start_line:
                        continue
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except Exception:
                        continue
        except Exception:
            pass
        return out

    def summary(self):
        """返回聚合结果 dict"""
        recs = self.records()
        tin = sum((r.get('in') or 0) for r in recs)
        tout = sum((r.get('out') or 0) for r in recs)
        by_model = {}
        cost = 0.0
        cost_known = True
        for r in recs:
            m = r.get('model') or '?'
            d = by_model.setdefault(m, {'calls': 0, 'in': 0, 'out': 0})
            d['calls'] += 1
            d['in'] += r.get('in') or 0
            d['out'] += r.get('out') or 0
        for m, d in by_model.items():
            pin, pout = _price_of(m)
            if pin is None:
                cost_known = False
                continue
            cost += d['in'] / 1e6 * pin + d['out'] / 1e6 * pout
        return {
            'calls': len(recs),
            'tokens_in': tin,
            'tokens_out': tout,
            'by_model': by_model,
            'cost_usd': round(cost, 6),
            'cost_known': cost_known,
        }

    def text(self):
        """给人看的一行"""
        s = self.summary()
        if s['calls'] == 0:
            return '（没有调用记录）'
        parts = ['%d 次调用' % s['calls'],
                 'in=%d out=%d' % (s['tokens_in'], s['tokens_out'])]
        if not s['cost_known']:
            parts.append('花费只能算一部分（有模型单价未登记）')
        elif s['cost_usd'] >= 0.01:
            parts.append('约 $%.4f' % s['cost_usd'])
        elif s['cost_usd'] > 0:
            parts.append('约 $%.6f' % s['cost_usd'])
        else:
            parts.append('$0')
        return '，'.join(parts)

    def detail(self):
        """分模型明细，多行"""
        s = self.summary()
        lines = []
        for m, d in sorted(s['by_model'].items(),
                           key=lambda kv: -(kv[1]['in'] + kv[1]['out'])):
            pin, _ = _price_of(m)
            if pin is None:
                price = '单价未登记'
            else:
                price = '$%.4f/1M' % pin
            lines.append('  %-24s %2d 次  in=%-9d out=%-7d  %s'
                         % (m, d['calls'], d['in'], d['out'], price))
        return '\n'.join(lines)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    t = UsageTracker()
    if len(sys.argv) > 1 and sys.argv[1] == 'all':
        # 看整个日志的汇总
        t.start_line = 0
    print(t.text())
    d = t.detail()
    if d:
        print()
        print(d)
