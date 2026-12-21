from __future__ import annotations

import time
from dataclasses import dataclass
from threading import Lock


MATCH_FAILED_MESSAGE = "匹配失败\n请重试"


@dataclass(frozen=True)
class Door:
    position: str
    cycle_id: int = 0
    authorized: bool = False


class State:
    """Short-lived UI and hardware status. Access decisions use the database."""

    def __init__(self, reed_enabled):
        self._lock = Lock()
        self._door = Door("unknown" if reed_enabled else "disabled")
        self._devices = {}
        self._message = ("等待识别", "neutral", 0)
        self._beams = None
        self._last_card = ("", 0)
        self._greeting = ("", 0)

    def device(self, name, status, detail=""):
        with self._lock:
            self._devices[name] = {"status": status, "detail": detail}

    def set_door(self, door):
        with self._lock:
            self._door = door

    def set_beams(self, blocked):
        with self._lock:
            self._beams = blocked

    def door(self):
        with self._lock:
            return self._door

    def beams(self):
        with self._lock:
            return self._beams

    def notice(self, text, level="info", seconds=5):
        with self._lock:
            self._message = (text, level, time.monotonic() + seconds)

    def greet(self, name, seconds=5):
        with self._lock:
            self._greeting = (name, time.monotonic() + seconds)

    def greeting(self):
        """Kept out of snapshot(): a name is only shown on the board's own screen."""
        with self._lock:
            name, deadline = self._greeting
            return name if deadline > time.monotonic() else ""

    def card_read(self, card):
        with self._lock:
            self._last_card = (card, time.monotonic() + 60)

    def recent_card(self):
        with self._lock:
            card, deadline = self._last_card
            return card if deadline > time.monotonic() else ""

    def snapshot(self):
        with self._lock:
            message, level, deadline = self._message
            if deadline <= time.monotonic():
                message, level = "等待识别", "neutral"
            return {
                "door": self._door.position,
                "authorized": self._door.authorized,
                "beams_blocked": self._beams,
                "message": message,
                "level": level,
                "devices": dict(self._devices),
            }
