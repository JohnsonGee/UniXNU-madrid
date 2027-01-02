<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# 离线启动内存图与 Apple 设备树（B2）

**主机测试使用合成布局。只凭原厂 DTB 无法生成真机布局。** [B2.1](memory-map.md) 发现主 DRAM 是空占位，另有 12 个动态请求没有基址。`OS4.0.37.0.XEOCNXM` 合并 DTB 经本机核对，工具以 `empty DRAM placeholder` 退出，未创建输出目录。补上[从手机读到的内存段](phone-image.md#从手机读取什么)、为动态请求选好位置后，2027-01-02 在本机生成了第一份真机布局，没有公开。

## 复现

按[测试说明](testing.md)准备 Python、`dtc` 和固定版本依赖。在设备仓库运行，Windows 可把 `python3` 换成 `python`：

```sh
python3 tools/check.py boot_layout memory_map board smmu
```

[测试](../tests/test_boot_layout.py)中的 `synthetic()` 和 `PLAN` 是一组完整输入。它们在 4 GiB 以上构造一段 1 GiB 的内存，用自造的内核跨度、显示模式、固件、日志和分配记录验证高位地址。测试自动在临时目录中生成并回读产物，不需要原厂文件。要单独查看这组样本，可在仓库根目录运行：

```python
import sys, tempfile
from pathlib import Path
sys.path.insert(0, "tests")
from test_boot_layout import PLAN, synthetic
from boot_layout import write

folder = Path(tempfile.mkdtemp())
tree, plan = folder / "sample.dtb", folder / "sample.toml"
tree.write_bytes(synthetic())
plan.write_text(PLAN, "utf8")
write(tree, plan, folder / "result", synthetic=True)
print(folder / "result")
```

[命令行工具](../tools/boot_layout.py)接受同样的输入。输出必须是仓库外尚不存在的目录，父目录须已存在。

```sh
python3 tools/boot_layout.py --synthetic /path/to/sample.dtb /path/to/sample.toml /path/to/new-result
```

`--synthetic` 与 `kind = "synthetic"` 必须同时使用。省略该选项时只接受 `kind = "handoff"`，先由 `stock_inventory()` 校验原厂树的版本、APPS SMMU 和共享窗口。原厂树的 DRAM 是空占位，布局文件要用 `[[bank]]` 补上从手机读到的内存段，否则在 DRAM 校验处停止。请将输入和产物保留在本机，不要把样本用于发布或启动。

## 输入约定

每个地址和长度都以字节计，范围含首字节、不含结束地址。`source` 写明依据，便于回查；工具无法判定记录的真实性。缺少必填项、额外字段、重复的表或请求、无效数值和无符号 64 位溢出都会终止生成。

| 输入 | 必填内容和检查 |
| --- | --- |
| FDT | 从 `memory_map.Inventory` 取得内存和固定保留区。排除完全保留的内存声明后，可以有多段已知的 DRAM，整个内核窗口须在其中一段里。Apple 设备树只写这一段，其他段可以放固件、日志和帧缓冲。固定保留区须完整地落在某一段内存里；引导程序会把带 `no-map` 的从内存段里去掉，所以它们也可以完全在内存之外。跨在边界上就拒绝；IOVA 不参与物理分配 |
| TOML 顶层 | `kind`、`source`、`environment`（`main`、`recoveryos` 或 `ramdisk`），下列各表都要明确列出 |
| `[kernel]` | `source`、物理 `base`、`virtual_base`、`size`、`window_size`。`size` 是加载后最低至最高虚拟地址的跨度，含零填充和段间空隙；实际值待 K4。物理基址与虚拟基址在 32 MiB 块内的偏移须相同 |
| `[framebuffer]` | `source`、`base`、完整容量 `size`、`width`、`height`、字节步幅 `stride`、`format = "BGRX8888"`。按 `BootVideo.h` 检查每行像素、步幅和整帧容量 |
| `[[firmware]]`、`[log]` | 每段提供 `source`、`base`、`size`。至少一段固件，一段日志。与帧缓冲一样，需按 16 KiB 整页提供；禁止与原有保留区重复认领。两个例外：帧缓冲可以在 `/reserved-memory/splash_region` 里，引导程序把画面的位置写在那里；日志可以在 `ramoops` 区里 |
| `[record]` | 可以没有。给出 `source`、`base`、`size`，大小固定为 13 MiB，也就是 Android 留下[切换凭据和范围表](install.md#unixnu-接收切换凭据i18)的地方。手机上必须正好在设备树的位置前面。有了它，XNU 只从 Android 的文件启动 |
| `[[dynamic]]` | 每项给出 B2.1 的完整 `request` 来源键、`source`、`base`、`size`、`alignment`。请求必须逐一对应，长度一致，对齐不得弱于已知要求，整段须落在允许窗口之一。没有请求时顶层写 `dynamic = []` |
| `[[bank]]` | 可选。每段提供 `source`、`base`、`size`，填补原厂树里唯一的空占位。每一项都照抄：长度为零的跳过，起点或终点在页中间的只用完整的 16 KiB 页，但内核窗口所在的段必须两端对齐。树里已经写明内存时拒绝，避免改写它 |
| `[sidecars]` | 本次随附的 `RAMDisk`（展开后长度）、`TrustCache`、`GpuAddon`、`RootPolicies` 字节数；没有时保留空表。这里只核对布局，未验证文件内容 |

## 生成与回读

1. 按 [board.toml](../board.toml) 的 16 KiB CPU 页向外保护每个保留区。即使两个字节范围不相交，共用同一保护页也会失败。两段固定保留区之间除外，原厂树里就有一处在页中间相接，而这里谁也不使用它们。当前只支持 DarwinBoot 的连续窗口，整个窗口都不能覆盖帧缓冲、固件、日志、固定或动态保留区。窗口为 256 MiB 到 16 GiB，步长 2 MiB。内核跨度上限 254 MiB。
2. 用 UniXNU `status` 的只读配置解析器加载架构、SoC、V57AP 和本设备配置，指定本地 SoC 及空的私有构建配置。临时 DTS 引用公开的 [madrid.dts](../dts/madrid.dts)，只补已验证的内存声明。内存窗口大小和 `osenvironment` 仅在此次生成中设置，遇到配置冲突即停止。保持默认禁用的外设不变。
3. 调用与 `scripts/unixnu/payload.py` 格式 2 相同的 `unixnu.devicetree.generate()`。按小端节点计数、32 字节属性名、长度和 4 字节填充回读 **`kernel.macho.adt`**。核对 `/chosen` 的 DRAM、窗口大小、系统环境和 `/chosen/memory-map` 的随附文件占位符。每个占位符是 16 个零字节，留给 DarwinBoot 写入地址和长度。最后补上 [`AAPL,phandle`](#中断控制器的编号)，核对每个中断，再编码并回读一次。
4. 按 `DarwinBoot.c` 的 `PlaceImage` 计算位置：内核末尾向上对齐，下一页放 `boot_args`（结构长 `0x480`），再下一页开始放 ADT，按实际 ADT 长度继续对齐。后面依次放 RAM 盘、信任缓存、GPU 附件和根策略。所有边界为 16 KiB；窗口尾部至少保留 32 MiB。启动参数和 ADT 位置由此算出，不接受手填覆盖。
5. **`layout.json`** 记录样本类型、来源、DRAM、XNU 窗口、各区的 `base/size` 和 `protected_base/protected_size`、帧缓冲参数、ADT 虚拟地址与 SHA-256、内核数据顶端及窗口余量。只有两份产物均生成且校验成功，才发布到指定目录。JSON 供后续核对；DarwinBoot 实际接收的是 ADT，并在交接时形成 `boot_args`。

## 中断控制器的编号

**`669e3a1` 之前生成的 `kernel.macho.adt` 都缺少 `AAPL,phandle`，不能用来启动 XNU，需要重新生成。** 固定版本的 UniXNU 只写 `phandle`，而 XNU 的 `IODeviceTreeSupport.cpp` 只按 `AAPL,phandle` 查找中断控制器。SoC 仓库的 `intc` 自己带有 `interrupts = <1 9 4>`，所以 XNU 处理旧的发布树时，会在 `IODTGetICellCounts` 读取空指针。

`add_handles()` 现在处理这一项，遇到下列情况即停止：

- **编号**：每个有 `phandle` 的节点得到同值的 `AAPL,phandle`。编号为零、重复，或两个属性不一致时拒绝。
- **中断**：`interrupt-parent` 指向的节点必须在 Apple 设备树里，并且是中断控制器，`interrupts` 的长度必须完整。UniXNU 只在硬件设备树里核对引用，目标节点没有导出时也会放行，XNU 仍会读取空指针。
- **中断映射**：拒绝指向 `interrupt-map` 节点的中断。UniXNU 不导出这个属性，XNU 的查找循环因此不会结束。

`clocks` 和 `iommus` 不在检查范围内，XNU 的设备树代码不解析它们。

同一步还把 `[log]` 的起点和长度写进 `/chosen/ram-log`，XNU 由此知道[日志写在哪里](boot-log.md#日志放在哪里)。 `[record]` 同样写进 `/chosen/mdr-record`。

`generate_adt()` 仍返回 UniXNU 的原始输出。其他代码要得到 XNU 可用的树，依次调用 `read_adt()`、`add_handles()` 和 `encode_adt()`。UniXNU 自己的打包步骤也会生成 `kernel.macho.adt`，那一份没有 `AAPL,phandle`，[打包手机镜像](phone-image.md)时只接受本工具的产物。

## 验证边界

2027-01-02 在 Linux、Python 3.13.5 上，`669e3a1` 的 19 项 `boot_layout` 测试通过。合成 ADT 共 12,700 字节、19 个节点，比补上 `AAPL,phandle` 之前多 40 字节。此前的 13 项测试在 Windows、Python 3.13.5、dtc 1.8.1 上通过，但没有发现缺少这一项。测试用另一份配置调用固定版 UniXNU 的 `scripts/make-adt.py`，除每次重新生成的 256 字节随机种子和 `intc` 的 `AAPL,phandle` 外，输出逐字节一致。两个入口共用编码器，另用 `read_adt()` 独立解析结果。还测了跨页 ADT、额外保留内存、缺失和重复输入、页内冲突、窗口尾部冲突、越界、溢出、损坏的 ADT 和失败时无产物。

中断查找另用一次性程序核对过，程序不在仓库里：把 XNU `ac9718fb` 的 `IODTMapInterruptsSharing` 及其调用的函数原样编译到主机上，只替换 libkern 的容器类。旧的发布树在 `intc` 处段错误，新树找到了控制器；控制器没有导出时同样段错误，指向 `interrupt-map` 节点时不返回。测试里的 `iokit_interrupts()` 得出相同结果。XNU 本身没有启动过。

主 DRAM 已从一台手机读到，帧缓冲和日志区取自固件文件，没有在启动交接时量过。这里没有选择 UEFI 实际分配地址、生成启动镜像、启动客体或验证硬件。[打包工具](phone-image.md)再核对 K4 的内核，并把内存段写进镜像，固件启动时与手机的设备树比较。窗口的实际位置由 DarwinBoot 在这一段里选择，可能与 `layout.json` 里的预计不同；未列出的空隙不能直接当作空闲内存。

[固件测试](testing.md)还发现，固定版本的 `UniXNURamDiskDxe` 在检查 `/chosen` 前会直接读取 `0xa70ff000`。QEMU 配置了 2 GiB 内存，使这一页可读。这个地址在手机上属于音频 DSP，所以[手机用的固件](phone-image.md#固件怎样启动)不带这个驱动，改用自己的只读磁盘。
