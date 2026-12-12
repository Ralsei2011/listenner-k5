# 4.9 内核构建链（k80 alps-9.0 → K5）

## 为什么选这棵树

| 候选 | 内核 | 结论 |
|---|---|---|
| `mrsnailo/android_kernel_mediatek_k80` **alps-9.0** | **Linux 4.9.117** | ✅ 选用。MT6580 的 Android 9 BSP，4.9 是 A10/A11 GSI 的通用底座 |
| 同仓库 alps-8.1 | Linux 3.18.79 | 备选，Treble 也能跑，但 4.9 更贴近 A10/A11 |
| 各家 MT6580 3.18 树 | 3.18.x | 只在拿不到 4.9 时用 |

`k80_bsp_defconfig` 里已经写着 `CONFIG_MTK_PLATFORM="mt6580"`、`CONFIG_ARCH_MTK_PROJECT="k80_bsp"`，
面板默认是 `otm9608_qhd_dsi_vdo`（540×960），我们的 overlay 把它换成 K5 的 `st7701s_wvga_boeips24`（480×640）。

## 流水线做了什么

```
clone 内核 (shallow, alps-9.0)
  → scripts/apply_overlay.py          注入面板驱动 + 改 defconfig + 补 lcm_driver_list + 移走 .dws
  → scripts/fix_dct_py3.py            把 MTK tools/dct 从 py2 改成 py3
  → make O=out k80_bsp_defconfig
  → scripts/config 关 MODULE_SIG / APPENDED_DTB / DTBO
  → make zImage                        产物 zImage
```

## 已经踩平的四个坑

1. **`CROSS_COMPILE` 不能是相对路径**
   runner 上 `/mnt` 不一定可写，工作目录会回退到 `$RUNNER_TEMP`。相对路径写进
   `GITHUB_ENV` 后，`make` 在子目录里解析就找不到编译器（报 `tc/bin/...gcc: No such file`）。

2. **`make ... | tee build.log` 会吞掉退出码**
   管道只返回 `tee` 的状态，编译失败也显示绿色。改成重定向 + `set -o pipefail`。

3. **MTK 的 `tools/dct` 是 Python 2**
   `DrvGen.py` 在 `archprepare` 阶段必跑，py3 下面有三层问题：
   `print '''` 语句、`except Exception, e:`、以及 **py2 隐式相对导入**
   （`from GpioObj import GpioObj` 在 py3 会加载出第二份模块，形成 ChipObj↔GpioObj 循环导入）。
   `scripts/fix_dct_py3.py` 一并处理，并给 `DrvGen.py` 注入 `sys.path` + `cmp()` 垫片。

4. **`DrvGen.py` 只认 XML 版 `.dws`，仓库里是旧二进制格式**（`MDRV` 头）
   它会走 "old DCT" 回退分支然后 `format error`。规避方式：
   `drvgen.mk` 里 `DRVGEN_FILE_LIST` 是否为空取决于 `.dws` 是否存在，
   所以 `apply_overlay.py` 把 `dws/mt6580/k80_bsp.dws` 改名即可整体跳过 drvgen。

## 当前阶段的边界（重要）

这条链现在只产出 **`zImage`**，不产出 dtb，原因是：

- DTB 依赖 `arch/arm/boot/dts/<project>/cust.dtsi`，那是 **板级 GPIO / EINT / I2C / KPD 表**，
  由 DrvGen 从 `.dws` 生成；
- k80 的 `.dws` 是二进制旧格式，Linux 下跑不了；
- 更关键的是，**k80 的引脚配置对 K5 没有意义**，K5 的 GPIO 表得单独取。

所以 dtb 这一步属于 K5 板级适配，正确的做法是：

1. 从 K5 自己的固件里取 GPIO/EINT 配置（LK 里的 `GPIO_` 字符串表 + 3.10 内核的 `cust_gpio_boot.h` 表）；
2. 手写一份 `arch/arm/boot/dts/k5/cust.dtsi`（DTS 语法，不用 DrvGen）；
3. 再写 `mt6580_k5.dts` 引用它，然后 `make dtbs`，产出可启动的 `zImage-dtb`。

## 下一步的待办

| 优先级 | 事项 | 说明 |
|---|---|---|
| 1 | K5 的 `cust.dtsi`（GPIO/EINT/I2C/触控中断） | 没有它 DTB 起不来，屏和触摸都不会动 |
| 2 | AW87xxx 功放驱动 | 否则扬声器无声 |
| 3 | donor vendor 层（8.1/9 Treble 的 MT6580 设备） | GSI 需要 `/vendor` 的 HAL，这部分必须借用别人的 |
| 4 | 分区表改造（从 userdata 切出 vendor） | 改 scatter + preloader，属于刷机高风险步骤 |
