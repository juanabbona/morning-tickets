"""Durable ticket state for a TCP printer with no delivery acknowledgement."""

import fcntl
import logging
import socket
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path

from . import AppError
from .config import Printer
from .tickets import Ticket, encode_batch

LOG = logging.getLogger(__name__)
SCHEMA = """CREATE TABLE IF NOT EXISTS tickets (
    local_date TEXT NOT NULL,
    identity TEXT NOT NULL,
    label TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ready', 'sending', 'sent', 'review', 'acknowledged')),
    updated_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (local_date, identity)
)"""


@contextmanager
def writable_history(path: Path) -> Iterator[sqlite3.Connection]:
    # SQLite commits each phase separately. Hold a process lock across the
    # entire send so a second run cannot mistake a live send for a dead one.
    path = path.resolve()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AppError("Another process is using the print history. Try again after it exits.") from None
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute(SCHEMA)
                recovered = db.execute("UPDATE tickets SET status='review', updated_utc=CURRENT_TIMESTAMP "
                                       "WHERE status='sending'").rowcount
            if recovered:
                LOG.warning("%d interrupted ticket(s) need review; see the history command.", recovered)
            yield db


def change_status(db, day, identity, before, after):
    with db:
        changed = db.execute("UPDATE tickets SET status=?, updated_utc=CURRENT_TIMESTAMP "
                             "WHERE local_date=? AND identity=? AND status=?",
                             (after, day, identity, before)).rowcount
        if changed != 1:
            raise AppError("Requested ticket operation does not match the current history state.")


def print_batch(path: Path, day: date, tickets: list[Ticket], printer: Printer, *,
                allowed: Callable[[], bool], reprint: bool = False, connect=socket.create_connection) -> None:
    if not allowed():
        LOG.info("Printing window closed; no tickets sent.")
        return
    key = day.isoformat()
    with writable_history(path) as db:
        with db:
            db.executemany("INSERT INTO tickets(local_date, identity, label, status) VALUES (?, ?, ?, 'ready') "
                           "ON CONFLICT(local_date, identity) DO NOTHING",
                           ((key, ticket.identity, ticket.label) for ticket in tickets))
        history = dict(db.execute("SELECT identity, status FROM tickets WHERE local_date=?", (key,)))
        if "review" in history.values():
            raise AppError("Today's print history has a ticket needing review. Inspect the printer and use history/acknowledge before retrying.")
        # Only explicit manual runs can resend a successfully sent ticket.
        # Encode just the selected tickets so the final one gets the full cut.
        eligible = {"ready", "sent"} if reprint else {"ready"}
        pending = [ticket for ticket in tickets if history[ticket.identity] in eligible]
        payloads = encode_batch(pending, printer)
        skipped = len(tickets) - len(pending)
        sent = 0
        for ticket, payload in zip(pending, payloads, strict=True):
            if not allowed():
                LOG.info("Printing window closed; leaving remaining tickets unsent.")
                break
            try:
                stream = connect((printer.host, printer.port), timeout=printer.timeout_seconds)
            except OSError as exc:
                # No bytes were written. Leave the previous state unchanged.
                raise AppError(f"Printer connection failed before sending ({type(exc).__name__}); "
                               "this ticket is safe to retry.") from None
            with closing(stream):
                if not allowed():
                    LOG.info("Printing window closed before send; leaving remaining tickets unsent.")
                    break
                change_status(db, key, ticket.identity, history[ticket.identity], "sending")
                try:
                    stream.sendall(payload)
                except OSError as exc:
                    change_status(db, key, ticket.identity, "sending", "review")
                    raise AppError(f"Printer send interrupted ({type(exc).__name__}); ticket needs review and won't be resent.") from None
                change_status(db, key, ticket.identity, "sending", "sent")
                sent += 1
        LOG.info("%s: %d ticket(s) sent to TCP, %d already handled. Physical printing is unconfirmed.", key, sent, skipped)


def print_sample(tickets: list[Ticket], printer: Printer, *, connect=socket.create_connection) -> None:
    """Send an explicit hardware test, independent of the daily history."""
    payloads = encode_batch(tickets, printer)
    for number, payload in enumerate(payloads, start=1):
        try:
            stream = connect((printer.host, printer.port), timeout=printer.timeout_seconds)
        except OSError as exc:
            raise AppError(f"Could not connect for sample ticket {number} ({type(exc).__name__}); "
                           f"{number - 1} earlier ticket(s) were sent to TCP.") from None
        with closing(stream):
            try:
                stream.sendall(payload)
            except OSError as exc:
                raise AppError(f"Sample send interrupted on ticket {number} ({type(exc).__name__}); "
                               "check the printer before running the sample again.") from None
    LOG.info("Sample: %d ticket(s) sent to TCP. Physical printing is unconfirmed.", len(payloads))


def read_history(path: Path, day: date | None) -> list[dict]:
    if not path.exists():
        return []
    query = "SELECT local_date, identity, status, label, updated_utc FROM tickets"
    args = ()
    if day:
        query += " WHERE local_date=?"
        args = (day.isoformat(),)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(query + " ORDER BY local_date DESC, identity", args)]


def acknowledge(path: Path, day: date, identity: str) -> None:
    if not path.exists():
        raise AppError("There is no print history to acknowledge.")
    with writable_history(path) as db:
        change_status(db, day.isoformat(), identity, "review", "acknowledged")
    LOG.info("Review acknowledged; ticket remains ineligible for reprint.")
