# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Build Madrid's IOKit objects from the DEVELOPMENT kernel's C++ compile record."""
import argparse
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import tomllib

from build import INCLUDE, PACKAGE, ROOT, SOC, TRIPLE, UNIXNU, unixnu_options
import framebuffer_bindings as framebuffer
import hid_bindings as hid
import host
from setup import UNIXNU as CORE_PIN, git
from tree import require
from unixnu import cli, kernel, patches

OBJ = Path("build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837")
RECIPE = OBJ / "iokit/DEVELOPMENT/IOPlatformExpert.cpo.json"
SCRIPTS = UNIXNU / "scripts"
DRIVER = runpy.run_path(str(SCRIPTS / "build-sheng-source-drivers.py"))
PINNED = runpy.run_path(str(SCRIPTS / "prepare-storage-headers.py"))["pinned_source"]


def pins():
    board = tomllib.loads((ROOT / "board.toml").read_text("utf8"))["board"]
    profile = tomllib.loads((ROOT / "os-profiles" / board["os_profile"] / "profile.toml").read_text("utf8"))
    os_target = profile["os"]
    require(f'{os_target["arch"]}-apple-ios{os_target["ios_version"]}' == TRIPLE, "kernel target")
    sources = {source["name"]: source["commit"] for source in profile["source"]}
    sources["xnu"] = os_target["xnu_revision"]
    lock = tomllib.loads((ROOT / "unixnu.lock").read_text("utf8"))["source"]
    for name, commit in sources.items():
        require(commit == lock[name]["commit"], f"{name}: profile and lock disagree")
    return sources


CLASSES = ("MdrPeripherals", "MdrBattery", "MdrDigitizer", "MdrBlockDevice", "MdrVirtualStorage",
           "MdrFramebuffer", "MdrVirtualDisplay")
BLOCK_CONSTRUCTOR = "__GLOBAL__sub_I_MdrBlockDevice.cpp"
# These classes have a superclass in an extension, so they are registered once that is loaded. The digitizer and the
# framebuffer also call the methods of it there. The superclass of the block device is compiled in.
LATE = {"MdrDigitizer.cpp": hid.late_object, "MdrFramebuffer.cpp": framebuffer.late_object,
        "MdrBlockDevice.cpp": lambda text, tree: hid.late_class(text, tree, BLOCK_CONSTRUCTOR)}
# The names in package/iokit that do not start with Mdr
PLAIN = ("Peripherals", "Battery", "VirtualStorage", "VirtualDisplay", "DataTest")
THUNKS = {path.stem: path for path in (hid.PATH, framebuffer.PATH)}


def stopped_at_link(log, filelist):
    return (filelist.is_file() and filelist.stat().st_size > 0 and
            "Undefined symbols for architecture " in log and "fatal error:" not in log)


def bootstrap():
    """Run just UniXNU's first pass. Board archives do not exist at this point."""
    args = unixnu_options()
    cli.cmd_defconfig(cli.Context(cli.parser().parse_args(["defconfig", "madrid_defconfig", *args])))
    ctx = cli.Context(cli.parser().parse_args(["build", "kernel", *args]))
    modules = cli.prepare(ctx, ["kernel"])
    for name, commit in pins().items():
        PINNED(ctx.tree / "refer" / name, commit)
    env = {**os.environ, **host.kernel_env(ctx), **kernel.xnu_env(ctx), **kernel.version_env(modules, ctx),
           "JOBS": str(ctx.jobs), "XNU_BOOTSTRAP": "1", "XNU_BOOT_PROGRESS": "0"}
    env["UNIXNU_PATCH_LIST"] = str(patches.prepare(ctx, modules, env=env))
    log = ctx.work / "iokit-bootstrap.log"
    filelist = ctx.tree / OBJ / "link.filelist"
    filelist.unlink(missing_ok=True)
    with log.open("w") as stream:
        result = subprocess.run(["bash", "scripts/build-xnu-4k-baseline.sh"], cwd=ctx.tree,
                                env=env, stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        # The list of missing archive symbols can run to many pages.
        diagnostics = log.read_text(errors="replace")
        # Missing archive symbols are expected only at the first link. Never accept
        # a compile failure or stale objects from a previous run.
        if not stopped_at_link(diagnostics, filelist):
            sys.exit(f"XNU bootstrap failed: {log}\n{diagnostics[-16000:]}")
        print(f"Bootstrap stopped at unresolved symbols before archive build (see {log}).")
    return ctx.tree


def command(record, source, output, headers):
    # Clang -MJ can serialize a -D option and its value as two arguments.
    args = record["arguments"]
    page = "XNU_ARM64_16K_PAGES=1"
    pages16k = "-D" + page in args or ("-D", page) in zip(args, args[1:])
    require(Path(record["file"]).name == "IOPlatformExpert.cpp" and pages16k,
            "expected the 16 KiB IOKit compile record")
    extra = ["-DMDR_KERNEL=1", "-Oz", "-g0", *(f"-I{path}" for path in INCLUDE)]
    cmd = DRIVER["compile_command"](record, source, output, [], [*extra, *headers])
    if output.suffix == ".s":
        cmd[cmd.index("-c")] = "-S"
    return cmd


def audit(symbols):
    """Check the join between the objects, before there is a kernel to link against."""
    for name in CLASSES:
        require(f"__ZTV{len(name)}{name}" in symbols[name]["defined"], f"missing {name} vtable")
    used = set(symbols["MdrPeripherals"]["undefined"])
    provided = set(symbols["MdrDigitizer"]["defined"])
    for action in ("register", "open", "irq", "retry", "close"):
        name = "mdr_digitizer_" + action
        matches = {s for s in used if s.startswith(f"__Z{len(name)}{name}")}
        require(len(matches) == 1 and matches <= provided, f"missing or ambiguous {name}")
    imports = set(symbols["MdrDigitizer"]["undefined"])
    thunks = {hid.PREFIX + name for name in hid.read()}
    require(hid.CONSTRUCTOR in provided and len(thunks) == 51 and
            {s for s in imports if s.startswith(hid.PREFIX)} == thunks == set(symbols["IOHIDBindings"]["defined"]),
            "late HID initializer or thunks")
    require(not any("11IOHIDDevice" in s for s in imports - thunks), "direct IOHIDDevice import")
    panel, used = (set(symbols["MdrFramebuffer"][kind]) for kind in ("defined", "undefined"))
    wanted = {s for s in used if s.startswith(framebuffer.PREFIX)}
    require(framebuffer.CONSTRUCTOR in panel and not any(framebuffer.BASE in s for s in used | panel)
            and wanted <= framebuffer.thunks().keys() == set(symbols["FramebufferBindings"]["defined"]),
            "late framebuffer initializer or thunks")
    block = symbols["MdrBlockDevice"]
    require({BLOCK_CONSTRUCTOR, "__ZTV20IOBlockStorageDevice"} <= set(block["defined"]) and
            not any("20IOBlockStorageDevice" in s for s in block["undefined"]), "superclass of the block device")


def build(tree):
    sources = pins()
    for name, revision in sources.items():
        PINNED(tree / "refer" / name, revision)
    os.environ.update(UNIXNU_XNU_ARCH="arm64e", UNIXNU_IOS_VERSION="27.0")
    target = runpy.run_path(str(SCRIPTS / "kernel_target.py"))
    check = target["check_object"]
    record = json.loads((tree / RECIPE).read_text().strip().rstrip(","))
    check((Path(record["directory"]) / "IOPlatformExpert.cpo").read_bytes(), "IOKit recipe")
    out = tree / "build/madrid"
    out.mkdir(parents=True, exist_ok=True)
    report = out / "iokit.json"
    report.unlink(missing_ok=True)
    sdk = Path(subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip())
    sdk_headers = sdk / "System/Library/Frameworks/Kernel.framework/Versions/A/Headers"
    family = tree / "refer/IOHIDFamily"
    symbols = {}
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        include = Path(tmp)
        (include / "IOKit").mkdir()
        (include / "IOKit/hid").symlink_to(family / "IOHIDFamily")
        (include / "IOKit/hidsystem").symlink_to(family / "IOHIDSystem/IOKit/hidsystem")
        shutil.copyfile(sdk / "usr/include/TargetConditionals.h", include / "TargetConditionals.h")
        (include / "IOKit/storage").symlink_to(tree / "refer/IOStorageFamily")
        host.hid_headers(tree, include)
        for filename in (*(name + ".cpp" for name in PLAIN), *LATE, *THUNKS):
            source = PACKAGE / "iokit" / filename
            name = "Mdr" + source.stem if source.stem in PLAIN else source.stem
            obj = out / (name + ".o")
            obj.unlink(missing_ok=True)
            asm = None
            if name in THUNKS:
                asm = THUNKS[name]
            else:
                flags = ["-I", str(tree / ".cache/xnu-work/osfmk")]
                if filename in LATE:
                    flags += ["-I", str(include), "-idirafter", str(sdk_headers)]
                    asm = out / (name + ".s")
                subprocess.run(command(record, source, asm or obj, flags), cwd=record["directory"], check=True)
                if asm:
                    asm.write_text(LATE[filename](asm.read_text(), UNIXNU))
            if asm:
                subprocess.run(["xcrun", "--sdk", "iphoneos", "clang", "-target", TRIPLE, "-c", asm, "-o", obj],
                               check=True)
            check(obj.read_bytes(), name)
            symbols[name] = {"defined": sorted(DRIVER["nm"](obj, "-gU")),
                             "undefined": sorted(DRIVER["nm"](obj, "-u"))}
            print(f"{name}: {TRIPLE}, {obj.stat().st_size} bytes", flush=True)
    audit(symbols)
    report.write_text(json.dumps(dict(target=TRIPLE, sources=sources, symbols=symbols), indent=2) + "\n")
    print(report.read_text())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", type=Path, help="reuse a prepared UniXNU tree, skipping bootstrap")
    options = parser.parse_args()
    host.require_kernel()
    require(git(UNIXNU, "rev-parse", "HEAD") == CORE_PIN[1], "UniXNU revision")
    PINNED(SOC, tomllib.loads((ROOT / "unixnu.lock").read_text())["source"]["sm8975"]["commit"])
    build(options.tree.resolve() if options.tree else bootstrap())
