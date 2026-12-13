#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
给 init/main.c 打一串 K5DBG 标记，专门用来定位「内核在跑 /init 之前静默卡死」。

背景（2026-12-13 实测 v9）：
    2.833040 Warning: unable to open an initial console.
之后内核一句话都不再输出，30 秒后看门狗复位。这一段代码里 printk 是好的
（上一行刚打出来），所以只能是我们插桩确认它停在哪个语句：

    kernel_init_freeable() 末尾 → async_synchronize_full() → free_initmem()
    → mark_readonly() → run_init_process("/init")

每个标记都用 pr_emerg（level 0），配合 ignore_loglevel，保证一定打得出来。

用法：
    python3 scripts/patch_bringup_dbg.py <kernel 目录>
"""
import sys
from pathlib import Path

MARK = "K5DBG"


def rep(src: str, old: str, new: str, tag: str, applied: list):
    n = src.count(old)
    if n != 1:
        print(f"[dbg] !! 锚点 {tag} 命中 {n} 次（期望 1），跳过")
        return src
    applied.append(tag)
    print(f"[dbg] OK {tag}")
    return src.replace(old, new)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    kdir = Path(sys.argv[1])
    path = kdir / "init" / "main.c"
    if not path.is_file():
        print("[dbg] 找不到 init/main.c:", path)
        return 1
    src = path.read_text(encoding="utf-8", errors="replace")
    applied = []

    # 1) kernel_init_freeable 返回之后、async_synchronize_full 前后
    src = rep(
        src,
        "\tkernel_init_freeable();\n"
        "\t/* need to finish all async __init code before freeing the memory */\n"
        "\tasync_synchronize_full();\n",
        "\tkernel_init_freeable();\n"
        f"\tpr_emerg(\"{MARK}: freeable returned\\n\");\n"
        "\t/* need to finish all async __init code before freeing the memory */\n"
        f"\tpr_emerg(\"{MARK}: enter async_synchronize_full\\n\");\n"
        "\tasync_synchronize_full();\n"
        f"\tpr_emerg(\"{MARK}: async done\\n\");\n",
        "kernel_init/async",
        applied,
    )

    # 2) free_initmem / mark_readonly
    src = rep(
        src,
        "\tfree_initmem();\n\tmark_readonly();\n",
        f"\tpr_emerg(\"{MARK}: freeing initmem\\n\");\n"
        "\tfree_initmem();\n"
        f"\tpr_emerg(\"{MARK}: initmem freed, mark_readonly\\n\");\n"
        "\tmark_readonly();\n"
        f"\tpr_emerg(\"{MARK}: readonly done\\n\");\n",
        "kernel_init/free_initmem",
        applied,
    )

    # 3) console open 之后
    src = rep(
        src,
        "\t(void) sys_dup(0);\n\t(void) sys_dup(0);\n",
        "\t(void) sys_dup(0);\n\t(void) sys_dup(0);\n"
        f"\tpr_emerg(\"{MARK}: console+dup done\\n\");\n",
        "freeable/dup",
        applied,
    )

    # 4) ramdisk_execute_command 默认值 + sys_access 前后
    src = rep(
        src,
        "\tif (!ramdisk_execute_command)\n\t\tramdisk_execute_command = \"/init\";\n",
        f"\tpr_emerg(\"{MARK}: ramdisk_cmd=%s\\n\",\n"
        "\t\t ramdisk_execute_command ? ramdisk_execute_command : \"(null)\");\n"
        "\tif (!ramdisk_execute_command)\n\t\tramdisk_execute_command = \"/init\";\n",
        "freeable/default-init",
        applied,
    )
    src = rep(
        src,
        "\tif (sys_access((const char __user *) ramdisk_execute_command, 0) != 0) {\n",
        f"\tpr_emerg(\"{MARK}: access %s\\n\", ramdisk_execute_command);\n"
        "\tif (sys_access((const char __user *) ramdisk_execute_command, 0) != 0) {\n",
        "freeable/access",
        applied,
    )
    src = rep(
        src,
        "\t\tramdisk_execute_command = NULL;\n\t\tprepare_namespace();\n\t}\n",
        "\t\tramdisk_execute_command = NULL;\n\t\tprepare_namespace();\n\t}\n"
        f"\tpr_emerg(\"{MARK}: freeable end, ramdisk_cmd=%s\\n\",\n"
        "\t\t ramdisk_execute_command ? ramdisk_execute_command : \"(null)\");\n",
        "freeable/end",
        applied,
    )

    # 5) run_init_process 真正 exec 之前
    src = rep(
        src,
        "\targv_init[0] = init_filename;\n",
        "\targv_init[0] = init_filename;\n"
        f"\tpr_emerg(\"{MARK}: exec %s\\n\", init_filename);\n",
        "run_init_process/exec",
        applied,
    )

    path.write_text(src, encoding="utf-8")
    print(f"[dbg] 本次打了 {len(applied)}/8 个标记: {', '.join(applied)}")
    if len(applied) < 6:
        print("[dbg] !! 标记太少，源码版本可能不对，宁可不编也别产出误导的日志")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
