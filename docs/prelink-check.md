# 离线回读预链接内核（K4）

K4 把 K2 的原生内核和 V57AP 的系统组件合成一个 `MH_FILESET`。[prelink_check.py](../tools/prelink_check.py) 回读这份镜像和发射器写的 JSON 记录，核对组件、地址、文件范围和剩余空间。格式以固定版本 UniXNU 的 `kits/XnuPrelink`（`emit_prelink.py`、`fileset_segmented.py`）和 `scripts/unixnu/kernel.py` 实际写出的内容为准。

**还没有生成过真正的 K4 镜像。** 2027-01-02 在本机用真实的 V57AP `kernelcache` 核对了工具的假设，并选出了组件，见[核对结果](#v57ap-核对结果)。[正式预链接](#正式运行)在 Actions 上运行过一次，因 15 个地址没有对应项而停止。[配对表](#配对表)解决了其中一部分，剩下的见[还差什么](#还差什么)。

## 本地运行

```sh
python3 tools/prelink_check.py /path/to/kernel/kernel.macho \
  --root com.apple.iokit.IOHIDFamily \
  --max-span 503234560 "QEMU 虚拟板，512 MiB 窗口，没有其他随附文件" \
  --kernelcache-sha256 349c4692a6a85df0d396681f28d2d48dc04b95c6d60df0f94d84501e3d0c57e3 \
  --native-sha256 K2记录的摘要 > prelink.json
```

- 镜像旁边要有同名的 `.json` 记录，也可以用 `--record` 指定。预链接失败时 UniXNU 会保留上一次的 `kernel.macho` 和 `kernel.json`，另写 `kernel.failed.json`；不要把失败记录改名使用。
- `--root` 可重复，写法与 `[kernel.prelink]` 的 `roots` 相同，应传入完整列表。`!组件名` 表示该组件必须不在镜像里。
- `--max-span` 给出本板允许内核占用的字节数和依据。上例是 QEMU 虚拟板的[上限](#加载跨度的上限)，不适用于手机。
- `--kernelcache-sha256` 和 `--native-sha256` 核对发射器用了哪两个输入。省略时只在报告里列出记录值，正式验收必须都给。
- 需要 Python 3.11 或更新版本、固定版本的 UniXNU 和 `kits/XnuPrelink`。工具不联网，不改动输入，不解压 IPSW。

| 退出码 | 含义 |
| --- | --- |
| `0` | 全部通过 |
| `1` | 拒绝。标准错误写明组件、段或记录字段，标准输出为空 |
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

## 通过条件

1. 记录是完整的 fileset 结果。`native-only` 暂存产物、`--allow-missing` 实验产物、`missing` 或 `stubbed` 非空、映射不完整的记录都被拒绝。
2. `candidate_bytes` 和 `candidate_sha256` 与镜像一致，`page_size` 为 16384。集合基址、原生内核的位置和各段的地址、长度与记录一致。发射器会把修正表接在内核的 `__LINKEDIT` 后面，所以只有这一段可以比记录长。
3. 加载命令完整，地址和文件范围不溢出、不超出镜像，节不超出所属的段。
4. 根段的地址和文件范围互不重叠。组件各段落在某个根段内，文件位置与该根段对应；组件之间不重叠。所有组件共用的 `__LINKEDIT` 不参加重叠比较，仍检查范围。
5. 根段和原生内核各段按 16 KiB 对齐。原生内核的 `__TEXT` 结尾允许按 4 KiB 取整，因为发射器会让它和后面的组件同处一个只读根段。**原厂组件按原样紧挨着放，多个组件可以共用一页，不要求 16 KiB 对齐。**
6. `com.apple.kernel` 和每个 `--root` 都在。`__PRELINK_INFO`、记录里的 `closure` 和 fileset 条目相互一致，没有重复；每个组件依赖的组件也都在。
7. 集合和内核的入口相同，位于可执行段中能从文件读到的部分。
8. 空间不超过下表的每项上限。

| `space` 中的名称 | 上限 | 依据 |
| --- | --- | --- |
| `file` | 256 MiB | `DarwinBoot.c` 的 `KERNEL_LIMIT` |
| `loader_span` | 254 MiB | `DarwinBoot.c` 的 `ParseKernelHeader`：`WINDOW_SIZE - SIZE_2MB` |
| `board_span` | `--max-span` | 由调用者提供，见下文 |

根段数量还不能超过 `DarwinBoot.c` 的 64 个。

### 加载跨度的上限

`board_span` 取决于窗口大小和随附文件。窗口按 `PlaceImage` 的顺序放置时，算式是：

```text
window_size − 32 MiB 尾部 − 16 KiB 启动参数 − ADT − 各随附文件（每项向上取整到 16 KiB）
```

| 使用处 | 上限 | 依据 |
| --- | --- | --- |
| QEMU 虚拟板 | 503,234,560 字节 | [虚拟板](virtual-board.md)的窗口定为 512 MiB，没有其他随附文件，给 ADT 留 64 KiB。现在的 ADT 约 11 KiB |
| 手机 | **未知** | 要等 B2 取得真实交接数据，再由 B3 确定窗口和随附文件 |

M1 的 K4 产物只在虚拟板上使用，所以 [prelink.py](../tools/prelink.py) 写的是第一行的值。它大于 `loader_span` 的 254 MiB，所以在虚拟板上真正起限制作用的是后者。窗口取 512 MiB 是为了给 XNU 留出可用内存，是否够用要由 K5 确认。[测试](../tests/test_prelink.py)用虚拟板的窗口、ADT 长度和 `boot_layout.py` 的放置顺序重新计算它。

得到 K4 的 `virtual_base` 和 `span` 后，仍要用 [boot_layout.py](../tools/boot_layout.py) 核对整个窗口。

## 不能证明什么

- 记录和镜像来自同一次发射，不代表函数配对正确。工具不重算指令、指针修正链、HMAC 或 `native_original_branches`。
- 不能证明组件适合本板、接口兼容或内核能启动。记录里的 `runtime_qualified` 和 `loadable` 始终是 `false`。XNU 启动由 K5 验证。
- 没有重复 `DarwinBoot` 的全部检查，例如子段权限、CPU 子类型是否相同和头标志。
- 真实的 V57AP 组件满足第 3 至 7 条，但当时的原生内核是合成的。工具误拒正式镜像时应先查明原因，不要直接放宽。

后续打包（B3）应确认启动载荷报告里的 `kernel_sha256` 等于这里的 `sha256`。启用 `panic_screen` 或 `entry_probe_reset_delay` 后，UniXNU 会改写载荷中的内核副本，`payload_kernel_sha256` 随之不同，本工具的结论不适用于改写后的副本。

## V57AP 核对结果

输入是本机的 `BuildManifest.plist` 和原始 `kernelcache.release.v57`，文件只读，解压结果用后已删除。

- 原始文件的 SHA-256 与[系统配置](../os-profiles/ios-27.0.1-24A446-v57ap/profile.toml)一致。解压后的 arm64 切片为 78,135,296 字节，SHA-256 `349c4692a6a85df0d396681f28d2d48dc04b95c6d60df0f94d84501e3d0c57e3`。
- 集合基址 `0xfffffe0007004000`，301 个 fileset 条目（含原厂内核），`__PRELINK_INFO` 有 319 项，其中 19 项没有代码。
- 9 个根段按 16 KiB 对齐且不重叠。1209 个已映射的组件段都在所属根段内，文件位置对应，互不重叠。319 项的加载地址与条目一致，没有缺失的依赖。
- 组件段几乎都不按 16 KiB 对齐，也不按 4 KiB 对齐。第 5 条不能改严。

再用**合成的原生内核**和真实组件在内存中运行固定版本的发射器，共 15 种组合，改变内核各段的大小，并分别使用最小集合和 31 项。11 种能放下，镜像都通过第 3 至 7 条，加载跨度为 78.2 至 108.6 MiB。其余 4 种的内核段过大，由发射器拒绝。没有发现工具误拒，工具无需修改。这些镜像没有配对函数，完整检查按预期拒绝，也没有写入磁盘。

## 组件选择

`roots` 只写 `com.apple.iokit.IOHIDFamily`。发射器按 `OSBundleLibraries` 带入依赖，共 20 项：7 个 KPI（`bsd`、`dsep`、`iokit`、`libkern`、`mach`、`private`、`unsupported`）和 13 个有代码的组件。

| 组件（省略 `com.apple.`） | 为什么在内 |
| --- | --- |
| `iokit.IOHIDFamily` | 内核里的 51 个跳板指向它，`MdrDigitizer` 也在启动时按名称加载它 |
| `driver.AppleMobileFileIntegrity` | IOHIDFamily 的依赖。V57AP 内核缺少 AMFI 接口时会 panic |
| `kext.CoreTrust`、`security.AppleImage4`、`security.Image4` | AMFI 的依赖。它们在模块入口登记接口，不需要匹配条件 |
| `kec.corecrypto` | 上述组件的依赖。集合里有它时，`source-corecrypto14-bootstrap.patch` 只启动这一份，不启动源码版本 |
| `driver.AppleARMPlatform`、`driver.ApplePMGR`、`iokit.CoreAnalyticsFamily`、`iokit.IOCryptoAcceleratorFamily`、`iokit.IOReportFamily`、`iokit.IOSlowAdaptiveClockingFamily`、`iokit.IOStorageFamily` | AMFI 的直接或间接依赖，只提供类和符号 |

**依赖组件的匹配条件会被发射器删除**，只有 `roots` 中的组件保留。`AppleARMPlatform` 和 `ApplePMGR` 因此不会匹配本板的设备树。把它们写进 `roots` 会改变这一点。

官方 iPadOS 24A446 配置的 31 项都在 V57AP 中。整个闭包是 39 项，31 项有代码。其余 30 项这样处理：

| 候选项（省略 `com.apple.`） | 额外带入的依赖 | 处理 |
| --- | --- | --- |
| `driver.AppleMobileFileIntegrity`、`kext.CoreTrust`、`security.AppleImage4`、`kec.corecrypto`、`iokit.CoreAnalyticsFamily`、`iokit.IOCryptoAcceleratorFamily`、`iokit.IOReportFamily`、`iokit.IOSlowAdaptiveClockingFamily`、`iokit.IOStorageFamily` | 无 | 已作为依赖带入，不需要匹配条件 |
| `driver.AppleARMPlatform`、`driver.ApplePMGR` | 无 | 只作依赖。它们驱动 Apple 硬件，不写进 `roots` |
| `driver.AppleARMWatchdogTimer`、`driver.AppleIISController`、`driver.IODARTFamily`、`driver.AppleM2ScalerCSCDriver` | 前三项无；最后一项需要 `IODARTFamily`、`IOSurface` | 不选，Apple 硬件的驱动 |
| `iokit.IOHIDEventDriver` | 无，本身没有代码，只有匹配条件 | 不选。触控事件上报时再加 |
| `security.sandbox`、`kext.AppleMatch`、`AppleFSCompression.AppleFSCompressionTypeZlib` | `sandbox` 需要 `AppleMatch` | 不选，用户态启动时再加 |
| `filesystems.apfs`、`driver.AppleEffaceableStorage` | `apfs` 需要 `AppleARMWatchdogTimer`、`AppleEffaceableStorage` | 不选，挂载系统卷时再加 |
| `iokit.IOSurface`、`iokit.IOGPUFamily`、`iokit.IOMobileGraphicsFamily`、`iokit.IOAVFamily`、`iokit.IOAudio2Family`、`iokit.IOCECFamily`、`iokit.IOHDCPFamily`、`driver.AppleAudioClockLibs`、`kec.Libm` | `IOGPUFamily` 需要 `IOSurface`；`IOAVFamily` 需要本行的音频、CEC、HDCP 和 `Libm` 各项以及 `AppleIISController`；`IOMobileGraphicsFamily` 需要 `IOAVFamily` 的全部依赖，再加 `IOAVFamily`、`IOSurface`、`IODARTFamily`、`AppleM2ScalerCSCDriver` | 不选，显示、音频和 GPU 各自的任务再加 |

这组组件是否足够让 XNU 进入 IOKit 并匹配 `madrid-peripherals`，要由 K5 运行确认。

### `early_security_init`

取值 `com.apple.driver.AppleMobileFileIntegrity=0xfffffe00092329cc`。以下都来自 V57AP 自己的二进制，没有用 iPad 地址推算：

- 该地址在 AMFI 的函数起点表中，函数长 32 字节，只调用 `0xfffffe0009232214`，然后返回 0。
- 被调用的函数引用了自己的名字 `kern_return_t _initializeAppleMobileFileIntegrity()`。它用原子交换保证只执行一次，向内核登记 AMFI 接口，再注册名为 `Apple Mobile File Integrity` 的 MAC 策略，失败时 panic。
- 唯一引用 `0xfffffe00092329cc` 的是 `sandbox` 的导入槽。`sandbox` 的 `kmod_start` 先调用它并检查返回值为 0，再用同一个内核函数注册自己的策略。
- AMFI 自己的模块入口不做这次注册。最小集合没有 `sandbox`，AMFI 的匹配条件也会被删除，所以必须设置该值。

## `[kernel.prelink]` 的取值

[board.toml](../board.toml) 已写入有依据的键。K2 的 `--skip-prelink` 仍只读 `kernel`，该值没有改动，[测试](../tests/test_prelink_check.py)核对了两种模式。

| 字段 | 依据 |
| --- | --- |
| `tool` | `kernel.py` 的 `prelink()` 直接读取该键；官方 iPadOS 24A446 配置使用同一路径 |
| `kernel` | 保持 `….unstripped`。`madrid_defconfig` 使用 `XNU_CRYPTO_BOOTSTRAP="source"`，构建脚本只对这个文件写入 corecrypto 校验值，并预先改好 `static_if` 指令。官方配置的 `….noctf` 对应 `"prelinked"`，不能照用 |
| `kernelcache_sha256` | 见上文。它是解压后的切片，不同于系统配置里原始文件的摘要。[K3](hid-target.md) 解压时也会核对它，用真实文件运行后 51 项仍全部确认 |
| `roots`、`early_security_init` | 见上一节 |
| `extra_args` | `build-fileset-release-reference.py` 固定写到这个路径。它要的四个归档与 `[kernel] archives` 和 `ArmDTPlatform` 的输出路径一致。该文件要在预链接前生成 |

不设置 `slide`（fileset 不使用）、`regression_policy`（只用于 `--allow-missing`）和 `kernelcache`（本机路径）。`--page-size 16384` 由 UniXNU 自动补上。

## 配对表

固定版本的配对器按机器码形状、字符串和虚表找对应项，结果随编译器变化：Actions 的 Apple clang 缺 15 个地址，[Linux](linux-kernel.md) 的上游 clang 缺 238 个。[prelink_pairs.json](../scripts/prelink_pairs.json) 是人工核对过的配对，按原始地址和符号名写，两边通用。

[prelink_pairs.py](../scripts/prelink_pairs.py) 的参数与 `emit_prelink.py` 相同：

1. 先原样运行配对器，结果照常存为 `kernel.map.json`。
2. 用表中的配对覆盖自动结果，打印每一处改动。
3. 把结果用现成的 `--fileset-map` 交给没有改动的 `emit_prelink.py`。仍有缺口时照样失败。

不能把表写成 `kits/XnuPrelink/fixtures` 的格式交给配对器：它以审查过的配对为起点向外推，多了这些起点后，原来正确的自动配对会丢失或变错。

**下列情况在生成镜像前就拒绝，并一次列出全部问题：**

- `kernelcache` 的摘要与表不同。换系统版本后整张表失效，要重新核对。
- 同一个原始地址出现两次，包括同时列为未确认；或两个原始地址指向同一个原生地址。
- 符号在原生内核里不存在，或有多个同名定义。
- 类型不符：函数必须对应函数起点，数据必须对应同名段里的数据。

如果自动配对把表中已有归属的原生地址给了别的原始地址，那一项会被删除。组件用到它时，预链接因缺口停止，而不是带着错误的配对继续。只返回常量的空函数（`pure-leaf`）按行为配对，允许共用。

### 证据

表中每一项都写明证据。代码比对用的是同一份公开源码编出的 RELEASE 参考内核，原生内核只用来确认符号存在。

| 开头 | 含义 |
| --- | --- |
| `read` | 逐条读过原厂函数或数据，写出它做什么，以及怎样与相似的函数区分 |
| `body` | 去掉 `bti`、`nop` 和指针校验序列后，与参考内核逐条相同的指令数。同一段代码有几个函数时会写明 |
| `calls`、`data`、`strings` | 两边都引用的函数、变量和字符串 |
| `signatures` | 调用虚函数时使用的签名区分值相同。区分值由函数的完整类型名算出 |
| `vtable` | 组件自己的子类在哪个槽位继承了它，槽位的区分值与公开的类声明一致 |
| `place` | 在内核中位于哪两个已知函数之间 |
| `imports` | 每个组件的导入表按符号名排序，前后的已知名字限定了它的名字范围。这一条不依赖代码比对 |

`kernelcache` 没有符号，这些证据都来自本机的原始文件和 XNU 公开源码。UniXNU 为其他机型审查的地址属于别的系统文件，没有当作证据。

### 改正的自动配对

表里有 4 项不是缺口，而是自动配对给错了。发射器不会报告这种错误：

| 原始地址 | 自动配对（Linux） | 正确的符号 | 不改的后果 |
| --- | --- | --- | --- |
| `0xfffffe0007df0ac8` | `_cons_ops_index` | `_PAGE_SHIFT_CONST` | IOHIDFamily 等组件算错页大小 |
| `0xfffffe0007ef6d00` | `__ZTV12IORootParent` | `__ZTV9IOService` | 组件经这张虚表调用父类方法。`super::start` 会走到 `IORootParent::start`，把驱动直接挂到电源树的根上 |
| `0xfffffe000b2f08f8` | `IORootParent::start` | `IOService::start` | 同上，用于直接调用它的组件 |
| `0xfffffe000b2e03a8` | `IORootParent::copyProperty` | `IORegistryEntry::copyProperty` | 多跳转一次，结果相同 |

这是 Linux 内核上的结果。Actions 的日志只有缺口，看不出 Apple clang 的配对是否也有这些错误。接入配对表后，日志里的 `changes from` 会给出答案。

### 未确认

Image4 调用的 4 个函数没有公开实现，原生内核里没有对应项。它们列在表的 `unconfirmed` 里，**没有配对，也没有放桩函数，K4 因此仍会停在这 4 个缺口上**：

| 原始地址 | TXM 选择子 | 参数 | 何时调用 |
| --- | ---: | --- | --- |
| `0xfffffe000b1329e8` | 52 | nonce 的序号、数据和长度 | Image4 启动时对每个 nonce 调用，之前没有检查监视器，不看返回值 |
| `0xfffffe000b132a60` | 53 | 1 个 | 用户客户端的一个方法调用，之前没有检查监视器，不看返回值 |
| `0xfffffe000b132acc` | 54 | 4 个指针 | 只在 `code_signing_configuration` 报告有监视器时调用 |
| `0xfffffe000b132aec` | 55 | 2 个指针 | 同上 |

四个函数都把参数交给 TXM。前两个在调用失败时返回 TXM 的错误码或 `0xffff`。原生内核没有 TXM，`code_signing_configuration` 报告没有监视器，所以后两个不会被调用。前两个会。公开源码的 `xnu_image4_set_nonce()` 和 `xnu_image4_roll_nonce()` 说明了旧接口在没有监视器时怎么做，但不能证明新接口也应该这样做。要补齐 K4，需要先决定这 4 个函数在没有 TXM 的内核里的行为，再写成内核补丁。

### 还差什么

配对表和脚本已经可用，但 `board.toml` 还没有指向它，正式运行仍使用 `emit_prelink.py`。接入需要三处改动：

1. `tool` 改为 `scripts/prelink_pairs.py`。UniXNU 会把本仓库的 `scripts/` 复制进构建树。
2. 系统配置的补丁系列加入 UniXNU 自带的 `patches/xnu-12377/darwin26-kpi.patch`。它补上 Darwin 26 的 8 个内核接口，表里有两项的符号来自它，没有它时脚本会拒绝。它还更新了 AMFI 接口结构和一个 MAC 策略回调的参数，原厂 AMFI 依赖这些布局。K2 和 K3 要重新运行。
3. `roots` 加入 `!com.apple.driver.ApplePMGR`。

2027-01-02 在本机副本里做了这三处改动，用 Linux 工具链从头运行 K2、K3 和 K4。K2、K3 通过，K4 停在上面 4 个未确认的地址上，没有别的缺口：

| 步骤 | 地址 | 引用 |
| --- | ---: | ---: |
| 只用自动配对 | 238 | 608 |
| 排除 `ApplePMGR` | 141 | 299 |
| 加上配对表 | 12 | 12 |
| 加上 `darwin26-kpi.patch` | **4** | **4** |

Actions 的 15 个地址中，8 个靠补丁（其中 2 个同时在配对表里），2 个靠配对表，1 个随 `AppleARMPlatform` 一起去掉，剩下同样的 4 个。**这是按清单推算的，还没有在 Actions 运行。**

**为什么可以排除 `ApplePMGR`。** IOHIDFamily 依赖 AMFI，AMFI 依赖 `ApplePMGR`，后者再带入 `AppleARMPlatform`、`IOStorageFamily`、`IOReportFamily` 和 `IOSlowAdaptiveClockingFamily`。留下的组件里只有 AMFI 的 `0xfffffe000922bfd0` 一个函数指向这 5 个组件，共 3 处，都在等到 `ApplePMGRNub` 服务或等待超时之后。`ApplePMGR` 作为依赖时没有匹配条件，它的服务本来就不会出现，所以有没有它们都一样：声明 `vmm-present` 时整段跳过，否则等约 30 秒后 panic。

发射器不检查留下的组件是否还指向被排除的组件，这 3 处会保留已经失效的地址。以后再排除别的组件，要先用同样的方法核对。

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
4. 运行 `unixnu build prelink`，不重新编译内核。UniXNU 按系统配置里的地址只取 `KernelCache`，解压后核对摘要。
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

[样本](../tests/prelink_fixture.py)用代码自造一个原生内核和一个组件集合，再运行固定版本的 `emit_prelink.py` 生成镜像和记录，因此格式由发射器决定。`native-only` 记录同样由 UniXNU 的 `stage_native()` 写出。[测试](../tests/test_prelink_check.py)逐项破坏镜像或记录，并重新计算长度和摘要，让每个反例只剩一处错误；另外随机破坏头部 1000 次，确认结果只有通过或明确拒绝。

2027-01-02 在 Linux、Python 3.13.5 上，47 项测试通过。其中两项核对 `board.toml` 在两种模式下交给 UniXNU 的参数，不检查镜像。把工具里的判断、复合条件的每个分项和边界比较逐一改坏，共 118 处，115 处使测试失败。其余 3 处不改变结果：两处是对齐检查之后不可能出现的地址边界，一处是已由长度相等覆盖的比较。

[prelink.py](../tools/prelink.py) 的步骤由 [test_prelink.py](../tests/test_prelink.py) 用同一个样本测试，包括由固定版本发射器写出的不完整配对记录。参考内核的编译和 UniXNU 的命令在测试中被替换，没有真正运行。

[配对表的测试](../tests/test_prelink_pairs.py)用同一个样本运行 `prelink_pairs.py` 和没有改动的发射器，逐项确认[上面的拒绝条件](#配对表)，并核对真实配对表的格式。脚本里的判断逐一改坏 25 处，全部使测试失败。配对本身是否正确不由测试证明，依据是表里的证据。
