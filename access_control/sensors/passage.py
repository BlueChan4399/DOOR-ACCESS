from __future__ import annotations

import logging
import time
from contextlib import ExitStack

from ..state import Door
from .gpio import Pin

LOG = logging.getLogger(__name__)


class Stable:
    def __init__(self, seconds):
        self.seconds = seconds
        self.raw = self.value = None
        self.since = 0.0

    def sample(self, value, now):
        if value != self.raw:
            self.raw = value
            self.since = now
        if now - self.since >= self.seconds:
            self.value = value
        return self.value


class DirectionSequence:
    """Count one complete two-beam crossing, after both beams clear."""

    IN = ((True, False), (True, True), (False, True), (False, False))
    OUT = ((False, True), (True, True), (True, False), (False, False))
    CLEAR = (False, False)

    def __init__(self, timeout):
        self.timeout = timeout
        self.ready = False
        self.previous = None
        self.sequence = ()
        self.step = 0
        self.since = 0.0

    def sample(self, beams, now):
        if self.sequence and now - self.since > self.timeout:
            self.ready = False
            self.sequence = ()
        if beams == self.previous:
            return ""
        self.previous = beams
        if self.sequence:
            self.step += 1
            if beams == self.sequence[self.step] and beams != self.CLEAR:
                return ""
            result = ""
            if self.step == 3 and beams == self.CLEAR:
                result = "in" if self.sequence == self.IN else "out"
            self.sequence = ()
            self.ready = beams == self.CLEAR
            return result
        if beams == self.CLEAR:
            self.ready = True
        elif self.ready:
            if beams == self.IN[0]:
                self.sequence = self.IN
            elif beams == self.OUT[0]:
                self.sequence = self.OUT
            self.ready = False
            self.step = 0
            self.since = now
        return ""


class DoorWatch:
    def __init__(self, config, state, service):
        self.config = config
        self.state = state
        self.service = service
        self.open_since = None
        self.reminded = self.alarmed = False

    def observe(self, is_closed, now):
        door = self.state.door()
        if is_closed:
            self.open_since = None
            if door.position != "closed":
                self.service.end_cycle(door, by_sensor=True)
                self.state.set_door(Door("closed"))
            return
        if door.position != "open":
            door = self.service.observe_open()
            self.state.set_door(door)
            self.open_since = now
            self.reminded = self.alarmed = False
            if not door.authorized:
                self.state.notice("检测到门被打开", "warn")
        elapsed = now - self.open_since
        if not self.reminded and elapsed >= self.service.policy["door_reminder_seconds"]:
            self.reminded = True
            self.state.notice("请随手关门", "warn", seconds=15)
        if not self.alarmed and elapsed >= self.service.policy["door_alarm_seconds"]:
            self.service.door_overdue(door)
            self.alarmed = True
            self.state.notice("门长时间未关", "warn", seconds=20)

    def disconnected(self):
        door = self.state.door()
        self.state.set_door(Door("unknown"))
        self.open_since = None
        self.service.end_cycle(door, by_sensor=False)

    def run(self, stop, demo_rig=None):
        spec = self.config.get("reed", {})
        if not demo_rig and not spec.get("enabled"):
            self.state.device("reed", "off")
            return
        while not stop.is_set():
            try:
                with ExitStack() as resources:
                    reader = demo_rig.reed if demo_rig else resources.enter_context(Pin(spec)).active
                    stable = Stable(self.config.get("reed_debounce_seconds", 0.06))
                    self.state.device("reed", "online" if not demo_rig else "simulated")
                    while not stop.is_set():
                        now = time.monotonic()
                        closed = stable.sample(reader(), now)
                        if closed is not None:
                            self.observe(closed, now)
                        stop.wait(self.config.get("sample_seconds", 0.02))
            except Exception as exc:
                LOG.warning("门磁读取失败：%s", exc)
                self.state.device("reed", "error", "检查门磁信号、GPIO 设置和权限")
                try:
                    self.disconnected()
                except Exception:
                    LOG.exception("记录门磁中断失败")
                stop.wait(2)


class BeamWatch:
    def __init__(self, config, state, service):
        self.config = config
        self.state = state
        self.service = service

    def run(self, stop, demo_rig=None):
        a_spec = self.config.get("beam_a", {})
        b_spec = self.config.get("beam_b", {})
        if not demo_rig and not a_spec.get("enabled"):
            self.state.device("beams", "off")
            return
        while not stop.is_set():
            try:
                with ExitStack() as resources:
                    if demo_rig:
                        read = demo_rig.beams
                    else:
                        a = resources.enter_context(Pin(a_spec))
                        b = resources.enter_context(Pin(b_spec))
                        read = lambda: (a.active(), b.active())
                    self._watch(read, stop, demo_rig is not None)
            except Exception as exc:
                LOG.warning("红外读取失败：%s", exc)
                self.state.set_beams(None)
                self.state.device("beams", "error", "检查两路红外信号、GPIO 设置和权限")
                stop.wait(2)

    def _watch(self, read, stop, demo):
        debounce = self.config.get("beam_debounce_seconds", 0.08)
        filters = (Stable(debounce), Stable(debounce))
        sequence = DirectionSequence(self.config.get("pass_timeout_seconds", 3))
        self.state.device("beams", "simulated" if demo else "online")
        while not stop.is_set():
            now = time.monotonic()
            raw = read()
            stable = tuple(signal.sample(value, now) for signal, value in zip(filters, raw))
            # Raw obstruction holds the actuator immediately. Release after the crossing is recorded.
            if any(raw):
                self.state.set_beams(True)
            if None not in stable:
                direction = sequence.sample(stable, now)
                if direction:
                    result = self.service.passage(direction, self.state.door())
                    if result == "entry":
                        self.state.notice("已记录通行", "ok")
                    elif result == "unregistered_entry":
                        self.state.notice("未核销通行，请联系值班员", "warn")
            self.state.set_beams(any(raw) or any(value is True for value in stable))
            stop.wait(self.config.get("sample_seconds", 0.02))
