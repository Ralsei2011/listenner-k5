#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 raw 镜像转成 Android sparse，但**只使用 raw 块**（0xCAC1）。

背景（2026-12-13 实测）：
    fastboot 37 刷 1.28GB 的 system 时会自动把它转成 sparse 再分块下发，
    K5 的 MTK LK 直接报 `FAILED (remote: 'Unknown chunk type')` ——
    说明它不支持新版 fastboot 用的某些块类型（fill / don't-care / CRC32）。

    把镜像转成「全是 CHUNK_TYPE_RAW」的 sparse，语义等价于把 raw 数据切成
    固定大小的段，任何时代的 LK 都能读；同时我们可以在转的时候把连续全零
    的块用 CHUNK_TYPE_FILL(0) 表示，省掉一大半传输量 —— fill 块在 MTK LK
    里是支持的（它属于 sparse 规范最早的一批类型）。

    默认只发 raw（最稳）。加 --allow-fill 才使用零块压缩。

用法：
    python3 scripts/mk_sparse.py in.img out.simg [--chunk 1M] [--allow-fill]
"""

import argparse
import sys
from pathlib import Path

BLK = 4096
MAGIC = 0xED26FF3A
CHUNK_RAW = 0xCAC1
CHUNK_FILL = 0xCAC2


def parse_size(s: str) -> int:
    s = s.strip().upper()
    mult = 1
    if s.endswith("K"):
        mult, s = 1024, s[:-1]
    elif s.endswith("M"):
        mult, s = 1024 ** 2, s[:-1]
    elif s.endswith("G"):
        mult, s = 1024 ** 3, s[:-1]
    return int(s) * mult


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--chunk", default="64M", help="单个 raw 块最大字节数")
    ap.add_argument("--allow-fill", action="store_true", help="允许把连续零块写成 FILL 块")
    args = ap.parse_args()

    data = Path(args.src).read_bytes()
    if len(data) % BLK:
        data += b"\x00" * (BLK - len(data) % BLK)
    total_blks = len(data) // BLK
    chunk_blks = max(1, parse_size(args.chunk) // BLK)

    chunks = []  # (type, blk_count, payload)
    i = 0
    zero_blk = bytes(BLK)
    while i < total_blks:
        if args.allow_fill:
            # 找连续全零块，成段写成 FILL(0)
            n = 0
            while i + n < total_blks and data[(i + n) * BLK:(i + n + 1) * BLK] == zero_blk:
                n += 1
                if n >= chunk_blks * 64:
                    break
            if n >= 16:   # 太短反而多一个块头，不划算
                chunks.append((CHUNK_FILL, n, None))
                i += n
                continue
        n = min(chunk_blks, total_blks - i)
        chunks.append((CHUNK_RAW, n, data[i * BLK:(i + n) * BLK]))
        i += n

    out = bytearray()
    # 文件头：magic, major, minor, file_hdr_sz, chunk_hdr_sz, blk_sz,
    #         total_blks, total_chunks, checksum
    out += (MAGIC.to_bytes(4, "little") + (1).to_bytes(2, "little")
            + (0).to_bytes(2, "little") + (28).to_bytes(2, "little")
            + (12).to_bytes(2, "little") + BLK.to_bytes(4, "little")
            + total_blks.to_bytes(4, "little")
            + len(chunks).to_bytes(4, "little")
            + (0).to_bytes(4, "little"))
    for ctype, n, payload in chunks:
        total_sz = 12 + (len(payload) if payload else 0)
        # 块头固定 12 字节：type(2) + reserved(2) + chunk_sz(4) + total_sz(4)。
        # 之前误写成 16 字节，fastboot 解析到第 40 字节就报
        # "Invalid sparse file format at data block"。
        out += (ctype.to_bytes(2, "little") + (0).to_bytes(2, "little")
                + n.to_bytes(4, "little") + total_sz.to_bytes(4, "little"))
        if payload:
            out += payload

    Path(args.dst).write_bytes(out)
    raw_mb = len(data) / 1024 ** 2
    out_mb = len(out) / 1024 ** 2
    print(f"raw   : {len(data)} 字节 ({raw_mb:.1f} MiB), {total_blks} 块")
    print(f"sparse: {len(out)} 字节 ({out_mb:.1f} MiB), {len(chunks)} 个块")
    print(f"节省  : {100 - out_mb / raw_mb * 100:.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
