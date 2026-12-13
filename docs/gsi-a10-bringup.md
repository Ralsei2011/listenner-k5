# Listenner K5 (MT6580) 跑 Android 10 GSI —— 移植记录

> 目标：512MB RAM / 8GB eMMC 的学习机，从原厂 Android 5.1 + 3.10 内核，
> 换成 **4.9 内核 + Android 10 arm-aonly GSI**。
>
> **2026-12-13 收尾状态（详见 3.5~3.8）：**
> - 内核侧 ✅ 完全跑通（串口全程可读）。
> - 分区表 ✅ 已改并在设备上验证：system 2.1G / 新增 vendor 512M /
>   cache p20 / userdata p21（前 17 项没动，备份 GPT 同步重写）。
> - GSI ✅ 已真正刷进 system（之前是空的，`/system/bin/init NOT found`）。
> - first-stage init ✅ 挂 /system + /vendor、SELinux 现场编译加载成功
>   （18598 规则 / 1274 类型）、`init second stage started!` 正常。
> - SIGSEGV ✅ 根因找到并修复（缺 `INIT_STARTED_AT`/`INIT_SELINUX_TOOK`
>   两个环境变量，导致 `property_set(getenv(...))` 对 NULL 做 strlen）。
> - **当前卡点 ❌：init 走完 `restorecon` + property 加载后静默 `reboot()`，**
>   **没有 backtrace、没有 fatal 日志。换 GSI、补 `/dev/socket`、塞 `/init.rc`**
>   **都无效，根因未定 —— 下周继续（见 3.8）。**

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
6. 造最小 `/vendor`（tmpfs）并写 `plat_sepolicy_vers.txt` + `nonplat_sepolicy.cil`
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

### 3.8 当前卡点与下周计划（未完成）

**现象**：init 每次固定走到这里就静默 `reboot()`：

```
init: init second stage started!
init: Could not read properties from '/vendor/etc/selinux/vendor_property_contexts'
init: Using Android DT directory /proc/device-tree/firmware/android/
init: Running restorecon...
init: Overriding previous 'ro.' property ...
init: Couldn't load property file '/vendor/default.prop': No such file or directory
init: Couldn't load property file '/vendor/build.prop': No such file or directory
init: Couldn't load property file '/odm/etc/build.prop': No such file or directory
→ Unable to handle kernel NULL pointer dereference at 00000078
  （lm3642_init Oops，在 device_shutdown 里，是 reboot 的副作用）
→ 看门狗复位 → LK 自愈回 FASTBOOT
```

**已排除**：换 GSI（两版都试过）、补 `/dev/socket`、塞 `/init.rc`、补 vendor 分区。
**没有** backtrace、没有 fatal 日志 —— 不是信号崩溃，是 init 主动 `reboot()`。

**下周方向**（按优先级）：
1. 在内核 `SyS_reboot` 里插 `dump_stack()` + 打印 pid/时间戳，重编内核，
   精确定位 init 是从哪一行调的 reboot（用户态栈可以用 `dump_stack` 的
   LR 链或直接 `show_stack` 看）。
2. 核对设备树 `/proc/device-tree/firmware/android/` 下的 `compatible` /
   `flashlocked` 等节点 —— init 的 `process_kernel_dt()` 会读它们，
   A10 的 `IsGsiRunning()` / vbmeta 判断可能因此触发 reboot。
3. 给 tmpfs vendor 补 `build.prop` / `default.prop` / property_contexts，
   消除 property 阶段的 "Couldn't load" 后再看是否还重启。
4. 考虑换 phh 官方配套的 ramdisk 方案，或直接用 phh 的
   `init.legacy-gsi.rc` 路径（`ro.boot.init_rc` 指向它）。

**设备现状**：停在 FASTBOOT MODE，序列号 `HFKCLB0146994`，可直接 fastboot 操作。
boot 已刷最新版（含全部 3.5~3.7 修复），system 里是 LineageOS 17.1 MT6580 GSI。

---

## 4. 刷机踩的坑

| 现象 | 原因 | 做法 |
|---|---|---|
| `FAILED (remote: 'Unknown chunk type')` | fastboot 37 会把大镜像自动转 sparse，MTK LK 不认某些块类型 | `scripts/mk_sparse.py` 自己转，**只含 0xCAC1 raw 块** |
| `Invalid sparse file format at data block at 40` | sparse 块头写成了 16 字节（规范是 12） | 修正块头：type(2)+reserved(2)+chunk_sz(4)+total_sz(4) |
| release 直链下载经常只有一半 | 代理在 4MB 附近掐断 | `scripts/fetch_asset.sh` 用 `curl -C -` 断点续传，比对字节数 |
| 大镜像不方便反复传 | — | `max-download-size = 128MB`，fastboot 会自动分包 |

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

### 5.2 SD 卡启动：软件层面是断的

`lk.img` 里搜 `msdc1` / `mmc1` **0 次命中**：分区表、`part_get_info`、文件系统
全绑在 msdc0（eMMC）上，SD 槽走 msdc1，LK 眼里只是一块数据盘。
启动介质由 preloader 的 DWS/EMI 配置和硬件 strapping 决定，出货即固定 eMMC。

**但目标可以换个方式达成**（同样不磨损 eMMC 寿命）：

1. **把 `/data` 放到 SD 卡**：改 ramdisk 里的 `fstab.mt6580`，`/data` 指向
   `/dev/block/mmcblk1p1`（或整卡 `mmcblk1`）。日常写入全落在 SD，eMMC 只读。
2. **进一步把 `/system` 也放到 SD**：同样改 fstab，system 从 SD 挂载，
   升级系统就是换一张卡 —— 这是"一个字节都不写 eMMC"的终极形态。
   代价是 SD 随机读比 eMMC 慢，首次启动和 dex2oat 会明显变慢。
3. 引导（preloader/lk/boot）仍在 eMMC，但 boot 分区只在换内核时写一次。

> 实践顺序建议：先让 A10 能起来 + adb 可用 → 再改 fstab 把 data 挪到 SD →
> 最后再考虑 system 上 SD 和改分区表。

---

## 6. 常用命令速查

```bash
# 串口抓日志（CH340, COM61, 921600 8N1）
python scripts/uart_capture.py COM61 921600 120

# 断点续传下载 CI 产物
GITHUB_TOKEN=xxx bash scripts/fetch_asset.sh <asset_id> <size> out.img

# raw ext4 → 只含 raw 块的 sparse（LK 认这个）
python scripts/mk_sparse.py system.img system.simg --chunk 120M

# 刷写
fastboot flash boot boot-k5.img
fastboot flash system system.simg

# 回滚（备份里原厂镜像）
fastboot flash boot  D:/img/Listennerk5/backup/.../boot.img
fastboot flash system D:/img/Listennerk5/backup/.../system.img
```
