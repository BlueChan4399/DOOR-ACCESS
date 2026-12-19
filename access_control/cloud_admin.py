"""Independent read-only web process and local cloud credentials administration."""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import secrets
import signal
import sqlite3
import time
from types import SimpleNamespace

from .desk.database import Database
from .desk.people import People, password_hash, username_for
from .desk.policy import NightWindow, UserError
from .desk.reports import Reports
from .desk.web import create_app
from .settings import load_config

AUTH_SCHEMA = """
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
"""


def auth_directory(config):
    if config.mode != "cloud_admin":
        raise ValueError("须使用 cloud_admin 配置。")
    return config.path(config.web["auth_dir"])


def initialize_auth(config):
    directory = auth_directory(config)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    database = Database(directory / "credentials.sqlite3")
    database.path.touch(mode=0o600, exist_ok=True)
    with database.connection() as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute(AUTH_SCHEMA)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(accounts)")}
        if "source" not in columns:
            db.execute("ALTER TABLE accounts ADD COLUMN source TEXT NOT NULL DEFAULT 'cloud'")
        if "enabled" not in columns:
            db.execute("ALTER TABLE accounts ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
        db.execute("""
            CREATE TABLE IF NOT EXISTS auth_sync_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
    key = directory / "session-key"
    try:
        with os.fdopen(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            handle.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    return database


def auth_database(config, read_only=True):
    path = auth_directory(config) / "credentials.sqlite3"
    if not path.is_file():
        raise ValueError("请先运行云端账号 init 命令。")
    return Database(path, read_only=read_only)


def create_account(database, username, password, role, buildings=(), departments=(), classes=()):
    username = username_for(username)
    scopes = [People._clean_scope(values) for values in (buildings, departments, classes)]
    if role not in ("admin", "manager", "counselor"):
        raise UserError("未知的管理角色。")
    if role == "admin" and any(scopes):
        raise UserError("管理员拥有全部查询权限，请勿指定范围。")
    if role == "manager" and not scopes[0]:
        raise UserError("宿管至少须指定一个楼栋。")
    if role == "counselor" and not (scopes[1] or scopes[2]):
        raise UserError("辅导员至少须指定一个学院或班级。")
    hashed = password_hash(password)
    try:
        with database.connection(write=True) as db:
            db.execute("""
                INSERT INTO accounts(username, password_hash, role,
                    scope_buildings, scope_departments, scope_classes, source, enabled)
                VALUES (?, ?, ?, ?, ?, ?, 'cloud', 1)
            """, (username, hashed, role, *(json.dumps(x, ensure_ascii=False) for x in scopes)))
    except sqlite3.IntegrityError as exc:
        raise UserError("账号已存在，请使用 reset-password 或重新选择账号。") from exc


def reset_password(database, username, password):
    username = username_for(username)
    hashed = password_hash(password)
    with database.connection(write=True) as db:
        if not db.execute("UPDATE accounts SET password_hash=? WHERE username=?",
                          (hashed, username)).rowcount:
            raise UserError("该云端账号不存在。")


def delete_account(database, username):
    username = username_for(username)
    with database.connection(write=True) as db:
        account = db.execute(
            "SELECT role, enabled, source FROM accounts WHERE username=?", (username,)
        ).fetchone()
        if account is None:
            raise UserError("该云端账号不存在。")
        if username.lower() == "cloudadmin":
            raise UserError("cloudadmin 应急账号不能删除。")
        if account["role"] == "admin" and account["enabled"]:
            count = db.execute(
                "SELECT COUNT(*) FROM accounts WHERE role='admin' AND enabled=1 AND username<>?",
                (username,),
            ).fetchone()[0]
            if count < 1:
                raise UserError("不能删除最后一个有效管理员。")
        if not db.execute("DELETE FROM accounts WHERE username=?", (username,)).rowcount:
            raise UserError("该云端账号不存在。")


def set_auth_sync_disabled(database, disabled):
    with database.connection(write=True) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS auth_sync_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        db.execute("""
            INSERT INTO auth_sync_metadata(key, value) VALUES ('auth_sync_disabled', ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, ("1" if disabled else "0",))


class CloudRuntime:
    def __init__(self, config, clock=time.time):
        auth_directory(config)
        self.config = config
        self.db = Database(config.data_dir / "access.sqlite3", read_only=True)
        with self.db.connection() as db:
            mode = db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()
            if not mode or mode[0] != "board":
                raise ValueError("云端同步数据库须使用既有邮件数据库。")
            # Refuse a hardware database even if accidentally configured as the data directory.
            for table in ("face_samples",):
                if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    raise ValueError("云端管理模式禁止连接门禁业务数据库。")
            if db.execute("SELECT 1 FROM students WHERE card IS NOT NULL LIMIT 1").fetchone():
                raise ValueError("云端管理模式禁止连接门禁业务数据库。")
        self.service = SimpleNamespace(db=self.db, policy=config.policy,
                                       nights=NightWindow(config.policy), clock=clock)
        self.reports = Reports(self.service)
        self.people = People(SimpleNamespace(db=auth_database(config), clock=clock))
        self.notifications = None

    @property
    def hardware_sync_available(self):
        with self.db.connection() as db:
            marker = db.execute(
                "SELECT value FROM metadata WHERE key='mail_sync_hardware'"
            ).fetchone()
        return bool(marker and marker[0] == "1")

    def sync_status(self):
        with self.db.connection() as db:
            times = {row["key"]: float(row["value"]) for row in db.execute(
                "SELECT key,value FROM metadata WHERE key IN ('mail_sync_exported_at','mail_sync_received_at')"
            )}
        cutoff = times.get("mail_sync_exported_at")
        received = times.get("mail_sync_received_at")
        if cutoff is None:
            return {"label": "尚无成功同步记录", "level": "warn", "cutoff": None,
                    "received": None, "age": None, "legacy": False}
        latest = received if received is not None else cutoff
        age = max(0, self.service.clock() - latest)
        freshness = max(age, self.service.clock() - cutoff)
        if freshness > 1800:
            label, level = "长时间未同步", "warn"
        elif freshness > 600:
            label, level = "数据可能不是最新", "warn"
        else:
            label, level = "同步正常", "ok"
        return {"label": label, "level": level, "cutoff": cutoff, "received": latest,
                "age": int(age // 60), "legacy": received is None}

    def report_day(self):
        status = self.sync_status()
        cutoff = status["cutoff"]
        return self.service.nights.report_day(cutoff if cutoff is not None else self.service.clock())


def serve(config):
    from cheroot.wsgi import Server

    runtime = CloudRuntime(config)
    key = (auth_directory(config) / "session-key").read_text(encoding="ascii").strip()
    if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("无效的云端 Session 密钥，请检查初始化结果。")
    app = create_app(runtime, key)
    server = Server((config.web["host"], config.web["port"]), app,
                    numthreads=6, timeout=6, shutdown_timeout=2)

    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    server.prepare()
    try:
        logging.info("云端只读后台监听 %s:%s", config.web["host"], config.web["port"])
        server.serve()
    finally:
        server.stop()


def prompt_password():
    password = getpass.getpass("云端管理密码（至少 10 个字符） ")
    if password != getpass.getpass("再次输入密码 "):
        raise UserError("两次输入的密码不同。")
    return password


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config/cloud-admin.toml")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="初始化独立认证数据库和 Session 密钥")
    commands.add_parser("serve", help="启动云端只读管理后台")
    create = commands.add_parser("create-account")
    create.add_argument("username")
    create.add_argument("--role", required=True, choices=("admin", "manager", "counselor"))
    for key in ("building", "department", "class"):
        create.add_argument("--" + key, action="append", default=[])
    reset = commands.add_parser("reset-password")
    reset.add_argument("username")
    remove = commands.add_parser("delete-account")
    remove.add_argument("username")
    commands.add_parser("disable-auth-sync", help="紧急停用板端认证同步")
    commands.add_parser("enable-auth-sync", help="恢复板端认证同步")
    args = parser.parse_args()
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = load_config(args.config)
        if args.command == "init":
            initialize_auth(config)
            print("云端认证目录已初始化。")
        elif args.command == "serve":
            serve(config)
        else:
            database = auth_database(config, read_only=False)
            if args.command == "disable-auth-sync":
                set_auth_sync_disabled(database, True)
            elif args.command == "enable-auth-sync":
                set_auth_sync_disabled(database, False)
            elif args.command == "create-account":
                create_account(database, args.username, prompt_password(), args.role,
                               args.building, args.department, getattr(args, "class"))
            elif args.command == "reset-password":
                reset_password(database, args.username, prompt_password())
            else:
                delete_account(database, args.username)
            print("云端账号操作成功。")
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
