"""Fail when `src/` swallows a database error, or any error at all, without a trace or a reason.

Code that carries on as if there were no data shows a person a wrong figure. A handler that catches
`sqlite3.Error` or `Exception` must raise, log or use the error, or say in a comment why losing it is safe.
"""

from __future__ import annotations

import argparse
import ast
import io
import sqlite3
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BROAD = {"Exception", "BaseException"}
SQLITE = {
    name
    for name, kind in vars(sqlite3).items()
    if isinstance(kind, type) and issubclass(kind, sqlite3.Error)
}
LOGGERS = {"log", "logger", "logging", "_emit"}


def _broad_names(tree: ast.Module) -> set[str]:
    """What this file calls the errors that need a trace, including ones it imports by name."""
    names = BROAD | {f"sqlite3.{name}" for name in SQLITE}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "sqlite3":
            names |= {alias.asname or alias.name for alias in node.names if alias.name in SQLITE}
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sqlite3" and alias.asname:
                    names |= {f"{alias.asname}.{name}" for name in SQLITE}
    return names


def _catches_too_much(handler: ast.ExceptHandler, broad: set[str]) -> bool:
    if handler.type is None:
        return True
    caught = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(ast.unparse(kind) in broad for kind in caught)


def _leaves_a_trace(handler: ast.ExceptHandler) -> bool:
    for node in (inner for statement in handler.body for inner in ast.walk(statement)):
        if isinstance(node, ast.Raise):
            return True
        if isinstance(node, ast.Name) and node.id in LOGGERS | {handler.name}:
            return True
    return False


def _reasons(source: str) -> set[int]:
    """Lines with a comment that says something: `# noqa: BLE001` alone gives no reason."""
    lines = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            text = token.string.lstrip("# ")
            if text.startswith("noqa"):
                _, _, text = text.partition(" - ")
            if text.strip():
                lines.add(token.start[0])
    return lines


def hidden_errors(path: Path) -> list[int]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    broad, reasons = _broad_names(tree), _reasons(source)
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler)
        and _catches_too_much(node, broad)
        and not _leaves_a_trace(node)
        and reasons.isdisjoint(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    root = parser.parse_args().root
    found = [
        f"{path.relative_to(root)}:{line}: error caught and lost"
        for path in sorted((root / "src").rglob("*.py"))
        for line in hidden_errors(path)
    ]
    for problem in found:
        print(problem)
    if found:
        print(
            f"\n{len(found)} to fix. Catch a narrower error, raise or log it, "
            "or say in a comment there why losing it is safe."
        )
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
