<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# 数据卷和断电（S5）

**iOS 27.0.1 在 QEMU 虚拟板上以读写方式挂载了自己的数据卷，原厂的 `launchd` 因此走完全部开机任务（QEMU）。** 数据卷在一张一次性的虚拟磁盘上。写入时随机断电、把卷写满、再重新启动，已经确认落盘的数据一份不少，卷以外的块没有变化。

```text
launchd、APFS ── IOStorageFamily ── MdrBlockDevice ── 磁盘（解锁后可写）── 请求队列 ── QEMU 的 UFS，第 1 个逻辑单元
```

> [!IMPORTANT]
> **手机的存储仍然只读。** 写入要经过两道锁：请求队列的主人允许写，磁盘的主人再解锁。只有[虚拟板的控制器](../package/links/VirtualUfs.c)和[虚拟存储](../package/iokit/VirtualStorage.cpp)这样做，[测试](../tests/test_storage_disk.py)检查整个 `package/` 里没有别处。`[userdata]` 也没有设置。

## 介质布局

[data_volume.py](../tools/data_volume.py) 生成这张盘，GPT 格式，每块 4096 字节。卷的前后紧挨着放两段已知内容，越界一块就会被发现：

| 分区 | 第一块 | 大小 | 内容 | 内核能否写 |
| --- | ---: | --- | --- | --- |
| `before` | 256 | 1 MiB | 每块都不同的图案 | 否，不发布 |
| `ios_data` | 512 | 自选，64 MiB 到 2 TiB，测试用 128 MiB | APFS 数据卷 | 是 |
| `after` | 紧接着 | 1 MiB | 每块都不同的图案 | 否，不发布 |
| `mdr_marks` | 紧接着 | 1 MiB | 第一块记录测试做到第几轮 | 只有测试写第一块 |

```sh
python3 tools/data_volume.py data.img 128 system.img     # 大小以 MiB 计，system.img 是虚拟系统盘
```

系统盘和数据盘是两个逻辑单元。系统盘由 QEMU 以只读方式打开，内核也只解锁名为 `ios_data` 的磁盘。[带摘要树的磁盘](system-volume.md#认证系统卷s4)不能解锁。

### 数据卷从哪里来

iOS 的恢复程序在 iPhone 上建立数据卷，IPSW 里没有现成的。[apfs.py](../tools/apfs.py) 按 Apple 公开的《Apple File System Reference》写出一个新的 APFS 容器，再放进系统卷 `/private/var` 里的全部内容，也就是新数据卷应有的目录、权限和扩展属性。同样的输入得到逐字节相同的输出。

系统卷的 `/private/var` 里没有 `keybags`，启动时也没有程序建立它，所以 `data_volume.py` 再加上这个空目录，权限是 root 的 `0700`。用户管理服务 `usermanagerd` 把用户清单写在里面，缺少它时每次启动都会中止。

写法有三点不在公开资料里，是 XNU 拒绝挂载后才知道的：

- **空闲队列的节点上限**必须正好是 APFS 按容器大小算出的数，否则报告空间管理器损坏。
- **不能标为“数据”卷。** iOS 要求带这个标记的卷加密，否则内核崩溃：`unencrypted data volume is not allowed`。加密需要安全隔区，虚拟板没有，所以这个卷没有角色标记。
- **卷的已分配块数**只算文件内容，不算元数据。

内核按 UUID 找数据卷，写在 [madrid_defconfig](../configs/madrid_defconfig) 的 `CONFIG_XNU_OWNER_DATA_VOLUME_UUID`。系统卷挂载之后、`launchd` 启动之前，它被挂载到 `/private/var`。没有找到可写的卷时，内核等待 30 秒，然后崩溃：`offline scratch Data mount failed: 2`。

## 什么算已经落盘

UFS 芯片有自己的缓存，写入完成不等于断电后还在。[StorageQueue](../package/links/StorageQueue.h) 有三种写相关的请求，一次一个：

| 请求 | 返回成功后 |
| --- | --- |
| 写入 | 芯片收到了。断电后可能在，也可能不在 |
| 写入并要求落盘（FUA） | 这些块断电后还在 |
| 清空缓存 | 之前写入这个逻辑单元的内容都在 |

- **写到一半失败时**，只报告确认收到的字节数，后面的块可能写了也可能没写。
- **芯片自己复位过，而缓存里还有没落盘的内容时**，整条链路关闭。APFS 因此不会在丢了数据的磁盘上继续写。
- APFS 的 `F_FULLFSYNC` 最终变成“清空缓存”。QEMU 的记录里每次都能看到。

## 断电测试

内核里的[测试](../package/links/DataTest.h)在真正的 APFS 上写文件，一轮接一轮。每轮追加一条日志、新建一个最大 256 KiB 的文件、清空 16 轮以前的文件、改写一个文件中间的 4 块，再逐个 `F_FULLFSYNC`，最后把轮数写进卷外的 `mdr_marks`。**轮数就是承诺**：断电后，这一轮以前的内容都必须能逐字节读回。

[data_test.py](../tools/data_test.py) 在一条命令里做完这些事：

1. 从新盘启动，做 40 轮，再把卷写满，检查，继续写一轮，释放空间，再写再查。QEMU 的 `blklogwrites` 记下每个写请求。
2. 每个请求都必须落在 `ios_data` 或 `mdr_marks` 的第一块里。把记录重放到新盘上，要与最后的盘逐字节相同，所以记录没有遗漏，`before` 和 `after` 也没有变。
3. 按记录生成断电后的盘。断电点一半随机选，一半选在两次清空缓存之间。缓存里没落盘的块各自随机保留任一版本，或者全部丢失，也会打乱次序。用我们自己的 APFS 读取代码打开每一张盘，核对到最后确认的那一轮。
4. 从其中一些盘重新启动 XNU。它必须找到同样的内容，再写 5 轮，期间再断电。
5. 最后一张盘交给 `launchd`，走完开机任务并启动第一个服务。再把卷写满，`launchd` 仍要做到，之后空间能全部释放。

**对照组防止测试自己失灵：** 假设芯片对“清空缓存”只回答、不执行，同样的断电点必须有一部分查出丢失，少于四分之一就算测试失败。

```sh
python3 tools/data_test.py kernel.macho --report k4/report.json --firmware build/uefi/MADRID_QEMU.fd \
  --disk system.img --root A2237493-68A2-454A-BC51-E8F295BE13DF --roots roots.json --trust-cache trust.bundle \
  --folder s5 --losses 1000 --starts 10
```

没有 Apple 的镜像时改用 `--made-up --folder s5`。系统卷和 SystemOS 由 `apfs.py` 自造，只有几个目录和内核要找的 UUID，所以没有 `launchd`，跳过第 5 步。macOS 工作流用的就是这种。

内核里的测试要同时满足三个条件才会运行：启动参数 `gpu-addon=1`（UniXNU 只在这时留出挂载之后、`launchd` 之前的位置）、`mdr-data-rounds=轮数`，以及存在 `mdr_marks` 分区。手机上没有这个分区的来源，所以不会运行。

### 结果

2027-01-02 在 Linux 上用 QEMU 10.0.13 运行，内核也在 Linux 上编译，预链接后 93,208,576 字节，SHA-256 `e1d0c3b7cb7eb803184f98e7c54c066cfa0ffbffec00cdf33b34ea5cb643e34a`。卷为 128 MiB。

| 项目 | iOS 27.0.1 的系统镜像 | 自造的系统卷（`--made-up`） |
| --- | --- | --- |
| 写请求 | 8,572 个，124 MiB，133 次清空缓存，没有一个越界 | 8,575 个，125 MiB，133 次，没有一个越界 |
| 断电 | 1,000 次，已确认的内容全部都在 | 300 次，同样 |
| 对照：芯片忽略清空缓存 | 1,000 次里有 800 次查出丢失 | 300 次里有 232 次 |
| 断电后重新启动 XNU | 10 次都找回全部内容并继续写；期间再断电 1,000 次，没有丢失 | 3 次，再断电 300 次，同样 |
| 写满 | 再写入约 113 MiB 后返回 `ENOSPC`，原有内容都在；释放后可以继续写 | 同样 |
| `launchd` | 从断电后的盘启动，走完开机任务；卷写满时也一样 | 没有 `launchd` |

最后两行的盘依次相连：断电、重新启动、`launchd`、写满、`launchd`、释放，内容始终都在。

补上[内核缺少的系统参数](system-volume.md#内核缺少的系统参数)之后，当天又用新内核 `51d9e954…e14e` 重测：100 次断电和重新启动后的 100 次都没有丢失，`launchd` 从断电后的盘和写满的盘都能启动第一个服务。加入 `keybags` 目录和[启动参数的补丁](system-volume.md#启动参数的结构)后，内核 `0ca3f44a…682b` 同样通过。

Apple 的 `fsck_apfs` 在 macOS 26 上检查了 `apfs.py` 写出的卷，没有发现问题；macOS 挂载后，3,000 多个文件的内容、权限、时间和扩展属性都与写入的相同。

**GitHub 的 Intel Mac 已复验自造系统卷的全部步骤**，内核也在那里编译和预链接，见[日志](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53247145022/job/164895861580)：8,523 个写请求没有越界，300 次断电没有丢失，对照组查出 246 次，3 次重新启动都找回全部内容。那里没有 Apple 的系统镜像，所以 `launchd` 这一行只有 Linux 上的结果。同一次运行里 Apple 芯片的任务没有分到主机，一步也没有执行。

## 平时的检查

```sh
python3 tools/check.py data_volume storage_queue storage_disk block_device links
```

- `data_volume` 用 Python 的假文件系统运行内核里的同一份测试代码，在 20 轮的每一次调用处断电；改动任意文件的任意位置都要被发现。再核对 `apfs.py` 写出的目录树、空间位图，以及断电盘的生成规则。
- `storage_queue` 和 `storage_disk` 检查锁、越界、短写、失败、芯片复位和缓存的规则。
- **在 macOS 上**，`data_volume` 还让 Apple 的 `fsck_apfs` 检查我们写出的卷，再由 macOS 挂载，逐个文件比较。

## 还没有解决的

- **数据没有加密。** 手机上的数据卷需要自己的加密方案。
- **真实的 UFS 芯片没有测过。** 这里的断电规则来自 UFS 和 SCSI 的规范。芯片如果不遵守，只有在测试机上才能发现。
- **数据卷还没有放进 Android 的文件里。** 安装工具已经能把它[写进去](install.md#android-一侧的工具i16)，按[范围表](storage.md#文件里的磁盘s51)写入的代码也在[虚拟机的磁盘](install.md#测试)上测过。XNU 还没有从这样的文件启动过。
- **不支持 TRIM。** 删除文件后，芯片不知道那些块空了。
