# SPDX-License-Identifier: GPL-3.0-or-later
"""The unit verifier stages intentional working inputs, not the checkout."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts.stage_unit_candidate import stage_candidate


class UnitCandidateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.stage = self.root / "stage"
        self.stage.mkdir()
        self.git("init", "--quiet", "--template=")
        (self.checkout / "temper").mkdir()
        (self.checkout / "tests").mkdir()

    def git(self, *args):
        subprocess.run(["git", "-C", self.checkout, *args], check=True, capture_output=True)

    def write(self, name, content):
        path = self.checkout / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_only_indexed_working_paths_are_staged(self):
        edited = self.write("temper/edited.py", "indexed bytes")
        removed = self.write("temper/removed.py", "removed bytes")
        self.write(".gitignore", "tests/ignored.py\n")
        self.write("tests/new_test.py", "staged addition")
        self.write("unrelated.txt", "outside verifier scope")
        self.git("add", "--", "temper", "tests/new_test.py", "unrelated.txt")
        edited.write_text("working bytes", encoding="utf-8")
        removed.unlink()
        self.write("tests/ignored.py", "ignored canary")
        self.write("tests/local.py", "untracked canary")

        stage_candidate(self.checkout, self.stage)

        actual = {str(path.relative_to(self.stage)): path.read_text(encoding="utf-8")
                  for path in self.stage.rglob("*") if path.is_file()}
        self.assertEqual(actual, {"temper/edited.py": "working bytes",
                                  "tests/new_test.py": "staged addition"})

    def test_refuses_file_link_to_outside_checkout(self):
        edited = self.write("temper/edited.py", "indexed bytes")
        self.git("add", "--", "temper/edited.py")
        outside = self.root / "outside.py"
        outside.write_text("outside canary", encoding="utf-8")
        edited.unlink()
        edited.symlink_to(outside)

        with self.assertRaises(OSError):
            stage_candidate(self.checkout, self.stage)
        self.assertFalse((self.stage / "temper/edited.py").exists())

    def test_refuses_directory_link_to_outside_checkout(self):
        self.write("temper/edited.py", "indexed bytes")
        self.git("add", "--", "temper/edited.py")
        outside = self.root / "outside"
        (self.checkout / "temper").rename(outside)
        (outside / "edited.py").write_text("outside canary", encoding="utf-8")
        (self.checkout / "temper").symlink_to(outside, target_is_directory=True)

        with self.assertRaises(OSError):
            stage_candidate(self.checkout, self.stage)
        self.assertFalse((self.stage / "temper/edited.py").exists())
