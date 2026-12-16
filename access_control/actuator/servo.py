from __future__ import annotations

import time
from pathlib import Path

PERIOD_NS = 20_000_000  # 50 Hz


class LinuxPWM:
    def __init__(self, settings):
        chip = Path(settings["pwm_chip"])
        channel = settings.get("pwm_channel", 0)
        if not 0 <= channel < int((chip / "npwm").read_text()):
            raise ValueError("PWM 通道超出 PWM 控制器范围")
        self.path = chip / f"pwm{channel}"
        if not self.path.exists():
            (chip / "export").write_text(str(channel))
            deadline = time.monotonic() + 1
            while not (self.path / "enable").exists() and time.monotonic() < deadline:
                time.sleep(0.02)
        self._set("enable", 0)
        self._set("duty_cycle", 0)
        self._set("period", PERIOD_NS)
        if (self.path / "polarity").exists() and (self.path / "polarity").read_text().strip() != "normal":
            self._set("polarity", "normal")
        self.enabled = False

    def _set(self, name, value):
        (self.path / name).write_text(str(value))

    def set_pulse(self, microseconds):
        self._set("duty_cycle", round(microseconds * 1000))
        if not self.enabled:
            self._set("enable", 1)
            self.enabled = True

    def close(self):
        self._set("enable", 0)
        self.enabled = False


class PCA9685:
    MODE1 = 0x00
    MODE2 = 0x01
    PRESCALE = 0xFE

    def __init__(self, settings):
        from smbus2 import SMBus

        self.bus = SMBus(settings["pca_bus"])
        self.address = settings.get("pca_address", 0x40)
        self.channel_reg = 0x06 + 4 * settings.get("pca_channel", 0)
        self.oscillator = settings.get("pca_oscillator_hz", 25_000_000)
        self.prescale = round(self.oscillator / (4096 * 50)) - 1
        try:
            self.bus.write_byte_data(self.address, self.MODE1, 0x30)  # auto-increment and sleep
            self.bus.write_byte_data(self.address, self.MODE2, 0x04)  # non-inverted push-pull
            self.bus.write_byte_data(self.address, self.PRESCALE, self.prescale)
            self._counts(0, off=True)
            self.bus.write_byte_data(self.address, self.MODE1, 0x20)  # wake
            time.sleep(0.001)
        except BaseException:
            self.bus.close()
            raise

    def _counts(self, ticks, off=False):
        high = (ticks >> 8) | (0x10 if off else 0)
        self.bus.write_i2c_block_data(self.address, self.channel_reg, [0, 0, ticks & 0xff, high])

    def set_pulse(self, microseconds):
        ticks = round(microseconds * self.oscillator / ((self.prescale + 1) * 1_000_000))
        self._counts(ticks)

    def close(self):
        try:
            self._counts(0, off=True)
        finally:
            self.bus.close()


class SerialServo:
    def __init__(self, settings, bridge):
        self.bridge = bridge
        self.bridge.command("HOME", settings.get("closed_us", 1500))

    def set_pulse(self, microseconds):
        self.bridge.command("PULSE", microseconds)

    def close(self):
        self.bridge.command("OFF", 0)


def open_servo(settings, bridge=None):
    mode = settings["mode"]
    if mode == "uno":
        if bridge is None:
            raise ValueError("Uno 舵机缺少串口连接")
        return SerialServo(settings, bridge)
    driver = {"sysfs_pwm": LinuxPWM, "pca9685": PCA9685}.get(mode)
    if not driver:
        raise ValueError("舵机驱动未启用")
    return driver(settings)
