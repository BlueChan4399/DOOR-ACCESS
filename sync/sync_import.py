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
BASE_FIELDS = {
    "students": {"id", "name", "building", "room", "department", "class_name", "enabled"},
    "accounts": {"username", "role", "scope", "email", "scope_buildings",
                 "scope_departments", "scope_classes"},
    "registrations": {"id", "student_id", "night", "method", "kind", "created_at"},
    "events": {"id", "at", "night", "kind", "student_id", "cycle_id", "anomaly", "resolved_at"},
    "commands": {"id", "student_id", "auth_event_id", "registration_id", "method", "status",
                 "created_at", "expires_at", "passage_id"},
}
ACCOUNT_FIELDS = BASE_FIELDS["accounts"] | {"enabled"}
FIELDS = {
    **BASE_FIELDS,
    "accounts": ACCOUNT_FIELDS,
    "student_status": {"student_id", "face_enrolled", "rfid_bound"},
}
V2_FIELDS = set(BASE_FIELDS)


def validate_snapshot(data, now):
    if not isinstance(data, dict) or data.get("version") not in (1, 2, 3):
        raise ValueError("Unsupported version")
    names = ({"students", "accounts", "registrations"} if data["version"] == 1
             else V2_FIELDS if data["version"] == 2 else set(FIELDS))
    if set(data) != {"version", "exported_at", *names}:
        raise ValueError("Unexpected snapshot fields")
    exported_at = float(data["exported_at"])
    if not math.isfinite(exported_at) or not 0 < exported_at <= now + 300:
        raise ValueError("Invalid export time")
    for name, fields in FIELDS.items():
        if name not in names:
            continue
        rows = data[name]
        valid_rows = (lambda row: isinstance(row, dict) and
                      (set(row) == BASE_FIELDS["accounts"] or set(row) == ACCOUNT_FIELDS)) \
            if name == "accounts" else lambda row: isinstance(row, dict) and set(row) == fields
        if not isinstance(rows, list) or any(not valid_rows(row) for row in rows):
            raise ValueError("Invalid snapshot fields")
    for student in data["students"]:
        if (not all(isinstance(student[key], str) for key in FIELDS["students"] - {"enabled"})
                or not student["id"] or student["enabled"] not in (0, 1)):
            raise ValueError("Invalid student")
    for account in data["accounts"]:
        if not all(isinstance(account[key], str) for key in BASE_FIELDS["accounts"]) or not account["username"]:
            raise ValueError("Invalid account")
        if "enabled" in account and account["enabled"] not in (0, 1):
            raise ValueError("Invalid account status")
        if account["role"] not in ("admin", "manager", "counselor"):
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
    if data["version"] >= 2:
        for row in data["events"]:
            if (not isinstance(row["id"], int) or not isinstance(row["night"], str)
                    or row["anomaly"] not in (0, 1) or not math.isfinite(float(row["at"]))):
                raise ValueError("Invalid event")
        statuses = {"queued", "running", "completed", "covered", "expired", "rejected", "fault", "unknown"}
        for row in data["commands"]:
            if (not isinstance(row["id"], int) or row["status"] not in statuses
                    or not math.isfinite(float(row["created_at"]))
                    or not math.isfinite(float(row["expires_at"]))):
                raise ValueError("Invalid command")
    if data["version"] == 3:
        for row in data["student_status"]:
            if (row["face_enrolled"] not in (0, 1)
                    or row["rfid_bound"] not in (0, 1)):
                raise ValueError("Invalid student status")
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
        db.execute("""
            CREATE TABLE IF NOT EXISTS sync_student_status (
                student_id TEXT PRIMARY KEY REFERENCES students(id) ON DELETE CASCADE,
                face_enrolled INTEGER NOT NULL CHECK(face_enrolled IN (0, 1)),
                rfid_bound INTEGER NOT NULL CHECK(rfid_bound IN (0, 1))
            )
        """)
        for table in ("face_samples",):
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

        complete = data["version"] >= 2
        status_complete = data["version"] >= 3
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
        db.execute("DELETE FROM commands")
        db.execute("DELETE FROM events")
        db.execute("DELETE FROM cycles")
        db.execute("DELETE FROM registrations")
        db.execute("DELETE FROM students")
        db.execute("DELETE FROM sync_student_status")
        if status_complete:
            db.execute("DELETE FROM accounts")
        else:
            db.execute("DELETE FROM accounts WHERE role = 'counselor'")
        accounts = [dict(row, enabled=row.get("enabled", 1)) for row in data["accounts"]]
        db.executemany("""
            INSERT INTO students (id, name, building, room, department, class_name, enabled)
            VALUES (:id, :name, :building, :room, :department, :class_name, :enabled)
        """, data["students"])
        db.executemany("""
            INSERT INTO accounts (username, password_hash, role, scope, email,
                                  scope_buildings, scope_departments, scope_classes, enabled)
            VALUES (:username, '!', :role, :scope, :email,
                    :scope_buildings, :scope_departments, :scope_classes, :enabled)
        """, accounts)
        db.executemany("""
            INSERT INTO registrations (id, student_id, night, note, method, kind, created_at)
            VALUES (:id, :student_id, :night, '', :method, :kind, :created_at)
        """, data["registrations"])
        if status_complete:
            db.executemany("""
                INSERT INTO sync_student_status(student_id, face_enrolled, rfid_bound)
                VALUES (:student_id, :face_enrolled, :rfid_bound)
            """, data["student_status"])
        if complete:
            db.executemany("""
                INSERT INTO events (id, at, night, kind, student_id, cycle_id, detail, anomaly, resolved_at, resolution)
                VALUES (:id, :at, :night, :kind, :student_id, NULL, '', :anomaly, :resolved_at, '')
            """, data["events"])
            db.executemany("""
                INSERT INTO commands (id, student_id, auth_event_id, registration_id, method, status,
                                      detail, created_at, expires_at, accepted_at, cycle_id, confirmed_at,
                                      finished_at, permit_until, passage_id)
                VALUES (:id, :student_id, :auth_event_id, :registration_id, :method, :status,
                        '', :created_at, :expires_at, NULL, NULL, NULL, NULL, NULL, :passage_id)
            """, data["commands"])
        db.executemany("""
            INSERT INTO metadata(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, [("mail_sync_exported_at", str(exported_at)), ("mail_sync_received_at", str(clock())),
               ("mail_sync_hardware", "1" if complete else "0"),
               ("mail_sync_student_status", "1" if status_complete else "0")])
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
    for name in ("students", "accounts", "student_status", "registrations", "events", "commands"):
        if name in data:
            print(name + ":", len(data[name]))


if __name__ == "__main__":
    main()
