"""The first-page JavaScript size check counts both first pages, their static imports and preloads."""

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


def _incompressible(size: int) -> bytes:
    chunk = bytearray()
    seed = b"chavanni-size-check"
    while len(chunk) < size:
        seed = hashlib.sha256(seed).digest()
        chunk.extend(seed)
    return bytes(chunk[:size])


def test_size_check_counts_entry_first_pages_static_imports_and_preloads(tmp_path: Path) -> None:
    files = {
        "assets/index-entry.js": b"console.log('entry');",
        "assets/preload-chunk.js": b"console.log('preload');",
        "assets/nested-chunk.js": b"console.log('nested');",
        "assets/imported-chunk.js": b"console.log('imported');",
        "assets/AuthScreen-chunk.js": b"console.log('auth');",
        "assets/auth-import.js": b"console.log('auth imported');",
        "assets/OverviewPage-chunk.js": b"console.log('overview');",
        "assets/overview-import.js": b"console.log('overview imported');",
        "assets/lazy-chunk.js": b"console.log('lazy');" * 100_000,
        "assets/echarts-chunk.js": b"console.log('charts');" * 100_000,
    }
    manifest = {
        "index.html": {
            "file": "assets/index-entry.js",
            "isEntry": True,
            "imports": ["_imported"],
            "dynamicImports": ["src/pages/AuthScreen.tsx", "src/pages/OverviewPage.tsx", "lazy"],
        },
        "_imported": {"file": "assets/imported-chunk.js"},
        "_preload": {
            "file": "assets/preload-chunk.js",
            "imports": ["_nested"],
        },
        "_nested": {"file": "assets/nested-chunk.js"},
        "src/pages/AuthScreen.tsx": {
            "file": "assets/AuthScreen-chunk.js",
            "src": "src/pages/AuthScreen.tsx",
            "isDynamicEntry": True,
            "imports": ["_auth_import"],
            "dynamicImports": ["lazy"],
        },
        "_auth_import": {"file": "assets/auth-import.js"},
        "src/pages/OverviewPage.tsx": {
            "file": "assets/OverviewPage-chunk.js",
            "src": "src/pages/OverviewPage.tsx",
            "isDynamicEntry": True,
            "imports": ["_overview_import"],
            "dynamicImports": ["echarts"],
        },
        "_overview_import": {"file": "assets/overview-import.js"},
        "lazy": {"file": "assets/lazy-chunk.js"},
        "echarts": {"file": "assets/echarts-chunk.js"},
    }
    index = (
        '<!doctype html><script type="module" crossorigin src="/assets/index-entry.js"></script>'
        '<link rel="modulepreload" crossorigin href="/assets/preload-chunk.js">'
    )
    _write_build(tmp_path, files, manifest, index)
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    for expected in (
        "assets/index-entry.js",
        "assets/imported-chunk.js",
        "assets/preload-chunk.js",
        "assets/nested-chunk.js",
        "assets/AuthScreen-chunk.js",
        "assets/auth-import.js",
        "assets/OverviewPage-chunk.js",
        "assets/overview-import.js",
    ):
        assert expected in result.stdout, result.stdout
    assert "assets/lazy-chunk.js" not in result.stdout
    assert "assets/echarts-chunk.js" not in result.stdout


def test_size_check_fails_when_echarts_is_a_static_import_of_overview(tmp_path: Path) -> None:
    files = {
        "assets/index-entry.js": b"console.log('entry');",
        "assets/AuthScreen-chunk.js": b"console.log('auth');",
        "assets/OverviewPage-chunk.js": b"console.log('overview');",
        "assets/echarts-chunk.js": _incompressible(270 * 1024),
    }
    manifest = {
        "index.html": {
            "file": "assets/index-entry.js",
            "isEntry": True,
            "dynamicImports": ["src/pages/AuthScreen.tsx", "src/pages/OverviewPage.tsx"],
        },
        "src/pages/AuthScreen.tsx": {
            "file": "assets/AuthScreen-chunk.js",
            "src": "src/pages/AuthScreen.tsx",
            "isDynamicEntry": True,
        },
        "src/pages/OverviewPage.tsx": {
            "file": "assets/OverviewPage-chunk.js",
            "src": "src/pages/OverviewPage.tsx",
            "isDynamicEntry": True,
            "imports": ["echarts"],
        },
        "echarts": {"file": "assets/echarts-chunk.js"},
    }
    index = '<script type="module" src="/assets/index-entry.js"></script>'
    _write_build(tmp_path, files, manifest, index)
    result = _run(tmp_path)
    assert result.returncode != 0
    assert "over the 250 KB limit" in result.stderr


def test_size_check_fails_over_250_kb_gzipped(tmp_path: Path) -> None:
    files = {
        "assets/index-entry.js": _incompressible(270 * 1024),
        "assets/AuthScreen-chunk.js": b"console.log('auth');",
        "assets/OverviewPage-chunk.js": b"console.log('overview');",
    }
    manifest = {
        "index.html": {"file": "assets/index-entry.js", "isEntry": True},
        "src/pages/AuthScreen.tsx": {
            "file": "assets/AuthScreen-chunk.js",
            "src": "src/pages/AuthScreen.tsx",
            "isDynamicEntry": True,
        },
        "src/pages/OverviewPage.tsx": {
            "file": "assets/OverviewPage-chunk.js",
            "src": "src/pages/OverviewPage.tsx",
            "isDynamicEntry": True,
        },
    }
    index = '<script type="module" src="/assets/index-entry.js"></script>'
    _write_build(tmp_path, files, manifest, index)
    result = _run(tmp_path)
    assert result.returncode != 0
    assert "over the 250 KB limit" in result.stderr
