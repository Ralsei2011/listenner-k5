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
    # mark_readonly() 内部同样会走 stop_machine(__mark_rodata_ro)，但调用点
    # 不能删 —— 删了 mark_readonly 就成了"定义未使用"，在 -Werror 下直接编不过
    # （实测 v13 构建挂在 init/main.c:950 unused-function）。所以保留调用，
    # 改成把 mark_rodata_ro() 的实现掏空（见下面 arm/mm/init.c 部分）。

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

    # ================= 第二轮：free_initmem 内部 =================
    # v10 实测已经确认卡在 free_initmem()：'freeing initmem' 之后就没有
    # 'initmem freed, mark_readonly' 了。这个函数里只有四步，继续往下切。
    applied2 = []
    p2 = kdir / "arch" / "arm" / "mm" / "init.c"
    if p2.is_file():
        s2 = p2.read_text(encoding="utf-8", errors="replace")
        # v12 实测（已经 -d DEBUG_RODATA 而且 CI 硬校验通过）仍然停在
        # "K5DBG2: fix_kernmem_perms" 之后一个字节都不吐 —— 说明要么配置没真关掉，
        # 要么这段 stop_machine 在这台机器上就是不走。两种都用一个办法绕过，
        # 同时把编译期的真实状态打出来，一次构建就能分清是哪个。
        s2 = rep(
            s2,
            "void free_initmem(void)\n{\n",
            "void free_initmem(void)\n{\n"
            "#ifdef CONFIG_DEBUG_RODATA\n"
            f"\tpr_emerg(\"{MARK}2: DEBUG_RODATA=ON\\n\");\n"
            "#else\n"
            f"\tpr_emerg(\"{MARK}2: DEBUG_RODATA=OFF\\n\");\n"
            "#endif\n",
            "arm/mm/init.c 打印 DEBUG_RODATA 状态",
            applied2,
        )
        s2 = rep(
            s2,
            "\tfix_kernmem_perms();\n"
            "\tfree_tcmmem();\n"
            "\n"
            "\tpoison_init_mem(__init_begin, __init_end - __init_begin);\n"
            "\tif (!machine_is_integrator() && !machine_is_cintegrator())\n"
            "\t\tfree_initmem_default(-1);\n"
            "}\n",
            f"\tpr_emerg(\"{MARK}2: fix_kernmem_perms\\n\");\n"
            "\tfix_kernmem_perms();\n"
            f"\tpr_emerg(\"{MARK}2: free_tcmmem\\n\");\n"
            "\tfree_tcmmem();\n"
            f"\tpr_emerg(\"{MARK}2: poison_init_mem %lx..%lx\\n\",\n"
            "\t\t (unsigned long)__init_begin, (unsigned long)__init_end);\n"
            "\tpoison_init_mem(__init_begin, __init_end - __init_begin);\n"
            f"\tpr_emerg(\"{MARK}2: free_initmem_default\\n\");\n"
            "\tif (!machine_is_integrator() && !machine_is_cintegrator())\n"
            "\t\tfree_initmem_default(-1);\n"
            f"\tpr_emerg(\"{MARK}2: free_initmem done\\n\");\n"
            "}\n",
            "arm/mm/init.c free_initmem",
            applied2,
        )
        # 无论上面的宏是 ON 还是 OFF，都不再调用它 —— bring-up 阶段内核 text
        # 是不是只读完全不重要，能不能起来才重要。
        s2 = rep(
            s2,
            "\tfix_kernmem_perms();\n",
            "\t/* K5: 跳过 fix_kernmem_perms()，内部 stop_machine 在 K5 上永久挂住 */\n",
            "arm/mm/init.c 跳过 fix_kernmem_perms",
            applied2,
        )
        # v13 实测：fix_kernmem_perms / free_tcmmem / poison_init_mem%lx..
        # 三行都打出来了，然后又是彻底静默。poison 本身只是把 init 段写成
        # 0xe7fddef0（1MB，循环 26 万次，微秒级），不可能是它自己卡住；
        # 但它后面那句 free_initmem_default(-1) 会经 free_reserved_area 把
        # 这一大段还给伙伴系统 —— 在 K5 这套内存布局上非常可能出问题。
        #
        # bring-up 阶段不回收这 1MB 完全可以接受（真正要的是把 /init 放出来），
        # 所以这两步一起跳过，只留标记，进度优先。
        s2 = rep(
            s2,
            "\tpoison_init_mem(__init_begin, __init_end - __init_begin);\n",
            "\t/* K5: 跳过 poison_init_mem，1MB init 段不写 0xe7fddef0 */\n",
            "arm/mm/init.c 跳过 poison_init_mem",
            applied2,
        )
        s2 = rep(
            s2,
            "\tif (!machine_is_integrator() && !machine_is_cintegrator())\n"
            "\t\tfree_initmem_default(-1);\n",
            "\t/* K5: 跳过 free_initmem_default，1MB 不还给伙伴系统 */\n",
            "arm/mm/init.c 跳过 free_initmem_default",
            applied2,
        )
        # mark_rodata_ro 同样只保留函数、不做事（调用点不动，避免 unused 告警）
        s2 = rep(
            s2,
            "void mark_rodata_ro(void)\n"
            "{\n"
            "\tstop_machine(__mark_rodata_ro, NULL, NULL);\n"
            "}\n",
            "void mark_rodata_ro(void)\n"
            "{\n"
            f"\tpr_emerg(\"{MARK}2: 跳过 mark_rodata_ro 的 stop_machine\\n\");\n"
            "}\n",
            "arm/mm/init.c 掏空 mark_rodata_ro",
            applied2,
        )
        p2.write_text(s2, encoding="utf-8")
    else:
        print("[dbg] !! 没有 arch/arm/mm/init.c:", p2)

    # free_reserved_area 的实际区间（如果 end 算错，这里会直接看出来）
    applied3 = []
    p3 = kdir / "mm" / "page_alloc.c"
    if p3.is_file():
        s3 = p3.read_text(encoding="utf-8", errors="replace")
        s3 = rep(
            s3,
            "\tstart = (void *)PAGE_ALIGN((unsigned long)start);\n"
            "\tend = (void *)((unsigned long)end & PAGE_MASK);\n",
            "\tstart = (void *)PAGE_ALIGN((unsigned long)start);\n"
            "\tend = (void *)((unsigned long)end & PAGE_MASK);\n"
            f"\tpr_emerg(\"{MARK}2: free_reserved_area %s %lx..%lx (%lu pages)\\n\",\n"
            "\t\t s ? s : \"?\", (unsigned long)start, (unsigned long)end,\n"
            "\t\t ((unsigned long)end - (unsigned long)start) >> PAGE_SHIFT);\n",
            "mm/page_alloc.c free_reserved_area",
            applied3,
        )
        p3.write_text(s3, encoding="utf-8")
    else:
        print("[dbg] !! 没有 mm/page_alloc.c:", p3)

    # ================= 第四轮：从内核侧确认静默 reboot 是谁点的 =================
    # 实机现象（2026-12-19，f0e2b07 / 1fe8571）：second stage init 在
    #   Failed to umount /debug_ramdisk
    # 之后约 40ms 静默重启；内核 oops 栈显示 pid 1 自己走到
    #   SyS_reboot+0x1c0 -> kernel_restart(buffer)   （即 RESTART2，带 target 串）
    # 而 init 里所有 RebootSystem() 路径都先打 LOG(INFO)：
    #   "Reboot ending, jumping to kernel" / DoReboot 的 "Reboot start, reason: ..."，
    # 串口里一行都没有。且 195541 那次 LOG(FATAL)->InitFatalReboot 同样没打出
    # "Reboot ending"（RebootSystem 里的 INFO 判断 GetMinimumLogSeverity()>2 被跳过），
    # 说明「没看到 Reboot ... 日志」并不能排除 RebootSystem 路径。
    # 所以只能从内核侧把真实参数打出来：
    #   - cmd：RESTART(0x01234567) 还是 RESTART2(0xa1b2c3d4)
    #   - RESTART2 的 target 串：
    #       * InitFatalReboot 用 init_fatal_reboot_target，默认 "bootloader"
    #         （cmdline androidboot.init_fatal_reboot_target= 可改，我们没设）；
    #       * DoReboot 用 sys.powerctl 解析出的 rebootTarget（"reboot"/"recovery" 等）。
    # 两者取值不同，一眼就能分出是 fatal 路径还是 powerctl 路径。
    applied4 = []
    p4 = kdir / "kernel" / "reboot.c"
    if p4.is_file():
        s4 = p4.read_text(encoding="utf-8", errors="replace")
        s4 = rep(
            s4,
            "SYSCALL_DEFINE4(reboot, int, magic1, int, magic2, unsigned int, cmd,\n"
            "\t\tvoid __user *, arg)\n"
            "{\n"
            "\tstruct pid_namespace *pid_ns = task_active_pid_ns(current);\n"
            "\tchar buffer[256];\n"
            "\tint ret = 0;\n",
            "SYSCALL_DEFINE4(reboot, int, magic1, int, magic2, unsigned int, cmd,\n"
            "\t\tvoid __user *, arg)\n"
            "{\n"
            "\tstruct pid_namespace *pid_ns = task_active_pid_ns(current);\n"
            "\tchar buffer[256];\n"
            "\tint ret = 0;\n"
            "\tpr_emerg(\"K5DBG3: reboot(2) pid=%d comm=%s magic1=%x magic2=%x cmd=%x arg=%p\\n\",\n"
            "\t\t current->pid, current->comm, magic1, magic2, cmd, arg);\n",
            "kernel/reboot.c SyS_reboot 入口",
            applied4,
        )
        s4 = rep(
            s4,
            "#include <linux/ctype.h>\n",
            "#include <linux/ctype.h>\n"
            "#include <asm/ptrace.h>\n"
            "#include <linux/mm.h>\n",
            "kernel/reboot.c 增加 ptrace/mm 头文件",
            applied4,
        )
        s4 = rep(
            s4,
            "\t\tbuffer[sizeof(buffer) - 1] = '\\0';\n"
            "\n"
            "\t\tkernel_restart(buffer);\n",
            "\t\tbuffer[sizeof(buffer) - 1] = '\\0';\n"
            "\n"
            "\t\tpr_emerg(\"K5DBG3: RESTART2 target=[%s]\\n\", buffer);\n"
            "\t\t{\n"
            "\t\t\tstruct pt_regs *uregs = current_pt_regs();\n"
            "\t\t\tunsigned long stk[320];\n"
            "\t\t\tunsigned long base = current->mm ? (unsigned long)current->mm->start_code : 0UL;\n"
            "\t\t\tint si;\n"
            "\n"
            "\t\t\tpr_emerg(\"K5DBG3: lr=%08lx pc=%08lx sp=%08lx base=%08lx\\n\",\n"
            "\t\t\t\t (unsigned long)uregs->ARM_lr, (unsigned long)uregs->ARM_pc,\n"
            "\t\t\t\t (unsigned long)uregs->ARM_sp, base);\n"
            "\t\t\tif (copy_from_user(stk, (void __user *)uregs->ARM_sp, sizeof(stk)) == 0) {\n"
            "\t\t\t\tfor (si = 0; si < 320; si++) {\n"
            "\t\t\t\t\tif (base && stk[si] >= base && stk[si] < base + 0x90000)\n"
            "\t\t\t\t\t\tpr_emerg(\"K5DBG3: stk+%03d %08lx\\n\", si, stk[si]);\n"
            "\t\t\t\t}\n"
            "\t\t\t\tpr_emerg(\"K5DBG3: stk scan done\\n\");\n"
            "\t\t\t} else {\n"
            "\t\t\t\tpr_emerg(\"K5DBG3: stack copy_from_user failed\\n\");\n"
            "\t\t\t}\n"
            "\t\t}\n"
            "\t\tkernel_restart(buffer);\n",
            "kernel/reboot.c RESTART2 target",
            applied4,
        )
        s4 = rep(
            s4,
            "\tcase LINUX_REBOOT_CMD_RESTART:\n"
            "\t\tkernel_restart(NULL);\n",
            "\tcase LINUX_REBOOT_CMD_RESTART:\n"
            "\t\tpr_emerg(\"K5DBG3: RESTART (no target)\\n\");\n"
            "\t\tkernel_restart(NULL);\n",
            "kernel/reboot.c RESTART",
            applied4,
        )
        p4.write_text(s4, encoding="utf-8")
    else:
        print("[dbg] !! 没有 kernel/reboot.c:", p4)

    # ================= 第五轮：init 静默 reboot 之前到底收到了什么 =================
    # 第三轮已确认 init 是自己调 reboot(2) 的（LINUX_REBOOT_CMD_RESTART2）。
    # Lineage17 init 的 SecondStageMain 一进来就无条件 InstallRebootSignalHandlers()
    # （0x34718 bl InstallRebootSignalHandlers，不是条件分支），SIGSEGV/SIGABRT/
    # SIGBUS/SIGILL/SIGFPE/SIGTRAP/SIGSYS 都会走：
    #   signal handler -> InitFatalReboot -> RebootSystem(RESTART2,"bootloader")
    # 而这条路径完全没有 LOG(FATAL) 文案，串口在 umount 后就彻底安静了。
    # 另一条入口 InitAborter（LOG(FATAL)->InitFatalReboot）也一样静默。
    # 所以内核侧把「送到 pid 1 的致命信号」和「用户态 fault 的 PC/LR/SP」
    # 直接打出来，一次就能分清是哪种崩溃、崩在 init 还是 libc 里。
    applied5 = []
    p5 = kdir / "kernel" / "signal.c"
    if p5.is_file():
        s5 = p5.read_text(encoding="utf-8", errors="replace")
        s5 = rep(
            s5,
            "static int __send_signal(int sig, struct siginfo *info, struct task_struct *t,\n"
            "\t\t\tint group, int from_ancestor_ns)\n"
            "{\n"
            "\tstruct sigpending *pending;\n"
            "\tstruct sigqueue *q;\n"
            "\tint override_rlimit;\n"
            "\tint ret = 0, result;\n"
            "\n"
            "\tassert_spin_locked(&t->sighand->siglock);\n",
            "static int __send_signal(int sig, struct siginfo *info, struct task_struct *t,\n"
            "\t\t\tint group, int from_ancestor_ns)\n"
            "{\n"
            "\tstruct sigpending *pending;\n"
            "\tstruct sigqueue *q;\n"
            "\tint override_rlimit;\n"
            "\tint ret = 0, result;\n"
            "\n"
            "\tassert_spin_locked(&t->sighand->siglock);\n"
            "\tif (t->pid == 1 && (sig == SIGSEGV || sig == SIGBUS || sig == SIGILL ||\n"
            "\t\t\t    sig == SIGABRT || sig == SIGFPE || sig == SIGSYS ||\n"
            "\t\t\t    sig == SIGTRAP || sig == SIGTERM || sig == SIGKILL))\n"
            "\t\tpr_emerg(\"K5DBG4: sig=%d code=%d pid1=%s from=%s/%d\\n\",\n"
            "\t\t\t sig, ((unsigned long)info > 1) ? info->si_code : -1,\n"
            "\t\t\t t->comm, current->comm, current->pid);\n",
            "kernel/signal.c __send_signal 入口",
            applied5,
        )
        # K5DBG6：abort()（SIGABRT）不是 libbase LOG(FATAL) 的 InitAborter 路径，
        # 是 raw abort()/assert/std::terminate → raise(SIGABRT) → bionic tgkill(1,1,6)。
        # 在 syscall 入口 context 安全地读 pid1 用户栈，把落在 init .text
        # [base+0x16000, base+0x7a000) 的返回地址打出来（排除数据段噪声）。
        s5 = rep(
            s5,
            "#include <linux/sched.h>\n"
            "#include <linux/fs.h>\n",
            "#include <linux/sched.h>\n"
            "#include <linux/mm.h>\n"
            "#include <asm/ptrace.h>\n"
            "#include <linux/fs.h>\n"
            "#include <linux/dcache.h>\n",
            "kernel/signal.c includes(mm/ptrace)",
            applied5,
        )
        s5 = rep(
            s5,
            "SYSCALL_DEFINE3(tgkill, pid_t, tgid, pid_t, pid, int, sig)\n"
            "{\n"
            "\t/* This is only valid for single tasks */\n"
            "\tif (pid <= 0 || tgid <= 0)\n"
            "\t\treturn -EINVAL;\n",
            "SYSCALL_DEFINE3(tgkill, pid_t, tgid, pid_t, pid, int, sig)\n"
            "{\n"
            "\tif (tgid == 1 && sig == SIGABRT && current->mm) {\n"
            "\t\tstruct pt_regs *uregs = current_pt_regs();\n"
            "\t\tunsigned long base = (unsigned long)current->mm->start_code;\n"
            "\t\tunsigned long stk[512];\n"
            "\t\tint si;\n"
            "\t\tpr_emerg(\"K5DBG6: tgkill pid1 sig=%d lr=%08lx pc=%08lx sp=%08lx base=%08lx\\n\",\n"
            "\t\t\t sig, uregs->ARM_lr, uregs->ARM_pc, uregs->ARM_sp, base);\n"
            "\t\tif (copy_from_user(stk, (void __user *)uregs->ARM_sp, sizeof(stk)) == 0) {\n"
            "\t\t\tfor (si = 0; si < 512; si++) {\n"
            "\t\t\t\tif (stk[si] >= base + 0x16000 && stk[si] < base + 0x7a000)\n"
            "\t\t\t\t\tpr_emerg(\"K5DBG6: stk+%03d %08lx\\n\", si, stk[si]);\n"
            "\t\t\t\telse if (stk[si] >= 0xa0000000UL && stk[si] < 0xc0000000UL)\n"
            "\t\t\t\t\tpr_emerg(\"K5DBG6: lib+%03d %08lx\\n\", si, stk[si]);\n"
            "\t\t\t}\n"
            "\t\t\tpr_emerg(\"K5DBG6: stk scan done\\n\");\n"
            "\t\t} else {\n"
            "\t\t\tpr_emerg(\"K5DBG6: stack copy_from_user failed\\n\");\n"
            "\t\t}\n"
            "\t}\n"
            "\t/* This is only valid for single tasks */\n"
            "\tif (pid <= 0 || tgid <= 0)\n"
            "\t\treturn -EINVAL;\n",
            "kernel/signal.c tgkill K5DBG6",
            applied5,
        )
        # 实测 K5DBG6 在 tgkill 没命中：bionic abort() 用的是
        #   svc 0x16b (__NR_rt_tgsigqueueinfo=363) 带 siginfo 发给 pid1 自己
        # （反汇编 a10 libc.so abort @0x5ec5e：movw r7,#0x16b; svc #0）。
        # 所以同样的栈扫描要挂在 rt_tgsigqueueinfo 入口。
        s5 = rep(
            s5,
            "SYSCALL_DEFINE4(rt_tgsigqueueinfo, pid_t, tgid, pid_t, pid, int, sig,\n"
            "\t\tsiginfo_t __user *, uinfo)\n"
            "{\n"
            "\tsiginfo_t info;\n"
            "\n"
            "\tif (copy_from_user(&info, uinfo, sizeof(siginfo_t)))\n",
            "SYSCALL_DEFINE4(rt_tgsigqueueinfo, pid_t, tgid, pid_t, pid, int, sig,\n"
            "\t\tsiginfo_t __user *, uinfo)\n"
            "{\n"
            "\tsiginfo_t info;\n"
            "\n"
            "\tif (tgid == 1 && sig == SIGABRT && current->mm) {\n"
            "\t\tstruct pt_regs *uregs = current_pt_regs();\n"
            "\t\tunsigned long base = (unsigned long)current->mm->start_code;\n"
            "\t\tunsigned long stk[512];\n"
            "\t\tint si;\n"
            "\t\tpr_emerg(\"K5DBG6: rt_tgsigqueueinfo pid1 sig=%d lr=%08lx pc=%08lx sp=%08lx base=%08lx\\n\",\n"
            "\t\t\t sig, uregs->ARM_lr, uregs->ARM_pc, uregs->ARM_sp, base);\n"
            "\t\tif (current->mm) {\n"
            "\t\t\tstruct vm_area_struct *vm;\n"
            "\t\t\tfor (vm = current->mm->mmap; vm; vm = vm->vm_next) {\n"
            "\t\t\t\tif (vm->vm_file && vm->vm_start >= 0xb0000000UL &&\n"
            "\t\t\t\t    vm->vm_start < 0xc0000000UL) {\n"
            "\t\t\t\t\tstruct dentry *de = vm->vm_file->f_path.dentry;\n"
            "\t\t\t\t\tpr_emerg(\"K5DBG7: vma %08lx-%08lx off=%08lx %s\\n\",\n"
            "\t\t\t\t\t\t(unsigned long)vm->vm_start, (unsigned long)vm->vm_end,\n"
            "\t\t\t\t\t\t(unsigned long)vm->vm_pgoff << PAGE_SHIFT,\n"
            "\t\t\t\t\t\t(de && de->d_name.name) ? (const char *)de->d_name.name : \"?\");\n"
            "\t\t\t\t}\n"
            "\t\t\t}\n"
            "\t\t}\n"
            "\t\tif (copy_from_user(stk, (void __user *)uregs->ARM_sp, sizeof(stk)) == 0) {\n"
            "\t\t\tfor (si = 0; si < 512; si++) {\n"
            "\t\t\t\tif (stk[si] >= base + 0x16000 && stk[si] < base + 0x7a000)\n"
            "\t\t\t\t\tpr_emerg(\"K5DBG6: stk+%03d %08lx\\n\", si, stk[si]);\n"
            "\t\t\t\telse if (stk[si] >= 0xa0000000UL && stk[si] < 0xc0000000UL)\n"
            "\t\t\t\t\tpr_emerg(\"K5DBG6: lib+%03d %08lx\\n\", si, stk[si]);\n"
            "\t\t\t}\n"
            "\t\t\tpr_emerg(\"K5DBG6: stk scan done\\n\");\n"
            "\t\t} else {\n"
            "\t\t\tpr_emerg(\"K5DBG6: stack copy_from_user failed\\n\");\n"
            "\t\t}\n"
            "\t}\n"
            "\n"
            "\tif (copy_from_user(&info, uinfo, sizeof(siginfo_t)))\n",
            "kernel/signal.c rt_tgsigqueueinfo K5DBG6",
            applied5,
        )
        p5.write_text(s5, encoding="utf-8")
    else:
        print("[dbg] !! 没有 kernel/signal.c:", p5)

    p6 = kdir / "arch" / "arm" / "mm" / "fault.c"
    if p6.is_file():
        s6 = p6.read_text(encoding="utf-8", errors="replace")
        s6 = rep(
            s6,
            "\ttsk->thread.address = addr;\n"
            "\ttsk->thread.error_code = fsr;\n"
            "\ttsk->thread.trap_no = 14;\n",
            "\tif (tsk->pid == 1)\n"
            "\t\tpr_emerg(\"K5DBG4: user_fault sig=%d addr=%08lx fsr=%08x pc=%08lx lr=%08lx sp=%08lx base=%08lx\\n\",\n"
            "\t\t\t sig, addr, fsr, regs->ARM_pc, regs->ARM_lr, regs->ARM_sp,\n"
            "\t\t\t tsk->mm ? (unsigned long)tsk->mm->start_code : 0UL);\n"
            "\ttsk->thread.address = addr;\n"
            "\ttsk->thread.error_code = fsr;\n"
            "\ttsk->thread.trap_no = 14;\n",
            "arch/arm/mm/fault.c __do_user_fault",
            applied5,
        )
        p6.write_text(s6, encoding="utf-8")
    else:
        print("[dbg] !! 没有 arch/arm/mm/fault.c:", p6)

    # ================= 第六轮：区分 InitFatalReboot（会 fork）还是 DoReboot（不 fork） =================
    # K5DBG3 实测：52 次启动的 RESTART2 target 全是 "recovery"。Lineage17 init 里
    # init_fatal_reboot_target 的静态初值就是 "recovery"（init_array 0x4bfec 把全局 0x7d1f8
    # 写成短串 "recovery"，InitFatalReboot 0x4beb8 正是把它传给 RebootSystem）。
    # RebootSystem 全 .text 只有两个调用者：DoReboot（不 fork）和 InitFatalReboot（先 fork()）。
    # 所以只要看 pid1 在重启前有没有 fork 过，就能分清是 fatal 路径还是 powerctl 路径。
    # 同时 K5DBG3 的 RESTART2 分支会 dump 用户态 lr/pc/sp/栈字，便于直接看到调用者返回地址
    # （DoReboot 0x4a056/InitFatalReboot 0x4bec2、0x4bf1a 的返回地址）一起交叉验证。
    applied6 = []
    p7 = kdir / "kernel" / "fork.c"
    if p7.is_file():
        s7 = p7.read_text(encoding="utf-8", errors="replace")
        s7 = rep(
            s7,
            "\tlong nr;\n"
            "\tunsigned long long start, end, dur;\n"
            "\n"
            "\tstart = sched_clock();\n",
            "\tlong nr;\n"
            "\tunsigned long long start, end, dur;\n"
            "\n"
            "\tif (current->pid == 1)\n"
            "\t\tprintk(KERN_EMERG \"K5DBG5: pid1 _do_fork flags=%lx\\n\", clone_flags);\n"
            "\n"
            "\tstart = sched_clock();\n",
            "kernel/fork.c _do_fork 入口",
            applied6,
        )
        p7.write_text(s7, encoding="utf-8")
    else:
        print("[dbg] !! 没有 kernel/fork.c:", p7)

    total = len(applied) + len(applied2) + len(applied3) + len(applied4) + len(applied5) + len(applied6)
    print(f"[dbg] 本次打了 {len(applied)}+{len(applied2)}+{len(applied3)}+{len(applied4)}+{len(applied5)}+{len(applied6)} 个标记"
          f"（init/main.c + arm/mm/init.c + mm/page_alloc.c + kernel/reboot.c"
          f" + kernel/signal.c + arm/mm/fault.c + kernel/fork.c）")
    if len(applied) < 6 or not applied2 or not applied3 or len(applied4) < 4 or len(applied5) < 2 or not applied6:
        print("[dbg] !! 标记不全，源码版本可能不对，宁可不编也别产出误导的日志")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
