"""用 dis 取真实可执行行 —— 给 check_coverage 用



按文本筛“非空非注释”会把 docstring、else:、try: 算进去。

正确做法是用 compile() + dis，只报真正生成字节码的行。

"""

import dis

import sys

import types

# 2026-11-28 加：GitHub Actions 的 Windows runner 默认 locale 是 en-US，
# Python 的 stdout 编码会是 cp1252（charmap），**打印中文直接崩**。
# 实测：CI 报 `UnicodeEncodeError: 'charmap' codec can't encode character`，
#       而这个脚本 --help 时正好打印「用法: python exec_lines.py <file.py>」。
# 本地是中文 Windows（GBK 能编中文），所以本地永远复现不了。
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass





def executable_lines(filepath) -> tuple[set[int], str]:

    """返回 (行号集合, 说明)。"""

    with open(filepath, "rb") as f:

        src = f.read()



    try:

        code = compile(src, filepath, "exec")

    except SyntaxError as e:

        return set(), "SyntaxError: %s" % e



    lines: set[int] = set()



    def _collect(codeobj: types.CodeType) -> None:

        for instr in dis.get_instructions(codeobj):

            ln = None

            pos = getattr(instr, "positions", None)



            if pos is not None:

                position_lineno = getattr(pos, "lineno", None)

                if position_lineno is not None:

                    ln = position_lineno



            if ln is None:

                starts_line = getattr(instr, "starts_line", None)

                if isinstance(starts_line, int) and not isinstance(starts_line, bool):

                    ln = starts_line



            if isinstance(ln, int) and not isinstance(ln, bool) and ln > 0:

                lines.add(ln)



        for const in codeobj.co_consts:

            if isinstance(const, types.CodeType):

                _collect(const)



    _collect(code)

    return lines, "OK %d 行" % len(lines)





def get_executable_lines(filepath):

    """兼容旧调用：返回 (可执行行列表, 说明)。"""

    lines, msg = executable_lines(filepath)

    return sorted(lines), msg






if __name__ == "__main__":

    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):

        print("用法: python exec_lines.py <file.py>")

        print("")

        print("  干什么：用 dis 取真实可执行行（跳过 docstring / else: / try:）")

        print("          给 check_coverage 用，也算一次覆盖率的分子")

        print("  例如: python exec_lines.py test_add.py")

        sys.exit(0 if (len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help")) else 2)

        print("用法: python exec_lines.py <file.py>")

        sys.exit(2)



    lines, msg = executable_lines(sys.argv[1])

    print(msg)

    for n in sorted(lines):

        print("  L%d" % n)
