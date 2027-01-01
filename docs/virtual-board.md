<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# QEMU 虚拟板（K5 的准备）

**XNU 还没有在虚拟机里启动过。** 预链接内核要等 [K4](roadmap.md)，K5 的状态仍是「等待」。这里准备好了虚拟板的设备树、IOKit 匹配条件、GICv3 交接和 XNU 的日志出口，并列出还要在 macOS 构建和 Firmware 工作流里确认的部分。

| 文件 | 内容 |
| --- | --- |
| [virt.dts](../tests/virtual_board/virt.dts) | QEMU `virt` 的 CPU、内存、时钟、中断、计时器和串口，加上启用的 `madrid-peripherals`。只有测试使用 |
| [start.cpp](../tests/virtual_board/start.cpp) | 在 IOKit 替身上运行真实的 [Peripherals.cpp](../package/iokit/Peripherals.cpp)，碰到任何寄存器就崩溃 |
| [serial.c](../tests/virtual_board/serial.c) | 在 QEMU 里单独运行 XNU 自带的串口驱动和设备树读取代码，其余部分是替身 |
| [patches/xnu](../patches/xnu/series) | 两个内核补丁：`MdrPeripherals` 的匹配条件和 PL011 串口 |
| [test_virtual_board.py](../tests/test_virtual_board.py) | 把设备树与 QEMU、手机设备树、ArmCpu 的要求、内核补丁和驱动逐项比较 |

## 本地复现

```sh
python3 tools/check.py virtual_board
```

需要 clang、`dtc`、固定版本的 UniXNU 和 SoC 仓库。缺少下面的工具或源码时，相应的项目会跳过：

- 没有 `qemu-system-aarch64`：跳过与运行中的 QEMU 比较的两项，其余各项使用测试里记录的 QEMU 10.0.13 资源。
- 没有 XNU 源码：跳过 `Xnu` 的两项。它们把全部补丁按顺序应用到 `unixnu.lock` 固定的提交，再运行 XNU 的串口驱动。源码默认在 `build/refer/xnu`，也可以用 `MDR_XNU` 指定一个 git 检出目录，测试只读取它。串口一项还需要 `ld.lld` 和 QEMU。

## 虚拟机的资源

资源取自 QEMU 10.0.13（Debian `1:10.0.13+ds-0+deb13u1`）的 `-M virt,gic-version=3 -cpu max -m 2048`。测试用 `dumpdtb` 和 QMP 重新读取，与设备树比较。

| 资源 | 值 | 谁使用 |
| --- | --- | --- |
| 内存 | `0x40000000`，2 GiB | 固件的内存盘驱动要读 `0xa70ff000`，所以不能减小 |
| CPU | 一个，PSCI 走 `hvc` | `max` 支持 16 KiB 页 |
| 时基 | 1 GHz（`CNTFRQ_EL0`） | `/cpus/timebase-frequency`。QEMU 的设备树没有这个值，其他 CPU 型号的值也不同 |
| GICv3 | `0x8000000` 起 64 KiB，`0x80a0000` 起 `0xf60000` | ArmCpu 读取 `/arm-io/intc` |
| 虚拟计时器 | PPI 11，即 INTID 27 | ArmCpu 只启用这一个计时器中断 |
| 串口 | PL011，`0x9000000`，SPI 1，24 MHz | 节点导出为 `uart0`，是 [XNU 的日志出口](#日志出口) |

**K5 必须用 GICv3。** 固定版本的 ArmCpu 只接受 `compatible` 为 `arm,gic-v3` 的控制器，并使用虚拟计时器。B1 的记录是 GICv2 和物理计时器 PPI 30，不能说明这条路径。[交接客体](../tests/handoff/Mmu.c)因此会识别 GICv3，并在上面用虚拟计时器等到 INTID 27，成功时写 `B1: TIMER IRQ 27 GICV3 OK`。GICv2 的用例和输出不变。

## 匹配过程

1. DarwinBoot 把 `kernel.macho.adt` 交给 XNU。根节点的 `compatible` 含 `xiaomi,madrid`，不含 `linux,dummy-virt`，否则会选中这个内核没有编入的 `ArmVirtPlatform`。
2. `ArmDTPlatform` 检查 `/cpus`、`/arm-io`、`/defaults`、`/options` 和 `/chosen` 里的 NVRAM 数据，再为 `/arm-io` 的每个子节点发布 `IOPlatformDevice`。
3. IOKit 按匹配条件（personality）为 `madrid-peripherals` 选择 `MdrPeripherals`。条件由[补丁](../patches/xnu/madrid-peripherals-personality.patch)写进内核的 `gIOKernelConfigTables`，按节点的 `name`、`compatible`、`device_type` 和 `model` 比较 `madrid-peripherals`。
4. `start()` 核对根节点的名称，映射 13 个窗口，注册服务，1 毫秒后执行第一步。
5. 两块触控都没有确认过的读数，所以第一步只写一行日志，然后不再定时：

```text
MdrPeripherals: no touch controller is confirmed
```

这一行就是 K5 预计走到的位置。第 4、5 步已用替身运行真实代码（模拟），第 1 步到第 3 步只核对了数据。名称不符、映射失败和匹配不上都不会留下日志。

## 怎样隔离

13 个窗口的地址编译在驱动里，来自手机的设备树。`madrid-peripherals` 没有 `reg`，虚拟板无法移动它们。映射本身不访问硬件，隔离靠下面几点：

- **不读寄存器。** 触控未确认时，驱动在第一次访问之前停下。`start.cpp` 把窗口映射到不可访问的地址，提前访问会让测试失败。
- **没有充电节点。** `MdrBattery` 会借用供电并读取寄存器。虚拟板不含 `madrid-charger`，测试也拒绝加入它。
- **地址不相交。** 虚拟板的设备不与手机 `/soc` 的寄存器或 13 个窗口重叠。QEMU 的 GIC、串口、RTC、`fw_cfg`、GPIO 和 virtio 设备也不在任何窗口里。
- **发布树不变。** [madrid.dts](../dts/madrid.dts) 的两个节点仍为 `disabled`。用它生成的 Apple 设备树在 `/arm-io` 下只有 `intc`，没有节点符合匹配条件。测试把 `madrid-peripherals` 改为 `okay` 后才会出现匹配对象。

窗口在虚拟机里落在闪存、空的 PCIe 区、没有设备的地址，以及两段内存：`0x81c60000`（128 KiB）和 `0x82700000`（4 MiB）。XNU 的内存窗口不能包含这两段，否则同一块内存会有两种缓存属性。B1 记录的窗口 `0x4a000000` 到 `0x5a000000` 不与它们重叠，K5 要按当次日志再核对。

## 日志出口

XNU 的文字从 **PL011 串口**读出，启动参数为 `serial=3`。`printf` 和 `IOLog` 都写控制台，`serial=3` 让控制台使用串口。`Darwin Kernel Version` 和驱动的那一行因此会出现在 QEMU 的串口日志里，[boot_log.py](../tools/boot_log.py) 可以直接读取。

| 出口 | 结论 |
| --- | --- |
| PL011 | **选用。** XNU 的 `pexpert/arm/pe_serial.c` 已有轮询式驱动，只差一行 `#define PL011_UART`。`arm_init` 在 `arm_vm_init` 之后就初始化它，很早就有输出 |
| 帧缓冲 | 只有像素。要截图再识别文字，不能直接作为判据 |
| 内核内存日志 | 要知道符号地址和滑移，再用调试器读取。串口没有输出时作为备用 |

需要下面三处，缺一处就没有输出：

1. [pl011-serial-console.patch](../patches/xnu/pl011-serial-console.patch) 在平台配置 `BCM2837.h` 中打开 `PL011_UART`。
2. 设备树的 `/defaults/serial-device` 写明串口节点的编号。
3. 串口节点有同值的 `AAPL,phandle`。XNU 只用这个属性查找节点。

后两处 UniXNU 的生成器都不写，由测试里的 `adt()` 补上。手机的设备树没有 `serial-device`，`serial_init` 直接返回，不会访问串口。

`Xnu.test_serial_port` 已在 QEMU 里验证：XNU 的这份驱动从虚拟板的 Apple 设备树找到串口并写出文字；去掉补丁、`AAPL,phandle` 或 `serial-device` 中的任何一处都会停下。运行的只有这份驱动，不是 XNU。

## 中断控制器的编号

**缺少 `AAPL,phandle` 时，XNU 会在 IOKit 启动时崩溃。** 带 `interrupts` 的节点要用它查找中断控制器，找不到时 `IODTGetICellCounts` 会读取空指针。UniXNU 的 enchilada 设备记录在真机上见过同一处崩溃，补上这个属性后通过。

- **虚拟板**：`adt()` 为每个有 `phandle` 的节点补上 `AAPL,phandle`，测试核对每个中断都能找到控制器。
- **手机**：SoC 仓库的 `intc` 带有 `interrupts = <1 9 4>`，发布的设备树因此有同样的问题。[`tools/boot_layout.py`](boot-layout.md#中断控制器的编号) 现在会补上 `AAPL,phandle`。UniXNU 打包步骤生成的文件仍然缺少它。

## K5 开始前的状态

| 项目 | 已在本机验证 | 还要在哪里验证 |
| --- | --- | --- |
| 匹配条件 | 补丁能在固定的 XNU 和 UniXNU 全部补丁之后应用。条件只选中虚拟板的节点，不选中发布树的任何节点 | macOS 构建：内核编译并链接，`MdrPeripherals` 在内核里 |
| GICv3 | 直接加载的客体在 GICv3 上收到 INTID 27 | Firmware 工作流：`Handoff.test_handoff_gicv3` 经过 UEFI 和 DarwinBoot 再做一次，使用虚拟板的设备树 |
| 日志出口 | XNU 的串口驱动在 QEMU 里写出文字 | macOS 构建：补丁在完整内核中编译。K5：控制台切换到串口 |

以后为 `MdrBattery` 添加匹配条件时必须写明 `madrid-charger`。缺少名称时，它会匹配任意平台设备并访问寄存器，因为它自己不核对机型。

## 对 K4 产物的要求

以下来自 DarwinBoot `e27fa7b` 和 UniXNU 的检查。

- **格式**：arm64 或 arm64e 的 64 位 Mach-O，类型为 `MH_EXECUTE`，或含 `com.apple.kernel` 且入口一致的 `MH_FILESET`。恰好一个 `LC_UNIXTHREAD`，入口四字节对齐，位于可执行段的文件内容里。最多 64 段，互不重叠。
- **大小**：文件不超过 256 MiB，加载跨度不超过 254 MiB。内核、启动参数、设备树和随附文件合计至少比内存窗口小 32 MiB。窗口为 256 MiB 到 16 GiB，步长 2 MiB。K4 要报告最低和最高虚拟地址。
- **地址**：物理基址与虚拟基址在 32 MiB 块内的偏移相同。窗口避开上面两段内存。
- **内容**：含 `ArmDTPlatform`、`ArmCpu`、`MdrPeripherals`，并用 `patches/xnu/series` 的两个补丁构建。没有这两个补丁的内核不能用于 K5：驱动不会启动，日志也读不出来。
- **启动参数**：ASCII，合并后不超过 1000 字节。先用 `-v serial=3 debug=0x14e`，`serial=3` 必须保留，否则没有日志。这是 UniXNU 在自己的 QEMU 测试里用的参数，在本机型上未验证。
- **文件**：`EFI/UniXNU/Payloads/kernel.macho`、同目录的 `kernel.macho.adt` 和 `EFI/UniXNU/unixnu.toml`。内核和由它生成的镜像留在本机，不提交。

## K5 验收步骤

1. 确认上表右列的 macOS 构建和 Firmware 工作流已通过，再运行 `python3 tools/check.py virtual_board`。设置 `MDR_XNU`，不能有跳过的项目。
2. 在仓库根目录用 `adt()` 生成虚拟板的 `kernel.macho.adt`。不要直接使用 UniXNU 生成的文件，它缺少 `AAPL,phandle` 和 `serial-device`。窗口不是 256 MiB 时，给 `adt()` 传入 `window=字节数`：

   ```python
   import sys
   from pathlib import Path
   sys.path.insert(0, "tests")
   from test_virtual_board import adt

   Path("/path/to/payload/EFI/UniXNU/Payloads/kernel.macho.adt").write_bytes(adt())
   ```

3. 按 [test_handoff.py](../tests/test_handoff.py) 的 `machine()` 组成 FAT 卷并启动固件，改用 `cpu="max", gic=3`。保存完整串口日志。
4. 从日志的 `DARWINBOOT: ARM64 va=… pa=… owned=…` 取得窗口，确认不与上面两段内存重叠。
5. 运行 `python3 tools/boot_log.py serial.log`。

**同一次启动**的日志满足全部条件才算通过：

| 判据 | 依据 |
| --- | --- |
| 有 `Darwin Kernel Version` | XNU 已运行，`kernel` 不为空 |
| 有 `MdrPeripherals: no touch controller is confirmed` | IOKit 匹配并启动了驱动，阶段为 `board` |
| 没有 `panic(`、`Synchronous Exception` 或 `boot refused` | 没有崩溃，`failure` 为空 |
| 发布树检查仍通过 | 发布配置没有启用外设 |

只到 `handoff` 说明固件已跳转，不能说明 XNU 已启动。这时先查启动参数、`serial-device` 和内核是否含 PL011 补丁，再用调试器读取内核内存日志。只到 `kernel` 说明没有看到匹配，先查内核是否含匹配条件，再查根节点名称。

## 未知项

- **完整的 XNU 能否写 QEMU 的串口。** 串口驱动单独运行正常，控制台切换和内存映射没有运行过。
- **ArmCpu 在 QEMU 的 GICv3 上**能否收到计时器中断。独立客体用同一个中断号收到过，驱动本身没有运行过。
- **`max` 型号的其他 CPU 特性**是否会让 arm64e 内核停下。
- **真实 IOKit 的行为。** 替身只说明驱动代码的路径，不说明类布局、匹配顺序或映射结果。

不要使用启动参数 `platform-stage` 和 `platform-panic`。`ArmDTPlatform` 会用 `smc` 复位，这台虚拟机的 PSCI 只接受 `hvc`。测试结束时直接停止 QEMU。
