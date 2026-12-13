#!/usr/bin/env python3
"""Frame-Pi client: turn a collage screenshot into Inky panel pixels.

Runs on the frame Pi (a 3 A+ or Zero 2 W) on a systemd timer. Each run it decides whether a
refresh is worth it (the species set or call-count brackets changed, and it
is not quiet hours), then crops the title and collage from the screenshot,
centres and mats them, and pushes the result to the Inky Impression 13.3".
``--preview out.png`` writes an approximate 6-ink dither instead, so the
look can be checked on any machine without the panel.
"""
from __future__ import annotations

import argparse
import fcntl
import base64
import hashlib
import inspect
import io
import json
import math
import os
import re
import signal
import statistics
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from PIL import Image, ImageChops, ImageDraw, ImageFont

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    import tomli as tomllib

PANEL_W, PANEL_H = 1200, 1600  # portrait; the panel itself is 1600x1200

# Approximate Spectra-6 inks, used only for --preview. On hardware the Inky
# library maps to the panel's real palette.
SPECTRA6 = [(236, 234, 223), (26, 26, 28), (165, 60, 56),
            (198, 176, 74), (49, 71, 130), (58, 110, 72)]

DEFAULTS = {
    "base_url": "http://birdnet.local",
    "species_source": "",   # "" = the recent API; "birdweather" = one station or a ZIP
    "zip": "",              # BirdWeather ZIP / postal code (use one locator only)
    "bw_station_id": "",    # public BirdWeather station ID (use instead of zip)
    "bw_days": 7,           # BirdWeather lookback window, in days
    "bw_country": "us",     # geocoder country for the ZIP
    "hours": 24,
    "window_mode": "24h",   # "24h" (rolling) or "today" (since local midnight)
    "status_text_24h": "24H",      # top-right status label when mode is 24h
    "status_text_today": "TODAY",  # top-right status label when mode is today
    "image": "",            # local PNG written by the shooter
    "image_url": "",        # or a published screenshot URL
    "content_mode": "birds",  # birds | paintings
    "vangogh_painting": "self_portrait_felt_hat",
    "painting_scale": 1.0,
    "painting_cycle": False,
    "painting_cycle_seconds": 300,
    "shoot": False,         # or capture inline (needs a browser; the 3 A+ and Zero 2 W both handle it)
    "shoot_title": None, "shoot_subtitle": None,
    "shoot_subtitle_24h": None,    # optional mode override for large headline text
    "shoot_subtitle_today": None,  # optional mode override for large headline text
    "shoot_headline_px": 42, "shoot_eyebrow_px": 18, "shoot_lowercase": False,
    "shoot_mat": 0.04, "shoot_small_floor": 0.04, "shoot_count_exp": 0.65,
    "shoot_collage_vh": 52,
    "shoot_title_gap_px": 14,
    "shoot_group_y": "center",      # flex-start | center | flex-end
    "shoot_collage_lock_center": False,
    "shoot_title_detached": False,
    "shoot_title_offset_y_px": 0,
    "shoot_full_y_shift_px": 0,
    "shoot_full_collage_vh": 140,
    "shoot_full_text_y_px": 0,
    "shoot_pad_top_px": None,
    "shoot_pad_side_px": None,
    "shoot_pad_bottom_px": None,
    "layout_mode": "framed",  # "framed" (A5 mat layout) or "full" (edge-to-edge panel)
    # Safe area for full layout, in panel pixels (the portrait panel is 1200x1600).
    # Nothing is drawn outside these margins, e.g. where an inner frame covers the screen.
    "margin_left": 0, "margin_right": 0, "margin_top": 0, "margin_bottom": 0,
    "bird_names": False,
    # A small line graph along the bottom: detections per hour of the day over
    # the window the frame shows. Full layout, station (not BirdWeather) source.
    "activity_graph": False,
    "mat": 0.0,             # extra global shrink of the content inside the A5 opening
    "opening": 0.7071,      # opening height as a panel fraction; 0.7071 preserves A5
    "rotate": 90,           # 90 or 270 if the frame hangs the other way up
    "saturation": 0.6,
    "panel": "",            # "el133uf1" forces the 13.3" driver if auto() fails
    "quiet_start": 0, "quiet_end": 0,    # 0/0 = no quiet hours
    "heal_hours": 24,
    "state": "~/.birdframe/state.json",
    "cache": "~/.birdframe",
    "bundle_root": "~/.birdframe/bundles",
    "timeout": 180,      # seconds; a Zero 2 W needs ~70-120s to shoot the collage
    "basic_user": None, "basic_pass": None,
}

def _auth(cfg):
    if not cfg.get("basic_user"):
        return None
    raw = f"{cfg['basic_user']}:{cfg.get('basic_pass') or ''}".encode()
    return "Basic " + base64.b64encode(raw).decode()


# --- change detection -------------------------------------------------------
def slugify(sci):
    return re.sub(r"[^a-z0-9]+", "-", sci.lower()).strip("-")


def _bucket(n):
    for i, edge in enumerate((1, 2, 5, 15, 40, 100, 300, 1000)):
        if n <= edge:
            return i
    return 8


def _normalize_window_mode(mode):
    mode = str(mode or "24h").strip().lower()
    return "today" if mode == "today" else "24h"


def _normalize_layout_mode(mode):
    mode = str(mode or "framed").strip().lower()
    return "full" if mode == "full" else "framed"


def _active_layout_mode(cfg):
    return _normalize_layout_mode(cfg.get("_layout_mode", cfg.get("layout_mode", "framed")))


def _normalize_content_mode(mode):
    mode = str(mode or "birds").strip().lower()
    if mode in {"vangogh", "paintings"}:
        return "paintings"
    return "birds"


def _normalize_painting_scale(scale):
    try:
        value = float(scale)
    except Exception:  # noqa: BLE001
        return 1.0
    return max(0.6, min(2.2, value))


def _normalize_painting_offset(value):
    try:
        f = float(value)
    except Exception:  # noqa: BLE001
        return 0.0
    return max(-1.0, min(1.0, f))


def _normalize_cycle_seconds(value):
    try:
        s = int(float(value))
    except Exception:  # noqa: BLE001
        return 300
    return max(10, min(86400, s))


def _active_content_mode(cfg):
    return _normalize_content_mode(cfg.get("_content_mode", cfg.get("content_mode", "birds")))


def _hours_since_midnight(now_local=None):
    now_local = now_local or datetime.now()
    midnight = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    secs = max(0, (now_local - midnight).total_seconds())
    # API expects integer hours. Round up so 00:01 still means "today".
    return max(1, int((secs + 3599) // 3600))


def _fetch_recent_payload(base, timeout, auth=None, **params):
    url = f"{base.rstrip('/')}/avian/api/birdnet-api.php?{urlencode({**params, 'action': 'recent'})}"
    req = urllib.request.Request(url, headers={"User-Agent": "AvianVisitors-frame/1.0"})
    if auth:
        req.add_header("Authorization", auth)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read(2_000_000))
    if not isinstance(data, dict) or not isinstance(data.get("species"), list):
        raise ValueError("recent API has no species list")
    return data


def _fetch_recent_url(base, timeout, auth=None, **params):
    return _fetch_recent_payload(base, timeout, auth, **params)["species"]


def fetch_recent(base, hours, timeout, auth=None, window_mode="24h"):
    mode = _normalize_window_mode(window_mode)
    if mode == "today":
        try:
            payload = _fetch_recent_payload(base, timeout, auth, today=1)
            # Older API builds can ignore today=1 and still return a rolling
            # window. Only trust this response if the payload confirms today.
            if payload.get("today") is True:
                return payload.get("species", [])
        except Exception:
            pass
        # Backward compatibility for older API deployments without today=1.
        hrs = _hours_since_midnight()
        species = _fetch_recent_url(base, timeout, auth, hours=hrs)
        # Around midnight, a 1-hour fallback can include late detections from
        # yesterday. If rows include top_at, keep only today's rows.
        if hrs <= 1 and species:
            today = datetime.now().strftime("%Y-%m-%d")
            with_top_at = [s for s in species if s.get("top_at")]
            if with_top_at:
                species = [s for s in species if str(s.get("top_at") or "").startswith(today)]
        return species
    return _fetch_recent_url(base, timeout, auth, hours=max(1, int(hours)))


def signature(species, scope=""):
    items = sorted((slugify(s["sci"]), _bucket(int(s.get("n") or 1))) for s in species)
    material = [scope, items] if scope else items
    return hashlib.sha256(json.dumps(material).encode()).hexdigest()[:16]


def birdweather_locator(cfg):
    """Return (kind, value) for the one configured BirdWeather source."""
    station = cfg.get("bw_station_id")
    has_station = station not in (None, "", 0)
    zip_code = cfg.get("zip")
    has_zip = isinstance(zip_code, str) and bool(zip_code.strip())
    if has_station and has_zip:
        raise ValueError("BirdWeather config must use either bw_station_id or zip, not both")
    if has_station:
        import birdweather
        return "station", birdweather.station_id(station)
    if has_zip:
        return "zip", zip_code.strip()
    raise ValueError("BirdWeather config needs bw_station_id or zip")


def birdweather_signature_scope(cfg):
    kind, value = birdweather_locator(cfg)
    if kind == "station":
        return f"birdweather:station:{value}:days:{cfg['bw_days']}"
    return f"birdweather:zip:{cfg['bw_country']}:{value}:days:{cfg['bw_days']}"


def fetch_species(cfg, auth=None, drawable=None):
    """The species list the signature is built from: the BirdNET-Pi recent API
    by default, or BirdWeather detections from one station or near a ZIP when
    species_source = "birdweather"."""
    if cfg.get("species_source") == "birdweather":
        import birdweather
        kind, value = birdweather_locator(cfg)
        inventory = {} if drawable is None else {"drawable": drawable}
        if kind == "station":
            return birdweather.species_for_station(
                value, days=cfg["bw_days"], **inventory
            )
        return birdweather.species_for_zip(
            value,
            country=cfg["bw_country"],
            days=cfg["bw_days"],
            **inventory,
        )
    return fetch_recent(cfg["base_url"], cfg["hours"], cfg["timeout"], auth,
                        window_mode=cfg.get("_window_mode", cfg.get("window_mode", "24h")))


def _painting_edits_path(cfg):
    return Path(os.path.expanduser(cfg.get("cache", "~/.birdframe"))) / "painting_edits.json"


def _load_painting_edits(cfg):
    path = _painting_edits_path(cfg)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        if isinstance(data, dict):
            return {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except Exception:  # noqa: BLE001
        return {}
    return {}


def _list_painting_keys(cfg):
    from vangogh import PAINTINGS

    keys = [p["key"] for p in PAINTINGS]
    pdir = Path(os.path.expanduser(cfg.get("cache", "~/.birdframe"))) / "paintings"
    if pdir.exists():
        for path in sorted(pdir.iterdir()):
            if not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                continue
            keys.append(f"local:{path.name}")
    return keys


def _select_active_painting_key(cfg, state, now):
    keys = _list_painting_keys(cfg)
    requested = str(cfg.get("vangogh_painting", "") or "").strip()
    if not keys:
        return requested or "self_portrait_felt_hat"
    if requested not in keys:
        requested = keys[0]
    if not bool(cfg.get("painting_cycle", False)):
        state["painting_cycle_index"] = keys.index(requested)
        state["painting_cycle_count"] = len(keys)
        state["last_painting_cycle_at"] = now
        return requested
    interval = _normalize_cycle_seconds(cfg.get("painting_cycle_seconds", 300))
    prev_count = int(state.get("painting_cycle_count") or 0)
    idx = int(state.get("painting_cycle_index") or -1)
    last_at = float(state.get("last_painting_cycle_at") or 0)
    if prev_count != len(keys) or idx < 0 or idx >= len(keys):
        idx = keys.index(requested)
        state["last_painting_cycle_at"] = now
    elif now - last_at >= interval:
        idx = (idx + 1) % len(keys)
        state["last_painting_cycle_at"] = now
    state["painting_cycle_index"] = idx
    state["painting_cycle_count"] = len(keys)
    return keys[idx]


def _fetch_vangogh_image(cfg, timeout):
    from vangogh import PAINTINGS, painting_by_key

    def _paintings_dir() -> Path:
        return Path(os.path.expanduser(cfg.get("cache", "~/.birdframe"))) / "paintings"

    def _fit_painting(img):
        img = img.convert("RGB")
        edits = _load_painting_edits(cfg)
        active_key = str(cfg.get("_active_painting_key", cfg.get("vangogh_painting", "")) or "")
        edit = edits.get(active_key, {})
        scale = _normalize_painting_scale(edit.get("scale", cfg.get("painting_scale", 1.0)))
        offset_x = _normalize_painting_offset(edit.get("offset_x", 0.0))
        offset_y = _normalize_painting_offset(edit.get("offset_y", 0.0))
        cover = max(PANEL_W / img.width, PANEL_H / img.height)
        factor = cover * scale
        nw = max(1, round(img.width * factor))
        nh = max(1, round(img.height * factor))
        resized = img.resize((nw, nh), Image.LANCZOS)
        canvas = Image.new("RGB", (PANEL_W, PANEL_H), (244, 239, 231))
        max_x = max(0, nw - PANEL_W)
        max_y = max(0, nh - PANEL_H)
        ox = int(round(max_x / 2 + offset_x * (max_x / 2)))
        oy = int(round(max_y / 2 + offset_y * (max_y / 2)))
        ox = max(0, min(max_x, ox))
        oy = max(0, min(max_y, oy))
        if nw >= PANEL_W and nh >= PANEL_H:
            return resized.crop((ox, oy, ox + PANEL_W, oy + PANEL_H))
        px = (PANEL_W - nw) // 2
        py = (PANEL_H - nh) // 2
        canvas.paste(resized, (px, py))
        return canvas

    requested_key = str(cfg.get("_active_painting_key", cfg.get("vangogh_painting", "")) or "").strip()
    if requested_key.startswith("local:"):
        local_name = os.path.basename(requested_key.split(":", 1)[1])
        local_path = _paintings_dir() / local_name
        if local_path.exists() and local_path.is_file():
            try:
                return _fit_painting(Image.open(local_path))
            except Exception:
                pass

    requested = painting_by_key(requested_key)
    titles = [requested] + [painting for painting in PAINTINGS if painting["key"] != requested["key"]]
    last_error = None
    for painting in titles:
        try:
            req = urllib.request.Request(painting["url"], headers={"User-Agent": "AvianVisitors-frame/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return _fit_painting(Image.open(io.BytesIO(r.read(20_000_000))))
        except Exception as exc:  # noqa: BLE001
            last_error = exc
    img = Image.new("RGB", (PANEL_W, PANEL_H), (244, 239, 231))
    draw = ImageDraw.Draw(img)
    message = f"Van Gogh art unavailable\n{requested['title']}"
    draw.multiline_text((80, 120), message, fill=(45, 41, 36), spacing=16, align="left")
    if last_error is not None:
        draw.text((80, 260), str(last_error), fill=(107, 98, 88))
    return img


# --- image ------------------------------------------------------------------
def get_image(src, timeout, auth=None):
    if re.match(r"^https?://", src):
        req = urllib.request.Request(src, headers={"User-Agent": "AvianVisitors-frame/1.0"})
        if auth:
            req.add_header("Authorization", auth)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return Image.open(io.BytesIO(r.read(20_000_000))).convert("RGB")
    return Image.open(os.path.expanduser(src)).convert("RGB")


def fit_panel(img):
    if img.size != (PANEL_W, PANEL_H):
        img = img.resize((PANEL_W, PANEL_H), Image.LANCZOS)
    return img


def _paper(img):
    """Median of the four corners, robust to a stray inked corner."""
    w, h = img.size
    px = (img.getpixel(p) for p in ((4, 4), (w - 5, 4), (4, h - 5), (w - 5, h - 5)))
    return tuple(int(statistics.median(c)) for c in zip(*px))


# The opening is a 1:sqrt(2) rectangle centred in the panel. `opening` sets
# how much of the panel height it covers; 0.7071 preserves the A5 default.
def opening_size(opening):
    if isinstance(opening, bool):
        raise ValueError("opening must be greater than 0 and at most 1")
    try:
        opening = float(opening)
    except (TypeError, ValueError) as exc:
        raise ValueError("opening must be greater than 0 and at most 1") from exc
    if not 0 < opening <= 1:
        raise ValueError("opening must be greater than 0 and at most 1")
    h = PANEL_H * opening
    return h / 1.41421, h


def _place(content, paper, mat, opening):
    box_w, box_h = opening_size(opening)
    s = min(box_w * (1 - mat) / content.width, box_h * (1 - mat) / content.height)
    nw, nh = max(1, round(content.width * s)), max(1, round(content.height * s))
    content = content.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGB", (PANEL_W, PANEL_H), paper)
    canvas.paste(content, ((PANEL_W - nw) // 2, (PANEL_H - nh) // 2))
    return canvas


def _region_bbox(img, paper, y0, y1):
    region = img.crop((0, y0, img.width, y1))
    diff = ImageChops.difference(region, Image.new("RGB", region.size, paper))
    bb = diff.convert("L").point(lambda p: 255 if p > 34 else 0).getbbox()
    return None if not bb else (bb[0], y0 + bb[1], bb[2], y0 + bb[3])


def _scale_w(img, target_w):
    s = target_w / img.width
    return img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)


def _scale_h(img, target_h):
    s = target_h / img.height
    return img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)


def _centroid_x(img, paper):
    """Horizontal centre of ink weight (what the eye reads as centred)."""
    m = ImageChops.difference(img, Image.new("RGB", img.size, paper)).convert("L")
    cols = list(m.resize((img.width, 1), Image.BOX).tobytes())
    total = sum(cols) or 1
    return sum(x * v for x, v in enumerate(cols)) / total


# Content layout inside the A5 opening: the title and collage are sized
# independently (as fractions of the opening width), so tuning one leaves the
# other untouched. gap is a fraction of the opening height.
TITLE_H_FRAC, COLLAGE_FRAC, GAP_FRAC = 0.065, 0.66, 0.1


def mat_and_center(img, mat, opening):
    """Crop the title and collage, size each to a fraction of the opening,
    stack with a gap, and centre on the panel."""
    img = img.convert("RGB")
    paper = _paper(img)
    mask = ImageChops.difference(img, Image.new("RGB", img.size, paper))
    mask = mask.convert("L").point(lambda p: 255 if p > 34 else 0)
    full = mask.getbbox()
    if not full:
        return img
    levels = list(mask.resize((1, img.height), Image.BOX).tobytes())  # per-row content
    top, bot = full[1], full[3]
    split, run = None, 0
    for y in range(top, bot):
        if levels[y] <= 2:
            run += 1
            if run >= 60:  # split below the headline; a 60px band clears the ~30px eyebrow/headline gap so the title stays whole
                cy = y
                while cy < bot and levels[cy] <= 2:
                    cy += 1
                split = (y - run + 1, cy)
                break
        else:
            run = 0
    tb = _region_bbox(img, paper, top, split[0]) if split else None
    cb = _region_bbox(img, paper, split[1], bot + 1) if split else None
    ow, oh = opening_size(opening)
    box_w, box_h = ow * (1 - mat), oh * (1 - mat)
    if not (tb and cb):
        return _place(img.crop(full), paper, mat, opening)
    title = _scale_h(img.crop(tb), box_h * TITLE_H_FRAC)
    gap = round(box_h * GAP_FRAC)
    # Size the collage to fill the room left under the fixed-size title,
    # binding on whichever of width or remaining height runs out first, so the
    # title stays a consistent size whether the collage is tall or compact
    # instead of ballooning when the collage happens to be short.
    coll = img.crop(cb)
    cs = min(box_w * COLLAGE_FRAC / coll.width, (box_h - title.height - gap) / coll.height)
    collage = coll.resize((max(1, round(coll.width * cs)), max(1, round(coll.height * cs))), Image.LANCZOS)
    ccx = _centroid_x(collage, paper)  # centre the collage by ink weight, not bbox
    half = max(ccx, collage.width - ccx)
    # A wildly off-centre collage can push the centroid-mirrored width (2*half)
    # past the A5 opening; shrink only the collage, never the fixed-size title,
    # so nothing spills under the physical mat.
    if 2 * half > box_w:
        s = box_w / (2 * half)
        collage = collage.resize((max(1, round(collage.width * s)), max(1, round(collage.height * s))), Image.LANCZOS)
        ccx = round(ccx * s)
        half = max(ccx, collage.width - ccx)
    cw = round(max(title.width, 2 * half))
    comp = Image.new("RGB", (cw, title.height + gap + collage.height), paper)
    comp.paste(title, ((cw - title.width) // 2, 0))
    comp.paste(collage, (round(cw / 2 - ccx), title.height + gap))
    canvas = Image.new("RGB", (PANEL_W, PANEL_H), paper)
    canvas.paste(comp, ((PANEL_W - comp.width) // 2, (PANEL_H - comp.height) // 2))
    return canvas


def quantize_spectra6(img):
    pal = Image.new("P", (1, 1))
    flat = [c for ink in SPECTRA6 for c in ink]
    flat += list(SPECTRA6[0]) * ((768 - len(flat)) // 3)  # pad the 256-entry palette with paper
    pal.putpalette(flat[:768])
    return img.convert("RGB").quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG).convert("RGB")


def _draw_mat_box(img, opening):
    """Dev aid: outline the configured mat opening."""
    ow, oh = opening_size(opening)
    x0, y0 = round((PANEL_W - ow) / 2), round((PANEL_H - oh) / 2)
    ImageDraw.Draw(img).rectangle((x0, y0, PANEL_W - x0 - 1, PANEL_H - y0 - 1),
                                  outline=(170, 60, 56), width=2)


def _status_label(cfg):
    if _active_content_mode(cfg) == "paintings":
        return ""
    if cfg.get("species_source") == "birdweather":
        return ""
    mode = _normalize_window_mode(cfg.get("_window_mode", cfg.get("window_mode", "24h")))
    if mode == "today":
        return str(cfg.get("status_text_today", "TODAY") or "")
    return str(cfg.get("status_text_24h", "24H") or "")


MARGIN_KEYS = ("margin_left", "margin_top", "margin_right", "margin_bottom")
# A margin may take at most this share of its axis, so the safe area can never
# collapse: at worst half the panel is left in each direction.
MARGIN_MAX_FRACTION = 0.25


def panel_margins(cfg):
    """(left, top, right, bottom) in panel pixels, clamped to a sane range."""
    out = []
    for key, span in zip(MARGIN_KEYS, (PANEL_W, PANEL_H, PANEL_W, PANEL_H)):
        try:
            value = int(round(float(cfg.get(key) or 0)))
        except (TypeError, ValueError):
            value = 0
        out.append(max(0, min(int(span * MARGIN_MAX_FRACTION), value)))
    return tuple(out)


def fit_safe_area(img, margins):
    """Guarantee that no ink lies outside the margins.

    The renderer already lays the collage out inside the safe area; this is the
    backstop. If anything still pokes out (a wing tip, a shifted title), the
    whole picture is scaled down just enough and nudged back inside, so a bird
    can never end up behind the frame's inner edge."""
    left, top, right, bottom = margins
    if not any(margins):
        return img
    img = img.convert("RGB")
    paper = _paper(img)
    box = _region_bbox(img, paper, 0, img.height)
    if box is None:
        return img
    safe = (left, top, img.width - right, img.height - bottom)
    if box[0] >= safe[0] and box[1] >= safe[1] and box[2] <= safe[2] and box[3] <= safe[3]:
        return img
    content = img.crop(box)
    safe_w, safe_h = safe[2] - safe[0], safe[3] - safe[1]
    scale = min(1.0, safe_w / content.width, safe_h / content.height)
    if scale < 1.0:
        content = content.resize(
            (max(1, int(content.width * scale)), max(1, int(content.height * scale))), Image.LANCZOS)
    # Stay as close to the original placement as the safe area allows.
    centre_x = (box[0] + box[2]) / 2
    centre_y = (box[1] + box[3]) / 2
    x = round(centre_x - content.width / 2)
    y = round(centre_y - content.height / 2)
    x = max(safe[0], min(safe[2] - content.width, x))
    y = max(safe[1], min(safe[3] - content.height, y))
    canvas = Image.new("RGB", img.size, paper)
    canvas.paste(content, (x, y))
    return canvas


def fit_art_in_safe_area(img, margins, art_box, art_size=None):
    """Backstop for a captured collage: the margins bound the birds only.

    The renderer lays the birds out inside the margins and shrinks them if they
    would not fit, and it leaves the title where the title settings put it. So
    normally nothing happens here. Should the artwork still reach outside the
    safe area, only the artwork's part of the picture is scaled down and moved
    back inside; everything else, the title included, stays where it is.

    art_box is (left, top, right, bottom) in the pixels of the capture, whose
    size is art_size when it differs from the image given here."""
    left, top, right, bottom = margins
    if not any(margins):
        return img
    img = img.convert("RGB")
    sx = img.width / art_size[0] if art_size else 1.0
    sy = img.height / art_size[1] if art_size else 1.0
    box = (max(0, math.floor(art_box[0] * sx)), max(0, math.floor(art_box[1] * sy)),
           min(img.width, math.ceil(art_box[2] * sx)), min(img.height, math.ceil(art_box[3] * sy)))
    if box[2] <= box[0] or box[3] <= box[1]:
        return img
    safe = (left, top, img.width - right, img.height - bottom)
    slack = 2  # rounding between browser and panel pixels
    if (box[0] >= safe[0] - slack and box[1] >= safe[1] - slack
            and box[2] <= safe[2] + slack and box[3] <= safe[3] + slack):
        return img
    paper = _paper(img)
    art = img.crop(box)
    scale = min(1.0, (safe[2] - safe[0]) / art.width, (safe[3] - safe[1]) / art.height)
    if scale < 1.0:
        art = art.resize((max(1, int(art.width * scale)), max(1, int(art.height * scale))), Image.LANCZOS)
    x = round((box[0] + box[2]) / 2 - art.width / 2)
    y = round((box[1] + box[3]) / 2 - art.height / 2)
    x = max(safe[0], min(safe[2] - art.width, x))
    y = max(safe[1], min(safe[3] - art.height, y))
    out = img.copy()
    out.paste(paper, box)
    out.paste(art, (x, y))
    return out


def draw_margin_guides(img, margins):
    """Calibration picture for the settings page: red lines on the margins and
    a ruler from each edge, so the point where the physical inner frame cuts
    the ruler can be read off the panel and typed straight into the sliders."""
    img = img.convert("RGB")
    draw = ImageDraw.Draw(img)
    red, ink, paper = SPECTRA6[2], SPECTRA6[1], SPECTRA6[0]
    left, top, right, bottom = margins
    width, height = img.size
    try:
        font = ImageFont.load_default(size=26)
    except TypeError:  # Pillow < 10.1 has only the small bitmap font
        font = ImageFont.load_default()

    def label(xy, text, anchor_right=False, anchor_bottom=False):
        x0, y0, x1, y1 = draw.textbbox((0, 0), text, font=font)
        tw, th = x1 - x0, y1 - y0
        x = xy[0] - (tw if anchor_right else 0)
        y = xy[1] - (th if anchor_bottom else 0)
        draw.rectangle((x - 5, y - 5, x + tw + 5, y + th + 9), fill=paper)
        draw.text((x - x0, y - y0), text, font=font, fill=ink)

    reach = 300
    mid_x, mid_y = width // 2, height // 2
    # Paper strips behind the rulers keep the ticks readable over the artwork.
    for strip in ((0, mid_y - 54, reach + 12, mid_y + 100),
                  (width - reach - 13, mid_y - 54, width - 1, mid_y + 100),
                  (mid_x - 54, 0, mid_x + 130, reach + 12),
                  (mid_x - 54, height - reach - 13, mid_x + 130, height - 1)):
        draw.rectangle(strip, fill=paper)
    for distance in range(0, reach + 1, 10):
        major = distance % 50 == 0
        tick = 46 if major else 22
        weight = 4 if major else 2
        # left and right edges: horizontal rulers along the vertical middle
        draw.line((distance, mid_y - tick, distance, mid_y + tick), fill=ink, width=weight)
        draw.line((width - 1 - distance, mid_y - tick, width - 1 - distance, mid_y + tick), fill=ink, width=weight)
        # top and bottom edges: vertical rulers along the horizontal middle
        draw.line((mid_x - tick, distance, mid_x + tick, distance), fill=ink, width=weight)
        draw.line((mid_x - tick, height - 1 - distance, mid_x + tick, height - 1 - distance), fill=ink, width=weight)
        if major and distance:
            text = str(distance)
            label((distance - 14, mid_y + 58), text)
            label((width - 1 - distance + 14, mid_y + 58), text, anchor_right=True)
            label((mid_x + 60, distance - 14), text)
            label((mid_x + 60, height - 1 - distance + 14), text, anchor_bottom=True)

    # The margins themselves, in the panel's red ink.
    line = 6
    box = (left, top, width - 1 - right, height - 1 - bottom)
    for inset in range(line):
        draw.rectangle((box[0] + inset, box[1] + inset, box[2] - inset, box[3] - inset), outline=red)
    label((left + 24, top + 24), f"left {left}  top {top}  right {right}  bottom {bottom}")
    return img


def _preview_paths(cfg):
    cache = Path(os.path.expanduser(cfg.get("cache", "~/.birdframe")))
    return cache / "last_panel.png", cache / "last_panel_preview.jpg"


def _save_last_panel(cfg, img):
    """Keep what is on the panel, for the settings page's live preview."""
    try:
        full, small = _preview_paths(cfg)
        if not full.parent.is_dir():  # only ever write into an existing frame cache
            return
        for path, picture, kind, options in (
            (full, img, "PNG", {}),
            (small, img.resize((PANEL_W // 2, PANEL_H // 2), Image.LANCZOS), "JPEG", {"quality": 86}),
        ):
            pending = path.with_name(path.name + ".tmp")
            picture.save(pending, kind, **options)
            os.replace(pending, path)
    except Exception as error:  # noqa: BLE001 - a preview must never fail a refresh
        print(f"could not save the panel preview: {error}", file=sys.stderr)


# Boundary mode keeps the red box on the panel while the margins are being
# set. It ends with the next forced redraw, or by itself after this long so a
# forgotten browser tab cannot leave the frame showing rulers for good.
BOUNDARY_HOLD_SECONDS = 30 * 60


def boundary_mode_active(state, now=None):
    try:
        return float(state.get("boundary_until") or 0) > (time.time() if now is None else now)
    except (TypeError, ValueError):
        return False


def show_margin_guides(cfg, margins=None, hold=False):
    """Push the calibration picture (current image + red margin lines + rulers).

    With hold=True the frame enters boundary mode: scheduled refreshes leave
    the picture alone until a forced redraw or BOUNDARY_HOLD_SECONDS pass."""
    margins = panel_margins(cfg) if margins is None else margins
    full, _small = _preview_paths(cfg)
    try:
        base = fit_panel(Image.open(full).convert("RGB"))
    except Exception:  # noqa: BLE001 - no picture yet: calibrate on blank paper
        base = Image.new("RGB", (PANEL_W, PANEL_H), SPECTRA6[0])
    guides = draw_margin_guides(base, margins)
    try:
        push_panel(guides, cfg["rotate"], cfg["saturation"], cfg.get("panel", ""))
    except Exception as error:  # noqa: BLE001
        print(f"panel push failed: {error}", file=sys.stderr)
        return False
    # Forget the signature so the next scheduled run that is allowed to draw
    # puts the real picture back.
    state = load_state(cfg["state"])
    if hold:
        state["boundary_until"] = time.time() + BOUNDARY_HOLD_SECONDS
    else:
        state.pop("boundary_until", None)
    save_state(cfg["state"], None, state.get("last_refresh", 0), state)
    print("margin guides shown" + (" (boundary mode)" if hold else ""))
    return True


def activity_wanted(cfg):
    """The activity graph is for the bird collage in the full layout, fed by
    the station's own API."""
    return (bool(cfg.get("activity_graph"))
            and _active_content_mode(cfg) == "birds"
            and _active_layout_mode(cfg) == "full"
            and cfg.get("species_source") != "birdweather"
            and bool(cfg.get("base_url")))


def load_activity(cfg):
    """Detections per hour for the window the frame shows, or None when the
    graph is off or the station cannot say (it then simply is not drawn, and
    the birds keep the whole box)."""
    if not activity_wanted(cfg):
        return None
    try:
        import activity_graph
        return activity_graph.fetch(
            cfg["base_url"], cfg["hours"], min(30, cfg["timeout"]), _auth(cfg),
            window_mode=_normalize_window_mode(cfg.get("_window_mode", cfg.get("window_mode", "24h"))))
    except Exception as error:  # noqa: BLE001 - a missing graph must never cost the picture
        print(f"activity graph skipped: {error}", file=sys.stderr)
        return None


def _activity_signature(sig, activity):
    """Fold the graph into the change signature: the finished hours, by the
    same call-count brackets the birds use. The frame then redraws at most
    once an hour for the graph, and only after an hour that had birds."""
    if activity is None or sig is None:
        return sig
    import activity_graph
    hours = [[hour, _bucket(n)] for hour, n in activity_graph.finished_hours(activity)]
    return hashlib.sha256((sig + ":activity:" + json.dumps(hours)).encode()).hexdigest()[:16]


def bird_margins(cfg):
    """The margins the birds keep: the screen margins, with the bottom one
    raised above the activity graph while that is drawn."""
    margins = panel_margins(cfg)
    if cfg.get("_activity") is None:
        return margins
    import activity_graph
    left, top, right, bottom = activity_graph.bird_margins((PANEL_W, PANEL_H), margins)
    if not any(margins):
        # No margins: the collage sits centred on the panel, under a title
        # that overlays it. Keeping only the bottom free would slide it up
        # into the title, so keep as much free at the top and it stays put.
        top = bottom
    return left, top, right, bottom


def draw_activity(cfg, img):
    if cfg.get("_activity") is None or img.size != (PANEL_W, PANEL_H):
        return
    import activity_graph
    activity_graph.draw(img, cfg["_activity"], panel_margins(cfg))


def _layout_image(cfg, img, species, capture=None):
    if _active_content_mode(cfg) == "paintings":
        return img
    mode = _active_layout_mode(cfg)
    if mode == "full":
        art_box = (capture or {}).get("art_box")
        if art_box:
            # A collage this frame captured: the margins are for the birds, and
            # the capture says where they are. The title is left alone.
            return fit_art_in_safe_area(img, bird_margins(cfg), art_box, capture.get("art_size"))
        # A ready-made picture has no separate parts to tell apart.
        return fit_safe_area(img, bird_margins(cfg))
    return mat_and_center(img, cfg["mat"], cfg["opening"])


def _shoot_kwargs(cfg):
    look = {
        "headline_px": cfg["shoot_headline_px"],
        "eyebrow_px": cfg["shoot_eyebrow_px"],
        "mat": cfg["shoot_mat"],
        "collage_vh": cfg["shoot_collage_vh"],
        "title_gap_px": cfg["shoot_title_gap_px"],
        "group_y": cfg["shoot_group_y"],
        "collage_lock_center": cfg["shoot_collage_lock_center"],
        "title_detached": cfg["shoot_title_detached"],
        "title_offset_y_px": cfg["shoot_title_offset_y_px"],
        "pad_top_px": cfg["shoot_pad_top_px"],
        "pad_side_px": cfg["shoot_pad_side_px"],
        "pad_bottom_px": cfg["shoot_pad_bottom_px"],
    }
    if _active_layout_mode(cfg) == "full":
        # Temporary overlay test mode: keep the collage oversized and put the
        # title back above it, pinned near the top.
        look["headline_px"] = max(24, round(look["headline_px"] * 0.9))
        look["eyebrow_px"] = max(12, round(look["eyebrow_px"] * 0.9))
        look["full_collage_vh"] = cfg.get("shoot_full_collage_vh", 140)
        look["title_gap_px"] = 0
        look["mat"] = 0.0
        look["pad_top_px"] = 100
        look["pad_side_px"] = 0
        look["pad_bottom_px"] = 0
        look["full_y_shift_px"] = cfg.get("shoot_full_y_shift_px", 0)
        look["full_text_y_px"] = cfg.get("shoot_full_text_y_px", 0)
        left, top, right, bottom = bird_margins(cfg)
        css = 600 / PANEL_W  # the capture viewport is 600 CSS px wide
        # Round the bottom up: half a pixel short would let a bird touch the graph.
        look["safe_px"] = (round(top * css), round(right * css), math.ceil(bottom * css), round(left * css))
        # The birds grow to fill the box only when the user set margins; the
        # room kept for the activity graph alone does not ask for that.
        look["safe_fill"] = any(panel_margins(cfg))
    return look


def _draw_status_label(img, text):
    if not text:
        return
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()
    # Draw a tiny, quiet mode chip in the top-right so the user can confirm
    # today's calendar window vs rolling last-24h at a glance.
    x0, y0, x1, y1 = draw.textbbox((0, 0), text, font=font)
    tw, th = x1 - x0, y1 - y0
    pad = 4
    right, top = img.width - 12, 8
    box = (right - tw - 2 * pad, top, right, top + th + 2 * pad)
    draw.rectangle(box, fill=(236, 234, 223))
    draw.text((box[0] + pad, box[1] + pad), text, font=font, fill=(70, 70, 70))


# --- hardware ---------------------------------------------------------------
def push_panel(img, rotate, saturation, panel=""):
    """Rotate to the panel's landscape buffer and push. Lazy import so this
    module still loads on a machine without the Inky library."""
    if rotate not in (90, 270):
        print(f"rotate must be 90 or 270, not {rotate}; using 90", file=sys.stderr)
        rotate = 90
    if panel == "el133uf1":
        from inky.inky_el133uf1 import Inky
        dev = Inky(resolution=(1600, 1200))
    else:
        from inky.auto import auto
        dev = auto()
    buf = img.rotate(rotate, expand=True)
    if buf.size != (dev.width, dev.height):
        buf = buf.resize((dev.width, dev.height), Image.LANCZOS)
    kw = {"saturation": saturation} if "saturation" in inspect.signature(dev.set_image).parameters else {}
    dev.set_image(buf, **kw)
    dev.show()


# --- state ------------------------------------------------------------------
def load_state(path):
    try:
        with open(os.path.expanduser(path)) as f:
            return json.load(f)
    except Exception:
        return {
            "signature": None,
            "last_refresh": 0,
            "window_mode": None,
            "layout_mode": None,
            "content_mode": None,
            "vangogh_painting": None,
            "painting_cycle_index": 0,
            "painting_cycle_count": 0,
            "last_painting_cycle_at": 0,
            "last_toggle": 0,
            "last_layout_toggle": 0,
        }


def save_state(path, sig, when, state=None):
    state = state or {}
    path = os.path.expanduser(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    payload = {
        "signature": sig,
        "last_refresh": when,
        "window_mode": state.get("window_mode"),
        "layout_mode": state.get("layout_mode"),
        "content_mode": state.get("content_mode"),
        "vangogh_painting": state.get("vangogh_painting"),
        "painting_cycle_index": state.get("painting_cycle_index", 0),
        "painting_cycle_count": state.get("painting_cycle_count", 0),
        "last_painting_cycle_at": state.get("last_painting_cycle_at", 0),
    }
    if state.get("boundary_until"):
        payload["boundary_until"] = state["boundary_until"]
    with open(tmp, "w") as f:
        json.dump(payload, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)  # atomic: a power cut can't leave a half-written file


def in_quiet_hours(cfg, hour):
    s, e = cfg["quiet_start"], cfg["quiet_end"]
    if s == e:
        return False
    return s <= hour < e if s < e else hour >= s or hour < e


def _mode_subtitle(cfg):
    mode = _normalize_window_mode(cfg.get("_window_mode", cfg.get("window_mode", "24h")))
    if mode == "today":
        override = cfg.get("shoot_subtitle_today")
    else:
        override = cfg.get("shoot_subtitle_24h")
    return cfg.get("shoot_subtitle") if override is None else override


def frame_url(url, bird_names):
    """Set the frame's label preference without disturbing other URL state."""
    import urllib.parse
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if k != "labels"]
    query.append(("labels", "1" if bird_names else "0"))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


# --- run --------------------------------------------------------------------
def obtain_image(cfg, species=None, bundle=None, *, capture=None):
    if _active_content_mode(cfg) == "paintings":
        return _fetch_vangogh_image(cfg, cfg["timeout"])
    bundle_options = (
        {}
        if bundle is None
        else {
            "cutout_resolver": bundle.resolve,
            "dims_path": bundle.dims_path,
            "masks_path": bundle.masks_path,
            "bundle_assets": bundle.assets_response,
        }
    )
    if cfg.get("species_source") == "birdweather":
        from shoot import shoot_birdweather
        if species is None:  # gate skipped (--no-signature): fetch the list to render
            species = fetch_species(
                cfg,
                _auth(cfg),
                drawable=None if bundle is None else bundle.drawable_slugs,
            )
        out = os.path.join(os.path.expanduser(cfg["cache"]), "frame.png")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        look = _shoot_kwargs(cfg)
        shoot_birdweather(out, species, title=cfg["shoot_title"], subtitle=_mode_subtitle(cfg),
                          headline_px=look["headline_px"], eyebrow_px=look["eyebrow_px"],
                          mat=look["mat"], collage_vh=look["collage_vh"],
                          title_gap_px=look["title_gap_px"], group_y=look["group_y"],
                          collage_lock_center=look["collage_lock_center"],
                          title_detached=look["title_detached"],
                          title_offset_y_px=look["title_offset_y_px"],
                          full_y_shift_px=look.get("full_y_shift_px", 0),
                          full_collage_vh=look.get("full_collage_vh", 140),
                          full_text_y_px=look.get("full_text_y_px", 0),
                          pad_top_px=look["pad_top_px"], pad_side_px=look["pad_side_px"],
                          pad_bottom_px=look["pad_bottom_px"],
                          safe_px=look.get("safe_px"), safe_fill=look.get("safe_fill"),
                          timeout_ms=cfg["timeout"] * 1000, bird_names=cfg["bird_names"],
                          capture=capture, **bundle_options)
        return Image.open(out).convert("RGB")
    if cfg["shoot"]:
        from shoot import shoot
        out = os.path.join(os.path.expanduser(cfg["cache"]), "shot.png")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        mode = _normalize_window_mode(cfg.get("_window_mode", cfg.get("window_mode", "24h")))
        look = _shoot_kwargs(cfg)
        shoot(cfg["base_url"], out, title=cfg["shoot_title"], subtitle=_mode_subtitle(cfg),
              headline_px=look["headline_px"], eyebrow_px=look["eyebrow_px"],
              lowercase=cfg["shoot_lowercase"], mat=look["mat"], collage_vh=look["collage_vh"],
              title_gap_px=look["title_gap_px"], group_y=look["group_y"],
              collage_lock_center=look["collage_lock_center"],
              title_detached=look["title_detached"],
              title_offset_y_px=look["title_offset_y_px"],
              full_y_shift_px=look.get("full_y_shift_px", 0),
              full_collage_vh=look.get("full_collage_vh", 140),
              full_text_y_px=look.get("full_text_y_px", 0),
              pad_top_px=look["pad_top_px"], pad_side_px=look["pad_side_px"],
              pad_bottom_px=look["pad_bottom_px"],
              safe_px=look.get("safe_px"), safe_fill=look.get("safe_fill"),
              small_floor=cfg["shoot_small_floor"], count_exp=cfg["shoot_count_exp"], timeout_ms=cfg["timeout"] * 1000,
              window_hours=cfg["hours"] if mode == "24h" else None,
              window_today=(mode == "today"),
              user=cfg["basic_user"], password=cfg["basic_pass"],
              bird_names=cfg["bird_names"], capture=capture, **bundle_options)
        return Image.open(out).convert("RGB")
    if bundle is not None:
        raise ValueError(
            "an active illustration bundle requires local or BirdWeather render mode"
        )
    src = cfg["image_url"] or cfg["image"]
    if not src:
        raise ValueError("set image, image_url, or shoot in config")
    # A pre-rendered frame is still someone's render, so ask it for names the
    # same way this Pi asks its own browser. A source that does not know the
    # parameter ignores it and sends what it always sent, so this is safe
    # against anything. URLs only: a local file path has no query string.
    if cfg["image_url"]:
        src = frame_url(src, cfg["bird_names"])
    return get_image(src, cfg["timeout"], _auth(cfg))


def run(cfg, preview=None, force=False, use_signature=True, mat_box=False):
    now = time.time()
    state = load_state(cfg["state"])
    if boundary_mode_active(state, now) and not force and not preview:
        print("boundary mode; skip")
        return True
    if not preview:
        state.pop("boundary_until", None)  # forced, or the hold ran out
    prev_painting = state.get("vangogh_painting")
    if _active_content_mode(cfg) == "paintings":
        cfg["layout_mode"] = "full"
        cfg["_layout_mode"] = "full"
        cfg["_content_mode"] = "paintings"
        cfg["_active_painting_key"] = _select_active_painting_key(cfg, state, now)
    else:
        cfg["_active_painting_key"] = cfg.get("vangogh_painting")
    if not cfg.get("_layout_mode_from_config") and state.get("layout_mode"):
        cfg["_layout_mode"] = _normalize_layout_mode(state.get("layout_mode"))
    if not cfg.get("_content_mode_from_config") and state.get("content_mode"):
        cfg["_content_mode"] = _normalize_content_mode(state.get("content_mode"))
    state["layout_mode"] = _active_layout_mode(cfg)
    state["content_mode"] = _active_content_mode(cfg)
    state["vangogh_painting"] = cfg.get("_active_painting_key", cfg.get("vangogh_painting"))
    if cfg.get("_window_mode_from_config"):
        cfg["_window_mode"] = _normalize_window_mode(cfg.get("window_mode", "24h"))
    else:
        cfg["_window_mode"] = _normalize_window_mode(state.get("window_mode") or cfg.get("window_mode", "24h"))
    state["window_mode"] = cfg["_window_mode"]
    sig = None
    species = None
    cfg["_activity"] = None
    try:
        from bundle_runtime import active_bundle
        bundle = active_bundle(cfg.get("bundle_root"))
    except Exception as error:
        print(f"active bundle validation failed: {error}", file=sys.stderr)
        return False
    if use_signature:
        try:
            species = fetch_species(
                cfg,
                _auth(cfg),
                drawable=None if bundle is None else bundle.drawable_slugs,
            )
            scope = birdweather_signature_scope(cfg) if cfg.get("species_source") == "birdweather" else ""
            sig = signature(species, scope)
            if bundle is not None:
                sig = hashlib.sha256(
                    (sig + ":" + bundle.reference.get("selection_revision", bundle.reference["revision"])).encode()
                ).hexdigest()[:16]
        except Exception as e:
            print(f"signature fetch failed: {e}", file=sys.stderr)  # treat as no change
    cfg["_activity"] = load_activity(cfg)
    sig = _activity_signature(sig, cfg["_activity"])
    heal_due = now - state.get("last_refresh", 0) >= cfg["heal_hours"] * 3600
    changed_painting = _active_content_mode(cfg) == "paintings" and state.get("vangogh_painting") != prev_painting
    changed = changed_painting or (not use_signature) or (sig is not None and sig != state.get("signature"))
    if not force and not preview:
        if in_quiet_hours(cfg, datetime.now().hour):
            print("quiet hours; skip")
            return True
        if not changed and not heal_due:
            print("no change; skip")
            return True
        print("refresh:", "changed" if changed else "heal")

    try:
        capture = {}
        img = fit_panel(obtain_image(cfg, species, bundle, capture=capture))
        if "species" in capture:
            scope = birdweather_signature_scope(cfg) if cfg.get("species_source") == "birdweather" else ""
            sig = signature(capture["species"], scope)
            if bundle is not None:
                sig = hashlib.sha256(
                    (sig + ":" + bundle.reference.get("selection_revision", bundle.reference["revision"])).encode()
                ).hexdigest()[:16]
            sig = _activity_signature(sig, cfg["_activity"])
    except Exception as e:
        print(f"could not get image: {e}", file=sys.stderr)  # keep last panel image
        save_state(cfg["state"], state.get("signature"), state.get("last_refresh", 0), state)
        return False
    img = _layout_image(cfg, img, species, capture)
    draw_activity(cfg, img)
    _draw_status_label(img, _status_label(cfg))
    if preview:
        out = quantize_spectra6(img)
        if mat_box:
            _draw_mat_box(out, cfg["opening"])
        out.save(preview)
        print(f"wrote preview {preview}")
        save_state(cfg["state"], state.get("signature"), state.get("last_refresh", 0), state)
        return True
    try:
        push_panel(img, cfg["rotate"], cfg["saturation"], cfg.get("panel", ""))
    except Exception as e:
        print(f"panel push failed: {e}", file=sys.stderr)
        save_state(cfg["state"], state.get("signature"), state.get("last_refresh", 0), state)
        return False
    save_state(cfg["state"], sig if sig is not None else state.get("signature"), now, state)
    _save_last_panel(cfg, img)
    print("panel updated")
    return True


def load_config(path):
    cfg = dict(DEFAULTS)
    layout_mode_from_config = False
    content_mode_from_config = False
    window_mode_from_config = False
    if path:
        with open(os.path.expanduser(path), "rb") as f:
            data = tomllib.load(f)
        layout_mode_from_config = "layout_mode" in data
        content_mode_from_config = "content_mode" in data
        window_mode_from_config = "window_mode" in data
        cfg.update(data)
    cfg["window_mode"] = _normalize_window_mode(cfg.get("window_mode", "24h"))
    cfg["layout_mode"] = _normalize_layout_mode(cfg.get("layout_mode", "framed"))
    cfg["content_mode"] = _normalize_content_mode(cfg.get("content_mode", "birds"))
    cfg["painting_scale"] = _normalize_painting_scale(cfg.get("painting_scale", 1.0))
    cfg["painting_cycle"] = bool(cfg.get("painting_cycle", False))
    cfg["painting_cycle_seconds"] = _normalize_cycle_seconds(cfg.get("painting_cycle_seconds", 300))
    if cfg["content_mode"] == "paintings":
        cfg["layout_mode"] = "full"
    cfg["_layout_mode"] = cfg["layout_mode"]
    cfg["_layout_mode_from_config"] = layout_mode_from_config
    cfg["_content_mode"] = cfg["content_mode"]
    cfg["_content_mode_from_config"] = content_mode_from_config
    cfg["_window_mode_from_config"] = window_mode_from_config
    return cfg


def main():
    ap = argparse.ArgumentParser(description="Push the collage screenshot to the Inky panel.")
    ap.add_argument("--config")
    ap.add_argument("--base-url")
    ap.add_argument("--image")
    ap.add_argument("--image-url")
    ap.add_argument("--preview", help="write a 6-ink preview PNG instead of pushing")
    ap.add_argument("--rotate", type=int)
    ap.add_argument("--force", action="store_true", help="refresh even if unchanged")
    ap.add_argument("--no-signature", action="store_true", help="skip change detection")
    ap.add_argument("--mat-box", action="store_true", help="dev: outline the mat window on the preview")
    ap.add_argument("--wait-lock", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--hold-boundary", action="store_true",
                    help="with --show-margins: boundary mode, keep the red box on the panel "
                         "until a --force redraw (or 30 minutes)")
    ap.add_argument("--show-margins", nargs="?", const="", metavar="L,T,R,B",
                    help="push a calibration picture with red margin lines and rulers; "
                         "optional left,top,right,bottom in panel px overrides the saved margins")
    args = ap.parse_args()

    cfg = load_config(args.config)
    cfg["_config_path"] = args.config
    for key in ("base_url", "image", "image_url"):
        val = getattr(args, key)
        if val:
            cfg[key] = val
    if args.rotate is not None:
        cfg["rotate"] = args.rotate
    # One render at a time. A manual --force colliding with the timer's run
    # pushes two refreshes into the panel mid-cycle; on the 13.3" (two
    # half-panel controllers) that shows a split image and can wedge one
    # controller until a full power cycle. The lock lives in the cache dir
    # and is dropped automatically on exit.
    lock_path = os.path.join(os.path.expanduser(cfg["cache"]), ".render.lock")
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    lock = open(lock_path, "w")
    try:
        flags = fcntl.LOCK_EX if args.wait_lock else fcntl.LOCK_EX | fcntl.LOCK_NB
        fcntl.flock(lock, flags)
    except OSError:
        print("another render is in progress; skipping")
        return 0
    # The settings page reads this to show "redrawing"; the lock itself is not
    # probed from there, so a status check can never make a render skip.
    pid_path = os.path.join(os.path.dirname(lock_path), ".render.pid")
    try:
        with open(pid_path, "w") as marker:
            marker.write(str(os.getpid()))
        return _main_locked(args, cfg)
    finally:
        try:
            os.remove(pid_path)
        except OSError:
            pass


def _main_locked(args, cfg):
    if args.show_margins is not None:
        margins = None
        if args.show_margins:
            try:
                left, top, right, bottom = (int(part) for part in args.show_margins.split(","))
            except ValueError:
                print("--show-margins takes left,top,right,bottom in panel pixels", file=sys.stderr)
                return 2
            margins = panel_margins({"margin_left": left, "margin_top": top,
                                     "margin_right": right, "margin_bottom": bottom})
        return 0 if show_margin_guides(cfg, margins, hold=args.hold_boundary) else 1
    succeeded = run(
        cfg,
        preview=args.preview,
        force=args.force,
        use_signature=not args.no_signature,
        mat_box=args.mat_box,
    )
    return 0 if succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
