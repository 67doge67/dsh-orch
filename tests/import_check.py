# -*- coding: utf-8 -*-
"""检查 lib/ 下所有 .js 用到的 Node 内置模块都 import 了。

## 为什么有这个检查

ESM 和 CommonJS 不一样：在 ESM 里 `fs` / `path` / `os` **不是全局**，
没用 `import` 就用，会在**运行时**抛 ReferenceError —— 而不是加载时报错。

这意味着：测试可能全绿，真调用时才炸。

真实案例（2026-11-28，外部评审 Claude 抓到的）：
    lib/tools/deliver.js 里用了 `fs.existsSync(wd)` / `fs.statSync(wd)`，
    但文件顶部没有 `import fs from 'node:fs'` ——
    同一份 config.js / process.js 里有 import，所以**看起来"整个项目是好的"**。

而且不止一个：
    agent.js  用了 fs 1 次、没 import
    deliver.js 用了 fs 2 次、没 import
    many.js   用了 fs 1 次、没 import

## 它怎么判

扫 lib/**/*.js，对每个文件：
  ① 找出它用到的 Node 内置名（fs / path / os / net / url 等）
  ② 找出它声明的 import
  ③ 用了但没声明 → 报错

★ 它只查「Node 内置模块」，不查业务模块 ——
  因为业务模块的缺失可能在别处被 re-export，误报率高。

退出码：0 全对 / 1 有问题 / 2 跑不起来
"""
import io
import os
import re
import sys

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(os.path.dirname(HERE), 'lib')

# 这些名字在 ESM 里**必须** import（不是全局）
NODE_GLOBALS = ['fs', 'path', 'os', 'net', 'url', 'child_process',
                'crypto', 'stream', 'util', 'buffer', 'events']


def scan(path):
    """返回 (缺失列表, 用到的名字集合)。"""
    src = io.open(path, encoding='utf-8', errors='replace').read()
    used = set()
    for name in NODE_GLOBALS:
        # 只在「当作模块对象用」时算：`fs.xxx` / `path.join` / `new net.Socket`
        if re.search(r'\b%s\s*\.' % re.escape(name), src) or \
           re.search(r'new\s+%s\s*\(' % re.escape(name), src):
            used.add(name)
    missing = []
    for name in used:
        if re.search(r"import\s+%s\s+from\s+'node:%s'" % (name, name), src):
            continue
        if re.search(r"import\s+\{[^}]*\b%s\b[^}]*\}\s+from\s+'node:%s'"
                     % (name, name), src):
            continue
        if re.search(r"require\(\s*'node:%s'\s*\)" % name, src):
            continue
        missing.append(name)
    return missing, used


def main():
    bad = []
    n = 0
    for root, dirs, files in os.walk(LIB):
        dirs[:] = [d for d in dirs if d not in ('node_modules', '__pycache__')]
        for f in sorted(files):
            if not f.endswith('.js'):
                continue
            p = os.path.join(root, f)
            rel = p.replace(os.path.dirname(LIB) + os.sep, '')
            missing, used = scan(p)
            n += 1
            if missing:
                bad.append((rel, missing))
                print('  ✗ %-28s 用了但没 import：%s'
                      % (rel, ', '.join(missing)))
            elif used:
                print('  ✓ %-28s %s' % (rel, ', '.join(sorted(used))))

    print()
    if bad:
        print('  %d 个文件有问题 —— 这些在运行时才会抛 ReferenceError' % len(bad))
        print('  （ESM 里 fs/path/os 不是全局，没用 import 就用会炸）')
        return 1
    print('  ✓ 扫了 %d 个 .js，Node 内置模块都 import 了' % n)
    return 0


if __name__ == '__main__':
    sys.exit(main())
