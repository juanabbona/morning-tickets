import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from googleapiclient.errors import HttpError

from morning_tickets import AppError
from morning_tickets.cli import parser, run, sample
from morning_tickets.config import Config, Printer, load_config
from morning_tickets.sources import SCOPES, Task, authorize, google_data, load_credentials, write_credentials


class ApplicationTest(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = Config("Ciudad", 0, 0, ZoneInfo("UTC"), directory / "authorized-user.json",
                          ("primary",), (), Printer(), directory / "history.sqlite3", time(12))
        self.now = lambda zone: datetime(2026, 9, 16, 8, 30, tzinfo=zone)

    def test_offline_sample_with_no_google_weather_or_printer_calls(self):
        out = io.StringIO()
        with patch("morning_tickets.cli.google_data") as google, patch("morning_tickets.cli.forecast") as weather, \
             patch("morning_tickets.cli.print_sample") as printer, redirect_stdout(out):
            sample(self.cfg.printer)
        google.assert_not_called()
        weather.assert_not_called()
        printer.assert_not_called()
        self.assertEqual(out.getvalue().count("--- corte parcial ---"), 2)
        self.assertIn("--- corte completo + avance ---", out.getvalue())
        for entry in ("Aniversario de Ana\n\n", "09:30-10:15 Reunión", "13:00-14:00 Almuerzo", "17:45 Recoger"):
            self.assertIn(entry, out.getvalue())
        self.assertNotIn("Todo el día", out.getvalue())
        self.assertIn("Café en grano y azúcar morena.", out.getvalue())

    def test_sample_print_requires_explicit_flag(self):
        self.assertFalse(parser().parse_args(["sample"]).send_sample)
        args = parser().parse_args(["sample", "--print"])
        with patch("morning_tickets.cli.print_sample") as printer, patch("morning_tickets.cli.show") as show:
            sample(self.cfg.printer, send=args.send_sample)
        tickets, settings = printer.call_args.args
        self.assertEqual(len(tickets), 3)
        self.assertEqual(settings, self.cfg.printer)
        show.assert_not_called()

    def test_dry_run_previews_every_ticket_without_mutating_history(self):
        self.cfg.database.write_bytes(b"unchanged history")
        out = io.StringIO()
        late = lambda zone: self.now(zone).replace(hour=22)
        with patch("morning_tickets.cli.google_data", return_value=([], [Task("A", "1", "Farmacia")])), \
             patch("morning_tickets.cli.forecast", return_value=None), \
             patch("morning_tickets.cli.print_batch") as printer, redirect_stdout(out):
            run(self.cfg, dry_run=True, now=late)
        self.assertIn("Pronóstico no disponible", out.getvalue())
        self.assertIn("[Icono: marca]", out.getvalue())
        self.assertIn("Farmacia", out.getvalue())
        self.assertNotIn("HOY", out.getvalue())
        self.assertEqual(out.getvalue().count("--- corte parcial ---"), 1)
        self.assertIn("--- corte completo + avance ---", out.getvalue())
        printer.assert_not_called()
        self.assertEqual(self.cfg.database.read_bytes(), b"unchanged history")
        self.assertEqual(list(self.cfg.database.parent.iterdir()), [self.cfg.database])

    def test_tasks_failure_on_second_page_aborts_batch_and_redacts_error(self):
        calendar, tasks_api = Mock(), Mock()
        calendar.events.return_value.list.return_value.execute.return_value = {}
        tasks_api.tasklists.return_value.list.return_value.execute.return_value = {"items": [{"id": "list"}]}
        endpoint = tasks_api.tasks.return_value.list.return_value
        endpoint.execute.side_effect = [
            {"items": [{"id": "id", "status": "needsAction", "due": "2026-09-16T00:00:00Z"}],
             "nextPageToken": "page"},
            HttpError(Mock(status=503, reason="sensitive"), b'{"error":{"message":"SECRET"}}', uri="SECRET"),
        ]
        creds = Mock()
        with patch("morning_tickets.sources.load_credentials", return_value=creds), \
             patch("morning_tickets.sources.AuthorizedHttp"), \
             patch("morning_tickets.sources.build", side_effect=[calendar, tasks_api]), \
             patch("morning_tickets.cli.forecast") as weather, patch("morning_tickets.cli.print_batch") as printer:
            with self.assertRaisesRegex(AppError, "Google Tasks request failed \\(HTTP 503\\)") as err:
                run(self.cfg, dry_run=False, now=self.now)
        self.assertNotIn("SECRET", str(err.exception))
        weather.assert_not_called()
        printer.assert_not_called()
        self.assertFalse(self.cfg.database.exists())

    def test_persistent_catchup_before_open_and_at_or_after_cutoff_is_skipped(self):
        with patch("morning_tickets.cli.google_data") as google, patch("morning_tickets.cli.forecast") as weather, \
             patch("morning_tickets.cli.print_batch") as printer:
            for hour in (2, 7, 12, 23):
                run(self.cfg, dry_run=False, now=lambda zone: self.now(zone).replace(hour=hour, minute=0))
        google.assert_not_called()
        weather.assert_not_called()
        printer.assert_not_called()

    def test_manual_override_allows_late_print_but_not_after_date_changes(self):
        args = parser().parse_args(["run", "--ignore-window"])
        late = self.now(self.cfg.zone).replace(hour=23, minute=59)
        next_day = late + timedelta(minutes=1)
        clock = Mock(side_effect=[late, late, next_day])
        with patch("morning_tickets.cli.google_data", return_value=([], [])) as google, \
             patch("morning_tickets.cli.forecast", return_value=None), \
             patch("morning_tickets.cli.print_batch") as printer:
            run(self.cfg, dry_run=args.dry_run, ignore_window=args.ignore_window, now=clock)
            google.assert_called_once_with(self.cfg, late.date())
            printer.assert_called_once()
            self.assertTrue(printer.call_args.kwargs["reprint"])
            allowed = printer.call_args.kwargs["allowed"]
            self.assertTrue(allowed())
            self.assertFalse(allowed())

    def test_config_defaults_and_relative_paths(self):
        path = self.cfg.token_file.with_name("config.toml")
        path.write_text('[location]\ncity="Ciudad"\nlatitude=0.0\nlongitude=0.0\ntimezone="UTC"\n', encoding="utf-8")
        cfg = load_config(path)
        self.assertEqual(cfg.token_file, self.cfg.token_file)
        self.assertEqual(cfg.database, self.cfg.database)
        self.assertEqual(cfg.calendar_ids, ("primary",))
        self.assertEqual(cfg.task_list_ids, ())
        self.assertEqual(cfg.cutoff, time(12))

    def test_google_refresh_is_persisted_without_printing(self):
        calendar, tasks = Mock(), Mock()
        calendar.events.return_value.list.return_value.execute.return_value = {}
        tasks.tasklists.return_value.list.return_value.execute.return_value = {}
        creds = Mock()
        creds.to_json.side_effect = ['{"token":"old"}', '{"token":"refreshed"}']
        with patch("morning_tickets.sources.load_credentials", return_value=creds), \
             patch("morning_tickets.sources.AuthorizedHttp") as transport, \
             patch("morning_tickets.sources.build", side_effect=[calendar, tasks]) as build:
            self.assertEqual(google_data(self.cfg, self.now(self.cfg.zone).date()), ([], []))
        for call in build.call_args_list:
            self.assertIs(call.kwargs["http"], transport.return_value)
        self.assertEqual(json.loads(self.cfg.token_file.read_text())["token"], "refreshed")
        self.assertEqual(self.cfg.token_file.stat().st_mode & 0o777, 0o600)

    def test_desktop_authorization_is_loopback_and_writes_private_token(self):
        client = self.cfg.token_file.with_name("client_secret.json")
        client.write_text('{"installed": {}}', encoding="utf-8")
        payload = json.dumps({"token": "test-not-a-credential", "refresh_token": "fixture",
                              "client_id": "fake", "client_secret": "fake", "scopes": SCOPES})
        with patch("morning_tickets.sources.InstalledAppFlow") as oauth:
            flow = oauth.from_client_config.return_value
            flow.run_local_server.return_value = Mock(granted_scopes=SCOPES, refresh_token="fixture")
            flow.run_local_server.return_value.to_json.return_value = payload
            authorize(client, self.cfg.token_file)
        self.assertEqual(flow.run_local_server.call_args.kwargs["host"], "127.0.0.1")
        self.assertEqual(flow.run_local_server.call_args.kwargs["port"], 0)
        self.assertEqual(self.cfg.token_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(load_credentials(self.cfg.token_file).refresh_token, "fixture")
        self.cfg.token_file.chmod(0o644)
        write_credentials(self.cfg.token_file, payload)
        self.assertEqual(self.cfg.token_file.stat().st_mode & 0o777, 0o600)
