# -*- coding: utf-8 -*-
r"""orch_setup.py —— 一键检测 / 安装 / 自检

为什么要有这个（2026-11-27，Sol 在对比评估里指出）：
    「B 的安装/运行时依赖多，README 给出的安装方式存在平台/宿主耦合」
    实测确实是这样：要手建 junction、要确认 profile 名、要装 PyYAML、
    要确认 llm_chat 在、要确认 python/ 打进包里了。

    用户不需要知道这些。这个脚本替他做完，并说清楚每一步发生了什么。

用法：
    python orch_setup.py            只检查，什么都不改（默认）
    python orch_setup.py --install  真装（会往 profile 的 node_modules 建链接）
    python orch_setup.py --check    只检查（同默认，显式写法）
    python orch_setup.py --uninstall  撤销安装

它会不会乱动东西：
    · 默认 dry-run：只读不写
    · --install 只做一件事：在 profile 的 node_modules 下建一个指向本插件的链接
    · 不碰凭据、不碰配置、不改任何已有文件
    · --uninstall 只删它自己建的那个链接（会先确认指向本插件）
"""

import argparse
import io
import json
import os
import platform
import shutil
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))

# Python 版本要求（单一来源，改这一处就生效）
#   MIN：硬要求，低于这个直接失败
#   SOFT：低于这个但能跑（只是 CI 没验证过），提醒但不拦
MIN_PYTHON = (3, 11)
SOFT_PYTHON = (3, 9)
PKG_NAME = 'dsh-orch'


# ============================================================
# 输出工具
# ============================================================
def ok(msg, detail=''):
    print('  [OK]   %s%s' % (msg, ('  ' + detail) if detail else ''))


def warn(msg, detail='', fix=''):
    print('  [!!]   %s%s' % (msg, ('  ' + detail) if detail else ''))
    if fix:
        print('         → %s' % fix)


def fail(msg, detail='', fix=''):
    print('  [X]    %s%s' % (msg, ('  ' + detail) if detail else ''))
    if fix:
        print('         → %s' % fix)


def head(title):
    print()
    print('─' * 72)
    print(' ' + title)
    print('─' * 72)


# ============================================================
# 检测项
# ============================================================
def check_python():
    """检查 Python 版本（门槛见顶部 MIN_PYTHON / SOFT_PYTHON 常量）。"""
    v = (sys.version_info[0], sys.version_info[1], sys.version_info[2])
    cur2 = (v[0], v[1])
    ver_str = 'Python %d.%d.%d' % v

    if cur2 >= MIN_PYTHON:
        ok(ver_str)
        return True

    if cur2 >= SOFT_PYTHON:
        # 能跑，但没验证过 —— 提醒但不拦
        warn('%s 低于验证过的版本 %d.%d' % (
            ver_str, MIN_PYTHON[0], MIN_PYTHON[1]),
             '语法上应该能用（%d.%d+ 就够），但 CI 只在 %d.%d+ 上验证过'
             % (SOFT_PYTHON[0], SOFT_PYTHON[1], MIN_PYTHON[0], MIN_PYTHON[1]),
             fix='升级到 %d.%d+ 更稳；不升级也可以先跑跑看'
                 % (MIN_PYTHON[0], MIN_PYTHON[1]))
        return True

    fail('%s 太低' % ver_str,
         '需要 %d.%d+' % (MIN_PYTHON[0], MIN_PYTHON[1]),
         fix='装 Python %d.%d 或更新版本'
             % (MIN_PYTHON[0], MIN_PYTHON[1]))
    return False


def check_pyyaml():
    try:
        import yaml  # noqa: F401
        ok('PyYAML 可用')
        return True
    except ImportError:
        warn('PyYAML 没装', '读写模型注册表 / 凭据需要它',
             fix='pip install pyyaml')
        return False


def check_package_files():
    """python/ 目录在不在（打包漏了是最常见的坑）"""
    py_dir = os.path.join(HERE, 'python')
    if not os.path.isdir(py_dir):
        fail('找不到 python/ 目录', '这个包装得不完整',
             fix='重新下载/克隆完整仓库')
        return False
    n = len([f for f in os.listdir(py_dir) if f.endswith('.py')])
    if n < 10:
        fail('python/ 里只有 %d 个脚本' % n, '应该 20+',
             fix='重新下载完整仓库')
        return False
    ok('python/ 目录完整', '%d 个脚本' % n)
    return True


def check_dsh_home():
    """DSH 家目录在哪"""
    dsh = os.environ.get('DSH_HOME') or os.path.join(
        os.path.expanduser('~'), '.dsh')
    if not os.path.isdir(dsh):
        fail('找不到 DSH 目录', dsh,
             fix='先装 DSH，或者设环境变量 DSH_HOME')
        return None
    ok('DSH 目录', dsh)
    return dsh


def check_llm_chat(dsh):
    """DSH 自带的 llm_chat.py（外部依赖，不是本插件的东西）"""
    p = os.path.join(dsh, 'tools', 'llm_chat.py')
    if os.path.exists(p):
        ok('llm_chat.py 在', p)
        return True
    warn('找不到 llm_chat.py', p,
         fix='这是 DSH 自带的，装 DSH 时就有了。'
             '如果没有，说明 DSH 装得不完整，或者你用的是精简版')
    return False


def find_profiles(dsh):
    """有哪些 profile"""
    pdir = os.path.join(dsh, 'profiles')
    if not os.path.isdir(pdir):
        return []
    out = []
    for name in os.listdir(pdir):
        full = os.path.join(pdir, name)
        if os.path.isdir(full) and not name.startswith('.'):
            out.append(name)
    return sorted(out)


def check_installed(dsh, profiles):
    """插件有没有已经挂上"""
    installed = []
    for prof in profiles:
        link = os.path.join(dsh, 'profiles', prof, 'node_modules', PKG_NAME)
        if os.path.exists(link):
            target = ''
            try:
                # Windows junction
                if hasattr(os, 'readlink'):
                    target = os.readlink(link)
            except Exception:
                pass
            if not target:
                # 退而检查它是不是指向本插件
                try:
                    same = os.path.samefile(link, HERE)
                    target = HERE if same else '(未知)'
                except Exception:
                    target = '(未知)'
            # 去掉 Windows 长路径前缀（显示用，不影响功能）
            if target.startswith('\\\\?\\'):
                target = target[4:]
            installed.append((prof, link, target))
    return installed


def check_config(dsh):
    """配置文件在不在、能不能生成"""
    p = os.path.join(dsh, 'orch-config.json')
    if os.path.exists(p):
        try:
            d = json.loads(io.open(p, encoding='utf-8').read())
            n = len(d.get('slots') or {})
            ok('配置文件', '%s（%d 个槽位）' % (p, n))
            return True
        except Exception as e:
            warn('配置文件存在但读不了', str(e)[:60],
                 fix='删掉它让插件重新生成：del "%s"' % p)
            return False
    warn('配置文件还没生成', p,
         fix='第一次调用 orch 工具时会自动生成；也可以现在跑一次：'
             'python -c "import sys;sys.path.insert(0,\'python\');'
             'import orch_config;orch_config.load()"')
    return None


# ============================================================
# 安装
# ============================================================
def do_install(dsh, profiles, target_profile=None):
    """建链接（只做这一件事）"""
    head('安装')

    if not profiles:
        fail('没有可用的 profile', '看 %s/profiles/' % dsh,
             fix='先启动一次 DSH，它会创建 default profile')
        return 1

    # 选 profile
    prof = target_profile or profiles[0]
    if prof not in profiles:
        fail('profile 不存在：%s' % prof, '可用：%s' % ', '.join(profiles))
        return 1
    if len(profiles) > 1 and not target_profile:
        print('  发现 %d 个 profile：%s' % (len(profiles), ', '.join(profiles)))
        print('  默认装到第一个（%s）。想换用 --profile 指定。' % prof)

    nm = os.path.join(dsh, 'profiles', prof, 'node_modules')
    link = os.path.join(nm, PKG_NAME)

    print()
    print('  要做的事：在 %s' % link)
    print('            建一个指向 %s 的链接' % HERE)
    print()

    if os.path.exists(link):
        try:
            same = os.path.samefile(link, HERE)
        except Exception:
            same = False
        if same:
            ok('已经装好了，不用重复装')
            return 0
        fail('那个位置已经有一个 %s，但不是指向本插件' % PKG_NAME,
             fix='先删掉它：rmdir / del "%s"' % link)
        return 1

    # 建父目录
    os.makedirs(nm, exist_ok=True)

    # 建链接
    try:
        if platform.system() == 'Windows':
            r = subprocess.run(['cmd', '/c', 'mklink', '/J', link, HERE],
                               capture_output=True, timeout=30)
            if r.returncode != 0:
                err = (r.stdout or b'').decode('utf-8', 'replace') + \
                      (r.stderr or b'').decode('utf-8', 'replace')
                fail('mklink 失败', err.strip()[:150],
                     fix='可能需要管理员权限，或者用 --manual 看手动手册')
                return 1
        else:
            os.symlink(HERE, link)
        ok('链接建好了')
    except Exception as e:
        fail('建链接失败', str(e)[:150],
             fix='手动建：ln -s "%s" "%s"' % (HERE, link))
        return 1

    print()
    print('  下一步：重启 DSH，然后问它「列出你能用的 orch 工具」')
    print('  应该看到 11 个。')
    return 0


def do_uninstall(dsh, profiles):
    head('卸载')
    removed = 0
    for prof in profiles:
        link = os.path.join(dsh, 'profiles', prof, 'node_modules', PKG_NAME)
        if not os.path.exists(link):
            continue
        try:
            same = os.path.samefile(link, HERE)
        except Exception:
            same = False
        if not same:
            warn('跳过 %s' % link, '它指向别的目录，不确定是你装的',
                 fix='确认后手动删')
            continue
        try:
            if platform.system() == 'Windows':
                os.rmdir(link)      # junction 用 rmdir
            else:
                os.unlink(link)
            ok('删掉 %s' % link)
            removed += 1
        except Exception as e:
            fail('删不掉 %s' % link, str(e)[:120])
            return 1
    if removed == 0:
        print('  没有找到装在本插件上的链接')
    else:
        print()
        print('  已经卸载。重启 DSH 后工具就消失了。')
        print('  配置文件 ~/.dsh/orch-config.json 保留着（没删你的数据）。')
    return 0


# ============================================================
# 主流程
# ============================================================
def main():
    ap = argparse.ArgumentParser(
        description='dsh-orch 一键检测 / 安装',
        epilog='默认只检查不改动。加 --install 才真装。')
    ap.add_argument('--install', action='store_true', help='真的安装')
    ap.add_argument('--check', action='store_true', help='只检查（默认行为）')
    ap.add_argument('--uninstall', action='store_true', help='撤销安装')
    ap.add_argument('--profile', default='', help='装到哪个 profile')
    a = ap.parse_args()

    print('=' * 72)
    print(' dsh-orch 环境检测')
    print('=' * 72)
    print('  插件目录: %s' % HERE)

    problems = []

    head('1. 运行环境')
    if not check_python():
        problems.append('python_version')
    if not check_pyyaml():
        problems.append('pyyaml')
    if not check_package_files():
        problems.append('package_files')

    head('2. DSH')
    dsh = check_dsh_home()
    if not dsh:
        print()
        print('  没法继续 —— 但你可以先看 README 的手动安装说明。')
        return 2

    if not check_llm_chat(dsh):
        problems.append('llm_chat')

    profiles = find_profiles(dsh)
    if profiles:
        ok('发现 %d 个 profile' % len(profiles), ', '.join(profiles))
    else:
        fail('一个 profile 都没有', '看 %s/profiles/' % dsh,
             fix='启动一次 DSH，它会创建 profile')
        problems.append('no_profile')

    head('3. 安装状态')
    inst = check_installed(dsh, profiles)
    if inst:
        for prof, link, target in inst:
            ok('已装到 %s' % prof, '→ %s' % target)
    else:
        warn('还没装', '插件没挂到任何 profile 的 node_modules',
             fix='跑：python "%s" --install' % os.path.join(HERE, 'orch_setup.py'))

    head('4. 配置')
    check_config(dsh)

    # 动作
    if a.uninstall:
        return do_uninstall(dsh, profiles)

    if a.install:
        if open_dir := os.path.join(HERE, 'python'):
            sys.path.insert(0, open_dir)
        return do_install(dsh, profiles, a.profile or None)

    # 只检查：给结论
    head('结论')
    if problems:
        print('  有 %d 个问题需要先解决：' % len(problems))
        for p in problems:
            print('    · %s' % p)
        print()
        print('  解决后重跑本脚本确认。')
        return 1

    if inst:
        ok('一切就绪')
        print()
        print('  下一步：重启 DSH（如果刚装完），然后问它：')
        print('    「列出你能用的 orch 工具」')
        print('  应该看到 11 个：dispatch / review / check / pipeline / agent')
        print('          / many / models / gate / route / deliver / vision')
        return 0

    ok('环境没问题，但还没安装')
    print()
    print('  装它（只会在 profile 的 node_modules 下建一个链接，不动别的）：')
    print('    python "%s" --install' % os.path.join(HERE, 'orch_setup.py'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
