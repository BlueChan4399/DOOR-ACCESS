from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from pathlib import Path

try:
    import tomllib as tomli
except ModuleNotFoundError:
    import tomli


@dataclass(frozen=True)
class Config:
    filename: Path
    mode: str
    data_dir: Path
    web: dict
    policy: dict
    camera: dict
    rfid: dict
    sensors: dict
    servo: dict
    signals: dict
    email: dict
    auth_sync: dict

    @property
    def demo(self):
        return self.mode == "demo"

    @property
    def uno_serial(self):
        if self.rfid["mode"] == "uno":
            return self.rfid
        if self.servo["mode"] == "uno":
            return {"device": self.servo["uno_device"], "baudrate": 115200}
        return None

    def path(self, value):
        return (self.filename.parent / value).resolve()


def load_config(filename) -> Config:
    filename = Path(filename).resolve()
    with filename.open("rb") as handle:
        raw = tomli.load(handle)
    mode = raw.get("mode")
    if mode not in ("demo", "board", "cloud_admin"):
        raise ValueError('mode 必须是 demo、board 或 cloud_admin')

    web = {
        "host": "127.0.0.1", "port": 8000,
        "secure_cookie": False, **raw.get("web", {}),
    }
    if mode in ("demo", "cloud_admin"):
        if web["host"] != "localhost" and not ipaddress.ip_address(web["host"]).is_loopback:
            raise ValueError("演示和云端管理模式仅监听本机地址")
    policy = {
        "late_start": "00:00", "late_end": "06:00", "demo_always_late": False,
        "permit_seconds": 120, "command_seconds": 15,
        "door_confirm_seconds": 15, "door_reminder_seconds": 30,
        "door_alarm_seconds": 120, **raw.get("policy", {}),
    }
    if not isinstance(policy.get("site_building", ""), str):
        raise ValueError("policy.site_building 应为楼栋名称")
    for name in ("late_start", "late_end"):
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", policy[name]):
            raise ValueError(f"policy.{name} 应为 HH:MM")
    if policy["late_start"] == policy["late_end"]:
        raise ValueError("晚归起止时间须不同")
    if mode != "demo" and policy["demo_always_late"]:
        raise ValueError("实物模式只能按配置时段判定晚归")
    timings = [value for key, value in policy.items() if key.endswith("_seconds")]
    if any(value <= 0 for value in timings):
        raise ValueError("policy 中的持续时间须大于零")
    if policy["door_reminder_seconds"] >= policy["door_alarm_seconds"]:
        raise ValueError("门未关提醒须早于异常记录")

    rfid = {"mode": "off", "device": "", **raw.get("rfid", {})}
    rfid.setdefault("baudrate", 115200 if rfid["mode"] == "uno" else 9600)
    camera = {"enabled": False, **raw.get("camera", {})}
    sensors = raw.get("sensors", {})
    servo = {"mode": "off", **raw.get("servo", {})}
    signals = raw.get("signals", {})
    if rfid["mode"] not in ("off", "hid", "serial", "uno", "rk_gpio"):
        raise ValueError("rfid.mode 应为 off、hid、serial、uno 或 rk_gpio")
    if rfid["mode"] in ("uno", "serial", "hid") and not rfid["device"]:
        raise ValueError("已启用 RFID，须填写 rfid.device")
    if rfid["mode"] == "uno" and rfid["baudrate"] != 115200:
        raise ValueError("本项目 Uno 固件的 USB 串口波特率是 115200")
    if camera["enabled"] and not camera.get("device"):
        raise ValueError("已启用摄像头，须填写 camera.device")
    if servo["mode"] not in ("off", "uno", "pca9685", "sysfs_pwm"):
        raise ValueError("servo.mode 应为 off、uno、pca9685 或 sysfs_pwm")
    if servo["mode"] == "uno" and rfid["mode"] != "uno" and not servo.get("uno_device"):
        raise ValueError("SG90 接 Uno 时，请填写 servo.uno_device")
    if servo["mode"] != "off":
        validate_servo(servo)
    validate_gpio(sensors, signals, rfid)
    email = {
        "enabled": False, "smtp_host": "", "smtp_port": 587,
        "smtp_username": "", "smtp_password": "", "smtp_security": "starttls",
        "from_address": "", "weekly_day": "sunday", "weekly_time": "20:00",
        "monthly_time": "20:00", "weekly_threshold": 3, "monthly_threshold": 6,
        **raw.get("email", {}),
    }
    if email["smtp_security"] not in ("starttls", "ssl", "none"):
        raise ValueError("email.smtp_security 应为 starttls、ssl 或 none")
    if not isinstance(email["smtp_port"], int) or not 1 <= email["smtp_port"] <= 65535:
        raise ValueError("email.smtp_port 应为有效端口")
    for key in ("weekly_time", "monthly_time"):
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", email[key]):
            raise ValueError(f"email.{key} 应为 HH:MM")
    email["weekly_day"] = weekday_number(email["weekly_day"])
    for key in ("weekly_threshold", "monthly_threshold"):
        if not isinstance(email[key], int) or email[key] < 1:
            raise ValueError(f"email.{key} 须为正整数")
    if email["enabled"] and (not email["smtp_host"] or not email["from_address"]):
        raise ValueError("已启用邮件提醒，须填写 email.smtp_host 和 email.from_address")
    auth_sync = {"enabled": True, "max_age_hours": 72, **raw.get("auth_sync", {})}
    if not isinstance(auth_sync["enabled"], bool) or not isinstance(auth_sync["max_age_hours"], (int, float)):
        raise ValueError("auth_sync.enabled 和 auth_sync.max_age_hours 配置无效")
    if auth_sync["max_age_hours"] <= 0:
        raise ValueError("auth_sync.max_age_hours 须大于零")
    if mode == "cloud_admin":
        if (email["enabled"] or camera["enabled"] or rfid["mode"] != "off"
                or servo["mode"] != "off" or sensors or signals):
            raise ValueError("云端管理模式禁止启用邮件或硬件。")
        if not web.get("auth_dir"):
            raise ValueError("云端管理模式须指定 web.auth_dir。")
        if (filename.parent / web["auth_dir"]).resolve() == (filename.parent / raw["data_dir"]).resolve():
            raise ValueError("云端认证目录必须独立于同步数据库目录。")
    return Config(
        filename, mode, (filename.parent / raw["data_dir"]).resolve(),
        web, policy, camera, rfid, sensors, servo, signals, email, auth_sync,
    )


def weekday_number(value):
    names = {
        "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
        "friday": 4, "saturday": 5, "sunday": 6,
    }
    if isinstance(value, int) and 0 <= value <= 6:
        return value
    if isinstance(value, str) and value.lower() in names:
        return names[value.lower()]
    raise ValueError("email.weekly_day 应为 monday–sunday 或 0–6")


def validate_servo(servo):
    closed = servo.get("closed_us", 1500)
    opened = servo.get("open_us", 1650)
    if not (500 <= closed <= 2500 and 500 <= opened <= 2500 and closed != opened):
        raise ValueError("两个舵机脉宽须在 500–2500 μs 范围内且不同，实际范围以舵机说明为准")
    if not (0.2 <= servo.get("hold_seconds", 4.0) <= 30
            and 0.1 <= servo.get("settle_seconds", 0.5) <= 3):
        raise ValueError("检查舵机的保持时间和回位等待时间")
    if servo["mode"] == "pca9685" and not (
        servo.get("pca_bus", -1) >= 0 and 0x08 <= servo.get("pca_address", 64) <= 0x77
        and 0 <= servo.get("pca_channel", 0) <= 15
        and 20_000_000 <= servo.get("pca_oscillator_hz", 25_000_000) <= 30_000_000
    ):
        raise ValueError("检查 PCA9685 的总线号、地址、通道和振荡频率")
    if servo["mode"] == "sysfs_pwm" and not servo.get("pwm_chip"):
        raise ValueError("须填写已确认的 servo.pwm_chip")


def validate_gpio(sensors, signals, rfid):
    pins = {
        name: group[name]
        for group, names in ((sensors, ("reed", "beam_a", "beam_b")), (signals, ("led", "buzzer")))
        for name in names if group.get(name, {}).get("enabled")
    }
    if rfid["mode"] == "rk_gpio":
        spi = rfid.get("spi", {})
        for name in ("select", "clock", "reset", "miso", "mosi"):
            pins[f"RC522 {name}"] = spi.get(name, {})
    enabled = []
    for name, pin in pins.items():
        if not pin.get("chip") or not isinstance(pin.get("line"), int) or not 0 <= pin["line"] <= 31:
            raise ValueError(f"检查 {name} 的 GPIO chip 和 line")
        enabled.append((pin["chip"], pin["line"]))
    if len(set(enabled)) != len(enabled):
        raise ValueError("两个设备不能占用同一 GPIO")
    if bool(sensors.get("beam_a", {}).get("enabled")) != bool(sensors.get("beam_b", {}).get("enabled")):
        raise ValueError("通行计数需要同时启用 A、B 两束红外")
