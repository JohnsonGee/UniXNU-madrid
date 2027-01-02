# Running iOS 27 on the Xiaomi 18 Pro Max

[![Check](https://github.com/JohnsonGee/UniXNU-madrid/actions/workflows/check.yml/badge.svg)](https://github.com/JohnsonGee/UniXNU-madrid/actions/workflows/check.yml)
[![MPL-2.0](https://img.shields.io/badge/license-MPL--2.0-blue)](LICENSE)

[中文](README.md) | English

`madrid` is the code name of the phone, which has a Snapdragon 8 Elite Extreme Gen 6. The project builds on [UniXNU](https://github.com/UniXNU/UniXNU). Its goal is to start iOS 27 and then to support all of the hardware.

> [!WARNING]
> **This cannot be installed yet.** The image for the phone was only made offline. It was never started and is not offered for download. Results come from host builds, offline checks, simulated hardware and QEMU. Nothing has run on a phone. Do not flash anything.

## Progress

Updated 2027-01-02. [M1, the kernel and its boot environment](docs/roadmap.md#m1-内核与启动环境), is **finished**. It was verified by builds and in QEMU, without a phone:

- **K4 has passed.** The kernel and the system components of V57AP [prelink on macOS](docs/prelink-check.md) without a gap.
- **K5 has passed.** The same kernel [starts in QEMU](docs/virtual-board.md), enters IOKit and matches the board services. Both passed in [one run](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511).
- **The current stage is [M3, storage and system start](docs/roadmap.md#m3-存储与系统启动).** S4 has passed: in QEMU, the kernel authenticates the system volume of iOS 27.0.1 on a virtual disk, mounts it read-only and [starts its original `launchd`](docs/system-volume.md). S5 has passed too: `launchd` goes through all of its boot tasks with a [data volume that can be written](docs/data-volume.md) and begins to [start system services](docs/system-volume.md#开机任务之后), and what was confirmed is still there after the power was cut at random points and after the volume ran full. What is left, S3 and S6, needs a test device.
- **The start on a phone in M2 has not been done.** It needs a test device.

`main` often takes in work in progress. It has to build and pass the tests first, which does not mean that a feature is finished. The status above and the [checklist](docs/roadmap.md) say what is.

| Feature | Verified on a host or in simulation | Next |
| --- | --- | --- |
| Supplies, clocks, pins | One table runs 39 hardware blocks in order, checked against the vendor device tree | Verify sleep |
| Touch on both screens | Power, ten-finger reports, restart after errors; HID publication, retries and reopening with simulated IOKit; [51 thunks match IOHIDFamily of V57AP](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53189435200/job/164711134272) | Verify in a kernel that contacts arrive, calibrate on a phone |
| Battery and charging | Gauge readings. The 40 charging modules of the vendor complete a 100 W charge in an emulator | Verification on a phone |
| Storage | Controller start, takeover of the firmware's link, read requests, [partition tables, a read-only block device and a disk in a file of the data partition](docs/storage.md) checked on made-up data, [system volume authenticated and `launchd` started](docs/system-volume.md) in QEMU, with a [writable data volume that survives losses of power](docs/data-volume.md) | Compare capacity and partition table with a phone (S3) |
| USB, PCIe | Controller start | Drivers of iOS, Wi-Fi firmware |
| Cameras | Power sequences of all four, RAW capture | Sensor settings, image processing |
| Amplifiers, haptics | Power and identification. [Timed pulses and the vendor's taps of the motor](docs/haptic.md) (Chinese), simulated only | Setup of the amplifiers and audio path |
| GPU | Start and command submission in the [common repository](https://github.com/JohnsonGee/UniXNU-sm8975-common) | Integration here |
| Build inputs | [2,349 board properties](docs/stock-diff.md) matched; [hashes of the stock tree and 40 charging modules](docs/firmware-inputs.md) verified | Check the other V57AP components and pin both trust cache digests |
| Boot memory | [64 fixed reservations and 12 dynamic requests](docs/memory-map.md) identified; [Apple device tree generated and read back](docs/boot-layout.md) with the [memory banks read on a phone](docs/phone-image.md) | Compare them at a start on the phone |
| UEFI and DarwinBoot | Reproducible build; [menu and ARM64 guest handoff in QEMU](docs/testing.md) with memory, framebuffer, 16 KiB page and timer interrupt checks. The [firmware for the phone](docs/phone-image.md) passed in a virtual machine with the addresses of the phone | Temporary boot on a phone |
| Preparation of the first boot | Offline check of boot images. From its first instruction the kernel [writes its stages and crashes on the screen and into a fixed place in memory](docs/boot-log.md) (Chinese), and every deliberate stop in QEMU was found there. The firmware clears the mark for dumps of the boot loader, so that the watchdog can restart a phone that hangs. Logs are exported without identifiers, with a [checklist before a test](docs/first-boot.md) | Find out with an [image without a kernel](docs/phone-image.md#不带内核的探测镜像) whether the boot loader allows a temporary boot and what can be seen of it (B4) |
| Dual boot installation | [Design settled](docs/install.md): iOS lives in one large file of the data partition and the partition table stays as it is. The [tool](docs/install.md#android-一侧的工具i16) checks the phone, writes the system, switches and undoes everything. In a virtual machine it [recovers from a loss of power at every step](docs/install.md#断电和重复执行i12), and Android [starts UniXNU directly](docs/install.md#启动入口i17) without writing a boot partition | Let the firmware and the kernel take what Android hands over (I1.8) |
| Display | Supplies, [modes and frame checks](docs/display.md) of both screens. A fault of one leaves the other alone. The [driver that turns them on and shows frames through the display coprocessor](https://github.com/JohnsonGee/UniXNU-sm8975-common/blob/main/docs/kits/display.md) is simulated only | Connect it with the panel data and the supplies, then light a phone (D1) |
| Audio, sensors | [Start, stop and restart of the ADSP and connections with its services](docs/adsp.md), [playback and recording](docs/audio.md), [four kinds of sensors as HID reports](docs/sensors.md), simulated only. The [interfaces of the earpiece and the microphones](docs/audio-hardware.md) (Chinese) come from the stock package, and the speaker stays off until it is protected | Add the protection of the speakers and the supply of the microphones (A2.3), give the ADSP the settings of the sensors (A3) |
| Modem, Wi-Fi, Bluetooth | Supplies only. The firmware was found in the [stock package](docs/vendor-parts.md) (Chinese) | See the [roadmap](docs/roadmap.md) |
| Kernel and boot image | [Linked the arm64e DEVELOPMENT kernel](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53182488334/job/164689181279) with both board archives and four IOKit objects; all 62 expected board symbols present. [Prelinked, it starts in QEMU](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53222433622/job/164816057511) and matches the board services, then [starts `launchd`](docs/system-volume.md). [Boot images are made offline](docs/phone-image.md), one of them from the memory banks read on a phone, which starts in QEMU with the same banks | Temporary boot on the phone (B4, B5) |

The [deployment checklist](docs/roadmap.md) lists prerequisites, repositories, test environments and acceptance criteria. Look for **可接** (ready), **等待** (blocked) or **已验** (verified in the stated environment). [Search open issues](https://github.com/JohnsonGee/UniXNU-madrid/issues?q=is%3Aissue+is%3Aopen) by task ID before [claiming a task](https://github.com/JohnsonGee/UniXNU-madrid/issues/new?template=task.yml).

**T1.1** (Goodix parser boundary tests) is a good first contribution and requires no phone or system components.

Every hardware node is disabled by default. Voltages outside the limits of the device tree are refused, the storage of the phone is read-only, as writing is locked and only the [disposable disk of the virtual board](docs/data-volume.md) unlocks it, and no vendor firmware is included.

```sh
git clone https://github.com/JohnsonGee/UniXNU-madrid
cd UniXNU-madrid
python3 tools/setup.py    # put the pinned UniXNU and SoC kits next to it
python3 tools/check.py    # build and run all tests
```

It needs Git, Python 3.11, clang, LLVM and dtc. Start with the [architecture](docs/architecture.md) and the [contribution guide](CONTRIBUTING.md). Issues and pull requests in English are welcome.

## License

[MPL-2.0](LICENSE), copyright JohnsonGee. Use it freely, also commercially. Changed files have to be published under the same license when they are distributed, with the copyright notice kept. This project is not affiliated with Xiaomi, Qualcomm or Apple.
