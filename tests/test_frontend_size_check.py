"""The first-page JavaScript size check counts entry, static imports and preloads (issue #35)."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _write_build(root: Path, files: dict[str, bytes], manifest: dict, index: str) -> None:
    static = root / "static"
    (static / ".vite").mkdir(parents=True)
    (static / "index.html").write_text(index, encoding="utf-8")
    (static / ".vite" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for name, content in files.items():
        target = static / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    node = shutil.which("node")
    assert node is not None, "node is required for the frontend size check"
    return subprocess.run(
        [node, str(ROOT / "scripts" / "check_frontend_size.mjs"), str(root / "static")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_size_check_follows_static_imports_and_preloads_but_not_lazy_chunks(tmp_path: Path) -> None:
    files = {
        "assets/index-entry.js": b"console.log('entry');",
        "assets/preload-chunk.js": b"console.log('preload');",
        "assets/nested-chunk.js": b"console.log('nested');",
        "assets/imported-chunk.js": b"console.log('imported');",
        "assets/lazy-chunk.js": b"console.log('lazy');" * 100_000,
    }
    manifest = {
        "index.html": {
            "file": "assets/index-entry.js",
            "isEntry": True,
            "imports": ["_imported"],
            "dynamicImports": ["lazy"],
        },
        "_imported": {"file": "assets/imported-chunk.js"},
        "_preload": {
            "file": "assets/preload-chunk.js",
            "imports": ["_nested"],
        },
        "_nested": {"file": "assets/nested-chunk.js"},
        "lazy": {"file": "assets/lazy-chunk.js"},
    }
    index = (
        '<!doctype html><script type="module" crossorigin src="/assets/index-entry.js"></script>'
        '<link rel="modulepreload" crossorigin href="/assets/preload-chunk.js">'
    )
    _write_build(tmp_path, files, manifest, index)
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "assets/index-entry.js" in result.stdout
    assert "assets/imported-chunk.js" in result.stdout
    assert "assets/preload-chunk.js" in result.stdout
    assert "assets/nested-chunk.js" in result.stdout
    assert "assets/lazy-chunk.js" not in result.stdout


def test_size_check_fails_over_250_kb_gzipped(tmp_path: Path) -> None:
    # Deterministic incompressible bytes so the gzipped size stays over the limit.
    chunk = bytearray()
    seed = b"chavanni-size-check"
    while len(chunk) < 270 * 1024:
        seed = hashlib.sha256(seed).digest()
        chunk.extend(seed)
    files = {"assets/index-entry.js": bytes(chunk[: 270 * 1024])}
    manifest = {"index.html": {"file": "assets/index-entry.js", "isEntry": True}}
    index = '<script type="module" src="/assets/index-entry.js"></script>'
    _write_build(tmp_path, files, manifest, index)
    result = _run(tmp_path)
    assert result.returncode != 0
    assert "over the 250 KB limit" in result.stderr
