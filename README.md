# Listenner K5 (MT6580) — 固件备份 / 编译工作区

倾听者 K5 学习机的全分区 readback 备份与改造工作区。
本仓库**只放脚本、工作流和文档**，不放镜像（单文件 >100MB 会被 GitHub 拒绝，且仓库会变得不可用）。

## 设备信息（实测）

| 项 | 值 |
|---|---|
| SoC | MediaTek MT6580，4×Cortex-A7，32-bit only |
| 内核 | Linux 3.10.x（MTK L1.MP6），zImage / ARM32 |
| 系统 | Android 5.1 / SDK 22 / LMY47I（user, test-keys） |
| 固件 | K5_ZH_YT_V2.7.0，2023-11-30 编译 |
| 平台路径 | device/magcomm/magc6580_we_l |
| ABI | armeabi-v7a, armeabi（无 64 位） |
| 分区 | 21 项：preloader/proinfo/nvram/protect1-2/seccfg/lk/boot/recovery/para/logo/expdb/frp/nvdata/metadata/oemkeystore/secro/keystore/system/cache/userdata/flashinfo |
| 关键尺寸 | system 0x60000000 (1.5 GiB)、cache 0x10000000 (256 MiB)、userdata 0x14C780000 (5.2 GiB) |
| Treble | 无 vendor 分区、无 vbmeta、无 VNDK、无 ro.treble.enabled |

备份来源：`D:\img\Listennerk5\backup\GeekFlashTool_Readback_20261212200114041`

## 硬件指纹（实测，ADB + lk.img 双重确认）

| 部件 | 型号 | 证据 |
|---|---|---|
| 屏 | **Sitronix ST7701S / BOE IPS / 480×640 / DSI0** | lk.img 内 LCM 名 `st7701s_wvga_boeips24`；fb0 `U:480x640p-0` |
| 触摸 | **FocalTech FTS（ft6x06，chip_id=0x64），i2c-1 @0x38，驱动名 `FT`** | last_kmsg `FTS Touch Panel Device Probe PASS` / `/sys/bus/i2c/drivers/FT/1-0038` |
| 音频功放 | **Awinic AW87xxx**（i2c） | last_kmsg `aw87xxx_i2c_probe` / `/sys/bus/i2c/drivers/aw87xxx_pa` |
| 相机 | kd_camera_hw + DW9714AF / FM50AF（VCM） | `/sys/bus/i2c/drivers/` |
| 触摸分辨率 | 480×640 | last_kmsg `TPD_RES_X = 480, TPD_RES_Y = 640` |
| 子 PMIC | MT6311 | lk.img `update_mt6311_chip_id` |
| 内核 | 3.10.72，gcc 4.8，构建于 2026-08-13 | `/proc/version` |

移植缺件（候选内核树里都没有，需自行补）：`st7701s` LCM 驱动、`aw87xxx` 功放驱动、机型配置。

## 三级目标

不采用 Android Go。目标为 **8.1/9 Treble vendor 打底 + `arm-aonly`（32 位 binder）GSI**，
上层 GSI 用 Android 10/11 的 `*-arm-aonly-*` 变体（MT6580 有大量实刷成功的先例）。

## 目录

```
.github/workflows/build-mt6580-kernel.yml   内核交叉编译流水线（默认 k80 alps-9.0 / Linux 4.9.117）
.github/workflows/hw-fingerprint.yml        阶段 0：硬件指纹扫描（挖 LCM / 触控 / 功放型号）
kernel/lcm/st7701s_wvga_boeips24/           K5 面板驱动（序列逐字节取自 lk.img）
kernel/dts/k5_bsp.dts                       K5 板级设备树（引脚按实机 mtgpio 快照对齐）
scripts/apply_overlay.py                    注入面板驱动 + 板级 dts + 改 defconfig / lcm_driver_list
scripts/parse_gpio.py                       mtgpio 快照 -> pinfunc 功能名
scripts/fix_dct_py3.py                      MTK tools/dct 的 py2→py3 转换（DrvGen 在 prepare 阶段必跑）
scripts/mkbootimg_legacy.py                 无依赖 boot.img 打包器（K5 原始头参数已内置）
scripts/hw_fingerprint.py                   指纹脚本本体，可本地直接跑
docs/panel_st7701s_wvga_boeips24.md         面板逆向结果、时序推算、校准清单
docs/gpio_map.md                            GPIO 实测对照表（93 脚，与 k80 一致性比对）
docs/build-chain.md                         4.9 内核构建链、已踩平的坑、当前阶段边界
```

## 构建状态

`build-mt6580-kernel` 已跑通（run #6）：`k80 alps-9.0 (Linux 4.9.117)` + K5 面板驱动，
产物 `zImage`（Artifacts 里约 6.6 MB）。日志里可确认
`CC drivers/misc/mediatek/lcm/st7701s_wvga_boeips24/st7701s_wvga_boeips24.o`。

当前阶段已加入板级设备树，流水线目标改为 `zImage-dtb`（内核 + K5 dtb 拼接），
并会校验尾部 FDT magic。板级差异与依据见 `kernel/dts/k5_bsp.dts` 文件头注释。

**当前只出 `zImage`，不出 dtb**：dtb 依赖板级 `cust.dtsi`（GPIO/EINT/I2C 表），
k80 的 `.dws` 是旧二进制格式且在 Linux 下跑不了 DrvGen，K5 的引脚配置也得单独取。
这块属于下一步，详见 `docs/build-chain.md`。

## 流水线用法

### 1) build-mt6580-kernel

Actions → `build-mt6580-kernel` → Run workflow，默认值已经是可用组合：

- `kernel_repo`：`https://github.com/mrsnailo/android_kernel_mediatek_k80`
- `kernel_ref`：`alps-9.0`（Linux **4.9.117**，另一条 `alps-8.1` 是 3.18.79）
- `defconfig`：`k80_bsp_defconfig`（MT6580 / k80_bsp 工程）
- `panel`：`st7701s_wvga_boeips24`
- `ramdisk_url`：可选，填了就连 ramdisk 一起打成 `boot-6580.img`

流水线会自动：清 14GB 根盘 → 装 i386 运行库 → 拉 AOSP GCC 4.9（跑不起来回退系统 arm-gcc）
→ 克隆内核 → 注入面板驱动 → 关 MODULE_SIG → `zImage dtbs` → 上传 Artifacts。

产物：`zImage`、`mt6580*.dtb`、`build.log`，以及（填了 ramdisk 时）`boot-6580.img`。

## 已知限制

1. 备份中没有内核源码 / device tree / HAL 源码，内核侧改用同平台开源树（k80 alps-9.0）。
2. GSI 不是“芯片不支持”，而是 K5 固件停在 5.1 非 Treble：需用 4.9 Treble 底座 + `arm-aonly` 32 位 GSI，
   并给 flash 布局补出 `vendor` 分区。详见 `ListennerK5_分析报告.md`。
3. 重打包 boot.img 参数：base `0x80000000`、kernel `0x80008000`、ramdisk `0x04000000`、
   tags `0x8e000000`、page_size `2048`、cmdline `bootopt=64S3,32S1,32S1`。
4. 音频功放 AW87xxx 驱动尚未并入（扬声器可能无声，耳机正常）。

