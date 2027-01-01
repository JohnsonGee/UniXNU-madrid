# 离线回读预链接内核（K4）

K4 把 K2 的原生内核和 V57AP 的系统组件合成一个 `MH_FILESET`。[prelink_check.py](../tools/prelink_check.py) 回读这份镜像和发射器写的 JSON 记录，核对组件、地址、文件范围和剩余空间。格式以固定版本 UniXNU 的 `kits/XnuPrelink`（`emit_prelink.py`、`fileset_segmented.py`）和 `scripts/unixnu/kernel.py` 实际写出的内容为准。

**目前只用合成样本测试过工具。** 本机没有真实的 V57AP `kernelcache`，K4 仍待 K3 完成后验收。

## 本地运行

```sh
python3 tools/prelink_check.py /path/to/kernel/kernel.macho \
  --root com.apple.iokit.IOHIDFamily \
  --max-span 234881024 "B2 布局：窗口减去尾部和附件" \
  --kernelcache-sha256 摘要 --native-sha256 摘要 > prelink.json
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
- 合成集合只有三个组件。真实组件各段是否都满足第 3、4 条，要用真实镜像确认。工具误拒时应先查明原因，不要直接放宽。

后续打包（B3）应确认启动载荷报告里的 `kernel_sha256` 等于这里的 `sha256`。启用 `panic_screen` 或 `entry_probe_reset_delay` 后，UniXNU 会改写载荷中的内核副本，`payload_kernel_sha256` 随之不同，本工具的结论不适用于改写后的副本。

## `[kernel.prelink]` 还缺什么

[board.toml](../board.toml) 现在只有 `kernel`，仅供 K2 的 `--skip-prelink` 使用。以下是建议，尚未写入配置。与系统版本绑定的值也可以放进[系统配置](../os-profiles/ios-27.0.1-24A446-v57ap/profile.toml)，UniXNU 会合并两处，同名字段以 `board.toml` 为准。

| 字段 | 建议值 | 依据 | 还不确定 |
| --- | --- | --- | --- |
| `tool` | `"kits/XnuPrelink/emit_prelink.py"` | `kernel.py` 的 `prelink()` 直接读取该键，缺少就中断；官方 iPadOS 24A446 配置使用同一路径 | 无 |
| `kernel` | 现有路径加 `.noctf` | 同一 XNU 版本的官方配置使用 `….unstripped.noctf`，它是链接步骤的直接产物。布局代码拒绝它不认识的非空段 | 未在 K2 构建树里确认该文件存在，也未查过现用文件是否多出 CTF 段。改动会影响 K2，需要重新运行 |
| `kernelcache_sha256` | `349c4692a6a85df0d396681f28d2d48dc04b95c6d60df0f94d84501e3d0c57e3` | XnuPrelink 的 `fileset-24A446-v57ap-symbols.json` 和 UniXNU 的 fuxi-mpcnature 公开记录 | 这是解压后的 arm64 切片，不同于 F3 固定的原始文件摘要。未在本机核对 |
| `roots` | 至少含 `com.apple.iokit.IOHIDFamily`；其余以官方 iPadOS 24A446 的 31 项为候选 | 51 个跳板指向该组件；fuxi-mpcnature 记录称 31 项都在 V57AP 中 | **未知。** 其中有 Apple 自家硬件的驱动，哪些适合本板要逐项决定 |
| `early_security_init` | 候选 `com.apple.driver.AppleMobileFileIntegrity=0xfffffe00092329cc` | fuxi-mpcnature 按 iPad 组件内的偏移推算；内核侧由 `native-security-init.patch` 支持 | **未知。** 要在 V57AP 上核对该地址的函数。iPad 的地址不能照用 |
| `extra_args` | `["--fileset-reference", "build/xnu/fileset-reference/mach.release.bcm2837.unstripped.noctf"]` | 官方配置和 XnuPrelink 文档。须在 `archives` 中先运行 `build-fileset-release-reference.py --tree . --lto` | 配对能否完整**未知**，见下文 |
| `slide` | 不设置 | fileset 使用原生链接地址，发射器不使用该值 | 无 |
| `regression_policy` | 不设置 | 它用来限制 `--allow-missing` 的缺口，严格模式没有缺口 | 无 |
| `kernelcache` | 不写入仓库 | 它是本机路径，用命令行的 `--kernelcache` 传入 | 无 |

- **不要照抄官方配置里的 `--allow-missing`。** 该配置的回归清单仍有 2 个缺失目标和 27 个替代目标，其中就有 `IOHIDFamily`。同样的缺口会被本工具拒绝。V57AP 若不能完整配对，应先补配对；是否放宽 K4 的验收条件需要另行决定。
- `--page-size 16384` 由 UniXNU 按 [madrid_defconfig](../configs/madrid_defconfig) 自动补上，不用写进 `extra_args`。
- K4 会覆盖同一工作目录里 K2 的 `kernel/kernel.macho` 和记录，而 [K3](hid-target.md) 需要 `native-only` 版本。先完成 K3，或另存 K2 的两个文件。

## 合成测试

```sh
python3 tools/check.py prelink_check
```

[样本](../tests/prelink_fixture.py)用代码自造一个原生内核和一个组件集合，再运行固定版本的 `emit_prelink.py` 生成镜像和记录，因此格式由发射器决定。`native-only` 记录同样由 UniXNU 的 `stage_native()` 写出。[测试](../tests/test_prelink_check.py)逐项破坏镜像或记录，并重新计算长度和摘要，让每个反例只剩一处错误；另外随机破坏头部 1000 次，确认结果只有通过或明确拒绝。

2027-01-02 在 Linux、Python 3.13.5 上，45 项测试通过。把工具里的判断、复合条件的每个分项和边界比较逐一改坏，共 118 处，115 处使测试失败。其余 3 处不改变结果：两处是对齐检查之后不可能出现的地址边界，一处是已由长度相等覆盖的比较。
