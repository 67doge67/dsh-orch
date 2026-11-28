"""沉淀库（judge 的判断记录）单元测试（2026-11-28 加）

## 为什么要有这个

orch_judge.py 的沉淀库是「judge 长期价值是把自己干掉」的实现：
    记够高频 pattern → 升格成规则 → 模型不用调了

但它之前**只有回归集的 10 个用例**（那测的是 judge 提示词，不是存储）。
存储这块我自己写的时候埋过一个 bug（judge_accuracy 二次打开文件），
说明没有测试盯着它会出错。

## 测什么（纯函数 / 纯文件操作，不调模型）

  ① record_judgment 写进去，字段对不对
  ② lookup_judgment 的 5 个筛选条件，每条都能单独拦住
  ③ record_outcome 回填结果
  ④ judge_accuracy 的统计（含 total vs with_outcome 的区别）
  ⑤ store_stats 的基本计数
  ⑥ 库文件坏行（半截 JSON）不会让它崩

用法：
    python tests/judge_store.py          # 跑全部
    python tests/judge_store.py --json

退出码：0 全过 / 1 有失败
"""
import json
import os
import shutil
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
PY_DIR = os.path.join(PKG, 'python')
sys.path.insert(0, PY_DIR)

results = []


def add(name, ok, detail=''):
    results.append({'name': name, 'ok': bool(ok), 'detail': detail})


def fresh_home():
    """造一个干净的 DSH_HOME，返回 (home, cleanup)"""
    home = tempfile.mkdtemp(prefix='judge-store-')
    os.environ['DSH_HOME'] = home
    return home


def cleanup(home):
    shutil.rmtree(home, ignore_errors=True)
    os.environ.pop('DSH_HOME', None)


def sig(fp='FP1', cls='code_write', **kw):
    d = {'project_fingerprint': fp, 'task_class_hint': cls,
         'task_class_source': 'rule', 'has_test_cmd': False,
         'rule_coverage': 0.5, 'file_exts': ['.py'], 'user_keywords': []}
    d.update(kw)
    return d


def plan(source='model', conf='high', split=False, n=1, verify=None):
    return {'source': source, 'confidence': conf, 'judge_model': 'm:x',
            'should_split': split, 'tasks': [{'t': i} for i in range(n)],
            'verify_suggested': verify, 'degraded': False}


def run_all():
    home = fresh_home()
    try:
        import orch_judge as J

        # ---------- ① 写进去 + 字段 ----------
        p1 = plan(conf='high')
        ok = J.record_judgment(sig(), p1, outcome={'status': 'verified_pass'})
        add('record_judgment 返回 True', ok)
        add('plan 里被塞回 judgment_id', bool(p1.get('judgment_id')))
        # 读回来核对
        recs = [json.loads(x) for x in
                open(J._store_path(), encoding='utf-8').read().split('\n') if x.strip()]
        add('写进去 1 条', len(recs) == 1, '实际 %d' % len(recs))
        r = recs[0] if recs else {}
        add('fingerprint 对', r.get('fingerprint') == 'FP1')
        add('task_class 对', r.get('task_class') == 'code_write')
        add('n_tasks 对（列表长度）', r.get('n_tasks') == 1)
        add('outcome 存下来了',
            (r.get('outcome') or {}).get('status') == 'verified_pass')

        # ---------- ② lookup 的 5 个条件 ----------
        # 好的（能查到）
        got = J.lookup_judgment(sig())
        add('lookup 能查到（同 fp+cls+model+pass+30天内）',
            got is not None and got.get('fp' if False else 'fingerprint') == 'FP1')

        # 条件 1：fingerprint 不同
        add('lookup 不跨项目', J.lookup_judgment(sig(fp='FP2')) is None)

        # 条件 2：task_class 不同
        add('lookup 不跨任务类别',
            J.lookup_judgment(sig(cls='research')) is None)

        # 条件 3：source 不是 model（规则记的没信息量）
        p_rule = plan(source='rule')
        J.record_judgment(sig(fp='FP_RULE'), p_rule,
                          outcome={'status': 'verified_pass'})
        add('lookup 不用规则记的',
            J.lookup_judgment(sig(fp='FP_RULE')) is None)

        # 条件 4：outcome 不是 verified_pass
        p_fail = plan()
        J.record_judgment(sig(fp='FP_FAIL'), p_fail,
                          outcome={'status': 'verified_fail'})
        add('lookup 不用失败的历史',
            J.lookup_judgment(sig(fp='FP_FAIL')) is None)

        # 条件 5：没有 outcome
        p_noout = plan()
        J.record_judgment(sig(fp='FP_NOOUT'), p_noout, outcome=None)
        add('lookup 不用没结果的',
            J.lookup_judgment(sig(fp='FP_NOOUT')) is None)

        # ---------- ③ record_outcome 回填 ----------
        p2 = plan()
        J.record_judgment(sig(fp='FP2BACK'), p2, outcome=None)
        jid = p2.get('judgment_id')
        ok2 = J.record_outcome(jid, 'verified_pass', kind=None, note='test')
        add('record_outcome 返回 True', ok2)
        got2 = J.lookup_judgment(sig(fp='FP2BACK'))
        add('回填之后能查到了', got2 is not None)
        add('回填的结果对',
            ((got2 or {}).get('outcome') or {}).get('status') == 'verified_pass')

        # ---------- ④ judge_accuracy ----------
        acc = J.judge_accuracy()
        add('accuracy 有 total', acc.get('total', 0) >= 4,
            'total=%s' % acc.get('total'))
        add('accuracy 的 with_outcome 少于 total',
            acc.get('with_outcome', 0) < acc.get('total', 0),
            'with=%s total=%s' % (acc.get('with_outcome'), acc.get('total')))
        add('accuracy 有 by_confidence', isinstance(acc.get('by_confidence'), dict))
        add('accuracy 有 by_source', isinstance(acc.get('by_source'), dict))

        # ---------- ⑤ store_stats ----------
        st = J.store_stats()
        add('store_stats 有 total', st.get('total', 0) >= 4,
            'total=%s' % st.get('total'))
        add('store_stats 有 by_source', isinstance(st.get('by_source'), dict))

        # ---------- ⑥ 坏行不崩 ----------
        with open(J._store_path(), 'a', encoding='utf-8') as f:
            f.write('{这不是合法json\n')
            f.write('半截的{"id":\n')
        try:
            J.lookup_judgment(sig())
            J.judge_accuracy()
            J.store_stats()
            add('坏行不会让它崩', True)
        except Exception as e:
            add('坏行不会让它崩', False, '%s: %s' % (type(e).__name__, str(e)[:60]))

    except Exception as e:
        import traceback
        add('整体跑起来', False, '%s: %s' % (type(e).__name__, str(e)[:100]))
        traceback.print_exc()
    finally:
        cleanup(home)


def main():
    as_json = '--json' in sys.argv
    run_all()
    n_ok = sum(1 for r in results if r['ok'])
    n = len(results)
    if as_json:
        print(json.dumps({'pass': n_ok, 'total': n, 'results': results},
                         ensure_ascii=False, indent=2))
    else:
        print('=' * 70)
        print(' 沉淀库单元测试')
        print('=' * 70)
        for r in results:
            print('  %s %-34s %s'
                  % ('✓' if r['ok'] else '✗', r['name'], r['detail']))
        print()
        print('  %d / %d 通过' % (n_ok, n))
    return 0 if n_ok == n else 1


if __name__ == '__main__':
    sys.exit(main())
