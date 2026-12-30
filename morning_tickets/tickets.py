"""Lay out printable Spanish text and encode it as native ESC/POS."""

import hashlib
import json
import textwrap
import unicodedata
from dataclasses import dataclass
from datetime import date

from escpos.constants import (
    CODEPAGE_CHANGE, CTL_LF, ESC, GS, HW_INIT, PAPER_FULL_CUT, PAPER_PART_CUT, TXT_SIZE, TXT_STYLE,
)

from .config import Printer
from .icons import LABELS, TASK_SIZE, WEATHER_SIZE, event_card, raster_icon, weather_icon
from .sources import Event, Task, Weather

DAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre")
LINE_DOTS = 32
COMPACT_LINE_DOTS = 25
MOTION_UNITS = GS + b"P\xcb\xcb"  # Request 203 horizontal/vertical units per inch.


@dataclass(frozen=True)
class Line:
    text: str
    bold: bool = False
    centered: bool = False
    scale: int = 1
    compact: bool = False

    @property
    def dots(self) -> int:
        return (COMPACT_LINE_DOTS if self.compact else LINE_DOTS) * self.scale


@dataclass(frozen=True)
class Icon:
    name: str

    @property
    def dots(self) -> int:
        return TASK_SIZE[1] if self.name == "task" else WEATHER_SIZE[1]


@dataclass(frozen=True)
class Gap:
    dots: int


@dataclass(frozen=True)
class AllDay:
    title: str


Block = Line | Icon | Gap | AllDay


@dataclass(frozen=True)
class Ticket:
    identity: str
    label: str
    lines: tuple[Block, ...]
    square: bool = False


def clean(text: str) -> str:
    # Treat titles as text, never as printer commands, extra lines or bidi controls.
    text = unicodedata.normalize("NFC", text)
    return " ".join("".join(" " if unicodedata.category(c).startswith("C") else c
                            for c in text).split())


def printable(text: str, printer: Printer) -> str:
    return text.encode(printer.encoding, errors="replace").decode(printer.encoding)


def temperature(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0").replace(".", ",") + " °C"


def make_tickets(day: date, weather: Weather | None, events: list[Event],
                 tasks: list[Task], printer: Printer) -> list[Ticket]:
    lines: list[Block] = []

    def add(text: str = "", *, bold: bool = False, centered: bool = False, scale: int = 1,
            compact: bool = False, indent: str = ""):
        # Font A uses 12-dot cells. Budget 10 dots for Font B: some printers
        # use 9, but this also wraps correctly on models with wider Font B cells.
        width = printer.columns * 12 // ((10 if compact else 12) * scale)
        segments = textwrap.wrap(printable(clean(text), printer), width=width,
                                 subsequent_indent=indent, break_on_hyphens=False)
        lines.extend(Line(segment, bold, centered, scale, compact) for segment in (segments or [""]))

    add("¡Buen día, Juan!", bold=True, centered=True, scale=2)
    add(f"{DAYS[day.weekday()].capitalize()} {day.day} de {MONTHS[day.month - 1]} de {day.year}", centered=True)
    lines.extend((Gap(48), Icon(weather_icon(weather.code if weather else None))))
    if weather is None:
        add("Pronóstico no disponible", centered=True)
    else:
        add(weather.condition, centered=True)
        add(f"Mín. {temperature(weather.low)} / Máx. {temperature(weather.high)}", centered=True)
    lines.append(Gap(48))
    add("Agenda", bold=True, scale=2, compact=True)
    if not events:
        add("No hay eventos para hoy")
    for i, event in enumerate(events):
        lines.append(Gap(22 if i else 12))
        title = clean(event.title) or "(Sin título)"
        if event.all_day:
            lines.append(AllDay(printable(title, printer)))
        else:
            add(f"{event.when}  {title}", indent="  ")
    tickets = [Ticket("morning", "Agenda de la mañana", tuple(lines))]

    for task in tasks:
        lines = [Icon("task"), Gap(72)]
        title = clean(task.title) or "(Sin título)"
        add(title, bold=True, centered=True, scale=2, compact=True)
        if clean(task.notes):
            lines.append(Gap(20))
            for line in task.notes.strip().splitlines():
                add(line, centered=True)
        key = json.dumps([task.list_id, task.id], ensure_ascii=True, separators=(",", ":"))
        identity = "task-" + hashlib.sha256(key.encode("ascii")).hexdigest()
        tickets.append(Ticket(identity, title, tuple(lines), square=True))
    return tickets


def preview(ticket: Ticket, printer: Printer) -> str:
    lines = []
    for item in ticket.lines:
        if isinstance(item, Icon):
            lines.append(f"[Icono: {LABELS[item.name]}]".center(printer.columns).rstrip())
        elif isinstance(item, Gap):
            lines.append("")
        elif isinstance(item, AllDay):
            lines.extend(textwrap.wrap(item.title, printer.columns))
        else:
            lines.append(item.text.center(printer.columns).rstrip() if item.centered else item.text)
    return "\n".join(lines)


def task_padding(ticket: Ticket, printer: Printer) -> tuple[int, int]:
    content = sum(item.dots for item in ticket.lines if not isinstance(item, AllDay))
    # The head starts behind the previous cut. Shifting advance from the top
    # to the bottom compensates for that head-to-blade distance on paper.
    offset = printer.task_cutter_offset_dots
    pre_cut = LINE_DOTS * printer.feed_lines
    minimum_margin = max(offset, pre_cut - offset)
    white_space = max(printer.task_ticket_dots - content, 2 * minimum_margin)
    lead = white_space // 2
    return lead - offset, white_space - lead + offset - pre_cut


def feed_dots(dots: int) -> bytes:
    whole, remainder = divmod(dots, 255)
    return (ESC + b"J\xff") * whole + (ESC + b"J" + bytes([remainder]) if remainder else b"")


def encode_ticket(ticket: Ticket, printer: Printer, *, last: bool) -> bytes:
    bold, align = TXT_STYLE["bold"], TXT_STYLE["align"]
    out = bytearray(HW_INIT + CODEPAGE_CHANGE + bytes([printer.code_page]) + TXT_STYLE["font"]["a"] + MOTION_UNITS)
    top, bottom = task_padding(ticket, printer) if ticket.square else (0, 0)
    out.extend(feed_dots(top))
    compact = False
    for item in ticket.lines:
        if isinstance(item, Icon):
            out.extend(align["center"] + raster_icon(item.name))
            continue
        if isinstance(item, Gap):
            out.extend(feed_dots(item.dots))
            continue
        if isinstance(item, AllDay):
            out.extend(align["left"] + event_card(item.title, printer.columns * 12))
            continue
        if compact != item.compact:
            compact = item.compact
            out.extend(ESC + b"M" + bytes([compact]))
        out.extend(align["center" if item.centered else "left"])
        out.extend(ESC + b"3" + bytes([item.dots]))
        if item.scale == 2:
            out.extend(TXT_SIZE + b"\x11")
        if item.bold:
            out.extend(bold[True])
        out.extend(item.text.encode(printer.encoding, errors="replace") + CTL_LF)
        if item.bold:
            out.extend(bold[False])
        if item.scale == 2:
            out.extend(TXT_SIZE + b"\x00")
    out.extend(feed_dots(bottom))
    out.extend(ESC + b"3" + bytes([LINE_DOTS]) + ESC + b"d" + bytes([printer.feed_lines]))
    # Use the verified partial command on intermediate tickets. Only the last
    # ticket gets the full cut, with a separate advance after the blade fires.
    if last:
        out.extend(PAPER_FULL_CUT + ESC + b"d" + bytes([printer.post_cut_feed_lines]))
    else:
        out.extend(PAPER_PART_CUT)
    return bytes(out)


def encode_batch(tickets: list[Ticket], printer: Printer) -> list[bytes]:
    return [encode_ticket(ticket, printer, last=(i == len(tickets) - 1)) for i, ticket in enumerate(tickets)]
