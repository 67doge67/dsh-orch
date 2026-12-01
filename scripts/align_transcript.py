# -*- coding: utf-8 -*-
"""音画对齐 · 第一步：把视频转成「带时间戳的逐句」

为什么需要它
  video_storyboard 已经做了 ASR，但它把连续说话合并成了 L1/L2 这样的大段
  （23 个 cell 共用一句），逐句时间不落盘。
  结果就是「第 7 格 → L1」这种引用，你还得自己去 L1 里找那句话。

  这一步补上逐句时间：输出 [{start, end, text}, ...]，
  下一步再和 cell 的时间范围求交集。

用法
  python align_transcript.py <video.mp4> [--model small|medium] [--out x.json]
"""
import argparse
import io
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding='utf-8', errors='replace')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('--model', default='small', choices=['small', 'medium'])
    ap.add_argument('--device', default='auto', choices=['auto', 'cuda', 'cpu'])
    ap.add_argument('--out', default='')
    args = ap.parse_args()

    if not os.path.exists(args.video):
        print('视频不存在:', args.video)
        return 1

    from faster_whisper import WhisperModel

    # 2026-12-01：本机 CUDA 缺 cublas64_12.dll（跟 watch-along README 记的同一个毛病），
    #   cuda 模式会 RuntimeError。所以 auto 先试 cuda，失败就退回 cpu/int8。
    def load(dev):
        if dev == 'cuda':
            return WhisperModel(args.model, device='cuda', compute_type='float16')
        return WhisperModel(args.model, device='cpu', compute_type='int8')

    t0 = time.time()
    model = None
    if args.device == 'auto':
        try:
            print('尝试 CUDA …', flush=True)
            model = load('cuda')
            print('  CUDA 加载成功（%.1fs）' % (time.time() - t0), flush=True)
        except Exception as e:
            print('  CUDA 不可用（%s），退回 CPU' % str(e)[:80], flush=True)
    if model is None:
        print('加载模型 %s (CPU/int8) …' % args.model, flush=True)
        model = load(args.device if args.device != 'auto' else 'cpu')
        print('  加载耗时 %.1fs' % (time.time() - t0), flush=True)

    t1 = time.time()
    print('转写中 …', flush=True)
    # ★ 2026-12-01 踩到的坑：CUDA 能**加载**模型，但一 encode 就报
    #   cublas64_12.dll not found。所以只在加载阶段包 try 是不够的，
    #   真正的失败点在生成第一帧编码时。这里把转写也包进去，失败换 CPU 重来。
    def run(model_):
        segs, info_ = model_.transcribe(
            args.video, language='zh', vad_filter=True,
            vad_parameters={'min_silence_duration_ms': 300})
        return list(segs), info_

    try:
        rows_segs, info = run(model)
    except RuntimeError as e:
        if args.device == 'auto' and 'cublas' in str(e).lower():
            print('  转写时 CUDA 失败（%s），换 CPU 重来' % str(e)[:60], flush=True)
            model = load('cpu')
            rows_segs, info = run(model)
        else:
            raise
    print('  检测语言 %s（置信 %.2f），音频时长 %.1fs'
          % (info.language, info.language_probability, info.duration), flush=True)

    rows = []
    for seg in rows_segs:
        txt = (seg.text or '').strip()
        if not txt:
            continue
        rows.append({'start': round(seg.start, 2), 'end': round(seg.end, 2),
                     'text': txt})
        print('  [%s → %s] %s' % (fmt(seg.start), fmt(seg.end), txt), flush=True)

    print('\n共 %d 句，转写耗时 %.1fs' % (len(rows), time.time() - t1))

    out = args.out or os.path.splitext(args.video)[0] + '.segments.json'
    with io.open(out, 'w', encoding='utf-8') as f:
        json.dump({'video': args.video, 'model': args.model,
                   'duration': round(info.duration, 2),
                   'segments': rows}, f, ensure_ascii=False, indent=2)
    print('已写：%s' % out)
    return 0


def fmt(sec):
    m, s = divmod(float(sec), 60)
    return '%02d:%05.2f' % (int(m), s)


if __name__ == '__main__':
    sys.exit(main())
