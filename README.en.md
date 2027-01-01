# Running iOS 27 on the Xiaomi 18 Pro Max

[![Check](https://github.com/JohnsonGee/UniXNU-madrid/actions/workflows/check.yml/badge.svg)](https://github.com/JohnsonGee/UniXNU-madrid/actions/workflows/check.yml)
[![MPL-2.0](https://img.shields.io/badge/license-MPL--2.0-blue)](LICENSE)

[中文](README.md) | English

`madrid` is the code name of the phone, which has a Snapdragon 8 Elite Extreme Gen 6. The project builds on [UniXNU](https://github.com/UniXNU/UniXNU). Its goal is to start iOS 27 and then to support all of the hardware.

> [!WARNING]
> **This cannot be installed yet.** There is no boot image. All results come from simulated hardware and nothing has run on a phone. Do not flash anything.

## Progress

Updated 2027-01-02.

| Feature | Done, on simulated hardware | Next |
| --- | --- | --- |
| Supplies, clocks, pins | One table runs 39 hardware blocks in order, checked against the vendor device tree | Kernel, sleep |
| Touch on both screens | Power, protocol, reports with ten fingers, restart after errors | HID of iOS, calibration |
| Battery and charging | Gauge readings. The 40 charging modules of the vendor complete a 100 W charge in an emulator | Verification on a phone |
| Storage | Controller start, takeover of the firmware's link, read requests | Kernel, system volume |
| USB, PCIe | Controller start | Drivers of iOS, Wi-Fi firmware |
| Cameras | Power sequences of all four, RAW capture | Sensor settings, image processing |
| Amplifiers, haptics | Power and identification | Setup and audio path |
| GPU | Start and command submission in the [common repository](https://github.com/JohnsonGee/UniXNU-sm8975-common) | Integration here |
| UEFI and DarwinBoot | Reproducible build, [shows the boot menu in QEMU](docs/testing.md), switches off when there is nothing to start | Hand memory map and framebuffer to a test program |
| Preparation of the first boot | Offline check of boot images, last stage of a log without identifiers, [checklist before a test](docs/first-boot.md) | Repeat with a real image and a QEMU log |
| Display, audio, sensors, modem, Wi-Fi, Bluetooth | Supplies only | See the [roadmap](docs/roadmap.md) |
| Kernel and boot image | Board configuration in place | Compile the IOKit services and link the kernel |

The [deployment checklist](docs/roadmap.md) lists prerequisites, repositories, test environments and acceptance criteria. Look for **可接** (ready), **等待** (blocked) or **已验** (verified in the stated environment). [Search open issues](https://github.com/JohnsonGee/UniXNU-madrid/issues?q=is%3Aissue+is%3Aopen) by task ID before [claiming a task](https://github.com/JohnsonGee/UniXNU-madrid/issues/new?template=task.yml).

The first priorities are **K2.1** (compile the IOKit objects on macOS) and **K3.2** (implement the HID devices). **T1.1** (Goodix parser boundary tests) is a good first contribution. All three can be done without a phone.

Every hardware node is disabled by default. Voltages outside the limits of the device tree are refused, the storage code can only read, and no vendor firmware is included.

```sh
git clone https://github.com/JohnsonGee/UniXNU-madrid
cd UniXNU-madrid
python3 tools/setup.py    # put the pinned UniXNU and SoC kits next to it
python3 tools/check.py    # build and run all tests
```

It needs Git, Python 3.11, clang, LLVM and dtc. Start with the [architecture](docs/architecture.md) and the [contribution guide](CONTRIBUTING.md). Issues and pull requests in English are welcome.

## License

[MPL-2.0](LICENSE), copyright JohnsonGee. Use it freely, also commercially. Changed files have to be published under the same license when they are distributed, with the copyright notice kept. This project is not affiliated with Xiaomi, Qualcomm or Apple.
