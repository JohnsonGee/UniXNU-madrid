<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# 对照两版原厂设备树（F2）

用 [stock_diff.py](../tools/stock_diff.py) 在电脑上核对板级代码依赖的硬件资料。输入是已应用机型覆盖层、保留 `__symbols__` 的合并 DTB。文件留在仓库外，工具只读，不访问手机。需要 Python 3.11 或更新版本、`dtc` 和项目的[构建依赖](../tools/setup.py)。

```sh
# 对照仓库记录
python3 tools/stock_diff.py /path/to/merged.dtb

# 直接对照两份本地 DTB，前一份为基线
python3 tools/stock_diff.py --base /path/to/old.dtb /path/to/new.dtb

# 不需要原厂文件的测试
python3 tools/check.py stock_diff board
```

默认基线由公共 SoC 设备树和 [stock.dtsi](../dts/stock.dtsi) 临时编译，避开 `madrid.dts` 后加的引脚和地址修正。指定 `--base` 时，基线必须覆盖[导入规则](../tools/stock.toml)的全部节点模式；待查版本可以缺项。

只有文件摘要命中 `stock.toml` 才标记 `SHA-256 verified`。其他版本显示 `unknown (unverified)`，可用 `--base-release` 和 `--release` 分别注明基线和待查版本，例如 `--release synthetic`。手填标签仍标记 `unverified`。对照不会改写版本配置、导入结果或板级表。

## 读结果

| 退出码 | 含义 |
| --- | --- |
| `0` | 所选属性一致。不能据此判断整份固件相同或其他版本可以启动。 |
| `1` | 有差异。按路径列出新增、缺失、改动或新增的重复引用。整个节点变化计一项。 |
| `2` | 无法完成比较。检查输入侧、重复节点或属性、冲突的 phandle、损坏的引用、文件或参数。 |

以下是**合成样本**中几种独立的诊断：

```text
/soc/supply: changed regulator-min-microvolt (used by /soc/touch@1, /soc/touch@2)
/soc/touch@2: missing node
/soc/touch@1: duplicate reference in clocks
candidate: /soc/touch@1: duplicate property goodix,max-x
```

工具沿用 [import_stock.py](../tools/import_stock.py) 的属性筛选和引用解析。引用按目标路径和参数顺序比较，单独重排 phandle 编号不会产生差异。供电和引脚变化会列出用到它们的外设。节点缺失指它退出了所选范围，也可能是引用它的外设发生了变化。属性值不写入报告。

范围限于导入的属性。`status`、没有导出属性的空节点、SoC 已提供的节点属性、规则排除的字段及未选中的外设均不参与。结构无效时先修复输入，再检查其余差异。分享结果前检查路径和标签，只公开必要结论。

## 已核对的版本

- **真实资料**：`OS4.0.37.0.XEOCNXM` 合并 DTB 的 SHA-256 匹配锁定值。对仓库基线和同一文件自比分别核对 2,349 项属性，均为 0 项差异。只验证了这一个原厂版本。
- **合成样本**：[测试](../tests/test_stock_diff.py) 在临时目录编译自造的小树和仓库公开的设备树，覆盖引用重新编号、目标和顺序变化、共享供电、引脚子节点、缺项、重复项和损坏输入。跨版本变化均为合成，未在手机上验证。
