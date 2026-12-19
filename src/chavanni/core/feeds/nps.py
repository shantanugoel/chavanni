"""NPS scheme NAVs from the Protean CRA daily bulk file.

Licence / terms note (also in docs/nps.md): Protean eGov Technologies' Terms of Use allow a
private user to use information purposely made available on the Website for downloading for
their own personal, non-commercial informational purpose, without modifying it or redistributing
it. The daily ZIP is the same file for everyone and carries no personal data. NPS Trust's
``nav-report-excel`` was not used because NPS Trust's site has no terms allowing automated
downloading (all rights reserved).

The file is a ZIP containing ``NAV_File_DDMMYYYY.out`` (comma-separated, six columns):
``NAV date (MM/DD/YYYY), PFM ID, PFM name, scheme ID, scheme name, NAV``. Parsing is strict:
a malformed ZIP or row raises before anything is written, so a bad file changes nothing.
"""

from __future__ import annotations

import csv
import io
import sqlite3
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import httpx

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.scope import instruments_that_matter

NPS_NAV_URL_TEMPLATE = "https://www.npscra.proteantech.in/download/NAV_File_{date}.zip"
NPS_NAV_SOURCE = "protean_nps_nav"
# Generic User-Agent: nothing about the user or this project is sent.
NPS_HEADERS = {"User-Agent": "Mozilla/5.0"}
MAX_ZIP_BYTES = 5 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 5 * 1024 * 1024
MAX_LOOKBACK_DAYS = 7


@dataclass(frozen=True, slots=True)
class NpsNavRow:
    nav_date: date
    pfm_id: str
    pfm_name: str
    scheme_code: str
    scheme_name: str
    nav: Decimal


def _parse_row(cells: list[str], line_no: int) -> NpsNavRow:
    if len(cells) != 6:
        raise ValueError(f"NPS NAV line {line_no}: expected 6 columns, got {len(cells)}.")
    raw_date, pfm_id, pfm_name, scheme_code, scheme_name, raw_nav = [
        cell.strip() for cell in cells
    ]
    try:
        nav_date = datetime.strptime(raw_date, "%m/%d/%Y").date()
    except ValueError as exc:
        raise ValueError(f"NPS NAV line {line_no}: invalid NAV date '{raw_date}'.") from exc
    if not pfm_id or not pfm_id.startswith("PFM") or not pfm_id[3:].isdigit():
        raise ValueError(f"NPS NAV line {line_no}: invalid PFM ID '{pfm_id}'.")
    if not pfm_name:
        raise ValueError(f"NPS NAV line {line_no}: PFM name is missing.")
    if not scheme_code or not any(ch.isdigit() for ch in scheme_code) or len(scheme_code) > 32:
        raise ValueError(f"NPS NAV line {line_no}: invalid scheme code '{scheme_code}'.")
    if not scheme_name:
        raise ValueError(f"NPS NAV line {line_no}: scheme name is missing.")
    try:
        nav = Decimal(raw_nav)
    except InvalidOperation as exc:
        raise ValueError(f"NPS NAV line {line_no}: invalid NAV '{raw_nav}'.") from exc
    if not nav.is_finite() or nav <= Decimal("0"):
        raise ValueError(f"NPS NAV line {line_no}: NAV must be a positive finite number.")
    return NpsNavRow(
        nav_date=nav_date,
        pfm_id=pfm_id.upper(),
        pfm_name=pfm_name,
        scheme_code=scheme_code.upper(),
        scheme_name=scheme_name,
        nav=nav,
    )


def parse_nps_nav_zip(raw_zip: bytes) -> list[NpsNavRow]:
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
            row = _parse_row(cells, line_no)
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
    return rows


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
    if raw_rows is not None:
        rows = list(raw_rows)
    elif raw_zip is not None:
        rows = parse_nps_nav_zip(raw_zip)
    else:
        day = today or today_ist()
        own = http is None
        client = http or httpx.Client(timeout=30.0, follow_redirects=True, headers=NPS_HEADERS)
        payload: bytes | None = None
        try:
            for candidate in _candidate_dates(day):
                url = NPS_NAV_URL_TEMPLATE.format(date=candidate.strftime("%d%m%Y"))
                resp = client.get(url, headers=NPS_HEADERS)
                if resp.status_code == 404:
                    continue
                if resp.status_code == 429 or resp.status_code >= 500:
                    raise RuntimeError(
                        f"Protean NPS NAV download failed with HTTP {resp.status_code}; it will be retried next run."
                    )
                resp.raise_for_status()
                if resp.content and len(resp.content) > 100:
                    payload = resp.content
                    break
            if payload is None:
                raise RuntimeError(
                    "No NPS NAV file was published for the last "
                    f"{MAX_LOOKBACK_DAYS + 1} days."
                )
        finally:
            if own:
                client.close()
        # Parse strictly before opening any write transaction.
        rows = parse_nps_nav_zip(payload)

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
                    (int(iid_s), as_of, NPS_NAV_SOURCE, str(nav)),
                )
    return {
        "parsed_rows": len(rows),
        "schemes_matched": len(matched),
        "prices_upserted": len(by_scheme_date),
        "data_date": data_date.isoformat(),
        "source": NPS_NAV_SOURCE,
    }
