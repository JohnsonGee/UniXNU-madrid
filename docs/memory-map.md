<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# 启动前的内存清单（B2.1）

**这版原厂设备树没有给出主 DRAM 的范围。** `/memory` 是零地址、零长度的占位项。另一段声明了 2 MiB，恰好全部落在 LLCC TCM 保留区内。不能把它交给 XNU，也不能从保留区的边界、动态分配窗口或手机标称容量反推可用内存。

## 复现

在已按[测试说明](testing.md)准备好 Python 3.11 以上、`dtc` 和两个固定版本依赖的设备仓库中运行：

```sh
python3 tools/check.py memory_map board smmu
```

Windows 可以把 `python3` 换成 `python`。测试用合成 FDT 和公开的设备、SoC 描述，无需原厂输入。若有自己固件合并完覆盖层的 DTB，可另做离线核对：

```sh
python3 tools/memory_map.py /path/to/merged.dtb
python3 tools/memory_map.py /path/to/merged.dtb --details
```

[工具](../tools/memory_map.py)只读输入，先核对 [stock.toml](../tools/stock.toml) 的 SHA-256，向标准输出写 JSON。默认只报汇总。`--details` 列出每段的地址、约束、来源路径和引用者，**仅供本机查阅**，不要把原厂树或详细输出放进仓库、Issue 或构建产物。退出码 0 表示清点和窗口核对通过，仍可能有未知范围。

## 本机核对结果

2027-01-02，Windows、Python 3.13.5、dtc 1.8.1，`madrid` 的 `OS4.0.37.0.XEOCNXM` 合并 DTB，版本摘要匹配。以下是静态文件的汇总，没有启动手机或读取寄存器。

| 来源 | 结果 | 解释 |
| --- | --- | --- |
| 根节点下的 `device_type = "memory"` | 1 项占位，1 段 2 MiB 全部保留 | 主 DRAM 待引导程序填入 |
| FDT 头指向的保留表 | 0 段 | 本次只有结束标记 |
| `/reserved-memory` 下的 `reg` | 64 段，合计 819,070,976 字节 | 固定物理区彼此无重叠。3 段声明 4 MiB 对齐；另有 3 段的边界未落在 16 KiB 整页上 |
| 同级的 `size` 请求 | 12 项，合计 459,608,064 字节 | 每项有一个 `alloc-ranges` 窗口；7 项要求 4 MiB 对齐，2 项要求 2 MiB，3 项未声明 |
| 只有 `iommu-addresses` | 1 项 | 设备虚拟地址（IOVA），不计入物理保留量 |

共 77 个保留节点。76 个物理区或请求中，59 项带 `no-map`，14 项带 `reusable`；38 项只能从名字推测用途。两类字节数分别描述已声明的范围和请求量，不能相加当作启动时占用量。

**未知范围单列在 `unknown`**：1 项主 DRAM 占位和 12 项尚无物理基址的动态请求。`alloc-ranges` 只限制可选位置，位置由[接管内存的系统](phone-image.md#从手机读取什么)决定，不从这里推断。缺少 `alignment` 时保留 `null`。

### 已有硬件事实

APPS SMMU 的物理寄存器范围为 `[0x02e00000, 0x02f00000)`，共 1 MiB。先按原厂 `/soc/ranges` 转成物理地址，再与单独编译的 SoC `dts/sm8975.dtsi`、[设备树](../dts/madrid.dts)和 [MDR_POWER_WINDOWS](../package/board/BoardData.inc) 对照。只认唯一的 `apps-smmu`，避免选到 GPU 的 SMMU。工具还按 [MdrWindowId](../package/power/PowerState.h) 核对 CMD-DB 和 SMEM 的地址及长度，并复算生成表。设备树中的禁用状态保持不变。

本次也核对了[移植记录](../porting.toml)中 `memory` 的基址和 [SmmuOwner.c](../package/power/SmmuOwner.c) 要求的窗口长度。寄存器窗口不能说明固件留下了哪些 DMA 路由或页表。

## B2 怎样使用

`stock_inventory(blob)` 返回通过版本和硬件核对的 `Inventory`。`inventory(blob)` 可单独解析合成或后续取得的 FDT，调用者须另外确认来源。二者都不分配内存。

- `memory` 列出非空的内存声明；`fully_reserved` 从完全被覆盖的声明指向占用它的固定区。`fixed` 含 FDT 保留表和启用的固定区；`reg` 与 `size` 同时出现时采用 `reg`。`dynamic` 保留请求量与所有候选窗口。`iova` 和 `apps_smmu` 与物理内存分开。
- 每个 `Region` 用字节表示 `[base, base + size)`，Python 可读 `end`。`source` 定位到节点、属性和从 0 开始的序号，或 FDT 保留表序号。`purpose` 优先采用已知 `compatible`，`name only` 表示名称推测。`users` 记录 `memory-region` 引用者或 IOVA 对应设备，只证明引用关系。`flags` 保留映射、复用及默认池标记。
- `alignment` 是树声明的基址要求；`observed_alignment` 是基址和长度共同具备的最大二次幂对齐，不推定硬件要求。动态项的 `base` 和 `observed_alignment` 均为 `null`，`alloc_ranges` 中每对数字为基址与长度。
- 解析范围限于 FDT v17、显式的一或两格地址和长度、根节点的内存声明及地址直通的 `/reserved-memory` 直接子节点。跳过未启用的内存节点。截断、非法宽度、溢出、固定区之间或内存声明之间重叠、与 APPS SMMU 相交、冲突的标志、无法满足的动态窗口都会报错。允许固定区位于内存声明之内或之外。没有验证多个动态请求能同时满足。

[B2 的离线工具](boot-layout.md)按 [board.toml](../board.toml) 的 16 KiB CPU 页向外保护每个保留区，检查冲突、溢出和未知范围；SMMU 的 4 KiB 页另算。真实布局还需要从手机读到的 DRAM 各段、固件保留表、为动态请求选定的位置、实际帧缓冲及其步幅，另行确定内核、启动参数、设备树与日志区。不能仅凭启动画面或崩溃日志的节点名决定复用。必要范围未确定时阻止生成。从手机读取这些数值的命令见[从手机读取什么](phone-image.md#从手机读取什么)。
