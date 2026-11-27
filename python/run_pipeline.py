# -*- coding: utf-8 -*-
r"""把五步检查包成一个函数：run_pipeline(test_module, impl_module, lab) -> CheckReport

按 Opus 的建议：
  「把 5 步检查包成一个 run_pipeline(test_code, impl_code) -> CheckReport 函数
    无副作用，输入输出纯数据」

输出是结构化 JSON，可以直接给调度方（或另一个模型）读。

用法：
  python run_pipeline.py --test test_parse_hard --impl add --lab <lab目录>
  python run_pipeline.py --register test_parse_hard --lab <lab目录>   # 只做 ④⑤
"""
import sys, io, os, ast, json, argparse, time
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import judge_discrimination as _jd
import judge_subtle as _js
import check_impl as _ci
import check_coverage as _cc
import check_branch as _cb
import report_schema as _rs
import review_loop as _rl


def _step(name, ok, detail, extra=None):
    d = {'step': name, 'passed': bool(ok), 'detail': str(detail)[:2000]}
    if extra:
        d.update(extra)
    return d


def run_pipeline(test_module, impl_module, lab, do_register_steps=True):
    """跑五步检查，返回 CheckReport（纯数据）

    do_register_steps=False 时只跑每轮该跑的三步（①③②），跳过 ④⑤
    （四家共识：④⑤ 只在题目注册/测试变更时跑）
    """
    t0 = time.time()
    report = {
        'test_module': test_module,
        'impl_module': impl_module,
        'lab': lab,
        'steps': [],
        'passed': False,
        'elapsed_s': 0,
    }

    # ① 裁判自检（语法 + 有断言 + 真 import 了被测模块）
    try:
        ok1, msg1 = _rl.judge_preflight(test_module, lab, impl_module)
    except Exception as e:
        ok1, msg1 = False, 'EXC %s' % e
    report['steps'].append(_step('preflight', ok1, msg1))

    # ③ 被测代码可用性（语法 + 能 import）
    try:
        ok3, msg3 = _ci.check_impl_usable(impl_module, lab)
    except Exception as e:
        ok3, msg3 = False, 'EXC %s' % e
    report['steps'].append(_step('impl_usable', ok3, msg3))

    # ② 判别力（空实现 + 哑实现）
    try:
        ok2, msg2 = _jd.check_discrimination(test_module, lab, impl_module)
    except Exception as e:
        ok2, msg2 = False, 'EXC %s' % e
    report['steps'].append(_step('discrimination', ok2, msg2))

    # ④⑤ 只在注册时跑
    if do_register_steps:
        try:
            ok4, msg4 = _js.register_task(test_module, lab, skip_if_unknown=True)
        except Exception as e:
            ok4, msg4 = False, 'EXC %s' % e
        report['steps'].append(_step('subtle', ok4, msg4))

        try:
            ok5, msg5 = _cc.check_coverage(impl_module, test_module, lab)
        except Exception as e:
            ok5, msg5 = False, 'EXC %s' % e
        report['steps'].append(_step('coverage', ok5, msg5))

        try:
            ok6, msg6, _ = _cb.check_branch(impl_module, test_module, lab)
        except Exception as e:
            ok6, msg6 = False, 'EXC %s' % e
        report['steps'].append(_step('branch', ok6, msg6))

    report['passed'] = all(s['passed'] for s in report['steps'])
    report['elapsed_s'] = round(time.time() - t0, 2)
    report['failed_steps'] = [s['step'] for s in report['steps'] if not s['passed']]

    # 报告自身的结构校验（Astra/Opus：JSON 能解析不代表结构正确）
    _schema_ok, _schema_errs = _rs.validate_report(report)
    if not _schema_ok:
        # 报告坏了 → 判 protocol_error，不当作验收结果
        report['schema_errors'] = _schema_errs
        report['passed'] = False
        report['failed_steps'] = report['failed_steps'] + ['REPORT_SCHEMA_INVALID']
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--test', required=True)
    ap.add_argument('--impl', default='add')
    ap.add_argument('--lab', default=None)
    ap.add_argument('--register', action='store_true',
                    help='只跑注册时才跑的两步（subtle + coverage）')
    ap.add_argument('--full', action='store_true',
                    help='跑全部五步（含注册步骤）')
    ap.add_argument('--json', action='store_true', help='只输出 JSON')
    a = ap.parse_args()

    lab = a.lab or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lab')
    do_reg = a.full or a.register

    rep = run_pipeline(a.test, a.impl, lab, do_register_steps=do_reg)

    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print('=== run_pipeline: %s ===' % a.test)
        for s in rep['steps']:
            mark = 'PASS' if s['passed'] else 'FAIL'
            first_line = (s['detail'] or '').split('\n')[0][:100]
            print('  %s  %-14s %s' % (mark, s['step'], first_line))
        print()
        print('  总判定: %s   用时 %.2fs' % (
            'PASS' if rep['passed'] else 'FAIL', rep['elapsed_s']))
        if rep['failed_steps']:
            print('  失败步骤: %s' % ', '.join(rep['failed_steps']))
    return 0 if rep['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
