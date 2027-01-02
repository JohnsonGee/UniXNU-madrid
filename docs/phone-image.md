<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# 离线生成手机的临时启动镜像（B3）

> [!WARNING]
> **镜像没有在手机上启动过。** 已用一台手机的内存读数和真实的 K4 内核生成，只在 QEMU 里启动，见[验证到哪一步](#验证到哪一步)。仓库不提供镜像。启动测试要先通过[测试流程](first-boot.md)并得到机主同意。除[读取内存段](#从手机读取什么)外，这里的命令都不连接手机。

`tools/phone_image.py` 把三样东西装进一个 Android 启动镜像：手机用的 UEFI（`MADRID_PHONE.fd`）、[K4 内核](prelink-check.md)和 [B2 的 Apple 设备树](boot-layout.md)。写完后从成品里逐段拆开，与输入比较，全部一致才留下文件。

## 生成

```sh
python3 tools/firmware.py                                  # build/uefi/MADRID_PHONE.fd
python3 tools/boot_layout.py merged.dtb plan.toml ../layout
python3 tools/phone_image.py ../layout kernel.macho ../image --report report.json
```

`report.json` 是 `tools/prelink_check.py` 对这个内核的输出。`../image` 必须是仓库外的新目录，成功后里面有：

- **`boot.img`**：页大小 4096 的 v4 镜像，没有 ramdisk 和签名，`os_version` 为 0，与原厂 `boot.img` 的写法相同。
- **`entry.img`**：同样的内容，给[从 Android 直接启动](install.md#启动入口i17)使用，不经过引导程序。
- **`image.json`**：各段的偏移、长度、SHA-256、头版本、分区上限、解压后的内存位置、XNU 的内存段和窗口。

`boot.img` 和 `entry.img` 都含有你自己下载的 Apple 组件，不要放进仓库或公开。

用合成布局时，两个工具都要加 `--synthetic`。这种镜像的命令行里有 `synthetic=1`，[`preflight.py`](first-boot.md) 见到就停止，避免误用。

`--seconds` 是[看门狗重启手机](boot-log.md#看门狗)之前的时间，默认 120 秒。

## 不带内核的探测镜像

```sh
python3 tools/phone_image.py --probe ../probe
```

它只有固件和说明机型的设备树，不需要手机的读数，也不含 Apple 的文件。[第一次启动](first-boot.md#两次启动先后不能换)用它，因为能做的事最少：

- 在屏幕上半部写下日志的位置和计时器的频率，倒计时每秒变一次。**倒计时在走，才说明屏幕真的在刷新。**
- 把固件的日志写进内存。
- 等看门狗在第 60 秒重启手机。过了 5 秒还没有重启，就自己发起普通重启。

它不启动内核，不启动处理器的其他核心，不碰供电、显示控制器和存储。除了内存，它只写看门狗的寄存器，以及计时器和中断控制器。

## 镜像里有什么

```text
boot.img
├─ 头，4096 字节
└─ kernel 字段
   ├─ gzip
   │  ├─ MADRID_PHONE.fd，2 MiB
   │  │  ├─ 0x00   ARM64 镜像头，text_offset 0x80000，image_size 是固件加载荷的长度
   │  │  ├─ 0x40   MDRPHONE 记录
   │  │  └─ 0x8000 UEFI 固件卷
   │  └─ 载荷，FAT 卷：EFI/UniXNU/unixnu.toml、Payloads/kernel.macho、Payloads/kernel.macho.adt
   └─ 公开的 madrid 设备树，只用来说明镜像属于哪台手机
```

`MDRPHONE` 记录的格式（第 3 版）在 [PhoneBoot.h](../package/uefi/MadridPkg/Include/PhoneBoot.h)：载荷的位置、长度和 CRC32，屏幕的宽、高和步幅，XNU 所在内存段的起点和长度，到看门狗重启的秒数，以及 Android 把[切换凭据](install.md#unixnu-接收切换凭据i18)放在哪里。最后一项只在布局有 `[record]` 时才有，否则是零。更早版本的固件和镜像不能与它混用，要一起重新生成。

## 引导程序怎样对待它

下面的数值来自 `OS4.0.37.0.XEOCNXM` 固件文件的静态分析，没有在运行中的手机上量过。工具用的值在 [phone.toml](../tools/phone.toml)。

| 项目 | 数值 | 来自 |
| --- | --- | --- |
| 内核缓冲区 | `0xc7800000`，256 MiB | 引导程序设备树里的 UEFI 内存表，`Kernel` 一项 |
| 镜像的位置 | `0xc7880000` | 引导程序把 gzip 内核固定解压到缓冲区起点加 `0x80000`；未压缩的内核按头里的 `text_offset` 放置，这里取同一个值 |
| 解压后的上限 | 189,648,896 字节 | 缓冲区末尾留给设备树（2 MiB）和 `vendor_boot` 的 ramdisk（76,163,939 字节），它们从后往前放 |
| 镜像的上限 | 100,663,296 字节 | `boot` 分区的大小 |
| 屏幕 | `0xf8c60000`，1208 × 2624，每行 4832 字节，BGRX8888 | 显示驱动的代码：步幅是宽度乘 4，不做对齐。起点由引导程序写进 `splash_region` |
| 日志 | `0x82e60000`，1 MiB | 原厂设备树的 `ramoops-region` |

引导程序里有处理 `fastboot boot` 的代码。手机上锁时拒绝，镜像大小不符时也拒绝。加载失败时它会[把当前槽位标为不可启动](first-boot.md#加载失败会改动启动槽)。它在这台手机上能否成功，由 B4 确认。

## 固件怎样启动

QEMU 用的固件不能直接搬到手机上，原因有三个：EDK II 的 `ArmVirtPkg` 只认设备树里的第一段内存，也不理会保留区；它给设备树留的 32 KiB 放不下手机上 1.2 MB 的设备树；UniXNU 的 `UniXNURamDiskDxe` 会先读 `0xa70ff000`，这个地址在手机上属于音频 DSP。所以 [MadridPhone.dsc](../package/uefi/MadridPkg/MadridPhone.dsc) 有自己的开头和三个小部件，其余与 QEMU 版相同：

- **[Start](../package/uefi/MadridPkg/Start)**：从 `x0` 的设备树读出全部内存段，减去保留区，只使用剩下的部分。XNU 的内存段必须与设备树中的某一段完全相同，否则停止。除这一段和固件自己所在的位置外，其他内存不映射，也不交给 DarwinBoot。它还清除引导程序的转储标记，[打开看门狗](boot-log.md#看门狗)，并在屏幕正中画一条蓝线。
- **[LogLib](../package/uefi/MadridPkg/Library/LogLib)**：把固件日志写进 `ramoops` 的控制台区，格式与 Linux 相同。回到 Android 后[不一定读得到](boot-log.md#清除标记时内存不一定保留)。[XNU 接着往下写](boot-log.md)，所以一份日志里有整条启动链。
- **[ScreenDxe](../package/uefi/MadridPkg/ScreenDxe)**：沿用引导程序留下的画面，不碰显示控制器。
- **[PayloadDxe](../package/uefi/MadridPkg/PayloadDxe)**：核对 CRC32，再把载荷当作只读磁盘。
- **[BootManagerLib](../package/uefi/MadridPkg/Library/BootManagerLib)**：没有东西可启动时，在屏幕上写明情况并等待重启。

停止时，日志最后一行是 `MADRID: stopped:` 加原因，屏幕正中的线变成红色，约一分钟后重启，回到 Android。

## 什么时候拒绝生成

- 布局与内核、设备树、屏幕或日志区对不上，或者 `kernel.macho.adt` 缺 `AAPL,phandle`。UniXNU 打包步骤生成的同名文件就是这样。
- 内核没有通过 `prelink_check.py`，或报告属于另一个内核。
- 给的是 QEMU 的固件，或者固件被截断、改动过。
- 镜像超过分区；解压后会碰到 ramdisk；镜像或固件的 64 MiB 内存不在布局的同一个 `[[firmware]]` 范围里。
- Apple 设备树没有告诉 XNU [日志写在哪里](boot-log.md#日志放在哪里)，或者位置与手机不符。切换凭据的位置也一样。
- 布局带有 RAM 盘、信任缓存等随附文件。现在只支持内核和设备树。

## 从手机读取什么

原厂设备树里的主内存是空的，由引导程序在每次启动时填写。没有它，`boot_layout.py` 不输出文件。它只能在手机的 Android 里读，命令只读，需要 root。**由机主自己决定是否运行。**

```sh
su -c 'xxd -p /proc/device-tree/memory/reg'
```

每 16 字节为一段：8 字节起点，8 字节长度，都是大端。读数属于这一台手机，不要放进仓库。内存容量不同的手机，内存段也不同。

2027-01-02 在 `OS4.0.37.0.XEOCNXM` 上读到 22 项，共约 15.2 GiB。与原厂设备树对照：

- 带 `no-map` 的 58 段保留区全部不在内存段里，其余 6 段完整地落在某一段里，没有一段跨在边界上。
- 一项长度为零，一项从页的中间开始。工具和固件跳过前者，后者只用完整的页。
- 4 GiB 以上的最大一段是 8 GiB，对齐良好，XNU 的窗口放在这里。

工具按同样的规则核对每一份读数，对不上就拒绝。固件启动时再把 XNU 所在的段与手机当时的设备树比较一次。

**12 项动态保留区不用读。** 它们在设备树里只有 `size` 没有 `reg`，按[设备树规范](https://devicetree-specification.readthedocs.io/en/latest/chapter3-devicenodes.html)是请求系统动态分配。Android 里看到的位置是 Linux 在那次开机时自己选的，而临时启动时 Linux 没有运行。所以位置由布局文件自己选，工具仍然检查长度、对齐、允许的窗口和重叠。

```toml
[[bank]]                      # 每一项都照抄，包括长度为零的
source = "2027-01-02, /proc/device-tree/memory/reg"
base = 0x0                    # 换成读到的值
size = 0x0

[[dynamic]]                   # 12 项各写一次
source = "own choice, no reading"
request = "/reserved-memory/cnss_wlan_region:size"
base = 0x0                    # 选在 4 GiB 以下的空闲内存里，避开 [[firmware]]
size = 0x2000000
alignment = 0x400000
```

## 验证到哪一步

[主机测试](../tests/test_phone_image.py)用自造的固件和内核检查成品的每个字段，以及上面列出的拒绝条件。[QEMU 测试](../tests/test_phone_firmware.py)让虚拟机像手机那样启动：镜像、屏幕和日志在手机的地址上，内存有多段并带空洞，几条指令代替引导程序。内存段是编的，处理器、计时器和中断控制器是 QEMU 的。看门狗只是一段内存，测试核对固件写进去的数值，并让它不响，看固件是否自己重启。

2027-01-02 在 Debian 13、QEMU 10.0.13 上另做了两次本机试验，没有公开日志：

- **真实内核**：K4 内核（93,192,192 字节）按合成布局打包，`boot.img` 为 27,504,640 字节，占分区的 27%，解压后 104,857,600 字节。把 Apple 设备树换成[虚拟板](virtual-board.md)的以后，同一条路径启动到 `MdrPeripherals: no touch controller is confirmed`。
- **原厂设备树**：把 `OS4.0.37.0.XEOCNXM` 的合并设备树交给固件，只改内存段和中断控制器的地址，64 段保留区都被避开，同样启动到 `MdrPeripherals`。

同一天用[手机的读数](#从手机读取什么)又做了一次，同样没有公开日志：

- **真机镜像**：布局以 `handoff` 通过，`boot.img` 大小不变，`boot_image.py` 回读一致。XNU 的窗口为 4 GiB。
- **按读数搭的虚拟机**：22 段内存全部照搬，配上原厂设备树，只改中断控制器的地址。从 EL1 和 EL2 都走到 DarwinBoot 交接。换上虚拟板的 Apple 设备树后，XNU 约 4.5 秒到达 `MdrPeripherals: no touch controller is confirmed`。

**没有在手机上运行过。** 以下几点只有手机能回答：

- 引导程序是否接受这个镜像，启动时处理器和显示处于什么状态。
- 屏幕是否会自己刷新。面板是命令模式，如果引导程序没有打开自动刷新，写进帧缓冲的内容可能不显示。[公开源码](boot-log.md#屏幕)表明它是打开的。
- 看门狗是否归我们用。从代码看，引导程序在离开 UEFI 时会关掉它。固件[重新打开它](boot-log.md#看门狗)，并设成自己的时间。
- 看门狗复位后，引导程序和 Android 是否像对原厂内核那样保存我们的日志。
- XNU 能走多远。手机的 Apple 设备树没有 `vmm-present`，[虚拟板](virtual-board.md)的说明里提到，AMFI 找不到 Apple 的电源管理硬件时会在约 30 秒后崩溃。
