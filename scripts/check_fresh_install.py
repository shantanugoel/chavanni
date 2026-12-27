#!/usr/bin/env python3
"""Smoke-check a fresh install: health, sign-in, the first backup, and sample data in and out.

Uses only the standard library so it also runs on the CI host against the Docker container.
Usage: check_fresh_install.py <base-url> <session-cookie-value>
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request


def request(
    base: str, path: str, session: str, method: str = "GET", body: object = None
) -> tuple[int, object]:
    req = urllib.request.Request(
        f"{base}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else b"" if method == "POST" else None,
        headers={
            "Cookie": f"chavanni_session={session}",
            "Origin": base,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            text = res.read().decode("utf-8")
            return res.status, json.loads(text) if text else None
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        raise SystemExit(f"{method} {path} failed with HTTP {exc.code}: {text}") from exc


def wait_for_startup_backup(base: str, session: str) -> None:
    """Wait for the backup the web server takes when it catches up on jobs at startup.

    A `chavanni run backup` started while it runs is refused. Loading sample data before the
    catch-up has begun would skip it.
    """
    # The catch-up runs the feed jobs first, one after another.
    deadline = time.monotonic() + 300
    while True:
        _status, runs = request(base, "/api/jobs", session)
        backup = next((run for run in runs if run["job_name"] == "backup"), None)
        if backup and backup["status"] == "ok":
            return
        if backup and backup["status"] == "failed":
            raise SystemExit(f"The startup backup failed: {backup['error']}")
        if time.monotonic() > deadline:
            state = backup["status"] if backup else "not started"
            raise SystemExit(f"The startup backup had not finished after 5 minutes ({state}).")
        time.sleep(0.5)


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit("Usage: check_fresh_install.py <base-url> <session-cookie-value>")
    base = sys.argv[1].rstrip("/")
    session = sys.argv[2].strip()

    status, health = request(base, "/api/health", session)
    assert status == 200 and health == {"status": "ok"}, health

    status, auth = request(base, "/api/auth/status", session)
    assert status == 200 and auth["authenticated"] is True, auth
    assert auth["data_mode"] == "real", auth

    status, holdings = request(base, "/api/holdings", session)
    assert status == 200 and holdings == [], f"fresh real install should be empty: {holdings}"

    wait_for_startup_backup(base, session)

    status, entered = request(base, "/api/sample-data/enter", session, "POST")
    assert status == 200 and entered["data_mode"] == "sample", entered

    status, auth = request(base, "/api/auth/status", session)
    assert auth["authenticated"] is True and auth["data_mode"] == "sample", auth
    status, holdings = request(base, "/api/holdings", session)
    assert status == 200 and len(holdings) > 0, "sample data should have holdings"

    status, left = request(base, "/api/sample-data/leave", session, "POST")
    assert status == 200 and left["data_mode"] == "real", left
    status, holdings = request(base, "/api/holdings", session)
    assert status == 200 and holdings == [], "leaving sample data should return the empty real data"

    print("Fresh install smoke test passed: signed in, loaded sample data and left sample mode.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
