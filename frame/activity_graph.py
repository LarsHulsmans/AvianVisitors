"""A quiet line along the bottom of the frame: detections per hour of the day.

The station's `activity` API action gives the counts for the same window the
collage shows ("today" or the last N hours). This module turns that answer
into one value per hour of the day and draws it: a thin line that runs the
whole day from 00:00 to 24:00, a few clock times underneath and the busiest
hour's count above its peak. It is meant to be read from up close and ignored
from across the room.

All times are the station's own local clock, exactly as the API sends them, so
the frame needs no time zone and no clock of its own.
"""
from __future__ import annotations

import json
import os
import urllib.request
from datetime import datetime, timedelta
from urllib.parse import urlencode

from PIL import Image, ImageDraw, ImageFont

HOUR = timedelta(hours=1)
MAX_SLOTS = 24 * 31 + 1   # the API serves at most 31 days of hours

# Geometry, in panel pixels (the portrait panel is 1200 x 1600).
LINE_MAX = 32       # how far the busiest hour rises above the quiet level
LINE_WIDTH = 2
PEAK_ROOM = 19      # above the line, for the busiest hour's count
LABEL_ROOM = 23     # below the line, for the clock times
STRIP_HEIGHT = PEAK_ROOM + LINE_MAX + LINE_WIDTH + LABEL_ROOM
STRIP_GAP = 16      # kept clear between the birds and the strip
EDGE_INSET = 28     # distance from a panel edge that has no margin set
FONT_PX = 19
TICK_HOURS = (0, 6, 12, 18, 24)

# The panel has no grey ink: a grey would be dithered into specks of every
# colour it has. So the line is the panel's own black, kept thin, and its
# edges are hard (no anti-aliasing) so they stay black on bare paper.
INK = (26, 26, 28)

_FONT_FILES = (
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Italic.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSerif-Italic.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSerifItalic.ttf",
    "/System/Library/Fonts/Supplemental/Times New Roman Italic.ttf",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "avian", "frontend", "fonts", "Caveat.ttf"),
)


def _parse(stamp):
    if not isinstance(stamp, str):
        raise ValueError("activity API sent no time")
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")


def build(payload, want_today=False):
    """Turn an `activity` API answer into the graph's data.

    "day" is what is drawn: 24 values, one per hour of the day. For "today" (or
    a station that resets its window at midnight) these are today's counts and
    the hours still to come are 0. For a rolling window the window is folded
    onto the clock: the last 24 hours give each hour of the day exactly once,
    and a window of several days gives the average per day for each hour.

    "start", "now" and "counts" keep the window hour by hour as it happened;
    they decide when the picture is worth redrawing.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("buckets"), list):
        raise ValueError("activity API has no hour list")
    now = _parse(payload.get("anchor"))
    is_today = payload.get("today") is True
    if want_today and not is_today:
        raise ValueError("activity API did not answer for today")
    whole_day = is_today or payload.get("midnight_clamped") is True
    if whole_day:
        begins = now.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        begins = _parse(payload.get("window_start"))
    start = begins.replace(minute=0, second=0, microsecond=0)
    end = now.replace(minute=0, second=0, microsecond=0) + HOUR
    slots = int((end - start) / HOUR)
    if not 1 <= slots <= MAX_SLOTS or begins > now:
        raise ValueError("activity window is out of range")
    counts = [0] * slots
    for bucket in payload["buckets"]:
        try:
            index = int((datetime.strptime(bucket["hour"], "%Y-%m-%d %H") - start) / HOUR)
            n = int(bucket["n"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("activity API sent an invalid hour") from None
        if 0 <= index < slots and n > 0:
            counts[index] = n
    # Fold onto the clock. covered: how many hours of the window fell in each
    # hour of the day (1 each for exactly 24 hours, 7 each for a week).
    totals, covered = [0.0] * 24, [0.0] * 24
    for index, n in enumerate(counts):
        slot = start + index * HOUR
        share = (min(slot + HOUR, now) - max(slot, begins)) / HOUR
        totals[slot.hour] += n
        covered[slot.hour] += max(0.0, share)
    day = [total / max(1.0, hours) for total, hours in zip(totals, covered)]
    return {"start": start, "end": end, "now": now, "counts": counts, "day": day}


def fetch(base, hours, timeout, auth=None, window_mode="24h"):
    """Ask the station for the window the collage shows. Raises when the
    station cannot answer (an older station has no `activity` action)."""
    today = window_mode == "today"
    params = {"action": "activity", **({"today": 1} if today else {"hours": max(1, int(hours))})}
    url = f"{base.rstrip('/')}/avian/api/birdnet-api.php?{urlencode(params)}"
    request = urllib.request.Request(url, headers={"User-Agent": "AvianVisitors-frame/1.0"})
    if auth:
        request.add_header("Authorization", auth)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read(2_000_000))
    return build(payload, want_today=today)


def finished_hours(activity):
    """[(hour, count)] for the hours that are over and had detections. The
    hour in progress is left out: it changes with every call, and a picture
    that is redrawn once an hour is fresh enough for a line this small."""
    start, now = activity["start"], activity["now"]
    current = int((now - start) / HOUR)
    return [((start + index * HOUR).strftime("%Y-%m-%d %H"), n)
            for index, n in enumerate(activity["counts"]) if n > 0 and index < current]


def strip_box(size, margins):
    """(left, top, right, bottom) of the strip: along the bottom of the margin
    box, or a little in from a panel edge that has no margin."""
    width, height = size
    left, _top, right, bottom = margins
    x0, x1 = (left or EDGE_INSET), width - (right or EDGE_INSET)
    y1 = height - (bottom or EDGE_INSET)
    return x0, y1 - STRIP_HEIGHT, x1, y1


def bird_margins(size, margins):
    """The margins the birds must keep when the strip is drawn: the bottom one
    grows so no bird or name reaches into the strip."""
    left, top, right, _bottom = margins
    return left, top, right, size[1] - strip_box(size, margins)[1] + STRIP_GAP


def _font(size):
    for path in _FONT_FILES:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow before 10.1 has only the small bitmap font
        return ImageFont.load_default()


def line_points(day, width):
    """The line as (x, rise) pairs, x across the strip and rise in pixels above
    the quiet level. One point in the middle of each hour, and the line runs on
    level to both ends so it spans the day from 00:00 to 24:00."""
    peak = max(day)
    rises = [(LINE_MAX * value / peak if peak > 0 else 0.0) for value in day]
    slot = width / 24
    return [(0.0, rises[0])] + [((hour + 0.5) * slot, rise) for hour, rise in enumerate(rises)] + [(width - 1.0, rises[-1])]


def peak_label(value):
    """The busiest hour's count; an average over several days may need a decimal."""
    return str(round(value)) if value >= 9.95 or abs(value - round(value)) < 0.05 else f"{value:.1f}"


def draw(img, activity, margins):
    """Draw the strip onto img (RGB, panel sized) and return its box."""
    x0, y0, x1, y1 = strip_box(img.size, margins)
    day = activity["day"]
    width = x1 - x0
    if width < 40 or len(day) != 24:
        return None
    font = _font(FONT_PX)
    level = PEAK_ROOM + LINE_MAX            # strip-local y of the quiet level
    # Drawn four times too large and cut back to hard black: an even thin line
    # on any slope, with no grey edge for the panel to speckle.
    scale = 4
    big = Image.new("L", (width * scale, (level + LINE_WIDTH) * scale), 0)
    points = [(x * scale + scale / 2, (level - rise) * scale + LINE_WIDTH * scale / 2)
              for x, rise in line_points(day, width)]
    ImageDraw.Draw(big).line(points, fill=255, width=LINE_WIDTH * scale, joint="curve")
    mask = big.resize((width, level + LINE_WIDTH), Image.LANCZOS).point(lambda v: 255 if v >= 128 else 0)
    img.paste(INK, (x0, y0), mask)

    canvas = ImageDraw.Draw(img)

    def text(label, centre, y, above=False):
        box = canvas.textbbox((0, 0), label, font=font)
        w, h = box[2] - box[0], box[3] - box[1]
        x = min(max(centre - w / 2, x0), x1 - w)
        canvas.text((round(x - box[0]), round((y - h if above else y) - box[1])), label, font=font, fill=INK)

    slot = width / 24
    for hour in TICK_HOURS:
        x = min(x0 + round(hour * slot), x1 - 1)
        canvas.line((x, y0 + level + LINE_WIDTH, x, y0 + level + LINE_WIDTH + 3), fill=INK, width=1)
        text(f"{hour:02d}:00", x0 + hour * slot, y0 + level + LINE_WIDTH + 6)
    peak = max(day)
    if peak > 0:
        text(peak_label(peak), x0 + (day.index(peak) + 0.5) * slot, y0 + PEAK_ROOM - 3, above=True)
    return x0, y0, x1, y1
