import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / ".local/mail-server/access.sqlite3"

raw = sys.stdin.buffer.read(10 * 1024 * 1024 + 1)

if len(raw) > 10 * 1024 * 1024:
    raise ValueError("Payload too large")

data = json.loads(raw)

if data["version"] != 1:
    raise ValueError("Unsupported version")

students = data["students"]
accounts = data["accounts"]
registrations = data["registrations"]
exported_at = float(data["exported_at"])

if not all(isinstance(x, list) for x in
           (students, accounts, registrations)):
    raise ValueError("Invalid snapshot")

if not 0 < exported_at <= time.time() + 300:
    raise ValueError("Invalid export time")

if any(a["role"] != "counselor" for a in accounts):
    raise ValueError("Invalid account role")

for a in accounts:
    for key in ("scope_buildings",
                "scope_departments", "scope_classes"):
        scope = json.loads(a[key])
        if not isinstance(scope, list) or not all(
            isinstance(v, str) for v in scope
        ):
            raise ValueError("Invalid account scope")

db = sqlite3.connect(
    DB.as_uri() + "?mode=rw",
    uri=True,
    timeout=30
)

try:
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("BEGIN IMMEDIATE")

    old = db.execute(
        "SELECT value FROM metadata WHERE key = ?",
        ("mail_sync_exported_at",)
    ).fetchone()

    if old and exported_at <= float(old[0]):
        raise ValueError("Outdated snapshot")

    # 确保这是专用邮件数据库，而非门禁业务库
    for table in ("face_samples", "commands",
                  "events", "cycles"):
        if db.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]:
            raise ValueError("Not a mail-only database")

    db.execute("DELETE FROM registrations")
    db.execute("DELETE FROM students")
    db.execute("DELETE FROM accounts WHERE role = 'counselor'")

    db.executemany("""
        INSERT INTO students
        (id, name, building, room, department,
         class_name, enabled)
        VALUES
        (:id, :name, :building, :room, :department,
         :class_name, :enabled)
    """, students)

    db.executemany("""
        INSERT INTO accounts
        (username, password_hash, role, scope, email,
         scope_buildings, scope_departments, scope_classes)
        VALUES
        (:username, '!', :role, :scope, :email,
         :scope_buildings, :scope_departments, :scope_classes)
    """, accounts)

    db.executemany("""
        INSERT INTO registrations
        (id, student_id, night, note,
         method, kind, created_at)
        VALUES
        (:id, :student_id, :night, '',
         :method, :kind, :created_at)
    """, registrations)

    db.execute("""
        INSERT INTO metadata(key, value)
        VALUES ('mail_sync_exported_at', ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
    """, (str(exported_at),))

    db.commit()

    print("SYNC OK")
    print("students:", len(students))
    print("accounts:", len(accounts))
    print("registrations:", len(registrations))

except Exception:
    db.rollback()
    raise

finally:
    db.close()
