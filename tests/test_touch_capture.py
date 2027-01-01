# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""Synthetic getevent sessions only. No ADB binary, phone or Android logs required."""
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(HERE.parent))
from tools import touch_capture as capture

PLAN = HERE / "fixtures/android-taps.json"
SAMPLE = HERE / "fixtures/android-taps.txt"
TEXT = SAMPLE.read_text("utf8")
HEADER = TEXT[:TEXT.index("[")]


class AndroidTaps(unittest.TestCase):
    def setUp(self):
        self.plan = capture.targets(PLAN)

    def convert(self, text):
        return capture.convert(StringIO(text), self.plan)

    def test_keeps_only_paired_first_contacts_and_releases(self):
        data = self.convert(TEXT)
        self.assertEqual(data["screens"], {"front": dict(source="android", orientation=0,
                                                        x=[0, 2415], y=[0, 5247])})
        self.assertEqual(len(data["frames"]), 10)
        for i, (x, y) in enumerate(self.plan["points"]):
            slot = 0 if not i else 3
            down, up = data["frames"][2*i:2*i+2]
            self.assertEqual(down, dict(screen="front", seq=2*i, updates=[dict(slot=slot, id=i, x=2*x, y=2*y)],
                                        target=dict(slot=slot, id=i, x=x, y=y)))
            self.assertEqual(up, dict(screen="front", seq=2*i+1, updates=[dict(slot=slot, id=-1)]))
        changed = TEXT.replace("event42", "event77").replace("12345.", "67890.")
        changed = changed.replace("0000cafe", "00001234").replace("000001ab", "00000100")
        self.assertEqual(self.convert(changed), data)

    def test_unchanged_axis_is_local_to_one_slot(self):
        same_y = TEXT.replace("000001ab", "00000190").replace("\nEV_ABS ABS_MT_POSITION_Y 00000190\n", "\n")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.convert(same_y)
        reused = same_y.replace("ABS_MT_SLOT 00000003", "ABS_MT_SLOT 00000000")
        self.assertEqual(self.convert(reused)["frames"][2]["updates"][0]["y"], 400)
        nonzero = reused.replace("ABS_MT_SLOT           : value 0", "ABS_MT_SLOT           : value 6")
        self.assertEqual(self.convert(nonzero.replace("ABS_MT_SLOT 00000000", "ABS_MT_SLOT 00000006"))
                         ["frames"][0]["updates"][0]["slot"], 6)

    def test_second_round_reverses_the_known_target_order(self):
        self.plan["points"].reverse()
        frames = [HEADER]
        for x, y in self.plan["points"]:
            frames.append(f"EV_ABS ABS_MT_TRACKING_ID 00001234\nEV_ABS ABS_MT_POSITION_X {x*2:08x}\n"
                          f"EV_ABS ABS_MT_POSITION_Y {y*2:08x}\nEV_SYN SYN_REPORT 00000000\n"
                          "EV_ABS ABS_MT_TRACKING_ID ffffffff\nEV_SYN SYN_REPORT 00000000\n")
        self.assertEqual(self.convert("".join(frames))["frames"][0]["target"]["x"], 1100)
        with self.assertRaisesRegex(ValueError, "off target"):
            self.convert(TEXT)

    def test_offline_rear_requires_its_own_confirmed_name(self):
        self.plan.update(screen="rear", name="Synthetic rear",
                         points=[[49, 74], [543, 74], [298, 488], [49, 892], [543, 892]])
        with self.assertRaisesRegex(ValueError, "input name"):
            self.convert(TEXT)
        data = self.convert(TEXT.replace(capture.FRONT, "Synthetic rear"))
        self.assertEqual(data["screens"]["rear"]["source"], "android")
        self.assertEqual(data["frames"][4]["target"]["x"], 298)

    def test_rejects_invalid_capabilities_and_unrelated_events(self):
        for old, new in (("event42", "event4;"), (capture.FRONT, "other"), ("max 9,", "max 10,"),
                         ("INPUT_PROP_DIRECT", "INPUT_PROP_POINTER"), ("BTN_TOUCH\n", "BTN_TOUCH*\n"),
                         ("  events:", "  events:\ncould not open /dev/input/event99, Permission denied"),
                         ("  events:", "  events:\n0001 001e 00000001"),
                         ("ABS_MT_POSITION_Y     :", "ABS_MT_POSITION_X     :"),
                         ("12345.000001] ", "12345.000001] /dev/input/event42: "),
                         ("BTN_TOUCH DOWN", "KEY_A DOWN"), ("BTN_TOUCH DOWN", "BTN_TOUCH UP"),
                         ("SYN_REPORT", "SYN_DROPPED"),
                         ("ABS_MT_SLOT 00000003", "ABS_MT_SLOT 0000000a"),
                         ("000000c8", "00000970"), ("000000c8", "00000325"),
                         ("0000cafe", "00010000"), ("0000cafe", "ffffffff"),
                         ("00000190", "--------"), ("EV_KEY BTN_TOUCH DOWN", "EV_ABS ABS_MT_TRACKING_ID 00000002")):
            with self.subTest(change=new), self.assertRaises(ValueError):
                self.convert(TEXT.replace(old, new, 1))

    def test_rejects_partial_or_extra_taps(self):
        for text in ("", HEADER, TEXT.rsplit("EV_SYN", 1)[0], TEXT.rsplit("EV_ABS", 1)[0],
                     TEXT + "EV_KEY KEY_A DOWN\n", TEXT + TEXT):
            with self.assertRaises(ValueError):
                self.convert(text)

    def test_target_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "points.json"
            for changes in (dict(name=""), dict(orientation=False), dict(orientation=90), dict(screen="rear"),
                            dict(points=[[1, 1]]*5), dict(points=self.plan["points"][:-1]),
                            dict(points=[[1208, 0], *self.plan["points"][1:]]), dict(extra="field")):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    path.write_text(json.dumps(self.plan | changes), encoding="utf8")
                    capture.targets(path)
            path.write_text('{"name":"other",' + PLAN.read_text("utf8")[1:], encoding="utf8")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                capture.targets(path)

    def test_offline_cli_and_private_error(self):
        command = [sys.executable, "-S", capture.__file__, "--targets", PLAN, "--input"]
        self.assertEqual(json.loads(subprocess.check_output([*command, SAMPLE])), self.convert(TEXT))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "SECRET.txt"
            path.write_text(TEXT + "SECRET", encoding="utf8")
            failure = subprocess.run([*command, path], capture_output=True)
            self.assertNotEqual(failure.returncode, 0)
            self.assertEqual(failure.stdout, b"")
            self.assertNotIn(b"SECRET", failure.stderr)
            self.assertNotIn(b"Traceback", failure.stderr)

    def test_adb_failures_do_not_reveal_commands_or_diagnostics(self):
        with patch.object(subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, b"SECRET", b"SECRET permission denied")
            with self.assertRaisesRegex(ValueError, "permission denied") as denial:
                capture.request("devices", "-l")
            self.assertNotIn("SECRET", str(denial.exception))
            run.side_effect = subprocess.TimeoutExpired(["adb", "SECRET"], 3, output=b"SECRET")
            with self.assertRaisesRegex(ValueError, "timed out") as timeout:
                capture.request("devices", "-l")
            self.assertNotIn("SECRET", str(timeout.exception))


class AndroidCapture(unittest.TestCase):
    devices = "List of devices attached\nSECRET device transport_id:17"
    path = "/sys/class/input/event42/device/name"

    def setUp(self):
        self.plan = capture.targets(PLAN)
        self.request = self.enterContext(patch.object(capture, "request"))
        self.enterContext(redirect_stderr(StringIO()))
        self.enterContext(patch.object(sys.stderr, "isatty", return_value=True))
        self.enterContext(patch.object(sys.stdin, "isatty", return_value=True))
        self.enterContext(patch("builtins.input", return_value="START"))

    def test_rejects_multiple_unauthorized_or_unpinned_devices(self):
        for output in ("", "List of devices attached", self.devices + "\nOTHER offline transport_id:3",
                       self.devices.replace(" device transport", " unauthorized transport"),
                       self.devices.replace(" device transport", " offline transport"),
                       self.devices.replace("transport_id:17", ""), self.devices + " transport_id:18"):
            self.request.return_value = output
            with self.assertRaises(ValueError):
                capture.select_device()

    def test_identity_and_current_node_required(self):
        for product, soc, path in (("other", "SM8975", self.path), ("madrid", "other", self.path),
                                   ("madrid", "SM8975", self.path + "\n" + self.path),
                                   ("madrid", "SM8975", self.path.replace("42", "42;"))):
            self.request.side_effect = [self.devices, product, soc, path]
            with self.assertRaises(ValueError):
                capture.select_device()
        self.request.side_effect = [self.devices, "madrid", "SM8975", self.path.replace("42", "8")]
        self.assertEqual(capture.select_device(), ("17", "/dev/input/event8"))

    def test_refuses_unconfirmed_collection(self):
        with patch("builtins.input", return_value=""):
            with self.assertRaisesRegex(ValueError, "cancelled"):
                capture.collect(self.plan)
        with self.assertRaisesRegex(ValueError, "rear"):
            capture.collect(dict(self.plan, screen="rear"))
        with patch.object(sys.stdin, "isatty", return_value=False), self.assertRaises(ValueError):
            capture.collect(self.plan)
        self.request.assert_not_called()

    def simulate(self, text, *, sleep=10, stopped="1", timeout=2):
        # Launch only a local Python pipe producer. Track the real child through cleanup.
        self.request.side_effect = [self.devices, "madrid", "SM8975", self.path, "1", stopped]
        popen = subprocess.Popen
        children = []

        def producer(command, **kwargs):
            self.assertEqual(command[:6], ["adb", "-t", "17", "shell", "-n", "-tt"])
            self.assertEqual(command[-5:], ["getevent", "-lp", "-c", "4096", "/dev/input/event42"])
            self.assertIn("timeout", command)
            script = f"import time; print({text!r}, flush=True); time.sleep({sleep}); raise SystemExit(1)"
            child = popen([sys.executable, "-I", "-c", script], **kwargs)
            children.append(child)
            return child

        with patch.object(subprocess, "Popen", producer), patch.object(capture, "WINDOW", timeout):
            try:
                return capture.collect(self.plan)
            finally:
                self.assertEqual(len(children), 1)
                self.assertIsNotNone(children[0].poll())
                self.assertEqual(self.request.call_args.args[-1], "pidof getevent >/dev/null; echo $?")
                for call in self.request.call_args_list:
                    if call.args[0] != "devices":
                        self.assertEqual(call.args[:2], ("-t", "17"))

    def test_success_reaps_reader_and_matches_offline(self):
        self.assertEqual(self.simulate(TEXT), capture.convert(StringIO(TEXT), self.plan))

    def test_denial_disconnect_and_node_reuse(self):
        for text in ("could not open SECRET, Permission denied", TEXT[:850], TEXT.replace("event42", "event8")):
            with self.assertRaises(ValueError) as exc:
                self.simulate(text, sleep=0)
            self.assertNotIn("SECRET", str(exc.exception))

    def test_timeout_interrupt_and_failed_cleanup(self):
        with self.assertRaisesRegex(ValueError, "timed out"):
            self.simulate("", timeout=0.1)
        with patch.object(capture, "taps", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.simulate(HEADER)
        with self.assertRaisesRegex(ValueError, "verify listener"):
            self.simulate(TEXT, stopped="unknown")


if __name__ == "__main__":
    unittest.main()
