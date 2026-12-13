#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
刷 boot 分区 + 全程抓串口日志，一条命令搞定。

用法:
    python scripts/flash_and_watch.py <boot.img> [--port COM61] [--baud 921600] [--wait 180]

流程:
  1. 等 fastboot 设备出现（最多 --wait 秒），期间每 2 秒探一次
  2. fastboot flash boot <img>
  3. fastboot reboot
  4. 同进程内立刻开串口抓取，默认抓 --capture 秒，落盘到 _dev/uart_<时间>.log
  5. 结束后打印关键行（LK 段尾 + 内核段）摘要

只写 boot 分区，不碰 preloader / 系统分区。原厂 boot.img 留在备份目录随时回滚。
"""
import argparse
import os
import re
import subprocess
import sys
import time

PLATFORM_TOOLS = r"C:\platform-tools"
DEV_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_dev")

KEY_PATTERNS = [
    "jump to linux kernel",
    "Uncompressing Linux",
    "Booting Linux",
    "Linux version",
    "Kernel command line",
    "Memory:",
    "earlycon",
    "console [",
    "initcall",
    "Kernel panic",
    "Unable to handle",
    "Internal error",
    "Freeing unused",
    "Run /init",
    "mmc",
]


def run(cmd, timeout=60, cwd=PLATFORM_TOOLS):
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout,
                           text=True, errors="replace")
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"
    except FileNotFoundError as e:
        return 127, str(e)


def wait_fastboot(seconds):
    """轮询直到 fastboot 认到设备。返回序列号或 None。"""
    t0 = time.time()
    last = ""
    while time.time() - t0 < seconds:
        rc, out = run([os.path.join(PLATFORM_TOOLS, "fastboot.exe"), "devices"], timeout=15)
        line = out.strip().splitlines()
        if line and "\t" in line[0] and "fastboot" in line[0]:
            return line[0].split("\t")[0].strip()
        else:
            cur = out.strip()
            if cur and cur != last:
                last = cur
        time.sleep(2)
    return None


def capture(port, baud, seconds, out_path):
    """抓串口，返回原始字节。用 pyserial，按字节落地，不丢 NUL。"""
    import serial
    ser = serial.Serial(port, baud, timeout=0.2, bytesize=8,
                        parity="N", stopbits=1, xonxoff=False, rtscts=False)
    buf = bytearray()
    t0 = time.time()
    last_print = 0.0
    try:
        while time.time() - t0 < seconds:
            chunk = ser.read(4096)
            if chunk:
                buf += chunk
                if time.time() - last_print > 3:
                    last_print = time.time()
                    sys.stdout.write("\r[uart] %6.1fs  %8d B" % (time.time() - t0, len(buf)))
                    sys.stdout.flush()
    finally:
        ser.close()
        with open(out_path, "wb") as f:
            f.write(bytes(buf))
    sys.stdout.write("\n")
    return bytes(buf)


def summarize(raw):
    text = raw.decode("latin1")
    hits = []
    for ln in text.replace("\r", "").split("\n"):
        s = ln.strip()
        if not s:
            continue
        if any(k.lower() in s.lower() for k in KEY_PATTERNS):
            hits.append(s[:160])
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--port", default="COM61")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--wait", type=int, default=300, help="等 fastboot 的秒数")
    ap.add_argument("--capture", type=int, default=150, help="抓串口秒数")
    ap.add_argument("--skip-flash", action="store_true", help="只抓日志不刷机")
    args = ap.parse_args()

    img = os.path.abspath(args.image)
    if not args.skip_flash and not os.path.isfile(img):
        print("镜像不存在:", img)
        return 2
    os.makedirs(DEV_DIR, exist_ok=True)
    stamp = time.strftime("%y%m%d_%H%M%S")
    log_path = os.path.join(DEV_DIR, "uart_%d_%s.log" % (args.baud, stamp))

    if not args.skip_flash:
        print("[1/4] 等 fastboot（最长 %ds）… 请长按电源关机，再按住音量下+电源" % args.wait)
        sn = wait_fastboot(args.wait)
        if not sn:
            print("!! 没等到 fastboot。换音量上+电源，或改用 SP Flash Tool（只勾 BOOTIMG）")
            return 3
        print("    认到设备:", sn)

        print("[2/4] 刷 boot:", img)
        rc, out = run([os.path.join(PLATFORM_TOOLS, "fastboot.exe"), "flash", "boot", img], timeout=180)
        print("    " + out.strip().replace("\n", "\n    "))
        if rc != 0 or "FAILED" in out.upper():
            print("!! 刷写失败 rc=%d" % rc)
            return 4

        print("[3/4] fastboot reboot")
        run([os.path.join(PLATFORM_TOOLS, "fastboot.exe"), "reboot"], timeout=30)
    else:
        print("[1/4] 跳过刷机，直接抓日志")

    print("[4/4] 抓串口 %s @ %d，%d 秒 …" % (args.port, args.baud, args.capture))
    try:
        raw = capture(args.port, args.baud, args.capture, log_path)
    except Exception as e:
        print("!! 串口打开失败:", e)
        return 5

    print("落盘:", log_path, len(raw), "字节")
    hits = summarize(raw)
    if hits:
        print("----- 关键行 -----")
        for h in hits[:80]:
            print("  " + h)
    else:
        print("（没有匹配到关键行，可能全程静默）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
