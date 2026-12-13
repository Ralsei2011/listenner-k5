#!/usr/bin/env python3
"""COM61 (CH340) 回环自测：TX/RX 短接时，写进去的字节必须原样回来。"""
import sys
import time

import serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM61"

PATTERN = bytes(range(0x00, 0x40))          # 0x00..0x3F 全字节值
TEXT = b"K5-LOOPBACK-0123456789\r\n"


def run(baud):
    print(f"\n=== {PORT} @ {baud} 8N1 ===")
    try:
        s = serial.Serial(PORT, baud, timeout=0.05, write_timeout=1)
    except Exception as e:
        print(f"打不开串口：{e}")
        print("→ 大概率是别的程序（串口终端/PuTTY/Arduino IDE）还占着 COM61，先关掉")
        return False

    ok_runs = 0
    try:
        s.reset_input_buffer()
        s.reset_output_buffer()

        for i in range(5):
            payload = PATTERN if i % 2 == 0 else TEXT
            s.reset_input_buffer()
            t0 = time.time()
            s.write(payload)
            s.flush()
            got = b""
            while len(got) < len(payload) and time.time() - t0 < 1.0:
                got += s.read(len(payload) - len(got))
            dt = (time.time() - t0) * 1000

            if got == payload:
                ok_runs += 1
                print(f"  [{i+1}] 发送 {len(payload)}B → 收回 {len(got)}B  完全一致   {dt:.0f}ms")
            else:
                print(f"  [{i+1}] 发送 {len(payload)}B → 收回 {len(got)}B  !! 不一致   {dt:.0f}ms")
                print(f"       期望: {payload[:32]!r}")
                print(f"       收到: {got[:32]!r}")
                if got:
                    bad = sum(1 for a, b in zip(payload, got) if a != b)
                    print(f"       前 {min(len(payload), len(got))} 字节里 {bad} 个错字节"
                          f"（误码率约 {bad / max(1, min(len(payload), len(got))) * 100:.1f}%）")
    finally:
        s.close()
    return ok_runs == 5


def main():
    print("回环测试：转接板上的 TX/RX 已经短接，写出去的字节应该原样回来。")
    results = {}
    for baud in (921600, 115200, 9600):
        results[baud] = run(baud)

    print("\n=== 结论 ===")
    for baud, ok in results.items():
        print(f"  {baud:>7} 8N1 : {'通过' if ok else '失败'}")
    if results[921600]:
        print("\n适配器 + 驱动 + USB 线 这一层没问题（921600 下 0 误码）。")
        print("那问题就在设备侧：接线（TX/RX 有没有交叉）、共地、电平、或者设备压根没输出。")
    elif any(results.values()):
        good = [b for b, o in results.items() if o]
        print(f"\n只在低速下正常（可用波特率 {good}），921600 不干净 → CH340 在 921600 下误码，")
        print("或者这根 USB 线/供电不行。换线或者降速。")
    else:
        print("\n回环都不通：适配器本身、驱动、或者 TX/RX 其实没短上（杜邦线松/短错脚）。")
        print("先确认短接的是模块的 TXD 和 RXD 两个针，不是 VCC/GND。")


if __name__ == "__main__":
    main()
