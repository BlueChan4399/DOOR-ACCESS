from __future__ import annotations

import logging
import time
from contextlib import ExitStack
from functools import reduce
from operator import xor

from ..sensors.gpio import Pin

LOG = logging.getLogger(__name__)

COMMAND = 0x01
COM_IRQ = 0x04
ERROR = 0x06
FIFO_DATA = 0x09
FIFO_LEVEL = 0x0A
CONTROL = 0x0C
BIT_FRAMING = 0x0D
COLLISION = 0x0E
TX_CONTROL = 0x14
VERSION = 0x37


class GpioSpi:
    """SPI mode 0 through the DC-A568B's 3.3 V GPIO header."""

    def __init__(self, pins, resources):
        self.select = resources.enter_context(Pin({**pins["select"], "active_low": True}, output=True))
        self.clock = resources.enter_context(Pin(pins["clock"], output=True))
        self.mosi = resources.enter_context(Pin(pins["mosi"], output=True))
        self.miso = resources.enter_context(Pin(pins["miso"]))
        self.reset = resources.enter_context(Pin({**pins["reset"], "active_low": True}, output=True))

    def reset_device(self):
        self.reset.write(True)
        time.sleep(0.005)
        self.reset.write(False)
        time.sleep(0.05)

    def transfer(self, payload):
        reply = bytearray()
        self.select.write(True)
        try:
            for value in payload:
                received = 0
                for bit in range(7, -1, -1):
                    self.mosi.write(bool(value & (1 << bit)))
                    self.clock.write(True)
                    received = (received << 1) | self.miso.active()
                    self.clock.write(False)
                reply.append(received)
        finally:
            self.clock.write(False)
            self.select.write(False)
        return bytes(reply)


def crc_a(data):
    crc = 0x6363
    for byte in data:
        value = byte ^ (crc & 0xFF)
        value ^= (value << 4) & 0xFF
        crc = (crc >> 8) ^ (value << 8) ^ (value << 3) ^ (value >> 4)
    return crc.to_bytes(2, "little")


class Rc522:
    def __init__(self, bus):
        self.bus = bus

    def write(self, register, *values):
        self.bus.transfer(bytes((register << 1, *values)))

    def read(self, register, count=1):
        address = 0x80 | (register << 1)
        return self.bus.transfer(bytes([address] * count + [0]))[1:]

    def value(self, register):
        return self.read(register)[0]

    def version(self):
        value = self.value(VERSION)
        if value in (0x00, 0xFF):
            raise OSError("RC522 没有返回有效版本号")
        return value

    def initialize(self):
        self.bus.reset_device()
        self.version()
        # ISO 14443A at 106 kbit/s, 25 ms receive timer.
        for register, value in (
            (0x12, 0x00), (0x13, 0x00), (0x24, 0x26), (0x2A, 0x80),
            (0x2B, 0xA9), (0x2C, 0x03), (0x2D, 0xE8), (0x15, 0x40), (0x11, 0x3D),
        ):
            self.write(register, value)
        if self.value(0x11) != 0x3D:
            raise OSError("RC522 寄存器读写检查失败")
        self.write(TX_CONTROL, self.value(TX_CONTROL) | 0x03)

    def exchange(self, payload, tx_bits=0):
        self.write(COMMAND, 0x00)
        self.write(COM_IRQ, 0x7F)
        self.write(FIFO_LEVEL, 0x80)
        self.write(FIFO_DATA, *payload)
        self.write(BIT_FRAMING, tx_bits)
        self.write(COMMAND, 0x0C)
        self.write(BIT_FRAMING, 0x80 | tx_bits)
        deadline = time.monotonic() + 0.060
        while time.monotonic() < deadline:
            flags = self.value(COM_IRQ)
            if flags & 0x30:
                break
            if flags & 1:
                return b""
            time.sleep(0.0005)
        else:
            return b""
        # A collision or incomplete frame is ignored. The demo scans one card at a time.
        if self.value(ERROR) & 0x1F or self.value(CONTROL) & 0x07:
            return b""
        count = self.value(FIFO_LEVEL) & 0x7F
        return self.read(FIFO_DATA, count) if 0 < count <= 64 else b""

    def read_uid(self):
        self.write(COLLISION, self.value(COLLISION) & 0x7F)
        if len(self.exchange(b"\x26", tx_bits=7)) != 2:
            return None
        uid = bytearray()
        for command in (0x93, 0x95, 0x97):
            part = self.exchange(bytes((command, 0x20)))
            if len(part) != 5 or reduce(xor, part[:4]) != part[4]:
                return None
            selection = bytes((command, 0x70)) + part
            answer = self.exchange(selection + crc_a(selection))
            if len(answer) != 3 or crc_a(answer[:1]) != answer[1:]:
                return None
            if (answer[0] & 0x04) == 0:
                uid.extend(part[:4])
                halt = b"\x50\x00"
                self.exchange(halt + crc_a(halt))
                return uid.hex().upper()
            if part[0] != 0x88 or command == 0x97:
                return None
            uid.extend(part[1:4])
        return None

    def sleep(self):
        self.write(TX_CONTROL, self.value(TX_CONTROL) & 0xFC)


class GpioCardReader:
    def __init__(self, pins, state, on_card):
        self.pins = pins
        self.state = state
        self.on_card = on_card

    def run(self, stop):
        while not stop.is_set():
            try:
                with ExitStack() as resources:
                    reader = Rc522(GpioSpi(self.pins, resources))
                    reader.initialize()
                    try:
                        self.state.device("rfid", "online")
                        probe_at = time.monotonic() + 2
                        while not stop.is_set():
                            now = time.monotonic()
                            if now >= probe_at:
                                reader.version()
                                probe_at = now + 2
                            uid = reader.read_uid()
                            if uid:
                                self.on_card(uid)
                            stop.wait(0.07)
                    finally:
                        reader.sleep()
            except Exception as exc:
                LOG.warning("RK3568 GPIO 的 RC522 读卡失败：%s", exc)
                self.state.device("rfid", "error", "检查主板 GPIO 权限、RC522 针脚和 3.3 V 供电")
                stop.wait(2)
