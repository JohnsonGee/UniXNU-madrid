# 官方包里有什么，每个部件怎么用

小米的完整安装包里有这台手机的全部固件、调校参数和驱动模块。这里记录盘点结果，以及每个部件打算走哪条路。

> [!NOTE]
> 结果来自 2027-01-02 对 `OS4.0.37.0.XEOCNXM` 完整包的离线检查，没有连接手机。包的 MD5 与文件名里的前缀一致，取出的分区与包内记录的 SHA-256 一致，设备树和 40 个充电模块与仓库使用的版本相同。

## 结论

- **固件**：全部用原厂的。它们带签名，在各自的小处理器上运行，和主系统是不是 Android 没有关系。
- **调校参数**：尽量用原厂的。有几类只有 Android 里的原厂程序读得懂，拿到文件也不能直接用，见[参数](#参数)。
- **驱动模块**：只有小而独立的策略模块适合像[充电](charging.md)那样原样运行。大驱动都要自己写，行为参照原厂。

**大驱动为什么不能原样运行：** iOS 的内核使用 16 KB 内存页，GPU、相机、视频和 Wi-Fi 的原厂模块只有 4 KB 页的版本，还会直接管理内存页。它们需要的 Linux 函数也多得多：

| 模块 | 代码 | 需要的 Linux 函数 | 充电环境里还没有的 | 16 KB 页版本 |
| --- | --- | --- | --- | --- |
| 充电，40 个，已经能运行 | 495 KB | 228 | 0 | 有 |
| 无线充电，7 个 | 176 KB | 88 | **20** | 有 |
| 温控接口 | 13 KB | 53 | 20 | 有 |
| 马达 | 151 KB | 87 | 39 | 有 |
| 功放 | 109 KB | 106 | 48 | 没有 |
| 触控，3 个 | 497 KB | 236 | 127 | 没有 |
| 视频 | 435 KB | 301 | 241 | 没有 |
| 相机 | 2,264 KB | 505 | 390 | 没有 |
| GPU | 873 KB | 569 | 463 | 没有 |
| Wi-Fi，10 个 | 7,589 KB | 805 | 663 | 主要模块没有 |
| 显示 | 2,458 KB | 895 | 751 | 主要模块有 |

16 KB 页的模块在 `vendor_boot` 的 `16K` 段里，共 438 个。充电用的就是这一套，不是 `vendor_dlkm` 里同名的 4 KB 版本。

## 每个部件走哪条路

「原厂模块」指在 Linux 运行环境里原样运行，「自己写」指按原厂行为实现。

| 部件 | 驱动 | 从包里用什么 | 任务 |
| --- | --- | --- | --- |
| 有线充电 | 原厂模块，已经接好 | 40 个模块、设备树参数 | P1、P2 |
| 无线充电 | **原厂模块，下一个最合适的** | 7 个模块 | 还没有任务 |
| Wi-Fi | 自己写：给 UniXNU 的 Ath12kWifi 加上 WCN8850 | 固件、`bd_madrid*` 板级文件、地区表 | N1.1、N1、N2 |
| 蓝牙 | 自己写：协议用 UniXNU 的 QcaBluetooth，另加 SPI 传输 | 固件和按板号区分的参数 | N1、N3 |
| 基带 | 自己写：参照 UniXNU 的 QcomSdx70Baseband，换成 IPA 7.0 | `modem.*`、运营商配置、IPA 固件 | R1.1 到 R1.5 |
| 音频 | 自己写：启动 ADSP，用 AudioReach 协议控制 | ADSP 固件、调音文件 `Mi_acdb_cal.acdb`、通路表 | A2.1、A2.3 |
| 功放 | 自己写初始化。**喇叭保护算法在 ADSP 固件里**，不在驱动里 | `tfa98xx.cnt` | A2.3 |
| 马达 | 自己写。[按时间振动和播放点按](haptic.md)已经写好，点按的波形直接用原厂的 | `haptic_ram.bin`、两百多个 `*_RTP.bin` | A2.2 |
| 传感器 | 自己写：向 ADSP 订阅数据，并替它读写配置文件 | ADSP 固件、传感器配置 JSON | A3.1、A3 |
| 触控 | 继续用[现有驱动](touch.md)，见[触控](#触控) | 不用，芯片里通常已经有固件和参数 | T2.1、T2 |
| 显示 | 自己写：[通过显示协处理器](display.md) | 协处理器固件、面板指令、亮度和色彩表 | D1、D2 |
| GPU | 自己写：公共仓库的驱动，接 UniXNU 的 NativeMetal | `gen81100_*` 四个文件 | G1.1、G1 |
| 视频 | 自己写：参照 UniXNU 的 QcomIris，换成 VPU 5.0 | `vpu50_2v.mbn` | V1.1 |
| 相机 | 自己写：先出 RAW，再用 GPU 处理 | 传感器设置，要先写解析工具 | C1、C2.1 |
| 温控 | 自己写，[充电部分已经有](charging.md#温控) | 温控配置是加密的，不能直接读 | P3 |

指纹、支付、NFC、UWB、红外和卫星通信暂时不做。指纹和支付离不开小米的安全系统，其余可以以后再加。

Linux 主线的 `ath12k` 到 2027-01-02 还不认识 WCN8850（`17cb:1111`），所以 Wi-Fi 要自己补上芯片定义。UniXNU 里与它最接近的是 WCN7850。

### 触控

从原厂文件看，Android 平时不用触控芯片算出的坐标。控制器有两种工作方式：

| | 芯片算坐标 | 主机算坐标 |
| --- | --- | --- |
| 芯片送出什么 | 最多十个触点 | 整屏的原始电容数据 |
| 谁来计算 | 芯片 | Android 程序 `libtouchreport_alg.so` |
| 谁在用 | 本仓库的驱动 | 小米的 Android |

原厂驱动用命令 `0x90` 开关原始数据，用 `0x91` 开关坐标，而且总是一开一关。由此得到：

- 本仓库的驱动要在上电后明确选择坐标方式，不能假定默认值。
- Android 里 `getevent` 的坐标来自小米的算法，**不能用来校准控制器**，包括屏幕边缘和背屏方向。
- 小米的防误触和边缘处理在那个 Android 程序里，用不上。先用芯片自己的坐标，效果不够再考虑移植算法。
- **版本号已经核对。** 包里的触控固件是 `05 80 ff 46`（主屏）和 `05 80 03 27`（背屏），和[真机读数](phone-tasks.md#读到的结果)一致，[madrid.dts](../dts/madrid.dts) 已经改成这两个值。驱动要求完全一致，不一致就不启动。

### 功放

ADSP 固件里有功放厂家的保护模块 `capi_tfadsp_rx`，而 `tfa98xx.cnt` 给芯片的算法补丁是空的。由此推断，根据电压和电流限制喇叭温度与振幅的工作在 ADSP 里完成，原厂驱动只写入初始设置。所以音频必须经过 ADSP，不能绕开它直接给功放送声音。接口、时隙和保护模块的位置见[声音硬件](audio-hardware.md)。原厂模块可以作为备选，但它不是保护的关键。

## 固件

| 部件 | 分区里的位置 | 文件 | 版本 |
| --- | --- | --- | --- |
| Wi-Fi | `modem:/image/fig` | `amss20.bin`、`phy_ucode20.elf`、`aux_ucode20.elf`、`tmel_fig_20.elf`、`bd_madrid*.elf`、`regdb_xiaomi.bin` | WLAN.CNG.1.0-02416 |
| 蓝牙 | `bluetooth:/image` | `cgobtfw20.mbn`、`cgobtfw20.tlv`、`cgobtnv20.b*` | BTFW.CONGO.2.0.0-00341.1 |
| 基带 | `modemfirmware:/image` | `modem.*`、`modem_dtb.*`、`modem_pr` | — |
| 基带数据通道 | `modem:/image` | `ipa_fws.*`、`fw_ipa_gsi_7.0_h.elf` | IPA 7.0 |
| ADSP | `modem:/image`，动态模块在 `dsp` | `adsp.*`、`adsp_dtb.*`、`adsp*.jsn` | LPAIDSP.HT.1.6-00734.5 |
| CDSP | `modem:/image`，动态模块在 `dsp` | `cdsp.*`、`cdsp_dtb.*` | CDSP.HT.3.6-00517.3 |
| SoCCP（USB 口和充电） | `soccp:/image` | `soccp.mbn`、`soccp_dtb.mbn` | SOCCP.FW.3.0-00117.1 |
| 显示协处理器 | `dcp:/image`，`odm:/firmware` 里有相同的一份 | `dcp.mbn`、`dcp_dtb.mbn` | DCP.FW.2.0-00113.147 |
| GPU | `vendor:/firmware`，`odm:/firmware` | `gen81100_sqe.fw`、`gen81100_gmu.bin`、`gen81100_aqe.fw`；`gen81100_zap.mbn` | — |
| 视频 | `odm:/firmware` | `vpu50_2v.mbn` | vfw-5.0 rel0043 |
| 相机协处理器 | `odm:/firmware` | `CAMERA_ICP.mbn`、`CAMERA_ICP_1.mbn` | CICP.FW.10.0.0-00002 |
| 触控 | `odm:/firmware` | 主屏 `goodix9926_firmware_madrid.bin`，背屏 `goodix_firmware_madrid_csot.bin` | `05 80 ff 46`、`05 80 03 27`，真机相同 |

`modem:/image/fig` 里文件名带 `20` 的给第 2 版芯片，不带的给第 1 版。用哪一份，以及用哪个板级文件，还不知道：芯片版本和板号不在[内核日志](phone-tasks.md#读到的结果)里，要另找来源。

## 参数

| 参数 | 位置 | 能不能直接用 |
| --- | --- | --- |
| Wi-Fi、蓝牙的板级参数 | 与固件在一起 | 能，原样交给芯片 |
| 传感器配置，45 个 JSON | `odm:/etc/sensors/config`，入口是 `vendor:/etc/sensors/sns_reg_config` | 能，由 ADSP 自己读取，系统只提供文件服务。[它怎样读](sensor-hardware.md#adsp-要读哪些文件) |
| 马达波形 | `odm:/firmware` | 能，原样送给芯片。[格式、每种点按用哪一段，以及升压和刹车设置](haptic-hardware.md) |
| 功放设置 | `odm:/firmware/tfa98xx.cnt` | 能，要写一个读取容器格式的小工具 |
| 面板指令和时序 | 设备树 | 能，[显示模式](display.md)已经从这里生成 |
| 亮度和色彩表 | `odm:/etc/display`、`odm:/etc/disp0`、`odm:/etc/disp1` | 大部分是 JSON、CSV 和文本，要转换 |
| 音频调音 | `odm:/etc/acdbdata/Mi/Mi_acdb_cal.acdb` | 要解析。[AudioReach 的公开设计](https://audioreach.github.io/design/args_design.html)说明了由谁读取 |
| 声音通路 | `odm:/etc/audio/sku_art` | 是 XML，可以转成自己的路由表 |
| 相机传感器设置，9 种模组 | `odm:/lib64/camera/com.qti.sensormodule.madrid_*.bin` | 要解析，格式只有高通的相机程序使用 |
| 相机画质，336 MB | `odm:/lib64/camera/com.qti.tuned.madrid_*.bin` | 基本不能，只对高通的图像处理流程有意义 |
| 相机算法模型 | `odm:/etc/camera` | 不能，依赖小米的 Android 程序 |
| 温控配置 | `odm:/etc/thermal-*.conf` | 不能直接读，内容加密 |
| 主机触控算法的参数 | `odm:/firmware/*thp_config.cfg` | 不能直接读，也用不上 |

四颗相机对应 9 种模组：主摄 4 种，长焦和前摄各 2 种，超广角 1 种。这台手机装的是 `wide_c`、`front_b`、`ultra_a` 和 `tele_a`，见[真机读数](phone-tasks.md#读到的结果)。别的手机可能不同。

## 包里没有的数据

下面这些每台手机都不同，出厂时写进手机，丢了找不回来：

| 数据 | 在手机的哪里 | 没有会怎样 |
| --- | --- | --- |
| 基带的射频校准和身份 | `modemst1`、`modemst2`、`fsg`、`fsc` | 没有信号。**任何时候都不能写** |
| Wi-Fi、蓝牙地址 | `persist` 的 `wlan`、`bluetooth` | 只能用临时地址 |
| Wi-Fi 产线校准 | `persist` 的 `factory/wlan` | 功率和灵敏度可能变差 |
| 功放与喇叭校准 | `persist` 的 `audio/tfa_calr.bin` | 保护不准，不能开大音量 |
| 马达的共振频率 | `persist` 的 `haptics/vib_cal_*` | 振动变弱或有杂音 |
| 传感器校准 | `persist` 的 `sensors` | 亮度、方向和气压有偏差 |
| 相机对焦和防抖校准 | `persist` 的 `camera`，以及模组里的存储芯片 | 对焦慢，防抖有偏差 |
| 屏幕校准 | `persist` 的 `display`，以及面板内部 | 颜色略有差别 |
| 分区表、芯片熔丝 | 存储芯片，处理器 | 要在手机上读 |
| 密钥、指纹、支付 | `persist` 的 `data`、`mitee` 等 | 不使用，也不读取 |

安装工具以后直接在手机里复制需要的校准文件，不用机主把它们导出来。哪些要先看一眼，见[手机任务清单](phone-tasks.md)。

## 自己核对

`payload.bin` 是 Android 的标准格式。取出分区后用 SHA-256 核对，摘要不同就不是这个版本。`vendor`、`odm` 和 `*_dlkm` 是 EROFS，`dsp` 是 ext4，其余固件分区是 FAT。

| 分区 | SHA-256 |
| --- | --- |
| `modem` | `75ab45edd7fab9e7e5d9964502f15cff3689798682796ace595bb5889d94fa68` |
| `modemfirmware` | `cdae68c23d87465a630bc98a3305a8e1ebd94b0e3024ccf00d4e89f506d962a6` |
| `bluetooth` | `0a4d4740133f35c823b5439def3201a192046a462517f63ad7ef2c327363d9be` |
| `dsp` | `8180927c8ef995da4994b169726cb21d58b73102344108faa16865bce8579141` |
| `soccp` | `b6508d8e4910761e035a5e7a449963a59c64cdb5edc779ebe02e6d660c4547fd` |
| `dcp` | `97ad023185299c869224e71179f38d08b03aae679b10f465750c22e2851b6279` |
| `vendor` | `a21587a4092296c6fb3033702d5424b91fd8ce541e074bbef3d1c3d72e0fbcf0` |
| `odm` | `e3d5da953d7f674337a8cdda331d4a4fe76f92c7a0aee6d5e9249e4cbd7884ba` |
| `vendor_dlkm` | `f27d11603197eb0c35ebd6ba83a247961d6b7f787df7c767e1b67f65d07562e7` |
| `vendor_boot` | `c8651a3edc232b4b0b85605792ee70b5a25f72741352e22a7715492c329687e5` |
| `boot` | `563d77079ea40aee20b3afa190d672476af5d9c9d31c8349f556d7b40c392f81` |
| `dtbo` | `7f2e16cf40d948a8f0e9994511c45c51adce043f9a7581b827842e32b0dacb95` |

**不要上传任何文件。** 固件、模块和参数归小米、高通和其他厂商所有，只放在自己的电脑上。仓库只记录名字、来源、用途和摘要。
