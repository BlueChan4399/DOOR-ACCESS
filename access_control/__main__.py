from __future__ import annotations

import argparse
import fcntl
import getpass
import logging
import os
import secrets
import signal
import sys
import time
from contextlib import contextmanager
from threading import Event, Thread

from .actuator.servo import open_servo
from .demo import seed_demo
from .desk.web import create_app
from .identity.face import FaceEngine
from .identity.serial_bridge import SerialBridge
from .runtime import Runtime
from .settings import load_config
from .state import State


@contextmanager
def exclusive(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = directory / "run.lock"
    with file.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("此配置的门禁服务已运行。") from exc
        yield


def session_secret(directory):
    path = directory / "session-key"
    try:
        with path.open("x") as file:
            file.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    return path.read_text().strip()


def terminate(_signum, _frame):
    raise KeyboardInterrupt


def serve(config, seed):
    from cheroot.wsgi import Server

    if seed and not config.demo:
        raise ValueError("实物模式须通过 set-staff 创建管理账号。")
    with exclusive(config.data_dir):
        runtime = Runtime(config)
        if seed:
            seed_demo(runtime)
        server = Server(
            (config.web["host"], config.web["port"]),
            create_app(runtime, session_secret(config.data_dir)),
            numthreads=6, timeout=6, shutdown_timeout=2,
        )
        signal.signal(signal.SIGTERM, terminate)
        server.prepare()
        try:
            runtime.start()
            logging.info("门禁服务监听 %s:%s", config.web["host"], config.web["port"])
            server.serve()
        finally:
            runtime.stopped.set()
            try:
                server.stop()
            finally:
                runtime.stop()


def set_staff(config, args):
    runtime = Runtime(config)
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("管理密码（至少 10 个字符） ")
        if password != getpass.getpass("再次输入管理密码 "):
            raise ValueError("两次输入的密码不同。")
    username = runtime.people.set_staff(args.username, password, args.role, args.scope)
    print(f"已保存账号 {username}")


def send_notifications(config, args):
    runtime = Runtime(config)
    if runtime.notifications is None:
        raise ValueError("请先在 config/local.toml 中启用 email.enabled")
    sent = runtime.notifications.send_now(args.kind)
    print("已发送：" + ("、".join(sent) if sent else "无（没有符合条件的学生或本期已发送）"))


def send_test_email(config, args):
    runtime = Runtime(config)
    if runtime.notifications is None:
        raise ValueError("请先在 config/local.toml 中启用 email.enabled")
    recipient = runtime.notifications.send_test(args.recipient)
    print(f"测试邮件已发送到：{recipient}")


def model_check(config):
    settings = config.camera
    engine = FaceEngine(config.path(settings.get("models_dir", "../models")), settings)
    frame = engine.np.zeros((480, 640, 3), dtype=engine.np.uint8)
    engine.feature(frame)
    vector = engine.recognizer.feature(frame[:112, :112].copy())
    if vector.shape != (1, 128):
        raise ValueError("SFace 输出维度异常")
    print(f"OpenCV {engine.cv.__version__} · YuNet 和 SFace 推理通过 · {vector.size} 维")


def camera_check(config, device):
    import cv2 as cv
    import numpy as np

    device = device or config.camera.get("device")
    if not device:
        raise ValueError("请填写摄像头视频路径或传入 --device。")
    with exclusive(config.data_dir):
        capture = cv.VideoCapture(device, cv.CAP_V4L2)
        try:
            if not capture.isOpened():
                raise ValueError(f"无法打开 {device}")
            capture.set(cv.CAP_PROP_FOURCC, cv.VideoWriter_fourcc(*"MJPG"))
            capture.set(cv.CAP_PROP_FRAME_WIDTH, 640)
            capture.set(cv.CAP_PROP_FRAME_HEIGHT, 480)
            capture.set(cv.CAP_PROP_FPS, 30)
            scores = []
            for _ in range(8):
                ok, frame = capture.read()
                if not ok:
                    raise ValueError("UVC 读取失败。")
                channel_span = np.ptp(frame, axis=2)
                scores.append(float(np.mean(channel_span)))
            print(f"{device} · {frame.shape[1]}×{frame.shape[0]} · 8 帧 · RGB 通道差均值 {np.median(scores):.2f}")
        finally:
            capture.release()


@contextmanager
def calibration_driver(config):
    stop = Event()
    worker = None
    bridge = None
    try:
        if config.servo["mode"] == "uno":
            bridge = SerialBridge(config.uno_serial, State(False), lambda uid: None, report_rfid=False)
            worker = Thread(target=bridge.run, args=(stop,), daemon=True)
            worker.start()
            if not bridge.wait_ready(5):
                raise OSError("Uno 未应答，请检查 USB 路径和固件")
        driver = open_servo(config.servo, bridge)
        try:
            yield driver
        finally:
            driver.close()
    finally:
        stop.set()
        if worker is not None:
            worker.join(1)


def calibrate(config, target):
    if config.demo:
        raise ValueError("请使用实物配置校准舵机。")
    settings = config.servo
    closed = settings.get("closed_us", 1500)
    selected = settings.get("open_us", 1650) if target == "open" else closed
    with exclusive(config.data_dir), calibration_driver(config) as driver:
        try:
            driver.set_pulse(selected)
            time.sleep(1)
        finally:
            driver.set_pulse(closed)
            time.sleep(settings.get("settle_seconds", 0.5))
    print(f"已输出 {selected} μs，并回到关门脉宽 {closed} μs。")


def main():
    parser = argparse.ArgumentParser(description="RK3568 宿舍模型门")
    parser.add_argument("--config", default="config/demo.toml")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("serve", help="启动设备与管理服务")
    run.add_argument("--seed-demo", action="store_true")
    staff = commands.add_parser("set-staff", help="创建管理账号或重置密码")
    staff.add_argument("username")
    staff.add_argument("--role", choices=["admin", "manager", "counselor"], default="admin")
    staff.add_argument("--scope", default="", help="宿管的楼栋，或辅导员的一个学院/班级")
    staff.add_argument("--password-stdin", action="store_true", help=argparse.SUPPRESS)
    send = commands.add_parser("send-notifications", help="立即发送一次晚归提醒（用于测试 SMTP/名单）")
    send.add_argument("--kind", choices=["weekly", "monthly"], default="weekly")
    mail_test = commands.add_parser("send-test-email", help="发送一封测试邮件，不读取学生名单、不写发送记录")
    mail_test.add_argument("recipient", help="收件邮箱")
    commands.add_parser("model-check", help="验证模型推理")
    camera = commands.add_parser("camera-check", help="读帧并输出尺寸与色彩统计")
    camera.add_argument("--device")
    servo = commands.add_parser("calibrate-servo", help="输出一秒校准脉宽后复位，先取下舵臂")
    servo.add_argument("position", choices=["closed", "open"])

    args = parser.parse_args()
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = load_config(args.config)
        if config.mode == "cloud_admin":
            raise ValueError("云端管理模式请使用 access_control.cloud_admin 独立入口。")
        if args.command == "serve":
            serve(config, args.seed_demo)
        elif args.command == "set-staff":
            set_staff(config, args)
        elif args.command == "send-notifications":
            send_notifications(config, args)
        elif args.command == "send-test-email":
            send_test_email(config, args)
        elif args.command == "model-check":
            model_check(config)
        elif args.command == "camera-check":
            camera_check(config, args.device)
        else:
            calibrate(config, args.position)
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
