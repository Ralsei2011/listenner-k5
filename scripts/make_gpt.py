#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为 Listenner K5 生成新的 GPT（主 + 备），用于重新分区。

改动（用户要求：加 vendor、system 给到 2.1G）：
    system    1.5G  →  2.1G     (0x300000 → 0x434000 扇区)
    vendor    ——    →  512M     (新增，插在 system 与 cache 之间)
    cache     256M  →  256M     (整体后移)
    userdata  5.2G  →  4.09G    (被上面两块挤掉的空间都从它身上出)
    flashinfo 16M   →  16M      (位置不变，正好顶到磁盘末尾)

前 17 个分区（含 preloader 之前的区域、lk、boot、recovery）**完全不碰**：
MTK 的 preloader 靠自己的 PMT/GPT 定位 lk，动了就是真砖。

生成的两个文件会塞进 ramdisk，由 gpt_tool 在设备上写入：
    gpt_primary.bin   LBA0..33   （保护 MBR + 头 + 128 条目）
    gpt_backup.bin    LBA(n-33)..LBA(n-1)（条目 + 头，注意顺序反过来）

用法：
    python3 scripts/make_gpt.py --out-dir gptout
"""

import argparse
import binascii
import os
import struct
import sys
import uuid
from pathlib import Path

SECTOR = 512
# eMMC 实测 7,471,104 KiB → 14,942,208 扇区
DISK_SECTORS = 7471104 * 2
NUM_ENTRIES = 128
ENTRY_SIZE = 128

# Linux filesystem data GUID —— MTK 全部分区都用这个
LINUX_DATA = uuid.UUID("0FC63DAF-8483-4772-8E79-3D69D8477DE4")

# (name, first_lba, size_in_sectors)  —— 顺序即条目顺序
LAYOUT = [
    ("proinfo",     0x000400, 0x001800),
    ("nvram",       0x001C00, 0x002800),
    ("protect1",    0x004400, 0x005000),
    ("protect2",    0x009400, 0x005000),
    ("seccfg",      0x00E400, 0x000200),
    ("lk",          0x00E600, 0x000300),
    ("boot",        0x00E900, 0x008000),
    ("recovery",    0x016900, 0x008000),
    ("para",        0x01E900, 0x000400),
    ("logo",        0x01ED00, 0x004000),
    ("expdb",       0x022D00, 0x005000),
    ("frp",         0x027D00, 0x000800),
    ("nvdata",      0x028500, 0x010000),
    ("metadata",    0x038500, 0x013B00),
    ("oemkeystore", 0x04C000, 0x001000),
    ("secro",       0x04D000, 0x003000),
    ("keystore",    0x050000, 0x004000),
    ("system",      0x054000, 0x434000),   # 2.10 GiB（保持不动）
    ("vendor",      0x488000, 0x080000),   # 256 MiB（2026-12-19：512M → 256M，用不到那么大）
    ("cache",       0x508000, 0x080000),   # 256 MiB（随之前移 256M）
    ("userdata",    0x588000, 0x8AFC00),   # 4.34 GiB（收回 vendor 让出的 256M）
    ("flashinfo",   0xE37C00, 0x008000),
]


def entry_bytes(type_guid: uuid.UUID, uniq: uuid.UUID, first: int, last: int,
                name: str, attrs: int = 0) -> bytes:
    nb = name.encode("utf-16-le")[:72]
    nb = nb + b"\x00" * (72 - len(nb))
    return (type_guid.bytes_le + uniq.bytes_le
            + struct.pack("<QQQ", first, last, attrs) + nb)


def build_entries(disk_guid_seed: str) -> bytes:
    out = bytearray()
    for i, (name, first, size) in enumerate(LAYOUT):
        last = first + size - 1
        uniq = uuid.uuid5(uuid.NAMESPACE_DNS, f"{disk_guid_seed}:{name}")
        out += entry_bytes(LINUX_DATA, uniq, first, last, name)
    out += b"\x00" * (ENTRY_SIZE * (NUM_ENTRIES - len(LAYOUT)))
    assert len(out) == ENTRY_SIZE * NUM_ENTRIES
    return bytes(out)


def build_header(cur_lba: int, bak_lba: int, entries: bytes,
                 disk_guid: uuid.UUID) -> bytes:
    first_usable = 34
    last_usable = DISK_SECTORS - 34
    hdr = bytearray(92)
    hdr[0:8] = b"EFI PART"
    struct.pack_into("<IIII", hdr, 8, 0x00010000, 92, 0, 0)
    struct.pack_into("<QQQQ", hdr, 24, cur_lba, bak_lba, first_usable, last_usable)
    hdr[56:72] = disk_guid.bytes_le
    struct.pack_into("<QIII", hdr, 72, 2, NUM_ENTRIES, ENTRY_SIZE,
                     binascii.crc32(entries) & 0xFFFFFFFF)
    struct.pack_into("<I", hdr, 16, 0)  # 先清零
    crc = binascii.crc32(bytes(hdr)) & 0xFFFFFFFF
    struct.pack_into("<I", hdr, 16, crc)
    return bytes(hdr)


def protective_mbr() -> bytes:
    mbr = bytearray(512)
    # 单条 0xEE 分区，覆盖整盘（GPT 保护 MBR 的标准做法）
    mbr[446 + 4] = 0xEE
    struct.pack_into("<I", mbr, 446 + 8, 1)              # 起始 LBA
    struct.pack_into("<I", mbr, 446 + 12, min(DISK_SECTORS - 1, 0xFFFFFFFF))
    mbr[510] = 0x55
    mbr[511] = 0xAA
    return bytes(mbr)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="gptout")
    ap.add_argument("--seed", default="k5-gpt-2026", help="UUID 派生种子，改动它会换一批 UUID")
    args = ap.parse_args()

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    entries = build_entries(args.seed)
    disk_guid = uuid.uuid5(uuid.NAMESPACE_DNS, args.seed + ":disk")

    last_lba = DISK_SECTORS - 1
    prim_hdr = build_header(1, last_lba, entries, disk_guid)
    bak_hdr = build_header(last_lba, 1, entries, disk_guid)

    # 主 GPT：LBA0 保护 MBR，LBA1 头，LBA2..33 条目表
    primary = protective_mbr() + prim_hdr.ljust(SECTOR, b"\x00") + entries
    # 备 GPT：LBA(n-33)..LBA(n-2) 条目表，LBA(n-1) 头
    backup = entries + bak_hdr.ljust(SECTOR, b"\x00")

    (out / "gpt_primary.bin").write_bytes(primary)
    (out / "gpt_backup.bin").write_bytes(backup)

    print(f"磁盘扇区数 : {DISK_SECTORS} (0x{DISK_SECTORS:X})")
    print(f"disk GUID  : {disk_guid}")
    print(f"主 GPT     : {len(primary)} 字节 = LBA 0..{len(primary)//SECTOR - 1}")
    print(f"备 GPT     : {len(backup)} 字节 = LBA {DISK_SECTORS - len(backup)//SECTOR}..{last_lba}")
    print(f"表 CRC32   : 0x{binascii.crc32(entries) & 0xFFFFFFFF:08X}")
    print()
    print(f"{'#':>2} {'name':<12}{'first':>10}{'last':>10}{'size':>10}")
    for i, (name, first, size) in enumerate(LAYOUT, 1):
        last = first + size - 1
        mib = size * SECTOR / 1024 / 1024
        print(f"{i:>2} {name:<12}0x{first:07X} 0x{last:07X} {mib:8.1f}M")

    # 自检：分区不能重叠、不能越界
    prev_end = 33
    for name, first, size in LAYOUT:
        last = first + size - 1
        assert first > prev_end, f"{name} 与前一个分区重叠"
        assert last < DISK_SECTORS - 34, f"{name} 越界"
        prev_end = last
    print("\n布局自检通过（无重叠、不越界、末尾留够备份 GPT）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
