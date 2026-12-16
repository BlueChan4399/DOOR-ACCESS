from pathlib import Path


class Pin:
    """A Linux GPIO character-device line, expressed in logical active/inactive values."""

    def __init__(self, spec, *, output=False):
        self.spec = spec
        self.output = output
        self.chip = self.line = None

    def __enter__(self):
        import gpiod

        name = self.spec["chip"]
        mode = gpiod.Chip.OPEN_BY_PATH if Path(name).is_absolute() else gpiod.Chip.OPEN_BY_LABEL
        self.chip = gpiod.Chip(name, mode)
        try:
            self.line = self.chip.get_line(self.spec["line"])
            flags = gpiod.LINE_REQ_FLAG_ACTIVE_LOW if self.spec.get("active_low", False) else 0
            if self.output:
                self.line.request(consumer="door-model", type=gpiod.LINE_REQ_DIR_OUT, flags=flags)
            else:
                self.line.request(consumer="door-model", type=gpiod.LINE_REQ_DIR_IN, flags=flags)
        except BaseException:
            self.chip.close()
            raise
        return self

    def __exit__(self, *_):
        try:
            if self.output:
                self.write(False)
        finally:
            try:
                self.line.release()
            finally:
                self.chip.close()

    def active(self):
        return bool(self.line.get_value())

    def write(self, active):
        self.line.set_value(int(active))
