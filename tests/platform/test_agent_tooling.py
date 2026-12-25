"""Tests for parallel-agent workflow scripts and repo tooling."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKTREE_SCRIPT = ROOT / "scripts" / "worktree.sh"
CHECK_SCRIPT = ROOT / "scripts" / "check.sh"
THROWAWAY_SCRIPT = ROOT / "scripts" / "throwaway.sh"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-C",
            str(cwd),
            "-c",
            "user.name=Test User",
            "-c",
            "user.email=test@example.com",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    )


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    shutil.copy2(ROOT / ".gitattributes", repo / ".gitattributes")
    (repo / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Fixed\n- Existing entry.\n",
        encoding="utf-8",
    )
    (repo / "scripts").mkdir()
    shutil.copy2(WORKTREE_SCRIPT, repo / "scripts" / "worktree.sh")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "initial")
    return repo


def test_gitattributes_merges_parallel_changelog_additions_without_conflict(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    _git(repo, "checkout", "-q", "-b", "branch-a")
    (repo / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Fixed\n- Existing entry.\n- Change from branch A.\n",
        encoding="utf-8",
    )
    _git(repo, "commit", "-qam", "change A")

    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "branch-b")
    (repo / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Fixed\n- Existing entry.\n- Change from branch B.\n",
        encoding="utf-8",
    )
    _git(repo, "commit", "-qam", "change B")

    merge = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test User",
            "-c",
            "user.email=test@example.com",
            "merge",
            "--no-edit",
            "branch-a",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert merge.returncode == 0, merge.stdout + merge.stderr
    merged = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "Change from branch A." in merged
    assert "Change from branch B." in merged
    assert "<<<<<<<" not in merged


def test_worktree_clean_is_preview_by_default_and_protects_active_worktrees(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    wt_script = repo / "scripts" / "worktree.sh"

    # 1. Truly merged older branch: branch has a commit that was merged into main, and main moved on.
    _git(repo, "checkout", "-q", "-b", "feat/merged")
    (repo / "merged.txt").write_text("done\n", encoding="utf-8")
    _git(repo, "add", "merged.txt")
    _git(repo, "commit", "-qm", "merged feature")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge feat/merged", "feat/merged")
    wt_merged = tmp_path / "wt-merged"
    _git(repo, "worktree", "add", "-q", str(wt_merged), "feat/merged")

    # 2. Fresh sibling branch created at main before main advances further — must STAY protected
    # even after main gains new commits!
    wt_fresh = tmp_path / "wt-fresh"
    _git(repo, "worktree", "add", "-q", "-b", "feat/fresh", str(wt_fresh), "main")
    (repo / "main_moved.txt").write_text("later main commit\n", encoding="utf-8")
    _git(repo, "add", "main_moved.txt")
    _git(repo, "commit", "-qm", "advance main")

    # 3. Clean unmerged worktree — must be skipped.
    wt_unmerged = tmp_path / "wt-unmerged"
    _git(repo, "worktree", "add", "-q", "-b", "feat/unmerged", str(wt_unmerged), "main")
    (wt_unmerged / "work.txt").write_text("wip\n", encoding="utf-8")
    _git(wt_unmerged, "add", "work.txt")
    _git(wt_unmerged, "commit", "-qm", "wip commit")

    # 4. Dirty merged worktree — must be skipped.
    wt_dirty = tmp_path / "wt-dirty"
    _git(repo, "worktree", "add", "-q", "-b", "feat/dirty", str(wt_dirty), "feat/merged")
    (wt_dirty / "untracked.txt").write_text("dirty\n", encoding="utf-8")

    # 5. Actively bootstrapping merged worktree — must be skipped.
    wt_boot = tmp_path / "wt-boot"
    _git(repo, "worktree", "add", "-q", "-b", "feat/boot", str(wt_boot), "feat/merged")
    (wt_boot / ".chavanni-worktree-bootstrapping").write_text(f"{os.getpid()}\n", encoding="utf-8")

    # 6. Detached unmerged worktree — skipped unless --all-detached.
    wt_detached = tmp_path / "wt-detached"
    unmerged_sha = _git(wt_unmerged, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "worktree", "add", "-q", "--detach", str(wt_detached), unmerged_sha)

    status = subprocess.run(["bash", str(wt_script), "status"], capture_output=True, text=True, check=True)
    assert "feat/merged" in status.stdout
    assert "dirty" in status.stdout
    assert "detached@" in status.stdout

    # Default `clean` is preview-only and deletes nothing.
    preview = subprocess.run(["bash", str(wt_script), "clean"], capture_output=True, text=True, check=True)
    assert f"would remove (merged into main): {wt_merged.resolve()}" in preview.stdout
    assert "skip (no branch commits beyond main" in preview.stdout
    assert f"skip (bootstrapping): {wt_boot.resolve()}" in preview.stdout
    assert wt_merged.exists()

    # `--apply` removes only the genuinely merged clean non-bootstrapping worktree.
    applied = subprocess.run(
        ["bash", str(wt_script), "clean", "--apply"], capture_output=True, text=True, check=True
    )
    assert f"removed (merged into main): {wt_merged.resolve()}" in applied.stdout
    assert not wt_merged.exists()
    assert wt_fresh.exists()
    assert wt_unmerged.exists()
    assert wt_dirty.exists()
    assert wt_boot.exists()
    assert wt_detached.exists()

    # `--apply --all-detached` removes the detached worktree while still keeping fresh/unmerged/dirty/boot.
    applied_det = subprocess.run(
        ["bash", str(wt_script), "clean", "--apply", "--all-detached"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert f"removed (detached): {wt_detached.resolve()}" in applied_det.stdout
    assert not wt_detached.exists()
    assert wt_fresh.exists()

    # Explicit `remove` rejects ambiguous target when a relative path matches one worktree and a
    # branch name matches another.
    wt_branch_dup = tmp_path / "wt-named-other"
    _git(repo, "worktree", "add", "-q", "-b", "dup", str(wt_branch_dup), "main")
    wt_path_dup = tmp_path / "caller-ambig" / "dup"
    wt_path_dup.parent.mkdir()
    _git(repo, "worktree", "add", "-q", "-b", "feat/other", str(wt_path_dup), "main")
    ambig = subprocess.run(
        ["bash", str(wt_script), "remove", "dup"],
        cwd=wt_path_dup.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ambig.returncode != 0
    assert "matches multiple worktrees" in ambig.stderr
    assert wt_branch_dup.exists()
    assert wt_path_dup.exists()

    # Explicit `remove` removes a specific finished worktree by unambiguous branch name.
    removed = subprocess.run(
        ["bash", str(wt_script), "remove", "feat/fresh"], capture_output=True, text=True, check=True
    )
    assert f"removed: {wt_fresh.resolve()}" in removed.stdout
    assert not wt_fresh.exists()
    assert repo.exists()


def test_worktree_create_and_pr_handle_relative_dirs_and_safe_pr_checkout(tmp_path: Path) -> None:
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))

    repo = _init_repo(tmp_path)
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "-u", "origin", "main")

    # Publish a synthetic PR ref on origin.
    _git(repo, "checkout", "-q", "-b", "pr-branch")
    (repo / "pr_change.txt").write_text("from pr\n", encoding="utf-8")
    _git(repo, "add", "pr_change.txt")
    _git(repo, "commit", "-qm", "pr commit")
    pr_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "push", "-q", "origin", "HEAD:refs/pull/42/head")
    _git(repo, "checkout", "-q", "main")

    wt_script = repo / "scripts" / "worktree.sh"
    caller_dir = tmp_path / "caller"
    caller_dir.mkdir()

    # Relative --dir must resolve against caller's CWD, not the repo root.
    created = subprocess.run(
        ["bash", str(wt_script), "create", "feat/rel-test", "--dir", "./rel-wt"],
        cwd=caller_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    expected_wt = (caller_dir / "rel-wt").resolve()
    assert Path(created.stdout.strip()) == expected_wt
    assert expected_wt.is_dir()

    # `pr` checks out the exact PR commit without running bootstrap by default and cleans its temp ref.
    pr_res = subprocess.run(
        ["bash", str(wt_script), "pr", "42", "--dir", "./pr-42"],
        cwd=caller_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    expected_pr = (caller_dir / "pr-42").resolve()
    assert Path(pr_res.stdout.strip()) == expected_pr
    assert _git(expected_pr, "rev-parse", "HEAD").stdout.strip() == pr_sha
    assert "dependencies not installed" in pr_res.stderr
    refs = _git(repo, "for-each-ref", "refs/chavanni-pr-review").stdout.strip()
    assert refs == ""


def test_throwaway_script_isolates_env_disables_scheduler_and_cleans_up(tmp_path: Path) -> None:
    marker_cmd = [
        sys.executable,
        "-c",
        (
            "import json, os, sqlite3, urllib.request; "
            "assert os.environ.get('CHAVANNI_ORIGIN') is None; "
            "assert os.environ.get('CHAVANNI_HOSTNAME') is None; "
            "assert os.environ['HOME'].startswith(os.path.dirname(os.environ['CHAVANNI_DATA_DIR'])); "
            "req = urllib.request.Request(os.environ['CHAVANNI_URL'] + '/api/auth/status', "
            "headers={'Cookie': 'chavanni_session=' + os.environ['CHAVANNI_SESSION_ID']}); "
            "body = json.loads(urllib.request.urlopen(req, timeout=5).read()); "
            "assert body['authenticated'] is True, body; "
            "conn = sqlite3.connect(os.path.join(os.environ['CHAVANNI_DATA_DIR'], 'chavanni.db')); "
            "from chavanni.core.scheduler import SCHEDULED_JOBS, scheduler_setting_keys; "
            "keys = [scheduler_setting_keys(spec)[0] for spec in SCHEDULED_JOBS]; "
            "rows = dict(conn.execute('SELECT key, value FROM app_settings').fetchall()); "
            "assert keys and all(rows.get(k) == 'false' for k in keys), rows; "
            "print(os.environ['CHAVANNI_DATA_DIR']); "
            "print(os.environ['CHAVANNI_PORT'])"
        ),
    ]
    polluted_env = {
        **os.environ,
        "CHAVANNI_ORIGIN": "https://polluted.example.com",
        "CHAVANNI_HOSTNAME": "polluted.example.com",
        "CHAVANNI_DATA_DIR": str(tmp_path / "do-not-touch"),
    }
    res = subprocess.run(
        ["bash", str(THROWAWAY_SCRIPT), "--", *marker_cmd],
        cwd=ROOT,
        env=polluted_env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    data_dir_str, port_str = res.stdout.strip().splitlines()[-2:]
    assert int(port_str) > 0
    assert not (tmp_path / "do-not-touch").exists()
    assert not Path(data_dir_str).exists(), "throwaway temp data dir must be removed on exit"


def test_check_script_propagates_build_failure_inside_parallel_lane(tmp_path: Path) -> None:
    """Regression: a failing frontend build must fail `check.sh static` even if old static/ exists."""
    fake_repo = tmp_path / "repo"
    (fake_repo / "scripts").mkdir(parents=True)
    (fake_repo / "frontend" / "node_modules" / ".bin").mkdir(parents=True)
    (fake_repo / "src" / "chavanni" / "web" / "static").mkdir(parents=True)
    shutil.copy2(CHECK_SCRIPT, fake_repo / "scripts" / "check.sh")

    # Stub check_frontend_size.mjs so it exits 0 if wrongly reached after a failed build.
    (fake_repo / "scripts" / "check_frontend_size.mjs").write_text("process.exit(0);\n", encoding="utf-8")
    (fake_repo / "frontend" / "src" / "api").mkdir(parents=True)
    (fake_repo / "frontend" / "src" / "api" / "schema.d.ts").write_text("export {};\n", encoding="utf-8")

    # Fake binaries in PATH: uv/node/openapi-typescript succeed, pnpm fails ONLY on `build`.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()

    def _exe(path: Path, body: str) -> None:
        path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        path.chmod(0o755)

    _exe(fake_bin / "uv", "exit 0\n")
    _exe(fake_bin / "node", "exit 0\n")
    _exe(
        fake_repo / "frontend" / "node_modules" / ".bin" / "openapi-typescript",
        'out=""; while [ "$#" -gt 0 ]; do if [ "$1" = "-o" ]; then out="$2"; shift 2; else shift; fi; done\n'
        'printf "export {};\\n" >"$out"\n',
    )
    _exe(
        fake_bin / "pnpm",
        'for a in "$@"; do if [ "$a" = "build" ]; then echo "simulated build failure" >&2; exit 1; fi; done\n'
        "exit 0\n",
    )

    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"}
    res = subprocess.run(
        ["bash", str(fake_repo / "scripts" / "check.sh"), "static"],
        cwd=fake_repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode != 0, res.stdout + res.stderr
    assert "FAIL build+size" in res.stderr
    assert "simulated build failure" in res.stderr


def test_check_script_rejects_unknown_part_and_reports_missing_frontend_deps(tmp_path: Path) -> None:
    bad = subprocess.run(
        ["bash", str(CHECK_SCRIPT), "bogus"], capture_output=True, text=True, check=False
    )
    assert bad.returncode == 2

    # In a checkout missing frontend/node_modules, static gives an actionable bootstrap hint.
    empty_repo = tmp_path / "empty"
    (empty_repo / "scripts").mkdir(parents=True)
    shutil.copy2(CHECK_SCRIPT, empty_repo / "scripts" / "check.sh")
    missing = subprocess.run(
        ["bash", str(empty_repo / "scripts" / "check.sh"), "static"],
        cwd=empty_repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode == 1
    assert "worktree.sh bootstrap" in missing.stderr
