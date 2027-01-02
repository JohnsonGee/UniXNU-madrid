# 测试

```sh
python3 tools/check.py                # 全部
python3 tools/check.py supply links   # 只跑这两项
```

它依次检查许可证声明和分层、核对生成的板级数据、为内核编译全部可移植代码，然后运行测试。Linux、macOS 和 Windows 都支持，正式结果以 GitHub Actions 为准。

## 测试怎样工作

- **设备树核对**（`supply`、`board`、`camera_power`）：把代码里的步骤、电压、引脚和等待时间与设备树和 [data](../data) 里的原厂记录逐项比较。
- **构建输入**（`stock_diff`、`firmware_inputs`、`memory_map`）：使用公开资料和合成样本检查[属性差异](stock-diff.md)、[组件版本和摘要](firmware-inputs.md)、[内存保留区和硬件窗口](memory-map.md)。真实固件的离线复测命令见各页，私有输入和详细清单留在本机。
- **启动布局**（`boot_layout`）：用合成内存图生成并回读 [Apple 设备树](boot-layout.md)，检查固件、内核、启动参数、帧缓冲和日志的范围。必要地址未知时不输出文件。
- **目标接口**（`hid_target`）：用合成的内核、组件清单和符号表检查 [K3 核对工具](hid-target.md)，包括 51 个方法分别错位和证据缺失的反例。K3 的正式核对在 macOS 工作流里读取真实的 V57AP 组件。
- **虚拟板的显示屏**（`framebuffer`）：用合成的换帧请求检查[哪些画面会被接受](virtual-display.md#一次换帧)、队列和逐行复制，再检查跳板表、虚表区分值的改写和各种拒绝条件。与真实组件的核对在工作流的 K3 里。
- **预链接**（`prelink`、`prelink_check`、`kernel_stack`、`sysctls`）：用合成的内核和组件检查 [K4 回读工具](prelink-check.md)和工作流步骤；指定 `MDR_XNU` 后，从 XNU 源码核对栈的对齐。用自造的内核检查[系统参数的比较](system-volume.md#内核缺少的系统参数)。
- **虚拟板**（`virtual_board`、`kernel_boot`）：把 [QEMU 专用设备树](virtual-board.md)与 QEMU、XNU 源码和发布树比较，再用自造的内核走一遍启动命令，检查通过、崩溃、重启、超时、[挂载根卷和启动 `launchd`](system-volume.md#怎样判定) 的判定。XNU 在这里不启动。
- **K5 的工具**（`boot_tools`）：用替身检查在 Mac 上准备 QEMU 和 LLVM 的脚本，以及工作流只缓存这些工具。还从代码里读出 K5 每一步用到的程序，确认工具目录里都有。不下载，也不编译。
- **模拟硬件**（`touch`、`chip_bus`、`haptic`、`links`、`smmu`、`storage_queue`）：代码运行在模拟的电路板上。模型知道什么时候能访问什么，顺序错了就报错。然后让每一次访问依次失败、丢失回执或从此没有回应，检查撤销结果和重新启动。
- **分区表**（`partition_table`）：用按规范另写的合成分区表检查[读取和拒绝条件](storage.md)，装有 `sfdisk` 时再对照它生成的表。
- **磁盘**（`storage_disk`、`block_device`）：把合成的分区变成[磁盘](storage.md#只读磁盘s2)，用模拟的 IOKit 发布，逐块读回。检查默认只读、解锁后的写入和缓存、越界、并发、断开和每一步失败，并确认手机的代码从不解锁。
- **摘要树**（`hash_tree`）：用 Python 做[摘要树](system-volume.md#认证系统卷s4)，再用内核的代码读取。任意一位改动、换位置、换树根、读取失败或链路断开时，改过的块都不能交出去。
- **虚拟系统盘**（`virtual_storage`）：用模拟的寄存器检查 [QEMU 存储控制器](system-volume.md)的启动，让每一次访问依次出错；再用自造的镜像做一张盘，按分区逐字节读回。
- **数据卷**（`data_volume`）：检查自己写出的 [APFS 数据卷](data-volume.md)，并用 Python 的假文件系统在每一步断电，运行内核里的同一份测试。在 macOS 上还由 Apple 的 `fsck_apfs` 和挂载来核对。
- **文件里的磁盘**（`file_map`）：按[范围表](storage.md#文件里的磁盘s51)读取碎片文件，再和原文件比较。装有 `mke2fs` 和 `debugfs` 时使用真实的 ext4 镜像，并检查删除、覆盖和系统更新后[旧的凭据失效](storage.md#文件归属s52)，以及[切换凭据](storage.md#切换凭据s53)不完整或属于另一份范围表时被拒绝。
- **安装前检查**（`install_check`）：用合成的分区表和数值判断[能不能安装、能装多大](install.md#安装前检查i11)。每个条件单独不满足、读不到或相互矛盾时都要拒绝，空间结果与另写的算法比较。
- **启动记录**（`boot_record`）：在两个槽位的 `recovery` 里[寻找切换凭据和范围表](install.md#启动入口)。旧的、损坏的、放不下的和读不出的都不接受，也不会挡住另一处好的。
- **iOS 的磁盘**（`install_disk`）：从系统盘生成[安装时写入的内容](../tools/install_disk.py)，再用 Android 一侧的代码写进分成两段的文件，在每一次写入时断电，磁盘要么完整，要么算没有写完。
- **借用 recovery**（`install_recovery`）：[写入启动入口再恢复](install.md#断电和重复执行i12)，在每一次写入时断电，恢复后逐字节相同；别的程序改过的分区不动。只在 Linux 上运行。
- **安装工具**（`install_file`）：检查 Android 一侧写出的范围表和凭据，并从合成的手机目录读取状态，每次只改坏一项。读取部分只在 Linux 上运行。还检查写入不能超出放开的那个分区。完整流程和断电由 [`tools/install_test.py` 和 `tools/install_power.py`](install.md#测试) 在 QEMU 里运行，需要另外编译 Android 公共内核。
- **服务**（`battery`、`charger`、`charging_service`、`soccp`）：用替身代替内核和充电固件。
- **双屏显示**（`display`）：对照设备树核对[两屏的模式](display.md)；两块模拟面板从同一块内存读帧，检查行距、范围、回收时机，以及一屏出错时另一屏的画面不变。
- **音频处理器**（`adsp_service`）：让板级代码和公共驱动一起[启动模拟的 ADSP](adsp.md)，检查固件范围、就绪超时、崩溃重启和旧会话失效；让供电、邮箱、装载和安全调用依次失败，确认供电和保留区都能安全收回。
- **播放和录音**（`audio_service`）：把一段已知波形经过[模拟的 ADSP](audio.md) 播出去再录回来，逐个采样比较；检查静音、停止、崩溃后的回调和内存归还。
- **传感器**（`sensor_service`）：从[模拟的 ADSP](sensors.md) 读取四种传感器，用另写的解析器读 HID 描述符并还原每个数值；检查重复标识、整批重试、队列装满、倒退的时间，以及重连后没有旧读数。
- **触控 HID**（`digitizer`、`touch_protocol`）：用模拟 SPI 和 IOKit 运行双屏设备、Goodix 和报告流；逐项解析 HID 描述符，检查双屏交错、拒收重试、撤销和重开。
- **充电模拟器**（`charging`）：在 Unicorn 里执行编译给 iOS 的代码和原厂模块，连接模拟的电池和适配器。
- **手机镜像**（`phone_image`）：用自造的固件、内核和布局[生成启动镜像](phone-image.md)，按格式说明逐个字段回读，检查容量上限和各种拒绝条件。
- **内存里的日志**（`ram_log`、`stop_test`）：把[内核补丁](boot-log.md)里写日志的文件编译成普通程序，在越界即崩溃的内存里检查环形写入、页表、并发，以及随机破坏的头部和设备树。真实内核由 `tools/stop_test.py` 逐处中断，在 K5 之后运行。
- **启动准备**（`boot_image`、`boot_log`、`preflight`）：用合成的镜像、日志和记录检查[第一次临时启动](first-boot.md)要用的工具，并随机破坏输入。装有 `mkbootimg` 时，再与它生成的镜像逐字节比较，没有时跳过这一项。

修改[任务清单](roadmap.md)时可以单独运行 `python3 tools/check.py roadmap`。它会检查任务编号是否唯一、前置任务是否排在前面、状态是否符合依赖关系，以及推荐给新贡献者的任务能否开始。

充电模拟器需要你自己固件里的文件，没有时会跳过：

```sh
pip install unicorn
MDR_MODULES=/path/to/modules MDR_TREE=/path/to/merged.dtb python3 tools/check.py charging
```

`MDR_MODULES` 是含 `.ko` 文件的目录，`MDR_TREE` 是合并后的设备树，版本必须是 `OS4.0.37.0.XEOCNXM`。

## macOS 编译 IOKit 目标文件（K2.1）

[IOKit objects](../.github/workflows/iokit.yml) 使用 macOS 26、Xcode 26.6、Python 3.13、CMake、Ninja 和 `unifdef`。推送时在 Intel 和 Apple 芯片的主机上各跑一次，步骤相同，从 K2 到 [K5](virtual-board.md#在-macos-运行机上启动)。手动运行可以只选一种。`main` 上正在进行的一次总会跑完，期间的推送只留最新的一次排队；其他分支上，新的推送会取消前一次。两者都为 `arm64e-apple-ios27.0` 编译。在干净目录运行：

```sh
python3 tools/setup.py
python3 tools/iokit.py
```

脚本使用 UniXNU 的首轮构建生成 XNU 12377.121.6 的头文件和 `IOPlatformExpert.cpo.json` 编译记录。这一轮没有板级库，可能在链接时报未定义符号；保留 `iokit-bootstrap.log`。已有构建目录可用 `python3 tools/iokit.py --tree 路径` 复用。

检查编译 `Peripherals.cpp`、`Battery.cpp`、`MdrDigitizer.cpp`、`VirtualStorage.cpp`、`DataTest.cpp`、`MdrBlockDevice.cpp` 和跳板，核对 Mach-O 架构、iOS 部署版本、接口的引用和定义、触控和块设备两个类的延迟初始化和 51 个跳板。运行日志列出工具链和符号，结果在构建树的 `build/madrid/iokit.json`。不下载 IPSW，不发布二进制。`python3 tools/check.py iokit` 只在主机验证版本、编译命令和符号检查逻辑。K2 的最终内核链接和 K3 的 V57AP 二进制核对各自验收。

[`b916caf` 的干净构建](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53176428141/job/164670228207)使用 macOS 26.7.3（x86_64）、Xcode 26.6（17F113）、Apple clang 21.0.0 和 Python 3.13.17。`MdrPeripherals.o`、`MdrBattery.o`、`MdrDigitizer.o` 和 `IOHIDBindings.o` 分别为 26472、30136、25008 和 6840 字节，均通过 `arm64e-apple-ios27.0` 检查。首轮 XNU 在未链接外部库时报告未定义符号，这是 K2.1 生成编译记录的阶段。

## 链接原生内核（K2）

同一工作流使用 `python3 tools/link_kernel.py`，在准备好依赖后调用 `./unixnu defconfig madrid_defconfig` 和 `./unixnu build kernel --skip-prelink`。驱动在生成编译记录后调用 `tools/build.py` 和 `tools/iokit.py --tree .`，最终链接使用 `configs/madrid_defconfig` 指定的两个库和七个目标文件。

[`c3d0cdf` 的干净构建](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53182488334/job/164689181279)用时 18 分 37 秒。主机为 macOS 26.7.3（x86_64），使用 Xcode 26.6（17F113）、SDK 26.5、Apple clang 21.0.0 和 Python 3.13.17。以下摘要仅标识该次构建：

```text
Staged arm64e MH_EXECUTE: 25505440 bytes, SHA-256 eb820cad54f7e2880359b1c96e5269e28abfe497a272f34e9356575e41feee14
Link map: libmdr.a, libmdr-charging.a, MdrPeripherals.o, MdrBattery.o, MdrDigitizer.o, IOHIDBindings.o
Verified 62 Madrid symbols, none undefined in kernel
```

51 个跳板全部与仓库地址表一致。工作流只保留日志。为 [K3](hid-target.md) 复建时，在 macOS 的设备仓库根目录执行以下命令，保留本机工作目录中的 `kernel/kernel.macho` 和 `kernel/kernel.json`：

```sh
python3 tools/setup.py
python3 tools/link_kernel.py
work=build/unixnu/madrid/ios-27.0.1-24A446-v57ap/madrid
```

将 `$work` 作为 K3 的 `--work` 参数。另需本机的 V57AP 24A446 清单和原始 KernelCache。

[`00588bd` 的链接日志](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53178793101/job/164677508844)列出了 ArmCpu 的七个可选弱引用。静态内核缺少三个平台睡眠与空闲回调，以及其他机型的四个状态接口。[Madrid 编译步骤](../tools/armcpu.py)在临时副本中将这七处存在性判断固定为假，编译后再次检查符号。ArmCpu 保留 GIC、计时器和多核启动逻辑；传入启动参数也不能注册这些睡眠和 PSCI 空闲回调。依赖版本或判断条件改变时须重新核对。主机测试需要 UniXNU 的 `drivers/ArmCpu` 子模块。

检查读取构建树的 `build/madrid/kernel.map`、`build/madrid/iokit.json` 和输出目录的 `kernel/kernel.macho`。两个库、七个目标文件、类表和跳板有缺项，或内核仍有未定义符号，都会使检查失败。还会核对 `kernel.json` 标记和摘要，回读 51 个跳板，确认其引用 `_vm_kernel_slide` 并与仓库的地址表一致。输出留在构建机上。这个阶段只生成原生内核，不加入 Apple 系统组件，不生成启动镜像。

[`0fb338e` 的构建](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53180602145/job/164683227298)完成了原生链接和暂存校验，但映射文件中含有无法按 UTF-8 解码的字节。检查现在以二进制方式只读取 `# Object files:` 段。意外的字节保留在名字中，防止误认同名文件或符号。

`python3 tools/check.py hid_bindings iokit` 能单独检查链接结果的读取逻辑。安装了 `ld64.lld` 时，用真实跳板和合成的入口及滑移量符号链接小型 Mach-O 文件，再改坏一处指令，确认检查拒绝；没有该链接器时跳过这一项。Ubuntu 工作流安装 `lld-19`。读取 Mach-O 需要固定版本 UniXNU 的 `kits/XnuPrelink` 子模块，已有检出可在 UniXNU 目录运行 `git submodule update --init kits/XnuPrelink`。这些检查都不能证明目标系统里的方法地址正确。

## 在 QEMU 里启动固件（B1.1）

[`package/uefi`](../package/uefi/MadridPkg) 为 QEMU 的 `virt` 虚拟机构建 UEFI，里面有固定版本的 UniXNU 和 DarwinBoot。启动方式模仿手机：Linux 镜像头、`x0` 里的设备树，再加一个当作 initrd 的 FAT 卷。需要 Linux（Windows 用 WSL）、clang、lld 和 LLVM 19、make、C++ 编译器、`uuid-dev`、`mtools` 和 `qemu-system-aarch64`：

```sh
python3 tools/setup.py                      # 已有 UniXNU 目录时，按提示补取 DarwinBoot
python3 tools/firmware.py --setup --twice   # 取回固定版本的 EDK II，在两个目录各构建一次并比较
MDR_FIRMWARE="$PWD/build/uefi/MADRID_QEMU.fd" python3 tools/check.py firmware
python3 tools/qemu.py                       # 打开主屏大小的窗口，自己操作菜单
```

同样的源码和编译器得到同样的镜像，与目录无关。日期取自固定的 UniXNU 提交。

测试检查这几件事：

- 菜单按设备树里主屏的分辨率竖屏显示，按键能移动选中项，选「Power off」后虚拟机关机。
- 内核文件缺失或损坏时，DarwinBoot 拒绝启动并回到菜单，不再倒计时，也不离开 UEFI。
- 没有载荷、载荷损坏或配置无效时，没有东西可以启动，固件自己关机。
- initrd 的地址不在空闲内存里时，固件忽略它。

默认启动项的名字写错时，UniXNU 会改为启动第一项。所以第一项应该是不会造成损害的那一项。

没有设置 `MDR_FIRMWARE` 时，`tools/check.py` 跳过这些测试。[Firmware](../.github/workflows/firmware.yml) 工作流在相关文件改动后重新构建并运行，只有 `main` 分支上传菜单截图。

`MADRID_QEMU.fd` 只给虚拟机用。它使用 QEMU 的屏幕、键盘和计时器，不能装到手机上。

## 在 QEMU 里启动手机用的固件（B3.2）

`tools/firmware.py` 同时生成 `MADRID_PHONE.fd`，它是[手机镜像](phone-image.md)里的固件。测试用的虚拟机没有 `-kernel`，也不给固件串口和显卡：镜像、设备树和几条代替引导程序的指令直接放进内存，日志和画面也从内存里读出来。

```sh
MDR_FIRMWARE="$PWD/build/uefi/MADRID_QEMU.fd" python3 tools/check.py phone_firmware
```

两个固件要在同一个目录里。测试检查：

- 从 EL1 或 EL2 进入，都能把 ARM64 测试程序启动到 4 GiB 以上的内存里，屏幕参数和设备树正确。
- 固件使用的内存段与布局工具算出的相同。保留区在运行前后没有变化，屏幕和日志区除外。
- 镜像带有内核时，只使用记录里的那一段内存和固件自己所在的位置。
- 载荷损坏、记录无效、内存段与镜像不符、镜像落在保留区里、放不下固件时，日志写明原因并停止，不启动内核。
- 没有屏幕或没有日志区时仍能继续，设备树损坏时什么也不写。

## 向 ARM64 测试程序交接（B1）

构建上一节的固件后，在仓库根目录运行：

```sh
MDR_FIRMWARE="$PWD/build/uefi/MADRID_QEMU.fd" python3 tests/test_handoff.py -v
```

[测试](../tests/test_handoff.py)用 clang 和 `ld.lld` 编译[独立客体](../tests/handoff)，把入口、一个 1 MiB 的映像段和 ARM64 线程状态写成 Mach-O，再将它与 [B2 编码器](boot-layout.md)生成的 Apple 设备树放入临时 FAT 卷。虚拟机用 `virt`、单核 `max`、GICv2、2 GiB 内存和 `ramfb`。这里需要能映射 16 KiB 页的 CPU 和有线性帧缓冲的显示设备。固件从空闲内存中选出连续的 256 MiB，退出启动服务后跳到客体入口。

- 客体检查 EL1 状态、`x0` 传入的 `boot_args`、内存窗口、设备树位置和命令行。读取 DarwinBoot 画的绿色标记，在左上角写入 8 × 8 个蓝色像素。宿主从 QEMU 回读交接页、完整设备树和屏幕，逐项核对。
- 串口必须依次出现 `B1: ENTRY`、`MEMORY`、`VIDEO`、`MMU 16K OK`、`TIMER IRQ OK` 和 `PASS`。截断的设备树须被 DarwinBoot 拒绝并回到菜单；多了后缀的命令行须被客体拒绝。
- 没有 `MDR_FIRMWARE` 时检查客体编译和文件结构；装有 QEMU 时还直接加载一组合成参数，分别破坏设备树地址、步幅和命令行，确认客体拒绝。缺 `ld.lld` 时这两项跳过。即使通过完整交接，日志阶段仍是 `handoff`，XNU 启动和板级服务匹配由 K5 单独验证。

[`c3d0cdf` 的 QEMU 日志](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53182488416/job/164689181283)：两次构建的固件 SHA-256 均为 `a301fc44c858c5a8a5bcd9c6110ffc325aa1a6a04405949a2a3676bafcdb238b`。7 项固件测试和 5 项交接测试全部通过。以下是该次虚拟机地址，不能用于手机。`MEMORY` 依次是窗口基址、大小、已用区域末端、设备树字节数；`VIDEO` 是帧缓冲基址、每行字节数、宽度和高度。

```text
B1: ENTRY
B1: MEMORY 0x000000004a000000 0x0000000010000000 0x000000004a108000 0x00000000000030b0
B1: VIDEO 0x00000000bf570000 0x0000000000001000 0x0000000000000400 0x0000000000000300
B1: MMU 16K OK
B1: TIMER IRQ OK
B1: PASS
```

## 结果的含义

| 说法 | 证明了什么 |
| --- | --- |
| 模拟通过 | 代码逻辑符合我们对硬件的理解 |
| 编译通过 | 能生成内核用的目标文件 |
| QEMU | 在虚拟机里观察到的现象 |
| 真机 | 在注明机型和系统版本的手机上测得 |

模拟通过不代表手机能用。模型和代码依据同一份资料，资料有错时两边会一起错。

## 写新测试

写完后故意改坏代码，确认测试会失败。能全部通过的测试如果发现不了改坏的代码，就没有价值。
