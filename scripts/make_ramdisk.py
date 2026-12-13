#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 GSI / 分区表工具用的 ramdisk（纯 Python，不依赖 Linux 工具）。

两种用途：
  1) Android 10 启动（默认）：/init = first_stage（静态），外加 fstab
  2) 分区表重写：/init = gpt_install（静态），外加新的主/备 GPT 和原厂 boot.img

用法示例：
    # A10 启动
    python3 scripts/make_ramdisk.py --init first_stage_init \
        --fstab kernel/gsi/fstab.mt6580 --out ramdisk.img

    # 分区表重写
    python3 scripts/make_ramdisk.py --init gpt_install \
        --extra gpt_primary.bin=gptout/gpt_primary.bin \
        --extra gpt_backup.bin=gptout/gpt_backup.bin \
        --extra stock_boot.img=stock_boot.img --out ramdisk.img
"""

import argparse
import gzip
import io
import sys
from pathlib import Path


def cpio_newc(entries) -> bytes:
    out = io.BytesIO()
    ino = 1
    for name, mode, data in entries:
        namebytes = name.encode() + b"\x00"
        fields = [ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(namebytes), 0]
        out.write(b"070701" + b"".join(b"%08X" % f for f in fields))
        out.write(namebytes)
        out.write(b"\x00" * ((-(110 + len(namebytes))) % 4))
        out.write(data)
        out.write(b"\x00" * ((-len(data)) % 4))
        ino += 1
    tradename = b"TRAILER!!!\x00"
    fields = [0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, len(tradename), 0]
    out.write(b"070701" + b"".join(b"%08X" % f for f in fields))
    out.write(tradename)
    out.write(b"\x00" * ((-(110 + len(tradename))) % 4))
    return out.getvalue()


def check_static_arm_elf(path: Path) -> int:
    b = path.read_bytes()
    if b[:4] != b"\x7fELF":
        print(f"!! {path.name} 不是 ELF")
        return 1
    if b[4] != 1 or int.from_bytes(b[18:20], "little") != 0x28:
        print(f"!! {path.name} 不是 ARM 32 位 ELF")
        return 1
    e_phoff = int.from_bytes(b[28:32], "little")
    e_phentsize = int.from_bytes(b[42:44], "little")
    e_phnum = int.from_bytes(b[44:46], "little")
    for i in range(e_phnum):
        o = e_phoff + i * e_phentsize
        if int.from_bytes(b[o:o + 4], "little") == 3:
            print(f"!! {path.name} 带 PT_INTERP，不是静态链接 —— 在 /system 挂载前跑不起来")
            return 1
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", required=True, help="静态 ARM 可执行文件，作为 /init")
    ap.add_argument("--fstab", default="", help="可选：fstab.<hardware> 源文件")
    ap.add_argument("--hardware", default="mt6580")
    ap.add_argument("--extra", action="append", default=[],
                    help="额外文件，格式 NAME=LOCAL_PATH，可重复")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    init_path = Path(args.init)
    if check_static_arm_elf(init_path):
        return 1

    entries = [("init", 0o100755, init_path.read_bytes())]

    if args.fstab:
        fstab = Path(args.fstab).read_bytes()
        fname = "fstab." + args.hardware
        entries.append((fname, 0o100644, fstab))
        # A10 的 init 在 first-stage 视图下会先找 /first_stage_ramdisk/fstab.*
        entries.append(("first_stage_ramdisk/" + fname, 0o100644, fstab))

    for spec in args.extra:
        if "=" not in spec:
            print(f"!! --extra 格式应为 NAME=PATH，收到 {spec}")
            return 1
        name, local = spec.split("=", 1)
        entries.append((name.lstrip("/"), 0o100644, Path(local).read_bytes()))

    cpio = cpio_newc(entries)
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9, mtime=0) as gz:
        gz.write(cpio)
    blob = buf.getvalue()
    Path(args.out).write_bytes(blob)

    for name, _, data in entries:
        print(f"  {name:<28} {len(data):>9} 字节")
    print(f"cpio: {len(cpio)} 字节 → gzip: {len(blob)} 字节")
    return 0


if __name__ == "__main__":
    sys.exit(main())
