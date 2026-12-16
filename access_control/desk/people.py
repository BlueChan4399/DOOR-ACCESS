from __future__ import annotations

import re
import sqlite3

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
            return db.execute(
                "SELECT * FROM accounts WHERE username = ?", (username,),
            ).fetchone()

    def login(self, username, password):
        if len(username) > 32 or len(password) > 128:
            return None
        account = self.account(username)
        hashed = account["password_hash"] if account else DUMMY_HASH
        return account if check_password_hash(hashed, password) else None

    def set_staff(self, username, password, role, scope=""):
        username = username_for(username)
        scope = scope.strip()
        if role not in ("admin", "manager", "counselor"):
            raise UserError("未知的管理角色。")
        if role != "admin" and not 1 <= len(scope) <= 60:
            raise UserError("宿管须指定楼栋，辅导员须指定学院。")
        hashed = password_hash(password)
        with self.db.connection(write=True) as db:
            db.execute(
                """INSERT INTO accounts(username, password_hash, role, scope) VALUES (?, ?, ?, ?)
                   ON CONFLICT(username) DO UPDATE
                   SET password_hash = excluded.password_hash, role = excluded.role, scope = excluded.scope""",
                (username, hashed, role, scope if role != "admin" else ""),
            )
        return username

    def get_student(self, student_id):
        with self.db.connection() as db:
            return db.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()

    def roster(self):
        with self.db.connection() as db:
            return db.execute(
                """SELECT s.*, (SELECT COUNT(*) FROM face_samples f WHERE f.student_id = s.id) AS samples
                   FROM students s ORDER BY s.id""",
            ).fetchall()

    def save_student(self, student_id, form, actor, create=False):
        student_id = username_for(student_id)
        fields = [form.get(key, "").strip() for key in ("name", "building", "room", "department")]
        if any(not 1 <= len(value) <= 60 for value in fields):
            raise UserError("请填写姓名、楼栋、宿舍与学院，每项最长 60 字。")
        raw_card = form.get("card", "").strip()
        card = normalize_card(raw_card) if raw_card else None
        if raw_card and not card:
            raise UserError("卡号须为读卡器输出的 4–32 位十六进制字符或数字。")
        try:
            with self.db.connection(write=True) as db:
                if create:
                    db.execute(
                        """INSERT INTO students(id, name, building, room, department, card)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (student_id, *fields, card),
                    )
                else:
                    updated = db.execute(
                        "UPDATE students SET name = ?, building = ?, room = ?, department = ?, card = ? WHERE id = ?",
                        (*fields, card, student_id),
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
