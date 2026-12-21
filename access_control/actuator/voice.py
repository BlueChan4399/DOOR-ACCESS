from __future__ import annotations

import io
import logging
import math
import struct
import subprocess
import wave
from pathlib import Path
from queue import Empty, Queue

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
        self.pending = Queue()

    def beep(self, face=False):
        if self.enabled:
            self.pending.put(self.face_sound if face else self.sound)

    def fail(self):
        if self.enabled:
            self.pending.put(MATCH_FAILED)

    def run(self, stop):
        if not self.enabled:
            return
        while not stop.is_set():
            try:
                sound = self.pending.get(timeout=0.2)
            except Empty:
                continue
            self._play(sound, stop)

    def _play(self, sound, stop):
        if stop.is_set():
            return
        try:
            if isinstance(sound, Path):
                sound = sound.read_bytes()
        except OSError as exc:
            LOG.warning("无法读取语音提示文件：%s", exc)
            return

        # Finish the current clip before opening the audio device for the next one.
        for attempt in range(2):
            try:
                subprocess.run(
                    [self.command, "-q"], input=sound, timeout=6, check=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                detail = (exc.stderr or b"").decode(errors="replace").strip()
                LOG.warning("提示音播放失败：%s", detail or exc)
                if attempt == 0 and not stop.wait(0.25):
                    continue
            except OSError as exc:
                LOG.warning("无法启动提示音播放器：%s", exc)
            break
