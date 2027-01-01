# 离线回读预链接内核（K4）

K4 把 K2 的原生内核和 V57AP 的系统组件合成一个 `MH_FILESET`。[prelink_check.py](../tools/prelink_check.py) 回读这份镜像和发射器写的 JSON 记录，核对组件、地址、文件范围和剩余空间。格式以固定版本 UniXNU 的 `kits/XnuPrelink`（`emit_prelink.py`、`fileset_segmented.py`）和 `scripts/unixnu/kernel.py` 实际写出的内容为准。

**还没有生成过真正的 K4 镜像。** 2027-01-02 在本机用真实的 V57AP `kernelcache` 核对了工具的假设，并选出了组件，见[核对结果](#v57ap-核对结果)。正式预链接需要 macOS 构建的两个内核，并且要先处理[已知问题](#会让-k4-失败的问题)。

## 本地运行

```sh
python3 tools/prelink_check.py /path/to/kernel/kernel.macho \
  --root com.apple.iokit.IOHIDFamily \
  --max-span 234881024 "B2 布局：窗口减去尾部和附件" \
  --kernelcache-sha256 349c4692a6a85df0d396681f28d2d48dc04b95c6d60df0f94d84501e3d0c57e3 \
  --native-sha256 K2记录的摘要 > prelink.json
```

- 镜像旁边要有同名的 `.json` 记录，也可以用 `--record` 指定。预链接失败时 UniXNU 会保留上一次的 `kernel.macho` 和 `kernel.json`，另写 `kernel.failed.json`；不要把失败记录改名使用。
- `--root` 可重复，写法与 `[kernel.prelink]` 的 `roots` 相同，应传入完整列表。`!组件名` 表示该组件必须不在镜像里。
- `--max-span` 给出本板允许内核占用的字节数和依据。上例的数值只演示写法。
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
| `board_span` | `--max-span` | 由调用者提供。仓库里还没有依据 |

根段数量还不能超过 `DarwinBoot.c` 的 64 个。`board_span` 取决于窗口大小和随附文件，两者要等 B2 取得真实交接数据。窗口按 `PlaceImage` 的顺序放置时，算式是：

```text
window_size − 32 MiB 尾部 − 16 KiB 启动参数 − ADT − 各随附文件（每项向上取整到 16 KiB）
```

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

## 会让 K4 失败的问题

1. **原生内核缺少 `_unixnu_kernel_stack_shift`，必须先补。** 固定版本的配对表要求把 AMFI 的槽位 `0xfffffe000812db68` 绑到该符号。AMFI 用它检查内核栈的剩余空间。UniXNU、SoC 和本仓库的补丁都没有定义它，发射器会报 `Reviewed site names a missing native symbol: _unixnu_kernel_stack_shift`，已用合成内核复现。需要在 `patches/xnu/` 增加补丁。按固定版本的 XNU 源码，本板应取 **14**：DEVELOPMENT 内核的 `KERNEL_STACK_SIZE` 是 16 KiB，`stack.c` 按栈大小对齐分配，再跳过两个 16 KiB 保护页，栈底仍按 16 KiB 对齐。原厂槽位指向的页移位也是 14。这是读源码的结论，没有运行过；使用 `kernel_stack_pages` 启动参数、`DEBUG` 或 `KASAN` 会改变栈大小。其他机型使用 4 KiB 页，所以取 15 并额外对齐，不能照用。
2. **函数配对可能不完整，实际缺口未知。** 最小集合引用 1065 个内核目标，固定配对表已审查其中 109 个，其余依靠自动匹配。31 项方案是 1878 个和 223 个。官方 iPad 配置允许的缺口中，有 1 个缺失和 20 处替代落在最小集合的组件里。UniXNU 的公开记录 `fuxi-hanzi123-bilp` 在 V57AP 上使用另一组组件和另一份内核，加参考内核后仍有 95 个目标未解决。
3. **原生内核的段可能放不下，尺寸未知。** 集合留给 `__DATA_CONST` 加 `__LASTDATA_CONST` 的空间是 1,627,752 字节，留给 `__TEXT_EXEC` 加 `__KLD` 的是 12,222,464 字节。两种组件集合的数值相同。K2 日志没有记录各段大小，运行前先用下文的命令查看。

**不要用 `--allow-missing` 绕过第 2 项。** 有缺口时应补配对，再重新运行。

本机没有 K2 的原生内核，也没有 Xcode，不能生成 RELEASE 参考内核，所以没有运行过正式配对和预链接。

## 正式运行

以下步骤接在同一个 macOS job 的 K2 链接和 [K3](hid-target.md) 核对之后，**尚未在 Actions 运行过**。工作流文件由 K3 一并维护。

```sh
set -euo pipefail
WORK="$PWD/build/unixnu/madrid/ios-27.0.1-24A446-v57ap/madrid"
TREE="$WORK/tree"
KEEP="$(mktemp -d "$RUNNER_TEMP/k4.XXXXXX")"
trap 'rm -rf "$KEEP" "$PWD/build/unixnu/ipsw"' EXIT

# 1. 预链接会覆盖 K2 的产物，先另存，并确认构建树里还是同一个内核
cp "$WORK/kernel/kernel.macho" "$WORK/kernel/kernel.json" "$KEEP/"
cmp "$KEEP/kernel.macho" "$TREE/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/mach.development.bcm2837.unstripped"
NATIVE="$(shasum -a 256 "$KEEP/kernel.macho" | cut -d ' ' -f 1)"

# 2. 两项前提：符号已定义，各段放得下
xcrun nm -U "$KEEP/kernel.macho" | grep -w _unixnu_kernel_stack_shift
xcrun size -m "$KEEP/kernel.macho" | grep '^Segment'

# 3. RELEASE 参考内核，只用来配对，不会启动
env UNIXNU_IOS_VERSION=27.0 UNIXNU_XNU_DARWIN=25.5.0 UNIXNU_XNU_VERSION=12377.121.6 \
  UNIXNU_XNU_TARGET=ios XNU_ARM64_16K_PAGES=1 \
  python3 "$TREE/scripts/build-fileset-release-reference.py" --tree "$TREE" --lto

# 4. 只做预链接，不重新编译内核。UniXNU 按系统配置里的地址只取 KernelCache，解压后核对摘要
../UniXNU/unixnu build prelink -D "$PWD" --out "$PWD/build/unixnu" \
  --local-module "soc:sm8975=$(cd ../UniXNU-sm8975-common && pwd)"

# 5. 回读
python3 tools/prelink_check.py "$WORK/kernel/kernel.macho" \
  --root com.apple.iokit.IOHIDFamily \
  --kernelcache-sha256 349c4692a6a85df0d396681f28d2d48dc04b95c6d60df0f94d84501e3d0c57e3 \
  --native-sha256 "$NATIVE"
```

- 第 5 步没有给 `--max-span`，结构全部一致时返回 `3`，步骤会显示失败。这是有意的：取得 B2 或 K5 的窗口依据后再补上该参数，只有返回 `0` 才算通过。
- 配对不完整时第 4 步失败，缺口在 `kernel/kernel.failed.json` 的 `missing` 中。日志只需列出组件名、地址和次数。
- 内核、`kernelcache`、`kernel.map.json` 和参考内核都留在运行机上，不上传产物，也不放进缓存。自建运行机还要在用完后删除 `$WORK/kernel` 和 `$TREE/build/xnu/fileset-reference`。
- 第 3 步会完整编译一次 XNU，并至少链接两次，耗时未测过。K2 所在的 job 用了约 19 分钟，现有上限是 60 分钟，建议先放宽。

## K5 需要准备的设备树属性

AMFI 进入镜像后会读取设备树，目前 V57AP 系统配置里都没有这两项：

- `/chosen` 的 `amfi-only-platform-code`，4 字节。缺少或长度不对时 AMFI 直接 panic。官方 iPad 配置取 1。根节点的 `model` 也必须有，系统配置已提供。
- `/defaults` 的 `vmm-present`。AMFI 会等待 `ApplePMGRNub`，约 30 秒后以 `AMFI: No PMGR?` panic；声明为虚拟机时跳过。QEMU 虚拟板适合设为 1。真机是否使用要另行决定，因为用户态也会看到这个值。

## 合成测试

```sh
python3 tools/check.py prelink_check
```

[样本](../tests/prelink_fixture.py)用代码自造一个原生内核和一个组件集合，再运行固定版本的 `emit_prelink.py` 生成镜像和记录，因此格式由发射器决定。`native-only` 记录同样由 UniXNU 的 `stage_native()` 写出。[测试](../tests/test_prelink_check.py)逐项破坏镜像或记录，并重新计算长度和摘要，让每个反例只剩一处错误；另外随机破坏头部 1000 次，确认结果只有通过或明确拒绝。

2027-01-02 在 Linux、Python 3.13.5 上，47 项测试通过。其中两项核对 `board.toml` 在两种模式下交给 UniXNU 的参数，不检查镜像。把工具里的判断、复合条件的每个分项和边界比较逐一改坏，共 118 处，115 处使测试失败。其余 3 处不改变结果：两处是对齐检查之后不可能出现的地址边界，一处是已由长度相等覆盖的比较。
