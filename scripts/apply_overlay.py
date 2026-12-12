#!/usr/bin/env python3
"""把 K5 的 LCM 驱动挂进 MTK 内核树。

用法:
    python3 scripts/apply_overlay.py <kernel_dir> [--panel st7701s_wvga_boeips24]

做的事:
  1. 复制 kernel/lcm/<panel>/ -> drivers/misc/mediatek/lcm/<panel>/
  2. 改 <defconfig>: CONFIG_CUSTOM_KERNEL_LCM / CONFIG_LCM_WIDTH / CONFIG_LCM_HEIGHT
  3. 在 mt65xx_lcm_list.h 加 extern，在 mt65xx_lcm_list.c 的
     lcm_driver_list[] 里加一条无条件引用

为什么要第 3 步: MTK 用 #if defined(OTM9608_QHD_DSI_VDO) 这类宏守护列表
条目，宏由厂商 build 脚本注入。纯内核编译不会有这些宏，所以必须显式加一条，
否则所有面板都会被编译掉，链接期报 lcm_driver_list 为空。
"""

import argparse
import re
import shutil
import sys
from pathlib import Path

DEFAULT_PANEL = "st7701s_wvga_boeips24"
WIDTH = 480
HEIGHT = 640


def fail(msg):
    print(f"[overlay] ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def patch_defconfig(path: Path, panel: str):
    if not path.exists():
        fail(f"defconfig 不存在: {path}")
    text = path.read_text(encoding="utf-8", errors="replace")

    def set_key(text, key, value):
        pat = re.compile(rf"^{re.escape(key)}=.*$", re.M)
        line = f'{key}="{value}"' if not value.isdigit() else f"{key}={value}"
        if pat.search(text):
            return pat.sub(line, text)
        return text.rstrip("\n") + "\n" + line + "\n"

    text = set_key(text, "CONFIG_CUSTOM_KERNEL_LCM", panel)
    text = set_key(text, "CONFIG_LCM_WIDTH", str(WIDTH))
    text = set_key(text, "CONFIG_LCM_HEIGHT", str(HEIGHT))
    path.write_text(text, encoding="utf-8")
    print(f"[overlay] defconfig 已更新: {path.name}")


def patch_lcm_list_hdr(path: Path, drv: str):
    text = path.read_text(encoding="utf-8", errors="replace")
    if f"extern struct LCM_DRIVER {drv};" in text:
        return
    # 插在最后一个 extern 之后
    idx = text.rfind("extern struct LCM_DRIVER")
    if idx < 0:
        fail(f"{path} 里找不到 extern 声明区")
    end = text.find("\n", idx) + 1
    text = text[:end] + f"extern struct LCM_DRIVER {drv};\n" + text[end:]
    path.write_text(text, encoding="utf-8")
    print(f"[overlay] 已加 extern: {drv}")


def patch_lcm_list_c(path: Path, drv: str):
    text = path.read_text(encoding="utf-8", errors="replace")
    if f"&{drv}" in text:
        return
    anchor = "struct LCM_DRIVER *lcm_driver_list[] = {"
    idx = text.find(anchor)
    if idx < 0:
        fail(f"{path} 里找不到 lcm_driver_list")
    end = text.find("\n", idx) + 1
    entry = f"\n\t/* Listenner K5 panel, injected by apply_overlay.py */\n\t&{drv},\n"
    text = text[:end] + entry + text[end:]
    path.write_text(text, encoding="utf-8")
    print(f"[overlay] 已加入 lcm_driver_list: &{drv}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kernel_dir")
    ap.add_argument("--panel", default=DEFAULT_PANEL)
    args = ap.parse_args()

    panel = args.panel
    kdir = Path(args.kernel_dir).resolve()
    here = Path(__file__).resolve().parent.parent
    src = here / "kernel" / "lcm" / panel
    if not src.is_dir():
        fail(f"驱动源码不存在: {src}")

    dst = kdir / "drivers" / "misc" / "mediatek" / "lcm" / panel
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    print(f"[overlay] 驱动已复制 -> {dst}")

    lcm_dir = kdir / "drivers" / "misc" / "mediatek" / "lcm"
    drv = f"{panel}_lcm_drv"

    cfg_candidates = sorted((kdir / "arch" / "arm" / "configs").glob("*6580*defconfig")) + \
                     sorted((kdir / "arch" / "arm" / "configs").glob("k80*defconfig"))
    if not cfg_candidates:
        fail("找不到 6580/k80 defconfig")
    for cfg in cfg_candidates:
        patch_defconfig(cfg, panel)

    patch_lcm_list_hdr(lcm_dir / "mt65xx_lcm_list.h", drv)
    patch_lcm_list_c(lcm_dir / "mt65xx_lcm_list.c", drv)
    print("[overlay] 完成")


if __name__ == "__main__":
    main()
