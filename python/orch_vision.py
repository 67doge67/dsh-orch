# -*- coding: utf-8 -*-
r"""orch_vision.py —— 看图 / 看视频（插件自带的视觉管道）

为什么单独写，不借 DSH 的 llm_chat.py（2026-11-27，项目负责人定）：
    「能保证稳定可靠，全依赖插件就行」
    llm_chat.py 是 DSH 的东西，会变；而且它根本不支持图片
    （实测 image_url / base64 / image 出现 0 次）。
    所以视觉这条管道自己实现，插件装到哪都能跑。

用法：
    # 看图
    python orch_vision.py --image D:/pic.png --task "图里有什么"

    # 看视频（自动抽帧）
    python orch_vision.py --video D:/clip.mp4 --task "这段发生了什么" --frames 8

    # 指定模型（覆盖槽位）
    python orch_vision.py --image a.png --task "..." --model ollama:qwen3-vl:8b

    # 机器读
    python orch_vision.py --image a.png --task "..." --json

支持的两种后端：
    ① ollama（本地）—— 走 /api/chat，images 是 base64 数组。不需要真 key。
    ② OpenAI 兼容（云端）—— 走 /chat/completions，image_url 是 data URL。

实测（2026-11-27）：
    qwen3-vl:8b 看 200x120 红底白字「42」→ 1.3 秒答对
    注意它是推理模型，内容可能出现在 thinking 字段（本脚本两个都取）
"""

import argparse
import base64
import io
import json
import os
import subprocess
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    import orch_config as _cfg
    SLOT = _cfg.slot
    DSH_HOME = _cfg.DSH_HOME
except Exception:
    def SLOT(name):
        return None
    DSH_HOME = os.environ.get('DSH_HOME') or os.path.join(
        os.path.expanduser('~'), '.dsh')

# ============================================================
# provider 表：base_url + 环境变量名
# 只放视觉相关的（能看图的）
# ============================================================
PROVIDERS = {
    # 本地（不需要真 key，随便给一个非空字符串）
    'ollama': {
        'base': os.environ.get('ORCH_OLLAMA_BASE') or 'http://127.0.0.1:11434',
        'key_env': 'OLLAMA_API_KEY',
        'api': 'ollama',
    },
    # 云端（OpenAI 兼容格式）
    'gemini': {
        'base': 'https://generativelanguage.googleapis.com/v1beta/openai',
        'key_env': 'GEMINI_API_KEY',
        'api': 'openai',
    },
    'mfopenai': {
        'base': 'https://modelflare.dev/v1',
        'key_env': 'MF_OPENAI_API_KEY',
        'api': 'openai',
    },
    'mfclaude': {
        'base': 'https://modelflare.dev/v1',
        'key_env': 'MF_CLAUDE_API_KEY',
        'api': 'openai',
    },
    'qwen': {
        'base': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'key_env': 'QWEN_API_KEY',
        'api': 'openai',
    },
    'glm': {
        'base': 'https://open.bigmodel.cn/api/paas/v4',
        'key_env': 'GLM_API_KEY',
        'api': 'openai',
    },
    'doubao': {
        'base': 'https://ark.cn-beijing.volces.com/api/v3',
        'key_env': 'DOUBAO_API_KEY',
        'api': 'openai',
    },
}

# 缺省模型（槽位读不到时用）
DEFAULT_VISION_MODEL = 'ollama:qwen3-vl:8b'
DEFAULT_VIDEO_MODEL = 'ollama:qwen3-vl:8b'

# 视频抽帧的默认参数
DEFAULT_FRAMES = 4
MAX_IMAGE_DIM = 1600       # 单张图超过这个边长先缩小（省 token）
# 视频抽帧用更小的边长：多帧一起发，请求体会线性增长。
# 实测 6 帧 × 1600px ≈ 2.3 MB base64 → ollama 返回 400；
#      4 帧 × 800px 就正常。
VIDEO_FRAME_DIM = 800


def _is_local_backend(provider, base):
    """这个后端是不是本地的（跑在本机、模型小、可能不准）。"""
    if provider == 'ollama':
        return True
    b = (base or '').lower()
    for h in ('127.0.0.1', 'localhost', '0.0.0.0', '::1'):
        if h in b:
            return True
    return False


# 「仅供参考」标记的措辞。
# 为什么写这么具体（不只是「仅供参考」四个字）：
#   读它的是另一个模型（外包工），它需要知道「误差来自哪、该怎么做」，
#   否则它只会把这句话当免责声明忽略掉。
LOCAL_CAVEAT = (
    '\n\n'
    '⚠ 仅供参考：上面这段描述来自本地视觉模型（{model}，{provider}），'
    '它体积小、可能认错 —— 数字、文字、颜色、数量都可能看偏。\n'
    '  如果你要基于它做判断（尤其是改代码、下结论），请自己再核对：'
    '用 run_cmd 跑脚本验证，或者直接问人类。\n'
    '  不要把它当成「我亲眼看到的」。'
)

CLOUD_NOTE = (
    '\n\n'
    '（这段描述来自云端视觉模型 {model}，相对可靠；但仍是转述，不是原始像素。）'
)



# ============================================================
# 读 key：环境变量 → ~/.dsh/.credentials.yaml 的 refs
# ============================================================
def load_key(provider, key_env):
    """取 API key。本地 ollama 不需要真 key，给个占位。"""
    v = os.environ.get(key_env)
    if v:
        return v

    cred = os.path.join(DSH_HOME, '.credentials.yaml')
    if os.path.exists(cred):
        try:
            import yaml
            d = yaml.safe_load(io.open(cred, encoding='utf-8').read()) or {}
            refs = d.get('refs') or {}
            v = refs.get(key_env)
            if isinstance(v, str) and v:
                return v
            if isinstance(v, dict):
                for k in ('value', 'key', 'secret', 'token'):
                    if isinstance(v.get(k), str) and v[k]:
                        return v[k]
        except Exception:
            pass

    # ollama 本地：给个占位，服务不校验
    if provider == 'ollama':
        return 'local'
    return None


# ============================================================
# 图片处理：读 → 必要时缩小 → base64
# ============================================================
def image_to_b64(path, shrink=True):
    """读图并转 base64。太大就缩小（视觉模型对边长敏感，也影响 token 数）。"""
    if not os.path.exists(path):
        raise FileNotFoundError('图片不存在: %s' % path)

    raw = io.open(path, 'rb').read()

    # 尝试用 PIL 缩小；没有 PIL 就直接发原图（可能慢/贵）
    if shrink:
        try:
            from PIL import Image
            img = Image.open(io.BytesIO(raw))
            w, h = img.size
            if max(w, h) > MAX_IMAGE_DIM:
                scale = MAX_IMAGE_DIM / float(max(w, h))
                img = img.resize((int(w * scale), int(h * scale)))
                buf = io.BytesIO()
                img.save(buf, format='PNG')
                raw = buf.getvalue()
        except ImportError:
            pass
        except Exception:
            pass

    return base64.b64encode(raw).decode()


def mime_of(path):
    ext = os.path.splitext(path)[1].lower()
    return {
        '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
        '.webp': 'image/webp', '.gif': 'image/gif', '.bmp': 'image/bmp',
    }.get(ext, 'image/png')


# ============================================================
# 视频抽帧：用 ffmpeg（本机有）
# ============================================================
def extract_frames(video_path, n=DEFAULT_FRAMES, out_dir=None):
    """从视频里均匀抽 n 帧，返回图片路径列表。"""
    if not os.path.exists(video_path):
        raise FileNotFoundError('视频不存在: %s' % video_path)

    ffmpeg = None
    for cand in ('ffmpeg', 'ffmpeg.exe'):
        try:
            subprocess.run([cand, '-version'], capture_output=True, timeout=10)
            ffmpeg = cand
            break
        except Exception:
            continue
    if not ffmpeg:
        raise RuntimeError('找不到 ffmpeg（视频抽帧需要它）')

    # 先拿时长
    try:
        r = subprocess.run([ffmpeg, '-i', video_path],
                           capture_output=True, timeout=30)
        err = (r.stderr or b'').decode('utf-8', 'replace')
        import re
        m = re.search(r'Duration:\s*(\d+):(\d+):(\d+)\.(\d+)', err)
        if not m:
            raise RuntimeError('读不出视频时长')
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        dur += int(m.group(4)) / 100.0
    except Exception as e:
        raise RuntimeError('读视频信息失败: %s' % e)

    if out_dir is None:
        import tempfile
        out_dir = tempfile.mkdtemp(prefix='orch-frames-')
    os.makedirs(out_dir, exist_ok=True)

    # 均匀取 n 个时间点（避开首尾各 5%）
    paths = []
    for i in range(n):
        t = dur * (0.05 + 0.9 * i / max(1, n - 1)) if n > 1 else dur / 2
        out = os.path.join(out_dir, 'f%02d.png' % i)
        try:
            subprocess.run([
                ffmpeg, '-y', '-ss', '%.2f' % t, '-i', video_path,
                '-frames:v', '1', '-vf', 'scale=%d:-1' % VIDEO_FRAME_DIM, out,
            ], capture_output=True, timeout=60)
            if os.path.exists(out) and os.path.getsize(out) > 0:
                paths.append((t, out))
        except Exception:
            continue

    if not paths:
        raise RuntimeError('抽帧失败：一帧都没取到')
    return paths, dur


# ============================================================
# 调用后端
# ============================================================
def call_ollama(base, model, text, images_b64, timeout, max_tokens):
    """ollama 原生 /api/chat。images 是 base64 数组。"""
    payload = {
        'model': model,
        'messages': [{
            'role': 'user',
            'content': text,
            'images': images_b64,
        }],
        'stream': False,
        'options': {'num_predict': max_tokens},
    }
    req = urllib.request.Request(
        base.rstrip('/') + '/api/chat',
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
        method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode('utf-8'))
    m = d.get('message') or {}
    # 推理模型的正文可能在 thinking 里 —— 两个都收
    content = (m.get('content') or '').strip()
    thinking = (m.get('thinking') or '').strip()
    return {
        'text': content or thinking,
        'content': content,
        'thinking': thinking,
        'usage': d.get('usage') or {},
    }


def call_openai(base, key, model, text, images_b64, mime, timeout, max_tokens):
    """OpenAI 兼容 /chat/completions。图片用 data URL。"""
    parts = [{'type': 'text', 'text': text}]
    for b in images_b64:
        parts.append({
            'type': 'image_url',
            'image_url': {'url': 'data:%s;base64,%s' % (mime, b)},
        })
    payload = {
        'model': model,
        'messages': [{'role': 'user', 'content': parts}],
        'max_tokens': max_tokens,
    }
    req = urllib.request.Request(
        base.rstrip('/') + '/chat/completions',
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Content-Type': 'application/json',
            'Authorization': 'Bearer %s' % key,
        },
        method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode('utf-8'))
    ch = (d.get('choices') or [{}])[0]
    msg = ch.get('message') or {}
    return {
        'text': (msg.get('content') or '').strip(),
        'content': (msg.get('content') or '').strip(),
        'thinking': (msg.get('reasoning_content') or '').strip(),
        'usage': d.get('usage') or {},
    }




def probe_ollama(base=None, timeout=3):
    """本机有没有 ollama，有的话有哪些模型。

    返回 (available: bool, models: list[str], why: str)
    """
    import json as _json
    import urllib.request as _ur
    import urllib.error as _ue

    b = (base or PROVIDERS['ollama']['base']).rstrip('/')
    try:
        req = _ur.Request(b + '/api/tags', method='GET')
        with _ur.urlopen(req, timeout=timeout) as r:
            d = _json.loads(r.read().decode('utf-8'))
        names = [m.get('name') or m.get('model') or ''
                 for m in (d.get('models') or [])]
        names = [n for n in names if n]
        if not names:
            return False, [], 'ollama 在跑但一个模型都没有（ollama pull 一个）'
        return True, names, ''
    except _ue.URLError as e:
        return False, [], '连不上 ollama（%s）' % str(e.reason)[:60]
    except Exception as e:
        return False, [], '探测 ollama 失败（%s）' % str(e)[:60]


def pick_vision_model(slot_name, explicit=None, verbose=True):
    """决定用哪个视觉模型。

    优先级（每一级都要「真的能用」才停）：
      ① 命令行显式给的 --model
      ② 槽位里配的（但如果是 ollama 且本机没有，降级）
      ③ 云端兜底（按这个顺序试：fable → opus → astra → gemini）

    返回 (model_spec, note)，note 是「为什么用这个」的一句话说明。
    """
    # ① 显式
    if explicit:
        return explicit, '命令行指定的'

    # ② 槽位
    slot_model = None
    try:
        slot_model = SLOT(slot_name)
    except Exception:
        pass

    if slot_model:
        prov = slot_model.split(':', 1)[0] if ':' in slot_model else ''
        if prov == 'ollama':
            ok, models, why = probe_ollama()
            if ok:
                # 槽位里写的模型名在不在
                want = slot_model.split(':', 1)[1] if ':' in slot_model else ''
                if want and any(want in m or m.startswith(want) for m in models):
                    return slot_model, '槽位配置（本机 ollama 有 %s）' % want
                # 没有那个模型，但 ollama 有别的视觉模型？
                vl = [m for m in models if 'vl' in m.lower() or 'vision' in m.lower()]
                if vl:
                    return ('ollama:' + vl[0],
                            '槽位要的 %s 没装，本机改用 %s' % (want or '?', vl[0]))
                # 有 ollama 但没视觉模型
                note = '本机 ollama 没有视觉模型（有 %d 个别的），降级到云端' % len(models)
            else:
                note = '本机没有可用的 ollama（%s），降级到云端' % why
            if verbose:
                print('  ⚠ ' + note)
        else:
            # 槽位配的是云端，直接用
            return slot_model, '槽位配置'

    # ③ 云端兜底
    # 按「能看图 + 便宜」排：fable 最便宜，opus/astra 更贵但更准
    for cand in ('mfclaude:claude-fable-5-1',
                 'mfclaude:claude-opus-5-5',
                 'mfopenai:gpt-6.2-astra',
                 'gemini:gemini-3-flash'):
        prov = cand.split(':', 1)[0]
        info = PROVIDERS.get(prov)
        if not info:
            continue
        if load_key(prov, info['key_env']):
            return cand, '本地不可用，云端兜底'

    # ④ 都不行
    raise RuntimeError(
        '没有可用的视觉模型。三种解法：\n'
        '  ① 装 ollama 并拉一个视觉模型：ollama pull qwen3-vl:8b\n'
        '  ② 在 ~/.dsh/orch-config.json 的 slots.vision 里配一个云端模型\n'
        '  ③ 命令行加 --model provider:model 显式指定')

def run_one(model_spec, text, images, mime, timeout, max_tokens):
    """按 model_spec（provider:model）调一次，返回结果 dict。"""
    if ':' not in model_spec:
        raise ValueError(
            'model 要写成 provider:model（如 ollama:qwen3-vl:8b）。'
            '收到的是 %r' % model_spec)
    provider, model = model_spec.split(':', 1)
    info = PROVIDERS.get(provider)
    if not info:
        raise ValueError(
            '不认识的 provider %r。可用的：%s'
            % (provider, ', '.join(PROVIDERS.keys())))

    key = load_key(provider, info['key_env'])
    if not key:
        raise RuntimeError(
            '没有 %s 的 key（环境变量 %s，或 ~/.dsh/.credentials.yaml 的 refs.%s）'
            % (provider, info['key_env'], info['key_env']))

    t0 = time.time()
    if info['api'] == 'ollama':
        r = call_ollama(info['base'], model, text, images, timeout, max_tokens)
    else:
        r = call_openai(info['base'], key, model, text, images, mime,
                        timeout, max_tokens)
    r['seconds'] = round(time.time() - t0, 2)
    r['provider'] = provider
    r['model'] = model

    # ---- 打「仅供参考」标记（2026-11-27 加，要求）----
    # 为什么要打：读这段文字的是另一个模型（外包工），
    # 它会把文字当事实。本地小模型的误差会顺着传下去。
    is_local = _is_local_backend(provider, info['base'])
    r['is_local'] = is_local
    raw_text = (r.get('text') or '').strip()
    if raw_text:
        note = (LOCAL_CAVEAT if is_local else CLOUD_NOTE).format(
            model=model, provider=provider)
        r['raw_text'] = raw_text              # 保留原文（程序判断用）
        r['text'] = raw_text + note           # text 带标记（给人/模型读）
        r['caveat'] = 'local_visual_approx' if is_local else 'cloud_transcript'
    else:
        r['raw_text'] = ''
        r['caveat'] = 'empty'

    return r


# ============================================================
# 主流程
# ============================================================
def main():
    ap = argparse.ArgumentParser(
        description='看图 / 看视频（插件自带的视觉管道，不依赖 llm_chat）')
    ap.add_argument('--image', action='append', default=[],
                    help='图片路径（可多次传，一次看多张）')
    ap.add_argument('--video', default='',
                    help='视频路径（会自动抽帧）')
    ap.add_argument('--task', default='',
                    help='要它回答什么。不给就默认「描述这张图/这段视频」')
    ap.add_argument('--frames', type=int, default=DEFAULT_FRAMES,
                    help='视频抽几帧（默认 %d；超过 8 帧请求体可能过大）'
                    % DEFAULT_FRAMES)
    ap.add_argument('--model', default='',
                    help='覆盖槽位，写成 provider:model')
    ap.add_argument('--slot', default='',
                    help='用哪个槽位的模型（默认：图用 vision，视频用 video）')
    ap.add_argument('--timeout', type=int, default=300, help='超时秒数')
    ap.add_argument('--max-tokens', type=int, default=800,
                    help='输出上限（推理模型要给大一点）')
    ap.add_argument('--retry', type=int, default=1, help='失败重试几次')
    ap.add_argument('--keep-frames', action='store_true',
                    help='保留抽出来的帧，不删临时目录')
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    a = ap.parse_args()

    if not a.image and not a.video:
        print('ERR 至少要给 --image 或 --video', file=sys.stderr)
        return 2

    is_video = bool(a.video)
    slot_name = a.slot or ('video' if is_video else 'vision')

    # 决定模型：显式 > 槽位 > 自动探测/降级
    # （2026-11-27 改：不再假设「一定有本地 ollama」——
    #   别人的电脑不一定有 4090，也不一定装了 ollama）
    try:
        model_spec, model_note = pick_vision_model(
            slot_name, explicit=a.model or None, verbose=not a.json)
    except RuntimeError as e:
        if a.json:
            print(json.dumps({'error': str(e)}, ensure_ascii=False))
        else:
            print('ERR %s' % str(e), file=sys.stderr)
        return 2

    # 准备图片
    images = []
    mime = 'image/png'
    frames_meta = []
    tmp_dir = None

    try:
        if is_video:
            if not a.task:
                a.task = '这段视频里发生了什么？按时间顺序简要描述。'
            frames, dur = extract_frames(a.video, a.frames)
            tmp_dir = os.path.dirname(frames[0][1])
            for t, p in frames:
                images.append(image_to_b64(p))
                frames_meta.append({'at': round(t, 1), 'path': p})
            mime = 'image/png'
            if not a.json:
                print('  抽了 %d 帧（视频 %.1f 秒）' % (len(images), dur))
        else:
            if not a.task:
                a.task = '描述这张图里有什么。'
            for p in a.image:
                images.append(image_to_b64(p))
            mime = mime_of(a.image[0])
            if not a.json:
                print('  %d 张图' % len(images))

        if not a.json:
            print('  模型: %s（%s）' % (model_spec, model_note))
            print('  问题: %s' % a.task[:80])
            print()

        # 调用（带重试）
        last_err = None
        result = None
        for attempt in range(a.retry + 1):
            try:
                result = run_one(model_spec, a.task, images, mime,
                                 a.timeout, a.max_tokens)
                break
            except Exception as e:
                last_err = e
                if attempt < a.retry:
                    if not a.json:
                        print('  第 %d 次失败（%s），重试…'
                              % (attempt + 1, str(e)[:80]))
                    time.sleep(2)

        if result is None:
            raise RuntimeError('调用失败（重试 %d 次）: %s'
                               % (a.retry, str(last_err)[:200]))

        result['slot'] = slot_name
        result['model_note'] = model_note
        result['frames'] = frames_meta
        result['images_count'] = len(images)

        if a.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(result['text'] or '（模型没有输出）')
            print()
            print('  用时 %.1fs   图 %d 张'
                  % (result['seconds'], len(images)))
        return 0

    except Exception as e:
        if a.json:
            print(json.dumps({'error': str(e)[:300]}, ensure_ascii=False))
        else:
            print('ERR %s' % str(e)[:300], file=sys.stderr)
        return 1

    finally:
        # 清理抽帧的临时目录（除非要求保留）
        if tmp_dir and not a.keep_frames:
            try:
                import shutil
                shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass


if __name__ == '__main__':
    sys.exit(main())
