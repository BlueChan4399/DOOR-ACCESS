import copy
import json
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

from access_control.cloud_admin import (
    CloudRuntime, create_account, initialize_auth, reset_password,
)
from access_control.desk.database import Database
from access_control.desk.notifications import Notifications
from access_control.desk.people import People
from access_control.desk.policy import SHANGHAI, UserError
from access_control.desk.reports import CAMPUS_DEPARTMENTS, Reports
from access_control.desk.web import create_app
from access_control.manual_mail import Dispatcher, request_report
from access_control.settings import load_config
from sync.sync_export import export_snapshot
from sync.sync_import import import_snapshot

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "virtual-test-password"
FIRST = "2026-12-01"
LAST = "2026-12-16"
NOW = datetime(2026, 12, 16, 12, tzinfo=SHANGHAI).timestamp()
DATE_ARGS = f"first={FIRST}&last={LAST}"


class CloudAdminTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config_path = self.root / "cloud.toml"
        config_text = (ROOT / "config/cloud-admin.example.toml").read_text(encoding="utf-8")
        self.config_path.write_text(config_text.replace("../.local/mail-server", "mail")
                                   .replace("../.local/cloud-admin", "auth"), encoding="utf-8")
        self.config = load_config(self.config_path)
        self.board = Database(self.root / "board.sqlite3")
        self.board.initialize("board")
        self.cloud = Database(self.config.data_dir / "access.sqlite3")
        self.cloud.initialize("board")
        with self.board.connection(write=True) as db:
            db.executemany("""
                INSERT INTO students(id,name,building,room,department,class_name,card)
                VALUES (?,?,?,?,?,?,?)
            """, [
                ("FAKE-A", "虚拟甲", "测试楼A", "001", "测试学院", "测试一班", "SYNTHETIC-CARD-A"),
                ("FAKE-B", "虚拟乙", "测试楼B", "002", "另一学院", "测试二班", "SYNTHETIC-CARD-B"),
                ("FAKE-C", "虚拟丙", "测试楼B", "003", "测试学院", "测试三班", None),
            ])
            db.execute("INSERT INTO face_samples(student_id,vector) VALUES (?,?)", ("FAKE-A", bytes(512)))
            db.execute("""
                INSERT INTO accounts(username,password_hash,role,email,scope_departments,scope_classes)
                VALUES ('advisor','SYNTHETIC_BOARD_HASH','counselor','virtual@example.invalid',?,?)
            """, (json.dumps(["测试学院"], ensure_ascii=False), json.dumps(["测试一班"], ensure_ascii=False)))
            db.execute("INSERT INTO accounts(username,password_hash,role) VALUES ('board-admin','SYNTHETIC_BOARD_HASH','admin')")
            db.executemany("""
                INSERT INTO registrations(student_id,night,note,method,kind,created_at)
                VALUES (?,?,?,'rfid','auto',?)
            """, [("FAKE-A", f"2026-12-{day:02d}", "PRIVATE-TEST-NOTE", NOW) for day in range(1, 17)]
                + [("FAKE-B", LAST, "", NOW), ("FAKE-C", LAST, "", NOW)])
        self.payload = export_snapshot(self.board.path, lambda: NOW)
        self.assertTrue(import_snapshot(self.cloud.path, self.payload, lambda: NOW))
        self.auth = initialize_auth(self.config)
        for username, role, scopes in (
            ("rootadmin", "admin", {}),
            ("dorm", "manager", {"buildings": ["测试楼A"]}),
            ("advisor", "counselor", {"departments": ["测试学院"], "classes": ["测试一班"]}),
        ):
            create_account(self.auth, username, PASSWORD, role, **scopes)
        self.now = NOW
        self.runtime = CloudRuntime(self.config, clock=lambda: self.now)
        self.app = create_app(self.runtime, "synthetic-session-secret")
        self.app.testing = True

    def login(self, username, role, password=PASSWORD):
        client = self.app.test_client()
        page = client.get("/login?role=" + role)
        token = re.search(r'name="csrf" value="([^"]+)"', page.get_data(as_text=True)).group(1)
        response = client.post("/login", data={"username": username, "password": password,
                                                 "role": role, "csrf": token})
        self.assertEqual(response.status_code, 302)
        return client

    def test_all_roles_scope_search_dashboard_and_exports(self):
        for username, role in (("rootadmin", "admin"), ("dorm", "manager"), ("advisor", "counselor")):
            with self.subTest(role=role):
                client = self.login(username, role)
                for route in ("/admin", "/admin/people", "/admin/registrations?" + DATE_ARGS,
                              "/admin/registrations.csv?" + DATE_ARGS):
                    response = client.get(route)
                    self.assertEqual(response.status_code, 200)
                    body = response.get_data(as_text=True)
                    self.assertIn("虚拟甲", body)
                    if role == "admin" and route != "/admin":
                        self.assertIn("虚拟乙", body)
                        self.assertIn("虚拟丙", body)
                    else:
                        self.assertNotIn("虚拟乙", body)
                        self.assertNotIn("虚拟丙", body)
                    self.assertNotIn("PRIVATE-TEST-NOTE", body)
                dashboard = client.get("/admin?day=" + LAST).get_data(as_text=True)
                self.assertIn("本周频繁晚归学生", dashboard)
                self.assertIn("本月频繁晚归学生", dashboard)
                self.assertIn("frequent-row", dashboard)
                self.assertNotIn("近期通行", dashboard)
                self.assertIn("最近成功同步", dashboard)
                filtered = client.get("/admin/registrations?" + DATE_ARGS + "&student_id=FAKE-B").get_data(as_text=True)
                if role == "admin":
                    self.assertIn("虚拟乙", filtered)
                else:
                    self.assertNotIn("虚拟乙", filtered)
                self.assertNotIn("虚拟甲", filtered)
                csv = client.get("/admin/registrations.csv?" + DATE_ARGS + "&name=虚拟甲")
                self.assertIn("attachment", csv.headers["Content-Disposition"])
                self.assertIn("虚拟甲", csv.get_data(as_text=True))
                self.assertNotIn("虚拟乙", csv.get_data(as_text=True))
                self.assertIn("no-store", csv.headers["Cache-Control"])

    def test_hardware_mutations_and_unlisted_routes_blocked_even_with_csrf(self):
        self.assertIsNone(self.runtime.notifications)
        self.assertFalse(hasattr(self.runtime, "face"))
        self.assertFalse(hasattr(self.runtime, "actuator"))
        client = self.login("rootadmin", "admin")
        page = client.get("/admin").get_data(as_text=True)
        token = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        for route in ("/door", "/api/door", "/api/door/preview.jpg",
                      "/admin/people/new", "/admin/people/FAKE-A", "/api/admin/people/FAKE-A/face",
                      "/api/admin/recent-card", "/admin/accounts/new",
                      "/admin/accounts/rootadmin", "/demo"):
            self.assertEqual(client.get(route).status_code, 403, route)
        for route in ("/admin/registrations/manual", "/admin/anomalies/1/review", "/admin/people/new",
                      "/admin/people/FAKE-A", "/admin/people/FAKE-A/enable", "/admin/people/FAKE-A/face",
                      "/admin/accounts/new", "/admin/accounts/rootadmin", "/demo"):
            self.assertEqual(client.post(route, data={"csrf": token}).status_code, 403, route)
        for route in ("/admin", "/admin/people", "/admin/registrations.csv"):
            self.assertEqual(self.app.test_client().get(route).status_code, 302)
        with self.assertRaises(sqlite3.OperationalError):
            with self.runtime.db.connection() as db:
                db.execute("DELETE FROM registrations")
        with self.assertRaises(ValueError):
            with self.runtime.db.connection(write=True):
                pass

    def test_cloud_read_pages_and_account_listing(self):
        anonymous = self.app.test_client()
        for route in ("/admin/access", "/admin/anomalies", "/admin/accounts"):
            self.assertEqual(anonymous.get(route).status_code, 302)
        for username, role in (("rootadmin", "admin"), ("dorm", "manager"), ("advisor", "counselor")):
            client = self.login(username, role)
            for route in ("/admin/access?" + DATE_ARGS, "/admin/anomalies?" + DATE_ARGS):
                response = client.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertIn("门禁", response.get_data(as_text=True))
            if role == "admin":
                response = client.get("/admin/accounts")
                self.assertEqual(response.status_code, 200)
                body = response.get_data(as_text=True)
                self.assertIn("rootadmin", body)
                self.assertIn("dorm", body)
                self.assertIn("板端同步账号", body)
                self.assertNotIn("password_hash", body)
            else:
                self.assertEqual(client.get("/admin/accounts").status_code, 403)

    def test_sync_allowlist_idempotence_and_auth_and_notification_log_isolation(self):
        serialized = json.dumps(self.payload)
        self.assertEqual(self.payload["version"], 3)
        self.assertEqual(self.payload["student_status"][0]["face_enrolled"], 1)
        self.assertEqual(self.payload["student_status"][0]["rfid_bound"], 1)
        for excluded in ("SYNTHETIC-CARD", "SYNTHETIC_BOARD_HASH", "PRIVATE-TEST-NOTE",
                         "password_hash", "vector"):
            self.assertNotIn(excluded, serialized)
        self.assertIn('"board-admin"', serialized)
        with self.cloud.connection(write=True) as db:
            db.execute("""
                INSERT INTO notification_log(kind,period,account,status,sent_at)
                VALUES ('weekly','virtual-period','advisor','sent',?)
            """, (NOW,))
        before = self.runtime.people.account("advisor")
        self.assertFalse(import_snapshot(self.cloud.path, self.payload, lambda: NOW + 1))
        newer = copy.deepcopy(self.payload)
        newer["exported_at"] += 10
        newer["accounts"][0]["scope_classes"] = "[]"
        newer["accounts"][0]["scope_departments"] = json.dumps(["测试学院", "另一学院"])
        self.assertTrue(import_snapshot(self.cloud.path, newer, lambda: NOW + 10))
        self.assertEqual(before, self.runtime.people.account("advisor"))
        self.assertIsNone(self.runtime.people.login("board-admin", PASSWORD))
        self.assertEqual(len(self.runtime.reports.roster(before)), 1)
        with self.cloud.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM registrations").fetchone()[0], 18)
            status = db.execute(
                "SELECT face_enrolled, rfid_bound FROM sync_student_status WHERE student_id='FAKE-A'"
            ).fetchone()
            self.assertEqual(tuple(status), (1, 1))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM notification_log").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT password_hash FROM accounts").fetchone()[0], "!")
        bad = copy.deepcopy(newer)
        bad["exported_at"] += 1
        bad["registrations"].append(dict(bad["registrations"][0], id=9999, student_id="MISSING"))
        with self.assertRaises(sqlite3.IntegrityError):
            import_snapshot(self.cloud.path, bad, lambda: NOW + 11)
        with self.assertRaises(ValueError):
            import_snapshot(self.cloud.path, self.payload, lambda: NOW + 11)
        with self.cloud.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM registrations").fetchone()[0], 18)
            self.assertEqual(float(db.execute("SELECT value FROM metadata WHERE key='mail_sync_exported_at'").fetchone()[0]), NOW + 10)
        self.assertEqual(self.runtime.people.login("advisor", PASSWORD)["role"], "counselor")

        # A board reset or partial snapshot cannot erase already synchronized history.
        for empty in (True, False):
            incomplete = copy.deepcopy(newer)
            incomplete["exported_at"] += 2
            if empty:
                incomplete.update(students=[], accounts=[], registrations=[])
            else:
                incomplete["registrations"] = incomplete["registrations"][1:]
            with self.assertRaisesRegex(ValueError, "remove synchronized"):
                import_snapshot(self.cloud.path, incomplete, lambda: NOW + 12)
        with self.cloud.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM students").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM registrations").fetchone()[0], 18)
            self.assertEqual(float(db.execute("SELECT value FROM metadata WHERE key='mail_sync_exported_at'").fetchone()[0]), NOW + 10)

    def test_password_reset_and_invalid_scopes(self):
        client = self.login("advisor", "counselor")
        original = self.runtime.people.account("advisor")
        reset_password(self.auth, "advisor", "new-virtual-password")
        self.assertEqual(client.get("/admin").status_code, 302)
        new = self.runtime.people.account("advisor")
        self.assertNotEqual(original["password_hash"], new["password_hash"])
        self.assertEqual(original["classes"], new["classes"])
        self.assertIsNone(self.runtime.people.login("advisor", PASSWORD))
        self.login("advisor", "counselor", "new-virtual-password")
        with self.assertRaises(UserError):
            create_account(self.auth, "no-scope", PASSWORD, "manager")
        with self.assertRaises(UserError):
            create_account(self.auth, "no-scope", PASSWORD, "counselor")
        with self.assertRaises(UserError):
            create_account(self.auth, "advisor", PASSWORD, "admin")

    def test_legacy_snapshots_leave_student_status_unavailable(self):
        for version, excluded in ((1, ("events", "commands", "student_status")),
                                  (2, ("student_status",))):
            legacy = copy.deepcopy(self.payload)
            legacy["version"] = version
            for name in excluded:
                legacy.pop(name)
            database = Database(self.root / f"legacy-v{version}.sqlite3")
            database.initialize("board")
            self.assertTrue(import_snapshot(database.path, legacy, lambda: NOW + 1))
            with database.connection() as db:
                marker = db.execute(
                    "SELECT value FROM metadata WHERE key='mail_sync_student_status'"
                ).fetchone()[0]
                self.assertEqual(marker, "0")

    def test_cloud_config_rejects_public_bind_hardware_and_email(self):
        sample = self.config_path.read_text(encoding="utf-8")
        for invalid in (sample.replace('127.0.0.1', '0.0.0.0'),
                        sample.replace('enabled = false', 'enabled = true'),
                        sample + '\n[camera]\nenabled = true\ndevice = "virtual"\n',
                        sample.replace('auth_dir = "auth"', 'auth_dir = "mail"')):
            self.config_path.write_text(invalid, encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(self.config_path)
        self.config_path.write_text(sample, encoding="utf-8")

    def test_status_and_offline_data(self):
        client = self.login("dorm", "manager")
        self.assertEqual(self.runtime.sync_status()["label"], "同步正常")
        self.now += 601
        self.assertEqual(self.runtime.sync_status()["label"], "数据可能不是最新")
        self.now += 1200
        self.assertEqual(self.runtime.sync_status()["label"], "长时间未同步")
        self.assertEqual(self.runtime.sync_status()["cutoff"], NOW)
        response = client.get("/admin/registrations?" + DATE_ARGS).get_data(as_text=True)
        self.assertIn("长时间未同步", response)
        self.assertIn("虚拟甲", response)
        with self.cloud.connection(write=True) as db:
            db.execute("DELETE FROM metadata WHERE key='mail_sync_received_at'")
        self.assertTrue(self.runtime.sync_status()["legacy"])
        with self.cloud.connection(write=True) as db:
            db.execute("INSERT OR REPLACE INTO metadata(key, value) VALUES ('mail_sync_hardware', '1')")
        self.assertTrue(self.runtime.hardware_sync_available)
        metrics = self.runtime.reports.summary(self.runtime.people.account("rootadmin"), LAST,
                                               include_hardware=self.runtime.hardware_sync_available)
        self.assertEqual(metrics["opened"], 0)
        dashboard = self.login("rootadmin", "admin").get("/admin?day=" + LAST).get_data(as_text=True)
        self.assertIn(">0 <small>次</small>", dashboard)

    def test_concurrent_sync_read_and_mail_recipient_statistics_are_consistent(self):
        account = self.runtime.people.account("rootadmin")
        newer = copy.deepcopy(self.payload)
        newer["exported_at"] += 10
        newer["students"][0]["name"] = "虚拟新名"
        with self.runtime.db.read_snapshot():
            self.assertEqual(self.runtime.reports.roster(account)[0]["name"], "虚拟甲")
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertTrue(pool.submit(import_snapshot, self.cloud.path, newer, lambda: NOW + 10).result(timeout=5))
            self.assertEqual(self.runtime.reports.roster(account)[0]["name"], "虚拟甲")
        self.assertEqual(self.runtime.reports.roster(account)[0]["name"], "虚拟新名")
        service = SimpleNamespace(db=self.cloud, clock=lambda: NOW, policy={})
        reports = Reports(service)
        notifications = Notifications(dict(self.config.email, enabled=True), People(service), reports, service)
        third = copy.deepcopy(newer)
        third["exported_at"] += 10
        third["students"][0]["name"] = "后来同步"
        third["accounts"][0]["email"] = "changed@example.invalid"
        original = reports.late_students

        def update_during_query(*args):
            self.assertTrue(import_snapshot(self.cloud.path, third, lambda: NOW + 20))
            return original(*args)

        with patch.object(reports, "late_students", side_effect=update_during_query), patch.object(notifications, "_send") as send:
            self.assertEqual(notifications._send_kind("weekly", "test-period", FIRST, LAST, 3, "本周"), ["advisor"])
        send.assert_called_once()
        recipient, _, body = send.call_args.args
        self.assertEqual(recipient, "virtual@example.invalid")
        self.assertIn("虚拟新名", body)
        self.assertNotIn("后来同步", body)
        with self.cloud.connection() as db:
            self.assertEqual(db.execute("SELECT status FROM notification_log").fetchone()[0], "sent")

    def test_all_campus_departments_and_empty_manual_report(self):
        client = self.login("rootadmin", "admin")
        page = client.get("/admin").text
        for department in CAMPUS_DEPARTMENTS:
            self.assertIn(f"<option>{department}</option>", page)
        self.assertIn("<option>测试学院</option>", page)
        with client.session_transaction() as sess:
            csrf = sess["csrf"]
        service = SimpleNamespace(db=self.runtime.db, clock=lambda: NOW, policy={})
        mail = Notifications(dict(self.config.email, enabled=True), People(service), Reports(service), service)
        route = "/admin/manual-report"
        dispatcher = Dispatcher(mail)
        with patch("access_control.manual_mail.request_report", side_effect=dispatcher.dispatch), \
                patch.object(mail, "_send") as smtp:
            for kind in ("weekly", "monthly"):
                data = dict(csrf=csrf, kind=kind, department="法学院", day=LAST)
                page = client.post(route, data=data)
                self.assertIn("法学院", page.text)
                token = re.search('name="confirm" value="([^"]+)"', page.text).group(1)
                result = client.post(route, data=dict(csrf=csrf, confirm=token), follow_redirects=True)
                self.assertIn("没有符合条件的辅导员或达标学生，未发送", result.text)
            smtp.assert_not_called()
            with self.assertRaises(ValueError):
                dispatcher.dispatch(dict(kind="weekly", department="伪造学院", day=LAST, threshold=3))

    def test_manual_report_confirmation_and_access(self):
        route = "/admin/manual-report"
        for user, role in (("dorm", "manager"), ("advisor", "counselor")):
            client = self.login(user, role)
            self.assertNotIn("手动发送", client.get("/admin").text)
            with client.session_transaction() as sess:
                csrf = sess["csrf"]
            self.assertEqual(client.post(route, data={"csrf": csrf}).status_code, 403)
        client = self.login("rootadmin", "admin")
        self.assertIn("手动发送周报", client.get("/admin").text)
        with client.session_transaction() as sess:
            csrf = sess["csrf"]
        data = dict(kind="weekly", department="测试学院", day=LAST, csrf=csrf)
        with patch("access_control.manual_mail.request_report") as send:
            for change in (dict(csrf="bad"), dict(kind="custom"), dict(day="bad"),
                           dict(department="全部"), dict(confirm="bad")):
                self.assertEqual(client.post(route, data={**data, **change}).status_code, 400)
            page = client.post(route, data=data)
            self.assertIn("确认发送周报", page.text)
            token = re.search('name="confirm" value="([^"]+)"', page.text).group(1)
            send.assert_not_called()
            send.return_value = dict(sent=1, failed=0, no_email=0)
            confirm = dict(csrf=csrf, confirm=token, department="另一学院")
            self.assertIn("成功 1 封", client.post(route, data=confirm, follow_redirects=True).text)
            self.assertEqual(client.post(route, data=confirm).status_code, 400)
            send.assert_called_once_with(dict(kind="weekly", department="测试学院", day=LAST, threshold=3))

    def test_manual_report_socket_and_timeout(self):
        job = dict(kind="monthly", day=LAST, department="测试学院", threshold=15)
        with patch("socket.socket") as connect, patch("socket.AF_UNIX", 1, create=True):
            sock = connect.return_value.__enter__.return_value
            stream = sock.makefile.return_value.__enter__.return_value
            stream.readline.return_value = b'{"sent":1,"failed":0,"no_email":0}'
            self.assertEqual(request_report(job)["sent"], 1)
            self.assertEqual(json.loads(sock.sendall.call_args.args[0]), job)
        client = self.login("rootadmin", "admin")
        client.get("/admin")
        with client.session_transaction() as sess:
            csrf = sess["csrf"]
        route = "/admin/manual-report"
        page = client.post(route, data=dict(csrf=csrf, **job))
        self.assertIn("确认发送月报", page.text)
        token = re.search('name="confirm" value="([^"]+)"', page.text).group(1)
        with patch("access_control.manual_mail.request_report", side_effect=TimeoutError):
            result = client.post(route, data=dict(csrf=csrf, confirm=token), follow_redirects=True)
            self.assertIn("结果未确认", result.text)

    def test_manual_mail_scope_dedup_and_schedule_isolation(self):
        with self.cloud.connection(write=True) as db:
            db.execute("UPDATE accounts SET scope_departments=?, scope_classes='[]' WHERE username='advisor'",
                       (json.dumps(["测试学院", "另一学院"]),))
            db.execute("""INSERT INTO registrations(student_id,night,note,method,kind,created_at)
                          SELECT 'FAKE-B',night,note,method,kind,created_at FROM registrations
                          WHERE student_id='FAKE-A' AND night < ?""", (LAST,))
            db.execute("""INSERT INTO notification_log(kind,period,account,status,sent_at)
                          VALUES ('monthly','2026-12','advisor','sent',?)""", (NOW,))
        service = SimpleNamespace(db=self.runtime.db, clock=lambda: NOW, policy={})
        mail = Notifications(dict(self.config.email, enabled=True), People(service), Reports(service), service)
        dispatcher = Dispatcher(mail)
        job = dict(kind="monthly", day=LAST, department="测试学院", threshold=mail.config["monthly_threshold"])
        with patch.object(mail, "_send") as send:
            with self.assertRaises(ValueError):
                dispatcher.dispatch(dict(job, recipient="extra@example.invalid"))
            self.assertIn("error", dispatcher.dispatch(dict(job, threshold=99)))
            self.assertEqual(dispatcher.dispatch(job)["sent"], 1)
            self.assertIn("error", dispatcher.dispatch(dict(job, day=FIRST)))
            send.assert_called_once()
            self.assertIn("虚拟甲", send.call_args.args[2])
            self.assertNotIn("虚拟乙", send.call_args.args[2])
            send.side_effect = OSError("mock failure")
            self.assertEqual(dispatcher.dispatch(dict(job, kind="weekly", threshold=3))["failed"], 1)
        with self.cloud.connection() as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT kind,period,status FROM notification_log")],
                             [("monthly", "2026-12", "sent")])

    def test_disabled_counselor_is_not_emailed(self):
        with self.cloud.connection(write=True) as db:
            db.execute("UPDATE accounts SET enabled=0 WHERE username='advisor'")
        service = SimpleNamespace(db=self.cloud, clock=lambda: NOW, policy={})
        reports = Reports(service)
        notifications = Notifications(dict(self.config.email, enabled=True), People(service), reports, service)
        with patch.object(notifications, "_send") as send:
            self.assertEqual(notifications._send_kind("weekly", "disabled-period", FIRST, LAST, 3, "本周"), [])
        send.assert_not_called()

    def test_standalone_cheroot_service_starts(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.config_path.write_text(self.config_path.read_text(encoding="utf-8").replace("port = 8000", f"port = {port}"), encoding="utf-8")
        opener = build_opener(ProxyHandler({}))
        with subprocess.Popen([sys.executable, "-m", "access_control.cloud_admin",
                               "--config", str(self.config_path), "serve"],
                              cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        with opener.open(f"http://127.0.0.1:{port}/login", timeout=1) as response:
                            self.assertEqual(response.status, 200)
                            self.assertIn("选择身份", response.read().decode())
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    if process.poll() is None:
                        process.terminate()
                    output, _ = process.communicate(timeout=5)
                    self.fail("Cheroot service failed to start: " + output.decode(errors="replace"))
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
