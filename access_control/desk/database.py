from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path


class Database:
    def __init__(self, path):
        self.path = Path(path)

    def initialize(self, mode):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('mode', ?)", (mode,))
            if db.execute("SELECT value FROM metadata WHERE key = 'mode'").fetchone()[0] != mode:
                raise ValueError("此数据目录已被另一运行模式使用，请为演示和实物使用独立目录")

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(str(self.path), timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()


def student_in_scope(account, student):
    return account["role"] == "admin" or (
        account["role"] == "manager" and account["scope"] == student["building"]
    )
