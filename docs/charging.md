# 电池、充电与温控

快充很复杂，做错了会伤电池。所以这里**不重写原厂策略**，而是让手机自带的 40 个充电模块原样运行，外面再加一层独立的保护。

> [!CAUTION]
> 目前只在模拟器里跑通，没有接过真电池。设备树的 `charger` 节点默认关闭，电荷泵还有单独的开关。

## 组成

```text
iOS 电源服务
     │
  Battery            上报电量，也是模块在内核里的宿主
     │
原厂模块 40 个 ── charging/linux      模块需要的 228 个 Linux 函数
     │
ChargePolicy         温控、看护、写入白名单
     │
     ├── ChargerBus ── 电荷泵 SC8585、电量计 BQ27Z561、8 路温度
     └── SoccpLink  ── SoCCP 固件：USB 口、PD 协议、普通充电
```

| 文件 | 说明 |
| --- | --- |
| [Battery.cpp](../package/iokit/Battery.cpp) | 没有安装模块时只上报电量 |
| [ChargePolicy.c](../package/charging/ChargePolicy.c) | 代替安卓的温控服务 |
| [ChargerBus.c](../package/charging/ChargerBus.c) | 充电专用的 I²C、引脚和温度采集 |
| [SoccpLink.c](../package/charging/SoccpLink.c) | 只和 SoCCP 收发消息，不启动也不停止它 |
| [charging/linux](../package/charging/linux) | Linux 运行环境。移植到别处时看 [LinuxPort.h](../package/charging/linux/LinuxPort.h) |

## 保护

独立的看护每秒绕过原厂模块，直接读一次电量计：

| 情况 | 动作 |
| --- | --- |
| 电压超过 4580 mV，连续 3 次 | 关闭电荷泵，重新插拔才恢复 |
| 电流超过 19.5 A，连续 3 次 | 同上 |
| 电池低于 5 °C 或高于 52 °C，连续 3 次 | 同上 |
| 连续 5 次读不到电量计 | 同上 |
| 温度传感器没有应答，或电池型号不符 | 不允许打开电荷泵 |
| 内核卡死 | 电荷泵芯片的 5 秒看门狗到期，自己停下 |
| 模块发现自身状态损坏 | 先关电荷泵，再停止所有模块。电量继续上报 |

此外：

- 看门狗必须先打开并读回确认，电荷泵才能启动。
- 模块只能写白名单里的寄存器。运输模式、关机、反向供电和电量计参数一律拒绝。

## 温控

安卓的 `mi_thermald` 不在模块里，所以按它的配置重新实现。用电池和 6 个主板温度估算机身表面温度，取最热的一面：

| 表面温度 | 充电电流 |
| --- | --- |
| 33 °C | 开始限制 |
| 41 °C | 最多 4.2 A |
| 46 °C | 0.3 A |

中间共 8 档，较高的档位连续调节。

## 原厂模块各管什么

| 模块 | 内容 |
| --- | --- |
| `mca_strategy_quickchg_comp` | 快充主流程，选择 1:1、2:1 或 4:1 |
| `mca_strategy_buckchg`、`mca_buckchg_jeita`、`mca_strategy_pulsechg` | 普通充电、温度分档、末端充电 |
| `mca_strategy_fg_comp`、`bq27z561` | 电量和充满判断 |
| `mca_charger_thermal` | 把温控档位换算成电流上限 |
| `mca_connector_antiburn`、`mca_lpd_detect`、`mca_vbat_ovp_monitor`、`mca_bmd` | 接口过热、进液、过压、电池在位 |
| `mca_pd_auth`、`qcom_adsp_pd_protocol`、`mca_protocol_*` | 适配器识别，PD 和 PPS |
| `sc8581` | 电荷泵驱动 |
| `mca_qcom_subpmic_proxy`、`mca_adsp_glink` | 和 SoCCP 固件通信 |
| `mca_voter`、`mca_event`、`mca_workqueue` 等 | 模块之间的协作 |

## 安装模块

模块归原厂所有，仓库不提供。要用 `vendor_boot` 里 `16K` 段的那一套，它们为 16 KB 内存页编译；`vendor_dlkm` 里同名的文件是 4 KB 版本，摘要对不上，见[官方包盘点](vendor-parts.md)。编译出的库给它们留了空位，链接进内核后，用你自己手机固件里的文件在本机填入：

```sh
python3 tools/install_modules.py kernel.macho --check
python3 tools/install_modules.py kernel.macho --modules modules --tree merged.dtb --output kernel.charging.macho
```

第一条只检查内核是否具备空位和接口。第二条填入模块，要在预链接之前做。版本必须是 `OS4.0.37.0.XEOCNXM`，摘要不符会被拒绝。

**填入模块后的内核含有原厂代码，不要分享。**

## 测试

```sh
python3 tools/check.py battery charger charging_service soccp
MDR_MODULES=modules MDR_TREE=merged.dtb python3 tools/check.py charging    # 需要 unicorn 和自己的固件
```

第二条在 Unicorn 里执行编译给 iOS 的代码和原厂模块，连接[模拟的电池、适配器和固件](../tests/charging/plant.py)，共 20 个场景。模拟的 100 W 适配器选中 4:1，输入约 69 W。这是模型的数字，不代表真机功率。

## 目前的限制

- 小米私有快充和无线充电没有启用，所有适配器按标准 PD 和 PPS 处理。无线充电另有 7 个原厂模块，只比现在多需要 20 个 Linux 函数，[适合用同样的办法接上](vendor-parts.md)。
- 适配器功率没有上报给 iOS。
- 安卓用密钥验证电池，这里没有密钥，只核对功率等级。

## 第一次上真机

严格按顺序，上一步有记录再做下一步：

1. 只读电量和温度，和安卓对比。
2. 普通充电，确认温控有效。
3. 用低功率确认看门狗会按时停泵。它的寄存器定义来自小米公开的 [SC8581 驱动](https://github.com/xiaomi-onyx-dev/android_kernel_xiaomi_sm8735/blob/09a5a27/drivers/power/supply/mca/mca_hardware_ic/charge_pump_ic/sc8581/inc/sc8581_reg.h)，在 SC8585 上还没验证过。
4. 最后才加上 `xiaomi,allow-charge-pump`，逐步提高功率。
