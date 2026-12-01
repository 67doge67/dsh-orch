# -*- coding: utf-8 -*-
"""从视频算画面格（cell）—— 不依赖 storyboard 的缓存

为什么需要它
  video_storyboard 会把 cells 写进 ~/.dsh 之外的一个缓存
  （%LOCALAPPDATA%\\dsh-video-storyboard\\cache\\cells.json，按视频路径索引，只留 12 条），
  但**只有在真正出图时**才写；textOnly 模式不写。
  所以「只想拿时间轴、不看图」的时候，cells 拿不到 —— 得手动存。

  cells 的本质就是「场景切换点」，ffmpeg 自己就能算，不用花图像 token。

阈值说明
  ffmpeg 的 scene 分数是 0~1。实测这个片：
    0.30 → 85 个切点（太密，等于每 2 秒一切）
    0.45 → 24 个（跟 storyboard 报的 34 个同一量级）
    0.55 → 12 个
  默认 0.45，按片子密度调（快剪的片子可以降到 0.35）。

用法
  python cell_detect.py <video> [--threshold 0.45] [--out cells.txt]
  python cell_detect.py <video> --json          # 直接输出 JSON 给 align_three.py
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

FFMPEG_CANDIDATES = [
    r'C:\Users\10069\.dsh\tools\ffmpeg\bin\ffmpeg.exe',
    'ffmpeg',
]
PTS = re.compile(r'pts_time:\s*([0-9.]+)')


def find_ffmpeg():
    for c in FFMPEG_CANDIDATES:
        if c == 'ffmpeg' or os.path.exists(c):
            return c
    return 'ffmpeg'


def find_ffprobe():
    """找 ffprobe。

    ★ 2026-12-01：原来写的是 find_ffmpeg().replace('ffmpeg', 'ffprobe')，
      但路径是 ...\\tools\\ffmpeg\\bin\\ffmpeg.exe —— 里面有两个 "ffmpeg"
      （目录名 + 文件名），str.replace 默认只换第一个，结果拼成
      ...\\tools\\ffprobe\\bin\\ffmpeg.exe，那个路径不存在，于是"时长未知"。
      现在改成只换文件名部分。
    """
    ff = find_ffmpeg()
    if ff == 'ffmpeg':
        return 'ffprobe'
    d = os.path.dirname(ff)
    name = 'ffprobe.exe' if os.name == 'nt' else 'ffprobe'
    cand = os.path.join(d, name)
    return cand if os.path.exists(cand) else 'ffprobe'


def probe_duration(video):
    """读时长（秒）；读不到返回 None。"""
    try:
        r = subprocess.run([find_ffprobe(), '-v', 'error', '-show_entries',
                            'format=duration', '-of', 'csv=p=0', video],
                           capture_output=True, timeout=60)
        return float(r.stdout.decode('utf-8', 'replace').strip())
    except Exception:
        return None


def detect(video, threshold):
    ff = find_ffmpeg()
    cmd = [ff, '-hide_banner', '-nostats', '-i', video,
           '-filter:v', "select='gt(scene,%s)',showinfo" % threshold,
           '-an', '-f', 'null', '-']
    p = subprocess.run(cmd, capture_output=True, timeout=900)
    text = (p.stderr or b'').decode('utf-8', 'replace')
    times = [float(m.group(1)) for m in PTS.finditer(text)]
    return sorted(set(times))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('--threshold', type=float, default=0.45)
    ap.add_argument('--json', action='store_true', help='输出 JSON 而不是文本')
    ap.add_argument('--out', default='')
    args = ap.parse_args()

    if not os.path.exists(args.video):
        print('视频不存在:', args.video)
        return 1

    # 时长
    dur = probe_duration(args.video)

    cuts = detect(args.video, args.threshold)
    # 边界：开头和结尾各补一个
    bounds = sorted(set([0.0] + cuts + ([dur] if dur else [])))
    cells = []
    for i in range(len(bounds) - 1):
        a, b = bounds[i], bounds[i + 1]
        if b - a < 0.05:          # 太短的丢掉（跟 storyboard 的最小格一致）
            continue
        cells.append({'n': len(cells) + 1,
                      'start': round(a, 2), 'end': round(b, 2)})

    print('视频时长 %s' % ('%.2fs' % dur if dur else '未知'))
    print('切点 %d 个（阈值 %s）→ 画面格 %d 个'
          % (len(cuts), args.threshold, len(cells)))
    if cells:
        avg = (cells[-1]['end'] - cells[0]['start']) / len(cells)
        print('平均每格 %.2f 秒' % avg)

    out = args.out or (os.path.splitext(args.video)[0] + '.cells.json')
    if args.json:
        io.open(out, 'w', encoding='utf-8').write(
            json.dumps({'video': args.video, 'threshold': args.threshold,
                        'duration': dur, 'cells': cells},
                       ensure_ascii=False, indent=2))
        print('已写 JSON：%s' % out)
    else:
        lines = []
        for c in cells:
            lines.append('cell %d = %s-%s'
                         % (c['n'], fmt(c['start']), fmt(c['end'])))
        body = '\n'.join(lines) + '\n'
        io.open(out, 'w', encoding='utf-8').write(body)
        print('已写文本：%s' % out)
        print(body[:600])
    return 0


def fmt(sec):
    m, s = divmod(float(sec), 60)
    return '%02d:%05.2f' % (int(m), s)


if __name__ == '__main__':
    sys.exit(main())
