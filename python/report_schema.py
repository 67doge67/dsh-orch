# -*- coding: utf-8 -*-
"""CheckReport 的 schema 校验（手写，不装 jsonschema）

按 Astra / Opus 的意见：JSON 能解析不代表结构正确。
模型（或未来自举时的模型）可能漏字段、错类型、枚举错、数值越界，
这些都该判 protocol_error，不能进验收。

固定 schema：
  test_module   : str    非空
  impl_module   : str    非空
  lab           : str    非空
  steps         : list   非空，每项 {step:str, passed:bool, detail:str}
  passed        : bool
  elapsed_s     : number >= 0
  failed_steps  : list[str]（每项必须是 str）
"""
import sys, json
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# 允许的检查步骤名（固定枚举）
ALLOWED_STEPS = {
    'preflight',        # 裁判自检
    'impl_usable',      # 被测代码可用性
    'discrimination',   # 判别力
    'subtle',           # 细微错误变体
    'coverage',         # 行覆盖率
    'branch',           # 分支覆盖率
}

REQUIRED_TOP = ('test_module', 'impl_module', 'lab', 'steps', 'passed',
                'elapsed_s', 'failed_steps')


def validate_report(rep):
    """校验一个 CheckReport。返回 (ok, 错误信息列表)"""
    errs = []

    if not isinstance(rep, dict):
        return False, ['报告不是 dict，是 %s' % type(rep).__name__]

    # ① 缺字段
    for k in REQUIRED_TOP:
        if k not in rep:
            errs.append('缺字段: %s' % k)

    # ② 类型
    for k in ('test_module', 'impl_module', 'lab'):
        if k in rep:
            v = rep[k]
            if not isinstance(v, str):
                errs.append('%s 应该是 str，实际 %s' % (k, type(v).__name__))
            elif not v.strip():
                errs.append('%s 不能是空字符串' % k)

    if 'passed' in rep and not isinstance(rep['passed'], bool):
        errs.append('passed 应该是 bool，实际 %s' % type(rep['passed']).__name__)

    if 'elapsed_s' in rep:
        v = rep['elapsed_s']
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            errs.append('elapsed_s 应该是 number，实际 %s' % type(v).__name__)
        elif v < 0:
            errs.append('elapsed_s 不能是负数（实际 %r）' % v)

    # ③ steps 结构
    if 'steps' in rep:
        steps = rep['steps']
        if not isinstance(steps, list):
            errs.append('steps 应该是 list，实际 %s' % type(steps).__name__)
        elif not steps:
            errs.append('steps 不能是空数组（至少要有一步）')
        else:
            for i, s in enumerate(steps):
                if not isinstance(s, dict):
                    errs.append('steps[%d] 应该是 dict，实际 %s'
                                % (i, type(s).__name__))
                    continue
                for f in ('step', 'passed', 'detail'):
                    if f not in s:
                        errs.append('steps[%d] 缺字段: %s' % (i, f))
                if 'step' in s:
                    if not isinstance(s['step'], str):
                        errs.append('steps[%d].step 应该是 str' % i)
                    elif s['step'] not in ALLOWED_STEPS:
                        errs.append('steps[%d].step 枚举错: %r（允许: %s）'
                                    % (i, s['step'], ', '.join(sorted(ALLOWED_STEPS))))
                if 'passed' in s and not isinstance(s['passed'], bool):
                    errs.append('steps[%d].passed 应该是 bool' % i)
                if 'detail' in s and not isinstance(s['detail'], str):
                    errs.append('steps[%d].detail 应该是 str' % i)

    # ④ failed_steps 结构
    if 'failed_steps' in rep:
        fs = rep['failed_steps']
        if not isinstance(fs, list):
            errs.append('failed_steps 应该是 list，实际 %s' % type(fs).__name__)
        else:
            for i, x in enumerate(fs):
                if not isinstance(x, str):
                    errs.append('failed_steps[%d] 应该是 str，实际 %s'
                                % (i, type(x).__name__))

    # ⑤ 内部一致性：passed 和 failed_steps 要对得上
    if (isinstance(rep.get('passed'), bool)
            and isinstance(rep.get('failed_steps'), list)
            and isinstance(rep.get('steps'), list)):
        calc_passed = all(isinstance(s, dict) and s.get('passed') is True
                          for s in rep['steps'])
        if rep['passed'] != calc_passed:
            errs.append('passed=%r 与 steps 实际结果 %r 不一致'
                        % (rep['passed'], calc_passed))
        calc_failed = [s.get('step') for s in rep['steps']
                       if isinstance(s, dict) and s.get('passed') is not True]
        if sorted(rep['failed_steps']) != sorted([x for x in calc_failed if x]):
            errs.append('failed_steps=%r 与 steps 里失败的步骤 %r 不一致'
                        % (rep['failed_steps'], calc_failed))

    return (len(errs) == 0), errs


def main():
    # 参数检查（2026-11-27 加，体检脚本抓到的）：
    # 原来直接拿 sys.argv[1] 当文件路径，
    # 传 --help 会报「找不到 --help」这种看不懂的错误。
    if len(sys.argv) < 2 or sys.argv[1] in ('-h', '--help'):
        print('python report_schema.py <report.json>')
        print('  report.json  一份 CheckReport（orch_pipeline --json 的输出）')
        print('  干什么：校验这份报告的结构对不对（字段齐不齐、类型对不对）。')
        print('  例如: python report_schema.py report.json')
        sys.exit(0 if (len(sys.argv) > 1 and sys.argv[1] in ('-h', '--help')) else 2)

    if len(sys.argv) < 2:
        print('用法: python report_schema.py <report.json>')
        return 2
    import io
    rep = json.loads(io.open(sys.argv[1], encoding='utf-8').read())
    ok, errs = validate_report(rep)
    if ok:
        print('OK 报告结构合格')
        return 0
    print('FAIL 报告不合格：')
    for e in errs:
        print('  - ' + e)
    return 1


if __name__ == '__main__':
    sys.exit(main())
