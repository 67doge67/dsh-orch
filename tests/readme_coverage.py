# -*- coding: utf-8 -*-
"""readme_coverage.py —— 检查「做了但 README 没写」的东西

★ 用户的原话（2026-11-29）：
  「我们做过的改进挺多的。因为之前我们也经过了多家 AI 的评估，
    基本上我们都进行了改进。但可能 README 里面没有全写。」

★ 这个脚本做什么：
  机械地扫出「仓库里有、但 README 没提」的东西，分三类：
    ① 根目录的 .py 脚本
    ② docs/ 里的重要文档
    ③ 关键功能关键词（从代码里提取的）

★ 输出：一个「缺什么」的清单，不是模糊印象。
"""
import io
import os
import re
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
ORCH = os.path.join(os.path.expanduser('~'), 'Documents',
                    'deepseek-harness', 'default-workspace',
                    'packages', 'dsh-orch')

readme = io.open(os.path.join(ORCH, 'README.md'),
                 encoding='utf-8').read()

print('=' * 78)
print('  README 覆盖率体检')
print('=' * 78)
print()

# ============================================================
# ① 根目录的 .py 脚本
# ============================================================
print('=== ① 根目录的脚本（README 有提吗）===')
print()
missing_scripts = []
for f in sorted(os.listdir(ORCH)):
    if not f.endswith('.py'):
        continue
    stem = f[:-3]
    mentioned = (stem in readme) or (f in readme)
    mark = '✓' if mentioned else '★ 没提'
    sz = os.path.getsize(os.path.join(ORCH, f))
    print('  %-28s %-8s %6d 字节' % (f, mark, sz))
    if not mentioned:
        missing_scripts.append(f)
print()

# ============================================================
# ② python/ 下的脚本
# ============================================================
print('=== ② python/ 下的脚本 ===')
print()
py_dir = os.path.join(ORCH, 'python')
missing_py = []
if os.path.isdir(py_dir):
    for f in sorted(os.listdir(py_dir)):
        if not f.endswith('.py'):
            continue
        stem = f[:-3]
        mentioned = (stem in readme) or (f in readme)
        if not mentioned:
            missing_py.append(f)
    print('  python/ 共 %d 个 .py，README 没提 %d 个:'
          % (len([f for f in os.listdir(py_dir) if f.endswith('.py')]),
             len(missing_py)))
    for f in missing_py:
        sz = os.path.getsize(os.path.join(py_dir, f))
        print('    %-26s %6d 字节' % (f, sz))
print()

# ============================================================
# ③ docs/ 里的文档
# ============================================================
print('=== ③ docs/ 里的文档（README 有链接吗）===')
print()
docs_dir = os.path.join(ORCH, 'docs')
missing_docs = []
if os.path.isdir(docs_dir):
    for f in sorted(os.listdir(docs_dir)):
        if not f.endswith('.md'):
            continue
        mentioned = (f in readme) or (f[:-3] in readme)
        if not mentioned:
            missing_docs.append(f)
    total = len([f for f in os.listdir(docs_dir) if f.endswith('.md')])
    print('  docs/ 共 %d 个 md，README 没链接 %d 个:'
          % (total, len(missing_docs)))
    for f in missing_docs:
        sz = os.path.getsize(os.path.join(docs_dir, f))
        print('    %-32s %6d 字节' % (f, sz))
print()

# ============================================================
# ④ 关键功能关键词
# ============================================================
print('=== ④ 关键功能（README 有提吗）===')
print()
FEATURES = [
    ('三态语义', ['verified_pass', '三态']),
    ('验收器隔离', ['verify_isolation', 'workdir 外']),
    ('验收脚本自检（突变测试）', ['verify_selfcheck', '突变']),
    ('验收模板生成', ['makecheck']),
    ('async 派活', ['async']),
    ('继承历史', ['inherit']),
    ('上下文裁剪', ['裁剪']),
    ('有界读取', ['400 行', '只读 400']),
    ('grep 工具', ['grep']),
    ('结果存档', ['read_result', '存档']),
    ('评审预算', ['ARTIFACT_BUDGET', '评审预算']),
    ('相关片段', ['pick_relevant', '相关片段']),
    ('Token 统计', ['orch_cost', 'Token 统计']),
    ('面板', ['orch_panel', '面板']),
    ('面板三个按钮', ['问主模型', '继续做']),
    ('任务卡链接', ['/request']),
    ('编号用法', ['编号']),
    ('重启脚本', ['restart_panel']),
    ('并发锁', ['_file_lock', '文件锁']),
    ('状态写入者', ['written_by', 'who_wrote']),
    ('模型注册表', ['orch_models']),
    ('路由推荐', ['orch_route']),
    ('看图', ['orch_vision']),
    ('多模型对比', ['orch_many']),
    ('A/B 迭代', ['orch_review']),
    ('检查器', ['orch_check', 'pipeline']),
    ('体检', ['orch_doctor']),
    ('UI 冒烟', ['orch_ui_smoke']),
    ('打包检查', ['verify-package']),
    ('实时检查', ['orch_live']),
]
missing_feat = []
for name, kws in FEATURES:
    hit = any(k in readme for k in kws)
    mark = '✓' if hit else '★ 没提'
    print('  %-30s %s' % (name, mark))
    if not hit:
        missing_feat.append(name)
print()

# ============================================================
# 汇总
# ============================================================
print('=' * 78)
print('  汇总：README 缺什么')
print('=' * 78)
print()
print('  ① 根目录脚本没提:   %d 个 %s'
      % (len(missing_scripts),
         '（' + ', '.join(missing_scripts[:4]) + '）' if missing_scripts else ''))
print('  ② python/ 脚本没提:  %d 个' % len(missing_py))
if missing_py:
    print('     %s' % ', '.join(missing_py[:8]))
print('  ③ docs/ 文档没链:    %d 个' % len(missing_docs))
print('  ④ 关键功能没提:      %d 个' % len(missing_feat))
if missing_feat:
    print('     %s' % ', '.join(missing_feat))
print()
total_missing = len(missing_scripts) + len(missing_feat)
print('  ★ 优先补这两个（面子上最显眼的）：')
print('     根目录脚本 %d 个 + 关键功能 %d 个' % (len(missing_scripts), len(missing_feat)))
