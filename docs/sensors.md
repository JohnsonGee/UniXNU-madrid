# 传感器

加速度、陀螺仪、环境光和距离传感器都接在[音频处理器 ADSP](adsp.md) 上，处理器这边看不到它们的总线。[SensorService](../package/remote/SensorService.h) 向 ADSP 订阅读数，再变成 iOS 认识的 HID 报告。

> [!NOTE]
> 目前只在模拟器里验证过，内核里还没有代码使用它，也没有在真机上读到过传感器。

和 ADSP 通信的部分在 SoC 公共仓库的 [ArtSensor](https://github.com/JohnsonGee/UniXNU-sm8975-common/blob/main/docs/kits/sensor.md)，消息格式的来源也写在那里。这里管这台手机用哪五个传感器、排队和 HID 报告。

## 怎么用

```c
mdr_sensors_open(&sensors, &owner);                        // 再打开 ADSP 服务
adsp_owner.users[i] = mdr_sensors_user(&sensors, port);    // owner.user 也填 i
mdr_sensors_set(&sensors, MDR_SENSOR_ACCELEROMETER, 100000); // 100 Hz，随时可以调用，0 表示关闭
ms = mdr_adsp_run(&adsp);
mdr_sensors_run(&sensors);                                 // 每次 mdr_adsp_run 之后
```

`owner` 里有两个回调，都在运行 `mdr_adsp_run` 的那个线程里调用：

| 回调 | 什么时候 |
| --- | --- |
| `present` | 一个传感器出现或消失。消失后，它最后一次的读数不再有效 |
| `take` | 有新的报告。要么全部取走，要么返回 `false`，一个都不取 |

ADSP 重启时 HID 设备可以留着，只是暂停报告。开过的传感器会自动重新打开。

## 设置文件

ADSP 自己没有文件系统。它要先从处理器这边读到设置文件，才知道每颗芯片接在哪里，在那之前传感器清单是空的。

```c
mdr_sensor_files(&files, vendor, count);     // 从官方包里的文件挑出要提供的
adsp_owner.files = files.files;
adsp_owner.file_count = files.count;
adsp_owner.file_memory[0] = control;         // 4 KiB，给启动时的调用
adsp_owner.file_memory[1] = requests;        // 16 KiB，因为 ADSP 一次最多读写 4 KiB

art_folder_open(&folder, MDR_SENSOR_REGISTRY, places, MDR_SENSOR_PLACES, blocks, MDR_SENSOR_BLOCKS);
mdr_sensor_registry(&folder, phone, n);      // 手机里这个文件夹的全部文件，一次给齐
adsp_owner.folder = &folder;                 // 没有时，ADSP 什么都不能写
```

- **设置文件只能读，校准文件只能在内存里改。** ADSP 能写的只有 `folder` 这一个文件夹，里面是手机 `persist/sensors/registry` 的副本。**代码里没有把它写回手机的途径**，重启以后又从手机里的原件开始。
- **要么完整，要么没有。** ADSP 只读 `parsed_file_list.csv` 里列出的文件，少一个就重新解析，校准可能被默认值盖掉。所以清单不在，或者清单里的文件缺了、是空的，`mdr_sensor_registry` 就返回 `false` 并清空副本。
- **设置文件的日期固定。** 每个文件都报告官方包里的日期（`MDR_SENSOR_DATE`）。日期和上次记的一样，ADSP 就[不重新解析](sensor-hardware.md#要不要重新解析)，校准原样保留。
- **不给副本也能工作。** 这时 ADSP 想写文件会得到“只读”的错误。按[固件的流程](sensor-hardware.md#没有这个服务会怎样)，传感器照样出现，但光线和接近的读数没有校准。
- **保存到一半崩溃也不会坏。** ADSP 先写临时文件再改名，所以每个文件要么是旧的，要么是新的。ADSP 重新启动后，副本还在。
- **地方要留够。** 装不下临时文件时，ADSP 会直接改写原来的文件，这时崩溃就可能留下空文件。手机上大约有 340 个文件、140 kB，文件名都不到 100 个字符。`MDR_SENSOR_PLACES` 和 `MDR_SENSOR_BLOCKS` 是 512 个文件和 1024 块，一共 584 KiB。`folder.full` 记着有几次没装下。
- **触控那一项已经去掉。** [SensorFiles](../package/remote/SensorFiles.h) 不提供 `thp_sensor_v2.json`，也从 `json.lst` 里删掉它的名字。手机里由它生成的文件和清单里的对应行同样不进副本。否则 ADSP [可能和我们的触控驱动抢同一颗芯片](sensor-hardware.md#有哪些传感器)。其余内容原样提供。
- **文件由使用者读出来放在内存里。** 仓库里没有这些文件，测试用的是自己编的。
- **内存要能被 ADSP 访问。** 地址的第 56 位起是[流编号 5](sensor-hardware.md#通道)，地址映射由使用者做好。内存不合要求时，ADSP 不会启动。
- 打开了几个文件、缺了哪一个，都在 `adsp.files` 里，供日志使用。

## 读数的规则

- **取不走就整批重来。** `take` 返回 `false` 后，同一批报告下次再送一遍，新的排在后面，顺序不变。
- **每个传感器最多等 128 个报告。** 装不下新消息时，等着的那些全部丢弃并计入 `lost`，新消息完整留下。新读数比旧读数重要，而且一条消息不会只留下一半。
- **时间只往前走。** 比上一个更早的读数会被丢弃，ADSP 重启以后也一样。
- **不留旧读数。** 服务断开、ADSP 崩溃、传感器消失或被关闭时，还在排队的报告立即清空。
- **重复的标识会被拒绝。** ADSP 把同一个标识给了两个传感器时，只有先用它的那个有效，其他传感器不受影响。
- **不可信的读数不会变成报告。** ADSP 给每个读数标了可信度，0 到 3。距离只用 3，和原厂一样，其他传感器只丢弃 0。

距离和环境光只在变化时才报告。打开后会先报告一次当前状态。

## HID 报告

描述符使用[公开的 HID 用途表](https://usb.org/document-library/hid-usage-tables-15)里的传感器页（`0x20`）和它的默认单位，不冒充某一款芯片：

| 传感器 | 设备用途 | 报告编号 | 数值 | 一个单位 |
| --- | --- | --- | --- | --- |
| 加速度 | `0x73` | 1 | 三轴，32 位有符号 | 10⁻⁶ G |
| 陀螺仪 | `0x76` | 2 | 三轴，32 位有符号 | 10⁻⁵ °/s |
| 环境光 | `0x41` | 3 | 32 位 | 10⁻³ lux |
| 距离 | `0x12` | 4 | 1 位，1 表示有物体靠近 | — |
| 背屏的环境光 | `0x41` | 5 | 32 位 | 10⁻³ lux |

**加速度的正负号和 Android 相反。** 手机平放、屏幕朝上时，Android 的 Z 轴是 +9.8 m/s²，iOS 是 −1 G，所以三个轴都取反。陀螺仪两边一致。ADSP 按[配置里的安装方向](sensor-hardware.md#安装方向)换算，[手机读数](phone-tasks.md#读到的结果)确认加速度符合 Android 的约定。陀螺仪的正负号还没有读到。

**背屏的环境光传感器没有默认项。** 订阅时会注明不限默认的，再用找到的第一个。[有两颗芯片](sensor-hardware.md#有哪些传感器)都用 `ambient_light_back` 这个名字，实际是哪一颗要在手机上读。

`mdr_sensor_descriptor` 可以把几个传感器放进同一个 HID 设备。加速度和陀螺仪要放在一起，原因见下一节。

## iOS 这边能接到哪一步

下面是从 iOS 27.0.1（24A446，V57AP）内核的驱动匹配表里读到的，没有运行过：

| 传感器 | 内核自带的驱动 |
| --- | --- |
| 加速度 | `IOHIDEventDriver` 的匹配表里有 `0x73` |
| 陀螺仪 | 表里没有 `0x76`。驱动里有处理陀螺仪的代码，所以和加速度放在同一个设备里，靠 `0x73` 匹配 |
| 距离 | 表里有 `0x12` |
| 环境光 | 标准用途 `0x41` 只接受 Apple 和 LG 的 USB 显示器。Apple 自己的手机用厂商页 `0xFF00`，用途 4 |

所以环境光还要另外想办法，例如自己写一个发布环境光事件的驱动。内核收下以后，iOS 的用户态程序是否接受这样的传感器，也要等系统运行起来才知道（A3）。

## 还缺什么

**[官方包](vendor-parts.md)里的已经查完**，结果在[传感器硬件与文件服务](sensor-hardware.md)：

- 消息编号和字段与现在的代码一致，接近传感器也没有用小米自己的格式。
- 四个名字和「只要默认的」都对。背屏另有一个光线传感器 `ambient_light_back`，也已经加上。
- 传感器报告的错误有 7 种，最近一次的原因留在 `sensors.sensors[i].error` 里。
- ADSP 从系统读五行设置、一份清单和 45 个 JSON，出厂校准在 `persist` 里。

**手机上的读数**[已经拿到](phone-tasks.md#读到的结果)，服务、传感器、加速度的单位和方向都和这里写的一致。只差陀螺仪的正负号，要在转动手机时读（[第 27 项](phone-tasks.md#二用到时再读)）。

ADSP 的计时器每秒走 19,200,000 次。它和处理器的计时器是不是同一个，要等我们的系统启动后比较。

**还没有写的代码：**

- **读出手机里的出厂校准。** 内存里的副本已经写好，还差从手机的 `persist` 只读地取出这些文件（S3）。清单里的文件在手机上是不是都在，还没有读过（[第 31 项](phone-tasks.md#二用到时再读)）。
- **给调用用的内存**和它在 SMMU 里的映射。
- IOKit 一侧：线程、HID 设备，以及把计时换成内核的时间。
- [启动 ADSP 还缺的部分](adsp.md#接进内核还缺什么)。

## 怎样验证

```sh
python3 tools/check.py sensor_service sensor_files
```

[测试](../tests/test_sensor_service.py)让板级代码和 SoC 公共仓库的驱动一起运行，对面是模拟的 ADSP 和它的传感器服务。描述符由测试里另写的解析器读出，再用它还原每个读数，和送进去的数值比较。另外检查重复的标识、取不走的报告、装满的队列、倒退的时间、崩溃和服务重启后的旧读数、在回调里关闭，以及发送被拒绝后的重试。

[设置文件的测试](../tests/test_sensor_files.py)里，模拟的 ADSP 按[固件里的顺序](sensor-hardware.md#怎样请求)先读设置、清单和每颗芯片的文件，再按读到的内容提供传感器。少一个文件就少一个传感器。有校准副本时，它也按[固件的做法](sensor-hardware.md#保存和重新读取)重新读取和保存：日期对得上就一个文件都不重新解析，重启以后校准仍然不变；日期不对时，校准确实会被默认值盖掉。在不同的时刻崩溃，留下的文件都是完整的。另外检查触控那一项确实不见了、读到一半时崩溃、程序还没准备好、内存不合要求，以及一边放声音一边读文件。

模拟的服务按公开资料写成。它的消息编号和字段与[官方包里的定义](sensor-hardware.md#消息)一致，行为没有和原厂固件对照过。
