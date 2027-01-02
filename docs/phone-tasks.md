# 要在手机上做的事

能在虚拟环境里做的，和能从[官方包](vendor-parts.md)里找到的，都不在这里。这里只列**必须由手机回答**的问题，由机主有空时逐项完成。

| 分组 | 会不会写入手机 | 什么时候做 |
| --- | --- | --- |
| [一、现在就能读](#一现在就能读) | 不会 | **2027-01-02 已读完**，见[结果](#读到的结果) |
| [二、用到时再读](#二用到时再读) | 不会 | 大部分已读，还差第 27 项的陀螺仪、第 29 项和第 30 项 |
| [三、要等我们的系统启动](#三要等我们的系统启动) | 由第四部分的启动测试决定 | B5 之后 |
| [四、会改变手机状态](#四会改变手机状态每次都要机主当时同意) | 会，或者可能会 | **每次都要机主当时同意** |

> [!IMPORTANT]
> 同意做第一、二部分，不等于同意第四部分的任何一项。第一、二部分的命令已经在 `OS4.0.37.0.XEOCNXM` 上运行过。系统更新后要重新读时，没有输出或提示找不到文件时，记下来跳过就行，不要换别的命令去试。

## 怎样读

1. 手机连上电脑，运行 `adb shell`，再输入 `su`，提示符变成 `#`。
2. 逐条粘贴下面的命令。
3. 把输出按编号存到仓库以外的文件夹。

**公开前要去掉个人信息。** 下面的命令已经避开序列号、密钥和网络地址。标了「留在本地」的输出只属于这一台手机，不要贴到 Issue 或放进仓库。

## 一、现在就能读

全部是只读命令，只读取 Android 已经知道的信息，不访问硬件寄存器。

| 编号 | 读什么 | 哪项工作在等 | 状态 | 输出 |
| --- | --- | --- | --- | --- |
| [1](#命令) | 系统版本、启动槽、BL 状态、内存页大小 | B4，以及核对其他读数的版本 | 已读 | 可公开 |
| 2 | 处理器支持的指令，确认有指针校验 | S6、H4 | 已读 | 可公开 |
| 3 | 每个分区的名字、起点和大小 | S3、I1.2、I1.3 | 已读 | 留在本地 |
| 4 | 数据分区的文件系统、剩余空间、加密层的起点 | I1.2、I1.3 | 已读 | 留在本地 |
| 5 | 存储芯片现在的连接速度 | S6 | 已读 | 可公开 |
| 6 | 两块屏幕是哪个批次 | D1、D3 | 已读 | 可公开 |
| 7 | 两个触控芯片的型号、固件版本和传感器编号，Android 是否在用原始数据 | T2.1、T2 | 已读 | 可公开 |
| 8 | GPU 型号和可用频率 | G1.1、G2.1 | 已读 | 可公开 |
| 9 | 各个小处理器是否在运行，以及它们提供的服务 | A2.1、A3.1、R1.1 | 已读 | 可公开 |
| 10 | 实际装了哪些传感器 | A3.1、A3 | 已读 | 可公开 |
| 11 | 相机模组。Wi-Fi 芯片版本和板号要另找来源 | C1；N1.1、N1 | 已读相机，Wi-Fi 待定 | 可公开 |
| 12 | 重启后能不能看到上一次的日志 | L0、B5 | 已读，正常重启没有日志 | 可公开 |
| 13 | 有哪些校准文件。只看名字和大小，不看内容 | A2.2、A2.3、A3、C2.1、N1 | 已读 | 留在本地 |

### 读到的结果

2027-01-02 在 `OS4.0.37.0.XEOCNXM` 上读取。1 到 10 项都和官方包一致，能公开的结论如下，其余留在本地。

| 编号 | 结果 |
| --- | --- |
| 2 | 有 `paca` 和 `pacg` |
| 5 | UFS 第 5 档，B 系列速率，2 条通道 |
| 7 | 主屏 `9926N`，版本 `05 80 ff 46`，传感器编号 255；背屏 `9615V`，版本 `05 80 03 27`，配置版本 `1d`。`enable_touch_raw` 是 1 |
| 8 | Adreno850v2，125 到 1450 MHz |
| 9 | Wi-Fi 在 QRTR 上是服务 69，版本 1，实例 1，节点 7 |
| 11 | 相机见下表。日志里没有出现过 `Target capability`，所以 Wi-Fi 芯片版本和板号要换别的来源 |
| 12 | 用 `adb reboot` 正常重启后，9 到 130 秒内 `/sys/fs/pstore` 一直是空的。[官方包说明这是正常的](boot-log.md#为什么普通重启后是空的)：普通重启会断电 |
| 28 | **不要再做。** 按住电源键和音量下键强制重启后，屏幕黑了很久，看上去像坏了，后来才重新开机。没有留下新日志，系统时间变成 2026-12-17，所以手机彻底断过电。按了多久没有记录，手机现在正常。更早的一次同样的重启留下了完整日志，在 `/data/vendor/diag`，[它是怎样存下来的](boot-log.md#热复位之后发生什么) |
| 15 | 这个内核没有 `hw_params` 文件，读不到声音的实际格式 |
| 27 | 加速度计符合 Android 的约定，单位是 m/s²：屏幕朝上平放时 Z 约 +9.2 到 +9.7，竖放、充电口朝下时 Y 约 +9.8。附近没有东西时接近传感器是 5。陀螺仪的正负号还不知道 |

| 插槽 | 模组 | 地址 | 传感器编号 |
| --- | --- | --- | --- |
| 0 | `madrid_wide_c`，主摄 | `0x20` | `0xbfa1` |
| 1 | `madrid_front_b`，前摄 | `0x20` | `0x5144` |
| 2 | `madrid_ultra_a`，超广角 | `0x6c` | `0x5144` |
| 3 | `madrid_tele_a`，长焦 | `0x5a` | `0x1b75` |

### 命令

**1. 版本和启动槽**

```sh
for p in ro.product.device ro.build.version.incremental ro.boot.slot_suffix ro.boot.vbmeta.device_state ro.virtual_ab.enabled; do echo "$p=$(getprop $p)"; done; uname -r; getconf PAGE_SIZE
```

版本应该是 `OS4.0.37.0.XEOCNXM`。不同就先停下，其他读数不能和仓库的数据对照。

**2. 处理器指令**

```sh
grep -m1 Features /proc/cpuinfo; grep 'CPU part' /proc/cpuinfo | sort | uniq -c
```

要看有没有 `paca` 和 `pacg`。

**3. 分区**

```sh
for d in /sys/block/sd?; do echo "$d $(cat $d/size) $(cat $d/queue/logical_block_size)"; done
for p in /sys/block/sd?/sd*; do echo "$p $(cat $p/start) $(cat $p/size) $(grep PARTNAME $p/uevent)"; done
```

起点和大小以 512 字节为单位。这里读的是内核里的记录，不直接读分区表。

**4. 数据分区**

```sh
grep -E ' /(data|metadata) ' /proc/mounts; df -k /data /metadata
ls /sys/fs/f2fs /sys/fs/f2fs/features; grep -H . /sys/fs/f2fs/dm-*/features /sys/fs/f2fs/dm-*/free_segments /sys/fs/f2fs/dm-*/main_blkaddr
for d in /sys/block/dm-*; do echo "$(cat $d/dm/name): $(ls $d/slaves | tr '\n' ' ')"; done
dmctl table userdata | sed -E 's/[0-9a-fA-F]{32,}/<hidden>/g'
```

最后一条的 `sed` 用来遮住可能出现的密钥，不要删掉。

**5. 存储速度**

```sh
grep -H . /sys/devices/platform/soc/*.ufshc/power_info/*
```

**6. 屏幕批次**

```sh
cat /sys/module/msm_drm/parameters/dsi_display0 /sys/module/msm_drm/parameters/dsi_display1
```

**7. 触控**

```sh
for f in $(find /sys/devices -name chip_info | grep -i goodix); do echo "$f"; cat "$f"; done
cat /sys/class/touch/touch_dev/enable_touch_raw
```

**背屏要先点亮。** 背屏关着时，它的控制器运行手势程序，报告的是 `GEST` 和 `00 01 01 04`，见[触控](touch.md#控制器报告的版本)。第一条里的 `patch_vid` 用来核对设备树里的版本号。第二条应该显示 `1`，说明 Android 用的是主机算坐标。

**8. GPU**

```sh
cat /sys/class/kgsl/kgsl-3d0/gpu_model /sys/class/kgsl/kgsl-3d0/max_clock_mhz /sys/class/kgsl/kgsl-3d0/freq_table_mhz
```

**9. 小处理器和服务**

```sh
for r in /sys/class/remoteproc/remoteproc*; do echo "$(cat $r/name) $(cat $r/state) $(cat $r/firmware)"; done
/vendor/bin/qrtr-lookup
```

第二条向系统里的名字服务查询一次服务列表，不改变任何设置。

**10. 传感器**

```sh
dumpsys sensorservice | grep -E '^0x'
```

只取开头的传感器清单，后面的部分有使用过传感器的应用名字，不需要。

**11. 相机**

```sh
dmesg | grep 'Probe success for'
```

内核日志只有 128 KiB，很快会被覆盖，所以要在开机后一两分钟内读。没有输出时，等下次自己重启手机后再读。

**12. 上一次的日志**

```sh
ls -l /sys/fs/pstore
grep pstore /proc/mounts
grep -H . /sys/module/pstore/parameters/backend /sys/module/ramoops/parameters/*_size
```

没有文件是正常的。手机自己崩溃重启以后，日志也不在这里，而在 `/data/vendor/diag`，[原因在这里](boot-log.md#热复位之后发生什么)。不要为此强制重启。后两条确认 Android 在用这段内存，随时可读，应当看到 `ramoops`，以及两个 `1048576`。这里只看文件名。要分享内容时，先用[日志工具](boot-log.md#怎样读)去掉设备标识。

**13. 校准文件清单**

```sh
for d in audio bluetooth camera display factory haptics sensors touch wlan; do ls -lR /mnt/vendor/persist/$d; done | sed -E 's/[0-9a-fA-F]{12,}/<hidden>/g'
```

### 不要读的东西

- 整份 `getprop`、`dmesg` 或 `logcat`：里面有序列号、网络地址和应用信息。
- `/mnt/vendor/persist` 里的 `data`、`mitee`、`fingerprint` 和 `drm`：里面是密钥。
- 处理器引脚和时钟的调试文件：读到没有供电或受保护的部分，手机可能立即重启。
- 名字像“校准”“自检”或“复位”的文件，例如 `tp_selftest`、`osc_cali`：它们会让硬件真的动起来。

## 二、用到时再读

同样只读，在对应的工作开始时用来对照。

| 编号 | 命令 | 读什么 | 哪项工作在等 | 状态 | 输出 |
| --- | --- | --- | --- | --- | --- |
| 14 | `cat /mnt/vendor/persist/audio/tfa_calr.txt` | 三颗功放的喇叭校准值 | A2.3 | 已读 | 留在本地 |
| 15 | 没有 | 播放、通话和录音时，声卡实际使用的格式 | A2.1、A2.3 | **读不到** | 可公开 |
| 16 | `grep -H . /mnt/vendor/persist/haptics/vib_cal_*` | 马达的共振频率 | A2 | 已读 | 留在本地 |
| 17 | 见下方 | 电池电压、电流、电量和各路温度，作为对照 | P1.1 | 已读 | 可公开 |
| 27 | 见下方 | 加速度、陀螺仪、光线和距离的读数，核对单位和方向 | A3 | 已读，差陀螺仪 | 可公开 |
| 29 | 见下方 | Android 运行时用哪种转储，最近几次关机和复位的原因 | B5 | **待读**，B5 之前 | 可公开 |
| 30 | 见下方 | 能不能从 Android [直接跳到 UniXNU](install.md#启动入口i17)：内核版本、能否加载模块、有没有管理程序、启动镜像要用的内存是否空闲 | I1.3 | 待读 | 内存表留在本地，其余可公开 |
| 31 | 见下方 | 传感器的结果清单里有几个名字，其中几个文件缺了或是空的。只看个数 | A3 | 待读 | 可公开 |

**15. 声音的格式。** 读不到：这个内核没有 `/proc/asound` 下的 `hw_params` 文件。从官方包查到的[接口](audio-hardware.md)要等我们的系统启动后，用实际播放来确认。扬声器和听筒的切换脚（GPIO 151、184）不用读，电平已经从原厂驱动里查到，而且读引脚有重启的风险。

**17. 电池和温度**

```sh
grep -H . /sys/class/power_supply/battery/{voltage_now,current_now,capacity,temp,status}
for z in /sys/class/thermal/thermal_zone*; do echo "$(cat $z/type) $(cat $z/temp)"; done
```

**27. 传感器的方向和单位**

陀螺仪要在转动手机的同时读。其余两次已经读过：平放、屏幕朝上一次，竖着拿、充电口朝下一次。

这条命令只显示每个缓冲区里最早的三个读数，所以**每个姿势要先保持 10 秒以上**，转动时也要连续转 10 秒以上再运行：

```sh
dumpsys sensorservice | sed -n '/^Recent Sensor events/,/^Active sensors/p' | grep -iE -A3 'accel|gyro|light|prox'
```

打开自动旋转，并让屏幕亮着，否则看到的是旧读数。结果用来核对[传感器](sensors.md#hid-报告)的正负号。

**29. 转储方式和复位原因**

```sh
cat /sys/kernel/dload/dload_mode
cat /sys/kernel/pmic_pon_log/pon_log_full
```

两条都只显示原厂驱动已经保存的内容，不需要重启。第一条应当是 `mini`、`full` 或 `both`，用来核对[热复位之后发生什么](boot-log.md#热复位之后发生什么)。第二条可能说明 2027-01-02 那次为什么断电。

**30. 从 Android 直接跳转要用到的几项**

```sh
uname -r; cat /proc/sys/kernel/modules_disabled; wc -l < /proc/modules; cat /proc/cpuinfo | grep -c processor
zcat /proc/config.gz | grep -E '^CONFIG_(KEXEC|MODULE_SIG_FORCE|MODULE_SIG_PROTECT|MODVERSIONS|CFI|ARM64_VA_BITS|GUNYAH)'
ls /dev/kvm /dev/gunyah; cat /proc/device-tree/hypervisor/compatible; ls -l /sys/firmware/fdt
grep -iE 'system ram|kernel|reserved' /proc/iomem
```

没有 `/dev/kvm` 说明内核在 EL1 运行，上面有别的管理程序。最后一条是内存的用途表，用来核对 `0xc7800000` 起的 256 MiB，留在本地。这几条都不加载模块，也不重启。

**31. 传感器的结果清单是否完整**

```sh
cd /mnt/vendor/persist/sensors/registry && { n=0; m=0; for f in $(tr -d '\r' < parsed_file_list.csv); do n=$((n+1)); [ -s "registry/$f" ] || m=$((m+1)); done; echo "listed=$n missing=$m"; }
```

只读清单和文件大小，只显示两个数，不显示名字和内容。`missing` 应当是 0。不是 0 时，[校准的内存副本](sensors.md#设置文件)会被拒绝，要先改规则。

**其余校准不用手工读。** Wi-Fi 地址、传感器、相机和屏幕的校准文件，以后由安装工具直接在手机里复制，不离开手机。

## 三、要等我们的系统启动

Android 自己会改动这些设置，或者根本不显示，所以在 Android 里读不到。它们都排在 [B5 首次临时启动](roadmap.md#m2-测试机临时启动)之后，由我们的系统读出并写进日志。

| 要确认什么 | 为什么 Android 不能回答 | 任务 |
| --- | --- | --- |
| 引导程序是否接受我们的镜像，屏幕会不会自己刷新，看门狗是否开着 | 只有启动我们的镜像才知道 | B4、B5 |
| 内存映射单元、存储链路和显示协处理器刚开机时的状态 | Linux 启动时已经重新设置 | H3、D1 |
| 哪些电源管理引脚归哪个处理器 | 由安全系统决定，没有文件显示 | H3 |
| 触控的数据地址，上电后默认用哪种坐标方式 | 原厂驱动不显示，并且一启动就切换 | T2.1 |
| 屏幕最边缘的触控坐标，背屏的安装方向 | Android 的坐标由小米的算法算出，不是控制器的原值 | T2.1、T2 |
| 前置和超广角相机刚开机时接在哪一侧 | 原厂驱动启动后已经切换 | C1.1 |
| 功放供电后需要等多久 | 要测量实际应答 | A2.3 |

T2 和 T2.1 到时候需要机主用手指点四个角和中心，并沿屏幕边缘滑一圈。

## 四、会改变手机状态，每次都要机主当时同意

**这里的每一项、每一次都要单独同意。** 动手前会先写清当次的完整命令、风险和恢复办法。下面只是预告，不是操作说明。

| 编号 | 操作 | 改变什么 | 风险 | 怎样恢复 | 哪项工作在等 |
| --- | --- | --- | --- | --- | --- |
| 18 | 重启到 fastboot，读 `getvar all`，再重启回系统 | 重启两次，不刷写 | 低。中断正在使用的手机 | `fastboot reboot` | B4 |
| 19 | 临时挂载调试文件系统，读供电资源表和电源管理引脚，再卸载 | 内存里多一个挂载点，重启后消失 | 低到中。里面有些文件一读就会动硬件，只能读指定的两处 | `umount`，或重启 | H3、P3.1，以及设备树里[几处假设值](../dts/madrid.dts) |
| 20 | 备份只有这台手机才有的分区：`persist`、`modemst1`、`modemst2`、`fsg`、`fsc` | 手机不变。要直接读分区，电脑上会多出含有身份信息和密钥的文件 | 命令写错方向会毁掉数据，所以只用读取命令 | 不需要恢复。备份文件加密保存，不上传 | 第 21 项之前必须完成 |
| 21 | `fastboot boot` 临时启动。先用[不带内核的探测镜像](first-boot.md#两次启动先后不能换)，在屏幕或日志里看到它的文字后，再另外同意带内核的镜像 | 镜像只进内存。**加载失败时引导程序会把当前启动槽标为不可启动。** 重启时它可能写 `blackbox` 分区 | 中。可能停在 fastboot 或反复重启，也可能什么都看不到 | 一到两分钟后应当自己重启，否则只按电源键约 12 秒。见[首次启动](first-boot.md#请求同意时要写明什么) | B4、B5 |
| 22 | `fastboot set_active` 恢复启动槽 | 写分区表里的槽位标记 | 中。只在第 21 项失败后使用 | 本身就是恢复办法，要另外同意 | B4 |
| 23 | 在我们的系统里打开屏幕、触控、相机、功放或马达 | 写硬件寄存器，不写存储 | 中。功放设置错误会烧坏喇叭，所以排在校准读数之后 | 强制重启 | D1、T2.1、C1.1、A2.3 |
| 24 | 在我们的系统里充电，先普通充电，再低功率，最后快充 | 写充电芯片 | **高。关系到电池安全** | 拔线，强制重启。步骤见[充电](charging.md#第一次上真机) | P1、P2.1、P2 |
| 25 | 在我们的系统里启动基带 | 基带固件会要求保存自己的数据。设计上只放在内存里，不写回手机 | **高。写坏后没有信号，只能用第 20 项的备份恢复** | 强制重启 | R1.2 |
| 26 | 安装 iOS | 在数据分区里建立一个大文件。从 Android [直接跳到 UniXNU](install.md#启动入口i17)，不写启动分区 | **高。要先有完整备份** | 见[安装设计](install.md) | I1.3 以后 |

**按键强制重启不是一项练习。** 原来的第 28 项已经撤下，结果见[第一节](#读到的结果)。上表里的“强制重启”只在手机停住、没有别的办法时使用。之后立即松开所有键，屏幕可能会黑很久，[等几分钟，什么都不要按](boot-log.md#怎样重启才能留住日志)。

第 21 项以后原则上用另一台测试机，不用日常使用的手机。只有一台手机时，由机主决定是否继续。

## 做完之后

读数只用来填设备树或测试记录。每完成一项，在[任务清单](roadmap.md)对应任务的 Issue 里写明编号、系统版本和结论，可公开的输出才贴上去，也可以用[读数模板](https://github.com/JohnsonGee/UniXNU-madrid/issues/new?template=device-reading.yml)。
