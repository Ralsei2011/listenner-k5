#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 Android 10 GSI 用的 first-stage ramdisk（纯 Python，不依赖 Linux 工具）。

为什么需要它：
    K5 原厂 ramdisk 是 Android 5.1 的，里面的 init 只认 3.10 那套
    /dev/block/platform/mtk-msdc.0/by-name/*，在 4.9 内核上挂不上 /system。
    而 GSI 里的 /system/bin/init 是动态链接的（PT_INTERP 指向
    /system/bin/bootstrap/linker，还 NEEDED 了 23 个在 /system/lib 下的库），
    只能当第二阶段用 —— 真正的 first-stage init 必须由设备的 ramdisk 提供。

    所以 /init 用 kernel/gsi/first_stage.c 编出来的静态程序（不依赖 libc），
    它挂完 /dev /proc /sys /selinuxfs /system 之后 exec /system/bin/init，
    同时把 fstab 放进 ramdisk，供 init 的 second_stage 挂 /data 等分区。

用法：
    python3 scripts/make_a10_ramdisk.py --first-stage first_stage_init \\
        --fstab kernel/gsi/fstab.mt6580 --out ramdisk.img
"""

import argparse
import gzip
import io
import sys
from pathlib import Path


def cpio_newc(entries) -> bytes:
    """entries: [(name, mode, data_bytes), ...] → newc cpio 归档"""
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--first-stage", required=True, help="静态 first-stage init 可执行文件")
    ap.add_argument("--fstab", required=True, help="fstab.<hardware> 源文件")
    ap.add_argument("--hardware", default="mt6580", help="ro.hardware，决定 fstab 文件名")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    fs = Path(args.first_stage).read_bytes()
    if fs[:4] != b"\x7fELF":
        print("!! first-stage 不是 ELF")
        return 1
    if fs[4] != 1 or int.from_bytes(fs[18:20], "little") != 0x28:
        print("!! first-stage 不是 ARM 32 位 ELF")
        return 1
    # 必须是静态的：PT_INTERP(3) 存在就说明还在依赖动态链接器
    e_phoff = int.from_bytes(fs[28:32], "little")
    e_phentsize = int.from_bytes(fs[42:44], "little")
    e_phnum = int.from_bytes(fs[44:46], "little")
    for i in range(e_phnum):
        o = e_phoff + i * e_phentsize
        if int.from_bytes(fs[o:o + 4], "little") == 3:
            print("!! first-stage 带 PT_INTERP，不是静态链接 —— 在 /system 挂载前跑不起来")
            return 1

    fstab = Path(args.fstab).read_bytes()
    fname = "fstab." + args.hardware

    entries = [
        ("init", 0o100755, fs),
        (fname, 0o100644, fstab),
        # A10 的 init 在 first-stage 视图下会先找 /first_stage_ramdisk/fstab.*
        ("first_stage_ramdisk/" + fname, 0o100644, fstab),
    ]
    cpio = cpio_newc(entries)
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9, mtime=0) as gz:
        gz.write(cpio)
    blob = buf.getvalue()

    Path(args.out).write_bytes(blob)
    print(f"first-stage: {len(fs)} 字节（静态）")
    print(f"{fname}: {len(fstab)} 字节")
    print(f"cpio       : {len(cpio)} 字节")
    print(f"gzip 后    : {len(blob)} 字节")
    return 0


if __name__ == "__main__":
    sys.exit(main())
