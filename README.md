# 让小米 18 Pro Max 运行 iOS 27

[![Check](https://github.com/JohnsonGee/UniXNU-madrid/actions/workflows/check.yml/badge.svg)](https://github.com/JohnsonGee/UniXNU-madrid/actions/workflows/check.yml)
[![MPL-2.0](https://img.shields.io/badge/license-MPL--2.0-blue)](LICENSE)

中文 | [English](README.en.md)

`madrid` 是这台手机的代号，处理器是 Snapdragon 8 Elite Extreme Gen 6。项目基于 [UniXNU](https://github.com/UniXNU/UniXNU)，目标是启动 iOS 27，再逐步用上全部硬件。

> [!WARNING]
> **还不能装到手机上。** 给手机用的镜像只离线生成过，没有启动，也不提供下载。已有结果来自主机编译、离线资料核对、模拟测试和 QEMU，没有在真机上运行过。请不要刷写。

## 进度

更新于 2027-01-02。[M1：内核与启动环境](docs/roadmap.md#m1-内核与启动环境)**已经完成**，验收都在编译和 QEMU 里，没有用到真机：

- **K4 已通过。** 内核和 V57AP 的系统组件[在 macOS 上预链接成功](docs/prelink-check.md)，没有缺口。
- **K5 已通过。** 同一个内核[在 QEMU 中启动](docs/virtual-board.md)，进入 IOKit 并匹配到板级服务。两项在[同一次运行](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511)里完成。
- **现在进行 [M3：存储与系统启动](docs/roadmap.md#m3-存储与系统启动)。** S4 已通过：在 QEMU 里，内核从虚拟磁盘认证并只读挂载 iOS 27.0.1 的系统卷，[原厂的 `launchd` 已经启动](docs/system-volume.md)。S5 也已通过：`launchd` 在[可写的数据卷](docs/data-volume.md)上走完全部开机任务，并开始[启动系统服务](docs/system-volume.md#开机任务之后)；写入时随机断电、把卷写满后，已确认的数据都在。剩下的 S3 和 S6 需要测试机。
- **M2 的真机启动还没有做。** 它需要测试机。

`main` 会经常并入进行中的工作。并入前要能构建并通过测试，但这不表示功能已经完成，以上面的状态和[任务清单](docs/roadmap.md)为准。

| 功能 | 已经做到 | 接下来 |
| --- | --- | --- |
| 供电、时钟、引脚 | 一张表管理 39 个硬件块的开关顺序，并和原厂设备树逐项核对 | 验证休眠 |
| 双屏触控 | 两屏上电、十指报告、自动重启；模拟验证 HID 设备发布、拒收重试和重开；[51 个跳板与 V57AP 的 IOHIDFamily 一致](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53189435200/job/164711134272) | 在内核中验证触点送达，用真机读数校准 |
| 电池与充电 | 电量上报，原厂 40 个充电模块能在模拟器里跑完整的 100 W 快充 | 真机验证，默认关闭 |
| 存储 | 控制器启动、接管固件的链路、只读请求；用合成数据验证[分区表、只读块设备和数据分区里的磁盘文件](docs/storage.md)；在 QEMU 中[认证系统卷并启动 `launchd`](docs/system-volume.md)，[数据卷可写且经得起断电](docs/data-volume.md) | 核对真机的容量和分区表（S3） |
| USB、PCIe | 控制器启动流程 | 接 iOS 的驱动，装载 Wi-Fi 固件 |
| 相机 | 四颗相机的上电顺序，RAW 图像接收 | 传感器设置，图像处理 |
| 功放和马达 | 上电和芯片识别；[马达按时振动，播放原厂的点按](docs/haptic.md)，只在模拟器里验证 | 功放的初始化和音频通路 |
| GPU | [公共仓库](https://github.com/JohnsonGee/UniXNU-sm8975-common)里已有启动和命令提交 | 在本仓库接入 |
| 构建输入 | [核对了 2,349 项板级属性](docs/stock-diff.md)、[原厂设备树和 40 个充电模块的摘要](docs/firmware-inputs.md) | 复验其余 V57AP 组件，补齐两份信任缓存的摘要 |
| 启动内存 | [清点了 64 段固定保留区和 12 项动态请求](docs/memory-map.md)；用[手机的内存读数](docs/phone-image.md#从手机读取什么)[生成并回读 Apple 设备树](docs/boot-layout.md) | 在手机上启动时核对 |
| UEFI 和 DarwinBoot | 固件可复现；QEMU 中[菜单和 ARM64 客体交接通过](docs/testing.md)，验证内存、帧缓冲、16 KiB 页表和计时器中断；[手机用的固件](docs/phone-image.md)在按手机地址搭的虚拟机里通过 | 在真机上临时启动 |
| 临时启动的准备 | 离线检查启动镜像；内核从第一条指令起[把阶段和崩溃写到屏幕上，也写进一段固定的内存](docs/boot-log.md)，在 QEMU 中逐处中断都能定位；固件先清除引导程序的转储标记，再用看门狗让卡死的手机自己重启；导出日志时去掉标识；[测试前逐项核对](docs/first-boot.md) | 用[不带内核的探测镜像](docs/phone-image.md#不带内核的探测镜像)确认引导程序支持临时启动，以及哪种迹象看得见（B4） |
| 双系统安装 | [设计已定](docs/install.md)：iOS 装在数据分区的一个大文件里，不改分区表；[安装工具](docs/install.md#android-一侧的工具i16)能检查手机、写入系统、切换和撤销，在虚拟机里[每一步断电后都能恢复](docs/install.md#断电和重复执行i12)；[从 Android 直接跳到 UniXNU](docs/install.md#启动入口i17)，不写任何启动分区 | 让固件和内核接收切换凭据（I1.8） |
| 显示 | 两屏的供电、[模式表和帧缓冲检查](docs/display.md)，一屏出错不影响另一屏；[通过显示协处理器开关屏和送帧的驱动](https://github.com/JohnsonGee/UniXNU-sm8975-common/blob/main/docs/kits/display.md)，只在模拟器里验证 | 接上面板数据和供电，在真机上点亮（D1） |
| 音频、传感器 | [音频处理器 ADSP 的启停、崩溃重启和服务重连](docs/adsp.md)，[播放和录音](docs/audio.md)，[四种传感器的发现和 HID 报告](docs/sensors.md)，只在模拟器里验证；[听筒和麦克风的接口](docs/audio-hardware.md)来自官方包，扬声器有保护之前保持关闭 | 加上喇叭保护和麦克风供电（A2.3），给 ADSP 提供传感器的配置文件（A3） |
| 基带、Wi-Fi、蓝牙 | 只有供电；固件都在[官方包](docs/vendor-parts.md)里找到了 | 见[任务清单](docs/roadmap.md) |
| 内核和启动镜像 | [arm64e DEVELOPMENT 内核已链接](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53182488334/job/164689181279)，包含两个板级库和四个 IOKit 目标文件；62 个板级符号齐全；[预链接后在 QEMU 中启动](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511)，匹配到板级服务，再[启动 `launchd`](docs/system-volume.md)；[能离线生成启动镜像](docs/phone-image.md)，已用手机的内存读数生成一份，在 QEMU 里按同样的内存段启动 | 在手机上临时启动（B4、B5） |

**从哪里开始贡献：** [部署与功能清单](docs/roadmap.md)按阶段列出前置任务、负责仓库、验证环境和验收标准。先搜「可接」，再[查找已有 Issue](https://github.com/JohnsonGee/UniXNU-madrid/issues?q=is%3Aissue+is%3Aopen) 或[认领任务](https://github.com/JohnsonGee/UniXNU-madrid/issues/new?template=task.yml)。

第一次参与可以从 **T1.1 触控边界测试** 开始，无需手机或系统组件。

## 安全

- 硬件节点默认全部关闭，要用真机读数逐个确认后才会打开。
- 电压范围由设备树生成，超出范围的请求会被拒绝。
- 手机的存储只读。写入功能默认锁住，只有 [QEMU 虚拟板的一次性磁盘](docs/data-volume.md)会解锁。
- 电荷泵快充有单独的开关，并有独立的看护，见[充电](docs/charging.md)。
- 仓库里没有任何原厂固件。需要时，工具从你自己的手机固件里读取。

## 开始

需要 Git、Python 3.11、clang、LLVM 和 dtc，Linux、macOS 和 Windows 都可以：

```sh
git clone https://github.com/JohnsonGee/UniXNU-madrid
cd UniXNU-madrid
python3 tools/setup.py    # 把固定版本的 UniXNU 和公共驱动放到旁边的目录
python3 tools/check.py    # 编译并运行全部测试
```

## 目录

| 目录 | 内容 |
| --- | --- |
| [`package/board`](package/board) | 从设备树生成的板级数据 |
| [`package/power`](docs/power.md) | 供电表和内存映射，所有驱动的唯一入口 |
| [`package/links`](docs/links.md) | 存储、USB、PCIe、相机、I²C |
| [`package/touch`](docs/touch.md) | 双屏触控 |
| [`package/display`](docs/display.md) | 双屏的模式和帧缓冲管理 |
| [`package/remote`](docs/adsp.md) | 音频处理器 ADSP 的启停和服务连接，[播放和录音](docs/audio.md) |
| [`package/charging`](docs/charging.md) | 充电策略和原厂模块的运行环境 |
| [`package/iokit`](package/iokit) | 外设、电池和触控服务已链接进 XNU，运行测试使用模拟环境 |
| [`package/install`](docs/install.md#安装前检查i11) | 安装前检查和文件工具，在 Android 一侧运行，不进内核 |
| [`package/uefi`](docs/testing.md) | UEFI 平台，给 QEMU 和手机各一份 |
| [`dts`](dts) | 设备树 |
| [`tools`](tools)、[`tests`](docs/testing.md) | 生成、核对和测试 |

代码怎样分层、为什么这样设计，见[架构](docs/architecture.md)。

## 参与

欢迎一起做，先看[贡献指南](CONTRIBUTING.md)。也可以只提供[脱敏的只读观察](https://github.com/JohnsonGee/UniXNU-madrid/issues/new?template=device-reading.yml)，请注明任务编号、机型和系统版本。

## 许可

[MPL-2.0](LICENSE)，版权归 JohnsonGee 所有。可以自由使用，包括商用。修改过的文件在分发时要以同样的许可公开，并保留版权声明。UniXNU 和其他依赖按各自的许可证。

本项目与小米、高通和苹果没有关系。相关名称归各自所有者。
