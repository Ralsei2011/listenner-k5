#!/usr/bin/env python3
"""把 MTK mtgpio 节点导出的 GPIO 状态翻译成 pinfunc 功能名。

用法:
    adb shell "cat /sys/devices/virtual/misc/mtgpio/pin" > gpio_raw.txt
    python3 scripts/parse_gpio.py gpio_raw.txt [-p mt6580-pinfunc.h]

输入格式（MTK mtgpio 节点）:
    PIN: [MODE] [PULL_SEL] [DIN] [DOUT] [PULL EN] [DIR] [IES] [SMT]
      0:61100010

注意 PULL_SEL 可能是 "-1"（该脚已交给外设，pull 值不可读），
所以不能按定长 8 位切片，要按 "-" 单独处理。
"""

import argparse
import re
import sys
from pathlib import Path

# 内置 MT6580 的 pin -> {mode: func}。完整表可从内核的
# arch/arm/boot/dts/mt6580-pinfunc.h 解析，这里只保留解析所需的最小逻辑。
HERE = Path(__file__).resolve().parent.parent
DEFAULT_PINFUNC = HERE / "work" / "dts" / "mt6580-pinfunc.h"


def load_pinfunc(path: Path):
    if not path.exists():
        print(f"[warn] 找不到 {path}，只输出模式和电平", file=sys.stderr)
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    table = {}
    for m in re.finditer(
        r"#define\s+PINMUX_GPIO(\d+)__FUNC_(\w+)\s+\(MTK_PIN_NO\(\d+\)\s*\|\s*(\d+)\)",
        text,
    ):
        pin, func, mode = int(m.group(1)), m.group(2), int(m.group(3))
        table.setdefault(pin, {})[mode] = func
    return table


def parse_raw(path: Path):
    """返回 {pin: dict(mode, pull_sel, din, dout, pull_en, dir, ies, smt)}"""
    rows = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"\s*(\d+):(.+?)\s*$", line)
        if not m:
            continue
        pin = int(m.group(1))
        raw = m.group(2).strip()

        # PULL_SEL 可能带负号（-1），单独摘出来
        if "-" in raw:
            head, tail = raw.split("-", 1)
            mode = int(head)
            pull_sel = -int(tail[0])
            rest = tail[1:]
        else:
            mode = int(raw[0])
            pull_sel = int(raw[1])
            rest = raw[2:]
        bits = [int(c) for c in rest]
        if len(bits) < 6:
            continue
        rows[pin] = dict(
            mode=mode, pull_sel=pull_sel, din=bits[0], dout=bits[1],
            pull_en=bits[2], dir=bits[3], ies=bits[4], smt=bits[5],
        )
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("raw")
    ap.add_argument("-p", "--pinfunc", default=str(DEFAULT_PINFUNC))
    args = ap.parse_args()

    table = load_pinfunc(Path(args.pinfunc))
    rows = parse_raw(Path(args.raw))
    print(f"解析到 {len(rows)} 个引脚\n")

    print("=== 被外设复用 (mode != 0) ===")
    for pin in sorted(rows):
        r = rows[pin]
        if r["mode"] == 0:
            continue
        name = table.get(pin, {}).get(r["mode"], "?")
        print(f"  GPIO{pin:<3} mode={r['mode']} -> {name:<22} "
              f"PULL_SEL={r['pull_sel']} DIN={r['din']} DOUT={r['dout']} "
              f"PULLEN={r['pull_en']} DIR={r['dir']}")

    print("\n=== 普通 GPIO 且为输出 (mode=0, DIR=1) ===")
    for pin in sorted(rows):
        r = rows[pin]
        if r["mode"] == 0 and r["dir"] == 1:
            print(f"  GPIO{pin:<3} out={'HIGH' if r['dout'] else 'LOW '} "
                  f"PULLEN={r['pull_en']} PULL_SEL={r['pull_sel']}")

    print("\n=== 普通 GPIO 且为输入 (mode=0, DIR=0) ===")
    for pin in sorted(rows):
        r = rows[pin]
        if r["mode"] == 0 and r["dir"] == 0:
            print(f"  GPIO{pin:<3} in={r['din']} "
                  f"PULLEN={r['pull_en']} PULL_SEL={r['pull_sel']} SMT={r['smt']}")


if __name__ == "__main__":
    main()
