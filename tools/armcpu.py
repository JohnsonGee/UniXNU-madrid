# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Compile the pinned ArmCpu for a static kernel with no platform sleep or PSCI idle hooks."""
import json
from pathlib import Path
import runpy
import subprocess
import tempfile

from build import AR, symbols
import iokit
from tree import require

REVISION = "3c8744fc103254033712706f8c45d31d4e386a72"
HOOKS = ("arm64_platform_sleep_hook", "arm64_platform_idle_enter_hook", "arm64_platform_idle_resume_hook")
STATE = ("native_legacy_panel_off", "native_external_display_active", "sheng_system_sleeping",
         "sheng_sched_has_active_gpu_render")
ABSENT = {"_" + name for name in HOOKS + STATE}


def without_optional_hooks(text):
    """Resolve the seven weak-import presence tests to false before compilation.

    A static XNU link cannot bind the absent weak imports to null. Defining dummy storage would
    instead make ArmCpu install sleep callbacks even though this XNU has no caller for them.
    """
    for name in HOOKS + STATE:
        guard = "&" + name + (" &&" if name in HOOKS else " != nullptr &&")
        require(text.count(guard) == 1, f"expected one ArmCpu presence test for {name}")
        text = text.replace(guard, "false &&")
    return text


def build(tree):
    driver = tree / "drivers/ArmCpu"
    iokit.PINNED(driver, REVISION)
    record = json.loads((tree / iokit.RECIPE).read_text().strip().rstrip(","))
    out = tree / "build/armcpu"
    out.mkdir(parents=True, exist_ok=True)
    archive = out / "libArmCpu.a"
    archive.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        source = Path(scratch) / "ArmCpu.cpp"
        source.write_text(without_optional_hooks((driver / source.name).read_text("utf8")), "utf8")
        obj = source.with_suffix(".o")
        args = ["-I", str(driver), "-I", str(tree / ".cache/xnu-work/osfmk"), "-Oz"]
        command = iokit.DRIVER["compile_command"](record, source, obj, [], args)
        subprocess.run(command, cwd=record["directory"], check=True)
        target = runpy.run_path(str(iokit.SCRIPTS / "kernel_target.py"))
        target["check_object"](obj.read_bytes(), "ArmCpu")
        _, imports = symbols([obj])
        require(not imports & ABSENT, f"unresolved optional ArmCpu imports: {sorted(imports & ABSENT)}")
        subprocess.run([*AR, "rcs", archive, obj], check=True)
    print(f"ArmCpu {REVISION}: platform sleep and PSCI idle hooks absent")


if __name__ == "__main__":
    build(Path.cwd())
