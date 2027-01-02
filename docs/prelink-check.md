# 离线回读预链接内核（K4）

K4 把 K2 的原生内核和 V57AP 的系统组件合成一个 `MH_FILESET`。[prelink_check.py](../tools/prelink_check.py) 回读这份镜像和发射器写的 JSON 记录，核对组件、地址、文件范围和剩余空间。格式以固定版本 UniXNU 的 `kits/XnuPrelink`（`emit_prelink.py`、`fileset_segmented.py`）和 `scripts/unixnu/kernel.py` 实际写出的内容为准。

**K4 已在 macOS 上通过。** 2027-01-02 的[正式运行](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511)（`2a3a5c0`，`macos-26-intel`）没有缺口，生成 93,814,784 字节的镜像，SHA-256 `14ee5661…`，加载跨度相同，比 `loader_span` 的上限少约 164 MiB。同一份镜像随后在 [QEMU](virtual-board.md) 中启动。在 Linux 上编译的内核[也通过了](linux-kernel.md#k2-到-k5-的结果)。

后来为[挂载系统卷](system-volume.md)加入了 `IOStorageFamily`、`apfs` 和 `AppleEffaceableStorage`，又为启动 `launchd` 加入了 `sandbox`、`AppleMatch` 和 `AppleFSCompressionTypeZlib`。只加前三项的镜像也在 macOS 上[正式通过](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53234324064/job/164854577132)，93,831,168 字节，SHA-256 `c2d31953…`。带后面三项的镜像[同样在 macOS 上通过](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53247145022/job/164895861580)，93,847,552 字节，SHA-256 `27185b3c…`。

之前的两次正式运行没有通过：第一次没有[配对表](#配对表)，因 15 个地址没有对应项而停止；[第二次](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53216022218/job/164795516132)因为表里有一项写错而停止，现已[改正](#改正的自动配对)。组件的选择依据见[核对结果](#v57ap-核对结果)。

## 本地运行

```sh
python3 tools/prelink_check.py /path/to/kernel/kernel.macho \
  --root com.apple.iokit.IOHIDFamily --root com.apple.iokit.IOStorageFamily --root com.apple.filesystems.apfs \
  --root com.apple.AppleFSCompression.AppleFSCompressionTypeZlib \
  --root com.apple.driver.AppleMobileFileIntegrity --root com.apple.security.sandbox \
  --root com.apple.iokit.IOSurface --root com.apple.iokit.IOMobileGraphicsFamily \
  --root '!com.apple.driver.ApplePMGR' --root '!com.apple.driver.AppleARMWatchdogTimer' \
  --root '!com.apple.iokit.IOAVFamily' --root '!com.apple.driver.AppleM2ScalerCSCDriver' \
  --pairs scripts/prelink_pairs.json \
  --max-span 503234560 "QEMU 虚拟板，512 MiB 窗口，没有其他随附文件" \
  --kernelcache-sha256 349c4692a6a85df0d396681f28d2d48dc04b95c6d60df0f94d84501e3d0c57e3 \
  --native-sha256 K2记录的摘要 > prelink.json
```

- 镜像旁边要有同名的 `.json` 记录，也可以用 `--record` 指定。预链接失败时 UniXNU 会保留上一次的 `kernel.macho` 和 `kernel.json`，另写 `kernel.failed.json`；不要把失败记录改名使用。
- `--root` 可重复，写法与 `[kernel.prelink]` 的 `roots` 相同，应传入完整列表。`!组件名` 表示该组件必须不在镜像里。
- `--pairs` 给出[配对表](#配对表)，用其中的 `left_out` 核对指向[被去掉组件的指针](#为什么可以去掉-applepmgr)。没有这种指针时可以省略。
- `--max-span` 给出本板允许内核占用的字节数和依据。上例是 QEMU 虚拟板的[上限](#加载跨度的上限)，不适用于手机。
- `--kernelcache-sha256` 和 `--native-sha256` 核对发射器用了哪两个输入。省略时只在报告里列出记录值，正式验收必须都给。
- 需要 Python 3.11 或更新版本、固定版本的 UniXNU 和 `kits/XnuPrelink`。工具不联网，不改动输入，不解压 IPSW。

| 退出码 | 含义 |
| --- | --- |
| `0` | 全部通过 |
| `1` | 拒绝。标准错误写明组件、段或记录字段，以及不符的两个值，标准输出为空 |
| `2` | 参数有误 |
| `3` | 结构一致，但没有给 `--max-span`，不下通过结论 |

## 报告

退出码为 `0` 或 `3` 时，标准输出是一份 JSON。地址是十六进制字符串，长度和文件偏移是字节数。报告不含记录里的本机路径。

| 字段 | 内容 |
| --- | --- |
| `result` | `passed` 或 `no-verdict` |
| `sha256`、`bytes` | 镜像的摘要和长度 |
| `inputs`、`matched_inputs` | 两个输入的摘要，以及其中与命令行核对过的项 |
| `virtual_base`、`span` | 最低地址和加载跨度，含零填充和段间空隙。对应[启动布局](boot-layout.md) `[kernel]` 的 `virtual_base` 和 `size` |
| `entry` | 入口的虚拟地址 |
| `space` | 每项上限的已用、上限、剩余和依据 |
| `segments` | 集合根段的 `va`、`size`、`fileoff`、`filesize` |
| `components` | 每个有代码的组件：标识符、头的位置和各段，字段同上 |
| `codeless_components` | 只有属性表、没有可执行文件的组件，例如 KPI |
| `left_out` | 指向被去掉组件的指针：原始文件中的位置和目标。都已审查过 |

## 通过条件

1. 记录是完整的 fileset 结果。`native-only` 暂存产物、`--allow-missing` 实验产物、`missing` 或 `stubbed` 非空、映射不完整的记录都被拒绝。
2. `candidate_bytes` 和 `candidate_sha256` 与镜像一致，`page_size` 为 16384。集合基址、原生内核的位置和各段的地址、长度与记录一致。发射器会把修正表接在内核的 `__LINKEDIT` 后面，所以只有这一段可以比记录长。
3. 加载命令完整，地址和文件范围不溢出、不超出镜像，节不超出所属的段。
4. 根段的地址和文件范围互不重叠。组件各段落在某个根段内，文件位置与该根段对应；组件之间不重叠。所有组件共用的 `__LINKEDIT` 不参加重叠比较，仍检查范围。
5. 根段和原生内核各段按 16 KiB 对齐。原生内核的 `__TEXT` 结尾允许按 4 KiB 取整，因为发射器会让它和后面的组件同处一个只读根段。**原厂组件按原样紧挨着放，多个组件可以共用一页，不要求 16 KiB 对齐。**
6. `com.apple.kernel` 和每个 `--root` 都在。`__PRELINK_INFO`、记录里的 `closure` 和 fileset 条目相互一致，没有重复；每个组件依赖的组件也都在。
7. 集合和内核的入口相同，位于可执行段中能从文件读到的部分。两个头各有一个 `LC_UNIXTHREAD`，长度 288，类型 6，计数 68。
8. 空间不超过下表的每项上限。
9. 留下的组件里，凡是指向被去掉组件的指针，位置和目标都与配对表的 `left_out` 逐项相同，多一个或少一个都拒绝。镜像里的值也要与记录一致。用 `!组件名` 去掉了组件、记录里却没有这份清单时拒绝。
10. `DarwinBoot` 会拒绝的内核，这里都拒绝，见[下文](#与-darwinboot-的核对)。

| `space` 中的名称 | 上限 | 依据 |
| --- | --- | --- |
| `file` | 256 MiB | `DarwinBoot.c` 的 `KERNEL_LIMIT` |
| `loader_span` | 254 MiB | `DarwinBoot.c` 的 `ParseKernelHeader`：`WINDOW_SIZE - SIZE_2MB` |
| `board_span` | `--max-span` | 由调用者提供，见下文 |

### 与 DarwinBoot 的核对

固件里的 `DarwinBoot.c` 用 `ParseKernelHeader` 和 `ParseKernel` 读取内核，不符合时只报 `Load Error` 或 `Unsupported`，不说原因。这两个函数共有 47 个拒绝条件，集合的头和内核的头都要经过前一个函数。本工具覆盖全部条件，并写明是哪一项、两边各是什么值。除了上面已经列出的，还有：

- 内核头的 CPU 子类型与集合的头完全相同，包括高 8 位的能力标志。
- 内核头的标志含 `0x80000000`（`MH_DYLIB_IN_CACHE`）。
- 内核每个段的权限不超出它所在的根段。
- 内核自己的段互不重叠，包括 `__LINKEDIT`。
- 集合和内核各自最多 64 个非空段，之后不能再有段命令，空段也不行。
- 集合和内核的最低地址离地址空间末尾至少 256 MiB。

有些规则比 `DarwinBoot` 更严，例如它允许 CPU 子类型是 `arm64`，也不检查对齐和重名。

[测试](../tests/test_prelink_check.py)不依赖我们对源码的理解。它从固定版本的 `DarwinBoot.c` [取出这两个函数](../tests/darwinboot_parser.py)，给每个条件编号后编译，再把同一份损坏的镜像交给两边：

- 每个反例都必须被两边拒绝。除了 5 个不可能触发的组合，每个条件都必须至少触发一次。
- 几项上限的最大值必须被两边接受。
- 随机破坏 1000 次，本工具放行的，`DarwinBoot` 也必须接受。
- **两个函数的条件、返回或常量的数量变化时，测试失败。** 这时要先重新比较源码和本工具，再改测试里的数字。

2027-01-02 在本机另外按字段随机改动 400,000 次，没有一份是本工具放行而 `DarwinBoot` 拒绝的。把新增和相关的判断逐一改坏 36 处，全部使测试失败。

### 加载跨度的上限

`board_span` 取决于窗口大小和随附文件。窗口按 `PlaceImage` 的顺序放置时，算式是：

```text
window_size − 32 MiB 尾部 − 16 KiB 启动参数 − ADT − 各随附文件（每项向上取整到 16 KiB）
```

| 使用处 | 上限 | 依据 |
| --- | --- | --- |
| QEMU 虚拟板 | 503,234,560 字节 | [虚拟板](virtual-board.md)的窗口定为 512 MiB，没有其他随附文件，给 ADT 留 64 KiB。现在的 ADT 约 11 KiB |
| 手机 | **未知** | [B3 的工具](phone-image.md)按布局文件里的窗口核对。真实窗口要等从手机读到内存段 |

M1 的 K4 产物只在虚拟板上使用，所以 [prelink.py](../tools/prelink.py) 写的是第一行的值。它大于 `loader_span` 的 254 MiB，所以在虚拟板上真正起限制作用的是后者。窗口取 512 MiB 是为了给 XNU 留出可用内存，是否够用要由 K5 确认。[测试](../tests/test_prelink.py)用虚拟板的窗口、ADT 长度和 `boot_layout.py` 的放置顺序重新计算它。

得到 K4 的 `virtual_base` 和 `span` 后，仍要用 [boot_layout.py](../tools/boot_layout.py) 核对整个窗口。

## 不能证明什么

- 记录和镜像来自同一次发射，不代表函数配对正确。工具不重算指令、指针修正链、HMAC 或 `native_original_branches`。
- 不能证明组件适合本板、接口兼容或内核能启动。记录里的 `runtime_qualified` 和 `loadable` 始终是 `false`。XNU 启动由 K5 验证。
- 只覆盖 `DarwinBoot` 对内核文件的检查。窗口、ADT 和随附文件由 [boot_layout.py](../tools/boot_layout.py) 和 K5 核对。
- 真实的 V57AP 组件满足第 3 至 7 条，但当时的原生内核是合成的。工具误拒正式镜像时应先查明原因，不要直接放宽。

[打包手机镜像](phone-image.md)时会核对内核的 SHA-256 等于这里的 `sha256`。改用 UniXNU 的打包步骤时，应确认启动载荷报告里的 `kernel_sha256` 等于它。启用 `panic_screen` 或 `entry_probe_reset_delay` 后，UniXNU 会改写载荷中的内核副本，`payload_kernel_sha256` 随之不同，本工具的结论不适用于改写后的副本。

## V57AP 核对结果

输入是本机的 `BuildManifest.plist` 和原始 `kernelcache.release.v57`，文件只读，解压结果用后已删除。

- 原始文件的 SHA-256 与[系统配置](../os-profiles/ios-27.0.1-24A446-v57ap/profile.toml)一致。解压后的 arm64 切片为 78,135,296 字节，SHA-256 `349c4692a6a85df0d396681f28d2d48dc04b95c6d60df0f94d84501e3d0c57e3`。
- 集合基址 `0xfffffe0007004000`，301 个 fileset 条目（含原厂内核），`__PRELINK_INFO` 有 319 项，其中 19 项没有代码。
- 9 个根段按 16 KiB 对齐且不重叠。1209 个已映射的组件段都在所属根段内，文件位置对应，互不重叠。319 项的加载地址与条目一致，没有缺失的依赖。
- 组件段几乎都不按 16 KiB 对齐，也不按 4 KiB 对齐。第 5 条不能改严。

再用**合成的原生内核**和真实组件在内存中运行固定版本的发射器，共 15 种组合，改变内核各段的大小，并分别使用最小集合和 31 项。11 种能放下，镜像都通过第 3 至 7 条，加载跨度为 78.2 至 108.6 MiB。其余 4 种的内核段过大，由发射器拒绝。没有发现工具误拒，工具无需修改。这些镜像没有配对函数，完整检查按预期拒绝，也没有写入磁盘。

## 组件选择

`roots` 写 `IOHIDFamily`、`IOStorageFamily`、`apfs`、`AppleFSCompressionTypeZlib`、`AppleMobileFileIntegrity`、`sandbox`、`IOSurface` 和 `IOMobileGraphicsFamily`，并用 `!` 去掉 `ApplePMGR`、`AppleARMWatchdogTimer`、`IOAVFamily` 和 `AppleM2ScalerCSCDriver`。发射器按 `OSBundleLibraries` 带入其余依赖，共 26 项：7 个 KPI（`bsd`、`dsep`、`iokit`、`libkern`、`mach`、`private`、`unsupported`）和 19 个有代码的组件。

| 组件（省略 `com.apple.`） | 为什么在内 |
| --- | --- |
| `iokit.IOHIDFamily` | 内核里的 51 个跳板指向它，`MdrDigitizer` 也在启动时按名称加载它 |
| `iokit.IOStorageFamily` | [块设备](storage.md#只读磁盘s2)的父类在里面，它的匹配条件把块设备变成 `IOMedia` |
| `filesystems.apfs` | 系统卷的文件系统。它的匹配条件接受没有分区表的整块 `IOMedia` |
| `driver.AppleEffaceableStorage` | `apfs` 的依赖，只提供类和符号 |
| `driver.AppleMobileFileIntegrity` | IOHIDFamily 的依赖。V57AP 内核缺少 AMFI 接口时会 panic。写进 `roots` 是为了保留匹配条件：执行程序时要用它的服务，服务没有启动时[内核读空指针](#加入沙盒之后) |
| `security.sandbox` | `launchd` 一开始就查询自己的沙盒容器，没有沙盒策略就退出。它还在模块入口[登记 AMFI 的策略](#early_security_init) |
| `kext.AppleMatch` | `sandbox` 的依赖，匹配路径用的正则表达式 |
| `AppleFSCompression.AppleFSCompressionTypeZlib` | 系统卷里的程序文件是压缩的，`/sbin/launchd` 用第 4 型。没有它时执行 `launchd` 返回 `ENOTSUP` |
| `kext.CoreTrust`、`security.AppleImage4`、`security.Image4` | AMFI 的依赖。它们在模块入口登记接口，不需要匹配条件 |
| `kec.corecrypto` | 上述组件的依赖。集合里有它时，`source-corecrypto14-bootstrap.patch` 只启动这一份，不启动源码版本 |
| `iokit.CoreAnalyticsFamily`、`iokit.IOCryptoAcceleratorFamily` | AMFI 的直接或间接依赖，只提供类和符号 |
| `iokit.IOMobileGraphicsFamily` | [虚拟板的显示屏](virtual-display.md)的父类在里面，`MdrFramebuffer` 也在启动时按名称加载它 |
| `iokit.IOSurface` | 每帧画面都放在它的对象里。写进 `roots` 是为了保留匹配条件：程序要打开它的服务 `IOSurfaceRoot` |
| `driver.AppleARMPlatform` | `IOMobileGraphicsFamily` 启动时调用它的一个函数。它自己的驱动没有匹配条件，不会启动 |
| `iokit.IOReportFamily`、`iokit.IOSlowAdaptiveClockingFamily` | `AppleARMPlatform` 的依赖，只提供类和符号 |
| 去掉：`driver.ApplePMGR` | [本板用不到](#为什么可以去掉-applepmgr) |
| 去掉：`driver.AppleARMWatchdogTimer` | 驱动 Apple 的看门狗硬件。[APFS 只有两处引用它](#apfs-指向看门狗的指针) |
| 去掉：`iokit.IOAVFamily`、`driver.AppleM2ScalerCSCDriver` | 外接显示器和 Apple 的缩放硬件，还会带入另外 7 个组件。[显示组件有 8 处引用它们](#显示组件指向外接显示器的指针) |

**依赖组件的匹配条件会被发射器删除**，只有 `roots` 中的组件保留。

官方 iPadOS 24A446 配置的 31 项都在 V57AP 中。整个闭包是 39 项，31 项有代码。其余 30 项这样处理：

| 候选项（省略 `com.apple.`） | 额外带入的依赖 | 处理 |
| --- | --- | --- |
| `kext.CoreTrust`、`security.AppleImage4`、`kec.corecrypto`、`iokit.CoreAnalyticsFamily`、`iokit.IOCryptoAcceleratorFamily` | 无 | 已作为依赖带入，不需要匹配条件 |
| `driver.AppleARMPlatform`、`iokit.IOReportFamily`、`iokit.IOSlowAdaptiveClockingFamily` | 无 | 已作为显示组件的依赖带入，没有匹配条件 |
| `driver.ApplePMGR` | `AppleARMPlatform` | 不选，驱动 Apple 硬件 |
| `driver.AppleARMWatchdogTimer`、`driver.AppleIISController`、`driver.IODARTFamily`、`driver.AppleM2ScalerCSCDriver` | 前三项无；最后一项需要 `IODARTFamily`、`IOSurface` | 不选，Apple 硬件的驱动 |
| `iokit.IOHIDEventDriver` | 无，本身没有代码，只有匹配条件 | 不选。触控事件上报时再加 |
| `driver.AppleMobileFileIntegrity`、`security.sandbox`、`kext.AppleMatch`、`AppleFSCompression.AppleFSCompressionTypeZlib` | `sandbox` 需要 `AppleMatch` | 已选，用于[启动 `launchd`](system-volume.md#认证系统卷s4) |
| `iokit.IOStorageFamily`、`filesystems.apfs`、`driver.AppleEffaceableStorage` | `apfs` 需要 `AppleARMWatchdogTimer`、`AppleEffaceableStorage` | 已选，用于[挂载系统卷](system-volume.md) |
| `iokit.IOSurface`、`iokit.IOMobileGraphicsFamily` | `IOMobileGraphicsFamily` 需要 `IOAVFamily` 和它的全部依赖，再加 `IOSurface`、`AppleARMPlatform` 和 `AppleM2ScalerCSCDriver` | 已选，用于[虚拟板的显示屏](virtual-display.md)，去掉了 `IOAVFamily` 和 `AppleM2ScalerCSCDriver` |
| `iokit.IOGPUFamily`、`iokit.IOAVFamily`、`iokit.IOAudio2Family`、`iokit.IOCECFamily`、`iokit.IOHDCPFamily`、`driver.AppleAudioClockLibs`、`kec.Libm` | `IOGPUFamily` 需要 `IOSurface`；`IOAVFamily` 需要本行的音频、CEC、HDCP 和 `Libm` 各项以及 `AppleIISController` | 不选，音频和 GPU 各自的任务再加 |

这组组件是否足够让 XNU 进入 IOKit 并匹配 `madrid-peripherals`，要由 K5 运行确认。

### `early_security_init`

**不再设置。** 选入 `sandbox` 之前，它的取值是 `com.apple.driver.AppleMobileFileIntegrity=0xfffffe00092329cc`。以下都来自 V57AP 自己的二进制，没有用 iPad 地址推算：

- 该地址在 AMFI 的函数起点表中，函数长 32 字节，只调用 `0xfffffe0009232214`，然后返回 0。
- 被调用的函数引用了自己的名字 `kern_return_t _initializeAppleMobileFileIntegrity()`。它用原子交换保证只执行一次，向内核登记 AMFI 接口，再注册名为 `Apple Mobile File Integrity` 的 MAC 策略，失败时 panic。
- 唯一引用 `0xfffffe00092329cc` 的是 `sandbox` 的导入槽。`sandbox` 的 `kmod_start` 先调用它并检查返回值为 0，再用同一个内核函数注册自己的策略。
- AMFI 自己的模块入口不做这次注册。没有 `sandbox` 时必须设置该值，有了之后由 `sandbox` 自己调用。去掉设置后，日志里仍有 `Security policy loaded: Apple Mobile File Integrity (AMFI)` 和沙盒的同一行（QEMU）。

## `[kernel.prelink]` 的取值

[board.toml](../board.toml) 已写入有依据的键。K2 的 `--skip-prelink` 仍只读 `kernel`，该值没有改动，[测试](../tests/test_prelink_check.py)核对了两种模式。

| 字段 | 依据 |
| --- | --- |
| `tool` | `kernel.py` 的 `prelink()` 直接运行该文件。这里先套用[配对表](#配对表)，再运行官方 iPadOS 24A446 配置使用的 `emit_prelink.py` |
| `kernel` | 保持 `….unstripped`。`madrid_defconfig` 使用 `XNU_CRYPTO_BOOTSTRAP="source"`，构建脚本只对这个文件写入 corecrypto 校验值，并预先改好 `static_if` 指令。官方配置的 `….noctf` 对应 `"prelinked"`，不能照用 |
| `kernelcache_sha256` | 见上文。它是解压后的切片，不同于系统配置里原始文件的摘要。[K3](hid-target.md) 解压时也会核对它，用真实文件运行后 51 项仍全部确认 |
| `roots` | 见上一节。`early_security_init` 不设置，原因也在那里 |
| `extra_args` | `build-fileset-release-reference.py` 固定写到这个路径。它要的四个归档与 `[kernel] archives` 和 `ArmDTPlatform` 的输出路径一致。该文件要在预链接前生成 |

不设置 `slide`（fileset 不使用）、`regression_policy`（只用于 `--allow-missing`）和 `kernelcache`（本机路径）。`--page-size 16384` 由 UniXNU 自动补上。

## 配对表

固定版本的配对器按机器码形状、字符串和虚表找对应项，结果随编译器变化：Actions 的 Apple clang 缺 15 个地址，[Linux](linux-kernel.md) 的上游 clang 缺 238 个。[prelink_pairs.json](../scripts/prelink_pairs.json) 是人工核对过的配对，按原始地址和符号名写，两边通用。

[prelink_pairs.py](../scripts/prelink_pairs.py) 的参数与 `emit_prelink.py` 相同：

1. 先原样运行配对器，结果照常存为 `kernel.map.json`。输入和配对器都没变时沿用上次的结果。
2. 每次都重新核对配对表，补上缺的配对，并改正表里写明配错的项。
3. 把结果用现成的 `--fileset-map` 交给没有改动的 `emit_prelink.py`。仍有缺口时照样失败。
4. 在记录里加上 `reviewed_pairs_sha256`（表的摘要）、`reviewed_pairs_corrected`（改正了哪些自动配对）和 `left_out`（指向被去掉组件的指针）。

不能把表写成 `kits/XnuPrelink/fixtures` 的格式交给配对器：它以审查过的配对为起点向外推，多了这些起点后，原来正确的自动配对会丢失或变错。

**下列情况在生成镜像前就拒绝，并一次列出全部问题：**

- `kernelcache` 的摘要与表不同。换系统版本后整张表失效，要重新核对。
- 同一个原始地址出现两次，包括同时列在 `unconfirmed` 里。
- 地址在 UniXNU 自带的配对表里出现过，不论是函数、数据还是单个指针的位置。自带的某一项有错时应先报告，不在这里覆盖。
- 原始地址不是函数起点，或函数的字节与 `original_sha256` 不同。
- 符号在原生内核里不存在，或有多个同名定义。
- 类型不符：函数必须对应可执行段里的函数起点，数据必须对应同名段里的数据。
- 两个原始地址指向同一个原生地址。
- **自动配对给出了别的结果，而表里没有写明。** 确实要改正时，在那一项的 `automatic` 里写出配错的符号，实际结果与它不符也拒绝。自动配对与表相同或没有结果，都算通过，所以同一张表可以用于两种编译器。
- 自动配对把表中已有归属的原生地址给了表外的地址。只返回常量的空函数（`pure-leaf`）按行为配对，允许共用。

表的格式与自带的表相同（`inputs`、`functions`、`data`、`native_symbol`、`original_size`、`original_sha256`、`evidence`），方便以后提交给 UniXNU。`automatic`、`left_out` 和 `unconfirmed` 是这里加的。**上游以后如果提供传入配对表的正式参数，就改用参数并删除这个脚本。**

表里有 291 项，其中 286 个符号来自公开源码和 UniXNU 的补丁，5 个来自本仓库的补丁（[四个 TXM 接口](#四个-txm-接口)和[一个驱动扩展接口](#加入显示组件之后)）。它们在本机 Linux 和 Apple clang 编出的内核里都存在。除了 `OSMetaClassMeta` 的析构函数，都是外部符号。缺少哪一个，脚本会停下并列出名字。`_csblob_get_cdhash_with_length` 和 `_image4_v2_interface_register` 来自 `darwin26-kpi.patch`，没有它时脚本会拒绝。

### 证据

表中每一项都写明证据。代码比对用的是同一份公开源码编出的 RELEASE 参考内核，原生内核只用来确认符号存在。

| 开头 | 含义 |
| --- | --- |
| `Read` | 逐条读过原厂函数或数据，写出它做什么，以及怎样与相似的函数区分 |
| `Body` | 去掉 `bti`、`nop` 和指针校验序列后，与参考内核逐条相同的指令数。同一段代码有几个函数时会写明 |
| `Calls`、`Data`、`Strings` | 两边都引用的函数、变量和字符串 |
| `Signatures` | 调用虚函数时使用的签名区分值相同。区分值由函数的完整类型名算出 |
| `Vtable` | 它在类的虚表的哪个槽位，区分值是多少。早先的项看组件自己的子类，槽位与公开的类声明一致。写着 `registers itself as` 的项看内核自己的类：每个类启动时用名字向 `OSMetaClass` 登记，按名字找到两个内核的同一张虚表，全部槽位的区分值相同时，同一槽位就是同一个函数 |
| `Place` | 在内核中位于哪两个已知函数之间 |
| `Imports` | 每个组件的导入表按符号名排序，前后的已知名字限定了它的名字范围。这一条不依赖代码比对 |

`kernelcache` 没有符号，这些证据都来自本机的原始文件和 XNU 公开源码。UniXNU 为其他机型审查的地址属于别的系统文件，没有当作证据。

### 改正的自动配对

表里有 13 项不是缺口，而是自动配对给错了。发射器不会报告这种错误：

| 原始地址 | 自动配对（Linux） | 正确的符号 | 不改的后果 |
| --- | --- | --- | --- |
| `0xfffffe0007df0ac8` | `_cons_ops_index` | `_PAGE_SHIFT_CONST` | IOHIDFamily 等组件算错页大小 |
| `0xfffffe0007ef6d00` | `IORootParent` 的虚表 | `IOService` 的虚表 | 组件经这张虚表调用父类方法。`super::start` 会走到 `IORootParent::start`，把驱动直接挂到电源树的根上 |
| `0xfffffe000b2f08f8` | `IORootParent::start` | `IOService::start` | 同上，用于直接调用它的组件 |
| `0xfffffe000b2e03a8` | `IORootParent::copyProperty` | `IORegistryEntry::copyProperty` | 多跳转一次，结果相同 |
| `0xfffffe0007ef7978`、`0xfffffe000b3cf508`、`0xfffffe000b3cf5d0` | 上面三项的另一半 | `IORootParent` 的虚表、`start`、`copyProperty` | 组件没有用到，写出来是为了不悄悄丢弃自动结果 |
| `0xfffffe000b26529c` | `OSMetaClass` 的析构函数 | `OSMetaClassMeta` 的析构函数 | 没有，两者的代码相同。它占用了 `0xfffffe000b2660a0` 的对应项 |
| `0xfffffe000b0f863c` | `_proc_use_alternative_symlink_ea` | `_proc_allow_low_space_writes` | 两者读的是同一个字段的不同位。APFS 会按另一个标志决定空间不足时能否写入 |
| `0xfffffe000adf7b50` | `_fifo_lookup` | `_fifo_inactive` | APFS 的命名管道不再使用时，会执行查找操作的代码 |
| `0xfffffe000b0f865c` | `_csops` | `_proc_is_rsr` | 沙盒查询一个进程的标志时，会执行整个 `csops` 系统调用 |
| `0xfffffe000b0f864c` | `_proc_is_rsr` | `_proc_use_alternative_symlink_ea` | 它占用了上一项的对应项。没有组件用到它 |
| `0xfffffe000b0dbf28` | `_sysctl_libmalloc_experiments` | `_vnode_is_rsr` | 沙盒查询一个文件时，会执行一个 sysctl 的处理函数 |

两张虚表的长度和签名区分值完全相同，配对器分不开。`0xfffffe0007ef7978` 的证据最直接：它与 `IOService` 的虚表只差 5 个槽位，正是原生内核里 `IORootParent` 重写的 5 个，而且它的 `getMetaClass()` 返回以 `IORootParent` 为名登记的类。

这是 Linux 内核上的结果。Apple clang 的自动配对在 [Actions](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53216022218/job/164795516132) 上与当时的表只有一处不同，就是最后一行：**是表写错了**，把它当成了 `OSMetaClass` 析构函数的第二份副本。原生内核里 `OSMetaClassMeta` 的析构函数有完整的函数体，后面紧跟一个只跳转到它的函数，与原始文件完全一致。表已改正。改正后的[正式运行](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511)里，前 7 项中只有 `_PAGE_SHIFT_CONST` 一项在 Apple clang 上也配错。

### 四个 TXM 接口

Image4 调用 4 个把参数交给 TXM 监视器的函数。它们没有公开实现，本板的内核也没有监视器。[image4-without-monitor.patch](../patches/xnu/image4-without-monitor.patch) 定义了代替它们的函数，配对表把 4 个地址指向这些函数。**函数名是本仓库取的，不是 Apple 的名字，做法也不是原厂行为：**

- **52 和 53 记一条日志并返回 `ENOTSUP`。** 它们只是把 nonce 的变化通知监视器，调用者不看返回值。XNU 的 `xnu_image4_set_bnch_shadow()` 和 `xnu_image4_set_release_type()` 在没有监视器时也这样做。
- **54 和 55 直接 panic，并写明是哪一个。** 调用者先查监视器，没有就不调用，所以走到这里说明前提错了。XNU 的 `xnu_image4_monitor_trap()` 也这样做。

| 原始地址 | TXM 选择子 | 调用点 | 之前判断什么 |
| --- | ---: | --- | --- |
| `0xfffffe000b1329e8` | 52 | `0xfffffe000a867084`，在 `Image4::start` 里，对每个 nonce 一次 | `AppleImage4` 是否读到了这个 nonce。读不到时还会改用 `ApBootNonce`。**不判断监视器** |
| `0xfffffe000b132a60` | 53 | `0xfffffe000a86755c`，在用户客户端的一个方法里 | `AppleImage4` 是否成功更换了 nonce。**不判断监视器** |
| `0xfffffe000b132acc` | 54 | `0xfffffe000a8677c0`，在 `Image4UserClient::objectLoad` 里 | `code_signing_configuration()` 给出的监视器类型，0 就跳过 |
| `0xfffffe000b132aec` | 55 | `0xfffffe000a8677f0`，同上 | 同上 |

- **52 和 53 不能写成 panic。** 没有监视器时它们也可能执行：公开源码的 `xnu_image4_copy_nonce()` 说明，这时 nonce 仍由 AppleImage4 管理，可以正常读到。
- **现在的组件选择下，四处都不会执行。** Image4 不在 `roots` 里，发射器删除了它的匹配条件。创建这个类的代码只有它自己的登记入口，没有别处直接调用。沙盒的规则和 APFS 里有它的名字，但都不创建它：沙盒用来限制谁能打开，APFS 在挂载带封印的快照时才等待这个服务。所以 `Image4::start` 不会运行，用户客户端也打不开。启动 `launchd` 的日志里没有出现 52 和 53 的那两行（QEMU）。以后如果恢复匹配，52 在启动时就会执行。

### 本机结果

配对表由三处配置启用：

1. `board.toml` 的 `tool` 是 `scripts/prelink_pairs.py`。UniXNU 会把本仓库的 `scripts/` 复制进构建树。
2. 系统配置的补丁系列选用 UniXNU 自带的 `patches/xnu-12377/darwin26-kpi.patch`，同一版本的 iPadOS 配置也用它。它补上 Darwin 26 新增的内核接口，这些组件用到其中 8 个。它还更新了 AMFI 接口结构 `amfi_t`，并给 MAC 策略回调 `vnode_check_lookup_preflight` 加了一个参数。V57AP 的 AMFI 登记的是多一个函数的新结构，没有这个补丁，配对齐全也会调错函数。
3. `roots` 有 `!com.apple.driver.ApplePMGR`。

2027-01-02 在加入 APFS 之前，用这组配置和 Linux 工具链运行 K4。当时的 143 项配对全部套用，没有表里未写明的冲突，也没有缺口：

| 步骤 | 地址 | 引用 |
| --- | ---: | ---: |
| 只用自动配对 | 238 | 608 |
| 排除 `ApplePMGR` | 141 | 299 |
| 加上配对表 | 12 | 12 |
| 加上 `darwin26-kpi.patch` | 4 | 4 |
| 加上 `image4-without-monitor.patch` | **0** | **0** |

写出的镜像有 93,192,192 字节，含内核和 8 个有代码的组件，加载跨度也是 93,192,192 字节，比 `loader_span` 的上限少约 165 MiB。

**DarwinBoot 拒绝了第一份镜像。** Linux 链接的原生内核，头里的 CPU 子类型是 `0x80000002`，集合的头沿用原厂的 `0xc0000002`。当时的 `prelink_check.py` 放行了它，现在拒绝：

```text
K4: com.apple.kernel: CPU subtype 0x80000002, but 0xc0000002 in the collection
```

在内存中的副本里把子类型改成相同后，DarwinBoot 的两个函数和本工具都接受，没有别的不符。**这不是修复办法。** 子类型要由工具链在编译时写对，现在由 [LLVM 补丁](linux-kernel.md#安装工具链)完成。2027-01-02 重新生成的镜像大小相同，本工具和 DarwinBoot 都接受，XNU 从它启动并匹配到 `MdrPeripherals`（QEMU）。

Actions 的 15 个地址中，8 个靠补丁（其中 2 个同时在配对表里），2 个靠配对表，1 个随 `AppleARMPlatform` 一起去掉，最后 4 个由本仓库的补丁提供。[正式运行](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511)证实没有剩下缺口。

Linux 多出的 223 个不需要另想办法：96 个随 `ApplePMGR` 去掉，127 个已由同一张表解决。

UniXNU 的 `darwin26-launch-constraint-kpi.patch` 现在不需要。它没有改变策略回调的参数，只加长了 `launch_constraint_data`，并增加 3 个读取函数。V57AP 的 AMFI 只导入 `_launch_constraint_data_get_launch_type`，读的是结构的第 0 字节，没有用到新增的函数。执行 `launchd` 和它启动的 20 多个程序时，没有这个补丁也没有出错。

### 加入 APFS 之后

2027-01-02 加入 `IOStorageFamily` 和 `apfs` 后，自动配对多出 50 个地址没有对应项，共 53 处引用：APFS 41 处，IOStorageFamily 12 处。逐个核对后加进了配对表，另外改正了两项配错的。两个组件导入的函数还按导入表的次序检查过：符号名必须递增，不符的除了同一地址的别名，只有上表的 `_proc_use_alternative_symlink_ea`。

结果没有缺口，镜像的文件大小和加载跨度仍是 93,192,192 字节，因为新组件都在原厂集合原有的范围里。QEMU 从它[挂载了系统卷](system-volume.md)。

### 加入沙盒之后

2027-01-02 为启动 `launchd` 又加入 `sandbox`、`AppleMatch` 和 `AppleFSCompressionTypeZlib`，AMFI 改为写进 `roots`。每一项都是先在 QEMU 里停下，再找到原因：

| 停在哪里 | 原因 | 改法 |
| --- | --- | --- |
| `Process 1 exec of /sbin/launchd failed, errno 45` | 程序文件是压缩的，没有解压组件 | 选入 `AppleFSCompressionTypeZlib` |
| AMFI 里的 `Kernel data abort`，读空指针 | AMFI 的服务没有启动，因为依赖组件的匹配条件被删除 | 把 AMFI 写进 `roots` |
| `initproc failed to start … sandbox_get_container_expected() failed: -1` | 没有沙盒策略 | 选入 `sandbox` |

新组件多出 4 个没有对应项的地址，都由沙盒引用。核对沙盒的导入表时，又发现两项自动配对不符合符号名的次序，连同被占用的一项一起改正。加入后配对表多了 7 项，镜像的文件大小和加载跨度仍是 93,192,192 字节。

### 加入显示组件之后

2027-01-02 为[虚拟显示](virtual-display.md)加入 `IOMobileGraphicsFamily`，连同它依赖的 `IOSurface`、`AppleARMPlatform`、`IOReportFamily` 和 `IOSlowAdaptiveClockingFamily`。自动配对多出 89 个地址没有对应项，共 94 处引用，其中 79 处来自 `AppleARMPlatform`。逐个核对后都加进了配对表：

| 怎样确定 | 地址 |
| --- | ---: |
| 内核类的虚表，两边按登记的名字对应，全部槽位的区分值相同 | 46 |
| 读过原厂函数，再与参考内核对照 | 35 |
| 数据：4 张虚表和 3 个类对象，按登记的名字确认 | 7 |
| 没有公开实现的函数 | 1 |

最后一个是 `0xfffffe000b2c66cc`。它给提供服务的驱动扩展（DriverKit）发一条消息，请它执行一个平台函数。消息编号 `0xbf66f4287c60ef85` 在原厂 `IOService` 的分发函数里也有，公开源码没有。[platform-function-without-dext.patch](../patches/xnu/platform-function-without-dext.patch) 定义了代替它的函数，记一条日志并返回 `kIOReturnUnsupported`。**函数名是本仓库取的，做法也不是原厂行为。** 只有 `AppleARMPlatform` 的两处调用它，`0xfffffe000865cf74` 和 `0xfffffe000865d99c`，之前都先查服务有没有属性 `AppleARMFunctionDextTarget`。这个属性只由驱动扩展写入，镜像里没有驱动扩展，所以现在走不到这里。

### APFS 指向看门狗的指针

`apfs` 依赖 `AppleARMWatchdogTimer`。去掉后者，留下两个指针：

| 指针的位置 | 目标 | 何时使用 |
| --- | --- | --- |
| `0xfffffe00084377d0` | `0xfffffe00086b3760`，函数 | `0xfffffe000a95d3a4` 里的两处 |
| `0xfffffe0008438888` | `0xfffffe0007f7b478`，数据 | `0xfffffe000a97f8ec`：等待名为 `IOWatchdog` 的服务之后，类型转换之前。只有上面的函数调用它 |

`0xfffffe000a95d3a4` 为数据卷更换所有文件的密钥，在开始和结束时通知看门狗。**`kern.hv_vmm_present` 不为 0 时，两处都跳过通知**，日志写 `Watchdog monitoring is disabled in VM`。虚拟板有 `vmm-present`，所以不会用到这两个指针。

**真机会用到。** 手机不是虚拟机，数据卷需要更换密钥时会等待看门狗服务，再读到没有映射的内容。这要在 [S6](roadmap.md#m3-存储与系统启动) 使用数据卷之前解决。

### 显示组件指向外接显示器的指针

`IOMobileGraphicsFamily` 依赖 `IOAVFamily` 和 `AppleM2ScalerCSCDriver`。前者处理外接显示器，连同音频、CEC 和 HDCP 的组件；后者驱动 Apple 的缩放硬件，连同它的 IOMMU。去掉这两项，留下 8 个指针：

| 谁使用 | 指针 | 什么时候会执行 |
| --- | --- | --- |
| `IOAVHandler` 和 `IOAVHandlerInternalDisplay` 两个类的方法 | 6 个 | 先要有这样的对象。没有匹配条件写这两个类，也没有代码调用创建它们的 3 个函数 |
| 一个把两个矩阵相乘的函数，两个取 `IOAVFamily` 对象的函数 | 3 个，其中 1 个上一行也用 | 只给别的组件调用。镜像里没有组件调用它们 |

逐个地址和依据在[配对表](../scripts/prelink_pairs.json)的 `left_out` 里。以后加入新的组件时，要重新查它是否调用这些函数。

### 为什么可以去掉 `ApplePMGR`

IOHIDFamily 依赖 AMFI，AMFI 依赖 `ApplePMGR`。留下的组件里只有 3 个指针指向它，都在 AMFI，都只由 `0xfffffe000922bfd0` 一个函数使用。代码里没有直接跳转或取址指向它：

| 指针的位置 | 目标 | 何时使用 |
| --- | --- | --- |
| `0xfffffe000812db78` | `0xfffffe0008142cc8`，数据 | `0xfffffe000922c174`：等待 `ApplePMGRNub` 结束后，类型转换之前。**没有等到服务也会读** |
| `0xfffffe000812d450` | `0xfffffe00092dab04`，函数 | 类型转换成功之后 |
| `0xfffffe000812d458` | `0xfffffe00092d8554`，函数 | 类型转换成功之后 |

这个函数有三条路：

- **设备树有 `/defaults` 的 `vmm-present`**：整段跳过，3 个指针都不使用。虚拟板走这条路，所以去掉 `ApplePMGR` 没有影响。
- **设备树有 `/arm-io/soc-misc` 节点**：改为等待 `AppleSoCMisc` 服务，再调用它的 `getBPR` 和 `setBPR`，也不使用这 3 个指针。等不到或调用失败时 panic。
- **两者都没有**：等待 `ApplePMGRNub` 约 30 秒。`ApplePMGR` 在时，类型转换失败并 panic。去掉后，那次读取得到的是别的内容，或者因地址没有映射而出错。两种情况都会停，但**报错可能不同**，不能说行为完全一样。

**真机还需要另外的办法。** 手机的设备树现在没有前两项，会走第三条路。可以考虑的是提供 `soc-misc` 节点和自己的 `AppleSoCMisc` 服务，但它要锁定什么寄存器还没有查清。

发射器原样保留这种指针，也不报告，还可能把原生内核放进腾出的空间，所以只看镜像分不出它们。`prelink_pairs.py` 按原始文件判断归属并写进记录，`prelink_check.py` 要求它们与配对表的 `left_out` 逐项相同。以后再去掉别的组件，要先把新出现的指针逐个核对后加进去。

## 会让 K4 失败的问题

1. **`_unixnu_kernel_stack_shift`：已补上，并在 Actions 编译过。** 固定版本的配对表把 AMFI 的槽位 `0xfffffe000812db68` 绑到该符号，缺少时发射器报 `Reviewed site names a missing native symbol`。[补丁](../patches/xnu/kernel-stack-shift.patch)在 `stack_init()` 里按实际的栈对齐计算它，见[下文](#内核栈的位移)。
2. **函数配对不完整。** 实际缺口和处理办法见[配对表](#配对表)。下面是运行之前的估计，保留作对照。最小集合引用 1065 个内核目标，固定配对表已审查其中 109 个，其余依靠自动匹配。31 项方案是 1878 个和 223 个。官方 iPad 配置允许的缺口中，有 1 个缺失和 20 处替代落在最小集合的组件里。UniXNU 的公开记录 `fuxi-hanzi123-bilp` 在 V57AP 上使用另一组组件和另一份内核，加参考内核后仍有 95 个目标未解决。
3. **原生内核的段要放得下：已确认。** Actions 的两组数值是 1,294,336 和 10,731,520 字节。集合留给 `__DATA_CONST` 加 `__LASTDATA_CONST` 的空间是 1,627,752 字节，留给 `__TEXT_EXEC` 加 `__KLD` 的是 12,222,464 字节。两种组件集合的数值相同。`prelink.py` 会先打印原生内核各段的大小，放不下时由发射器拒绝。

**不要用 `--allow-missing` 绕过第 2 项。** 有缺口时应补配对，再重新运行。

### 内核栈的位移

AMFI 用 `sp & ((1 << shift) - 1)` 计算内核栈还剩多少空间，不足 128 字节时放弃。原厂内核的栈与页一样大，它直接借用了 `PAGE_SHIFT_CONST`。

- **本板是 14。** 页是 16 KiB，固定版本 XNU 的 `KERNEL_STACK_SIZE` 也是 16 KiB。`stack.c` 按栈大小对齐分配，再跳过两个 16 KiB 保护页，栈底仍按 16 KiB 对齐。
- **其他机型是 15，不能照用。** 它们的页是 4 KiB，栈从 32 KiB 对齐的分配里偏 8 KiB 处开始，只能取整个分配的对齐，并额外调整。在本板用 15 会算错剩余空间。

补丁不写死数值，而是取分配时使用的对齐。启动参数 `kernel_stack_pages` 改变栈大小时它跟着变。如果以后的页或栈大小让保护页破坏对齐，编译会停在 `_Static_assert`。

[测试](../tests/test_kernel_stack.py)从固定提交取出 `stack.c`、`vm_param.h` 和 `BCM2837.h`，按顺序应用相关补丁，再编译其中的 `stack_init()` 和 `stack_alloc_internal()` 并在本机运行，逐个位置核对 AMFI 的算式。需要用 `MDR_XNU` 指定 XNU 源码，否则跳过。

## 正式运行

[iokit.yml](../.github/workflows/iokit.yml) 在 K2 链接和 [K3](hid-target.md) 核对之后运行下面的命令：

```sh
python3 tools/prelink.py "$RUNNER_TEMP/k4"
```

它依次做五件事，任何一步不符就失败：

1. 把 K2 的 `kernel.macho` 和 `kernel.json` 另存到参数给出的目录，因为预链接会覆盖它们，并确认构建树里还是同一个内核。
2. 确认 `_unixnu_kernel_stack_shift` 只有一个定义，打印各段大小。
3. 运行 UniXNU 的 `build-fileset-release-reference.py --lto` 生成 RELEASE 参考内核。它只用来配对，不会启动。版本和页大小取自系统配置和 `madrid_defconfig`。
4. 运行 `unixnu build prelink`，不重新编译内核，成功后列出[改正了哪些自动配对](#改正的自动配对)。UniXNU 按系统配置里的地址只取 `KernelCache`，解压后核对摘要。
5. 用 `prelink_check.py` 的同一套检查回读，组件和两个输入的摘要取自 `board.toml` 与第 1 步，上限用虚拟板的值。通过后把报告写到 `$RUNNER_TEMP/k4/report.json`，没有通过就没有这个文件。

成功后 K4 的产物是 `build/unixnu/madrid/ios-27.0.1-24A446-v57ap/madrid/kernel/kernel.macho` 和同名 `.json`，原生内核和报告在 `$RUNNER_TEMP/k4`。K5 只读取报告里的 `result`、`sha256`、`bytes`、`span`、`virtual_base` 和 `components` 的 `id`，这些字段的名称和含义不能随意改。K5 的启动步骤接在这一步之后、清理之前。

- 内核、`kernelcache`、`kernel.map.json` 和参考内核都留在运行机上，不上传，也不放进缓存。最后一步不论成败都删除它们。
- 参考内核要完整编译一次 XNU，并至少链接两次，在 `macos-26-intel` 上连同配对约 18 分钟。

### 配对缺口

配对不完整时第 4 步失败，日志列出缺口。下面是格式，数值是编的：

```text
K4: 2 addresses without a counterpart, 4 references
      3  com.apple.driver.AppleMobileFileIntegrity
      1  com.apple.security.AppleImage4
  0xfffffe000a000010  com.apple.driver.AppleMobileFileIntegrity 2, com.apple.security.AppleImage4 1
  0xfffffe000a000420  com.apple.driver.AppleMobileFileIntegrity 1
```

先是每个组件的引用次数，再按地址列出谁引用了它。地址已换算回原始 `kernelcache`，与配对表的 `original` 是同一种地址，可以直接查找，核对后补进[配对表](#配对表)。UniXNU 自己的 `kernel.failed.json` 记录的是移动后的地址，要减去其中的 `collection_slide`。低 12 位全为 0 的地址可能是一个页，而不是函数：发射器找不到完整的取址指令时只记录页地址。

## K5 需要准备的设备树属性

AMFI 和它依赖的 AppleImage4 进入镜像后会读取设备树：

- `/chosen` 的 `amfi-only-platform-code`，4 字节。缺少或长度不对时 AMFI 直接 panic：`AMFI: no amfi-only-platform-code device tree node!`。[系统配置](../os-profiles/ios-27.0.1-24A446-v57ap/profile.toml)取 1，与 UniXNU 的 iPadOS 24A446 配置相同。UniXNU 的公开记录 `fuxi-hanzi123-bilp` 在 V57AP 上用 1 越过了这处 panic，并称原厂设备树里存的是 0。根节点的 `model` 也必须有，系统配置已提供。
- `/chosen` 的 `crypto-hash-method`，字符串。V57AP 的 AppleImage4（`0xfffffe0008fcae10`）只接受 `sha1` 和 `sha2-384`，没有该属性或是其他值时 panic：`non-sensical crypto hash method`。系统配置取 `sha2-384`。同一份 UniXNU 公开记录称 V57AP 原厂设备树就是这个值，iPadOS 配置也相同。本机没有原厂设备树文件，没有自行核对。
- `/defaults` 的 `vmm-present`。AMFI 会等待 `ApplePMGRNub`，约 30 秒后以 `AMFI: No PMGR?` panic；声明为虚拟机时跳过。**它只由 K5 加在虚拟板上，不写进系统配置。** 真机如何处理要另行决定，因为用户态也会看到这个值。

[测试](../tests/test_prelink.py)从手机和虚拟板生成的 Apple 设备树读回前两项，并确认手机的设备树没有第三项。

## 合成测试

```sh
python3 tools/check.py prelink_check
```

[样本](../tests/prelink_fixture.py)用代码自造一个原生内核和一个组件集合，再运行固定版本的 `emit_prelink.py` 生成镜像和记录，因此格式由发射器决定。`native-only` 记录同样由 UniXNU 的 `stage_native()` 写出。[测试](../tests/test_prelink_check.py)逐项破坏镜像或记录，并重新计算长度和摘要，让每个反例只剩一处错误；另外随机破坏头部 1000 次，确认结果只有通过或明确拒绝，而且通过的都能被 [DarwinBoot 的函数](#与-darwinboot-的核对)接受。

2027-01-02 在 Linux、Python 3.13.5 上，52 项测试通过。其中两项核对 `board.toml` 在两种模式下交给 UniXNU 的参数，不检查镜像。把工具里的判断、复合条件的每个分项和边界比较逐一改坏，共 118 处（不含第 9 和第 10 条，结果另列），115 处使测试失败。其余 3 处不改变结果：两处是对齐检查之后不可能出现的地址边界，一处是已由长度相等覆盖的比较。

[prelink.py](../tools/prelink.py) 的步骤由 [test_prelink.py](../tests/test_prelink.py) 用同一个样本测试，包括由固定版本发射器写出的不完整配对记录。参考内核的编译和 UniXNU 的命令在测试中被替换，没有真正运行。

[配对表的测试](../tests/test_prelink_pairs.py)用同一个样本运行 `prelink_pairs.py` 和没有改动的发射器，逐项确认[上面的拒绝条件](#配对表)，并核对真实配对表的格式。样本里有一个指针指向被去掉的组件，用来测试第 9 条。把这两部分的判断逐一改坏 53 处，全部使测试失败。配对本身是否正确不由测试证明，依据是表里的证据。
