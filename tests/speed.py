"""How the speed tests measure, so that a busy computer or a slow CI runner doesn't fail them."""

from __future__ import annotations

import time
from collections.abc import Callable


def fastest(run: Callable[[], object], limit: float, tries: int = 3) -> float:
    """Best processor time of up to `tries` runs, in seconds; stops at the first one inside `limit`.

    Processor time leaves out waiting for other programs. Limits are about three times the normal
    time on a CI runner: they are there to catch work that grows much faster than the input.
    """
    best = float("inf")
    for _ in range(tries):
        started = time.process_time()
        run()
        best = min(best, time.process_time() - started)
        if best < limit:
            break
    return best
