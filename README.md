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
.github/workflows/build-mt6580-kernel.yml   内核交叉编译流水线（arm/arm64 可切换）
.github/workflows/hw-fingerprint.yml        阶段 0：硬件指纹扫描（挖 LCM / 触控 / 功放型号）
scripts/hw_fingerprint.py                   指纹脚本本体，可本地直接跑
```

## 流水线用法

### 1) build-mt6580-kernel

Actions → `build-mt6580-kernel` → Run workflow，填：

- `kernel_repo`：MT6580 内核源码 git 地址
- `kernel_ref`：分支 / tag / commit
- `defconfig`：如 `magc6580_we_l`（不确定就先看 `arch/arm/configs/` 里带 magc6580 的那个）
- `arch`：`arm`

产物在运行页 Artifacts 里下载。工作流已处理：14GB 根盘清理、源码放 `/mnt`（74GB）、6GB swap、6h 超时、`if: always()` 兜底出包。

## 已知限制

1. 备份中没有内核源码 / device tree / HAL 源码，编译类任务需先补齐源码。
2. GSI 不可用：见 `ListennerK5_分析报告.md`，Treble 五要素全缺，且 SoC 仅 32 位。
3. 重打包 boot.img 参数：base `0x80008000`、page_size `2048`、cmdline `bootopt=64S3,32S1,32S1`。
