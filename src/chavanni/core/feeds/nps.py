"""NPS scheme NAVs from the Protean CRA daily bulk file.

The automatic download is off by default: the terms include both a clause against copying the
information onto any networked computer and a separate clause about use in a networked computer
environment, which does not clearly permit a self-hosted server to fetch it automatically. The
user can switch it on in Holdings -> NPS (docs/nps.md has the terms and trade-offs). Until then
this module makes no network request. The file itself is the same public ZIP for everyone and
carries no personal data.

The file is a ZIP containing ``NAV_File_DDMMYYYY.out`` (comma-separated, six columns):
``NAV date (MM/DD/YYYY), PFM ID, PFM name, scheme ID, scheme name, NAV``. Parsing is strict:
a malformed ZIP or row raises before anything is written, so a bad file changes nothing.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.egress import SafeEgressError, SafeHttpPolicy, safe_request
from chavanni.core.ledger.scope import instruments_that_matter
from chavanni.core.nps import (
    NpsValidationError,
    normalize_manager,
    normalize_scheme_name,
    parse_nps_nav,
)

NPS_NAV_URL_TEMPLATE = "https://www.npscra.proteantech.in/download/NAV_File_{date}.zip"
NPS_NAV_SOURCE = "protean_nps_nav"
# Generic User-Agent: nothing about the user or this project is sent.
NPS_HEADERS = {"User-Agent": "Mozilla/5.0"}
MAX_ZIP_BYTES = 5 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 5 * 1024 * 1024
MAX_LOOKBACK_DAYS = 7
NPS_EGRESS_POLICY = SafeHttpPolicy(
    allow_local_address=False,
    connect_timeout_s=10.0,
    read_timeout_s=30.0,
    write_timeout_s=10.0,
    total_timeout_s=30.0,
    max_response_bytes=MAX_ZIP_BYTES,
    allowed_methods=frozenset({"GET"}),
)
_NAV_FILE_RE = re.compile(r"^NAV_File_(\d{2})(\d{2})(\d{4})\.out$", re.IGNORECASE)


def _egress_error_message(exc: SafeEgressError) -> str:
    messages = {
        "redirect_refused": "Protean NPS NAV download was refused because the server returned a redirect.",
        "response_too_large": "Protean NPS NAV download exceeded the 5 MiB size limit.",
        "timeout": "Protean NPS NAV download timed out; it will be retried next run.",
        "tls_error": "Protean NPS NAV download failed TLS certificate verification.",
        "connect_failed": "Could not connect to Protean NPS NAV server; it will be retried next run.",
        "dns_failed": "Could not resolve Protean NPS NAV server; it will be retried next run.",
        "private_ip_blocked": "Protean NPS NAV download was refused because the server resolved to a blocked IP address.",
    }
    return messages.get(
        exc.code,
        f"Protean NPS NAV download failed ({exc.code}).",
    )


@dataclass(frozen=True, slots=True)
class NpsNavRow:
    nav_date: date
    pfm_id: str
    pfm_name: str
    scheme_code: str
    scheme_name: str
    nav: Decimal


def _parse_row(
    cells: list[str],
    line_no: int,
    *,
    expected_date: date | None = None,
    today: date | None = None,
) -> NpsNavRow:
    if len(cells) != 6:
        raise ValueError(f"NPS NAV line {line_no}: expected 6 columns, got {len(cells)}.")
    raw_date, pfm_id, pfm_name, scheme_code, scheme_name, raw_nav = [
        cell.strip() for cell in cells
    ]
    try:
        nav_date = datetime.strptime(raw_date, "%m/%d/%Y").date()
    except ValueError as exc:
        raise ValueError(f"NPS NAV line {line_no}: invalid NAV date '{raw_date}'.") from exc
    if today is not None and nav_date > today:
        raise ValueError(f"NPS NAV line {line_no}: NAV date '{raw_date}' is in the future.")
    if expected_date is not None and nav_date > expected_date:
        raise ValueError(
            f"NPS NAV line {line_no}: date '{raw_date}' is after the file date "
            f"{expected_date.strftime('%m/%d/%Y')}."
        )
    if not pfm_id or not pfm_id.startswith("PFM") or not pfm_id[3:].isdigit():
        raise ValueError(f"NPS NAV line {line_no}: invalid PFM ID '{pfm_id}'.")
    try:
        pfm_name = normalize_manager(pfm_name)
    except NpsValidationError as exc:
        raise ValueError(f"NPS NAV line {line_no}: {exc}") from exc
    if not scheme_code or not any(ch.isdigit() for ch in scheme_code) or len(scheme_code) > 32:
        raise ValueError(f"NPS NAV line {line_no}: invalid scheme code '{scheme_code}'.")
    try:
        scheme_name = normalize_scheme_name(scheme_name) or ""
    except NpsValidationError as exc:
        raise ValueError(f"NPS NAV line {line_no}: {exc}") from exc
    if not scheme_name:
        raise ValueError(f"NPS NAV line {line_no}: scheme name is missing.")
    try:
        nav = parse_nps_nav(raw_nav)
    except NpsValidationError as exc:
        raise ValueError(f"NPS NAV line {line_no}: {exc}") from exc
    return NpsNavRow(
        nav_date=nav_date,
        pfm_id=pfm_id.upper(),
        pfm_name=pfm_name,
        scheme_code=scheme_code.upper(),
        scheme_name=scheme_name,
        nav=nav,
    )


def parse_nps_nav_zip(
    raw_zip: bytes,
    *,
    expected_date: date | None = None,
    today: date | None = None,
) -> list[NpsNavRow]:
    """Parse the daily Protean CRA ZIP strictly; any bad entry or row refuses the whole file."""
    if not raw_zip:
        raise ValueError("NPS NAV ZIP is empty.")
    if len(raw_zip) > MAX_ZIP_BYTES:
        raise ValueError("NPS NAV ZIP exceeds the size cap.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_zip))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise ValueError("NPS NAV file is not a valid ZIP archive.") from exc
    with zf:
        infos = zf.infolist()
        if any(info.flag_bits & 0x1 for info in infos):
            raise ValueError("NPS NAV ZIP entries must not be encrypted.")
        members = [
            info
            for info in infos
            if not info.is_dir()
            and not info.filename.startswith("__MACOSX/")
            and info.filename.lower().endswith(".out")
        ]
        if len(members) != 1:
            raise ValueError("NPS NAV ZIP must contain exactly one .out file.")
        info = members[0]
        filename_date: date | None = None
        file_match = _NAV_FILE_RE.match(info.filename)
        if file_match is not None:
            dd, mm, yyyy = file_match.groups()
            try:
                filename_date = date(int(yyyy), int(mm), int(dd))
            except ValueError as exc:
                raise ValueError("NPS NAV .out filename has an invalid date.") from exc
            if expected_date is not None and filename_date != expected_date:
                raise ValueError(
                    "NPS NAV ZIP filename date does not match the requested file date."
                )
        if expected_date is None:
            expected_date = filename_date
        if today is None:
            today = today_ist()
        if info.file_size < 0 or info.file_size > MAX_UNCOMPRESSED_BYTES:
            raise ValueError("NPS NAV .out file exceeds the size cap.")
        try:
            raw_text = zf.read(info)
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            raise ValueError(f"NPS NAV .out file could not be read ({exc}).") from exc
    if len(raw_text) > MAX_UNCOMPRESSED_BYTES:
        raise ValueError("NPS NAV .out file exceeds the size cap.")
    try:
        text = raw_text.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError("NPS NAV .out file is not valid UTF-8.") from exc
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise ValueError("NPS NAV .out file is empty.")
    rows: list[NpsNavRow] = []
    seen: dict[tuple[str, date], Decimal] = {}
    try:
        reader = csv.reader(io.StringIO("\n".join(lines), newline=""), strict=True)
        for line_no, cells in enumerate(reader, start=1):
            row = _parse_row(cells, line_no, expected_date=expected_date, today=today)
            key = (row.scheme_code, row.nav_date)
            prev = seen.get(key)
            if prev is not None and prev != row.nav:
                raise ValueError(
                    f"NPS NAV line {line_no}: conflicting duplicate NAV for {row.scheme_code}."
                )
            if prev is not None:
                continue
            seen[key] = row.nav
            rows.append(row)
    except csv.Error as exc:
        raise ValueError(f"NPS NAV file could not be parsed ({exc}).") from exc
    if not rows:
        raise ValueError("NPS NAV file has no rows.")
    _check_nav_dates(rows, expected_date)
    return rows


def _check_nav_dates(rows: list[NpsNavRow], file_date: date | None) -> None:
    """Refuse a file with no NAV for its own day, or with one from long before it.

    Protean sometimes repeats a manager's NAVs from an earlier day beside the new ones, so
    slightly older rows are normal and each keeps its own date.
    """
    newest = max(row.nav_date for row in rows)
    if file_date is not None and newest != file_date:
        raise ValueError(
            f"NPS NAV file has no NAV for its own date {file_date.strftime('%m/%d/%Y')}."
        )
    oldest = min(row.nav_date for row in rows)
    if (newest - oldest).days > MAX_LOOKBACK_DAYS:
        raise ValueError(
            f"NPS NAV file has a NAV dated {oldest.strftime('%m/%d/%Y')}, more than "
            f"{MAX_LOOKBACK_DAYS} days before the file's date."
        )


def _candidate_dates(today: date) -> list[date]:
    out: list[date] = []
    for back in range(MAX_LOOKBACK_DAYS + 1):
        d = today - timedelta(days=back)
        if d.weekday() >= 5:
            continue
        out.append(d)
    return out


def sync_nps_nav(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
    *,
    raw_zip: bytes | None = None,
    raw_rows: list[NpsNavRow] | None = None,
    today: date | None = None,
) -> dict[str, object]:
    """Download the latest daily NPS NAV bulk ZIP and store prices for held NPS schemes.

    The file is the same for everyone and names no holding. A bad file creates/updates nothing.
    Only instruments in `instruments_that_matter().priced` get a price.
    """
    day = today or today_ist()
    if raw_rows is not None:
        rows = list(raw_rows)
        for row in rows:
            parse_nps_nav(row.nav)
            if row.nav_date > day:
                raise ValueError("NPS NAV date can't be in the future.")
        if rows:
            _check_nav_dates(rows, None)
    elif raw_zip is not None:
        rows = parse_nps_nav_zip(raw_zip, today=day)
    else:
        from chavanni.core.settings import get_app_settings

        settings = get_app_settings(conn)
        if settings.get("nps_nav_feed_enabled", "false") != "true":
            return {
                "skipped": True,
                "reason": "NPS NAV feed is off; turn it on in Holdings -> NPS.",
                "parsed_rows": 0,
                "schemes_matched": 0,
                "prices_upserted": 0,
                "data_date": None,
                "source": NPS_NAV_SOURCE,
            }
        payload: bytes | None = None
        requested_date: date | None = None
        for candidate in _candidate_dates(day):
            url = NPS_NAV_URL_TEMPLATE.format(date=candidate.strftime("%d%m%Y"))
            if http is not None:
                resp = http.get(url, headers=NPS_HEADERS)
                status_code = resp.status_code
                body = resp.content
            else:
                try:
                    safe_resp = safe_request(
                        "GET",
                        url,
                        headers=NPS_HEADERS,
                        policy=NPS_EGRESS_POLICY,
                    )
                except SafeEgressError as exc:
                    raise RuntimeError(_egress_error_message(exc)) from exc
                status_code = safe_resp.status_code
                body = safe_resp.body
            if status_code == 404:
                continue
            if status_code == 429 or status_code >= 500:
                raise RuntimeError(
                    f"Protean NPS NAV download failed with HTTP {status_code}; it will be retried next run."
                )
            if status_code != 200:
                raise RuntimeError(
                    f"Protean NPS NAV download failed with HTTP {status_code}."
                )
            payload = body
            requested_date = candidate
            break
        if payload is None:
            raise RuntimeError(
                "No NPS NAV file was published for the last "
                f"{MAX_LOOKBACK_DAYS + 1} days."
            )
        # Parse strictly before opening any write transaction, so a bad file changes nothing.
        rows = parse_nps_nav_zip(payload, expected_date=requested_date, today=day)

    if not rows:
        raise ValueError("NPS NAV file has no rows.")

    # Match only existing NPS scheme instruments by scheme code (in metadata or ticker).
    scheme_ids: dict[str, list[int]] = {}
    for r in conn.execute(
        "SELECT id, ticker, metadata FROM instruments WHERE kind = 'nps' ORDER BY id"
    ):
        iid = int(r["id"])
        codes: set[str] = set()
        if r["ticker"]:
            codes.add(str(r["ticker"]).strip().upper())
        try:
            import json

            meta = json.loads(r["metadata"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        if isinstance(meta, dict) and meta.get("scheme_code"):
            codes.add(str(meta["scheme_code"]).strip().upper())
        for code in codes:
            scheme_ids.setdefault(code, []).append(iid)

    matter = instruments_that_matter(conn).priced
    by_scheme_date: dict[tuple[str, str], tuple[int, Decimal]] = {}
    matched: set[int] = set()
    for row in rows:
        for iid in scheme_ids.get(row.scheme_code, ()):
            if iid in matter:
                matched.add(iid)
                by_scheme_date[(str(iid), row.nav_date.isoformat())] = (iid, row.nav)
    data_date = max(row.nav_date for row in rows)
    if by_scheme_date:
        with write_tx(conn):
            for (iid_s, as_of), (_iid, nav) in by_scheme_date.items():
                conn.execute(
                    """
                    INSERT INTO prices (instrument_id, as_of, source, price, currency)
                    VALUES (?, ?, ?, ?, 'INR')
                    ON CONFLICT(instrument_id, as_of, source) DO UPDATE SET price = excluded.price
                    """,
                    (int(iid_s), as_of, NPS_NAV_SOURCE, format(nav, "f")),
                )
    return {
        "parsed_rows": len(rows),
        "schemes_matched": len(matched),
        "prices_upserted": len(by_scheme_date),
        "data_date": data_date.isoformat(),
        "source": NPS_NAV_SOURCE,
    }
