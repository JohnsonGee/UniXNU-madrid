# 双系统安装设计（I1）

**现在还不能安装，也没有可安装的镜像。** 写好的有[安装前检查](#安装前检查i11)、[建立和核对文件的工具](#android-一侧的工具i16)和[启动一侧的核对](#范围表和切换凭据)，只在虚拟机里测过。写入 iOS 系统、装入启动入口和图形界面都还没有。依据是 Android 17、Linux 和高通引导程序的公开源码，以及在虚拟机里对文件系统的测试，没有在手机上验证过。手机的存储驱动目前只读，iOS 还不能写入闪存；写入只在[虚拟板的一次性磁盘](data-volume.md)上测过。

iOS 装在 Android 数据分区的一个大文件里。分区表不变，Android 始终是默认系统，卸载就是删除这个文件。

| | 大文件（采用） | 单独分区 |
| --- | --- | --- |
| 安装 | 不改分区表，不清空数据 | 要清空数据并改分区表 |
| 改错的后果 | 这个文件作废 | 两个系统都可能无法启动 |
| 卸载 | 删除文件 | 再改一次分区表 |
| 恢复出厂 | iOS 一起被清除 | iOS 可以保留 |
| 防止写到 Android 的数据 | 靠[范围表和切换凭据](#范围表和切换凭据) | 靠分区边界 |

## 使用流程

用户只需要选空间大小和点“切换到 iOS”。前提是 BL 已解锁并有 root；解锁 BL 本身会清空手机。

1. **安装。** 工具先做[安装前检查](#安装前检查i11)，不认识的组合一律停止。用户选大小，工具建立文件、写入系统，再逐块读回核对。
2. **切换。** 工具核对文件没有变化，装入启动入口，写下新的切换凭据，然后重启。UniXNU 验证通过才启动 iOS，否则回到 Android 并说明原因。
3. **切回。** 重启就回到 Android，工具随即恢复原厂 recovery。iOS 启动失败或卡住时，长按电源键也一样。
4. **系统更新。** 照常更新和安装 root，iOS 不需要额外操作。更新全部完成后才能再切换。
5. **卸载。** 删除文件，空间还给 Android。

## 文件

文件用 F2FS 的固定（pin）功能建立，系统整理空间时不会搬动它。F2FS 在 4 KiB 块下单个文件最大约 3.9 TiB，所以实际的限制是剩余空间。

- **给 Android 的预留**：取 `super` 分区大小和数据分区 15% 中较大的一个。前者与 [Android 的 DSU](https://android.googlesource.com/platform/system/gsid/+/refs/heads/android17-release/partition_installer.cpp) 相同，为系统更新留出空间；15% 是初始值，要按真机表现调整。
- **碎片**：空间按 section 分配，默认每个 2 MiB。最差时每个 section 单独成段，512 GiB 就有 262,144 段。范围表最多 524,288 段，可以覆盖 1 TiB，这时约 12 MiB。
- **空闲 section 不够**：F2FS 会自己边整理边分配，能成功，但慢得多。仍不够就提供更小的档位。
- **大小固定**：第一版装好后不能改，要改就重装 iOS。F2FS 允许在末尾追加，也允许按 section 截短，但 iOS 的卷要同步调整，这一步没有验证过。
- **不支持分区式（zoned）闪存**：那里只有一部分空间能放固定文件，遇到就停止。

## 范围表和切换凭据

文件位置和归属凭据分成两份，启动时一起核对。格式和拒绝条件见 [storage.md](storage.md#切换凭据s53)，启动一侧的代码（S5.3）和 [Android 一侧的工具](#android-一侧的工具i16)（I1.6）都已写好：

| | 范围表 | 切换凭据 |
| --- | --- | --- |
| 内容 | 文件占用的块，检查点在哪里结束 | 归属凭据，加上范围表的摘要 |
| 何时写 | 安装时一次 | 每次切换 |
| 何时失效 | 文件位置有任何变化，不能再用 | Android 再次写入数据分区，或系统更新 |
| 放在哪里 | 数据分区里的普通文件，切换时把副本和凭据放到一起 | 数据分区之外，位置由 I1.3 定 |

范围表可以长期使用。Android 的 DSU 和系统更新也把镜像放在 `/data/gsi` 的固定文件里，位置记录在 `/metadata`，重启后直接使用，见 [libfiemap](https://android.googlesource.com/platform/system/fs/fs_mgr/+/refs/heads/android17-release/libfiemap/README.md)。

UniXNU 读不懂加密的数据分区，所以启动时用的范围表和凭据都要放在外面。首选是写进[启动入口](#启动入口)的镜像，这样启动时不用再解析任何文件系统；`/metadata` 是备选，它可能放不下最差情况下约 12 MiB 的范围表。

凭据仍须每次更新。数据分区是加密的，UniXNU 读不懂其中的文件系统。文件如果已被删除，原来的块可能属于别的文件，照旧写入会破坏 Android 的数据。

切换时 Android 一侧依次：

1. 核对[系统更新已经全部完成](#双槽位和系统更新)，文件还是安装时的那一个、仍然固定，每一段的位置都与安装时相同。
2. 备份原厂 recovery，装入[启动入口](#启动入口)，读回核对。
3. 对 `/data` 调用 `F2FS_IOC_SHUTDOWN`，参数 `F2FS_GOING_DOWN_FULLSYNC`：写完所有数据，然后停止写入。Android 关机时[卸载 `/data` 失败](https://android.googlesource.com/platform/system/core/+/refs/heads/android17-release/init/reboot.cpp)也用它。
4. 再比较一次文件位置，计算归属凭据，写入切换凭据。这次调用还会在后台改写一次超级块，所以要等分区开头 2 秒内不再变化。
5. 用启动一侧的同一份代码打开一次，通过了才重启。

这样就不需要在卸载之后再运行程序。

**位置变了不能重新生成范围表。** 数据分区的加密层按磁盘位置加密，文件被搬动时会解密再重新加密，而 iOS 的内容没有经过这一层，搬动后就损坏了。工具遇到任何差别都要停止，并说明 iOS 的磁盘已经损坏。

## 双槽位和系统更新

**iOS 不占用槽位。** 它的磁盘在数据分区里，两个槽位共用。不能把 iOS 装进“没在用”的那个槽位：系统更新会写入它，而且更新合并完成后，Android 会把它[标为不可启动](https://android.googlesource.com/platform/system/update_engine/+/refs/heads/android17-release/aosp/cleanup_previous_update_action.cc)，它不是一套能用的备用系统。

| 阶段 | 会发生什么 | 能否切换到 iOS |
| --- | --- | --- |
| 安装更新 | 写入另一个槽位。`super` 放不下的临时文件建在 `/data/gsi/ota`，与 iOS 争用空间；空间不够时更新失败，iOS 的文件不受影响 | 不能 |
| 更新后第一次启动 | 数据分区暂时不提交改动，以便回滚 | 不能。此时 `F2FS_IOC_SHUTDOWN` 会失败，直接重启会丢掉更新后写入的全部数据 |
| 新系统启动失败 | 回到旧槽位，数据分区也回到更新前 | 回滚结束后可以。文件位置不变，凭据要重写 |
| 合并 | 系统分区有一部分还在数据分区里 | 不能 |
| 合并完成 | 不能再回滚到旧槽位 | 可以，启动入口装进当前槽位 |

工具在以下条件全部满足时才切换或安装，读不到任何一项都按不满足处理：

- 当前槽位就是下次启动的槽位，并且已标为启动成功。
- 合并状态为“无”，数据分区的改动已提交：`/proc/mounts` 里 `/data` 一行没有 `checkpoint=disable`。不能看属性 `vold.checkpoint_committed`，它只在真正提交过一次之后才有，平常启动时[不会设置](https://android.googlesource.com/platform/system/vold/+/refs/heads/android17-release/Checkpoint.cpp)。
- `misc` 分区里没有等待执行的 recovery 命令，例如恢复出厂。

更新后如果丢了 root，工具不能运行，也就不能切换，但 iOS 的文件还在。重新取得 root 后继续使用。

### 启动入口

首选当前槽位的 `recovery` 分区，只在切换期间占用，由 I1.3 在测试机上证明。

| 位置 | 已有的用途 | 结论 |
| --- | --- | --- |
| `recovery` | 只在进入 recovery 时使用 | **首选**。Android 的正常启动不经过它，常用 root 工具也不改它 |
| `boot` | Android 内核；[APatch](https://apatch.dev/install.html) 修改它 | 备选。入口出错时 Android 也启动不了 |
| `init_boot` | [Magisk](https://topjohnwu.github.io/Magisk/install.html) 和 [KernelSU](https://kernelsu.org/guide/installation.html) 修改它 | 不用 |
| `vendor_boot` | Android 启动必需的驱动和设备树 | 不用 |
| 从 Android 直接跳转 | 公共内核没有打开 `CONFIG_KEXEC` | 不用 |

- **用完就恢复。** 回到 Android 后，工具先把原厂 recovery 写回去。增量更新会[核对当前槽位各分区的原始内容](https://android.googlesource.com/platform/system/update_engine/+/refs/heads/android17-release/payload_consumer/partition_writer.cc)，改过的分区会使更新失败；恢复之后，更新不受 iOS 影响，平时的 recovery 也是原厂的。
- **只进入一次。** 切换时只设置“重启到 recovery”的重启原因，[高通公开的引导程序](https://git.codelinaro.org/clo/la/abl/tianocore/edk2/-/blob/2359bbec15c56101bb265d424c0efc55f838da30/QcomModulePkg/Application/LinuxLoader/LinuxLoader.c)读取后会清除它，下次启动就是 Android。不能用 `reboot recovery`：它还会把命令写进 `misc`，在命令清除之前，每次启动都进 recovery。
- **镜像不能出错。** 在同一份引导程序里，[镜像加载失败](https://git.codelinaro.org/clo/la/abl/tianocore/edk2/-/blob/2359bbec15c56101bb265d424c0efc55f838da30/QcomModulePkg/Library/avb/VerifiedBoot.c)会把当前槽位标为不可启动；另一个槽位也不能启动时，手机停在 fastboot，要用电脑恢复。自带内核的 recovery 如果用第 3 版或更新的镜像头，就会这样失败，因为它不加载 `vendor_boot`。现有的[临时启动镜像](phone-image.md)是第 4 版头，不能直接写进 `recovery`。所以镜像格式要先在测试机上证明，每次写入后都要读回核对。

小米 18 Pro Max 的引导程序不一定与公开源码相同。目前只核对过一点：`OS4.0.37.0.XEOCNXM` 的引导程序在镜像加载失败时[同样会改动启动槽](first-boot.md#加载失败会改动启动槽)。

## 加密

Android 11 起出厂的设备[必须启用元数据加密](https://source.android.com/docs/security/features/encryption/metadata)：F2FS 下面有一层 `dm-default-key`，加密所有没有用文件级加密的内容。

- 文件放在不使用文件级加密的目录里，否则 FIEMAP 会标出加密，范围表被拒绝。
- Android 一侧按范围表在底层分区上建立 `dm-linear` 映射来写入，不经过 `/data`。从 `/data` 直接读这个文件得到的是乱码。
- iOS 写下什么，闪存上就是什么，Android 的加密不保护它。安装时要告诉用户。

## 安装前检查（I1.1）

[`package/install`](../package/install/InstallCheck.h) 判断一台手机能不能装、最多给 iOS 多大。它在 Android 一侧运行，不进内核，也不写入任何东西。需要的数值由[工具](#android-一侧的工具i16)收集。

```sh
python3 tools/check.py install_check
```

| 检查 | 通过的条件 |
| --- | --- |
| 机型和版本 | `madrid`，`OS4.0.37.0.XEOCNXM`。只表示这个版本的公开信息和固件对照过，不表示 iOS 能启动 |
| 容量 | 256 GB、512 GB 或 1 TB，按全部逻辑单元相加 |
| 手机状态 | BL 已解锁，电量不低于 50%，[槽位和系统更新](#双槽位和系统更新)的条件全部满足 |
| 分区表 | 每个逻辑单元的[两份分区表](storage.md)都完好一致 |
| 分区 | `userdata`、`super`、`metadata`、`misc` 和两个槽位的 `vbmeta`、`boot`、`recovery` 各有且只有一个；两个槽位大小相同；`recovery` 放得下启动入口；`userdata` 与 Android 报告的大小一致 |
| 数据分区 | F2FS，支持固定文件，不是分区式闪存；加密层是从第 0 块开始的一层 `dm-default-key`；检查点在开头 32 MiB 以内 |
| 空间 | 扣除[给 Android 的预留](#文件)后，至少放得下最小的一档 |

读不到的项目都算不通过。结果列出全部问题，不只是第一个，界面可以一次说清楚。

档位暂定 64、128、256 和 512 GiB。结果里有两个数：

- **能装的大小**：剩余空间减去预留。
- **马上能装的大小**：空闲 segment 减去两份 F2FS 自留的 segment，再乘以 2 MiB。不超过它时，F2FS 不用先整理。

[测试](../tests/test_install_check.py)用合成的分区表和数值：三种容量、两个槽位、预留差一个字节、缺少或重复的分区、损坏的分区表、读取失败，以及每个条件单独不满足。空间算法另外用 Python 写了一遍来对照。50% 电量、15% 预留和各档大小都是初始值。手机的真实分区表没有读过，可能因为设计里没有想到的差别被拒绝。

## Android 一侧的工具（I1.6）

`mdr-install` 是一个命令行程序，由 root 运行。它只建立和核对文件，不写任何分区，也不重启。

| 命令 | 作用 |
| --- | --- |
| `check IMAGE` | [安装前检查](#安装前检查i11)，列出问题和能选的大小。`IMAGE` 是要装进 `recovery` 的镜像 |
| `create IMAGE GIB` | 在 `/data/unixnu` 建立固定文件，写范围表 |
| `verify` | 核对文件还是不是原来的那个，位置有没有变 |
| `switch IMAGE DIR` | 核对全部条件，停止数据分区的写入，把范围表和切换凭据放进 `DIR` |
| `remove` | 删除文件和范围表 |

**`switch` 之后必须马上重启。** 这时 `/data` 已经不能写入，Android 的程序会陆续出错。前面的检查有一项没通过，它就不会停止数据分区，Android 照常运行。

- **状态从哪里读**（[Android.c](../package/install/Android.c)）：槽位和合并状态问系统的 `IBootControl` 服务，再和内核启动参数里的槽位对照；正在安装的更新看 `/metadata/ota/state`；BL 状态读 `/proc/bootconfig`，不用属性，因为隐藏 root 的模块会改属性。分区表绕过缓存直接从闪存读，用的是启动一侧的同一份代码。
- **怎样认出原来的文件**：建立文件时，把范围表的摘要、inode 编号和代次写进文件的扩展属性 `trusted.unixnu`。别的文件即使放在同一个路径、复制了这个属性，也会被认出来。
- **不会重做范围表**：范围表只由 `create` 写一次。之后每次都按当时的位置重新算一份来比较，差一个字节就停止。
- **中途失败**：范围表最后才写。没有范围表的文件算没有建完，只能删除重来。

| `verify` 的结果 | 含义 |
| --- | --- |
| `kept` | 一切照旧 |
| `none`、`unfinished` | 没有安装，或者文件没有建完 |
| `gone`、`replaced` | 文件被删除，或者换成了别的文件，iOS 的磁盘已经丢失 |
| `moved` | 位置变了，iOS 的磁盘已经损坏 |
| `loose` | 文件不再固定，以后可能被搬动，不能使用 |

### 测试

```sh
python3 tools/check.py install_file
python3 tools/install_test.py bzImage --folder 新目录
```

第一条用合成的手机目录检查每一项状态的读取和两种记录的格式。第二条在 QEMU 里运行真实的程序，约 5 分钟。内核是 Android 公共内核 `android17-6.18` 的 x86_64 版本，选项见 [install_kernel.config](../tests/install_kernel.config)：在内核源码里先 `make tinyconfig`，用 `scripts/kconfig/merge_config.sh` 合并它，再 `make bzImage`。虚拟机有两个逻辑单元，分区和 256 GB 的手机相似，数据分区是 `dm-default-key` 上的 F2FS，要启动三次：

1. 建立 64 GiB 的文件并切换。之前把各种状态逐一改坏，每一种都被拒绝。然后启动一侧的代码用得到的范围表和凭据打开磁盘，按它给出的位置写入数据。
2. 再启动 Android，写入、删除和整理文件，再切换一次。旧凭据被拒绝，新凭据通过；iOS 一侧写的数据和 Android 的文件都没有变化。
3. 更新还没提交、文件不再固定、被改写到别处、被删除、被替换，都停止，范围表保持原样。

虚拟机里的 `getprop`、`service`、电量和系统更新状态是替身。**没有在手机上运行过，也没有用 Android 的 NDK 编译过。** 切换途中断电的模拟属于 [I1.2](roadmap.md#m7-安装更新与恢复)。

## 意外情况

| 情况 | 结果 | 处理 |
| --- | --- | --- |
| Android 被强制关机 | 文件位置不变，切换凭据失效 | 先进 Android，再自动继续切换 |
| iOS 被强制关机 | Android 没有运行过，切换凭据仍有效 | 默认回到 Android |
| 切换途中断电 | 不完整的凭据不会被接受 | 回到 Android，重新切换 |
| 系统更新未完成 | 切换可能丢失数据或进入另一个槽位 | [完成之前不能切换](#双槽位和系统更新) |
| 系统更新之后 | 文件还在，当前槽位变了，root 可能丢失 | 重新检查版本，只在支持的版本上切换 |
| 写入启动入口时断电 | recovery 暂时不能用，Android 正常启动 | 工具在下次启动后恢复原厂 recovery |
| **恢复出厂** | [数据分区和 `/metadata` 都被格式化](https://android.googlesource.com/platform/bootable/recovery/+/refs/heads/android17-release/install/wipe_data.cpp)，iOS 一起被清除 | 安装前说明，重置前先备份 iOS |
| 空间将满 | 文件不动，Android 变慢，更新可能装不下 | 安装时预留，低于预留时提醒 |
| 清理软件误删 | 不可修改标志使普通删除失败 | 切换前再核对一次 |

## 验证边界

2027-01-02 在 QEMU 里运行 Android 公共内核 `android17-6.18`（`76049d83755a`，6.18.39，x86_64）和 f2fs-tools 1.16.0。下表的测试程序是一次性的，不在仓库里；完整流程的测试在仓库里，见[工具的测试](#测试)。断电是直接终止虚拟机，没有模拟闪存自身缓存的丢失。

| 测试 | 结果 |
| --- | --- |
| 1,000 GiB 空盘，512 GiB 固定文件 | 成功，38 段，重新挂载后位置不变 |
| 每隔一个 section 空闲，5 GiB 固定文件 | 2,560 段，每段 2 MiB |
| 追加 1 GiB，再截短到 3 GiB | 原有位置不变；没有按 section 对齐的截短被拒绝 |
| 3 GiB 的 `dm-default-key` 盘，1 GiB 固定文件，写入到占用 98% 并持续整理，断电 5 次 | 每次重启后位置不变，抽查的 16,384 块全部正确 |
| 同一个文件从 `/data` 读 | 抽查的 16,384 块全部是乱码 |
| root 直接删除带不可修改标志的文件 | 被拒绝 |
| 没有固定的文件被 F2FS 整理 | 从 48 段变成 3 段，按新位置读出的 192 块全部错误 |
| `F2FS_IOC_SHUTDOWN` 之后继续写入、卸载、重启、`fsck.f2fs`、只读挂载 | 分区开头 32 MiB 的摘要不变 |
| 之后可写挂载再卸载 | 摘要改变，旧凭据会被拒绝 |
| 以 `checkpoint=disable` 挂载（更新后第一次启动的状态），写入并新建 534 MiB 固定文件，然后断电 | 新写入的内容全部消失，已删除的旧文件恢复；iOS 文件的位置和抽查的 16,384 块不变 |
| 同一状态下新建超过剩余空间的固定文件 | 被拒绝，iOS 文件不变 |
| 同一状态下调用 `F2FS_IOC_SHUTDOWN` 再重启 | 调用失败，之前写入的文件丢失；先提交再调用则成功，文件保留 |
| 6 GiB 盘，用过一段时间后，按“马上能装的大小”建立固定文件 | 5,708 MiB，成功，F2FS 没有整理 |
| 4 GiB 盘，用过的部分每隔 1 MiB 空闲，按“能装的大小”建立固定文件 | 1,486 MiB，成功，9.0 秒，F2FS 搬动了 172,778 块；先整理再建立是 1.4 秒 |

还要在手机上用只读方式核实：

- 数据分区是 F2FS，支持固定文件，不是分区式闪存。
- 加密层是 `dm-default-key`，从数据分区的第 0 块开始。
- `/metadata` 的文件系统和剩余空间。UniXNU 要能读其中的一个文件。
- 空闲 section 的数量和 `super` 的大小。
- 两个槽位都有单独的 `recovery` 分区，大小放得下启动入口；系统更新使用 Virtual A/B，能读出上面的各项更新状态。
- 小米的清理、备份和系统更新是否会动这个文件。

“始终回到 Android”目前只是设计要求，启动入口由 [I1.3](roadmap.md#m7-安装更新与恢复) 在测试机上证明。写入 `recovery` 是刷写操作，第一次测试要单独取得手机主人的同意。
