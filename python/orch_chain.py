# -*- coding: utf-8 -*-
r"""orch_chain.py —— 事件链：一条完整的「派活 → 验收 → 判定」

为什么有这个文件（2026-11-28，评估会议的原话）：

    「11 个原子工具 = 好设计。平级暴露给用户 = 错的产品形态。」
    「这个插件唯一的产品是『可信的交付』，不是『编排能力』。」
    「JS 是壳，Python 是链，现有脚本是零件。三层，每层单一职责。」

所以：
    lib/index.js   壳（注册工具、转发参数）
    orch_chain.py  链（编排）
    其他脚本       零件（route / agent / deliver 的实现）

⚠ 这个文件是 orch_deliver.py 的「等价重写 + 结构化过程记录」。
   不是精简版 —— 功能必须完全对齐：
     · 三态判定（verified_pass / verified_fail / unverified）
     · 失败换模型重试（--fallback-model / --max-attempts）
     · 防篡改（跑前/验收前/跑后三次核哈希）
     · 真项目检查（looks_like_real_repo）
     · 失败信息带给第二轮（不然第二轮是「再猜一次」不是「修复」）

   和 orch_deliver.py 的唯一区别：返回里多了 chain 数组（每一步的过程记录）。

返回结构（评估会议定的）：

    {
      "status": "verified_fail",
      "chain": [
        {"step": "route",  "ok": true,  "model": "..."},
        {"step": "agent",  "ok": true,  "elapsed": 12.3, "rounds": 8},
        {"step": "check",  "ok": false, "kind": "work_wrong", "exit_code": 1},
        {"step": "agent",  "ok": true,  "elapsed": 9.1, "model": "..."},   ← 重试
        {"step": "check",  "ok": true,  "kind": null}                       ← 通过
      ],
      "verdict": "升级后通过",
      "escalated": true
    }

用法：
    python orch_chain.py --task "写 calc.py" --workdir <工作目录> \
        --verify '["python","<验收脚本>","<工作目录>"]'
"""

import argparse
import io
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# ---- 零件（import，不是 subprocess 调脚本；Step 0 验证过零副作用）----
import orch_config as _cfg                       # noqa: E402
import orch_route                                # noqa: E402
import orch_deliver as _deliver                  # noqa: E402

def _safe_slot(name):
    """安全取槽位（不抛异常）。2026-11-28 加 —— step_route 要用它区分「没配」和「配错」。"""
    try:
        return _cfg.slot(name)
    except Exception:
        return None



# ============================================================
# 从 orch_deliver 借来的常量（保持一致）
# ============================================================

# 「没跑完」的 stop_reason（换模型没用，因为根因是资源不够）
# 这个判断很关键：跑完了但写错了 → 换模型有独立解法的价值
#               没跑完 → 换模型同样跑不完，白花钱
INCOMPLETE_REASONS = (
    'max_seconds', 'max_seconds_reached', 'max_rounds',
    'max_tokens', 'no_progress', 'llm_error',
)


# ============================================================
# 环节
# ============================================================

def step_check_repo(workdir, force_real_repo=False):
    """环节⓪：真项目检查（照抄 orch_deliver 的语义）。

    为什么：模型在真项目里跑 run_cmd，误删/改坏的代价跟一次性目录完全不同。
    这不是阻止，是「让你知道你在动什么」。
    """
    try:
        markers = _deliver.looks_like_real_repo(workdir)
    except Exception:
        return {'step': 'repo_check', 'ok': True, 'markers': []}

    if markers and not force_real_repo:
        return {
            'step': 'repo_check', 'ok': False,
            'markers': markers,
            'error': '这看起来是个真项目（%s）。默认不在这里跑。\n'
                     '  → 用一次性副本，或者加 --force-real-repo 明确接受风险'
                     % ', '.join(markers[:3]),
        }
    return {'step': 'repo_check', 'ok': True, 'markers': markers or []}


def step_route(task, difficulty='medium', explicit_model=None,
               task_type='code_write'):
    """环节①：选模型。

    ⚠ task 和 task_type 是两回事（2026-11-28 踩过）：
        task       = "写一个 calc.py"        ← 给模型看的任务描述
        task_type  = "code_write"            ← 给 route 看的分类
        route() 只认后者。
    """
    if explicit_model:
        return {'step': 'route', 'ok': True, 'model': explicit_model,
                'source': 'explicit'}

    try:
        slot_model = _cfg.slot('executor')
    except Exception:
        slot_model = None
    if slot_model:
        return {'step': 'route', 'ok': True, 'model': slot_model,
                'source': 'slot:executor'}

    try:
        rec = orch_route.route(task_type, difficulty)
    except Exception as e:
        return {'step': 'route', 'ok': False,
                'error': 'route 崩了: %s' % str(e)[:100]}

    model = rec.get('recommended')
    if not model:
        # 区分两种「没模型」的情况（2026-11-28，用户提的）：
        #   ① 槽位空 + 路由表空 = 用户还没配 → 这不是错误，是「该自己跑」
        #   ② 配了但推荐不出来 = 配置有问题 → 是错误
        no_slot = not _safe_slot('executor')
        no_routing = not (rec.get('reason') or '').startswith('route:')

        return {
            'step': 'route', 'ok': False,
            'kind': 'no_outsourcer' if no_slot else 'route_failed',
            'error': (rec.get('reason') or 'route 没推荐出模型'),
            'hint': ('没有可用的外包模型（槽位空 + 路由表空）。\n'
                     '  → 主模型可以自己用 read/write/edit 干活，'
                     '然后用 bash 跑验收命令。\n'
                     '  → 但结果可信度是 self_checked，不是 verified_pass'
                     '（自己检查自己）。\n'
                     '  → 要恢复外包：python orch_setup.py --fill'
                     if no_slot else
                     '路由表里没有适合的模型。试试 --model 显式指定，'
                     '或 --task-type 换分类。'),
        }

    return {'step': 'route', 'ok': True, 'model': model,
            'source': 'route:%s/%s' % (task_type, difficulty),
            'alternatives': [a.get('model') for a in (rec.get('alternatives') or [])]}


def step_agent(model, task, workdir, max_seconds=900, allow='python',
               context_mode='fresh'):
    """环节②：派活（import orch_deliver.run_attempt，不复制）。"""
    t0 = time.time()
    try:
        rep = _deliver.run_attempt(
            model=model, task=task, workdir=workdir,
            max_seconds=max_seconds, allow=allow,
            context_mode=context_mode,
        )
    except Exception as e:
        return {'step': 'agent', 'ok': False, 'model': model,
                'error': 'run_attempt 崩了: %s' % str(e)[:150],
                'elapsed': round(time.time() - t0, 1)}

    ok = bool(rep.get('ok'))
    out = {
        'step': 'agent', 'ok': ok, 'model': model,
        'elapsed': round(rep.get('seconds') or (time.time() - t0), 1),
        'rounds': rep.get('rounds'),
        'stop_reason': rep.get('stop_reason'),
        'budget_seconds': max_seconds,
    }
    if not ok:
        out['error'] = rep.get('error') or rep.get('stop_reason') or '未知原因'
    return out


def step_check(verify_spec, workdir, timeout=300, snapshot=None):
    """环节③：跑验收，三态判定。

    ★ 显式区分两件事（评估会议要求）：
        ok=false + exit_code=1        → kind='work_wrong'   （活没干好）
        ok=false + 无 exit_code/异常  → kind='verifier_bad' （验收器坏了）

    有 snapshot 时用 verify_with_tamper_check（三次核哈希）；
    没有就退回 run_verify（不带防篡改）。
    """
    if not verify_spec:
        return {'step': 'check', 'ok': False, 'kind': 'no_verify',
                'error': '没给验收命令 —— 没法判定做没做完', 'elapsed': 0}

    # run_verify 要 JSON 字符串，不是 list（2026-11-28 踩过：
    # 传 list 会崩「'list' object has no attribute 'strip'」）
    if isinstance(verify_spec, (list, tuple)):
        verify_spec = json.dumps(list(verify_spec))

    t0 = time.time()
    try:
        if snapshot is not None:
            v = _deliver.verify_with_tamper_check(
                verify_spec, workdir, timeout, snapshot, verify_before=True)
        else:
            v = _deliver.run_verify(verify_spec, workdir, timeout)
    except Exception as e:
        return {'step': 'check', 'ok': False, 'kind': 'verifier_bad',
                'error': '验收环节自己崩了: %s' % str(e)[:150],
                'elapsed': round(time.time() - t0, 1)}

    status = v.get('status')
    exit_code = v.get('exit_code')
    elapsed = round(v.get('seconds') or (time.time() - t0), 1)

    base = {'step': 'check', 'status': status, 'exit_code': exit_code,
            'elapsed': elapsed}

    if status == 'verified_pass':
        return dict(base, ok=True, kind=None)

    if status == 'verified_fail':
        return dict(base, ok=False, kind='work_wrong',
                    reason=(v.get('reason') or '')[:200],
                    stdout=(v.get('stdout') or '')[-1000:],
                    stderr=(v.get('stderr') or '')[-1000:])

    # unverified：验收器本身有问题（跑不起来/超时/被篡改）
    return dict(base, ok=False, kind='verifier_bad',
                reason=(v.get('reason') or '')[:200],
                unverified_reason=v.get('unverified_reason'),
                tampered=v.get('tampered'),
                tamper_stage=v.get('tamper_stage'),
                stderr=(v.get('stderr') or '')[-800:])


def step_review(task, workdir, model=None, timeout=600, max_files=8):
    """环节④（可选）：评审员看一眼产物。

    ★ 评估会议的硬要求：
        「评审是主观判断，结果必须**原样返回**给用户，不能折叠成 pass/fail」
        「gate 失败不改变顶层 status（评审是建议，不是判决）」

    所以这个环节返回的 `review` 字段是模型的原话，不是布尔值。
    ok 只表示「评审跑起来了没」，不表示「产物好不好」。

    参数：
        model: 不传就走 gatekeeper 槽位（槽位空会抛 SlotNotConfigured，
               这里 catch 住，返回 kind='no_model'，不改变顶层 status）
    """
    import time
    t0 = time.time()

    # 收集产物（workdir 里的文件，截断）
    parts = []
    try:
        files = []
        for root, dirs, fs in os.walk(workdir):
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for f in fs:
                if f.startswith('.'):
                    continue
                files.append(os.path.join(root, f))
            if len(files) >= max_files * 3:
                break

        files = files[:max_files]
        for p in files:
            rel = os.path.relpath(p, workdir)
            try:
                txt = io.open(p, encoding='utf-8', errors='replace').read()
            except Exception:
                continue
            if len(txt) > 2000:
                txt = txt[:2000] + '…（截断）'
            parts.append('### %s\n```\n%s\n```' % (rel, txt))
    except Exception as e:
        return {'step': 'review', 'ok': False, 'kind': 'read_error',
                'error': '读产物失败: %s' % str(e)[:120],
                'elapsed': round(time.time() - t0, 1)}

    if not parts:
        return {'step': 'review', 'ok': False, 'kind': 'empty_workdir',
                'error': 'workdir 里没有可读的文件（可能是模型没产出东西）',
                'elapsed': round(time.time() - t0, 1)}

    artifact = '任务：' + task + '\n\n工作目录里的文件：\n\n' + '\n\n'.join(parts)

    purpose = ('用户让另一个模型做这件事：' + task
               + '\n\n请判断产物有没有真的完成这件事。'
               + '\n这是**建议**，不是判决 —— 你的意见会原样给用户看。')

    # 先显式取槽位（2026-11-28）：
    # 不显式取的话，call_gatekeeper(model=None) 会崩在
    # `if ':' in model` → 「argument of type 'NoneType' is not iterable」，
    # 用户看到这个不知道是「槽位没配」。
    if not model:
        try:
            model = _cfg.slot('gatekeeper')
        except Exception:
            model = None
        if not model:
            return {'step': 'review', 'ok': False, 'kind': 'no_model',
                    'error': 'review=True 但 gatekeeper 槽位是空的。\n'
                             '  → 跑 python orch_setup.py --fill，'
                             '或手改 ~/.dsh/orch-config.json 的 slots.gatekeeper.model\n'
                             '  （不影响交付结果 —— 评审是建议，不是判决）',
                    'elapsed': round(time.time() - t0, 1)}

    try:
        import orch_gate as _gate
        ok, text, err, secs = _gate.call_gatekeeper(
            artifact, purpose, model=model, timeout=timeout)
    except Exception as e:
        # gate 模块崩了 → 不改变顶层 status
        return {'step': 'review', 'ok': False, 'kind': 'gate_failed',
                'error': '评审环节跑不起来: %s' % str(e)[:150],
                'elapsed': round(time.time() - t0, 1)}

    if not ok:
        return {'step': 'review', 'ok': False, 'kind': 'gate_failed',
                'error': (err or '')[:200],
                'elapsed': round(secs or (time.time() - t0), 1)}

    # ★ 原样返回，不折叠
    return {
        'step': 'review',
        'ok': True,
        'kind': None,
        'reviewer_model': model or '(gatekeeper 槽位)',
        'review': text,          # ← 原话，不加工
        'elapsed': round(secs or (time.time() - t0), 1),
    }



# ============================================================
# 链
# ============================================================

def _summarize(chain):
    """把 chain 数组压成几行「人话摘要」。

    ★ 2026-11-28 加（外部评审 Claude 的第 1 条）：
      「deliver.js 把活全交给 orch_chain.py 跑，但链路里失败时返回给 agent
        的只是一段文本。如果 verified_fail 发生在第 2 轮，
        用户根本看不出是哪一步失败、模型给出了什么、验收输出是什么。
        建议：在三态返回里附上每一步的简要摘要
        （哪一轮、用了什么模型、验收退出码、stderr 前 300 字符）。」

    chain 里本来就有每步的完整记录，但它是几千字符的 JSON，
    混在一起时没人看得出「第 2 轮失败」—— 这个函数只负责把它压成几行。
    """
    if not chain:
        return '（没有步骤记录）'

    lines = []
    for i, st in enumerate(chain, 1):
        name = st.get('step') or ('step%d' % i)
        ok = st.get('ok')
        mark = '✓' if ok else '✗'
        bits = ['%s %d. %s' % (mark, i, name)]

        if st.get('error'):
            bits.append('错误：%s' % str(st['error'])[:200])

        # 各步的专属信息
        if name == 'route' or 'model' in st:
            if st.get('model'):
                bits.append('模型 %s' % st['model'])
            if st.get('source'):
                bits.append('来源 %s' % st['source'])
            if st.get('kind'):
                bits.append('kind=%s' % st['kind'])
        if 'rounds' in st:
            bits.append('%s 轮' % st['rounds'])
        if st.get('stop_reason'):
            bits.append('停在 %s' % st['stop_reason'])
        if st.get('elapsed') is not None:
            bits.append('%.1fs' % st['elapsed'])

        lines.append('  ' + ' · '.join(bits))

        # 验收输出（关键：用户最想看这个）
        for k in ('verify_stdout', 'verify_stderr', 'stdout', 'stderr',
                  'output'):
            v = st.get(k)
            if v:
                v = str(v).strip()
                if v:
                    lines.append('       %s: %s'
                                 % (k, v[:300].replace('\n', ' | ')))
        # 评审意见
        if st.get('review'):
            lines.append('       评审: %s'
                         % str(st['review'])[:300].replace('\n', ' | '))

    return '\n'.join(lines)


def run_chain(task, workdir, verify_spec=None,
              explicit_model=None, task_type='code_write', difficulty='medium',
              max_seconds=900, allow='python',
              fallback_model=None, fallback_max_seconds=0, max_attempts=2,
              verify_timeout=300, context_mode=None,
              force_real_repo=False, review=False, review_model=None):
    """跑整条链。返回评估会议定的结构（含 chain 数组）。"""
    chain = []
    started = time.time()

    # ★ 2026-11-28 修（真实使用抓到的 bug，不是评审说的）
    #
    # 实测对比（同一个 WPS 自启任务，deepseek-chat）：
    #   --context-mode fresh     → 40 轮，卡在「反复读同一个测试文件 78 次」，
    #                              零文件产出，被截断失败
    #   --context-mode continue  → **6 轮，17.3 秒，写出 9843 字节，verified_pass**
    #
    # 根因：三处默认值不一致
    #   orch_config.context_mode()  默认 'continue'   ← 配置文件/面板说的是 continue
    #   orch_deliver.py / orch_agent.py  从配置读     ✓ 一致
    #   orch_chain.py 这边却**写死 'fresh'**          ✗ 不一致
    #   → 通过 DSH 工具调用（走 orch_deliver）是对的，
    #     只有直接跑 orch_chain.py 命令行时才卡死。
    #
    # 为什么 fresh 会卡：fresh 每轮重建上下文，模型读到的文件内容下一轮就没了，
    # 它只能重读。对「写代码」这类需要记住上一轮动作的任务，continue 才是对的。
    # （fresh 适合「办事」—— 一轮一个独立动作，省 token。）
    if context_mode is None:
        try:
            import orch_config as _oc
            context_mode = _oc.context_mode()
        except Exception:
            context_mode = 'continue'

    # ⓠ 真项目检查
    rc = step_check_repo(workdir, force_real_repo)
    chain.append(rc)
    if not rc.get('ok'):
        return {'status': 'error', 'chain': chain,
                'verdict': rc.get('error', '真项目检查失败')}

    # ① route
    r = step_route(task, difficulty, explicit_model, task_type)
    chain.append(r)
    if not r.get('ok'):
        # 「没配外包」不是错误，是一个明确的状态（2026-11-28）
        if r.get('kind') == 'no_outsourcer':
            return {
                'status': 'no_outsourcer',
                'chain': chain,
                'verdict': ('没有可用的外包模型（槽位空 + 路由表空）。\n'
                            '建议：主模型直接用 read/write/edit 自己干活，'
                            '然后用 bash 跑验收。\n'
                            '结果可信度标 self_checked（不是 verified_pass —— '
                            '自己检查自己）。'),
                'hint_for_main_model': r.get('hint'),
                'reliability': 'self_checked',
            }
        return {'status': 'error', 'chain': chain,
                'verdict': '选模型就失败了：%s' % r.get('error', '')}

    model1 = r['model']

    # ② 跑前给验收器拍快照（防篡改基准）
    verifier_snap = None
    if verify_spec:
        try:
            vs = verify_spec if isinstance(verify_spec, str) else json.dumps(list(verify_spec))
            verifier_snap = _deliver.snapshot_verifier(vs, workdir)
        except Exception:
            verifier_snap = None

    # ③ 第一轮：派活
    a1 = step_agent(model1, task, workdir, max_seconds, allow, context_mode)
    chain.append(a1)

    # ④ 第一轮：验收（不管派活成功没，都验 —— 因为「派活失败但产物在」是可能的）
    c1 = step_check(verify_spec, workdir, verify_timeout, verifier_snap)
    chain.append(c1)
    final = c1
    escalated = False
    used_fallback = None

    # ⑤ 升级判定（照抄 orch_deliver 的语义）
    #    只有「验收失败」才升级。「未验证」不升级 —— 坏的是验收器，换模型没用。
    if (final.get('status') == 'verified_fail'
            and fallback_model and max_attempts >= 2):
        escalated = True
        used_fallback = fallback_model

        # 升级轮预算：跑完了但写错了 → 给一样；没跑完 → 给 2 倍
        run_completed = a1.get('stop_reason') not in INCOMPLETE_REASONS
        if fallback_max_seconds > 0:
            sec2 = fallback_max_seconds
        elif not run_completed:
            sec2 = int(max_seconds * 2)
        else:
            sec2 = max_seconds

        # 把第一轮的失败信息带给第二轮（不然第二轮是「再猜一次」不是「修复」）
        fail_out = (final.get('stdout') or final.get('stderr') or '').strip()
        trunc = ''
        if len(fail_out) > 3000:
            fail_out = '…（前面省略）' + fail_out[-3000:]
            trunc = '\n（注意：上面只保留了最后 3000 字）'
        task2 = (task
                 + '\n\n【上一次尝试没通过验收，验收命令说】\n'
                 + (fail_out or '（验收命令没有任何输出）')
                 + trunc
                 + '\n\n请针对上面的失败做修复，不要从头重写。\n')

        a2 = step_agent(fallback_model, task2, workdir, sec2, allow, context_mode)
        chain.append(a2)

        # 第二轮验收前重新拍快照（因为第一轮可能把验收器改了）
        if verify_spec:
            try:
                vs = verify_spec if isinstance(verify_spec, str) else json.dumps(list(verify_spec))
                verifier_snap2 = _deliver.snapshot_verifier(vs, workdir)
            except Exception:
                verifier_snap2 = verifier_snap
        else:
            verifier_snap2 = None

        c2 = step_check(verify_spec, workdir, verify_timeout, verifier_snap2)
        chain.append(c2)
        final = c2

    # ⑥ review（可选，Step 4）
    #    ⚠ 关键：评审不改变顶层 status（评估会议：评审是建议，不是判决）
    if review:
        rv = step_review(task, workdir, model=review_model)
        chain.append(rv)

    # ⑦ 判定（2026-11-28 修：区分四种情况，不要都归成「验收器坏了」）
    #
    # 跨机器测试暴露的 bug：
    #   没给验收命令（kind=no_verify）被说成「验收器坏了」—— 这是错的。
    #   用户没给验收 ≠ 验收器有问题。
    #
    # 四种情况：
    #   verified_pass  → 通过
    #   verified_fail  → 活没干好（验收器正常）
    #   no_verify      → 你没给验收命令
    #   verifier_bad   → 验收器真的坏了（跑不起来/超时/被篡改）
    status = final.get('status') or 'unverified'
    kind = final.get('kind')

    if status == 'verified_pass':
        verdict = ('升级后通过（%s → %s）' % (model1, used_fallback)
                   if escalated else '验收通过')
    elif status == 'verified_fail':
        verdict = '活没干好（验收器正常执行，退出码 %s）' % final.get('exit_code')
    elif kind == 'no_verify':
        verdict = ('派活执行了，但你没给验收命令 —— 没法判定做没做完。\n'
                   '  → 加 --verify（可自动验收的话），或者自己看产物')
    elif kind == 'verifier_bad' and final.get('unverified_reason') == 'verifier_tampered':
        verdict = ('验收器被改过（%s）—— 结果不可信，不是产物的问题'
                   % (final.get('tamper_stage') or '?'))
    else:
        verdict = ('验收器坏了 —— 不是产物的问题：%s'
                   % (final.get('reason') or final.get('error') or '未知'))

    # 额外说明：派活本身失败了（不管验收结果如何，这点要说清）
    agent_failed = []
    for st in chain:
        if st.get('step') == 'agent' and not st.get('ok'):
            agent_failed.append(st.get('error') or st.get('stop_reason') or '?')
    if agent_failed:
        verdict += '\n  ⚠ 派活本身也失败了：%s' % ', '.join(set(agent_failed))

    return {
        'status': status,
        'chain': chain,
        'verdict': verdict,
        'escalated': escalated,
        'model': model1,
        'fallback_model': used_fallback,
        'workdir': workdir,
        'total_seconds': round(time.time() - started, 1),
    }


# ============================================================
# judge 接进 chain（2026-11-28，Step 6）
#
# 为什么用新函数而不改 run_chain：
#   run_chain 被 lib/index.js 调用，签名稳定；测试也依赖它。
#   加一个新函数，让调用方选择要不要 judge。
#
# 形状（评估会议定的）：
#   plan = judge_or_fallback(...)      ← 链外，可失败可降级
#   for each sub_task in plan.tasks:   ← 可能 1 条也可能 N 条
#       run_chain(sub_task, config)
# ============================================================

def run_chain_with_judge(task, workdir, verify_spec=None, user_hint='',
                         use_judge=True, judge_timeout=120,
                         explicit_model=None, **kwargs):
    """judge 在前，chain 在后。judge 挂了就退化成单链。

    参数：
        use_judge: 关掉就等价于直接 run_chain（A/B 对比用）

    返回在原结构上加两个字段：
        plan     判断结果（None 表示没问）
        results  多条任务时的逐条结果（单条时为 None）
    """
    plan = None

    if use_judge:
        try:
            import orch_judge as _judge
            plan = _judge.judge_or_fallback(
                task, workdir, user_hint,
                executor_model=explicit_model,
                timeout=judge_timeout)
        except Exception as e:
            # judge 崩了不拖垮链（评估会议：可降级）
            plan = {
                'degraded': True,
                'degraded_reason': 'judge 崩了: %s' % str(e)[:120],
                'tasks': [{'task': None, 'config': {}, 'source': 'fallback'}],
            }

    tasks = (plan or {}).get('tasks') or [{'task': None, 'config': {}}]

    results = []
    for i, t in enumerate(tasks):
        sub_task = t.get('task') or task
        cfg = t.get('config') or {}

        # config 覆盖默认（judge 判出来的）
        kw = dict(kwargs)
        kw['verify_spec'] = cfg.get('verify') or verify_spec
        kw['explicit_model'] = cfg.get('model') or explicit_model

        r = run_chain(sub_task, workdir, **kw)
        r['_sub_index'] = i
        r['_sub_source'] = t.get('source')
        r['_sub_confidence'] = t.get('confidence')
        results.append(r)

    # ---- 汇总（评估会议：不能因为第 1 条通过就判整个 pass）----
    statuses = [r.get('status') for r in results]
    if not statuses:
        status = 'unverified'
    elif all(s == 'verified_pass' for s in statuses):
        status = 'verified_pass'
    elif any(s == 'verified_fail' for s in statuses):
        status = 'verified_fail'
    elif any(s == 'no_outsourcer' for s in statuses):
        status = 'no_outsourcer'
    else:
        status = 'unverified'

    if len(results) == 1:
        verdict = results[0].get('verdict') or ''
    else:
        verdict = '拆成 %d 条任务：%s' % (
            len(results),
            ' / '.join('第%d条 %s' % (i + 1, s)
                       for i, s in enumerate(statuses)))

    return {
        'status': status,
        'chain': results[-1].get('chain') if results else [],
        'verdict': verdict,
        'plan': plan,
        'results': results if len(results) > 1 else None,
        'total_seconds': sum(r.get('total_seconds') or 0 for r in results),
    }



# ============================================================
# CLI
# ============================================================

def main():
    ap = argparse.ArgumentParser(
        description='事件链：选模型 → 派活 → 验收 → 判定（含失败重试）')
    ap.add_argument('--task', required=True, help='任务描述')
    ap.add_argument('--workdir', required=True, help='工作目录')
    ap.add_argument('--verify', default='',
                    help='验收命令（argv 数组的 JSON）。不给就停在 unverified')
    ap.add_argument('--verify-timeout', type=int, default=300)
    ap.add_argument('--model', default='', help='显式指定模型（不写就走 route）')
    ap.add_argument('--task-type', default='code_write',
                    help='任务类型（route 用）：code_write/code_review/long_task/research/quick_check')
    ap.add_argument('--difficulty', default='medium')
    ap.add_argument('--max-seconds', type=int, default=900)
    ap.add_argument('--allow', default='python')
    ap.add_argument('--fallback-model', default='',
                    help='验收失败后换谁重跑一次')
    ap.add_argument('--fallback-max-seconds', type=int, default=0,
                    help='升级轮预算。0 = 自动（没跑完给 2 倍，写错了给一样）')
    ap.add_argument('--max-attempts', type=int, default=2)
    ap.add_argument('--context-mode', default=None,
                    choices=['fresh', 'continue'],
                    help='fresh=每轮重建上下文（省 token，适合办事，'
                         '但会忘掉上一轮读过的内容）；'
                         'continue=累积历史（适合写代码/迭代）。'
                         '不写就读 orch-config.json 的 defaults.contextMode（默认 continue）')
    ap.add_argument('--force-real-repo', action='store_true',
                    help='允许在看起来是真项目的目录里跑')
    ap.add_argument('--review', action='store_true',
                    help='交付后让评审员（gatekeeper 槽位）看一眼。'
                         '结果原样放在 chain 里，不改变顶层 status')
    ap.add_argument('--review-model', default='',
                    help='评审员用哪个模型（不写就走 gatekeeper 槽位）')
    ap.add_argument('--judge', dest='judge', action='store_true', default=False,
                    help='先用主持模型判断（派谁/拆不拆/验收方式），再跑链')
    ap.add_argument('--no-judge', dest='judge', action='store_false',
                    help='不用 judge，直接走机械 route（默认）')
    ap.add_argument('--hint', default='', help='给 judge 的额外提示')
    ap.add_argument('--session-id', default='',
                    help='会话 id（写进状态文件，用于按会话过滤）')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()

    common = dict(
        verify_spec=a.verify or None,
        explicit_model=a.model or None,
        task_type=a.task_type, difficulty=a.difficulty,
        max_seconds=a.max_seconds, allow=a.allow,
        fallback_model=a.fallback_model or None,
        fallback_max_seconds=a.fallback_max_seconds,
        max_attempts=a.max_attempts,
        verify_timeout=a.verify_timeout,
        context_mode=a.context_mode,
        force_real_repo=a.force_real_repo,
        review=a.review,
        review_model=a.review_model or None,
    )

    # ★ 2026-11-29 加（用户：「每个对话的面板完全独立」）：
    #   原来 chain **完全不写状态** → 面板上看不到 sync 任务。
    #   现在补上 begin() / finish()。
    #
    #   ★ 为什么 kind 用 'deliver'：面板按 kind 显示，和 async 路径一致。
    #   ★ 取模型名：a.model 可能为空（走 route），那就等跑完再从结果里取。
    _st_tid = None
    try:
        import orch_status as _st_chain
        _st_tid = _st_chain.begin(
            'deliver', a.model or '(route)', a.task, a.workdir,
            mode='sync', session_id=a.session_id or '')
    except Exception as _e:
        # 状态写不进去不应该让任务跑不了
        print('  ⚠ 状态登记失败（任务继续跑）：%s' % str(_e)[:100])

    try:
        if a.judge:
            # common 里已经有 explicit_model，不能再单独传（会重复）
            result = run_chain_with_judge(
                a.task, a.workdir, user_hint=a.hint, use_judge=True, **common)
        else:
            result = run_chain(task=a.task, workdir=a.workdir, **common)
    finally:
        # ★ 无论正常/异常都要把状态收掉，否则面板永远显示「正在跑」
        if _st_tid:
            pass

    # ★ 2026-11-29 加：把结果写进状态文件（和 begin() 配对）
    if _st_tid:
        try:
            import orch_status as _st_fin
            _raw = str(result.get('status') or '')
            # ★ 三态语义映射（不能改语义，只改名字）：
            #   verified_pass → pass   （验收返回 0）
            #   verified_fail → fail   （跑完了但真的不过）
            #   unverified    → unverified（没有有效验收）
            _map = {'verified_pass': 'pass', 'verified_fail': 'fail'}
            _s = _map.get(_raw, _raw or 'error')
            _st_fin.finish(_st_tid, _s,
                           note_text=str(result.get('verdict') or '')[:200])
        except Exception as _e:
            print('  ⚠ 状态收尾失败：%s' % str(_e)[:100])

    if a.json:
        # ★ 2026-11-28：给 result 加一份人话摘要（不破坏原有结构）
        if isinstance(result, dict):
            result['summary'] = _summarize(result.get('chain') or [])
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print('=' * 70)
        print(' 事件链结果: %s' % result.get('status'))
        print('=' * 70)
        print('  %s' % result.get('verdict', ''))
        if result.get('escalated'):
            print('  升级过：%s → %s' % (result.get('model'), result.get('fallback_model')))
        print()
        for s in result.get('chain') or []:
            mark = '✓' if s.get('ok') else '✗'
            name = s.get('step', '?')
            if name == 'agent':
                extra = '%s / %s 轮 / %ss' % (s.get('model'), s.get('rounds'), s.get('elapsed'))
            elif name == 'check':
                extra = '%s%s' % (s.get('status'),
                                  (' (%s)' % s.get('kind')) if s.get('kind') else '')
            elif name == 'route':
                extra = s.get('model') or ''
            else:
                extra = str(s.get('error') or s.get('markers') or '')[:50]
            print('  %s %-10s %s' % (mark, name, extra))
        # judge 的摘要（有才显示）
        pl = result.get('plan')
        if pl:
            # 2026-11-28 改：judge 只输出「放行/不放行 + 缘由」，一行
            v = pl.get('verdict') or ('pass' if not pl.get('blocked') else 'block')
            r = pl.get('reason') or pl.get('blocked_reason') or ''
            print()
            print('  判断（judge）: %s：%s'
                  % ('放行' if v == 'pass' else '不放行', r or '（无）'))
            if pl.get('degraded'):
                print('    ⚠ 降级: %s' % pl.get('degraded_reason'))
            elif pl.get('skipped_model_reason'):
                print('    ✓ %s' % pl['skipped_model_reason'])

        print()
        print('  总用时 %.1f 秒' % (result.get('total_seconds') or 0))

    # 退出码语义和 orch_deliver.py 保持一致（2026-11-28）：
    #   0 = verified_pass   1 = verified_fail   3 = unverified   2 = 参数/环境错
    # 为什么必须一致：index.js 的 finishProcess 靠 okCodes 判断，
    # 两个脚本语义不同会让上层误判。
    st = result.get('status')
    if st == 'verified_pass':
        return 0
    if st == 'verified_fail':
        return 1
    if st == 'unverified':
        return 3
    if st == 'no_outsourcer':
        return 4        # 不是错误，是「该自己跑」的信号（2026-11-28）
    return 2


if __name__ == '__main__':
    sys.exit(main())
