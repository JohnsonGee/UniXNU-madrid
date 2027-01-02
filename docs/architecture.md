# 架构

## 分层

```text
iOS 的系统组件          IOHIDFamily、powerd、存储和 USB 驱动
        │
package/iokit          内核服务：一个外设管理者、电池、触控
        │
package/touch  links  charging  display  remote     每个外设的流程，不含 IOKit
        │
package/power          供电表、带宽、时钟、引脚、SMMU，全机只有一份
        │
package/board          由设备树生成的引脚、电压和地址
        │
UniXNU-sm8975-common   芯片的控制器驱动，不认识具体手机
```

上层只能引用它下面的目录，`touch`、`links`、`charging`、`display` 和 `remote` 互不引用。`package/install` 不进内核，它在 Android 一侧运行，只用 `links` 里读分区表、核对范围表和读写磁盘的代码。其中的 `module` 是给 Android 内核的模块，[从 Android 启动 UniXNU](install.md#启动入口i17)，不用这里的其他代码。`tools/check.py` 会检查。

## 几个关键决定

**供电只有一个主人。** 几十个外设共用电源、时钟和内存映射，而硬件只记得最后一次投票。如果驱动各管各的，先关的会断掉别人的电。所以全部步骤写在一张表里，由 `MdrSupply` 统一计算和发出。代价是任何驱动都不能单独拿出来用，这是有意的。

**事实和代码分开。** 引脚、电压和地址只写在设备树里。`tools/import_stock.py` 从你自己的原厂设备树取出需要的节点，`tools/board.py` 生成 `BoardData.inc`。测试再用设备树反过来核对代码里的步骤，缺一个引用都会失败。

**能在电脑上测的都不放进 IOKit。** 流程是普通的 C 代码，寄存器访问由调用者传入。同一份代码在测试里面对模拟硬件，在内核里面对真硬件。IOKit 类只负责匹配、映射和定时。

**失败要留下记录。** 打开到一半失败时倒序撤销。撤销没有得到确认，就记住它可能还开着，再次关闭会从那里继续。电源不会先于它供电的部分断开。

**默认什么都不做。** 节点是 `disabled`，服务在读到真机确认值之前不碰寄存器。

## 启动固件

```text
引导程序  →  BootShim  →  UEFI  →  UniXNU 菜单  →  DarwinBoot  →  XNU
```

`package/uefi` 里目前只有给 QEMU 的平台。自己写的部分有两块：`HandoffLib` 接过引导程序给的设备树和 initrd，先核对地址再保留那段内存；`BootManagerLib` 接上屏幕和按键，没有东西可以启动时关机。菜单和内核加载用 UniXNU 和 DarwinBoot 的原样代码，其余来自 EDK II。手机的平台以后放在同一个包里，共用这条启动链。

[B1](testing.md) 用独立 ARM64 程序验证上图最后一次交接。DarwinBoot 退出启动服务后，程序从 `x0` 取得启动参数，检查内存、设备树和帧缓冲，再启用 16 KiB 页表并接收计时器中断。启动预链接的 XNU 和匹配 `madrid-peripherals` 留给 K5 验证。

## 名字

| 前缀 | 含义 |
| --- | --- |
| `mdr_`、`Mdr`、`MDR_` | 本仓库的函数、类型、常量 |
| `art_`、`Art`、`ART_` | 公共驱动 |
| `linux_` | 充电模块的运行环境 |

## 构建

`tools/build.py` 为 `arm64e-apple-ios27.0` 编译两个静态库。`libmdr.a` 含板级代码、公共驱动和 UniXNU 的 SMMU、SPI 驱动。`libmdr-charging.a` 是充电模块的运行环境，单独编译，因为 Linux 代码不签名函数指针。两者都不能依赖列出之外的符号。

[`tools/link_kernel.py`](../tools/link_kernel.py) 通过 UniXNU 将两个库、外设、电池、触控服务和 HID 跳板链接进 DEVELOPMENT 内核。K2 从内核回读跳板指令，检查 `_vm_kernel_slide` 和仓库记录的 51 个目标地址。系统组件在这一步尚未加入，地址还要由 [K3](hid-target.md) 对照目标系统的 IOHIDFamily 核实。
