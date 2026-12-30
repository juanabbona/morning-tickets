"""One-shot printing, previews and authorization."""

import argparse
import json
import logging
import os
from datetime import date, datetime
from pathlib import Path

from . import AppError
from .config import Config, Printer, load_config, window_open
from .printing import acknowledge, print_batch, print_sample, read_history
from .sources import Event, Task, Weather, authorize, forecast, google_data
from .tickets import Ticket, make_tickets, preview

LOG = logging.getLogger(__name__)


def show(tickets: list[Ticket], printer: Printer) -> None:
    for i, ticket in enumerate(tickets):
        if i:
            print()
        print(preview(ticket, printer))
        cut = "corte completo + avance" if i == len(tickets) - 1 else "corte parcial"
        print(f"\n--- {cut} ---")


def run(cfg: Config, *, dry_run: bool, ignore_window: bool = False, now=datetime.now) -> None:
    started = now(cfg.zone)
    day = started.date()

    def allowed():
        current = now(cfg.zone)
        if ignore_window:
            return current.date() == day
        return window_open(current, day, cfg.cutoff)

    if not dry_run and not ignore_window and not window_open(started, day, cfg.cutoff):
        LOG.info("Outside the configured local printing window (08:00 to %s); no tickets sent.",
                 cfg.cutoff.strftime("%H:%M"))
        return
    events, tasks = google_data(cfg, day)
    weather = forecast(cfg, day)
    tickets = make_tickets(day, weather, events, tasks, cfg.printer)
    if dry_run:
        show(tickets, cfg.printer)
    else:
        print_batch(cfg.database, day, tickets, cfg.printer, allowed=allowed, reprint=ignore_window)


def sample(printer: Printer, *, send: bool = False) -> None:
    day = date(2026, 9, 16)
    events = [Event("Aniversario de Ana", "Todo el día", all_day=True),
              Event("Reunión de planificación con el equipo de operaciones", "09:30-10:15"),
              Event("Almuerzo con Lucía", "13:00-14:00"),
              Event("Recoger el paquete en correos", "17:45")]
    tasks = [Task("sample", "1", "Comprar café y azúcar", "Café en grano y azúcar morena."),
             Task("sample", "2", "Revisar la documentación antes de la reunión del próximo miércoles")]
    tickets = make_tickets(day, Weather("Parcialmente nublado", 13.5, 23, 2), events, tasks, printer)
    if send:
        print_sample(tickets, printer)
    else:
        show(tickets, printer)


def iso_date(value: str) -> date:
    try:
        result = date.fromisoformat(value)
        if result.isoformat() == value:
            return result
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("use YYYY-MM-DD")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="morning-tickets", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    auth = commands.add_parser("authorize", help="open a browser to authorize Google on this computer")
    auth.add_argument("--client-secret", type=Path, required=True, help="downloaded Desktop OAuth JSON")
    auth.add_argument("--output", type=Path, required=True, help="destination for the private authorized-user JSON")
    options = {
        "run": "print today's tickets within the configured local window",
        "sample": "preview example tickets or explicitly print them, without Google credentials or history",
        "history": "list ticket states as JSON lines (includes private task titles)",
        "acknowledge": "close a review without allowing the ticket to be reprinted",
    }
    for command, help_text in options.items():
        sub = commands.add_parser(command, help=help_text)
        sub.add_argument("--config", type=Path, default=None if command == "sample" else Path("config.toml"))
        if command == "run":
            sub.add_argument("--dry-run", action="store_true", help="fetch and preview without using printer or history")
            sub.add_argument("--ignore-window", action="store_true",
                             help="manually print (or reprint) today's tickets at any hour")
        elif command == "sample":
            sub.add_argument("--print", dest="send_sample", action="store_true",
                             help="send three sample tickets to the configured or default LAN printer")
        elif command in ("history", "acknowledge"):
            sub.add_argument("--date", type=iso_date, required=(command == "acknowledge"))
            if command == "acknowledge":
                sub.add_argument("--ticket", required=True, help="exact identity from history")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s", force=True)
    # OAuth callbacks and HTTP exceptions can contain secrets or private data.
    # Only emit application-controlled diagnostics, never vendor logs or traces.
    for handler in logging.getLogger().handlers:
        handler.addFilter(logging.Filter("morning_tickets"))
    try:
        if args.command == "authorize":
            authorize(args.client_secret, args.output)
            LOG.info("Google authorization saved to the private output file.")
        elif args.command == "sample":
            sample(load_config(args.config).printer if args.config else Printer(), send=args.send_sample)
        else:
            cfg = load_config(args.config)
            if args.command == "run":
                run(cfg, dry_run=args.dry_run, ignore_window=args.ignore_window)
            elif args.command == "history":
                for row in read_history(cfg.database, args.date):
                    print(json.dumps(row, ensure_ascii=False))
            elif args.command == "acknowledge":
                acknowledge(cfg.database, args.date, args.ticket)
    except AppError as exc:
        LOG.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        LOG.warning("Interrupted; any in-progress ticket may need review.")
        return 130
    except Exception as exc:
        LOG.error("%s failed (%s). Check file paths and permissions; inspect history if a send was in progress.",
                  args.command, type(exc).__name__)
        return 1
    return 0
