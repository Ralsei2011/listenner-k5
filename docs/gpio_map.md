# Listenner K5 GPIO 实测对照表

数据来源：设备运行时 `cat /sys/devices/virtual/misc/mtgpio/pin`（MTK 的 mtgpio 节点）。
格式为 `PIN: [MODE] [PULL_SEL] [DIN] [DOUT] [PULL EN] [DIR] [IES] [SMT]`，
每引脚 8 位数字；`PULL_SEL = -1` 表示该脚已被 pinmux 交给外设，pull 值不可读。

这是**运行时快照**，即 LK 初始化 + 各驱动 probe 之后的最终状态，正是写 dts
pinctrl 时需要的目标状态。

## 与 k80 参考板的一致性

k80（`k80hd_bsp_fwv_512m.dts`）与本机的三组关键引脚**完全相同**，这是能直接拿它
当模板的原因：

| 功能 | k80 dts | 本机实测 | 一致 |
|---|---|---|---|
| 触摸中断 | `PINMUX_GPIO5__FUNC_EINT5` | GPIO5 mode=6 (EINT5) | ✓ |
| 触摸复位 | `PINMUX_GPIO2__FUNC_GPIO2` | GPIO2 mode=0 输出 HIGH | ✓ |
| 屏 TE | `PINMUX_GPIO68__FUNC_DSI_TE` | GPIO68 mode=1 (DSI_TE) | ✓ |
| 屏复位 | `PINMUX_GPIO70__FUNC_LCM_RST` | GPIO70 mode=1 (LCM_RST) | ✓ |
| 背光 PWM | `PINMUX_GPIO66__FUNC_DISP_PWM` | GPIO66 mode=1 (DISP_PWM) | ✓ |
| 耳机检测 | `PINMUX_GPIO0__FUNC_EINT0` | GPIO0 mode=6 (EINT0) | ✓ |
| 相机 0 rst/pdn | GPIO73 / GPIO71 | 均输出 LOW | ✓ |
| 相机 1 rst/pdn | GPIO76 / GPIO74 | 均输出 LOW | ✓ |

## 被外设占用的引脚（mode ≠ 0）

| 引脚 | 模式 | 功能 | 用途 |
|---|---|---|---|
| GPIO0 | 6 | EINT0 | 耳机 / ACCDET 检测 |
| GPIO4 | 6 | EINT4 | 未确定（K5 独有，候选：霍尔 / 充电状态） |
| GPIO5 | 6 | EINT5 | **触摸中断** |
| GPIO6 | 6 | EINT6 | 未确定（k80 用作 ALS/PS 中断） |
| GPIO13 | 1 | PMIC_EINT | PMIC 中断 |
| GPIO22 | 1 | SIM1_SCLK | SIM1 |
| GPIO23 | 1 | SIM1_SIO | SIM1 |
| GPIO24 | 1 | SIM2_SIO | SIM2 |
| GPIO25 | 1 | SIM2_SCLK | SIM2 |
| GPIO29 | 1 | PMIC_SPI_CSN | PMIC SPI |
| GPIO30 | 1 | PMIC_SPI_SCK | PMIC SPI |
| GPIO31 | 1 | PMIC_SPI_MOSI | PMIC SPI |
| GPIO32 | 1 | PMIC_SPI_MISO | PMIC SPI |
| GPIO33 | 1 | WATCHDOG | 看门狗 |
| GPIO41 | 1 | MC0_CK | **eMMC 时钟** |
| GPIO42–50 | 1 | MC0_CMD / MC0_DAT0–7 | **eMMC** |
| GPIO52 | 1 | MSDC1_CLK | **microSD** |
| GPIO53–57 | 1 | MSDC1_CMD / DAT0–3 | **microSD** |
| GPIO58 | 1 | I2C_SCL0 | **i2c-0**（相机） |
| GPIO61 | 1 | I2C_SDA0 | **i2c-0** |
| GPIO59 | 1 | I2C_SCL1 | **i2c-1**（触摸） |
| GPIO62 | 1 | I2C_SDA1 | **i2c-1** |
| GPIO60 | 1 | I2C_SCL2 | **i2c-2**（传感器 / 功放） |
| GPIO63 | 1 | I2C_SDA2 | **i2c-2** |
| GPIO64 | 1 | KPCOL0 | **按键矩阵 列 0** |
| GPIO67 | 1 | KPCOL1 | **按键矩阵 列 1** |
| GPIO65 | 1 | KPROW1 | **按键矩阵 行 1** |
| GPIO69 | 1 | KPROW0 | **按键矩阵 行 0** |
| GPIO66 | 1 | DISP_PWM | **背光 PWM** |
| GPIO68 | 1 | DSI_TE | **屏 TE 同步** |
| GPIO70 | 1 | LCM_RST | **屏复位** |
| GPIO77 | 1 | URXD1 | **调试串口 RX** |
| GPIO78 | 1 | UTXD1 | **调试串口 TX** |
| GPIO79 | 1 | VM1 | LCD 时序（MTK 内部） |
| GPIO80 | 1 | VM0 | LCD 时序（MTK 内部） |
| GPIO81–92 | 1 | BPI_BUS11…0 | LCD 并口数据线 |

### GPIO81–92 说明

这 12 根被 LK 复用成 `BPI_BUS`（并口 LCD 数据线）。但本机实际是 **DSI 屏**
（`DSI_TE` 有效 + lk.img 里的 DCS 命令表），所以这组复用是 LK 的兼容性默认行为，
DSI 模式下不使用。写 dts 时**不要**把它们当并口配置。

## 普通 GPIO（mode = 0）

输出 HIGH：

| 引脚 | 用途 |
|---|---|
| GPIO2 | 触摸 RST（复位释放态） |
| GPIO51 | 未确定 |

输出 LOW：

| 引脚 | 用途 |
|---|---|
| GPIO71 | 相机 0 电源（PDN） |
| GPIO72 | 相机 0 MCLK |
| GPIO73 | 相机 0 复位 |
| GPIO74 | 相机 1 电源（PDN） |
| GPIO75 | 相机 1 MCLK |
| GPIO76 | 相机 1 复位 |
| GPIO7, GPIO8, GPIO16, GPIO26, GPIO27, GPIO34 | 未确定 |

## I2C 设备清单

| 总线 | 地址 | 驱动名 | 器件 |
|---|---|---|---|
| i2c-0 (11009000) | 0x10 | CAMERA_MAIN | 主摄 |
| i2c-0 | 0x18 | DW9714AF | 主摄对焦马达 |
| i2c-0 | 0x36 | CAMERA_SUB | 副摄 |
| i2c-0 | 0x7f | kd_camera_hw | 相机电源控制 |
| i2c-1 (1100a000) | 0x38 | **FT** | **触摸（FocalTech ft6x06, chip_id 0x64）** |
| i2c-1 | 0x5d | CAP_TOUCH | 触摸相关（待确认） |
| i2c-1 | 0x60 | EXT_BUCK | 外部降压 |
| i2c-2 (1100b000) | 0x0d | MSENSOR | 地磁 |
| i2c-2 | 0x4c | GSENSOR | 重力加速度 |
| i2c-2 | 0x58 | **AW87XXX_PA** | **音频功放** |
| i2c-2 | 0x60 | ALSPS | 光感 / 距离 |
| i2c-2 | 0x63 | STROBE_MAIN | 闪光灯 |
| i2c-2 | 0x68 | GYRO | 陀螺仪 |

## 未确定的项

以下几项需要后续验证（不影响点亮屏）：

1. **GPIO4 / GPIO6 / GPIO4 的 EINT 用途** —— k80 上 GPIO6 是 ALS/PS 中断，但本机
   ALSPS 在 i2c-2 @0x60，中断脚未确认。
2. **AW87xxx 功放使能脚** —— 驱动 probe 日志里没有打印 GPIO 号。若需要喇叭出声，
   得从内核二进制里反查，或逐个试输出脚。
3. **GPIO51 / GPIO7 / GPIO8 / GPIO16 / GPIO26 / GPIO27 / GPIO34** 的用途。
4. **GPIO51 输入脚**（唯一一个 mode=0 且 pull 使能的），可能是 SD 卡检测或
   `msdc1_ins`（k80 dts 里有 `msdc1_ins` 节点）。

## 复现方法

```bash
adb shell "cat /sys/devices/virtual/misc/mtgpio/pin" > gpio_raw.txt
python3 scripts/parse_gpio.py gpio_raw.txt   # 翻译成 pinfunc 名称
```
