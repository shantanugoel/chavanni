"""Regenerate or check byte-exact rupee-only reference outputs (issue #326).

Usage:
    uv run python scripts/update_reference_output.py           # regenerate in place
    uv run python scripts/update_reference_output.py --check   # exit 1 if any file differs
    uv run python scripts/update_reference_output.py --out DIR # write to another directory
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.support.reference_output import (  # noqa: E402
    REFERENCE_OUTPUT_DIR,
    compare_reference_outputs,
    write_reference_outputs,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify saved reference files match current code byte-for-byte.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=REFERENCE_OUTPUT_DIR,
        help="Directory to write or check reference files.",
    )
    args = parser.parse_args(argv)

    if args.check:
        diffs = compare_reference_outputs(args.out)
        if diffs:
            print("Reference output mismatch:", file=sys.stderr)
            for item in diffs:
                print(f"  {item}", file=sys.stderr)
            print(
                "\nIf this change is intentional, run:\n"
                "  uv run python scripts/update_reference_output.py\n"
                "and explain why the reference output changed in your PR.",
                file=sys.stderr,
            )
            return 1
        print(f"Reference output matches byte-for-byte ({args.out}).")
        return 0

    written = write_reference_outputs(args.out)
    total_bytes = sum(len(b) for b in written.values())
    print(f"Wrote {len(written)} reference files ({total_bytes:,} bytes) to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
