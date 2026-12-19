"""Account and PAN matching shared by the importers, independent of statement format."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date

from chavanni.core.account_labels import account_label
from chavanni.core.ingest.models import (
    IngestionError,
    ParsedAccount,
    ParsedStatement,
    UnconfirmedAccount,
)
from chavanni.core.ledger.quality import folio_parts, normalize_demat_id
from chavanni.core.secrets import mask_pan

PAN_RE = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$")


def account_key(kind: str, institution: str, external_id: str) -> str:
    """The statement-local key of an account: its kind, institution and external number."""
    return f"{kind}:{institution}:{external_id}"


def normalize_folio(folio: str) -> str:
    """Collapse excess whitespace and spaces around '/' in folio numbers."""
    collapsed = " ".join(str(folio or "").split())
    return re.sub(r"\s*/\s*", "/", collapsed).strip()


def clean_pan(val: object, warnings: list[str] | None = None) -> str | None:
    """A valid PAN from a statement, warning about masked or non-standard values."""
    s = str(val or "").strip().upper()
    if not s:
        return None
    if PAN_RE.match(s):
        return s
    if warnings is not None:
        warnings.append(f"Ignored masked or non-standard PAN '{s}' in CAS; confirm PAN manually.")
    return None


def normalize_demat_account(value: str) -> str:
    """Normalize a depository account number, keeping the stripped value when it is empty."""
    return normalize_demat_id(value) or str(value or "").strip()


def normalize_reported_account(kind: str, external_id: str) -> str:
    """Normalize a parsed account number the way account matching compares it."""
    if kind == "demat" and sum(ch.isdigit() for ch in external_id) >= 8:
        return normalize_demat_id(external_id)
    return external_id


def broker_external_id(client_id: str | None, *, prefix: str, fallback: str) -> str:
    """The external account id of a broker statement with or without a client id."""
    return f"{prefix}-{client_id}" if client_id else fallback


def manual_account_identity(
    *,
    pan: str | None,
    account: str,
    inst_kind: str,
    institution: str,
    nps_tier: str | None = None,
) -> tuple[str, str, str]:
    """(kind, institution, external_id) for one row of a universal CSV."""
    if inst_kind == "nps":
        from chavanni.core.nps import normalize_nps_tier, normalize_pran, nps_account_institution

        tier = normalize_nps_tier(nps_tier or "")
        pran = normalize_pran(account)
        inst = institution.strip() or nps_account_institution(tier)
        return "nps", inst, pran
    if nps_tier:
        raise IngestionError("NPS tier applies only to kind 'nps'.")
    ext_acc = account or ("MANUAL" if not pan else f"MANUAL-{pan[-4:]}")
    inst = institution or ("Manual" if inst_kind in ("epf", "ppf", "custom") else "Broker")
    acc_kind = "fixed_income" if inst_kind in ("epf", "ppf", "custom") else "demat"
    ext_acc = normalize_reported_account(acc_kind, ext_acc)
    return acc_kind, inst, ext_acc


def merge_folio_account(
    prev: ParsedAccount,
    *,
    detected_pan: str | None,
    holding_pattern: str,
    holder_names: tuple[str, ...],
    coverage_start: date | None,
    coverage_end: date | None,
) -> ParsedAccount:
    """Merge a second line of the same folio in one CAS statement."""
    merged_holders = tuple(dict.fromkeys([*prev.holder_names, *holder_names]))
    return ParsedAccount(
        account_key=prev.account_key,
        kind=prev.kind,
        institution=prev.institution,
        external_id=prev.external_id,
        detected_pan=prev.detected_pan or detected_pan,
        holding_pattern=(
            "joint" if ("joint" in (prev.holding_pattern, holding_pattern)) else "single"
        ),
        holder_names=merged_holders,
        coverage_start=prev.coverage_start or coverage_start,
        coverage_end=prev.coverage_end or coverage_end,
        listing_complete=prev.listing_complete,
    )


def split_folio(ext_id: str) -> tuple[str, str]:
    norm = normalize_folio(ext_id).upper()
    if "/" in norm:
        base_raw, suffix_raw = norm.split("/", 1)
    else:
        base_raw, suffix_raw = norm, ""
    base = base_raw.strip().lstrip("0") or base_raw.strip()
    suf = suffix_raw.strip().lstrip("0")
    return base, suf


def amc_first_token(inst: str) -> str:
    tokens = [t for t in inst.strip().lower().split() if t]
    return tokens[0] if tokens else ""


def preferred_folio_external(old: str, new: str) -> str:
    """A deterministic label when a no-suffix and a full folio (or their zero-padded forms) merge."""
    op = folio_parts(old)
    np = folio_parts(new)
    if op is None or np is None:
        return old
    if op[1] and not np[1]:
        return old
    if np[1] and not op[1]:
        return new
    if op[1] == "" and np[1] == "" and op[0] == np[0]:
        return np[0]
    return old


def preferred_institution(old: str, new: str) -> str:
    generic = {"", "mutual fund", "unknown"}
    if old.strip().lower() in generic and new.strip().lower() not in generic:
        return new
    return old


def clean_confirmations(pan_confirmations: Mapping[str, str] | None) -> dict[str, str]:
    confirmations = {
        str(k): str(v).strip().upper()
        for k, v in (pan_confirmations or {}).items()
        if str(v).strip()
    }
    for acc_k, pan_val in confirmations.items():
        if not PAN_RE.match(pan_val):
            raise IngestionError(
                f"Invalid PAN format '{mask_pan(pan_val)}' for {acc_k}. "
                "Enter a valid PAN, for example ABCDE1234F."
            )
    return confirmations


def _prefer_owner(
    candidates: list[sqlite3.Row], detected_pan: str | None
) -> sqlite3.Row | None:
    """Choose the candidate of the named PAN first; lookup itself spans all people."""
    if not candidates:
        return None
    if detected_pan:
        for cand in candidates:
            if cand["owner_pan"] == detected_pan:
                return cand
    return candidates[0]


def find_existing_account(conn: sqlite3.Connection, acc: ParsedAccount) -> sqlite3.Row | None:
    """The active account with this kind, institution and number/name, whoever owns it.

    Resolving what to do when it belongs to another person is `resolve_account`'s job.
    """
    row = conn.execute(
        """
        SELECT * FROM accounts
        WHERE kind = ? AND institution = ? AND external_id = ? AND status = 'active'
        """,
        (acc.kind, acc.institution, acc.external_id),
    ).fetchone()
    if row is not None:
        return row

    if acc.kind in ("demat", "broker") and acc.institution in ("CDSL", "NSDL"):
        wanted = normalize_demat_id(acc.external_id)
        if wanted:
            matches = [
                cand
                for cand in conn.execute(
                    "SELECT * FROM accounts WHERE kind = ? AND status = 'active' ORDER BY id",
                    (acc.kind,),
                ).fetchall()
                if cand["institution"] in ("CDSL", "NSDL")
                and normalize_demat_id(cand["external_id"]) == wanted
            ]
            found = _prefer_owner(matches, acc.detected_pan)
            if found is not None:
                return found

    if acc.kind == "mf_folio":
        parts = folio_parts(acc.external_id)
        amc_tok = amc_first_token(acc.institution)
        candidates = conn.execute(
            "SELECT * FROM accounts WHERE kind = 'mf_folio' AND status = 'active' ORDER BY id"
        ).fetchall()
        generic_amcs = {"mutual fund", "unknown", ""}
        is_acc_generic = acc.institution.strip().lower() in generic_amcs
        eligible: list[tuple[sqlite3.Row, tuple[str, str] | None]] = []
        for cand in candidates:
            cand_tok = amc_first_token(cand["institution"])
            is_cand_generic = cand["institution"].strip().lower() in generic_amcs
            if not (is_acc_generic or is_cand_generic or (amc_tok and cand_tok == amc_tok)):
                continue
            eligible.append((cand, folio_parts(cand["external_id"])))
        if parts is None:
            found = _prefer_owner(
                [cand for cand, cand_parts in eligible if cand_parts is None],
                acc.detected_pan,
            )
            return found
        # A folio number is its own account: no-suffix and suffixed numbers stay apart at import.
        # The replay compares and moves lots between covering folios (fix122d point 3).
        found = _prefer_owner(
            [cand for cand, cand_parts in eligible if cand_parts == parts],
            acc.detected_pan,
        )
        if found is not None:
            return found
    return None


def _sqlite_id(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not value.is_integer():
            return None
        number = int(value)
    else:
        return None
    if not -(1 << 63) <= number <= (1 << 63) - 1:
        return None
    return number


def clean_account_overrides(
    conn: sqlite3.Connection, account_overrides: Mapping[str, int] | None
) -> dict[str, int]:
    """Validate the account-link overrides once for preview and commit."""
    cleaned: dict[str, int] = {}
    for acc_k, target_id in (account_overrides or {}).items():
        if target_id is None:
            continue
        tid = _sqlite_id(target_id)
        if tid is None:
            raise IngestionError(f"Invalid account override id {target_id} for {acc_k}.")
        row = conn.execute(
            "SELECT id FROM accounts WHERE id = ? AND status = 'active'", (tid,)
        ).fetchone()
        if row is None:
            raise IngestionError(f"Invalid account override id {tid} for {acc_k}.")
        cleaned[str(acc_k)] = tid
    return cleaned


def validate_linked_account_pans(
    conn: sqlite3.Connection,
    accounts: list[ParsedAccount],
    overrides: Mapping[str, int],
    confirmations: Mapping[str, str] | None = None,
) -> None:
    """A file that names a PAN can't be linked to an account of another person."""
    by_key = {acc.account_key: acc for acc in accounts}
    for acc_key, target_id in overrides.items():
        acc = by_key.get(acc_key)
        if acc is None:
            continue
        row = conn.execute(
            "SELECT owner_pan, institution, external_id, kind FROM accounts WHERE id = ?",
            (target_id,),
        ).fetchone()
        if row is None or row["owner_pan"] is None:
            continue
        target_pan = str(row["owner_pan"])
        # The PAN in the file counts even when the request sends another one for the account.
        for named_pan, source in (
            (acc.detected_pan, "The file names PAN"),
            ((confirmations or {}).get(acc_key), "You chose PAN"),
        ):
            if named_pan and named_pan.strip().upper() != target_pan.upper():
                raise IngestionError(
                    f"{source} {mask_pan(named_pan)}, but the linked account "
                    f"{account_label(row['institution'], row['external_id'], row['kind'])} belongs to PAN "
                    f"{mask_pan(target_pan)}. Link an account of the same person."
                )


MADE_UP_ACCOUNT_SOURCES = frozenset({"chavanni_csv", "zerodha_tradebook"})


def _made_up_account_name(acc: ParsedAccount, source_kind: str | None) -> bool:
    """Whether the account name is a person's own label, not a real folio or depository number.

    An NPS account is always identified by its real PRAN, even from a Chavanni CSV.
    """
    if acc.kind == "nps":
        return False
    return source_kind in MADE_UP_ACCOUNT_SOURCES


def _real_account_number(acc: ParsedAccount, source_kind: str | None) -> bool:
    if _made_up_account_name(acc, source_kind):
        return False
    return acc.kind in ("mf_folio", "demat", "nps")


def _own_account_for_pan(
    conn: sqlite3.Connection, acc: ParsedAccount, person_pan: str
) -> tuple[ParsedAccount, sqlite3.Row | None]:
    """The next free account name for this person, built from the existing ZERODHA-<last 4> rule.

    The second person's account is `<name>-<last 4 of the PAN>` (the Zerodha fallback is
    ZERODHA-<last 4>, as before). If a third person has the same last four characters, the next
    free number is added after it. A later file of the same person finds that account again.
    """
    base = acc.external_id
    if (
        acc.kind == "demat"
        and acc.institution == "Zerodha"
        and base == "ZERODHA-PRIMARY"
    ):
        base = "ZERODHA"
    suffix = person_pan[-4:]
    number = 1
    while True:
        candidate = f"{base}-{suffix}" if number == 1 else f"{base}-{suffix}-{number}"
        candidate_acc = replace(acc, external_id=candidate)
        row = find_existing_account(conn, candidate_acc)
        if row is None or not row["owner_pan"] or row["owner_pan"] == person_pan:
            return candidate_acc, row
        number += 1


def resolve_account(
    conn: sqlite3.Connection,
    acc: ParsedAccount,
    confirmed_pan: str | None,
    *,
    source_kind: str | None = None,
) -> tuple[ParsedAccount, sqlite3.Row | None]:
    """The account a statement account is filed under, and its row if it exists yet.

    The one place that chooses: the preview shows the rows of this account and the commit
    writes to it. A made-up account name held by another PAN goes to an account of this person.
    A real folio or depository number held by another person is refused for a single holder;
    a joint statement keeps working as before.
    """
    row = find_existing_account(conn, acc)
    person_pan = confirmed_pan.strip().upper() if confirmed_pan else None
    if row is not None and row["owner_pan"] and person_pan:
        owner_pan = str(row["owner_pan"]).strip().upper()
        if owner_pan != person_pan:
            if _made_up_account_name(acc, source_kind):
                return _own_account_for_pan(conn, acc, person_pan)
            if _real_account_number(acc, source_kind):
                if not (
                    acc.holding_pattern == "joint"
                    or row["holding_pattern"] == "joint"
                ):
                    raise IngestionError(
                        f"Account {account_label(row['institution'], row['external_id'], row['kind'])} "
                        f"belongs to PAN {mask_pan(owner_pan)}, but the file names PAN "
                        f"{mask_pan(person_pan)}. You can change the account's owner in Settings, "
                        "or choose the right file."
                    )
    return acc, row


@dataclass(slots=True)
class AccountMatching:
    assumed_pan: str | None
    unconfirmed: list[UnconfirmedAccount]
    existing_acc_ids: dict[str, int]
    account_identities: dict[str, tuple[str, str, str]]
    effective_pan_by_key: dict[str, str | None]
    account_pans: dict[str, str | None]
    secondary_joint_keys: set[str]


def match_accounts(
    conn: sqlite3.Connection,
    parsed: ParsedStatement,
    confirmations: dict[str, str],
    account_overrides: Mapping[str, int] | None = None,
) -> AccountMatching:
    """Match a parsed statement's accounts to existing accounts and confirmed PANs."""
    overrides = clean_account_overrides(conn, account_overrides)
    validate_linked_account_pans(conn, list(parsed.accounts), overrides, confirmations)
    known_pans = [r["pan"] for r in conn.execute("SELECT pan FROM pans")]
    assumed_pan = known_pans[0] if len(known_pans) == 1 else None
    unconfirmed: list[UnconfirmedAccount] = []
    existing_acc_ids: dict[str, int] = {}
    account_identities: dict[str, tuple[str, str, str]] = {}
    effective_pan_by_key: dict[str, str | None] = {}
    account_pans: dict[str, str | None] = {}
    secondary_joint_keys: set[str] = set()

    for acc in parsed.accounts:
        override_id = overrides.get(acc.account_key)
        if override_id is not None:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (override_id,)).fetchone()
            existing_pan = row["owner_pan"]
            existing_acc_ids[acc.account_key] = override_id
            account_identities[acc.account_key] = (
                row["kind"],
                row["institution"],
                row["external_id"],
            )
            is_secondary = False
            linked_no_pan = existing_pan is None
            needs_conf = linked_no_pan
            effective_pan = existing_pan or confirmations.get(acc.account_key) or acc.detected_pan
            account_pans[acc.account_key] = effective_pan
            effective_pan_by_key[acc.account_key] = effective_pan
            unconfirmed.append(
                UnconfirmedAccount(
                    account_key=acc.account_key,
                    institution=acc.institution,
                    external_id=acc.external_id,
                    kind=acc.kind,
                    detected_pan=acc.detected_pan,
                    existing_pan=existing_pan,
                    holding_pattern=acc.holding_pattern,
                    needs_confirmation=needs_conf,
                    is_secondary_joint_copy=is_secondary,
                    confirmed_pan=confirmations.get(acc.account_key),
                    linked_account_without_pan=linked_no_pan,
                )
            )
            continue
        resolved_acc, row = resolve_account(
            conn,
            acc,
            confirmations.get(acc.account_key) or acc.detected_pan,
            source_kind=parsed.source_kind,
        )
        existing_pan = row["owner_pan"] if row else None
        if row:
            existing_acc_ids[acc.account_key] = int(row["id"])
            account_identities[acc.account_key] = (
                row["kind"],
                row["institution"],
                row["external_id"],
            )
        else:
            account_identities[acc.account_key] = (
                resolved_acc.kind,
                resolved_acc.institution,
                resolved_acc.external_id,
            )

        is_secondary = False
        if (
            acc.holding_pattern == "joint"
            and existing_pan
            and acc.detected_pan
            and existing_pan != acc.detected_pan
        ):
            is_secondary = True
            secondary_joint_keys.add(acc.account_key)

        needs_conf = existing_pan is None or (
            acc.detected_pan is not None and existing_pan != acc.detected_pan and not is_secondary
        )
        if acc.external_id == "ZERODHA-PRIMARY" and row is not None and acc.detected_pan is None:
            needs_conf = True

        effective_pan = existing_pan or confirmations.get(acc.account_key) or acc.detected_pan
        effective_pan_by_key[acc.account_key] = effective_pan
        account_pans[acc.account_key] = effective_pan
        unconfirmed.append(
            UnconfirmedAccount(
                account_key=acc.account_key,
                institution=acc.institution,
                external_id=acc.external_id,
                kind=acc.kind,
                detected_pan=acc.detected_pan,
                existing_pan=existing_pan,
                holding_pattern=acc.holding_pattern,
                needs_confirmation=needs_conf,
                is_secondary_joint_copy=is_secondary,
                confirmed_pan=confirmations.get(acc.account_key),
            )
        )

    return AccountMatching(
        assumed_pan=assumed_pan,
        unconfirmed=unconfirmed,
        existing_acc_ids=existing_acc_ids,
        account_identities=account_identities,
        effective_pan_by_key=effective_pan_by_key,
        account_pans=account_pans,
        secondary_joint_keys=secondary_joint_keys,
    )
