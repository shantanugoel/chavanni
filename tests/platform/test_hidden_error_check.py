"""The check that stops code from losing a database error without saying so."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_hidden_errors.py"


def _check(root: Path, handler: str) -> subprocess.CompletedProcess[str]:
    source = root / "src" / "a.py"
    source.parent.mkdir(exist_ok=True)
    source.write_text(f"def read(conn):\n    try:\n        rows = conn.all()\n{handler}\n    return rows\n", encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root)], capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize("handler", [
    "    except sqlite3.Error:\n        rows = []",
    "    except sqlite3.IntegrityError:\n        rows = []",
    "    except (OSError, sqlite3.OperationalError):\n        return []",
    "    except Exception:\n        pass",
    "    except:\n        rows = None",
    "    except Exception as exc:\n        rows = []",
    "    except Exception:  # noqa: BLE001\n        rows = []",
])
def test_an_error_that_leaves_no_trace_fails(tmp_path: Path, handler: str) -> None:
    result = _check(tmp_path, handler)
    assert result.returncode == 1
    assert "src/a.py:4: error caught and lost" in result.stdout


@pytest.mark.parametrize(("line", "name"), [
    ("from sqlite3 import OperationalError", "OperationalError"),
    ("from sqlite3 import Error as DbError", "DbError"),
    ("import sqlite3 as db", "db.DataError"),
])
def test_a_database_error_imported_by_name_is_still_seen(tmp_path: Path, line: str, name: str) -> None:
    result = _check(tmp_path, f"    except {name}:\n        {line}\n        rows = []")
    assert result.returncode == 1


@pytest.mark.parametrize("handler", [
    "    except ValueError:\n        rows = []",
    "    except sqlite3.Error:\n        raise RuntimeError('unreadable')",
    "    except sqlite3.Error as exc:\n        rows = explain(exc)",
    "    except Exception:\n        log.warning('unreadable')\n        rows = []",
    "    except Exception:  # noqa: BLE001 - a missing hint changes nothing\n        rows = []",
    "    except sqlite3.Error:\n        # The next request tries again.\n        rows = []",
])
def test_a_narrow_logged_or_explained_error_passes(tmp_path: Path, handler: str) -> None:
    result = _check(tmp_path, handler)
    assert (result.returncode, result.stdout) == (0, "")
