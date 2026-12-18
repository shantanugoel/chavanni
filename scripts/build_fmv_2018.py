#!/usr/bin/env python3
"""Build the shipped 31-Jan-2018 FMV list for listed shares and equity ETFs/units.

Usage:
    python scripts/build_fmv_2018.py NSE_BHAVCOPY_ZIP BSE_BHAVCOPY_ZIP OUTPUT_CSV

The two inputs are the official exchange files for 31 January 2018:

- NSE: cm31JAN2018bhav.csv.zip
  https://nsearchives.nseindia.com/content/historical/EQUITIES/2018/JAN/cm31JAN2018bhav.csv.zip
- BSE: EQ_ISINCODE_310118.zip
  https://www.bseindia.com/download/BhavCopy/Equity/EQ_ISINCODE_310118.zip

Their SHA-256 sums are checked before anything is read. The output is a compact CSV shipped
inside the package with its source, date and rule in the leading comment lines. The rule is in
docs/tax-rules.md#grandfathering-31-jan-2018:

- the 31-Jan-2018 value of a listed share or unit is the highest price quoted on 31 Jan 2018
  (the HIGH column, not the close);
- for a share listed on both NSE and BSE, the lower of the two highs is used, marked "not
  verified" (arbitration decision: a lower value cannot understate tax);
- BSE 6xxxxx codes are a separate trading window and are never used (for example HDFC Bank
  500180 at 2011.90 versus 600180 at 2095.00);
- only shares and equity ETFs/units are included: bonds, debentures, preference shares, warrants,
  rights, gold/gold-bond/SGB, non-equity funds, closed-end fund units and ETFs that track foreign
  indices are left out.
"""

from __future__ import annotations

import csv
import hashlib
import io
import sys
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

NSE_SHA256 = "0a1f4347b287ec8700f531bc09c2a15bcf37b84ea6453d30639cde5e01a14509"
BSE_SHA256 = "f110261015c3071c51ed77e6b3fa0e5c3822e7b7d25121f4e9a3a1f0ff03eaaf"
MAX_UNCOMPRESSED = 20_000_000

# NSE series that are equity shares or business-trust units (InvITs). Bonds (N*, NA..NZ, Y*),
# gold bonds (GB), warrants (W*), rights (DR), special series, listed MF units (MF) and partly
# paid shares (P*/Q*) are left out: they are not ordinary equity shares or equity ETFs/units.
NSE_SHARE_SERIES = frozenset({"EQ", "BE", "SM", "BZ", "IV"})
NSE_ETF_SERIES = frozenset({"EQ"})
SHARE_ISIN_PREFIXES = ("INE", "IN9")

# Listed gold, silver, liquid and gilt ETFs (non-equity), plus listed closed-end fund units and
# other non-ETF fund units in the 31-Jan-2018 files. Some closed-end funds are equity-oriented and
# some debt; they are left out because they are not exchange-traded equity ETFs or shares.
NON_EQUITY_ETF_ISINS = frozenset(
    {
        "INF082J01010",  # QGOLDHALF, Quantum Gold ETF
        "INF109KB16Z2",  # IPRU3018, listed closed-end fund
        "INF109KB1TZ8",  # IPRU9008, listed closed-end fund
        "INF109KB1WF4",  # GOLDIWIN, gold ETF
        "INF174K01Y31",  # KTK180DG, listed closed-end fund
        "INF179K01CN1",  # HDFCMFGETF, HDFC Gold ETF
        "INF179KB1PA4",  # H1190M36RG, listed closed-end fund
        "INF179KB1T82",  # HEOF1126RG, listed closed-end equity-oriented fund
        "INF179KB1V39",  # HEOF1100RG, listed closed-end fund
        "INF179KB1W87",  # HHOF1140RG, listed closed-end equity-oriented fund
        "INF179KB1W95",  # HHOF1140RD, listed closed-end fund
        "INF200K01099",  # SETFGOLD, SBI Gold ETF
        "INF204KB1882",  # RRSLGETF, Reliance ETF Long Term Gilt
        "INF205K01361",  # IVZINGOLD, Invesco India Gold ETF
        "INF209K01HT2",  # BSLGOLDETF, Aditya Birla Sun Life Gold ETF
        "INF373I01049",  # KOTAKGOLD, Kotak Gold ETF
        "INF397L01554",  # IDBIGOLD, ICICI Prudential Gold ETF
        "INF732E01037",  # LIQUIDBEES, liquid ETF
        "INF732E01102",  # GOLDBEES, Nippon India Gold BeES
        "INF740KA1CU1",  # DACEFRG, listed closed-end fund
        "INF740KA1CV9",  # DACEFRDP, listed closed-end fund
        "INF760K01BR1",  # CRMFGETF, Canara Robeco Gold ETF
        "INF767K01MV5",  # LICNETFGSC, LIC G-Sec ETF
        "INF789F01059",  # GOLDSHARE, UTI Gold ETF
        "INF789FC1T29",  # UTIFEFRGR4, listed closed-end fund
        "INF846K01347",  # AXISGOLD, Axis Gold ETF
        "INF846K01ZK2",  # AXISAEGPG, listed closed-end fund
        "INF903JA1AL0",  # M15RG, listed closed-end fund
        "INF903JA1BF0",  # M17RG, listed closed-end fund
    }
)
# ETFs that track foreign indices are not equity-oriented funds for section 112A, so they are left
# out of this 31-Jan-2018 list (their own NAV is not an exchange price for 112A).
FOREIGN_INDEX_ETF_ISINS = frozenset(
    {
        "INF732E01227",  # HNGSNGBEES, Nippon India ETF Hang Seng BeES
        "INF247L01031",  # N100, Motilal Oswal Nasdaq 100 ETF
    }
)
NON_EQUITY_ETF_KEYWORDS = (
    "GOLD",
    "SILVER",
    "LIQUID",
    "GILT",
    "G-SEC",
    "GSEC",
    "GSC",
    "BOND",
    "DEBT",
    "OVERNIGHT",
    "CASH",
    "TREASURY",
    "SOVEREIGN",
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_zip_csv(path: Path) -> list[dict[str, str]]:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        if len(names) != 1:
            raise SystemExit(f"{path}: expected one CSV in the zip, found {names}")
        info = zf.infolist()[0]
        if info.file_size > MAX_UNCOMPRESSED:
            raise SystemExit(f"{path}: CSV is larger than {MAX_UNCOMPRESSED} bytes")
        raw = zf.read(info).decode("latin-1")
    rows = csv.DictReader(io.StringIO(raw))
    return [
        {k.strip(): (v or "").strip() for k, v in row.items() if k is not None}
        for row in rows
    ]


def _is_equity_etf(isin: str, symbol: str, name: str) -> bool:
    if isin in NON_EQUITY_ETF_ISINS or isin in FOREIGN_INDEX_ETF_ISINS:
        return False
    text = f"{symbol} {name}".upper()
    return not any(keyword in text for keyword in NON_EQUITY_ETF_KEYWORDS)


def _eligible_nse(row: dict[str, str]) -> bool:
    isin = row.get("ISIN", "")
    series = row.get("SERIES", "")
    symbol = row.get("SYMBOL", "")
    if len(isin) != 12:
        return False
    if row.get("TIMESTAMP", "").upper() != "31-JAN-2018":
        return False
    if isin.startswith("INF"):
        return series in NSE_ETF_SERIES and _is_equity_etf(isin, symbol, "")
    if isin.startswith(SHARE_ISIN_PREFIXES):
        return series in NSE_SHARE_SERIES
    return False


def _eligible_bse(row: dict[str, str]) -> bool:
    code = row.get("SC_CODE", "")
    isin = row.get("ISIN_CODE", "")
    if len(isin) != 12 or len(code) != 6:
        return False
    # 6xxxxx is a separate trading window (HDFC Bank 600180 etc.), never the normal market.
    # 7xxxxx preference shares, 8xxxxx gold bonds and 9xxxxx bonds/debentures are not shares.
    if code[0] != "5":
        return False
    if row.get("SC_GROUP", "") in ("F", "G"):
        return False
    if row.get("SC_TYPE", "") != "Q":
        return False
    if isin.startswith("INF"):
        return _is_equity_etf(isin, row.get("SC_NAME", ""), row.get("SC_NAME", ""))
    return isin.startswith(SHARE_ISIN_PREFIXES)


def _high(row: dict[str, str], key: str) -> Decimal:
    try:
        value = Decimal(row.get(key, ""))
    except InvalidOperation as exc:
        raise SystemExit(f"Bad high {row.get(key)!r} in row {row}") from exc
    if not value.is_finite() or value <= Decimal("0"):
        raise SystemExit(f"Non-positive high {row.get(key)!r} in row {row}")
    return value


def build_rows(nse_zip: Path, bse_zip: Path) -> list[tuple[str, str, str]]:
    if _sha256(nse_zip) != NSE_SHA256:
        raise SystemExit(f"{nse_zip}: SHA-256 does not match the official 31-Jan-2018 NSE file")
    if _sha256(bse_zip) != BSE_SHA256:
        raise SystemExit(f"{bse_zip}: SHA-256 does not match the official 31-Jan-2018 BSE file")

    nse_high: dict[str, Decimal] = {}
    bse_high: dict[str, Decimal] = {}
    for row in _read_zip_csv(nse_zip):
        if not _eligible_nse(row):
            continue
        isin = row["ISIN"]
        high = _high(row, "HIGH")
        if high > nse_high.get(isin, Decimal("-1")):
            nse_high[isin] = high
    for row in _read_zip_csv(bse_zip):
        if not _eligible_bse(row):
            continue
        isin = row["ISIN_CODE"]
        high = _high(row, "HIGH")
        if high > bse_high.get(isin, Decimal("-1")):
            bse_high[isin] = high

    out: list[tuple[str, str, str]] = []
    for isin in sorted(set(nse_high) | set(bse_high)):
        n = nse_high.get(isin)
        b = bse_high.get(isin)
        if n is not None and b is not None:
            value, source = min(n, b), "nse_bse_low"
        elif n is not None:
            value, source = n, "nse_high"
        else:
            assert b is not None
            value, source = b, "bse_high"
        out.append((isin, f"{value.quantize(Decimal('0.01')):f}", source))
    return out


def write_csv(rows: list[tuple[str, str, str]], out_path: Path) -> str:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Chavanni 31-Jan-2018 fair-market value for listed shares and equity ETFs/units.",
        "# Date: 2018-01-31",
        f"# Source: NSE cm31JAN2018bhav.csv.zip (sha256 {NSE_SHA256})",
        f"# Source: BSE EQ_ISINCODE_310118.zip (sha256 {BSE_SHA256})",
        "# Rule: highest price quoted (HIGH, not close) on 31 Jan 2018. Dual listing: lower of",
        "# the NSE and BSE highs, not verified (docs/tax-rules.md#grandfathering-31-jan-2018).",
        "# BSE 6xxxxx codes are not used. Bonds, preference shares, gold/gold bonds/SGB,",
        "# closed-end funds, foreign-index ETFs and non-equity funds are left out.",
        "# source: nse_bse_low | nse_high | bse_high.",
        "isin,fmv,source",
    ]
    for isin, fmv, source in rows:
        lines.append(f"{isin},{fmv},{source}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return _sha256(out_path)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    nse_zip, bse_zip, out_csv = (Path(a) for a in args)
    rows = build_rows(nse_zip, bse_zip)
    digest = write_csv(rows, out_csv)
    print(f"Wrote {len(rows)} ISINs to {out_csv}")
    print(f"SHA-256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
