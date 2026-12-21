import os
import sys
import unittest

if sys.platform == "win32":
    raise unittest.SkipTest("PTY and termios integration tests require Unix")

import pty
import re
import select
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock, patch

from access_control.actuator.servo import LinuxPWM, PCA9685
from access_control.actuator.voice import MATCH_FAILED, Beeper
from access_control.desk.policy import NightWindow, SHANGHAI
from access_control.desk.service import Service
from access_control.desk.web import create_app
from access_control.identity.face import StableMatch
from access_control.identity.rc522 import Rc522, crc_a
from access_control.identity.rfid import CardReader, TextFrames
from access_control.runtime import Runtime
from access_control.sensors.passage import DirectionSequence
from access_control.settings import load_config
from access_control.state import Door, State

ROOT = Path(__file__).resolve().parents[1]


class VoiceTests(unittest.TestCase):
    def test_playback_finishes_current_prompt_and_retries_player_failure(self):
        beeper = Beeper({"enabled": True})
        stop = Event()
        first_started = Event()
        finish_first = Event()
        played_second = Event()
        calls = []

        def play(command, *, input, **_options):
            calls.append(input)
            if len(calls) == 1:
                first_started.set()
                if not finish_first.wait(3):
                    raise AssertionError("First prompt never released")
            elif len(calls) == 2:
                raise subprocess.CalledProcessError(1, command, stderr=b"audio device busy")
            else:
                played_second.set()

        with patch("access_control.actuator.voice.subprocess.run", side_effect=play):
            with self.assertLogs("access_control.actuator.voice", level="WARNING") as logs:
                worker = Thread(target=beeper.run, args=(stop,), daemon=True)
                worker.start()
                try:
                    beeper.fail()
                    self.assertTrue(first_started.wait(3))
                    beeper.beep()
                    self.assertEqual(len(calls), 1)
                    finish_first.set()
                    self.assertTrue(played_second.wait(3))
                finally:
                    finish_first.set()
                    stop.set()
                    worker.join(1)
        self.assertEqual(calls, [MATCH_FAILED.read_bytes(), beeper.sound, beeper.sound])
        self.assertIn("audio device busy", logs.output[0])


class BuildingAccessTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = load_config(ROOT / "config" / "board.toml")
        self.runtime = Runtime(replace(
            config, data_dir=Path(directory.name), policy={**config.policy, "site_building": "学9楼"},
        ))
        self.service = self.runtime.service
        self.now = datetime(2026, 12, 2, 1, 15, tzinfo=SHANGHAI).timestamp()
        self.service.clock = lambda: self.now
        self.local_resident = {
            "name": "本楼测试住户", "building": "学九楼", "room": "207",
            "department": "测试组", "card": "90000001",
        }
        self.runtime.people.save_student("S9", self.local_resident, "test", create=True)
        self.runtime.people.save_student("S8", {
            **self.local_resident, "name": "外楼测试住户", "building": "学8楼", "card": "80000001",
        }, "test", create=True)
        self.local_sample, self.other_sample = bytes([9]) * 512, bytes([8]) * 512
        self.runtime.people.replace_face("S9", [self.local_sample], "test")
        self.runtime.people.replace_face("S8", [self.other_sample], "test")

    def test_other_building_is_denied_for_card_and_face(self):
        self.assertEqual(self.runtime.identify("rfid", "80000001"), "building_denied")
        self.assertEqual(self.runtime.identify("face", ("S8", self.other_sample)), "building_denied")
        self.assertEqual(self.runtime.state.snapshot()["message"], "仅限学9楼\n住户通行")
        with self.runtime.db.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM commands").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM registrations").fetchone()[0], 0)
            self.assertEqual(
                [row["detail"] for row in db.execute(
                    "SELECT detail FROM events WHERE kind = 'auth_denied' AND student_id = 'S8' ORDER BY id"
                )], ["rfid", "face"],
            )

    def test_local_building_alias_allows_card_and_face(self):
        self.assertEqual(self.service.identify("rfid", "90000001"), "queued")
        opened = self.service.claim(Door("disabled"), can_move=True)
        self.assertIsNotNone(opened)
        self.service.finish(opened, success=True)
        self.now += 5
        self.assertEqual(self.service.identify("face", ("S9", self.local_sample)), "queued")
        self.assertIsNotNone(self.service.claim(Door("disabled"), can_move=True))

    def test_reassigned_resident_cannot_use_queued_command(self):
        self.assertEqual(self.service.identify("rfid", "90000001"), "queued")
        self.runtime.people.save_student("S9", {**self.local_resident, "building": "学八楼"}, "test")
        self.assertIsNone(self.service.claim(Door("disabled"), can_move=True))
        with self.runtime.db.connection() as db:
            command = db.execute("SELECT status, accepted_at FROM commands").fetchone()
            self.assertEqual((command["status"], command["accepted_at"]), ("rejected", None))

    def test_board_without_a_site_building_denies_entry(self):
        config = self.runtime.config
        policy = {key: value for key, value in config.policy.items() if key != "site_building"}
        service = Service(self.runtime.db, replace(config, policy=policy), clock=lambda: self.now)
        self.assertEqual(service.identify("rfid", "90000001"), "building_denied")
        self.assertIsNone(service.claim(Door("disabled"), can_move=True))


class SystemTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        config = replace(load_config(ROOT / "config" / "demo.toml"), data_dir=Path(self.directory.name))
        self.runtime = Runtime(config)
        self.service = self.runtime.service
        self.now = datetime(2026, 12, 2, 1, 15, tzinfo=SHANGHAI).timestamp()
        self.service.clock = lambda: self.now
        self.runtime.people.save_student("S101", {
            "name": "演示甲", "building": "模型楼", "room": "101", "department": "实验组", "card": "00123456",
        }, "test", create=True)

    def rows(self, table):
        with self.runtime.db.connection() as db:
            return db.execute("SELECT * FROM " + table + " ORDER BY id").fetchall()

    def test_auto_registration_and_open_are_atomic_under_repeated_auth(self):
        with ThreadPoolExecutor(max_workers=6) as workers:
            results = list(workers.map(lambda _: self.service.identify("rfid", "00123456"), range(10)))
        self.assertEqual(results.count("queued"), 1)
        registration, = self.rows("registrations")
        command, = self.rows("commands")
        self.assertEqual(command["registration_id"], registration["id"])
        self.assertEqual(registration["kind"], "auto")
        self.assertEqual(registration["student_id"], "S101")
        self.assertEqual(registration["night"], "2026-12-02")
        self.assertEqual(command["status"], "queued")

    def test_subsequent_verified_return_keeps_original_registration(self):
        self.assertEqual(self.service.identify("rfid", "00123456"), "queued")
        command = self.service.claim(Door("closed"), can_move=True)
        self.service.finish(command, success=True)
        self.now += 25
        template = bytes(512)
        self.runtime.people.replace_face("S101", [template], "test")
        self.assertEqual(self.service.identify("face", ("S101", template)), "queued")
        self.assertEqual(len(self.rows("registrations")), 1)
        self.assertEqual([row["method"] for row in self.rows("commands")], ["rfid", "face"])

    def test_unknown_or_disabled_person_creates_no_grant(self):
        self.assertEqual(self.service.identify("rfid", "00000000"), "denied")
        self.runtime.people.set_enabled("S101", False, "test")
        self.assertEqual(self.service.identify("face", ("S101", bytes(512))), "denied")
        self.assertEqual(self.rows("registrations"), [])
        self.assertEqual(self.rows("commands"), [])

    def test_deleted_face_template_cannot_authorize_during_gallery_refresh(self):
        template = bytes(512)
        self.runtime.people.replace_face("S101", [template], "test")
        self.runtime.people.replace_face("S101", [], "test")
        self.assertEqual(self.service.identify("face", ("S101", template)), "denied")
        self.assertEqual(self.rows("commands"), [])

    def test_daytime_has_access_log_without_a_late_record(self):
        self.service.nights = NightWindow({**self.service.policy, "demo_always_late": False})
        self.now += 12 * 3600
        self.assertEqual(self.service.identify("rfid", "00123456"), "queued")
        self.assertEqual(self.rows("registrations"), [])
        self.assertIsNone(self.rows("commands")[0]["registration_id"])

    def test_cross_midnight_period_uses_starting_date(self):
        self.service.nights = NightWindow({
            **self.service.policy, "demo_always_late": False, "late_start": "23:00", "late_end": "06:00",
        })
        self.assertEqual(self.service.nights.report_day(self.now), "2026-12-01")
        self.service.identify("rfid", "00123456")
        self.assertEqual(self.rows("registrations")[0]["night"], "2026-12-01")
        reports = self.runtime.reports
        admin = {"role": "admin"}
        self.assertEqual(len(reports.commands(admin, "2026-12-01", "2026-12-01")), 1)
        self.assertEqual(reports.commands(admin, "2026-12-02", "2026-12-02"), [])

    def test_door_confirmation_and_one_permit_per_person(self):
        self.service.identify("rfid", "00123456")
        command = self.service.claim(Door("closed"), can_move=True)
        door = self.service.observe_open()
        self.assertTrue(door.authorized)
        self.assertEqual(self.service.passage("in", door), "entry")
        self.assertEqual(self.service.passage("in", door), "unregistered_entry")
        self.assertEqual(self.service.passage("out", door), "exit")
        self.service.finish(command, success=True)
        self.service.end_cycle(door, by_sensor=True)
        executed = self.rows("commands")[0]
        self.assertEqual(executed["status"], "completed")
        self.assertEqual(executed["confirmed_at"], self.now)
        self.assertIsNotNone(executed["passage_id"])
        self.assertEqual([row["kind"] for row in self.rows("events") if row["anomaly"]],
                         ["unregistered_entry", "late_exit"])

    def test_two_students_can_use_same_verified_opening(self):
        self.service.identify("rfid", "00123456")
        first = self.service.claim(Door("closed"), can_move=True)
        door = self.service.observe_open()
        self.runtime.people.save_student("S102", {
            "name": "演示乙", "building": "模型楼", "room": "102", "department": "实验组", "card": "00123457",
        }, "test", create=True)
        self.service.identify("rfid", "00123457")
        self.assertIsNone(self.service.claim(door, can_move=False))
        self.assertEqual(self.service.passage("in", door), "entry")
        self.assertEqual(self.service.passage("in", door), "entry")
        self.service.finish(first, success=True)
        self.assertEqual([item["status"] for item in self.rows("commands")], ["completed", "covered"])

    def test_restart_never_replays_an_action(self):
        self.service.identify("rfid", "00123456")
        self.service.claim(Door("closed"), can_move=True)
        self.service.reconcile_after_restart()
        self.assertIsNone(self.service.claim(Door("closed"), can_move=True))
        self.assertEqual(self.rows("commands")[0]["status"], "unknown")
        self.assertFalse(self.service.observe_open().authorized)

    def test_timeout_cannot_claim_or_open(self):
        self.service.identify("rfid", "00123456")
        self.now += 16
        self.assertIsNone(self.service.claim(Door("closed"), can_move=True))
        self.service.expire_queue()
        self.assertEqual(self.rows("commands")[0]["status"], "expired")

    def test_stopped_service_refuses_to_move_when_door_is_unknown(self):
        self.service.identify("rfid", "00123456")
        self.assertIsNone(self.service.claim(Door("unknown"), can_move=True))
        self.assertEqual(self.rows("commands")[0]["status"], "rejected")

    def test_greeting_beep_and_local_only_name(self):
        self.runtime.beeper.beep = Mock()
        self.runtime.beeper.fail = Mock()
        self.runtime.state.device("servo", "online")
        client = create_app(self.runtime, "test-key").test_client()

        def door(address):
            return client.get("/api/door", environ_base={"REMOTE_ADDR": address}).get_json()

        self.runtime.identify("rfid", "00123456")
        self.assertEqual(door("127.0.0.1")["message"], "您好，演*甲！")
        self.assertNotIn("演示甲", door("192.168.31.20")["message"])
        self.runtime.identify("rfid", "00000000")
        self.assertEqual(door("127.0.0.1")["message"], "匹配失败\n请重试")
        self.runtime.beeper.beep.assert_called_once()
        self.runtime.beeper.fail.assert_called_once()

    def test_door_preview_only_shows_the_relevant_prompt(self):
        self.runtime.config = replace(
            self.runtime.config, mode="board", camera={"enabled": True, "preview_enabled": True},
        )
        client = create_app(self.runtime, "test-key").test_client()
        self.runtime.face.feedback = "empty"
        status = client.get("/api/door", base_url="http://127.0.0.1").get_json()
        self.assertEqual((status["message"], status["hint"]), ("请面向摄像头", ""))
        self.runtime.face.feedback = "failed"
        failed = client.get("/api/door", base_url="http://127.0.0.1").get_json()
        self.assertEqual(failed["message"], "匹配失败\n请重试")

    def test_masked_name(self):
        from access_control.desk.web import masked_name
        for name, shown in (("张三", "张*"), ("张三丰", "张*丰"), ("张无忌丰", "张**丰"),
                            ("欧阳锋", "欧阳*"), ("欧阳娜娜", "欧阳*娜"), ("张", "张*")):
            self.assertEqual(masked_name(name), shown)

    def test_dashboard_login_csrf_and_scope(self):
        self.service.identify("rfid", "00123456")
        self.runtime.people.set_staff("staff", "staff-pass-long", "counselor", "其他学院")
        app = create_app(self.runtime, "test-key")
        client = app.test_client()
        self.assertEqual(client.get("/admin").status_code, 302)
        self.assertNotIn("演示甲", client.get(
            "/api/door", environ_base={"REMOTE_ADDR": "192.168.31.20"}).get_data(as_text=True))
        data = {"username": "staff", "password": "staff-pass-long"}
        self.assertEqual(client.post("/login", data=data).status_code, 400)
        page = client.get("/login").get_data(as_text=True)
        data["csrf"] = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        self.assertEqual(client.post("/login", data=data).status_code, 302)
        self.assertEqual(client.get("/admin").status_code, 200)
        self.assertNotIn("演示甲", client.get("/admin/registrations").get_data(as_text=True))
        self.assertEqual(client.get("/admin/people").status_code, 403)
        self.assertEqual(client.get("/admin/registrations.csv").status_code, 403)


class InputTests(unittest.TestCase):
    def test_two_beams_reject_reversal_and_count_complete_direction(self):
        detect = DirectionSequence(timeout=3)
        edges = [(False, False), (True, False), (True, True), (True, False), (False, False),
                 *DirectionSequence.IN, *DirectionSequence.OUT]
        results = [detect.sample(pair, i / 5) for i, pair in enumerate(edges)]
        self.assertEqual([result for result in results if result], ["in", "out"])

    def test_face_requires_stable_frames_and_leaving_the_view(self):
        tracker = StableMatch(3)
        observations = [tracker.sample("S101", False, i / 5) for i in range(6)]
        self.assertEqual(observations.count("S101"), 1)
        for i in range(3):
            tracker.sample(None, True, 2 + i / 5)
        observations = [tracker.sample("S101", False, 3 + i / 5) for i in range(3)]
        self.assertEqual(observations[-1], "S101")

    def test_serial_uid_is_received_with_leading_zero(self):
        master, slave = pty.openpty()
        seen = []
        state = State(False)
        reader = CardReader({
            "device": os.ttyname(slave), "mode": "serial", "baudrate": 115200, "serial_prefix": "UID:",
        }, state, lambda method, uid: seen.append((method, uid)))
        stop = Event()
        worker = Thread(target=reader.run, args=(stop,), daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 3
            while state.snapshot()["devices"].get("rfid", {}).get("status") != "online" and time.monotonic() < deadline:
                time.sleep(0.03)
            os.write(master, b"0BAD00AA\nSTATUS: READY\r\nUID:0012ABCD\r\nUID:0012ABCD\r\n")
            deadline = time.monotonic() + 2
            while not seen and time.monotonic() < deadline:
                time.sleep(0.03)
            self.assertEqual(seen, [("rfid", "0012ABCD")])
        finally:
            stop.set()
            worker.join(1)
            os.close(slave)
            os.close(master)


class Rc522Tests(unittest.TestCase):
    def test_spi_register_encoding_and_crc(self):
        bus = Mock()
        bus.transfer.return_value = bytes((0, 0x92))
        reader = Rc522(bus)
        self.assertEqual(reader.version(), 0x92)
        bus.transfer.assert_called_with(bytes((0xEE, 0)))
        reader.write(0x09, 0x12, 0x34)
        bus.transfer.assert_called_with(bytes((0x12, 0x12, 0x34)))
        self.assertEqual(crc_a(bytes((0x50, 0))), bytes((0x57, 0xCD)))

    def test_seven_byte_card_cascade_and_frame_validation(self):
        block1 = bytes((0x88, 0x04, 0x11, 0x22, 0xBF))
        block2 = bytes((0x33, 0x44, 0x55, 0x66, 0x44))
        sak1, sak2 = bytes((0x04,)), bytes((0x08,))
        reader = Rc522(Mock())
        with patch.object(reader, "value", return_value=0), patch.object(
            reader, "exchange",
            side_effect=[bytes((0x44, 0)), block1, sak1 + crc_a(sak1), block2, sak2 + crc_a(sak2), b""],
        ) as exchange:
            self.assertEqual(reader.read_uid(), "04112233445566")
            exchange.assert_any_call(bytes((0x26,)), tx_bits=7)
            exchange.assert_any_call(bytes((0x95, 0x20)))
        with patch.object(reader, "value", return_value=0), patch.object(
            reader, "exchange", side_effect=[bytes((0x44, 0)), block1, bytes((0x04, 0, 0))],
        ):
            self.assertIsNone(reader.read_uid())


class UnoIntegrationTests(unittest.TestCase):
    def test_card_and_servo_share_one_usb_connection(self):
        master, slave = pty.openpty()
        actions = []
        stop_fake = Event()

        def run_uno():
            frames = TextFrames()
            reader_reset = False
            while not stop_fake.is_set():
                if not select.select([master], [], [], 0.05)[0]:
                    continue
                for line in frames.feed(os.read(master, 256)):
                    if line == "HELLO:RFID":
                        status = b"READY" if reader_reset else b"NO_READER"
                        os.write(master, b"BRIDGE:2:" + status + b"\r\n")
                    elif line == "HELLO":
                        reader_reset = True
                        os.write(master, b"BRIDGE:2:IDLE\r\n")
                    else:
                        action, request_id, value = line.split(":")
                        actions.append((action, int(value)))
                        os.write(master, f"ACK:{request_id}\r\n".encode("ascii"))

        def wait_for(predicate):
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                if predicate():
                    return
                time.sleep(0.03)
            self.fail("Uno 协议验收等待超时")

        fake = Thread(target=run_uno, daemon=True)
        fake.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                config = replace(
                    load_config(ROOT / "config" / "board.toml"),
                    data_dir=Path(directory),
                    rfid={"mode": "uno", "device": os.ttyname(slave), "baudrate": 115200, "reader_enabled": True},
                    servo={"mode": "uno", "closed_us": 1500, "open_us": 1650,
                           "settle_seconds": 0.1, "hold_seconds": 0.25},
                )
                runtime = Runtime(config)
                runtime.service.clock = lambda: datetime(2026, 12, 2, 1, 15, tzinfo=SHANGHAI).timestamp()
                runtime.people.save_student("S101", {
                    "name": "演示甲", "building": "模型楼", "room": "101", "department": "测试", "card": "0012ABCD",
                }, "test", create=True)

                def completed():
                    with runtime.db.connection() as db:
                        return db.execute("SELECT 1 FROM commands WHERE status = 'completed'").fetchone()

                runtime.start()
                try:
                    wait_for(lambda: runtime.state.snapshot()["devices"].get("servo", {}).get("status") == "online")
                    wait_for(lambda: runtime.state.snapshot()["devices"].get("rfid", {}).get("status") == "online")
                    os.write(master, b"UID:0012ABCD\r\n")
                    wait_for(completed)
                    self.assertEqual(actions[:4], [("HOME", 1500), ("PULSE", 1500), ("PULSE", 1650), ("PULSE", 1500)])
                    with runtime.db.connection() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM registrations").fetchone()[0], 1)
                finally:
                    runtime.stop()
                self.assertEqual(actions[-1], ("OFF", 0))
        finally:
            stop_fake.set()
            fake.join(0.6)
            os.close(slave)
            os.close(master)


class ServoDriverTests(unittest.TestCase):
    def test_sysfs_configures_a_50_hz_period_and_disables_on_close(self):
        with tempfile.TemporaryDirectory() as path:
            chip = Path(path)
            (chip / "npwm").write_text("1")
            channel = chip / "pwm0"
            channel.mkdir()
            pwm = LinuxPWM({"pwm_chip": path})
            pwm.set_pulse(1500)
            self.assertEqual((channel / "period").read_text(), "20000000")
            self.assertEqual((channel / "duty_cycle").read_text(), "1500000")
            self.assertEqual((channel / "enable").read_text(), "1")
            pwm.close()
            self.assertEqual((channel / "enable").read_text(), "0")

    def test_pca9685_sets_50_hz_and_a_1500_microsecond_pulse(self):
        with patch("smbus2.SMBus") as smbus:
            pwm = PCA9685({"pca_bus": 1, "pca_address": 0x40, "pca_channel": 0})
            connection = smbus.return_value
            connection.write_byte_data.assert_any_call(0x40, 0xFE, 121)
            pwm.set_pulse(1500)
            connection.write_i2c_block_data.assert_called_with(0x40, 6, [0, 0, 51, 1])
            pwm.close()
            connection.write_i2c_block_data.assert_called_with(0x40, 6, [0, 0, 0, 16])
            connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
