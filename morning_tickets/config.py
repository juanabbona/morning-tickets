"""Configuration loading and the local printing window."""

import math
import re
import tomllib
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import AppError

START = time(8)
ENCODINGS = {"cp437", "cp850", "cp852", "cp858", "cp860", "cp863", "cp865", "cp1252", "iso8859-1"}


@dataclass(frozen=True)
class Printer:
    host: str = "192.168.1.114"
    port: int = 9100
    columns: int = 48
    code_page: int = 19
    encoding: str = "cp858"
    feed_lines: int = 4
    timeout_seconds: float = 10
    post_cut_feed_lines: int = 2
    task_ticket_dots: int = 640
    task_cutter_offset_dots: int = 96


@dataclass(frozen=True)
class Config:
    city: str
    latitude: float
    longitude: float
    zone: ZoneInfo
    token_file: Path
    calendar_ids: tuple[str, ...]
    task_list_ids: tuple[str, ...]
    printer: Printer
    database: Path
    cutoff: time


def load_config(path: Path) -> Config:
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except (OSError, ValueError):
        raise AppError("Cannot read config; check the path and TOML syntax.") from None

    def table(name):
        value = data.get(name, {})
        if not isinstance(value, dict):
            raise AppError(f"[{name}] must be a TOML table.")
        return value

    def read(section, key, check, default=None):
        value = table(section).get(key, default)
        if not check(value):
            raise AppError(f"Invalid or missing configuration: [{section}].{key}.")
        return value

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def number(low, high):
        return lambda value: type(value) in (int, float) and low <= value <= high and math.isfinite(value)

    def integer(low, high):
        return lambda value: type(value) is int and low <= value <= high

    def ids(key, default):
        values = read("google", key, lambda x: isinstance(x, list) and all(map(text, x)), default)
        return tuple(dict.fromkeys(values))

    city = read("location", "city", text)
    latitude = read("location", "latitude", number(-90, 90))
    longitude = read("location", "longitude", number(-180, 180))
    try:
        zone = ZoneInfo(read("location", "timezone", text))
    except (ZoneInfoNotFoundError, ValueError):
        raise AppError("[location].timezone must be an installed IANA timezone.") from None
    cutoff = read("run", "catch_up_cutoff", lambda x: isinstance(x, str) and bool(
        re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", x)), "12:00")
    cutoff = time.fromisoformat(cutoff)
    if cutoff <= START:
        raise AppError("The catch-up cutoff must be after 08:00.")

    defaults = Printer()
    printer = Printer(**{
        key: read("printer", key, check, getattr(defaults, key))
        for key, check in {
            "host": text, "port": integer(1, 65535), "columns": integer(16, 120),
            "code_page": integer(0, 255), "encoding": lambda x: isinstance(x, str) and x in ENCODINGS,
            "feed_lines": integer(1, 255), "timeout_seconds": number(0.1, 120),
            "post_cut_feed_lines": integer(1, 255), "task_ticket_dots": integer(160, 2400),
            "task_cutter_offset_dots": integer(0, 255),
        }.items()
    })
    base = path.absolute().parent
    token_file = base / read("google", "token_file", text, "authorized-user.json")
    database = base / read("run", "database", text, "history.sqlite3")
    if token_file.resolve() == database.resolve():
        raise AppError("The Google token and print database must be different files.")
    return Config(city, latitude, longitude, zone, token_file, ids("calendar_ids", ["primary"]),
                  ids("task_list_ids", []), printer, database, cutoff)


def window_open(now: datetime, day: date, cutoff: time) -> bool:
    return now.date() == day and START <= now.time() < cutoff
