# -*- coding: utf-8 -*-
"""orch_task_template.py —— 派活时的任务描述模板（极简，三行）

★ 为什么有这个东西（主审的亲口观察）：

  「token 上的压力我几乎感觉不到 —— 省了是好事，但不是我选不选它的理由。
    真正的压力是**把活说清楚**，这跟框架没关系，是外包本身的成本。
    所以如果只让我改一件事，我不会改 token，会改**『派活时那句任务描述有没有模板』**。」

★ SOL 的补充判断：

  「准，至少对这位主持人准。token 是系统成本，表达需求和确认结果才是人的认知成本。
    但『跟框架没关系』说得太绝对：框架不能替人决定目标，却可以减少重复说明。」

  它给的模板只有三项：
    目标：最后要变成什么？
    边界：哪些不能改？（可省略）
    验收：看见什么算完成？

  「允许一句话派活，由框架整理；只追问会改变执行方向的缺口。
    不要求填表，不重复填写已有上下文，不擅自补出验收标准。
    **做成辅助，不做成新闸门。**」

★ 所以这个脚本只做一件事：**打印那三行**。不是表单，不是校验，不是必填项。

★ 用法：
    python orch_task_template.py            # 打印模板
    python orch_task_template.py --help     # 同上
"""
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

TEMPLATE = '''目标：最后要变成什么？
边界：哪些不能改？（可省略）
验收：看见什么算完成？'''

SAMPLE = '''目标：把 calc.py 的 add 改成支持负数
边界：只改 add，不要动 multiply
验收：python check.py 返回 0'''

if __name__ == '__main__':
    print()
    print('  派活时写这三行就够（不用填表，一句话也行）：')
    print()
    for line in TEMPLATE.split('\n'):
        print('    %s' % line)
    print()
    print('  例子：')
    print()
    for line in SAMPLE.split('\n'):
        print('    %s' % line)
    print()
    print('  ★ 三行的作用：')
    print('    目标 —— 决定「做什么」')
    print('    边界 —— 决定「别碰什么」（可省）')
    print('    验收 —— 决定「怎么算完」（这条最关键，它同时是你的验收命令）')
    print()
