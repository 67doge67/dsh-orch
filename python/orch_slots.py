# -*- coding: utf-8 -*-
r"""orch_slots.py —— 兼容层（2026-11-27 改为转发给 orch_config）

为什么改成兼容层：
    原来这个文件有自己的 DEFAULTS（只认 gatekeeper / triage），
    和 orch_config.py 的两套默认值并存 —— Astra 在阶段 3 评审时指出过：
    「orch_config.py 已统一槽位配置，orch_slots.py 却保留自己的默认槽位
      和兼容读写接口，文件头部说明和实际存储已经不一致。」

    项目负责人 2026-11-27 要求「每个槽位都能替换、能交换、是自由的」，
    两套默认值本身就是障碍。

    所以：这个文件保留（有老脚本 import 它），但所有函数都转发给 orch_config。
    真正的槽位逻辑只有一处 —— orch_config.py。

新代码请直接用 orch_config：
    import orch_config as cfg
    cfg.slot('gatekeeper')
    cfg.slots()          # 全部槽位
    cfg.set_slot(...)
    cfg.remove_slot(...)
"""

import sys

try:
    import orch_config as _cfg
except Exception:
    import os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import orch_config as _cfg


# 保留旧名字（有些脚本 from orch_slots import DEFAULT_SLOTS）
DEFAULT_SLOTS = _cfg.DEFAULTS.get('slots') or {}
SLOTS_FILE = _cfg.CONFIG_FILE


def get_model(name):
    """某槽位坐谁。等价于 orch_config.slot(name)。"""
    return _cfg.slot(name)


def get_fallback(name):
    return _cfg.slot_fallback(name)


def set_model(name, model, fallback=None, note=None):
    """改某槽位。等价于 orch_config.set_slot(...)。"""
    return _cfg.set_slot(name, model=model, fallback=fallback, note=note)


def list_slots():
    """列出全部槽位（配置 + 预置合并，带 resolved）。"""
    return _cfg.slots()


def slot_names():
    return _cfg.slot_names()


def remove_slot(name):
    return _cfg.remove_slot(name)


def resolve(name):
    """解析 @引用后的真模型。"""
    return _cfg.slot(name)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print('槽位（全部转发自 orch_config）')
    print('=' * 70)
    allslots = _cfg.slots()
    if not allslots:
        print('  （一个都没有）')
    for name, d in allslots.items():
        raw = d.get('model') or '（空）'
        resolved = d.get('resolved')
        mark = ''
        if resolved and resolved != raw:
            mark = '  → 实际用 %s' % resolved
        print('  %-14s %-28s%s' % (name, raw, mark))
        if d.get('label'):
            print('     %s' % d['label'])
        if d.get('note'):
            print('     %s' % d['note'])
