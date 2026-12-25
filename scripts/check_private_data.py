#!/usr/bin/env python3
"""Fail if tracked files contain personal data: PANs, home-folder paths or private hostnames.

Run by ./scripts/check.sh (and so by CI). Only files tracked by git are scanned (`git ls-files`).
Binary files, meaning any file with a NUL byte in its first 8 KB (PDF, XLSX, images, UTF-16
text), are skipped, so do not rely on this scan for committed statements or spreadsheets.
Findings are printed masked, so the CI log never repeats them.

What counts as a finding:
- PAN-shaped text (`[A-Z]{5}[0-9]{4}[A-Z]` in any case, also glued to other letters or digits,
  such as a PAN+date-of-birth CAS password) other than the made-up sample PANs in the allow-list;
- a home-folder path: `/home/<user>/`, `/Users/<user>/` or `C:\\Users\\<user>\\`;
- a private hostname or address: names under `.lan`, `.local`, `.internal`, `.intranet`,
  `.localdomain`, `.home.arpa` or `.ts.net`, and RFC 1918 / Tailscale IPv4 addresses.

Allow-list (`scripts/privacy-allowlist.txt`, one entry per line, `#` starts a comment):
    pan ABCDE1234F        a made-up sample PAN that may appear anywhere
    skip path/glob/*      files never scanned (fnmatch glob on the repo-relative path)
    host name.example     a hostname or address that is fine to publish
A line containing `privacy-scan: allow` is not reported either.

Private domains that are not recognisable by their ending (a personal domain, say) can be listed as
regular expressions in an untracked file, so they are never committed themselves: pass
`--extra-patterns FILE`, or put them in `info/private-patterns` inside the git directory
(`.git/info/private-patterns`; in a `git worktree` the main checkout's, read automatically).
"""

from __future__ import annotations

import argparse
import fnmatch
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

PAN = re.compile(r"[A-Za-z]{5}[0-9]{4}[A-Za-z]")
HOME_PATH = re.compile(
    r"(?<![A-Za-z0-9_.$}-])(?:/home/|/Users/|[A-Za-z]:\\Users\\)"
    r"(?!\$|\{|%|<|USER|user\b|username\b)[A-Za-z0-9._-]+[/\\]"
)
PRIVATE_HOST = re.compile(
    r"(?<![A-Za-z0-9.-])(?:[A-Za-z0-9-]+\.)+"
    r"(?:lan|local|internal|intranet|localdomain|home\.arpa|ts\.net)(?![A-Za-z0-9-])",
    re.IGNORECASE,
)
PRIVATE_IP = re.compile(
    r"(?<![0-9.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))"
    r"\.\d{1,3}\.\d{1,3}(?![0-9.]*\d)"
)
ALLOW_MARKER = "privacy-scan: allow"
DEFAULT_ALLOWLIST = Path("scripts") / "privacy-allowlist.txt"


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str
    masked: str


@dataclass
class Allowlist:
    pans: set[str]
    skips: list[str]
    hosts: set[str]


def _mask(text: str) -> str:
    if len(text) <= 4:
        return "*" * len(text)
    return "*" * (len(text) - 4) + text[-4:]


def load_allowlist(path: Path) -> Allowlist:
    allow = Allowlist(pans=set(), skips=[], hosts=set())
    if not path.is_file():
        return allow
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        kind, _, value = line.partition(" ")
        value = value.strip()
        if kind == "pan" and value:
            allow.pans.add(value.upper())
        elif kind == "skip" and value:
            allow.skips.append(value)
        elif kind == "host" and value:
            allow.hosts.add(value.lower())
        else:
            raise SystemExit(f"{path}: cannot read allow-list line: {raw!r}")
    return allow


def load_extra_patterns(paths: list[Path]) -> list[re.Pattern[str]]:
    out: list[re.Pattern[str]] = []
    for path in paths:
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#"):
                out.append(re.compile(line, re.IGNORECASE))
    return out


def tracked_files(root: Path, *, include_untracked: bool = False) -> list[str]:
    cmd = ["git", "-C", str(root), "ls-files", "-z"]
    if include_untracked:
        cmd.extend(["--cached", "--others", "--exclude-standard"])
    res = subprocess.run(cmd, capture_output=True, check=True)
    return [p for p in res.stdout.decode("utf-8").split("\0") if p]


def _git_info_patterns(root: Path) -> Path:
    """`info/private-patterns` in the git directory; `.git` is a file in a worktree."""
    res = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
    )
    common = Path(res.stdout.strip()) if res.returncode == 0 and res.stdout.strip() else root / ".git"
    return common / "info" / "private-patterns"


def scan_text(
    rel: str, text: str, allow: Allowlist, extra: list[re.Pattern[str]]
) -> list[Finding]:
    found: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for m in PAN.finditer(line):
            if m.group(0).upper() not in allow.pans:
                found.append(Finding(rel, lineno, "PAN", _mask(m.group(0))))
        for m in HOME_PATH.finditer(line):
            found.append(Finding(rel, lineno, "home-folder path", _mask(m.group(0))))
        for rx, kind in ((PRIVATE_HOST, "private hostname"), (PRIVATE_IP, "private address")):
            for m in rx.finditer(line):
                if m.group(0).lower() not in allow.hosts:
                    found.append(Finding(rel, lineno, kind, _mask(m.group(0))))
        for rx in extra:
            for m in rx.finditer(line):
                found.append(Finding(rel, lineno, "private pattern", _mask(m.group(0))))
    return found


def scan(
    root: Path,
    allow: Allowlist,
    extra: list[re.Pattern[str]],
    *,
    include_untracked: bool = False,
) -> list[Finding]:
    findings: list[Finding] = []
    for rel in tracked_files(root, include_untracked=include_untracked):
        if any(fnmatch.fnmatch(rel, g) for g in allow.skips):
            continue
        path = root / rel
        if path.is_symlink() or not path.is_file():
            continue  # symlink or deleted in the working tree while still in the index
        with path.open("rb") as fh:
            head = fh.read(8192)
            if b"\0" in head:
                continue  # binary
            data = head + fh.read()
        findings.extend(scan_text(rel, data.decode("utf-8", errors="replace"), allow, extra))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--allowlist", type=Path, default=None)
    parser.add_argument("--extra-patterns", type=Path, action="append", default=[])
    parser.add_argument(
        "--include-untracked",
        action="store_true",
        help="Also scan untracked non-gitignored files (useful before staging new files).",
    )
    args = parser.parse_args(argv)

    root = args.root.resolve()
    allow = load_allowlist(args.allowlist or root / DEFAULT_ALLOWLIST)
    extra = load_extra_patterns([*args.extra_patterns, _git_info_patterns(root)])
    findings = scan(root, allow, extra, include_untracked=args.include_untracked)
    scope = "tracked and untracked files" if args.include_untracked else "tracked files"
    if not findings:
        print(f"Privacy scan: no PANs, home-folder paths or private hostnames in {scope}.")
        return 0
    print(f"Privacy scan found personal-looking data in {scope} (values masked):")
    for f in findings:
        print(f"  {f.path}:{f.line}: {f.kind} {f.masked}")
    if any(f.kind == "PAN" for f in findings) and allow.pans:
        examples = ", ".join(sorted(allow.pans)[:4])
        print(f"Use an allow-listed sample PAN in tests/fixtures (for example: {examples}).")
    print(
        "Replace it with a placeholder. Made-up sample PANs and public hosts go in "
        f"{DEFAULT_ALLOWLIST}; a single line can end with '{ALLOW_MARKER}'."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
