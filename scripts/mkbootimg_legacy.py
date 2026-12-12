#!/usr/bin/env python3
"""最小化的 Android legacy boot.img 打包器（无外部依赖）。

K5 原始 boot.img 头参数（readback 实测）:
    base        0x80000000
    kernel      0x80008000  offset 0x00008000
    ramdisk     0x84000000  offset 0x04000000
    tags        0x8e000000  offset 0x0e000000
    pagesize    2048
    cmdline     bootopt=64S3,32S1,32S1

用法:
    python3 scripts/mkbootimg_legacy.py \
        --kernel out/arch/arm/boot/zImage \
        --ramdisk ramdisk.img \
        --cmdline "bootopt=64S3,32S1,32S1" \
        --out boot-6580.img
"""

import argparse
import struct
import sys
from pathlib import Path

PAGE = 2048
MAGIC = b"ANDROID!"


def pad(data: bytes, page: int = PAGE) -> bytes:
    rem = len(data) % page
    return data if rem == 0 else data + b"\x00" * (page - rem)


def align(n: int, page: int = PAGE) -> int:
    return (n + page - 1) // page * page


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kernel", required=True)
    ap.add_argument("--ramdisk", default="")
    ap.add_argument("--second", default="")
    ap.add_argument("--dt", default="")
    ap.add_argument("--base", default="0x80000000")
    ap.add_argument("--kernel-offset", default="0x00008000")
    ap.add_argument("--ramdisk-offset", default="0x04000000")
    ap.add_argument("--second-offset", default="0x00f00000")
    ap.add_argument("--tags-offset", default="0x0e000000")
    ap.add_argument("--pagesize", type=int, default=PAGE)
    ap.add_argument("--cmdline", default="bootopt=64S3,32S1,32S1")
    ap.add_argument("--name", default="1786612969")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    kernel = Path(args.kernel).read_bytes()
    ramdisk = Path(args.ramdisk).read_bytes() if args.ramdisk else b""
    second = Path(args.second).read_bytes() if args.second else b""
    dt = Path(args.dt).read_bytes() if args.dt else b""

    base = int(args.base, 0)
    page = args.pagesize

    cmdline = args.cmdline.encode()
    if len(cmdline) > 511:
        sys.exit("cmdline 超过 511 字节")

    hdr = bytearray()
    hdr += MAGIC
    hdr += struct.pack("<I", len(kernel))
    hdr += struct.pack("<I", base + int(args.kernel_offset, 0))
    hdr += struct.pack("<I", len(ramdisk))
    hdr += struct.pack("<I", base + int(args.ramdisk_offset, 0))
    hdr += struct.pack("<I", len(second))
    hdr += struct.pack("<I", base + int(args.second_offset, 0))
    hdr += struct.pack("<I", base + int(args.tags_offset, 0))
    hdr += struct.pack("<I", page)
    hdr += struct.pack("<I", 0)              # header_version / unused
    hdr += struct.pack("<I", 0)              # os_version
    hdr += args.name.encode().ljust(16, b"\x00")[:16]
    hdr += cmdline.ljust(512, b"\x00")
    hdr += b"\x00" * 32                      # id[8]，SP Flash Tool 不校验
    if len(hdr) > page:
        sys.exit(f"header 超过一页 ({len(hdr)} > {page})")
    hdr = pad(bytes(hdr), page)              # 头固定占一页

    out = bytearray()
    out += hdr
    out += pad(kernel, page)
    out += pad(ramdisk, page) if ramdisk else b""
    out += pad(second, page) if second else b""
    out += pad(dt, page) if dt else b""

    Path(args.out).write_bytes(bytes(out))
    print(f"boot.img 已生成: {args.out}  {len(out)} bytes "
          f"(kernel {len(kernel)}, ramdisk {len(ramdisk)}, dt {len(dt)})")


if __name__ == "__main__":
    main()
