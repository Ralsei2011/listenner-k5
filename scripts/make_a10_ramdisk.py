#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 Android 10 GSI 用的 first-stage ramdisk（纯 Python，不依赖 Linux 工具）。

背景：
    K5 原厂 ramdisk 是 Android 5.1 的，里面的 init 只会去挂 3.10 那一套
    `/dev/block/platform/mtk-msdc.0/by-name/*`，在 4.9 内核上根本挂不上，
    更不可能去启动 Android 10 的系统。

    Android 10 的 first-stage init 是静态二进制，行为完全由 ramdisk 里的
    fstab 决定：它会按 fstab 挂 /system，然后 exec /system/bin/init 进第二阶段。
    所以只要 ramdisk 里放两样东西就够：
        /init           ← 从 A10 GSI 里抠出来的 /system/bin/init（静态，ARM 32）
        /fstab.mt6580   ← 用真实分区号（mmcblk0p18=system 等）写的 fstab

用法：
    python3 scripts/make_a10_ramdisk.py --init init.bin --out a10_ramdisk.img
"""

import argparse
import gzip
import io
import sys
from pathlib import Path

# K5 实测分区表（adb 读 /dev/block/platform/mtk-msdc.0/by-name/ 得到）
#   p7 boot   p8 recovery  p13 nvdata  p14 metadata  p18 system
#   p19 cache p20 userdata p21 flashinfo
FSTAB = """\
# Android 10 first-stage fstab — Listenner K5 (MT6580)
# 分区号来自设备实测：adb ls /dev/block/platform/mtk-msdc.0/by-name/
# <src>                     <mnt_point>  <type>  <mnt_flags>                       <fs_mgr_flags>
/dev/block/mmcblk0p18       /system      ext4    ro,barrier=1                     wait,first_stage_mount
/dev/block/mmcblk0p19       /cache       ext4    nosuid,nodev,noatime,barrier=1   wait,check
/dev/block/mmcblk0p20       /data        ext4    nosuid,nodev,noatime,barrier=1   wait,check,formattable
/dev/block/mmcblk0p14       /metadata    ext4    noatime,nosuid,nodev,barrier=1   wait,check,formattable
/dev/block/mmcblk0p13       /nvdata      ext4    noatime,nosuid,nodev,barrier=1   wait,check
"""


def cpio_newc(entries) -> bytes:
    """entries: [(name, mode, data_bytes), ...] → newc cpio 归档"""
    out = io.BytesIO()
    ino = 1
    for name, mode, data in entries:
        namebytes = name.encode() + b"\x00"
        fields = [
            ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(namebytes), 0
        ]
        hdr = b"070701" + b"".join(b"%08X" % f for f in fields)
        out.write(hdr)
        out.write(namebytes)
        pad = (-(110 + len(namebytes))) % 4
        out.write(b"\x00" * pad)
        out.write(data)
        out.write(b"\x00" * ((-len(data)) % 4))
        ino += 1
    # 结尾：一个名为 TRAILER!!! 的空条目，Linux 靠它判断结束
    tradename = b"TRAILER!!!\x00"
    fields = [0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, len(tradename), 0]
    out.write(b"070701" + b"".join(b"%08X" % f for f in fields))
    out.write(tradename)
    out.write(b"\x00" * ((-(110 + len(tradename))) % 4))
    return out.getvalue()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", required=True, help="A10 GSI 里抠出来的 /system/bin/init")
    ap.add_argument("--out", required=True)
    ap.add_argument("--fstab", default="", help="自定义 fstab 文件（默认用内置的 K5 分区表）")
    args = ap.parse_args()

    init_data = Path(args.init).read_bytes()
    if init_data[:4] != b"\x7fELF":
        print("!! --init 不是 ELF 文件")
        return 1
    if init_data[4] != 1 or int.from_bytes(init_data[18:20], "little") != 0x28:
        print("!! init 不是 ARM 32 位 ELF（class=%d machine=%#x）"
              % (init_data[4], int.from_bytes(init_data[18:20], "little")))
        return 1
    if b"/system/bin/init" not in init_data:
        print("!! init 里找不到 /system/bin/init 字符串，可能不是 first-stage init")

    fstab = Path(args.fstab).read_bytes() if args.fstab else FSTAB.encode()

    entries = [
        ("init", 0o100755, init_data),
        ("fstab.mt6580", 0o100644, fstab),
    ]
    cpio = cpio_newc(entries)
    # mtime=0 让产物可复现
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9, mtime=0) as gz:
        gz.write(cpio)
    blob = buf.getvalue()

    Path(args.out).write_bytes(blob)
    print(f"init      : {len(init_data)} 字节")
    print(f"fstab     : {len(fstab)} 字节")
    print(f"cpio      : {len(cpio)} 字节")
    print(f"gzip 后   : {len(blob)} 字节  (initrd 上限 1MiB = {1048576})")
    if len(blob) > 1048576:
        print("!! 超过 1MiB，设备树里的 initrd 区间上限会被 CI 拦住")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
