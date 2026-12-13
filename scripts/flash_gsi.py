#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
刷 A10 boot + vendor（可选 system）+ 全程抓串口日志，一条命令。

设备当前状态：分区表已改（p18 system 2.1G / p19 vendor 512M / p20 cache / p21 userdata），
GSI 已在 system 里（起始 sector 0x54000 没变，不用重刷），data 已清理。
所以常规只需要刷 boot（含 SIGSEGV 修复）+ vendor（新建的空 ext4）。

用法：
    python scripts/flash_gsi.py \
        --boot _dev/flash/boot-6580.img \
        --vendor _dev/flash/vendor.simg \
        [--system D:/img/gsi/xxx.simg] \
        [--wait 600] [--capture 180]

流程：
  1. 轮询等 fastboot 设备（--wait 秒）
  2. 依次刷 boot / vendor / system（给了哪个刷哪个）
  3. fastboot reboot
  4. 立刻开 COM61 抓串口（--capture 秒），落盘 _dev/uart_<baud>_<time>.log
  5. 打印关键行 + 判定 A10 init 是否越过 SecondStageMain

只碰 boot/vendor/system，不碰 preloader / lk / 前 17 个分区。
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from flash_and_watch import run, wait_fastboot, capture, PLATFORM_TOOLS, DEV_DIR, summarize

KEY_PATTERNS = [
    "[GPT_LK]", "[17]", "[18]", "system", "vendor",
    "jump to linux kernel", "Linux version", "Kernel command line",
    "mmcblk0p18", "mmcblk0p19", "EXT4-fs",
    "k5fs", "first-stage init", "/system mounted", "/vendor mounted",
    "exec /system/bin/init", "Loading SELinux", "Compiling SELinux",
    "Loaded policy", "init second stage started",
    "ro.boottime.init", "selinux_setup", "Using Android DT",
    "property_info", "InitFatalReboot", "Unable to handle",
    "Kernel panic", "segfault", "SIGSEGV", "Fatal signal",
    "Could not read properties", "audit:", "avc:",
]


def flash(part, img):
    print("    刷 %-8s <- %s" % (part, os.path.basename(img)), flush=True)
    rc, out = run([os.path.join(PLATFORM_TOOLS, "fastboot.exe"),
                   "flash", part, img], timeout=600)
    ok = rc == 0 and "FAILED" not in out.upper()
    print("    " + ("OK" if ok else "失败 rc=%d" % rc))
    tail = "\n".join(out.strip().splitlines()[-6:])
    if tail:
        print("    " + tail.replace("\n", "\n    "))
    return ok


def verdict(raw):
    t = raw.decode("latin1").replace("\r", "")
    checks = [
        ("first-stage 起来", "[k5fs] first-stage init up" in t),
        ("/system 挂上", "/system mounted (ext4 ro)" in t or "mounted filesystem" in t),
        ("init 第二段开始", "init second stage started!" in t),
        ("SELinux 策略加载", "policy loaded" in t or "Loaded policy" in t),
        ("boottime 属性写入", "ro.boottime.init" in t or "INIT_STARTED_AT" in t),
        ("越过 SIGSEGV", "Using Android DT directory" in t and "InitFatalReboot" not in t.split("init second stage started!")[-1][:2000]),
        ("出现崩溃/重启", "InitFatalReboot" in t or "Unable to handle" in t or "Fatal signal" in t),
    ]
    print("----- 判定 -----")
    for name, ok in checks:
        print("  [%s] %s" % ("x" if ok else " ", name))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--boot", default="")
    ap.add_argument("--vendor", default="")
    ap.add_argument("--system", default="")
    ap.add_argument("--port", default="COM61")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--wait", type=int, default=600, help="等 fastboot 秒数")
    ap.add_argument("--capture", type=int, default=180, help="抓串口秒数")
    ap.add_argument("--skip-flash", action="store_true")
    args = ap.parse_args()

    jobs = []
    for part, path in (("boot", args.boot), ("vendor", args.vendor), ("system", args.system)):
        if path:
            path = os.path.abspath(path)
            if not os.path.isfile(path):
                print("镜像不存在:", path)
                return 2
            jobs.append((part, path))
    os.makedirs(DEV_DIR, exist_ok=True)

    if not args.skip_flash:
        print("[1/4] 等 fastboot（最长 %ds）… 长按电源 15 秒关机，音量下+电源进 FASTBOOT" % args.wait, flush=True)
        sn = wait_fastboot(args.wait)
        if not sn:
            print("!! 没等到 fastboot。换音量上+电源，或用 MtkClient 进 fastboot。")
            return 3
        print("    认到设备:", sn, flush=True)
        for part, path in jobs:
            if not flash(part, path):
                print("!! 刷 %s 失败，停止" % part)
                return 4
        print("[2/4] fastboot reboot", flush=True)
        run([os.path.join(PLATFORM_TOOLS, "fastboot.exe"), "reboot"], timeout=30)
    else:
        print("[1/4] 跳过刷机", flush=True)

    stamp = time.strftime("%y%m%d_%H%M%S")
    log_path = os.path.join(DEV_DIR, "uart_%d_%s.log" % (args.baud, stamp))
    print("[3/4] 抓串口 %s @ %d，%d 秒 …" % (args.port, args.baud, args.capture), flush=True)
    try:
        raw = capture(args.port, args.baud, args.capture, log_path)
    except Exception as e:
        print("!! 串口打开失败:", e)
        return 5

    print("落盘:", log_path, len(raw), "字节")
    text = raw.decode("latin1").replace("\r", "")
    hits = []
    for ln in text.split("\n"):
        s = ln.strip()
        if s and any(k.lower() in s.lower() for k in KEY_PATTERNS):
            hits.append(s[:170])
    print("----- 关键行（前 120）-----")
    for h in hits[:120]:
        print("  " + h)
    verdict(raw)
    print("\n完整日志: " + log_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
