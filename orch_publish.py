# -*- coding: utf-8 -*-
r"""orch_publish.py —— 装完 Git 之后，一条命令把仓库初始化好

它做什么（按顺序，每步都会告诉你结果）：
    ① 检查 git 在不在
    ② 检查有没有敏感文件混进来（本机配置、缓存、日志）
    ③ git init（如果还不是仓库）
    ④ 设置合理的 .gitignore（已有就保留）
    ⑤ git add -A
    ⑥ git commit

它不做什么：
    ✗ 不创建远程仓库（那要你在 GitHub 网页上点）
    ✗ 不 push（需要你的账号认证，我不能替你做）
    ✗ 不碰你的凭据

用法：
    python orch_publish.py                 初始化 + 首次提交
    python orch_publish.py --message "..." 自定义提交信息
    python orch_publish.py --dry-run       只看会做什么，不真做

跑完之后它会告诉你怎么建远程仓库、怎么 push。
"""

import argparse
import io
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))


def run(cmd, cwd=None, check=False):
    """跑一条命令，返回 (ok, stdout+stderr)"""
    try:
        r = subprocess.run(cmd, cwd=cwd or HERE, capture_output=True,
                           timeout=120,
                           shell=isinstance(cmd, str))
        out = ((r.stdout or b'') + (r.stderr or b'')).decode('utf-8', 'replace')
        ok = (r.returncode == 0)
        if check and not ok:
            pass
        return ok, out.strip()
    except FileNotFoundError:
        return False, '找不到命令: %s' % cmd
    except Exception as e:
        return False, str(e)[:200]


def head(t):
    print()
    print('─' * 72)
    print(' ' + t)
    print('─' * 72)


# ============================================================
# ① 检查 git
# ============================================================
def check_git():
    head('① 检查 git')
    ok, out = run(['git', '--version'])
    if not ok:
        print('  ✗ 找不到 git')
        print()
        print('  去这里下载安装：https://git-scm.com/download/win')
        print('  装完**开一个新的 PowerShell**（旧的读不到新的 PATH），再跑这个脚本。')
        return False
    print('  ✓ %s' % out.split('\n')[0])
    return True


# ============================================================
# ② 检查有没有不该提交的东西
# ============================================================
BAD_PATTERNS = [
    ('__pycache__', 'Python 缓存'),
    ('.pyc', 'Python 编译产物'),
    ('orch-config.json', '本机配置（含槽位设置，每台机器不同）'),
    ('orch-panel-token', '面板访问令牌'),
    ('llm-usage.log', '用量日志'),
    ('.bak', '备份文件'),
    ('.orch-work', '临时工作目录'),
    ('.orch-audit', '审计日志'),
]


def check_clean():
    head('② 检查工作区有没有不该提交的文件')
    bad = []
    for root, dirs, files in os.walk(HERE):
        dirs[:] = [d for d in dirs if d not in ('.git', 'node_modules')]
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), HERE)
            for pat, desc in BAD_PATTERNS:
                if pat in rel:
                    bad.append((rel, desc))
                    break
    if bad:
        print('  ⚠ 发现 %d 个（.gitignore 会挡住，但还是列一下）：' % len(bad))
        for rel, desc in bad[:8]:
            print('    %s  (%s)' % (rel, desc))
        if len(bad) > 8:
            print('    …还有 %d 个' % (len(bad) - 8))
        print()
        print('  这些会被 .gitignore 排除，不会进仓库。')
    else:
        print('  ✓ 干净')

 # .gitignore 在不在
    gi = os.path.join(HERE, '.gitignore')
    if os.path.exists(gi):
        print('  ✓ .gitignore 在')
    else:
        print('  ⚠ 没有 .gitignore —— 建议先加一个（不然缓存会进仓库）')
    return True


# ============================================================
# ③ git init
# ============================================================
def do_init():
    head('③ 初始化仓库')
    if os.path.isdir(os.path.join(HERE, '.git')):
        print('  · 已经是 git 仓库了，跳过')
        ok, out = run(['git', 'remote', '-v'])
        if ok and out:
            print('  现有远程：')
            for line in out.split('\n')[:4]:
                print('    ' + line)
        else:
            print('  · 还没有远程仓库')
        return True

    ok, out = run(['git', 'init', '-b', 'main'])
    if not ok:
 # 老版本 git 不支持 -b
        ok2, out2 = run(['git', 'init'])
        if not ok2:
            print('  ✗ 初始化失败: %s' % out2[:200])
            return False
        run(['git', 'checkout', '-b', 'main'])
    print('  ✓ 初始化完成（分支 main）')
    return True


# ============================================================
# ④ 配置 user.name / user.email（没有会提交失败）
# ============================================================
def ensure_identity():
    head('④ 检查 git 身份')
    ok, name = run(['git', 'config', 'user.name'])
    ok2, email = run(['git', 'config', 'user.email'])
    if ok and name and ok2 and email:
        print('  ✓ 已有身份：%s <%s>' % (name, email.split('\n')[0]))
        return True

    print('  ⚠ 还没配 git 身份（提交时会报错）')
    print()
    print('  先跑这两条（换成你自己的名字和邮箱）：')
    print('    git config --global user.name "你的名字"')
    print('    git config --global user.email "你的邮箱"')
    print()
    print('  然后再跑一次这个脚本。')
    return False


# ============================================================
# ⑤ add + commit
# ============================================================
def do_commit(message, dry=False):
    head('⑤ 暂存 + 提交')

    ok, out = run(['git', 'status', '--porcelain'])
    if not ok:
        print('  ✗ git status 失败: %s' % out[:150])
        return False

    lines = [l for l in out.split('\n') if l.strip()]
    if not lines:
        print('  · 没有改动，不用提交')
        return True

    print('  有 %d 个文件变动' % len(lines))
    if dry:
        for l in lines[:10]:
            print('    ' + l[:80])
        print('  （--dry-run：不真做）')
        return True

    ok, out = run(['git', 'add', '-A'])
    if not ok:
        print('  ✗ git add 失败: %s' % out[:200])
        return False
    print('  ✓ 已暂存')

 # 再确认暂存区里没有不该有的
    ok, staged = run(['git', 'diff', '--cached', '--name-only'])
    if ok and staged:
        staged_files = [f for f in staged.split('\n') if f.strip()]
        bad = [f for f in staged_files
               if any(p in f for p, _ in BAD_PATTERNS)]
        if bad:
            print('  ⚠ 暂存区里有 %d 个不该提交的：' % len(bad))
            for f in bad[:5]:
                print('    ' + f)
            print()
            print('  先取消暂存：git reset HEAD <文件>')
            print('  或者补一下 .gitignore')
            return False

    ok, out = run(['git', 'commit', '-m', message])
    if not ok:
        if 'nothing to commit' in out:
            print('  · 没有可提交的内容')
            return True
        print('  ✗ 提交失败:')
        for line in out.split('\n')[:6]:
            if line.strip():
                print('    ' + line[:100])
        return False

 # 取 commit 短哈希
    ok, h = run(['git', 'rev-parse', '--short', 'HEAD'])
    print('  ✓ 提交完成：%s' % (h.split('\n')[0] if ok else '?'))

    ok, stat = run(['git', 'show', '--stat', '--oneline', 'HEAD'])
    if ok:
        for line in stat.split('\n')[:3]:
            print('    ' + line[:90])
    return True


# ============================================================
# ⑥ 告诉下一步
# ============================================================
def show_next():
    head('⑥ 下一步：建远程仓库 + push')

    ok, out = run(['git', 'remote', '-v'])
    has_remote = bool(ok and out.strip())

    if not has_remote:
        print('  先在 GitHub 上建一个空仓库（不要勾 README / .gitignore / license）：')
        print()
        print('    1. 打开 https://github.com/new')
        print('    2. Repository name: dsh-orch')
        print('    3. Public / Private 随你')
        print('    4. **不要**勾 "Add a README file"（不然会冲突）')
        print('    5. 点 Create repository')
        print()
        print('  建完之后，把页面上的地址复制过来，跑这两条：')
        print()
        print('    git remote add origin https://github.com/<你的用户名>/dsh-orch.git')
        print('    git push -u origin main')
        print()
        print('  第一次 push 会弹窗要你登录 GitHub（浏览器授权或 token）。')
        print()
        print('  ⚠️ 如果 push 卡住或超时，是网络问题。可以试：')
        print('    · 开代理后再 push')
        print('    · 或者用 SSH：git remote set-url origin git@github.com:<你>/dsh-orch.git')
    else:
        print('  已经有远程：')
        for line in out.split('\n')[:4]:
            print('    ' + line)
        print()
        print('  推送：git push -u origin main')


def _count_doctor_checks():
    """动态读体检项数 —— 不写死，加一项体检不用改发布脚本。

    ★ 2026-11-28 加：原来这里把项数写死在文案字符串里，
      后来加到 46 / 47 项，文案一直没跟上，
      是 readme_check.py 抓到「orch_publish.py 里那个数字过时」。
    """
    import json as _j
    import os as _o
    p = _o.path.join(_o.path.dirname(_o.path.abspath(__file__)),
                     'orch_doctor.py')
    try:
        r = subprocess.run([sys.executable, p, '--list', '--json'],
                           capture_output=True, timeout=60,
                           env={**_o.environ, 'PYTHONIOENCODING': 'utf-8'})
        out = ((r.stdout or b'') + (r.stderr or b'')).decode(
            'utf-8', 'replace')
        d = _j.loads(out[out.find('{'):out.rfind('}') + 1])
        n = len(d.get('checks') or [])
        if n:
            return n
    except Exception:
        pass
    return 47   # 兜底（宁可写个数字，也不能让发布脚本崩）


def _count_node_tests():
    """数 Node 测试：跑一次 --test 拿 pass 数，不行就用兜底值。

    ★ 这个文件里没有 NODE / ROOT 常量（它只负责 git 操作），
      所以自己找 node、自己算根目录；找不到就用兜底值，
      绝不让「数测试」这件事把发布流程搞崩。
    """
    try:
        import shutil as _sh
        node = _sh.which('node') or 'node'
        root = os.path.dirname(os.path.abspath(__file__))
        r = subprocess.run([node, '--test',
                            os.path.join(root, 'tests', 'contract.test.mjs'),
                            os.path.join(root, 'tests', 'examples.test.mjs')],
                           capture_output=True, timeout=120)
        out = ((r.stdout or b'') + (r.stderr or b'')).decode(
            'utf-8', 'replace')
        import re as _re
        m = _re.search(r'pass (\d+)', out)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 18


def main():
    ap = argparse.ArgumentParser(description='装完 Git 后，一条命令把仓库初始化好')
    ap.add_argument('--message', '-m', default='',
                    help='提交信息（默认自动生成）')
    ap.add_argument('--dry-run', action='store_true',
                    help='只看会做什么，不真做')
    a = ap.parse_args()

    print('=' * 72)
    print(' dsh-orch 发布助手')
    print('=' * 72)
    print('  目录: %s' % HERE)

    if not check_git():
        return 2

    check_clean()

    if not do_init():
        return 1

    if not ensure_identity():
        return 1

    msg = a.message or (
        'dsh-orch 1.0.0：多模型编排（11 个工具 + 视觉 + 一条命令安装）\n\n'
        '- 11 个工具：dispatch / review / check / pipeline / agent / many\n'
        '  / models / gate / route / deliver / vision\n'
        '- 三态验收（pass / fail / unverified），失败不会冒充成功\n'
        '- 视觉：本地 qwen3-vl 优先，无本地则自动降级云端\n'
        '- 槽位可自由定义 / 替换 / 交换（@引用，防循环）\n'
        '- 一条命令安装（orch_setup.py）+ 插件自检（orch_doctor.py）\n'
        '- %d 个 Node 测试 + 端到端 %d 项 + 体检 %d 项'
        % (_count_node_tests(), 10, _count_doctor_checks())
    )

    if not do_commit(msg, dry=a.dry_run):
        return 1

    show_next()

    print()
    print('=' * 72)
    print('  完成。往后再改代码：')
    print('    git add -A && git commit -m "改了什么" && git push')
    print('=' * 72)
    return 0


if __name__ == '__main__':
    sys.exit(main())
