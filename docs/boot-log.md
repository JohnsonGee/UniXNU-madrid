<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# 内存里的启动日志（L0）

**已在 QEMU 里通过（2027-01-02）。** 真实的预链接内核在 17 种情况下都从内存里的日志找到了最后阶段，见[macOS 上的运行](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53278543392/job/164995760620)，Linux 本机的结果相同。手机上没有启动过。

手机没有接出来的串口，屏幕要等内核初始化控制台之后才有文字，面板还可能不刷新。所以 XNU 从第一条指令起就把日志写进一段固定的内存，与[手机固件](phone-image.md#固件怎样启动)用的是同一段。手机断电后它就没了，所以要看[怎样重启才能留住日志](#怎样重启才能留住日志)。在真机上还没有读到过我们自己的日志。

## 阶段

[`tools/boot_log.py`](../tools/boot_log.py) 按下面的顺序找最后一个阶段。`MADRID:` 开头的行只写进内存，不上串口。

| 阶段 | 日志里的那一行 | 到这里为止完成了什么 | 停在这里时接下来查什么 |
| --- | --- | --- | --- |
| `firmware` | `MADRID: image 0x…` | 引导程序跳进了手机固件 | 内存段、设备树、屏幕。停下时最后一行是 `MADRID: stopped:` 和原因 |
| `menu` | `UNIXNU:` | UniXNU 菜单已运行 | 启动项和载荷 |
| `loader` | `DARWINBOOT: ARM64 va=` | DarwinBoot 已放好内核 | 内核、设备树、内存窗口 |
| `handoff` | `DARWINBOOT: inputs validated; …` | 已离开 UEFI | 内核入口、启动参数，设备树里有没有[日志的位置](#日志放在哪里) |
| `XNU entry` | `MADRID: XNU entry` | XNU 的第一段代码已运行，MMU 还关着 | 内存窗口、第一份页表 |
| `XNU mmu` | `MADRID: XNU mmu` | 第一份页表和缓存已打开，进入 `arm_init` | 内核里地址的修正 |
| `XNU fixups` | `MADRID: XNU fixups` | 指针已修正 | 设备树、启动参数、CPU 拓扑 |
| `XNU thread` | `MADRID: XNU thread` | 有了第一个线程，XNU 自己能处理异常 | 计时器频率、CPU 初始化 |
| `XNU cpu` | `MADRID: XNU cpu` | CPU 和调度的基础已就绪 | 内存大小、内核各段的映射 |
| `XNU tables` | `MADRID: XNU tables` | 换成了 XNU 自己的页表 | 物理内存管理 |
| `XNU memory` | `MADRID: XNU memory` | 内核的内存映射完成 | 串口、控制台、屏幕 |
| `kernel` | `Darwin Kernel Version` | XNU 打印了版本 | 平台驱动、中断、计时器 |
| `board` | `MdrPeripherals: …` | 本仓库的内核服务已运行 | 对应外设 |

阶段之外还有两类内容：

- **崩溃原因。** 有线程之前，XNU 的异常处理代码还不能用，出错只会原地打转。现在由一组单独的异常向量写下 `MADRID: stopped: exception in the kernel, esr …, pc …, far …`。`pc` 已换算成内核的链接地址，可以直接用符号表查。有线程之后由 XNU 自己 panic。串口和控制台初始化之前，它只写一行 `panic: …`，里面有原因和 `pc`；之后是带调用者地址的 `panic(cpu …)` 全文。两种都进日志。
- **控制台的全部文字。** `printf`、`IOLog`、`kprintf` 和 panic 都有一份。屏幕转为图形界面、控制台不再显示时也照写。

## 日志放在哪里

[补丁](../patches/xnu/ram-log.patch)不含任何地址。位置来自 Apple 设备树的 `/chosen/ram-log`：16 字节，先是起点，后是长度。

| 谁写入 | 位置 |
| --- | --- |
| [`tools/boot_layout.py`](boot-layout.md)，用布局文件的 `[log]` | 手机的 `0x82e60000`，1 MiB，原厂 `ramoops-region` 的控制台区 |
| [`tools/kernel_boot.py`](virtual-board.md) | 虚拟板用同一个地址 |

- **没有这一项，或者位置不合格，就不写日志**，内核照常启动。不合格是指：没有按 16 KiB 对齐，超过 32 MiB，跨过 32 MiB 的边界，或者碰到内核自己的内存。
- [`tools/phone_image.py`](phone-image.md) 拒绝日志位置与手机不符的设备树。
- 格式与 Linux 的 `fs/pstore/ram_core.c` 相同：12 字节的头，后面是环形的文字，写满后覆盖最旧的部分。
- XNU 接着固件的日志往下写，所以一份日志里有整条启动链。头部损坏时丢掉旧内容，从头开始。头里的数字不会直接当作下标使用。
- 只有 DEVELOPMENT 和 DEBUG 内核有这份日志。给 K4 做对照的 RELEASE 内核不含它。

## 怎样重启才能留住日志

**先看 `/data/vendor/diag`，再看 `pstore`。** 在这台手机上，崩溃和按键强制重启的日志由引导程序存进闪存，开机后再由原厂服务搬到这个目录。`/sys/fs/pstore` 是空的，不等于日志丢了。

> [!WARNING]
> **不要为了留日志去练习按键。** 2027-01-02 机主在 Android 里按住电源键和音量下键，屏幕黑了很久，看上去像坏了，后来才重新开机。两处都没有新日志，系统时间变成了 2026-12-17，说明手机彻底断过电。按了多久没有记录，手机现在正常。
>
> 万一已经这样重启：**立即松开所有键，等几分钟，什么都不要按。** 引导程序存日志时屏幕可能一直是黑的，这时再长按电源键会断电，日志就没了。

高通手机有两种重启。热复位不切断内存的供电，内容还在；硬复位会断电，内容丢失。下表的设置来自官方包 `OS4.0.37.0.XEOCNXM`：

| 怎样重启 | 引导程序设成哪一种 | Android 的日志 |
| --- | --- | --- |
| 电源键加音量下键（3.1 秒后报警，再过 2 秒复位） | 热复位 | 真机上有一次完整留下，在 `/data/vendor/diag`；2027-01-02 那次没有 |
| 只按电源键（10.3 秒后报警，再过 2 秒复位） | 硬复位 | 丢失 |
| 一直按住不放，约 16 秒 | 彻底断电，推断由电源键触发 | 丢失 |
| PSCI `SYSTEM_RESET`，也就是 `adb reboot`，以及我们的固件和平台驱动发起的重启 | 硬复位 | 丢失，真机上见过 |
| PSCI `SYSTEM_RESET2`，要求热复位 | 手机不允许崩溃转储时，`bl31` 会拒绝 | 不能指望 |
| 看门狗超时，原厂内核崩溃后走的就是这条路 | 热复位 | 真机上见过，在 `/data/vendor/diag` |

- **回到 Android 后先读日志，再做别的。** `pstore` 里的内容下一次重启就会被覆盖。
- **没有找到会替你重启的看门狗。** 引导程序自己开着看门狗，27 秒报警，32 秒复位，但在离开 UEFI、把手机交给镜像时会把它关掉。我们的固件和内核没有再打开，所以死机后手机会一直停着。由固件重新打开它，可以让死机自动变成复位，但要先解决[下面的问题](#我们的镜像会走哪条路)。

### 热复位之后发生什么

以下读自官方包里的程序，标了「推断」的除外：

1. 引导程序查看一个不会被热复位清掉的标记。没有标记就正常启动，有标记就先运行转储程序。Android 运行时标记一直开着，普通重启前才关掉。
2. **小转储**把几段内存存进闪存，其中就有 `ramoops` 的两个 1 MiB。这一阶段不显示任何文字，屏幕是黑的。要多久没有查到，程序给自己设了 30 秒的看门狗。
3. 存完后，它用**硬复位**重新启动，所以这时 `pstore` 是空的。前提是标记只有小转储；如果还开着完整转储，它会接着等电脑。Android 在手机上用哪一种还没有读过。
4. 开机后，原厂服务 `hypsys_vendor` 找到没有处理过的转储，把日志写成 `/data/vendor/diag/last_kmsg`，旧的依次改名为 `last_kmsg_1` 到 `last_kmsg_4`，并在 `md_history` 里记一行原因。

**引导程序因此会自己写闪存**，写进 `minidump` 或 `blackbox` 分区。这是手机本来就有的行为，但请求真机测试时必须告诉机主。

2027-01-02 那次最可能的经过（推断）：复位按设置发生了，屏幕黑着时又按了键，或者键一直没有松开，手机在存完之前断了电。也可能是转储程序停在等电脑的那一步，最后靠长按断电。

### 我们的镜像会走哪条路

**上面的路多半不适用于我们的镜像，手机还可能停住不动。** 以下是推断，没有在真机上试过，是 B5 之前要解决的风险：

- UEFI 启动时把标记改成**完整转储**。手机不允许转储时则清除它。交给镜像时它就是这个值，我们的固件不改它。
- 标记是完整转储时，热复位后跳过小转储，日志不会进入 `/data/vendor/diag`。转储程序随后等待电脑通过 USB 取走内存，**没有时限，看门狗也关掉了**。手机看上去就像死机，只能长按电源键断电，日志随之丢失。
- 标记已清除时，热复位后正常启动，日志应当出现在 `pstore`。
- 小转储按固定地址取内存，搬运日志的服务也没有检查内容是不是 Android 的。所以只要标记是小转储，我们的日志应当也会被存下来。

解决办法是让固件在启动内核前把标记设成小转储或清除，这要通过 `bl31` 的安全调用。选哪一种还没有决定。

### 没有反应时怎样开机

关机状态下，电源键要按住**约 2.5 秒以上**再松开。引导程序会拒绝更短的按键，并重新关机。彻底断电后手机会不会自己开机，没有查到。

### 为什么普通重启后是空的

2027-01-02 在手机上用 `adb reboot` 重启，9 到 130 秒内 `/sys/fs/pstore` 一直是空的。这是硬复位的正常结果，不是 Android 删掉了文件：

- **原厂内核确实用这段内存。** `pstore`、`ramoops`、控制台和 `pmsg` 都编进了内核，不需要模块。设备树的 `ramoops-region` 从 `0x82e60000` 起共 2 MiB，前一半是控制台，后一半是 `pmsg`。没有设 `record-size`，所以只会有 `console-ramoops-0` 和 `pmsg-ramoops-0`，没有 `dmesg-ramoops-*`。内核命令行里没有 `ramoops`、`pstore` 或 `reboot=` 参数。
- **重启命令走硬复位。** 原厂内核在普通重启前关掉崩溃转储，然后调用 PSCI `SYSTEM_RESET`。`bl31` 收到后把电源管理芯片设成硬复位。断电后头部无效，`ramoops` 就不建立文件。
- **Android 只读不删。** `init.rc` 挂载 `pstore` 并设置权限，`bootstat` 和健康服务会读 `console-ramoops-0`。没有找到清空或移走它的脚本和服务。
- **崩溃时也不在这里。** 崩溃后由转储程序[存进闪存](#热复位之后发生什么)，随后的硬复位同样会清空 `pstore`。
- **没有找到会清掉它的引导程序。** 正常启动用到的 `xbl`、`uefi`、`bl31` 里没有找到使用这个地址的地方。UEFI 的内存表也没有列出它，所以不能排除有代码临时借用这段内存。

## 怎样读

```sh
# 在手机的 Android 里，只读，需要 root。由机主决定是否运行
su -c 'ls -l /data/vendor/diag /sys/fs/pstore'           # 先看时间，确认是这一次的
su -c 'cat /data/vendor/diag/last_kmsg' > private.log
su -c 'cat /sys/fs/pstore/console-ramoops-0' > private.log   # 上一个文件没有更新时

python3 tools/boot_log.py private.log --export public.log
```

工具接受这份文字、串口日志，也接受带头部的原始内存和 `last_kmsg`。它打印每次启动到了哪个阶段、第一个错误是什么，并导出[去掉设备标识](first-boot.md#三个工具)的日志。公开前仍要自己看一遍。

## 验证

### 故意中断

```sh
python3 tools/stop_test.py kernel.macho --report report.json --firmware build/uefi/MADRID_QEMU.fd
```

它启动同一个预链接内核的多份副本，多数只改一个函数的第一条指令：换成未定义指令，或者原地循环。判定只看虚拟机内存里的日志，不看串口。四台虚拟机并行时，全部跑完约 40 秒。

| 情况 | 改动的函数 | 日志里的最后阶段 | 日志里的原因 |
| --- | --- | --- | --- |
| MMU 打开之前出错 | `ram_log_map` | `XNU entry` | 异常，`pc` 是这个函数 |
| MMU 打开之前死循环 | `set_mmu_ttb` | `XNU entry` | 没有，日志停在这里 |
| 修正内核里的地址 | `static_if_init` | `XNU mmu` | 异常，`pc` 是这个函数 |
| 初始化第一个 CPU 的数据 | `cpu_data_init` | `XNU fixups` | 异常，`pc` 是这个函数 |
| 有线程之后出错 | `cpu_bootstrap` | `XNU thread` | 一行 `panic:`，`pc` 是这个函数 |
| 有线程之后死循环 | `rtclock_early_init` | `XNU thread` | 没有，日志停在这里 |
| 建立 XNU 自己的页表 | `arm_vm_init` | `XNU cpu` | 一行 `panic:`，`pc` 是这个函数 |
| 两套页表之间 | `pmap_bootstrap` | `XNU tables` | 一行 `panic:`，`pc` 是这个函数 |
| 初始化串口 | `serial_init` | `XNU memory` | 一行 `panic:`，`pc` 是这个函数 |
| 虚拟内存 | `vm_mem_bootstrap` | `kernel` | 完整的 panic |
| 第一个内核线程 | `kernel_bootstrap_thread` | `kernel` | 完整的 panic |
| 1 GHz 的计时器，不加 `ml-timeout-global-scale` | 不改内核 | `XNU thread` | `panic: preemption disable timeout exceeded` |
| 日志里已有固件写的内容 | `cpu_data_init` | `XNU fixups` | 同上，旧内容还在前面 |
| 日志已经写满一圈 | `cpu_data_init` | `XNU fixups` | 同上 |
| 头部里的数字越界 | `cpu_data_init` | `XNU fixups` | 同上，旧内容被丢掉 |
| 内存里只有随机数据 | `cpu_data_init` | `XNU fixups` | 同上，旧内容被丢掉 |
| 正常启动，再重启一次 | 不改内核 | `board` | 没有。串口上的每一行都在日志里，重启后第一次的日志还在 |

1 GHz 那一项是真正发生过的故障：[做虚拟板时](virtual-board.md#诊断内核的结果)串口上什么都没有，要用调试器才知道原因。现在日志直接写出来。

没有预链接的内核（K2）也试过。它[本来就不能启动](linux-kernel.md#单独启动-k2-的内核)，日志指出的位置正是已知的 `static_if_init`。

### 从手机的固件开始

用[手机的固件](phone-image.md)和按手机地址搭的虚拟机启动同一个内核，日志从固件的第一行一直连到 XNU：

| 设备树 | 结果 |
| --- | --- |
| 手机的，没有串口 | 走到 `kernel`，停在等待中断：QEMU 的中断控制器不在手机的地址上。这时屏幕上还没有 XNU 的任何文字，只有日志说明它走到了哪里 |
| 虚拟板的，有串口 | 走到 `board` |

再把这段内存原样放进一台运行 Linux 6.12 的虚拟机，设备树里用手机的 `ramoops-region` 大小和地址。`/sys/fs/pstore/console-ramoops-0` 的内容与 XNU 写的逐字节相同。

### 不启动内核的检查

`python3 tools/check.py ram_log` 把补丁里写日志的文件编译成普通程序，在越界即崩溃的内存里运行：绕圈、并发写入、页表，以及各两万个随机破坏的头部和设备树，没有越界。导出时去掉标识由 `boot_log` 的测试检查。

## 还不知道的

- **没有在手机上写过，也没有读到过。** 热复位后这段内存是否完整、中途有没有别的程序借用，还不知道。Android 的日志能完整留下，说明硬件和引导程序做得到，但我们的镜像[条件不同](#我们的镜像会走哪条路)。
- **转储标记在手机上的实际值没有读过**，也不知道手机是否允许转储。从已有的日志推断是允许的。[第 29 项](phone-tasks.md#二用到时再读)可以只读查看。
- **看门狗复位前的最后一行。** 日志按不缓存的设备内存写入，写完即到内存，但没有在真机上试过在写的中途复位。
- **用户态的日志不在这里。** `launchd` 写到控制台的文字会进来，系统日志不会。
