<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# 离线启动内存图与 Apple 设备树（B2）

**主机验证使用合成布局。当前原厂 DTB 仍无法生成真机布局。** [B2.1](memory-map.md) 发现主 DRAM 是空占位，另有 12 个动态请求没有基址。`OS4.0.37.0.XEOCNXM` 合并 DTB 经本机核对，工具以 `empty DRAM placeholder` 退出，未创建输出目录。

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

`--synthetic` 与 `kind = "synthetic"` 必须同时使用。省略该选项时只接受 `kind = "handoff"`，先由 `stock_inventory()` 校验原厂树的版本、APPS SMMU 和共享窗口。当前版本在 DRAM 校验处停止；布局文件没有改写内存声明的入口。未来接入经验证的运行时内存记录时，还需核对它和原厂清单、目标固件及实际交接是否对应。请将输入和产物保留在本机，不要把样本用于发布或启动。

## 输入约定

每个地址和长度都以字节计，范围含首字节、不含结束地址。`source` 写明依据，便于回查；工具无法判定记录的真实性。缺少必填项、额外字段、重复的表或请求、无效数值和无符号 64 位溢出都会终止生成。

| 输入 | 必填内容和检查 |
| --- | --- |
| FDT | 从 `memory_map.Inventory` 取得内存和固定保留区。排除完全保留的内存声明后，只支持一段已知、连续的 DRAM。固定保留区须落在已声明的内存内；IOVA 不参与物理分配 |
| TOML 顶层 | `kind`、`source`、`environment`（`main`、`recoveryos` 或 `ramdisk`），下列各表都要明确列出 |
| `[kernel]` | `source`、物理 `base`、`virtual_base`、`size`、`window_size`。`size` 是加载后最低至最高虚拟地址的跨度，含零填充和段间空隙；实际值待 K4。物理基址与虚拟基址在 32 MiB 块内的偏移须相同 |
| `[framebuffer]` | `source`、`base`、完整容量 `size`、`width`、`height`、字节步幅 `stride`、`format = "BGRX8888"`。按 `BootVideo.h` 检查每行像素、步幅和整帧容量 |
| `[[firmware]]`、`[log]` | 每段提供 `source`、`base`、`size`。至少一段固件，一段日志。与帧缓冲一样，需按 16 KiB 整页提供；禁止与原有保留区重复认领 |
| `[[dynamic]]` | 每项给出 B2.1 的完整 `request` 来源键、分配记录 `source`、`base`、`size`、`alignment`。请求必须逐一对应，长度一致，对齐不得弱于已知要求，整段须落在允许窗口之一。没有请求时顶层写 `dynamic = []` |
| `[sidecars]` | 本次随附的 `RAMDisk`（展开后长度）、`TrustCache`、`GpuAddon`、`RootPolicies` 字节数；没有时保留空表。这里只核对布局，未验证文件内容 |

## 生成与回读

1. 按 [board.toml](../board.toml) 的 16 KiB CPU 页向外保护每个保留区。即使两个字节范围不相交，共用同一保护页也会失败。当前只支持 DarwinBoot 的连续窗口，整个窗口都不能覆盖帧缓冲、固件、日志、固定或动态保留区。窗口为 256 MiB 到 16 GiB，步长 2 MiB。内核跨度上限 254 MiB。
2. 用 UniXNU `status` 的只读配置解析器加载架构、SoC、V57AP 和本设备配置，指定本地 SoC 及空的私有构建配置。临时 DTS 引用公开的 [madrid.dts](../dts/madrid.dts)，只补已验证的内存声明。内存窗口大小和 `osenvironment` 仅在此次生成中设置，遇到配置冲突即停止。保持默认禁用的外设不变。
3. 调用与 `scripts/unixnu/payload.py` 格式 2 相同的 `unixnu.devicetree.generate()`。按小端节点计数、32 字节属性名、长度和 4 字节填充回读 **`kernel.macho.adt`**。核对 `/chosen` 的 DRAM、窗口大小、系统环境和 `/chosen/memory-map` 的随附文件占位符。每个占位符是 16 个零字节，留给 DarwinBoot 写入地址和长度。
4. 按 `DarwinBoot.c` 的 `PlaceImage` 计算位置：内核末尾向上对齐，下一页放 `boot_args`（结构长 `0x480`），再下一页开始放 ADT，按实际 ADT 长度继续对齐。后面依次放 RAM 盘、信任缓存、GPU 附件和根策略。所有边界为 16 KiB；窗口尾部至少保留 32 MiB。启动参数和 ADT 位置由此算出，不接受手填覆盖。
5. **`layout.json`** 记录样本类型、来源、DRAM、XNU 窗口、各区的 `base/size` 和 `protected_base/protected_size`、帧缓冲参数、ADT 虚拟地址与 SHA-256、内核数据顶端及窗口余量。只有两份产物均生成且校验成功，才发布到指定目录。JSON 供后续核对；DarwinBoot 实际接收的是 ADT，并在交接时形成 `boot_args`。

## 验证边界

2027-01-02 在 Windows、Python 3.13.5、dtc 1.8.1 上，13 项 `boot_layout` 测试通过。合成 ADT 共 12,660 字节、19 个节点。测试用另一份配置调用固定版 UniXNU 的 `scripts/make-adt.py`，除每次重新生成的 256 字节随机种子外，输出逐字节一致。两个入口共用编码器，另用 `read_adt()` 独立解析结果。还测了跨页 ADT、额外保留内存、缺失和重复输入、页内冲突、窗口尾部冲突、越界、溢出、损坏的 ADT 和失败时无产物。

尚未取得同次交接的主 DRAM、完整固件内存图、动态分配、帧缓冲、加载窗口和日志区记录。这里没有选择 UEFI 实际分配地址、生成启动镜像、启动客体或验证硬件。后续打包须再核对 K4 的内核和全部随附文件，并确认最终 UEFI 内存图中整个窗口确实可用；未列出的空隙不能直接当作空闲内存。

[固件测试](testing.md)还发现，固定版本的 `UniXNURamDiskDxe` 在检查 `/chosen` 前会直接读取 `0xa70ff000`。QEMU 配置了 2 GiB 内存，使这一页可读。移植到手机前须从实际固件映射确认该页可读，或先改掉这一固定地址依赖。B2 的合成布局没有提供这项证据。
