<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# QEMU 虚拟板（K5）

**K5 已通过：macOS 运行机编译的预链接 XNU 在虚拟板上启动，并匹配到 `MdrPeripherals`（QEMU）。** 见 [2027-01-02 的日志](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511)（`2a3a5c0`，QEMU 10.0.13）。[Linux 上编译](linux-kernel.md#k2-到-k5-的结果)的内核结果相同。匹配之后的部分[还没有验证](#未知项)。这一页说明虚拟板的设备树、IOKit 匹配条件、GICv3 交接、XNU 的日志出口，以及[启动并判定的命令](#启动和判定)。

| 文件 | 内容 |
| --- | --- |
| [virt.dts](../tests/virtual_board/virt.dts) | QEMU `virt` 的 CPU、内存、时钟、中断、计时器和串口，加上启用的 `madrid-peripherals`。只有测试使用 |
| [start.cpp](../tests/virtual_board/start.cpp) | 在 IOKit 替身上运行真实的 [Peripherals.cpp](../package/iokit/Peripherals.cpp)，碰到任何寄存器就崩溃 |
| [serial.c](../tests/virtual_board/serial.c) | 在 QEMU 里单独运行 XNU 自带的串口驱动和设备树读取代码，其余部分是替身 |
| [patches/xnu](../patches/xnu/series) | 内核补丁，其中两个供 K5 使用：`MdrPeripherals` 的匹配条件和 PL011 串口 |
| [test_virtual_board.py](../tests/test_virtual_board.py) | 把设备树与 QEMU、手机设备树、ArmCpu 的要求、内核补丁和驱动逐项比较 |
| [kernel_boot.py](../tools/kernel_boot.py) | 生成虚拟板的 Apple 设备树，在 QEMU 里启动预链接内核并判定 |
| [boot_tools.py](../tools/boot_tools.py) | 在 Mac 上准备 QEMU、mtools、dtc、fdtput 和 LLVM 19 |
| [test_kernel_boot.py](../tests/test_kernel_boot.py) | 用[自造的内核](../tests/virtual_board/kernel.S)走完整条命令，包括各种失败 |

## 本地复现

```sh
python3 tools/check.py virtual_board kernel_boot
```

需要 clang、`dtc`、固定版本的 UniXNU 和 SoC 仓库。缺少下面的工具或源码时，相应的项目会跳过：

- 没有 `qemu-system-aarch64`：跳过与运行中的 QEMU 比较的两项，其余各项使用测试里记录的 QEMU 10.0.13 资源。
- 没有 XNU 源码：跳过 `Xnu` 的四项。它们把全部补丁按顺序应用到 `unixnu.lock` 固定的提交，再运行 XNU 的串口驱动。源码默认在 `build/refer/xnu`，也可以用 `MDR_XNU` 指定一个 git 检出目录，测试只读取它。串口一项还需要 `ld.lld` 和 QEMU。
- 没有 `MDR_FIRMWARE`、`mtools`、`ld.lld` 或 QEMU：跳过 `kernel_boot` 里真正启动的 10 项，只运行判定和输入检查。

## 虚拟机的资源

资源取自 QEMU 10.0.13（Debian `1:10.0.13+ds-0+deb13u1`）的 `-M virt,gic-version=3 -cpu cortex-a710,cntfrq=19200000 -m 2048`。测试用 `dumpdtb` 和 QMP 重新读取，与设备树比较。

| 资源 | 值 | 谁使用 |
| --- | --- | --- |
| 内存 | `0x40000000`，2 GiB | 固件的内存盘驱动要读 `0xa70ff000`，所以不能减小。给 XNU 更多内存时[相应增加](#给-ios-更多内存和-cpu) |
| CPU | 一个 `cortex-a710`，PSCI 走 `hvc` | 支持 16 KiB 页和指针校验。[不能用 `max`](#cpu-型号)，[可以增加到 8 个](#给-ios-更多内存和-cpu) |
| 时基 | 19.2 MHz（`CNTFRQ_EL0`） | `/cpus/timebase-frequency`，与手机相同。QEMU 自己的值是 1 GHz，[不能用](#时基) |
| GICv3 | `0x8000000` 起 64 KiB，`0x80a0000` 起 `0xf60000` | ArmCpu 读取 `/arm-io/intc` |
| 虚拟计时器 | PPI 11，即 INTID 27 | ArmCpu 只启用这一个计时器中断 |
| 串口 | PL011，`0x9000000`，SPI 1，24 MHz | 节点导出为 `uart0`，是 [XNU 的日志出口](#日志出口) |
| 画面 | `ramfb`，1024 × 768，内存由固件分配 | 内核的文字，再由[显示驱动](virtual-display.md)换成 iOS 的画面。没有寄存器 |
| UFS | PCI 功能 00:01.0，配置空间 `0x4010008000`，寄存器放在 `0x10000000` | 只在给出 `--disk` 时存在。第 0 个逻辑单元是系统盘，只读；第 1 个是 `--data` 的数据盘。由 [MdrVirtualStorage](system-volume.md#内核里的改动) 使用 |

**K5 必须用 GICv3。** 固定版本的 ArmCpu 只接受 `compatible` 为 `arm,gic-v3` 的控制器，并使用虚拟计时器。B1 的记录是 GICv2 和物理计时器 PPI 30，不能说明这条路径。[交接客体](../tests/handoff/Mmu.c)因此会识别 GICv3，并在上面用虚拟计时器等到 INTID 27，成功时写 `B1: TIMER IRQ 27 GICV3 OK`。GICv2 的用例和输出不变。

## CPU 型号

`max` 有 QEMU 实现的全部功能，其中包括 52 位虚拟地址。DEVELOPMENT 内核在处理用户态的内存请求时断言没有这项功能（`osfmk/vm/vm_sanitize.c`），第一个程序开始运行就 panic。只启动到 IOKit 时碰不到它，所以 K5 用 `max` 也通过过。

现在用 `cortex-a710`：没有 52 位地址，有 arm64e 程序需要的指针校验。`neoverse-v1` 也能走到同一处。手机的 CPU 有没有这项功能还没有读过，要在真机启动用户态之前核实。

## 时基

**计时器必须是 19.2 MHz，用 QEMU 默认的 1 GHz 时 XNU 没有日志。** DEVELOPMENT 内核把关闭抢占的上限写死为 120000 个计时器周期，超过就 panic（`osfmk/arm/preemption_disable.c`，注释按 24 MHz 算作 5 毫秒）。19.2 MHz 时是 6.25 毫秒，1 GHz 时只有 0.12 毫秒，内核在初始化串口之前就停下。

- **只在一处定义。** 频率写在 [virt.dts](../tests/virtual_board/virt.dts) 里，`kernel_boot.py` 从 Apple 设备树读出它，再用 `cntfrq` 交给 QEMU。测试要求它与 SoC 设备树的值相同。
- **不一致就不启动。** 命令在 QEMU 运行后读取 CPU 的实际频率，与设备树不同时以退出码 3 结束。自造的内核也会自己核对 `CNTFRQ_EL0`。
- **固件不受影响。** 在真实的 QEMU 里，UEFI 的 4 秒倒计时仍是 4 秒，DarwinBoot 交接和 INTID 27 也正常。B1 的 GICv2 用例仍用 1 GHz。
- **有 0.16% 的误差。** QEMU 把一个周期取整为 52 纳秒，实际约 19.23 MHz。

### 计时上限

DEVELOPMENT 内核按实际时间检查自己：关中断超过 625 微秒，或关抢占超过 6.25 毫秒，就 panic。QEMU 逐条翻译指令，还会被主机上的其他程序打断，正常的代码也会超时。2027-01-02 在有编译任务的本机上，预链接内核不加下面的参数启动两次，都在驱动写出它的那一行之前停下：一次关中断 6.1 毫秒，一次关抢占 9.9 毫秒。加上以后三次都通过。

虚拟板因此加启动参数 `ml-timeout-global-scale=100`，把这类上限都放大 100 倍。它们仍然有效：内核真正卡住时还是会 panic，判定标准也没有变。**手机不要用这个参数**，那里超时是真正的缺陷。

### 诊断内核的结果

[诊断内核](linux-kernel.md#单独启动-k2-的内核)是在 Linux 上另外链接的原生内核，没有 AppleImage4、AMFI 等原厂组件，也没有经过预链接和 K4 的核对。2027-01-02 在 QEMU 10.0.13 上用 `kernel_boot.py` 的启动代码运行，只改变频率：

| 频率 | 结果 |
| --- | --- |
| 1 GHz | 交接之后 40 秒没有任何输出。调试器显示内核在 `cpu_init` 里因关闭抢占超时而 panic |
| 19.2 MHz | 写出 `Darwin Kernel Version` 和约 60 行日志，然后 `panic: image4 interface not available`，因为它没有 AppleImage4 |

它说明时基的改法有效，控制台能切换到 PL011。它没有走到 IOKit 匹配，所以**不能代替 K5**。

## 匹配过程

1. DarwinBoot 把 `kernel.macho.adt` 交给 XNU。根节点的 `compatible` 含 `xiaomi,madrid`，不含 `linux,dummy-virt`，否则会选中这个内核没有编入的 `ArmVirtPlatform`。
2. `ArmDTPlatform` 检查 `/cpus`、`/arm-io`、`/defaults`、`/options` 和 `/chosen` 里的 NVRAM 数据，再为 `/arm-io` 的每个子节点发布 `IOPlatformDevice`。
3. IOKit 按匹配条件（personality）为 `madrid-peripherals` 选择 `MdrPeripherals`。条件由[补丁](../patches/xnu/madrid-peripherals-personality.patch)写进内核的 `gIOKernelConfigTables`，按节点的 `name`、`compatible`、`device_type` 和 `model` 比较 `madrid-peripherals`。
4. `start()` 核对根节点的名称，映射 14 个窗口，注册服务，1 毫秒后执行第一步。
5. 两块触控都没有确认过的读数，所以第一步只写一行日志，然后不再定时：

```text
MdrPeripherals: no touch controller is confirmed
```

这一行就是 K5 要走到的位置。在 Linux 上编译的内核已经走完这五步（QEMU）。第 4、5 步另外用替身运行过真实代码（模拟）。名称不符、映射失败和匹配不上都不会留下日志。

## 怎样隔离

14 个窗口的地址编译在驱动里，来自手机的设备树。`madrid-peripherals` 没有 `reg`，虚拟板无法移动它们。映射本身不访问硬件，隔离靠下面几点：

- **不读寄存器。** 触控未确认时，驱动在第一次访问之前停下。`start.cpp` 把窗口映射到不可访问的地址，提前访问会让测试失败。
- **没有充电节点。** `MdrBattery` 会借用供电并读取寄存器。虚拟板不含 `madrid-charger`，测试也拒绝加入它。
- **地址不相交。** 虚拟板的设备不与手机 `/soc` 的寄存器或 14 个窗口重叠。QEMU 的 GIC、串口、RTC、`fw_cfg`、GPIO 和 virtio 设备也不在任何窗口里。
- **发布树不变。** [madrid.dts](../dts/madrid.dts) 的两个节点仍为 `disabled`。用它生成的 Apple 设备树在 `/arm-io` 下只有 `intc`，没有节点符合匹配条件。测试把 `madrid-peripherals` 改为 `okay` 后才会出现匹配对象。

窗口在虚拟机里落在闪存、空的 PCIe 区、没有设备的地址，以及两段内存：`0x81c60000`（128 KiB）和 `0x82700000`（4 MiB）。XNU 的内存窗口不能包含这两段，否则同一块内存会有两种缓存属性。

## 内存窗口

XNU 得到 **512 MiB**。B1 用的 256 MiB 装下约 110 MiB 的内核和 32 MiB 尾部后，只剩约 114 MiB。启动到 IOKit 匹配时 512 MiB 够用：Linux 编译的内核报告 `26955 free pages, 5813 wired pages`，每页 16 KiB，空闲约 421 MiB。

DarwinBoot 取能放下窗口的最低空闲地址，载荷卷越大，窗口越靠后。用真实固件测得：

| 内核文件 | 窗口起点 | 窗口终点 |
| --- | --- | --- |
| 约 1 MiB | `0x4b004000` | `0x6b004000` |
| 111 MiB | `0x51004000` | `0x71004000` |
| 241 MiB | `0x59004000` | `0x79004000` |

文件到 256 MiB 上限时，窗口仍在 `0x81c60000` 之前结束。命令在启动前按最坏情况计算一次，启动后再按日志里的实际地址核对一次。

`prelink_check.py` 的 `--max-span` 取 **503234560**：512 MiB 减去 32 MiB 尾部、16 KiB 启动参数和留给设备树的 64 KiB。现在的设备树约 11 KiB。DarwinBoot 自己的 254 MiB 上限更小，所以这个值不会先起作用。它只适用于虚拟板，不能用于手机。

### 给 iOS 更多内存和 CPU

512 MiB 够启动到系统服务，不够运行它们。2027-01-02 在 `SpringBoard` 启动后用调试接口读内核的计数：32,768 页里空闲 334 页，低于内核自己的目标 401 页，145 MB 的数据在压缩器里。40 次取样全部停在 `backboardd` 的内核代码里，也就是一直在换页。

`--memory 4096` 给 XNU 4 GiB，单位是 MiB，可以取 512 到 16384 之间 32 的倍数。大于 512 时还有两处改变：

- **虚拟机的内存**是 2 GiB 加上窗口的大小。
- **载荷卷**用空闲空间填到 `0x83000000` 以后，窗口因此从 `0x85004000` 开始，在日志和上面两段内存之后。窗口比它们前面的空位大，不这样做会把它们包进去。

`--cpus 3` 给虚拟机 3 个 CPU，最多 8 个。没有它也能走到同一步，只是更慢。大于 1 时工具还做两件事：

- **启动参数加上 `armcpu-spi-ipi=0`。** ArmCpu 默认用 1004 以后的中断通知另一个 CPU，QEMU 的 GIC 只到 287，所以通知从来没有送到过。这时内核记录全部调用栈，不会等其他 CPU 停下，随后以 `Assertion failed: not_in_kdp` 崩溃。加上之后改用 SGI 0。
- **指针签名改用 QEMU 自己的简单算法**（`pauth-impdef=on`）。默认的算法用软件计算很慢。签名和校验仍然执行。

K5 的正式验收仍然用一个 CPU 和 512 MiB。

## 日志出口

XNU 的文字从 **PL011 串口**读出，启动参数为 `serial=3`。`printf` 和 `IOLog` 都写控制台，`serial=3` 让控制台使用串口。`Darwin Kernel Version` 和驱动的那一行因此会出现在 QEMU 的串口日志里，[boot_log.py](../tools/boot_log.py) 可以直接读取。同样的文字还有一份在[内存里的日志](boot-log.md)，它从内核的第一条指令开始，串口初始化之前的崩溃只在那里。

| 出口 | 结论 |
| --- | --- |
| PL011 | **选用。** XNU 的 `pexpert/arm/pe_serial.c` 已有轮询式驱动，只差一行 `#define PL011_UART`。`arm_init` 在 `arm_vm_init` 之后就初始化它，很早就有输出 |
| 帧缓冲 | 只有像素。要截图再识别文字，不能直接作为判据 |
| 内核内存日志 | 要知道符号地址和滑移，再用调试器读取。串口没有输出时作为备用 |

需要下面三处，缺一处就没有输出：

1. [pl011-serial-console.patch](../patches/xnu/pl011-serial-console.patch) 在平台配置 `BCM2837.h` 中打开 `PL011_UART`。
2. 设备树的 `/defaults/serial-device` 写明串口节点的编号。
3. 串口节点有同值的 `AAPL,phandle`。XNU 只用这个属性查找节点。

后两处 UniXNU 的生成器都不写，由 `kernel_boot.py` 的 `adt()` 补上。手机的设备树没有 `serial-device`，`serial_init` 直接返回，不会访问串口。

`Xnu.test_serial_port` 已在 QEMU 里验证：XNU 的这份驱动从虚拟板的 Apple 设备树找到串口并写出文字；去掉补丁、`AAPL,phandle` 或 `serial-device` 中的任何一处都会停下。运行的只有这份驱动，不是 XNU。

## 声明为虚拟机

`adt()` 还写入 `/defaults` 的 `vmm-present = 1`。AMFI 启动时等待 `ApplePMGRNub`，这是 Apple 电源管理硬件的驱动，虚拟板上永远不会出现。约 30 秒后 AMFI 以 `AMFI: No PMGR?` panic。XNU 从 `vmm-present` 得知自己在虚拟机里，AMFI 就跳过等待。

**这一项只加在虚拟板上。** 用户态程序也能读到它（`kern.hv_vmm_present`），所以手机是否使用要另行决定。测试和启动命令都确认发布的设备树里没有它。

## iBoot 写入的属性

iPhone 上由 iBoot 在 `/chosen` 写下面三项，缺一项就会 panic。它们在手机和虚拟板的设备树里相同，命令在启动前检查，缺少时拒绝启动。

| 属性 | 值 | 谁需要 | 定义在哪里 |
| --- | --- | --- | --- |
| `amfi-only-platform-code` | 1 | AMFI | 系统配置 |
| `crypto-hash-method` | `sha2-384` | AppleImage4 | 系统配置 |
| `kernel-ctrr-to-be-enabled` | 0 | DEVELOPMENT 内核 | [board.toml](../board.toml) |

`kernel-ctrr-to-be-enabled` 说明启动程序是否用硬件锁住内核代码。SM8975 没有给 XNU 用的这种锁，所以是 0。缺少时内核在 `bsd_init` → `sdt_init` 里停下：`Assertion failed: _unsafe_kernel_text_initialized`。值为 0 时 dtrace 可以在内核代码里设探针，代码页本身仍是只读映射。UniXNU 有三份设备记录遇到同一处断言，也写 0。

## 中断控制器的编号

**缺少 `AAPL,phandle` 时，XNU 会在 IOKit 启动时崩溃。** 带 `interrupts` 的节点要用它查找中断控制器，找不到时 `IODTGetICellCounts` 会读取空指针。UniXNU 的 enchilada 设备记录在真机上见过同一处崩溃，补上这个属性后通过。

- **虚拟板**：`adt()` 为每个有 `phandle` 的节点补上 `AAPL,phandle`，测试核对每个中断都能找到控制器。
- **手机**：SoC 仓库的 `intc` 带有 `interrupts = <1 9 4>`，发布的设备树因此有同样的问题。[`tools/boot_layout.py`](boot-layout.md#中断控制器的编号) 现在会补上 `AAPL,phandle`。UniXNU 打包步骤生成的文件仍然缺少它。

## 验证到哪一步

macOS 运行机的内核[走完了下面每一项](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511)。

| 项目 | 已验证 | 还要在哪里验证 |
| --- | --- | --- |
| 匹配条件 | 补丁能在固定的 XNU 和 UniXNU 全部补丁之后应用。条件只选中虚拟板的节点，不选中发布树的任何节点。[macOS 构建](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53189435200)已编译并链接含补丁的原生内核。Linux 编译的预链接内核匹配成功 | 无 |
| GICv3 | 直接加载的客体在 GICv3 上收到 INTID 27。经过 UEFI 和 DarwinBoot 的 `Handoff.test_handoff_gicv3` 也通过，用的是虚拟板的设备树。[Firmware 工作流](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53189435251)结果相同 | 无 |
| 日志出口 | XNU 的串口驱动在 QEMU 里写出文字，补丁已在同一次 macOS 构建中编译。Linux 编译的预链接内核从串口写出完整日志 | 无 |
| 时基 | 固件、交接客体、自造的内核和 Linux 编译的预链接内核都在 19.2 MHz 下运行 | 无 |
| 启动命令 | 自造的内核经过预链接、`prelink_check.py`、UEFI 和 DarwinBoot，成功和各种失败的退出码都正确。Linux 编译的预链接内核得到退出码 0 | 无 |

以后为 `MdrBattery` 添加匹配条件时必须写明 `madrid-charger`。缺少名称时，它会匹配任意平台设备并访问寄存器，因为它自己不核对机型。

## 对 K4 产物的要求

以下来自 DarwinBoot `e27fa7b` 和 UniXNU 的检查。

- **格式**：arm64 或 arm64e 的 64 位 Mach-O，类型为 `MH_EXECUTE`，或含 `com.apple.kernel` 且入口一致的 `MH_FILESET`。恰好一个 `LC_UNIXTHREAD`，入口四字节对齐，位于可执行段的文件内容里。最多 64 段，互不重叠。
- **大小**：文件不超过 256 MiB，加载跨度不超过 254 MiB。内核、启动参数、设备树和随附文件合计至少比内存窗口小 32 MiB。窗口为 256 MiB 到 16 GiB，步长 2 MiB，这里[用 512 MiB](#内存窗口)。
- **地址**：物理基址与虚拟基址在 32 MiB 块内的偏移相同。窗口避开上面两段内存。
- **内容**：含 `ArmDTPlatform`、`ArmCpu`、`MdrPeripherals`，并用 `patches/xnu/series` 的全部补丁构建。缺少匹配条件或 PL011 补丁的内核不能用于 K5：驱动不会启动，或日志读不出来。
- **启动参数**：ASCII，合并后不超过 1000 字节。命令默认用 `-v serial=3 debug=0x14e ml-timeout-global-scale=100`，可以用 `--args` 改。`serial=3` 必须保留，否则没有日志。最后一项见[计时上限](#计时上限)。这是 UniXNU 在自己的 QEMU 测试里用的参数，在本机型上未验证。
- **文件**：`EFI/UniXNU/Payloads/kernel.macho`、同目录的 `kernel.macho.adt` 和 `EFI/UniXNU/unixnu.toml`，由命令生成。不要直接用 UniXNU 生成的 `kernel.macho.adt`，它缺少 `AAPL,phandle`、`serial-device` 和 `vmm-present`。内核和由它生成的镜像留在本机，不提交。

## 启动和判定

```sh
python3 tools/kernel_boot.py kernel.macho --report report.json --firmware build/uefi/MADRID_QEMU.fd
```

`report.json` 是 `prelink_check.py` 对这份内核的输出。命令依次做这些事：

1. 核对输入。报告的结果必须是 `passed`，摘要与内核一致，跨度放得下。发布的设备树不能带有虚拟板的内容。
2. 组成载荷卷，启动 QEMU。内核和载荷只放在临时目录，结束时删除。
3. 最多等 600 秒（`--seconds`），直到出现驱动的那一行。出现后再观察 45 秒（`--settle`），因为 AMFI 的 panic 来得晚，约在 30 秒后。观察不能更久：不带磁盘启动时，iOS 内核等根设备 60 秒，然后一定会 `panic: Failed to mount root device`。给出 `--disk` 和 `--root` 时还要[挂载系统卷](system-volume.md#怎样判定)才算通过，再给 `--roots` 和[数据盘](data-volume.md) `--data` 时，还要让 `launchd` 走完开机任务并启动服务。加上 `--picture 文件.png` 时，结束前把屏幕存成图片，不影响判定。图片里可能有 Apple 的界面，只留在本机。
4. 打印 QEMU 版本、固件和内核的摘要、脱敏后的串口日志、每次启动的阶段，最后一行是 `K5: passed` 或 `K5: failed` 加原因。日志每行以 `| ` 开头，避免被工作流当作指令执行。

| 退出码 | 含义 |
| --- | --- |
| 0 | 通过 |
| 1 | 启动后失败：panic、异常、DarwinBoot 拒绝、重启、虚拟机退出，或窗口不符 |
| 2 | 参数错误 |
| 3 | 没有启动：输入不符，或缺少工具、固件 |
| 4 | 时间到。原因里写明停在哪个阶段。只到 `handoff` 或 `kernel` 都是这种情况 |

只有 0 算通过。**同一次启动**的日志满足全部条件才算通过：

| 判据 | 依据 |
| --- | --- |
| 有 `Darwin Kernel Version` | XNU 已运行，`kernel` 不为空 |
| 有 `MdrPeripherals: no touch controller is confirmed` | IOKit 匹配并启动了驱动，阶段为 `board` |
| 没有 `panic(`、`Synchronous Exception` 或 `boot refused` | 没有崩溃，`failure` 为空 |
| 发布树检查仍通过 | 发布配置没有启用外设，也没有 `vmm-present` |

只到 `handoff` 说明固件已跳转，不能说明 XNU 已启动。这时先看[内存里的日志](boot-log.md)停在哪一步，再查启动参数、`serial-device` 和内核是否含 PL011 补丁。只到 `kernel` 说明没有看到匹配，先查内核是否含匹配条件，再查根节点名称。

## 在 macOS 运行机上启动

内核不能离开构建它的机器，所以 K5 和 K2、K4 在同一个 job 里完成，固件也在那里构建。**内核、固件和载荷都不上传，也不缓存。** 步骤在 [iokit.yml](../.github/workflows/iokit.yml) 里。

[2027-01-02 的第一次运行](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53212152373/job/164783289866)（`macos-26-intel`，macOS 26.7.3，`669982d`）编出了工具和固件，`test_virtual_board` 的 11 项在真实的 QEMU 里通过。`test_kernel_boot` 有 8 项因缺 `fdtput` 被跳过，job 就此停下。补上 `fdtput` 后，[`2a3a5c0` 的运行](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511)走完了全部步骤。Apple 芯片的运行机还没有排到。

`macos-26-intel` 和 `macos-26`（Apple 芯片）做同样的步骤。GitHub 的 Apple 芯片运行机常常排不到，所以以 Intel 的结果为准，不必等另一台。

### 工具从哪里来

Homebrew 没有 `qemu`、`mtools` 和 `llvm@19` 的 Intel 预编译包。两种运行机因此都用 [boot_tools.py](../tools/boot_tools.py) 准备同一组固定版本，不用 Homebrew 的：

| 工具 | 来源 |
| --- | --- |
| QEMU 10.0.13 | 官方源码，只编 `aarch64-softmmu`，关闭所有可选功能。与记录的资源是同一个版本 |
| mtools 4.0.51、dtc 1.7.2（含 `fdtput`） | 官方源码，libfdt 静态链接 |
| clang、lld、llvm-lib、llvm-rc 19.1.7 | LLVM 官方的 macOS 发行包，约 1.5 GB，只取约 360 MiB |
| glib 2.84.4、PCRE2 10.44、proxy-libintl | 官方源码，静态链接进 QEMU，不单独保留 |

- **核对。** 每个下载文件都核对 SHA-256，proxy-libintl 固定到提交。做好的程序逐个启动并核对版本，只能依赖 macOS 自带的库。
- **不缺程序。** `tests/test_boot_tools.py` 从代码里读出每一步会启动或查找的程序，包括它导入的模块，再与该步 `PATH` 里的目录比较，少一个就失败。本机装了同名程序也能发现。
- **失败就停。** 缺工具、摘要不符、编译失败或版本不对时，这一步报错，后面的步骤不再运行，也不会留下半成品。
- **缓存。** 只缓存 `$RUNNER_TEMP/boot-tools` 这一个目录，在编译内核和下载 Apple 文件之前就存好。脚本改动后缓存自动失效。取回的缓存会逐个文件核对，不符就重新编译。另一个分支第一次运行时可能要重新编译，因为 GitHub 只让分支读取自己和默认分支的缓存。
- **限制。** 这个 QEMU 没有窗口，也不能截图，所以 `--picture` 在这里只写一行说明。固件菜单的测试仍在 Linux 上运行。

在自己的 Mac 上也可以用：`python3 tools/boot_tools.py 目录`，需要 Xcode、ninja 和 pkg-config。

### 步骤

前三步放在 `Prepare pinned sources` 之后、编译内核之前，不必等内核就能发现问题。

1. 取回缓存，准备工具，再存缓存：

   ```sh
   python3 tools/boot_tools.py "$RUNNER_TEMP/boot-tools"
   ```

2. 构建固件：

   ```sh
   export PATH="$RUNNER_TEMP/boot-tools/bin:$PATH"
   python3 tools/firmware.py "$RUNNER_TEMP/uefi" --setup
   ```

   `bin` 里没有 `clang`，内核仍用 Xcode 的编译器。不要把这个目录写进 `GITHUB_PATH`。

3. 用自造的内核走一遍整条命令，并核对 QEMU 与记录的资源一致：

   ```sh
   export MDR_FIRMWARE="$RUNNER_TEMP/uefi/MADRID_QEMU.fd"
   export PATH="$RUNNER_TEMP/boot-tools/llvm/bin:$RUNNER_TEMP/boot-tools/bin:$PATH"
   python3 tests/test_kernel_boot.py -v
   python3 tests/test_virtual_board.py -v VirtualBoard Qemu
   ```

   输出里有 `skipped` 也算失败。跳过的原因会写出缺哪个程序。

4. K4 通过之后、清理之前：

   ```sh
   export PATH="$RUNNER_TEMP/boot-tools/bin:$PATH"
   python3 tools/kernel_boot.py \
     build/unixnu/madrid/ios-27.0.1-24A446-v57ap/madrid/kernel/kernel.macho \
     --report "$RUNNER_TEMP/k4/report.json" --firmware "$RUNNER_TEMP/uefi/MADRID_QEMU.fd"
   ```

5. 清理步骤另外删除 `$RUNNER_TEMP/uefi`。

### 耗时

标「实测」的来自 Intel 运行机：第一次准备工具见上面的第一次运行，其余见 [K5 通过的那次](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511)，全程 40 分钟。脚本会打印每一部分的用时。

| 步骤 | 时间 | 依据 |
| --- | --- | --- |
| 第一次准备工具 | 实测 11 分 27 秒，上限 60 分钟 | PCRE2 37 秒、dtc 11 秒、glib 97 秒、QEMU 280 秒、mtools 30 秒、LLVM 157 秒，其余是下载源码和核对 |
| 有缓存时 | 实测 16 秒 | 取回 111 MB 用 9 秒，逐个文件核对用 7 秒 |
| 固件 | 实测 81 秒和 145 秒，上限 20 分钟 | 包括下载 EDK II |
| 自造内核的测试 | 实测 101 秒，上限 20 分钟 | 本机 82 秒 |
| K2 和 K3 | 实测 14 分钟 | 本机约 2 分钟 |
| K4 | 实测 20 分钟，上限 210 分钟 | 含下载 Apple 的组件和编译参考内核。本机 5 到 7 分钟 |
| K5 | 实测 54 秒，上限 20 分钟 | 其中 45 秒是观察，本机约 50 秒。启动失败时最多等 600 秒 |

### 可能要处理的问题

- **编译失败。** Intel 上已编译成功，Apple 芯片上没有试过。失败时日志里有出错的行和配置日志的末尾。
- **固件摘要。** Intel 运行机和 Linux 得到同一个摘要 `a301fc44…238b`。以后不同也不算失败，证据要写命令打印的实际摘要。
- **EDK II 的主机工具**在 macOS 上由 Xcode 的 clang 编译。它比这版 EDK II 新，所以 `firmware.py` 在 macOS 上不把警告当作错误。这些工具只在构建时运行，不进入固件。

## 未知项

- **系统服务。** 原厂的 `launchd` 已[从虚拟磁盘启动](system-volume.md)，有[数据卷](data-volume.md)时走完开机任务，再[启动系统服务](system-volume.md#开机任务之后)。这些服务能不能正常工作、触控以外的驱动，都没有验证。
- **运行机的负载**会不会超过放大后的[计时上限](#计时上限)。本机在 10 个编译任务同时运行时通过，Intel 运行机上通过一次。

## 改动内核时要知道的

- **不带磁盘启动时，内核停在等磁盘。** 日志里 `Waiting on` 那一行写着它在等 `Apple_HFS` 类型的 `IOMedia`。这是没有指定根设备时的默认条件。
- **加入组件后可能出现新的配对缺口。** 按[配对表](prelink-check.md#配对表)的办法补，不用 `--allow-missing`。
- **改到代码的推送会取消同一分支上还在跑的内核工作流。** 一轮约 40 分钟，等它结束再推送下一次。只改文档不受影响。先在 [Linux](linux-kernel.md) 上找问题，一轮约 8 分钟。
- **手机还要另想办法处理 `ApplePMGRNub`。** 虚拟板靠 `vmm-present` 跳过，这一项不能写进发布的设备树。

不要使用启动参数 `platform-stage` 和 `platform-panic`。`ArmDTPlatform` 会用 `smc` 复位，这台虚拟机的 PSCI 只接受 `hvc`。测试结束时直接停止 QEMU。
