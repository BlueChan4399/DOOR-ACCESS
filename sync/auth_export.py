"""Export board authentication records for the restricted auth-only channel."""
import argparse
import json
import math
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / ".local/board/access.sqlite3"


def export_snapshot(path=DB, clock=time.time):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN")
        exported_at = clock()
        rows = db.execute("""
            SELECT username, password_hash, role, scope, email,
                   scope_buildings, scope_departments, scope_classes, enabled
            FROM accounts
            ORDER BY username
        """).fetchall()
        return {
            "version": 1,
            "exported_at": exported_at,
            "accounts": [dict(row) for row in rows],
        }
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB)
    args = parser.parse_args()
    print(json.dumps(export_snapshot(args.db), ensure_ascii=False))
