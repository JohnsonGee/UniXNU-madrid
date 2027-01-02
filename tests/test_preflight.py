# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""One complete made-up record passes. Without any single field, or with a wrong one, the test on the phone stops."""
import copy
import datetime
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest

import sequence   # finds the tools
import boot_fixture as made
import preflight

TODAY = datetime.date.today()
RELEASE = tomllib.loads(preflight.STOCK.read_text("utf8"))["release"]


def toml(record):
    def value(item):
        if isinstance(item, bool):
            return str(item).lower()
        return f"'{item}'" if isinstance(item, str) else str(item)
    return "\n".join(f"[{group}]\n" + "".join(f"{key} = {value(item)}\n" for key, item in entries.items())
                     for group, entries in record.items())


def variables(current="a", a=("yes", "no"), b=("no", "no"), line="(bootloader) {}:{}\n"):
    """Output of fastboot getvar all. Each slot has its values for successful and unbootable."""
    return "".join(line.format(name, value) for name, value in (
        ("product", "madrid"), ("slot-unbootable:b", b[1]), ("slot-successful:b", b[0]), ("slot-retry-count:b", 7),
        ("slot-unbootable:a", a[1]), ("slot-successful:a", a[0]), ("slot-retry-count:a", 7),
        ("current-slot", current))) + "all:\nFinished. Total time: 0.1s\n"


class Preflight(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        content = {"boot.img": made.image(), "before.txt": variables().encode(), "stock.zip": b"firmware"}
        for name, data in content.items():
            (self.folder / name).write_bytes(data)
        sums = {name: hashlib.sha256(data).hexdigest() for name, data in content.items()}
        self.record = {
            "test": {"date": TODAY, "commit": "0123456789" * 4, "approved": "fastboot boot boot.img"},
            "phone": {"device": "madrid", "release": RELEASE, "state": "unlocked", "spare": True, "battery": 80},
            "slots": {"current": "_a", "update_finished": True, "after_failure": "stays in fastboot"},
            "backup": {"data_restored": True, "before": "before.txt", "before_sha256": sums["before.txt"]},
            "image": {"path": "boot.img", "sha256": sums["boot.img"], "partition_bytes": 0x6000000},
            "recovery": {"fastboot_keys": True, "package": "stock.zip", "package_sha256": sums["stock.zip"],
                         "package_release": RELEASE},
            "exit": {"forced_restart": True, "minutes": 5, "signs": "screen, restart"},
        }

    def problems(self, record=None):
        return preflight.problems(self.record if record is None else record, self.folder, TODAY, made.BOARD, RELEASE)

    def changed(self, name, value):
        record, (group, key) = copy.deepcopy(self.record), name.split(".")
        record[group][key] = value
        return self.problems(record)

    def names(self):
        return [f"{group}.{key}" for group, entries in self.record.items() for key in entries]

    def test_the_image_without_a_kernel_comes_first(self):
        """A kernel may only start on a phone that showed text. The image that looks for it needs none."""
        for bytes_of_kernel, signs, found in ((0, "not tried", 0), (1, "not tried", 1), (1, "restart", 1),
                                              (1, "restart, log", 0), (1, "screen", 0)):
            head = made.RECORD.pack(b"MDRPHONE", 3, 0, 0, bytes_of_kernel, *[0] * 6, 60, 0, 0)
            data = made.image(code=made.kernel(firmware=made.shim(made.volume(), record=head)))
            (self.folder / "boot.img").write_bytes(data)
            self.record["image"]["sha256"] = hashlib.sha256(data).hexdigest()
            self.record["exit"]["signs"] = signs
            with self.subTest(bytes_of_kernel, signs=signs):
                self.assertEqual(len(self.problems()), found, self.problems())
                self.assertEqual("exit.signs has to have screen or log, seen on this phone" in
                                 " ".join(self.problems()), bool(found))

    def test_image_from_a_made_up_layout(self):
        """tools/phone_image.py marks such an image. It is for QEMU and names memory that the phone may not have."""
        for cmdline, found in (("log=1 synthetic=1", 1), ("log=1 synthetic=10", 0)):
            data = made.image(cmdline=cmdline)
            (self.folder / "boot.img").write_bytes(data)
            self.record["image"]["sha256"] = hashlib.sha256(data).hexdigest()
            with self.subTest(cmdline):
                self.assertEqual(len(self.problems()), found)
                self.assertEqual("made-up memory layout" in " ".join(self.problems()), bool(found))

    def test_complete_record(self):
        self.assertEqual(self.problems(), [])

    def test_every_field_is_needed(self):
        for name in self.names():
            with self.subTest(name):
                record, (group, key) = copy.deepcopy(self.record), name.split(".")
                del record[group][key]
                for wrong in (self.problems(record), self.changed(name, "")):
                    self.assertEqual(len(wrong), 1, wrong)
                    self.assertTrue(wrong[0].startswith(f"{name} is missing"), wrong)
        for group in self.record:
            record = {key: value for key, value in self.record.items() if key != group}
            self.assertEqual(len(self.problems(record)), len(self.record[group]))

    def test_the_template_asks_for_the_same_fields_and_is_empty(self):
        template = tomllib.loads(preflight.TEMPLATE.read_text("utf8"))
        self.assertEqual({group: list(entries) for group, entries in template.items()},
                         {group: list(entries) for group, entries in self.record.items()})
        self.assertEqual(len(self.problems(template)), len(self.names()))

    def test_refuses_wrong_answers(self):
        day = datetime.timedelta(1)
        for name, *values in (
                ("test.date", TODAY + day, TODAY - 2 * day, str(TODAY), datetime.datetime.now()),
                ("test.commit", "d4717d0", "x" * 40),
                ("phone.device", "popsicle", "Madrid"),
                ("phone.release", "OS4.0.38.0.XEOCNXM"),
                ("phone.state", "locked"),
                ("phone.spare", False, "true", 1),
                ("phone.battery", 49, 101, True, "80"),
                ("slots.current", "a", "_c"),
                ("slots.update_finished", False),
                ("slots.after_failure", "starts _b", "starts _a", "nothing", True),
                ("backup.data_restored", False, "yes"),
                ("backup.before", "none.txt", "."),
                ("image.path", "none.img"),
                ("image.partition_bytes", 4096, "0x6000000", 1 << 40),
                ("recovery.fastboot_keys", False),
                ("recovery.package", "none.zip"),
                ("recovery.package_release", "OS4.0.36.0.XEOCNXM"),
                ("exit.forced_restart", False),
                ("exit.minutes", 0, 31, "5"),
                ("exit.signs", "nothing", "screen and log", "screen,", "", "not tried", "restart"),
                ("image.sha256", "0" * 64, "A" * 64),
                ("backup.before_sha256", "0" * 64),
                ("recovery.package_sha256", "0" * 64)):
            for value in values:
                with self.subTest(name, value=value):
                    wrong = self.changed(name, value)
                    self.assertEqual(len(wrong), 1, wrong)
                    self.assertTrue(wrong[0].startswith(name + " "), wrong)
        self.assertEqual(self.changed("phone.serial", "1"), ["phone.serial is no field of the template"])
        self.assertIn("note. is no field of the template", self.problems({**self.record, "note": "text"}))

    def test_the_owner_hears_what_a_failure_does(self):
        """The boot loader marks the slot as unbootable. It starts the other one if that is successful and bootable."""
        def use(data, after="stays in fastboot", current="_a"):
            data = data if isinstance(data, bytes) else data.encode()
            (self.folder / "before.txt").write_bytes(data)
            self.record["backup"]["before_sha256"] = hashlib.sha256(data).hexdigest()
            self.record["slots"].update(current=current, after_failure=after)
            return self.problems()

        good, other = ("yes", "no"), "starts _b"
        for text, *record in ((variables(b=good), other), (variables(b=("yes", "yes")),), (variables(b=("no", "yes")),),
                              (variables("b", b=good), "starts _a", "_b"), (variables("b", ("no", "no"), good),
                               "stays in fastboot", "_b"), (variables(line="{}: {}\r\n"),),
                              (variables(b=good).encode("utf-16"), other)):
            with self.subTest(text, record=record):
                self.assertEqual(use(text, *record), [])
        self.assertEqual(use(variables(b=good)), ["slots.after_failure has to be 'starts _b', as before.txt shows. "
                                                  "Tell the owner"])
        for text, reason in ((variables("b", b=good), "has the current slot b, the record has _a"),
                             (variables(a=("no", "no")), "does not show slot a as successful and bootable"),
                             (variables(a=("yes", "yes")), "does not show slot a as successful and bootable"),
                             ("current-slot:a\n", "does not have slot-successful:a, slot-unbootable:a, slot-succ"),
                             (variables().replace("current-slot", "slot"), "does not have current-slot. It needs"),
                             (variables().replace("unbootable:b:no", "unbootable:b:"), "does not have slot-unboot"),
                             (b"\xff\x00", "codec can't decode")):
            with self.subTest(reason):
                wrong, = use(text)
                self.assertRegex(wrong, f"^backup.before .*{re.escape(reason)}")

    def test_approval_covers_one_command(self):
        for command in ("fastboot flash boot_b boot.img", "fastboot boot other.img", "fastboot boot boot.img && reboot",
                        "fastboot set_active b", "fastboot  boot boot.img", "FASTBOOT BOOT boot.img"):
            with self.subTest(command):
                wrong, = self.changed("test.approved", command)
                self.assertTrue(wrong.startswith("test.approved "), wrong)

    def test_the_image_is_read(self):
        def use(data, size=0x6000000):
            (self.folder / "boot.img").write_bytes(data)
            self.record["image"].update(sha256=hashlib.sha256(data).hexdigest(), partition_bytes=size)
            return self.problems()

        other = made.image(code=made.kernel(device_tree=made.tree("xiaomi,popsicle")))
        for wrong, reason in ((use(other), "not for xiaomi,madrid"), (use(made.image()[:-1]), "the parts need"),
                              (use(made.image(ramdisk=bytes(2 << 20)), 2 << 20), "the partition has"),
                              (use(b""), "empty file")):
            self.assertEqual(len(wrong), 1, wrong)
            self.assertRegex(wrong[0], f"^image.path .*{reason}")

    def test_command_line(self):
        path = self.folder / "record.toml"
        path.write_text(toml(self.record), "utf8")

        def run():
            return subprocess.run([sys.executable, preflight.__file__, path], capture_output=True, text=True)

        done = run()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertTrue(done.stdout.endswith("\nfastboot boot boot.img\n"))
        self.assertIn("marks slot _a as unbootable and stays in fastboot.\n", done.stdout)
        self.assertIn("needs a yes of its own: fastboot set_active a\n", done.stdout)
        text = path.read_text("utf8")
        path.write_text(re.sub("battery = .*", "battery = 20", text), "utf8")
        done = run()
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("phone.battery has to be", done.stderr)
        self.assertIn("STOP: 1 open points", done.stderr)
        path.write_text(text.replace("battery = 80", "battery = 80\nbattery = 90"), "utf8")
        self.assertEqual(run().returncode, 1)


if __name__ == "__main__":
    unittest.main()
