from calendar import monthrange
from datetime import date, timedelta

from .database import student_in_scope
from .policy import UserError


DORM_BUILDINGS = {
    f"学{number}楼": f"学{chinese}楼"
    for number, chinese in enumerate("一 二 三 四 五 六 七 八 九 十 十一 十二 十三 十四 十五 十六 十七 十八".split(), 1)
}
_BUILDING_ALIASES = {**DORM_BUILDINGS, **{legacy: name for name, legacy in DORM_BUILDINGS.items()}}
CAMPUS_DEPARTMENTS = (
    "教育学部",
    "地理科学学部",
    "心理学部",
    "哲学学院",
    "经济与工商管理学院",
    "法学院",
    "马克思主义学院",
    "社会学院",
    "体育与运动学院",
    "文学院",
    "国际中文教育学院",
    "外国语言文学学院",
    "新闻传播学院",
    "历史学院",
    "数学科学学院",
    "物理与天文学院",
    "化学学院",
    "系统科学学院",
    "统计学院",
    "环境学院",
    "生命科学学院",
    "人工智能学院",
    "政府管理学院",
    "艺术与传媒学院",
    "继续教育与教师培训学院",
    "一带一路学院",
    "未来教育学院",
    "文理学院",
    "国家安全与应急管理学院",
    "未来设计学院",
    "未来技术学院",
    "湾区国际商学院",
    "湾区应用心理学院",
    "数据科学与工程学院",
    "励耘学院",
    "瀚德学院",
    "水科学研究院",
    "中国基础教育质量监测协同创新中心",
    "文化创新与传播研究院",
    "中国教育与社会发展研究院",
    "中华文化研究院 | 京师书院",
    "高等研究院",
)

EVENT_LABELS = {
    "auth_ok": "身份识别成功", "auth_denied": "识别未通过", "registration": "已登记",
    "door_open": "门已打开", "door_closed": "门已关好", "unexpected_open": "非系统开门",
    "door_overdue": "门长时间未关", "sensor_lost": "门磁信号中断",
    "entry": "进入并核销", "unregistered_entry": "无名额进入", "exit": "外出",
    "late_exit": "夜间外出", "roster_change": "人员资料修改", "face_update": "人脸特征修改",
    "manual_registration": "宿管补录", "review": "异常已处理",
}


def _get(account, key, default=None):
    try:
        return account[key]
    except (KeyError, IndexError):
        return default


class Reports:
    def __init__(self, service):
        self.service = service
        self.db = service.db
        self.building = service.policy.get("site_building", "模型楼")

    def _scope(self, account, nullable=False):
        if _get(account, "role") == "admin":
            return "", []
        buildings = _get(account, "buildings") or []
        departments = _get(account, "departments") or []
        classes = _get(account, "classes") or []
        if not buildings and not departments and not classes:
            legacy = _get(account, "scope") or ""
            if legacy:
                if _get(account, "role") == "manager":
                    buildings = [legacy]
                else:
                    classes = [legacy]
        conditions, values = [], []
        if buildings:
            field = "COALESCE(s.building, ?)" if nullable and _get(account, "role") == "manager" else "s.building"
            conditions.append(f"{field} IN ({','.join('?' for _ in buildings)})")
            if nullable and _get(account, "role") == "manager":
                values.append(self.building)
            values.extend(buildings)
        if departments:
            conditions.append(f"s.department IN ({','.join('?' for _ in departments)})")
            values.extend(departments)
        if classes:
            conditions.append(f"s.class_name IN ({','.join('?' for _ in classes)})")
            values.extend(classes)
        if not conditions:
            return " AND 1 = 0", []
        return " AND " + " AND ".join(conditions), values

    def scoped_departments(self, account):
        scope, args = self._scope(account)
        with self.db.connection() as db:
            rows = db.execute(
                "SELECT DISTINCT s.department FROM students s WHERE s.department <> ''"
                + scope + " ORDER BY s.department",
                args,
            ).fetchall()
        return [row["department"] for row in rows]

    def registrations(self, account, first, last, method="", department="", building="", kind="", class_name="", limit=None, name="", student_id=""):
        scope, values = self._scope(account)
        sql = """SELECT r.*, s.name, s.building, s.room, s.department, s.class_name,
                        (SELECT COUNT(DISTINCT r2.night) FROM registrations r2
                         WHERE r2.student_id = r.student_id
                           AND r2.night BETWEEN date(r.night, 'weekday 0', '-6 days')
                                             AND date(r.night, 'weekday 0')) AS week_count,
                        (SELECT GROUP_CONCAT(DISTINCT r2.night) FROM registrations r2
                         WHERE r2.student_id = r.student_id
                           AND r2.night BETWEEN date(r.night, 'weekday 0', '-6 days')
                                             AND date(r.night, 'weekday 0')) AS week_dates
                 FROM registrations r
                 JOIN students s ON s.id = r.student_id WHERE r.night BETWEEN ? AND ?""" + scope
        args = [first, last, *values]
        if building:
            sql += " AND s.building IN (?, ?)"
            args.extend((building, _BUILDING_ALIASES.get(building, building)))
        for field, value in (("r.method", method), ("s.department", department),
                             ("s.class_name", class_name), ("r.kind", kind)):
            if value:
                sql += f" AND {field} = ?"
                args.append(value)
        for field, value in (("s.name", name), ("s.id", student_id)):
            if value:
                sql += f" AND instr({field}, ?) > 0"
                args.append(value)
        sql += " ORDER BY r.created_at DESC, r.id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        with self.db.connection() as db:
            return db.execute(sql, args).fetchall()

    def events(self, account, first, last, anomalies=False):
        scope, values = self._scope(account, nullable=True)
        sql = """SELECT e.*, s.name FROM events e LEFT JOIN students s ON s.id = e.student_id
                 WHERE e.night BETWEEN ? AND ?""" + scope
        if anomalies:
            sql += " AND e.anomaly = 1"
        sql += " ORDER BY e.id DESC LIMIT 100"
        with self.db.connection() as db:
            return db.execute(sql, [first, last, *values]).fetchall()

    def recognition_results(self, account, first, last):
        scope, args = self._scope(account, nullable=True)
        with self.db.connection() as db:
            return db.execute(
                """WITH ranked AS (
                       SELECT e.id, e.at, e.kind, e.detail, s.name,
                              ROW_NUMBER() OVER (
                                  PARTITION BY e.student_id, CASE WHEN e.student_id IS NULL THEN e.id END
                                  ORDER BY e.at DESC, e.id DESC
                              ) AS row_number
                       FROM events e LEFT JOIN students s ON s.id = e.student_id
                       WHERE e.night BETWEEN ? AND ? AND (
                           e.kind = 'auth_denied' OR (e.kind = 'auth_ok' AND EXISTS (
                               SELECT 1 FROM commands c WHERE c.auth_event_id = e.id
                                   AND c.status IN ('completed', 'covered')
                           ))
                       )""" + scope + """
                   )
                   SELECT at, kind, detail, name FROM ranked
                   WHERE row_number = 1 ORDER BY at DESC, id DESC LIMIT 100""",
                (first, last, *args),
            ).fetchall()

    def summary(self, account, anchor, include_hardware=True):
        day = date.fromisoformat(anchor)
        days = [(day - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]
        scope, args = self._scope(account)
        event_scope, event_args = self._scope(account, nullable=True)
        with self.db.connection() as db:
            counts = db.execute(
                """SELECT r.night, COUNT(*) AS n FROM registrations r JOIN students s ON s.id = r.student_id
                   WHERE r.night BETWEEN ? AND ?""" + scope + " GROUP BY r.night",
                (days[0], anchor, *args),
            ).fetchall()
            methods = db.execute(
                """SELECT r.method, COUNT(*) AS n FROM registrations r JOIN students s ON s.id = r.student_id
                   WHERE r.night = ?""" + scope + " GROUP BY r.method ORDER BY n DESC, r.method",
                (anchor, *args),
            ).fetchall()
            activity = db.execute(
                """SELECT strftime('%H', r.created_at, 'unixepoch', '+8 hours') AS hour, COUNT(*) AS n
                   FROM registrations r JOIN students s ON s.id = r.student_id WHERE r.night = ?"""
                + scope + " GROUP BY hour ORDER BY hour", (anchor, *args),
            ).fetchall()
            if include_hardware:
                anomalies = db.execute(
                """SELECT COUNT(*) AS total,
                          COALESCE(SUM(CASE WHEN e.resolved_at IS NULL THEN 1 ELSE 0 END), 0) AS pending,
                          COALESCE(SUM(CASE WHEN e.kind = 'unregistered_entry' AND e.resolved_at IS NULL
                                            THEN 1 ELSE 0 END), 0) AS unmatched
                   FROM events e LEFT JOIN students s ON s.id = e.student_id
                   WHERE e.night = ? AND e.anomaly = 1""" + event_scope, (anchor, *event_args),
            ).fetchone()
                passes = db.execute(
                """SELECT COUNT(*) AS times, COUNT(DISTINCT e.student_id) AS people
                   FROM commands c JOIN events e ON e.id = c.passage_id
                   JOIN students s ON s.id = c.student_id JOIN registrations r ON r.id = c.registration_id
                   WHERE r.night = ? AND e.kind = 'entry'""" + scope,
                (anchor, *args),
            ).fetchone()
                opened = db.execute(
                """SELECT COUNT(*) AS n FROM commands c
                   JOIN students s ON s.id = c.student_id
                   JOIN registrations r ON r.id = c.registration_id
                   WHERE r.night = ? AND c.status IN ('completed','covered')""" + scope,
                (anchor, *args),
            ).fetchone()
        count_by_day = {row["night"]: row["n"] for row in counts}
        metrics = {
            "dates": [(d, count_by_day.get(d, 0)) for d in days],
            "registered": count_by_day.get(anchor, 0), "methods": methods, "activity": activity,
        }
        if include_hardware:
            metrics.update(anomalies=anomalies, passes=passes, opened=opened["n"])
        else:
            metrics["anomalies"] = {"pending": "—", "total": "数据不可用", "available": False}
            metrics["opened"] = "数据不可用"
        return metrics

    def roster(self, account, name="", student_id="", building="", department="", class_name=""):
        scope, values = self._scope(account)
        with self.db.connection() as db:
            has_status_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_student_status'"
            ).fetchone() is not None
        status_join = " LEFT JOIN sync_student_status st ON st.student_id = s.id" if has_status_table else ""
        status_columns = (
            "CASE WHEN (SELECT value FROM metadata WHERE key='mail_sync_student_status') = '1' "
            "THEN st.face_enrolled END AS face_enrolled, "
            "CASE WHEN (SELECT value FROM metadata WHERE key='mail_sync_student_status') = '1' "
            "THEN st.rfid_bound END AS rfid_bound"
            if has_status_table else "NULL AS face_enrolled, NULL AS rfid_bound"
        )
        sql = ("SELECT s.id, s.name, s.building, s.room, s.department, s.class_name, s.enabled, "
               "s.card, (SELECT COUNT(*) FROM face_samples f WHERE f.student_id = s.id) AS samples, "
               + status_columns + " FROM students s" + status_join + " WHERE 1=1" + scope)
        for field, value in (("name", name), ("id", student_id), ("building", building),
                             ("department", department), ("class_name", class_name)):
            if value:
                sql += f" AND instr(s.{field}, ?) > 0"
                values.append(value)
        with self.db.connection() as db:
            return db.execute(sql + " ORDER BY s.id", values).fetchall()

    def periods(self, account, anchor, weekly_threshold, monthly_threshold):
        day = date.fromisoformat(anchor)
        monday = day - timedelta(days=day.weekday())
        ranges = [("本周", monday, monday + timedelta(days=6), weekly_threshold),
                  ("本月", day.replace(day=1), day.replace(day=monthrange(day.year, day.month)[1]), monthly_threshold)]
        results = []
        for label, start, end, threshold in ranges:
            rows = self.late_students(account, start.isoformat(), end.isoformat(), 1)
            results.append({"label": label, "start": start.isoformat(), "end": end.isoformat(),
                            "threshold": threshold, "total": sum(row["late_count"] for row in rows),
                            "people": len(rows), "frequent": [row for row in rows if row["late_count"] >= threshold]})
        return results

    def commands(self, account, first, last, limit=100):
        scope, args = self._scope(account)
        with self.db.connection() as db:
            return db.execute(
                """SELECT c.*, s.name, s.building, s.room FROM commands c JOIN students s ON s.id = c.student_id
                   JOIN events auth ON auth.id = c.auth_event_id
                   WHERE auth.night BETWEEN ? AND ?""" + scope + " ORDER BY c.id DESC LIMIT ?",
                (first, last, *args, limit),
            ).fetchall()

    def frequent(self, account, anchor, threshold=3):
        """本周（所选日期所在周，周一至周日）晚归达到阈值的学生。"""
        day = date.fromisoformat(anchor)
        start = day - timedelta(days=day.weekday())
        end = start + timedelta(days=6)
        scope, values = self._scope(account)
        with self.db.connection() as db:
            rows = db.execute(
                """SELECT s.id AS student_id, s.name, s.department, s.class_name, s.building, s.room,
                          COUNT(DISTINCT r.night) AS late_count
                   FROM registrations r JOIN students s ON s.id = r.student_id
                   WHERE r.night BETWEEN ? AND ?""" + scope + """
                   GROUP BY s.id, s.name, s.department, s.class_name, s.building, s.room
                   HAVING COUNT(DISTINCT r.night) >= ?
                   ORDER BY late_count DESC, s.id
                   LIMIT 50""",
                (start.isoformat(), end.isoformat(), *values, threshold),
            ).fetchall()
        return {"start": start.isoformat(), "end": end.isoformat(),
                "threshold": threshold, "rows": rows}

    def late_students(self, account, start, end, threshold):
        """指定日期范围内晚归达到阈值的学生名单。"""
        scope, values = self._scope(account)
        with self.db.connection() as db:
            return db.execute(
                """SELECT s.id AS student_id, s.name, s.department, s.class_name,
                          s.building, s.room, COUNT(DISTINCT r.night) AS late_count
                   FROM registrations r JOIN students s ON s.id = r.student_id
                   WHERE r.night BETWEEN ? AND ?""" + scope + """
                   GROUP BY s.id, s.name, s.department, s.class_name, s.building, s.room
                   HAVING COUNT(DISTINCT r.night) >= ?
                   ORDER BY late_count DESC, s.id""",
                (start, end, *values, threshold),
            ).fetchall()

    def manual(self, account, student_id, night, note):
        now = self.service.clock()
        scope_date = date.fromisoformat(night)
        if scope_date > date.fromisoformat(self.service.nights.report_day(now)):
            raise UserError("请选择今天或更早的日期。")
        note = note.strip()
        if len(note) > 200:
            raise UserError("备注最多 200 字。")
        with self.db.connection(write=True) as db:
            student = db.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
            if student is None or not student_in_scope(account, student):
                raise UserError("请选择负责范围内的学号。")
            added = db.execute(
                """INSERT INTO registrations(student_id, night, note, method, kind, created_at)
                   VALUES (?, ?, ?, 'staff', 'manual', ?) ON CONFLICT(student_id, night) DO NOTHING""",
                        (student_id, night, note, now),
            ).rowcount
            if not added:
                raise UserError("该学生当晚已有登记。")
            self.service.event(db, now, "manual_registration", student=student_id,
                               detail=f"{account['username']} 补录 {night}")

    def review(self, account, event_id, outcome):
        outcome = outcome.strip()
        if not 1 <= len(outcome) <= 200:
            raise UserError("请填写 1–200 字的处理说明。")
        scope, args = self._scope(account, nullable=True)
        now = self.service.clock()
        with self.db.connection(write=True) as db:
            event = db.execute(
                """SELECT e.student_id FROM events e LEFT JOIN students s ON s.id = e.student_id
                   WHERE e.id = ? AND e.anomaly = 1 AND e.resolved_at IS NULL""" + scope, (event_id, *args),
            ).fetchone()
            if event is None:
                raise UserError("此异常已处理或超出管理范围。")
            db.execute("UPDATE events SET resolved_at = ?, resolution = ? WHERE id = ?", (now, outcome, event_id))
            self.service.event(db, now, "review", student=event["student_id"],
                               detail=f"{account['username']} 处理事件 #{event_id}")
