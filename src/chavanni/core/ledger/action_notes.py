"""Plain notes about share merger/demerger statement credits and fractions (issue #26)."""

from __future__ import annotations

from decimal import Decimal

from chavanni.core.ledger.models import ONE, ZERO, Ledger, ReplayResult


def _plain(value: Decimal) -> str:
    if value == ZERO:
        return "0"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def share_action_statement_notes(ledger: Ledger, replay: ReplayResult) -> list[str]:
    """Say when a statement's whole-share credit is less than the action's exact units."""
    totals = getattr(replay, "statement_share_credit_totals_by_action", {}) or {}
    out: list[str] = []
    for eff in getattr(replay, "share_action_effects", ()) or ():
        credited = totals.get((eff.action_id, eff.account_id), ZERO)
        if credited <= ZERO:
            continue
        acc = ledger.accounts.get(eff.account_id)
        label = f"{acc.institution} · {acc.external_id}" if acc is not None else "the account"
        action_word = "merger" if eff.action_kind == "MERGER" else "demerger"
        if credited < eff.units_after:
            diff = eff.units_after - credited
            if diff < ONE:
                out.append(
                    f"{label}: the statement credited {_plain(credited)} whole shares, while "
                    f"the {action_word} gives {_plain(eff.units_after)}. The fractional "
                    f"{_plain(diff)} share and any cash paid for it are not counted, and no cash "
                    "amount is guessed."
                )
            else:
                out.append(
                    f"{label}: the statement credited {_plain(credited)} shares, while the "
                    f"{action_word} gives {_plain(eff.units_after)}. The action's units are kept "
                    "once; any whole shares the statement shows beyond them stay as an unlinked "
                    "statement credit."
                )
        elif credited > eff.units_after:
            out.append(
                f"{label}: the statement credited {_plain(credited)} shares, more than the "
                f"{action_word}'s {_plain(eff.units_after)}. The larger number is kept once, "
                "never their sum."
            )
    return list(dict.fromkeys(out))
