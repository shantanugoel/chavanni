"""The CI privacy scan fails on real-looking personal data in tracked files (issue #30).

Every PAN here is made up; the planted ones are built at run time so this file itself stays clean.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_private_data.py"

# Built from parts so the scan of this repository does not see them as text.
PLANTED_PAN = "QWERT" + "9876" + "Y"
SAMPLE_PAN = "ABCDE1234F"


def _run(root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


def _repo(tmp_path: Path, files: dict[str, str], allowlist: str | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    if allowlist is not None:
        (repo / "scripts").mkdir(exist_ok=True)
        (repo / "scripts" / "privacy-allowlist.txt").write_text(allowlist, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    return repo


def test_planted_pan_fails_and_is_not_echoed(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"notes.md": f"Statement for {PLANTED_PAN} attached\n"})
    res = _run(repo)
    assert res.returncode == 1, res.stdout
    assert "notes.md:1" in res.stdout
    assert PLANTED_PAN not in res.stdout + res.stderr  # the report masks what it found
    assert "******876Y" in res.stdout


def test_untracked_files_are_not_scanned(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"ok.md": "nothing here\n"})
    (repo / "scratch.md").write_text(f"{PLANTED_PAN}\n", encoding="utf-8")
    assert _run(repo).returncode == 0


def test_include_untracked_scans_new_files_and_respects_gitignore(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {"ok.md": "nothing here\n", ".gitignore": "ignored.txt\n"},
        allowlist=f"pan {SAMPLE_PAN}\n",
    )
    (repo / "ignored.txt").write_text(f"{PLANTED_PAN}\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text(f"{PLANTED_PAN}\n", encoding="utf-8")
    (repo / "link.txt").symlink_to(outside)
    assert _run(repo, "--include-untracked").returncode == 0

    (repo / "new_test.py").write_text(f'PAN = "{PLANTED_PAN}"\n', encoding="utf-8")
    res = _run(repo, "--include-untracked")
    assert res.returncode == 1
    assert "new_test.py:1" in res.stdout
    assert SAMPLE_PAN in res.stdout
    assert PLANTED_PAN not in res.stdout + res.stderr


def test_sample_pans_are_allowed_by_the_allowlist(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {"t.py": f'PAN = "{SAMPLE_PAN}"\n'},
        allowlist=f"pan {SAMPLE_PAN}\n",
    )
    assert _run(repo).returncode == 0
    no_list = _repo(tmp_path / "b", {"t.py": f'PAN = "{SAMPLE_PAN}"\n'}, allowlist="")
    assert _run(no_list).returncode == 1


@pytest.mark.parametrize(
    "text",
    [
        "see /home/" + "someone/dev/chavanni/data",
        "open /Users/" + "someone/Library/x",
        r"C:\Users" + r"\someone\Documents",
        "endpoint https://ai.myhouse" + ".lan/v1",
        "nas" + ".local is the backup box",
        "router at 192." + "168.1.20",
        "box at 10." + "0.0.7 and more",
        "tailnet host pi.tail1234.ts" + ".net",
    ],
)
def test_home_paths_and_private_hosts_fail(tmp_path: Path, text: str) -> None:
    repo = _repo(tmp_path, {"doc.md": text + "\n"})
    res = _run(repo)
    assert res.returncode == 1, (text, res.stdout)


@pytest.mark.parametrize(
    "text",
    [
        "data in ~/.local/share/chavanni and %h/.local/bin/uv",
        "hostname chavanni.home.example.com",
        "listen on 127.0.0.1:8765 or 0.0.0.0",
        "use ${HOME}/.config/chavanni",
    ],
)
def test_ordinary_text_passes(tmp_path: Path, text: str) -> None:
    repo = _repo(tmp_path, {"doc.md": text + "\n"})
    res = _run(repo)
    assert res.returncode == 0, (text, res.stdout)


def test_inline_allow_marker_and_skip_globs(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        {
            "a.md": f"{PLANTED_PAN}  <!-- privacy-scan: allow -->\n",
            "vendor/b.txt": f"{PLANTED_PAN}\n",
        },
        allowlist="skip vendor/*\n",
    )
    assert _run(repo).returncode == 0


def test_extra_local_patterns_file(tmp_path: Path) -> None:
    """A private domain can be listed in an untracked file so it is never committed itself."""
    repo = _repo(tmp_path, {"doc.md": "llm at ai.example-" + "house.net\n"})
    assert _run(repo).returncode == 0
    extra = tmp_path / "private-patterns.txt"
    extra.write_text(r"example-house\.net" + "\n", encoding="utf-8")
    assert _run(repo, "--extra-patterns", str(extra)).returncode == 1


@pytest.mark.parametrize(
    "text",
    [
        '{"pan": "' + "qwert" + "9876y" + '"}',
        "x," + "QwErT" + "9876y",
        "id" + PLANTED_PAN + "2026",
        "cas password " + PLANTED_PAN + "01011990",
    ],
)
def test_lowercase_glued_and_password_shaped_pans_fail(tmp_path: Path, text: str) -> None:
    repo = _repo(tmp_path, {"data.txt": text + "\n"})
    res = _run(repo)
    assert res.returncode == 1, (text, res.stdout)
    assert PLANTED_PAN.lower() not in res.stdout.lower()


def test_lowercase_sample_pan_is_allowed(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"t.py": f'PAN = "{SAMPLE_PAN.lower()}"\n'}, allowlist=f"pan {SAMPLE_PAN}\n")
    assert _run(repo).returncode == 0


def test_private_patterns_are_read_from_a_worktree(tmp_path: Path) -> None:
    """In a `git worktree`, `.git` is a file; the patterns live in the common git dir."""
    repo = _repo(tmp_path, {"doc.md": "llm at ai.example-" + "house.net\n"})
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "x"],
        check=True,
    )
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "private-patterns").write_text(r"example-house\.net" + "\n", encoding="utf-8")
    wt = tmp_path / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(wt)], check=True)
    assert (wt / ".git").is_file()
    assert _run(repo).returncode == 1
    assert _run(wt).returncode == 1


def test_binary_files_are_skipped(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "blob.bin").write_bytes(b"\0\0" + PLANTED_PAN.encode())
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    assert _run(repo).returncode == 0
