# 核对本地系统组件和固件（F3）

[firmware_inputs.py](../tools/firmware_inputs.py) 只用 Python 3.11 以上的标准库。它只读本机文件，向标准输出写报告，不下载 IPSW、不连接设备，也不安装模块或生成镜像。原厂文件留在仓库外。

```sh
python3 tools/firmware_inputs.py
python3 tools/firmware_inputs.py --stock /path/to/stock
python3 tools/firmware_inputs.py --apple /path/to/extracted-ipsw
python3 tools/firmware_inputs.py --stock /path/to/stock --apple /path/to/extracted-ipsw --json
```

无参数时只列清单，每行状态为 `not-checked`。指定目录后只检查选中的组，逐项列出来源、功能、预期 SHA-256 和结果。`--json` 保留相同信息。文件名和摘要取自公开配置；报告不输出本机目录、私有清单中的路径、实测摘要或文件内容。

其他固件和参数在官方包的哪里，见[官方包里有什么](vendor-parts.md)。

## 目录里要有什么

| 组 | 来源与文件 | 缺失或不匹配的影响 |
| --- | --- | --- |
| `--stock` | 小米 `OS4.0.37.0.XEOCNXM` 的 boot 和 dtbo 合并出的 `merged-0.dtb` | 不能复核板级数据导入或重建原厂充电参数 |
| `--stock` | 同版 vendor_boot 的 `16K` 段中的 40 个 `modules/*.ko` | 不能安装和模拟整套原厂充电策略；[电量上报](charging.md)可以单独开发 |
| `--apple` | iPhone18,3，iOS 27.0.1，24A446，V57AP 的 `KernelCache` | 缺少核对 IOHIDFamily 接口和预链接内核所用的系统组件 |
| `--apple` | 同一 IPSW 的 `DeviceTree` | 缺少生成启动用 Apple 设备树的输入 |
| `--apple` | `StaticTrustCache`、`Cryptex1,SystemTrustCache` | 分别影响系统程序和系统 cryptex 的信任检查 |

`--stock` 按[文件清单](../proprietary-files.txt)查找完整设备树和 `modules` 子目录，只读 [charging.json](../data/charging.json) 点名的模块。完整树的摘要来自 [stock.toml](../tools/stock.toml)；`charging.json` 的 `tree_sha256` 仅适用于[裁剪后的充电树](../tools/charging_tree.py)。本工具不裁剪树、不解析或执行模块。编译板级静态库及运行公开测试无需这些私有文件。

`--apple` 指向已解包的目录，根目录要有 `BuildManifest.plist`，四个组件按清单的 `Manifest → 组件名 → Info → Path` 保留原相对位置和字节。[board.toml](../board.toml) 选择[系统配置](../os-profiles/ios-27.0.1-24A446-v57ap/profile.toml)。工具核对产品、系统版本、构建号、设备类别、芯片和板号。同一目标有多条记录时按下面的规则选择，其余记录里每个组件的路径须一致。已固定文件名的组件还须同名。仅接受普通文件，拒绝绝对路径、上级目录和路径中的链接。

V57AP 的清单有五条记录：用户版的抹除安装和升级安装、两条对应的研究版，以及恢复系统。研究版用另一个内核，恢复系统用另一份信任缓存。工具只按清单自己的标签去掉两类：

- `Variant` 以 `Research ` 开头，且 `VariantContents.InstalledKernelCache` 为 `Research`。只有一个标签符合时保留该记录。
- 自身没有 `RecoveryVariant`，而且它的 `Variant` 被某条用户版记录的 `RecoveryVariant` 指名。

未知的记录一律保留，路径冲突时仍报 `ambiguous-component`。

## 如何看结果

| 状态 | 含义 |
| --- | --- |
| `verified` | 文件 SHA-256 与公开配置一致。只证明文件字节相符。 |
| `unpinned` | 文件可读且非空，公开配置未固定摘要。目前两份信任缓存都属此类；本机清单中的 `Digest` 不能代替公开摘要。 |
| `sha256-mismatch`、`empty` | 摘要不符或空文件。仅凭摘要差异无法区分错版和损坏。 |
| `wrong-version`、`wrong-device` | Apple 清单中的版本、构建号或目标设备不符，整组拒绝。 |
| `missing-manifest`、`invalid-manifest`、`unreadable-manifest` | Apple 清单缺失、格式异常、超过 32 MiB 或无法读取。 |
| `missing-component`、`ambiguous-component`、`wrong-component` | 清单漏项或只有研究版、多条记录不一致、组件文件名不符。 |
| `missing`、`unreadable`、`unsafe-path` | 缺文件、无法读取或路径不安全。 |

退出码 `0` 表示列清单完成或选中组全部 `verified`；`1` 表示有未通过项（含 `unpinned`）；`2` 表示参数或公开配置有误。**当前 Apple 组即使文件齐全也不能全部通过。** 没有固定摘要时，工具不能判断非空文件是否损坏。报告不能证明系统签名、内核接口或真机启动通过。

## 复测

```sh
python3 tools/check.py firmware_inputs
```

测试使用公开配置和临时生成的文件，覆盖版本与机型不符、缺项、损坏、未固定摘要、路径越界和报告脱敏。Windows 主机另用上述小米版本的本地原件核对过完整树和 40 个模块，41 项摘要一致。Apple 侧用真实的 V57AP 清单和 `KernelCache` 核对过选择规则与摘要，状态为 `verified`；设备树和两份信任缓存只测过合成文件。
