"""Sandbox isolation, hostile WASM containment, and wheel packaging tests (#213)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.extensions import wasm_runner
from chavanni.core.extensions.contract import CONTRACT_SCHEMA_PATH
from chavanni.core.extensions.plugins import BUNDLED_DIR, discover_bundled_plugins
from chavanni.core.extensions.wasm_runner import (
    DEFAULT_FUEL_LIMIT,
    DEFAULT_LINEAR_MEMORY_BYTES,
    DEFAULT_RLIMIT_FSIZE_BYTES,
    WasmSandboxError,
    run_wasm_plugin,
)
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name


def _wat_to_wasm_in_subprocess(wat: str) -> bytes:
    """Compile small WAT to WASM in a subprocess so the test process NEVER imports wasmtime."""
    code = (
        "import sys, wasmtime; "
        "sys.stdout.buffer.write(wasmtime.wat2wasm(sys.stdin.read()))"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code],
        input=wat.encode("utf-8"),
        capture_output=True,
        check=True,
        timeout=15,
    )
    return proc.stdout


def test_web_process_never_imports_wasmtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Booting FastAPI TestClient and calling preview, enable, and run must NOT import wasmtime."""
    assert "wasmtime" not in sys.modules
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "config"))
    cfg = Config.load()
    cfg.ensure_dirs()
    migrate(cfg.db_path)

    conn = connect_rw(cfg.db_path)
    try:
        sess = create_session(conn, scope="full")
    finally:
        conn.close()

    app = create_app(cfg)
    with TestClient(
        app,
        base_url="https://localhost",
        cookies={session_cookie_name(cfg): sess.session_id},
        headers={"Origin": "https://localhost"},
    ) as client:
        # Localhost session without passkey works via create_app default test mode or bootstrap
        r_list = client.get("/api/extensions/plugins")
        assert r_list.status_code == 200, r_list.text
        body = r_list.json()
        assert body["plugins_enabled"] is True
        ids = {p["id"] for p in body["plugins"]}
        assert {"asset_drift", "goal_projection"} <= ids
        assert all(p["enabled"] is False for p in body["plugins"])

        r_prev = client.post("/api/extensions/plugins/asset_drift/preview", json={})
        assert r_prev.status_code == 200, r_prev.text
        assert r_prev.json()["cards"]

        r_tog = client.post(
            "/api/extensions/plugins/asset_drift/toggle",
            json={"enabled": True},
        )
        assert r_tog.status_code == 200, r_tog.text
        assert r_tog.json()["plugin"]["enabled"] is True

        r_run = client.post("/api/extensions/plugins/asset_drift/run")
        assert r_run.status_code == 200, r_run.text
        assert r_run.json()["run"]["ok"] is True

    assert "wasmtime" not in sys.modules


def test_minimal_env_secret_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hostile WASI module inspecting environ_sizes_get must see 0 env vars and no parent secret."""
    monkeypatch.setenv("CHAVANNI_TEST_SECRET", "ABCDE1234F-top-secret")
    # WASI module that calls environ_sizes_get and prints {"count":<n>} to stdout.
    wat = r"""
    (module
      (import "wasi_snapshot_preview1" "environ_sizes_get"
        (func $env_sizes (param i32 i32) (result i32)))
      (import "wasi_snapshot_preview1" "fd_write"
        (func $fd_write (param i32 i32 i32 i32) (result i32)))
      (memory (export "memory") 1)
      ;; Buffer at 100: {"env_count":0}
      (data (i32.const 100) "{\"env_count\":0}")
      (func (export "_start")
        (local $cnt i32)
        (drop (call $env_sizes (i32.const 0) (i32.const 4)))
        (local.set $cnt (i32.load (i32.const 0)))
        ;; Put ASCII digit ('0' + min(cnt, 9)) at offset 113
        (if (i32.gt_u (local.get $cnt) (i32.const 9))
          (then (local.set $cnt (i32.const 9))))
        (i32.store8 (i32.const 113) (i32.add (i32.const 48) (local.get $cnt)))
        ;; iovec at 16: ptr=100, len=15
        (i32.store (i32.const 16) (i32.const 100))
        (i32.store (i32.const 20) (i32.const 15))
        (drop (call $fd_write (i32.const 1) (i32.const 16) (i32.const 1) (i32.const 24)))
      )
    )
    """
    wasm = _wat_to_wasm_in_subprocess(wat)
    res = run_wasm_plugin(
        plugin_id="env_probe",
        wasm_bytes=wasm,
        input_payload={"schema_version": 1, "run_date": "2026-06-15", "settings": {}, "views": {}},
    )
    assert res.output == {"env_count": 0}
    assert "ABCDE1234F" not in str(res.output)
    assert "wasmtime" not in sys.modules


@pytest.mark.parametrize(
    ("fuel_limit", "wall_timeout_seconds", "expected_error_kinds"),
    [
        pytest.param(10_000, 10.0, ("fuel_exhausted",), id="fuel-metering"),
        # Verify the wall deadline contains an infinite loop before the production fuel budget runs out.
        pytest.param(DEFAULT_FUEL_LIMIT, 1.0, ("fuel_exhausted", "timeout"), id="wall-timeout"),
    ],
)
def test_hostile_infinite_loop_is_contained(
    fuel_limit: int, wall_timeout_seconds: float, expected_error_kinds: tuple[str, ...]
) -> None:
    """Check fuel metering and wall-timeout containment."""
    wat = """
    (module
      (memory (export "memory") 1)
      (func (export "_start")
        (loop $L
          (br $L)
        )
      )
    )
    """
    wasm = _wat_to_wasm_in_subprocess(wat)
    with pytest.raises(WasmSandboxError) as exc_info:
        run_wasm_plugin(
            plugin_id="infinite_loop",
            wasm_bytes=wasm,
            input_payload={"schema_version": 1, "run_date": "2026-06-15", "settings": {}, "views": {}},
            fuel_limit=fuel_limit,
            wall_timeout_seconds=wall_timeout_seconds,
        )
    assert exc_info.value.error_kind in expected_error_kinds


def test_hostile_memory_bomb_production_limit() -> None:
    """Hostile memory.grow past 64 MiB fails cleanly (trap or failed memory.grow -> non-zero exit)."""
    wat = """
    (module
      (import "wasi_snapshot_preview1" "proc_exit" (func $exit (param i32)))
      (memory (export "memory") 1)
      (func (export "_start")
        (local $res i32)
        ;; Try to grow by 2048 pages (128 MiB > 64 MiB StoreLimits)
        (local.set $res (memory.grow (i32.const 2048)))
        (if (i32.eq (local.get $res) (i32.const -1))
          (then (call $exit (i32.const 42))))
      )
    )
    """
    wasm = _wat_to_wasm_in_subprocess(wat)
    with pytest.raises(WasmSandboxError) as exc_info:
        run_wasm_plugin(
            plugin_id="memory_bomb",
            wasm_bytes=wasm,
            input_payload={"schema_version": 1, "run_date": "2026-06-15", "settings": {}, "views": {}},
            linear_memory_bytes=DEFAULT_LINEAR_MEMORY_BYTES,
        )
    assert exc_info.value.error_kind in ("memory_limit", "runtime_error")


def test_hostile_stdout_bomb_production_limit() -> None:
    """Hostile stdout bomb writing >4 MiB is stopped cleanly by RLIMIT_FSIZE / 2 MiB output cap."""
    wat = """
    (module
      (import "wasi_snapshot_preview1" "fd_write"
        (func $fd_write (param i32 i32 i32 i32) (result i32)))
      (memory (export "memory") 2)
      (func (export "_start")
        (local $i i32)
        ;; Fill 65536 bytes at offset 65536 with 'A'
        (memory.fill (i32.const 65536) (i32.const 65) (i32.const 65536))
        (i32.store (i32.const 0) (i32.const 65536))
        (i32.store (i32.const 4) (i32.const 65536))
        ;; Attempt to write 128 * 64 KiB = 8 MiB
        (local.set $i (i32.const 0))
        (loop $L
          (drop (call $fd_write (i32.const 1) (i32.const 0) (i32.const 1) (i32.const 8)))
          (local.set $i (i32.add (local.get $i) (i32.const 1)))
          (br_if $L (i32.lt_u (local.get $i) (i32.const 128)))
        )
      )
    )
    """
    wasm = _wat_to_wasm_in_subprocess(wat)
    with pytest.raises(WasmSandboxError) as exc_info:
        run_wasm_plugin(
            plugin_id="stdout_bomb",
            wasm_bytes=wasm,
            input_payload={"schema_version": 1, "run_date": "2026-06-15", "settings": {}, "views": {}},
            fsize_bytes=DEFAULT_RLIMIT_FSIZE_BYTES,
        )
    assert exc_info.value.error_kind in ("output_limit", "runtime_error", "invalid_output")


def test_decimal_string_precision_round_trip() -> None:
    """Large exact decimal strings round-trip through WASI stdin/stdout without float precision loss."""
    wat = r"""
    (module
      (import "wasi_snapshot_preview1" "fd_read"
        (func $fd_read (param i32 i32 i32 i32) (result i32)))
      (import "wasi_snapshot_preview1" "fd_write"
        (func $fd_write (param i32 i32 i32 i32) (result i32)))
      (memory (export "memory") 1)
      (func (export "_start")
        (local $n i32)
        ;; Read up to 4096 bytes into offset 1024
        (i32.store (i32.const 0) (i32.const 1024))
        (i32.store (i32.const 4) (i32.const 4096))
        (drop (call $fd_read (i32.const 0) (i32.const 0) (i32.const 1) (i32.const 8)))
        (local.set $n (i32.load (i32.const 8)))
        ;; Echo exact bytes to stdout
        (i32.store (i32.const 16) (i32.const 1024))
        (i32.store (i32.const 20) (local.get $n))
        (drop (call $fd_write (i32.const 1) (i32.const 16) (i32.const 1) (i32.const 24)))
      )
    )
    """
    wasm = _wat_to_wasm_in_subprocess(wat)
    exact = "99999999999999999999.12345678"
    res = run_wasm_plugin(
        plugin_id="echo_dec",
        wasm_bytes=wasm,
        input_payload={"schema_version": 1, "run_date": "2026-06-15", "exact": exact},
    )
    assert res.output["exact"] == exact


def test_bundled_artifacts_and_wheel_packaging(tmp_path: Path) -> None:
    """Bundled manifests match source templates and package includes contract + .wasm files."""
    repo_root = Path(__file__).resolve().parents[2]
    assert CONTRACT_SCHEMA_PATH.is_file()
    bundled = discover_bundled_plugins()
    assert {"asset_drift", "goal_projection"} <= set(bundled.keys())

    # Verify source template manifests match bundled manifests byte-for-byte.
    assert (repo_root / "plugins" / "asset-drift" / "manifest.toml").read_bytes() == (
        BUNDLED_DIR / "asset_drift" / "manifest.toml"
    ).read_bytes()
    assert (repo_root / "plugins" / "goal-projection" / "manifest.toml").read_bytes() == (
        BUNDLED_DIR / "goal_projection" / "manifest.toml"
    ).read_bytes()

    # Build a wheel in tmp_path and inspect its contents.
    env = dict(os.environ)
    proc = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path)],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.returncode == 0
    wheels = list(tmp_path.glob("chavanni-*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0], "r") as zf:
        names = set(zf.namelist())
    assert "chavanni/core/extensions/plugin-contract-v1.json" in names
    assert "chavanni/core/extensions/bundled/asset_drift/manifest.toml" in names
    assert "chavanni/core/extensions/bundled/asset_drift/plugin.wasm" in names
    assert "chavanni/core/extensions/bundled/goal_projection/manifest.toml" in names
    assert "chavanni/core/extensions/bundled/goal_projection/plugin.wasm" in names


_PRINTS_THEN = """
(module
  (import "wasi_snapshot_preview1" "fd_write" (func $fd_write (param i32 i32 i32 i32) (result i32)))
  (memory (export "memory") 1)
  (data (i32.const 0) "\\10\\00\\00\\00\\0c\\00\\00\\00")
  (data (i32.const 16) "price is 42\\0a")
  (func $loop (call $loop))
  (func (export "_start")
    (local $i i32)
    ;; 300 lines of other text, longer than what is kept.
    (loop $l
      (drop (call $fd_write (i32.const 2) (i32.const 0) (i32.const 1) (i32.const 8)))
      (local.set $i (i32.add (local.get $i) (i32.const 1)))
      (br_if $l (i32.lt_s (local.get $i) (i32.const 300))))
    (i32.store8 (i32.const 25) (i32.const 0x39))
    (drop (call $fd_write (i32.const 2) (i32.const 0) (i32.const 1) (i32.const 8)))
    CRASH))
"""


@pytest.mark.parametrize(
    ("crash", "reason"),
    [
        ("(unreachable)", "unreachable"),
        ("(drop (i32.div_s (i32.const 1) (i32.const 0)))", "divide by zero"),
        ("(drop (i32.load (i32.const 0x7fffffff)))", "out of bounds memory access"),
        ("(call $loop)", "call stack exhausted"),
    ],
)
def test_a_crash_names_its_reason_and_keeps_the_last_output(crash: str, reason: str) -> None:
    wasm = _wat_to_wasm_in_subprocess(_PRINTS_THEN.replace("CRASH", crash))
    with pytest.raises(WasmSandboxError) as failed:
        run_wasm_plugin(plugin_id="crashes", wasm_bytes=wasm, input_payload={})
    assert reason in str(failed.value) and "backtrace" not in str(failed.value)
    assert failed.value.error_kind == "runtime_error"
    # Only the last line says 92; it is a separate field, so pages can keep it out of the error.
    assert failed.value.stderr_excerpt.endswith("price is 92")
    assert "price is" not in str(failed.value)


def test_waiting_for_another_plugin_is_not_counted_as_running_time() -> None:
    prints_an_empty_object = r"""
    (module
      (import "wasi_snapshot_preview1" "fd_write" (func $fd_write (param i32 i32 i32 i32) (result i32)))
      (memory (export "memory") 1)
      (data (i32.const 0) "\08\00\00\00\02\00\00\00{}")
      (func (export "_start") (drop (call $fd_write (i32.const 1) (i32.const 0) (i32.const 1) (i32.const 16)))))
    """
    wasm = _wat_to_wasm_in_subprocess(prints_an_empty_object)
    held = 0.4
    wasm_runner._WASM_CHILD_LOCK.acquire()
    timer = threading.Timer(held, wasm_runner._WASM_CHILD_LOCK.release)
    timer.start()
    began = time.monotonic()
    result = run_wasm_plugin(plugin_id="waits", wasm_bytes=wasm, input_payload={})
    waited_and_ran = time.monotonic() - began
    timer.join()
    assert result.duration_ms <= (waited_and_ran - held) * 1000 + 100


def test_wasm_json_nesting_depth_boundary_and_stdin_size_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _wat_printing(payload: str) -> bytes:
        raw = payload.encode("utf-8")
        escaped = "".join(f"\\{b:02x}" for b in raw)
        n = len(raw)
        n_le = "".join(f"\\{b:02x}" for b in n.to_bytes(4, "little"))
        wat = f"""
        (module
          (import "wasi_snapshot_preview1" "fd_write" (func $fd_write (param i32 i32 i32 i32) (result i32)))
          (memory (export "memory") 1)
          (data (i32.const 0) "\\10\\00\\00\\00{n_le}")
          (data (i32.const 16) "{escaped}")
          (func (export "_start")
            (drop (call $fd_write (i32.const 1) (i32.const 0) (i32.const 1) (i32.const 8)))))
        """
        return _wat_to_wasm_in_subprocess(wat)

    # Top-level object is depth 1; 31 nested arrays around a scalar = depth 32 (allowed).
    ok_payload = '{"o":' + ("[" * 31) + "1" + ("]" * 31) + "}"
    ok_res = run_wasm_plugin(
        plugin_id="depth_ok", wasm_bytes=_wat_printing(ok_payload), input_payload={}
    )
    assert "o" in ok_res.output

    # 32 nested arrays around a scalar inside top-level object = depth 33 (rejected).
    too_deep_payload = '{"o":' + ("[" * 32) + "1" + ("]" * 32) + "}"
    with pytest.raises(WasmSandboxError, match="nesting exceeds") as excinfo:
        run_wasm_plugin(
            plugin_id="depth_bad",
            wasm_bytes=_wat_printing(too_deep_payload),
            input_payload={},
        )
    assert excinfo.value.error_kind == "invalid_output"

    # Stdin exceeding MAX_PLUGIN_STDIN_BYTES (8 MiB) must fail before spawning a child process.
    minimal_wasm = _wat_printing("{}")

    def fail_popen(*_a, **_kw):
        raise AssertionError("subprocess.Popen must not run when stdin exceeds MAX_PLUGIN_STDIN_BYTES")

    monkeypatch.setattr(wasm_runner.subprocess, "Popen", fail_popen)
    oversized = {"blob": "x" * (wasm_runner.MAX_PLUGIN_STDIN_BYTES + 1024)}
    with pytest.raises(WasmSandboxError, match="8 MiB") as stdin_exc:
        run_wasm_plugin(plugin_id="big_stdin", wasm_bytes=minimal_wasm, input_payload=oversized)
    assert stdin_exc.value.error_kind == "input_limit"
