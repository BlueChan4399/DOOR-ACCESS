"""Local-only manual reports. No scheduler, writable database or arbitrary recipients."""
import json
import socket
import time
from datetime import datetime
from pathlib import Path

from .desk.reports import CAMPUS_DEPARTMENTS

SOCKET = "/run/door-manual-mail/report.sock"


def mail_departments(reports, account):
    """Campus order first, then any locally named departments in the roster."""
    return tuple(dict.fromkeys((*CAMPUS_DEPARTMENTS, *reports.scoped_departments(account))))


def request_report(job):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(25)  # Return feedback before the 30s proxy timeout.
        client.connect(SOCKET)
        client.sendall(json.dumps(job).encode() + b"\n")
        with client.makefile("rb") as stream:
            return json.loads(stream.readline(2048))


class Dispatcher:
    def __init__(self, mail):
        self.mail = mail
        self.recent = {}

    def dispatch(self, job):
        if not isinstance(job, dict) or set(job) != {"kind", "day", "department", "threshold"}:
            raise ValueError
        kind, department = job["kind"], job["department"]
        anchor = datetime.strptime(job["day"], "%Y-%m-%d")
        if not 2000 <= anchor.year <= 2100 or kind not in ("weekly", "monthly"):
            raise ValueError
        if not department or department not in mail_departments(self.mail.reports, {"role": "admin"}):
            raise ValueError
        period, _, _, threshold, _ = self.mail._period(kind, anchor)
        if threshold != job["threshold"]:
            return {"error": "统计页与邮件服务阈值不一致，已取消发送。"}
        key = kind, period, department
        now = time.monotonic()
        self.recent = {k: expiry for k, expiry in self.recent.items() if expiry > now}
        if key in self.recent:
            return {"error": "该学院本期报表刚刚处理过，请勿重复发送。"}
        # The listener processes one job at a time, including slow SMTP calls.
        try:
            return self.mail.send_manual(kind, anchor, department)
        finally:
            self.recent[key] = time.monotonic() + 60


def main():
    import logging
    from .desk.database import Database
    from .desk.notifications import Notifications
    from .desk.people import People
    from .desk.reports import Reports
    from .desk.service import Service
    from .settings import load_config

    logging.basicConfig(level=logging.INFO)
    config = load_config("config/mail-server.toml")
    if not config.email["enabled"]:
        raise RuntimeError("Email disabled")
    db = Database(config.data_dir / "access.sqlite3", read_only=True)
    service = Service(db, config)
    dispatcher = Dispatcher(Notifications(config.email, People(service), Reports(service), service))
    with socket.socket(socket.AF_UNIX) as listener:
        Path(SOCKET).unlink(missing_ok=True)
        listener.bind(SOCKET)
        listener.listen(4)
        while True:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(5)
                try:
                    with conn.makefile("rb") as stream:
                        line = stream.readline(4096)
                    if not line.endswith(b"\n"):
                        raise ValueError
                    job = json.loads(line)
                    result = dispatcher.dispatch(job)
                    logging.info("Manual report %s %s %r %s", job["kind"], job["day"],
                                 job["department"], result)
                except Exception:
                    logging.exception("Manual report failed")
                    result = {"error": "处理异常，请核对邮件服务日志后再试。"}
                try:
                    conn.sendall(json.dumps(result).encode() + b"\n")
                except OSError:
                    logging.warning("Manual report client disconnected")


if __name__ == "__main__":
    main()
