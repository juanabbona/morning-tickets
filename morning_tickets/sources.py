"""Fetch and filter Google data and the Open-Meteo daily forecast."""

import json
import logging
import math
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httplib2
import httpx
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from . import AppError
from .config import Config

LOG = logging.getLogger(__name__)
SCOPES = ("https://www.googleapis.com/auth/calendar.events.readonly",
          "https://www.googleapis.com/auth/tasks.readonly")
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
WMO = {
    0: "Despejado", 1: "Mayormente despejado", 2: "Parcialmente nublado", 3: "Nublado",
    45: "Niebla", 48: "Niebla con escarcha", 51: "Llovizna ligera", 53: "Llovizna moderada",
    55: "Llovizna intensa", 56: "Llovizna helada ligera", 57: "Llovizna helada intensa",
    61: "Lluvia ligera", 63: "Lluvia moderada", 65: "Lluvia intensa",
    66: "Lluvia helada ligera", 67: "Lluvia helada intensa",
    71: "Nevada ligera", 73: "Nevada moderada", 75: "Nevada intensa", 77: "Granos de nieve",
    80: "Chubascos ligeros", 81: "Chubascos moderados", 82: "Chubascos intensos",
    85: "Chubascos de nieve ligeros", 86: "Chubascos de nieve intensos",
    95: "Tormenta eléctrica", 96: "Tormenta con granizo ligero", 99: "Tormenta con granizo intenso",
}


@dataclass(frozen=True)
class Event:
    title: str
    when: str
    all_day: bool = False


@dataclass(frozen=True)
class Task:
    list_id: str
    id: str
    title: str
    notes: str = ""


@dataclass(frozen=True)
class Weather:
    condition: str
    low: float
    high: float
    code: int | None = None


def write_credentials(path: Path, payload: str) -> None:
    # mkstemp creates a private 0600 file; replacement never exposes a partial token.
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".morning-tickets-oauth-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def authorize(client_file: Path, output: Path) -> None:
    if client_file.resolve() == output.resolve():
        raise AppError("Use a separate output file for the authorized-user credentials.")
    try:
        with client_file.open(encoding="utf-8") as stream:
            client = json.load(stream)
        if "installed" not in client:
            raise AppError("Download a Google OAuth client of type Desktop app.")
        flow = InstalledAppFlow.from_client_config(client, scopes=SCOPES, autogenerate_code_verifier=True)
        LOG.info("Opening the browser for Google authorization (loopback only).")
        creds = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=300,
                                     authorization_prompt_message=None, prompt="consent")
        if not creds.refresh_token or (creds.granted_scopes is not None
                                       and set(creds.granted_scopes) != set(SCOPES)):
            raise AppError("Google must grant both read-only scopes and an offline refresh token.")
        write_credentials(output, creds.to_json())
    except AppError:
        raise
    except Exception as exc:
        raise AppError(f"Google authorization failed ({type(exc).__name__}); check the Desktop client and consent settings.") from None


def load_credentials(path: Path) -> Credentials:
    try:
        with path.open(encoding="utf-8") as stream:
            if os.fstat(stream.fileno()).st_mode & 0o077:
                raise AppError("Google token file must be private (chmod 600).")
            info = json.load(stream)
        if set(info.get("scopes", ())) != set(SCOPES) or not info.get("refresh_token"):
            raise AppError("Google token needs both read-only scopes and a refresh token. Run authorize again.")
        return Credentials.from_authorized_user_info(info, scopes=SCOPES)
    except (OSError, ValueError, AttributeError, TypeError):
        raise AppError("Cannot load Google token. Run authorize and check the configured token file.") from None


def pages(list_method, **params):
    seen = set()
    while True:
        response = list_method(**params).execute(num_retries=2)
        yield from response.get("items", [])
        token = response.get("nextPageToken")
        if not token:
            return
        if token in seen:
            raise AppError("Google returned a repeated page token; no batch printed.")
        seen.add(token)
        params["pageToken"] = token


def day_bounds(day: date, zone: ZoneInfo) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, zone)
    end = datetime.combine(day + timedelta(days=1), time.min, zone)
    return start.astimezone(UTC), end.astimezone(UTC)


def event_time(value: dict) -> datetime:
    stamp = datetime.fromisoformat(value["dateTime"])
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=ZoneInfo(value["timeZone"]))
    return stamp.astimezone(UTC)


def calendar_events(api, ids: tuple[str, ...], day: date, zone: ZoneInfo) -> list[Event]:
    start, end = day_bounds(day, zone)
    # Google's search uses the calendar's timezone for all-day dates. Pad the
    # search for calendars in distant zones, then filter in our own local day.
    pad = timedelta(days=2)
    entries = []
    for calendar_id in ids:
        for item in pages(api.events().list, calendarId=calendar_id, singleEvents=True,
                          showDeleted=False, orderBy="startTime", timeZone=zone.key,
                          timeMin=(start - pad).isoformat(), timeMax=(end + pad).isoformat(),
                          maxResults=250):
            if item.get("status") == "cancelled":
                continue
            title = item.get("summary") or "(Sin título)"
            first, last = item["start"], item["end"]
            if "date" in first:
                if date.fromisoformat(first["date"]) <= day < date.fromisoformat(last["date"]):
                    entries.append((0, start, Event(title, "Todo el día", all_day=True)))
                continue
            first, last = event_time(first), event_time(last)
            # Calendar's lower bound excludes end == start; include point
            # events at local midnight and exclude events starting tomorrow.
            if first >= end or last < start or (last == start and first < start):
                continue
            first_local = max(start, first).astimezone(zone).strftime("%H:%M")
            last_local = "24:00" if last >= end else last.astimezone(zone).strftime("%H:%M")
            when = first_local if first == last else f"{first_local}-{last_local}"
            entries.append((1, first, Event(title, when)))
    return [event for _, _, event in sorted(entries, key=lambda entry: (entry[0], entry[1], entry[2].title))]


def due_tasks(api, ids: tuple[str, ...], day: date) -> list[Task]:
    if not ids:
        ids = tuple(item["id"] for item in pages(api.tasklists().list, maxResults=100))
    tasks = {}
    for list_id in ids:
        for item in pages(api.tasks().list, tasklist=list_id, maxResults=100,
                          showCompleted=False, showDeleted=False, showHidden=True, showAssigned=True):
            if item["status"] != "needsAction" or item.get("deleted") or item.get("completed"):
                continue
            due = item.get("due")
            # Tasks stores a nominal date in the RFC3339 string. Never shift it.
            if due and date.fromisoformat(due[:10]) == day:
                key = (list_id, item["id"])
                tasks[key] = Task(*key, item.get("title") or "(Sin título)", item.get("notes") or "")
    return list(tasks.values())


def google_data(cfg: Config, day: date) -> tuple[list[Event], list[Task]]:
    creds = load_credentials(cfg.token_file)
    original = creds.to_json()
    session = AuthorizedHttp(creds, http=httplib2.Http(timeout=20))
    service = "Calendar"
    try:
        calendar = build("calendar", "v3", http=session, cache_discovery=False)
        events = calendar_events(calendar, cfg.calendar_ids, day, cfg.zone)
        service = "Tasks"
        tasks_api = build("tasks", "v1", http=session, cache_discovery=False)
        tasks = due_tasks(tasks_api, cfg.task_list_ids, day)
    except HttpError as exc:
        raise AppError(f"Google {service} request failed (HTTP {exc.resp.status}); no batch printed.") from None
    except RefreshError:
        raise AppError("Google could not refresh credentials. Check consent status or run authorize again; no batch printed.") from None
    except AppError:
        raise
    except Exception as exc:
        raise AppError(f"Google {service} fetch failed ({type(exc).__name__}); no batch printed.") from None
    finally:
        session.close()
        updated = creds.to_json()
        if updated != original:
            try:
                write_credentials(cfg.token_file, updated)
            except OSError:
                raise AppError("Cannot save refreshed Google credentials; check token directory permissions.") from None
    return events, tasks


def forecast(cfg: Config, day: date, get=httpx.get) -> Weather | None:
    try:
        reply = get(WEATHER_URL, params={
            "latitude": cfg.latitude, "longitude": cfg.longitude, "timezone": cfg.zone.key,
            "daily": "weather_code,temperature_2m_min,temperature_2m_max", "temperature_unit": "celsius",
            "start_date": day.isoformat(), "end_date": day.isoformat(),
        }, timeout=10)
        reply.raise_for_status()
        daily = reply.json()["daily"]
        i = daily["time"].index(day.isoformat())
        low, high = daily["temperature_2m_min"][i], daily["temperature_2m_max"][i]
        if not all(type(n) in (float, int) and math.isfinite(n) for n in (low, high)) or low > high:
            raise ValueError("Invalid temperature")
        code = daily["weather_code"][i]
        if type(code) is not int:
            raise ValueError("Missing or invalid weather code")
        return Weather(WMO.get(code, "Condición desconocida"), low, high, code)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        LOG.warning("Open-Meteo forecast unavailable (%s).", type(exc).__name__)
        return None
