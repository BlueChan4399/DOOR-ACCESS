import logging
import signal
from threading import Event

from access_control.settings import load_config
from access_control.runtime import Runtime
from access_control.__main__ import exclusive

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

stop = Event()

def shutdown(signum, frame):
    stop.set()

signal.signal(signal.SIGTERM, shutdown)
signal.signal(signal.SIGINT, shutdown)

config = load_config("config/mail-server.toml")

with exclusive(config.data_dir):
    runtime = Runtime(config)

    if runtime.notifications is None:
        raise RuntimeError("Email service disabled")

    logging.info("Door mail worker started")
    runtime.notifications.run(stop)
    logging.info("Door mail worker stopped")
