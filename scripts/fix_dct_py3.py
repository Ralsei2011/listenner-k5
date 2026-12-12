#!/usr/bin/env python3
"""把 MTK 的 tools/dct 从 Python 2 语法改写成 Python 3。

背景：alps 内核树里 tools/dct/*.py 还是 py2，而 ubuntu-22.04 的 runner 只有
python3。DrvGen.py 在 archprepare 阶段就要跑，一挂整个编译就停在 prepare。

改写项（全树实测只有这几类）：
  1. `print X` / `print '''...'''`   -> `print(X)`
  2. `except Exception, e:`           -> `except Exception as e:`
  3. `import ConfigParser`            -> `import configparser as ConfigParser`
  4. `string.atoi(x)`                 -> `int(x)`
  5. `string.replace(s, a, b)`        -> `s.replace(a, b)`
  6. 给 DrvGen.py 注入 sys.path + cmp 垫片

第 6 步是必须的：py2 的隐式相对导入（`from GpioObj import GpioObj`）在 py3 下失效，
而 DrvGen.py 只把 '.' 和 '..' 塞进 sys.path；另外 py3 删掉了内置 cmp()。

用法:
    python3 scripts/fix_dct_py3.py <kernel_dir>
幂等：已转换过的文件不会被二次改写。
"""

import py_compile
import re
import sys
from pathlib import Path

SHIM_MARK = "# --- py3 import shim (added by fix_dct_py3.py) ---"
SHIM = f'''{SHIM_MARK}
import os as _os, sys as _sys
_DCT_DIR = _os.path.dirname(_os.path.abspath(__file__))
if _DCT_DIR not in _sys.path:
    _sys.path.insert(0, _DCT_DIR)
import builtins as _b
if not hasattr(_b, "cmp"):
    _b.cmp = lambda a, b: (a > b) - (a < b)
# --- end shim ---

'''

MODULE_MAP = {
    "ConfigParser": "configparser",
    "cPickle": "pickle",
    "StringIO": "io",
    "Tkinter": "tkinter",
    "Queue": "queue",
    "HTMLParser": "html.parser",
}

PRINT_STMT = re.compile(r"^(\s*)print\s+(?![\s(=])(.+?)\s*$")
EXCEPT_COMMA = re.compile(r"^(\s*)except\s+([\w\.]+)\s*,\s*(\w+)\s*:\s*$")
STRING_REPLACE = re.compile(
    r"string\.replace\(\s*([^,()]+?)\s*,\s*([^,()]+?)\s*,\s*([^,()]+?)\s*\)"
)


def relativize_imports(dct: Path) -> int:
    """把 obj/ data/ utility/ 里的平级导入改成 py3 的相对导入。

    py2 有隐式相对导入，`from GpioObj import GpioObj` 在包内会解析成同包模块；
    py3 会去找顶层模块，于是同一个文件被加载两次，形成 ChipObj <-> GpioObj 循环导入。
    """
    changed = 0
    for pkg in dct.iterdir():
        if not pkg.is_dir() or not (pkg / "__init__.py").exists():
            continue
        siblings = sorted(p.stem for p in pkg.glob("*.py") if p.stem != "__init__")
        if not siblings:
            continue
        alt = "|".join(re.escape(s) for s in siblings)
        for f in pkg.glob("*.py"):
            text = f.read_text(encoding="utf-8", errors="replace")
            new, n1 = re.subn(rf"^(\s*)from ({alt})\s+import\s+", r"\1from .\2 import ", text, flags=re.M)
            new, n2 = re.subn(rf"^(\s*)import ({alt})\s*$", r"\1from . import \2", new, flags=re.M)
            if n1 + n2:
                f.write_text(new, encoding="utf-8")
                changed += n1 + n2
    return changed


def convert(text: str) -> tuple[str, int]:
    changed = 0

    # py2 模块改名
    for old, new in MODULE_MAP.items():
        pat = re.compile(rf"^(\s*)import\s+{old}\s*$", re.M)
        text, n = pat.subn(rf"\1import {new} as {old}", text)
        changed += n

    text, n = re.subn(r"string\.atoi\(", "int(", text)
    changed += n
    text, n = STRING_REPLACE.subn(r"\1.replace(\2, \3)", text)
    changed += n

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

        m = EXCEPT_COMMA.match(raw)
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

    n = relativize_imports(dct)
    print(f"[dct] 平级导入改相对导入 {n} 处")

    drvgen = dct / "DrvGen.py"
    if drvgen.exists():
        text = drvgen.read_text(encoding="utf-8", errors="replace")
        if SHIM_MARK not in text:
            lines = text.splitlines(keepends=True)
            idx = next((i for i, l in enumerate(lines) if l.lstrip().startswith("import ")), 0)
            lines.insert(idx, SHIM)
            drvgen.write_text("".join(lines), encoding="utf-8")
            print("[dct] DrvGen.py 已注入 sys.path + cmp 垫片")

    bad = 0
    for f in files:
        try:
            py_compile.compile(str(f), doraise=True, cfile=str(f) + ".pyc")
        except py_compile.PyCompileError as e:
            bad += 1
            print(f"[dct] 语法仍不合法: {f} -> {str(e).splitlines()[-1][:120]}")
        finally:
            Path(str(f) + ".pyc").unlink(missing_ok=True)

    if bad:
        sys.exit(f"[dct] {bad} 个文件转换后仍无法编译")
    print("[dct] 全部文件 py3 语法校验通过")


if __name__ == "__main__":
    main()
