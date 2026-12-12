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


def _set_key(text, key, value, quoted=False):
    pat = re.compile(rf"^#?\s*{re.escape(key)}[= ].*$", re.M)
    line = f'{key}="{value}"' if quoted else f"{key}={value}"
    if pat.search(text):
        return pat.sub(line, text, count=1)
    return text.rstrip("\n") + "\n" + line + "\n"


def _disable_key(text, key):
    """写成 '# CONFIG_X is not set' —— kconfig 的关闭语法"""
    pat = re.compile(rf"^{re.escape(key)}=.*$", re.M)
    line = f"# {key} is not set"
    if pat.search(text):
        return pat.sub(line, text, count=1)
    if f"# {key} is not set" in text:
        return text
    return text.rstrip("\n") + "\n" + line + "\n"


def patch_defconfig(path: Path, panel: str, project: str = "k5_bsp"):
    if not path.exists():
        fail(f"defconfig 不存在: {path}")
    text = path.read_text(encoding="utf-8", errors="replace")

    # 板级项目名：决定 dws/项目目录、dtb 名、部分驱动取哪套板级参数
    text = _set_key(text, "CONFIG_ARCH_MTK_PROJECT", project, quoted=True)

    # 面板
    text = _set_key(text, "CONFIG_CUSTOM_KERNEL_LCM", panel, quoted=True)
    # LCM_WIDTH / HEIGHT 在 Kconfig 里是 string 类型，必须带引号；
    # 写成裸数字会让 kconfig 解析失败并回落到 default（曾实测变成 1080x1920）。
    text = _set_key(text, "CONFIG_LCM_WIDTH", str(WIDTH), quoted=True)
    text = _set_key(text, "CONFIG_LCM_HEIGHT", str(HEIGHT), quoted=True)

    # dtb 内置到 zImage 尾部，且不做 dtbo overlay。
    # K5 分区表里没有 dtbo 分区，overlay 模式无法加载。
    text = _set_key(text, "CONFIG_BUILD_ARM_APPENDED_DTB_IMAGE", "y")
    text = _set_key(text, "CONFIG_BUILD_ARM_APPENDED_DTB_IMAGE_NAMES", project, quoted=True)
    text = _disable_key(text, "CONFIG_MTK_DTBO_FEATURE")
    text = _disable_key(text, "CONFIG_BUILD_ARM_DTB_OVERLAY_IMAGE")

    # 运行时也要能从 zImage 尾部找 dtb：K5 的 LK 是 3.10 时代的，
    # 不会给内核传 dtb 指针，只能靠 appended-dtb 自寻址。
    # ATAG_DTB_COMPAT 用来把老 LK 传的 atags 合并进 dtb。
    text = _set_key(text, "CONFIG_ARM_APPENDED_DTB", "y")
    text = _set_key(text, "CONFIG_ARM_ATAG_DTB_COMPAT", "y")
    text = _set_key(text, "CONFIG_ARM_ATAG_DTB_COMPAT_CMDLINE_EXTEND", "y")

    # 触摸：k80 参考板默认 GT1151，本机是 FocalTech FTS(ft6x06)
    text = _disable_key(text, "CONFIG_TOUCHSCREEN_MTK_GT1151")
    text = _set_key(text, "CONFIG_TOUCHSCREEN_MTK_FOCALTECH_TS", "y")

    path.write_text(text, encoding="utf-8")
    print(f"[overlay] defconfig 已更新: {path.name}")


def install_dts(kdir: Path, project: str = "k5_bsp"):
    """把 K5 板级 dts 放进 arch/arm/boot/dts/ 并在 Makefile 里登记。"""
    here = Path(__file__).resolve().parent.parent
    src = here / "kernel" / "dts" / f"{project}.dts"
    if not src.exists():
        fail(f"板级 dts 不存在: {src}")
    dts_dir = kdir / "arch" / "arm" / "boot" / "dts"
    if not dts_dir.is_dir():
        fail(f"内核树里没有 dts 目录: {dts_dir}")
    dst = dts_dir / f"{project}.dts"
    dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"[overlay] 板级 dts 已复制 -> {dst}")

    mk = dts_dir / "Makefile"
    text = mk.read_text(encoding="utf-8", errors="replace")
    entry = f"{project}.dtb"
    if entry in text:
        print(f"[overlay] Makefile 已有 {entry}")
        return
    anchor = "dtb-$(CONFIG_ARCH_MEDIATEK) += \\"
    idx = text.find(anchor)
    if idx < 0:
        fail("dts/Makefile 里找不到 CONFIG_ARCH_MEDIATEK 条目")
    end = text.find("\n", idx) + 1
    text = text[:end] + f"    {entry} \\\n" + text[end:]
    mk.write_text(text, encoding="utf-8")
    print(f"[overlay] dts/Makefile 已加入 {entry}")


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


def disable_drvgen(kdir: Path, projects=("k80_bsp", "k80hd_bsp_fwv_512m")):
    """让 MTK 的 DrvGen 在 prepare 阶段被跳过。

    scripts/drvgen/drvgen.mk 里 DRVGEN_FILE_LIST 是否为空取决于
    drivers/misc/mediatek/dws/<platform>/<project>.dws 是否存在，而 archprepare
    又依赖它 —— 所以把 .dws 移走就能整体跳过 DrvGen。

    跳过原因：仓库里这些 .dws 是旧版二进制格式（'MDRV' 头），DrvGen.py 只支持
    新版 XML，回退分支在 Linux 上直接报 format error。K5 的 GPIO/EINT 表本来也
    不同于 k80，正确的做法是后面用 K5 自己的配置写一份 cust.dtsi。
    """
    dws_dir = kdir / "drivers" / "misc" / "mediatek" / "dws" / "mt6580"
    if not dws_dir.is_dir():
        print("[overlay] 没找到 dws/mt6580，跳过 drvgen 处理")
        return
    for proj in projects:
        f = dws_dir / f"{proj}.dws"
        if f.exists():
            f.rename(f.with_suffix(".dws.disabled"))
            print(f"[overlay] 已禁用 drvgen 触发文件: {f.name}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kernel_dir")
    ap.add_argument("--panel", default=DEFAULT_PANEL)
    ap.add_argument("--project", default="k5_bsp")
    ap.add_argument("--skip-dts", action="store_true",
                    help="只注入面板驱动，不动板级 dts")
    ap.add_argument("--keep-drvgen", action="store_true",
                    help="保留板级 dws（只有换成 XML 格式的 dws 时才需要）")
    args = ap.parse_args()

    panel = args.panel
    project = args.project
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
        patch_defconfig(cfg, panel, project)

    patch_lcm_list_hdr(lcm_dir / "mt65xx_lcm_list.h", drv)
    patch_lcm_list_c(lcm_dir / "mt65xx_lcm_list.c", drv)

    if not args.skip_dts:
        install_dts(kdir, project)

    if not args.keep_drvgen:
        disable_drvgen(kdir)

    print("[overlay] 完成")


if __name__ == "__main__":
    main()
