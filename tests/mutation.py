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

## 用法

    python tests/mutation.py            # 跑全部突变
    python tests/mutation.py --json     # 机器读
    python tests/mutation.py --list     # 只看有哪些突变

退出码：
    0  全部突变都被捕获（测试都有判别力）
    1  有突变没被捕获（测试有盲区，要看）
    2  有突变改不动（代码变了，突变配置过期）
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
    """跑一个突变。返回 ('caught'|'missed'|'stale'|'error', detail)"""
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
    n_stale = sum(1 for r in rows if r['verdict'] == 'stale')
    n_err = sum(1 for r in rows if r['verdict'] == 'error')

    if as_json:
        print(json.dumps({'caught': n_caught, 'missed': n_missed,
                          'stale': n_stale, 'error': n_err,
                          'results': rows}, ensure_ascii=False, indent=2))
    else:
        print('=' * 76)
        print(' 突变测试：验证每个回归测试真的能抓到错')
        print('=' * 76)
        for r in rows:
            mark = {'caught': '✓ 捕获', 'missed': '✗ 盲区',
                    'stale': '· 失效', 'error': '! 出错'}[r['verdict']]
            print('  %-10s %-42s %s' % (mark, r['name'][:42], r['detail'][:46]))
        print()
        print('  捕获 %d / 盲区 %d / 失效 %d / 出错 %d（共 %d 条突变）'
              % (n_caught, n_missed, n_stale, n_err, len(rows)))
        if n_missed:
            print()
            print('  ★ 有盲区：上面标「✗ 盲区」的突变没被测试捕获。')
            print('     这意味着如果代码真的被改成那样，测试不会红。')
            print('     要做的是：给那个测试补一个能覆盖该场景的用例。')
        if n_stale:
            print()
            print('  · 有失效：标「· 失效」的突变配置过期了（代码变了）。')
            print('     更新 MUTATIONS 里的 old 文本。')

    if n_missed or n_err:
        return 1
    if n_stale:
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
