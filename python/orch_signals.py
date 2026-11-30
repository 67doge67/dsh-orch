# -*- coding: utf-8 -*-
r"""orch_signals.py —— 规则抽信号（judge 的地基，不调模型）

为什么有这个（2026-11-28，评估会议的原话）：

    「判断该由模型做还是规则做？分界线是『判断的输入是不是结构化』。」
    「结构化（exit code / 文件扩展名 / test 命令）→ 规则做，模型别碰。」
    「规则快 1000 倍、可测、可回归。」

所以：这个文件只做规则能做的 —— 扫 workdir、抽文件特征、读用户关键词。
它**不调任何模型**，纯本地，毫秒级。

输出格式（评估会议定的）：

    {
      "project_fingerprint": "sha1(关键文件列表)",
      "task_class_hint": "doc_edit",       # 规则从扩展名+关键词猜的
      "has_test_cmd": false,
      "file_exts": [".pptx"],
      "user_keywords": ["改文字", "PPT"],
      "workdir_size": 12,
      "rule_coverage": "partial"           # full / partial / none
    }

`rule_coverage` 是「规则能不能独立给出完整 plan」：
    full    → 规则全包，模型不用介入
    partial → 规则能判一部分，剩下的要问模型
    none    → 规则完全判不了（纯自然语言任务，如「弄好看点」）

用法：
    python orch_signals.py --workdir D:/work --task "帮我改个 PPT"
    python orch_signals.py --workdir D:/work --task "..." --json
"""

import argparse
import hashlib
import json
import os
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')


# ============================================================
# 文件类型 → 任务类别（规则表，可扩展）
# ============================================================

EXT_TO_CLASS = {
    # 文档类
    '.pptx': 'doc_edit', '.ppt': 'doc_edit',
    '.docx': 'doc_edit', '.doc': 'doc_edit',
    '.xlsx': 'data_edit', '.xls': 'data_edit', '.csv': 'data_edit',
    '.pdf': 'doc_edit',
    '.md': 'doc_edit', '.txt': 'doc_edit',
    # 代码类
    '.py': 'code_write', '.js': 'code_write', '.ts': 'code_write',
    '.java': 'code_write', '.go': 'code_write', '.rs': 'code_write',
    '.c': 'code_write', '.cpp': 'code_write', '.h': 'code_write',
    # 前端
    '.html': 'code_write', '.css': 'code_write', '.vue': 'code_write',
    '.jsx': 'code_write', '.tsx': 'code_write',
    # 图片/视频
    '.png': 'image_edit', '.jpg': 'image_edit', '.jpeg': 'image_edit',
    '.gif': 'image_edit', '.webp': 'image_edit', '.svg': 'image_edit',
    '.mp4': 'video_edit', '.mov': 'video_edit', '.avi': 'video_edit',
}

# 关键词 → 任务类别（用户的自然语言）
# 关键词表（2026-11-28 改：从「精确短语」改成「词组组合」）
#
# 为什么改：第一版写的是 '改文字'，但用户说的是「改个 PPT 的**文字**」——
# 中间隔了词，精确匹配就漏了。
# 现在：每组是一个「词袋」，命中其中 1 个词就算这组（但要求 >= 1 个强词或 >= 2 个弱词）
KEYWORD_GROUPS = [
    # (强词, 弱词, 类别)
    (('改文字', '错别字', '排版', '替换'), ('改', '文字', '字数', '格式'), 'doc_edit'),
    (('写代码', '实现', '重构', '修bug', '加功能', '脚本', '程序'), ('代码', '函数', '修', 'bug', '写个'), 'code_write'),
    (('跑测试', '覆盖率', '单元测试'), ('测试', '断言', 'assert'), 'code_review'),
    (('整理', '汇总', '统计', '算一下'), ('表格', '数据', '求和', '统计'), 'data_edit'),
    (('生成图', '配图', '修图', '调亮'), ('画', '图', '图片'), 'image_edit'),
    (('剪辑', '剪一下', '视频'), ('视频', '片段', '剪'), 'video_edit'),
    (('查一下', '搜一下', '调研', '研究'), ('资料', '查', '搜'), 'research'),
    (('随便聊聊', '问一下'), ('是什么', '聊聊', '问'), 'quick_check'),
]

# 常见测试命令（有这些文件 → has_test_cmd）
TEST_MARKERS = (
    'pytest.ini', 'tox.ini', 'setup.cfg', 'pyproject.toml',
    'package.json', 'Cargo.toml', 'go.mod', 'Makefile',
    'jest.config.js', 'vitest.config.ts',
)

# 忽略的目录
SKIP_DIRS = {'.git', 'node_modules', '__pycache__', '.venv', 'venv',
             'dist', 'build', '.idea', '.vscode', '.pytest_cache'}

# 最多扫多少个文件（防止大目录卡住）
MAX_SCAN = 2000


# ============================================================
# 抽信号
# ============================================================

def scan_workdir(workdir, max_scan=MAX_SCAN):
    """扫 workdir，返回 (文件列表, 扩展名统计, 关键文件列表)。"""
    files = []
    ext_count = {}
    keys = []

    if not workdir or not os.path.isdir(workdir):
        return files, ext_count, keys

    n = 0
    for root, dirs, fs in os.walk(workdir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in fs:
            if f.startswith('.'):
                continue
            n += 1
            if n > max_scan:
                break
            files.append(os.path.join(root, f))
            ext = os.path.splitext(f)[1].lower()
            if ext:
                ext_count[ext] = ext_count.get(ext, 0) + 1
            # 关键文件（测试标记）
            if f in TEST_MARKERS:
                keys.append(f)
        if n > max_scan:
            break

    return files, ext_count, keys


def fingerprint(workdir, files):
    """项目指纹：workdir 关键文件的 sha1。

    为什么不用文件内容：太大，而且内容变化频繁。
    用「文件名 + 大小」的组合，足够区分「不同项目」。
    """
    if not files:
        return sha1_str(workdir or '')
    parts = []
    for p in sorted(files)[:200]:       # 最多取 200 个，避免慢
        try:
            rel = os.path.relpath(p, workdir)
            size = os.path.getsize(p)
            parts.append('%s:%d' % (rel, size))
        except Exception:
            continue
    return sha1_str('\n'.join(parts))


def sha1_str(s):
    return hashlib.sha1(s.encode('utf-8', 'replace')).hexdigest()[:16]


def extract_keywords(task, user_hint=''):
    """从任务描述里抽关键词（2026-11-28 改：词袋匹配 + 加权）。

    规则：
      · 命中 1 个强词 → 算这组
      · 命中 >= 2 个弱词 → 算这组
      · 否则不算（避免「改」这种太泛的词单独命中）
    """
    text = ((task or '') + ' ' + (user_hint or '')).lower()
    hits = []
    for strong, weak, cls in KEYWORD_GROUPS:
        s_hit = [w for w in strong if w in text]
        w_hit = [w for w in weak if w in text]
        if s_hit or len(w_hit) >= 2:
            hits.append({
                'class': cls,
                'strong': s_hit[:2],
                'weak': w_hit[:2],
                'weight': 'strong' if s_hit else 'weak',
            })
    return hits


def guess_task_class(task, ext_count, keywords):
    """猜任务类别（规则）。

    优先级：
      ① 用户关键词（最直接：他说「改文字」就是 doc_edit）
      ② 扩展名（他给了一个 .pptx 大概是 doc_edit）
      ③ 都没有 → None（规则判不了）
    """
    # ① 关键词（强词优先）
    if keywords:
        strong = [k for k in keywords if k.get('weight') == 'strong']
        pick = strong[0] if strong else keywords[0]
        return pick['class'], 'user_keyword:%s' % ','.join(
            (pick.get('strong') or pick.get('weak') or [])[:1])

    # ② 扩展名（2026-11-28 改：代码类优先于文档类）
    #
    # 为什么：回归集暴露的 bug ——
    #   「写个脚本读取 Excel 生成报告」，目录里有 .py + .xlsx（各 1 个），
    #   按「文件数最多」排会取到 .xlsx → 判成 data_edit。
    #   但用户说的是「写个脚本」——这是代码任务，Excel 只是输入。
    #
    # 规则：同时有代码文件和文档文件时，代码优先
    #      （纯文档目录里没有代码文件，所以不受影响）
    if ext_count:
        CODE_EXTS = {'.py', '.js', '.ts', '.java', '.go', '.rs',
                     '.c', '.cpp', '.h', '.html', '.css', '.vue',
                     '.jsx', '.tsx'}
        # 先找代码文件
        code_hits = [(e, n) for e, n in ext_count.items() if e in CODE_EXTS]
        if code_hits:
            # ★ 2026-11-30：加扩展名升序作第二排序键，保证结果确定
            top_ext = sorted(code_hits, key=lambda x: (-x[1], x[0]))[0][0]
            return 'code_write', 'file_ext:%s(code_priority)' % top_ext

        # 没有代码文件 → 按文件数最多；数量相同时按扩展名字母序
        #
        # ★ 2026-11-30 修（真正的 bug，不是测试写错）：
        #   原来是 `sorted(ext_count.items(), key=lambda x: -x[1])[0][0]`。
        #   Python 的 sorted 是稳定排序，key 相同时保持**输入顺序**，
        #   而输入顺序来自 ext_count 的插入顺序，
        #   插入顺序又来自 os.walk 的遍历顺序 —— 那是**跨平台不确定的**。
        #
        #   实证（multi-file-doc 用例，fixture 是 a.pptx + b.xlsx 各 1 个）：
        #     os.walk 先给 a.pptx → {'.pptx':1, '.xlsx':1} → doc_edit
        #     os.walk 先给 b.xlsx → {'.xlsx':1, '.pptx':1} → data_edit
        #   于是同一份代码在本机判 doc_edit、在 ubuntu 判 data_edit。
        #   回归集在 windows 全过、ubuntu 挂 1 条，根因就是这里。
        #
        #   修法：数量降序，数量相同则扩展名字母序 —— 结果与遍历顺序无关。
        top_ext = sorted(ext_count.items(), key=lambda x: (-x[1], x[0]))[0][0]
        cls = EXT_TO_CLASS.get(top_ext)
        if cls:
            return cls, 'file_ext:%s' % top_ext

    return None, 'none'


def coverage_of(task_class, has_test_cmd, n_files):
    """规则能覆盖多少。

    full    → 有明确类别 + 有测试命令（验收标准也是现成的）
    partial → 有类别但没测试命令（验收标准要构造）
    none    → 类别都判不出来
    """
    if not task_class:
        return 'none'
    if has_test_cmd:
        return 'full'
    return 'partial'


def extract_signals(task, workdir, user_hint=''):
    """主入口：抽信号（纯规则，毫秒级，不调模型）。"""
    files, ext_count, key_files = scan_workdir(workdir)
    fp = fingerprint(workdir, files)
    keywords = extract_keywords(task, user_hint)
    task_class, class_src = guess_task_class(task, ext_count, keywords)

    has_test = bool(key_files)
    cov = coverage_of(task_class, has_test, len(files))

    return {
        'project_fingerprint': fp,
        'task_class_hint': task_class,
        'task_class_source': class_src,
        'has_test_cmd': has_test,
        'test_markers': key_files[:5],
        'file_exts': sorted(ext_count.keys()),
        'ext_counts': dict(sorted(ext_count.items(), key=lambda x: -x[1])[:8]),
        'user_keywords': [
            {'class': k['class'], 'hits': (k.get('strong') or []) + (k.get('weak') or [])}
            for k in keywords
        ],
        'workdir_size': len(files),
        'rule_coverage': cov,
        'signals_version': 1,
    }


# ============================================================
# CLI
# ============================================================

def main():
    ap = argparse.ArgumentParser(
        description='规则抽信号（judge 的地基，不调模型）')
    ap.add_argument('--task', required=True, help='任务描述')
    ap.add_argument('--workdir', default='', help='工作目录')
    ap.add_argument('--hint', default='', help='用户额外提示')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()

    sig = extract_signals(a.task, a.workdir, a.hint)

    if a.json:
        print(json.dumps(sig, ensure_ascii=False, indent=2))
    else:
        print('=' * 66)
        print(' 信号（规则抽的，没调模型）')
        print('=' * 66)
        print('  项目指纹:   %s' % sig['project_fingerprint'])
        print('  任务类别:   %s（依据：%s）' % (
            sig['task_class_hint'] or '判不出来',
            sig['task_class_source']))
        print('  有测试命令: %s %s' % (
            '是' if sig['has_test_cmd'] else '否',
            ('(' + ', '.join(sig['test_markers']) + ')') if sig['test_markers'] else ''))
        print('  文件扩展名: %s' % (', '.join(sig['file_exts']) or '（空）'))
        kw = sig['user_keywords']
        print('  用户关键词: %s' % (
            ', '.join('%s(%s)' % (k['class'], '/'.join(k['hits']))
                      for k in kw) if kw else '（无）'))
        print('  文件数:     %d' % sig['workdir_size'])
        print()
        print('  规则覆盖率: %s' % sig['rule_coverage'])
        if sig['rule_coverage'] == 'full':
            print('    → 规则能全包，模型不用介入')
        elif sig['rule_coverage'] == 'partial':
            print('    → 类别有了，但验收标准要构造（或问模型）')
        else:
            print('    → 规则判不了，要问模型')

    return 0


if __name__ == '__main__':
    sys.exit(main())
