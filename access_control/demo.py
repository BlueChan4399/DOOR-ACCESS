from threading import Lock
from time import monotonic

from .sensors.passage import DirectionSequence

DEMO_PASSWORD = "Demo-Access-2026"
DEMO_CARDS = ("10A10001", "10A10002", "10A10003", "10A10004")


def seed_demo(runtime):
    if runtime.people.account("demo") is None:
        runtime.people.set_staff("demo", DEMO_PASSWORD, "admin")
    for index, card in enumerate(DEMO_CARDS, 1):
        student_id = f"DEMO{index}"
        if runtime.people.get_student(student_id) is None:
            runtime.people.save_student(student_id, {
                "name": f"演示成员 {index}", "building": runtime.reports.building,
                "room": f"10{index}", "department": "科创实践", "card": card,
            }, "demo", create=True)


class ModelRig:
    def __init__(self):
        self._lock = Lock()
        self._opened = False
        self._crossing = None

    def door(self, opened):
        with self._lock:
            self._opened = opened

    def reed(self):
        with self._lock:
            return not self._opened

    def cross(self, direction):
        with self._lock:
            if not self._opened:
                raise ValueError("请先打开模型门。")
            if self._crossing is not None:
                raise ValueError("正在检测上一位，请稍候。")
            sequence = DirectionSequence.IN if direction == "in" else DirectionSequence.OUT
            self._crossing = (monotonic(), sequence)

    def beams(self):
        with self._lock:
            if self._crossing is None:
                return DirectionSequence.CLEAR
            started, sequence = self._crossing
            step = int((monotonic() - started) / 0.23)
            if step >= len(sequence) - 1:
                self._crossing = None
                return DirectionSequence.CLEAR
            return sequence[step]

    def servo(self, open_pulse):
        return ModelServo(self, open_pulse)


class ModelServo:
    def __init__(self, rig, open_pulse):
        self.rig = rig
        self.open_pulse = open_pulse

    def set_pulse(self, pulse):
        self.rig.door(pulse == self.open_pulse)

    def close(self):
        self.rig.door(False)
