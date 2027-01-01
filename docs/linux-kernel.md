# 在 Linux 上编译和启动内核

Linux 构建用来快速排查 K2 到 K5，不用等 GitHub 的 macOS 运行机。**正式验收仍以 [IOKit objects](../.github/workflows/iokit.yml) 工作流为准**，原因见[与 Actions 产物的差别](#与-actions-产物的差别)。

平台差异集中在 [tools/host.py](../tools/host.py)。`link_kernel.py`、`iokit.py`、`prelink.py` 和检查标准在两个平台上相同，macOS 的命令和环境没有变化。

## 安装工具链

XNU 12377 的头文件不能用现成的上游 clang 编译，所以需要单独构建一套工具链。它装在用户目录，不改动 `/opt/unixnu-linux`，也不需要 root。

```sh
python3 tools/setup.py
python3 tools/linux_toolchain.py ~/madrid-linux/toolchain -j 12
```

前提是系统里已有 UniXNU 的 `scripts/linux/setup-toolchain.py` 安装的软件包，以及它放到 `/usr/bin` 的 `xcrun`、`plutil` 和 `codesign`。缺少时先运行一次那个脚本，它需要 root。

[linux_toolchain.py](../tools/linux_toolchain.py) 使用同一组固定版本和同样的步骤，只改四处：

| 改动 | 原因 |
| --- | --- |
| [clang 补丁](../tools/linux/clang-ptrauth-null-values.patch)：`__ptrauth` 接受第四个参数 `"authenticates-null-values"` | `bsd/sys/ucred.h` 和 `osfmk/ipc/ipc_port.h` 使用它，上游 clang 报错。带这个选项的成员对空指针也签名和验证 |
| [iig 补丁](../tools/linux/iig-member-handlers.patch)：内核里的处理函数改用 `OSMemberFunctionCast` | 原来的写法直接复制成员指针的位，签名的鉴别值不对，调用时会触发认证失败 |
| ld64 启用 LTO，并安装 `libLTO` | K4 的参考内核是 RELEASE LTO 构建 |
| 安装后自检 | 确认空指针签名、函数指针类型鉴别、bitcode 格式、LTO 输出和析构函数的位置 |

完成后写入 `madrid.json`，记录 UniXNU 的版本和两个补丁的摘要。补丁或版本变化后，构建脚本会拒绝旧的工具链。`--check` 只做自检。

## 运行

```sh
export UNIXNU_TOOLCHAIN=~/madrid-linux/toolchain   # 必须设置
export UNIXNU_OUT=~/madrid-linux/out               # 不设置时为 build/unixnu
export JOBS=12
work=$UNIXNU_OUT/madrid/ios-27.0.1-24A446-v57ap/madrid

python3 tools/link_kernel.py                                          # K2
python3 tools/hid_target.py --apple /path/to/extracted-ipsw --work $work   # K3，要在 K4 之前
python3 tools/prelink.py ~/madrid-linux/k4                            # K4
python3 tools/kernel_boot.py $work/kernel/kernel.macho \
  --report ~/madrid-linux/k4/report.json --firmware /path/to/MADRID_QEMU.fd   # K5
```

- 本机已有解压后的 `kernelcache` 时，用 `UNIXNU_KERNELCACHE` 指定它，K4 就不再下载。UniXNU 仍会核对 `board.toml` 里的摘要。
- 内核、Apple 文件和工具链都留在本机，不提交，不上传。
- 直接调用 UniXNU 时用 `python3 tools/host.py build kernel …` 代替 `./unixnu build kernel …`。UniXNU 自己的 Linux 步骤固定为 `arm64-apple-ios17.0`，`host.py` 在内存里把它换成本板的目标。

## 与 UniXNU 自带 Linux 步骤的差别

`host.py` 不修改 UniXNU 的检出目录，只做下面几处替换：

| 替换 | 原因 |
| --- | --- |
| 目标改为 `arm64e-apple-ios27.0`，打开函数指针类型鉴别 | 上游 clang 默认不打开。V57AP 的组件有 8277 处带类型鉴别值的 `blraa`，只有 14 处 `blraaz`，内核必须用同一种签名方式 |
| 定义 `__ARM_ARCH_8_2__` 和 `__ARM_ARCH_8_3__` | Apple clang 对 arm64e 默认定义，上游不定义。不定义 8.4 和 8.5，它们会改变 `SCTLR` 的默认值 |
| 构建树副本里的 `prepare-xnu.py`：`libcc_kext.a` 改为 arm64e 目标 | 脚本把目标写死为 arm64，ld64 会忽略这个库，内核就缺两个 `__llvm_profile_*` 函数 |
| LTO 链接另加析构函数参数 | 代码在链接器里生成，拿不到编译参数，会多引用 `___cxa_atexit` |
| 补 `IOGraphicsTypes.h` 和 `HIDDriverKit/IOHIDDevice.h` | 在 macOS 上由 SDK 的 Kernel.framework 提供。前者按固定版本和摘要取自 Apple 公开的 IOGraphics，后者用 `iig` 从固定版本的 IOHIDFamily 生成 |

## 与 Actions 产物的差别

| 项目 | Linux | Actions |
| --- | --- | --- |
| 编译器 | clang 24.0.0git（LLVM `58c46bae2118`，带两处补丁） | Apple clang 21，Xcode 26.6（17F113） |
| 链接器 | ld64-956.6（cctools-port） | Xcode 26.6 自带的 ld |
| SDK | 由 XNU 源码安装的头文件 | iPhoneOS 26.5 |
| K2 内核大小 | 24,788,216 字节 | 25,506,984 字节（`99e7347`） |
| K2 检查 | 62 个板级符号，51 个跳板，无未定义符号 | 相同 |
| K3 检查 | 51 个跳板一致 | 相同 |

Linux 内核的摘要每次重新链接都会变化，两次运行得到的摘要不同、大小相同，所以不能用摘要核对两次构建。

**可以在 Linux 上得出的结论**：源码和补丁能否编译，符号和跳板是否齐全，跳板地址是否正确，以及启动失败停在哪里。

**不能用于正式验收的结论**：内核大小是否合适，K4 的函数能否全部配对，K5 是否通过。这些取决于编译器生成的机器码，要用 Actions 的内核重新确认。
