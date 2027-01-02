<!-- SPDX-License-Identifier: MPL-2.0 -->
<!-- Copyright (c) 2027, JohnsonGee -->

# 虚拟板的显示屏

iOS 的图形服务只认 Apple 的显示驱动类。没有它时，`SpringBoard` 一启动就断言失败：FrontBoardServices 要求至少有一块显示屏。这一页说明怎样在 [QEMU 虚拟板](virtual-board.md)上给 iOS 一块屏，以及走到了哪里。

> [!NOTE]
> 还在做。驱动已经启动并登记了屏幕，`SpringBoard` 不再因此中止，`backboardd` 也打开了它。还没有收到过 iOS 的画面。

| 文件 | 内容 |
| --- | --- |
| [MdrFramebuffer.cpp](../package/iokit/MdrFramebuffer.cpp) | iOS 打开的显示屏，是 `IOMobileFramebufferLegacy` 的子类。收到一帧后复制到给它的内存 |
| [VirtualDisplay.cpp](../package/iokit/VirtualDisplay.cpp) | 匹配虚拟板的 `virtual-display` 节点，把固件留下的画面内存交给上面的类 |
| [Swap.c](../package/display/Swap.c) | 读懂一次换帧的请求，判断这块屏能不能显示，再逐行复制。不调用内核，可以在电脑上测试 |
| [IOMobileFramebufferLegacy.inc](../package/iokit/abi/ios27-24A446-v57ap/IOMobileFramebufferLegacy.inc) | V57AP 里这个类的虚表：每个槽位的签名区分值、地址和声明 |
| [framebuffer_bindings.py](../tools/framebuffer_bindings.py) | 由上表生成跳板，并改写 `MdrFramebuffer` 虚表里的区分值 |
| [framebuffer_target.py](../tools/framebuffer_target.py) | 把表和已链接的内核与真实的组件逐项比较 |

手机的设备树没有 `virtual-display` 节点，所以这里的代码在手机上不会启动。手机的屏幕走[另一条路](display.md)。

## 画面从哪里到哪里

```text
backboardd ── 换帧请求 ── IOMobileGraphicsFamily ── MdrFramebuffer ── 固件留下的画面内存 ── QEMU 的 ramfb
                                 │                         │
                            排队、校验客户端          只接受一层全屏 BGRA，复制一次
```

- **画面内存。** UEFI 在 QEMU 的 `ramfb` 上建立 1024 × 768 的画面，DarwinBoot 把地址写进启动参数，XNU 用它显示文字。驱动从 `PE_current_console()` 取得同一块内存。
- **启动的时机。** `IOMobileGraphicsFamily` 是组件，要等内核可以装入组件之后才能登记子类。`MdrVirtualDisplay` 因此每 100 毫秒看一次 `IOBSD` 资源，最多等 10 秒。
- **电源。** 驱动加入电源树并立即打开。组件收到面板通电的状态之前，会让所有客户端等待。

## 接口从哪里来

`IOMobileGraphicsFamily` 没有公开源码，这个版本也没有符号。类有 379 个槽位，前 168 个来自 `IOService`，对象大小是 `0x1dd8`。表里的内容都从 V57AP 的组件读出：

| 内容 | 依据 |
| --- | --- |
| 类和虚表 | 唯一一处登记代码把名字 `IOMobileFramebufferLegacy`、父类和大小交给 `OSMetaClass`；`getMetaClass()` 返回这个类的虚表只有一张 |
| 槽位的地址和区分值 | 虚表自己的指针 |
| 必须由子类实现的方法 | 指向内核里“没有实现”函数的槽位，共 9 个 |
| 参数和作用 | 读组件里的调用者和默认实现。**只有起了名字的方法读过**，其余叫 `methodN`，不能调用 |

**有 4 个槽位的区分值不能照抄。** 214、216、257 和 258 由父类先声明，调用者用的是父类声明的区分值，而这张虚表里登记的是重新声明之后的值。照抄时调用会触发认证失败，表里写的是调用者用的值。

clang 按我们写的方法名计算区分值，与原厂的名字不同，所以 `framebuffer_bindings.py` 在汇编阶段把 `MdrFramebuffer` 虚表的区分值逐个改成表里的。

**不能写 `父类::方法()`。** 内核按组件的 ABI 编译（`-mkernel`），这种写法也会去查父类的虚表，而父类的虚表在组件里，内核链接时没有。所以代码经 5 个普通的 C 函数调用父类，构造和析构也改为直接用 `IOService` 的，原厂的构造函数除此之外没有做别的事。

## 一次换帧

客户端交来的结构里，只用到下面几项，偏移写在 [Swap.c](../package/display/Swap.c)：

| 内容 | 接受什么 |
| --- | --- |
| 图层 | 最多一层，也可以是全黑 |
| 源区域、目标区域 | 都等于整个屏幕，不缩放、不旋转 |
| 背景 | 黑色 |
| 选项 | 全部为 0 |
| 像素格式 | `BGRA`，单平面，不小于屏幕 |

其余的请求返回错误，日志写 `MdrFramebuffer: refused a swap` 和原因。驱动声明只有一个图层，所以 iOS 的合成器先把所有窗口画成一张图再交过来。没有 GPU 时由 CPU 合成。

`validateSwap` 先检查，`kickSwaps` 在组件持有自己的锁时取出队首，复制，再让组件完成这一次换帧并通知客户端。队列的链接不符合预期时停止处理，不猜测。

## 核对接口（K3）

```sh
python3 tools/framebuffer_target.py --apple /path/to/extracted-ipsw                          # 只核对表
python3 tools/framebuffer_target.py --apple /path/to/extracted-ipsw --work /path/to/k2-work  # 也核对已链接的内核
```

参数与 [hid_target.py](hid-target.md#本地运行) 相同，也要在 K4 覆盖内核之前运行。带 `--work` 时还检查内核里的每个跳板，以及 `MdrFramebuffer` 虚表的 379 项的区分值是否与调用者用的一致。
