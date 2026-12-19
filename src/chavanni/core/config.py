"""Configuration loader for Chavanni."""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

from chavanni.core.permissions import database_files, ensure_private_dir, harden_owned_paths

log = logging.getLogger(__name__)


class ConfigError(ValueError):
    """Raised when the configuration environment or config.toml is invalid or unreadable."""


def _env_dir(name: str, default: Path) -> Path:
    """Read a directory variable; an explicitly set but empty value is an error, not a fallback."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    if not raw.strip():
        raise ConfigError(
            f"{name} is set but empty or only whitespace. Set it to a folder path or unset it."
        )
    return Path(raw).expanduser()


DEFAULT_STALENESS_DAYS: dict[str, int] = {
    "cas_cams": 35,
    "cas_kfintech": 35,
    "zerodha_tradebook": 35,
    "cdsl_dpc9": 35,
    "chavanni_csv": 90,
    "amfi_nav": 3,
    "nse_bhavcopy": 4,
    "mf_portfolios": 40,
}


@dataclass(frozen=True, slots=True)
class Config:
    data_dir: Path
    config_dir: Path
    db_path: Path
    imports_dir: Path
    backups_dir: Path
    locks_dir: Path
    hostname: str = "localhost"
    rp_id: str = "localhost"
    rp_name: str = "Chavanni"
    allowed_origins: tuple[str, ...] = ("http://localhost:8765", "https://localhost")
    cookie_secure: bool = True
    staleness_days: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_STALENESS_DAYS))
    # True only for the derived Config that points at the disposable sample database.
    sample_mode: bool = False

    @classmethod
    def load_paths(
        cls,
        *,
        data_dir: Path | None = None,
        config_dir: Path | None = None,
    ) -> Config:
        """Resolve the data/config paths with defaults, without reading config.toml.

        Used before recovering an interrupted restore: the backup's config.toml may not be readable
        yet, and the undo itself only needs the paths.
        """
        resolved_data = (
            Path(data_dir).expanduser()
            if data_dir is not None
            else _env_dir("CHAVANNI_DATA_DIR", Path.home() / ".local" / "share" / "chavanni")
        )
        resolved_config = (
            Path(config_dir).expanduser()
            if config_dir is not None
            else _env_dir("CHAVANNI_CONFIG_DIR", Path.home() / ".config" / "chavanni")
        )
        return cls(
            data_dir=resolved_data,
            config_dir=resolved_config,
            db_path=resolved_data / "chavanni.db",
            imports_dir=resolved_data / "imports",
            backups_dir=resolved_data / "backups",
            locks_dir=resolved_data / "locks",
        )

    @classmethod
    def load(
        cls,
        *,
        data_dir: Path | None = None,
        config_dir: Path | None = None,
    ) -> Config:
        base = cls.load_paths(data_dir=data_dir, config_dir=config_dir)

        raw_cfg: dict = {}
        cfg_file = base.config_dir / "config.toml"
        if cfg_file.is_file():
            try:
                with cfg_file.open("rb") as fh:
                    raw_cfg = tomllib.load(fh)
            except (OSError, tomllib.TOMLDecodeError) as exc:
                raise ConfigError(
                    f"Could not read {cfg_file}: {exc}. Fix or remove that file, then try again."
                ) from exc

        web_cfg = raw_cfg.get("web", {})
        hostname = os.environ.get("CHAVANNI_HOSTNAME") or web_cfg.get("hostname", "localhost")
        rp_id = os.environ.get("CHAVANNI_RP_ID") or web_cfg.get("rp_id", hostname)
        rp_name = web_cfg.get("rp_name", "Chavanni")

        env_origin = os.environ.get("CHAVANNI_ORIGIN")
        origins_list = list(
            web_cfg.get(
                "allowed_origins",
                [
                    f"https://{hostname}",
                    f"http://{hostname}:8765",
                    "http://127.0.0.1:8765",
                    "http://localhost:8765",
                    "http://localhost:5173",
                ],
            )
        )
        if env_origin and env_origin not in origins_list:
            origins_list.append(env_origin)

        env_cookie_secure = os.environ.get("CHAVANNI_COOKIE_SECURE")
        if env_cookie_secure is not None:
            cookie_secure = env_cookie_secure.lower() not in ("0", "false", "no")
        else:
            cookie_secure = bool(web_cfg.get("cookie_secure", True))

        staleness = dict(DEFAULT_STALENESS_DAYS)
        staleness.update({str(k): int(v) for k, v in raw_cfg.get("staleness_days", {}).items()})

        return replace(
            base,
            hostname=hostname,
            rp_id=rp_id,
            rp_name=rp_name,
            allowed_origins=tuple(origins_list),
            cookie_secure=cookie_secure,
            staleness_days=staleness,
        )

    def ensure_dirs(self) -> list[str]:
        """Create the data and config folders as 0700 and clear group/other access on what is there.

        Files and folders found with wider modes (0644 / 0755: the database and its WAL files, raw
        statements, backups, lock files, `config.toml`) are fixed here, at every startup. Returns a
        warning for each path that could not be changed (they are also logged); never raises for that.
        """
        warnings: list[str] = []
        failed_dirs: set[Path] = set()
        for d in (self.data_dir, self.config_dir, self.imports_dir, self.backups_dir, self.locks_dir):
            try:
                ensure_private_dir(d)
            except OSError as exc:
                msg = (
                    f"Could not create or make {d} private ({exc.strerror or exc}). Other users on "
                    f"this machine may be able to read it. Fix it with: chmod 700 {d}"
                )
                warnings.append(msg)
                log.warning(msg)
                failed_dirs.add(d)
        warnings.extend(self._tighten_permissions(skip=failed_dirs))
        return warnings

    def tighten_permissions(self) -> list[str]:
        """Clear group/other access on the paths Chavanni owns, and only those.

        The data and config folders are tightened themselves, but their other contents are not
        touched: `CHAVANNI_CONFIG_DIR` may point at a shared folder. What is repaired is the database
        and its `-wal`/`-shm`/`-journal` files, `config.toml`, `master.key`, and the whole of
        `imports/`, `backups/` and `locks/`. Only group and other bits are cleared; a file the owner
        can execute stays executable. Returns one warning per path that could not be changed.
        """
        return self._tighten_permissions()

    def _tighten_permissions(self, *, skip: set[Path] | None = None) -> list[str]:
        return harden_owned_paths(
            dirs=[self.data_dir, self.config_dir],
            files=[*database_files(self.db_path), self.config_dir / "config.toml", self.config_dir / "master.key"],
            trees=[self.imports_dir, self.backups_dir, self.locks_dir],
            skip=tuple(skip or ()),
        )
