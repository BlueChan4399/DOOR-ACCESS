"""Export only the fields needed for mail and read-only cloud management."""
import argparse
import json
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
        # Record a conservative cutoff before the first read establishes the snapshot.
        exported_at = clock()
        students = db.execute("""
            SELECT id, name, building, room, department, class_name, enabled
            FROM students
        """).fetchall()
        accounts = db.execute("""
            SELECT username, role, scope, email, scope_buildings, scope_departments, scope_classes, enabled
            FROM accounts
        """).fetchall()
        student_status = db.execute("""
            SELECT s.id AS student_id,
                   EXISTS(SELECT 1 FROM face_samples f WHERE f.student_id = s.id) AS face_enrolled,
                   CASE WHEN s.card IS NOT NULL AND s.card <> '' THEN 1 ELSE 0 END AS rfid_bound
            FROM students s
        """).fetchall()
        registrations = db.execute("""
            SELECT id, student_id, night, method, kind, created_at
            FROM registrations
        """).fetchall()
        events = db.execute("""
            SELECT id, at, night, kind, student_id, cycle_id, anomaly, resolved_at
            FROM events
        """).fetchall()
        commands = db.execute("""
            SELECT id, student_id, auth_event_id, registration_id, method, status,
                   created_at, expires_at, passage_id
            FROM commands
        """).fetchall()
        return {
            "version": 3, "exported_at": exported_at,
            "students": [dict(row) for row in students],
            "accounts": [dict(row) for row in accounts],
            "student_status": [dict(row) for row in student_status],
            "registrations": [dict(row) for row in registrations],
            "events": [dict(row) for row in events],
            "commands": [dict(row) for row in commands],
        }
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB)
    args = parser.parse_args()
    print(json.dumps(export_snapshot(args.db), ensure_ascii=False))
