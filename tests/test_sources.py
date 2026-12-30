import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import httpx

from morning_tickets import AppError
from morning_tickets.config import Config, Printer
from morning_tickets.sources import Event, Task, Weather, calendar_events, day_bounds, due_tasks, forecast, pages

DAY = date(2026, 3, 8)
ZONE = ZoneInfo("America/Los_Angeles")


def timed(title, start, end):
    return {"summary": title, "start": {"dateTime": start}, "end": {"dateTime": end}}


def all_day(title, start, end):
    return {"summary": title, "start": {"date": start}, "end": {"date": end}}


def task(id, due, **extra):
    return {"id": id, "due": due, "title": id, "status": "needsAction", **extra}


def response(payload):
    request = Mock()
    request.execute.return_value = payload
    return request


class SourcesTest(unittest.TestCase):
    def test_calendar_expands_recurrences_pages_and_filters_dst_day(self):
        start, end = day_bounds(DAY, ZONE)
        self.assertEqual(start, datetime(2026, 3, 8, 8, tzinfo=UTC))
        self.assertEqual(end, datetime(2026, 3, 9, 7, tzinfo=UTC))
        api = Mock()
        endpoint = api.events.return_value.list
        endpoint.side_effect = [
            response({"items": [
                all_day("Varios días", "2026-03-07", "2026-03-09"),
                all_day("Ya terminó", "2026-03-07", "2026-03-08"),
                all_day("Mañana", "2026-03-09", "2026-03-10"),
                timed("Termina a medianoche", "2026-03-08T07:00Z", "2026-03-08T08:00Z"),
                timed("Empezó ayer", "2026-03-08T07:15Z", "2026-03-08T09:00Z"),
                timed("Puntual", "2026-03-08T08:00Z", "2026-03-08T08:00Z"),
                {"status": "cancelled"},
            ], "nextPageToken": "next"}),
            response({"items": [
                {**timed("Recurrente", "2026-03-08T17:30Z", "2026-03-08T18:15Z"),
                 "recurringEventId": "series"},
                timed("Cruza medianoche", "2026-03-09T06:30Z", "2026-03-09T08:30Z"),
                timed("Empieza mañana", "2026-03-09T07:00Z", "2026-03-09T08:00Z"),
            ]}),
        ]
        self.assertEqual(calendar_events(api, ("primary",), DAY, ZONE), [
            Event("Varios días", "Todo el día", all_day=True), Event("Empezó ayer", "00:00-01:00"),
            Event("Puntual", "00:00"), Event("Recurrente", "10:30-11:15"),
            Event("Cruza medianoche", "23:30-24:00"),
        ])
        query = endpoint.call_args_list[0].kwargs
        self.assertTrue(query["singleEvents"])
        self.assertEqual(query["timeZone"], ZONE.key)
        self.assertLessEqual(datetime.fromisoformat(query["timeMin"]), start - timedelta(days=1))
        self.assertGreaterEqual(datetime.fromisoformat(query["timeMax"]), end + timedelta(days=1))
        self.assertEqual(endpoint.call_args.kwargs["pageToken"], "next")

    def test_task_lists_and_tasks_are_paginated_dates_not_converted(self):
        api = Mock()
        lists = api.tasklists.return_value.list
        lists.side_effect = [response({"items": [{"id": "A"}], "nextPageToken": "nextList"}),
                             response({"items": [{"id": "B"}]})]
        tasks = api.tasks.return_value.list
        midnight = "2026-03-08T00:00:00.000Z"  # Previous evening in Los Angeles; still due March 8.
        tasks.side_effect = [
            response({"items": [task("same", midnight), task("overdue", "2026-03-07T00:00:00Z"),
                                task("future", "2026-03-09T00:00:00Z"), task("undated", None),
                                {**task("done", midnight), "status": "completed"},
                                task("deleted", midnight, deleted=True)], "nextPageToken": "nextTask"}),
            response({"items": [task("second", midnight, notes="Llevar café\nY el azúcar")]}),
            response({"items": [task("same", midnight)]}),
        ]
        self.assertEqual(due_tasks(api, (), DAY), [Task("A", "same", "same"),
                                                 Task("A", "second", "second", "Llevar café\nY el azúcar"),
                                                 Task("B", "same", "same")])
        self.assertEqual(lists.call_args.kwargs["pageToken"], "nextList")
        self.assertEqual(tasks.call_args_list[1].kwargs["pageToken"], "nextTask")
        self.assertNotIn("pageToken", tasks.call_args_list[2].kwargs)
        self.assertFalse(tasks.call_args.kwargs["showCompleted"])

    def test_explicit_task_list_skips_discovery(self):
        api = Mock()
        api.tasks.return_value.list.return_value = response({})
        self.assertEqual(due_tasks(api, ("selected",), DAY), [])
        api.tasklists.assert_not_called()
        self.assertEqual(api.tasks.return_value.list.call_args.kwargs["tasklist"], "selected")

    def test_repeated_page_token_is_an_error(self):
        endpoint = Mock(return_value=response({"nextPageToken": "repeated"}))
        with self.assertRaises(AppError):
            list(pages(endpoint))

    def test_forecast_uses_local_date_and_translates_wmo(self):
        cfg = Config("Ejemplo", 0, 0, ZONE, Path("unused"), (), (), Printer(), Path("unused-db"), datetime.min.time())
        get = Mock(return_value=httpx.Response(200, request=httpx.Request("GET", "https://test.invalid"), json={
            "daily": {"time": ["2026-03-07", "2026-03-08"], "weather_code": [0, 95],
                      "temperature_2m_min": [7, 9.5], "temperature_2m_max": [25, 21]},
        }))
        self.assertEqual(forecast(cfg, DAY, get), Weather("Tormenta eléctrica", 9.5, 21, 95))
        params = get.call_args.kwargs["params"]
        self.assertEqual(params["timezone"], ZONE.key)
        self.assertEqual(params["start_date"], "2026-03-08")
        self.assertEqual(params["temperature_unit"], "celsius")
        with self.assertLogs("morning_tickets.sources", level="WARNING"):
            self.assertIsNone(forecast(cfg, DAY, Mock(side_effect=httpx.ConnectError("unavailable"))))
