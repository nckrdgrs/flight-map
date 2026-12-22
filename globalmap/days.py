"""Local calendar days as integers such as 20261222, in the
process time zone (TZ). A leaf module: imports nothing from the
app, so anything can use it."""
import datetime
import re
import time


def _split(day):
    return day // 10000, day // 100 % 100, day % 100


def day_key(ts):
    """The local day that contains ts."""
    t = time.localtime(ts)
    return t.tm_year * 10000 + t.tm_mon * 100 + t.tm_mday


def day_bounds(day):
    """(start, end) epoch seconds; 23 or 25 h apart on DST days."""
    y, m, d = _split(day)
    return (time.mktime((y, m, d, 0, 0, 0, 0, 0, -1)),
            time.mktime((y, m, d + 1, 0, 0, 0, 0, 0, -1)))


def shift(day, n):
    """The day n days later (earlier when n is negative)."""
    out = datetime.date(*_split(day)) + datetime.timedelta(days=n)
    return out.year * 10000 + out.month * 100 + out.day


def weekday(day):
    """0 is Monday."""
    return datetime.date(*_split(day)).weekday()


def day_text(day):
    return "%04d-%02d-%02d" % _split(day)


def parse_day(text):
    """'2026-12-22' -> 20261222; ValueError("day") if not a date."""
    if not isinstance(text, str) \
            or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError("day")
    y, m, d = (int(part) for part in text.split("-"))
    try:
        datetime.date(y, m, d)
    except ValueError:
        raise ValueError("day") from None
    return y * 10000 + m * 100 + d
