from __future__ import annotations

import logging
from threading import Event, Thread

from .actuator.controller import Controller, Signals
from .actuator.voice import Beeper
from .demo import ModelRig
from .desk.database import Database
from .desk.notifications import Notifications
from .desk.people import People
from .desk.reports import Reports
from .desk.service import Service
from .identity.face import FaceCamera
from .identity.rc522 import GpioCardReader
from .identity.rfid import CardReader
from .identity.serial_bridge import SerialBridge
from .sensors.passage import BeamWatch, DoorWatch
from .state import MATCH_FAILED_MESSAGE, State

LOG = logging.getLogger(__name__)


class Runtime:
    def __init__(self, config):
        self.config = config
        if config.mode == "cloud_admin":
            raise ValueError("云端管理模式请使用 access_control.cloud_admin 独立入口。")
        self.db = Database(config.data_dir / "access.sqlite3")
        self.db.initialize(config.mode)
        self.state = State(config.demo or config.sensors.get("reed", {}).get("enabled", False))
        self.service = Service(self.db, config)
        self.people = People(self.service)
        self.reports = Reports(self.service)
        self.notifications = (
            Notifications(self.config.email, self.people, self.reports, self.service)
            if self.config.email.get("enabled") else None
        )
        self.rig = ModelRig() if config.demo else None
        self.beeper = Beeper(config.signals.get("beep", {}))
        self.face = FaceCamera(config.camera, config.path(config.camera.get("models_dir", "../models")),
                               self.people, self.state, self.identify, self.beeper.fail)
        self.reader = CardReader(config.rfid, self.state, self.identify)
        self.bridge = None
        if config.uno_serial:
            self.bridge = SerialBridge(config.uno_serial, self.state, self.reader.handle,
                                       report_rfid=config.rfid["mode"] == "uno")
        if config.rfid["mode"] == "rk_gpio":
            self.reader = GpioCardReader(config.rfid["spi"], self.state, self.reader.handle)
        self.door = DoorWatch(config.sensors, self.state, self.service)
        self.beams = BeamWatch(config.sensors, self.state, self.service)
        self.actuator = Controller(config.servo, self.state, self.service, self.rig, self.bridge)
        self.signals = Signals(config.signals, self.state, self.service)
        self.stopped = Event()
        self.bridge_stopped = Event()
        self.threads = []

    def identify(self, method, credential):
        result = self.service.identify(method, credential)
        if result == "queued":
            driver = self.state.snapshot()["devices"].get("servo", {}).get("status")
            if driver in ("online", "simulated"):
                self.state.notice("识别成功，已记录，请稍候", "ok")
                name = self.service.student_name(method, credential)
                self.state.greet(name)
                self.beeper.beep(face=method == "face")
            else:
                self.state.notice("身份已记录，舵机未就绪", "warn")
        elif result in ("denied", "building_denied"):
            message = MATCH_FAILED_MESSAGE
            if result == "building_denied":
                site = self.service.site_building
                message = f"仅限{site}\n住户通行" if site else "楼栋未配置\n暂无法通行"
            self.state.greet("")
            self.state.notice(message, "warn")
            self.beeper.fail()
        return result

    def start(self):
        self.service.reconcile_after_restart()
        devices = [
            ("audio", self.beeper.run, ()),
            ("door", self.door.run, (self.rig,)),
            ("beams", self.beams.run, (self.rig,)),
            ("actuator", self.actuator.run, ()),
            ("signals", self.signals.run, ()),
            ("maintenance", self._maintain, ()),
        ]
        if self.config.demo:
            self.state.device("camera", "simulated")
            self.state.device("rfid", "simulated")
        else:
            devices.append(("camera", self.face.run, ()))
            if self.bridge:
                devices.append(("uno", self.bridge.run, ()))
            if self.config.rfid["mode"] != "uno":
                devices.append(("rfid", self.reader.run, ()))
        if self.notifications:
            devices.append(("notifications", self.notifications.run, ()))
        for name, work, args in devices:
            stop = self.bridge_stopped if name == "uno" else self.stopped
            thread = Thread(target=work, name=name, args=(stop, *args), daemon=True)
            thread.start()
            self.threads.append(thread)

    def stop(self):
        self.stopped.set()
        # Keep the Uno serial link available until the actuator has gone home.
        actuator = next((thread for thread in self.threads if thread.name == "actuator"), None)
        if actuator is not None:
            actuator.join(timeout=5)
        self.bridge_stopped.set()
        for thread in self.threads:
            if thread is not actuator:
                thread.join(timeout=0.6)

    def _maintain(self, stop):
        while not stop.wait(1):
            try:
                if self.service.has_queue():
                    self.service.expire_queue()
            except Exception:
                LOG.exception("清理过期授权失败")
