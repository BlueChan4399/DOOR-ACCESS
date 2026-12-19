from __future__ import annotations

import json
import re
import sqlite3
import time

from werkzeug.security import check_password_hash, generate_password_hash

from ..identity.rfid import normalize_card
from .policy import UserError

DUMMY_HASH = generate_password_hash("a random dummy value", method="pbkdf2:sha256:600000")


def password_hash(password):
    if not 10 <= len(password) <= 128:
        raise UserError("密码长度须为 10–128 个字符。")
    return generate_password_hash(password, method="pbkdf2:sha256:600000")


def username_for(value):
    value = value.strip()
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{2,32}", value):
        raise UserError("账号须为 2–32 位字母、数字、点、下划线或短横线。")
    return value


class People:
    def __init__(self, service):
        self.db = service.db
        self.service = service

    def account(self, username):
        with self.db.connection() as db:
            row = db.execute(
                "SELECT * FROM accounts WHERE username = ?", (username,),
            ).fetchone()
        return self._account_view(row) if row is not None else None

    @staticmethod
    def _account_view(row):
        account = dict(row)
        account.setdefault("source", "board")
        account.setdefault("enabled", 1)
        for key in ("buildings", "departments", "classes"):
            try:
                value = json.loads(account.pop("scope_" + key) or "[]")
            except (TypeError, ValueError):
                value = []
            account[key] = [item for item in value if isinstance(item, str) and item.strip()]
        if account["role"] == "admin":
            account["scope_label"] = ""
        else:
            parts = []
            if account["buildings"]:
                parts.append("、".join(account["buildings"]))
            if account["departments"]:
                parts.append("、".join(account["departments"]))
            if account["classes"]:
                parts.append("、".join(account["classes"]))
            account["scope_label"] = " · ".join(parts)
        return account

    def login(self, username, password):
        if len(username) > 32 or len(password) > 128:
            return None
        account = self.account(username)
        if account is not None and not self.account_valid(account):
            return None
        hashed = account["password_hash"] if account else DUMMY_HASH
        return account if check_password_hash(hashed, password) else None

    def account_valid(self, account):
        return bool(account.get("enabled", 1)) and (
            account.get("source") != "board" or self._board_auth_valid()
        )

    def _board_auth_valid(self):
        try:
            with self.db.connection() as db:
                rows = {row["key"]: row["value"] for row in db.execute(
                    "SELECT key, value FROM auth_sync_metadata "
                    "WHERE key IN ('auth_valid_until', 'auth_sync_disabled')"
                )}
        except sqlite3.OperationalError:
            return True
        if rows.get("auth_sync_disabled") == "1":
            return False
        if "auth_valid_until" not in rows:
            return True
        try:
            now = self.service.clock() if hasattr(self.service, "clock") else time.time()
            return now <= float(rows["auth_valid_until"])
        except (TypeError, ValueError):
            return False

    def accounts(self):
        with self.db.connection() as db:
            rows = db.execute(
                """SELECT * FROM accounts
                   ORDER BY CASE role WHEN 'admin' THEN 0 WHEN 'manager' THEN 1 ELSE 2 END, username"""
            ).fetchall()
        return [self._account_view(row) for row in rows]

    def departments(self):
        with self.db.connection() as db:
            return [row["department"] for row in db.execute(
                "SELECT DISTINCT department FROM students WHERE department <> '' ORDER BY department"
            )]

    def set_staff(self, username, password, role, scope=""):
        username = username_for(username)
        scope = scope.strip()
        if role not in ("admin", "manager", "counselor"):
            raise UserError("未知的管理角色。")
        if role != "admin" and not 1 <= len(scope) <= 60:
            raise UserError("宿管须指定楼栋，辅导员须指定班级或学院。")
        buildings, account_departments, classes = [], [], []
        if role == "manager":
            buildings = [scope]
        elif role == "counselor":
            if scope in self.departments():
                account_departments = [scope]
            else:
                classes = [scope]
        existing = self.account(username)
        return self.save_account(
            username, role, password, existing["email"] if existing else "",
            buildings, account_departments, classes, create=existing is None,
        )

    @staticmethod
    def _clean_scope(values):
        result = []
        for value in values or []:
            value = str(value).strip()
            if not value:
                continue
            if len(value) > 60:
                raise UserError("权限范围每项最长 60 字。")
            if value not in result:
                result.append(value)
        if len(result) > 50:
            raise UserError("权限范围最多 50 项。")
        return result

    def save_account(self, username, role, password, email="", buildings=None,
                     departments=None, classes=None, create=False):
        username = username_for(username)
        if username.lower() == "cloudadmin":
            raise UserError("cloudadmin 是云端应急账号，不能由板端覆盖。")
        if role not in ("admin", "manager", "counselor"):
            raise UserError("未知的管理角色。")
        email = (email or "").strip()
        if email and (len(email) > 120 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)):
            raise UserError("请填写有效的邮箱地址。")
        buildings = self._clean_scope(buildings)
        departments = self._clean_scope(departments)
        classes = self._clean_scope(classes)
        if role == "admin":
            buildings, departments, classes = [], [], []
        elif role == "manager" and not buildings:
            raise UserError("宿管账号至少设置一个可查看楼栋。")
        elif role == "counselor" and not departments and not classes:
            raise UserError("辅导员账号至少设置一个可查看学院或班级。")
        existing = self.account(username)
        if create and existing is not None:
            raise UserError("这个账号已存在。")
        if not create and existing is None:
            raise UserError("这个账号已不存在。")
        if create and not password:
            raise UserError("新账号须设置密码。")
        if existing and existing["role"] == "admin" and existing.get("enabled", 1):
            if role != "admin":
                self._require_another_admin(username)
        if create:
            hashed = password_hash(password)
        elif password:
            hashed = password_hash(password)
        else:
            hashed = existing["password_hash"]
        legacy_scope = (buildings or departments or classes or [""])[0]
        try:
            with self.db.connection(write=True) as db:
                values = (
                    role, legacy_scope, email,
                    json.dumps(buildings, ensure_ascii=False),
                    json.dumps(departments, ensure_ascii=False),
                    json.dumps(classes, ensure_ascii=False),
                )
                if create:
                    db.execute(
                        """INSERT INTO accounts(username, password_hash, role, scope, email,
                                                scope_buildings, scope_departments, scope_classes, source, enabled)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'board', 1)""",
                        (username, hashed, *values),
                    )
                else:
                    db.execute(
                        """UPDATE accounts SET password_hash = ?, role = ?, scope = ?, email = ?,
                                               scope_buildings = ?, scope_departments = ?, scope_classes = ?
                           WHERE username = ?""",
                        (hashed, *values, username),
                    )
                self.service.event(db, self.service.clock(), "roster_change", detail=f"账号 {username} 权限更新")
        except sqlite3.IntegrityError as exc:
            raise UserError("该账号已被使用。") from exc
        return username

    def delete_account(self, username):
        account = self.account(username)
        if account is None:
            raise UserError("这个账号已不存在。")
        if account["role"] == "admin" and account.get("enabled", 1):
            self._require_another_admin(username)
        with self.db.connection(write=True) as db:
            db.execute("DELETE FROM accounts WHERE username = ?", (username,))
            self.service.event(db, self.service.clock(), "roster_change", detail=f"账号 {username} 删除")

    def set_account_enabled(self, username, enabled):
        account = self.account(username)
        if account is None:
            raise UserError("这个账号已不存在。")
        if account["role"] == "admin" and account.get("enabled", 1) and not enabled:
            self._require_another_admin(username)
        with self.db.connection(write=True) as db:
            if not db.execute("UPDATE accounts SET enabled = ? WHERE username = ?",
                              (int(enabled), username)).rowcount:
                raise UserError("这个账号已不存在。")
            self.service.event(db, self.service.clock(), "roster_change",
                               detail=f"账号 {username} {'启用' if enabled else '停用'}")

    def _require_another_admin(self, username):
        with self.db.connection() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM accounts "
                "WHERE role='admin' AND enabled=1 AND username <> ?", (username,)
            ).fetchone()[0]
        if count < 1:
            raise UserError("不能删除、停用或降级最后一个有效管理员。")

    def get_student(self, student_id):
        with self.db.connection() as db:
            return db.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()

    def roster(self):
        with self.db.connection() as db:
            return db.execute(
                """SELECT s.*, (SELECT COUNT(*) FROM face_samples f WHERE f.student_id = s.id) AS samples
                   FROM students s ORDER BY s.id""",
            ).fetchall()

    def buildings(self):
        with self.db.connection() as db:
            return [row["building"] for row in db.execute(
                "SELECT DISTINCT building FROM students WHERE building <> '' ORDER BY building"
            )]

    def classes(self):
        with self.db.connection() as db:
            return [row["class_name"] for row in db.execute(
                "SELECT DISTINCT class_name FROM students WHERE class_name <> '' ORDER BY class_name"
            )]

    def save_student(self, student_id, form, actor, create=False):
        student_id = username_for(student_id)
        fields = [form.get(key, "").strip() for key in ("name", "building", "room", "department")]
        if any(not 1 <= len(value) <= 60 for value in fields):
            raise UserError("请填写姓名、楼栋、宿舍与学院，每项最长 60 字。")
        class_name = form.get("class_name", "").strip()
        if len(class_name) > 60:
            raise UserError("班级最长 60 字。")
        raw_card = form.get("card", "").strip()
        card = normalize_card(raw_card) if raw_card else None
        if raw_card and not card:
            raise UserError("卡号须为读卡器输出的 4–32 位十六进制字符或数字。")
        try:
            with self.db.connection(write=True) as db:
                if create:
                    db.execute(
                        """INSERT INTO students(id, name, building, room, department, class_name, card)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (student_id, *fields, class_name, card),
                    )
                else:
                    updated = db.execute(
                        """UPDATE students SET name = ?, building = ?, room = ?, department = ?,
                                              class_name = ?, card = ? WHERE id = ?""",
                        (*fields, class_name, card, student_id),
                    ).rowcount
                    if not updated:
                        raise UserError("这个学生账号已不存在。")
                self.service.event(db, self.service.clock(), "roster_change", student=student_id, detail=actor)
        except sqlite3.IntegrityError as exc:
            raise UserError("学号或卡号已被使用。") from exc

    def set_enabled(self, student_id, enabled, actor):
        now = self.service.clock()
        with self.db.connection(write=True) as db:
            updated = db.execute("UPDATE students SET enabled = ? WHERE id = ?", (int(enabled), student_id)).rowcount
            if not updated:
                raise UserError("这个学生账号已不存在。")
            if not enabled:
                db.execute(
                    """UPDATE commands SET status = 'rejected', detail = '人员已停用', finished_at = ?
                       WHERE student_id = ? AND status = 'queued'""", (now, student_id),
                )
                db.execute(
                    "UPDATE commands SET permit_until = ? WHERE student_id = ? AND permit_until > ?",
                    (now, student_id, now),
                )
            self.service.event(db, now, "roster_change", student=student_id,
                               detail=f"{actor} {'启用' if enabled else '停用'}账号")

    def face_vectors(self):
        with self.db.connection() as db:
            return db.execute(
                """SELECT f.student_id, f.vector FROM face_samples f JOIN students s ON s.id = f.student_id
                   WHERE s.enabled = 1 ORDER BY f.id""",
            ).fetchall()

    def replace_face(self, student_id, samples, actor):
        now = self.service.clock()
        with self.db.connection(write=True) as db:
            student = db.execute("SELECT enabled FROM students WHERE id = ?", (student_id,)).fetchone()
            if student is None or (samples and not student["enabled"]):
                raise UserError("录入须选择已启用的学生。")
            db.execute("DELETE FROM face_samples WHERE student_id = ?", (student_id,))
            db.executemany("INSERT INTO face_samples(student_id, vector) VALUES (?, ?)",
                           ((student_id, sample) for sample in samples))
            self.service.event(db, now, "face_update", student=student_id,
                               detail=f"{actor} {'录入' if samples else '删除'}人脸特征")
