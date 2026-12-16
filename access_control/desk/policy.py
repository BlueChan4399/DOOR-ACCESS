from datetime import datetime, time as daytime, timedelta, timezone

SHANGHAI = timezone(timedelta(hours=8), "UTC+8")


class UserError(ValueError):
    pass


def local_stamp(timestamp):
    return datetime.fromtimestamp(timestamp, SHANGHAI)


class NightWindow:
    def __init__(self, config):
        self.start = daytime.fromisoformat(config["late_start"])
        self.end = daytime.fromisoformat(config["late_end"])
        self.always = config["demo_always_late"]

    def current(self, timestamp):
        now = local_stamp(timestamp)
        day = now.date()
        clock = now.time()
        if self.always:
            end = datetime.combine(day + timedelta(days=1), daytime(), SHANGHAI)
        elif self.start < self.end:
            if not self.start <= clock < self.end:
                return None
            end = datetime.combine(day, self.end, SHANGHAI)
        elif clock >= self.start:
            end = datetime.combine(day + timedelta(days=1), self.end, SHANGHAI)
        elif clock < self.end:
            end = datetime.combine(day, self.end, SHANGHAI)
            day -= timedelta(days=1)
        else:
            return None
        return day.isoformat(), end.timestamp()

    def report_day(self, timestamp):
        active = self.current(timestamp)
        return active[0] if active else local_stamp(timestamp).date().isoformat()
