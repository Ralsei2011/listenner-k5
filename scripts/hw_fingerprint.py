#!/usr/bin/env python3
"""
阶段 0：硬件指纹 —— 从 K5 的 5.1 固件里挖出机型相关硬件型号。
不依赖任何源码，纯离线扫镜像，用来决定"能不能移植 8.1/10 底座"。

用法:
  python hw_fingerprint.py <固件目录>
  固件目录里需有 boot.img 与 system.img（GeekFlashTool readback 的原始文件）

输出: hw_report.txt
"""
import os
import re
import sys
import gzip
import struct

# MTK 平台常见的 LCM / 触控 / 音频 / 充电 驱动与型号关键字
LCM_KEYS = [
    "nt35510", "nt35521", "nt35596", "ili9881", "ili9341", "ili9488", "ili9806",
    "hx8394", "hx8369", "otm8009", "otm1283", "st7789", "st7701", "gc9306",
    "jd9365", "rm67191", "fl10802", "ili9881c", "nt36672", "lcm", "LCM",
]
TOUCH_KEYS = [
    "mtk-tpd", "tpd_", "gt9xx", "GT911", "gt1151", "ft5x06", "ft6336", "ft5446",
    "ft6x36", "mstar", "msg21", "s3203", "s3508", "st1633", "ili210x", "ektf",
    "cyttsp", "synaptics", "goodix", "novatek", "himax", "chipone",
]
AUDIO_KEYS = ["mt6580", "mt_soc", "aw873", "aw87", "tas57", "es8323", "rt5640", "rt5631", "mt635"]
CHARGE_KEYS = ["mt6328", "mt6323", "bq27", "bq25", "fan540", "sgm415", "charger", "mtk_charger"]
PMIC_KEYS = ["mt6328", "mt6331", "mt6332", "mt6350", "mt6397", "mt6580"]


def read_boot(path):
    """解析 android boot image（v0 头），返回 (kernel, ramdisk, cmdline, 参数dict)"""
    d = open(path, "rb").read()
    if d[:8] != b"ANDROID!":
        return None
    ks, ka, rs, ra, ss, sa, tags, pg = struct.unpack("<8I", d[8:40])
    cmd = d[64:64 + 512].split(b"\x00")[0].decode("latin1", "replace")
    ko = pg
    ro = ((ko + ks + pg - 1) // pg) * pg
    info = dict(kernel_size=ks, kernel_addr=hex(ka), ramdisk_size=rs,
                page_size=pg, cmdline=cmd, kernel_off=ko, ramdisk_off=ro)
    return d[ko:ko + ks], d[ro:ro + rs], info


def cpio_listing(data):
    """极简 cpio 遍历，只为列出 ramdisk 里的文件名"""
    names = []
    i = 0
    while i < len(data) - 110 and data[i:i + 6] in (b"070701", b"070702"):
        def h(o):
            return int(data[i + o:i + o + 8], 16)
        fsize = h(54)
        namesize = h(94)
        name = data[i + 110:i + 110 + namesize - 1].decode("latin1", "replace")
        names.append(name)
        pad = lambda x: (4 - (x % 4)) % 4
        i = i + 110 + namesize + pad(110 + namesize) + fsize + pad(fsize)
        if name == "TRAILER!!!":
            break
    return names


def scan_blob(blob, keys, label, out, chunk=64 << 20):
    """分块在二进制里找关键字（大小写不敏感），避免大镜像把内存吃满"""
    hits = {}
    kl = [(k, k.lower().encode()) for k in keys]
    n = len(blob)
    for off in range(0, n, chunk):
        seg = blob[off:off + chunk].lower()
        for k, kb in kl:
            c = seg.count(kb)
            if c:
                hits[k] = hits.get(k, 0) + c
    if hits:
        out.append(f"[{label}] " + ", ".join(f"{k}x{v}" for k, v in sorted(hits.items(), key=lambda x: -x[1])))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    d = sys.argv[1]
    out = []
    out.append("=== Listenner K5 硬件指纹 ===")

    boot = os.path.join(d, "boot.img")
    sysimg = os.path.join(d, "system.img")

    if os.path.exists(boot):
        k, r, info = read_boot(boot)
        out.append(f"boot.img: kernel={info['kernel_size']}B ramdisk={info['ramdisk_size']}B "
                   f"page={info['page_size']} base={info['kernel_addr']}")
        out.append(f"cmdline: {info['cmdline']}")
        out.append(f"kernel magic: zImage={int.from_bytes(k[0x24:0x28], 'little') == 0x016f2818} "
                   f"arm64={k[0x38:0x3c] == b'ARM\x64'}")
        # 内核是压缩的 self-extract zImage，字符串只能部分命中；仍值得一试
        scan_blob(k, LCM_KEYS + TOUCH_KEYS + AUDIO_KEYS + PMIC_KEYS, "kernel(zImage)", out)
        if r[:2] == b"\x1f\x8b":
            try:
                rd = gzip.decompress(r)
                out.append(f"ramdisk: {len(rd)}B, {len(cpio_listing(rd))} entries")
                for n in cpio_listing(rd):
                    if any(s in n for s in ("fstab", "init.", "ueventd", "default.prop")):
                        out.append(f"  - {n}")
            except Exception as e:
                out.append(f"ramdisk 解压失败: {e}")

    if os.path.exists(sysimg):
        f = open(sysimg, "rb")
        import mmap
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        out.append(f"system.img: {len(mm)}B ext4={int.from_bytes(mm[0x438:0x43A], 'little') == 0xEF53}")
        scan_blob(mm, LCM_KEYS + TOUCH_KEYS, "system.img(lcm/touch)", out)
        hal = set()
        for key in (b"audio.primary.", b"gralloc.", b"hwcomposer.", b"sensors.", b"lights.", b"gps."):
            i = 0
            while True:
                i = mm.find(key, i)
                if i < 0:
                    break
                s = mm[i:i + 32].split(b"\x00")[0].decode("latin1", "replace")
                if s.endswith(".so"):
                    hal.add(s)
                i += 1
        out.append("HAL 模块: " + (", ".join(sorted(hal)) if hal else "未找到"))
        mm.close()

    txt = "\n".join(out)
    print(txt)
    with open("hw_report.txt", "w", encoding="utf-8") as fh:
        fh.write(txt + "\n")
    print("\n已写入 hw_report.txt")


if __name__ == "__main__":
    main()
