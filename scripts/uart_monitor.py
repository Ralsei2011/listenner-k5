#!/usr/bin/env python3
"""串口监看 / 探针：不停打印收到的字节（hex + ascii），用来找设备的 TX 脚。

用法:
    python scripts/uart_monitor.py COM61            # 默认 921600
    python scripts/uart_monitor.py COM61 115200
    python scripts/uart_monitor.py COM61 both       # 921600/115200 交替试

接法: 适配器 RX -> 你要探的焊盘, GND 必须和板子共地。适配器 TX 不用接。
另一个脚本 uart_loopback.py 是自测(短接 TX/RX 验证适配器本身)。
"""
import sys
import time

import serial


def dump(ser, seconds):
    end = time.time() + seconds
    total = 0
    while time.time() < end:
        data = ser.read(256)
        if data:
            total += len(data)
            ts = time.strftime("%H:%M:%S")
            ascii_view = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
            print(f"[{ts}] {len(data):4d}B  {data.hex(' ')}")
            print(f"{'':11s}        {ascii_view}")
    return total


def main():
    port = sys.argv[1] if len(sys.argv) > 1 else "COM61"
    arg = sys.argv[2] if len(sys.argv) > 2 else "921600"
    bauds = [921600, 115200] if arg == "both" else [int(arg)]

    for baud in bauds:
        try:
            ser = serial.Serial(port, baud, timeout=0.2)
        except Exception as e:
            print(f"{port} 打不开: {e}\n→ 串口终端还占着的话先关掉")
            return
        print(f"--- {port} @ {baud} 8N1 监听 20s（Ctrl+C 停）---")
        try:
            total = dump(ser, 20)
        except KeyboardInterrupt:
            print("\n手动停止")
            ser.close()
            return
        ser.close()
        print(f"--- {baud} 收到 {total} 字节 ---\n")
        if total and len(bauds) > 1:
            print(f"→ {baud} 有数据，就用这个波特率")
            return

    print("两个波特率都没收到任何字节：")
    print("  1) 探的焊盘不是 TX（或不是 UART）")
    print("  2) GND 没共（最容易犯）")
    print("  3) 设备这一路 UART 压根没输出（LOG 被关 / 脚没引出来）")


if __name__ == "__main__":
    main()
