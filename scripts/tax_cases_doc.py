#!/usr/bin/env python3
"""Write docs/tax-examples.md from the agreed JSON files in tests/fixtures/tax_cases/.

Usage: python scripts/tax_cases_doc.py [--output PATH] [--check]

`--check` prints a diff and exits 1 when the document is out of date.  The generated page is the
readable form of the same files the tests run; it has no second format of its own.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURES = ROOT / "tests" / "fixtures" / "tax_cases"
DEFAULT_RULES = ROOT / "docs" / "tax-rules.md"
DEFAULT_OUTPUT = ROOT / "docs" / "tax-examples.md"

# One agreed fixture names the gold-fund rule by a heading that lives in the fund-classes section.
RULE_ALIASES = {
    "gold-funds": ("equity-oriented-fund", "gold funds (Fund classes)"),
}


def _rule_headings(rules_doc: Path) -> dict[str, str]:
    text = rules_doc.read_text(encoding="utf-8")
    anchors = list(re.finditer(r'<a id="([^"]+)"></a>\s*#+\s*([^\n]+)', text))
    return {m.group(1): m.group(2).strip() for m in anchors}


def _rule_links(rules: list[str], headings: dict[str, str]) -> str:
    links: list[str] = []
    for anchor in rules:
        target, label = anchor, headings.get(anchor, anchor.replace("-", " "))
        if anchor in RULE_ALIASES:
            target, label = RULE_ALIASES[anchor]
        links.append(f"[{label}](tax-rules.md#{target})")
    return ", ".join(links) if links else "—"


def _cell(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        if not value:
            return "—"
        return "; ".join(f"{k}={_cell(v)}" for k, v in sorted(value.items()))
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(headers: list[str], rows: list[list[object]]) -> list[str]:
    if not rows:
        return ["_None._"]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_cell(v) for v in row) + " |")
    return lines


def _facts_text(value: object) -> str:
    if not isinstance(value, dict) or not value:
        return "—"
    return "; ".join(f"`{k}`={json.dumps(v, ensure_ascii=False)}" for k, v in sorted(value.items()))


def _row_headers(rows: list[dict]) -> list[str]:
    base = [
        "sale",
        "units",
        "acquired",
        "bought_by",
        "term",
        "section",
        "sale_amount",
        "cost",
        "gain",
        "rate_percent",
        "evidence",
    ]
    headers = list(base)
    for row in rows:
        for key in ("held_from", "loss_ignored", "cost_adjustment"):
            if key in row and key not in headers:
                headers.append(key)
    return headers


def _totals_lines(totals: dict) -> list[str]:
    if not totals:
        return ["_No totals are asserted for this example._"]
    flat = []
    nested = []
    for key, value in totals.items():
        if key == "by_pan":
            nested.append(("By PAN", value))
        elif key == "by_financial_year":
            nested.append(("By financial year", value))
        else:
            flat.append((key, value))
    lines: list[str] = []
    if flat:
        lines.extend(_table(["Total", "Value"], [[k, v] for k, v in flat]))
    for title, entries in nested:
        lines.append("")
        lines.append(f"**{title}:**")
        lines.append("")
        if not entries:
            lines.append("_None._")
            continue
        columns: list[str] = []
        for entry in entries.values():
            for key in entry:
                if key not in columns:
                    columns.append(key)
        rows = []
        for name, entry in entries.items():
            rows.append([name, *[entry.get(col) for col in columns]])
        lines.extend(_table(["PAN / FY", *columns], rows))
    return lines


def render_case(case: dict, headings: dict[str, str]) -> list[str]:
    lines: list[str] = []
    lines.append(f"## {case['title']}")
    lines.append("")
    lines.append(f"`{case['id']}` · **Financial year:** {case['financial_year']} · **Rules:** {_rule_links(case.get('rules', []), headings)}")
    lines.append("")
    inputs = case.get("inputs", {})
    lines.append("### Inputs")
    lines.append("")
    people = inputs.get("people", [])
    lines.append("**People:** " + (", ".join(f"{p.get('name', '')} (`{p['pan']}`)" for p in people) or "—"))
    lines.append("")
    accounts = inputs.get("accounts", [])
    if accounts:
        lines.append("**Accounts:**")
        lines.append("")
        lines.extend(
            _table(
                ["id", "PAN", "kind", "institution", "number", "facts"],
                [
                    [
                        a.get("id"),
                        a.get("pan"),
                        a.get("kind"),
                        a.get("institution"),
                        a.get("number"),
                        _facts_text(a.get("facts")),
                    ]
                    for a in accounts
                ],
            )
        )
        lines.append("")
    instruments = inputs.get("instruments", [])
    if instruments:
        lines.append("**Instruments:**")
        lines.append("")
        lines.extend(
            _table(
                ["id", "kind", "name", "ISIN", "facts"],
                [
                    [
                        i.get("id"),
                        i.get("kind"),
                        i.get("name"),
                        i.get("isin"),
                        _facts_text(i.get("facts")),
                    ]
                    for i in instruments
                ],
            )
        )
        lines.append("")
    transactions = inputs.get("transactions", [])
    if transactions:
        lines.append("**Transactions:**")
        lines.append("")
        lines.extend(
            _table(
                ["id", "date", "account", "instrument", "type", "units", "amount", "charges", "STT", "facts"],
                [
                    [
                        t.get("id"),
                        t.get("date"),
                        t.get("account"),
                        t.get("instrument"),
                        t.get("type"),
                        t.get("units"),
                        t.get("amount"),
                        t.get("charges"),
                        t.get("stt"),
                        _facts_text(t.get("facts")),
                    ]
                    for t in transactions
                ],
            )
        )
        lines.append("")
    actions = inputs.get("corporate_actions", [])
    if actions:
        lines.append("**Corporate actions:**")
        lines.append("")
        lines.extend(
            _table(
                [
                    "id",
                    "instrument",
                    "kind",
                    "ex date",
                    "record date",
                    "allotment date",
                    "ratio",
                    "resulting instrument",
                    "cost share %",
                ],
                [
                    [
                        c.get("id"),
                        c.get("instrument"),
                        c.get("kind"),
                        c.get("ex_date"),
                        c.get("record_date"),
                        c.get("allotment_date"),
                        c.get("ratio"),
                        c.get("resulting_instrument"),
                        c.get("cost_share_percent"),
                    ]
                    for c in actions
                ],
            )
        )
        lines.append("")

    expected = case.get("expected", {})
    lines.append("### Expected")
    lines.append("")
    rows = expected.get("rows", [])
    if rows:
        headers = _row_headers(rows)
        lines.extend(_table(headers, [[row.get(h) for h in headers] for row in rows]))
    else:
        lines.append("_No gain rows (income only)._")
    lines.append("")
    lines.append("**Totals:**")
    lines.append("")
    lines.extend(_totals_lines(expected.get("totals", {})))
    lines.append("")

    for label, key in (("Agent A", "working"), ("Agent B", "working_b")):
        steps = case.get(key) or []
        lines.append(f"### Working ({label})")
        lines.append("")
        if steps:
            lines.extend(f"{i}. {step}" for i, step in enumerate(steps, 1))
        else:
            lines.append("_Not provided._")
        lines.append("")
    return lines


def render_document(fixtures_dir: Path = DEFAULT_FIXTURES, rules_doc: Path = DEFAULT_RULES) -> str:
    headings = _rule_headings(rules_doc)
    cases = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(fixtures_dir.glob("*.json"))]
    cases.sort(key=lambda c: c["id"])
    lines: list[str] = [
        "# Indian tax worked examples",
        "",
        "These examples were worked out from [the tax rules](tax-rules.md) twice, by two AI agents "
        "working independently of the app, and then agreed. **No tax professional has reviewed "
        "them.** All people, PANs, accounts and instruments are made up.",
        "",
        "The same JSON files under `tests/fixtures/tax_cases/` are loaded into an empty database "
        "and checked by `tests/test_tax_cases.py`; the independent calculator in "
        "`tests/tax_calculator.py` is checked against them too. This page is generated from those "
        "files by `uv run python scripts/tax_cases_doc.py`; edit the JSON files, not this page.",
        "",
        "## Contents",
        "",
    ]
    for case in cases:
        lines.append(f"- [{case['title']}](#{case['id']}) — `{case['id']}`")
    lines.append("")
    for case in cases:
        lines.append(f'<a id="{case["id"]}"></a>')
        lines.append("")
        lines.extend(render_case(case, headings))
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES)
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 when the output file differs from the generated document",
    )
    args = parser.parse_args(argv)
    rendered = render_document(args.fixtures, args.rules)
    if args.check:
        current = args.output.read_text(encoding="utf-8") if args.output.exists() else ""
        if current == rendered:
            return 0
        sys.stdout.writelines(
            difflib.unified_diff(
                current.splitlines(keepends=True),
                rendered.splitlines(keepends=True),
                fromfile=str(args.output),
                tofile="generated",
            )
        )
        print("\ndocs/tax-examples.md is out of date: run python scripts/tax_cases_doc.py")
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    print(f"Wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
