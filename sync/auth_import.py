"""Import a board authentication snapshot into the isolated cloud credentials database."""
import argparse
import json
import math
import sqlite3
import sys
import time
from pathlib import Path

MAX_BYTES = 512 * 1024
ROLES = {"admin", "manager", "counselor"}
FIELDS = {"username", "password_hash", "role", "scope", "email",
          "scope_buildings", "scope_departments", "scope_classes", "enabled"}


def auth_path(config_path):
    import tomllib
    config_path = Path(config_path).resolve()
    with config_path.open("rb") as handle:
        raw = tomllib.load(handle)
    return (config_path.parent / raw["web"]["auth_dir"]).resolve(), raw.get("auth_sync", {})


def validate_snapshot(data, now, max_age_hours):
    if not isinstance(data, dict) or data.get("version") != 1 or set(data) != {"version", "exported_at", "accounts"}:
        raise ValueError("Invalid auth snapshot")
    exported_at = float(data["exported_at"])
    if not math.isfinite(exported_at) or exported_at <= 0 or exported_at > now + 300:
        raise ValueError("Invalid auth export time")
    if now - exported_at > max_age_hours * 3600:
        raise ValueError("Expired auth snapshot")
    if not isinstance(data["accounts"], list):
        raise ValueError("Invalid auth accounts")
    seen = set()
    for account in data["accounts"]:
        if set(account) != FIELDS:
            raise ValueError("Invalid auth account fields")
        username = account["username"]
        if (not isinstance(username, str) or not username or username.lower() == "cloudadmin"
                or username in seen or account["role"] not in ROLES
                or account["enabled"] not in (0, 1)):
            raise ValueError("Invalid auth account")
        seen.add(username)
        if not isinstance(account["password_hash"], str) or not account["password_hash"]:
            raise ValueError("Invalid auth password hash")
        for key in ("scope", "email", "scope_buildings", "scope_departments", "scope_classes"):
            if not isinstance(account[key], str):
                raise ValueError("Invalid auth account value")
        for key in ("scope_buildings", "scope_departments", "scope_classes"):
            values = json.loads(account[key])
            if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
                raise ValueError("Invalid auth scope")
    return exported_at


def import_snapshot(path, data, clock=time.time, max_age_hours=72):
    now = clock()
    exported_at = validate_snapshot(data, now, max_age_hours)
    path = Path(path).resolve()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                username TEXT PRIMARY KEY COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin','manager','counselor')),
                scope TEXT NOT NULL DEFAULT '',
                email TEXT NOT NULL DEFAULT '',
                scope_buildings TEXT NOT NULL DEFAULT '[]',
                scope_departments TEXT NOT NULL DEFAULT '[]',
                scope_classes TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL DEFAULT 'cloud',
                enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1))
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS auth_sync_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(accounts)")}
        if "source" not in columns:
            db.execute("ALTER TABLE accounts ADD COLUMN source TEXT NOT NULL DEFAULT 'cloud'")
        if "enabled" not in columns:
            db.execute("ALTER TABLE accounts ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
        disabled = db.execute(
            "SELECT value FROM auth_sync_metadata WHERE key='auth_sync_disabled'"
        ).fetchone()
        if disabled and disabled[0] == "1":
            raise ValueError("Auth synchronization is disabled")
        old = db.execute(
            "SELECT value FROM auth_sync_metadata WHERE key='auth_exported_at'"
        ).fetchone()
        if old and exported_at <= float(old[0]):
            db.rollback()
            return False
        db.execute("DELETE FROM accounts WHERE source = 'board'")
        for account in data["accounts"]:
            existing = db.execute(
                "SELECT source FROM accounts WHERE username = ?", (account["username"],)
            ).fetchone()
            if existing and account["username"].lower() == "cloudadmin":
                raise ValueError("Board accounts cannot replace cloudadmin")
            if existing:
                db.execute("DELETE FROM accounts WHERE username = ?", (account["username"],))
        db.executemany("""
            INSERT INTO accounts(username, password_hash, role, scope, email,
                                 scope_buildings, scope_departments, scope_classes, source, enabled)
            VALUES (:username, :password_hash, :role, :scope, :email,
                    :scope_buildings, :scope_departments, :scope_classes, 'board', :enabled)
        """, data["accounts"])
        valid_until = exported_at + max_age_hours * 3600
        db.executemany("""
            INSERT INTO auth_sync_metadata(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, [("auth_exported_at", str(exported_at)),
               ("auth_received_at", str(now)),
               ("auth_valid_until", str(valid_until))])
        db.commit()
        return True
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default="config/cloud-admin.toml")
    parser.add_argument("--max-age-hours", type=float)
    args = parser.parse_args()
    auth_dir, settings = auth_path(args.config)
    if settings.get("enabled", True) is not True:
        raise ValueError("Auth synchronization is disabled by configuration")
    max_age = args.max_age_hours if args.max_age_hours is not None else float(settings.get("max_age_hours", 72))
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Auth payload too large")
    changed = import_snapshot(auth_dir / "credentials.sqlite3", json.loads(raw), max_age_hours=max_age)
    print("AUTH SYNC OK" if changed else "AUTH SYNC OK (already imported)")


if __name__ == "__main__":
    main()
