# 双屏触控

| | 主屏 | 背屏 |
| --- | --- | --- |
| 控制器 | Goodix GT9926 | Goodix GT9615 |
| 触控网格 | 1208 × 2624 | 976 × 596，横着安装 |
| SPI 引脚 | GPIO 48 到 51 | GPIO 28 到 31 |
| 电源 | L10B_E0，GPIO 159 | GPIO 172，3 号 PMIC 的 GPIO 9 |
| 方向 | 0° | 90° 或 270°，等待真机确认 |

## 一次触摸怎样到达 iOS

```text
控制器 ── SPI ── Goodix ── TouchStream ── TouchService ── Digitizer ── IOHIDFamily
                校验并解码    换成十指报告     出错时重启     按屏提交报告
```

| 文件 | 负责 |
| --- | --- |
| [TouchPower](../package/touch/TouchPower.c) | 上电、复位、读取型号，以及关闭 |
| [TouchDma](../package/touch/TouchDma.c) | 不能用 FIFO 时的传输 |
| [Goodix](../package/touch/Goodix.c) | 识别控制器，校验一帧数据，换算成像素 |
| [TouchStream](../package/touch/TouchStream.c) | 生成报告。对方暂时不收就保留，不丢也不重复 |
| [TouchService](../package/touch/TouchService.c) | 管理两块屏，出错就断电重启，连续失败才放弃 |
| [Peripherals](../package/iokit/Peripherals.cpp) | 内核里的宿主，提供寄存器、定时和工作队列 |
| [MdrDigitizer](../package/iokit/MdrDigitizer.cpp) | 每块屏单独发布一个 HID 设备，提交带时间戳的报告 |

两块屏互不影响，其中一块坏了，另一块照常工作。

## 为什么默认不启动

需要同时满足两个条件：

1. 设备树的 `peripherals` 节点启用。[board.py](../tools/board.py) 目前拒绝这样做。
2. 对应的触控节点写入 `xiaomi,confirmed-capture`，内容是从真机读到的邮箱地址、方向和传感器编号。

两块屏都没有这些数值时，服务不访问任何寄存器。

## 上电顺序

1. 打开 IOVDD，等 3 毫秒。
2. 打开 AVDD，等 15 毫秒。
3. 配置 SPI 引脚。必须在释放复位之前，这样芯片启动时片选是空闲的。
4. 释放复位，等 204 毫秒，读取型号和版本。两者都和[设备树](../dts/madrid.dts)一致才继续。

关闭时顺序相反，再次上电前至少等 10 毫秒。等待时间不短于原厂驱动。

### 控制器报告的版本

| | 主屏 | 背屏 |
| --- | --- | --- |
| 型号 | `9926N` | `9615V` |
| 版本 | `05 80 ff 46` | `05 80 03 27` |

这两组值在 `OS4.0.37.0.XEOCNXM` 的固件文件里和 2027-01-02 的真机读数里相同。系统更新可能会换触控固件，换了以后驱动不启动，要先读出新值再改设备树。

**背屏熄灭时会看到另一个程序。** 在 Android 里，背屏关着时控制器报告型号 `GEST`、版本 `00 01 01 04`，这是只识别手势的程序，不送触点坐标。我们的驱动遇到它会拒绝，不会按错误的格式解码。驱动每次启动都先复位，控制器应当重新运行正常的固件（推断）；如果第一次真机启动时背屏触控没有出现，先查这里。

## FIFO 和 DMA

按原厂固件的设置，这两个 SPI 引擎不能使用 FIFO。驱动上电时会检查，确实不能用就改走引擎自带的 DMA。

这时触控芯片只能访问四页内存，每块屏一页发送、一页接收，写错地址也碰不到别处。同一个包装器上还有 NFC 和无线充电，它们不能再用这种 DMA。

## 接入 IOHIDFamily（模拟验证）

`MdrDigitizer` 继承系统组件 IOHIDFamily 里的 `IOHIDDevice`。内核链接时还没有这个类。加载组件并核对父类大小后才注册子类；编译时把 51 个方法引用转到[跳板表](../package/iokit/abi/ios27-24A446-v57ap/IOHIDBindings.S)。

跳板表对应 V57AP 24A446。K2 用 [hid_bindings.py](../tools/hid_bindings.py) 回读链接后的指令，检查滑移量引用以及 51 个地址与表中记录是否一致。[K3](hid-target.md) 还须独立核对目标系统组件里的实际地址，换系统版本后必须重新生成并复验。

每块屏使用自己的位置编号、工作队列和报告缓冲。输入报告 1 共 62 字节，坐标按竖屏像素表示；特性报告 2 返回最多十个触点。拒收后重试保留原时间戳。关闭时先释放已送达的触点，再撤下设备。撤下失败时可再次关闭，已经送达的抬手不会重复。下一次打开使用新的会话编号，旧事件不会进入新会话。

模拟测试使用替身接收报告。目标系统的跳板核对和实际触控操作仍需分别验证，见[任务 K3 和 D5](roadmap.md)。

## 离线工具

都只需要 Python，不需要手机。

**回放触控数据，判断屏幕方向**

```sh
python3 tools/touch_replay.py tests/fixtures/touch-90.json --frames
```

把一组触点按每种可能的方向换算，和目标位置比较。误差都在 12 像素以内，并且明显好于另一种方向，才给出结论，否则输出 `undetermined` 和原因。

输入是 JSON，可以照着 [touch-90.json](../tests/fixtures/touch-90.json) 写：

| 字段 | 含义 |
| --- | --- |
| `screens` | 每块屏的坐标范围和来源。只有来源是 `controller` 的数据能用来判断方向 |
| `frames[].seq` | 每块屏从 0 开始连续编号 |
| `frames[].updates` | 有变化的触点。`slot` 为 0 到 9，`id` 为 -1 表示抬手 |
| `frames[].target` | 这个触点实际对准的像素 |
| `frames[].dropped`、`snapshot` | 标记丢帧，以及之后用完整的十个触点恢复 |

**把安卓的点按记录转成上面的格式**

```sh
python3 tools/touch_capture.py --targets tests/fixtures/android-taps.json --input tests/fixtures/android-taps.txt
```

输入是 `getevent` 的输出，要求一根手指依次点四个角区和中心。结果不含时间、设备名称和压力。安卓的坐标由小米的程序从原始数据算出，[不是控制器给的](vendor-parts.md#触控)，所以它**不能**用来判断控制器的方向和边缘。

`--collect` 可以直接从连接的手机读取，只支持主屏，还没有在真机上试过。它只用普通 ADB 权限，不注入触摸，读到五次点按就结束。开始前请打开一个没有隐私内容的画面。

## 测试

```sh
python3 tools/check.py touch touch_protocol touch_replay touch_capture digitizer hid_bindings
```

模拟的电路板会检查每次寄存器访问的时机，并让每次访问依次出错。测试还会拒收报告、缺少芯片、反复重启，并逐字节核对十指报告。

## 等待真机确认

- 控制器上电后默认用哪种坐标方式。原厂驱动用命令 `0x90` 开关原始数据，`0x91` 开关坐标，本仓库还没有发送它们，见[两种工作方式](vendor-parts.md#触控)
- 两个 SPI 引擎是否允许 FIFO，是否已经装好固件
- 邮箱地址、传感器编号和背屏方向
- 屏幕最边缘的坐标。目前把等于网格长度的值当作最后一个像素
