#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage only indexed verifier inputs, using their current working bytes."""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path

INPUTS = ("temper", "tests", "scripts/native_verify.py", "scripts/stage_unit_candidate.py")
MAX_BYTES = 16 * 1024 * 1024
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# Changing either the meaning or framing requires a new domain version.
IDENTITY_DOMAIN = b"Temper working-input snapshot identity\0v1\0"


def copy_working_file(root_fd: int, path: Path, target: Path, remaining: int) -> bytes | None:
    with ExitStack() as stack:
        parent = root_fd
        try:
            # Verify directories as we open them, not by checking a path and
            # then reopening it. A replacement symlink cannot redirect the copy.
            for part in path.parts[:-1]:
                parent = os.open(part, DIRECTORY, dir_fd=parent)
                stack.callback(os.close, parent)
            entry = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(entry.st_mode):
                raise OSError(f"not a regular file: {path}")
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            return None  # Deleted from the working tree, even if still indexed.
        source = stack.enter_context(os.fdopen(fd, "rb"))
        opened = os.fstat(source.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise OSError(f"not a single-link regular file: {path}")
        data = source.read(min(remaining, opened.st_size) + 1)
        if len(data) > remaining or len(data) != opened.st_size:
            raise OSError(f"working input changed during staging or exceeded the 16 MiB snapshot limit: {path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as output:
            if output.write(data) != len(data):
                raise OSError(f"short write while staging working input: {path}")
        return data


def stage_candidate(root: Path, destination: Path) -> str:
    tracked = subprocess.check_output(
        ["git", "-C", root, "ls-files", "-z", "--cached", "--deduplicate", "--", *INPUTS]
    )
    remaining = MAX_BYTES
    digest = hashlib.sha256(IDENTITY_DOMAIN)
    root_fd = os.open(root, DIRECTORY)
    try:
        # Hash raw index names in bytewise order; filesystem decoding is only
        # for opening them and cannot normalize the identity representation.
        for raw in sorted(part for part in tracked.split(b"\0") if part):
            path = Path(os.fsdecode(raw))
            data = copy_working_file(root_fd, path, destination / path, remaining)
            if data is None:
                continue
            remaining -= len(data)
            # Unsigned 8-byte big-endian lengths make empty admitted files
            # distinct from omissions and prevent path/data boundary ambiguity.
            digest.update(len(raw).to_bytes(8, "big"))
            digest.update(raw)
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
    finally:
        os.close(root_fd)
    return digest.hexdigest()


if __name__ == "__main__":
    try:
        identity = stage_candidate(Path.cwd(), Path(sys.argv[1]))
        print(f"Temper working-input snapshot identity v1: sha256:{identity}")
    except (OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Cannot stage Temper working inputs: {exc}")
