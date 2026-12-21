from __future__ import annotations

import time

from ..state import Door
from .policy import NightWindow, building_key


class Service:
    def __init__(self, database, config, clock=time.time):
        self.db = database
        self.config = config
        self.policy = config.policy
        self.site_building = building_key(self.policy.get("site_building"))
        self.nights = NightWindow(self.policy)
        self.clock = clock

    def _resident_of_site(self, building):
        if self.config.demo:
            return True
        return bool(self.site_building) and building_key(building) == self.site_building

    def event(self, db, now, kind, *, student=None, cycle=None, detail="", anomaly=False):
        return db.execute(
            """INSERT INTO events(at, night, kind, student_id, cycle_id, detail, anomaly)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (now, self.nights.report_day(now), kind, student, cycle, detail, int(anomaly)),
        ).lastrowid

    def student_name(self, method, credential):
        """Name for the greeting; call only after identify() accepted the credential."""
        column, value = ("card", credential) if method == "rfid" else ("id", credential)
        if method == "face":
            value = credential[0]
        with self.db.connection() as db:
            row = db.execute(f"SELECT name FROM students WHERE {column} = ?", (value,)).fetchone()
        return row["name"] if row else ""

    def identify(self, method, credential):
        """Check the credential and building before registering or authorizing entry."""
        now = self.clock()
        current = self.nights.current(now)
        with self.db.connection(write=True) as db:
            if method == "rfid":
                student = db.execute(
                    "SELECT id, building FROM students WHERE enabled = 1 AND card = ?", (credential,),
                ).fetchone()
            elif method == "face":
                student_id, matched_template = credential
                student = db.execute(
                    """SELECT s.id, s.building FROM students s JOIN face_samples f ON f.student_id = s.id
                       WHERE s.enabled = 1 AND s.id = ? AND f.vector = ? LIMIT 1""",
                    (student_id, matched_template),
                ).fetchone()
            elif method == "demo_face" and self.config.demo:
                student = db.execute(
                    "SELECT id, building FROM students WHERE enabled = 1 AND id = ?", (credential,),
                ).fetchone()
            else:
                raise ValueError("无法处理该识别来源")
            if student is None:
                self.event(db, now, "auth_denied", detail=method, anomaly=True)
                return "denied"
            student_id = student["id"]
            if not self._resident_of_site(student["building"]):
                self.event(db, now, "auth_denied", student=student_id, detail=method, anomaly=True)
                return "building_denied"
            recent = db.execute(
                """SELECT 1 FROM events WHERE student_id = ? AND kind = 'auth_ok'
                   AND at > ? LIMIT 1""", (student_id, now - 4),
            ).fetchone()
            if recent:
                return "recent"
            auth_id = self.event(db, now, "auth_ok", student=student_id, detail=method)
            registration_id = None
            if current:
                night, _ = current
                created = db.execute(
                    """INSERT INTO registrations(student_id, night, note, method, kind, created_at)
                       VALUES (?, ?, '', ?, 'auto', ?) ON CONFLICT(student_id, night) DO NOTHING""",
                    (student_id, night, method, now),
                ).rowcount
                registration_id = db.execute(
                    "SELECT id FROM registrations WHERE student_id = ? AND night = ?", (student_id, night),
                ).fetchone()["id"]
                if created:
                    self.event(db, now, "registration", student=student_id)

            previous = db.execute(
                """SELECT 1 FROM commands WHERE student_id = ?
                   AND ((status = 'queued' AND expires_at > ?) OR status = 'running'
                        OR (status IN ('completed','covered') AND finished_at > ?))
                   LIMIT 1""", (student_id, now, now - 2),
            ).fetchone()
            if previous:
                return "recent"
            db.execute(
                """INSERT INTO commands(student_id, auth_event_id, registration_id, method, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (student_id, auth_id, registration_id, method, now, now + self.policy["command_seconds"]),
            )
            return "queued"

    def reconcile_after_restart(self):
        now = self.clock()
        with self.db.connection(write=True) as db:
            db.execute(
                """UPDATE commands SET status = 'expired', finished_at = ?, detail = '服务重启，授权已作废'
                   WHERE status = 'queued'""", (now,),
            )
            db.execute(
                """UPDATE commands SET status = 'unknown', finished_at = ?, detail = '服务中断，动作结果未知'
                   WHERE status = 'running'""", (now,),
            )
            db.execute("UPDATE commands SET permit_until = ? WHERE passage_id IS NULL AND permit_until > ?",
                       (now, now))
            db.execute("UPDATE cycles SET finished_at = ?, end_source = 'restart' WHERE finished_at IS NULL",
                       (now,))

    def has_queue(self):
        with self.db.connection() as db:
            return db.execute("SELECT 1 FROM commands WHERE status = 'queued' LIMIT 1").fetchone() is not None

    def expire_queue(self):
        now = self.clock()
        with self.db.connection(write=True) as db:
            db.execute(
                """UPDATE commands SET status = 'expired', finished_at = ?, detail = '授权超时，请重新识别'
                   WHERE status = 'queued' AND expires_at <= ?""", (now, now),
            )

    def claim(self, door, can_move):
        """Return one command if the controller should move the servo."""
        if door.position != "open" and not can_move:
            return None
        now = self.clock()
        holdoff = min(2, self.policy["door_confirm_seconds"])
        with self.db.connection(write=True) as db:
            command = db.execute(
                """SELECT c.id, s.enabled, s.building FROM commands c JOIN students s ON s.id = c.student_id
                   WHERE c.status = 'queued' AND c.expires_at > ? ORDER BY c.id LIMIT 1""", (now,),
            ).fetchone()
            if command is None:
                return None
            command_id = command["id"]
            detail = ""
            if not command["enabled"]:
                detail = "人员已停用"
            elif not self._resident_of_site(command["building"]):
                detail = "人员不属于本楼"
            elif door.position == "unknown":
                detail = "门磁状态未就绪"
            if detail:
                db.execute(
                    "UPDATE commands SET status = 'rejected', detail = ?, finished_at = ? WHERE id = ?",
                    (detail, now, command_id),
                )
                return None
            if door.position == "open":
                cycle = db.execute(
                    "SELECT command_id FROM cycles WHERE id = ? AND finished_at IS NULL", (door.cycle_id,),
                ).fetchone()
                if door.authorized and cycle is not None and cycle["command_id"] is not None:
                    db.execute(
                        """UPDATE commands SET status = 'covered', detail = '使用当前开门窗口',
                           cycle_id = ?, confirmed_at = ?, accepted_at = ?, finished_at = ?, permit_until = ?
                           WHERE id = ?""", (door.cycle_id, now, now, now, now + self.policy["permit_seconds"],
                                            command_id),
                    )
                elif cycle is not None:
                    db.execute(
                        """UPDATE commands SET status = 'rejected', finished_at = ?, detail = '门已由外力打开'
                           WHERE id = ?""", (now, command_id),
                    )
                return None
            if door.position == "closed" and db.execute(
                """SELECT 1 FROM commands WHERE status = 'completed' AND confirmed_at IS NULL
                   AND finished_at > ? LIMIT 1""", (now - holdoff,),
            ).fetchone():
                return None
            db.execute(
                """UPDATE commands SET status = 'running', accepted_at = ?, permit_until = ?
                   WHERE id = ?""", (now, now + self.policy["permit_seconds"], command_id),
            )
            return command_id

    def finish(self, command_id, success):
        now = self.clock()
        with self.db.connection(write=True) as db:
            db.execute(
                """UPDATE commands SET status = ?, finished_at = ?, detail = ?,
                   permit_until = CASE WHEN ? = 1 THEN permit_until ELSE ? END
                   WHERE id = ? AND status = 'running'""",
                ("completed" if success else "fault", now,
                 "舵机已回位" if success else "执行故障，请查看设备状态",
                 int(success), now, command_id),
            )

    def observe_open(self):
        now = self.clock()
        with self.db.connection(write=True) as db:
            command = db.execute(
                """SELECT id, student_id FROM commands
                   WHERE (status = 'running' OR (status = 'completed' AND accepted_at >= ?))
                   AND cycle_id IS NULL AND permit_until > ?
                   ORDER BY accepted_at DESC, id DESC LIMIT 1""",
                (now - self.policy["door_confirm_seconds"], now),
            ).fetchone()
            cycle = db.execute(
                "INSERT INTO cycles(opened_at, command_id) VALUES (?, ?)",
                (now, command["id"] if command else None),
            ).lastrowid
            if command:
                db.execute("UPDATE commands SET cycle_id = ?, confirmed_at = ? WHERE id = ?",
                           (cycle, now, command["id"]))
            self.event(db, now, "door_open", cycle=cycle, student=command["student_id"] if command else None)
            if not command:
                self.event(db, now, "unexpected_open", cycle=cycle, anomaly=True)
            return Door("open", cycle, command is not None)

    def end_cycle(self, door, by_sensor):
        if not door.cycle_id:
            return
        now = self.clock()
        with self.db.connection(write=True) as db:
            updated = db.execute(
                "UPDATE cycles SET finished_at = ?, end_source = ? WHERE id = ? AND finished_at IS NULL",
                (now, "sensor" if by_sensor else "lost", door.cycle_id),
            ).rowcount
            if updated:
                origin = db.execute(
                    "SELECT c.student_id FROM cycles y JOIN commands c ON c.id = y.command_id WHERE y.id = ?",
                    (door.cycle_id,),
                ).fetchone()
                self.event(db, now, "door_closed" if by_sensor else "sensor_lost", cycle=door.cycle_id,
                           student=origin["student_id"] if origin else None, anomaly=not by_sensor)

    def door_overdue(self, door):
        now = self.clock()
        with self.db.connection(write=True) as db:
            self.event(db, now, "door_overdue", cycle=door.cycle_id, anomaly=True)

    def passage(self, direction, door):
        now = self.clock()
        late = self.nights.current(now) is not None
        with self.db.connection(write=True) as db:
            if door.position == "disabled":
                recent_grant = db.execute(
                    """SELECT 1 FROM commands WHERE accepted_at >= ?
                       AND status IN ('running','completed') LIMIT 1""",
                    (now - self.policy["door_confirm_seconds"],),
                ).fetchone()
                if not recent_grant:
                    return ""
            elif door.position != "open":
                return ""
            cycle = door.cycle_id or None
            if direction == "out":
                self.event(db, now, "late_exit" if late else "exit", cycle=cycle, anomaly=late)
                return "exit"
            permit = None
            if door.authorized or door.position == "disabled":
                permit = db.execute(
                    """SELECT c.id, c.student_id FROM commands c JOIN students s ON s.id = c.student_id
                       WHERE c.status IN ('running','completed','covered') AND c.permit_until > ?
                       AND c.passage_id IS NULL AND s.enabled = 1 ORDER BY c.accepted_at, c.id LIMIT 1""",
                    (now,),
                ).fetchone()
            if permit:
                event = self.event(db, now, "entry", student=permit["student_id"], cycle=cycle)
                db.execute("UPDATE commands SET passage_id = ? WHERE id = ?", (event, permit["id"]))
                return "entry"
            self.event(db, now, "unregistered_entry", cycle=cycle, anomaly=True)
            return "unregistered_entry"
