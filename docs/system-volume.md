<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# 系统卷和用户态（S4.1、S4）

**iOS 27.0.1 自己的 `launchd` 已经在 QEMU 虚拟板上启动（QEMU）。** 2027-01-02 在 Linux 上用 QEMU 10.0.13 运行，内核也是在 Linux 上编译的：

1. 系统卷以只读方式挂载为根卷（S4.1）。
2. 每个读出的块都与[摘要树](#认证系统卷s4)比较，XNU 因此接受这个卷，再把 SystemOS 叠加在上面（S4）。
3. 原厂的 `/sbin/launchd` 启动，依次执行开机任务，包括文件系统检查、挂载、数据保护和 FIPS 自检。
4. 有了[数据卷](data-volume.md)，它走完全部开机任务，最后一项是 `init-exclavekit`，然后开始[启动系统服务](#开机任务之后)。没有数据卷时停在要写时区数据的 `tzinit`。

```text
QEMU 的 UFS ── VirtualUfs ── 请求队列 ── 分区表 ── 摘要树 ── MdrBlockDevice ── IOStorageFamily ── APFS ── 根卷
```

请求队列、[分区表、磁盘和块设备](storage.md)、摘要树都是手机以后要用的同一份代码。只有最下面的控制器不同：手机的由 [StoragePort](links.md#存储) 启动，QEMU 的没有 PHY、供电和时钟，由 [VirtualUfs](../package/links/VirtualUfs.h) 启动。

## 本地复现

1. 从 IPSW 取出两个系统镜像并解密。文件名写在 `BuildManifest.plist` 的 `OS` 和 `Cryptex1,SystemOS` 两项。IPSW 里的镜像是 AEA 格式，[`ipsw fw aea`](https://github.com/blacktop/ipsw) 可以解密，要联网向 Apple 取密钥。[系统配置](../os-profiles/ios-27.0.1-24A446-v57ap/profile.toml)有 IPSW 的地址。

   | 镜像 | 解密后的字节数 | SHA-256 |
   | --- | ---: | --- |
   | `OS`，`043-70219-666.dmg` | 10,345,250,816 | `5f4750d97cb86cd21ab8b0243948edc7ce350bb95b01992c87b3ca0e0b2130c1` |
   | `SystemOS`，`043-69319-711.dmg` | 6,157,238,272 | `fc8357f0a5f9a93bca173712e803fcc915216196a61464059cf0f8c8f2beadb0` |

2. 做一张虚拟系统盘。[system_disk.py](../tools/system_disk.py) 写一份 GPT，把每个镜像原样放进一个分区，并列出里面的 APFS 卷。它只写新文件，全零的部分不占空间。内核只发布名字以 `ios_` 开头的分区。`--roots` 为每个镜像另加一个放[摘要树](#认证系统卷s4)的分区，并把树根写进 `roots.json`。

   ```sh
   python3 tools/system_disk.py system.img ios_system=043-70219-666.dmg ios_cryptex=043-69319-711.dmg \
     --roots roots.json
   ```

   ```text
   ios_system: 2525696 blocks from block 256
     volume A2237493-68A2-454A-BC51-E8F295BE13DF Rave24A446.V57OS
   ios_cryptex: 1503232 blocks from block 2525952
     volume 1FF48D03-2062-45C0-BBAE-8E5634756B19 Rave24A446.V57SystemCryptex
   ios_system.tree: 19890 blocks from block 4029184
   ios_cryptex.tree: 11837 blocks from block 4049152
   ```

3. 从同一个 IPSW 取出两个镜像的信任缓存，它们在 `Firmware` 目录，名字是镜像名加 `.trustcache`。用 UniXNU 的脚本合在一起，**`OS` 的必须在前面**，XNU 把第一份当作系统自带的：

   ```sh
   python3 ../UniXNU/scripts/bundle-ipsw-trust.py trust.bundle \
     043-70219-666.dmg.aea.trustcache 043-69319-711.dmg.aea.trustcache
   ```

   第一份有 3,825 项，第二份有 131 项。信任缓存列出 Apple 放进系统的程序，缺少时内核拒绝执行 `launchd`。

4. 做一张[数据盘](data-volume.md#介质布局)，里面是新的数据卷：

   ```sh
   python3 tools/data_volume.py data.img 128 system.img
   ```

5. 用 [K4](prelink-check.md) 的产物启动，指明哪个卷是根卷：

   ```sh
   python3 tools/kernel_boot.py kernel.macho --report k4/report.json --firmware build/uefi/MADRID_QEMU.fd \
     --disk system.img --root A2237493-68A2-454A-BC51-E8F295BE13DF --roots roots.json \
     --trust-cache trust.bundle --data data.img
   ```

   约一分钟后走完开机任务。`--roots` 和 `--data` 要一起给；都不给时只检查挂载，也就是 S4.1。

**Apple 的镜像、信任缓存和生成的盘都不能提交。** QEMU 以只读方式打开系统盘，启动时只会改动数据盘。需要 QEMU 10：Ubuntu 24.04 的 8.2.2 对 UFS 的部分查询回答错误，控制器启动不了。

## 认证系统卷（S4）

XNU 只从认证过的卷启动。iPhone 上这由 Apple 的封印完成，恢复系统时才写进卷里，IPSW 的镜像没有。这里用自己的办法代替：**内核读出的每个块都先与事先算好的摘要比较，不符就不交出去。** 做法与 Android 的 dm-verity 相同。

```text
数据分区 ios_system        每 4096 字节一块
摘要分区 ios_system.tree   第一层：每个数据块的 SHA-256，128 个放满一块
                           第二层：第一层每一块的 SHA-256
                           ……直到只剩一块
树根（40 字节）            数据分区的块数（8 字节，小端）+ 最后那一块的 SHA-256
```

- **树根不从磁盘读。** 它由启动载荷写进设备树的 `/chosen/ios_system.tree`。磁盘上的数据和摘要怎样一起改，都对不上树根。
- **第一次不符之后整张盘关闭。** 后面的读取全部失败，APFS 因此不能退回旧的状态继续用。日志写出分区名和块号。
- **给了树根却没有摘要分区、块数不符或树根长度不对**，磁盘不发布。没有给树根时照常发布，但 XNU 不接受它作根卷。
- **缓存 256 块摘要**，约 1 MiB，顺序读取时每 128 个数据块多读一块。

[HashTree](../package/links/HashTree.h) 读取和比较，[MdrBlockDevice](../package/iokit/MdrBlockDevice.cpp) 在 XNU 询问时从卷向下找到自己的设备再回答。UniXNU 的补丁在根卷挂载之后、SystemOS 挂载前后、执行 `launchd` 之前，以及计算这次启动的标识时询问。几张盘几乎同时出现，内核最多等 SystemOS 30 秒。对应的[内核选项](../configs/madrid_defconfig)是 `XNU_OWNER_*` 和 `XNU_SOURCE_STORAGE`，两个卷的 UUID 写在[系统配置](../os-profiles/ios-27.0.1-24A446-v57ap/profile.toml)的 `[root]`。

**它能证明什么，不能证明什么：**

- 能证明读到的内容与做盘时的镜像逐字节相同。
- 不能证明镜像来自 Apple。这要靠 IPSW 的来源和上表的 SHA-256。
- 树根的可信程度等于启动载荷的可信程度。BL 已解锁的手机上，能换启动镜像的人也能换树根。
- 执行程序另由 AMFI 和信任缓存检查，这里没有关闭任何检查。AMFI 在日志里说启动约束只记录、不强制。

```sh
python3 tools/check.py hash_tree block_device virtual_storage
```

[测试](../tests/test_hash_tree.py)用 Python 做树，用 C 代码读取：任意改动一位、互换两个块、换树根、摘要读取失败和链路断开都有对应的结果。`block_device` 用模拟的 IOKit 检查三个询问，包括两个卷重名、没有树的盘和读到改动之后的情况。

## 怎样判定

### 挂载（S4.1）

`--root` 使 `kernel_boot.py` 依次等待下面五行，每一行都要在上一行之后，并且是同一个设备、同一个 UUID：

| 步骤 | 日志 | 缺少时的原因 |
| --- | --- | --- |
| 发布块设备 | `MdrVirtualStorage: published ios_system, 2525696 blocks of 4096 bytes, read-only` | `no disk was published` |
| 选择系统卷 | `Got boot device = IOService:/…/MdrBlockDevice/…/AppleAPFSContainer/Rave24A446.V57OS@1` | `no volume was selected` |
| 得到设备号 | `BSD root: disk2s1, major 14, minor 4` | `the volume got no device` |
| 挂载 | `handle_mount:893: disk2s1 vol-uuid: …`，是 `--root` 的 UUID | `the volume was not mounted` |
| 挂载完成 | `disk2s1 mount-complete volume Rave24A446.V57OS` | `the mount did not finish` |

挂载是否只读，看的是第一行：磁盘以 `read-only` 发布，写请求不会到达芯片。启动 `launchd` 之前，XNU 还会自己检查根卷和 SystemOS 是只读的、数据卷不是。`handle_mount` 那一行的 `flags: 0x1` 表示卷没有加密，与只读无关。

五行齐全，并且之后没有崩溃，或者只停在 `rootvp not authenticated after mounting`，才算通过。其他崩溃都算失败，并写明缺的是哪一步。

**APFS 报告损坏时一律失败，即使它随后挂载成功。** 最新的卷信息损坏时，APFS 会退回上一个检查点，挂载旧的状态，日志里只有一行 `Container corruption detected`。

### 认证和 `launchd`（S4）

再给 `--roots` 和 `--data` 时，后面还要依次有：

| 步骤 | 日志 | 缺少时的原因 |
| --- | --- | --- |
| 根卷通过认证 | `MdrBlockDevice: the volume on device 14,4 is authenticated`，设备号与根卷相同 | `the volume was not authenticated` |
| 挂载 SystemOS | `handle_mount:893: disk3s1 …`，不是根卷的设备 | `SystemOS was not mounted` |
| 挂载完成 | `disk3s1 mount-complete volume Rave24A446.V57SystemCryptex` | `the mount of SystemOS did not finish` |
| SystemOS 通过认证 | 另一个设备号的 `… is authenticated` | `SystemOS was not authenticated` |
| 挂载数据卷 | `handle_mount:893: disk4s1 vol-uuid: …`，是[固定的 UUID](data-volume.md#数据卷从哪里来) | `the volume for data was not mounted` |
| 挂载完成 | `disk4s1 mount-complete volume Data` | `the mount of the volume for data did not finish` |
| 装入 `launchd` | `load_init_program: attempting to load /sbin/launchd` | `XNU did not load launchd` |
| `launchd` 运行 | `com.apple.xpc.launchd\|… Darwin Bootstrapper Version 7.0.0` | `launchd wrote nothing` |
| 开机任务走完 | `(init-exclavekit) … Doing boot task`，最后一项 | `launchd did not get to its last boot task` |
| 早期启动完成 | `com.apple.xpc.launchd\|… Early boot complete.` | `launchd did not finish the early boot` |
| 启动第一个服务 | `xpcproxy[28] triggered unnest of range …`，每个服务都从 `xpcproxy` 开始 | `launchd started no service` |

之后还要观察 45 秒（`--settle`）。**这里没有预期的崩溃**，`launchd` 退出或内核崩溃都算失败。任何 `does not match its tree` 也算失败，不论出现在什么时候。

## 开机任务之后

最后一项开机任务之后，`launchd` 写出 `Early boot complete. Continuing system boot.`，开始启动系统服务。2027-01-02 在 Linux 上用 1 GiB 的数据卷又运行了 7 分钟，`launchd` 没有退出，内核没有崩溃。它自己的日志在数据卷的 `log/com.apple.xpc.launchd/launchd.log`，停机后读出，有 52 种服务启动成功，包括 `SpringBoard`、`backboardd`、`logd`、`configd` 和 `usermanagerd`。

这段时间里只有四种服务退出：

- `SpringBoard` 退出三次，每次都是断言失败后自己中止。在另一次运行里用调试接口停住，看到了原因：FrontBoardServices 的 `FBSDisplayMonitor.m` 要求 `[displays count] > 0`，而虚拟板当时没有显示屏。[现在有了](virtual-display.md)，`SpringBoard` 不再因此退出。
- `watchdogd` 和 `mtmergeprops` 以 0 退出，`iomfb_fdr_loader` 以 1 退出，没有再查。

**其余服务只是没有退出，不说明它们能工作。** 虚拟板没有 GPU 和触控，当时也没有屏幕。128 MiB 的数据卷几分钟后只剩约 6 MiB，观察更久时要用更大的卷。

走到这里之前修了三处，下面两节各讲一处，第三处是[数据卷里缺少的目录](data-volume.md#数据卷从哪里来)。

### 内核缺少的系统参数

`launchd` 曾经在最后一项开机任务之后自己以 `SIGABRT` 退出，日志没有原因。在它退出的那一刻用 QEMU 的调试接口停住，沿用户态的调用链找到了起点：`libsystem_darwin` 的 `os_lockdown_mode_enabled()` 读取系统参数 `security.mac.lockdown_mode_state_public`，读不到就中止程序。iOS 27.0.1 的内核有这一项，我们编译的公开 XNU 源码没有。

[补丁](../patches/xnu/lockdown-mode-public-state.patch)补上它，值与已有的 `lockdown_mode_state` 相同，即 NVRAM 有没有打开“锁定模式”。iOS 还会拒绝一部分程序读取，这里不拒绝。**手机用同一份内核，会停在同一个地方**，所以这不是虚拟板专用的改动。

[sysctls.py](../tools/sysctls.py) 比较两个内核的全部系统参数，不需要符号：

```sh
python3 tools/sysctls.py kernelcache.decompressed kernel.macho
```

iOS 27.0.1 的内核有 2,232 项，补上这一项之后还有 310 项我们没有。在 SystemOS 的共享库里能找到其中 71 项的名字，多数属于网络拥塞控制、性能计数和耗电统计。每个程序都要装入的 `/usr/lib/system` 里只剩一项，是调试选项 `vm.debug_range_enabled`。`CoreTime` 还会读取 `kern.monotonicclock_usecs`。程序读不到其余各项时怎样处理，没有逐个检查；共享库以外的程序和运行时拼出的名字也没有查。缺少会让程序中止的参数时，工具的退出码是 1。

### 启动参数的结构

`launchd` 用 `posix_spawn` 启动每个服务，同时交给内核一块参数 `_posix_spawnattr`，里面有进程类型、内存上限和重启间隔等。内核按固定的偏移读取它，而 iOS 27.0.1 的系统库用的结构比公开的 XNU 源码多 8 字节：`psa_sec_flags` 从 16 位变成 32 位，后面又多了 1 字节，用途未知。

因此内核把后面的每一项都读错了位置。`launchd` 写入的重启间隔，`SpringBoard` 是 5 秒，多数服务是默认的 10 秒，被当成进程最多可以有几个工作循环（workloop，`libdispatch` 用来排队的内核对象）。DEVELOPMENT 配置的内核会执行这个上限，超过就以 `SIGKILL` 结束进程，日志里的发送者是进程自己。

[补丁](../patches/xnu/spawn-attributes-of-ios-27.patch)把结构改成 iOS 27.0.1 的样子。依据是 `libsystem_kernel` 里逐项写入的代码，以及 iOS 内核自己的 `posix_spawn`：它复制 200 字节，我们的源码原来复制 192 字节。端口、身份等单独传递的结构，大小逐项相同，没有改。**手机用同一份内核，也需要这个改动。**

## 坏镜像

2027-01-02 用同一个内核启动，每次只改一处。只挂载、没有摘要树时：

| 改动 | 停在哪里 |
| --- | --- |
| 主分区列表的一个字节 | `no valid partition table, fault 4`（校验和不符），没有发布任何磁盘 |
| 容器超级块的一个字节 | 块设备发布，APFS 校验失败，没有选出系统卷 |
| 最新卷超级块的一个字节 | APFS 退回检查点 498 后仍能挂载，由上面的损坏判断拒绝 |
| `--root` 换成不存在的 UUID | 两个容器都正常，没有选出系统卷 |

第一、二、四种情况下内核等待根设备 60 秒，然后 `panic: Failed to mount root device`。

**APFS 只校验自己的元数据。** 改动文件内容所在的块，挂载时不会发现，所以需要摘要树。

带摘要树时，同一天的结果：

| 改动 | 停在哪里 |
| --- | --- |
| 最新卷超级块的一个字节 | `ios_system does not match its tree, block 65536`，没有退回旧的检查点，卷没有挂载 |
| dyld 缓存的一个字节，APFS 不校验 | `ios_cryptex does not match its tree, block 134547` |
| 摘要分区里这个块的摘要 | 同上 |
| SystemOS 的树根 | `ios_cryptex does not match its tree, block 0` |
| 没有 SystemOS 的树根 | 根卷通过认证，挂载 SystemOS 时 `panic: offline owner SystemOS mount failed: 80` |
| 两个树根都不给 | 与 S4.1 相同，`rootvp not authenticated after mounting` |
| 没有信任缓存 | 两个卷都通过认证，`launchd` 被终止：`unexpected SIGKILL of launchd`，原因是代码签名 |

## 内核里的改动

- **根卷的选择**：`/chosen/root-matching` 写明 `IOMedia` 和卷的 UUID，XNU 的 `IOFindBSDRoot` 读取它。只有虚拟板的设备树、并且给了 `--root` 时才写入。
- **虚拟控制器**：[MdrVirtualStorage](../package/iokit/VirtualStorage.cpp) 匹配虚拟板的 `virtual-storage` 节点，手机的设备树没有这个节点。UEFI 没有 PCI 驱动，所以由它设置控制器的寄存器地址。
- **块设备的父类**：`IOBlockStorageDevice` 属于 IOStorageFamily，组件里的那一份没有公开的符号，也不能在预链接之前引用。`MdrBlockDevice` 因此把 Apple 公开的 `IOBlockStorageDevice.cpp`（IOStorageFamily 337.100.1）编进内核，等组件加载之后再登记，挂在组件里的同名类下面。
- **组件**：挂载需要 `IOStorageFamily`、`apfs` 和 `AppleEffaceableStorage`。`launchd` 还需要 `sandbox`、`AppleMatch` 和解压程序文件的 `AppleFSCompressionTypeZlib`，并让 AMFI 保留自己的匹配条件。见 [prelink-check.md](prelink-check.md#组件选择)。

父类与 V57AP 组件里的那一份逐项比较过：类的大小都是 144 字节，虚表都是 190 项，每一项的指针签名区分值相同。区分值由函数的完整类型名算出，所以次序和参数类型也一致。

## 还没有解决的

- **系统服务能不能工作。** 见[开机任务之后](#开机任务之后)。没有退出的服务还没有逐个检查，`SpringBoard` 走到哪里见[虚拟板的显示屏](virtual-display.md#走到了哪里)。在测试机上启动属于 [S6](roadmap.md#m3-存储与系统启动)。
- **树根放进手机的启动镜像。** 现在只有虚拟板的设备树带树根，由 `kernel_boot.py` 写入。
- **正式的 macOS 内核启动 `launchd`。** 工作流没有 Apple 的镜像，只用 `newfs_apfs` 自造的卷。S4.1 的挂载和拒绝坏盘[已经在那里通过](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53234324064/job/164854577132)；S4 在那里只检查认证和拒绝，[同样通过](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53239154791/job/164870106094)，但走不到 `launchd`。
- **真机的看门狗。** APFS 引用的 `AppleARMWatchdogTimer` [没有放进镜像](prelink-check.md#apfs-指向看门狗的指针)。虚拟机不会走到那里，手机会。
- **真机的存储。** 没有接触过手机的分区。
