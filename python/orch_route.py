# -*- coding: utf-8 -*-
"""orch_route.py —— 按任务类型与难度推荐模型

只「建议」，不拦截任何工具调用。

用法：
    python orch_route.py --task code_write --difficulty medium
    python orch_route.py --task code_review --difficulty hard --json

返回（--json 时最后一行）：
    {"recommended": "your-strong-model", "reason": "...", "alternatives": [...],
     "confidence": "high|medium|low", "table_version": 1}
"""
import argparse
import io
import json
import os
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
# 能力表路径（2026-11-28 改：支持两套配置）
#
#   优先用 model_capabilities.local.json（本地真实数据，.gitignore 排除）
#   没有就用 model_capabilities.json（空框架，进仓库）
#
# 这样「我们自己用的」和「打包出去的」是同一份代码、不同数据文件。
TABLE_LOCAL = os.path.join(HERE, 'model_capabilities.local.json')
TABLE_PUBLIC = os.path.join(HERE, 'model_capabilities.json')


def _pick_table():
    """有本地数据就用本地的，否则用公开的空框架。"""
    if os.path.exists(TABLE_LOCAL):
        return TABLE_LOCAL
    return TABLE_PUBLIC


TABLE = _pick_table()

VALID_TASKS = ('code_write', 'code_review', 'long_task', 'research', 'quick_check')
# 难度档位不再写死在这里（2026-11-27 改）。
# 它从 model_capabilities.json 的 task_routing 里动态算出来 ——
# 表里有哪几档就是哪几档，加档/改档只改数据，不用改代码。
#
# 唯一写死的是「排序优先级」：只影响显示顺序，不影响功能。
# 新加的档如果不在 _TIER_ORDER 里，就排在最后（按字母）。
_TIER_ORDER = {'easy': 0, 'medium': 1, 'hard': 2, 'very_hard': 3, 'extreme': 4}


def valid_diffs(table=None):
    """从路由表里算出有哪些难度档。

    返回 tuple，按「由易到难」排序。表里没有就返回空 tuple。
    """
    try:
        t = table if table is not None else load_table(None)
        routing = (t or {}).get('task_routing') or {}
        tiers = set()
        for task_tiers in routing.values():
            if isinstance(task_tiers, dict):
                tiers.update(task_tiers.keys())
        return tuple(sorted(
            tiers,
            key=lambda x: (_TIER_ORDER.get(x, 99), x)   # 已知的按顺序，未知的排最后
        ))
    except Exception:
        return ()


# 向后兼容：老代码可能引用 VALID_DIFF（模块级常量）。
# 用一个惰性对象代替，访问时现算。
class _LazyDiffs(object):
    def __iter__(self):
        return iter(valid_diffs())

    def __contains__(self, x):
        return x in valid_diffs()

    def __str__(self):
        return ', '.join(valid_diffs())

    def __repr__(self):
        return 'VALID_DIFF(%r)' % (valid_diffs(),)

    def __len__(self):
        return len(valid_diffs())

    def __getitem__(self, i):
        return valid_diffs()[i]


VALID_DIFF = _LazyDiffs()


def load_table(path=None):
    p = path or TABLE
    if not os.path.exists(p):
        return None
    try:
        return json.loads(io.open(p, encoding='utf-8').read())
    except Exception:
        return None


def route(task, difficulty, table=None):
    """返回推荐结果 dict"""
    t = table or load_table()
    if t is None:
        return {
            'recommended': None,
            'reason': '能力表不存在或读不了（%s）' % TABLE,
            'alternatives': [],
            'confidence': 'low',
            'table_version': None,
        }

    models = t.get('models') or {}
    routing = t.get('task_routing') or {}

    if not routing:
        return {
            'recommended': None,
            'reason': '路由表是空的 —— 还没填。'
                      '跑 python orch_setup.py --fill，或者手动编辑 '
                      'model_capabilities.json 的 task_routing。',
            'alternatives': [],
            'confidence': 0,
        }

    if task not in routing:
        return {
            'recommended': None,
            'reason': '路由表里没有 %r 这个任务类型。可用的：%s'
                      % (task, ', '.join(routing.keys())),
            'alternatives': [],
            'confidence': 0,
        }

    tier_map = routing[task]
    if difficulty not in tier_map:
        return {
            'recommended': None,
            'reason': '未知难度 %r，可用：%s' % (difficulty, ', '.join(valid_diffs())),
            'alternatives': [],
            'confidence': 'low',
            'table_version': t.get('version'),
        }

    cands = list(tier_map[difficulty])

    # 过滤掉不可用的（available === false）
    usable = []
    dropped = []
    for m in cands:
        info = models.get(m) or {}
        if info.get('available') is False:
            dropped.append((m, (info.get('evidence') or {}).get('note', '不可用')))
        else:
            usable.append(m)

    if not usable:
        return {
            'recommended': None,
            'reason': '这个档位推荐的模型都不可用：%s'
                      % '; '.join('%s（%s）' % (m, why) for m, why in dropped),
            'alternatives': [],
            'confidence': 'low',
            'table_version': t.get('version'),
        }

    first = usable[0]
    info = models.get(first) or {}
    reason_bits = []
    if info.get('strengths'):
        reason_bits.append('擅长：' + '、'.join(info['strengths'][:3]))
    ev = info.get('evidence') or {}
    if ev.get('official_rank'):
        reason_bits.append(ev['official_rank'])
    if ev.get('our_test'):
        reason_bits.append(ev['our_test'])
    if info.get('weaknesses'):
        reason_bits.append('注意：' + '、'.join(info['weaknesses'][:2]))

    # 置信度：档位里只有一个候选 → 低（没得比）；有多个 → 中；有官方排名佐证 → 高
    if len(usable) == 1 and not ev.get('official_rank'):
        conf = 'low'
    elif ev.get('official_rank'):
        conf = 'high'
    else:
        conf = 'medium'

    alts = []
    for m in usable[1:]:
        mi = models.get(m) or {}
        alts.append({
            'model': m,
            'layer': mi.get('layer') or '未知',
            'strengths': mi.get('strengths') or [],
            'why_not_first': '同档位备选；首选是 %s' % first,
        })

    return {
        'recommended': first,
        'layer': info.get('layer') or '未知',
        'reason': '；'.join(reason_bits) or '按能力表 %s/%s 首选' % (task, difficulty),
        'alternatives': alts,
        'confidence': conf,
        'table_version': t.get('version'),
        'table_updated': t.get('updated'),
        'dropped': [{'model': m, 'why': w} for m, w in dropped],
    }


def main():
    ap = argparse.ArgumentParser(description='按任务类型与难度推荐模型（只建议，不拦截）')
    ap.add_argument('--task', required=True,
                    help='任务类型：%s' % ', '.join(VALID_TASKS))
    ap.add_argument('--difficulty', default='medium',
                    help='难度：%s（默认 medium）' % ', '.join(valid_diffs()))
    ap.add_argument('--table', default=None, help='能力表路径（默认同目录 model_capabilities.json）')
    ap.add_argument('--json', action='store_true', help='只输出 JSON')
    a = ap.parse_args()

    r = route(a.task, a.difficulty, load_table(a.table))

    if a.json:
        print(json.dumps(r, ensure_ascii=False))
        return 0

    if r['recommended'] is None:
        print('✗ ' + r['reason'])
        return 1
    print('推荐：%s（置信度 %s）' % (r['recommended'], r['confidence']))
    print('层级：%s' % r.get('layer', '未知'))
    print('理由：' + r['reason'])
    if r['alternatives']:
        print('备选：')
        for x in r['alternatives']:
            print('  %-24s [%s] %s' % (x['model'], x.get('layer', '?'),
                                        '、'.join(x['strengths'][:3])))
    if r.get('dropped'):
        print('已排除（不可用）：')
        for x in r['dropped']:
            print('  %-24s %s' % (x['model'], x['why']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
