# 播放和录音

声音由[音频处理器 ADSP](adsp.md) 送到扬声器，或从麦克风取回。[AudioService](../package/remote/AudioService.h) 管理三条路：扬声器、听筒和麦克风。

> [!NOTE]
> 目前只在模拟器里验证过，没有在真机上出过声音。听筒和麦克风的[硬件接口](audio-hardware.md)已经填好，扬声器还没有保护，所以保持关闭。功放也不在这里打开。

和 ADSP 通信的部分在 SoC 公共仓库的 [ArtAudio](https://github.com/JohnsonGee/UniXNU-sm8975-common/blob/main/docs/kits/audio.md)，它使用高通的 AudioReach 协议。这里管三条路、内存和回调。

## 怎么用

```c
mdr_audio_endpoints(owner.endpoints);               // 这台手机的接口，没有扬声器
mdr_audio_open(&audio, &owner);                     // 三条路的接口和内存
adsp_owner.audio = &audio;                          // 再打开 ADSP 服务
mdr_audio_start(&audio, MDR_AUDIO_SPEAKER, &sound); // ADSP 就绪后才会返回 true
mdr_audio_stop(&audio, MDR_AUDIO_SPEAKER);
```

`sound` 里有两个回调，都在运行 `mdr_adsp_run` 的那个线程里调用：

| 回调 | 什么时候 |
| --- | --- |
| `samples` | 播放时填满一段，返回填了多少；录音时取走一段 |
| `ended` | 只调用一次，表示结束，而且这段内存已经可以收回 |

内存里的格式不用和硬件接口一致，ADSP 会转换采样率、声道数和位数。

## 声音的规则

- **填不满就是静音。** 一段只填了一部分，剩下的补零。完全没来得及填，ADSP 没有数据可放，也是静音。旧的声音不会重放，后面的从断开处接着放。
- **停止后不再取数据。** `mdr_audio_stop` 返回后，`samples` 不会再被调用，在回调里停止也一样。ADSP 迟到的回执带着上一次的编号，会被忽略。
- **内存等 ADSP 放手。** `ended` 之前 ADSP 可能还在读写这段内存。它拒绝放手，或 5 秒没有回应，就重启 ADSP，等安全世界确认停止后再调用 `ended`。
- **ADSP 崩溃时**，所有声音都以失败结束。ADSP 恢复后可以马上重新开始。
- **同一个接口的同一个方向**只能有一路声音。扬声器和听筒如果共用接口，要先停一个再开另一个。

播放或录音时，`mdr_adsp_run` 每 2 毫秒要来一次，平时是 10 毫秒。

## 硬件接口

`mdr_audio_endpoints` 给出这台手机的接口，数据来自小米官方包，见[声音硬件](audio-hardware.md)：

| 路线 | 接口 | 状态 |
| --- | --- | --- |
| 听筒 | 时隙接口 4，时隙 0，48 kHz，32 位，单声道，时钟由 ADSP 给出 | 已填好。功放要先切到听筒方式，否则顶部喇叭会当扬声器响 |
| 麦克风 | 编解码模块 10，接口 1，底部主麦克风和顶部麦克风，48 kHz，24 位，双声道 | 已填好。还缺供电、引脚和录音模块的小驱动 |
| 扬声器 | 和听筒相同，时隙 0 到 2 | **保持关闭。** 声音通路里没有保护模块，声音大时会损坏喇叭 |

手机上要读的已经读完：喇叭校准值能读到，声卡的实际格式[读不到](phone-tasks.md#读到的结果)，要用实际播放来确认。

## 接进内核还缺什么

- [启动 ADSP 还缺的部分](adsp.md#接进内核还缺什么)。
- 麦克风的[供电、引脚和录音模块](audio-hardware.md#麦克风)。
- IOKit 一侧：线程、连续且不缓存的内存、SMMU 映射，以及 iOS 看到的声卡。
- 功放、听筒切换、音量和扬声器保护，属于 [A2.3](roadmap.md)。

## 怎样验证

```sh
python3 tools/check.py audio_service
```

[测试](../tests/test_audio_service.py)让板级代码和 SoC 公共仓库的驱动一起运行，对面是模拟的 ADSP。一段已知的波形从内存播到模拟接口，再从同一个接口录回来，逐个采样比较，两个声道各在原位。另外检查不同的采样率、填不满的静音、在回调里停止、崩溃和没有回应时的重启，以及停止未确认时内存不归还。这台手机自己的接口也逐项核对，并确认扬声器不能启动。

模拟的 ADSP 按公开的 Linux 内核写成，没有和原厂固件对照过。
