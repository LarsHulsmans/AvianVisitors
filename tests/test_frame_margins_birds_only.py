"""Screen margins bound the birds and their names. The title never moves."""
import importlib.util
import pathlib
import re
import sys

from PIL import Image, ImageDraw
import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]
PAPER, INK, BIRD = (250, 248, 242), (20, 20, 20), (60, 90, 140)


def load(name, path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "frame"))
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def display(monkeypatch):
    return load("margins_display", "frame/display.py", monkeypatch)


@pytest.fixture
def shoot(monkeypatch):
    pytest.importorskip("playwright.sync_api")
    return load("margins_shoot", "frame/shoot.py", monkeypatch)


def full_layout_css(shoot, safe_px):
    # The full layout: no side or bottom padding and a tall top band for the title.
    return shoot._frame_layout_css(42, 18, False, 120, 0, 0, 52, 14, "center", False, False, 0,
                                   full_y_shift_px=40, full_collage_vh=140, full_text_y_px=-60,
                                   safe_px=safe_px)


def title_rule(css):
    return re.search(r"\.static-head \{([^}]*)\}", css).group(1)


def test_margins_pad_the_collage_but_leave_the_title_rule_untouched(shoot):
    plain = full_layout_css(shoot, None)
    with_margins = full_layout_css(shoot, (146, 50, 15, 50))  # top, right, bottom, left in CSS px
    assert title_rule(with_margins) == title_rule(plain)
    assert "left: 0 !important; right: 0 !important;" in title_rule(plain)
    assert "top: 100px" in title_rule(plain)  # 120 + (-60) + 40, margins not added
    assert "padding: 146px 50px 15px 50px !important" in with_margins
    assert "padding: 0px 0px 0px 0px !important" in plain


def picture(display, bird_box):
    img = Image.new("RGB", (display.PANEL_W, display.PANEL_H), PAPER)
    draw = ImageDraw.Draw(img)
    draw.rectangle((300, 150, 900, 250), fill=INK)  # the title, up in the top margin
    draw.rectangle(bird_box, fill=BIRD)
    return img


def ink_box(img, colour):
    mask = Image.new("L", img.size, 0)
    mask.putdata([255 if pixel == colour else 0 for pixel in img.getdata()])
    return mask.getbbox()


def test_birds_inside_the_margins_change_nothing(display):
    margins = (100, 292, 100, 30)  # left, top, right, bottom in panel px
    img = picture(display, (200, 600, 1000, 1400))
    out = display.fit_art_in_safe_area(img, margins, (200, 600, 1001, 1401))
    assert out.tobytes() == img.tobytes(), "a title above the top margin is not a reason to touch anything"


def test_only_the_birds_move_when_they_reach_outside(display):
    margins = (100, 292, 100, 30)
    img = picture(display, (20, 500, 1180, 1590))  # wider and lower than the margins allow
    out = display.fit_art_in_safe_area(img, margins, (20, 500, 1181, 1591))
    assert ink_box(out, INK) == ink_box(img, INK) == (300, 150, 901, 251), "the title stays put"
    left, top, right, bottom = ink_box(out, BIRD)
    assert left >= 100 and top >= 292 and right <= display.PANEL_W - 100 and bottom <= display.PANEL_H - 30
    assert right - left > 900, "shrunk no more than needed"


def test_capture_measured_at_another_size_is_mapped_to_the_panel(display):
    margins = (100, 292, 100, 30)
    img = picture(display, (200, 600, 1000, 1400))
    half = (100, 300, 500.5, 700.5)  # the same birds, measured on a 600 x 800 capture
    out = display.fit_art_in_safe_area(img, margins, half, art_size=(600, 800))
    assert out.tobytes() == img.tobytes()


def test_layout_uses_the_capture_and_keeps_the_old_backstop_for_ready_made_pictures(display):
    cfg = dict(display.DEFAULTS, layout_mode="full", content_mode="birds",
               margin_left=100, margin_top=292, margin_right=100, margin_bottom=30)
    cfg["_layout_mode"], cfg["_content_mode"] = "full", "birds"
    img = picture(display, (200, 600, 1000, 1400))
    captured = display._layout_image(cfg, img, None, {"art_box": (200, 600, 1001, 1401),
                                                      "art_size": (display.PANEL_W, display.PANEL_H)})
    assert ink_box(captured, INK) == (300, 150, 901, 251)
    # A ready-made picture has no parts to tell apart, so everything is kept inside.
    whole = display._layout_image(cfg, img, None, None)
    assert ink_box(whole, INK)[1] >= 292
    cfg.update(margin_left=0, margin_top=0, margin_right=0, margin_bottom=0)
    assert display._layout_image(cfg, img, None, None).tobytes() == img.tobytes()


def test_margins_shape_the_collage_like_the_margin_box(shoot):
    plain = full_layout_css(shoot, None)
    with_margins = full_layout_css(shoot, (146, 50, 15, 50))
    rule = "width: calc((100vw - 100px) / 1.4) !important; height: calc((100vh - 161px) / 1.4) !important;"
    assert rule in with_margins
    assert "100vw" not in plain, "no margins: the collage keeps the page's own sizing"
    # The same holds for the title-less variant of the full layout.
    bare = shoot._frame_layout_css(42, 18, False, 0, 0, 0, 52, 14, "center", False, False, 0,
                                   safe_px=(146, 50, 15, 50))
    assert rule in bare


def test_fill_rewrites_the_page_script_the_frame_is_shipped_with(shoot):
    js = (ROOT / "avian/frontend/apt.js").read_text()
    grown = shoot._fill_collage(js)
    assert grown != js
    assert f"var vpArea = W * H * {shoot.FILL_AREA_BOOST};" in grown
    assert f"for (var iter = 0; iter < {shoot.FILL_PACK_PASSES}; iter++)" in grown
    assert "var vpArea = W * H;" not in grown
    assert ("if (window.__frameFillSize) window.__frameFillSize(items.length);"
            " var W = collage.clientWidth, H = collage.clientHeight;") in grown
    assert shoot.FILL_AREA_BOOST > 1 and shoot.FILL_PACK_PASSES > 10


def test_fill_changes_nothing_unless_every_line_is_found(shoot):
    # Larger birds without the extra repack passes, or without room for their
    # names, would leave birds unplaced, so an unfamiliar page script is left
    # exactly as it was.
    area = "var vpArea = W * H;"
    loop = "for (var iter = 0; iter < 10; iter++) {}"
    size = "var W = collage.clientWidth, H = collage.clientHeight;"
    assert shoot._fill_collage(size + area + loop) != size + area + loop
    for missing in (area, loop, size):
        partial = "".join(part for part in (size, area, loop) if part is not missing)
        assert shoot._fill_collage(partial) == partial
    assert shoot._fill_collage("") == ""


@pytest.mark.parametrize("birds, expected", [(1, 1.4), (23, 1.4), (40, 1.0815), (500, 0.6)])
def test_crowded_collage_is_enlarged_less_to_leave_room_for_names(shoot, birds, expected):
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 600, "height": 800})
            page.set_content('<body style="margin:0"><div id="collage" style="position:absolute"></div>')
            page.evaluate(shoot.FILL_SIZE_JS % "[135, 50, 10, 50]")  # a 500 x 655 box
            width, height, transform = page.evaluate("""n => { window.__frameFillSize(n);
              const c = document.getElementById('collage');
              return [c.clientWidth, c.clientHeight, c.style.transform]; }""", birds)
            assert abs(float(re.fullmatch(r"scale\(([\d.]+)\)", transform).group(1)) - expected) < 1e-4
            assert abs(width - 500 / expected) <= 1 and abs(height - 655 / expected) <= 1
        finally:
            browser.close()
