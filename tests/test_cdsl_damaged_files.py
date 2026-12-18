"""CDSL files that were cut off, and texts that only look like demat numbers (issue #79)."""

from datetime import date
from decimal import Decimal

import pytest

from chavanni.core.ingest.parsers.cdsl_dpc9 import parse_cdsl_csv, parse_cdsl_dpc9

BO = "1208160012345678"
HEAD = f"01~12081600~{BO}~ABCDE1234F~01012025~31032025\n"

HOLDING_07 = f"07~{BO}~INE040A01034~HDFC BANK LTD~125.000~10000.00~31032025"
HOLDING_04 = "04~INE040A01034~HDFC BANK LTD~125~43000.00~2025-03-31"
TXN_05 = "05~INE040A01034~HDFC BANK LTD~CR~2025-03-10~125~1720.00"
TXN_04 = f"04~TXN9001~{BO}~INE040A01034~HDFC BANK LTD~CR~10032025~125.000~2950.50~Market Purchase"
SHARE_02 = "02~INE040A01034~HDFC BANK LTD~S1~0~EQ\n"
TXN_04_SHARE = "04~10-03-2025~Market Purchase~C~125~125~S1~CS1~12345678~DIS1"


def _units(parsed):
    return [s.reported_units for s in parsed.snapshots] + [e.quantity for e in parsed.events]


@pytest.mark.parametrize(
    ("head", "row"),
    [
        (HEAD, HOLDING_07),
        (HEAD, HOLDING_04),
        (HEAD, TXN_05),
        (HEAD, TXN_04),
        (HEAD + SHARE_02, TXN_04_SHARE),
    ],
)
def test_row_cut_at_any_place_never_gives_other_units_or_dates(head, row):
    full = parse_cdsl_dpc9((head + row + "\n").encode())
    assert _units(full) == [Decimal("125")]
    assert _units(parse_cdsl_dpc9((head + row).encode())) == [Decimal("125")]
    days = {s.as_of for s in full.snapshots} | {e.trade_date for e in full.events}
    for end in range(len("04~"), len(row)):
        cut = parse_cdsl_dpc9((head + row[:end]).encode())
        assert _units(cut) in ([], [Decimal("125")]), row[:end]
        got = {s.as_of for s in cut.snapshots} | {e.trade_date for e in cut.events}
        assert got <= days | {date(2025, 3, 31)}, row[:end]
        # A value that may have lost digits is not kept as the value.
        for snap in cut.snapshots:
            assert snap.reported_value in (None, full.snapshots[0].reported_value), row[:end]
        if not _units(cut) and row[:end].count("~") >= 5:
            assert any("Line" in w for w in cut.warnings), row[:end]


SOT = (
    'BO ID,ISIN,Security Description,Txn Date,Debit/Credit,Quantity,Description\n'
    f"{BO},INE040A01034,HDFC BANK LTD,2025-03-10,CR,125,Market Purchase"
)
SOH = (
    "BO ID,ISIN,Security Description,Total Holding Quantity,Market Value (INR)\n"
    f'"{BO}","INE040A01034","HDFC BANK LTD","125","10000.00"'
)


@pytest.mark.parametrize("text", [SOT, SOH])
def test_udiff_row_cut_at_any_place_never_gives_other_units(text):
    start = text.index("\n") + 1
    assert _units(parse_cdsl_csv(text.encode())) == [Decimal("125")]
    full_value = [s.reported_value for s in parse_cdsl_csv(text.encode()).snapshots]
    for end in range(start + 30, len(text)):
        cut = parse_cdsl_csv(text[:end].encode())
        assert _units(cut) in ([], [Decimal("125")]), text[start:end]
        for snap in cut.snapshots:
            assert [snap.reported_value] in ([None], full_value), text[start:end]
        if not _units(cut):
            assert any("Row" in w for w in cut.warnings), text[start:end]


@pytest.mark.parametrize(
    "name",
    ["3M INDIA LIMITED", "NIFTY 50 BEES ETF", "360 ONE WAM LTD", "SGB JUN 2029 SR-I", "20 MICRONS-LIMITED"],
)
def test_share_name_is_not_a_demat_number(name):
    text = (
        HEAD
        + f"02~INE470A01017~{name}~S1~0~EQ\n"
        + "04~10-03-2025~Market Purchase~C~10~10~S1~CS1~12345678~DIS1\n"
        + SHARE_02
        + TXN_04_SHARE
        + f"\n07~{BO}~INE470A01017~{name}~10.000~1000.00~31032025\n"
        + f"07~INE040A01034~{name}~125.000~1000.00~31032025\n"
    )
    parsed = parse_cdsl_dpc9(text.encode())
    assert [a.external_id for a in parsed.accounts] == [BO]
    assert {e.account_key for e in parsed.events} == {f"demat:CDSL:{BO}"}
    assert {s.account_key for s in parsed.snapshots} == {f"demat:CDSL:{BO}"}


def test_address_is_not_a_demat_number():
    text = f'"BO ID","{BO}"\n"Address","12 MG ROAD PUNE"\n"Phone","020-2612 34567"\n\n' + SOT
    parsed = parse_cdsl_csv(text.encode())
    assert [a.external_id for a in parsed.accounts] == [BO]


@pytest.mark.parametrize("written", ["12081600-12345678", "12081600 12345678", BO])
def test_written_forms_of_a_demat_number_are_one_account(written):
    parsed = parse_cdsl_dpc9(f"01~{written}~ABCDE1234F~31102025\n{HOLDING_07}\n".encode())
    assert [a.external_id for a in parsed.accounts] == [BO]


def test_nsdl_number_is_a_demat_number():
    parsed = parse_cdsl_dpc9(b"01~IN300123-12345678~ABCDE1234F~31102025\n")
    assert [a.external_id for a in parsed.accounts] == ["IN30012312345678"]
