from __future__ import annotations

import logging
import secrets
import time
from threading import Condition

from .rfid import TextFrames

LOG = logging.getLogger(__name__)


class SerialBridge:
    """The single serial connection used for both card events and SG90 commands."""

    def __init__(self, config, state, on_card, report_rfid=True):
        self.config = config
        self.state = state
        self.on_card = on_card
        self.enable_reader = config.get("reader_enabled", False)
        self.report_rfid = report_rfid
        self.condition = Condition()
        self.port = None
        self.last_hello = 0.0
        self.reader_ready = False
        self.pending = None
        self.reply = None

    def ready(self):
        with self.condition:
            return self.port is not None and self.last_hello > 0

    def wait_ready(self, timeout):
        with self.condition:
            return self.condition.wait_for(self.ready, timeout=timeout)

    def command(self, action, value):
        with self.condition:
            port = self.port
            if not self.ready():
                raise OSError("Uno 串口未就绪")
            if self.pending:
                raise OSError("Uno 有指令正在等待回执")
            nonce = secrets.token_hex(4).upper()
            self.pending = nonce
            self.reply = None
            try:
                port.write(f"{action}:{nonce}:{value}\n".encode("ascii"))
                completed = self.condition.wait_for(lambda: self.reply or self.port is not port, timeout=1.2)
                if not completed or self.port is not port:
                    raise OSError("Uno 控制指令未收到回执")
                if self.reply != "ACK":
                    raise OSError("Uno 拒绝舵机控制指令")
            finally:
                self.pending = None
                self.reply = None

    def run(self, stop):
        import serial

        while not stop.is_set():
            try:
                port = serial.Serial(
                    port=None, baudrate=self.config["baudrate"], timeout=0.12,
                    write_timeout=0.5, exclusive=True,
                )
                port.dtr = port.rts = False
                port.port = self.config["device"]
                port.open()
                try:
                    port.reset_input_buffer()
                    with self.condition:
                        self.port = port
                        self.last_hello = 0
                        self.reader_ready = False
                    self._exchange(port, stop)
                finally:
                    with self.condition:
                        self.port = None
                        self.last_hello = 0
                        self.condition.notify_all()
                    port.close()
            except Exception as exc:
                LOG.warning("Uno 串口故障：%s", exc)
                if self.report_rfid:
                    self.state.device("rfid", "error", "检查 Uno 串口、固件和 RC522 接线")
                stop.wait(2)

    def _exchange(self, port, stop):
        frames = TextFrames()
        opened_at = time.monotonic()
        next_hello = 0.0
        while not stop.is_set():
            now = time.monotonic()
            if now - (self.last_hello or opened_at) > 4:
                raise OSError("Uno 固件未应答握手")
            if now >= next_hello:
                with self.condition:
                    hello = b"HELLO\n"
                    if self.enable_reader:
                        hello = b"HELLO:RFID\n"
                        if self.last_hello and not self.reader_ready:
                            # The Uno retains a failed initialization until the reader is disabled.
                            hello = b"HELLO\n" + hello
                    port.write(hello)
                next_hello = now + 0.8
            for line in frames.feed(port.read(min(port.in_waiting, 256) or 1)):
                self._received(line)

    def _received(self, line):
        if line in ("BRIDGE:2:READY", "BRIDGE:2:NO_READER", "BRIDGE:2:IDLE"):
            status = line.rsplit(":", 1)[-1]
            with self.condition:
                self.last_hello = time.monotonic()
                self.reader_ready = status == "READY" and self.enable_reader
                self.condition.notify_all()
            if not self.report_rfid:
                return
            if status == "IDLE" and not self.enable_reader:
                self.state.device("rfid", "off", "Uno 已连接，读卡未启用")
            elif status == "READY":
                self.state.device("rfid", "online")
            elif status == "NO_READER":
                self.state.device("rfid", "error", "Uno 已连接，请检查 RC522")
        elif line.startswith("UID:") and self.reader_ready:
            self.on_card(line[4:])
        elif line.startswith(("ACK:", "ERR:")):
            reply, nonce = line.split(":", 1)
            with self.condition:
                if nonce == self.pending:
                    self.reply = reply
                    self.condition.notify_all()
