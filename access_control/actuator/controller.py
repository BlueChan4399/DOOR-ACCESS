from __future__ import annotations

import logging
import time
from contextlib import ExitStack

from ..sensors.gpio import Pin
from .servo import open_servo

LOG = logging.getLogger(__name__)


class Controller:
    def __init__(self, settings, state, service, demo_rig=None, bridge=None):
        self.settings = settings
        self.state = state
        self.service = service
        self.demo_rig = demo_rig
        self.bridge = bridge
        self.home = self.settings.get("closed_us", 1500)
        self.open = self.settings.get("open_us", 1650)
        self.hold = self.settings.get("hold_seconds", 4)
        self.settle = self.settings.get("settle_seconds", 0.5)
        self.active_command = None

    def run(self, stop):
        if self.settings["mode"] == "off" and self.demo_rig is None:
            self.state.device("servo", "off")
            return
        while not stop.is_set():
            if self.settings["mode"] == "uno" and not self.bridge.wait_ready(0.5):
                self.state.device("servo", "starting", "等待 Uno USB 串口")
                continue
            driver = None
            try:
                driver = self.demo_rig.servo(self.open) if self.demo_rig else open_servo(self.settings, self.bridge)
                driver.set_pulse(self.home)
                stop.wait(self.settle)
                self.state.device("servo", "simulated" if self.demo_rig else "online")
                self._drive(stop, driver)
            except Exception as exc:
                LOG.warning("舵机执行失败：%s", exc)
                try:
                    if self.active_command is not None:
                        self.service.finish(self.active_command, success=False)
                except Exception:
                    LOG.exception("记录舵机故障失败，重启时会标记未完成回执")
                finally:
                    self.active_command = None
                self.state.device("servo", "error", "检查 PWM 通道、驱动电源、设备权限")
                self.state.notice("舵机故障，请联系值班员", "warn")
            finally:
                if driver is not None:
                    self._release(driver)
            stop.wait(2)

    def _drive(self, stop, driver):
        deadline = 0.0
        returning = False
        while not stop.is_set():
            if self.settings["mode"] == "uno" and not self.bridge.ready():
                raise OSError("Uno USB 串口中断")
            now = time.monotonic()
            if self.active_command is not None and now >= deadline:
                if returning:
                    self.service.finish(self.active_command, success=True)
                    self.active_command = None
                    returning = False
                elif not self.state.beams():
                    driver.set_pulse(self.home)
                    returning = True
                    deadline = now + self.settle
            if self.service.has_queue():
                door = self.state.door()
                command = self.service.claim(door, can_move=self.active_command is None)
                if command is not None:
                    self.active_command = command
                    driver.set_pulse(self.open)
                    deadline = time.monotonic() + self.hold
                    self.state.notice("已发出开门动作，请依次通过", "ok", seconds=self.hold)
            stop.wait(0.08)

    def _release(self, driver):
        try:
            driver.set_pulse(self.home)
            time.sleep(self.settle)
        except Exception:
            LOG.exception("舵机复位失败")
        finally:
            try:
                driver.close()
            except Exception:
                LOG.exception("关闭舵机驱动失败")


class Signals:
    def __init__(self, settings, state, service):
        self.settings = settings
        self.state = state
        self.service = service

    def run(self, stop):
        leds = self.settings.get("led", {})
        buzzers = self.settings.get("buzzer", {})
        if not leds.get("enabled") and not buzzers.get("enabled"):
            self.state.device("signals", "off")
            return
        while not stop.is_set():
            try:
                with ExitStack() as resources:
                    led = resources.enter_context(Pin(leds, output=True)) if leds.get("enabled") else None
                    buzzer = resources.enter_context(Pin(buzzers, output=True)) if buzzers.get("enabled") else None
                    self.state.device("signals", "online")
                    self._indicate(stop, led, buzzer)
            except Exception as exc:
                LOG.warning("门口提示输出失败：%s", exc)
                self.state.device("signals", "error", "检查 LED、蜂鸣器的驱动和 GPIO 权限")
                stop.wait(2)

    def _indicate(self, stop, led, buzzer):
        last_output = False
        warned = ""
        while not stop.is_set():
            status = self.state.snapshot()
            green = status["level"] == "ok" or (status["door"] == "open" and status["authorized"])
            if led is not None and green != last_output:
                led.write(green)
                last_output = green
            message = status["message"] if status["level"] == "warn" else ""
            if buzzer is not None and message and message != warned:
                silent = self.settings.get("quiet_at_night", True) and self.service.nights.current(self.service.clock())
                if not silent:
                    buzzer.write(True)
                    stop.wait(0.12)
                    buzzer.write(False)
            warned = message
            stop.wait(0.06)
