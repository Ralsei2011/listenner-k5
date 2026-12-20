# Listenner K5 (MT6580) 跑 Android 10 GSI —— 移植记录

> 目标：512MB RAM / 8GB eMMC 的学习机，从原厂 Android 5.1 + 3.10 内核，
> 换成 **4.9 内核 + Android 10 arm-aonly GSI**。
>
> **2026-12-19 进度（详见 3.9~3.12，比 12-13 有三大步）：**
> - 3.9 ✅ `Duplicate prefix match detected for 'sys.powerctl'` 已修：
>   `vendor_property_contexts` 不能再写 plat 已有的 `sys.powerctl` / `vendor.` 前缀，
>   改成纯注释占位（提交 `73c73326`）。
> - 3.10 ✅ `/system` 挂载 ENXIO 竞态已修：first_stage 早于 mmc probe，
>   加 `wait_blk()` 每 20ms 试 open 最多 8s（提交 `877d560`，实测 `wait ok ms=0`）。
>   验证结果：`/system` 挂上 → `SELinux Loaded policy` → `init second stage started!`。
> - 3.11 ❌ 新卡点：second stage 在 `Failed to umount /debug_ramdisk` 后约 40ms 静默
>   reboot（PID1 自己 `SyS_reboot` 带 target 串）。预置 `ro.product.*`+fingerprint
>   （`f0e2b07`）与 `init.k5.rc` K5RC marker（`1fe8571`）两次实机都没改变结果。
> - 3.12 逆向确认：所有 RebootSystem 入口的 INFO 日志在这段里会被跳过（195541 的
>   fatal 也没打 "Reboot ending"），所以「无 Reboot 日志」不能排除任何入口；
>   已给内核 `reboot.c` 插 `K5DBG3` 直接打印 `cmd` 与 `RESTART2 target`（`d025a8b`）。
> - CI 已开缓存（工具链固定 key + ccache，命中时整轮 3 分钟）；vendor 缩容 512M→256M 的
>   新 GPT 已生成并上传 `k5-assets`，**尚未装到设备**（见第 1、5 节）。
>
> **2026-12-13 收尾状态（历史，详见 3.5~3.8）：**
> - 内核侧 ✅ 完全跑通（串口全程可读）。
> - 分区表 ✅ 已改并在设备上验证：system 2.1G / 新增 vendor 512M /
>   cache p20 / userdata p21（前 17 项没动，备份 GPT 同步重写）。
> - GSI ✅ 已真正刷进 system（之前是空的，`/system/bin/init NOT found`）。
> - first-stage init ✅ 挂 /system + /vendor、SELinux 现场编译加载成功
>   （18598 规则 / 1274 类型）、`init second stage started!` 正常。
> - SIGSEGV ✅ 根因找到并修复（缺 `INIT_STARTED_AT`/`INIT_SELINUX_TOOK`
>   两个环境变量，导致 `property_set(getenv(...))` 对 NULL 做 strlen）。
> - **当前卡点 ❌：init 走完 `restorecon` + property 加载后 43ms 内主动 `reboot(2)`。**
>   2026-12-13 晚已定位调用路径（不再是"无头绪静默重启"）：PID1 的 `SyS_reboot`
>   栈抓到、魔数 `fee1dead`；`lm3642_init` Oops 是 shutdown 后果不是原因。
>   疑似触发源：空 vendor tmpfs 缺 prop 文件 → GSI 的 gsid 设 `sys.powerctl`。
>   已补 vendor 内容（只改代码未编译），下周编译验证 + 抓 `sys.powerctl` 具体值（见 3.8）。

---

## 1. 硬件与分区事实（实测，不是推断）

| 项目 | 值 | 来源 |
|---|---|---|
| SoC | MT6580（Cortex-A7 ×4，32 位） | LK 打印 `chip_code[0x6580]` |
| DRAM | 512MB LPDDR3（`MemTotal 472552kB`） | `/proc/meminfo` |
| 存储 | eMMC 7.13GiB（HS200，mmcblk0） | 内核 `mmc0:0001 B10030` |
| 屏 | ST7701S / BOE IPS 480×640，DSI0 | LCM 反汇编 + LK |
| 调试串口 | **AP_UART0 @0x11005000，921600 8N1**，GPIO77/78 | LK `LOG_COM PORT: 285233152` |
| fb_base / vram | **0x9FB00000 / 0x500000(5MB)** | LK `FB base = 0x9fb00000` |
| 电池以外的外设 | touch FTS ft6x06 @i2c-1/0x38、PA AW87xxx @i2c-2/0x58 | adb dmesg |

分区表（`adb shell ls /dev/block/platform/mtk-msdc.0/by-name/` + `/proc/partitions`）：

| 节点 | 名称 | 大小 | 节点 | 名称 | 大小 |
|---|---|---|---|---|---|
| p1 | proinfo | 3M | p12 | frp | 1M |
| p2 | nvram | 5M | p13 | nvdata | 32M |
| p3 | protect1 | 10M | p14 | metadata | 39.4M |
| p4 | protect2 | 10M | p15 | oemkeystore | 2M |
| p5 | seccfg | 0.25M | p16 | secro | 6M |
| p6 | lk | 0.375M | p17 | keystore | 8M |
| p7 | boot | 16M | **p18** | **system** | **1.5G** |
| p8 | recovery | 16M | p19 | cache | 256M |
| p9 | para | 0.5M | **p20** | **userdata** | **5.2G** |
| p10 | logo | 8M | p21 | flashinfo | 16M |
| p11 | expdb | 10M | | （原表没有 vendor） | |

**2026-12-13 已在设备上重写 GPT**（主表 + 备表，前 17 项一个字节没动）：

| 分区 | 起始 | 大小 | 变化 |
|---|---|---|---|
| p18 system | `0x54000` | `0x434000` = 2.10G | 1.5G → 2.1G |
| **p19 vendor** | `0x488000` | `0x100000` = 512M | **新增** |
| p20 cache | `0x588000` | `0x80000` = 256M | 编号后移一位 |
| p21 userdata | `0x608000` | `0x82FC00` = 4.09G | 编号后移一位 + 重新格式化 |
| p22 flashinfo | `0xE37C00` | `0x8000` = 16M | 编号后移一位 |

> **编号陷阱**：LK 打印的 `[17] system` 是 0-based，Linux 里是 `mmcblk0p18`。
> 新增 vendor 后 cache p19→p20、userdata p20→p21。旧 fstab 若继续用 p20 挂
> `/data`，会挂到 256M 的 cache 上并格式化 —— 已改 `kernel/gsi/fstab.mt6580`。

改表用一次性安装器 `kernel/gsi/gpt_install.c`：原 GPT 读进内存快照 → 写新表 →
fsync → 回读校验签名 + 两个 CRC32 → 失败回滚；成功后把 `stock_boot.img` 写回
p7 避免卡在安装器循环。设备上 LK 重启后打印已确认新表。

**2026-12-19 修订（省 eMMC 寿命，已生成/已上传，设备尚未装）：** vendor 用不到 512M，
缩到 256M，让出的 256M 还给 userdata；**system 起始与大小一个字节不动**。

| 分区 | 起始 | 大小 | 变化 |
|---|---|---|---|
| p18 system | `0x54000` | `0x434000` = 2.10G | **不变**（0x54000/0x434000 原样） |
| p19 vendor | `0x488000` | `0x080000` = 256M | 512M → 256M |
| p20 cache | `0x508000` | `0x080000` = 256M | 随之前移 256M（原 0x588000） |
| p21 userdata | `0x588000` | `0x8AFC00` = 4.34G | 变长 256M（原 4.09G / 0x82FC00） |
| p22 flashinfo | `0xE37C00` | `0x8000` = 16M | 不动（仍 0xE37C00） |

- `scripts/make_gpt.py` 已改并生成新表（CRC32 `0x340356EE`），产物
  `_dev/gpt_new/gpt_primary.bin`(17408B) / `gpt_backup.bin`(16896B)，
  已通过 API 覆盖 `k5-assets` release 里的同名文件。
- **设备当前仍是旧表（vendor 512M）**；等 init 起来后按 `build:gpt` 一次性安装器流程重装，
  装完必须先重新格式化 p21 userdata（已 `formattable`）。
- 相关提交：本地 `e5f7946` → 远端 API 推送 `f0e2b07b`（`scripts/make_gpt.py` 改动包含在内）。

---

## 2. 内核侧（已完成，全部有串口日志为证）

4.9.117（k80 alps-9.0 树）+ K5 面板驱动 + 自建设备树，GitHub Actions 构建。
一路上踩掉 5 个"静默卡死"，都是同一种套路——**看不见的路径里挂住**：

| 现象 | 根因 | 处理 |
|---|---|---|
| 跳内核后一片安静 | `AP_UART0` 被 `CONFIG_MTK_SERIAL` 注册成 `ttyMT0`，LK 的 `console=ttyMT0` 绑上去第一次写就死锁 | 按路径 `&{/bus/AP_UART0@0x11005000}` 设 disabled |
| 2.7s 静默 | `free_initmem` → `fix_kernmem_perms()` = `stop_machine`，本机不返回 | 掏空该函数 |
| 2.9s 静默 | `poison_init_mem` + `free_initmem_default` 之后同样静默 | 跳过（1MB init 段不回收） |
| 跳内核后 130 个 `0x80` | earlycon 带波特率导致 `uartclk/(16*baud)` 算成 0，分频被写死 | earlycon 不带波特率，只给基址 |
| dts bootargs 被顶掉 | `ARM_ATAG_DTB_COMPAT` 默认 `CMDLINE_FROM_BOOTLOADER` | 改 `CMDLINE_EXTEND` |

**一个必须记住的坑**：`scripts/config -d DEBUG_RODATA` 是**无效**的。
`.config` 里明明写着未设置、CI 硬校验也过了，但解压编好的内核查字符串，
里面只有 `DEBUG_RODATA=ON` 分支 —— `syncconfig` 又按 `default y if CPU_V7`
把它打开了。**凡是靠 `-d` 关的配置，都要用二进制字符串或运行时 `#ifdef`
打点验证，不能只信 `.config`。**

---

## 3. 用户态引导链（正在打通）

### 3.1 为什么 ramdisk 得自己造

- 原厂 ramdisk 是 **Android 5.1** 的 init，只认 3.10 那套
  `/dev/block/platform/mtk-msdc.0/by-name/*`，在 4.9 上挂不上 /system。
- GSI 里的 `/system/bin/init` 是**动态链接**：`PT_INTERP=/system/bin/bootstrap/linker`，
  NEEDED 了 23 个库（libbase/libfs_mgr/libbinder/libcutils/libc++…），
  全在 `/system/lib` 下 —— 它天生只能当**第二阶段**。
- 所以 first-stage init 必须由设备自己提供，phh 的 GSI 里没有。

### 3.2 自写 first-stage init

`kernel/gsi/first_stage.c`：不链接 libc、纯 ARM EABI `svc` 系统调用、静态。
CI 第 6.5 步用 `gcc -c` + `ld` 两段编译（Android gcc 4.9 默认出 PIE，必须绕开），
并用 `readelf` 硬校验不得含 INTERP 段。

它做的事：

1. `/dev` 挂 devtmpfs（失败退 tmpfs + 手工 mknod）
2. 输出通道：**`/dev/ttyS0` 优先**，再 `/dev/kmsg` 双写
3. `mknod /dev/block/mmcblk0p18`（179:18）——没有 devtmpfs 时这块必须自己做
4. 挂 proc / sysfs / selinuxfs
5. 挂 `/system`（只读 ext4）
6. 造最小 `/vendor`（tmpfs）并写 `plat_sepolicy_vers.txt` + `nonplat_sepolicy.cil`；
   2026-12-13 晚补 `default.prop`/`build.prop`/两个 `*_property_contexts`（见 3.8）
7. `execve("/system/bin/init", {"init", "selinux_setup"})`

### 3.3 两个只有实测才知道的坑

**坑一：`/dev/console` 被 tty0 抢走。**
LK 的 cmdline 是 `console=tty0 console=ttyMT0,921600n1`，我们的 `console=ttyS0`
追加在其中。内核的 `/dev/console` 只对应"首选 console"——实际落在 `tty0` 上
（没有 fbcon 就是黑洞）。所以用户态写 `/dev/console` **一个字都看不见**，
而内核 printk 之所以可见，是因为它往**所有**已注册 console 各打一份。
→ 用户态必须直开 `/dev/ttyS0`。

**坑二：没有 devtmpfs 时 `/dev` 里连块设备节点都没有。**
`mount("/dev/block/mmcblk0p18", ...)` 直接返回 `-2 ENOENT`。
→ 自己 `mknod`。

### 3.4 SELinux：没有 vendor 分区带来的连锁反应

GSI 只有源码形式的策略（`/system/etc/selinux/plat_sepolicy.cil` 1.49MB +
`mapping/26.0..29.0.cil`），**没有 `precompiled_sepolicy`**，所以 init 必须现场编译：

```
init: Loading SELinux policy
init: No precompiled sepolicy: No such file or directory
init: Compiling SELinux policy
init: /system/bin/secilc: Could not open file: /vendor/etc/selinux/nonplat_sepolicy.cil
init: Unable to load SELinux policy
→ InitFatalReboot（SetupSelinux+816）
```

逐步补：
1. `/vendor/etc/selinux/plat_sepolicy_vers.txt` = `29.0`（mapping 目录里正好有 29.0.cil）
2. `/vendor/etc/selinux/nonplat_sepolicy.cil`：**不能是 0 字节**（secilc 报
   `Failure reading file`），放一行注释即可，语义是"vendor 侧没有策略"

> 顺带一个副作用：`InitFatalReboot` 走关机路径时，内核在 `lm3642_init`
> （闪光灯驱动，本机没有这颗芯片）里空指针 Oops，所以"重启"其实是看门狗兜底。
> 不影响主流程，但每轮会慢几十秒。

### 3.5 坑三：`SecondStageMain` SIGSEGV —— 缺两个环境变量（✅ 已修）

SELinux 加载成功后 `init second stage started!`，然后固定崩在 `SecondStageMain`：

```
#00 pc 0004be07  /system/bin/init (android::init::InitFatalReboot()+54)
#03 pc 00059ca8  /system/lib/bootstrap/libc.so (__restore)
#04 pc 0005b2f8  /system/lib/bootstrap/libc.so (strlen_a15+68)
#05 pc 00034da1  /system/bin/init (android::init::SecondStageMain+1688)
```

#04 是 `strlen`、#05 是 `SecondStageMain` —— 对 NULL 做了 strlen。
下载 AOSP 10 `init.cpp:655` 核对：

```cpp
property_set("ro.boottime.init",        getenv("INIT_STARTED_AT"));
property_set("ro.boottime.init.selinux", getenv("INIT_SELINUX_TOOK"));
```

bionic 的 `property_set` 内部对 value 做 strlen，传 NULL 直接段错误。
这两个变量本该由**设备自己的** first-stage init 设好，GSI 里没有，我们原先
的 envp 也只给了 PATH/ANDROID_ROOT/ANDROID_DATA。
→ first_stage.c 的 envp 补 `INIT_STARTED_AT=0` / `INIT_SELINUX_TOOK=0`。
**实测修复成功**：日志越过 `Using Android DT directory`、`restorecon`，
`init second stage started!` 正常打印。

### 3.6 坑四：`/dev/socket` 没建（补了，但非根因）

补完 SIGSEGV 后，init 仍在 property 阶段后静默重启。怀疑
`StartPropertyService()` 要在 `/dev/socket` 建 `property_service` socket，
而 first_stage 只建了 `/dev/block`、`/dev/pts`。
→ 补 `mkdir("/dev/socket")`（及 `/dev/shm` `/data` `/mnt` `/odm` `/product`）。
**实测日志里出现了 `avc: denied { relabelfrom } for name="socket"`，
说明 socket 确实被用了，但重启点没变 —— 不是根因。**

### 3.7 坑五：phh GSI 没有主 `/init.rc`（补了，仍未解决）

两个 GSI（Havoc A10 / LineageOS 17.1 MT6580 专用）里都**没有** `/init.rc`
和 `/system/etc/init/hw/init.rc`。AOSP 10 `LoadBootScripts`（init.cpp:127）：

```cpp
std::string bootscript = GetProperty("ro.boot.init_rc", "");
if (bootscript.empty()) {
    parser.ParseConfig("/init.rc");          // 默认读这里
    parser.ParseConfig("/system/etc/init");  // 等目录
    ...
}
```

phh GSI 的设计是靠 vendor 提供主 init.rc、用 `ro.boot.init_rc` 指过去；
K5 的 vendor 是 tmpfs 现造的没这文件 → 两边都缺。
→ 写了最小主 `kernel/gsi/init.k5.rc`（trigger 链 + class_start + ueventd），
CI 用 `--extra "init.rc=..."` 塞进 ramdisk。
**实测仍未解决**：加进去后日志里没有任何 `ParseConfig`/`class_start` 输出，
重启点依旧 —— 要么 init.rc 没被读到，要么 reboot 发生在 LoadBootScripts 之前。
另外这两个 GSI 是 phh 系，`init.legacy-gsi.rc` 会 import
`/system/etc/init/gsi/init.vndk-27.rc`，device tree 也需要 `firmware/android`
节点配合，下周从这条线继续查。

### 3.8 当前卡点：init 主动 reboot(2)（2026-12-13 晚重大进展）

**现象**（`_dev/uart_921600_261213_173909.log`，两轮一致）：

```
6.221  init: init second stage started!
6.225  init: Could not read properties from '/vendor/etc/selinux/vendor_property_contexts'
6.227  init: Could not read properties from '/vendor/etc/selinux/nonplat_property_contexts'
6.278  init: Using Android DT directory /proc/device-tree/firmware/android/
6.287  init: Running restorecon...
6.299  init: Couldn't load property file '/vendor/default.prop': No such file
6.301  init: Couldn't load property file '/vendor/build.prop': No such file
6.303  init: Couldn't load property file '/odm/etc/build.prop': No such file
6.346  [msdc]msdc power off          ← 43ms 后直接进入 shutdown
6.359  [PWM] disp_pwm_set_backlight level=0
6.361  [PMIC] ******** MT pmic driver shutdown!! ********
6.367  Unable to handle kernel NULL pointer dereference at 00000078
       PC: lm3642_init+0x18  LR: lm3642_set_driver+0xdc
7.531  kernel_restart ← SyS_reboot+0x1c0 ← ret_fast_syscall
       r8=fee1dead（LINUX_REBOOT_MAGIC1）
7.540  exception reboot → LK 自愈回 FASTBOOT
```

#### 关键结论：不是崩溃，是 init 主动、静默地调了 `reboot(2)`

之前把它当"无 backtrace 的神秘重启"，其实 backtrace 一直都在——只是它是
**内核 shutdown 路径的栈**，不是 init 崩溃栈。完整调用链：

```
ret_fast_syscall → SyS_reboot(MAGIC1=fee1dead) → kernel_restart
  → device_shutdown → platform_drv_shutdown → flashlight_shutdown
  → fl_uninit → lm3642_set_driver → lm3642_init → NULL deref
```

- `lm3642_init` 的 Oops **发生在 reboot 之后**（device_shutdown 里），
  是"机器本来就在关机"的副作用，**不是根因**。之前判断对了，现在有栈为证。
- PID=1、Comm=init 发起的系统调用。init 自己决定重启，且**不打 fatal 日志**。

#### 为什么"静默"——AOSP 10 源码对照

`system/core/init/init.cpp`（android-10.0.0_r47）的 `property_changed()`：

```cpp
if (name == "sys.powerctl") {
    shutdown_command = value;
    do_shutdown = true;      // 下一个主循环命令前立即处理，绕过事件队列
}
```

主循环检测 `do_shutdown` 后调 `HandlePowerctlMessage` → `RebootSystem()` → `reboot(2)`。
**这条路径不打任何日志**——与日志现象完全吻合。相比之下 SIGSEGV/fatal 会走
`InitFatalReboot` 并打印 `Received signal...` / backtrace，本次都没有，因此可以反推：
**是某个模块 setprop 了 `sys.powerctl`，而不是 init 崩溃。**

#### 触发源推断（待验证）

日志停在 property 加载（恰好此时加载 `/vendor/*.prop` 失败），紧接着就重启。
GSI 镜像里搜到：

- `sys.powerctl` ↔ `reboot,adb` / `init.svc.gsid` / `Unable to start gsid`
  在镜像中是相邻的——即 **gsid 服务起不来时会设 sys.powerctl**。
- 而 gsid 依赖 vendor：我们的 `/vendor` 是 tmpfs 假分区，缺
  `default.prop`、`build.prop`、`vendor_property_contexts`、`nonplat_property_contexts`。
- phh GSI 的 `init.legacy-gsi.rc` 只是 `import /system/etc/init/gsi/init.vndk-27.rc`
  （内容是 `setprop ro.vndk.version 27`），**不含 reboot**，已排除它直接触发。

**因此最可能链路**：空 vendor → gsid（或 vendor-dependent 逻辑）启动失败 →
`setprop sys.powerctl <值>` → init 静默 reboot。

#### 本次已做的修复（只改代码，未编译）

`kernel/gsi/first_stage.c` 在 tmpfs vendor 里补写：

| 文件 | 内容要点 |
|---|---|
| `/vendor/etc/selinux/vendor_property_contexts` | `sys.powerctl → powerctl_prop`、`vendor. → vendor_prop` |
| `/vendor/etc/selinux/nonplat_property_contexts` | 注释占位 |
| `/vendor/default.prop` | `ro.vendor.build.version.release=10` |
| `/vendor/build.prop` | vendor brand/device/fingerprint + `ro.vndk.version=27` |

目的：让 property 阶段不再报 "Couldn't load"，给 gsid 一个像样的 vendor，
看能否消除 sys.powerctl 触发。

#### 下周方向（按优先级）

1. **编译验证本次 vendor 补全**：重编 boot → 刷入 → 抓日志，看
   `Couldn't load property file` 是否消失、还是否 43ms 重启。
2. **抓 `sys.powerctl` 的具体值**（决定性证据）：init 的 `property_changed()` 不打印它，
   但有两条路可拿：
   a. 内核 `SyS_reboot` hook 打印调用进程 + 用 `bpfTrace`/kprobe 抓 setprop；
   b. 更简单——**在 GSI 的 `/system/build.prop` 或 ramdisk init.rc 里加
      `on property:sys.powerctl=* /system/bin/...`**，但重启太快可能来不及；
   c. 最稳：把 A10 init 的日志级别调高，或直接给 GSI 的 init 打 patch 让
      `HandlePowerctlMessage` 打印 `shutdown_command`（下周若方便重做 GSI）。
3. **如果确认是 gsid**：phh GSI 允许用 `ro.boot.init_rc` 指向自己的 init.rc，
   可在其中 disable gsid，或提供最小 vendor 让 gsid 满足。
4. 备用：核对 `/proc/device-tree/firmware/android/` 的 `compatible=android,firmware`
   （AOSP `process_kernel_dt()` 要求这个值，不满足会跳过 DT 属性导入）。

**设备现状**：停在 FASTBOOT MODE，序列号 `HFKCLB0146994`，可直接 fastboot 操作。
boot 已刷最新版（含 3.5~3.7 修复，但**不含今天新补的 vendor 内容，未编译**），
system 里是 LineageOS 17.1 MT6580 GSI。

### 3.9 坑六：`Duplicate prefix match detected for 'sys.powerctl'`（✅ 已修，`73c73326`）

3.8 补完 vendor 后第一次编译刷入（`_dev/uart_921600_195541.log`）立刻暴露新错误：

```
6.054  init: init second stage started!
6.058  init: Unable to serialize property contexts: Duplicate prefix match detected for 'sys.powerctl'
6.060  init: Failed to initialize property area
6.095  init: #00 pc ... InitFatalReboot()+54
6.096  init: #01 pc ... InitAborter
6.099  init: #03 pc ... property_init()+142
6.100  init: #04 pc ... SecondStageMain()+280
6.104  [msdc]msdc power off          ← 同步走 shutdown
```

- **根因**：3.8 在 `vendor_property_contexts` 里写了 `sys.powerctl → powerctl_prop`
  和 `vendor. → vendor_prop`；而 `plat_property_contexts` 里**已经有**
  `sys.powerctl`（第 28 行）、`vendor.`（第 175 行）、`ro.vendor.`、`ro.product.`、`ro.vndk.`
  以及 `* → default_prop` 兜底。AOSP 10 `BuildTrie()` 遇到重复前缀直接失败，
  `property_init()` 接着 `LOG(FATAL) "Failed to initialize property area"` → InitFatalReboot。
- **修法**：`vendor_property_contexts` 改成**纯注释占位**（只为消除 "Could not read properties"
  警告，内容一行规则都不写）；`nonplat_property_contexts` 同样保持纯注释。
- **教训**：vendor 侧 `*_property_contexts` **只允许写 plat 没有的前缀**；
  不确定就查 `plat_property_contexts` 或干脆空着（有 `*` 兜底不会缺上下文）。
- **验证**（`_dev/uart_921600_261219_211204.log`）：该行报错消失，
  `Using Android DT directory` → `SELinux: Loaded file_contexts` → `Running restorecon...` →
  正常进入属性加载，不再在 property_init 处 fatal。

### 3.10 坑七：`/system` 挂载 ENXIO 竞态 —— first_stage 跑在 mmc probe 之前（✅ 已修，`877d560`）

3.9 修完后连续三轮都是（`_dev/uart_921600_261219_202113.log`）：

```
[k5fs] first-stage init up
[k5fs] MOUNT /system FAILED err=0x00000006        ← errno 6 = ENXIO（设备节点还不存在）
...
5ms 之后内核才：mmc0: new HS200 MMC card / mmcblk0: p1 .. p22
```

- **根因**：`/init` 作为 ramdisk init 执行得很早，eMMC 还没枚举完，
  `/dev/block/mmcblk0p18` 根本不存在 → `open()` 失败返回 `-ENXIO`。
  上一次能挂上属于"刚好赶上"的时序运气。
- **修法**：`first_stage.c` 加 `SYS_nanosleep(162)` 封装 `msleep_()` 和
  `wait_blk(path, max_ms)`：每 20ms 试 open 一次，最多等 8000ms；
  挂 `/system` 前先 `wait_blk("/dev/block/mmcblk0p18", 8000)`，日志打印等待毫秒数。
- **验证**（`877d560`，`_dev/uart_921600_261219_211204.log`）：
  `[k5fs] wait mmcblk0p18 ok ms=0x00000000` → `EXT4-fs (mmcblk0p18): mounted filesystem` →
  `/system mounted (ext4 ro)` → `exec /system/bin/init selinux_setup` →
  `SELinux: Loaded policy` → `init second stage started!`。
- 备注：此时 `/vendor`（p19）挂载仍失败 `err=0x13 (ENODEV)` 走 tmpfs 桩兜底；
  tmpfs 桩内容见 first_stage.c，后续若要真 vendor 需解决 p19 镜像/挂载。

### 3.11 当前卡点：second stage 在 `Setting product property ro.product.brand` 后 40ms 静默 reboot（❓ 处理中）

去掉 Duplicate 前缀并等过 mmc 之后，启动已经走到第二段 init 的**属性加载末尾**
（`_dev/uart_921600_261219_211204.log`，两次启动完全一致）：

```
6.051  init second stage started!
6.091  init: Using Android DT directory /proc/device-tree/firmware/android/
6.099  selinux: SELinux: Loaded file_contexts
6.101  init: Running restorecon...
6.113  Couldn't load property file '/odm/etc/build.prop' ...
6.117  Couldn't load property file '/product/build.prop' ...
6.119  Couldn't load property file '/product_services/build.prop' ...
6.120  Couldn't load property file '/factory/factory.prop' ...
6.131  init: Setting product property ro.product.brand to 'Android' (from ro.product.vendor.brand)
6.171  [msdc]msdc power off          ← 40ms 后直接 reboot，中间没有任何日志
7.34   kernel_restart ← SyS_reboot ← ret_fast_syscall   （InitFatalReboot 没有 backtrace 行）
```

**和 3.9 的 fatal 对比**：3.9 的 LOG(FATAL) 路径在 reboot 前会打印一串
`#00 pc ... InitFatalReboot / InitAborter ...` backtrace；这里**一行都没有**，
而且 `Setting product property` 后面本该还有
`ro.product.device / manufacturer / model / name` 四行（GSI 里只有
`ro.product.vendor.*` 与 `ro.product.system.*`，没有裸 `ro.product.*`），也全没出现。
也就是说死在设置 `ro.product.brand` 之后、打印 `ro.product.device` 之前。

**当前尝试**（提交 `f0e2b07`）：在 first_stage 的 `/vendor/build.prop` 桩里直接把
`ro.product.brand/device/manufacturer/model/name` 以及 `ro.build.fingerprint` 预置好，
让 `property_initialize_ro_product_props()` 与 `property_derive_build_fingerprint()` 整个空转，
看能否越过 6.13 这个点。若越过 → 至少排除该推导路径；若仍同点 reboot → 说明
问题在 PropertySet 本身或之后紧邻的 `UmountDebugRamdisk()/fs_mgr_vendor_overlay_mount_all()/
StartPropertyService()`。

另注（Lineage 17.1 与 AOSP 10 的差异）：镜像里的 init 是 Lineage 17.1 版（带
`PropertyServiceThread` + socketpair；`property_load_boot_defaults()` 内多一个
`vendor_load_properties()` 钩子），init 字符串与 Lineage 源码对得上。

### 3.12 第二轮定位：静默 reboot 的入口 vs 被吞掉的 INFO 日志（2026-12-19 深夜）

**先排除两个假设**（两次实机，完全可复现）：

| 提交 | 改动 | 日志 | 结果 |
|---|---|---|---|
| `f0e2b07` | vendor `build.prop` 预置 5 个 `ro.product.*` + `ro.build.fingerprint`，让推导整个空转 | `_dev/uart_921600_261219_214611.log` | 推导不再执行，但仍 6.139 `Failed to umount /debug_ramdisk` → 6.17 msdc power off（~40ms）重启 ❌ |
| `1fe8571` | `init.k5.rc` 里每个阶段加 `write /dev/kmsg "K5RC: ..."` | `_dev/uart_921600_261219_220826.log` | **K5RC 一条都没打印**（连 action 队列都没进）→ 死在 `LoadBootScripts`/主循环之前 ❌ |

所以问题不在属性推导，也不在 init.rc 内容，而在 `UmountDebugRamdisk()` 之后到主循环之前这段。

**对 GSI 的 Lineage 17.1 `init` 做静态逆向**（`_dev/init_sym.elf`、`_dev/init_funcs.txt`、
`_dev/init_plt.json`、capstone+pyelftools；`.gnu_debugdata` 里约 1308 个函数符号）：

- `SecondStageMain`（0x34708）在 umount 之后的调用顺序（与源码逐条对上）：
  `umount("/debug_ramdisk")` 失败只打 `LOG(ERROR)` →
  `fs_mgr_vendor_overlay_mount_all()`（vndk=27 时 opendir 失败、空目录静默 return true）→
  `export_oem_lock_status()`（`GetBoolProperty("ro.oem_unlock_supported", false)` 为假直接 return，静默）→
  `StartPropertyService()` → `RegisterHandler(property_fd)` → `MountHandler` →
  `set_usb_controller()`（/sys/class/udc 不存在，静默）→ `SetupMountNamespaces()` →
  `InitializeSubcontexts()` → `LoadBootScripts()` → main loop。
- `RebootSystem(cmd, target)`（0x4bc24）：**第一句就是** `LOG(INFO) << "Reboot ending, jumping to kernel"`，
  但它被 `GetMinimumLogSeverity() <= 2`（INFO=2）包着；然后按 cmd 分派：
  `ANDROID_RB_POWEROFF(0xdead0004)` → `reboot(RB_POWER_OFF)`；
  `ANDROID_RB_RESTART2(0xdead0003)` → `syscall(__NR_reboot, 0xfee1dead, 0x28121969, LINUX_REBOOT_CMD_RESTART2, target.c_str())`；
  `ANDROID_RB_THERMOFF(0xdead0002)` → 看 `ro.thermal_warmreset` 再 RESTART2/`reboot(RB_POWER_OFF)`；
  返回则 `PLOG(ERROR) << "reboot call returned"` + `abort()`。
- `InitFatalReboot()`（0x4bdd0）：`fork()`；**子进程 `sleep(5)` 后** `RebootSystem(ANDROID_RB_RESTART2, init_fatal_reboot_target)`；
  **父进程** `Backtrace::Create/Unwind`，逐帧 `LOG(ERROR) << "#NN pc ..."`，然后同样 `RebootSystem(...)`。
  `init_fatal_reboot_target` 默认 `"bootloader"`，可被 cmdline `androidboot.init_fatal_reboot_target=` 改（我们没设）。
- 全 `.text` 扫描（16-bit BL/BLX 目标 + 函数边界匹配）：init 里通往 `reboot(2)` 的路径只有
  `DoReboot`（`HandlePowerctlMessage` → 主循环 `if (do_shutdown)`）和 `InitFatalReboot`（LOG(FATAL) via `InitAborter`、
  崩溃信号 handler），没有第三条路；`syscall(0x58)` 只在 `RebootSystem` 里。

**关键复盘（`_dev/uart_921600_195541.log`，Duplicate prefix fatal 那次）**：
`#06 pc ... _start_main` 打在 6.1033，6.1049 就是 `[msdc]msdc power off`（1.5ms 后），
也就是说 `RebootSystem()` 紧接着执行了，但它的 `LOG(INFO) "Reboot ending"` **同样没出现在串口**。
对照 libbase（Android 10 `base/logging.cpp`）：`gMinimumLogSeverity` 默认就是 `INFO(2)`，
`KernelLogger` 把 INFO 写 `<6>` 到 `/dev/kmsg`、没有任何过滤；`LOG(INFO)` 唯一的门就是 `GetMinimumLogSeverity()<=2`。
而 init 里只有 `do_loglevel`（init.rc 的 `loglevel` 命令）和 `handle_fstab` 调用 `SetMinimumLogSeverity`，
那时都还没跑到。→ **结论：在这段 early second-stage 里，INFO 级日志事实上会被跳过**（机制尚未完全钉死，
怀疑与 fatal/fork/backtrace 之后 libbase 的状态有关，待查；但它已被实机日志坐实）。
因此「日志里没有 `Reboot start, reason:` / `Reboot ending` / `#00 pc` backtrace」**不能**再用来排除
`DoReboot`/`InitFatalReboot` 路径 —— 这正是 3.11 里判断失误的地方。

**内核栈的再核对**：三次静默重启与 195541 的 fatal 都是
`SyS_reboot+0x1c0 → kernel_restart(buffer)`，`r4=ddca7e7c`（指向栈上 256B 的 buffer），
oops 寄存器 `r8=fee1dead` → 都是 `LINUX_REBOOT_CMD_RESTART2` 且**带 target 串**（不是 `RESTART(NULL)` 分支）。
另外重启时 device_shutdown 会踩到 `lm3642_init` 的空指针（`fl_uninit → lm3642_set_driver → lm3642_init+0x18`），
那只是重启流程里的附带 oops（最后靠 MTK `ipanic ... exception reboot` 真的复位），不是根因。

**下一步实验（提交 `d025a8b`，CI 3 分钟出包）**：`scripts/patch_bringup_dbg.py` 加第 4 段，给内核
`kernel/reboot.c` 插 `K5DBG3`（pr_emerg）：
1. `SyS_reboot` 入口：`pid/comm/magic1/magic2/cmd/arg`；
2. `RESTART2` 在 `kernel_restart(buffer)` 前打印 `target=[...]`；
3. `RESTART` 打印 `(no target)`。

判读：`target=="bootloader"` → `InitFatalReboot`（fatal 或崩溃信号）；是 `reboot`/`recovery`/其它 →
`DoReboot`（`sys.powerctl`）。`RESTART (no target)` → 另一条分支（`reboot(RB_POWER_OFF)` 之类不会到这）。

### 3.13 第三轮：把「致命信号 + 用户态 fault PC」也塞进内核日志（K5DBG4，待实机）

**再次核对 195541 旧日志**（`l195541.txt` 是 4 次启动拼在一起的，其中一次是
`Unable to serialize property contexts: Duplicate prefix match detected for 'sys.powerctl'`
→ `Failed to initialize property area` 的 fatal）：这次把原始行都看了 ——
`init second stage started!`(INFO) **是打了的**，`#00..#06` 的 ERROR 帧也打了，
偏偏 `RebootSystem` 的 `LOG(INFO) "Reboot ending, jumping to kernel"` 还是没打出来。
说明 3.12 里「INFO 被跳过」更准确的说法是：**在 fatal/fork/backtrace 之后的 RebootSystem 里
`GetMinimumLogSeverity()` 已 >2（≤4，因为 ERROR 帧能打）**；至于谁把 `gMinimumLogSeverity`
抬到 3/4，暂时没找到（libbase.so 里只有 `SetMinimumLogSeverity` 能改，init 只在 `do_loglevel`/
`handle_fstab` 调）；也不排除 `RebootSystem` 的日志在这条路径里被别的状态吞掉。
反正确认：**不要再用「没看到 Reboot ending」来排除 RebootSystem 路径**。

**静态再核对（真实 `/tmp/gsi10/init`，带符号表 `_dev/init_sym.elf`）**：
- `SecondStageMain` 0x34718 一进来就 `bl InstallRebootSignalHandlers`（**无条件**，不是
  `if (REBOOT_BOOTLOADER_ON_PANIC)` 那种编译期开关的形态），安装 SIGABRT/SIGBUS/SIGFPE/SIGILL/
  SIGSEGV/SIGSTKFLT/SIGSYS/SIGTRAP handler（0x4bfd7）：`getpid()!=1` 就 `_exit(sig)`，pid 1 则直接
  `InitFatalReboot()`（**没有任何 LOG(FATAL) 文案**）。
- 另一条入口 `InitAborter`（0x6b0d9）在 `getpid()==1` 时也调 `InitFatalReboot`。
  `InitFatalReboot` 的 fork 失败分支（fork 返回 -1）只调 `RebootSystem`，不打任何帧日志。
- `RebootSystem` 日志分支检查 `GetMinimumLogSeverity()<=2`；`InitFatalReboot` 打 `#NN` 帧的
  分支检查 `<=4`（ERROR=4）。所以「完全没有任何 #NN / Failed to unwind」有两种可能：
  (a) 信号回调路径里 `Backtrace::NumFrames()==0` 且 Unwind 返回 true（静默空栈）；
  (b) 走到 `fork` 失败分支；  (c) 根本不是 fatal/信号入口而走了别的路径。
- 逐条核对 `SecondStageMain` 在 `umount("/debug_ramdisk")` 之后的调用（PLT 符号表：
  `0x78c80 fs_mgr_vendor_overlay_mount_all`、`0x78030 GetBoolProperty`、`0x41b04 StartPropertyService`）：
  `umount` 失败打 ERROR → `fs_mgr_vendor_overlay_mount_all()`（`ro.vndk.version=27` 时两个
  `opendir` 都失败，空目录 return true，**无日志**）→ `export_oem_lock_status()` 内联为
  `GetBoolProperty("ro.oem_unlock_supported", false)` 返回 false 直接跳过 → `StartPropertyService`:
  先通过全局函数指针 `property_set`（此时是 `InitPropertySet`，**会走 HandlePropertySet 的
  SELinux 权限检查**，和之前 `property_load_boot_defaults` 直接调静态 `PropertySet` 不同！）
  set `ro.property_service.version=2`，然后 `socketpair(AF_UNIX, SOCK_SEQPACKET|SOCK_CLOEXEC)`、
  `CreateSocket("/dev/socket/property_service")`、`listen`、起线程。这几个失败都会 `PLOG(FATAL)`
  且文案能打印（195541 已证明 FATAL 可打）。所以若在 `StartPropertyService` 之前挂了却一条 FATAL
  都没有，最可疑的是 **信号崩溃**（`property_set` 指针调用 / `selinux_check_access` /
  `property_info_area->GetPropertyInfo` 的空指针之类），而不是 3.11 猜的普通属性值问题。

**提交 `c517353`（CI `50505372896`，3 分钟 success）**：`scripts/patch_bringup_dbg.py` 加第 5 段
（锚点均用从同一仓库 `alps-9.0` 拉的真实 `kernel/signal.c`、`arch/arm/mm/fault.c` 离线验证过各命中 1 次）：
- `kernel/signal.c __send_signal()` 入口：送到 pid1 的致命信号打
  `K5DBG4: sig=%d code=%d pid1=%s from=%s/%d`（SIGSEGV/BUS/ILL/ABRT/FPE/SYS/TRAP/TERM/KILL）；
- `arch/arm/mm/fault.c __do_user_fault()`：pid1 用户态 fault 打
  `K5DBG4: user_fault sig=%d addr=%08lx fsr=%08x pc=%08lx lr=%08lx sp=%08lx base=%08lx`
  （base=mm->start_code，用来把 pc-base 对到 ELF 偏移，init 是 PIE）。
判读：`sig=11`(SIGSEGV) 看 `pc` 落在 init 的哪个函数/还是 libc；`sig=6`(SIGABRT) 则是
`abort()/CHECK` 一类；`sig=15`(SIGTERM) 说明有人给 init 发了信号；配合 K5DBG3 的
`target=[...]` 可 100% 区分入口。产物 `_dev/flash/boot-c517353.img`（sha256 `88d040ef…`，
7002112B，与 release asset digest 一致）。

**当前阻塞：电池 SOC=4%，fastboot 拒刷**：`Sending 'boot' ... FAILED (remote: 'low power, need battery charging.')`。
从 23:11 到 23:38 连续重试 25+ 次、约 27 分钟一直 low power，说明**在 fastboot 里连 USB 并没有把电充上去**
（或充电极慢）；需接充电头充一段时间（或用户手动换充电器），充够再跑
`python scripts/flash_gsi.py --boot _dev/flash/boot-c517353.img --port COM59 --capture 30 --wait 10`。
另：本地 git 提交 `9001548` 与远端 `c517353` 内容相同但 hash 不同（GitHub 代理 `git push` 反复
`CONNECT tunnel failed 502`，改用 GitHub Contents API 提交的文件；后续记得 fetch/reset 对齐）。

### 3.14 不是菜单问题：电池欠压 <= CLV(3450mV) 被 LK 拦住（2026-12-20 上午）

用户 12-20 上午反馈：按住电源重启后按音量上进入「模式选择菜单」（正常启动/recovery/fastboot），
音量上选择、音量下确认，三个模式都会「一确认就强制重启」。抓 COM59 10 分钟日志
（`_dev/uart_921600_261220_menu.log`）实锤：

- 菜单按键本身正常：`[VOL_UP]Key Detect, current select:1/2/0` 每 600ms 正常轮转；
- 确认后 LK 在 `mt65xx_bat_init` 判电量：
  ```
  [mt65xx_bat_init] check VBAT=3255 mV with 3450 mV
  [BATTERY] battery voltage(3255mV) <= CLV ! Can not Boot Linux Kernel !!
  ```
  条件为 **VBAT <= 3450mV** 即拒绝引导，随后走 `Kernel Low Battery Power Off Charging Mode` / 复位
  —— 三个模式都一样，因为任何模式都要过这一关；
- 充电状态：preloader `check VBAT=3296 mV with 3300 mV, start charging...` → `3441 mV ... stop charging`，
  在 ~3290↔3450mV 之间来回，**始终越不过 3450**；内核充电线程也只见 `SOC=0/1`、`Pre-CC mode charge`；
- 仅有两次 VBAT 刚好到 3450 被放行（日志 `lk boot mode = 9 ... jump to linux kernel`），
  随后 GSI init 仍是在 `Failed to umount /debug_ramdisk` → `msdc power off` → oops → `SyS_reboot+0x1c0`
  （第 1 次实机崩溃点与 12-19 两轮完全一致，说明根因 bug 还在）；
- fastboot `low power, need battery charging.` 是同一原因（LK 下载前电量门槛）。

结论：电池老化/电量耗尽，VBAT 卡在 3.3~3.45V 临界线（CLV=3.45V）以下；需更换电池或用外置充电器
把电池充起来。LK 低电充电模式本身只会在 3300↔3450mV 间充放，靠它很难自行越线。


### 3.15 电池装上后：LK 放行但内核 4.5s 报 Battery is not exist 关机（2026-12-20 14:49）

14:47 设备出现在 fastboot，后台看守刷入 `_dev/flash/boot-c517353.img`（K5DBG3+K5DBG4）成功；
14:49 那次启动的串口日志（`_dev/uart_921600_261220_k5dbg.log`）显示：

- LK：`check VBAT=3646 mV with 3450 mV` 放行 → `lk boot mode = 0`、`lk boot reason = 2sec_reboot` →
  `jump to linux kernel 32Bit`，内核 4.9.117+ 正常起来；
- first stage init（`[k5fs]`）挂 system、写 sepolicy、`init: Compiling SELinux policy` 拉起 `secilc`，
  但 **4.568s** 时 `mtk charger_hv_` 线程报
  `[BATTERY] Battery is not exist, power off FAN5405 and system (3)` → `charging_set_power_off` →
  `kernel_power_off` → `device_shutdown` → `lm3642_init` 空指针 oops（`c07381e0`）→ `exception reboot`；
- 已打印的内核时间线只到 4.5s，**没有到 second stage init**（无 `Failed to umount`，也没有 K5DBG3/K5DBG4 输出）；
- 复位后 preloader 停在 `[PART] load lk ... No Battery / [0xE]=0x1005 / [PLF]Wait for BAT insert` 循环 130+ 次。

对比 12-19 旧日志（`uart_921600_261219_220826.log`，电池在位）：`Battery is not exist` 0 次，
`check VBAT=3555 mV with 3300 mV, start charging...`，能跑到 6.1s 的 second stage。
→ 现在的电池没被内核充电驱动识别（接触不良/保护板断开或老化）；LK 的 VBAT 只是 PMIC 端电压，不能证明电池在位。

取数要点：`Battery is not exist` 出现即电池未识别；只有日志出现 `Battery is not exist` 0 次且走到
`Failed to umount /debug_ramdisk` 后才谈 K5DBG3/K5DBG4。

### 3.16 K5DBG5 实锤：反复重启是 init 里 LOG(FATAL) → InitFatalReboot：“recovery” 重启循环（2026-12-20 15:20–15:45）

15:19 查日志发现：之前 14MB 的 `uart_921600_261220_k5dbg.log` 累计 **52 次启动**，每次都在
`Failed to umount /debug_ramdisk` 后 40ms 左右走到内核 `SyS_reboot`：

```
K5DBG3: reboot(2) pid=1 comm=init magic1=fee1dead magic2=28121969 cmd=a1b2c3d4 arg=...
K5DBG3: RESTART2 target=[recovery]     ×52，target 全部是 recovery
```

K5DBG4 钩子（送给 pid1 的致命信号、用户态 fault PC/LR/SP）**一次都没触发** →
不是 SIGSEGV/SIGABRT 之类的崩溃信号，init 是自己同步调用 `RebootSystem()` 的。

补上 K5DBG5（`_do_fork` 里 `current->pid==1` 打印 clone flags）和 K5DBG3 栈转储后重新构建
（`7adcf05` 前的 `40b3b13` 内核，sha256 `8b5e1cd3…`），15:25 抓到 4 次完整启动
（`_dev/uart_921600_261220_k5dbg3.log`，每轮几乎相同）：

```
init: Failed to umount /debug_ramdisk                    (6.162)
K5DBG5: pid1 _do_fork flags=3d0f00                        (6.164)  ← pthread_create：
                                                                    CLONE_VM|FS|FILES|SIGHAND|THREAD|SYSVSEM|SETTLS|
                                                                    PARENT_SETTID|CHILD_CLEARTID = std::thread
K5DBG5: pid1 _do_fork flags=1200011                       (6.166)  ← bionic fork()：SIGCHLD|PARENT?|CHILD_SETTID|CHILD_CLEARTID
K5DBG3: reboot(2) ... cmd=a1b2c3d4                        (6.204)
K5DBG3: RESTART2 target=[recovery]
K5DBG3: lr=… pc=… base=…  stk[15]=init 0x4bec7、stk[33]=init 0x6b0f3
```

判读：
- `flags=3d0f00` 是 `std::thread`，对应 `StartPropertyService()` 末尾的
  `std::thread{PropertyServiceThread}.detach()` —— 说明 **StartPropertyService 已经走到最后**，
  property_init / property_load_boot_defaults / umount / vendor_overlay / socketpair /
  CreateSocket / listen 都成功了（否则前面就有 PLOG(FATAL) 或日志）；
- 1.9ms 后的 `flags=1200011` 是普通 `fork()`，栈里同时出现
  **0x4bec7 = InitFatalReboot 内 `bl RebootSystem` 的返回地址**和
  **0x6b0f3 = InitAborter 内 `bl InitFatalReboot` 的返回地址**，说明这次 fork 就是
  `InitFatalReboot()` 开头的 fork，即调用链确定是：
  `init 某处 LOG(FATAL)` → libbase `LogMessage::~LogMessage` → `Aborter()(msg)`
  → `InitAborter`（`getpid()==1`）→ `InitFatalReboot()` → fork（子进程 sleep 5s 不用管）
  → 父进程 Backtrace → `RebootSystem(RESTART2, init_fatal_reboot_target="recovery")`
  → `reboot(2)` → 内核 `kernel_restart`；
- `init_fatal_reboot_target` 在该 Lineage 17.1 init 里静态初值就是 "recovery"（.init_array 把全局
  0x7d1f8 写成短串 recovery），cmdline 没设 `androidboot.init_fatal_reboot_target`，所以和 K5DBG3 的
  `target=[recovery]` 完全吻合；
- **为什么日志看不到 FATAL 文案/回溯帧**：与 195541 不同，本轮 4 次启动里 `Failed to umount` 之后到
  `K5DBG5` 之间串口没有任何 init 行，`Reboot ending, jumping to kernel` 也没有（RebootSystem 只在
  GetMinimumLogSeverity()<=INFO 才打）；成因还没钉死（FATAL 文案、Backtrace 帧、Reboot ending 全静默），
  因此改用栈转储直接找调用点；
- 为什么是“反复重启”而不是关机：`RESTART2 target=recovery` 对 MTK LK 只是普通重启（不会切 recovery 槽），
  LK 每次照旧加载 boot 分区同一个内核 → init 每次在同一处 LOG(FATAL) → 无限重启循环；
- 致命点在 `StartPropertyService` 返回之后约 1.9ms 内，最可能是紧随其后的
  `epoll.RegisterHandler(property_fd, HandlePropertyFd)` 失败（`LOG(FATAL) << "Could not register epoll handler..."`）
  或 `MountHandler mount_handler(&epoll)`（fopen("/proc/mounts") 或 RegisterHandler 失败）。待下一轮
  栈扫描（`K5DBG3: stk+NNN` 只打印落回 init 代码段 [base, base+0x90000) 的 320 字栈槽）拿到
  SecondStageMain 里的返回地址即可对到精确分支。对应内核 `boot-7adcf05.img`（sha256
  `b5668bc91eae1285283c648e1888b094b35fc8d62150a1a03aa17baf492f96c9`，7002112B）已刷入 boot 分区；
  刷完设备重启回 preloader 停在 `No Battery / [0xE]=0x1005`（电池没在位），等装电池后开机，
  后台 `cap_stack.py` 已在抓 `_dev/uart_921600_261220_stack.log`。

顺带结论（用户问“电脑一插上机器就无法开机”）：插电脑 USB 时电充不进去（fastboot 27 分钟 0 进展），
而且电池不在位/LK 欠压门槛会直接停在 `No Battery / Wait for BAT insert` 或 `low battery charging mode`，
所以看起来就是“插电脑开不了机”；电池在位、电量 >3.45V 时才会放行内核。

---

### 3.17 栈扫描实锤根因：`SetupMountNamespaces()` 失败（`/apex` 不是挂载点）→ `PLOG(FATAL)` 死循环（2026-12-20 15:47–15:55）

电池装回后开机，`_dev/uart_921600_261220_stack.log`（2.8MB）抓到带 320 字栈扫描的完整启动：

```
K5DBG3: lr=7f607d5f pc=b62db118 sp=bee85b00 base=7f5bc000
K5DBG3: stk+015 7f607ec7   → init+0x4bec7  InitFatalReboot 内 bl RebootSystem 返回点
K5DBG3: stk+033 7f6270f3   → init+0x6b0f3  InitAborter 内 bl InitFatalReboot 返回点
K5DBG3: stk+053 7f5f25eb   → init+0x365eb  SecondStageMain 里 FATAL 块（LogMessageD1Ev 返回点）
K5DBG3: stk+073 7f5d2001   → init+0x16001  _start
```

用 `_dev/dis_init.py` 反汇编 `init+0x365a8..0x365ec`：
- 块首 0x365ae 调 `__errno`（PLOG）、0x365d2 `LogMessageCtor(severity=6=FATAL, line=0x2fd=765)`、
  随后 `operator<<` 的字符串是 **`"SetupMountNamespaces failed"`**（27 字节，0xb599），
  再 `LogMessageD1Ev`（0x365e6）→ 返回地址 0x365eb 正好是栈里的 stk+053；
- 查 `init.cpp:748-766`（/tmp/a10_init.cpp）：`StartPropertyService(&property_fd)` 后的顺序是
  `epoll.RegisterHandler(property_fd, HandlePropertyFd)`（若失败是另一条 `"Could not register epoll handler for property fd: "`，行 755，**没走这里**）
  → `MountHandler mount_handler(&epoll)`（fopen("/proc/mounts") 失败是另一条，**也没走这里**）
  → `if (!SetupMountNamespaces()) PLOG(FATAL) << "SetupMountNamespaces failed";`
- 全 text 线性扫 `bl 0x3bef8` 找到唯一调用点 0x353a2：`bl SetupMountNamespaces; cbnz r0, +; ... ble.w 0x365b2`
  （失败才进 0x365ae 这个 FATAL 块）——完全对上。

`SetupMountNamespaces()`（mount_namespace.cpp）失败条件只有三处：
1. `MakeShared("/", true)`：`mount(NULL, "/", NULL, MS_SHARED|MS_REC, NULL)` 失败；
2. `MakePrivate("/apex")`：`mount(NULL, "/apex", NULL, MS_PRIVATE, NULL)` 失败；
3. `IsApexUpdatable()` 为真时 `unshare/setns` 失败（本机属性缺省 false，走不到）。

内核 `do_change_type()` 要求 **目标路径必须是挂载点根**（`path->dentry == path->mnt->mnt_root`，
否则 `-EINVAL`；目录不存在则 `-ENOENT`）。而我们的 rootfs 是自写 first-stage 跑的 ramdisk 根：
`kernel/gsi/first_stage.c` 里 mkdir 了 /dev /proc /sys /data /cache /mnt /odm /product /system /vendor……
**唯独没有 /apex**，更不是挂载点 → `MakePrivate("/apex")` 必失败 → `SetupMountNamespaces()` 返回 false
→ `PLOG(FATAL)` → `InitFatalReboot` → `reboot("recovery")` → LK 不切槽 → **无限重启**。
（真机 Q first-stage init 会把 /apex 挂成 tmpfs 挂载点，我们漏了这一步。）

**修复**（`kernel/gsi/first_stage.c`，在 exec /system/bin/init 之前）：
```c
mkdir_("/apex");
r = do_mount("tmpfs", "/apex", "tmpfs", 0);
hexline("[k5fs] /apex tmpfs err=", (u32)(r < 0 ? -r : 0));
```
`MakeShared("/", true)` 随后递归把 / 下所有挂载设 shared，再 `MakePrivate("/apex")` 把 /apex 设私有，
与 A10 mount_namespace 设计一致。

顺带修正 3.16 的两个猜测：不是 RegisterHandler 失败，也不是 MountHandler/fopen("/proc/mounts") 失败，
两者都在实锤的 FATAL 之前且都过了；`PLOG(FATAL)` 变成 `LOG(FATAL)` 级别 6（本 libbase 的 FATAL=6）。
K5DBG 系列内核插桩暂留，等 A10 完全起来后再清掉。

---

## 4. 刷机踩的坑

| 现象 | 原因 | 做法 |
|---|---|---|
| `FAILED (remote: 'Unknown chunk type')` | fastboot 37 会把大镜像自动转 sparse，MTK LK 不认某些块类型 | `scripts/mk_sparse.py` 自己转，**只含 0xCAC1 raw 块** |
| `Invalid sparse file format at data block at 40` | sparse 块头写成了 16 字节（规范是 12） | 修正块头：type(2)+reserved(2)+chunk_sz(4)+total_sz(4) |
| release 直链下载经常只有一半 | 代理在 4MB 附近掐断 | `scripts/fetch_asset.sh` 用 `curl -C -` 断点续传，比对字节数 |
| 续传脚本用完字节数对但镜像坏了 | `curl -C -` 重定向/续传位置错位，把半截文件当已下载前缀继续拼 | **必须用 `scripts/dl_asset.py`**：1MB 一段显式 `Range`，校验 206+长度；下完再对 `sha256` == release asset 的 `digest` 字段 |
| 坏 boot 刷进去表现为 kernel **完全没输出** | LK 打完 `jump to linux kernel 32Bit` 后串口全静音，30s 无任何内核行（不是 hang 在 init，是内核根本没起来） | 校验镜像 sha256 后在刷；看到"静默在 jump 之后"先怀疑镜像损坏 |
| 大镜像不方便反复传 | — | `max-download-size = 128MB`，fastboot 会自动分包 |
| `fastboot flash boot` 报 `FAILED (remote: 'low power, need battery charging.')` | 电池电量过低（之前串口里 `SOC=(4,4)`），LK 拒绝写分区 | 先接充电头充到阈值；**fastboot 模式下连电脑 USB 27 分钟一直 low power（基本不充/极慢）**，不要靠它 |
| GitHub 代理偶发 `CONNECT tunnel failed 502` / `HTTP2 framing` / `unexpected eof`，`git push` 失败 | 本机到 github.com 的代理不稳（api.github.com 仍 200） | 重试；或直接用 GitHub Contents API（`PUT /repos/.../contents/<path>` 带 token）提交，CI 照常触发 |

**CI 缓存（2026-12-19 开启）**：`.github/workflows/build-mt6580-kernel.yml` 里
`actions/cache@v4` 缓存两样东西：交叉工具链（固定 key `k5-tc-lineage19.1-v1`，
命中就跳过 clone）+ ccache（key `k5-ccache-<kernel_ref>-<run_id>`，滚动恢复），
`make CC="ccache ${CROSS}gcc"`。首次 `877d560b` 全量约 7 分钟，后续应明显缩短。

一个很有用的性质：**LK 有启动失败自愈**。坏内核连续几次看门狗复位后，
会自动恢复出厂 boot 分区，并且常常直接停在 `FASTBOOT MODE` 等刷机；
之后 `fastboot` 可以继续用，不用按键。

---

## 5. 分区表（✅ 已完成）与 SD 卡（待办）

### 5.1 改分区表（已完成，设备实测验证）

原计划只是把 system 从 1.5G 扩到 3.0G；实际落地时一并把 vendor 加了进去，
最终布局见第 1 节表格：**system 2.1G / vendor 512M（新增）/ cache p20 /
userdata p21（4.09G，已重新格式化）**。前 17 项一个字节没动，主表 + 备份表
同步重写，LK 重启后打印已确认生效。

要点回顾（当时定下的原则，后续若再动表仍适用）：
- **前 17 个分区（含 preloader/lk/boot）绝对不动**，MTK 的 preloader 靠 GPT 定位自己，动了就真砖。
- preloader 和 LK 都自己解析 GPT（日志里 `[GPT_PL]` / `[GPT_LK]`），
  只要主 GPT 和备份 GPT（磁盘末尾）一致，就能识别。
- 这次没法等 adb root —— 原厂 5.1 的 adb 只有 shell、`/dev/block/mmcblk0`
  连读都不给，本机又没有 MtkClient（DA Stage2 卡住），
  所以改用 `kernel/gsi/gpt_install.c` 让 4.9 内核的 PID 1 在设备上直接改表。
- 改完必须重新格式化 userdata（`make_f2fs` / `mke2fs`），数据反正要清。
- **LK 的 fastboot 分区名表仍是旧的 21 项、没有 vendor**，`fastboot flash vendor`
  会报 `partition table doesn't exist`；vendor 目前靠 first-stage 的 tmpfs 兜底。
  后续若要真刷 vendor，得先解决 LK 侧的名字表（或换支持新表的 LK）。

> 教训：改完 GPT 之后，**fstab 里的分区号必须跟着后移**（见第 1 节编号陷阱），
> 否则 `/data` 会挂到 256M 的 cache 上。这次已同步修好。

**2026-12-19 第二次改表（vendor 512M → 256M，省 eMMC）**：细节见第 1 节末尾表格。
`scripts/make_gpt.py` 已改完并生成、上传 `k5-assets`；**设备上还没装**，
等 init 跑通后走 `build:gpt` 安装器，装完记得重新格式化新的 p21 userdata
（起始 0x588000 / 长度 0x8AFC00 / 4.34G）。system 完全不动。

### 5.2 SD 卡启动：软件层面是断的（2026-12-19 调查结论）

用户要求"先测试 SD 卡能不能当启动盘"。分三层查完，结论：**不能从 SD 卡引导启动，
但能把 /data（乃至 /system）放到 SD 卡当数据盘用**。

| 层 | 证据 | 结论 |
|---|---|---|
| LK | `lk.img` 里 `MSDC1` 仅 2 处，都是 `delete node mediatek,MSDC1`（删 DT 节点）；`msdc1/mmc1` 与分区访问 0 命中；有 `"factory image doesn't exist in SD card"` / `"please make sure the image is put in SD card"` 字符串，只用于 **factory.img（工厂镜像）** 流程 | ❌ 正常启动无 SD 引导路径，只认 msdc0(eMMC) |
| 内核 msdc1 | dts：`host_function = MSDC_SD`、`cd-gpios = <&pio 3 0>`、`cd_level = MSDC_CD_LOW`；日志 `[msdc]DT probe msdc1!`、`Got CD GPIO`、`device renamed to externdevice` | ✅ SD 控制器正常 probe |
| 实测识别 | 旧日志 `_dev/uart_921600_261213_130345.log`：`mmc1: new ultra high speed SDR104 SDHC card`、`mmcblk1: mmc1:0001 SD16G 7.50 GiB`（无分区表）；探测在开机 7~9s，最近几轮 3~4s 就重启所以等不到 | ✅ 卡能识别，只是没有分区表 |

AOSP 10 `fs_mgr_mount_all()` 对 fstab 里带 `formattable` 的项：分区 `partition_wiped()`
为真（或整盘无分区表/全零，且 errno 不是 EBUSY/EACCES）时会自动 `fs_mgr_do_format()`
mkfs ext4 再重试挂载 → 把 `/data` 指到 mmcblk1 的方案可行，卡需有分区表或被擦空。

**仍可走的路**（同样不磨损 eMMC 寿命）：

1. **把 `/data` 放到 SD 卡**：改 ramdisk 里的 `fstab.mt6580`，`/data` 指向
   `/dev/block/mmcblk1p1`（带 `wait,check,formattable`，首次自动格式化）；
   日常写入全落在 SD，eMMC 只读。
2. **进一步把 `/system` 也放到 SD**：同样改 fstab，system 从 SD 挂载，
   升级系统就是换一张卡 —— 这是"一个字节都不写 eMMC"的终极形态。
   代价是 SD 随机读比 eMMC 慢，首次启动和 dex2oat 会明显变慢。
3. 引导（preloader/lk/boot）仍在 eMMC，但 boot 分区只在换内核时写一次。

> 实践顺序建议：先让 A10 能起来 + adb 可用 → 再改 fstab 把 data 挪到 SD →
> 最后再考虑 system 上 SD 和改分区表。

---

## 6. 常用命令速查

```bash
# 串口抓日志（CH340 重新枚举后是 COM59，不是以前的 COM61；921600 8N1）
python scripts/uart_capture.py COM59 921600 30

# 下载 CI 产物（1MB 分段 Range，自动校验长度；下完比对 sha256 == release asset digest）
GITHUB_TOKEN=xxx python scripts/dl_asset.py <asset_id> Ralsei2011/listenner-k5 out.img [size]
sha256sum out.img    # 必须等于 API 里该 asset 的 digest: sha256:...

# 刷 boot 并抓 30s 串口
python scripts/flash_gsi.py --boot _dev/flash/boot-<sha>.img --port COM59 --capture 30 --wait 10

# raw ext4 → 只含 raw 块的 sparse（LK 认这个）
python scripts/mk_sparse.py system.img system.simg --chunk 120M

# 刷写
fastboot flash boot boot-k5.img
fastboot flash system system.simg

# 回滚（备份里原厂镜像）
fastboot flash boot  D:/img/Listennerk5/backup/.../boot.img
fastboot flash system D:/img/Listennerk5/backup/.../system.img
```
