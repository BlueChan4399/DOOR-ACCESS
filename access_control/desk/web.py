from __future__ import annotations

import csv
import hmac
import io
import json
import re
import secrets
import time
from collections import deque
from datetime import date, timedelta
from functools import wraps
from threading import Lock

from flask import Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for

from ..state import MATCH_FAILED_MESSAGE
from .policy import DORM_BUILDINGS, UserError, local_stamp
from .reports import CAMPUS_DEPARTMENTS, EVENT_LABELS

METHOD = {"face": "人脸", "demo_face": "演示人脸", "rfid": "刷卡", "staff": "宿管补录"}
KIND = {"auto": "自动登记", "manual": "宿管补录"}
COMMAND = {
    "queued": "待执行", "running": "执行中", "completed": "动作完成", "covered": "沿用开门窗口",
    "expired": "已过期", "rejected": "已拒绝", "fault": "执行故障", "unknown": "结果未知",
}
DEVICE = {"camera": "人脸摄像头", "rfid": "RFID 读卡器", "servo": "舵机"}
HEALTH = {"online": "正常", "simulated": "正常", "off": "未启用", "error": "故障", "starting": "启动中"}
DOOR = {"open": "门已打开", "closed": "门已关好", "unknown": "门状态待确认", "disabled": "门禁运行中"}
ROLE = {"admin": "管理员", "manager": "宿管", "counselor": "辅导员"}
LOGIN_ROLES = {
    "manager": {
        "label": "宿管", "code": "DORM",
        "description": "使用管理员分配的宿管账号登录，查看本人负责楼栋的学生登记。",
        "username_label": "宿管账号",
    },
    "counselor": {
        "label": "辅导员", "code": "ADVISER",
        "description": "使用教工号登录，查看授权学院和班级的学生登记。",
        "username_label": "教工号",
    },
    "admin": {
        "label": "管理员", "code": "ADMIN",
        "description": "管理员登录，可维护账号、权限和全部学生数据。",
        "username_label": "管理员账号",
    },
}


FACE_PROMPTS = {
    "starting": "正在启动摄像头",
    "empty": "请面向摄像头",
    "still": "请保持静止",
    "near": "请靠近摄像头",
    "pose": "请正视摄像头",
    "multiple": "请逐人验证",
    "checking": "正在识别",
    "success": "识别成功",
    "failed": MATCH_FAILED_MESSAGE,
    "retry": "即将重试",
    "leave": "请先离开镜头",
    "enroll": "正在录入人脸",
    "error": "摄像头或模型异常，请刷卡",
}


FACE_HINTS = {
    "still": "请正视摄像头",
    "near": "请正视摄像头",
    "pose": "请将头摆正，双眼平视镜头",
    "multiple": "请单人入镜，正视摄像头",
    "checking": "请保持不动，稍候片刻",
    "success": "人脸验证通过",
    "failed": "请面向摄像头",
    "retry": "请正视摄像头或刷卡",
    "leave": "下一位请稍候",
    "enroll": "请轻微转头",
}


def masked_name(name):
    """Surname, then * for each hidden character, then the last character."""
    compound = ("欧阳", "上官", "司马", "诸葛", "东方", "皇甫", "令狐", "慕容")
    surname = name[:2] if name.startswith(compound) else name[:1]
    given = name[len(surname):]
    if len(given) <= 1:
        return surname + "*"
    return surname + "*" * (len(given) - 1) + given[-1]


class LoginAttempts:
    def __init__(self):
        self.entries = {}
        self.lock = Lock()

    def allow(self, address):
        now = time.monotonic()
        with self.lock:
            if len(self.entries) >= 1024:
                self.entries = {ip: attempts for ip, attempts in self.entries.items() if now - attempts[-1] < 60}
                if address not in self.entries and len(self.entries) >= 1024:
                    return False
            attempts = self.entries.setdefault(address, deque())
            while attempts and attempts[0] <= now - 60:
                attempts.popleft()
            if len(attempts) >= 8:
                return False
            attempts.append(now)
            return True

    def clear(self, address):
        with self.lock:
            self.entries.pop(address, None)


def create_app(runtime, secret):
    app = Flask(__name__)
    cloud = runtime.config.mode == "cloud_admin"
    if cloud and runtime.config.web.get("trust_proxy", False):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    cloud_reads = {
        "index", "dashboard", "registrations", "export_csv", "roster",
        "access_log", "anomalies", "accounts", "static", "login",
    }
    app.config.update(
        SECRET_KEY=secret, SESSION_COOKIE_NAME="door_cloud_session" if cloud else "door_model_session", SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=runtime.config.web["secure_cookie"],
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8), SESSION_REFRESH_EACH_REQUEST=False,
        MAX_CONTENT_LENGTH=32_768,
    )
    people, reports, service = runtime.people, runtime.reports, runtime.service
    sensors_enabled = runtime.config.demo or any(
        runtime.config.sensors.get(name, {}).get("enabled", False)
        for name in ("reed", "beam_a", "beam_b")
    )
    attempts = LoginAttempts()

    def staff(*roles):
        def check(view):
            @wraps(view)
            def wrapped(*args, **kwargs):
                if not g.account:
                    return redirect(url_for("login"))
                if roles and g.account["role"] not in roles:
                    abort(403)
                if cloud and request.method in ("GET", "HEAD"):
                    with runtime.db.read_snapshot():
                        return view(*args, **kwargs)
                return view(*args, **kwargs)
            return wrapped
        return check

    def csrf():
        if not session.get("csrf"):
            session["csrf"] = secrets.token_urlsafe(24)
        return session["csrf"]

    def signature(account):
        material = json.dumps(
            {key: account.get(key) for key in (
                "username", "password_hash", "role", "scope", "email",
                "buildings", "departments", "classes", "source", "enabled",
            )}, sort_keys=True, ensure_ascii=False,
        )
        return hmac.new(secret.encode(), material.encode(), "sha256").hexdigest()

    @app.before_request
    def load_session():
        g.account = None
        g.base_account = None
        if cloud:
            read_allowed = request.method in ("GET", "HEAD") and request.endpoint in cloud_reads
            auth_allowed = request.method == "POST" and request.endpoint in ("login", "logout")
            mail_allowed = request.method == "POST" and request.endpoint == "manual_report"
            if not (read_allowed or auth_allowed or mail_allowed):
                abort(403)
        username = session.get("username")
        if username:
            account = people.account(username)
            if (account is not None and people.account_valid(account)
                    and hmac.compare_digest(session.get("revision", ""), signature(account))):
                g.account = account
                session.pop("view_role", None)
                session.pop("view_scope", None)
                session.pop("identity", None)
            else:
                session.clear()
        if request.method == "POST":
            token = session.get("csrf")
            if not token or not hmac.compare_digest(token, request.form.get("csrf", "")):
                abort(400, "页面已失效，请刷新后重试。")

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        )
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.context_processor
    def labels():
        sync = runtime.sync_status() if cloud and g.account and request.endpoint in cloud_reads else None
        return dict(csrf=csrf, demo=runtime.config.demo, cloud=cloud, sync=sync,
                    weekly_threshold=runtime.config.email["weekly_threshold"] if cloud else 3,
                    sensors_enabled=sensors_enabled,
                    method_label=METHOD, kind_label=KIND,
                    event_label=EVENT_LABELS, command_label=COMMAND, device_label=DEVICE,
                    health_label=HEALTH, door_label=DOOR, role_label=ROLE)

    @app.template_filter("stamp")
    def stamp(value):
        return local_stamp(value).strftime("%m-%d %H:%M:%S") if value is not None else "—"

    @app.template_filter("full_stamp")
    def full_stamp(value):
        return local_stamp(value).strftime("%Y-%m-%d %H:%M:%S") if value is not None else "未知"

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    def error_page(error):
        message = {400: "请求已失效，请返回上一页后刷新。", 403: "当前账号无权访问此页面。",
                   404: "没有找到此页面。"}[error.code]
        return render_template("error.html", message=message), error.code

    def today():
        return runtime.report_day() if cloud else service.nights.report_day(service.clock())

    def dates(raw_first, raw_last):
        try:
            first = date.fromisoformat(raw_first or today())
            last = date.fromisoformat(raw_last or today())
            if last < first or (last - first).days > 30 or last.year not in range(2000, 2101):
                raise ValueError()
            return first.isoformat(), last.isoformat()
        except (ValueError, OverflowError):
            flash("请选择按顺序排列、跨度不超过 31 天的日期范围。", "warn")
            return today(), today()

    @app.get("/")
    def index():
        return redirect(url_for("dashboard"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.account:
            return redirect(url_for("dashboard"))
        role = request.args.get("role", "")
        if role not in LOGIN_ROLES:
            role = ""
        if request.method == "POST":
            role = request.form.get("role", "")
            if role not in LOGIN_ROLES:
                role = ""
            source = request.remote_addr or ""
            if not attempts.allow(source):
                return render_template("login.html", roles=LOGIN_ROLES, role=role,
                                       error="尝试次数过多，请稍后再试。"), 429
            account = people.login(request.form.get("username", "").strip(), request.form.get("password", ""))
            if account and (not role or account["role"] == role):
                attempts.clear(source)
                session.clear()
                session.permanent = True
                session["username"] = account["username"]
                session["revision"] = signature(account)
                return redirect(url_for("dashboard"))
            error = "身份与账号不匹配，请检查身份和账号。" if account else "账号或密码错误。"
            return render_template("login.html", roles=LOGIN_ROLES, role=role, error=error), 401
        return render_template("login.html", roles=LOGIN_ROLES, role=role)

    @app.post("/logout")
    @staff()
    def logout():
        session.clear()
        return redirect(url_for("login"))

    def kiosk_preview_enabled():
        camera = runtime.config.camera
        return (not runtime.config.demo and camera["enabled"] and camera.get("preview_enabled", False)
                and request.remote_addr == "127.0.0.1"
                and request.host.partition(":")[0] == "127.0.0.1")

    @app.get("/door")
    def kiosk():
        return render_template("door.html", status=kiosk_state(), preview=kiosk_preview_enabled())

    @app.get("/api/door/preview.jpg")
    def kiosk_preview():
        if not kiosk_preview_enabled():
            abort(404)
        frame = runtime.face.preview_frame()
        if frame is None:
            return Response(status=503)
        return Response(frame, mimetype="image/jpeg", headers={"Cross-Origin-Resource-Policy": "same-origin"})

    @app.get("/api/door")
    def kiosk_state():
        status = runtime.state.snapshot()
        message = status["message"]
        name = runtime.state.greeting()
        if name and status["level"] == "ok" and request.remote_addr in ("127.0.0.1", "::1"):
            message = f"您好，{masked_name(name)}！"
        door_label = "" if status["door"] == "disabled" else DOOR[status["door"]]
        face = runtime.face.feedback if kiosk_preview_enabled() else None
        hint = "请刷卡或刷脸"
        level = status["level"]
        if face:
            prompt = FACE_PROMPTS[face]
            if level == "neutral":
                message, level = prompt, face
                hint = FACE_HINTS.get(face, "")
            else:
                hint = {
                    "near": "请靠近并正视摄像头",
                    "multiple": "请逐人正视摄像头",
                    "failed": FACE_HINTS["failed"],
                    "success": "人脸验证通过",
                }.get(face, prompt)
        return {"door": status["door"], "door_label": door_label, "message": message,
                "level": level, "hint": hint, "face": face, "late": bool(service.nights.current(service.clock())),
                "time": local_stamp(service.clock()).strftime("%H:%M:%S")}

    if cloud:
        from ..manual_mail import mail_departments

        @app.post("/admin/manual-report")
        @staff("admin")
        def manual_report():
            from ..manual_mail import request_report

            if "confirm" not in request.form:
                kind = request.form.get("kind")
                department = request.form.get("department")
                try:
                    day = date.fromisoformat(request.form.get("day", ""))
                except ValueError:
                    abort(400)
                if (kind not in ("weekly", "monthly") or not 2000 <= day.year <= 2100
                        or not department or department not in mail_departments(reports, g.account)):
                    abort(400)
                email = runtime.config.email
                periods = reports.periods(g.account, day.isoformat(), email["weekly_threshold"],
                                          email["monthly_threshold"])
                period = periods[0 if kind == "weekly" else 1]
                job = dict(kind=kind, day=day.isoformat(), department=department,
                           threshold=period["threshold"])
                token = secrets.token_urlsafe(24)
                session["manual_report"] = (token, time.time(), job)
                return render_template("confirm_report.html", job=job, period=period, token=token)

            pending = session.pop("manual_report", None)
            if not pending or pending[0] != request.form["confirm"] or time.time() - pending[1] > 300:
                abort(400)
            job = pending[2]
            label = "周报" if job["kind"] == "weekly" else "月报"
            try:
                result = request_report(job)
                if "error" in result:
                    flash(result["error"], "warn")
                elif not any(result.values()):
                    flash("没有符合条件的辅导员或达标学生，未发送。", "warn")
                else:
                    flash(f"{job['department']}{label}：成功 {result['sent']} 封，"
                          f"失败 {result['failed']} 封，未设置邮箱 {result['no_email']} 人。",
                          "warn" if result["failed"] or result["no_email"] else "ok")
            except (OSError, ValueError, KeyError):
                flash("邮件服务不可用或响应超时，结果未确认，请核对后再试。", "warn")
            return redirect(url_for("dashboard", day=job["day"]))

    @app.get("/admin")
    @staff()
    def dashboard():
        _, day = dates(request.args.get("day"), request.args.get("day"))
        metrics = reports.summary(
            g.account, day,
            include_hardware=not cloud or runtime.hardware_sync_available,
        )
        if cloud:
            periods = reports.periods(g.account, day, runtime.config.email["weekly_threshold"],
                                      runtime.config.email["monthly_threshold"])
            return render_template("dashboard.html", day=day, metrics=metrics, periods=periods,
                                   mail_departments=(mail_departments(reports, g.account)
                                                     if g.account["role"] == "admin" else []),
                                   devices={}, gate_status="offline", gate_label="云端查询模式")
        snapshot = runtime.state.snapshot()
        devices = {
            key: snapshot["devices"].get(key, {"status": "starting", "detail": ""})
            for key in DEVICE
        }
        statuses = {item["status"] for item in devices.values()}
        if "error" in statuses:
            gate_status, gate_label = "error", "门禁故障"
        elif "starting" in statuses:
            gate_status, gate_label = "starting", "门禁启动中"
        else:
            gate_status, gate_label = "online", "门禁运行中"
        return render_template(
            "dashboard.html", day=day, metrics=metrics, devices=devices,
            gate_status=gate_status, gate_label=gate_label,
            recent=reports.commands(g.account, day, day, limit=6),
        )

    def record_filters():
        first, last = dates(request.args.get("first"), request.args.get("last"))
        role = g.account["role"]
        return {
            "first": first, "last": last, "method": request.args.get("method", "")[:20],
            "name": request.args.get("name", "").strip()[:60],
            "student_id": request.args.get("student_id", "").strip()[:60],
            "department": "" if role == "counselor" else request.args.get("department", "").strip()[:60],
            "building": "" if role == "manager" else request.args.get("building", "").strip()[:60],
            "class_name": request.args.get("class_name", "").strip()[:60],
            "kind": request.args.get("kind", "")[:10],
        }

    @app.get("/admin/registrations")
    @staff()
    def registrations():
        account = g.account
        filters = record_filters()
        rows = reports.registrations(account, **filters, limit=201)
        fixed_building = fixed_department = None
        if account["role"] == "manager":
            fixed_building = "、".join(account["buildings"]) or account["scope"] or "未分配楼栋"
        if account["role"] == "counselor":
            departments = account["departments"] or reports.scoped_departments(account)
            fixed_department = "、".join(departments) or "按班级授权"
        return render_template(
            "registrations.html", filters=filters, rows=rows[:200], limited=len(rows) > 200,
            building_options=DORM_BUILDINGS, department_options=CAMPUS_DEPARTMENTS,
            fixed_building=fixed_building, fixed_department=fixed_department,
        )

    @app.get("/admin/registrations.csv")
    @staff(*(() if cloud else ("admin", "manager")))
    def export_csv():
        rows = reports.registrations(g.account, **record_filters())
        buffer = io.StringIO()
        out = csv.writer(buffer)

        def cell(value):
            if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
                return "'" + value
            return value

        out.writerow(["晚归日期", "学号", "姓名", "楼栋", "宿舍", "学院", "班级", "识别方式", "登记方式", "登记时间", "备注"])
        for row in rows:
            out.writerow([cell(value) for value in (
                row["night"], row["student_id"], row["name"], row["building"], row["room"],
                row["department"], row["class_name"],
                METHOD[row["method"]], KIND[row["kind"]], local_stamp(row["created_at"]).isoformat(), row["note"],
            )])
        return Response("\ufeff" + buffer.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=late-returns.csv"})

    @app.post("/admin/registrations/manual")
    @staff("admin", "manager")
    def manual_registration():
        form = request.form
        try:
            reports.manual(g.account, form.get("student_id", "").strip(), form.get("night", ""),
                           form.get("note", ""))
        except ValueError as exc:
            flash(str(exc) if isinstance(exc, UserError) else "请填写有效的补录日期。", "warn")
        else:
            flash("已补录晚归记录。", "ok")
        return redirect(url_for("registrations"))

    @app.get("/admin/access")
    @staff()
    def access_log():
        first, last = dates(request.args.get("first"), request.args.get("last"))
        return render_template("access.html", first=first, last=last, rows=reports.commands(g.account, first, last),
                               events=reports.recognition_results(g.account, first, last))

    @app.get("/admin/anomalies")
    @staff()
    def anomalies():
        first, last = dates(request.args.get("first"), request.args.get("last"))
        return render_template("anomalies.html", first=first, last=last,
                               rows=reports.events(g.account, first, last, anomalies=True))

    @app.post("/admin/anomalies/<int:event_id>/review")
    @staff("admin", "manager")
    def review(event_id):
        try:
            reports.review(g.account, event_id, request.form.get("resolution", ""))
        except UserError as exc:
            flash(str(exc), "warn")
        else:
            flash("已记录处理结果。", "ok")
        return redirect(url_for("anomalies"))

    @app.get("/admin/people")
    @staff(*(() if cloud else ("admin",)))
    def roster():
        if cloud:
            filters = {key: request.args.get(key, "").strip()[:60]
                       for key in ("name", "student_id", "building", "department", "class_name")}
            return render_template("people.html", students=reports.roster(g.account, **filters), filters=filters)
        return render_template("people.html", students=people.roster())

    @app.route("/admin/people/new", methods=["GET", "POST"])
    @staff("admin")
    def new_student():
        if request.method == "POST":
            try:
                student_id = request.form.get("student_id", "")
                people.save_student(student_id, request.form, g.account["username"], create=True)
            except UserError as exc:
                flash(str(exc), "warn")
                return render_template("person.html", student=request.form, creating=True), 422
            return redirect(url_for("person", student_id=student_id.strip()))
        return render_template("person.html", student={"building": reports.building}, creating=True)

    @app.route("/admin/people/<student_id>", methods=["GET", "POST"])
    @staff("admin")
    def person(student_id):
        student = people.get_student(student_id)
        if not student:
            abort(404)
        if request.method == "POST":
            try:
                people.save_student(student_id, request.form, g.account["username"])
            except UserError as exc:
                flash(str(exc), "warn")
                values = dict(student)
                values.update(request.form)
                return render_template("person.html", student=values, creating=False), 422
            flash("人员信息已保存。", "ok")
            return redirect(url_for("person", student_id=student_id))
        return render_template("person.html", student=student, creating=False)

    @app.post("/admin/people/<student_id>/enable")
    @staff("admin")
    def enable_student(student_id):
        try:
            enabled = request.form.get("enabled") == "1"
            if not enabled:
                runtime.face.cancel(student_id)
            people.set_enabled(student_id, enabled, g.account["username"])
        except UserError as exc:
            flash(str(exc), "warn")
        else:
            flash("人员已启用。" if enabled else "人员已停用。", "ok")
        return redirect(url_for("person", student_id=student_id))

    @app.post("/admin/people/<student_id>/face")
    @staff("admin")
    def face_action(student_id):
        student = people.get_student(student_id)
        if student is None:
            abort(404)
        try:
            action = request.form.get("action")
            if action == "enroll":
                if not student["enabled"] or request.form.get("consent") != "yes":
                    raise UserError("请先启用该学生，并确认本人同意采集。")
                runtime.face.start_enrollment(student_id, g.account["username"])
            elif action == "delete":
                runtime.face.cancel(student_id)
                people.replace_face(student_id, [], g.account["username"])
                flash("已删除人脸特征。", "ok")
            elif action == "cancel":
                runtime.face.cancel(student_id)
            else:
                abort(400)
        except ValueError as exc:
            flash(str(exc), "warn")
        return redirect(url_for("person", student_id=student_id))

    @app.get("/api/admin/people/<student_id>/face")
    @staff("admin")
    def face_status(student_id):
        return runtime.face.status(student_id) or {"status": "idle", "message": "等待采集。"}

    @app.get("/api/admin/recent-card")
    @staff("admin")
    def recent_card():
        return {"card": runtime.state.recent_card()}

    def account_form_values(account=None, form=None, creating=False):
        if form is not None:
            return {
                "username": form.get("username", ""),
                "role": form.get("role", ""),
                "email": form.get("email", ""),
                "buildings": form.get("buildings", ""),
                "departments": form.get("departments", ""),
                "classes": form.get("classes", ""),
            }
        account = account or {}
        return {
            "username": account.get("username", "") if not creating else "",
            "role": account.get("role", "") if not creating else "manager",
            "email": account.get("email", ""),
            "buildings": "、".join(account.get("buildings", [])),
            "departments": "、".join(account.get("departments", [])),
            "classes": "、".join(account.get("classes", [])),
        }

    def requested_scopes():
        def split(value):
            return [part.strip() for part in re.split(r"[\n,，、;；]+", value or "") if part.strip()]
        return (split(request.form.get("buildings", "")),
                split(request.form.get("departments", "")),
                split(request.form.get("classes", "")))

    @app.get("/admin/accounts")
    @staff("admin")
    def accounts():
        return render_template("accounts.html", accounts=people.accounts())

    @app.route("/admin/accounts/new", methods=["GET", "POST"])
    @staff("admin")
    def account_new():
        if request.method == "POST":
            buildings, departments, classes = requested_scopes()
            try:
                people.save_account(
                    request.form.get("username", ""), request.form.get("role", ""),
                    request.form.get("password", ""), request.form.get("email", ""),
                    buildings, departments, classes, create=True,
                )
            except UserError as exc:
                flash(str(exc), "warn")
                return render_template("account_form.html", account=account_form_values(form=request.form),
                                       creating=True, role_label=ROLE), 422
            flash("账号已创建。", "ok")
            return redirect(url_for("accounts"))
        return render_template("account_form.html", account=account_form_values(creating=True),
                               creating=True, role_label=ROLE)

    @app.route("/admin/accounts/<username>", methods=["GET", "POST"])
    @staff("admin")
    def account_edit(username):
        account = people.account(username)
        if account is None:
            abort(404)
        if request.method == "POST":
            buildings, departments, classes = requested_scopes()
            try:
                people.save_account(
                    account["username"], request.form.get("role", ""),
                    request.form.get("password", ""), request.form.get("email", ""),
                    buildings, departments, classes, create=False,
                )
            except UserError as exc:
                flash(str(exc), "warn")
                return render_template("account_form.html",
                                       account=account_form_values(account, request.form),
                                       creating=False, role_label=ROLE), 422
            flash("账号已更新。", "ok")
            return redirect(url_for("accounts"))
        return render_template("account_form.html", account=account_form_values(account),
                               creating=False, role_label=ROLE)

    @app.post("/admin/accounts/<username>/enabled")
    @staff("admin")
    def account_enabled(username):
        if cloud:
            abort(403)
        try:
            people.set_account_enabled(username, request.form.get("enabled") == "1")
        except UserError as exc:
            flash(str(exc), "warn")
        else:
            flash("账号状态已更新。", "ok")
        return redirect(url_for("accounts"))

    @app.post("/admin/accounts/<username>/delete")
    @staff("admin")
    def account_delete(username):
        if cloud:
            abort(403)
        try:
            people.delete_account(username)
        except UserError as exc:
            flash(str(exc), "warn")
        else:
            flash("账号已删除。", "ok")
        return redirect(url_for("accounts"))

    return app
