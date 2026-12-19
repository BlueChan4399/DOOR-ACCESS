from __future__ import annotations

import io
import logging
import math
import struct
import subprocess
import wave
from threading import Thread
from pathlib import Path

LOG = logging.getLogger(__name__)
MATCH_FAILED = Path(__file__).with_name("match_failed.wav")


def tone(seconds=0.15, hertz=1800, rate=16000, lead=0.0, tail=0.0):
    data = io.BytesIO()
    with wave.open(data, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(rate)
        sound.writeframesraw(bytes(2 * int(rate * lead)))
        sound.writeframes(b"".join(
            struct.pack("<h", int(20000 * math.sin(2 * math.pi * hertz * i / rate)))
            for i in range(int(seconds * rate))
        ))
        sound.writeframesraw(bytes(2 * int(rate * tail)))
    return data.getvalue()


class Beeper:
    """Result sounds on the board's speaker: a beep, or the spoken failure prompt."""

    def __init__(self, settings):
        self.enabled = settings.get("enabled", False)
        self.command = settings.get("command", "aplay")
        self.sound = tone()
        self.face_sound = tone(seconds=0.22, lead=0.4, tail=0.15)
        self.process = None

    def beep(self, face=False):
        self._play(self.face_sound if face else self.sound)

    def fail(self):
        self._play(MATCH_FAILED.read_bytes())

    def _play(self, sound):
        if not self.enabled:
            return
        try:
            # A newer result replaces a sound that is still playing.
            if self.process is not None and self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            self.process = subprocess.Popen(
                [self.command, "-q"], stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            # The spoken clip is larger than the pipe buffer: feed it from a thread
            # so the card/face handler is never blocked while it plays.
            Thread(target=self._feed, args=(self.process, sound), daemon=True).start()
        except OSError as exc:
            LOG.warning("提示音播放失败：%s", exc)

    @staticmethod
    def _feed(process, sound):
        try:
            process.stdin.write(sound)
            process.stdin.close()
        except (OSError, ValueError):
            pass  # replaced by a newer sound, or aplay exited
