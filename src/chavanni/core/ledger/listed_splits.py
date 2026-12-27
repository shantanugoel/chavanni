"""Indian splits and bonuses that an exchange file or Yahoo lists, set beside what is recorded.

Nothing is recorded from them: `engine` uses them to decide which prices fit the units held.
Rejecting the Inbox suggestion for one drops it.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from chavanni.core.feeds.ca_ratios import SAME_ACTION_DAYS, parse_nse_purpose
from chavanni.core.ledger.models import CorporateAction, Instrument, ListedSplit

# `instruments.metadata`: ex-date -> units after for one before, for the splits Yahoo lists.
YAHOO_LISTED_SPLITS_KEY = "yahoo_listed_splits"

# Also read by the ledger cache, so a new file row or rejection rebuilds cached figures.
EXCHANGE_ROWS_SQL = """
    FROM corporate_action_feed
    WHERE upper(isin) IN (SELECT upper(isin) FROM instruments WHERE id IN ({marks}))
"""
# The app itself also closes items as rejected, when a newer one or a recorded action replaces them.
DECLINED_ITEMS_SQL = """
    FROM review_items
    WHERE kind = 'change_set' AND state = 'rejected'
      AND coalesce(error, '') NOT LIKE 'Replaced by %'
      AND coalesce(error, '') NOT LIKE 'Resolved:%'
"""

# How far apart two sources' dates for one action may be.
_SOURCE_DAYS = 7


@dataclass(frozen=True, slots=True)
class _Listing:
    day: date
    parts: tuple[tuple[str, Fraction], ...]  # (action kind, factor); "" when the source doesn't say
    days: tuple[date, ...]  # every date a source gives
    inferred: bool = False  # from a price jump alone

    @property
    def factor(self) -> Fraction:
        return math.prod((factor for _kind, factor in self.parts), start=Fraction(1))


def _near(day: date, others: Collection[date]) -> bool:
    return any(abs((day - other).days) <= _SOURCE_DAYS for other in others)


def _listings(
    rows: Sequence[sqlite3.Row], yahoo: Mapping[str, str], as_of: date
) -> list[_Listing]:
    exchange: dict[date, set[tuple[str, Fraction]]] = defaultdict(set)
    jumps: dict[date, Fraction] = {}
    nse_days: set[date] = set()
    other_action_days: set[date] = set()
    for r in rows:
        day = date.fromisoformat(str(r["ex_date"])[:10])
        if day > as_of:
            continue
        category = str(r["event_category"])
        detail = json.loads(r["detail_json"] or "{}")
        if r["source"] == "nse_pr_bc":
            nse_days.add(day)
        if category in ("demerger", "capital_reduction", "rights"):
            other_action_days.add(day)
        if detail.get("ex_date_from_record_date"):
            continue
        if category in ("split", "bonus", "split_and_bonus"):
            parsed = parse_nse_purpose(str(r["raw_purpose"]), event_category=category)
            if parsed.unparseable:
                continue
            if parsed.split_ratio:
                new, old = parsed.split_ratio
                exchange[day].add(("SPLIT", Fraction(new) / Fraction(old)))
            if parsed.bonus_ratio:
                new, held = parsed.bonus_ratio
                exchange[day].add(("BONUS", 1 + Fraction(new) / Fraction(held)))
        elif category == "price_ratio" and detail.get("ratio_num") and detail.get("ratio_den"):
            jumps[day] = Fraction(int(detail["ratio_num"]), int(detail["ratio_den"]))

    listings = [_Listing(day, tuple(sorted(parts)), (day,)) for day, parts in exchange.items()]
    for day, factor in jumps.items():
        # A price alone can't tell a split from a fall: only a halving or worse counts, and only
        # where no exchange file explains that day.
        if (
            (factor >= 2 or factor <= Fraction(1, 2))
            and not _near(day, nse_days)
            and not _near(day, exchange)
        ):
            listings.append(_Listing(day, (("", factor),), (day,), inferred=True))
    for text, ratio in yahoo.items():
        day = date.fromisoformat(text)
        if day > as_of:
            continue
        same = next((i for i, x in enumerate(listings) if _near(day, (x.day,))), None)
        if same is None:
            # Yahoo can list the price fall of a demerger or rights issue as a split.
            if not _near(day, other_action_days):
                listings.append(_Listing(day, (("", Fraction(ratio)),), (day,)))
            continue
        other = listings[same]
        if other.inferred:
            other = replace(other, parts=(("", Fraction(ratio)),), inferred=False)
        listings[same] = replace(other, days=(*other.days, day))
    return listings


def _against_recorded(
    listing: _Listing,
    actions: Sequence[CorporateAction],
    declined: Sequence[tuple[date, Fraction]],
) -> ListedSplit | None:
    """The listing with what is recorded of it, or None when it turns out to be no split."""

    def distance(day: date) -> int:
        return abs((day - listing.day).days)

    near = sorted(
        (
            (
                ca.ex_date,
                ca.action_kind,
                Fraction(ca.ratio_num) / Fraction(ca.ratio_den)
                + (1 if ca.action_kind == "BONUS" else 0),
            )
            for ca in actions
            if ca.action_kind in ("SPLIT", "BONUS")
            and ca.ratio_num > 0
            and ca.ratio_den > 0
            and distance(ca.ex_date) <= SAME_ACTION_DAYS
        ),
        key=lambda item: distance(item[0]),
    )
    factor = listing.factor
    missing = factor
    matched: list[date] = []
    guessed = listing.inferred or all(kind == "" for kind, _f in listing.parts)
    everything = math.prod((f for _d, _kind, f in near), start=Fraction(1))
    # One action on the books can stand for a split and bonus together.
    for day in dict.fromkeys(item[0] for item in near):
        if math.prod(f for d, _kind, f in near if d == day) == factor:
            missing, matched = Fraction(1), [day]
            break
    else:
        left = list(near)
        for kind, part in listing.parts:
            hit = next((a for a in left if a[2] == part and kind in ("", a[1])), None)
            if hit is not None:
                left.remove(hit)
                missing /= part
                matched.append(hit[0])
        if listing.inferred and near:
            # The ratio is a guess from a price, so any split or bonus recorded then stands for it.
            missing, matched = Fraction(1), [near[0][0]]
        elif guessed and (everything >= factor > 1 or everything <= factor < 1):
            # Yahoo lists a split and bonus as one event, sometimes with only one of the ratios.
            missing, matched = Fraction(1), [item[0] for item in near]
    if missing != 1:
        if guessed and _near(listing.day, [ca.ex_date for ca in actions if ca.action_kind == "DEMERGER"]):
            return None
        if any(
            distance(day) <= SAME_ACTION_DAYS and (listing.inferred or ratio in (missing, factor))
            for day, ratio in declined
        ):
            return None
    kinds = {kind for kind, _f in listing.parts}
    days = (*listing.days, *matched)
    return ListedSplit(
        day=listing.day,
        kind={("SPLIT",): "split", ("BONUS",): "bonus"}.get(tuple(kinds), "split or bonus"),
        factor=factor,
        missing=missing,
        first_day=min(days),
        last_day=max(days),
    )


def _declined_actions(
    conn: sqlite3.Connection,
    ids_by_isin: Mapping[str, int],
    survivor: Callable[[int], int],
) -> dict[int, list[tuple[date, Fraction]]]:
    """Per share, the day and ratio of each split or bonus suggestion the user rejected."""
    out: dict[int, list[tuple[date, Fraction]]] = defaultdict(list)
    for r in conn.execute(f"SELECT payload_json {DECLINED_ITEMS_SQL}"):
        for option in json.loads(r["payload_json"]).get("options") or ():
            ratios: dict[tuple[int, date], Fraction] = defaultdict(lambda: Fraction(1))
            for op in option.get("operations") or ():
                kind = str(op.get("action_kind") or "").upper()
                if kind not in ("SPLIT", "BONUS"):
                    continue
                iid = ids_by_isin.get(str(op.get("isin") or "").upper())
                if iid is None and op.get("instrument_id") is not None:
                    iid = survivor(int(op["instrument_id"]))
                if iid is None:
                    continue
                ratio = Fraction(str(op.get("ratio_num", "1"))) / Fraction(str(op.get("ratio_den", "1")))
                key = (iid, date.fromisoformat(str(op["ex_date"])))
                ratios[key] *= ratio + (1 if kind == "BONUS" else 0)
            for (iid, day), ratio in ratios.items():
                out[iid].append((day, ratio))
    return out


def load_listed_splits(
    conn: sqlite3.Connection,
    *,
    instruments: Mapping[int, Instrument],
    instrument_rows: Mapping[int, sqlite3.Row],
    survivor: Callable[[int], int],
    corporate_actions: Mapping[int, Sequence[CorporateAction]],
    as_of: date,
) -> dict[int, tuple[ListedSplit, ...]]:
    """Per share, its listed splits and bonuses up to `as_of`, oldest first.

    `instrument_rows` also has the ISINs a share had before, whose splits are listed under them.
    """
    ids_by_isin: dict[str, int] = {}
    yahoo_by_share: dict[int, dict[str, str]] = defaultdict(dict)
    for iid, row in instrument_rows.items():
        if row["isin"]:
            ids_by_isin[str(row["isin"]).upper()] = survivor(iid)
        if YAHOO_LISTED_SPLITS_KEY in (row["metadata"] or ""):
            yahoo_by_share[survivor(iid)] |= json.loads(row["metadata"])[YAHOO_LISTED_SPLITS_KEY]
    rows_by_share: dict[int, list[sqlite3.Row]] = defaultdict(list)
    if instrument_rows:
        loaded = tuple(instrument_rows)
        for r in conn.execute(
            "SELECT source, isin, ex_date, event_category, raw_purpose, detail_json "
            f"{EXCHANGE_ROWS_SQL.format(marks=','.join('?' for _ in loaded))} ORDER BY ex_date, id",
            loaded,
        ):
            iid = ids_by_isin.get(str(r["isin"]).upper())
            if iid is not None:
                rows_by_share[iid].append(r)
    listings: dict[int, list[_Listing]] = {}
    for iid, inst in instruments.items():
        if inst.effective_kind not in ("equity", "etf"):
            continue
        yahoo = yahoo_by_share.get(iid, {})
        rows = rows_by_share.get(iid, [])
        if rows or yahoo:
            listings[iid] = _listings(rows, yahoo, as_of)
    declined = _declined_actions(conn, ids_by_isin, survivor) if any(listings.values()) else {}
    out: dict[int, tuple[ListedSplit, ...]] = {}
    for iid, found in listings.items():
        splits = [
            split
            for listing in sorted(found, key=lambda x: x.day)
            if (
                split := _against_recorded(
                    listing, corporate_actions.get(iid, ()), declined.get(iid, ())
                )
            )
        ]
        if splits:
            out[iid] = tuple(splits)
    return out
