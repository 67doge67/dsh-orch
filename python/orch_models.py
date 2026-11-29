# -*- coding: utf-8 -*-
"""orch_models.py —— 模型注册表（让「加一个模型」变成填个表）

用户要的：**在界面里填个 API，就能多一个可用模型。**

怎么做（摸清了 llm_chat.py 的机制之后）：
  1. 用户在界面填：名字 / baseURL / 模型 ID / API key
  2. key 存进 ~/.dsh/.credentials.yaml 的 refs.<名字>_API_KEY
     （llm_chat.py 的 load_key 对未知 provider 也是读这个格式，所以能用）
  3. 模型信息存进 ~/.dsh/orch-models.json
  4. 调用时：llm_chat.py --provider <名字> --base <baseURL> --model <模型ID>

为什么不改 DSH 自己的 cordis.patch.yml：
  · 那要重启才生效
  · 那是 .dsh 下的核心配置（红线第七条）
  · 而且 orch 只需要「能调」，不需要它出现在 DSH 的模型下拉框里

安全：
  · key 只写进 credentials.yaml 的 refs（那里本来就是放 key 的地方）
  · 写之前自动备份（红线第七条：改 .dsh 文件先备份）
  · 任何输出都不打印 key 值
"""
import io
import json
import os
import re
import shutil
import sys
import time

from orch_env import build_env
HOME = os.path.expanduser('~')
try:
    import orch_config as _cfg0
    DSH_HOME = _cfg0.DSH_HOME
except Exception:
    DSH_HOME = os.environ.get('DSH_HOME') or os.path.join(HOME, '.dsh')
MODELS_FILE = os.path.join(DSH_HOME, 'orch-models.json')
CRED_FILE = os.path.join(DSH_HOME, '.credentials.yaml')
BACKUP_DIR = os.path.join(DSH_HOME, '_orch-backups')

# 加模型时自动跑探针。默认开 —— 因为「加进来就该能用」。
# 想关掉（比如批量导入很多模型、不想每个跑 5 个题）设环境变量 ORCH_AUTO_PROBE=0。
AUTO_PROBE = os.environ.get('ORCH_AUTO_PROBE', '1') != '0'


def _as_list(v):
    """把「逗号/顿号/换行分隔的字符串」或 list 统一成 list[str]。"""
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    parts = re.split(r'[,，、\n;；]', str(v))
    return [p.strip() for p in parts if p.strip()]


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------
def _read_store():
    if not os.path.exists(MODELS_FILE):
        return {'custom': [], 'disabled': []}
    try:
        d = json.loads(io.open(MODELS_FILE, encoding='utf-8').read())
        if not isinstance(d, dict):
            raise ValueError('not dict')
        d.setdefault('custom', [])
        d.setdefault('disabled', [])
        # known：给「内置 provider」补的模型说明
        # [{provider, model, name, useFor, strengths, weaknesses, contextWindow}]
        d.setdefault('known', [])
        return d
    except Exception:
        return {'custom': [], 'disabled': [], 'known': []}


def _write_store(d):
    os.makedirs(os.path.dirname(MODELS_FILE), exist_ok=True)
    tmp = MODELS_FILE + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, MODELS_FILE)
    return True


# ---------------------------------------------------------------------------
# 凭据（key 只进 credentials.yaml，不进 orch-models.json）
# ---------------------------------------------------------------------------
def _backup_cred():
    """改 credentials 之前备份（红线第七条：.dsh 下的文件改前备份，且不能放同目录）"""
    if not os.path.exists(CRED_FILE):
        return None
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        dst = os.path.join(BACKUP_DIR, 'credentials.yaml.%s' %
                           time.strftime('%Y%m%d-%H%M%S'))
        shutil.copy2(CRED_FILE, dst)
        return dst
    except Exception:
        return None


def _read_cred_refs():
    """读 refs 段（只返回名字，不返回值）"""
    if not os.path.exists(CRED_FILE):
        return {}
    try:
        import yaml
        d = yaml.safe_load(io.open(CRED_FILE, encoding='utf-8')) or {}
        refs = d.get('refs') or {}
        return {k: bool(v) for k, v in refs.items()}    # 只留「有没有值」
    except Exception:
        return {}


def set_key(name, value):
    """把 key 写进 credentials.yaml 的 refs.<NAME>_API_KEY。

    返回 (ok, ref_name, backup_path, msg)。
    **不打印 value**。
    """
    if not name or not re.match(r'^[A-Za-z][A-Za-z0-9_]{0,40}$', name):
        return False, None, None, '名字不合法（只能字母数字下划线，字母开头）'
    v = (value or '').strip()
    if len(v) < 8:
        return False, None, None, 'key 太短（<8 字符），是不是没填对？'
    if re.search(r'\s', v):
        return False, None, None, 'key 里有空白，可能复制多了'

    ref = name.upper() + '_API_KEY'

    # 用 yaml 读改写（保留其它内容）。没有 yaml 就用文本兜底。
    backup = _backup_cred()
    try:
        import yaml
        d = yaml.safe_load(io.open(CRED_FILE, encoding='utf-8')) or {}
        if not isinstance(d, dict):
            raise ValueError('credentials 不是合法 YAML 字典')
        refs = d.setdefault('refs', {})
        old = bool(refs.get(ref))
        refs[ref] = v
        with io.open(CRED_FILE, 'w', encoding='utf-8', newline='\n') as f:
            yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False,
                           default_flow_style=False)
        return True, ref, backup, ('已更新' if old else '已写入') + ' refs.' + ref
    except ImportError:
        return False, None, backup, '缺 PyYAML，没法安全改 credentials（pip install pyyaml）'
    except Exception as e:
        return False, None, backup, '写 credentials 失败: %s' % str(e)[:120]


def remove_key(name):
    """删一个 ref（key 不用了就清掉）"""
    ref = name.upper() + '_API_KEY'
    backup = _backup_cred()
    try:
        import yaml
        d = yaml.safe_load(io.open(CRED_FILE, encoding='utf-8')) or {}
        refs = d.get('refs') or {}
        if ref not in refs:
            return False, backup, 'refs.%s 本来就没有' % ref
        del refs[ref]
        d['refs'] = refs
        with io.open(CRED_FILE, 'w', encoding='utf-8', newline='\n') as f:
            yaml.safe_dump(d, f, allow_unicode=True, sort_keys=False,
                           default_flow_style=False)
        return True, backup, '已删除 refs.' + ref
    except Exception as e:
        return False, backup, '删除失败: %s' % str(e)[:120]


# ---------------------------------------------------------------------------
# 增删模型
# ---------------------------------------------------------------------------
# ★ 2026-11-28 去本机化：strengths / weaknesses 是**用户自己填的**说明文字，
#   插件不预设、不参与选模型（选模型只看 task_routing 的顺序）。
#   模型强弱由：① 用户填；② orch_probe 实测（T1-T5）+ position 字段。
def add_model(desc, name, base_url, model_id, api_key='', model_name='',
              context_window=None, note='', strengths=None, weaknesses=None,
              use_for=''):
    """加一个模型。

    desc      provider 名（小写字母数字，比如 'myapi'）—— 就是 --provider 的值
    name      显示名（界面上看到的）
    base_url  OpenAI 兼容的 baseURL
    model_id  模型 ID（就是 --model 的值）
    api_key   可选；给了就写进 credentials
    """
    desc = (desc or '').strip().lower()
    if not re.match(r'^[a-z][a-z0-9_-]{0,30}$', desc):
        return False, 'provider 名不合法（小写字母开头，只能小写字母数字 _-）'
    if not (base_url or '').strip().startswith(('http://', 'https://')):
        return False, 'baseURL 必须以 http:// 或 https:// 开头'
    if not (model_id or '').strip():
        return False, '模型 ID 不能为空'

    d = _read_store()
    # 同 provider 已存在 → 往它的 models 里加；否则新建
    for item in d['custom']:
        if item.get('id') == desc:
            if any(m.get('id') == model_id.strip() for m in item.get('models', [])):
                return False, '这个 provider 下已经有模型 %s 了' % model_id
            item.setdefault('models', []).append({
                'id': model_id.strip(),
                'name': (model_name or model_id).strip(),
                'contextWindow': context_window or None,
                # ↓ 用途说明：这个模型适合干什么、不适合干什么
                'useFor': (use_for or '').strip(),
                'strengths': _as_list(strengths),
                'weaknesses': _as_list(weaknesses),
            })
            item['baseURL'] = base_url.strip()      # 允许改 baseURL
            if api_key:
                ok, ref, bk, msg = set_key(desc, api_key)
                if not ok:
                    return False, '模型没加：key 写不进去（%s）' % msg
            _write_store(d)
            return True, '已往 %s 下加模型 %s' % (desc, model_id)

    # 新建
    item = {
        'id': desc,
        'name': (name or desc).strip(),
        'baseURL': base_url.strip(),
        'keyRef': desc.upper() + '_API_KEY',
        'models': [{
            'id': model_id.strip(),
            'name': (model_name or model_id).strip(),
            'contextWindow': context_window or None,
            'useFor': (use_for or '').strip(),
            'strengths': _as_list(strengths),
            'weaknesses': _as_list(weaknesses),
        }],
        'note': (note or '').strip(),
        'added': time.strftime('%Y-%m-%dT%H:%M:%S'),
    }
    if api_key:
        ok, ref, bk, msg = set_key(desc, api_key)
        if not ok:
            return False, '模型没加：key 写不进去（%s）' % msg

    d['custom'].append(item)
    # ⚠ 必须先落盘：archive() 内部会 _read_store() 重新读文件，
    #   如果只在内存里 append，它读不到新模型（实测踩过）。
    _write_store(d)

    # 新模型直接跑探针、自动归档 —— 不留在「待评估」状态里。
    # 这不是「之后找时间评」，是「加进来这一刻就评完」。
    evaluated = False
    if api_key and AUTO_PROBE:
        try:
            import orch_probe as _op
            rep = _op.probe_model(desc, model_id, base=base_url.strip())
            _op.archive(rep, is_builtin=False)
            # ⚠ 不要在这里 _write_store(d) —— archive() 已经把它改好并写回了。
            #   再用我们手上这份旧的 d 写一次，会把评估结果覆盖掉。
            #   （这个 bug 实测踩过：明明显示「自动评估：专家层」，读回来全是 None）
            evaluated = True
            return True, '已新增 %s（%s）· 自动评估：%s，探针 %d/%d' % (
                desc, model_name or model_id,
                _op.POSITION_LABEL.get(rep.get('position'), rep.get('position')),
                rep.get('passed', 0), rep.get('total_probes', 0))
        except Exception as e:
            # 探针自己挂了 ≠ 模型不能用。标出来，下次调用前会重试。
            for m in item.get('models', []):
                m['probeFailed'] = str(e)[:150]
            _write_store(d)
            return True, '已新增 %s（%s）· 自动评估没跑起来（%s），不影响使用' % (
                desc, model_name or model_id, str(e)[:80])

    _write_store(d)
    return True, '已新增 provider %s（%s）' % (desc, model_name or model_id)


def update_model_info(desc, model_id, use_for=None, strengths=None,
                      weaknesses=None, context_window=None):
    """只更新「用途说明」这些描述字段，不动连接信息（baseURL / key）。

    为什么要单独一个：说明是随时会改的（用了几次才知道它擅长什么），
    改说明不该碰到 key 和 baseURL。
    """
    d = _read_store()
    for item in d['custom']:
        if item.get('id') != desc:
            continue
        for m in (item.get('models') or []):
            if m.get('id') != model_id:
                continue
            if use_for is not None:
                m['useFor'] = str(use_for).strip()
            if strengths is not None:
                m['strengths'] = _as_list(strengths)
            if weaknesses is not None:
                m['weaknesses'] = _as_list(weaknesses)
            if context_window is not None:
                m['contextWindow'] = context_window or None
            m['updated'] = time.strftime('%Y-%m-%dT%H:%M:%S')
            _write_store(d)
            return True, '已更新 %s / %s 的说明' % (desc, model_id)
    return False, '没找到 %s / %s' % (desc, model_id)


def remove_model(desc, model_id=None):
    """删模型。给 model_id 只删那个模型；不给就删整个 provider。"""
    d = _read_store()
    for item in list(d['custom']):
        if item.get('id') != desc:
            continue
        if model_id:
            before = len(item.get('models') or [])
            item['models'] = [m for m in (item.get('models') or [])
                              if m.get('id') != model_id]
            if len(item['models']) == before:
                return False, '这个 provider 下没有模型 %s' % model_id
            if not item['models']:
                d['custom'].remove(item)
                remove_key(desc)
                _write_store(d)
                return True, '删了最后一个模型，provider %s 也移除了' % desc
            _write_store(d)
            return True, '已删模型 %s' % model_id
        d['custom'].remove(item)
        remove_key(desc)
        _write_store(d)
        return True, '已移除 provider %s（含它的 key）' % desc
    return False, '没找到 provider %s' % desc


def list_models():
    """列全部模型：内置（从 llm_chat 的 PROVIDERS 读）+ 自定义。"""
    out = {'builtin': [], 'custom': []}
    # 内置
    try:
        sys.path.insert(0, os.path.join(HOME, '.dsh', 'tools'))
        import importlib
        lc = importlib.import_module('llm_chat')
        refs_have = _read_cred_refs()
        for prov, (url, ref) in getattr(lc, 'PROVIDERS', {}).items():
            out['builtin'].append({
                'provider': prov,
                'baseURL': url,
                'keyRef': ref,
                'hasKey': bool(refs_have.get(ref)),
            })
    except Exception as _e:
        # ★ 2026-11-29 改（P2）：
        #   原来 `pass` —— 面板「模型」页签会显示「没有内置 provider」，
        #   但真实原因是「读 llm_chat 失败了」。两种错的解法完全不同。
        out['builtin_error'] = ('读内置 provider 失败：%s'
                                % str(_e)[:120])
    # 自定义
    d = _read_store()
    refs_have = _read_cred_refs()
    for item in d['custom']:
        item = dict(item)
        item['hasKey'] = bool(refs_have.get(item.get('keyRef') or ''))
        out['custom'].append(item)
    # 内置 provider 下已登记的模型说明
    out['known'] = list(d.get('known') or [])
    return out


def get_call_args(desc, model_id):
    """给定 provider + 模型，返回调 llm_chat 需要的参数。

    返回 dict 或 None。
    """
    d = _read_store()
    for item in d['custom']:
        if item.get('id') != desc:
            continue
        for m in (item.get('models') or []):
            if m.get('id') == model_id:
                return {
                    'provider': desc,
                    'model': model_id,
                    'base': item.get('baseURL'),
                    'keyRef': item.get('keyRef'),
                }
    return None


def note_builtin_model(provider, model_id, name='', use_for='',
                       strengths=None, weaknesses=None, context_window=None):
    """给「内置 provider」下的模型补说明。

    内置 provider（provider / provider / glm / qwen / deepseek …）的 base 和 key
    是 llm_chat.py 里写死的，不需要也不能改。
    但「这个模型适合干什么」是我们自己的知识，要存在这里。

    例子：provider / your-model  →  用途「实干，写代码」
    """
    if not provider or not model_id:
        return False, 'provider 和模型 ID 都要给'
    d = _read_store()
    known = d.setdefault('known', [])
    for item in known:
        if item.get('provider') == provider and item.get('model') == model_id:
            if name:
                item['name'] = name
            if use_for is not None:
                item['useFor'] = str(use_for).strip()
            if strengths is not None:
                item['strengths'] = _as_list(strengths)
            if weaknesses is not None:
                item['weaknesses'] = _as_list(weaknesses)
            if context_window is not None:
                item['contextWindow'] = context_window or None
            item['updated'] = time.strftime('%Y-%m-%dT%H:%M:%S')
            _write_store(d)
            return True, '已更新 %s / %s 的说明' % (provider, model_id)
    known.append({
        'provider': provider,
        'model': model_id,
        'name': (name or model_id).strip(),
        'useFor': (use_for or '').strip(),
        'strengths': _as_list(strengths),
        'weaknesses': _as_list(weaknesses),
        'contextWindow': context_window or None,
        'added': time.strftime('%Y-%m-%dT%H:%M:%S'),
    })
    _write_store(d)
    return True, '已记录 %s / %s（%s）' % (provider, model_id, name or model_id)


def remove_builtin_model(provider, model_id):
    """删一条内置模型的说明（不影响 llm_chat 那边的可用性）"""
    d = _read_store()
    before = len(d.get('known') or [])
    d['known'] = [x for x in (d.get('known') or [])
                  if not (x.get('provider') == provider and x.get('model') == model_id)]
    if len(d['known']) == before:
        return False, '没找到 %s / %s' % (provider, model_id)
    _write_store(d)
    return True, '已删除 %s / %s 的说明' % (provider, model_id)


def set_review(provider, model_id, position='', comment='',
               use_for=None, strengths=None, weaknesses=None,
               needs_review=False):
    """主持人（当前会话的 AI）写评估结论。

    这是「新模型加进来之后，由主持人评估、归档、评论」的落点。

    comment 是**给人看的一段人话**，不是标签。比如：
      「这是 GLM 5.3 Flash。便宜，但输出会漏思考。
        5 个探针过 4 个，挂的是长输出干净度。
        建议放办事层做批量整理，别让它写长文档。」

    needs_review=True 表示还要再评（比如探针没跑完）。
    """
    d = _read_store()
    target = None
    kind = None

    for item in d.get('custom', []):
        if item.get('id') != provider:
            continue
        for m in (item.get('models') or []):
            if m.get('id') == model_id:
                target, kind = m, 'custom'
                break
    if target is None:
        for item in d.get('known', []):
            if item.get('provider') == provider and item.get('model') == model_id:
                target, kind = item, 'known'
                break

    if target is None:
        return False, '没找到 %s / %s（先 add_model 或 note_builtin_model）' % (
            provider, model_id)

    if position:
        target['position'] = position
    if comment:
        target['reviewerComment'] = str(comment).strip()
    if use_for is not None:
        target['useFor'] = str(use_for).strip()
    if strengths is not None:
        target['strengths'] = _as_list(strengths)
    if weaknesses is not None:
        target['weaknesses'] = _as_list(weaknesses)
    target['reviewedAt'] = time.strftime('%Y-%m-%dT%H:%M:%S')
    target['reviewedBy'] = 'auto' if target.get('reviewedBy') == 'auto' else 'host'
    _write_store(d)
    return True, '已写评估：%s / %s（%s）' % (
        provider, model_id, '仍需评估' if needs_review else '已归档')


def list_pending():
    """报告「需要看一眼」的模型 —— 不是「等你来评估」。

    设计原则（定下的）：软件自己驱动，不靠外部约束。

    所以这里只报两类**真的异常**：
      ① probeFailed      探针自己没跑起来（网络/脚本故障，不是模型的错）
      ② 没有 reviewerComment  早期登记的老条目（自动评估上线之前的）

    正常情况下这个列表应该是空的 —— 因为 add_model 加进来就自己评完了。
    空着是常态，不是「还有活没干」。
    """
    d = _read_store()
    out = []
    for item in d.get('custom', []):
        for m in (item.get('models') or []):
            if m.get('probeFailed'):
                out.append({
                    'provider': item.get('id'), 'model': m.get('id'),
                    'kind': 'custom', 'why': '探针没跑起来：' + str(m['probeFailed'])[:60],
                    'fix': '探针是工具问题，不是模型问题。网络/环境好了会自己重试。',
                })
            elif not m.get('reviewerComment'):
                out.append({
                    'provider': item.get('id'), 'model': m.get('id'),
                    'kind': 'custom', 'why': '没有评估记录（老条目）',
                    'fix': '调一次 orch_models{action:"probe"} 就会自动补上。',
                })
    for item in d.get('known', []):
        if not item.get('reviewerComment'):
            out.append({
                'provider': item.get('provider'), 'model': item.get('model'),
                'kind': 'known', 'why': '没有评估记录（自动评估上线前登的）',
                'fix': '调一次 orch_models{action:"probe"} 就会自动补上。',
            })
    return out


def test_model(desc, model_id, timeout=150):
    """真发一个最小请求，测这个模型到底能不能用。

    为什么不能只看「有没有 key」：
      有 key ≠ 能用。可能 key 过期、没有额度、模型名不对、baseURL 换了。
      用户要的是「它到底能不能用」，那就只能真发一次。

    返回 (status, detail)：
      ok            通了
      no_key        凭据库里没有这个 provider 的 key
      auth_failed   401/403（key 无效或没权限）
      no_model      404（模型名不对）
      quota         429（限流/没额度）
      unreachable   连不上（DNS/连接拒绝/超时）
      error         其它

    **不发任何用户内容**：只发一个 "hi"、max-tokens=1。
    """
    import subprocess
    args = get_call_args(desc, model_id)

    # 自定义模型查不到 → 再查 llm_chat 的内置 PROVIDERS
    if not args:
        try:
            import importlib
            sys.path.insert(0, os.path.join(DSH_HOME, 'tools'))
            lc = importlib.import_module('llm_chat')
            base, ref = (getattr(lc, 'PROVIDERS', {}) or {}).get(desc, (None, None))
            if base and ref:
                args = {'provider': desc, 'model': model_id,
                        'base': base, 'keyRef': ref}
        except Exception:
            pass

    if not args:
        return 'not_registered', '既不在注册表里，也不是内置 provider: %s' % desc

    refs = _read_cred_refs()
    if not refs.get(args.get('keyRef') or ''):
        return 'no_key', '凭据库 refs.%s 没有值' % (args.get('keyRef') or '?')

    py = sys.executable
    llm = os.path.join(DSH_HOME, 'tools', 'llm_chat.py')
    if not os.path.exists(llm):
        return 'error', '找不到 llm_chat.py: %s' % llm

    argv = [py, '-u', llm,
            '--provider', desc,
            '--model', model_id,
            '--max-tokens', '16',
            # ⚠ 要显式传 --timeout：modelflare 渠道实测 70-92 秒才回一个字，
            #   不给的话 llm_chat 自己的默认超时会先放弃。
            '--timeout', str(max(60, timeout - 10)),
            '--ask', 'hi']
    # fable 要求非默认 temperature（实测不给会 400）
    if 'fable' in (desc + model_id).lower():
        argv += ['--temperature', '1']
    # 只有自定义模型才需要 --base（内置的 llm_chat 自己知道）
    d = _read_store()
    is_custom = any(it.get('id') == desc for it in d.get('custom', []))
    if is_custom and args.get('base'):
        argv += ['--base', args['base']]

    # 2026-11-28 改：和 orch_env.build_env 统一（原来这是第 9/10/11 份复制）
    # need_path=False —— 这几处只调 llm_chat.py，不需要编译器目录
    env = build_env(need_path=False)

    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 'unreachable', '超时 %d 秒' % timeout
    except Exception as e:
        return 'error', str(e)[:120]

    so = (p.stdout or b'').decode('utf-8', 'replace')
    se = (p.stderr or b'').decode('utf-8', 'replace')
    both = so + '\n' + se

    # returncode == 0 就认为通了 —— 即使 stderr 有 WARN。
    # （推理模型给 max-tokens=8 时正文可能为空、从 reasoning_content 回退，
    #   那不是失败，是它把 token 花在思考上了。GLM 就是这样被误判过。）
    if p.returncode == 0:
        reply = so.strip()
        warn = '正文为空' in se or 'reasoning_content' in se
        return 'ok', (reply[:50] if reply else
                      ('通了（推理模型，正文被思考吃掉了）' if warn else '（空回复也算通）'))

    # 按错误特征分类
    low = both.lower()
    if '401' in both or '403' in both or 'unauthorized' in low or 'invalid api key' in low:
        return 'auth_failed', 'HTTP 401/403（key 无效或没权限）'
    if '404' in both or 'model_not_found' in low or 'not found' in low:
        return 'no_model', 'HTTP 404（模型名不对？）'
    if '429' in both or 'rate limit' in low or 'quota' in low:
        return 'quota', 'HTTP 429（限流或没额度）'
    if any(x in both for x in ('ECONNREFUSED', 'getaddrinfo', 'Name or service',
                               '10061', '10060', 'Connection')):
        return 'unreachable', '连不上（网络/地址问题）'
    if '没有' in both and 'key' in both:
        return 'no_key', both.strip()[:80]
    return 'error', both.strip().replace('\n', ' ')[:120]


def test_all(timeout=150):
    """测所有自定义模型的可用性。返回 {provider: {model: status}}"""
    out = {}
    d = _read_store()
    for item in d.get('custom', []):
        desc = item.get('id')
        out[desc] = {}
        for m in (item.get('models') or []):
            st, detail = test_model(desc, m.get('id'), timeout)
            out[desc][m.get('id')] = {'status': st, 'detail': detail}
    return out


def selftest():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print('=' * 66)
    print(' orch_models 自检')
    print('=' * 66)
    print('  注册表: %s' % MODELS_FILE)
    print('  凭据库: %s（存在: %s）' % (CRED_FILE, os.path.exists(CRED_FILE)))
    print()
    lst = list_models()
    print('  内置 provider: %d 个' % len(lst['builtin']))
    for b in lst['builtin'][:6]:
        print('    %-12s %-3s %s' % (b['provider'],
                                     '有key' if b['hasKey'] else '无key',
                                     (b['baseURL'] or '')[:46]))
    if len(lst['builtin']) > 6:
        print('    ...（还有 %d 个）' % (len(lst['builtin']) - 6))
    print()
    print('  自定义模型: %d 个 provider' % len(lst['custom']))
    for c in lst['custom']:
        print('    %-12s %-3s %s  模型: %s' % (
            c['id'], '有key' if c.get('hasKey') else '无key',
            (c.get('baseURL') or '')[:40],
            ', '.join(m['id'] for m in c.get('models') or [])))
    print()
    print('=' * 66)


def main_cli():
    """命令行入口：pending（查待评估）/ review（写评估）/ list（看全部）"""
    import argparse
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    ap = argparse.ArgumentParser(description='模型注册表')
    ap.add_argument('cmd', nargs='?', default='list',
                    choices=['list', 'pending', 'review'])
    ap.add_argument('--provider')
    ap.add_argument('--model')
    ap.add_argument('--position', default='')
    ap.add_argument('--comment', default='')
    ap.add_argument('--use-for', dest='use_for', default=None)
    ap.add_argument('--strengths', default=None)
    ap.add_argument('--weaknesses', default=None)
    a = ap.parse_args()

    if a.cmd == 'pending':
        ps = list_pending()
        if not ps:
            print('没有待评估的模型。')
            return 0
        print('待主持人评估：%d 个' % len(ps))
        for x in ps:
            print('  %-10s / %-20s  %s' % (x['provider'], x['model'], x['why']))
        print()
        print('评估方法：跑探针 → 看数据 → 写评论 → 归档')
        print('  python orch_probe.py --provider X --model Y')
        print('  python orch_models.py review --provider X --model Y \\')
        print('         --position expert --comment "一段人话"')
        return 0

    if a.cmd == 'review':
        if not a.provider or not a.model:
            print('要 --provider 和 --model')
            return 2
        ok, msg = set_review(a.provider, a.model, position=a.position,
                             comment=a.comment,
                             use_for=a.use_for, strengths=a.strengths,
                             weaknesses=a.weaknesses)
        print(('✓ ' if ok else '✗ ') + msg)
        return 0 if ok else 1

    # list
    lst = list_models()
    print('=' * 74)
    print(' 模型注册表')
    print('=' * 74)
    print()
    print(' 内置模型（自己用过的）: %d 个' % len(lst.get('known') or []))
    for k in (lst.get('known') or []):
        flag = '⚠待评' if not k.get('reviewerComment') else '  '
        print('  %s %-10s / %-20s  %s' % (
            flag, k['provider'], k['model'],
            {'expert': '专家层', 'expert_dirty': '专家层（输出脏）',
             'worker': '办事层', 'weak': '机械活',
             'broken': '不可用', 'unusable': '配置问题'}.get(
                k.get('position'), '待测')))
    print()
    print(' 自定义模型: %d 个 provider' % len(lst.get('custom') or []))
    for c in (lst.get('custom') or []):
        print('  %-12s %s' % (c['id'], c.get('name') or ''))
        for m in (c.get('models') or []):
            flag = '⚠待评' if not m.get('reviewerComment') else '  '
            print('    %s %-20s %s' % (flag, m['id'],
                                       m.get('position') or '待测'))
    print()
    print('=' * 74)
    return 0


if __name__ == '__main__':
    sys.exit(main_cli())
