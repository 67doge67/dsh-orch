# -*- coding: utf-8 -*-
"""画面文字自动提取：抽帧 → 本地 OCR → 过滤 → [{at, text}]

为什么要有它
  「三路对齐」里，旁白和画面格都能自动化，只有「画面文字」那一路
  以前要人看截图手抄。本机有 rapidocr_onnxruntime（纯 CPU），可以补上。

过滤掉什么（这些是噪声，不是内容）
  · 水印/角标：bilibili、UP 主名字（可在 --drop 里追加）
  · 太短的：单字或两字（多半是角标残片）
  · 置信度低的：< 0.5
  · 数字串太长的：时间码、播放量

用法
  python cell_text_ocr.py <video> [--step 8] [--drop "五九次平方差,bilibili"]
  python cell_text_ocr.py <video> --cells cells.json   # 按画面格中心抽帧
"""
import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

FFMPEG = r'C:\Users\10069\.dsh\tools\ffmpeg\bin\ffmpeg.exe'
# ★ 2026-12-01：别用 FFMPEG.replace('ffmpeg','ffprobe') ——
#   路径 ...\tools\ffmpeg\bin\ffmpeg.exe 里有两个 "ffmpeg"，
#   str.replace 只换第一个会拼出不存在的路径。只换文件名。
FFPROBE = os.path.join(os.path.dirname(FFMPEG),
                       'ffprobe.exe' if os.name == 'nt' else 'ffprobe')
DEFAULT_DROP = ['bilibili', '哔哩哔哩', '播放', '弹幕', '订阅', '关注',
                'AA', 'HD', 'P1', 'P2']


def extract_frames(video, times, outdir):
    """按给定时间点各抽一帧，返回 [(t, 图片路径)]。"""
    os.makedirs(outdir, exist_ok=True)
    out = []
    for i, t in enumerate(times):
        dst = os.path.join(outdir, 'f%04d.jpg' % i)
        cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error',
               '-ss', '%.3f' % t, '-i', video, '-frames:v', '1',
               '-q:v', '3', '-y', dst]
        try:
            subprocess.run(cmd, capture_output=True, timeout=120)
        except Exception:
            continue
        if os.path.exists(dst) and os.path.getsize(dst) > 1000:
            out.append((t, dst))
    return out


def looks_like_noise(text, drops):
    t = text.strip()
    if len(t) <= 1:
        return True
    low = t.lower()
    for d in drops:
        if d and d.lower() in low:
            return True
    # 纯数字 / 时间码 / 播放量
    if re.fullmatch(r'[\d:.,%/\-\s]+', t):
        return True
    if re.search(r'\d{2}:\d{2}', t):
        return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('--step', type=float, default=8.0,
                    help='每隔多少秒抽一帧（默认 8）')
    ap.add_argument('--cells', default='', help='按画面格中心抽帧（给了就忽略 --step）')
    ap.add_argument('--drop', default='', help='额外要过滤的词，逗号分隔')
    ap.add_argument('--min-conf', type=float, default=0.5)
    ap.add_argument('--out', default='')
    args = ap.parse_args()

    if not os.path.exists(args.video):
        print('视频不存在:', args.video)
        return 1

    drops = list(DEFAULT_DROP) + [x.strip() for x in args.drop.split(',') if x.strip()]

    # ---- 决定抽哪些时刻 ----
    if args.cells:
        d = json.loads(io.open(args.cells, encoding='utf-8').read())
        cells = d.get('cells', d) if isinstance(d, dict) else d
        times = [round((float(c['start']) + float(c['end'])) / 2, 2)
                 for c in cells if c.get('start') is not None]
        print('按 %d 个画面格的中心抽帧' % len(times))
    else:
        # 时长
        dur = 300.0
        try:
            r = subprocess.run([FFPROBE, '-v', 'error', '-show_entries',
                                'format=duration', '-of', 'csv=p=0', args.video],
                               capture_output=True, timeout=60)
            value = float(r.stdout.decode('utf-8', 'replace').strip())
            if value > 0:
                dur = value
            else:
                print('时长读出来是 %s，按 300 秒处理' % value)
        except Exception as e:
            print('读不到时长（%s），按 300 秒处理' % str(e)[:60])
        times = [round(x, 2) for x in frange(0, dur, args.step)]
        print('时长 %.1fs，每 %.1fs 抽一帧 → %d 帧' % (dur, args.step, len(times)))

    tmpdir = tempfile.mkdtemp(prefix='ocr-')
    try:
        frames = extract_frames(args.video, times, tmpdir)
        print('实际抽到 %d 帧，开始 OCR …' % len(frames))

        from rapidocr_onnxruntime import RapidOCR
        ocr = RapidOCR()

        items = []
        for t, path in frames:
            try:
                res, _ = ocr(path)
            except Exception as e:
                print('  %.1fs OCR 失败：%s' % (t, str(e)[:60]))
                continue
            kept = []
            for row in (res or []):
                txt = str(row[1]).strip()
                try:
                    conf = float(row[2])
                except Exception:
                    conf = 0.0
                if conf < args.min_conf:
                    continue
                if looks_like_noise(txt, drops):
                    continue
                kept.append(txt)
            if kept:
                # 同一帧内去重，保留顺序
                seen = []
                for k in kept:
                    if k not in seen:
                        seen.append(k)
                items.append({'at': t, 'text': ' / '.join(seen)})
                print('  %.1fs  %s' % (t, ' / '.join(seen))[:160])

        out = args.out or 'onscreen-auto.json'
        io.open(out, 'w', encoding='utf-8').write(
            json.dumps(items, ensure_ascii=False, indent=2))
        print('\n有字的帧 %d / %d' % (len(items), len(frames)))
        print('已写：%s' % out)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return 0


def frange(start, stop, step):
    x = start
    while x < stop:
        yield x
        x += step


if __name__ == '__main__':
    sys.exit(main())
