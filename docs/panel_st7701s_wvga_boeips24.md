# ST7701S 480×640 BOE IPS 面板（Listenner K5）

## 一、身份确认

| 项 | 值 | 证据来源 |
|---|---|---|
| LCM 名 | `st7701s_wvga_boeips24` | `lk.img` 字符串区 0x327dc |
| 厂商调试串 | `xiel--st7701s_wvga_boeips24 %s,buffer[0]=0x%x...` | 0x3279a，工程师签名 |
| 分辨率 | 480×640（竖屏） | `LNESET = 0x4F 0x00`（640 行）；`/sys/class/graphics/fb0/virtual_size` = `480,1920`（三缓冲），stride 1920 = 480×4 |
| 接口 | MIPI DSI0，video mode | LK 里只有 `dsi_wr_regs` 调用，无 DCS 读回依赖 |
| 色彩 | RGB888 24bpp | stride 1920 ÷ 480 = 4 byte/px |

`lk.img` 未压缩，面板名是**直接读出来的**，不是猜的。

## 二、序列提取方法

MTK 的 LCM 命令表在 LK 里是**定长结构体数组**，每条占 66 字节、无对齐填充：

```c
struct { u8 cmd; u8 len; u8 data[64]; };
```

提取要点（第一次尝试会踩的两个坑）：

1. 不能按“连续非零字节”切分 —— `data[64]` 的零填充会把条目打断。必须按 66 字节步长走。
2. 校验边界**不能**用 `len <= 64` 一刀切：厂商自定义了两个伪命令

| 伪命令 | 含义 | 证据 |
|---|---|---|
| `0xAB`，count = N | 延时 N 毫秒，`data` 全零 | 表里出现 `AB 64`(100ms)、`AB 78`(120ms)、`AB 0A`(10ms)、`AB 14`(20ms)，位置全在面板需要稳定时间的节点上 |
| `0xAA` | 表结束 | 出现在最后一条 `AB 14` 之后 |

按 `len <= 64` 校验时，`AB 64`（100）会被误判成非法条目，导致表被切断成两段 —— 这也是最初误以为 gamma 段前缺一个 `FF 13` 解锁的原因。

可复现脚本：

```python
S, o, out = 66, 0x36a34, []
while True:
    cmd, ln = d[o], d[o + 1]
    if cmd == 0xAB:            # delay N ms
        out.append(("DELAY", ln)); o += S; continue
    if cmd == 0xAA:            # end of table
        out.append(("END", 0)); break
    out.append((cmd, ln, d[o + 2:o + 2 + ln])); o += S
```

## 三、厂商初始化序列（48 条，逐字节来自 lk.img 0x36a34 ~ 0x374c0）

```
FF 05 77 01 00 00 13          CMD2 解锁
EF 01 08
FF 05 77 01 00 00 10          BK1
C0 02 4F 00                   LNESET   = 640 行
C1 02 10 0C                   PORCTRL
C2 02 01 14                   INVSEL
CC 01 10
B0 16 00 0B 13 0D 10 07 02 08 07 1F 04 11 0F 28 2F 1F
B1 16 00 0C 13 0C 10 05 02 08 08 1E 05 13 11 27 30 1F
FF 05 77 01 00 00 11          BK2
B0 01 4D   B1 01 4D   B2 01 87   B3 01 80   B5 01 45
B7 01 85   B8 01 20   C0 01 09   C1 01 78   C2 01 78   D0 01 88
AB 64                         延时 100ms
E0 03 00 00 02
E1 11 04 B0 06 B0 05 B0 07 B0 00 44 44
E2 12 20 20 44 44 96 A0 00 00 96 A0 00 00
E3 04 00 00 22 22
E4 02 44 44
E5 16 0C 90 B0 A0 0E 92 B0 A0 08 8C B0 A0 0A 8E B0 A0
E6 04 00 00 22 22
E7 02 44 44
E8 16 0D 91 B0 A0 0F 93 B0 A0 09 8D B0 A0 0B 8F B0 A0
E9 02 36 00
EB 07 00 00 E4 E4 44 88 40
ED 16 C1 A2 BF 0F 67 45 FF FF FF FF 54 76 F0 FB 2A 1C
EF 06 10 0D 04 08 3F 1F
FF 05 77 01 00 00 13
E8 02 00 0E
FF 05 77 01 00 00 00
11 01 00                      sleep out
AB 78                         延时 120ms
FF 05 77 01 00 00 13
E8 02 00 0C
AB 0A                         延时 10ms
E8 02 00 00
FF 05 77 01 00 00 00
29 01 00                      display on
AB 14                         延时 20ms
AA                            表结束
```

注意：gamma（E0~EF）段**没有**再插一次 `FF 13`，厂商就是这么写的，驱动照抄。
不要“按数据手册修正”——面板在 KS 上已经跑通，改顺序才算引入风险。

## 四、二进制里**没有**的参数（需实机校准）

| 参数 | 现状 | 推算依据 / 排查顺序 |
|---|---|---|
| DSI lane 数 | 取 **2 lane** | 480×640@60Hz 只需 ~253 Mbps/lane。全黑时优先改 1 或 4 |
| porch | hsa 10 / hbp 20 / hfp 20；vsa 4 / vbp 10 / vfp 10 | 标准 blanking 比例 |
| PLL_CLOCK | **130** (MHz) | `pixclk = 530×664×60 ≈ 21.1 MHz`；`bitclk = 21.1M×24/2 ≈ 253 Mbps`；MTK 的 `PLL_CLOCK` 取 DDR 位时钟一半 ≈ 127，留 2% 余量 |
| 物理尺寸 / DPI | 50800×67700 µm，240 dpi | 3.36 吋对角线 |
| ESD check | **关闭** | 未知 revision 上用错 check table 会导致反复复位黑屏 |

以上都在 `lcm_get_params()` 里，标了 `VERIFY`，改一行就能换，不需要重新逆向。

## 五、驱动挂接

```
kernel/lcm/st7701s_wvga_boeips24/
├── Makefile
└── st7701s_wvga_boeips24.c      LCM_DRIVER st7701s_wvga_boeips24_lcm_drv
```

`scripts/apply_overlay.py` 负责注入内核树：

1. 复制目录到 `drivers/misc/mediatek/lcm/`
2. 改 defconfig：`CONFIG_CUSTOM_KERNEL_LCM="st7701s_wvga_boeips24"`、`LCM_WIDTH=480`、`LCM_HEIGHT=640`
3. 在 `mt65xx_lcm_list.c` 的 `lcm_driver_list[]` 里加一条**无条件**条目

第 3 步必须：MTK 原始列表用 `#if defined(OTM9608_QHD_DSI_VDO)` 这类宏守护，
宏由厂商 `ProjectConfig.mk` 注入。纯内核编译没有这些宏，不显式加一条会让所有面板被编译掉，
链接期 `lcm_driver_list` 为空、屏幕永不初始化。

## 六、还没做的件

- **AW87xxx 音频功放**：内核里 `aw87xxx_i2c_probe` 在跑，8.1/9.0 donor 树没有这个驱动，
  需贴 Awinic 的 GPL 驱动；不贴的后果是扬声器无声（耳机走 SoC DAC 仍可用）。
- **触控**：FocalTech ft6x06（chip_id 0x64、i2c-1 @0x38），k80 树自带 FocalTech 驱动，
  改 `CONFIG_CUSTOM_KERNEL_TOUCHPANEL` 与 i2c 地址即可。
