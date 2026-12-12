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
  → scripts/apply_overlay.py          注入面板驱动 + 板级 dts + 改 defconfig + 补 lcm_driver_list + 移走 .dws
  → scripts/fix_dct_py3.py            把 MTK tools/dct 从 py2 改成 py3
  → make O=out k80_bsp_defconfig
  → scripts/config 关 MODULE_SIG / 开 APPENDED_DTB / 强制关 DTBO
  → make zImage-dtb                    产物 zImage-dtb（内核 + K5 设备树）
```

## 已经踩平的七个坑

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

5. **板级 dts 里引用了 DrvGen 生成物**
   `k80hd_bsp_fwv_512m.dts` 末尾有 `#include <k80hd_bsp_fwv_512m/cust.dtsi>`，
   那个文件是构建期产物、仓库里不存在，直接引用会让 dtc `file not found`。
   K5 的外设引脚在板级 dts 的各 `&pio` 节点里显式定义，因此直接去掉该引用。

6. **`CONFIG_MTK_DTBO_FEATURE=y` 会把板级 dts 编成 overlay 碎片**
   这棵树的 dts 模板都是这个结构：

   ```c
   #ifdef CONFIG_MTK_DTBO_FEATURE
   /plugin/;
   #include "mt6580-pinfunc.h"
   #else
   #include "mt6580.dts"
   #endif
   ```

   DTBO 开着时走 `/plugin/` 分支，生成的 dtb **不含 SoC 描述**，拼进 zImage 等于
   没有设备树，内核按 ATAGS 模式启动物理内存布局全错。
   而 K5 分区表里根本没有 dtbo 分区，overlay 也无处可放。
    → 流水线在 `scripts/config` 阶段强制关掉，并在 `olddefconfig` 后**复查一次**，
   仍为 `y` 就 `exit 1`。

7. **`CONFIG_LCM_WIDTH` / `HEIGHT` 是 string 类型，写成裸数字会静默回落到 default**
   defconfig 里原来是 `CONFIG_LCM_WIDTH="540"`（带引号）。如果替换时写成
   `CONFIG_LCM_WIDTH=480`，kconfig 解析失败但不报错，`olddefconfig` 会套用 default，
   实测变成了 **1080x1920**（k80 系列的默认值）。脚本已修正为带引号写入，
   流水线另外加了一道硬校验：不是 `"480"` / `"640"` 就直接失败。

## 板级 dts 的取数来源

`kernel/dts/k5_bsp.dts` 以 `k80hd_bsp_fwv_512m.dts` 为底（512M 配置、引脚天然接近），
差异项全部来自实机实测，详见 `docs/gpio_map.md`。最关键的三组：

| 项 | 依据 |
|---|---|
| DRAM 512MB @0x80000000 | `MemTotal 472552 kB`；`mt6580.dts` 的 `memory` 节点正好 `<0 0x80000000 0 0x20000000>` |
| fb_base 0x9D800000 / vram 4MB | 原模板的 0x9E800000 **落在 modem 保留区内**（实测 md_rom=0x9E000000、md_smem=0x9F600000），必须下移 |
| LCM / touch / DISP 引脚 | GPIO68=DSI_TE、70=LCM_RST、66=DISP_PWM、5=EINT5、2=RST，与参考板完全一致 |

`fb_base` 是**推导值而非实测值**（`/proc/iomem`、`/proc/cmdline` 被 SELinux 挡，
`dmesg` 环形缓冲区已把开机日志冲掉，LK 里也没有该常量）。若真机点亮后花屏或
内存错乱，优先怀疑它，备选 0x9C000000。

## 验证方式

流水线第 9 步会把产物信息和完整性校验写进 `build.log` 回传到 `_ci-logs` 分支：

- `k5_bsp.dtb` 必须 > 12 KB —— 完整设备树（含 `mt6580.dts`）的体积特征，
  overlay 碎片通常只有 2–5 KB；
- `zImage-dtb` 尾部必须能找到 FDT magic `D00DFEED`，且 `文件尾 - magic偏移 == dtb总长`；
- 校验串打印 `RESULT: PASS` 才继续，否则直接失败。

## 当前阶段的边界（重要）

现在产出 **`zImage-dtb`**（内核 + 完整 K5 设备树），但**还没有在真机上验证过能否启动**。

未验证的风险点，按可能性排序：

1. **preloader / LK 与 4.9 内核的兼容性** —— K5 的 preloader 和 LK 都是 3.10 时代产物。
   DRAM 初始化、锁、`bootopt` 参数都是按 3.10 准备的。4.9 内核对 DRAM 布局的假设
   可能与 3.10 不同（尤其 `memory` 与 `reserved-memory` 的地址）。
2. **fb_base 推导是否正确**（见上）。
3. **ATAGS → DT 的转换是否无损** —— `CONFIG_ARM_ATAG_DTB_COMPAT` 负责把老 LK 传的
   atags（mem tag、cmdline tag）并进 dtb。如果 LK 传的 mem tag 与 dtb 的 memory 节点
   冲突，可能出现"内核认为内存只有一半"之类的问题。
4. **显示链的时钟与 PLL** —— LCM 驱动里 PLL 时钟是我按 480×640@60 推的
   （见 `docs/panel_st7701s_wvga_boeips24.md`），没有原厂值的直接证据。

## 下一步的待办

| 优先级 | 事项 | 说明 |
|---|---|---|
| 1 | **刷入验证** | boot.img 只有 kernel 段，风险相对可控；但必须有回滚手段（原厂 boot.img 在备份里） |
| 2 | 若启动失败：抓 UART 日志 | K5 的 UART1 在 GPIO77/78，接串口能看到 LK/preloader/kernel 的完整输出，是唯一可靠的调试通道 |
| 3 | AW87xxx 功放驱动 | 否则扬声器无声 |
| 4 | donor vendor 层（8.1/9 Treble 的 MT6580 设备） | GSI 需要 `/vendor` 的 HAL，这部分必须借用别人的 |
| 5 | 分区表改造（从 userdata 切出 vendor） | 改 scatter + preloader，属于刷机高风险步骤 |
