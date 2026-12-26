"""Fail when Python code in `src/` is never used. Code that only tests use counts as unused.

Run: `uv run python scripts/check_dead_code.py`. If something outside our code calls it, such as a
library or a name in a string, end its line with `# noqa: V103 -- why` (the output names the code).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from vulture import Vulture
from vulture.core import ERROR_CODES

ROOT = Path(__file__).resolve().parent.parent
# FastAPI, the MCP server and Pydantic call these.
REGISTERED = ["@*router.*", "@app.*", "@*_tool", "@*validator", "@*serializer"]
KINDS = {"class", "function", "import", "method", "property", "unreachable_code"}
# Without a code, noqa hides unused code too, so it may not be used at all.
_NOQA = re.compile(r"#\s*noqa(?!:)|#\s*noqa:(?=[^-]*\bV\d)", re.IGNORECASE)
_NOQA_WITH_REASON = re.compile(r"#\s*noqa:[^-]*\bV\d+[^-]* -- \S", re.IGNORECASE)


def unused_code(source: Path) -> list[str]:
    checker = Vulture(ignore_decorators=REGISTERED)
    checker.scavenge([source])
    if checker.exit_code:
        raise SystemExit("Could not read every Python file.")
    found = []
    for item in checker.get_unused_code(min_confidence=60):
        # Other variables are mostly fields, which `asdict` and Pydantic read without naming them.
        if item.typ in KINDS or (item.typ == "variable" and item.name.isupper()):
            code = ERROR_CODES[item.typ]
            found.append(f"{item.filename}:{item.first_lineno}: {item.message} [{code}]")
    return found


def exceptions_without_reason(source: Path) -> list[str]:
    return [
        f"{path}:{number}: name the code and the reason: `# noqa: V103 -- why`"
        for path in sorted(source.rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _NOQA.search(line) and not _NOQA_WITH_REASON.search(line)
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    root = parser.parse_args().root
    source = root / "src"
    problems = unused_code(source) + exceptions_without_reason(source)
    for problem in problems:
        print(problem.replace(f"{root}/", ""))
    if problems:
        print(f"\n{len(problems)} to fix. Delete what nothing uses; scripts/check_dead_code.py says how to keep the rest.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
