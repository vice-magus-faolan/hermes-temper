# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from scripts import native_verify

PIN = "a6d60eda2aa6d0bf59189a79647ca8e35600a141"


class KanbanOwnerReadinessTests(unittest.TestCase):
    def setUp(self):
        self.home = Path("fixture-hermes-home")
        self.owner = Mock()
        self.owner.poll.return_value = None
        self.ready = SimpleNamespace(
            state="ready", reason_code=None,
            endpoint=SimpleNamespace(profile_id=str(self.home), code_sha=PIN),
        )
        self.discover = Mock()
        # Stub the lazy discovery import; no Hermes runtime or owner process is needed.
        runtime = ModuleType("hermes_cli.gateway_runtime")
        runtime.__dict__["discover_gateway_endpoint"] = self.discover
        self.enterContext(patch.dict(sys.modules, {runtime.__name__: runtime}))
        self.enterContext(patch.object(native_verify, "time", SimpleNamespace(
            monotonic=lambda: 0.0, sleep=Mock(),
        )))

    def test_control_timeout_retries_until_pinned_owner_is_ready(self):
        timeout = SimpleNamespace(state="inaccessible", reason_code="control_timeout", endpoint=None)
        self.discover.side_effect = [timeout, self.ready]

        native_verify.wait_for_kanban_owner(self.home, self.owner, PIN)

        self.assertEqual(self.discover.call_count, 2)

    def test_unrelated_inaccessible_verdict_fails_without_retry(self):
        refused = SimpleNamespace(state="inaccessible", reason_code="authorization", endpoint=None)
        self.discover.side_effect = [refused, self.ready]

        with self.assertRaisesRegex(AssertionError, r"inaccessible \(authorization\)"):
            native_verify.wait_for_kanban_owner(self.home, self.owner, PIN)

        self.discover.assert_called_once_with(self.home, timeout=1)

    def test_ready_verdict_with_wrong_profile_or_code_sha_fails(self):
        for profile_id, code_sha in (
            ("other-hermes-home", PIN),
            (str(self.home), "0" * 40),
        ):
            with self.subTest(profile_id=profile_id, code_sha=code_sha):
                wrong_owner = SimpleNamespace(
                    state="ready", reason_code=None,
                    endpoint=SimpleNamespace(profile_id=profile_id, code_sha=code_sha),
                )
                self.discover.side_effect = [wrong_owner, self.ready]

                with self.assertRaises(AssertionError):
                    native_verify.wait_for_kanban_owner(self.home, self.owner, PIN)
