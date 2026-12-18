"""Complete encrypted backup and restore (issue #33).

One file holds the SQLite database (copied with SQLite's online backup API into memory), the
32-byte master key, `config.toml` and every raw statement under `imports/`. It is protected by a
passphrase: scrypt derives a 256-bit key from the passphrase and salt, and the payload is written
as authenticated AES-GCM chunks whose AAD binds the header, chunk number and final marker, so a
wrong passphrase, a changed byte, a reordered chunk or a cut-off file is refused with a clear
message. Nothing plaintext is written to disk while making the file: the database copy, archive and
master key stay in memory until encrypted.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import sqlite3
import struct
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from chavanni.core.clock import now_ist
from chavanni.core.config import Config
from chavanni.core.db.backup import BackupError, fsync_dir, integrity_problems, run_backup
from chavanni.core.db.connect import SCHEMA_VERSION, connect_rw
from chavanni.core.db.migrate import MigrationError, migrate
from chavanni.core.db.restore import (
    RestoreError,
    _finish_running_jobs,
    _inspect,
    _install,
    _save_current,
    database_access_lock,
)
from chavanni.core.permissions import (
    PRIVATE_FILE_MODE,
    ensure_private_dir,
    harden_permissions,
    private_file,
)
from chavanni.core.secrets import load_master_key, master_key_path

FULL_BACKUP_MAGIC = b"CHAVANNI-ENC-V1\n"
FULL_BACKUP_FORMAT = "chavanni-full-backup"
FULL_BACKUP_FORMAT_VERSION = 1
FULL_BACKUP_EXTENSION = ".chavanni-backup"
MIN_PASSPHRASE_LENGTH = 12
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
CHUNK_SIZE = 64 * 1024
_VERIFIER_BYTES = 32
_FIXED_HEADER = struct.Struct(">16sIIII")  # salt, n, r, p, chunk_size
_FIXED_HEADER_SIZE = len(FULL_BACKUP_MAGIC) + _FIXED_HEADER.size + _VERIFIER_BYTES
_RECORD_HEADER = struct.Struct(">BQI")  # kind (0 data, 1 end), index, ciphertext length
_SAFE_STATEMENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MAX_TAR_PAYLOAD_BYTES = 2 * 1024 * 1024 * 1024


class PassphraseError(ValueError):
    """The passphrase is missing or too short (never includes the passphrase itself)."""


@dataclass(frozen=True, slots=True)
class FullRestoreResult:
    source: Path
    source_version: int
    restored_version: int
    saved_current: Path | None
    saved_current_verified: bool
    master_key_restored: bool
    statements_restored: int
    config_restored: bool
    saved_master_key: Path | None
    saved_config: Path | None


@dataclass(frozen=True, slots=True)
class FullBackupContents:
    manifest: dict[str, object]
    db_bytes: bytes
    master_key: bytes | None
    config_toml: bytes | None
    imports: dict[str, bytes]


def check_passphrase(passphrase: str) -> None:
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE_LENGTH:
        raise PassphraseError(
            f"The passphrase must be at least {MIN_PASSPHRASE_LENGTH} characters long."
        )


def is_encrypted_full_backup_bytes(data: bytes) -> bool:
    return data.startswith(FULL_BACKUP_MAGIC)


def is_encrypted_full_backup_file(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(len(FULL_BACKUP_MAGIC)) == FULL_BACKUP_MAGIC
    except OSError:
        return False


def _derive_key(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    kdf = Scrypt(salt=salt, length=32, n=n, r=r, p=p)
    return kdf.derive(passphrase.encode("utf-8"))


def _header_prefix(salt: bytes, n: int, r: int, p: int, chunk_size: int) -> bytes:
    return FULL_BACKUP_MAGIC + _FIXED_HEADER.pack(salt, n, r, p, chunk_size)


def _make_header(passphrase: str) -> tuple[bytes, bytes]:
    salt = os.urandom(SALT_BYTES)
    prefix = _header_prefix(salt, SCRYPT_N, SCRYPT_R, SCRYPT_P, CHUNK_SIZE)
    key = _derive_key(passphrase, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    verifier = hmac.new(key, prefix, hashlib.sha256).digest()
    return prefix + verifier, key


def _write_record(fh: io.BufferedIOBase, key: bytes, header: bytes, kind: int, index: int, plaintext: bytes) -> None:
    nonce = os.urandom(12)
    aad = header + struct.pack(">BQ", kind, index)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
    fh.write(_RECORD_HEADER.pack(kind, index, len(ciphertext)))
    fh.write(nonce)
    fh.write(ciphertext)


def encrypt_payload(payload: bytes, passphrase: str) -> bytes:
    check_passphrase(passphrase)
    header, key = _make_header(passphrase)
    out = io.BytesIO()
    out.write(header)
    index = 0
    for offset in range(0, len(payload), CHUNK_SIZE):
        chunk = payload[offset : offset + CHUNK_SIZE]
        _write_record(out, key, header, 0, index, chunk)
        index += 1
    _write_record(out, key, header, 1, index, b"")
    return out.getvalue()


def decrypt_payload(data: bytes, passphrase: str) -> bytes:
    """Verify and decrypt a complete encrypted backup, or raise RestoreError explaining why."""
    if not data.startswith(FULL_BACKUP_MAGIC):
        raise RestoreError("This file is not a Chavanni encrypted full backup. Nothing was changed.")
    if len(data) < _FIXED_HEADER_SIZE:
        raise RestoreError(
            "The backup file is cut off (incomplete) before its header ends. Nothing was changed."
        )
    prefix_end = len(FULL_BACKUP_MAGIC) + _FIXED_HEADER.size
    salt, n, r, p, chunk_size = _FIXED_HEADER.unpack_from(data, len(FULL_BACKUP_MAGIC))
    if not (1024 <= n <= 2**20 and n & (n - 1) == 0 and 1 <= r <= 32 and 1 <= p <= 16):
        raise RestoreError("The backup file header is damaged. Nothing was changed.")
    if not (1 <= chunk_size <= 1024 * 1024):
        raise RestoreError("The backup file header is damaged. Nothing was changed.")
    header = data[: _FIXED_HEADER_SIZE]
    verifier = header[prefix_end:]
    try:
        key = _derive_key(passphrase, salt, n, r, p)
    except (ValueError, MemoryError) as exc:
        raise RestoreError("The backup file header is damaged. Nothing was changed.") from exc
    expected_verifier = hmac.new(key, header[:prefix_end], hashlib.sha256).digest()
    if not hmac.compare_digest(expected_verifier, verifier):
        raise RestoreError(
            "Wrong passphrase, or the backup file header has been changed. Nothing was changed."
        )
    aes = AESGCM(key)
    pos = _FIXED_HEADER_SIZE
    expected_index = 0
    chunks: list[bytes] = []
    ended = False
    total = 0
    while pos < len(data):
        if pos + _RECORD_HEADER.size > len(data):
            raise RestoreError(
                "The backup file is cut off (incomplete) in the middle of a record. Nothing was changed."
            )
        kind, index, length = _RECORD_HEADER.unpack_from(data, pos)
        pos += _RECORD_HEADER.size
        if index != expected_index:
            raise RestoreError(
                "The backup file is damaged: chunks are out of order or missing. Nothing was changed."
            )
        if kind not in (0, 1):
            raise RestoreError(
                "The backup file is damaged: an unknown chunk type was found. Nothing was changed."
            )
        max_length = (chunk_size + 16) if kind == 0 else 16
        if length > max_length:
            raise RestoreError(
                "The backup file is damaged: a chunk has an impossible length. Nothing was changed."
            )
        if pos + 12 + length > len(data):
            raise RestoreError(
                "The backup file is cut off (incomplete) in the middle of a chunk. Nothing was changed."
            )
        nonce = data[pos : pos + 12]
        pos += 12
        ciphertext = data[pos : pos + length]
        pos += length
        aad = header + struct.pack(">BQ", kind, index)
        try:
            plaintext = aes.decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise RestoreError(
                "The backup file is damaged: a chunk failed its authentication check. Nothing was changed."
            ) from exc
        if kind == 1:
            if plaintext != b"":
                raise RestoreError(
                    "The backup file is damaged: the end marker is wrong. Nothing was changed."
                )
            ended = True
            expected_index += 1
            break
        total += len(plaintext)
        if total > MAX_TAR_PAYLOAD_BYTES:
            raise RestoreError(
                "The backup file is too large to restore safely. Nothing was changed."
            )
        chunks.append(plaintext)
        expected_index += 1
    if not ended:
        raise RestoreError(
            "The backup file is cut off (incomplete) before its end marker. Nothing was changed."
        )
    if pos != len(data):
        raise RestoreError(
            "The backup file is damaged: unexpected data after the end marker. Nothing was changed."
        )
    return b"".join(chunks)


def _read_master_key_for_backup(config: Config, conn: sqlite3.Connection) -> bytes | None:
    key_path = master_key_path(config)
    if key_path.exists():
        return load_master_key(config)
    secret_count = int(conn.execute("SELECT count(*) FROM secrets").fetchone()[0])
    if secret_count:
        raise BackupError(
            f"Master key not found at {key_path}, but the database has {secret_count} encrypted "
            "secret(s). A complete backup needs the master key; restore or create it first."
        )
    return None


def build_full_backup_payload(config: Config, conn: sqlite3.Connection) -> bytes:
    """Assemble the unencrypted tar payload in memory (never written to disk)."""
    mem = sqlite3.connect(":memory:")
    try:
        run_backup(conn, mem)
        problems = integrity_problems(mem)
        if problems:
            raise BackupError(f"Database integrity_check failed while backing up: {'; '.join(problems)}")
        db_bytes = bytes(mem.serialize())
    finally:
        mem.close()
    master_key = _read_master_key_for_backup(config, conn)
    config_bytes: bytes | None = None
    config_file = config.config_dir / "config.toml"
    if config_file.is_file() and not config_file.is_symlink():
        config_bytes = config_file.read_bytes()
    imports: dict[str, bytes] = {}
    if config.imports_dir.is_dir():
        for path in sorted(config.imports_dir.iterdir(), key=lambda p: p.name):
            if path.is_file() and not path.is_symlink():
                imports[path.name] = path.read_bytes()
    manifest: dict[str, object] = {
        "format": FULL_BACKUP_FORMAT,
        "format_version": FULL_BACKUP_FORMAT_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "schema_version": int(conn.execute("PRAGMA user_version").fetchone()[0]),
        "includes_master_key": master_key is not None,
        "includes_config": config_bytes is not None,
        "imports": sorted(imports),
    }
    entries: list[tuple[str, bytes]] = [
        ("manifest.json", json.dumps(manifest, sort_keys=True).encode("utf-8")),
        ("chavanni.db", db_bytes),
    ]
    if master_key is not None:
        entries.append(("master.key", master_key))
    if config_bytes is not None:
        entries.append(("config.toml", config_bytes))
    for name, content in imports.items():
        entries.append((f"imports/{name}", content))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, content in entries:
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            info.mode = PRIVATE_FILE_MODE
            info.mtime = 0
            tf.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def create_full_backup_bytes(config: Config, conn: sqlite3.Connection, passphrase: str) -> bytes:
    """Build and encrypt a complete backup in memory."""
    check_passphrase(passphrase)
    payload = build_full_backup_payload(config, conn)
    return encrypt_payload(payload, passphrase)


def create_full_backup_file(
    config: Config, conn: sqlite3.Connection, passphrase: str, destination: Path
) -> int:
    """Write an encrypted full backup atomically with 0600 permissions; returns its byte size."""
    check_passphrase(passphrase)
    encrypted = create_full_backup_bytes(config, conn, passphrase)
    destination = destination.expanduser()
    if destination.exists() and destination.is_dir():
        raise BackupError(f"{destination} is a folder; choose a file path for the encrypted backup.")
    parent = destination.parent
    if not parent.is_dir():
        raise BackupError(f"The folder {parent} does not exist. Create it and try again.")
    fd, tmp_name = tempfile.mkstemp(dir=parent, prefix=f".{destination.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(encrypted)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, PRIVATE_FILE_MODE)
        os.replace(tmp, destination)
        fsync_dir(parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return len(encrypted)


def parse_full_backup_payload(payload: bytes) -> FullBackupContents:
    """Validate the decrypted tar payload before any data is written into place."""
    try:
        tf = tarfile.open(fileobj=io.BytesIO(payload), mode="r:")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise RestoreError(
            f"The backup payload is damaged and could not be opened ({exc}). Nothing was changed."
        ) from exc
    entries: dict[str, bytes] = {}
    try:
        with tf:
            for member in tf.getmembers():
                if not member.isfile():
                    raise RestoreError(
                        "The backup file contains an entry that is not a regular file. Nothing was changed."
                    )
                name = member.name
                if name in ("manifest.json", "chavanni.db", "master.key", "config.toml"):
                    pass
                elif name.startswith("imports/"):
                    base = name[len("imports/") :]
                    if (
                        not base
                        or "/" in base
                        or "\\" in base
                        or base in (".", "..")
                        or not _SAFE_STATEMENT_NAME.match(base)
                    ):
                        raise RestoreError(
                            "The backup file contains an unsafe statement name and was refused. "
                            "Nothing was changed."
                        )
                else:
                    raise RestoreError(
                        "The backup file contains an unexpected entry and was refused. Nothing was changed."
                    )
                if name in entries:
                    raise RestoreError(
                        "The backup file contains duplicate entries and was refused. Nothing was changed."
                    )
                if member.size < 0 or member.size > MAX_TAR_PAYLOAD_BYTES:
                    raise RestoreError(
                        "The backup file contains an entry that is too large. Nothing was changed."
                    )
                fh = tf.extractfile(member)
                if fh is None:
                    raise RestoreError(
                        "The backup file contains an unreadable entry. Nothing was changed."
                    )
                entries[name] = fh.read(member.size + 1)
                if len(entries[name]) != member.size:
                    raise RestoreError(
                        "The backup file is damaged: an entry is incomplete. Nothing was changed."
                    )
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise RestoreError(
            f"The backup payload is damaged ({exc}). Nothing was changed."
        ) from exc
    if "manifest.json" not in entries or "chavanni.db" not in entries:
        raise RestoreError(
            "The backup file is missing its manifest or database. Nothing was changed."
        )
    try:
        manifest = json.loads(entries.pop("manifest.json").decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RestoreError("The backup manifest is damaged. Nothing was changed.") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("format") != FULL_BACKUP_FORMAT
        or manifest.get("format_version") != FULL_BACKUP_FORMAT_VERSION
    ):
        raise RestoreError(
            "This is not a Chavanni full backup this version can restore (unknown format or "
            "version). Nothing was changed."
        )
    db_bytes = entries.pop("chavanni.db")
    master_key = entries.pop("master.key", None)
    if master_key is not None and len(master_key) != 32:
        raise RestoreError(
            "The backup file's master key is damaged (it must be 32 bytes). Nothing was changed."
        )
    config_toml = entries.pop("config.toml", None)
    imports = {name[len("imports/") :]: content for name, content in entries.items()}
    return FullBackupContents(
        manifest=manifest,
        db_bytes=db_bytes,
        master_key=master_key,
        config_toml=config_toml,
        imports=imports,
    )


def _existing_data_present(config: Config) -> bool:
    if config.db_path.exists() and config.db_path.stat().st_size > 0:
        return True
    if master_key_path(config).exists():
        return True
    if (config.config_dir / "config.toml").exists():
        return True
    try:
        if config.imports_dir.is_dir() and any(config.imports_dir.iterdir()):
            return True
    except OSError:
        return True
    return False


def _save_old_small_file(path: Path, stamp: str) -> Path | None:
    if not path.is_file():
        return None
    candidate = path.with_name(f"{path.name}.pre-restore-{stamp}")
    n = 1
    while candidate.exists():
        n += 1
        candidate = path.with_name(f"{path.name}.pre-restore-{stamp}-{n}")
    candidate.write_bytes(path.read_bytes())
    os.chmod(candidate, PRIVATE_FILE_MODE)
    private_file(candidate)
    return candidate


def _write_private_atomic(path: Path, content: bytes) -> None:
    ensure_private_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, PRIVATE_FILE_MODE)
        os.replace(tmp, path)
        fsync_dir(path.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def restore_full_backup(
    config: Config,
    source: Path,
    passphrase: str,
    *,
    allow_overwrite: bool = False,
) -> FullRestoreResult:
    """Restore database, master key, config and raw statements from an encrypted backup.

    Everything is decrypted and checked in a private temporary folder before anything in the data
    or config folder is touched. Existing data is refused unless `allow_overwrite` is set, and then
    the live database is saved to `backups/pre-restore/` (and the old key/config are kept beside
    it) before replacement.
    """
    source = source.expanduser()
    if not source.is_file():
        raise RestoreError(f"Backup file not found: {source}. Nothing was changed.")
    try:
        encrypted = source.read_bytes()
    except OSError as exc:
        raise RestoreError(f"Could not read {source} ({exc}). Nothing was changed.") from exc
    payload = decrypt_payload(encrypted, passphrase)
    contents = parse_full_backup_payload(payload)
    if not contents.db_bytes:
        raise RestoreError("The backup file's database is empty. Nothing was changed.")
    with tempfile.TemporaryDirectory(prefix="chavanni-full-restore-") as tmp:
        staged = Path(tmp) / "staged.db"
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE)
        try:
            os.write(fd, contents.db_bytes)
        finally:
            os.close(fd)
        source_version = _inspect(staged, source)
        if source_version < SCHEMA_VERSION:
            try:
                migrate(staged, backup=False, report_path=config.db_path)
            except MigrationError as exc:
                raise RestoreError(
                    f"{source} has schema version {source_version} and could not be upgraded: {exc} "
                    "Nothing was changed."
                ) from exc
        mem = sqlite3.connect(str(staged))
        try:
            secret_count = int(mem.execute("SELECT count(*) FROM secrets").fetchone()[0])
        finally:
            mem.close()
        if secret_count and contents.master_key is None:
            raise RestoreError(
                "The backup contains encrypted secrets but no master key, so they could not be read. "
                "Nothing was changed."
            )
        if _existing_data_present(config) and not allow_overwrite:
            raise RestoreError(
                f"Existing Chavanni data was found in {config.data_dir} or {config.config_dir}. "
                "Refusing to overwrite it without --yes. Nothing was changed."
            )
        config.ensure_dirs()
        with database_access_lock(config, exclusive=True):
            if _existing_data_present(config) and not allow_overwrite:
                raise RestoreError(
                    f"Existing Chavanni data was found in {config.data_dir} or {config.config_dir}. "
                    "Refusing to overwrite it without --yes. Nothing was changed."
                )
            stamp = now_ist().strftime("%Y%m%dT%H%M%S")
            saved_key = _save_old_small_file(master_key_path(config), stamp)
            saved_config = _save_old_small_file(config.config_dir / "config.toml", stamp)
            old_key_bytes = (
                master_key_path(config).read_bytes() if master_key_path(config).is_file() else None
            )
            old_config_bytes = (
                (config.config_dir / "config.toml").read_bytes()
                if (config.config_dir / "config.toml").is_file()
                else None
            )
            try:
                if contents.master_key is not None:
                    _write_private_atomic(master_key_path(config), contents.master_key)
                if contents.config_toml is not None:
                    _write_private_atomic(config.config_dir / "config.toml", contents.config_toml)
                ensure_private_dir(config.imports_dir)
                for name, content in contents.imports.items():
                    _write_private_atomic(config.imports_dir / name, content)
                harden_permissions(config.imports_dir)
                _finish_running_jobs(staged)
                saved_current, verified = _save_current(config)
                _install(
                    staged,
                    config.db_path,
                    live_existed=saved_current is not None,
                    live_damaged=saved_current is not None and not verified,
                )
                config.tighten_permissions()
                conn = connect_rw(config.db_path)
                try:
                    problems = integrity_problems(conn)
                    restored_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                finally:
                    conn.close()
                if problems:
                    raise RestoreError(
                        f"The restored database failed its integrity check: {'; '.join(problems)}. "
                        f"The database as it was before the restore is saved at {saved_current}."
                    )
            except RestoreError:
                # Put the old master key/config back if the database install failed before changing it.
                try:
                    key_path = master_key_path(config)
                    if old_key_bytes is not None:
                        _write_private_atomic(key_path, old_key_bytes)
                    elif contents.master_key is not None:
                        key_path.unlink(missing_ok=True)
                    cfg_path = config.config_dir / "config.toml"
                    if old_config_bytes is not None:
                        _write_private_atomic(cfg_path, old_config_bytes)
                    elif contents.config_toml is not None:
                        cfg_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            except (OSError, BackupError, sqlite3.Error) as exc:
                raise RestoreError(
                    f"Could not restore the full backup ({exc}). Nothing was changed."
                ) from exc
    return FullRestoreResult(
        source=source,
        source_version=source_version,
        restored_version=restored_version,
        saved_current=saved_current,
        saved_current_verified=verified,
        master_key_restored=contents.master_key is not None,
        statements_restored=len(contents.imports),
        config_restored=contents.config_toml is not None,
        saved_master_key=saved_key,
        saved_config=saved_config,
    )

__all__ = [
    "CHUNK_SIZE",
    "FULL_BACKUP_EXTENSION",
    "FULL_BACKUP_FORMAT",
    "FULL_BACKUP_FORMAT_VERSION",
    "FULL_BACKUP_MAGIC",
    "MIN_PASSPHRASE_LENGTH",
    "FullBackupContents",
    "FullRestoreResult",
    "PassphraseError",
    "build_full_backup_payload",
    "check_passphrase",
    "create_full_backup_bytes",
    "create_full_backup_file",
    "decrypt_payload",
    "encrypt_payload",
    "is_encrypted_full_backup_bytes",
    "is_encrypted_full_backup_file",
    "parse_full_backup_payload",
    "restore_full_backup",
]
