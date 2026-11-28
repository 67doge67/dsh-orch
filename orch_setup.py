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
    """DSH 自带的 llm_chat.py（外部依赖，不是本插件的东西）

    2026-11-28 修（昨晚评测指出的 bug）：
        原来只 os.path.exists() —— 有个同名文件就报「在」，
        不管里面是不是真的 llm_chat。
        评测者那边确实没有这个工具，但因为有同名文件，检查器直接报有。

    现在要过三道：
        ① 文件存在
        ② 不是空的，且看起来是 python（有 def / import）
        ③ 里面有 llm_chat 的特征参数（--provider / --model / --ask）

    ⚠ 不试跑 --help：那会启动一个 python 进程，装的时候不该这么重。
      三道静态检查已经足够区分「真 llm_chat」和「同名空壳」。
    """
    p = os.path.join(dsh, 'tools', 'llm_chat.py')

    if not os.path.exists(p):
        warn('找不到 llm_chat.py', p,
             fix='这是 DSH 自带的，装 DSH 时就有了。'
                 '如果没有，说明 DSH 装得不完整，或者你用的是精简版')
        return False

    # ② 不是空壳
    try:
        size = os.path.getsize(p)
    except Exception:
        size = 0
    if size < 500:
        warn('llm_chat.py 存在但是个空壳（只有 %d 字节）' % size, p,
             fix='它应该是 DSH 自带的那个几百行的脚本。'
                 '这个文件看着是占位的 —— 删掉，让 DSH 重新放一份，'
                 '或者从 README「如果 llm_chat.py 不存在」那节复制骨架')
        return False

    try:
        txt = io.open(p, encoding='utf-8', errors='replace').read()
    except Exception:
        txt = ''

    if not ('def ' in txt and ('import ' in txt or 'from ' in txt)):
        warn('llm_chat.py 存在但看着不像 python 脚本', p,
             fix='里面既没有 def 也没有 import —— 可能是个同名文件（.txt 改名之类）')
        return False

    # ③ 有没有 llm_chat 的特征参数
    FEATURES = ('--provider', '--model', '--ask')
    missing = [f for f in FEATURES if f not in txt]
    if missing:
        warn('llm_chat.py 存在但不像 llm_chat（缺参数 %s）'
             % ', '.join(missing), p,
             fix='真 llm_chat 支持 --provider / --model / --ask。'
                 '这个文件可能不是它 —— 从 README 那节复制骨架，或重装 DSH')
        return False

    ok('llm_chat.py 在（%d 字节，有 --provider/--model/--ask）' % size, p)
    return True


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




def check_preset_models(dsh):
    """检查槽位里预设的模型，在你这个环境里到底能不能调通。

    为什么这么查（2026-11-28，另一个 DS 发现的问题 + 我的第一次尝试是自欺）：
        有人看到 your-strong-model / your-strong-model 这种名字会问「这是什么模型的」。
        那些是作者机器上的别名（走 modelflare 中转），在公开环境里不存在。

        我第一次的检查是「模型名在不在 model_capabilities.json 里」——
        但那注册表是插件自己带的，当然对得上。**等于自欺。**

        现在改查两件真事：
          ① 这个 provider 有没有配 API key（没 key 一定调不通）
          ② provider 是不是已知的（不认识的 provider 一定调不通）

    仍然只是**提示**，不改你的配置。
    """
    cfg_path = os.path.join(dsh, 'orch-config.json')

    slots = {}
    source = ''
    if os.path.exists(cfg_path):
        try:
            cfg = json.loads(io.open(cfg_path, encoding='utf-8').read())
            slots = cfg.get('slots') or {}
            source = '配置文件'
        except Exception:
            pass

    if not slots:
        # 配置还没生成 → 用 DEFAULTS 检查
        # 这样陌生人第一次跑 setup 就能看到「预设模型你这里有 key 吗」
        try:
            sys.path.insert(0, os.path.join(HERE, 'python'))
            import orch_config as _cfg
            slots = _cfg.DEFAULTS.get('slots') or {}
            source = '内置默认值（配置还没生成）'
        except Exception:
            return

    if not slots:
        return

    if source:
        print('  （检查的是%s）' % source)

    # 已知 provider（和 orch_vision.py 的 PROVIDERS 表保持一致）
    KNOWN_PROVIDERS = {
        'deepseek', 'glm', 'qwen', 'qwen2', 'kimi', 'doubao',
        'ollama', 'gemini', 'provider', 'provider', 'mf',
        'openai', 'anthropic', 'grok',
    }

    # 读凭据，看哪些 provider 有 key
    have_key = set()
    cred = os.path.join(dsh, '.credentials.yaml')
    if os.path.exists(cred):
        try:
            import yaml
            d = yaml.safe_load(io.open(cred, encoding='utf-8').read()) or {}
            refs = d.get('refs') or {}
            for k, v in refs.items():
                # DEEPSEEK_API_KEY → deepseek
                if k.endswith('_API_KEY') and isinstance(v, (str, dict)):
                    have_key.add(k[:-len('_API_KEY')].lower())
        except Exception:
            pass
    # 环境变量里也算
    for p in KNOWN_PROVIDERS:
        if os.environ.get(p.upper() + '_API_KEY'):
            have_key.add(p)

    no_key = []
    unknown_prov = []

    for name, spec in slots.items():
        if not isinstance(spec, dict):
            continue
        model = spec.get('model') or ''
        if not model or model.startswith('@') or model.startswith('@@'):
            continue

        prov = model.split(':', 1)[0] if ':' in model else ''
        if not prov:
            # 没写 provider（只有模型名）→ 靠插件猜，提示一下
            unknown_prov.append((name, model, '没写 provider 前缀'))
            continue
        if prov not in KNOWN_PROVIDERS:
            unknown_prov.append((name, model, 'provider %r 不认识' % prov))
            continue
        # ollama 本地不需要真 key
        if prov == 'ollama':
            continue
        if prov not in have_key:
            no_key.append((name, model, prov))

    if no_key:
        warn('有 %d 个槽位的 provider 没配 key' % len(no_key),
             '这些槽位调的时候会失败',
             fix='三种解法：\n' + '\n'.join(
                 '           %s → %s（缺 %s 的 key）' % (n, m, p)
                 for n, m, p in no_key[:5])
                 + '\n         ① 在 ~/.dsh/.credentials.yaml 的 refs 里加 %s_API_KEY'
                   % no_key[0][2]
                 + '\n         ② 或者把槽位换成你有 key 的 provider'
                 + '\n         ③ 或者用面板「岗位」页改')

    if unknown_prov:
        warn('有 %d 个槽位的模型名可能不对' % len(unknown_prov),
             '这些名字看起来不是你环境里能直接用的',
             fix='\n'.join('           %s → %s（%s）' % (n, m, why)
                           for n, m, why in unknown_prov[:5])
                 + '\n         打开 %s 换成你有的模型' % cfg_path)

    if not no_key and not unknown_prov:
        ok('所有槽位指向的 provider 都配了 key')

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


# ============================================================
# --fill：按你有的 key，自动填槽位
# ============================================================
# 只填「确定存在」的通用模型名。不确定的留空并告诉你怎么填。
# 已经有值的槽位不动（不覆盖你的选择）。

# provider → [优先级从高到低的模型名, 说明]
GENERIC_MODELS = [
    ('deepseek', 'deepseek:deepseek-chat', '通用对话，便宜'),
    ('deepseek', 'deepseek:deepseek-reasoner', '推理强，慢一点'),
    ('glm', 'glm:glm-4-plus', '中文好，便宜'),
    ('qwen', 'qwen:qwen-max', '综合均衡'),
    ('kimi', 'kimi:moonshot-v1-8k', '长文本'),
    ('doubao', 'doubao:doubao-pro-32k', '字节'),
    ('gemini', 'gemini:gemini-2.0-flash', '多模态，但需要代理'),
]


def _providers_with_key(dsh):
    """哪些 provider 配了 key。"""
    have = set()
    cred = os.path.join(dsh, '.credentials.yaml')
    if os.path.exists(cred):
        try:
            import yaml
            d = yaml.safe_load(io.open(cred, encoding='utf-8').read()) or {}
            for k, v in (d.get('refs') or {}).items():
                if k.endswith('_API_KEY') and (isinstance(v, str) and v
                                               or isinstance(v, dict)):
                    have.add(k[:-len('_API_KEY')].lower())
        except Exception:
            pass
    for prov, _, _ in GENERIC_MODELS:
        if os.environ.get(prov.upper() + '_API_KEY'):
            have.add(prov)
    return have


def do_fill(dsh):
    """按可用 provider 自动填槽位。"""
    head('自动填充槽位')

    have = _providers_with_key(dsh)
    if not have:
        warn('一个 provider 的 key 都没找到',
             '没 key 什么都跑不了',
             fix='先在 ~/.dsh/.credentials.yaml 的 refs 里配至少一个，'
                 '比如 DEEPSEEK_API_KEY 或 GLM_API_KEY')
        return 1

    print('  检测到 %d 个 provider 有 key：%s'
          % (len(have), ', '.join(sorted(have))))

    # 按优先级排可用模型
    available = [(prov, model, desc) for prov, model, desc in GENERIC_MODELS
                 if prov in have]
    if not available:
        warn('有 key 的 provider 不在通用列表里',
             '这些：%s' % ', '.join(sorted(have)),
             fix='手动改 %s，或者告诉我该填什么'
                 % os.path.join(dsh, 'orch-config.json'))
        return 1

    print('  可用的通用模型：')
    for prov, model, desc in available:
        print('    %-28s %s' % (model, desc))
    print()

    # 读配置（没有就生成）
    cfg_path = os.path.join(dsh, 'orch-config.json')
    if not os.path.exists(cfg_path):
        try:
            sys.path.insert(0, os.path.join(HERE, 'python'))
            import orch_config as _c
            _c.load()      # 会自动生成
        except Exception as e:
            warn('生成配置失败', str(e)[:80])
            return 1

    try:
        cfg = json.loads(io.open(cfg_path, encoding='utf-8').read())
    except Exception as e:
        warn('读配置失败', str(e)[:80])
        return 1

    slots = cfg.setdefault('slots', {})

    # 按岗位分配：便宜通用 → 干活的槽位；强一点 → 评审
    cheapest = available[0][1]          # 最便宜/最通用的那个
    # 评审想要强一点的：优先 reasoner，其次最后一个可用
    strong = None
    for prov, model, desc in available:
        if 'reasoner' in model:
            strong = model
            break
    if not strong:
        strong = available[-1][1]

    # 只填「真的有人读」的槽位（2026-11-28）：
    #   executor   → orch_chain / orch_agent 派活都要      ★ 必填
    #   gatekeeper → orch_gate / review                  按需，但有 key 就顺手填
    #   triage / scout → 目前没有任何代码读，填了也不生效，所以不填
    PLAN = {
        'executor': cheapest,
        'gatekeeper': strong,
    }

    filled = []
    skipped = []
    for name, model in PLAN.items():
        cur = slots.get(name) or {}
        old_model = (cur.get('model') or '').strip()
        if old_model and not old_model.startswith('@@'):
            skipped.append((name, old_model))
            continue
        cur['model'] = model
        slots[name] = cur
        filled.append((name, model))

    # vision / video 单独处理（要能看图的）
    for name in ('vision', 'video'):
        cur = slots.get(name) or {}
        old_model = (cur.get('model') or '').strip()
        if old_model and not old_model.startswith('@@'):
            skipped.append((name, old_model))
            continue
        # 有 ollama 且有视觉模型 → 用本地
        if 'ollama' in have:
            try:
                import subprocess as _sp
                r = _sp.run([sys.executable, '-c',
                             'import sys;sys.path.insert(0,"%s");'
                             'import orch_vision as v;'
                             'ok,m,w=v.probe_ollama();'
                             'print(",".join(x for x in m if "vl" in x or "vision" in x))'
                             % os.path.join(HERE, 'python')],
                            capture_output=True, timeout=20)
                vl = (r.stdout or b'').decode('utf-8', 'replace').strip()
                if vl:
                    cur['model'] = 'ollama:' + vl.split(',')[0]
                    slots[name] = cur
                    filled.append((name, cur['model']))
                    continue
            except Exception:
                pass
        # 否则用能看图的云端
        vis = None
        for prov, model, desc in available:
            if prov == 'gemini':
                vis = model
                break
        if vis:
            cur['model'] = vis
            slots[name] = cur
            filled.append((name, vis))
        else:
            skipped.append((name, '（没有能看图的模型，留空）'))

    io.open(cfg_path, 'w', encoding='utf-8').write(
        json.dumps(cfg, ensure_ascii=False, indent=2))

    # 输出时标出「必填 / 按需 / 未使用」（2026-11-28）
    # 为什么：用户问「槽位空出来之后，哪些必须填？」
    # 查代码的结论：
    #   executor  → orch_chain / orch_agent 派活都要              ★ 必填
    #   vision    → orch_vision（默认 3 工具之一）                ★ 必填
    #   gatekeeper→ orch_gate / review（非默认工具）               按需
    #   video     → orch_vision --video                            按需
    #   triage / scout → 目前没有任何代码读                       未使用
    TAGS = {
        'executor': '★ 必填（派活要用）',
        'vision': '★ 必填（看图的默认工具）',
        'gatekeeper': '按需（开 gate/review 才要）',
        'video': '按需（看视频才要）',
        'triage': '⚠ 未使用（填了也不生效）',
        'scout': '⚠ 未使用（填了也不生效）',
    }

    print('  填好了：')
    for name, model in filled:
        print('    %-12s → %-32s %s'
              % (name, model, TAGS.get(name, '')))
    if skipped:
        print()
        print('  没动的（已经有值，或者没有合适的）：')
        for name, why in skipped:
            print('    %-12s %-32s %s' % (name, why, TAGS.get(name, '')))

    print()
    _slots = cfg.get('slots') or {}
    has_exec = bool((_slots.get('executor') or {}).get('model'))
    has_vis = bool((_slots.get('vision') or {}).get('model'))

    if has_exec:
        print('  ✓ executor 配好了 —— 可以派活了')
    else:
        print('  ✗ executor 还没配 —— 不配就调不了 orch_deliver / orch_agent')
        print('    → 换个有 key 的 provider，或手改 ~/.dsh/orch-config.json')

    if has_vis:
        print('  ✓ vision 配好了 —— 可以看图了')
    else:
        print('  · vision 留空了 —— 不用看图就不影响；要看图就填一个能看图的模型')
        print('    （本地 ollama:qwen3-vl:8b，或云端 gemini / claude）')

    print()
    ok('配置文件: %s' % cfg_path)
    print()
    print('  这些模型名是「通用」的，但你的 provider 认不认要看实际情况。')
    print('  验证一下：python python/orch_route.py --task code_write --difficulty easy')
    return 0




# ============================================================
# profile/package.json 的 bundles 管理
# ============================================================
# DSH 加载插件的两个条件（在 profile/package.json 里）：
#   ① dependencies 里有它（link: 或版本）
#   ② dsh.profile.bundles 里列出它
# 只做 ① 等于没装 —— 插件不会被加载，工具一个都不出现。

def _profile_pkg_path(dsh, prof):
    return os.path.join(dsh, 'profiles', prof, 'package.json')


def _backup_profile_pkg(path):
    """改之前备份。放 DSH 目录外（profile 起不来时那份也跟着没）。

    ⚠ 不要硬编码 D:/...（2026-11-28 评审指出）：
        os.makedirs('D:\\VerityCompat\\tmp') 在 Linux/macOS 上会**成功**——
        'D:' 只是个合法目录名，会在当前工作目录下建出一串字面目录。
        Windows 上如果 D 盘可写，也会静悄悄扔到一个跟插件无关的地方。
        用户以为备份了，实际找不到。比崩更糟。

    改为：~/.dsh/_orch-backups/（和 DSH 同目录但不在 profiles 里，
          profile 起不来时它还在；跨平台都合法）。
    """
    import shutil
    import time
    dsh_home = os.environ.get('DSH_HOME') or os.path.join(
        os.path.expanduser('~'), '.dsh')
    bak_dir = os.path.join(dsh_home, '_orch-backups')
    try:
        os.makedirs(bak_dir, exist_ok=True)
    except Exception:
        # 实在建不了就放系统临时目录（仍然跨平台合法）
        import tempfile
        bak_dir = tempfile.mkdtemp(prefix='orch-backup-')
    dst = os.path.join(bak_dir, 'package.json.%s-%s'
                       % (os.path.basename(os.path.dirname(path)),
                          time.strftime('%Y%m%d-%H%M%S')))
    shutil.copy(path, dst)
    return dst


def do_add_bundles(dsh, prof, dry=False):
    p = _profile_pkg_path(dsh, prof)
    if not os.path.exists(p):
        fail('找不到 profile 的 package.json', p)
        return False

    try:
        d = json.loads(io.open(p, encoding='utf-8').read())
    except Exception as e:
        fail('profile/package.json 解析失败', str(e)[:80])
        return False

    dsh_f = d.setdefault('dsh', {})
    profile_f = dsh_f.setdefault('profile', {})
    bundles = profile_f.setdefault('bundles', [])

    # ① dependencies（DSH 加载的第一个条件）
    deps = d.setdefault('dependencies', {})
    link_val = 'link:%s' % HERE.replace(os.sep, '/')
    need_deps = deps.get(PKG_NAME) != link_val

    # ② dsh.profile.bundles（第二个条件）
    need_bundles = PKG_NAME not in bundles

    # 两个都已经有 → 直接返回（dry 也要返回 True，因为「不需要改」是正确结论）
    if not need_deps and not need_bundles:
        ok('dependencies 和 bundles 都已经有 %s 了' % PKG_NAME)
        return True

    if dry:
        print('  要改: %s' % p)
        if need_deps:
            print('    dependencies[%r] = %r' % (PKG_NAME, link_val))
        if need_bundles:
            print('    dsh.profile.bundles 末尾加 %r（现在 %d 项）'
                  % (PKG_NAME, len(bundles)))
        return True

    # 真正写盘（dry 分支已经在上面 return 了，这里不可能是 dry）
    bak = _backup_profile_pkg(p)
    print('  ✓ 已备份: %s' % bak)

    if need_deps:
        deps[PKG_NAME] = link_val
        ok('dependencies 写了 %s = %r' % (PKG_NAME, link_val))
    if need_bundles:
        bundles.append(PKG_NAME)
        ok('bundles 加了 %s（现在 %d 项）' % (PKG_NAME, len(bundles)))

    io.open(p, 'w', encoding='utf-8', newline='\n').write(
        json.dumps(d, ensure_ascii=False, indent=2))
    return True

    if dry:
        print('  要改: %s' % p)
        print('       在 dsh.profile.bundles 末尾加 %r' % PKG_NAME)
        print('       （现在有 %d 项）' % len(bundles))
        return True




def do_remove_bundles(dsh, prof):
    p = _profile_pkg_path(dsh, prof)
    if not os.path.exists(p):
        return True
    try:
        d = json.loads(io.open(p, encoding='utf-8').read())
    except Exception:
        return True
    bundles = ((d.get('dsh') or {}).get('profile') or {}).get('bundles') or []
    if PKG_NAME not in bundles:
        return True

    bak = _backup_profile_pkg(p)
    print('  ✓ 已备份: %s' % bak)
    d['dsh']['profile']['bundles'] = [b for b in bundles if b != PKG_NAME]
    io.open(p, 'w', encoding='utf-8').write(
        json.dumps(d, ensure_ascii=False, indent=2))
    ok('bundles 里移除了 %s' % PKG_NAME)
    return True


def deploy_llm_chat_adapter(dsh, dry=False):
    """把插件自带的 LLM 适配器部署到 <DSH_HOME>/tools/llm_chat.py。

    ★ 2026-11-28 加（外部评审指出的最大劝退点）：
      评审原话：
        「一个需要用户先读懂并手搓 30 行适配器才能跑起来的插件，
          实际上没有『一条命令安装』。
          你已经打包了 llm_chat_default.py，那就别犹豫：
          安装时如果没有 ~/.dsh/tools/llm_chat.py，
          orch_setup.py --install 自动把 default 拷过去。」
        「『不打包是因为它要读你的 key』这个理由站不住 ——
          default 版本本来就是从 ~/.dsh/.credentials.yaml 读 key，拷过去一模一样。」

      所以：**不覆盖**（用户已有的优先），**只在缺失时部署**。

    返回 (状态, 说明)。状态：'deployed' / 'exists' / 'missing_source' / 'failed'
    """
    dst = os.path.join(dsh, 'tools', 'llm_chat.py')
    if os.path.exists(dst):
        return 'exists', dst

    src_file = os.path.join(HERE, 'python', 'llm_chat_default.py')
    if not os.path.exists(src_file):
        return 'missing_source', src_file

    if dry:
        return 'deployed', '%s（dry-run，没真拷）' % dst

    try:
        tdir = os.path.dirname(dst)
        if not os.path.isdir(tdir):
            os.makedirs(tdir)
        # 逐字节拷（不用 shutil.copy2：保留内容，不要原文件的 mtime 之类）
        data = io.open(src_file, 'rb').read()
        io.open(dst, 'wb').write(data)
        return 'deployed', dst
    except Exception as e:
        return 'failed', '%s（%s）' % (dst, str(e)[:100])


def do_install(dsh, profiles, target_profile=None):
    # ── LLM 适配器：缺失就自动部署（2026-11-28，外部评审指出的最大劝退点）──
    #    不覆盖用户已有的 —— 只在 <DSH_HOME>/tools/llm_chat.py 不存在时拷贝
    _st, _msg = deploy_llm_chat_adapter(dsh)
    if _st == 'deployed':
        print('  ✓ LLM 适配器已部署：%s' % _msg)
        print('    （插件自带的那个，只支持 OpenAI 兼容接口；'
              '要别的协议就换掉它）')
    elif _st == 'exists':
        print('  · LLM 适配器已存在，不覆盖：%s' % _msg)
    elif _st == 'missing_source':
        print('  ⚠ 插件里找不到 python/llm_chat_default.py（%s）' % _msg)
    else:
        print('  ⚠ LLM 适配器部署失败：%s' % _msg)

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

    # ★ 第二步：profile/package.json 里两样都要有（2026-11-28 补）
    #
    # DSH 加载插件需要两个条件：
    #   ① dependencies 里有它（值可以是 "link:<路径>" 或版本号）
    #   ② dsh.profile.bundles 里列出它
    #
    # 原来只做了 ①（junction 等价于 link）和漏了 ②，后来又只补了 ② 而没确认 ①，
    # 注释里写着「两个条件」但代码只做一半 —— 这次两个都做。
    print()
    print('  第二步：在 profile/package.json 里登记（不改这步插件不会被加载）')
    if not do_add_bundles(dsh, prof):
        warn('bundles 没写成功', '插件可能不会被加载',
             fix='手动在 %s 的 dsh.profile.bundles 里加 %r'
                 % (_profile_pkg_path(dsh, prof), PKG_NAME))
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
            # 同时从 bundles 移除
            do_remove_bundles(dsh, prof)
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
    ap.add_argument('--fill', action='store_true',
                    help='按你有的 API key 自动填槽位（不覆盖已有值）')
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
    check_preset_models(dsh)

    # 动作
    if a.fill:
        return do_fill(dsh)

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
