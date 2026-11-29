# -*- coding: utf-8 -*-
"""审阅回路：A 写 → 跑测试（客观裁判）→ B 独立审阅 → 回灌 A → 最多 N 轮

关键设计（按 Opus 的建议）：
  1. B 只看：任务 + A 的产物原文 + 测试输出
     **不给 B 看 A 的思考过程或自我辩护** —— 避免被说服
  2. 裁判是 pytest 的退出码，不是模型互评
  3. 测试全绿就停，不进入下一轮

用法：
  python review_loop.py --task "..." --a provider:model --b provider:strong-model --rounds 3
"""
import sys, io, os, json, subprocess, argparse, time, ast
sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# 能探测的就别写死：解释器和 llm_chat 都从 orch_config 拿
from orch_env import PY, LLM_CHAT

# sys.path / UsageTracker 由 orch_env 统一处理（2026-11-28）
from orch_env import UsageTracker


def resolve_test(a_test, lab):
    """a_test 可能是文件名（test_x.py）也可能是模块名（pkg.test_x）。

    返回 (相对路径用于读文件, 模块名用于跑测试)
    """
    def _to_mod(x):
        x = x[:-3] if x.endswith('.py') else x
        return x.replace(os.sep, '.').replace('/', '.').replace('\\', '.')

    # ① 直接当文件名试
    if os.path.exists(os.path.join(lab, a_test)):
        return a_test, _to_mod(a_test)
    # ② 当模块名：把 . 换成路径分隔符，加 .py
    rel = a_test.replace('.', os.sep) + '.py'
    if os.path.exists(os.path.join(lab, rel)):
        return rel, _to_mod(a_test)
    # ③ 都找不到，按原来的方式（让后面的报错给出准确信息）
    return a_test, (a_test[:-3] if a_test.endswith('.py') else a_test)



def impl_rel_path(impl, lab):
    """把 impl 名解析成相对路径。

    impl 可能是：
      'add'          -> add.py
      'project.utils'-> project/utils.py
      'project/utils'-> project/utils.py
    """
    name = impl
    if name.endswith('.py'):
        name = name[:-3]
    name = name.replace('.', os.sep).replace('/', os.sep).replace('\\', os.sep)
    cand = os.path.join(lab, name + '.py')
    if os.path.exists(cand):
        return name + '.py'
    # 找不到就按原样（让后面对不上时报错）
    return name + '.py'



LLM = os.environ.get('DSH_LLM_CHAT') or LLM_CHAT
# A/B 迭代的工作目录：环境变量 → 当前工作目录下的 .orch-work
_HERE = os.path.dirname(os.path.abspath(__file__))
LAB = os.environ.get('ORCH_LAB') or os.path.join(_HERE, '.orch-work', 'lab')
OUT = os.environ.get('ORCH_OUT') or os.path.join(_HERE, '.orch-work')
# sys.path 已由 orch_env 插入（2026-11-28）
import judge_discrimination as _jd
import check_impl as _ci


def call_model(provider, model, prompt, system=None, max_tokens=2500, tag=''):
    args = [PY, LLM_CHAT, '--provider', provider, '--model', model,
            '--max-tokens', str(max_tokens), '--json',
            '--role', 'gatekeeper']
    if system:
        args += ['--system', system]
    mf = os.path.join(OUT, '_p_%s.json' % (tag or 'tmp'))
    io.open(mf, 'w', encoding='utf-8').write(
        json.dumps([{'role': 'user', 'content': prompt}], ensure_ascii=False))
    args += ['--messages-file', mf]
    env = os.environ.copy()
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        env.pop(k, None)
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env=env, timeout=300)
    out = (p.stdout or b'').decode('utf-8', errors='replace').strip()
    err = (p.stderr or b'').decode('utf-8', errors='replace').strip()
    if not out and err:
        return '(调用失败: %s)' % err[:200]
    return out


def extract_code(text):
    """从模型输出里抓出代码。

    设计（按 Astra 的意见：'剥围栏'和'别输出围栏'二选一，选了前者）：
      · 只在**行首**判断是不是围栏（行内反引号不算，避免误判）
      · 有围栏 → 提取围栏内的内容
      · **没有围栏 → 返回原文**（去掉首尾空白），不能返回空
        —— 模型经常无视"别输出围栏"的指令，这是它训练出来的习惯，
           靠 prompt 改不掉，只能在这边兜住
    """
    lines = text.split('\n')
    blocks, cur, inb = [], [], False
    for line in lines:
        # 只有"行首"（去掉缩进后）以三个反引号开头才算围栏
        if line.lstrip().startswith('```'):
            if inb:
                blocks.append('\n'.join(cur))
                cur, inb = [], False
            else:
                inb = True
            continue
        if inb:
            cur.append(line)
    if cur:
        blocks.append('\n'.join(cur))
    out = '\n\n'.join(b for b in blocks if b.strip())
    if out.strip():
        return out
    # 没有围栏（或者围栏里没内容）→ 当原文就是代码
    return text.strip()



def judge_preflight(test_module, cwd, impl_module='add'):
    """跑测试前验"裁判自己"是否可用。

    **不 import 被测模块** —— 那会把"还没实现代码"误判成"裁判坏了"。
    只做两件事：
      1. 测试文件能解析（语法正确）
      2. 测试文件里有真实断言（不是空测试）

    导入失败留给执行阶段判断：那时如果还是导入失败，
    它会被当成"代码有问题"（测试失败），而不是"裁判坏了"。
    """
    # test_module 可能是 'test_x' 也可能是 'test_x.py'，两种都认
    name = test_module if test_module.endswith('.py') else test_module + '.py'
    path = os.path.join(cwd, name.replace('.', os.sep) if os.sep not in name else name)
    if not os.path.exists(path):
        # 再试一次：把 .py 里的点当路径分隔符
        alt = os.path.join(cwd, name.replace('.py', '').replace('.', os.sep) + '.py')
        if os.path.exists(alt):
            path = alt
        else:
            return False, '测试文件不存在: %s（也试过 %s）' % (path, alt)
    try:
        src = io.open(path, encoding='utf-8').read()
    except Exception as e:
        return False, '读不了测试文件: %s' % e
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return False, '测试文件语法错误: line %s: %s' % (e.lineno, e.msg)

    # 数断言
    n = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            n += 1
        if isinstance(node, ast.Call):
            fn = node.func
            nm = getattr(fn, 'attr', None) or getattr(fn, 'id', None) or ''
            if nm.startswith('assert') or nm in ('fail', 'raises'):
                n += 1
    if n == 0:
        return False, '测试文件里 0 个断言（不算有效裁判）'

    # 测试必须真的 import 了被测模块，否则它测的可能是别的东西
    imported_impl = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            # 支持相对导入与全路径（比较规则：先比全等，再比最后一段）
            _mod = node.module.lstrip('.')
            _impl = impl_module.lstrip('.')
            if _mod == _impl or _mod.split('.')[-1] == _impl.split('.')[-1]:
                imported_impl = True
        if isinstance(node, ast.Import):
            for al in node.names:
                if al.name == impl_module:
                    imported_impl = True
    if not imported_impl:
        return False, ('测试文件没有 import 被测模块 %s（测的可能不是它）'
                       % impl_module)

    return True, 'OK %d 处断言' % n


def run_tests(test_name="test_add.py"):
    # unittest 要点分隔模块名，这里做保险转换
    """跑 unittest，返回 (通过?, 输出)"""
    env = os.environ.copy()
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        env.pop(k, None)
    mod = test_name[:-3] if test_name.endswith('.py') else test_name
    mod = mod.replace(os.sep, '.').replace('/', '.').replace('\\', '.')
    p = subprocess.run([PY, '-m', 'unittest', mod, '-v'],
                       cwd=LAB, capture_output=True, env=env, timeout=120)
    out = ((p.stdout or b'') + (p.stderr or b'')).decode('utf-8', errors='replace')
    return p.returncode == 0, out.strip()


class Stream:
    def __init__(self, tag):
        os.makedirs(OUT, exist_ok=True)
        self.path = os.path.join(OUT, '%s.events.jsonl' % tag)
        io.open(self.path, 'w', encoding='utf-8').close()
        self.n = 0

    def emit(self, kind, agent='', **payload):
        ev = {'at': time.strftime('%H:%M:%S'), 'agent': agent, 'type': kind, **payload}
        with io.open(self.path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(ev, ensure_ascii=False) + '\n')
        self.n += 1


A_SYSTEM = ('你是一个写代码的 agent。只输出完整的 Python 文件内容，'
            '用 ```python 包起来。不要解释，不要客套。'
            '如果需要多个文件，每个文件前用 ```python 加路径注释（# FILE: 文件名）。')



def _dump_usage(tracker):
    """打印本次运行的 token 与花费"""
    if not tracker:
        return
    try:
        print('=== 花费 ===')
        print('  ' + tracker.text())
        d = tracker.detail()
        if d:
            print(d)
        print()
    except Exception:
        pass



_USAGE_ATEXIT = True


def _install_usage_exit():
    """进程退出时统一报告花费（覆盖所有 return 路径，包括异常）"""
    if not UsageTracker:
        return

    def _on_exit():
        try:
            t = _TRACKER[0]
            if t is None:
                return
            print()
            _dump_usage(t)
        except Exception:
            pass

    import atexit
    atexit.register(_on_exit)


_TRACKER = [None]


def _format_self_feedback(tout, impl_ok, impl_msg):
    """自我迭代的反馈：**只给事实，不给建议**。

    ★ 为什么「不给建议」：
      给了建议就等于替它想了。自我迭代的全部意义是
      「它自己看输出、自己判断」—— 如果我在格式里写「你应该改 X」，
      那和叫 B 评审是一回事，只是换了个措辞。

    返回的文本只包含：
      · 测试的原始输出（stdout + stderr）
      · 或者「你的代码跑不起来」这个事实 + 错误信息
      · 一句「自己判断」，**不提示往哪儿看**
    """
    if not impl_ok:
        return (
            '你的代码**跑不起来**（不是测试失败，是连 import / 执行都不行）：\n'
            '```\n%s\n```\n\n'
            '请自己判断问题在哪。'
            % (impl_msg or '（没有错误信息）')[:3000]
        )
    return (
        '这是你的代码跑测试的完整输出：\n'
        '```\n%s\n```\n\n'
        '请自己判断问题在哪、怎么改。'
        '不要问「是不是该改 X」—— 你自己决定。'
        % (tout or '（测试没有输出）')[:3000]
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--task', default=None)
    ap.add_argument('--task-file', default=None, help='从文件读任务描述（避免命令行编码问题）')
    ap.add_argument('--a', default='provider:model')
    ap.add_argument('--b', default='provider:strong-model')
    ap.add_argument('--rounds', type=int, default=3)
    ap.add_argument('--self', dest='self_mode', action='store_true',
                    help='自我迭代模式（默认关闭）：不叫 B 评审员，'
                         '把**测试输出原文**交给 A 自己判断怎么改。'
                         '⚠ 测试输出写得不清楚时它会改错地方；'
                         '没有第二个视角，错了会一直错。'
                         '**只在需要时开**（省一次模型调用，但可能多跑几轮）。')
    ap.add_argument('--tag', default=None)
    ap.add_argument('--test', default='test_add.py', help='裁判用的测试文件（在 lab 目录下）')
    ap.add_argument('--impl', default='add', help='被测模块名（决定写哪个 .py 文件）')
    a = ap.parse_args()

    # --task-file 优先于 --task（避免命令行编码问题）
    if a.task_file:
        if not os.path.exists(a.task_file):
            print('ERR task-file 不存在: %s' % a.task_file)
            return 2
        a.task = io.open(a.task_file, encoding='utf-8').read()
    if not a.task or not a.task.strip():
        print('ERR 必须给 --task 或 --task-file（当前 task 是空的）')
        return 2
    if a.task.strip() == 'None':
        print('ERR 任务内容是字符串 None（大概是没读到 task-file）')
        return 2

    _TRACKER[0] = UsageTracker() if UsageTracker else None
    _install_usage_exit()

    tag = a.tag or ('review-' + time.strftime('%H%M%S'))
    st = Stream(tag)
    ap_, _, am = a.a.partition(':')
    bp_, _, bm = a.b.partition(':')

    _test_rel, _test_mod = resolve_test(a.test, LAB)
    test_src = io.open(os.path.join(LAB, _test_rel), encoding='utf-8').read()
    st.emit('task', task=a.task, agent_a=a.a, agent_b=a.b, rounds=a.rounds)
    st.emit('llm_response', agent='(测试文件)',
            text='A 看不到这份测试（它只看到任务描述）。测试全文仅供裁判与人查看：\n```python\n' + test_src + '\n```')

    feedback = ''

    # ===== 裁判自检（四家一致的第一优先级）=====
    # 跑测试之前先确认'裁判本身可用'：测试能导入、能收集到用例。
    # 坏了就立刻判 INVALID_JUDGE 退出，**不进入重试循环**。
    _mod = _test_mod
    _pf_ok, _pf_msg = judge_preflight(_test_rel, LAB, a.impl)
    st.emit('preflight', agent='judge', ok=_pf_ok, output=_pf_msg[:2000])
    if not _pf_ok:
        st.emit('terminal', agent='judge', state='INVALID_JUDGE',
                reason='裁判不可用，已中止（不重试）', output=_pf_msg[:1500])
        print('× 裁判不可用（INVALID_JUDGE），已中止，没有进入任何重试轮次')
        print('  ' + _pf_msg[:300].replace(chr(10), ' '))
        print()
        print('=== 事件流 ===')
        print('  %s（%d 条）' % (st.path, st.n))
        return 2
    print('✓ 裁判自检通过：%s' % _pf_msg)

    # ===== 裁判判别力（四家说最要命的一条）=====
    # 把被测模块换成空实现再跑一遍：如果还绿，说明断言无法区分对错 → 裁判不可信。
    _impl_names = _jd._imported_names(os.path.join(LAB, _test_rel), a.impl)
    _impl_mod = a.impl
    _dc_ok, _dc_msg = _jd.check_discrimination(_test_mod, LAB, _impl_mod)
    st.emit('discrimination', agent='judge', ok=_dc_ok, output=_dc_msg[:2000])
    if not _dc_ok:
        st.emit('terminal', agent='judge', state='INVALID_JUDGE',
                reason='裁判没有判别力（空实现下仍通过），已中止',
                output=_dc_msg[:1500])
        print('× 裁判不可信：%s' % _dc_msg[:200].replace(chr(10), ' '))
        print('  → 空实现下测试仍然通过，说明断言无法区分对错')
        print()
        print('=== 事件流 ===')
        print('  %s（%d 条）' % (st.path, st.n))
        return 3
    print('✓ 裁判有判别力：%s' % _dc_msg[:120])

    for rnd in range(1, a.rounds + 1):
        # --- A 写 ---
        prompt = '任务：%s\n' % a.task
        if feedback:
            # 把上一版代码也给 A —— 否则它每轮从零重写，可能改坏已经对的部分
            prev = ''
            _prev_path = os.path.join(LAB, impl_rel_path(a.impl, LAB))
            if os.path.exists(_prev_path):
                try:
                    prev = io.open(_prev_path, encoding='utf-8').read()
                except Exception:
                    prev = ''
            if prev:
                prompt += ('\n你上一轮写的代码（就在下面）。**请在它的基础上修改**，'
                           '不要从零重写——已经对的部分别改坏：\n'
                           '```python\n%s\n```\n' % prev[:6000])
            prompt += ('\n评审员指出这些具体缺陷（请逐条修正）：\n%s\n' % feedback)
        prompt += '\n请给出完整可运行的 %s.py（第一行就开始，不要寒暄）。' % a.impl

        a_out = call_model(ap_, am, prompt, system=A_SYSTEM,
                           tag='%s_a%d' % (tag, rnd))
        st.emit('llm_response', agent='A: ' + am, step=rnd, text=a_out[:4000])
        code = extract_code(a_out) or a_out
        # 去掉可能的 # FILE: 行
        code = '\n'.join(l for l in code.split('\n')
                         if not l.strip().startswith('# FILE:'))
        _impl_rel = impl_rel_path(a.impl, LAB)
        io.open(os.path.join(LAB, _impl_rel), 'w', encoding='utf-8').write(code)
        st.emit('revision', agent='A: ' + am, step=rnd,
                text='写入 %s（%d 字符）' % (_impl_rel, len(code)))

        # --- 被测代码可用性（Opus 指出的洞：语法错/import 失败要和测试失败分开）---
        _impl_ok, _impl_msg = _ci.check_impl_usable(a.impl, LAB)
        st.emit('impl_check', agent='judge', step=rnd, ok=_impl_ok,
                output=_impl_msg[:1500])
        if not _impl_ok:
            # 代码本身跑不起来 → 不进测试，直接把「代码 + 错误」交给 B
            st.emit('test_result', agent='pytest', step=rnd, passed=False,
                    output=('[被测代码不可用，跳过测试执行] %s' % _impl_msg))
            tout = '[被测代码不可用] %s\n\n代码内容：\n```python\n%s\n```' % (
                _impl_msg, code[:3000])
            ok = False
        else:
            # --- 客观裁判 ---
            ok, tout = run_tests(_test_mod)
        if _impl_ok:
            st.emit('test_result', agent='pytest', step=rnd, passed=ok, output=tout[:3000])
        if ok:
            st.emit('terminal', agent='pytest', step=rnd, state='complete',
                    text='测试全绿，第 %d 轮通过，停止审阅' % rnd)
            print('✓ 第 %d 轮测试通过' % rnd)
            break

        # --- 反馈：两种模式 ---
        #
        # ★ 2026-11-28 加 --self（的需求）：
        #
        #   原来只有一种：叫 B（另一个模型）审视一遍，把它的**主观意见**给 A。
        #   现在多一种：**不叫 B，直接把测试输出原文给 A**，让它自己判断。
        #
        #   区别在这：
        #     B 给的是「[high] L3 → 少了边界检查 → 应该 if not x: return」
        #       ↑ 那是**另一个模型的判断**，可能对也可能偏
        #     --self 给的是「FAILED test_empty_input: IndexError: list index out of range」
        #       ↑ 那是**机器判定的事实**，没什么可争的
        #
        #   的原话：「把门卫那一栏控制的话，他是不是就变成自我迭代了？
        #                 就是单纯返白返回。」
        #   → 对，就是只返回结果，不给判断。
        #
        #   ⚠ 默认关闭。理由（写进 --self 的 help 里了）：
        #     测试输出写得不清楚时它会改错地方；没有第二视角，错了会一直错。
        if a.self_mode:
            feedback = _format_self_feedback(tout, _impl_ok,
                                             _impl_msg if not _impl_ok else '')
            st.emit('self_feedback', agent='A(self): ' + am, step=rnd,
                    text=feedback[:2500])
            print('第 %d 轮：测试失败，已把测试输出交给 A 自己判断'
                  '（--self 模式，没叫评审员）' % rnd)
        else:
            # --- B 独立审阅（只看任务 + 产物 + 测试输出） ---
            b_prompt = (
                '你是严苛的评审员。下面有一个任务、一份实现和它跑测试的输出。\n\n'
                '任务：%s\n\n实现（%s.py）：\n```python\n%s\n```\n\n'
                '测试输出：\n```\n%s\n```\n\n'
                '请只列出**具体的、可执行的**缺陷，每条一行，格式：\n'
                '- [严重度 high/med/low] 位置 → 问题 → 期望是什么\n'
                '不要评价作者，不要猜测动机，不要给鼓励。最多 6 条。'
                % (a.task, a.impl, code, tout[:2500])
            )
            b_out = call_model(bp_, bm, b_prompt, tag='%s_b%d' % (tag, rnd),
                               max_tokens=1500)
            st.emit('review', agent='B: ' + bm, step=rnd, text=b_out[:3000])
            feedback = b_out
            print('第 %d 轮：测试失败，已取得评审意见' % rnd)
    else:
        # 轮次跑满仍没过测试 → unresolved（目标里定名的就是它）
        # 语义：给了 N 轮机会，测试始终没过，状态"没了结"，不是"跑崩了"
        st.emit('terminal', agent='loop', state='unresolved',
                text='跑满 %d 轮审阅仍未通过测试' % a.rounds)

    print()
    print('=== 事件流 ===')
    print('  %s（%d 条）' % (st.path, st.n))
    return 0


if __name__ == '__main__':
    sys.exit(main())
