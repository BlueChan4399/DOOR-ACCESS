"""Import the existing v1 mail snapshot into the cloud business database."""
import argparse
import json
import math
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / ".local/mail-server/access.sqlite3"
MAX_BYTES = 10 * 1024 * 1024
FIELDS = {
    "students": {"id", "name", "building", "room", "department", "class_name", "enabled"},
    "accounts": {"username", "role", "scope", "email", "scope_buildings",
                 "scope_departments", "scope_classes"},
    "registrations": {"id", "student_id", "night", "method", "kind", "created_at"},
}


def validate_snapshot(data, now):
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Unsupported version")
    if set(data) != {"version", "exported_at", *FIELDS}:
        raise ValueError("Unexpected snapshot fields")
    exported_at = float(data["exported_at"])
    if not math.isfinite(exported_at) or not 0 < exported_at <= now + 300:
        raise ValueError("Invalid export time")
    for name, fields in FIELDS.items():
        rows = data[name]
        if not isinstance(rows, list) or any(not isinstance(row, dict) or set(row) != fields
                                             for row in rows):
            raise ValueError("Invalid snapshot fields")
    for student in data["students"]:
        if (not all(isinstance(student[key], str) for key in FIELDS["students"] - {"enabled"})
                or not student["id"] or student["enabled"] not in (0, 1)):
            raise ValueError("Invalid student")
    for account in data["accounts"]:
        if not all(isinstance(account[key], str) for key in FIELDS["accounts"]) or not account["username"]:
            raise ValueError("Invalid account")
        if account["role"] != "counselor":
            raise ValueError("Invalid account role")
        for key in ("scope_buildings", "scope_departments", "scope_classes"):
            scope = json.loads(account[key])
            if not isinstance(scope, list) or not all(isinstance(item, str) and item.strip() for item in scope):
                raise ValueError("Invalid account scope")
    for row in data["registrations"]:
        if (not isinstance(row["id"], int) or not isinstance(row["student_id"], str)
                or not row["student_id"] or date.fromisoformat(row["night"]).isoformat() != row["night"]):
            raise ValueError("Invalid registration")
        if row["method"] not in ("face", "rfid", "staff", "demo_face") or row["kind"] not in ("auto", "manual"):
            raise ValueError("Invalid registration")
        if not math.isfinite(float(row["created_at"])):
            raise ValueError("Invalid registration time")
    return exported_at


def import_snapshot(path, data, clock=time.time):
    now = clock()
    exported_at = validate_snapshot(data, now)
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=rw", uri=True, timeout=30)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
            raise ValueError("Mail database must be initialized in WAL mode")
        db.execute("BEGIN IMMEDIATE")
        mode = db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()
        if not mode or mode[0] != "board":
            raise ValueError("Not an initialized mail database")
        for table in ("face_samples", "commands", "events", "cycles"):
            if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise ValueError("Not a mail-only database")
        if db.execute("SELECT 1 FROM students WHERE card IS NOT NULL LIMIT 1").fetchone():
            raise ValueError("Not a mail-only database")
        old = db.execute("SELECT value FROM metadata WHERE key='mail_sync_exported_at'").fetchone()
        if old:
            if exported_at < float(old[0]):
                raise ValueError("Outdated snapshot")
            if exported_at == float(old[0]):
                db.rollback()
                return False

        # Board records are append-only (students can be disabled). A reset or
        # incomplete source database must never erase the last working mirror.
        incoming_students = {row["id"] for row in data["students"]}
        incoming_nights = {(row["student_id"], row["night"]) for row in data["registrations"]}
        existing_students = {row[0] for row in db.execute("SELECT id FROM students")}
        existing_nights = set(db.execute("SELECT student_id, night FROM registrations"))
        if existing_students - incoming_students or existing_nights - incoming_nights:
            raise ValueError("Snapshot would remove synchronized students or registration history")

        # The live mail DB has WAL enabled by Database.initialize.
        # All business data and both timestamps change in the same transaction.
        db.execute("DELETE FROM registrations")
        db.execute("DELETE FROM students")
        db.execute("DELETE FROM accounts WHERE role = 'counselor'")
        db.executemany("""
            INSERT INTO students (id, name, building, room, department, class_name, enabled)
            VALUES (:id, :name, :building, :room, :department, :class_name, :enabled)
        """, data["students"])
        db.executemany("""
            INSERT INTO accounts (username, password_hash, role, scope, email,
                                  scope_buildings, scope_departments, scope_classes)
            VALUES (:username, '!', :role, :scope, :email,
                    :scope_buildings, :scope_departments, :scope_classes)
        """, data["accounts"])
        db.executemany("""
            INSERT INTO registrations (id, student_id, night, note, method, kind, created_at)
            VALUES (:id, :student_id, :night, '', :method, :kind, :created_at)
        """, data["registrations"])
        db.executemany("""
            INSERT INTO metadata(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, [("mail_sync_exported_at", str(exported_at)), ("mail_sync_received_at", str(clock()))])
        db.commit()
        return True
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB)
    args = parser.parse_args()
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Payload too large")
    data = json.loads(raw)
    changed = import_snapshot(args.db, data)
    print("SYNC OK" if changed else "SYNC OK (already imported)")
    for name in FIELDS:
        print(name + ":", len(data[name]))


if __name__ == "__main__":
    main()
