"""Monochrome pictograms and rounded all-day event cards for ESC/POS."""

from functools import cache
from math import cos, pi, sin

from escpos.constants import S_RASTER_N
from PIL import Image, ImageDraw, ImageFont

WIDTH = 96
HEIGHT = 72
TASK_SIZE = (2 * WIDTH, 2 * HEIGHT)
WEATHER_SIZE = (128, 96)
LABELS = {
    "sun": "sol", "partly_cloudy": "sol y nubes", "cloud": "nube", "fog": "niebla",
    "rain": "lluvia", "snow": "nieve", "storm": "tormenta", "unknown": "pronóstico",
    "task": "marca",
}


def weather_icon(code: int | None) -> str:
    if code == 0:
        return "sun"
    if code in (1, 2):
        return "partly_cloudy"
    if code == 3:
        return "cloud"
    if code in (45, 48):
        return "fog"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code in (95, 96, 99):
        return "storm"
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return "rain"
    return "unknown"


def sun(draw, x: int, y: int, r: int) -> None:
    draw.ellipse((x - r, y - r, x + r, y + r), outline=1, width=4)
    for i in range(8):
        a = i * pi / 4
        draw.line((round(x + (r + 4) * cos(a)), round(y + (r + 4) * sin(a)),
                   round(x + (r + 11) * cos(a)), round(y + (r + 11) * sin(a))), fill=1, width=3)


def cloud(draw, x: int, y: int) -> None:
    draw.rounded_rectangle((x, y + 14, x + 66, y + 34), radius=10, fill=1)
    draw.ellipse((x + 7, y + 7, x + 29, y + 30), fill=1)
    draw.ellipse((x + 20, y, x + 51, y + 30), fill=1)
    draw.ellipse((x + 43, y + 10, x + 61, y + 31), fill=1)


@cache
def raster_icon(name: str) -> bytes:
    image = Image.new("1", (WIDTH, HEIGHT), 0)
    draw = ImageDraw.Draw(image)
    if name == "sun":
        sun(draw, 48, 36, 17)
    elif name == "partly_cloudy":
        sun(draw, 63, 26, 13)
        cloud(draw, 9, 28)
    elif name == "cloud":
        cloud(draw, 15, 17)
    elif name in ("fog", "rain", "snow", "storm"):
        cloud(draw, 15, 6)
        if name == "fog":
            draw.line((22, 49, 73, 49), fill=1, width=4)
            draw.line((32, 59, 63, 59), fill=1, width=4)
        elif name == "rain":
            for x in (32, 50, 68):
                draw.line((x, 47, x - 7, 61), fill=1, width=4)
        elif name == "snow":
            for x, y in ((29, 52), (48, 59), (67, 52)):
                draw.line((x - 5, y, x + 5, y), fill=1, width=2)
                draw.line((x - 3, y - 4, x + 3, y + 4), fill=1, width=2)
                draw.line((x - 3, y + 4, x + 3, y - 4), fill=1, width=2)
        else:
            draw.polygon([(45, 36), (59, 36), (51, 48), (61, 48), (40, 68),
                          (46, 54), (38, 54)], fill=1)
    elif name == "task":
        draw.ellipse((21, 9, 75, 63), fill=1)
        points = [(34, 36), (44, 45), (62, 27)]
        draw.line(points, fill=0, width=6, joint="curve")
        for x, y in (points[0], points[-1]):
            draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=0)
    elif name == "unknown":
        draw.ellipse((26, 14, 70, 58), outline=1, width=4)
        draw.arc((40, 23, 56, 37), 190, 95, fill=1, width=3)
        draw.line((47, 36, 47, 41), fill=1, width=3)
        draw.ellipse((45, 45, 49, 49), fill=1)
    else:
        raise ValueError("Unknown ticket icon")
    size = TASK_SIZE if name == "task" else WEATHER_SIZE
    return raster_image(image.resize(size, Image.Resampling.NEAREST))


def raster_image(image: Image.Image) -> bytes:
    # Mode 1 packs MSB first; 1 means ink. Slice long images into short bands
    # so the printer never has to buffer an entire long event card.
    stride = (image.width + 7) // 8
    width_bytes = stride.to_bytes(2, "little")
    band_rows = max(1, min(255, 9216 // stride))  # Keep small icons in one raster command.
    bands = []
    for start in range(0, image.height, band_rows):
        end = min(start + band_rows, image.height)
        bands.append(S_RASTER_N + width_bytes + (end - start).to_bytes(2, "little")
                     + image.crop((0, start, image.width, end)).tobytes())
    return b"".join(bands)


def wrap_pixels(text: str, font, width: int) -> list[str]:
    lines = []
    while text:
        end = len(text)
        for n in range(1, len(text) + 1):
            if font.getlength(text[:n]) > width:
                split = text.rfind(" ", 0, n)
                end = split if split > 0 else max(n - 1, 1)
                break
        lines.append(text[:end].rstrip())
        text = text[end:].lstrip()
    return lines


def event_card(title: str, width: int) -> bytes:
    """Draw just the title in bold white text on a rounded black box."""
    font = ImageFont.load_default(size=24)
    inset, stroke, pitch = 16, 1, 30
    lines = wrap_pixels(title, font, width - 2 * (inset + stroke))
    # Fit the box to the actual glyphs, not the font's line height: accents,
    # descenders and capitals all affect how much blank space the title needs.
    glyphs = Image.new("1", (width, pitch * len(lines) + 8), 0)
    text = ImageDraw.Draw(glyphs)
    for i, line in enumerate(lines):
        text.text((inset, 4 + i * pitch), line, font=font, anchor="lt", fill=1,
                  stroke_width=stroke, stroke_fill=1)
    _, top, _, bottom = glyphs.getbbox() or (0, 0, 0, 0)
    padding = 16
    box_height = bottom - top + 2 * padding
    # Include a blank strip below the box so the next event stays separated.
    image = Image.new("1", (width, box_height + 32), 0)
    ImageDraw.Draw(image).rounded_rectangle((0, 0, width - 1, box_height - 1), radius=12, fill=1)
    if bottom > top:
        image.paste(0, (0, padding), glyphs.crop((0, top, width, bottom)))
    return raster_image(image)
