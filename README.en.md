# Running iOS 27 on the Xiaomi 18 Pro Max

[![Check](https://github.com/JohnsonGee/UniXNU-madrid/actions/workflows/check.yml/badge.svg)](https://github.com/JohnsonGee/UniXNU-madrid/actions/workflows/check.yml)
[![MPL-2.0](https://img.shields.io/badge/license-MPL--2.0-blue)](LICENSE)

[中文](README.md) | English

`madrid` is the code name of the phone, which has a Snapdragon 8 Elite Extreme Gen 6. The project builds on [UniXNU](https://github.com/UniXNU/UniXNU). Its goal is to start iOS 27 and then to support all of the hardware.

> [!WARNING]
> **This cannot be installed yet.** There is no boot image for the phone. Results come from host builds, offline checks, simulated hardware and QEMU. Nothing has run on a phone. Do not flash anything.

## Progress

Updated 2027-01-02. The port is at [M1, the kernel and its boot environment](docs/roadmap.md#m1-内核与启动环境), which is **not finished**:

- **Passed:** K2 links the arm64e kernel, K3 checks the HID interface, and B1 verifies the firmware handoff in QEMU.
- **K4 has not formally passed.** It prelinks the kernel with the system components of V57AP, and the run on macOS is the one that counts. The [last macOS run that got this far](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53216022218/job/164795516132) stopped at a wrong entry in the table of reviewed pairs. It has been [corrected](docs/prelink-check.md#改正的自动配对), and macOS has no result with the correction yet.
- **K5 has not formally passed either.** It starts XNU in QEMU from the output of K4 and has not run on macOS.
- **K4 and K5 did pass in local runs on Linux.** [The prelinked XNU entered IOKit and matched the board services](docs/linux-kernel.md#k2-到-k5-的结果). These are local records from another compiler and do not replace the formal run.

`main` often takes in work in progress. It has to build and pass the tests first, which does not mean that a feature is finished. The status above and the [checklist](docs/roadmap.md) say what is.

| Feature | Verified on a host or in simulation | Next |
| --- | --- | --- |
| Supplies, clocks, pins | One table runs 39 hardware blocks in order, checked against the vendor device tree | Verify board service matching and sleep |
| Touch on both screens | Power, ten-finger reports, restart after errors; HID publication, retries and reopening with simulated IOKit; [51 thunks match IOHIDFamily of V57AP](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53189435200/job/164711134272) | Verify in a kernel that contacts arrive, calibrate on a phone |
| Battery and charging | Gauge readings. The 40 charging modules of the vendor complete a 100 W charge in an emulator | Verification on a phone |
| Storage | Controller start, takeover of the firmware's link, read requests, [partition tables, a read-only block device and a disk in a file of the data partition](docs/storage.md) checked on made-up data | Link the block device into the kernel, system volume |
| USB, PCIe | Controller start | Drivers of iOS, Wi-Fi firmware |
| Cameras | Power sequences of all four, RAW capture | Sensor settings, image processing |
| Amplifiers, haptics | Power and identification | Setup and audio path |
| GPU | Start and command submission in the [common repository](https://github.com/JohnsonGee/UniXNU-sm8975-common) | Integration here |
| Build inputs | [2,074 board properties](docs/stock-diff.md) matched; [hashes of the stock tree and 40 charging modules](docs/firmware-inputs.md) verified | Check the other V57AP components and pin both trust cache digests |
| Boot memory | [64 fixed reservations and 12 dynamic requests](docs/memory-map.md) identified; [Apple device tree generated and read back](docs/boot-layout.md) with a synthetic layout | Confirm DRAM banks, dynamic placements and framebuffer |
| UEFI and DarwinBoot | Reproducible build; [menu and ARM64 guest handoff in QEMU](docs/testing.md) with memory, framebuffer, 16 KiB page and timer interrupt checks | Boot prelinked XNU in QEMU |
| Preparation of the first boot | Offline check of boot images, last stage of a log without identifiers, [checklist before a test](docs/first-boot.md) | Repeat with a real image and a QEMU log |
| Display, audio, sensors, modem, Wi-Fi, Bluetooth | Supplies only | See the [roadmap](docs/roadmap.md) |
| Kernel and boot image | [Linked the arm64e DEVELOPMENT kernel](https://github.com/JohnsonGee/UniXNU-madrid/actions/runs/53182488334/job/164689181279) with both board archives and four IOKit objects; all 62 expected board symbols present. The prelink passed on Linux only | Finish the [prelink of the system components](docs/prelink-check.md) (K4), then [boot in QEMU](docs/virtual-board.md) (K5) |

The [deployment checklist](docs/roadmap.md) lists prerequisites, repositories, test environments and acceptance criteria. Look for **可接** (ready), **等待** (blocked) or **已验** (verified in the stated environment). [Search open issues](https://github.com/JohnsonGee/UniXNU-madrid/issues?q=is%3Aissue+is%3Aopen) by task ID before [claiming a task](https://github.com/JohnsonGee/UniXNU-madrid/issues/new?template=task.yml).

The current work is [K4: prelink the kernel with the system components of V57AP 24A446](docs/prelink-check.md). **T1.1** (Goodix parser boundary tests) is a good first contribution and requires no phone or system components.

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
