import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from access_control.desk.database import Database
from access_control.desk.people import People, password_hash
from sync.auth_export import export_snapshot
from sync.auth_import import import_snapshot


class AuthSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.board = Database(root / "board.sqlite3")
        self.board.initialize("board")
        with self.board.connection(write=True) as db:
            db.execute("""
                INSERT INTO accounts(username, password_hash, role, scope, email,
                                     scope_departments, source, enabled)
                VALUES ('alice', ?, 'manager', '测试楼A', 'alice@example.invalid', ?, 'board', 1)
            """, (password_hash("board-password"), '["测试学院"]'))
        self.now = 1_800_000_000.0
        self.auth_path = root / "credentials.sqlite3"

    def payload(self, exported_at=None):
        data = export_snapshot(self.board.path, lambda: exported_at or self.now)
        data["exported_at"] = exported_at or self.now
        return data

    def test_shared_login_role_change_and_delete(self):
        self.assertTrue(import_snapshot(self.auth_path, self.payload(), lambda: self.now + 1))
        people = People(SimpleNamespace(db=Database(self.auth_path, read_only=True), clock=lambda: self.now + 1))
        self.assertEqual(people.login("alice", "board-password")["role"], "manager")

        changed = self.payload(self.now + 10)
        changed["accounts"][0]["password_hash"] = password_hash("new-password")
        changed["accounts"][0]["role"] = "counselor"
        self.assertTrue(import_snapshot(self.auth_path, changed, lambda: self.now + 11))
        self.assertIsNone(people.login("alice", "board-password"))
        self.assertEqual(people.login("alice", "new-password")["role"], "counselor")

        deleted = copy.deepcopy(changed)
        deleted["exported_at"] = self.now + 20
        deleted["accounts"] = []
        self.assertTrue(import_snapshot(self.auth_path, deleted, lambda: self.now + 21))
        self.assertIsNone(people.login("alice", "new-password"))

    def test_expiry_disable_and_cloudadmin_protection(self):
        self.assertTrue(import_snapshot(self.auth_path, self.payload(), lambda: self.now + 1, max_age_hours=1))
        with Database(self.auth_path).connection(write=True) as db:
            db.execute("""
                INSERT INTO accounts(username, password_hash, role, source, enabled)
                VALUES ('cloudadmin', ?, 'admin', 'cloud', 1)
            """, (password_hash("emergency-password"),))
        expired_people = People(SimpleNamespace(db=Database(self.auth_path, read_only=True), clock=lambda: self.now + 3601))
        self.assertIsNone(expired_people.login("alice", "board-password"))
        self.assertEqual(expired_people.login("cloudadmin", "emergency-password")["source"], "cloud")
        blocked = self.payload(self.now + 20)
        blocked["accounts"][0]["username"] = "cloudadmin"
        with self.assertRaises(ValueError):
            import_snapshot(self.auth_path, blocked, lambda: self.now + 21)

        with Database(self.auth_path).connection(write=True) as db:
            db.execute("""
                INSERT INTO auth_sync_metadata(key, value) VALUES ('auth_sync_disabled', '1')
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """)
        with self.assertRaisesRegex(ValueError, "disabled"):
            import_snapshot(self.auth_path, self.payload(self.now + 30), lambda: self.now + 31)


if __name__ == "__main__":
    unittest.main()
