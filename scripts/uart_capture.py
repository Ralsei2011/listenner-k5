#!/usr/bin/env python3
"""串口抓取：边收边存，带心跳，用于抓开机日志。

用法:
    python scripts/uart_capture.py COM61 921600 90
        port  baud  时长(秒)   -> 存到 _dev/uart_<baud>_<时间>.log

特点:
  - 原始字节全量落盘（不受终端编码影响，中文/乱码都能事后还原）
  - 每 5 秒打印一次心跳（收到多少字节、最大间隔），方便判断"是不是根本没在发"
  - 一行一行输出，带上电重启瞬间也能看到第一行
"""
import sys
import time
import os

import serial


def main():
    port = sys.argv[1] if len(sys.argv) > 1 else "COM61"
    baud = int(sys.argv[2]) if len(sys.argv) > 2 else 921600
    secs = int(sys.argv[3]) if len(sys.argv) > 3 else 90

    outdir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_dev")
    os.makedirs(outdir, exist_ok=True)
    outpath = os.path.join(outdir, time.strftime(f"uart_{baud}_%H%M%S.log"))
    fh = open(outpath, "wb")

    try:
        ser = serial.Serial(port, baud, timeout=0.1)
    except Exception as e:
        print(f"[err] {port} 打不开: {e}")
        print("      → 串口助手/PuTTY 还占着的话先关掉")
        return

    print(f"[ok] {port} @ {baud} 8N1 已打开，抓 {secs}s")
    print(f"[ok] 存盘: {outpath}")
    print("[..] 现在给设备断电再上电（或长按电源重启）\n")

    t0 = time.time()
    total = 0
    line = b""
    last_rx = time.time()
    next_beat = t0 + 5

    while time.time() - t0 < secs:
        n_before = total
        data = ser.read(512)
        if data:
            total += len(data)
            last_rx = time.time()
            fh.write(data)
            fh.flush()
            line += data
            while b"\n" in line:
                ln, line = line.split(b"\n", 1)
                ln = ln.rstrip(b"\r")
                txt = ln.decode("utf-8", "replace")
                print(f"{total:>7d} | {txt}")
        if time.time() >= next_beat:
            gap = time.time() - last_rx
            got = total - n_before
            state = "静默" if total == 0 else f"累计 {total}B, 距上次 {gap:.1f}s"
            print(f"[beat {int(time.time()-t0):>3d}s] {state} (+{got}B)")
            next_beat += 5

    if line:
        print(f"{total:>7d} | {line.decode('utf-8', 'replace')}")

    ser.close()
    fh.close()

    print(f"\n=== 结束：共收到 {total} 字节，存于 {outpath} ===")
    if total == 0:
        print("一个字都没收到。按可能性排：")
        print("  1) GND 没和设备共地（最常见，占了八成）")
        print("  2) 适配器 RX 没接在设备的 TX 上（要交叉：RX<->TX）")
        print("  3) 波特率不对（再试 115200）")
        print("  4) 这一路 UART 没被引到排针/焊盘上，或者设备根本没在这一路打印")


if __name__ == "__main__":
    main()
