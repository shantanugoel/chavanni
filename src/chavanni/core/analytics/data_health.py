"""One read-only Data Health model for the web page, API and MCP (issue #18).

The page adds no rules of its own: every item comes from the data-quality model in
`core/ledger/quality.py`, Reconcile (`core/ledger/engine.py` + `settlement.py`), and the existing
source/freshness/backup facts. Web and MCP both call `build_data_health()` so they return the same
content for the same data.

All PANs, accounts, names and statements in tests are made up.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from chavanni.core.analytics.returns import returns_left_out
from chavanni.core.clock import to_ist_date, today_ist
from chavanni.core.config import Config
from chavanni.core.jobs import latest_feed_check, latest_feed_data_date, latest_feed_run
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    has_scope_events,
    replay_lots,
)
from chavanni.core.ledger.models import ZERO, ImportCoverage, Ledger
from chavanni.core.ledger.quality import (
    REASON_ORDER,
    QualityReason,
    event_reason_breakdowns,
    holding_quality,
    mismatch_reasons,
    reason_spec,
)
from chavanni.core.ledger.settlement import find_possible_double_counts
from chavanni.core.log_redaction import redact_pans
from chavanni.core.secrets import mask_pan
from chavanni.core.settings import get_app_settings

__all__ = [
    "SOURCE_LABELS",
    "FEED_LABELS",
    "build_data_health",
    "latest_good_backup",
    "statement_source_limit_days",
]

SOURCE_LABELS: dict[str, str] = {
    "cas_cams": "CAMS MF CAS",
    "cas_kfintech": "KFintech MF CAS",
    "cas_nsdl": "NSDL Demat CAS",
    "cas_cdsl": "CDSL Demat CAS",
    "zerodha_tradebook": "Zerodha tradebook",
    "cdsl_dpc9": "CDSL Easi DPC9",
    "chavanni_csv": "Chavanni CSV",
}

FEED_LABELS: dict[str, str] = {
    "sync-nav": "AMFI NAV",
    "sync-bhavcopy": "NSE Bhavcopy",
    "sync-benchmark": "Nifty 50 TRI",
}

_ITEM_RANK: dict[str, int] = {code: i for i, code in enumerate(REASON_ORDER)}
_ITEM_RANK.update(
    {
        "double_count": len(REASON_ORDER),
        "source_due": len(REASON_ORDER) + 1,
        "source_gap": len(REASON_ORDER) + 2,
        "feed_error": len(REASON_ORDER) + 3,
        "feed_stale": len(REASON_ORDER) + 4,
        "backup_missing": len(REASON_ORDER) + 5,
        "backup_old": len(REASON_ORDER) + 6,
    }
)

BACKUP_DAILY_RE = re.compile(r"^chavanni-(\d{4}-\d{2}-\d{2})\.db$")


def _s(value: Decimal | None, places: int = 2) -> str | None:
    if value is None:
        return None
    return f"{value:.{places}f}"


def _source_label(source_kind: str) -> str:
    label = SOURCE_LABELS.get(source_kind)
    if label:
        return label
    return source_kind.replace("_", " ").strip().title() or source_kind


def statement_source_limit_days(
    source_kind: str, limits: Mapping[str, int]
) -> int | None:
    """The live Settings limit for a statement kind; bulk CSV has no renewal due date."""
    if source_kind.startswith("cas_"):
        return int(limits["cas"])
    if source_kind in ("zerodha_tradebook", "cdsl_dpc9"):
        return int(limits["broker"])
    return None


def _limits_from_settings(conn: sqlite3.Connection, cfg: Config) -> dict[str, int]:
    prefs = get_app_settings(conn)
    return {
        "cas": int(prefs.get("staleness_cas_days", cfg.staleness_days.get("cas_cams", 35))),
        "broker": int(
            prefs.get("staleness_broker_days", cfg.staleness_days.get("zerodha_tradebook", 35))
        ),
        "amfi_nav": int(prefs.get("staleness_nav_days", cfg.staleness_days.get("amfi_nav", 3))),
        "nse_bhavcopy": int(
            prefs.get("staleness_bhavcopy_days", cfg.staleness_days.get("nse_bhavcopy", 4))
        ),
    }


def _link(
    path: str | None,
    *,
    pan_id: str | None = None,
    instrument_id: int | None = None,
    tab: str | None = None,
) -> str | None:
    """Attach the current person filter and an exact instrument/tab to a plain screen path."""
    if not path:
        return None
    parts = urlsplit(path)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    if pan_id:
        params.setdefault("pan_id", pan_id)
    if instrument_id is not None and parts.path in ("/holdings", "/tax"):
        params.setdefault("instrument", str(instrument_id))
    if tab is None and parts.path == "/inbox":
        tab = "upload"
    if tab:
        params.setdefault("tab", tab)
    query = urlencode(sorted(params.items()))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _item(
    *,
    key: str,
    category: str,
    code: str,
    label: str,
    state: str,
    subject: str,
    subject_kind: str,
    count: int = 1,
    value: Decimal | None = None,
    explanation: str,
    detail: str | None = None,
    instrument_id: int | None = None,
    account_id: int | None = None,
    account_label: str | None = None,
    link_path: str | None = None,
    link_label: str | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "category": category,
        "code": code,
        "label": label,
        "state": state,
        "subject": subject,
        "subject_kind": subject_kind,
        "instrument_id": instrument_id,
        "account_id": account_id,
        "account_label": account_label,
        "count": max(1, int(count)),
        "value": _s(value),
        "value_unknown": value is None,
        "explanation": explanation,
        "detail": detail,
        "link_path": link_path,
        "link_label": link_label,
    }


def _reason_item(
    reason: QualityReason,
    *,
    subject: str,
    instrument_id: int | None,
    pan_id: str | None,
    category: str = "holding",
    account_id: int | None = None,
    account_label: str | None = None,
    subject_kind: str = "instrument",
    key_prefix: str | None = None,
) -> dict[str, Any]:
    spec = reason_spec(reason.code)
    link_path = _link(
        spec.link_path,
        pan_id=pan_id,
        instrument_id=instrument_id,
    )
    return _item(
        key=f"{key_prefix or category}:{reason.code}:{instrument_id if instrument_id is not None else subject}",
        category=category,
        code=reason.code,
        label=spec.label,
        state=spec.state,
        subject=subject,
        subject_kind=subject_kind,
        count=reason.count,
        value=reason.value,
        explanation=spec.explanation,
        detail=reason.detail,
        instrument_id=instrument_id,
        account_id=account_id,
        account_label=account_label,
        link_path=link_path,
        link_label=spec.link_label if link_path else None,
    )


def _merge_coverage(covs: Iterable[ImportCoverage]) -> tuple[list[dict[str, str | None]], list[dict[str, Any]]]:
    """Merge covered intervals and return (periods, gaps between them)."""
    raw: list[tuple[date | None, date | None]] = []
    for cov in covs:
        start, end = cov.coverage_start, cov.coverage_end
        if start is None and end is None:
            continue
        if start is not None and end is not None and start > end:
            start, end = end, start
        raw.append((start, end))
    raw.sort(key=lambda p: (p[0] or date.min, p[1] or p[0] or date.max))

    merged: list[list[date | None]] = []
    for start, end in raw:
        if start is None or end is None:
            merged.append([start, end])
            continue
        if merged:
            prev = merged[-1]
            if prev[0] is not None and prev[1] is not None and start <= prev[1] + timedelta(days=1):
                if end > prev[1]:
                    prev[1] = end
                continue
        merged.append([start, end])

    gaps: list[dict[str, Any]] = []
    for prev, nxt in zip(merged, merged[1:], strict=False):
        if prev[1] is not None and nxt[0] is not None and nxt[0] > prev[1] + timedelta(days=1):
            gap_start = prev[1] + timedelta(days=1)
            gap_end = nxt[0] - timedelta(days=1)
            gaps.append(
                {
                    "start": gap_start.isoformat(),
                    "end": gap_end.isoformat(),
                    "days": max(1, (nxt[0] - prev[1]).days - 1),
                }
            )
    periods = [
        {
            "start": p[0].isoformat() if p[0] is not None else None,
            "end": p[1].isoformat() if p[1] is not None else None,
        }
        for p in merged
    ]
    return periods, gaps


def _statement_sources(
    ledger: Ledger,
    *,
    pan: str | None,
    limits: Mapping[str, int],
    today: date,
    pan_id: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    grouped: dict[tuple[str, int], list[ImportCoverage]] = defaultdict(list)
    for cov in ledger.import_coverage:
        acc = ledger.accounts.get(cov.account_id)
        if acc is None:
            continue
        if pan and acc.owner_pan != pan:
            continue
        if acc.status == "superseded" or acc.superseded_by is not None:
            continue
        grouped[(cov.source_kind, cov.account_id)].append(cov)

    sources: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    for (kind, account_id), covs in sorted(
        grouped.items(), key=lambda kv: (_source_label(kv[0][0]), kv[0][1])
    ):
        acc = ledger.accounts.get(account_id)
        if acc is None:
            continue
        import_dates = [c.import_date for c in covs if c.import_date is not None]
        last_import = max(import_dates) if import_dates else ledger.import_latest_dates.get(kind)
        limit = statement_source_limit_days(kind, limits)
        age = (today - last_import).days if last_import is not None else None
        due = limit is not None and (age is None or age > limit)
        periods, gaps = _merge_coverage(covs)
        account_label = redact_pans(f"{acc.institution} · {acc.external_id}")
        source_label = _source_label(kind)
        sources.append(
            {
                "source_kind": kind,
                "source_label": source_label,
                "account_id": account_id,
                "account_label": account_label,
                "last_import_date": last_import.isoformat() if last_import else None,
                "days_since_import": age,
                "limit_days": limit,
                "due": due,
                "coverage_periods": periods,
                "gaps": gaps,
            }
        )
        if due:
            detail = (
                f"Last imported {age} days ago; the limit in Settings is {limit} days."
                if age is not None
                else f"No import date is recorded; the limit in Settings is {limit} days."
            )
            items.append(
                _item(
                    key=f"source_due:{kind}:{account_id}",
                    category="source",
                    code="source_due",
                    label="Statement due",
                    state="incomplete",
                    subject=source_label,
                    subject_kind="account",
                    account_id=account_id,
                    account_label=account_label,
                    explanation=(
                        "A newer statement is due under the staleness limit in Settings. "
                        "Import it in Inbox & Sync so recent activity is not missing."
                    ),
                    detail=detail,
                    link_path=_link("/inbox", pan_id=pan_id, tab="upload"),
                    link_label="Import statement",
                )
            )
        if gaps:
            gap_text = ", ".join(
                f"{g['start']} to {g['end']} ({g['days']} days)" for g in gaps
            )
            items.append(
                _item(
                    key=f"source_gap:{kind}:{account_id}",
                    category="source",
                    code="source_gap",
                    label="Coverage gap",
                    state="incomplete",
                    subject=source_label,
                    subject_kind="account",
                    account_id=account_id,
                    account_label=account_label,
                    count=len(gaps),
                    explanation=(
                        "Some dates are not covered by any imported statement for this account. "
                        "Import a statement that covers the gap."
                    ),
                    detail=f"Gap: {gap_text}.",
                    link_path=_link("/inbox", pan_id=pan_id, tab="upload"),
                    link_label="Import statement",
                )
            )
    return sources, items


def _feed_stale_limit(job_name: str, limits: Mapping[str, int]) -> int:
    if job_name == "sync-nav":
        return int(limits["amfi_nav"])
    if job_name == "sync-bhavcopy":
        return int(limits["nse_bhavcopy"])
    return max(int(limits["amfi_nav"]), 5)


def _feed_facts(
    conn: sqlite3.Connection,
    *,
    limits: Mapping[str, int],
    today: date,
    pan_id: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    feeds: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    for job_name, label in FEED_LABELS.items():
        data_date = latest_feed_data_date(conn, job_name)
        age = (today - data_date).days if data_date else None
        limit = _feed_stale_limit(job_name, limits)
        stale = age is None or age > limit
        run = latest_feed_run(conn, job_name)
        success = latest_feed_check(conn, job_name)
        feeds.append(
            {
                "job_name": job_name,
                "label": label,
                "data_date": data_date.isoformat() if data_date else None,
                "age_days": age,
                "limit_days": limit,
                "stale": stale,
                "last_run_at": run.last_run_at,
                "last_run_status": run.status,
                "last_error": run.error,
                "last_success_at": success.last_checked_at,
            }
        )
        if run.status == "failed":
            items.append(
                _item(
                    key=f"feed_error:{job_name}",
                    category="feed",
                    code="feed_error",
                    label="Latest run failed",
                    state="unknown",
                    subject=label,
                    subject_kind="feed",
                    explanation=(
                        "The latest sync run for this feed failed. Open Inbox & Sync to read the "
                        "error and run it again."
                    ),
                    detail=run.error,
                    link_path=_link("/inbox", pan_id=pan_id, tab="jobs"),
                    link_label="Open sync jobs",
                )
            )
        if stale:
            detail = (
                f"Data is from {data_date.isoformat()} ({age} days old); the limit is {limit} days."
                if data_date and age is not None
                else f"No data date is recorded; the limit is {limit} days."
            )
            items.append(
                _item(
                    key=f"feed_stale:{job_name}",
                    category="feed",
                    code="feed_stale",
                    label="No price data yet" if data_date is None else "Price data is old",
                    state="unknown",
                    subject=label,
                    subject_kind="feed",
                    explanation=(
                        "The data is missing or older than the limit for this feed. Run the feed "
                        "sync in Inbox & Sync so prices and returns use current data."
                    ),
                    detail=detail,
                    link_path=_link("/inbox", pan_id=pan_id, tab="jobs"),
                    link_label="Run sync job",
                )
            )
    return feeds, items


def latest_good_backup(backups_dir: Path) -> dict[str, Any] | None:
    """The newest complete backup file kept by the backup job (daily or monthly)."""
    best: dict[str, Any] | None = None
    best_key: tuple[str, int] | None = None
    for kind in ("daily", "monthly"):
        folder = backups_dir / kind
        if not folder.is_dir():
            continue
        for path in folder.glob("chavanni-*.db"):
            try:
                st = path.stat()
            except OSError:
                continue
            modified = datetime.fromtimestamp(st.st_mtime, tz=UTC)
            m = BACKUP_DAILY_RE.match(path.name)
            if m:
                try:
                    backup_date = date.fromisoformat(m.group(1))
                except ValueError:
                    backup_date = to_ist_date(modified)
            else:
                backup_date = to_ist_date(modified)
            key = (backup_date.isoformat(), int(st.st_mtime))
            if best_key is not None and key <= best_key:
                continue
            best_key = key
            best = {
                "name": path.name,
                "kind": kind,
                "date": backup_date.isoformat(),
                "size_bytes": st.st_size,
                "modified_at": modified.isoformat(),
            }
    return best


def _backup_facts(
    cfg: Config,
    *,
    today: date,
    pan_id: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    latest = latest_good_backup(cfg.backups_dir)
    limit = cfg.staleness_days.get("backup")
    limit_days = int(limit) if limit is not None else None
    last_date: date | None = None
    if latest is not None:
        try:
            last_date = date.fromisoformat(str(latest["date"]))
        except ValueError:
            last_date = None
    age = (today - last_date).days if last_date is not None else None
    stale = bool(limit_days is not None and age is not None and age > limit_days)
    status = "missing" if latest is None else ("old" if stale else "ok")
    backup = {
        "last_good_date": latest["date"] if latest is not None else None,
        "file": latest["name"] if latest is not None else None,
        "kind": latest["kind"] if latest is not None else None,
        "size_bytes": latest["size_bytes"] if latest is not None else None,
        "modified_at": latest["modified_at"] if latest is not None else None,
        "limit_days": limit_days,
        "age_days": age,
        "stale": stale,
        "status": status,
    }
    items: list[dict[str, Any]] = []
    if latest is None:
        items.append(
            _item(
                key="backup_missing",
                category="backup",
                code="backup_missing",
                label="No backup yet",
                state="unknown",
                subject="Backup",
                subject_kind="backup",
                explanation=(
                    "No good backup has been made yet. Run a backup in Settings so the database "
                    "can be restored if it is lost or damaged."
                ),
                link_path=_link("/settings", pan_id=pan_id, tab="system"),
                link_label="Open backup settings",
            )
        )
    elif stale:
        items.append(
            _item(
                key="backup_old",
                category="backup",
                code="backup_old",
                label="Backup is old",
                state="unknown",
                subject="Backup",
                subject_kind="backup",
                explanation=(
                    "The last good backup is older than the backup age limit. Run a new backup "
                    "in Settings."
                ),
                detail=(
                    f"Last backup {latest['date']} ({age} days old); limit {limit_days} days."
                    if age is not None
                    else f"Last backup {latest['date']}."
                ),
                link_path=_link("/settings", pan_id=pan_id, tab="system"),
                link_label="Open backup settings",
            )
        )
    return backup, items


def _sort_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def key(it: dict[str, Any]) -> tuple[int, Decimal, int, str, str]:
        val = Decimal(it["value"]) if it.get("value") is not None else None
        rank = _ITEM_RANK.get(str(it.get("code")), len(_ITEM_RANK))
        if val is not None:
            return (0, -val, rank, str(it.get("subject", "")), str(it.get("key", "")))
        return (1, ZERO, rank, str(it.get("subject", "")), str(it.get("key", "")))

    return sorted(items, key=key)


def build_data_health(
    ledger: Ledger,
    conn: sqlite3.Connection,
    cfg: Config,
    *,
    pan: str | None = None,
    pan_id: str | None = None,
    bucket: str = "all",
    family_scope: str = "Family",
    limits: Mapping[str, int] | None = None,
    today: date | None = None,
    backup_limit_days: int | None = None,
) -> dict[str, Any]:
    """Build the complete Data Health payload shared by the Web API and MCP."""
    today = today or today_ist()
    limits = dict(limits) if limits is not None else _limits_from_settings(conn, cfg)
    if pan_id is None and pan:
        info = ledger.pans.get(pan)
        pan_id = info.pan_id if info and info.pan_id else None
    scope = mask_pan(pan) if pan else family_scope

    rep = replay_lots(ledger)
    holdings = compute_holdings(ledger, rep, pan=pan, bucket=bucket)
    reconcile_rows = compute_reconcile(ledger, pan=pan, bucket=bucket)
    left = returns_left_out(ledger, rep, pan=pan, bucket=bucket)
    breakdowns = event_reason_breakdowns(ledger, rep, pan=pan, bucket=bucket)

    sources, source_items = _statement_sources(
        ledger, pan=pan, limits=limits, today=today, pan_id=pan_id
    )
    feeds, feed_items = _feed_facts(conn, limits=limits, today=today, pan_id=pan_id)
    backup, backup_items = _backup_facts(cfg, today=today, pan_id=pan_id)
    if backup_limit_days is not None:
        # Used only by tests or a future explicit setting; no such limit exists in the app today.
        if backup["last_good_date"] and backup["age_days"] is not None:
            backup["limit_days"] = int(backup_limit_days)
            backup["stale"] = backup["age_days"] > int(backup_limit_days)
            backup["status"] = "old" if backup["stale"] else "ok"
            if backup["stale"] and not any(i["code"] == "backup_old" for i in backup_items):
                backup_items.append(
                    _item(
                        key="backup_old",
                        category="backup",
                        code="backup_old",
                        label="Backup is old",
                        state="unknown",
                        subject="Backup",
                        subject_kind="backup",
                        explanation=(
                            "The last good backup is older than the backup age limit. Run a new "
                            "backup in Settings."
                        ),
                        detail=(
                            f"Last backup {backup['last_good_date']} ({backup['age_days']} days "
                            f"old); limit {backup_limit_days} days."
                        ),
                        link_path=_link("/settings", pan_id=pan_id, tab="system"),
                        link_label="Open backup settings",
                    )
                )

    mismatch_rows = [r for r in reconcile_rows if r.status == "mismatch"]
    empty = (
        not holdings
        and not has_scope_events(ledger, pan=pan, bucket=bucket)
        and not mismatch_rows
        and not sources
    )

    items: list[dict[str, Any]] = []
    priced_holdings = [h for h in holdings if h.market_value is not None]
    priced_value = sum((h.market_value for h in priced_holdings if h.market_value is not None), ZERO)
    complete_value = ZERO
    complete_holdings_count = 0
    holding_ids: set[int] = set()

    for h in holdings:
        holding_ids.add(h.instrument_id)
        q = holding_quality(
            ledger,
            h,
            replay=rep,
            reconcile_rows=reconcile_rows,
            pan=pan,
            bucket=bucket,
            pan_id=pan_id,
            staleness_days=limits,
            left_out=left,
            event_breakdown_map=breakdowns,
        )
        if h.market_value is not None and not q.reasons:
            complete_value += h.market_value
            complete_holdings_count += 1
        if empty:
            continue
        for reason in q.reasons:
            items.append(
                _reason_item(
                    reason,
                    subject=h.name,
                    instrument_id=h.instrument_id,
                    pan_id=pan_id,
                    category="holding",
                )
            )

    if not empty:
        # Sold-out instruments are not rows of compute_holdings, but their disposal reasons still
        # affect returns and tax; one item per reason and instrument.
        for inst_id, codes in left.reasons.items():
            if inst_id in holding_ids or not codes:
                continue
            inst = ledger.instruments.get(inst_id)
            if inst is None or not inst.matches_bucket(bucket):
                continue
            details = breakdowns.get(inst_id, {})
            for code in codes:
                reason = details.get(code)
                if reason is None:
                    from chavanni.core.ledger.quality import make_reason

                    reason = make_reason(code, count=1, value=None)
                items.append(
                    _reason_item(
                        reason,
                        subject=inst.name,
                        instrument_id=inst_id,
                        pan_id=pan_id,
                        category="holding",
                    )
                )

        # Reconcile mismatches for instruments that are not in holdings (sold-out or statement-only).
        mismatch_by_inst = {r.instrument_id for r in mismatch_rows} - holding_ids
        for inst_id in sorted(mismatch_by_inst):
            inst = ledger.instruments.get(inst_id)
            if inst is None or not inst.matches_bucket(bucket):
                continue
            for reason in mismatch_reasons(
                ledger, reconcile_rows, instrument_id=inst_id, pan=pan
            ):
                items.append(
                    _reason_item(
                        reason,
                        subject=inst.name,
                        instrument_id=inst_id,
                        pan_id=pan_id,
                        category="reconcile",
                    )
                )

        # Reconcile report-only double counts.
        for d in find_possible_double_counts(ledger):
            if pan and d.pan != pan:
                continue
            inst = ledger.instruments.get(d.instrument_id)
            if inst is None or not inst.matches_bucket(bucket):
                continue
            items.append(
                _item(
                    key=f"double_count:{d.instrument_id}",
                    category="reconcile",
                    code="double_count",
                    label="May be counted twice",
                    state="incomplete",
                    subject=d.instrument_name,
                    subject_kind="instrument",
                    instrument_id=d.instrument_id,
                    count=len(d.depository_event_ids),
                    explanation=(
                        f"The same shares appear as broker trades and again as a "
                        f"{d.depository_noun}. Undo the depository import in Inbox and import the "
                        "file again; it will settle the broker trades instead of adding units."
                    ),
                    detail=(
                        f"{d.units:.4f} units · depository: "
                        f"{', '.join(d.depository_accounts) or '—'} · broker: "
                        f"{', '.join(d.broker_accounts) or '—'}"
                    ),
                    account_label=", ".join(d.depository_accounts) or None,
                    link_path=_link("/inbox", pan_id=pan_id, tab="history"),
                    link_label="Undo import in Inbox",
                )
            )

        items.extend(source_items)
        items.extend(feed_items)
        items.extend(backup_items)

    items = [] if empty else _sort_items(items)
    complete_pct: str | None = None
    if priced_holdings and priced_value > ZERO:
        pct = (complete_value / priced_value) * Decimal("100")
        complete_pct = f"{pct:.1f}"
    attention_count = len(items)
    checked = {
        "holdings": len(holdings),
        "reconcile_rows": len(reconcile_rows),
        "sources": len(sources),
        "feeds": len(feeds),
        "backup": backup["last_good_date"] is not None,
    }
    summary = {
        "holdings_count": len(holdings),
        "priced_holdings_count": len(priced_holdings),
        "complete_holdings_count": complete_holdings_count,
        "unpriced_count": len(holdings) - len(priced_holdings),
        "priced_value": _s(priced_value) if priced_holdings else None,
        "complete_value": _s(complete_value) if priced_holdings else None,
        "complete_pct": complete_pct,
        "attention_count": attention_count,
        "all_clear": bool(not empty and attention_count == 0),
        "checked": checked,
    }
    return {
        "as_of": ledger.as_of.isoformat(),
        "scope": scope,
        "pan_id": pan_id,
        "bucket": bucket,
        "empty": empty,
        "summary": summary,
        "items": items,
        "sources": sources,
        "feeds": feeds,
        "backup": backup,
    }
