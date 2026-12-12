#!/usr/bin/env python3
"""把 MTK 的 tools/dct 从 Python 2 语法改写成 Python 3。

背景：alps 内核树里 tools/dct/*.py 还是 py2（`print X`、`except Exception, e:`），
而 ubuntu-22.04 的 runner 只有 python3。DrvGen.py 在 archprepare 阶段就要跑，
一挂整个编译就停在 prepare。

实际需要改的地方极少（全树 5 处），所以不用 2to3，直接定点改写：
  1. `except X, e:`            -> `except X as e:`
  2. `print '''` ... `'''`     -> `print('''` ... `''')`
  3. `print 表达式`            -> `print(表达式)`

用法:
    python3 scripts/fix_dct_py3.py <kernel_dir>
幂等：已转换过的文件不会被二次改写。
"""

import py_compile
import re
import sys
from pathlib import Path

PRINT_STMT = re.compile(r"^(\s*)print\s+(?![\s(=])(.+?)\s*$")
EXCEPT_COMMA = re.compile(r"^(s*)(except\s+(?:[\w\.]+)\s*),\s*(\w+)\s*:\s*$")


def convert(text: str) -> tuple[str, int]:
    changed = 0
    out = []
    in_print_doc = False

    for line in text.splitlines(keepends=True):
        raw = line.rstrip("\n")

        if in_print_doc:
            if raw.strip() == "'''":
                out.append(line.replace("'''", "''')", 1))
                in_print_doc = False
                changed += 1
            else:
                out.append(line)
            continue

        if raw.strip() == "print '''":
            out.append(line.replace("print '''", "print('''", 1))
            in_print_doc = True
            changed += 1
            continue

        m = re.match(r"^(\s*)except\s+([\w\.]+)\s*,\s*(\w+)\s*:\s*$", raw)
        if m:
            out.append(f"{m.group(1)}except {m.group(2)} as {m.group(3)}:\n")
            changed += 1
            continue

        m = PRINT_STMT.match(raw)
        if m:
            out.append(f"{m.group(1)}print({m.group(2)})\n")
            changed += 1
            continue

        out.append(line)

    return "".join(out), changed


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    kdir = Path(sys.argv[1]).resolve()
    dct = kdir / "tools" / "dct"
    if not dct.is_dir():
        sys.exit(f"找不到 {dct}")

    files = sorted(dct.rglob("*.py"))
    total = 0
    for f in files:
        src = f.read_text(encoding="utf-8", errors="replace")
        dst, n = convert(src)
        if n:
            f.write_text(dst, encoding="utf-8")
            total += n
    print(f"[dct] 转换 {len(files)} 个文件，改写 {total} 处")

    bad = 0
    for f in files:
        try:
            py_compile.compile(str(f), doraise=True, cfile=str(f) + ".pyc")
        except py_compile.PyCompileError as e:
            bad += 1
            print(f"[dct] 语法仍不合法: {f} -> {e.msg.splitlines()[-1][:120]}")
        finally:
            Path(str(f) + ".pyc").unlink(missing_ok=True)

    if bad:
        sys.exit(f"[dct] {bad} 个文件转换后仍无法编译")
    print("[dct] 全部文件 py3 语法校验通过")


if __name__ == "__main__":
    main()
