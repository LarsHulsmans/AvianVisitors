"""The frame's activity graph: a thin line along the bottom, detections per hour of the day."""
from datetime import datetime
import importlib.util
import json
import pathlib
import sys
from unittest import mock

from PIL import Image
import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]
PAPER = (250, 248, 242)
MARGINS = (100, 270, 100, 20)  # left, top, right, bottom in panel px


def load(name, path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "frame"))
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def graph(monkeypatch):
    # display.py imports this module by name while it runs: same object.
    return load("activity_graph", "frame/activity_graph.py", monkeypatch)


@pytest.fixture
def display(monkeypatch, graph):
    return load("activity_display", "frame/display.py", monkeypatch)


@pytest.fixture
def settings_web(monkeypatch):
    return load("activity_settings_web", "frame/settings_web.py", monkeypatch)


def today_payload(**extra):
    return {"today": True, "anchor": "2026-12-13 15:30:00", "window_start": "2026-12-13 00:00:00",
            "midnight_clamped": True,
            "buckets": [{"hour": "2026-12-13 07", "n": 12, "species": 3},
                        {"hour": "2026-12-13 09", "n": 85, "species": 6},
                        {"hour": "2026-12-13 15", "n": 4, "species": 1}], **extra}


def rolling_payload(hours=24, **extra):
    return {"today": False, "anchor": "2026-12-13 15:30:00",
            "window_start": {24: "2026-12-12 15:30:00", 6: "2026-12-13 09:30:00",
                             168: "2026-12-06 15:30:00"}[hours],
            "midnight_clamped": False,
            "buckets": [{"hour": "2026-12-12 15", "n": 2, "species": 1},
                        {"hour": "2026-12-13 09", "n": 30, "species": 4},
                        {"hour": "2026-12-13 15", "n": 7, "species": 2}], **extra}


# --- one value per hour of the day, whatever the window -----------------------
def test_today_is_todays_hours_with_the_rest_of_the_day_still_empty(graph):
    activity = graph.build(today_payload(), want_today=True)
    assert activity["start"] == datetime(2026, 12, 13) and activity["end"] == datetime(2026, 12, 13, 16)
    assert len(activity["day"]) == 24
    assert {hour: n for hour, n in enumerate(activity["day"]) if n} == {7: 12, 9: 85, 15: 4}
    assert activity["day"][16:] == [0] * 8


def test_last_24_hours_are_folded_onto_the_clock(graph):
    activity = graph.build(rolling_payload())
    assert activity["start"] == datetime(2026, 12, 12, 15) and len(activity["counts"]) == 25
    # 15:00 is half yesterday's and half today's: together one hour of the day.
    assert {hour: n for hour, n in enumerate(activity["day"]) if n} == {9: 30, 15: 9}


def test_a_window_of_days_shows_the_average_day(graph):
    week = graph.build(rolling_payload(168))
    assert len(week["counts"]) == 169
    assert week["day"][9] == pytest.approx(30 / 7) and week["day"][15] == pytest.approx(9 / 7)
    assert graph.peak_label(30 / 7) == "4.3" and graph.peak_label(85) == "85" and graph.peak_label(12.4) == "12"
    # A window shorter than a day is not blown up to a full hour's worth.
    short = graph.build(rolling_payload(6))
    assert {hour: n for hour, n in enumerate(short["day"]) if n} == {9: 30, 15: 7}


def test_station_that_resets_at_midnight_is_drawn_as_today(graph):
    clamped = graph.build(rolling_payload(midnight_clamped=True, window_start="2026-12-13 00:00:00"))
    assert clamped["start"] == datetime(2026, 12, 13)
    assert clamped["day"][9] == 30 and sum(clamped["day"]) == 37, "yesterday's hour is outside the day"


@pytest.mark.parametrize("payload", [
    None, {}, {"buckets": []}, {"buckets": [], "anchor": "soon"},
    {"buckets": [], "anchor": "2026-12-13 15:30:00"},                          # rolling without a start
    {"buckets": [{"hour": "13:00", "n": 1}], "anchor": "2026-12-13 15:30:00", "today": True},
    {"buckets": [{"n": 1}], "anchor": "2026-12-13 15:30:00", "today": True},
    {"buckets": [], "anchor": "2026-12-13 15:30:00", "window_start": "2020-01-01 00:00:00"},  # too long
    {"buckets": [], "anchor": "2026-12-13 15:30:00", "window_start": "2026-12-14 00:00:00"},  # backwards
])
def test_answers_the_graph_cannot_use_are_refused(graph, payload):
    with pytest.raises(ValueError):
        graph.build(payload)


def test_today_is_refused_when_the_station_answered_for_another_window(graph):
    with pytest.raises(ValueError):
        graph.build(rolling_payload(), want_today=True)


def test_fetch_asks_for_the_frames_window(graph):
    asked = []

    class Reply:
        def __init__(self, body): self.body = body
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def read(self, _limit): return json.dumps(self.body).encode()

    def opener(request, timeout):
        asked.append((request.full_url, request.get_header("Authorization"), timeout))
        return Reply(today_payload() if "today=1" in request.full_url else rolling_payload())

    with mock.patch.object(graph.urllib.request, "urlopen", opener):
        assert len(graph.fetch("http://station.invalid/", 24, 9, "Basic abc", window_mode="today")["counts"]) == 16
        assert len(graph.fetch("http://station.invalid", 24, 9, window_mode="24h")["counts"]) == 25
    assert asked == [
        ("http://station.invalid/avian/api/birdnet-api.php?action=activity&today=1", "Basic abc", 9),
        ("http://station.invalid/avian/api/birdnet-api.php?action=activity&hours=24", None, 9),
    ]


def test_only_finished_hours_count_towards_a_redraw(graph):
    activity = graph.build(today_payload(), want_today=True)
    assert graph.finished_hours(activity) == [("2026-12-13 07", 12), ("2026-12-13 09", 85)]
    later = graph.build(today_payload(anchor="2026-12-13 16:00:01"), want_today=True)
    assert graph.finished_hours(later)[-1] == ("2026-12-13 15", 4)


# --- where it is drawn, and what the birds keep clear -------------------------
def test_strip_sits_on_the_bottom_margin_and_the_birds_end_above_it(graph):
    size = (1200, 1600)
    box = graph.strip_box(size, MARGINS)
    assert box == (100, 1580 - graph.STRIP_HEIGHT, 1100, 1580)
    assert graph.STRIP_HEIGHT < 80, "wide, not tall"
    left, top, right, bottom = graph.bird_margins(size, MARGINS)
    assert (left, top, right) == (100, 270, 100)
    assert 1600 - bottom == box[1] - graph.STRIP_GAP, "the birds' box ends a gap above the strip"
    # No margins: a little in from the panel's edge instead of on it.
    assert graph.strip_box(size, (0, 0, 0, 0)) == (graph.EDGE_INSET, 1600 - graph.EDGE_INSET - graph.STRIP_HEIGHT,
                                                   1200 - graph.EDGE_INSET, 1600 - graph.EDGE_INSET)


def changed_box(before, after):
    from PIL import ImageChops
    return ImageChops.difference(before, after).getbbox()


def line_rows(graph, img, box, x):
    """Strip-local rows the line inks at column x."""
    bottom = graph.PEAK_ROOM + graph.LINE_MAX + graph.LINE_WIDTH + graph.WOBBLE
    # From just above the line's reach: the peak's count is lettered higher up.
    return [y for y in range(graph.PEAK_ROOM - 3, bottom) if img.getpixel((x, box[1] + y)) == graph.INK]


@pytest.mark.parametrize("payload, want_today", [(today_payload(), True), (rolling_payload(), False),
                                                 (rolling_payload(168), False), (today_payload(buckets=[]), True)])
def test_line_spans_the_day_from_edge_to_edge_inside_the_strip(graph, payload, want_today):
    img = Image.new("RGB", (1200, 1600), PAPER)
    before = img.copy()
    box = graph.draw(img, graph.build(payload, want_today), MARGINS)
    assert box == graph.strip_box(img.size, MARGINS)
    left, top, right, bottom = changed_box(before, img)
    assert left >= box[0] and top >= box[1] and right <= box[2] and bottom <= box[3]
    assert (left, right) == (box[0], box[2]), "00:00 at the left edge, 24:00 at the right"
    reach = graph.PEAK_ROOM + graph.LINE_MAX + graph.LINE_WIDTH + graph.WOBBLE
    band = img.crop((box[0], box[1] + graph.PEAK_ROOM - 2, box[2], box[1] + reach))
    # Hard black on bare paper: no grey for the panel to turn into coloured specks.
    assert set(band.getdata()) == {graph.INK, PAPER}
    rows = [line_rows(graph, img, box, x) for x in range(box[0], box[2])]
    assert all(rows), "no gap anywhere along the day"
    assert all(1 <= len(r) <= 6 and r == list(range(r[0], r[-1] + 1)) for r in rows), "one thin stroke"


def test_line_rises_to_the_busiest_hour_which_carries_its_count(graph):
    img = Image.new("RGB", (1200, 1600), PAPER)
    box = graph.draw(img, graph.build(today_payload(), want_today=True), MARGINS)
    slot = (box[2] - box[0]) / 24
    level = graph.PEAK_ROOM + graph.LINE_MAX

    def rise(hour):
        rows = line_rows(graph, img, box, round(box[0] + (hour + 0.5) * slot))
        return level + graph.LINE_WIDTH / 2 - (rows[0] + rows[-1] + 1) / 2

    assert abs(rise(9) - graph.LINE_MAX) <= 3.5, "the corner at the peak is rounded off a little"
    assert abs(rise(7) - graph.LINE_MAX * 12 / 85) <= 2.5
    assert all(abs(rise(hour)) <= graph.WOBBLE for hour in (3, 4, 18, 20, 23)), \
        "silent hours, and the hours still to come, lie on the quiet level"
    # The count is lettered above the peak and nowhere else above the line's reach.
    above = img.crop((box[0], box[1], box[2], box[1] + graph.PEAK_ROOM - 3))
    inked = changed_box(Image.new("RGB", above.size, PAPER), above)
    assert inked is not None and abs((inked[0] + inked[2]) / 2 - (9 + 0.5) * slot) < 14


def test_a_silent_window_is_a_level_line_with_its_clock_times(graph):
    img = Image.new("RGB", (1200, 1600), PAPER)
    box = graph.draw(img, graph.build(today_payload(buckets=[]), want_today=True), MARGINS)
    level = graph.PEAK_ROOM + graph.LINE_MAX
    above = img.crop((box[0], box[1], box[2], box[1] + level - graph.WOBBLE))
    assert changed_box(Image.new("RGB", above.size, PAPER), above) is None
    below = img.crop((box[0], box[1] + level + graph.LINE_WIDTH + graph.WOBBLE, box[2], box[3]))
    assert changed_box(Image.new("RGB", below.size, PAPER), below) is not None, "00:00 to 24:00 are lettered"


def test_line_looks_drawn_by_hand_but_is_the_same_every_time(graph):
    def picture(payload):
        img = Image.new("RGB", (1200, 1600), PAPER)
        return img, graph.draw(img, graph.build(payload, want_today=True), MARGINS)

    silent, box = picture(today_payload(buckets=[]))
    tops = {line_rows(graph, silent, box, x)[0] for x in range(box[0], box[2])}
    assert len(tops) >= 3, "even a level stretch wavers a little, as a ruled-by-hand line does"
    assert max(tops) - min(tops) <= 2 * graph.WOBBLE
    thick = {len(line_rows(graph, silent, box, x)) for x in range(box[0], box[2])}
    assert len(thick) >= 2, "the pen does not press evenly"
    again, _box = picture(today_payload(buckets=[]))
    assert again.tobytes() == silent.tobytes(), "the same data gives the same stroke: no flicker between redraws"
    stroke = graph.hand_stroke([0.0] * 24, 1000)
    assert stroke[0][0] == 0 and stroke[-1][0] == 999 and len(stroke) == 1999
    assert all(abs(rise) < graph.WOBBLE and 1 <= width <= 3 for _x, rise, width in stroke)


# --- the frame: on or off, room for the birds, when to redraw -----------------
def frame_config(display, **extra):
    cfg = dict(display.DEFAULTS, base_url="http://station.invalid", shoot=True, layout_mode="full",
               content_mode="birds", window_mode="today", activity_graph=True,
               margin_left=100, margin_top=270, margin_right=100, margin_bottom=20)
    cfg.update(extra)
    cfg["_layout_mode"], cfg["_content_mode"], cfg["_window_mode"] = "full", "birds", "today"
    return cfg


def test_graph_is_off_by_default_and_only_for_the_stations_own_collage(display):
    assert display.DEFAULTS["activity_graph"] is False
    cfg = frame_config(display)
    assert display.activity_wanted(cfg)
    assert not display.activity_wanted(dict(cfg, activity_graph=False))
    assert not display.activity_wanted(dict(cfg, species_source="birdweather"))
    assert not display.activity_wanted(dict(cfg, _content_mode="paintings"))
    assert not display.activity_wanted(dict(cfg, _layout_mode="framed"))


def test_off_or_unavailable_gives_the_birds_the_whole_box_back(display, graph):
    cfg = frame_config(display, activity_graph=False)
    with mock.patch.object(graph, "fetch", side_effect=AssertionError("not asked when off")):
        cfg["_activity"] = display.load_activity(cfg)
    assert cfg["_activity"] is None
    assert display.bird_margins(cfg) == (100, 270, 100, 20)
    assert display._shoot_kwargs(cfg)["safe_px"] == (135, 50, 10, 50)

    cfg = frame_config(display)
    with mock.patch.object(graph, "fetch", side_effect=OSError("HTTP Error 404: unknown action")):
        cfg["_activity"] = display.load_activity(cfg)  # an older station
    assert cfg["_activity"] is None
    assert display._shoot_kwargs(cfg)["safe_px"] == (135, 50, 10, 50)
    img = Image.new("RGB", (display.PANEL_W, display.PANEL_H), PAPER)
    display.draw_activity(cfg, img)
    assert changed_box(Image.new("RGB", img.size, PAPER), img) is None


def test_on_keeps_the_birds_above_the_graph(display, graph):
    cfg = frame_config(display)
    seen = []

    def fetch(base, hours, timeout, auth=None, window_mode="24h"):
        seen.append((base, hours, window_mode))
        return graph.build(today_payload(), want_today=True)

    with mock.patch.object(graph, "fetch", fetch):
        cfg["_activity"] = display.load_activity(cfg)
    assert seen == [("http://station.invalid", 24, "today")]
    strip = graph.strip_box((display.PANEL_W, display.PANEL_H), MARGINS)
    assert display.bird_margins(cfg) == (100, 270, 100, display.PANEL_H - strip[1] + graph.STRIP_GAP)
    top, right, bottom, left = display._shoot_kwargs(cfg)["safe_px"]  # CSS px, half the panel's
    assert (top, right, left) == (135, 50, 50)
    assert 2 * bottom >= display.PANEL_H - strip[1] + graph.STRIP_GAP, "never rounded into the strip"
    assert display._shoot_kwargs(cfg)["safe_fill"] is True

    # A captured collage that reaches into the strip is moved out of it; the graph is then drawn.
    img = Image.new("RGB", (display.PANEL_W, display.PANEL_H), PAPER)
    from PIL import ImageDraw
    ImageDraw.Draw(img).rectangle((200, 600, 1000, 1570), fill=(60, 90, 140))
    out = display._layout_image(cfg, img, None, {"art_box": (200, 600, 1001, 1571),
                                                 "art_size": (display.PANEL_W, display.PANEL_H)})
    blue = Image.new("L", out.size, 0)
    blue.putdata([255 if pixel == (60, 90, 140) else 0 for pixel in out.getdata()])
    assert blue.getbbox()[3] <= strip[1] - graph.STRIP_GAP + 1
    before = out.copy()
    display.draw_activity(cfg, out)
    drawn = changed_box(before, out)
    assert drawn is not None and drawn[1] >= strip[1] and drawn[3] <= strip[3]


def test_graph_without_margins_does_not_make_the_birds_fill_the_panel(display, graph):
    cfg = frame_config(display, margin_left=0, margin_top=0, margin_right=0, margin_bottom=0)
    cfg["_activity"] = graph.build(today_payload(), want_today=True)
    look = display._shoot_kwargs(cfg)
    top, right, bottom, left = look["safe_px"]
    assert right == left == 0 and bottom > 0
    assert abs(top - bottom) <= 1, "as much kept free above, so the collage does not slide up into the title"
    assert look["safe_fill"] is False


def test_redraw_follows_finished_hours_not_every_call(display, graph):
    base = "abcdef0123456789"
    assert display._activity_signature(base, None) == base
    assert display._activity_signature(None, graph.build(today_payload(), want_today=True)) is None
    now = display._activity_signature(base, graph.build(today_payload(), want_today=True))
    assert now != base and len(now) == 16, "turning the graph on is itself a change"
    busier = today_payload()
    busier["buckets"][2]["n"] = 60  # the hour in progress got busier
    assert display._activity_signature(base, graph.build(busier, want_today=True)) == now
    next_hour = display._activity_signature(base, graph.build(today_payload(anchor="2026-12-13 16:02:00"), want_today=True))
    assert next_hour != now, "the hour that just ended had birds"
    quiet = today_payload(anchor="2026-12-13 17:02:00")
    assert display._activity_signature(base, graph.build(quiet, want_today=True)) == next_hour, "a silent hour changes nothing"


def test_run_draws_the_graph_onto_what_is_pushed(display, graph, tmp_path):
    cfg = frame_config(display, state=str(tmp_path / "state.json"), cache=str(tmp_path))
    pushed = []
    picture = Image.new("RGB", (display.PANEL_W, display.PANEL_H), PAPER)
    with mock.patch.object(display, "fetch_species", return_value=[{"sci": "Pica pica", "n": 3}]), \
            mock.patch.object(graph, "fetch", return_value=graph.build(today_payload(), want_today=True)), \
            mock.patch.object(display, "obtain_image", return_value=picture.copy()), \
            mock.patch.object(display, "push_panel", side_effect=lambda image, *rest: pushed.append(image.copy())):
        assert display.run(cfg, force=True)
        first = json.loads((tmp_path / "state.json").read_text())["signature"]
        assert display.run(cfg) is True and len(pushed) == 1, "nothing changed: no second redraw"
    strip = graph.strip_box(picture.size, MARGINS)
    drawn = pushed[0].crop(strip)
    assert changed_box(Image.new("RGB", drawn.size, PAPER), drawn) is not None
    with mock.patch.object(display, "fetch_species", return_value=[{"sci": "Pica pica", "n": 3}]):
        plain = display.signature([{"sci": "Pica pica", "n": 3}])
    assert first != plain


# --- the settings page --------------------------------------------------------
def test_settings_page_has_the_switch_and_saves_it(settings_web):
    assert "activity_graph" in settings_web.FIELD_DEFS
    assert settings_web.FIELD_DEFS["activity_graph"]["kind"] == "checkbox"
    off = settings_web._parse_basic_form({"window_mode": ["today"]}, {})
    on = settings_web._parse_basic_form({"window_mode": ["today"], "activity_graph": ["1"]}, {})
    assert off["activity_graph"] is False and on["activity_graph"] is True
    page_off = settings_web.render_basic_page({"content_mode": "birds", "window_mode": "today"}, [])
    page_on = settings_web.render_basic_page({"content_mode": "birds", "window_mode": "today", "activity_graph": True}, [])
    assert 'name="activity_graph" value="1">' in page_off
    assert 'name="activity_graph" value="1" checked>' in page_on
    text = settings_web.render_config_text("", {"activity_graph": True})
    assert "activity_graph = true" in text
