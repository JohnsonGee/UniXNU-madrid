# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Convert five deliberate Android taps on one Madrid panel into replay frames."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys
import time


FRONT = "Xiaomi_Touch_Input_0"
PANELS = {"front": (1208, 2624), "rear": (596, 976)}
NODE = r"/dev/input/event[0-9]+"
SLOT = "ABS_MT_SLOT"
TRACK = "ABS_MT_TRACKING_ID"
AXES = {"ABS_MT_POSITION_X": "x", "ABS_MT_POSITION_Y": "y"}
EVENT = re.compile(r"(?:\[\s*[0-9]+\.[0-9]{6}\]\s+)?(EV_[A-Z]+)\s+(\w+)\s+(\w+)")
WINDOW = 20


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique_fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate target field")
    return result


def targets(path):
    plan = json.loads(path.read_text("utf8"), object_pairs_hook=unique_fields)
    require(isinstance(plan, dict) and plan.keys() == {"screen", "orientation", "name", "points"},
            "expected screen, orientation, name and five points")
    screen, name = plan["screen"], plan["name"]
    require(screen in ("front", "rear") and type(plan["orientation"]) is int
            and plan["orientation"] == 0, "expected a native portrait test screen")
    require(isinstance(name, str) and name.strip() and (name == FRONT) == (screen == "front"),
            "unconfirmed input name")
    width, height = PANELS[screen]
    points = plan["points"]
    require(isinstance(points, list) and len(points) == 5, "expected five ordered targets")
    regions = set()
    for point in points:
        require(isinstance(point, list) and len(point) == 2 and all(type(n) is int for n in point),
                "expected integer pixel pairs")
        x, y = point
        require(0 <= x < width and 0 <= y < height, "target outside panel")
        regions.add((3*x//width, 3*y//height))
    require(regions == {(0, 0), (2, 0), (1, 1), (0, 2), (2, 2)}, "expected four corners and center")
    return plan


def capabilities(lines, name):
    """Read the single-device getevent -lp header. Its values are decimal."""
    header = re.fullmatch(r"add device [0-9]+: (" + NODE + ")", next(lines, ""))
    require(header, "expected one input node")
    require(re.fullmatch(r'name:\s+"' + re.escape(name) + '"', next(lines, "")), "unexpected input name")
    require(next(lines, "") == "events:", "missing input capabilities")
    attributes = {}
    for line in lines:
        if line == "input props:":
            break
        require("*" not in line, "start with all contacts released")
        if match := re.fullmatch(r"(?:ABS\s+\(0003\):\s*)?(ABS_MT_\w+)\s*: value (-?\d+), "
                                 r"min (-?\d+), max (-?\d+)(?:, (?:fuzz|flat|resolution) -?\d+)*", line):
            key = match[1]
            require(key not in attributes, "duplicate input axis")
            attributes[key] = tuple(map(int, match.groups()[1:]))
        else:
            require(re.match(r"(?:[A-Z]+\s+\([0-9a-f]{4}\):|(?:BTN|KEY|MSC)_|ABS_(?!MT_))", line),
                    "unexpected input capabilities")
    require(next(lines, "") == "INPUT_PROP_DIRECT", "missing direct touch input property")
    require({SLOT, TRACK, *AXES} <= attributes.keys(), "incomplete touch capabilities")
    slot, low, high = attributes[SLOT]
    require((low, high) == (0, 9) and 0 <= slot <= 9, "expected ten touch slots")
    _, low, maximum_id = attributes[TRACK]
    require(low == 0 and 0 < maximum_id <= 0x7fffffff, "invalid tracking range")
    axes = {}
    for code, axis in AXES.items():
        _, low, high = attributes[code]
        require(0 <= low < high <= 0x7fffffff, "invalid input range")
        axes[axis] = [low, high]
    return header[1], slot, maximum_id, axes


def check_target(point, target, panel, axes):
    """Reject obvious mispairings. This checks Android coordinates only."""
    for axis, pixel, count in zip(("x", "y"), target, panel):
        low, high = axes[axis]
        observed = (point[axis] - low)*count//(high - low + 1)
        require(abs(observed - pixel)*20 <= count, "tap more than 5% off target")


def taps(lines, plan, slot, maximum_id, axes):
    """Keep the first synchronized position of each tap. Never retain a motion trace."""
    points = []
    active = None
    # Type B may suppress an unchanged axis even across lifts in the same slot.
    positions = [{} for _ in range(10)]
    first = None
    pending = released = False
    buttons = {}
    for line in lines:
        match = EVENT.fullmatch(line)
        require(match, "unexpected event text or mixed input nodes")
        kind, code, raw = match.groups()
        if kind == "EV_SYN":
            require(code == "SYN_REPORT" and raw == "00000000", "lost or unsupported event frame")
            require(all(down == (active is not None and not released) for down in buttons.values()),
                    "inconsistent touch buttons")
            buttons.clear()
            pending = False
            if released:
                require(first is not None, "tap ended before first complete frame")
                points.append(first)
                active = first = None
                released = False
                if len(points) == len(plan["points"]):
                    return points
            elif active is not None and first is None:
                require(positions[active].keys() == {"x", "y"}, "incomplete first touch position")
                first = dict(slot=active, id=len(points), **positions[active])
                check_target(first, plan["points"][len(points)], PANELS[plan["screen"]], axes)
            continue
        pending = True
        if kind == "EV_KEY":
            require(code in ("BTN_TOUCH", "BTN_TOOL_FINGER") and raw in ("DOWN", "UP"),
                    "unrelated key input")
            buttons[code] = raw == "DOWN"
            continue
        require(kind == "EV_ABS" and re.fullmatch(r"[0-9a-fA-F]{8}", raw), "unrelated input")
        value = int(raw, 16)
        if code == SLOT:
            require(value < 10, "slot outside advertised range")
            slot = value
        elif code == TRACK:
            if value == 0xffffffff:
                require(slot == active and not released, "unexpected release")
                released = True
            else:
                require(active is None and value <= maximum_id, "overlapping or invalid contact")
                active = slot
        elif code in AXES:
            require(active == slot and not released, "position without a matching contact")
            axis = AXES[code]
            low, high = axes[axis]
            require(low <= value <= high, "coordinate outside advertised range")
            positions[slot][axis] = value
        else:
            require(code in ("ABS_MT_PRESSURE", "ABS_MT_TOUCH_MAJOR", "ABS_MT_TOUCH_MINOR",
                             "ABS_MT_ORIENTATION", "ABS_PRESSURE", "ABS_X", "ABS_Y"),
                    "unsupported input field")
    require(not pending and active is None, "truncated touch stream")
    raise ValueError("missing complete taps")


def report(plan, axes, points):
    screen = plan["screen"]
    frames = []
    for point, (x, y) in zip(points, plan["points"], strict=True):
        target = dict(slot=point["slot"], id=point["id"], x=x, y=y)
        frames.append(dict(screen=screen, seq=len(frames), updates=[point], target=target))
        frames.append(dict(screen=screen, seq=len(frames), updates=[dict(slot=point["slot"], id=-1)]))
    return dict(screens={screen: dict(source="android", orientation=0, **axes)}, frames=frames)


def convert(stream, plan):
    lines = (line.strip() for line in stream if line.strip())
    _, slot, maximum_id, axes = capabilities(lines, plan["name"])
    points = taps(lines, plan, slot, maximum_id, axes)
    require(not next(lines, None), "extra input after five taps")
    return report(plan, axes, points)


def request(*args):
    # Never propagate a command, device list or raw adb diagnostic to the caller.
    try:
        result = subprocess.run(["adb", *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=3)
    except (subprocess.TimeoutExpired, OSError):
        raise ValueError("ADB unavailable or timed out") from None
    require(result.returncode == 0 and not result.stderr.strip(), "ADB read failed or permission denied")
    return result.stdout.decode("utf8").strip()


def select_device():
    rows = request("devices", "-l").splitlines()
    require(len(rows) == 2 and rows[0] == "List of devices attached", "expected one connected device")
    fields = rows[1].split()
    ids = [field.split(":")[1] for field in fields if re.fullmatch(r"transport_id:[1-9][0-9]*", field)]
    require(fields[1:2] == ["device"] and len(ids) == 1, "expected an authorized ADB transport")
    shell = ("-t", ids[0], "shell", "-n", "-T")
    require(request(*shell, "getprop ro.product.device") == "madrid"
            and request(*shell, "getprop ro.soc.model") == "SM8975", "unexpected product or SoC")
    # Match the name in this enumeration, never reuse a remembered event number.
    path = request(*shell, f"grep -lx {FRONT} /sys/class/input/event*/device/name")
    match = re.fullmatch(r"/sys/class/input/(event[0-9]+)/device/name", path)
    require(match, "expected one confirmed front node")
    return ids[0], "/dev/input/" + match[1]


def check_stopped(transport):
    # Look only for getevent. Never signal an unrelated process.
    for _ in range(5):
        status = request("-t", transport, "shell", "-n", "-T", "pidof getevent >/dev/null; echo $?")
        if status == "1":
            return
        require(status == "0", "cannot verify listener state")
        time.sleep(0.1)
    raise ValueError("getevent still running")


def observe(transport, node, plan):
    require(re.fullmatch(NODE, node), "invalid event node")
    # The PTY keeps the remote reader in the foreground on hangup. Bound its
    # lifetime independently of the host and read capabilities on the same fd.
    command = ["adb", "-t", transport, "shell", "-n", "-tt",
               "exec", "toybox", "timeout", "--foreground", "-k", "1", "23",
               "getevent", "-lp", "-c", "4096", node]

    def read(stream):
        lines = (line.strip() for line in stream if line.strip())
        opened, slot, maximum_id, axes = capabilities(lines, FRONT)
        require(opened == node, "input node changed")
        print("Ready. Tap the five targets in order. Ctrl+C discards this run.", file=sys.stderr)
        return report(plan, axes, taps(lines, plan, slot, maximum_id, axes))

    # Keep Ctrl+C responsive on Windows even when the input pipe is silent.
    with ThreadPoolExecutor(max_workers=1) as reader, subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf8") as proc:
        try:
            deadline = time.monotonic() + WINDOW
            future = reader.submit(read, proc.stdout)
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    result = future.result(timeout=min(remaining, 0.1))
                except TimeoutError:
                    continue
                require(proc.poll() is None, "ADB stream ended unexpectedly")
                return result
            raise ValueError("capture timed out")
        finally:
            proc.kill()
            proc.wait()


def collect(plan):
    require(plan["screen"] == "front" and plan["name"] == FRONT,
            "live rear input identity is unverified")
    require(sys.stdin.isatty() and sys.stderr.isatty(), "capture requires a foreground terminal")
    print("Confirm a dedicated front portrait test screen with these targets:", plan["points"],
          "\nLift all fingers. Only first positions and releases will be retained. Stop on any screen change."
          "\nType START for one 20-second session or press Enter to cancel.", file=sys.stderr)
    require(input() == "START", "capture cancelled")
    transport, node = select_device()
    check_stopped(transport)
    try:
        return observe(transport, node, plan)
    finally:
        check_stopped(transport)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets", type=Path, required=True, help="confirmed panel and ordered native pixels")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", type=Path, help="single-node getevent -lp header and -lt events")
    source.add_argument("--collect", action="store_true", help="explicit foreground ADB session on the front panel")
    args = parser.parse_args()
    try:
        plan = targets(args.targets)
        if args.collect:
            result = collect(plan)
        else:
            with args.input.open(encoding="utf8") as stream:
                result = convert(stream, plan)
    except (KeyboardInterrupt, EOFError):
        sys.exit("Capture cancelled. No sample saved.")
    except (OSError, UnicodeError, json.JSONDecodeError):
        parser.error("cannot read capture or target file")
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
