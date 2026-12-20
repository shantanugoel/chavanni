"""Database-backed cron scheduler for Chavanni sync and backup jobs."""

from __future__ import annotations

import calendar
import json
import signal
import sqlite3
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from chavanni.core import clock
from chavanni.core.clock import IST
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.jobs import run_job


@dataclass(frozen=True, slots=True)
class ScheduledJobSpec:
    job_name: str
    slug: str
    label: str
    description: str
    default_enabled: str
    default_cron: str


SCHEDULED_JOBS: tuple[ScheduledJobSpec, ...] = (
    ScheduledJobSpec(
        job_name="sync-bhavcopy",
        slug="sync_bhavcopy",
        label="NSE UDiFF CM Bhavcopy",
        description="Daily EOD prices for Indian stocks & ETFs",
        default_enabled="true",
        default_cron="0 19 * * 1-5",
    ),
    ScheduledJobSpec(
        job_name="sync-nav",
        slug="sync_nav",
        label="AMFI Daily NAVs",
        description="Daily mutual fund NAVs from AMFI",
        default_enabled="true",
        default_cron="30 23 * * *",
    ),
    ScheduledJobSpec(
        job_name="sync-benchmark",
        slug="sync_benchmark",
        label="Nifty 50 Benchmark Index",
        description="Nifty 50 closes for Overview comparison chart",
        default_enabled="true",
        default_cron="45 23 * * 1-5",
    ),
    ScheduledJobSpec(
        job_name="sync-mf-portfolios",
        slug="sync_mf_portfolios",
        label="MF Monthly Holdings",
        description="Mutual fund portfolio disclosures for overlap & look-through",
        default_enabled="true",
        default_cron="0 6 15 * *",
    ),
    ScheduledJobSpec(
        job_name="backup",
        slug="backup",
        label="Daily database backup",
        description="Checked daily backup with retention",
        default_enabled="true",
        default_cron="30 3 * * *",
    ),
)

SCHEDULED_JOBS_BY_NAME: dict[str, ScheduledJobSpec] = {spec.job_name: spec for spec in SCHEDULED_JOBS}


def scheduler_setting_keys(spec: ScheduledJobSpec) -> tuple[str, str]:
    """Return (enabled_key, cron_key) in app_settings for a scheduled job."""
    return (f"sched_{spec.slug}_enabled", f"sched_{spec.slug}_cron")


def _parse_cron_field(token: str, min_v: int, max_v: int, *, map_seven_to_zero: bool = False) -> tuple[set[int], bool]:
    raw = token.strip()
    if not raw:
        raise ValueError("Empty cron field.")
    if raw == "*":
        vals = set(range(min_v, max_v + 1))
        if map_seven_to_zero and 7 in vals:
            vals.discard(7)
            vals.add(0)
        return vals, True

    out: set[int] = set()
    for part in raw.split(","):
        p = part.strip()
        if not p:
            raise ValueError(f"Empty cron segment in '{token}'.")
        if "/" in p:
            base, step_raw = p.split("/", 1)
            try:
                step = int(step_raw)
            except ValueError as exc:
                raise ValueError(f"Invalid cron step '{step_raw}' in '{token}'.") from exc
            if step <= 0:
                raise ValueError(f"Cron step must be > 0 in '{token}'.")
        else:
            base, step = p, 1

        if base == "*":
            lo, hi = min_v, max_v
        elif "-" in base:
            lo_raw, hi_raw = base.split("-", 1)
            try:
                lo, hi = int(lo_raw), int(hi_raw)
            except ValueError as exc:
                raise ValueError(f"Invalid cron range '{base}'.") from exc
            if lo > hi:
                raise ValueError(f"Invalid cron range '{base}' (start > end).")
        else:
            try:
                lo = hi = int(base)
            except ValueError as exc:
                raise ValueError(f"Invalid cron value '{base}'.") from exc

        if lo < min_v or hi > max_v:
            raise ValueError(f"Cron value in '{part}' out of range [{min_v}..{max_v}].")

        for val in range(lo, hi + 1, step):
            out.add(0 if map_seven_to_zero and val == 7 else val)

    if not out:
        raise ValueError(f"Cron field '{token}' matched no values.")
    return out, False


def _compile_cron(expr: str) -> tuple[set[int], set[int], set[int], bool, set[int], set[int], bool]:
    parts = expr.strip().split()
    if len(parts) != 5:
        raise ValueError("Cron expression must have 5 fields: MIN HOUR DOM MONTH DOW.")
    mins, _ = _parse_cron_field(parts[0], 0, 59)
    hours, _ = _parse_cron_field(parts[1], 0, 23)
    doms, dom_wild = _parse_cron_field(parts[2], 1, 31)
    months, _ = _parse_cron_field(parts[3], 1, 12)
    dows, dow_wild = _parse_cron_field(parts[4], 0, 7, map_seven_to_zero=True)
    return mins, hours, doms, dom_wild, months, dows, dow_wild


def validate_cron(expr: str) -> str:
    """Validate and normalize a 5-field cron expression."""
    cleaned = " ".join(expr.strip().split())
    _compile_cron(cleaned)
    return cleaned


def _day_matches(dt: datetime, doms: set[int], dom_wild: bool, dows: set[int], dow_wild: bool) -> bool:
    cron_dow = (dt.weekday() + 1) % 7  # Sun=0, Mon=1..Sat=6
    dom_ok = dt.day in doms
    dow_ok = cron_dow in dows
    if not dom_wild and not dow_wild:
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def cron_matches(expr: str, dt: datetime) -> bool:
    """Return True if a 5-field cron expression matches `dt`."""
    mins, hours, doms, dom_wild, months, dows, dow_wild = _compile_cron(expr)
    return (
        dt.minute in mins
        and dt.hour in hours
        and dt.month in months
        and _day_matches(dt, doms, dom_wild, dows, dow_wild)
    )


def next_run_ist(expr: str, after: datetime | None = None) -> datetime | None:
    """Compute the next IST run datetime strictly after `after` (within eight years)."""
    mins, hours, doms, dom_wild, months, dows, dow_wild = _compile_cron(expr)
    sorted_mins = sorted(mins)
    sorted_hours = sorted(hours)

    ref = (after or clock.now_ist()).astimezone(IST)
    cur = (ref.replace(second=0, microsecond=0)) + timedelta(minutes=1)
    limit = cur + timedelta(days=8 * 366 + 2)

    while cur <= limit:
        if cur.month not in months:
            if cur.month == 12:
                cur = cur.replace(year=cur.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                cur = cur.replace(month=cur.month + 1, day=1, hour=0, minute=0)
            continue

        if not _day_matches(cur, doms, dom_wild, dows, dow_wild):
            cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
            continue

        if cur.hour not in hours:
            nxt_h = next((h for h in sorted_hours if h > cur.hour), None)
            if nxt_h is not None:
                cur = cur.replace(hour=nxt_h, minute=sorted_mins[0])
            else:
                cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
            continue

        if cur.minute not in mins:
            nxt_m = next((m for m in sorted_mins if m > cur.minute), None)
            if nxt_m is not None:
                cur = cur.replace(minute=nxt_m)
            else:
                nxt_h = next((h for h in sorted_hours if h > cur.hour), None)
                if nxt_h is not None:
                    cur = cur.replace(hour=nxt_h, minute=sorted_mins[0])
                else:
                    cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
            continue

        # Verify valid calendar day (e.g., Feb 30 skipped naturally because cur came from valid dates)
        if cur.day <= calendar.monthrange(cur.year, cur.month)[1]:
            return cur
        cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)

    return None


def prev_run_ist(expr: str, at: datetime | None = None) -> datetime | None:
    """Latest scheduled IST minute at or before `at` (looking back at most four years)."""
    mins, hours, doms, dom_wild, months, dows, dow_wild = _compile_cron(expr)
    desc_hours = sorted(hours, reverse=True)
    desc_mins = sorted(mins, reverse=True)
    ref = (at or clock.now_ist()).astimezone(IST).replace(second=0, microsecond=0)
    day = ref.replace(hour=0, minute=0)
    for back in range(4 * 366 + 1):
        cur = day - timedelta(days=back)
        if cur.month not in months or not _day_matches(cur, doms, dom_wild, dows, dow_wild):
            continue
        for h in desc_hours:
            if back == 0 and h > ref.hour:
                continue
            for m in desc_mins:
                if back == 0 and h == ref.hour and m > ref.minute:
                    continue
                return cur.replace(hour=h, minute=m)
    return None


def _summary_data_date(raw: object) -> str | None:
    """`data_date` (YYYY-MM-DD) a job recorded in its job_runs summary, if any."""
    if not raw:
        return None
    try:
        parsed = json.loads(str(raw))
    except ValueError:
        return None
    val = parsed.get("data_date") if isinstance(parsed, dict) else None
    if not isinstance(val, str):
        return None
    try:
        return date.fromisoformat(val[:10]).isoformat()
    except ValueError:
        return None


def get_job_schedules(conn: sqlite3.Connection) -> list[dict[str, object]]:
    """Return configured schedule and latest run status for every managed job."""
    from chavanni.core.jobs import FEED_JOBS, latest_feed_data_date
    from chavanni.core.settings import get_app_settings

    prefs = get_app_settings(conn)
    latest_runs: dict[str, sqlite3.Row] = {}
    last_data_dates: dict[str, str | None] = {}
    for spec in SCHEDULED_JOBS:
        row = conn.execute(
            """
            SELECT status, started_at, finished_at, error
            FROM job_runs
            WHERE job_name = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (spec.job_name,),
        ).fetchone()
        if row is not None:
            latest_runs[spec.job_name] = row
        if spec.job_name in FEED_JOBS:
            data_d = latest_feed_data_date(conn, spec.job_name)
            last_data_dates[spec.job_name] = data_d.isoformat() if data_d else None
        else:
            ok_row = conn.execute(
                """
                SELECT summary FROM job_runs
                WHERE job_name = ? AND status = 'ok'
                ORDER BY id DESC
                LIMIT 1
                """,
                (spec.job_name,),
            ).fetchone()
            last_data_dates[spec.job_name] = _summary_data_date(
                ok_row["summary"] if ok_row else None
            )

    now_ist = clock.now_ist()
    items: list[dict[str, object]] = []
    for spec in SCHEDULED_JOBS:
        en_key, cron_key = scheduler_setting_keys(spec)
        enabled = prefs.get(en_key, spec.default_enabled) == "true"
        cron_expr = prefs.get(cron_key, spec.default_cron)
        nxt: datetime | None = None
        if enabled:
            try:
                nxt = next_run_ist(cron_expr, after=now_ist)
            except ValueError:
                cron_expr = spec.default_cron
                nxt = next_run_ist(cron_expr, after=now_ist)
        last = latest_runs.get(spec.job_name)
        items.append(
            {
                "job_name": spec.job_name,
                "label": spec.label,
                "description": spec.description,
                "enabled": enabled,
                "cron": cron_expr,
                "timezone": "Asia/Kolkata",
                "next_run_at": nxt.isoformat() if nxt is not None else None,
                "last_status": str(last["status"]) if last is not None else None,
                "last_started_at": str(last["started_at"]) if last is not None else None,
                "last_finished_at": (
                    str(last["finished_at"]) if last is not None and last["finished_at"] else None
                ),
                "last_error": str(last["error"]) if last is not None and last["error"] else None,
                "last_data_date": last_data_dates.get(spec.job_name),
            }
        )
    return items


def update_job_schedule(
    conn: sqlite3.Connection,
    job_name: str,
    *,
    enabled: bool,
    cron: str,
) -> dict[str, object]:
    """Validate and update enablement + cron schedule for one managed job."""
    from chavanni.core.settings import set_app_settings

    spec = SCHEDULED_JOBS_BY_NAME.get(job_name)
    if spec is None:
        raise KeyError(f"Unknown scheduled job '{job_name}'.")
    norm_cron = validate_cron(cron)
    if next_run_ist(norm_cron) is None:
        raise ValueError(
            "That schedule never runs (no matching date and time in the next eight years); choose another schedule."
        )
    en_key, cron_key = scheduler_setting_keys(spec)
    set_app_settings(conn, {en_key: "true" if enabled else "false", cron_key: norm_cron})
    for row in get_job_schedules(conn):
        if row["job_name"] == job_name:
            return row
    raise RuntimeError(f"Schedule missing after update for '{job_name}'.")


def _run_one(config: Config, job_name: str, runner: Callable[[Config, str], object]) -> None:
    try:
        res = runner(config, job_name)
        status = getattr(res, "status", "?")
        print(f"[scheduler] job={job_name} status={status}", file=sys.stdout, flush=True)
    except Exception as exc:
        print(
            f"[scheduler] job={job_name} error={type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )


def _spawn_thread(name: str, fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name=name, daemon=True).start()


def _last_ok_starts(conn: sqlite3.Connection) -> dict[str, datetime]:
    """Start time of each scheduled job's latest successful run."""
    out: dict[str, datetime] = {}
    for spec in SCHEDULED_JOBS:
        row = conn.execute(
            "SELECT started_at FROM job_runs WHERE job_name = ? AND status = 'ok' ORDER BY id DESC LIMIT 1",
            (spec.job_name,),
        ).fetchone()
        if row is None or not row["started_at"]:
            continue
        try:
            dt = datetime.fromisoformat(str(row["started_at"]))
        except ValueError:
            continue
        out[spec.job_name] = dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return out


class SchedulerLoop:
    """The one scheduler: runs each enabled job when its IST cron time passes.

    A job is due when its latest scheduled time (`prev_run_ist`) falls after the previous tick. On the
    first tick there is no previous tick, so a job is due if its latest scheduled time is after its
    last successful run in `job_runs` (or it never succeeded). Either way a job runs at most once per
    tick however many scheduled times were missed: downtime, a suspended laptop or a long poll gap
    gives one catch-up run, not one per missed time.
    """

    def __init__(
        self,
        config: Config,
        *,
        runner: Callable[[Config, str], object] | None = None,
        spawn: Callable[[str, Callable[[], None]], None] | None = None,
    ) -> None:
        self.config = config
        self._runner = runner or run_job
        self._spawn = spawn or _spawn_thread
        self._last_tick: datetime | None = None
        self._triggered: dict[str, datetime] = {}
        # Per-job time a startup catch-up run finished, and jobs currently queued/running.
        self._job_done_at: dict[str, datetime] = {}
        self._active_jobs: set[str] = set()

    def due_jobs(self, conn: sqlite3.Connection, now: datetime) -> list[tuple[str, datetime]]:
        from chavanni.core.settings import get_app_settings

        prefs = get_app_settings(conn)
        last_ok = _last_ok_starts(conn) if self._last_tick is None else {}
        due: list[tuple[str, datetime]] = []
        for spec in SCHEDULED_JOBS:
            en_key, cron_key = scheduler_setting_keys(spec)
            if prefs.get(en_key, spec.default_enabled) != "true":
                continue
            cron_expr = prefs.get(cron_key, spec.default_cron)
            try:
                prev = prev_run_ist(cron_expr, now)
            except ValueError as exc:
                print(
                    f"[scheduler] invalid cron for {spec.job_name} ({cron_expr!r}): {exc}",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            if prev is None or self._triggered.get(spec.job_name) == prev:
                continue
            if self._last_tick is None:
                ok_at = last_ok.get(spec.job_name)
                missed = ok_at is None or ok_at < prev
            else:
                # A catch-up that finished after the scheduled time covers it. One that finished
                # before it does not: that run could not have seen the newer data.
                basis = max(self._last_tick, self._job_done_at.get(spec.job_name, self._last_tick))
                missed = prev > basis
            if missed and spec.job_name in self._active_jobs:
                # This job is already queued or running: the new scheduled time is covered.
                self._triggered[spec.job_name] = prev
                continue
            if missed:
                due.append((spec.job_name, prev))
        return due

    def tick(self, now: datetime | None = None) -> list[str]:
        """Start every due job and return their names. The first tick runs catch-ups one by one."""
        from chavanni.core.data_mode import read_active_mode

        if read_active_mode(self.config) == "sample":
            # Sample mode makes no network requests and runs no scheduled jobs.
            return []
        now_ist = (now or clock.now_ist()).astimezone(IST)
        conn = connect_rw(self.config.db_path)
        try:
            due = self.due_jobs(conn, now_ist)
        finally:
            conn.close()
        first = self._last_tick is None
        self._last_tick = now_ist
        for job_name, scheduled in due:
            self._triggered[job_name] = scheduled
        names = [job_name for job_name, _ in due]
        if not names:
            return names
        if first:
            self._active_jobs.update(names)
            print(f"[scheduler] catching up missed runs: {', '.join(names)}", file=sys.stdout, flush=True)

            def _catch_up() -> None:
                for job_name in names:
                    try:
                        _run_one(self.config, job_name, self._runner)
                    finally:
                        finished = clock.now_ist().astimezone(IST)
                        self._job_done_at[job_name] = max(finished, now_ist)
                        self._active_jobs.discard(job_name)

            self._spawn("sched-catch-up", _catch_up)
        else:
            for job_name in names:
                self._active_jobs.add(job_name)

                def _run(jn: str = job_name) -> None:
                    try:
                        _run_one(self.config, jn, self._runner)
                    finally:
                        self._active_jobs.discard(jn)

                self._spawn(f"sched-{job_name}", _run)
        return names


def run_scheduler_loop(
    config: Config,
    *,
    poll_seconds: float = 20.0,
    stop_event: threading.Event | None = None,
) -> None:
    """Poll DB schedules in IST and execute due jobs until stopped."""
    from chavanni.core.config import Config
    from chavanni.core.db.atomic_restore import recover_restore_journal

    if recover_restore_journal(config):
        config = Config.load(data_dir=config.data_dir, config_dir=config.config_dir)
    ev = stop_event or threading.Event()
    if stop_event is None:
        def _handle_sig(_signum: int, _frame: object) -> None:
            ev.set()

        signal.signal(signal.SIGTERM, _handle_sig)
        signal.signal(signal.SIGINT, _handle_sig)

    loop = SchedulerLoop(config)
    print(f"[scheduler] started (poll={poll_seconds:.1f}s, tz=Asia/Kolkata)", file=sys.stdout, flush=True)

    while not ev.is_set():
        try:
            loop.tick()
        except Exception as exc:
            print(
                f"[scheduler] tick error: {type(exc).__name__}: {exc}",
                file=sys.stderr,
                flush=True,
            )

        ev.wait(timeout=max(1.0, poll_seconds))
