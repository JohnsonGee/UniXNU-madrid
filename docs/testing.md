# 测试

```sh
python3 tools/check.py                # 全部
python3 tools/check.py supply links   # 只跑这两项
```

它依次检查许可证声明和分层、核对生成的板级数据、为内核编译全部可移植代码，然后运行测试。Linux、macOS 和 Windows 都支持，正式结果以 GitHub Actions 为准。

## 测试怎样工作

- **设备树核对**（`supply`、`board`、`camera_power`）：把代码里的步骤、电压、引脚和等待时间与设备树和 [data](../data) 里的原厂记录逐项比较。
- **模拟硬件**（`touch`、`chip_bus`、`links`、`smmu`、`storage_queue`）：代码运行在模拟的电路板上。模型知道什么时候能访问什么，顺序错了就报错。然后让每一次访问依次失败、丢失回执或从此没有回应，检查撤销结果和重新启动。
- **服务**（`battery`、`charger`、`charging_service`、`soccp`）：用替身代替内核和充电固件。
- **充电模拟器**（`charging`）：在 Unicorn 里执行编译给 iOS 的代码和原厂模块，连接模拟的电池和适配器。
- **启动准备**（`boot_image`、`boot_log`、`preflight`）：用合成的镜像、日志和记录检查[第一次临时启动](first-boot.md)要用的工具，并随机破坏输入。装有 `mkbootimg` 时，再与它生成的镜像逐字节比较，没有时跳过这一项。

修改[任务清单](roadmap.md)时可以单独运行 `python3 tools/check.py roadmap`。它会检查任务编号是否唯一、前置任务是否排在前面、状态是否符合依赖关系，以及推荐给新贡献者的任务能否开始。

充电模拟器需要你自己固件里的文件，没有时会跳过：

```sh
pip install unicorn
MDR_MODULES=/path/to/modules MDR_TREE=/path/to/merged.dtb python3 tools/check.py charging
```

`MDR_MODULES` 是含 `.ko` 文件的目录，`MDR_TREE` 是合并后的设备树，版本必须是 `OS4.0.37.0.XEOCNXM`。

## 在 QEMU 里启动固件（B1.1）

[`package/uefi`](../package/uefi/MadridPkg) 为 QEMU 的 `virt` 虚拟机构建 UEFI，里面有固定版本的 UniXNU 和 DarwinBoot。启动方式模仿手机：Linux 镜像头、`x0` 里的设备树，再加一个当作 initrd 的 FAT 卷。需要 Linux（Windows 用 WSL）、clang、lld 和 LLVM 19、make、C++ 编译器、`uuid-dev`、`mtools` 和 `qemu-system-aarch64`：

```sh
python3 tools/setup.py                      # 已有 UniXNU 目录时，按提示补取 DarwinBoot
python3 tools/firmware.py --setup --twice   # 取回固定版本的 EDK II，在两个目录各构建一次并比较
MDR_FIRMWARE=build/uefi/MADRID_QEMU.fd python3 tools/check.py firmware
python3 tools/qemu.py                       # 打开主屏大小的窗口，自己操作菜单
```

同样的源码和编译器得到同样的镜像，与目录无关。日期取自固定的 UniXNU 提交。

测试检查这几件事：

- 菜单按设备树里主屏的分辨率竖屏显示，按键能移动选中项，选「Power off」后虚拟机关机。
- 内核文件缺失或损坏时，DarwinBoot 拒绝启动并回到菜单，不再倒计时，也不离开 UEFI。
- 没有载荷、载荷损坏或配置无效时，没有东西可以启动，固件自己关机。
- initrd 的地址不在空闲内存里时，固件忽略它。

默认启动项的名字写错时，UniXNU 会改为启动第一项。所以第一项应该是不会造成损害的那一项。

没有设置 `MDR_FIRMWARE` 时，`tools/check.py` 跳过这些测试。[Firmware](../.github/workflows/firmware.yml) 工作流在相关文件改动后重新构建并运行，菜单截图在它的附件里。

这份固件只给虚拟机用。它使用 QEMU 的屏幕、键盘和计时器，不能装到手机上。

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
