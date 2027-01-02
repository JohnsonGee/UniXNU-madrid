# 供电与内存映射

`package/power` 是全机供电、时钟、引脚和 APPS SMMU 的唯一入口。其他代码只向它申请，不直接操作这些寄存器。

- [Supply](../package/power/Supply.c)：39 个块的开关顺序
- [PowerState](../package/power/PowerState.c)：打开供电表所需的寄存器窗口
- [SmmuOwner](../package/power/SmmuOwner.c)：外设能访问哪些内存

## 怎么用

```c
mdr_supply_open(&supply, &owner);                 // 每次启动一次，只查资源表，不碰寄存器
mdr_supply_on(&supply, MDR_TOUCH1_BLOCK);         // 按顺序打开，失败会自动撤销
mdr_supply_off(&supply, MDR_TOUCH1_BLOCK);        // 倒序关闭，返回 false 就再调用一次
mdr_supply_release(&supply, mx_floor, cx_floor);  // 所有在用外设都打开之后
```

调用者负责排队，同一时间只能有一个调用。

## 有哪些块

**存储和接口**

| 块 | 打开什么 |
| --- | --- |
| `UFS`、`UFS_RESET`、`UFS_SYMBOLS` | 控制器、PHY 和存储芯片，重新建链用的复位，PHY 启动后才有的符号时钟 |
| `USB`、`USB_PHY`、`USB_SS`、`USB_PIPE` | 控制器、高速 PHY、超高速 PHY、管道时钟 |
| `PCIE`、`PCIE_PIPE`、`WLAN`、`BT` | 无线芯片的根端口，以及两组独立的使能脚 |

**画面和相机**

| 块 | 打开什么 |
| --- | --- |
| `GMU`、`VIDEO`、`DISPLAY` | GPU 电源处理器、视频编解码器、画面刷新的带宽 |
| `PANEL1`、`PANEL2` | 两块面板，结束时面板仍在复位 |
| `CAMERA0` 到 `CAMERA3` | 广角、前置、超广角、长焦，含 EEPROM 和对焦马达 |
| `CAMERA0_OIS`、`CAMERA3_OIS_A`、`CAMERA3_OIS_B` | 防抖。长焦有两种芯片，读 EEPROM 后只能开其中一种 |
| `ISP`、`IFE`、`TPG`、`CSIPHY1` 到 `CSIPHY4` | 相机子系统、接收器、测试图案、四个 MIPI PHY |

**其他**

| 块 | 打开什么 |
| --- | --- |
| `TOUCH1`、`TOUCH2`、`AMPS`、`HAPTIC` | 触控、功放、马达。复位脚由各自的驱动控制 |
| `CHARGER` | 电荷泵和电量计的 I²C 总线 |
| `MODEM`、`ADSP`、`CDSP`、`SOCCP` | 远端处理器在固件接手之前需要的投票 |

## 共用资源怎么算

硬件只记得内核的最后一次投票，所以每次都按仍在运行的块重新计算：

| 资源 | 结果 |
| --- | --- |
| 电压档位、电源电压 | 满足所有使用者的最低值 |
| 带宽 | 平均值相加，峰值取最大 |
| 时钟、电源域、固定引脚 | 最后一个使用者关闭时才关 |

固件开机时也投过票，但没法知道是谁在用。因此在 `mdr_supply_release` 之前，共用档位保持最高，共用电源只开不关。

## 出错时

- 某一步没有得到硬件确认就停下，已经完成的步骤倒序撤销。
- 撤销也没得到确认，就记为“可能还开着”。再次关闭会从那里继续，电源不会先于它供电的部分断开。
- 存储芯片断电前总是先进入复位。
- 已经打开的块不能再打开一次，缺少资源的块在动作之前就会被拒绝。
- 控制器停不下来时，用 `mdr_supply_reset` 单独复位它。

有一个例外：固件留着运行的时钟，如果打开途中失败，还没走到的部分会继续运行，但频率可能已经改变。

## 数据从哪里来

引脚、电压范围和使能脚由 [board.py](../tools/board.py) 从设备树生成。[test_supply.py](../tests/test_supply.py) 再反过来查：设备树里每个电源、时钟、复位和引脚，都必须有对应步骤或写明的理由。

相机的顺序和等待时间来自原厂的传感器模组文件，用你自己 OTA 里 `odm/lib64/camera` 下的文件可以复核：

```sh
python3 tools/camera_power.py /path/to/camera-modules
```

几个容易踩坑的地方：

- 长焦先释放复位再开时钟，其他三颗相反。
- L5M 要保持 1.8 V。设备树里写着防抖要 3.3 V，但原厂驱动并不执行。
- [camera-power.json](../data/camera-power.json) 列出的 19 个早期主板版本接法不同，不要打开它们的相机。

## 故意不支持的

| 硬件 | 原因 |
| --- | --- |
| 指纹 | 总线归安全区独占，V57AP 也没有 Touch ID |
| 第二个 PCIe 端口 | 没接设备，默认引脚还和背屏触控、马达冲突 |
| GPU 的 GX 电源域 | 由 GMU 固件控制 |
| TLMM 的 GPIO 6 | 控制一路没人使用的 1.2 V |

## SMMU

每个外设只能看到分给它的内存，其他地址一律报错。

| 外设 | 数据流 | 规则 |
| --- | --- | --- |
| UFS | `0x60` | 沿用固件的路由，只核对，不改写 |
| 显示 | `0x400`、`0x402` | 同上 |
| 触控 | `0x123` | 独立页表，只有四页 |
| PCIe | `0x1000`、`0x1001` | 独立页表 |
| 相机 | `0x1800` | 独立页表，只能写图像缓冲区 |
| USB | `0x40` | 能访问全部 DRAM，因为 V57AP 的 USB 驱动直接给出物理地址 |

**不要改 UFS 的路由。** 另一款 SM8975 手机 RedMagic 12 的[实机记录](https://github.com/XingChenRS/sm8975-efiloader/blob/a50b52e00354d45abcd690274f20aaa4f9847deb/docs/BRINGUP_STATUS.md)显示，换掉固件分配的上下文后存储会停止工作。

打开全局报错之前，会先确认 UFS 和显示的每一路都有可用路由，否则拒绝启用，以免切断正在使用的存储或画面。

## 等待真机确认

怎样读、哪些要等我们的系统启动，见[手机任务清单](phone-tasks.md)。

- APPS SMMU 开机后的状态
- AOP 生成的资源表，以及 MX 和 CX 的最低档位
- 固件预置的频率
- 各 PMIC 引脚归哪个处理器。原厂显示驱动也会动 3 号 PMIC 的 GPIO 9，接入显示时不能互相改写
