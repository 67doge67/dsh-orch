"""突变测试：自动验证「每个回归测试真的能抓到错」（2026-11-28 加）

## 为什么要有这个

前面做测试时，每次都是**手写破坏脚本**：
    备份 → 改一行 → 跑测试 → 看红不红 → 恢复
这有四套测试（tristate / judge_store / chain_judge / verify_isolation），
每套都要手写一遍。而且我漏过一次：

    做 verify_isolation 时，第一版 11 个用例，
    把 `if in_lex or in_real` 改成 `and`（真正的安全漏洞），
    **11/11 全过，没抓到** —— 因为原有用例都是「两个维度都 True」。

如果一开始就有这个脚本，那次会立刻告诉我「这条突变没被捕获 → 测试有盲区」。

## 它做什么

对每个突变：
  ① 备份原文件
  ② 精确改那一处（old → new）
  ③ 跑对应的测试
  ④ 期望它**失败**（exit != 0）
  ⑤ 恢复文件
  ⑥ 报告：捕获了 / 没捕获（盲区）/ 改不动（突变失效）

★ 关键语义：**突变没被捕获 = 测试有盲区**，不是「测试通过了」。
  这和 --live 那条规矩一样：没验成的不能算通过。

## 为什么还要 baseline 检查（后补）

早期版本是「改坏 → 跑测试 → 看红不红」。这有一个**假通过**：

    如果原版测试**本来就是红的**（环境缺依赖、路径不对、上一次改动没恢复干净），
    那么突变之后它当然还是红 → 被记成「caught（测试抓到了）」。
    可它什么都没抓到——红是本来就红的，和这条突变没关系。

所以现在每个突变在**改源码之前**先跑一遍原版测试作为基线：
  · 原版绿（rc == 0）→ 继续走突变流程，结果才作数
  · 原版红（rc != 0）→ 报 `baseline_red`（基线红），并说明这条突变不能用来判断

★ 和「三态」同一条道理：**没有可用的对照，就不能宣布结果。**
  基线红不是「测试抓到了」，也不是「测试有盲区」，是「这次实验无效」。

## 用法

    python tests/mutation.py            # 跑全部突变
    python tests/mutation.py --json     # 机器读
    python tests/mutation.py --list     # 只看有哪些突变

退出码：
    0  全部突变都被捕获（测试都有判别力）
    1  有突变没被捕获（测试有盲区，要看）／或有突变基线红（这次实验无效）
    2  有突变改不动（代码变了，突变配置过期）

状态（verdict）：
    caught        突变了，测试红了 → 测试抓到了这个错
    missed        突变了，测试还绿 → 测试有盲区
    stale         改不动（old 找不到 / 文件不在 / 突变导致语法错）→ 配置过期
    error         跑的过程出错（超时、异常等）
    baseline_red  原版测试本来就是红的 → 这条突变不能用来判断
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
PY_DIR = os.path.join(PKG, 'python')

# ===========================================================================
# 突变配置
#
# 每条：name / file / old / new / test
#   file  相对 PKG 的路径
#   old   必须能在文件里**精确**找到（找不到 = 突变配置过期，报 2）
#   new   替换成什么
#   test  跑哪个测试（相对 PKG）
# ===========================================================================
MUTATIONS = [
    {
        # ★ 已知盲区（2026-11-28 标）：这条突变**抓不到**，而且短期内抓不到。
        #
        # 为什么：要覆盖它，得让「主流程末尾的 return 3」被走到 ——
        #   现实里唯一的入口是「验收器超时 300 秒」。跑一次 5 分钟，
        #   不适合放进回归测试，也不适合放进 CI。
        #
        # 标 known_blind 的语义（和「三态」同一条道理）：
        #   · 它**不是通过**（不能说「测试覆盖了这个」）
        #   · 也**不是失败**（不是新出现的盲区，是已知且已记录在案的）
        #   · 输出里会单独统计并提示，不会静默消失
        #
        # 什么时候该删掉这个标记：如果哪天给「超时」加了一条快速路径
        # （比如用环境变量把超时改成 1 秒），就能覆盖它了。
        'known_blind': True,
        'name': '三态：unverified 从 3 改成 1',
        'file': 'python/orch_deliver.py',
        'old': "    if final_status == 'unverified':\n        return 3",
        'new': "    if final_status == 'unverified':\n        return 1",
        'test': 'tests/tristate.py',
    },
    {
        'name': '三态：preflight 早退从 3 改成 1',
        'file': 'python/orch_deliver.py',
        'old': "        return 3\n\n    # ---- 0c. 拍一份 workdir 快照",
        'new': "        return 1\n\n    # ---- 0c. 拍一份 workdir 快照",
        'test': 'tests/tristate.py',
    },
    {
        'name': '沉淀库：lookup 不检查 source',
        'file': 'python/orch_judge.py',
        'old': "            if r.get('source') != 'model':\n                continue",
        'new': "            # 突变：去掉了 source 检查",
        'test': 'tests/judge_store.py',
    },
    {
        'name': '沉淀库：lookup 不检查 outcome',
        'file': 'python/orch_judge.py',
        'old': ("            if (oc.get('status') if isinstance(oc, dict) else None) "
                "!= 'verified_pass':\n                continue"),
        'new': "            # 突变：去掉了 outcome 检查",
        'test': 'tests/judge_store.py',
    },
    {
        'name': '汇总：all 改成 any（第1条过就判全过）',
        'file': 'python/orch_chain.py',
        'old': "    elif all(s == 'verified_pass' for s in statuses):",
        'new': "    elif any(s == 'verified_pass' for s in statuses):",
        'test': 'tests/chain_judge.py',
    },
    {
        'name': '汇总：fail 不再优先于 no_outsourcer',
        'file': 'python/orch_chain.py',
        'old': ("    elif any(s == 'verified_fail' for s in statuses):\n"
                "        status = 'verified_fail'"),
        'new': ("    elif any(s == 'no_outsourcer' for s in statuses):\n"
                "        status = 'no_outsourcer'"),
        'test': 'tests/chain_judge.py',
    },
    {
        'name': '隔离：词法 or real 改成 and（漏 junction）',
        'file': 'python/orch_verify.py',
        'old': "        if in_lex or in_real:",
        'new': "        if in_lex and in_real:",
        'test': 'tests/verify_isolation.py',
    },
    {
        'name': '隔离：无法判断归属时不再报警',
        'file': 'python/orch_verify.py',
        'old': "        if in_lex is None and in_real is None:",
        'new': "        if False:      # 突变：不报警了",
        'test': 'tests/verify_isolation.py',
    },
]

ENV_BASE = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
for _k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy',
           'DSH_HOME'):
    ENV_BASE.pop(_k, None)


def run_one(m):
    """跑一个突变。返回 ('caught'|'missed'|'stale'|'error'|'baseline_red', detail)"""
    src = os.path.join(PKG, m['file'].replace('/', os.sep))
    test = os.path.join(PKG, m['test'].replace('/', os.sep))

    if not os.path.exists(src):
        return 'stale', '源文件不存在: %s' % m['file']
    if not os.path.exists(test):
        return 'stale', '测试不存在: %s' % m['test']

    orig = open(src, encoding='utf-8').read()
    if m['old'] not in orig:
        return 'stale', '突变配置过期（old 文本找不到）'

    # 备份到系统临时目录（不放仓库）
    bak = os.path.join(tempfile.gettempdir(),
                       'mutation-%d.bak' % os.getpid())
    shutil.copy2(src, bak)

    # ---- 基线检查：先确认「未突变」的源码下测试本来是绿的 ----
    # 放在改源码之前、try 之外：此刻源码还是原版，所以不需要额外备份/恢复，
    # 也不会和 finally 的恢复逻辑纠缠。
    # 若原版就红（缺依赖、环境坏了），突变后必然还红 → 会被误算成 caught。
    try:
        rb = subprocess.run([sys.executable, '-u', test],
                            capture_output=True, timeout=300,
                            env=ENV_BASE, cwd=PKG)
        base_out = ((rb.stdout or b'') + (rb.stderr or b'')).decode('utf-8', 'replace')
        base_rc = rb.returncode
    except Exception as e:
        try:
            os.remove(bak)
        except Exception:
            pass
        return 'error', '基线跑不起来: %s: %s' % (type(e).__name__, str(e)[:80])

    if base_rc != 0:
        try:
            os.remove(bak)
        except Exception:
            pass
        bad = [l.strip() for l in base_out.split('\n') if '✗' in l]
        why = bad[0][:60] if bad else 'exit=%d' % base_rc
        return ('baseline_red',
                '原版测试就是红的（%s）—— 这次突变不能用来判断' % why)

    try:
        mutated = orig.replace(m['old'], m['new'], 1)
        # 突变后用 ast 确认语法没坏（语法坏导致的红不算捕获）
        try:
            compile(mutated, src, 'exec')
        except SyntaxError as e:
            return 'stale', '突变导致语法错误（不能用来验测试）: %s' % e.msg

        with open(src, 'w', encoding='utf-8', newline='\n') as f:
            f.write(mutated)

        r = subprocess.run([sys.executable, '-u', test],
                           capture_output=True, timeout=300,
                           env=ENV_BASE, cwd=PKG)
        out = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
        if r.returncode != 0:
            # 抓到失败的行
            bad = [l.strip() for l in out.split('\n') if '✗' in l]
            return 'caught', (bad[0][:70] if bad else 'exit=%d' % r.returncode)
        if m.get('known_blind'):
            return 'known_blind', '测试全过 —— 这是**已知盲区**（见该条目的注释）'
        return 'missed', '测试全过（exit=0）—— 这个错没被捕获'
    except Exception as e:
        return 'error', '%s: %s' % (type(e).__name__, str(e)[:80])
    finally:
        shutil.copy2(bak, src)
        try:
            os.remove(bak)
        except Exception:
            pass


def main():
    if '--list' in sys.argv:
        for i, m in enumerate(MUTATIONS, 1):
            print('%d. %s' % (i, m['name']))
            print('   文件: %s' % m['file'])
            print('   测试: %s' % m['test'])
        return 0

    as_json = '--json' in sys.argv
    rows = []
    for m in MUTATIONS:
        verdict, detail = run_one(m)
        rows.append({'name': m['name'], 'verdict': verdict, 'detail': detail})

    n_caught = sum(1 for r in rows if r['verdict'] == 'caught')
    n_missed = sum(1 for r in rows if r['verdict'] == 'missed')
    n_known = sum(1 for r in rows if r['verdict'] == 'known_blind')
    n_stale = sum(1 for r in rows if r['verdict'] == 'stale')
    n_err = sum(1 for r in rows if r['verdict'] == 'error')
    n_baseline = sum(1 for r in rows if r['verdict'] == 'baseline_red')

    if as_json:
        print(json.dumps({'caught': n_caught, 'missed': n_missed,
                          'stale': n_stale, 'error': n_err,
                          'baseline_red': n_baseline,
                          'results': rows}, ensure_ascii=False, indent=2))
    else:
        print('=' * 76)
        print(' 突变测试：验证每个回归测试真的能抓到错')
        print('=' * 76)
        for r in rows:
            mark = {'caught': '✓ 捕获', 'missed': '✗ 盲区',
            'known_blind': '△ 已知盲区',
                    'stale': '· 失效', 'error': '! 出错',
                    'baseline_red': '! 基线红'}[r['verdict']]
            print('  %-10s %-42s %s' % (mark, r['name'][:42], r['detail'][:46]))
        print()
        print('  捕获 %d / 盲区 %d / 失效 %d / 出错 %d / 基线红 %d（共 %d 条突变）'
              % (n_caught, n_missed, n_stale, n_err, n_baseline, len(rows)))
    if n_known:
        print()
        print('  已知盲区 %d 条（不算失败 —— 见各自的注释，已记录在案）:'
              % n_known)
        for r in rows:
            if r['verdict'] == 'known_blind':
                print('    · %s' % r['name'][:64])
        if n_missed:
            print()
            print('  ★ 有盲区：上面标「✗ 盲区」的突变没被测试捕获。')
            print('     这意味着如果代码真的被改成那样，测试不会红。')
            print('     要做的是：给那个测试补一个能覆盖该场景的用例。')
        if n_baseline:
            print()
            print('  ! 有基线红：标「! 基线红」的突变，原版测试本来就是红的。')
            print('     这时突变后当然也红，所以不能用它判断测试有没有判别力。')
            print('     要先修好那个测试（依赖/路径/环境），再来看这条突变。')
        if n_stale:
            print()
            print('  · 有失效：标「· 失效」的突变配置过期了（代码变了）。')
            print('     更新 MUTATIONS 里的 old 文本。')

    # ★ known_blind 不算失败（它是「已知且已记录」，不是「新发现的盲区」）
    if n_missed or n_err or n_baseline:
        return 1
    if n_stale:
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
