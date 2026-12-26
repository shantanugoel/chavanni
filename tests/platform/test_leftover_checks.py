"""The checks that stop unused and copied Python code from piling up."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KNOWN = "scripts/copied-test-functions.txt"

ORIGINAL = """
def total(rows):
    result = 0
    for row in rows:
        if row.kept:
            result += row.amount
    return result
"""
RENAMED = """
def add_up(entries: list) -> int:
    '''Another name and other variables, the same work.'''
    amount = 0
    for entry in entries:
        if entry.kept:
            amount += entry.amount
    return amount
"""


def _run(script: str, root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / script), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


def _repo(root: Path, files: dict[str, str]) -> Path:
    for name, text in {KNOWN: "", "src/__init__.py": "", "tests/__init__.py": "", **files}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_a_copy_with_other_variable_names_is_found(tmp_path: Path) -> None:
    result = _run("check_copied_functions.py", _repo(tmp_path, {"src/a.py": ORIGINAL, "src/b.py": RENAMED}))
    assert result.returncode == 1
    assert "src/a.py:2 total" in result.stdout and "src/b.py:2 add_up" in result.stdout


def test_a_function_that_calls_something_else_is_not_a_copy(tmp_path: Path) -> None:
    other = ORIGINAL.replace("row.amount", "row.units")
    result = _run("check_copied_functions.py", _repo(tmp_path, {"src/a.py": ORIGINAL, "src/b.py": other}))
    assert (result.returncode, result.stdout) == (0, "")


def test_a_listed_test_copy_passes_until_another_is_added(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"tests/a.py": ORIGINAL, "tests/b.py": RENAMED})
    found = _run("check_copied_functions.py", repo)
    assert found.returncode == 1
    key = found.stdout.split("[")[1].split("]")[0]
    (repo / KNOWN).write_text(f"{key} 2 total\n", encoding="utf-8")
    assert _run("check_copied_functions.py", repo).returncode == 0

    (repo / "tests/c.py").write_text(ORIGINAL, encoding="utf-8")
    assert _run("check_copied_functions.py", repo).returncode == 1

    # Shrinking never raises an allowance, and forgets a copy that is gone.
    assert _run("check_copied_functions.py", repo, "--shrink").returncode == 0
    assert f"{key} 2 total" in (repo / KNOWN).read_text(encoding="utf-8")
    (repo / "tests/b.py").unlink()
    (repo / "tests/c.py").unlink()
    _run("check_copied_functions.py", repo, "--shrink")
    assert key not in (repo / KNOWN).read_text(encoding="utf-8")


def test_unused_code_is_found_and_an_exception_needs_a_reason(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {
        "src/a.py": "LIMIT = 3\n\ndef unused():\n    return 1\n",
        "tests/test_a.py": "from src.a import unused\n\ndef test_it():\n    assert unused() == 1\n",
    })
    result = _run("check_dead_code.py", repo)
    assert result.returncode == 1
    assert "src/a.py:3: unused function 'unused' [V103]" in result.stdout
    assert "unused variable 'LIMIT' [V107]" in result.stdout

    for noqa in ("noqa", "noqa: V103", "noqa: E501, V103"):
        (repo / "src/a.py").write_text(f"def unused():  # {noqa}\n    return 1\n", encoding="utf-8")
        assert "name the code and the reason" in _run("check_dead_code.py", repo).stdout
    (repo / "src/a.py").write_text("def unused():  # noqa: V103 -- a library calls it\n    return 1\n", encoding="utf-8")
    assert _run("check_dead_code.py", repo).returncode == 0
