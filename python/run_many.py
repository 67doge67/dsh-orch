# -*- coding: utf-8 -*-
"""run_many.py —— 同一个任务并发派给多个模型，各自独立工作目录，最后出对比表

用法：
    python run_many.py --task-file <任务> --base <基础目录> \
        --models your-model,your-model,your-strong-model \
        --out-root <输出根目录> [--max-rounds 40] [--max-seconds 1800] \
        [--min-seconds 0] [--judge <对比脚本>]

每个模型拿到一份 base 的完整副本（互不干扰），跑完把：
    · 停止原因 / 轮数 / 用时 / token / 花费
    · 工作目录里产物的文件数与总大小
    · （可选）judge 脚本输出的分数
汇总成一张对比表。

为什么要 judge：光看"跑完了"没有意义。要有一个客观量（比如对战胜率、
测试通过数）才能比谁强 —— 这就是官方比赛里"陪练"的作用。
"""
import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import time

from orch_env import build_env, run_command
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    import orch_config as _cfg
    PY = _cfg.PYTHON
except Exception:
    import sys as _sys
    PY = _sys.executable
AGENT = os.path.join(HERE, 'orch_agent.py')





def safe_name(model):
    """your-model → your-model；provider:model → provider_model"""
    return model.replace(':', '_').replace('/', '_')


# 这个标记文件说明「这个目录是 orch_many 自己建的」。
# 只有认得出这个标记，才允许整个删掉重建。
MARK = '.orch-many-created'


class UnsafeTargetError(RuntimeError):
    """目标目录不是 orch_many 建的，拒绝删除。"""


def prepare_workdir(base, target):
    """把 base 复制到 target。

    ★ 2026-11-28 修（外部评审 GPT-6.2 Astra 指出的真风险）：
      评审原话：
        「run_many.py 为每个模型准备工作目录时，会先删除已存在的目标目录
          再复制基础目录。批量跑模型时要特别谨慎设置输出目录，
          避免把已有结果目录当成目标目录。」

      原来是无条件 `rmtree(target)`。危险场景：
        --out-root D:/我的项目   +  模型名 src   → 删掉 D:/我的项目/src
      而那个目录可能是用户自己的代码。

      现在的规则（三档）：
        · 不存在            → 直接建
        · 存在但是空的      → 可以删（没什么可丢）
        · 存在且非空        → **只有带 MARK 标记才删**；
                              没标记就抛 UnsafeTargetError，
                              让用户自己决定（改名 / 删 / 换 out-root）
    """
    if os.path.exists(target):
        if os.path.isfile(target) or os.path.islink(target):
            raise UnsafeTargetError(
                '目标路径 %s 是一个文件/链接，不是目录 —— 拒绝覆盖' % target)

        entries = os.listdir(target)
        if entries:
            # 非空：必须是我们自己建的
            if MARK not in entries:
                raise UnsafeTargetError(
                    '目标目录 %s 不是 orch_many 建的（没有 %s 标记），'
                    '里面已有 %d 项。为了不误删你的东西，我停在这里。\n'
                    '三个办法：\n'
                    '  ① 换一个 --out-root（推荐）\n'
                    '  ② 手动删掉那个目录\n'
                    '  ③ 确认可以覆盖的话，在里面放一个空的 %s 文件'
                    % (target, MARK, len(entries), MARK))
        shutil.rmtree(target, ignore_errors=True)

    if base and os.path.isdir(base):
        shutil.copytree(base, target, symlinks=False)
    else:
        os.makedirs(target, exist_ok=True)

    # 打标记（下次就能认出这是我建的）
    try:
        io.open(os.path.join(target, MARK), 'w', encoding='utf-8').write(
            'This directory was created by dsh-orch orch_many.\n'
            'Delete this marker if you want to protect it from being rebuilt.\n')
    except Exception:
        pass


def dir_stats(path):
    """目录里有多少文件、多大"""
    n = 0
    total = 0
    for dirpath, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in ('replays', '.git')]
        for f in files:
            n += 1
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except Exception:
                pass
    return n, total


def run_one(model, task, workdir, out_json, args):
    """跑一个模型，返回 dict"""
    argv = [
        PY, AGENT,
        '--model', model,
        '--workdir', workdir,
        '--task', task,
        '--max-rounds', str(args.max_rounds),
        '--max-seconds', str(args.max_seconds),
        '--max-tokens', str(args.max_tokens),
        '--out', out_json,
    ]
    if args.min_seconds:
        argv += ['--min-seconds', str(args.min_seconds)]
    if args.allow:
        argv += ['--allow', args.allow]

    t0 = time.time()
    p = subprocess.run(argv, capture_output=True, env=build_env(),
                       timeout=args.max_seconds + 300)
    dt = time.time() - t0
    out = ((p.stdout or b'') + (p.stderr or b'')).decode('utf-8', errors='replace')

    rec = {'model': model, 'workdir': workdir, 'wall_seconds': round(dt, 1),
           'exit': p.returncode, 'log_tail': out[-2000:]}
    # 读 agent 写的 json
    if os.path.exists(out_json):
        try:
            d = json.loads(io.open(out_json, encoding='utf-8').read())
            rec.update({
                'stop_reason': d.get('stop_reason'),
                'rounds': d.get('rounds'),
                'agent_seconds': d.get('seconds'),
                'tokens_in': d.get('tokens_in'),
                'tokens_out': d.get('tokens_out'),
                'nudges': d.get('nudges'),
            })
            u = d.get('usage') or {}
            rec['cost_usd'] = u.get('cost_usd')
        except Exception as e:
            rec['parse_error'] = str(e)[:120]
    n, sz = dir_stats(workdir)
    rec['files'] = n
    rec['bytes'] = sz
    return rec


def parse_judge_stdout(stdout):
    """从 judge 输出里拿结构化结果。

    优先找最后一行符合 schema 的 JSON（match.py --json 就是这种）。
    找到就严格校验（局数对得上、没有 errors、wins+draws+losses == 局数），
    校验不过**直接报错**，不退回正则 —— 因为不可信的分数比没有分数更糟。

    没有 JSON 才退回正则，并在返回里标 source='regex'（调用方会打警告）。
    """
    import json as _json
    import re

    lines = [l.strip() for l in (stdout or '').split('\n') if l.strip()]

    # ① 先收集所有候选（扩展到最后 30 行，只认带 schema_version 且字段齐全的）
    NEED = ('schema_version', 'requested_games', 'completed_games',
            'wins', 'draws', 'losses')
    cands = []
    for line in lines[-30:]:
        if not line.startswith('{'):
            continue
        try:
            o = _json.loads(line)
        except Exception:
            continue
        if not isinstance(o, dict):
            continue
        if not all(k in o for k in NEED):
            continue
        cands.append((line, o))

    # ② 多个候选 → 报歧义，不猜
    #    为什么：judge 若先输出正确 JSON、后面又输出一个字段也合法但语义不同的 JSON，
    #    取最后一个会取错。宁可报错让人查，也不静默取一个可能错的。
    if len(cands) > 1:
        raise RuntimeError(
            'judge 输出了 %d 个候选 JSON，无法确定用哪个：%s'
            % (len(cands), ' | '.join(c[0][:60] for c in cands[:3])))

    for line, d in cands:
        # 严格校验
        req = d.get('requested_games')
        done = d.get('completed_games')
        w, dr, lo, er = (d.get('wins'), d.get('draws'),
                         d.get('losses'), d.get('errors'))
        problems = []
        if not isinstance(req, int) or req <= 0:
            problems.append('requested_games 非法: %r' % req)
        if done != req:
            problems.append('完成局数 %r != 请求局数 %r' % (done, req))
        if er not in (0, None):
            problems.append('有 %r 局出错' % er)
        for name, v in (('wins', w), ('draws', dr), ('losses', lo)):
            if not isinstance(v, int) or v < 0:
                problems.append('%s 非法: %r' % (name, v))
        if all(isinstance(v, int) for v in (w, dr, lo)) and req:
            if w + dr + lo != req:
                problems.append('w+d+l=%d != %d' % (w + dr + lo, req))
        if problems:
            raise RuntimeError('judge JSON 不可信：' + '；'.join(problems))
        return {
            'score': round((w + 0.5 * dr) / req, 4),
            'win_rate': round(w / req, 4),
            'wins': w, 'draws': dr, 'losses': lo,
            'games': req,
            'source': 'json',
        }

    # 兜底：正则（不可靠，调用方要知道）
    for pat in (r'score\s*=\s*([\d.]+)',
                r'胜率\s*([\d.]+)\s*%',
                r'([\d.]+)\s*/\s*(\d+)\s*=\s*([\d.]+)%'):
        m = re.search(pat, stdout or '')
        if m:
            v = float(m.groups()[-1])
            if v > 1.5:
                v = v / 100.0
            return {'score': round(v, 4), 'source': 'regex'}
    return None


# ---------------------------------------------------------------------------
# 命令执行：参数化优先（2026-11-27 加，项目负责人选方案 A）
#
# 判据：命令里有 shell 元字符 → 必须用 shell（否则管道/重定向跑不了）；
#       没有 → 用 shlex.split 转 argv，shell=False，这样模型没法靠拼接注入。
#
# ⚠ 这**不是沙箱**。模型仍然可以：
#   · 读 ~/.dsh/.credentials.yaml 里的 API key
#   · 访问网络
#   · 删除工作目录外的文件
#   本机同权限下挡不住这些。这里只做「命令字符串不被拼接利用」。
# ---------------------------------------------------------------------------








def run_judge(judge_cmd_template, workdir):
    """跑对比脚本，返回 (result_dict_or_None, output_tail)"""
    cmd = judge_cmd_template.replace('{workdir}', workdir)
    try:
        rc, _o, _e, _used = run_command(cmd, workdir, build_env(), 1800)
        class _P: pass
        p = _P(); p.returncode = rc
        p.stdout = _o; p.stderr = _e
        out = ((p.stdout or b'') + (p.stderr or b'')).decode('utf-8', errors='replace')
        try:
            res = parse_judge_stdout(out)
        except RuntimeError as e:
            return {'error': str(e)[:200]}, out[-1500:]
        return res, out[-1500:]
    except Exception as e:
        return {'error': 'judge 失败: %s' % str(e)[:200]}, 


def main():
    ap = argparse.ArgumentParser(description='并发派活给多个模型')
    ap.add_argument('--task', default=None)
    ap.add_argument('--task-file', default=None)
    ap.add_argument('--base', default=None, help='基础工作目录（会复制给每个模型）')
    ap.add_argument('--models', required=True, help='逗号分隔，如 your-model,your-strong-model')
    ap.add_argument('--out-root', required=True, help='输出根目录')
    ap.add_argument('--max-rounds', type=int, default=40)
    ap.add_argument('--max-seconds', type=int, default=1800)
    ap.add_argument('--max-tokens', type=int, default=900000)
    ap.add_argument('--min-seconds', type=int, default=0)
    ap.add_argument('--allow', default='python,g++,gcc')
    ap.add_argument('--judge', default=None,
                    help='对比脚本模板，{workdir} 会替换成各模型的工作目录')
    ap.add_argument('--parallel', type=int, default=0,
                    help='同时跑几个（0 = 不限，全部同时跑）')
    a = ap.parse_args()

    if a.task_file:
        a.task = io.open(a.task_file, encoding='utf-8').read()
    if not a.task:
        print('ERR 必须给 --task 或 --task-file')
        return 2

    models = [m.strip() for m in a.models.split(',') if m.strip()]
    if not models:
        print('ERR --models 是空的')
        return 2

    os.makedirs(a.out_root, exist_ok=True)
    print('=' * 70)
    print('  并发派活：%d 个模型' % len(models))
    print('  任务：%s' % (a.task.strip().split('\n')[0][:60]))
    print('  上限：%d 轮 / %d 秒 / %d token 每模型'
          % (a.max_rounds, a.max_seconds, a.max_tokens))
    if a.min_seconds:
        print('  最少跑：%d 秒（没到不许收工）' % a.min_seconds)
    print('=' * 70)

    # 准备目录
    jobs = []
    for m in models:
        wd = os.path.join(a.out_root, safe_name(m))
        # 2026-11-28：prepare_workdir 现在会在「目标目录不是我们建的」时抛错，
        # 这里捕获成一句人话，不要让它变成一个 traceback。
        try:
            prepare_workdir(a.base, wd)
        except UnsafeTargetError as e:
            sys.stderr.write('\n[orch_many] 拒绝覆盖不安全的目录：\n%s\n\n'
                             % str(e))
            sys.exit(4)
        out_json = os.path.join(a.out_root, safe_name(m) + '.report.json')
        jobs.append((m, wd, out_json))
        print('  准备 %-22s → %s' % (m, wd))

    print()
    print('  开始跑…')
    t_all = time.time()

    # 并发执行
    import concurrent.futures as cf
    results = []
    max_workers = a.parallel if a.parallel > 0 else len(jobs)
    with cf.ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {}
        for m, wd, oj in jobs:
            f = ex.submit(run_one, m, a.task, wd, oj, a)
            futs[f] = m
        for f in cf.as_completed(futs):
            m = futs[f]
            try:
                rec = f.result()
            except Exception as e:
                rec = {'model': m, 'exit': -1, 'error': str(e)[:200]}
            results.append(rec)
            print('  ✓ %-22s %s  %s 轮  %s 秒'
                  % (m, rec.get('stop_reason') or 'ERR',
                     rec.get('rounds'), rec.get('wall_seconds')))

    wall = time.time() - t_all

    # judge
    if a.judge:
        print()
        print('  跑对比脚本…')
        for rec in results:
            res, out = run_judge(a.judge, rec['workdir'])
            rec['judge'] = res or {}
            rec['score'] = (res or {}).get('score')
            rec['judge_tail'] = out
            if res and res.get('error'):
                print('  %-22s ✗ %s' % (rec['model'], res['error'][:80]))
            elif res:
                src = res.get('source')
                extra = ''
                if res.get('wins') is not None:
                    extra = ' (%d胜/%d平/%d负 of %d)' % (
                        res['wins'], res['draws'], res['losses'], res['games'])
                warn = '  ⚠用正则兜底，可信度低' if src == 'regex' else ''
                print('  %-22s score=%.4f%s%s' % (rec['model'], res['score'], extra, warn))
            else:
                print('  %-22s score=无（judge 没给出可解析结果）' % rec['model'])

    # 对比表
    print()
    print('=' * 70)
    print('  对比表（总墙钟 %.1f 秒）' % wall)
    print('=' * 70)
    hdr = '  %-22s %-14s %4s %8s %12s %9s %6s %7s %8s' % (
        '模型', '停止原因', '轮数', '用时', 'token(in/out)', '花费', '文件', '产物KB', 'score')
    print(hdr)
    print('  ' + '-' * (len(hdr) - 2))
    for rec in sorted(results, key=lambda r: -(r.get('score') or -1)):
        tin = rec.get('tokens_in') or 0
        tout = rec.get('tokens_out') or 0
        cost = rec.get('cost_usd')
        cost_s = ('$%.4f' % cost) if cost else '-'
        sc = rec.get('score')
        sc_s = ('%.4f' % sc) if sc is not None else '-'
        print('  %-22s %-14s %4s %7.1fs %5d/%-5d %9s %6s %7.0f %8s'
              % (rec.get('model'), (rec.get('stop_reason') or 'ERR')[:14],
                 rec.get('rounds') or 0, rec.get('wall_seconds') or 0,
                 tin, tout, cost_s,
                 rec.get('files') or 0, (rec.get('bytes') or 0) / 1024.0, sc_s))

    # 存一份完整结果
    summary_path = os.path.join(a.out_root, 'summary.json')
    io.open(summary_path, 'w', encoding='utf-8').write(
        json.dumps(results, ensure_ascii=False, indent=2))
    print()
    print('  完整结果: %s' % summary_path)

    # 如果跑了 judge，按分数给个名次
    if a.judge:
        scored = [r for r in results if r.get('score') is not None]
        if scored:
            print()
            print('  名次（按 score）：')
            for i, r in enumerate(sorted(scored, key=lambda x: -x['score']), 1):
                print('    %d. %-22s %.4f' % (i, r['model'], r['score']))

    return 0


if __name__ == '__main__':
    sys.exit(main())
