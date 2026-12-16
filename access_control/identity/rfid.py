from __future__ import annotations

import logging
import re
import select
import time

LOG = logging.getLogger(__name__)


def normalize_card(value):
    code = re.sub(r"[ :\-]", "", value.strip()).upper()
    return code if re.fullmatch(r"[0-9A-F]{4,32}", code) else ""


class TextFrames:
    """Bounded ASCII lines ending in CR, LF or both."""

    def __init__(self):
        self.buffer = bytearray()
        self.invalid = False

    def feed(self, data):
        for byte in data:
            if byte in (10, 13):
                if self.buffer and not self.invalid:
                    yield self.buffer.decode("ascii")
                self.buffer.clear()
                self.invalid = False
            elif 32 <= byte < 127 and len(self.buffer) < 64:
                self.buffer.append(byte)
            else:
                self.invalid = True


class CardReader:
    def __init__(self, config, state, on_identity):
        self.config = config
        self.state = state
        self.on_identity = on_identity
        self.last_uid = ""
        self.last_at = 0.0

    def handle(self, text):
        uid = normalize_card(text)
        if not uid:
            return
        now = time.monotonic()
        recent = uid == self.last_uid and now - self.last_at < 3
        self.last_uid = uid
        self.last_at = now
        if not recent:
            self.on_identity("rfid", uid)
            self.state.card_read(uid)

    def run(self, stop):
        mode = self.config["mode"]
        if mode == "off":
            self.state.device("rfid", "off")
            return
        while not stop.is_set():
            try:
                if mode == "hid":
                    self._hid(stop)
                else:
                    self._serial(stop)
            except Exception as exc:
                LOG.warning("RFID 读取失败：%s", exc)
                self.state.device("rfid", "error", "检查读卡器路径、权限和输出格式")
                stop.wait(3)

    def _hid(self, stop):
        import evdev

        device = evdev.InputDevice(self.config["device"])
        buffer = ""
        invalid = False
        try:
            keys = device.capabilities().get(evdev.ecodes.EV_KEY, [])
            if evdev.ecodes.KEY_ENTER not in keys and evdev.ecodes.KEY_KPENTER not in keys:
                raise ValueError("选定设备没有键盘式回车键")
            device.grab()
            self.state.device("rfid", "online")
            while not stop.is_set():
                if not select.select([device.fd], [], [], 0.2)[0]:
                    continue
                for event in device.read():
                    if event.type != evdev.ecodes.EV_KEY or event.value != 1:
                        continue
                    names = evdev.ecodes.KEY.get(event.code, "")
                    key = names if isinstance(names, str) else names[0]
                    if key in ("KEY_ENTER", "KEY_KPENTER"):
                        if not invalid:
                            self.handle(buffer)
                        buffer, invalid = "", False
                    elif key not in ("KEY_LEFTSHIFT", "KEY_RIGHTSHIFT"):
                        char = key.replace("KEY_KP", "").replace("KEY_", "")
                        if len(char) == 1 and char in "0123456789ABCDEF" and len(buffer) < 32:
                            buffer += char
                        else:
                            invalid = True
        finally:
            device.close()

    def _serial(self, stop):
        import serial

        prefix = self.config.get("serial_prefix", "")
        with serial.Serial(self.config["device"], self.config["baudrate"], timeout=0.2, exclusive=True) as port:
            frames = TextFrames()
            self.state.device("rfid", "online")
            while not stop.is_set():
                for line in frames.feed(port.read(min(port.in_waiting, 256) or 1)):
                    if line.startswith(prefix):
                        self.handle(line[len(prefix):])
