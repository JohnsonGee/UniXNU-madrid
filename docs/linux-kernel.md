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

[linux_toolchain.py](../tools/linux_toolchain.py) 使用同一组固定版本和同样的步骤，只改五处：

| 改动 | 原因 |
| --- | --- |
| [clang 补丁](../tools/linux/clang-ptrauth-null-values.patch)：`__ptrauth` 接受第四个参数 `"authenticates-null-values"` | `bsd/sys/ucred.h` 和 `osfmk/ipc/ipc_port.h` 使用它，上游 clang 报错。带这个选项的成员对空指针也签名和验证 |
| [iig 补丁](../tools/linux/iig-member-handlers.patch)：内核里的处理函数改用 `OSMemberFunctionCast` | 原来的写法直接复制成员指针的位，签名的鉴别值不对，调用时会触发认证失败 |
| [LLVM 补丁](../tools/linux/llvm-kernel-abi.patch)：`-mllvm -arm64e-kernel-abi` | arm64e 文件的 CPU 子类型写明指针签名的 ABI。Apple clang 给内核写 `0xc0000002`，上游总是写用户态的 `0x80000002`。DarwinBoot 要求 `com.apple.kernel` 与整个文件的子类型相同，不同时报 `boot refused: Load Error` |
| ld64 启用 LTO，并安装 `libLTO` | K4 的参考内核是 RELEASE LTO 构建 |
| 安装后自检 | 确认空指针签名、函数指针类型鉴别、bitcode 格式和析构函数的位置，以及 C、汇编、LTO 和链接器的输出都是内核的子类型 |

完成后写入 `madrid.json`，记录 UniXNU 的版本和三个补丁的摘要。补丁或版本变化后，构建脚本会拒绝旧的工具链。`--check` 只做自检。

## 运行

```sh
export UNIXNU_TOOLCHAIN=~/madrid-linux/toolchain   # 必须设置
export UNIXNU_OUT=~/madrid-linux/out               # 不设置时为 build/unixnu
export JOBS=12
work=$UNIXNU_OUT/madrid/ios-27.0.1-24A446-v57ap/madrid

python3 tools/link_kernel.py                                          # K2
python3 tools/hid_target.py --apple /path/to/extracted-ipsw --work $work   # K3，要在 K4 之前
python3 tools/framebuffer_target.py --apple /path/to/extracted-ipsw --work $work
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
| 编译器 | clang 24.0.0git（LLVM `58c46bae2118`，带三处补丁） | Apple clang 21，Xcode 26.6（17F113） |
| 链接器 | ld64-956.6（cctools-port） | Xcode 26.6 自带的 ld |
| SDK | 由 XNU 源码安装的头文件 | iPhoneOS 26.5 |
| K2 内核大小 | 24,788,216 字节 | 25,507,056 字节（`168e7ca`，Intel 运行机） |
| K2 检查 | 62 个板级符号，51 个跳板，无未定义符号 | 相同 |
| K3 检查 | 51 个跳板一致 | 相同 |
| `__TEXT_EXEC` + `__KLD` | 10,403,840 字节，上限 12,222,464 | 10,731,520 字节 |
| `__DATA_CONST` + `__LASTDATA_CONST` | 1,294,336 字节，上限 1,627,752 | 1,294,336 字节 |
| `__TEXT` | 1,703,936 字节 | 1,687,552 字节 |
| `__LINKEDIT` | 9,535,488 字节 | 9,945,088 字节 |
| 匹配器看到的 DEVELOPMENT 函数 | 29,801 个 | 52,233 个 |
| 参考内核的函数 | 19,668 个 | 19,830 个 |
| 与原厂配对的函数 | 14,077 / 21,793 | 16,976 / 21,793 |
| K4 配对缺口，没有审核配对时 | **238 个地址**，608 处引用，13 个组件 | **15 个地址**，15 处引用，4 个组件 |
| 全新构建到 K2 通过 | 125 秒（16 核，`JOBS=12`） | 18 分钟 |
| K4，含参考内核 | 5 分 15 秒 | 18 分钟 |

Actions 一栏来自[运行 53197810473](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53197810473/job/164737777819)。其余各段大小相同。Linux 内核的摘要每次重新链接都会变化，大小也随构建目录的路径略有不同，所以不能用摘要核对两次构建。

Actions 的 15 个缺口全部包含在 Linux 的 238 个里。多出的 223 个是编译器差异：匹配器靠函数的机器码形状配对，上游 clang 生成的形状与原厂不同的更多（签名校验过的形状锚点 916 对 3,233）。现在的[配对表](prelink-check.md)按符号名写，两个平台共用。

**可以在 Linux 上得出的结论**：源码和补丁能否编译，符号和跳板是否齐全，跳板地址是否正确，以及启动失败停在哪里。

**不能用于正式验收的结论**：内核大小是否合适，K4 的配对，K5 是否通过。这些取决于编译器生成的机器码，要用 Actions 的内核重新确认。Linux 的缺口清单只能当作上界，不能说明 Actions 缺什么。

## K2 到 K5 的结果

2027-01-02 在本机用提交 `2408a87` 和从零构建的工具链依次运行，全部通过。没有使用 `--allow-missing`，也没有修改成品。**这不算正式通过**，原因见上一节。正式结果是 [Actions 的运行](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511)，同一天也通过了 K2 到 K5。

| 步骤 | 结果 |
| --- | --- |
| K2 | 24,812,920 字节，SHA-256 `00c04ee5…`，62 个符号，无未定义符号。全部 2,241 个目标文件、内核和参考内核的子类型都是 `0xc0000002` |
| K3 | 51 个跳板一致 |
| K4 | [审核过的配对](prelink-check.md)补齐了所有缺口，93,192,192 字节，SHA-256 `133d1c52…` |
| K5（QEMU 10.0.13） | `tools/kernel_boot.py` 退出码 0，同一份源码的另一次构建启动三次也都是 0：XNU 进入 IOKit，`MdrPeripherals` 匹配并写出它的那一行，之后 45 秒没有 panic |

路上停过三次，只有第一次是 Linux 工具链的问题。**后两次与编译器无关，改法对两个平台都生效**：

| 停在哪里 | 原因 | 改法 |
| --- | --- | --- |
| DarwinBoot：`boot refused: Load Error` | 内核的 CPU 子类型是用户态的 | 上面的 LLVM 补丁 |
| `sdt_init`：`_unsafe_kernel_text_initialized` | 设备树缺少 [iBoot 写入的属性](virtual-board.md#iboot-写入的属性) | `board.toml` |
| `Interrupts held disabled timed out` | QEMU 比真实的 CPU 慢 | 虚拟板的[启动参数](virtual-board.md#计时上限) |

### 没有审核配对时的缺口

加入配对表之前，`tools/prelink.py` 在 Linux 上列出下面的缺口：

| 组件 | 引用数 |
| --- | ---: |
| `com.apple.driver.AppleARMPlatform` | 208 |
| `com.apple.iokit.IOHIDFamily` | 135 |
| `com.apple.driver.ApplePMGR` | 51 |
| `com.apple.driver.AppleMobileFileIntegrity` | 46 |
| `com.apple.iokit.CoreAnalyticsFamily` | 38 |
| `com.apple.iokit.IOCryptoAcceleratorFamily` | 27 |
| `com.apple.iokit.IOStorageFamily` | 25 |
| `com.apple.security.AppleImage4` | 25 |
| `com.apple.security.Image4` | 24 |
| `com.apple.iokit.IOReportFamily` | 15 |
| `com.apple.iokit.IOSlowAdaptiveClockingFamily` | 10 |
| `com.apple.kec.corecrypto` | 3 |
| `com.apple.kext.CoreTrust` | 1 |

匹配器在 21,793 个原厂函数里配对了 14,077 个。整个原厂集合里，组件引用的内核目标有 3,048 个，其中 2,376 个找到了对应；上面的 238 个地址只统计 `IOHIDFamily` 及其依赖。完整的地址清单由 `tools/prelink.py` 打印。

## 单独启动 K2 的内核

K2 的内核带 `LC_DYLD_CHAINED_FIXUPS`，XNU 只对 fileset 处理它。单独启动时，内核停在 `arm_init` 调用的 `static_if_init`：表里的指针还没有重定位。这是预期行为，启动要用 K4 的输出。

K4 没有通过时，可以用 `XNU_KERNEL_CHAINED_FIXUPS=0` 另外链接一个只用于诊断的内核。它使用旧式的 `__thread_starts`，不经过预链接就能启动，但不含任何原厂组件，也不算 K5。2027-01-02 在 QEMU 10.0.13 的虚拟板上（QEMU）：

| `CNTFRQ_EL0` 和 `timebase-frequency` | 停在哪里 |
| --- | --- |
| 1 GHz，`-cpu max` 的默认值 | `arm_init` → `cpu_init` → `do_cacheid` → `kprintf` → `kern_timeout_try_panic`。这时还没有串口日志 |
| 19.2 MHz（[虚拟板](virtual-board.md#时基)的值）或 24 MHz，`-cpu max,cntfrq=…` | 打印 `Darwin Kernel Version`，完成虚拟内存、调度器、IONVRAM 和安全策略的初始化，停在 `trust_cache_runtime_init`：`image4 interface not available` |

- **第一处在 1 GHz 时会挡住正式的 K5。** DEVELOPMENT 内核把关闭抢占的上限写死为 120,000 个计时器周期（`osfmk/arm/preemption_disable.c`）。24 MHz 时是 5 毫秒，1 GHz 时只有 120 微秒，QEMU 里一条 `kprintf` 就会超过。它与编译平台无关。虚拟板因此用 19.2 MHz。
- **第二处是预期的。** 这个接口由原厂的 `AppleImage4` 提供，它要经过 K4 才会进入内核。

## 已知限制

- K4 和 K5 在 Linux 上通过，不能代替 Actions 的结果。两边的编译器不同，配对和停机的位置也可能不同。
- 工具链只在 Debian 13 x86_64 上构建过。从零构建整套用 10 个任务花了 12 分钟，当时本机还在做别的事。装好后约 300 MB，编译期间另需约 4 GB。
- 上游 clang 没有 `-mno-implicit-sme`，UniXNU 的包装脚本会去掉它。
- 只在 QEMU 里启动过，没有在手机上运行。
