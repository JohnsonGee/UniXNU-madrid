# 分区和磁盘

从能读一个块到能挂载系统卷之间的部分。控制器的启动和单次读取见[存储、USB、PCIe、相机和 I²C](links.md#存储)。这里的代码都只读，只在合成数据上测过，没有接触过手机的分区。

## 分区表（S2.1）

[PartitionTable](../package/links/PartitionTable.h) 读取一个逻辑单元的 GPT。主表和备份表都完整、内容相同才算有效，任何一份有问题就整张拒绝，不拿另一份顶替。后面所有的磁盘范围都从这里来，宁可停下。

依次检查：

1. 第 0 块只有一条保护记录，没有混合分区。
2. 表头的签名、版本、长度、校验和、自身位置和磁盘标识。
3. 表头、分区列表、可用范围在磁盘上的先后次序，备份表头必须在最后一块。
4. 分区列表的校验和，再比较两份是否一致。
5. 每个分区都有标识、在可用范围内，互不重叠，标识不重复。

拒绝时返回原因、主表还是备份表、第几项。块大小支持 512 字节到 16 KiB，每项 128 字节到 16 KiB，最多 256 个已用分区。按名字查找时，重名等于找不到。链路重新启动后，旧的表随 `generation` 失效，要重新读取。

```sh
python3 tools/check.py partition_table
```

[测试](../tests/test_partition_table.py)用 Python 按 UEFI 规范另写一份分区表，不和 C 代码共用实现；装有 `sfdisk` 时再读一张它生成的表。覆盖七种块和表项大小、每个表头字段改一个字节、校验和正确但数值错误、两份不一致、截断、重叠、越界，以及每次读取依次失败。

手机的分区表是否满足这些条件还不知道，要等 [S3](roadmap.md#m3-存储与系统启动) 读到真机数据。

## 只读磁盘（S2）

[StorageDisk](../package/links/StorageDisk.h) 把一个分区变成从第 0 块开始的磁盘，[MdrBlockDevice](../package/iokit/MdrBlockDevice.cpp) 再把它发布成 IOKit 的 `IOBlockStorageDevice`。每个分区一个设备，系统看不到分区以外的块。

```text
mdr_disk_scan ── 逐个逻辑单元读分区表 ── mdr_disk_partition ── mdr_block_open ── IOMedia
```

- **枚举**：依次询问 32 个逻辑单元。只有芯片明确回答“没有这个单元”才跳过，其他错误都中止，避免漏掉分区还以为枚举完整。
- **读取**：所有磁盘共用一个工作循环，请求逐个进入队列。完成回调只调用一次，在离开工作循环之后，所以回调里可以直接发下一个请求。
- **写入**：在进入队列之前返回 `kIOReturnNotWritable`，并报告介质写保护。格式化、弹出和 TRIM 也不支持。
- **断开**：关闭设备或链路重新启动后，还留着设备的程序得到 `kIOReturnNoMedia`，不会再访问存储。

```sh
python3 tools/check.py storage_disk block_device
```

`block_device` 用模拟的 IOKit 运行真实的设备类、分区表和请求队列，逐块比较四个分区，再让多个线程同时读，检查注册、打开、关闭每一步失败时的清理。

**这个类还没有链接进内核。** 它的父类在 IOStorageFamily 里，和 [HID](touch.md) 一样要先核对 V57AP 组件里的函数地址。这属于 [S4.1](roadmap.md#m3-存储与系统启动)，做完要重新运行 K4 和 K5。
