from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

# 本次演示四位学生的班级补全；已有班级不会被覆盖。
CLASS_DEFAULTS = {
    "202411081030": ("人工智能学院", "计算机师范班"),
    "202411091032": ("人工智能学院", "计算机师范班"),
    "202411091029": ("人工智能学院", "计算机师范班"),
    "202411091014": ("人工智能学院", "计算机师范班"),
}


class Database:
    def __init__(self, path, read_only=False):
        self.path = Path(path).resolve()
        self.read_only = read_only
        self._snapshot = ContextVar('database_snapshot', default=None)

    def initialize(self, mode):
        if self.read_only:
            raise ValueError('只读数据库不允许初始化。')
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
            db.execute("BEGIN IMMEDIATE")
            student_columns = {row["name"] for row in db.execute("PRAGMA table_info(students)")}
            if "class_name" not in student_columns:
                db.execute("ALTER TABLE students ADD COLUMN class_name TEXT NOT NULL DEFAULT ''")
            for student_id, (department, class_name) in CLASS_DEFAULTS.items():
                db.execute(
                    """UPDATE students
                       SET class_name = ?,
                           department = CASE WHEN department = '' THEN ? ELSE department END
                       WHERE id = ? AND class_name = ''""",
                    (class_name, department, student_id),
                )
            account_columns = {row["name"] for row in db.execute("PRAGMA table_info(accounts)")}
            account_migrations = {
                "email": "ALTER TABLE accounts ADD COLUMN email TEXT NOT NULL DEFAULT ''",
                "scope_buildings": "ALTER TABLE accounts ADD COLUMN scope_buildings TEXT NOT NULL DEFAULT '[]'",
                "scope_departments": "ALTER TABLE accounts ADD COLUMN scope_departments TEXT NOT NULL DEFAULT '[]'",
                "scope_classes": "ALTER TABLE accounts ADD COLUMN scope_classes TEXT NOT NULL DEFAULT '[]'",
                "source": "ALTER TABLE accounts ADD COLUMN source TEXT NOT NULL DEFAULT 'board'",
                "enabled": "ALTER TABLE accounts ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1",
            }
            for column, statement in account_migrations.items():
                if column not in account_columns:
                    db.execute(statement)
            classes = {row["class_name"] for row in db.execute(
                "SELECT DISTINCT class_name FROM students WHERE class_name <> ''"
            )}
            departments = {row["department"] for row in db.execute(
                "SELECT DISTINCT department FROM students WHERE department <> ''"
            )}
            accounts = db.execute(
                """SELECT username, role, scope, scope_buildings, scope_departments, scope_classes
                   FROM accounts"""
            ).fetchall()
            for account in accounts:
                if account["role"] == "admin" or not account["scope"]:
                    continue
                buildings = _scope_list(account["scope_buildings"])
                account_departments = _scope_list(account["scope_departments"])
                account_classes = _scope_list(account["scope_classes"])
                if buildings or account_departments or account_classes:
                    continue
                scope = account["scope"]
                if account["role"] == "manager":
                    buildings = [scope]
                elif scope in classes:
                    account_classes = [scope]
                elif scope in departments:
                    account_departments = [scope]
                else:
                    account_classes = [scope]
                db.execute(
                    """UPDATE accounts
                       SET scope_buildings = ?, scope_departments = ?, scope_classes = ?
                       WHERE username = ?""",
                    (json.dumps(buildings, ensure_ascii=False),
                     json.dumps(account_departments, ensure_ascii=False),
                     json.dumps(account_classes, ensure_ascii=False),
                     account["username"]),
                )
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('mode', ?)", (mode,))
            if db.execute("SELECT value FROM metadata WHERE key = 'mode'").fetchone()[0] != mode:
                raise ValueError("此数据目录已被另一运行模式使用，请为演示和实物使用独立目录")

    @contextmanager
    def connection(self, write=False):
        snapshot = self._snapshot.get()
        if write and (self.read_only or snapshot is not None):
            raise ValueError("当前数据库连接只允许读取。")
        if snapshot is not None:
            yield snapshot
            return
        target = self.path.as_uri() + "?mode=ro" if self.read_only else str(self.path)
        db = sqlite3.connect(target, uri=self.read_only, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        if self.read_only:
            db.execute("PRAGMA query_only = ON")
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

    @contextmanager
    def read_snapshot(self):
        """Reuse one SQLite read transaction for related queries in this thread."""
        if self._snapshot.get() is not None:
            yield
            return
        with self.connection() as db:
            db.execute("BEGIN")
            token = self._snapshot.set(db)
            try:
                yield
            finally:
                self._snapshot.reset(token)


def _scope_list(value):
    try:
        items = json.loads(value) if value else []
    except (TypeError, ValueError):
        return []
    return [item for item in items if isinstance(item, str) and item.strip()]


def student_in_scope(account, student):
    if account["role"] == "admin":
        return True
    buildings = _account_scope(account, "buildings")
    departments = _account_scope(account, "departments")
    classes = _account_scope(account, "classes")
    if not buildings and not departments and not classes:
        scope = _account_scope(account, "scope")
        if account["role"] == "manager":
            return scope == student["building"]
        if account["role"] == "counselor":
            return scope in (student["class_name"], student["department"])
        return False
    if buildings and student["building"] not in buildings:
        return False
    if departments and student["department"] not in departments:
        return False
    if classes and student["class_name"] not in classes:
        return False
    return True


def _account_scope(account, key):
    try:
        value = account[key]
    except (KeyError, IndexError):
        return []
    return value if isinstance(value, list) else _scope_list(value)
