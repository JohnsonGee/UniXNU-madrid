<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# 挂载系统卷（S4.1）

**iOS 27.0.1 的系统卷已经在 QEMU 虚拟板上以只读方式挂载为根卷（QEMU）。** 2027-01-02 在 Linux 上用 QEMU 10.0.13 运行，内核也是在 Linux 上编译的。挂载之后 XNU 检查卷的封印，原始镜像没有封印，所以内核按预期停在 `rootvp not authenticated after mounting`。这是 [S4](roadmap.md#m3-存储与系统启动) 的起点，用户态还没有启动过。

```text
QEMU 的 UFS ── VirtualUfs ── 请求队列 ── 分区表 ── MdrBlockDevice ── IOStorageFamily ── APFS ── 根卷
```

请求队列、[分区表、磁盘和块设备](storage.md)都是手机以后要用的同一份代码。只有最下面的控制器不同：手机的由 [StoragePort](links.md#存储) 启动，QEMU 的没有 PHY、供电和时钟，由 [VirtualUfs](../package/links/VirtualUfs.h) 启动。

## 本地复现

1. 从 IPSW 取出两个系统镜像并解密。文件名写在 `BuildManifest.plist` 的 `OS` 和 `Cryptex1,SystemOS` 两项。IPSW 里的镜像是 AEA 格式，[`ipsw fw aea`](https://github.com/blacktop/ipsw) 可以解密，要联网向 Apple 取密钥。[系统配置](../os-profiles/ios-27.0.1-24A446-v57ap/profile.toml)有 IPSW 的地址。

   | 镜像 | 解密后的字节数 | SHA-256 |
   | --- | ---: | --- |
   | `OS`，`043-70219-666.dmg` | 10,345,250,816 | `5f4750d97cb86cd21ab8b0243948edc7ce350bb95b01992c87b3ca0e0b2130c1` |
   | `SystemOS`，`043-69319-711.dmg` | 6,157,238,272 | `fc8357f0a5f9a93bca173712e803fcc915216196a61464059cf0f8c8f2beadb0` |

2. 做一张虚拟系统盘。[system_disk.py](../tools/system_disk.py) 写一份 GPT，把每个镜像原样放进一个分区，并列出里面的 APFS 卷。它只写新文件，全零的部分不占空间。内核只发布名字以 `ios_` 开头的分区。

   ```sh
   python3 tools/system_disk.py system.img ios_system=043-70219-666.dmg ios_cryptex=043-69319-711.dmg
   ```

   ```text
   ios_system: 2525696 blocks from block 256
     volume A2237493-68A2-454A-BC51-E8F295BE13DF Rave24A446.V57OS
   ios_cryptex: 1503232 blocks from block 2525952
     volume 1FF48D03-2062-45C0-BBAE-8E5634756B19 Rave24A446.V57SystemCryptex
   ```

3. 用 [K4](prelink-check.md) 的产物启动，指明哪个卷是根卷：

   ```sh
   python3 tools/kernel_boot.py kernel.macho --report k4/report.json --firmware build/uefi/MADRID_QEMU.fd \
     --disk system.img --root A2237493-68A2-454A-BC51-E8F295BE13DF
   ```

**Apple 的镜像和生成的盘都不能提交。** QEMU 以只读方式打开这张盘。需要 QEMU 10：Ubuntu 24.04 的 8.2.2 对 UFS 的部分查询回答错误，控制器启动不了。

## 怎样判定

`--root` 使 `kernel_boot.py` 依次等待下面五行，每一行都要在上一行之后，并且是同一个设备、同一个 UUID：

| 步骤 | 日志 | 缺少时的原因 |
| --- | --- | --- |
| 发布块设备 | `MdrVirtualStorage: published ios_system, 2525696 blocks of 4096 bytes, read-only` | `no disk was published` |
| 选择系统卷 | `Got boot device = IOService:/…/MdrBlockDevice/…/AppleAPFSContainer/Rave24A446.V57OS@1` | `no volume was selected` |
| 得到设备号 | `BSD root: disk2s1, major 14, minor 4` | `the volume got no device` |
| 只读挂载 | `handle_mount:893: disk2s1 vol-uuid: … flags: 0x1;`，最低位是只读标志 | `the volume was not mounted read-only` |
| 挂载完成 | `disk2s1 mount-complete volume Rave24A446.V57OS` | `the mount did not finish` |

五行齐全，并且之后没有崩溃，或者只崩溃在封印检查，才算通过。其他崩溃都算失败，并写明缺的是哪一步。

**APFS 报告损坏时一律失败，即使它随后挂载成功。** 最新的卷信息损坏时，APFS 会退回上一个检查点，挂载旧的状态，日志里只有一行 `Container corruption detected`。

## 坏镜像

2027-01-02 用同一个内核启动，每次只改一处：

| 改动 | 停在哪里 |
| --- | --- |
| 主分区列表的一个字节 | `no valid partition table, fault 4`（校验和不符），没有发布任何磁盘 |
| 容器超级块的一个字节 | 块设备发布，APFS 校验失败，没有选出系统卷 |
| 最新卷超级块的一个字节 | APFS 退回检查点 498 后仍能挂载，由上面的损坏判断拒绝 |
| `--root` 换成不存在的 UUID | 两个容器都正常，没有选出系统卷 |

第一、二、四种情况下内核等待根设备 60 秒，然后 `panic: Failed to mount root device`。

**APFS 只校验自己的元数据。** 改动文件内容所在的块，挂载时不会发现。整个卷要由 S4 认证。

## 内核里的改动

- **根卷的选择**：`/chosen/root-matching` 写明 `IOMedia` 和卷的 UUID，XNU 的 `IOFindBSDRoot` 读取它。只有虚拟板的设备树、并且给了 `--root` 时才写入。
- **虚拟控制器**：[MdrVirtualStorage](../package/iokit/VirtualStorage.cpp) 匹配虚拟板的 `virtual-storage` 节点，手机的设备树没有这个节点。UEFI 没有 PCI 驱动，所以由它设置控制器的寄存器地址。
- **块设备的父类**：`IOBlockStorageDevice` 属于 IOStorageFamily，组件里的那一份没有公开的符号，也不能在预链接之前引用。`MdrBlockDevice` 因此把 Apple 公开的 `IOBlockStorageDevice.cpp`（IOStorageFamily 337.100.1）编进内核，等组件加载之后再登记，挂在组件里的同名类下面。
- **组件**：镜像里多了 `IOStorageFamily`、`apfs` 和 `AppleEffaceableStorage`，配对表多了 52 项，见 [prelink-check.md](prelink-check.md#组件选择)。

父类与 V57AP 组件里的那一份逐项比较过：类的大小都是 144 字节，虚表都是 190 项，每一项的指针签名区分值相同。区分值由函数的完整类型名算出，所以次序和参数类型也一致。

## 还没有解决的

- **封印。** 见 [S4](roadmap.md#m3-存储与系统启动)。
- **真机的看门狗。** APFS 引用的 `AppleARMWatchdogTimer` [没有放进镜像](prelink-check.md#apfs-指向看门狗的指针)。虚拟机不会走到那里，手机会。
- **真机的存储。** 没有接触过手机的分区。
