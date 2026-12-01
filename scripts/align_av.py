# -*- coding: utf-8 -*-
"""音画对齐 · 第二步：把「画面格」和「逐句台词」按时间合成一条线

输入
  --segments   align_transcript.py 产出的 segments.json
  --cells      画面格的时间范围，两种来源都行：
                 a) storyboard 输出里的 "cell N = 00:00.00-00:04.60 ..." 那几行（存成文本）
                 b) JSON：[{"n":1,"start":0.0,"end":4.6}, ...]

输出
  一份 markdown：每一格 → 它覆盖到的台词（可能 0 句，可能好几句）
  以及反向索引：每一句 → 落在哪一格

为什么值得做
  storyboard 给的是「cell 7 → L1」，而 L1 是 23 个格共用的一大段。
  这里把粒度压到句：哪句话是在哪一格说的，一眼看到。

用法
  python align_av.py --segments x.segments.json --cells cells.txt
  python align_av.py --segments x.segments.json --cells cells.json --out 对齐.md
"""
import argparse
import io
import json
import re
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')


CELL_LINE = re.compile(
    r'cell\s+(\d+)\s*=\s*(\d{1,2}):(\d{2}(?:\.\d+)?)\s*-\s*(\d{1,2}):(\d{2}(?:\.\d+)?)')


def to_sec(m, s):
    return int(m) * 60 + float(s)


def parse_cells(path):
    """从文本或 JSON 里读出 [{n, start, end}]。"""
    raw = io.open(path, encoding='utf-8', errors='replace').read()
    text = raw.strip()
    if text.startswith('[') or text.startswith('{'):
        data = json.loads(text)
        items = data if isinstance(data, list) else data.get('cells', [])
        out = []
        for it in items:
            n = it.get('n') or it.get('cell')
            s = it.get('start')
            e = it.get('end')
            if n is not None and s is not None and e is not None:
                out.append({'n': int(n), 'start': float(s), 'end': float(e)})
        return out
    out = []
    for m in CELL_LINE.finditer(raw):
        out.append({'n': int(m.group(1)),
                    'start': to_sec(m.group(2), m.group(3)),
                    'end': to_sec(m.group(4), m.group(5))})
    return out


def overlap(a0, a1, b0, b1):
    """两段重叠的秒数（负数表示不重叠）。"""
    return min(a1, b1) - max(a0, b0)


def fmt(sec):
    m, s = divmod(float(sec), 60)
    return '%02d:%05.2f' % (int(m), s)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--segments', required=True)
    ap.add_argument('--cells', required=True)
    ap.add_argument('--out', default='')
    ap.add_argument('--min-overlap', type=float, default=0.15,
                    help='重叠少于这么多秒就不算（默认 0.15）')
    args = ap.parse_args()

    seg_data = json.loads(io.open(args.segments, encoding='utf-8').read())
    segs = seg_data.get('segments', [])
    cells = parse_cells(args.cells)

    if not segs:
        print('没有台词段（视频可能没人说话）')
    if not cells:
        print('没解析到任何 cell —— 检查 --cells 给的文件格式')
        return 1

    print('台词 %d 句 · 画面格 %d 个\n' % (len(segs), len(cells)))

    # ---- 每格覆盖到哪些句子 ----
    by_cell = []
    for c in cells:
        hit = []
        for s in segs:
            ov = overlap(c['start'], c['end'], s['start'], s['end'])
            if ov >= args.min_overlap:
                hit.append(s)
        by_cell.append((c, hit))

    # ---- 每句落在哪些格 ----
    by_seg = []
    for s in segs:
        lands = [c['n'] for c in cells
                 if overlap(c['start'], c['end'], s['start'], s['end']) >= args.min_overlap]
        by_seg.append((s, lands))

    lines = ['# 音画对齐表', '']
    lines.append('> 台词 %d 句 · 画面格 %d 个' % (len(segs), len(cells)))
    lines.append('')
    lines.append('## 按画面格看')
    lines.append('')
    lines.append('| 格 | 时间 | 台词 |')
    lines.append('|---|---|---|')
    empty = 0
    for c, hit in by_cell:
        if hit:
            txt = '<br>'.join('%s %s' % (fmt(s['start']), s['text']) for s in hit)
        else:
            txt = '（这一格没有说话）'
            empty += 1
        lines.append('| %d | %s–%s | %s |'
                     % (c['n'], fmt(c['start']), fmt(c['end']), txt))
    lines.append('')
    lines.append('## 按台词看')
    lines.append('')
    lines.append('| 时间 | 台词 | 落在哪几格 |')
    lines.append('|---|---|---|')
    for s, lands in by_seg:
        lines.append('| %s–%s | %s | %s |'
                     % (fmt(s['start']), fmt(s['end']), s['text'],
                        ', '.join(str(n) for n in lands) if lands else '（无对应格）'))
    lines.append('')
    lines.append('## 统计')
    lines.append('')
    lines.append('- 没有说话的画面格：%d / %d' % (empty, len(cells)))
    no_cell = sum(1 for _, lands in by_seg if not lands)
    lines.append('- 找不到对应格的台词：%d / %d' % (no_cell, len(segs)))

    body = '\n'.join(lines)
    out = args.out or 'align.md'
    io.open(out, 'w', encoding='utf-8').write(body)
    print(body[:2500])
    print('\n已写：%s' % out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
