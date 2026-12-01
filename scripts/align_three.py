# -*- coding: utf-8 -*-
"""三路对齐：旁白（ASR）+ 画面文字（OCR/看图）+ 画面格

为什么是「三路」而不是两路
  视频里的信息其实分三份：
    ① 人说的话   —— ASR 拿得到，带句子边界
    ② 画面上印的字 —— OCR / 看图拿得到，离散的几个时刻
    ③ 画面本身变了 —— storyboard 的 cell，带镜头边界
  只对齐 ① 和 ③ 会漏掉「屏幕上的字」；而很多视频（教程、梗视频、游戏）
  关键信息全在字上。所以这里三路一起排。

输入
  --segments   align_transcript.py 的产物（逐句台词）
  --onscreen   画面文字 JSON：[{"at": 秒, "text": "..."}, ...]
  --cells      （可选）画面格时间，文本或 JSON

输出
  一份按时间排列的 markdown：每一小段 → 此刻在说什么 / 写着什么 / 是第几格

用法
  python align_three.py --segments a.json --onscreen b.json [--cells c.txt]
"""
import argparse
import io
import json
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')


def fmt(sec):
    m, s = divmod(float(sec), 60)
    return '%02d:%05.2f' % (int(m), s)


def load_segments(p):
    d = json.loads(io.open(p, encoding='utf-8').read())
    return d.get('segments', []) if isinstance(d, dict) else d


def load_onscreen(p):
    if not p:
        return []
    d = json.loads(io.open(p, encoding='utf-8').read())
    return d if isinstance(d, list) else d.get('items', [])


def load_cells(p):
    if not p:
        return []
    import re
    raw = io.open(p, encoding='utf-8', errors='replace').read()
    t = raw.strip()
    if t.startswith('[') or t.startswith('{'):
        d = json.loads(t)
        items = d if isinstance(d, list) else d.get('cells', [])
        return [{'n': int(x.get('n') or x.get('cell')),
                 'start': float(x['start']), 'end': float(x['end'])}
                for x in items if x.get('start') is not None]
    pat = re.compile(r'cell\s+(\d+)\s*=\s*(\d{1,2}):(\d{2}(?:\.\d+)?)\s*-\s*(\d{1,2}):(\d{2}(?:\.\d+)?)')
    out = []
    for m in pat.finditer(raw):
        out.append({'n': int(m.group(1)),
                    'start': int(m.group(2)) * 60 + float(m.group(3)),
                    'end': int(m.group(4)) * 60 + float(m.group(5))})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--segments', required=True)
    ap.add_argument('--onscreen', default='')
    ap.add_argument('--cells', default='')
    ap.add_argument('--out', default='三路对齐.md')
    ap.add_argument('--step', type=float, default=6.0,
                    help='按多少秒分段（默认 6 秒）')
    ap.add_argument('--hallucination-run', type=int, default=4,
                    help='同一句连续占这么多窗口以上，标为疑似幻觉（默认 4）')
    ap.add_argument('--drop-hallucination', action='store_true',
                    help='疑似幻觉的旁白直接不显示（默认只标记）')
    args = ap.parse_args()

    segs = load_segments(args.segments)
    texts = load_onscreen(args.onscreen)
    cells = load_cells(args.cells)

    dur = max([s['end'] for s in segs] + [t['at'] for t in texts]
              + [c['end'] for c in cells] + [1.0])
    n_win = int(dur // args.step) + 1

    lines = ['# 三路对齐', '',
             '> 旁白 %d 句 · 画面文字 %d 条 · 画面格 %d 个 · 窗口 %.0f 秒 · 总长 %s'
             % (len(segs), len(texts), len(cells), args.step, fmt(dur)), '',
             '| 时间段 | 旁白 | 画面文字 | 格 |',
             '|---|---|---|---|']

    # 2026-12-01 加（主人提的）：相邻窗口内容相同时合并成 ×N。
    #   动机：ASR 幻觉会让同一句挂十几个窗口（「放大放」占了 57 秒 = 12 个窗口），
    #   把表撑得没法看。合并后既短又能一眼看出「这句挂了多久」。
    #   ★ 只合并「相邻且完全相同」的窗口；「最终最终最终」这种句内重复不碰。
    rows = []          # [(t0, t1, said_str, text_str, cell_str)]
    stat_silent = 0
    stat_notext = 0
    for i in range(n_win):
        t0 = i * args.step
        t1 = min(t0 + args.step, dur)
        said = [s for s in segs
                if min(t1, s['end']) - max(t0, s['start']) >= 0.3]
        shown = [t for t in texts if t0 <= float(t['at']) < t1]
        cells_here = [c['n'] for c in cells
                      if min(t1, c['end']) - max(t0, c['start']) >= 0.15]

        if not said:
            stat_silent += 1
        if not shown:
            stat_notext += 1

        col_said = '<br>'.join('「%s」' % s['text'] for s in said)
        col_text = '<br>'.join(t['text'] for t in shown)
        col_cell = ', '.join(str(n) for n in cells_here)

        if rows and rows[-1][2] == col_said and rows[-1][3] == col_text:
            # 两列都跟上一条相同 → 整行合并
            rows[-1][1] = t1
            rows[-1][5] += 1
        else:
            rows.append([t0, t1, col_said, col_text, col_cell, 1])

    # 2026-12-01 改：逐列压缩。
    #   上一版要求「旁白和画面文字都相同」才合并，结果「放大放」挂了 12 个窗口
    #   也没合 —— 因为那 12 个窗口的画面文字一直在变。
    #   现在两列各自独立压缩：某列连续 N 行相同，从第 2 行起写成 ↑ ×N。
    def compress(col_idx):
        """返回 (每行该列要显示的文字, 每行的重复计数)。"""
        out = []
        prev = None
        run = 0
        for r in rows:
            val = r[col_idx]
            if val and val == prev:
                run += 1
                out.append((val, run, True))     # 第三项：是不是接续行
            else:
                prev = val
                run = 1
                out.append((val, run, False))
        return out

    said_col = compress(2)
    text_col = compress(3)

    for r, (sv, sn, s_cont), (tv, tn, t_cont) in zip(rows, said_col, text_col):
        span, count = r[1] - r[0], r[5]

        # 旁白列
        hallu = sn >= args.hallucination_run      # 连续占了太多窗口 → 疑似幻觉
        if s_cont:
            col_said = '↑ ×%d' % sn           # 接续行：只标计数，不重复正文
        elif sn > 1:
            col_said = sv + ' ×%d' % sn        # 合并整行的首行：标总数
        else:
            col_said = sv or '—'

        # 2026-12-01 加：同一句连续占 N 个窗口 = 这段时间大概没人在说话
        #   （BGM / 音效段，whisper 硬猜出一两个字然后一直挂着）。
        #   判据来自实测：真人一分钟内不会只说两个字。
        if hallu and sv:
            if args.drop_hallucination:
                col_said = '（疑似无人说话，已隐藏 ×%d）' % sn
            else:
                col_said += ' ⚠疑似无人说话'

        # 画面文字列
        if t_cont:
            col_text = '↑ ×%d' % tn
        elif tn > 1:
            col_text = tv + ' ×%d' % tn
        else:
            col_text = tv or '—'

        col_cell = r[4] or '—'
        if not r[2] and not r[3] and count > 1:
            col_said = '（静默）×%d' % count

        lines.append('| %s–%s | %s | %s | %s |'
                     % (fmt(r[0]), fmt(r[1]), col_said, col_text, col_cell))

    lines += ['', '## 统计', '',
              '- 没有旁白的窗口：%d / %d' % (stat_silent, n_win),
              '- 没有画面文字的窗口：%d / %d' % (stat_notext, n_win)]
    if not cells:
        lines.append('- 画面格：没提供（--cells 省略了）')

    body = '\n'.join(lines)
    io.open(args.out, 'w', encoding='utf-8').write(body)
    print(body[:3000])
    print('\n已写：%s' % args.out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
