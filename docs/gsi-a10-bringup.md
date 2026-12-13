# Listenner K5 (MT6580) 跑 Android 10 GSI —— 移植记录

> 目标：512MB RAM / 8GB eMMC 的学习机，从原厂 Android 5.1 + 3.10 内核，
> 换成 **4.9 内核 + Android 10 arm-aonly GSI**。
> 内核侧已完全跑通；用户态引导链（第一阶段的 init）已打通到 SELinux 编译，
> 剩下的是"没有 vendor 分区"带来的一连串问题。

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
| p11 | expdb | 10M | | **没有 vendor 分区** | |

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

## 5. 待办：分区表与 SD 卡

### 5.1 改分区表（一劳永逸）

现状限制：`system` 只有 **1.5G**，A10 GSI（1.28G）刚好塞得下，A11 以上基本没戏；
`userdata` 5.2G 又明显富余。

可行方案（GPT 里 system 与 userdata 相邻，直接改边界即可）：

```
system    1.5G  →  3.0G   （起始 sector 0x54000 不变，nr_sects 加大）
userdata  5.2G  →  3.7G   （起始 sector 后移）
```

要点：
- **前 17 个分区（含 preloader/lk/boot）绝对不动**，MTK 的 preloader 靠 GPT 定位自己，动了就真砖。
- preloader 和 LK 都自己解析 GPT（日志里 `[GPT_PL]` / `[GPT_LK]`），
  只要主 GPT 和备份 GPT（磁盘末尾）一致，就能识别。
- 最安全的做法：**等 GSI 能把 adb root 跑起来之后，在机器上用 `sgdisk`
  改（GSI 自带 `/system/bin/sgdisk`）**，不要从 Windows 端盲写。
- 改完必须重新格式化 userdata（`make_f2fs` / `mke2fs`），数据反正要清。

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
