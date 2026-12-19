import sqlite3
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / ".local/board/access.sqlite3"

db = sqlite3.connect(
    DB.as_uri() + "?mode=ro",
    uri=True
)
db.row_factory = sqlite3.Row

try:
    db.execute("BEGIN")

    students = db.execute("""
        SELECT id, name, building, room,
               department, class_name, enabled
        FROM students
    """).fetchall()

    accounts = db.execute("""
        SELECT username, role, scope, email,
               scope_buildings, scope_departments,
               scope_classes
        FROM accounts
        WHERE role = 'counselor'
    """).fetchall()

    registrations = db.execute("""
        SELECT id, student_id, night,
               method, kind, created_at
        FROM registrations
    """).fetchall()

    payload = {
        "version": 1,
        "exported_at": time.time(),
        "students": [dict(r) for r in students],
        "accounts": [dict(r) for r in accounts],
        "registrations": [dict(r) for r in registrations]
    }

    print(json.dumps(payload, ensure_ascii=False))

finally:
    db.close()
