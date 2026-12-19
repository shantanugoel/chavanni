"""Commit the browser tests' made-up CSV into the temporary database without a price refresh."""

from __future__ import annotations

import sys
from pathlib import Path

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.ingest.pipeline import commit_import, preview_import


def main() -> None:
    csv_path = Path(sys.argv[1])
    cfg = Config.load()
    raw = csv_path.read_bytes()
    conn = connect_rw(cfg.db_path)
    try:
        preview = preview_import(conn, raw, csv_path.name)
        confirmations = {
            u.account_key: u.detected_pan
            for u in preview.unconfirmed_accounts
            if u.detected_pan and not u.is_secondary_joint_copy
        }
        result = commit_import(conn, cfg, preview, raw, pan_confirmations=confirmations)
        print(f"Committed import #{result.import_file_id}: inserted={result.inserted_events}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
