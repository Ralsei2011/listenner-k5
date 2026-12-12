# 倾听者 K5 备份分析报告

分析时间：2026-12-12
备份目录：D:\img\Listennerk5\backup\GeekFlashTool_Readback_20261212200114041

## 一、硬件与系统识别（已实测确认）

| 项目 | 实测值 | 来源 |
|---|---|---|
| SoC | MediaTek MT6580（4×Cortex-A7，ARMv7，**仅 32 位**） | scatter `platform: MT6580` / build.prop |
| 内核 | Linux 3.10.x 分支（MTK L1.MP6），zImage，ARM32 | boot.img 头 magic `0x016f2818` |
| Android | 5.1 / SDK 22 / LMY47I（user, test-keys） | system.img build.prop |
| 固件版本 | K5_ZH_YT_V2.7.0，2023-11-30 编译 | ro.mediatek.version.release |
| ABI | `armeabi-v7a,armeabi`；`ro.product.cpu.abilist64=` **空** | build.prop |
| 分区 | 21 项，**无 vendor、无 vbmeta、无 boot_a/system_a** | scatter |
| 容量 | system 1.5 GiB，cache 256 MiB，userdata 5.2 GiB，总 eMMC 8 GB | scatter |
| Treble | 无 `ro.treble.enabled`、无 `ro.vndk.version`、全盘搜不到 `VNDK` / `androidboot.vendor` | 全盘字符串扫描 |
| 定制路径 | device/magcomm/magc6580_we_l | build.prop |

## 二、能否运行 GSI

结论：**不具备任何条件，且不是"缺几个文件"能补的**。

Google 通用系统镜像（GSI）成立的前提是 Project Treble，需要同时满足：

1. 系统侧 Android 8.0+（framework 要认得 `/vendor` 与 HIDL 接口）→ 本机 SDK 22
2. Vendor 侧为 binderized HAL + `/vendor` 独立分区 + manifest → 本机是旧式 `hw_get_module` 加载 `.so`，无 vendor 分区
3. 有 VNDK（8.1+）/ VNDK-lite → 无
4. 内核 4.4+ 且有 Treble 相关 config → 本机 3.10
5. GSI 镜像为 arm64（官方 aosp_arm64 / 部分 arm32 变体也要求 Treble）→ 本机纯 32 位

MT6580 是 2015 年的 32 位 SoC，MTK 从未给它出过 Treble BSP，这条线在芯片层面就断了。

## 三、编译条件

备份里是**编译产物**（boot/system/recovery/preloader 二进制），不含任何源码：

- 无 kernel source（3.10 分支，厂商未公开）
- 无 device tree（magc6580_we_l）
- 无 vendor blobs 清单

所以 GitHub Actions 现在"无米下锅"——工作流可以搭好，但要真正出包，必须先拿到内核源码（向厂商索取，或找同 SoC / 同 BSP 的其他 MT6580 机型开源内核）。

## 四、现实可行的三条路线

- 路线 B（最实际）：在现有 5.1 上魔改。已拿到 preloader + seccfg，可直接用 mtkclient 解锁并 patch boot 上 Magisk，做 root、删预装、换桌面、改 DPI、超频。风险可控，不依赖源码。
- 路线 A（难度最高）：整包移植 LineageOS 13/14.1。MT6580 社区有通用树，但本机是 ODM 定制屏/触控/音频/GNSS，需要逐个适配；无源码时只能靠二进制逆向，成功率低。
- 路线 C：如果目的是"跑新版学习 App"，5.1 是硬死限（targetSdk 26+ 装不上/闪退），只能走 A。

不建议在 GSI 上再投入时间。
