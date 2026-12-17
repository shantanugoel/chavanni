"""Shared test fixtures."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _normal_umask() -> Iterator[None]:
    """Run every test under the usual umask (022) and undo any umask a test or the CLI sets.

    `chavanni.cli.main.main()` tightens the process umask to 077; without this fixture that would
    leak into later tests and hide files that are created world-readable under a normal umask (#31).
    """
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)
