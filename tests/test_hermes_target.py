# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import contextlib
import io
import unittest

from scripts import native_verify
from scripts.native_verify import TARGET_ENV, TARGET_MISMATCH_EXIT, Target, check_target, expected_target

OLD = Target("0.23.6", "a6d60eda2aa6d0bf59189a79647ca8e35600a141")
NEW = Target("1.0.7", "364f6582025d4c9c85690e1030924699f175b02d")


class HermesTargetTests(unittest.TestCase):
    def test_expected_target_requires_release_and_full_commit(self):
        self.assertEqual(expected_target(dict(zip(TARGET_ENV, NEW))), NEW)
        for version, commit in (("", NEW.commit), ("v1.0.7", NEW.commit), ("1.0", NEW.commit),
                                (NEW.version, ""), (NEW.version, NEW.commit[:12]), (NEW.version, NEW.commit.upper())):
            with self.subTest(version=version, commit=commit), self.assertRaises(SystemExit) as raised:
                expected_target(dict(zip(TARGET_ENV, (version, commit))))
            self.assertNotEqual(raised.exception.code, 0)
            self.assertNotEqual(raised.exception.code, TARGET_MISMATCH_EXIT)

    def test_exact_release_is_accepted(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            check_target(NEW, (NEW.version, NEW.commit, 0, NEW.commit))
        self.assertEqual(output.getvalue(), f"Hermes target: v{NEW.version} {NEW.commit}\n")

    def test_wrong_release_is_rejected_with_distinct_exit(self):
        cases = {
            "other release": (OLD.version, OLD.commit, 0, OLD.commit),
            "same version, other commit": (NEW.version, OLD.commit, 0, OLD.commit),
            "commits past the tag": (NEW.version, NEW.commit, 3, NEW.commit),
            "unknown distance": (NEW.version, NEW.commit, None, NEW.commit),
            "checkout disagrees": (NEW.version, NEW.commit, 0, OLD.commit),
            "no checkout": (NEW.version, NEW.commit, 0, None),
            "unknown version": ("unknown", None, None, None),
        }
        for label, installed in cases.items():
            with self.subTest(label), contextlib.redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as raised:
                check_target(NEW, installed)
            self.assertEqual(raised.exception.code, TARGET_MISMATCH_EXIT)
            self.assertIn(f"expected v{NEW.version} {NEW.commit}", err.getvalue())

    def test_verifier_has_no_baked_release(self):
        self.assertFalse(hasattr(native_verify, "HERMES_PIN"))


if __name__ == "__main__":
    unittest.main()
