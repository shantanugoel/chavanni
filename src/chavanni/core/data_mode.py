"""Real versus sample data sets (issue #36).

The real installation lives at the configured data/config folders. Sample data is a disposable
database with its own imports, backups, locks and master key under `<data_dir>/sample/`. Which one
the web app shows is decided by `<data_dir>/active-mode`, a small file outside both databases, so
the choice cannot be confused with a ledger setting and survives a restart. Sign-in, passkeys,
sessions and recovery always stay in the real installation.

Requests pin the mode they started in; switching modes waits for in-flight sample requests to
finish before the sample folder is removed. MCP and the CLI use the real installation unless an
explicit option tells them to use sample data.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import threading
from dataclasses import dataclass, replace
from pathlib import Path

from chavanni.core.config import Config
from chavanni.core.db.connect import SCHEMA_VERSION, connect_rw
from chavanni.core.db.migrate import inspect_database, migrate
from chavanni.core.ledger.cache import LedgerCache
from chavanni.core.permissions import PRIVATE_FILE_MODE, ensure_private_dir

log = logging.getLogger(__name__)

ACTIVE_MODE_FILENAME = "active-mode"
SAMPLE_DIRNAME = "sample"
SAMPLE_DB_FILENAME = "chavanni.db"
DATA_MODE_HEADER = "X-Chavanni-Data-Mode"
VALID_MODES = ("real", "sample")


class DataModeError(RuntimeError):
    """Raised when the sample data set cannot be created, switched or removed safely."""


def active_mode_path(config: Config) -> Path:
    return config.data_dir / ACTIVE_MODE_FILENAME


def read_active_mode(config: Config) -> str:
    """The mode saved outside both ledgers; a missing or damaged file means real data."""
    path = active_mode_path(config)
    try:
        if path.is_symlink() or not path.is_file():
            return "real"
        mode = path.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return "real"
    return mode if mode in VALID_MODES else "real"


def write_active_mode(config: Config, mode: str) -> None:
    """Atomically save the active web data mode in the data folder (never inside a database)."""
    if mode not in VALID_MODES:
        raise DataModeError(f"Unknown data mode '{mode}'.")
    if config.sample_mode:
        raise DataModeError("The active-mode file belongs to the real installation, not sample data.")
    ensure_private_dir(config.data_dir)
    path = active_mode_path(config)
    tmp = config.data_dir / f".{ACTIVE_MODE_FILENAME}.{os.getpid()}.{threading.get_ident()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE_MODE)
    try:
        os.write(fd, (mode + "\n").encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def sample_data_dir(config: Config) -> Path:
    if config.sample_mode:
        return config.data_dir
    return config.data_dir / SAMPLE_DIRNAME


def sample_config(config: Config) -> Config:
    """The derived Config for the disposable sample data set, with its own folders and key."""
    if config.sample_mode:
        return config
    sdir = config.data_dir / SAMPLE_DIRNAME
    return replace(
        config,
        data_dir=sdir,
        config_dir=sdir / "config",
        db_path=sdir / SAMPLE_DB_FILENAME,
        imports_dir=sdir / "imports",
        backups_dir=sdir / "backups",
        locks_dir=sdir / "locks",
        sample_mode=True,
    )


def is_sample_config(config: Config) -> bool:
    return bool(config.sample_mode)


def _drop_sample_folder(config: Config) -> None:
    """Remove only `<data_dir>/sample`, verified to be that folder, and never follow a symlink."""
    if config.sample_mode:
        raise DataModeError("Refusing to remove the active config folder as a sample folder.")
    sdir = config.data_dir / SAMPLE_DIRNAME
    try:
        parent = config.data_dir.resolve()
        resolved = sdir.resolve()
    except OSError as exc:
        raise DataModeError(f"Could not check the sample data folder ({exc}).") from exc
    if sdir.is_symlink() or resolved.parent != parent or sdir.name != SAMPLE_DIRNAME:
        if sdir.exists() or sdir.is_symlink():
            raise DataModeError(f"Refusing to remove {sdir}: it is not the sample data folder.")
        return
    if sdir.exists():
        shutil.rmtree(sdir)


def drop_sample_database(config: Config) -> None:
    """Delete the sample database and every derived sample file."""
    _drop_sample_folder(config)


def _sample_is_usable(config: Config) -> bool:
    cfg = sample_config(config)
    try:
        state = inspect_database(cfg.db_path)
    except Exception:
        return False
    if not state.exists or state.is_new or state.version != SCHEMA_VERSION:
        return False
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(cfg.db_path))
        problems = conn.execute("PRAGMA integrity_check(1)").fetchone()[0]
        has_ledger = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger_events'"
            ).fetchone()
            is not None
        )
        return str(problems) == "ok" and has_ledger
    except sqlite3.Error:
        return False
    finally:
        if conn is not None:
            conn.close()


def ensure_sample_database(config: Config, *, fresh: bool = False) -> Config:
    """Create a fresh seeded sample database, or keep a valid existing one.

    Only ever writes inside `<data_dir>/sample/`; the real database, backups and imports are never
    touched.
    """
    real_cfg = config if not config.sample_mode else replace(
        config, data_dir=config.data_dir.parent, sample_mode=False
    )
    cfg = sample_config(real_cfg)
    if not fresh and _sample_is_usable(real_cfg):
        cfg.ensure_dirs()
        return cfg
    _drop_sample_folder(real_cfg)
    try:
        cfg.ensure_dirs()
        migrate(cfg.db_path)
        from chavanni.core.seed_demo import seed_demo_data

        conn = connect_rw(cfg.db_path)
        try:
            seed_demo_data(conn)
        finally:
            conn.close()
    except Exception:
        try:
            _drop_sample_folder(real_cfg)
        except Exception:
            pass
        raise
    return cfg


@dataclass(frozen=True, slots=True)
class DataContext:
    """One request's pinned view of the active data set."""

    mode: str
    config: Config
    ledger_cache: LedgerCache
    generation: int


class DataModeController:
    """Process-wide mode state with request pinning and a safe switch/drop handshake."""

    def __init__(
        self, real_config: Config, real_cache: LedgerCache, *, prepare_sample: bool = True
    ) -> None:
        self.real_config = real_config
        self.real_cache = real_cache
        self._cond = threading.Condition()
        self._mode = read_active_mode(real_config)
        self._generation = 0
        self._active = {"real": 0, "sample": 0}
        self._switching = False
        self._sample_cache: LedgerCache | None = None
        if self._mode == "sample" and prepare_sample:
            try:
                ensure_sample_database(real_config)
            except Exception:
                log.exception("Could not prepare sample data; switching back to real data")
                write_active_mode(real_config, "real")
                self._mode = "real"

    def current_mode(self) -> str:
        with self._cond:
            return self._mode

    def current_generation(self) -> int:
        with self._cond:
            return self._generation

    def _cache_for(self, mode: str) -> LedgerCache:
        if mode != "sample":
            return self.real_cache
        if self._sample_cache is None:
            self._sample_cache = LedgerCache(sample_config(self.real_config).db_path)
        return self._sample_cache

    def current_config(self) -> Config:
        with self._cond:
            return sample_config(self.real_config) if self._mode == "sample" else self.real_config

    def current_cache(self) -> LedgerCache:
        with self._cond:
            return self._cache_for(self._mode)

    def pin(self) -> DataContext:
        with self._cond:
            mode = self._mode
            cfg = sample_config(self.real_config) if mode == "sample" else self.real_config
            cache = self._cache_for(mode)
            self._active[mode] += 1
            return DataContext(mode, cfg, cache, self._generation)

    def unpin(self, ctx: DataContext) -> None:
        with self._cond:
            self._active[ctx.mode] = max(0, self._active[ctx.mode] - 1)
            self._cond.notify_all()

    def enter_sample(self) -> str:
        with self._cond:
            while self._switching:
                self._cond.wait()
            if self._mode == "sample":
                return "sample"
            self._switching = True
        try:
            ensure_sample_database(self.real_config, fresh=True)
            with self._cond:
                write_active_mode(self.real_config, "sample")
                self._mode = "sample"
                self._generation += 1
                self._sample_cache = LedgerCache(
                    sample_config(self.real_config).db_path
                )
            return "sample"
        finally:
            with self._cond:
                self._switching = False
                self._cond.notify_all()

    def leave_sample(self) -> str:
        with self._cond:
            while self._switching:
                self._cond.wait()
            if self._mode != "sample":
                return "real"
            self._switching = True
            try:
                # New requests see real data immediately; existing sample requests keep their pin.
                write_active_mode(self.real_config, "real")
                self._mode = "real"
                self._generation += 1
                self._cond.notify_all()
                while self._active["sample"] > 0:
                    self._cond.wait()
                cache = self._sample_cache
                self._sample_cache = None
            except Exception:
                with self._cond:
                    self._switching = False
                    self._cond.notify_all()
                raise
        try:
            if cache is not None:
                cache.close()
            drop_sample_database(self.real_config)
            return "real"
        finally:
            with self._cond:
                self._switching = False
                self._cond.notify_all()

    def close(self) -> None:
        with self._cond:
            cache = self._sample_cache
            self._sample_cache = None
        if cache is not None:
            cache.close()
