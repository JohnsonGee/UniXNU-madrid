# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""A contributor can start a task once every prerequisite above it has been verified."""
from pathlib import Path
import re
import unittest

ROADMAP = Path(__file__).resolve().parents[1] / "docs/roadmap.md"


def rows(heading):
    reading = False
    for line in ROADMAP.read_text("utf8").splitlines():
        if not line.startswith("|"):
            reading = False
        elif line.startswith(f"| {heading} |"):
            reading = True
        elif reading and not line.startswith("| ---"):
            yield [field.strip() for field in line.strip("|").split("|")]


class Roadmap(unittest.TestCase):
    def test_order_and_status(self):
        seen = {}
        for row in rows("编号"):
            self.assertEqual(len(row), 6, row)
            task, status, title, needs, environment, acceptance = row
            self.assertRegex(task, r"^[A-Z]\d+(?:\.\d+)?$")
            self.assertNotIn(task, seen, f"duplicate task {task}")
            self.assertTrue(title and environment and acceptance, task)
            required = [] if needs == "—" else needs.split("、")
            # Only earlier rows can be prerequisites, so a cycle cannot pass.
            for other in required:
                self.assertIn(other, seen, f"{task}: list {other} before this task")
            pending = [other for other in required if seen[other] != "已验"]
            if pending:
                self.assertEqual(status, "等待", f"{task}: waiting for {pending}")
            else:
                self.assertIn(status, ("可接", "已验"), f"{task}: all prerequisites verified")
            seen[task] = status
        self.assertTrue(seen, "no tasks found")

    def test_starting_points(self):
        ready = {task for task, status, *_ in rows("编号") if status == "可接"}
        suggestions = list(rows("你熟悉的方向"))
        self.assertTrue(suggestions, "no starting points found")
        for _, suggestion, _ in suggestions:
            tasks = re.findall(r"[A-Z]\d+(?:\.\d+)?", suggestion)
            self.assertTrue(tasks, suggestion)
            for task in tasks:
                self.assertIn(task, ready, f"{task} is not ready for a new contributor")


if __name__ == "__main__":
    unittest.main()
