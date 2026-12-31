from datetime import datetime, time, timedelta
from urllib.parse import urlencode

WINDOW_HOURS = [(10, 14), (14, 18), (18, 22)]


def ready_windows(now):
    """Usual delivery windows for one click, without those that have already ended."""
    windows = []
    for name, day in [("Сегодня", now.date()), ("Завтра", now.date() + timedelta(days=1))]:
        for start, end in WINDOW_HOURS:
            if name == "Сегодня" and now.hour >= end:
                continue
            values = {
                "window_start": datetime.combine(day, time(start)).isoformat("T", "minutes"),
                "window_end": datetime.combine(day, time(end)).isoformat("T", "minutes"),
            }
            windows.append((f"{name} {start} до {end}", urlencode(values)))
    return windows
