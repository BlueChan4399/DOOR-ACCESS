from __future__ import annotations

import calendar
import logging
import re
import smtplib
import ssl
from datetime import datetime, time
from email.message import EmailMessage

from .policy import SHANGHAI

LOG = logging.getLogger(__name__)


class Notifications:
    """每周/每月晚归名单邮件。只给有邮箱的辅导员发送；空名单不发送。"""

    def __init__(self, config, people, reports, service):
        self.config = config
        self.people = people
        self.reports = reports
        self.service = service
        self.db = service.db

    def run(self, stop):
        if not self.config.get("enabled"):
            return
        while not stop.is_set():
            try:
                self.send_due()
            except Exception:
                LOG.exception("发送晚归提醒失败")
            if stop.wait(30):
                return

    def send_due(self):
        if not self.config.get("enabled"):
            return []
        now = datetime.fromtimestamp(self.service.clock(), SHANGHAI)
        sent = []
        for kind, period, start, end, threshold, label in self._due(now):
            sent.extend(self._send_kind(kind, period, start, end, threshold, label))
        return sent

    def send_now(self, kind):
        """按当前时间发送一次，忽略星期/月末与时间点限制，供配置测试使用。"""
        if not self.config.get("enabled"):
            raise ValueError("请先在 config/local.toml 中启用 email.enabled")
        now = datetime.fromtimestamp(self.service.clock(), SHANGHAI)
        period, start, end, threshold, label = self._period(kind, now)
        return self._send_kind(kind, period, start, end, threshold, label)

    def send_test(self, recipient):
        """发送一封测试邮件，不读取学生名单，也不写入发送记录。"""
        if not self.config.get("enabled"):
            raise ValueError("请先在 config/local.toml 中启用 email.enabled")
        recipient = (recipient or "").strip()
        if not recipient or not _valid_email(recipient):
            raise ValueError("请填写有效的收件邮箱。")
        self._send(
            recipient,
            "【宿舍门禁】邮件提醒测试",
            "这是一封来自宿舍门禁系统的测试邮件。\n\n"
            "收到本邮件说明 SMTP 配置可用；测试邮件不会读取学生晚归名单，"
            "也不会写入通知发送记录。",
        )
        return recipient

    def _period(self, kind, now):
        if kind == "weekly":
            iso = now.isocalendar()
            start = now.date().fromordinal(now.date().toordinal() - now.weekday())
            end = start.fromordinal(start.toordinal() + 6)
            return (f"{iso.year}-W{iso.week:02d}", start.isoformat(), end.isoformat(),
                    self.config["weekly_threshold"], "本周")
        if kind == "monthly":
            last_day = calendar.monthrange(now.year, now.month)[1]
            start = now.date().replace(day=1)
            end = now.date().replace(day=last_day)
            return (f"{now.year}-{now.month:02d}", start.isoformat(), end.isoformat(),
                    self.config["monthly_threshold"], "本月")
        raise ValueError("未知提醒周期")

    def _due(self, now):
        due = []
        if now.weekday() == self.config["weekly_day"] and now.time() >= _hm(self.config["weekly_time"]):
            period, start, end, threshold, label = self._period("weekly", now)
            due.append(("weekly", period, start, end, threshold, label))
        last_day = calendar.monthrange(now.year, now.month)[1]
        if now.day == last_day and now.time() >= _hm(self.config["monthly_time"]):
            period, start, end, threshold, label = self._period("monthly", now)
            due.append(("monthly", period, start, end, threshold, label))
        return due

    def _send_kind(self, kind, period, start, end, threshold, label):
        sent = []
        pending = []
        # Mail recipients and their statistics must describe the same committed snapshot.
        # Release the SQLite read transaction before SMTP or notification-log writes.
        with self.db.read_snapshot():
            for account in self.people.accounts():
                if account["role"] != "counselor" or not account.get("enabled", 1):
                    continue
                if self._already_done(kind, period, account["username"]):
                    continue
                rows = (self.reports.late_students(account, start, end, threshold)
                        if account.get("email") else [])
                pending.append((account, rows))
        for account, rows in pending:
            if not account.get("email"):
                self._log(kind, period, account["username"], "no_email", "账号未设置邮箱")
                continue
            if not rows:
                self._log(kind, period, account["username"], "skipped", "本期无达到阈值的学生")
                continue
            subject = self._subject(kind, account, start, end, threshold, len(rows))
            body = self._body(kind, account, rows, start, end, threshold, label)
            try:
                self._send(account["email"], subject, body)
            except Exception as exc:
                LOG.warning("发送给 %s 的晚归提醒失败：%s", account["email"], exc)
                self._log(kind, period, account["username"], "failed", str(exc)[:200])
                continue
            self._log(kind, period, account["username"], "sent", subject)
            sent.append(account["username"])
        return sent

    def _already_done(self, kind, period, username):
        with self.db.connection() as db:
            return db.execute(
                """SELECT 1 FROM notification_log
                   WHERE kind = ? AND period = ? AND account = ?
                     AND status IN ('sent', 'skipped', 'no_email')""",
                (kind, period, username),
            ).fetchone() is not None

    def _log(self, kind, period, username, status, detail):
        with self.db.connection(write=True) as db:
            db.execute(
                """INSERT INTO notification_log(kind, period, account, status, sent_at, detail)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(kind, period, account) DO UPDATE SET
                       status = excluded.status, sent_at = excluded.sent_at, detail = excluded.detail""",
                (kind, period, username, status, self.service.clock(), detail),
            )

    def _subject(self, kind, account, start, end, threshold, count):
        scope = account.get("scope_label") or "负责范围"
        if kind == "weekly":
            return f"【本周晚归次数过多学生名单】{scope} {start} 至 {end}（{count} 人，≥{threshold} 次）"
        return f"【本月晚归次数过多学生名单】{scope} {start[:7]}（{count} 人，≥{threshold} 次）"

    def _body(self, kind, account, rows, start, end, threshold, label):
        scope = account.get("scope_label") or "您负责的班级"
        lines = [
            "您好：",
            "",
            f"以下是您负责范围（{scope}）在 {start} 至 {end} 的晚归次数过多学生名单，"
            f"统计口径为{label}晚归达到 {threshold} 次及以上，共 {len(rows)} 人：",
            "",
        ]
        for index, row in enumerate(rows, 1):
            lines.append(
                f"{index}. {row['name']}（{row['student_id']}）"
                f" {row['department']} / {row['class_name'] or '未填班级'} / "
                f"{row['building']} {row['room']}，晚归 {row['late_count']} 次"
            )
        lines.extend([
            "",
            "请及时关注并提醒学生。",
            "",
            "此邮件由宿舍门禁系统自动发送，请勿直接回复。",
        ])
        return "\n".join(lines)

    def _send(self, recipient, subject, body):
        message = EmailMessage()
        message["From"] = self.config["from_address"]
        message["To"] = recipient
        message["Subject"] = subject
        message.set_content(body)
        host = self.config["smtp_host"]
        port = self.config["smtp_port"]
        if self.config["smtp_security"] == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=15, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(host, port, timeout=15)
        with server:
            if self.config["smtp_security"] == "starttls":
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
            if self.config.get("smtp_username"):
                server.login(self.config["smtp_username"], self.config.get("smtp_password", ""))
            server.send_message(message)


def _hm(value):
    hour, minute = value.split(":", 1)
    return time(int(hour), int(minute))


def _valid_email(value):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value))
