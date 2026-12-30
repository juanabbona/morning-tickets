import tempfile
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

from morning_tickets import AppError
from morning_tickets.config import Printer
from morning_tickets.icons import WEATHER_SIZE, event_card, raster_icon
from morning_tickets.printing import acknowledge, print_batch, print_sample, read_history, writable_history
from morning_tickets.sources import Event, Task, Weather
from morning_tickets.tickets import AllDay, Gap, Icon, Line, encode_batch, encode_ticket, make_tickets, preview, task_padding

DAY = date(2026, 9, 16)
PARTIAL = b"\x1d\x56\x01"
FULL = b"\x1d\x56\x00"


class LayoutTest(unittest.TestCase):
    def test_spanish_layout_and_wrap(self):
        printer = replace(Printer(), columns=32)
        event = Event("Reunión de planificación con todos", "Todo el día", all_day=True)
        appointment = Event("Cita con María", "10:00-11:00")
        task = Task("A", "1", "Comprar café y azúcar más unapalabramuylargasinseparadores")
        morning, slip = make_tickets(DAY, Weather("Niebla", 9.5, 21, 45), [event, appointment], [task], printer)
        self.assertEqual(morning.lines[0], Line("¡Buen día, Juan!", bold=True, centered=True, scale=2))
        self.assertEqual(morning.lines[1], Line("Miércoles 16 de septiembre de", centered=True))
        self.assertIn(Line("Niebla", centered=True), morning.lines)
        self.assertIn(Line("Mín. 9,5 °C / Máx. 21 °C", centered=True), morning.lines)
        self.assertIn(Icon("fog"), morning.lines)
        self.assertEqual(morning.lines[-5:], (Line("Agenda", bold=True, scale=2, compact=True), Gap(12),
                                              AllDay(event.title), Gap(22), Line("10:00-11:00 Cita con María")))
        self.assertIn("\nReunión de planificación con\ntodos\n\n", preview(morning, printer))
        self.assertNotIn("Todo el día", preview(morning, printer))
        self.assertNotIn("Tiempo:", preview(morning, printer))
        self.assertEqual(slip.lines[0], Icon("task"))
        self.assertNotIn("HOY", preview(slip, printer))
        self.assertEqual("".join(line.text.replace(" ", "") for line in slip.lines if isinstance(line, Line)),
                         task.title.replace(" ", ""))
        for ticket in (morning, slip):
            self.assertTrue(all(len(line.text.encode(printer.encoding)) * line.scale * (10 if line.compact else 12)
                                <= 12 * printer.columns for line in ticket.lines if isinstance(line, Line)))
        self.assertTrue(all(line.compact and line.dots == 50 and line.centered
                            for line in slip.lines if isinstance(line, Line)))

    def test_unavailable_forecast_and_empty_agenda(self):
        printer = Printer()
        ticket, = make_tickets(DAY, None, [], [], printer)
        self.assertIn("Pronóstico no disponible", preview(ticket, printer))
        self.assertIn("No hay eventos para hoy", preview(ticket, printer))

    def test_native_text_and_centered_raster_icon_bytes(self):
        printer = Printer()
        ticket, = make_tickets(DAY, Weather("Despejado", 8, 22, 0), [], [], printer)
        data = encode_ticket(ticket, printer, last=True)
        self.assertIn(b"\x1ba\x01\x1b3\x40\x1d!\x11\x1bE\x01" + "¡Buen día, Juan!".encode("cp858"), data)
        self.assertIn(b"\x1bJ\x30\x1ba\x01" + raster_icon("sun"), data)
        self.assertIn(b"\x1bJ\x30\x1bM\x01\x1ba\x00\x1b3\x32\x1d!\x11\x1bE\x01Agenda", data)
        self.assertEqual(WEATHER_SIZE, (128, 96))
        self.assertEqual(len(raster_icon("sun")), 8 + (128 // 8) * 96)
        self.assertNotEqual(raster_icon("sun"), raster_icon("rain"))
        self.assertTrue(data.endswith(FULL + b"\x1bd\x02"))

    def test_square_task_combines_centered_content_and_calibrated_feed(self):
        printer = Printer()
        _, task = make_tickets(DAY, None, [], [Task("A", "1", "Café")], printer)
        self.assertTrue(task.square)
        data = encode_ticket(task, printer, last=False)
        # 91 top + 144 icon + 72 gap + 50 title + 155 bottom + 4 * 32 = 640.
        # Visible margins: 91 + 96 offset and 155 + 128 - 96, both 187.
        icon = raster_icon("task")
        self.assertEqual(icon[4:8], b"\x18\x00\x90\x00")  # 192 × 144 dots.
        bitmap = Image.frombytes("1", (192, 144), icon[8:])
        self.assertTrue(bitmap.getpixel((96, 40)))  # Solid black circle
        self.assertEqual(bitmap.getpixel((88, 90)), 0)  # White check
        self.assertIn(b"\x1bJ\x5b\x1ba\x01" + icon, data)
        self.assertIn(b"\x1bJ\x48\x1bM\x01\x1ba\x01\x1b3\x32\x1d!\x11\x1bE\x01", data)
        self.assertTrue(data.endswith(b"\x1bJ\x9b\x1b3\x20\x1bd\x04" + PARTIAL))
        for offset in (0, 96, 130):
            top, bottom = task_padding(task, replace(printer, task_cutter_offset_dots=offset))
            self.assertEqual(top + offset, 187)
            self.assertEqual(bottom + 128 - offset, 187)

    def test_all_day_card_has_rounded_corners_and_light_text(self):
        printer = Printer()
        all_day = Event("Día de la reunión", "Todo el día", all_day=True)
        timed = Event("Consulta", "09:00-09:30")
        ticket, = make_tickets(DAY, None, [all_day, timed], [], printer)
        card = event_card(all_day.title, 576)
        width = 8 * int.from_bytes(card[4:6], "little")
        height = int.from_bytes(card[6:8], "little")
        bitmap = Image.frombytes("1", (width, height), card[8:])
        self.assertEqual(bitmap.getpixel((0, 0)), 0)
        self.assertTrue(bitmap.getpixel((width // 2, 0)))
        self.assertIsNone(bitmap.crop((0, height - 32, width, height)).getbbox())
        box_height = height - 32
        text_rows = [y for y in range(box_height)
                     if bitmap.crop((15, y, width - 15, y + 1)).getextrema()[0] == 0]
        self.assertEqual(text_rows[0], 16)
        self.assertEqual(box_height - text_rows[-1] - 1, 16)
        data = encode_ticket(ticket, printer, last=True)
        self.assertIn(b"\x1ba\x00" + card + b"\x1bJ\x16\x1bM\x00", data)
        self.assertIn(b"09:00-09:30 Consulta", data)

    def test_task_notes_wrap_below_title_in_smaller_native_text(self):
        printer = replace(Printer(), columns=28)
        notes = "Primera línea\n\nComprar café en grano y azúcar morena"
        _, task = make_tickets(DAY, None, [], [Task("A", "1", "Compras", notes)], printer)
        self.assertEqual(task.lines[-6:], (Line("Compras", bold=True, centered=True, scale=2, compact=True),
                                           Gap(20), Line("Primera línea", centered=True), Line("", centered=True),
                                           Line("Comprar café en grano y", centered=True),
                                           Line("azúcar morena", centered=True)))
        data = encode_ticket(task, printer, last=True)
        self.assertIn("azúcar morena".encode("cp858"), data)
        self.assertNotIn("Primera línea", task.label)  # Notes aren't printed by the history command.

    def test_code_page_and_exact_cut_sequences(self):
        printer = replace(Printer(), code_page=2, encoding="cp850", feed_lines=5, post_cut_feed_lines=3)
        tickets = make_tickets(DAY, None, [], [Task("A", "1", "Café \x1dV\x00 ☀")], printer)
        first, last = encode_batch(tickets, printer)
        for payload in (first, last):
            self.assertTrue(payload.startswith(b"\x1b@\x1bt\x02"))
        self.assertTrue(first.endswith(b"\x1bd\x05" + PARTIAL))
        self.assertEqual(first.count(PARTIAL), 1)
        self.assertNotIn(FULL, first)
        self.assertTrue(last.endswith(b"\x1bd\x05" + FULL + b"\x1bd\x03"))
        self.assertEqual(last.count(FULL), 1)
        self.assertNotIn(PARTIAL, last)
        self.assertIn("Café V ?".encode("cp850"), last)


class PrintingTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "history.sqlite3"
        self.printer = Printer()
        self.tickets = make_tickets(DAY, None, [], [Task("A", "1", "Café"), Task("B", "1", "Café")], self.printer)
        self.stream = Mock()
        self.connect = Mock(return_value=self.stream)

    def print(self, day=DAY, allowed=lambda: True, *, reprint=False):
        print_batch(self.path, day, self.tickets, self.printer, allowed=allowed, reprint=reprint, connect=self.connect)

    def states(self):
        return {item["identity"]: item["status"] for item in read_history(self.path, DAY)}

    def test_dedup_by_day_and_task_identity_and_marker_before_send(self):
        states_during_send = []
        self.stream.sendall.side_effect = lambda _: states_during_send.append(self.states())
        self.print()
        self.print()  # No connections to skip sent tickets.
        self.assertEqual(self.connect.call_count, 3)
        self.assertEqual(self.stream.sendall.call_count, 3)
        self.assertEqual(states_during_send[0]["morning"], "sending")
        self.assertEqual(list(self.states().values()), ["sent", "sent", "sent"])
        self.assertEqual(len(read_history(self.path, DAY)), 3)  # Same task ID in two lists is distinct.
        payloads = [call.args[0] for call in self.stream.sendall.call_args_list]
        self.assertTrue(all(payload.endswith(PARTIAL) for payload in payloads[:-1]))
        self.assertTrue(payloads[-1].endswith(FULL + b"\x1bd\x02"))
        self.print(DAY + timedelta(days=1))
        self.assertEqual(self.connect.call_count, 6)

    def test_manual_runs_can_reprint_without_resetting_scheduled_dedup(self):
        self.print(reprint=True)
        self.print(reprint=True)
        self.print()  # Scheduled run still skips all of these.
        self.assertEqual(self.connect.call_count, 6)
        payloads = [call.args[0] for call in self.stream.sendall.call_args_list]
        self.assertEqual(payloads, encode_batch(self.tickets, self.printer) * 2)
        self.assertEqual(list(self.states().values()), ["sent", "sent", "sent"])

    def test_interrupted_manual_reprint_is_not_eligible_for_another_attempt(self):
        self.print()
        self.stream.sendall.side_effect = BrokenPipeError
        with self.assertRaisesRegex(AppError, "needs review"):
            self.print(reprint=True)
        self.assertEqual(self.states()["morning"], "review")
        with self.assertRaisesRegex(AppError, "history has a ticket needing review"):
            self.print(reprint=True)
        self.assertEqual(self.connect.call_count, 4)
        acknowledge(self.path, DAY, "morning")
        self.stream.sendall.side_effect = None
        self.print(reprint=True)
        self.assertEqual(self.connect.call_count, 6)  # Only the two known sent tasks.
        self.assertEqual(self.states()["morning"], "acknowledged")

    def test_skipping_last_candidate_moves_full_cut_to_last_pending_ticket(self):
        print_batch(self.path, DAY, self.tickets[-1:], self.printer, allowed=lambda: True, connect=self.connect)
        self.stream.reset_mock()
        self.print()
        first, last = [call.args[0] for call in self.stream.sendall.call_args_list]
        self.assertTrue(first.endswith(PARTIAL))
        self.assertTrue(last.endswith(FULL + b"\x1bd\x02"))

    def test_pre_write_connection_failure_is_safe_to_retry(self):
        self.connect.side_effect = ConnectionRefusedError
        with self.assertRaisesRegex(AppError, "before sending"):
            self.print()
        self.stream.sendall.assert_not_called()
        self.assertEqual(self.states()["morning"], "ready")
        self.connect.side_effect = None
        self.print()
        self.assertEqual(self.stream.sendall.call_count, 3)

    def test_mid_send_failure_blocks_resend_acknowledge_resumes_remaining(self):
        self.stream.sendall.side_effect = [None, BrokenPipeError()]
        with self.assertRaisesRegex(AppError, "needs review"):
            self.print()
        first_task, second_task = self.tickets[1:]
        self.assertEqual(self.states(), {"morning": "sent", first_task.identity: "review", second_task.identity: "ready"})
        with self.assertRaisesRegex(AppError, "history has a ticket needing review"):
            self.print()
        self.assertEqual(self.connect.call_count, 2)
        acknowledge(self.path, DAY, first_task.identity)
        self.stream.sendall.side_effect = None
        self.print()
        self.assertEqual(self.connect.call_count, 3)
        self.assertEqual(self.states()[first_task.identity], "acknowledged")
        self.assertEqual(self.states()[second_task.identity], "sent")

    def test_restart_flags_dead_process_and_never_retries_ambiguous_send(self):
        self.stream.sendall.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.print()
        self.assertEqual(self.states()["morning"], "sending")
        with self.assertLogs("morning_tickets.printing", level="WARNING"), self.assertRaises(AppError):
            self.print()
        self.assertEqual(self.states()["morning"], "review")
        self.assertEqual(self.connect.call_count, 1)

    def test_second_process_cannot_enter_while_history_is_locked(self):
        with writable_history(self.path), self.assertRaisesRegex(AppError, "Another process"):
            self.print()
        self.connect.assert_not_called()

    def test_print_sample_uses_same_bytes_for_all_tickets_and_no_history(self):
        print_sample(self.tickets, self.printer, connect=self.connect)
        self.assertEqual([call.args[0] for call in self.stream.sendall.call_args_list],
                         encode_batch(self.tickets, self.printer))
        self.assertFalse(self.path.exists())

    def test_print_sample_stops_on_ambiguous_send(self):
        self.stream.sendall.side_effect = [None, BrokenPipeError()]
        with self.assertRaisesRegex(AppError, "check the printer"):
            print_sample(self.tickets, self.printer, connect=self.connect)
        self.assertEqual(self.connect.call_count, 2)
        self.assertFalse(self.path.exists())

    def test_cutoff_can_close_during_connect(self):
        allowed = Mock(side_effect=[True, True, False])
        self.print(allowed=allowed)
        self.connect.assert_called_once()
        self.stream.sendall.assert_not_called()
        self.assertEqual(self.states()["morning"], "ready")
