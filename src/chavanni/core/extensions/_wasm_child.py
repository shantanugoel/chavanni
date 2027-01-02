"""Isolated WASI Pulley64 child process for Chavanni WASM plugins.

This is the ONLY module in the entire Chavanni codebase allowed to import `wasmtime`.
The web server, scheduler, and CLI spawn this module via:
    [sys.executable, "-I", "-B", "-m", "chavanni.core.extensions._wasm_child"]
with a minimal environment and strict OS resource limits applied BEFORE importing `wasmtime`.
"""

from __future__ import annotations

import json
import os
import re
import struct
import sys
import time
from typing import Any

try:
    import resource
except ImportError:  # Windows has no `resource`; parent Job Objects enforce OS limits.
    resource = None  # type: ignore[assignment]

_MAX_HEADER_BYTES = 64 * 1024
_MAX_WASM_BYTES = 2 * 1024 * 1024
_MAX_ERROR_TEXT_CHARS = 500
_WASM_MAGIC = b"\x00asm"


def _emit_envelope(payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


def _read_exact(n: int) -> bytes:
    buf = sys.stdin.buffer.read(n)
    if len(buf) != n:
        raise ValueError(f"Unexpected EOF reading child stdin (wanted {n}, got {len(buf)}).")
    return buf


def _set_rlimit(limit_const: int, target: int, *, required: bool, name: str) -> None:
    try:
        soft, hard = resource.getrlimit(limit_const)
        if hard != resource.RLIM_INFINITY and hard > 0:
            effective_soft = min(target, hard)
            effective_hard = min(target, hard)
        else:
            effective_soft = target
            effective_hard = target
        resource.setrlimit(limit_const, (effective_soft, effective_hard))
    except (OSError, ValueError) as exc:
        if required:
            raise RuntimeError(f"Failed to install mandatory {name} limit: {exc}") from exc


def _apply_os_limits(
    *,
    memory_bytes: int,
    cpu_seconds: int,
    fsize_bytes: int,
) -> None:
    if resource is None:
        return
    is_linux = sys.platform.startswith("linux")
    # Fail closed on Linux if mandatory RLIMIT_AS, RLIMIT_CPU, or RLIMIT_FSIZE cannot be set.
    if is_linux and hasattr(resource, "RLIMIT_AS"):
        _set_rlimit(resource.RLIMIT_AS, memory_bytes, required=True, name="RLIMIT_AS")
    if hasattr(resource, "RLIMIT_CPU"):
        _set_rlimit(resource.RLIMIT_CPU, cpu_seconds, required=is_linux, name="RLIMIT_CPU")
    if hasattr(resource, "RLIMIT_FSIZE"):
        _set_rlimit(resource.RLIMIT_FSIZE, fsize_bytes, required=is_linux, name="RLIMIT_FSIZE")


def _peak_rss_bytes() -> int:
    if resource is None:
        from chavanni.core.win_job import peak_rss_bytes  # noqa: PLC0415

        return peak_rss_bytes()
    usage = resource.getrusage(resource.RUSAGE_SELF)
    # macOS reports ru_maxrss in bytes; Linux reports KiB.
    if sys.platform == "darwin":
        return int(usage.ru_maxrss)
    return int(usage.ru_maxrss) * 1024


def _crash_reason(exc: BaseException) -> str:
    """The cause of a failure. Wasmtime puts it after a list of functions, which the plugin names."""
    msg = str(exc).strip()
    _, found, cause = msg.rpartition("Caused by:")
    lines = [line.strip() for line in (cause if found else msg).splitlines() if line.strip()]
    if not lines:
        return type(exc).__name__
    return re.sub(r"^(\d+: )?(wasm trap: )?", "", lines[0])


def _classify_error(exc: BaseException, fuel_limit: int, remaining_fuel: int | None) -> tuple[str, str]:
    reason = _crash_reason(exc)
    low = reason.lower()
    if remaining_fuel == 0 or "all fuel consumed" in low or "out of fuel" in low:
        return ("fuel_exhausted", f"Plugin exceeded fuel limit ({fuel_limit:,}).")
    if "memory" in low and ("grow" in low or "limit" in low or "allocation" in low):
        return ("memory_limit", "Plugin exceeded linear memory limit.")
    if "file too large" in low or "efbig" in low:
        return ("output_limit", "Plugin exceeded output file size limit.")
    if "Caused by:" in str(exc):
        reason = f"Plugin crashed: {reason}"
    return ("runtime_error", reason[:_MAX_ERROR_TEXT_CHARS])


def main() -> int:
    started = time.monotonic()
    try:
        header_len_raw = _read_exact(4)
        (header_len,) = struct.unpack(">I", header_len_raw)
        if header_len <= 0 or header_len > _MAX_HEADER_BYTES:
            raise ValueError(f"Invalid control header length: {header_len}")
        header = json.loads(_read_exact(header_len).decode("utf-8"))

        wasm_len_raw = _read_exact(4)
        (wasm_len,) = struct.unpack(">I", wasm_len_raw)
        if wasm_len <= 0 or wasm_len > _MAX_WASM_BYTES:
            raise ValueError(f"Invalid WASM module size: {wasm_len}")
        wasm_bytes = _read_exact(wasm_len)
        if not wasm_bytes.startswith(_WASM_MAGIC):
            raise ValueError("Invalid WASM magic header.")

        plugin_id = str(header["plugin_id"])
        in_path = str(header["in_path"])
        out_path = str(header["out_path"])
        err_path = str(header["err_path"])
        memory_bytes = int(header["memory_bytes"])
        cpu_seconds = int(header["cpu_seconds"])
        fsize_bytes = int(header["fsize_bytes"])
        linear_memory_bytes = int(header["linear_memory_bytes"])
        fuel_limit = int(header["fuel_limit"])
    except Exception as exc:
        _emit_envelope(
            {
                "ok": False,
                "error_kind": "protocol_error",
                "error_message": str(exc)[:_MAX_ERROR_TEXT_CHARS],
                "fuel_consumed": 0,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "peak_rss_bytes": _peak_rss_bytes(),
                "stdout_bytes": 0,
            }
        )
        return 1

    # Install OS limits BEFORE importing wasmtime so Wasmtime/Tokio/Rayon allocate inside them.
    try:
        _apply_os_limits(
            memory_bytes=memory_bytes,
            cpu_seconds=cpu_seconds,
            fsize_bytes=fsize_bytes,
        )
    except Exception as exc:
        _emit_envelope(
            {
                "ok": False,
                "error_kind": "sandbox_limit_error",
                "error_message": str(exc)[:_MAX_ERROR_TEXT_CHARS],
                "fuel_consumed": 0,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "peak_rss_bytes": _peak_rss_bytes(),
                "stdout_bytes": 0,
            }
        )
        return 1

    import wasmtime  # noqa: PLC0415 — strictly isolated to this child process

    store: Any = None
    try:
        config = wasmtime.Config()
        config.target = "pulley64"
        config.consume_fuel = True
        config.parallel_compilation = False
        config.memory_reservation = 0
        config.memory_reservation_for_growth = 0
        config.memory_guard_size = 0
        config.signals_based_traps = False

        engine = wasmtime.Engine(config)
        # Compile raw validated WASM bytes directly (zero .cwasm deserialization surface).
        module = wasmtime.Module(engine, wasm_bytes)

        store = wasmtime.Store(engine)
        # Apply StoreLimits and fuel cap BEFORE instantiation so start/init code is bounded.
        store.set_limits(
            memory_size=linear_memory_bytes,
            table_elements=10_000,
            instances=1,
            tables=4,
            memories=1,
        )
        store.set_fuel(fuel_limit)

        wasi_cfg = wasmtime.WasiConfig()
        wasi_cfg.argv = [plugin_id]
        wasi_cfg.env = []
        wasi_cfg.stdin_file = in_path
        wasi_cfg.stdout_file = out_path
        wasi_cfg.stderr_file = err_path
        store.set_wasi(wasi_cfg)

        linker = wasmtime.Linker(engine)
        linker.define_wasi()
        instance = linker.instantiate(store, module)

        exports = instance.exports(store)
        start_fn = exports.get("_start")
        if start_fn is None:
            raise RuntimeError("WASM module does not export '_start' (WASI command entrypoint).")

        try:
            start_fn(store)
        except wasmtime.ExitTrap as exit_trap:
            if exit_trap.code != 0:
                raise RuntimeError(f"Plugin exited with status {exit_trap.code}.") from exit_trap

        remaining_fuel = store.get_fuel()
        fuel_consumed = max(0, fuel_limit - remaining_fuel)
        stdout_bytes = os.path.getsize(out_path) if os.path.exists(out_path) else 0
        _emit_envelope(
            {
                "ok": True,
                "error_kind": None,
                "error_message": None,
                "fuel_consumed": fuel_consumed,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "peak_rss_bytes": _peak_rss_bytes(),
                "stdout_bytes": stdout_bytes,
            }
        )
        return 0
    except Exception as exc:
        remaining_fuel: int | None = None
        if store is not None:
            try:
                remaining_fuel = store.get_fuel()
            except Exception:  # the plugin's own error matters more
                remaining_fuel = None
        fuel_consumed = max(0, fuel_limit - remaining_fuel) if remaining_fuel is not None else 0
        error_kind, error_msg = _classify_error(exc, fuel_limit, remaining_fuel)
        stdout_bytes = os.path.getsize(out_path) if os.path.exists(out_path) else 0
        _emit_envelope(
            {
                "ok": False,
                "error_kind": error_kind,
                "error_message": error_msg,
                "fuel_consumed": fuel_consumed,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "peak_rss_bytes": _peak_rss_bytes(),
                "stdout_bytes": stdout_bytes,
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
