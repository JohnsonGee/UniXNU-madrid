# 离线核对 IOHIDFamily（K3）

K3 要核对三处地址：仓库里的 [51 个跳板目标](../package/iokit/abi/ios27-24A446-v57ap/IOHIDBindings.S)、K2 已链接内核中的跳板，以及目标系统 `com.apple.iokit.IOHIDFamily` 里的方法。目标固定为 iPhone18,3 的 iOS 27.0.1（24A446，V57AP）。

| 核对 | 状态 |
| --- | --- |
| 仓库表与真实的 V57AP `IOHIDFamily` | 51 项一致：49 个按虚表槽位，构造和析构函数各按调用关系 |
| K2 内核中的跳板与仓库表 | 51 项一致，见 [`c3d0cdf` 的链接日志](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53182488334/job/164689181279) |
| 同一次运行读取 K2 内核和 `IOHIDFamily` | 51 项一致。正式结果是带 K5 两个补丁的内核，见 [`99e7347` 的核对日志](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53189435200/job/164711134272)；没有这两个补丁的内核结果相同，见 [`007ff60` 的日志](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53186924134/job/164703208555) |
| 真机触控 | 未测 |

## 本地运行

```sh
python3 tools/hid_target.py --apple /path/to/extracted-ipsw                          # 只核对仓库表
python3 tools/hid_target.py --apple /path/to/extracted-ipsw --work /path/to/k2-work  # 完整的 K3
```

- `--apple` 是本机已解包的 IPSW 目录。按 [F3](firmware-inputs.md) 保留根目录的 `BuildManifest.plist` 和清单指定的原始 `KernelCache` 文件，不需要其他组件。预先解压的 Mach-O 不能替代原始文件。
- `--work` 是 K2 的工作目录，应包含 `kernel/kernel.macho` 和 `kernel/kernel.json`。工具检查 arm64e `MH_EXECUTE`、`native-only` 记录、长度、两项 SHA-256 和链接基址。需要保留链接符号。**不带 `--work` 的成功不算完成 K3**，输出会注明没有检查内核。
- 需要 Python 3.11 或更新版本、项目固定版本的 UniXNU 和 `kits/XnuPrelink`。UniXNU 的解压接口在 macOS 使用 `compression_tool`，在 Linux 使用本地 `lzfse`。Windows 可以运行合成测试。

[hid_target.py](../tools/hid_target.py) 按[系统配置](../os-profiles/ios-27.0.1-24A446-v57ap/profile.toml)核对版本、构建号、机型、设备类别、芯片和板号，再检查原始文件名和 SHA-256。每次解压都使用新建的仓库外临时目录，退出时清理。工具不连接网络，不改动输入，不生成预链接镜像。原始文件和中间产物留在本机。

只有 [hid_fetch.py](../tools/hid_fetch.py) 连接网络。没有解包的 IPSW 时，它从系统配置固定的苹果地址用 HTTP 分段请求读取压缩包目录、`BuildManifest.plist` 和 `KernelCache`，不下载整个文件：

```sh
python3 tools/hid_fetch.py /path/to/new-folder      # 之后把这个目录交给 --apple
```

目标目录须是仓库外的新目录。`KernelCache` 与固定的 SHA-256 不符时，工具删除该文件并以 `1` 退出。

## 在 Actions 里核对

`IOKit objects` 工作流链接 K2 内核后，在同一台 macOS 运行机上取得这两个文件并运行完整的 K3。核对必须排在预链接之前，因为 K4 会覆盖 `kernel/kernel.macho`。文件和解压结果只放在 `RUNNER_TEMP`，这一步结束时删除；内核和 Apple 文件不上传，也不进缓存。公开日志只有符号名、地址、统计、长度和 SHA-256。任何一项不一致或无法证明，工作流就失败。

## 表里为什么是 `0xfffffff0…`

苹果的组件集合从 `0xfffffe0007004000` 开始，表里的地址比它在集合中的位置高 `0x1f000000000`。这是有意的：

1. UniXNU 的 `scripts/build-xnu-4k-baseline.sh` 用 `ARM64_LINK_ADDR=0xfffffff007004000` 链接 XNU。
2. `kits/XnuPrelink` 的 `rebase_collection()` 把整个集合移到内核的链接基址，各组件的相对位置不变。
3. XNU 的 `arm_slide_rebase_and_sign_image()` 以移动后的基址计算 `vm_kernel_slide`。跳板算出的“滑移量加表中地址”因此就是方法的运行时地址。

`NativeIOA2Audio` 的 V57AP 表用同样的算法。工具从集合读出原基址再换算，并要求 K2 内核的基址等于 `0xfffffff007004000`。如果换掉预链接方式或链接基址，这张表须重新生成。

## 怎样认出每个方法

这个发行版的 301 个组件都没有符号。落在代码段里不能说明地址属于哪个方法，所以证据来自组件自身：

| 对象 | 证据 |
| --- | --- |
| 类 | 唯一一处注册代码把名字 `IOHIDDevice`、大小 `0xd0` 和 `gMetaClass` 交给 `OSMetaClass`。大小与公开头文件一致 |
| 虚表 | 207 个槽位的签名区分值依次等于[公开虚表](../package/iokit/abi/ios27-24A446-v57ap/IOHIDDevice.slots)中声明名的 SipHash，且 `getMetaClass()` 返回上面的 `gMetaClass` |
| 49 个虚方法 | 所在槽位的指针。`IOService::probe` 和 `newVendorIDNumber` 的区分值相同，所以槽位和区分值要一起核对 |
| 构造函数 `C2` | 唯一一个把这张虚表写进对象的构造函数，同时是派生类构造函数调用的基类构造函数 |
| 析构函数 `D2` | 派生类的两个析构函数都调用的那一个 |

公开虚表由 clang 19 从固定版本的 `IOHIDFamily-2238.120.5` 和 `xnu-12377.121.6` 头文件编译得到。公开源码没有 iig 的生成文件，编译时用占位宏补上它唯一影响虚表的 `Dispatch` 覆盖。每行先写引入该槽位的声明，再写跳板用到的方法。

逐项结果有三种：`confirmed` 是地址一致；`mismatch` 是找到了方法但地址不同；`unconfirmed` 是缺少上述证据。有任何一项不是 `confirmed` 就返回 `1` 并逐个列名。类或虚表本身认不出时直接停止，不猜测地址。带 `--work` 时再由 `hid_bindings.check()` 核对内核里的 51 个跳板和 `_vm_kernel_slide` 的引用。

成功仅说明这些方法和跳板一致，无法证明运行时行为、系统签名、预链接或真机触控可用。

## 合成测试

```sh
python3 tools/check.py hid_target
```

测试临时构造清单、IM4P 容器、带签名指针链的组件集合和 K2 文件，替换外部 LZFSE 解码器。它逐个改错 51 个地址、交换任意两个方法，并改坏类名、大小、虚表、构造和析构的调用关系、执行权限和文件结构；它还逐一破坏 Mach-O 加载命令的长度与位置、跳板宏、地址表的顺序和 K2 的记录。另用 UniXNU 的 `rebase_collection()` 确认换基前后结论相同，用 clang 核对全部区分值。取文件的部分用本机回环服务器测试，确认只读取两个文件，并拒绝摘要不符、路径越界和缺少文件的压缩包。无需 Apple 文件或内核编译。
