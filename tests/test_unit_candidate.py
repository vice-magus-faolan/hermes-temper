# SPDX-License-Identifier: GPL-3.0-or-later
"""The unit verifier stages intentional working inputs, not the checkout."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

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

    def test_snapshot_identity_frames_raw_sorted_paths_and_written_bytes(self):
        unusual = b"temper/raw-\xff.py"
        entries = {
            unusual: b"raw working bytes\x00",
            b"temper/empty.py": b"",
            b"tests/z-last.py": b"z bytes",
        }
        for raw_path, data in entries.items():
            path = self.checkout / os.fsdecode(raw_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        omitted = self.write("temper/omitted.py", "indexed then removed")
        irrelevant = self.write("local-canary.txt", "not indexed")
        self.git("add", "--", *(os.fsdecode(path) for path in entries), "temper/omitted.py")
        omitted.unlink()

        first = stage_candidate(self.checkout, self.stage)

        actual = {os.fsencode(str(path.relative_to(self.stage))): path.read_bytes()
                  for path in self.stage.rglob("*") if path.is_file()}
        self.assertEqual(actual, entries)
        # v1 vector: domain, then (length, path, length, bytes) for empty.py,
        # raw-\xff.py and z-last.py in raw path order. Lengths are big-endian u64.
        self.assertEqual(first, "df393112be9de511ea952e3182185e260520e74b02af3b89ade423b9ace89477")

        empty_omitted_stage = self.root / "empty-omitted-stage"
        empty_omitted_stage.mkdir()
        (self.checkout / "temper/empty.py").unlink()
        second = stage_candidate(self.checkout, empty_omitted_stage)
        self.assertFalse((empty_omitted_stage / "temper/empty.py").exists())
        self.assertNotEqual(second, first)

        changed_stage = self.root / "changed-stage"
        changed_stage.mkdir()
        raw_path = os.fsdecode(unusual)
        (self.checkout / raw_path).write_bytes(b"different staged bytes")
        third = stage_candidate(self.checkout, changed_stage)
        self.assertEqual((changed_stage / raw_path).read_bytes(), b"different staged bytes")
        self.assertNotEqual(third, second)

        irrelevant_stage = self.root / "irrelevant-stage"
        irrelevant_stage.mkdir()
        irrelevant.write_text("changed but still irrelevant", encoding="utf-8")
        self.assertEqual(stage_candidate(self.checkout, irrelevant_stage), third)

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
