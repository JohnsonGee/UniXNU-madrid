# Working on this port

For coding agents and for people who change code here. [docs/architecture.md](docs/architecture.md) explains the
layers and the reasons behind them. Read it once, then this page is enough for most changes.

## Find your way

```text
dts/                 what the hardware is          tools/board.py turns it into package/board
package/power        who may touch it              docs/power.md
package/links        storage, USB, PCIe, cameras   docs/links.md
package/touch        both touch screens            docs/touch.md
package/charging     battery and charger           docs/charging.md
package/display      modes, frames                 docs/display.md
package/remote       processor for audio, sensors  docs/adsp.md, docs/audio.md, docs/sensors.md
package/install      runs under Android            docs/install.md
package/iokit        thin classes for the kernel
package/uefi         firmware for QEMU             docs/testing.md
tests/               one simulated board           docs/testing.md
tools/preflight.py   before a test on a phone      docs/first-boot.md
porting.toml         state of every area, also shown on unixnu.com
```

Controllers that any SM8975 phone could use belong to
[UniXNU-sm8975-common](https://github.com/JohnsonGee/UniXNU-sm8975-common). The kernel and the build system belong to
[UniXNU](https://github.com/UniXNU/UniXNU). Open tasks are in [docs/roadmap.md](docs/roadmap.md).

## How to change things

**A pin, a voltage or an address.** Change the device tree and run `python3 tools/board.py --write`. `BoardData.inc`
is generated. Code never contains such a value.

**A step in a power sequence.** Change the block in `package/power/Supply.c`. The test compares it with the device
tree and names what is missing. A reason for an exception goes into the test.

**A new peripheral.** Write plain C11 in `package/`, take the supply table and functions for register access from the
caller, and add a model of the hardware to the tests. IOKit comes last and only matches, maps and schedules.

**Anything that can fail.** Undo what is known to have worked. Remember what may still be on, so that the next call
can go on from there.

## Hard limits

- No driver maps the registers of supplies, clocks, pins or the APPS SMMU. They have one owner.
- No node is enabled without a written reading from a phone.
- No write path to storage before a layout and a test on disposable media exist. `[userdata]` stays unset until the
  GPT of the phone in question was read.
- No firmware, vendor module, decompiled code, phone dump or personal data in a commit.
- No flashing, reboot, register write or raw storage access on a phone unless its owner asked for exactly that.

## Words with a fixed meaning

| Word | Use it when |
| --- | --- |
| simulated | a test passed on our model of the hardware |
| built | the kernel objects compiled |
| QEMU | a virtual machine showed it |
| phone | the named model and release showed it, with a log |

## Finish

```sh
python3 tools/check.py
python3 ../UniXNU/scripts/porting-record.py check --device . --base origin/main
```

Every code change also updates the findings or the evidence of its area in `porting.toml`.
