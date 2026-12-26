"""Fail when a function of 5 or more lines is copied, even with its variables renamed.

`src/` may hold no copies. A test may work a figure out again by itself, so the two are not compared.
The copies `tests/` had when this check began are listed in
scripts/copied-test-functions.txt and may only shrink: `--shrink` drops the ones now gone.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KNOWN = Path("scripts/copied-test-functions.txt")
MIN_LINES = 5

FunctionDef = ast.FunctionDef | ast.AsyncFunctionDef


class _RenameLocals(ast.NodeTransformer):
    """Give arguments and local variables neutral names, so a renamed copy reads the same."""

    def __init__(self, local_names: set[str]) -> None:
        self._local_names = local_names
        self._neutral: dict[str, str] = {}

    def _rename(self, name: str) -> str:
        return self._neutral.setdefault(name, f"v{len(self._neutral)}")

    def visit_Name(self, node: ast.Name) -> ast.Name:
        if node.id in self._local_names:
            node.id = self._rename(node.id)
        return node

    def visit_arg(self, node: ast.arg) -> ast.arg:
        node.arg = self._rename(node.arg)
        node.annotation = None
        return node


def _body(function: FunctionDef) -> list[ast.stmt]:
    return function.body[1:] if ast.get_docstring(function) is not None else function.body


def _outline(function: FunctionDef) -> tuple[str, ...] | None:
    """The kinds of statement in order, or None when the function is too short to matter.

    Copies always share an outline, so only functions that do need the slow fingerprint.
    """
    body = _body(function)
    if not body or (body[-1].end_lineno or 0) - body[0].lineno + 1 < MIN_LINES:
        return None
    return tuple(type(n).__name__ for top in body for n in ast.walk(top) if isinstance(n, ast.stmt))


def _fingerprint(function: FunctionDef) -> str:
    """A hash of what the function does."""
    body = _body(function)
    same = ast.FunctionDef(name="_", args=function.args, body=body, decorator_list=[], type_params=[])
    copy = ast.parse(ast.unparse(ast.fix_missing_locations(same)))
    local_names = {n.arg for n in ast.walk(copy) if isinstance(n, ast.arg)} | {
        n.id for n in ast.walk(copy) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    }
    text = ast.unparse(_RenameLocals(local_names).visit(copy))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def copied_functions(root: Path, folder: str) -> dict[str, list[str]]:
    """Where each copied function is, by fingerprint."""
    alike: dict[tuple[str, ...], list[tuple[str, FunctionDef]]] = defaultdict(list)
    for path in sorted((root / folder).rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, FunctionDef) and (outline := _outline(node)):
                alike[outline].append((f"{path.relative_to(root)}:{node.lineno} {node.name}", node))
    places: dict[str, list[str]] = defaultdict(list)
    for functions in alike.values():
        if len(functions) > 1:
            for place, node in functions:
                places[_fingerprint(node)].append(place)
    return {key: found for key, found in places.items() if len(found) > 1}


def _read_known(root: Path) -> dict[str, tuple[int, str]]:
    known = {}
    for line in (root / KNOWN).read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            key, count, name = line.split()
            known[key] = (int(count), name)
    return known


def _shrink(root: Path, known: dict[str, tuple[int, str]], copies: dict[str, list[str]]) -> None:
    kept = [
        f"{key} {min(count, len(copies[key]))} {name}"
        for key, (count, name) in known.items()
        if key in copies
    ]
    header = "# Copies in tests/ from before scripts/check_copied_functions.py. Never add to this list.\n"
    (root / KNOWN).write_text(header + "".join(f"{line}\n" for line in kept), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--shrink", action="store_true", help="drop copies that are gone from the list")
    args = parser.parse_args()

    known = _read_known(args.root)
    in_tests = copied_functions(args.root, "tests")
    if args.shrink:
        _shrink(args.root, known, in_tests)
        return 0
    new = list(copied_functions(args.root, "src").items()) + [
        (key, places) for key, places in in_tests.items() if len(places) > known.get(key, (1, ""))[0]
    ]
    for key, places in new:
        print(f"Copied function [{key}]:\n  " + "\n  ".join(places))
    if new:
        print(f"\n{len(new)} to fix. Keep one copy and import it; shared test helpers go in tests/support/.")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
