"""Real Chromium regression for PNGs that stall after their first rows."""
import functools
import http.server
import importlib.util
import json
import os
import re
from pathlib import Path
import threading
import time
import urllib.parse

import pytest
from PIL import Image
from tests.png_fixtures import scanline_png

pw = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def shooter(monkeypatch):
    spec = importlib.util.spec_from_file_location("browser_shoot", ROOT / "frame/shoot.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    executable = os.environ.get("FRAME_TEST_CHROMIUM")
    if executable:
        launch = pw.BrowserType.launch
        monkeypatch.setattr(pw.BrowserType, "launch", lambda self, **kw:
                            launch(self, executable_path=executable, **kw))
    return module


@pytest.fixture
def station():
    release = threading.Event()
    started = threading.Event()
    state = {"release_after": None, "malformed": False, "many": False, "requests": [],
             "auth": False, "redirect": False, "once": False, "empty": False,
             "recent_requests": 0, "stats_delay": 0, "stats_finished": False}
    bird = ROOT / "avian/assets/illustrations/corvus-brachyrhynchos.png"

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send(self, data, kind):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            if state["auth"] and self.headers.get("Authorization") != "Basic dXNlcjpwYXNz":
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="capture fixture"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if url.path == "/":
                html = (ROOT / "avian/frontend/index.html").read_text()
                seed = "let seed=73;Math.random=()=>((seed=(seed*1664525+1013904223)>>>0)/4294967296);"
                html = html.replace("</head>", "<script>" + (seed if state["many"] else
                                    "Math.random=()=>0.9;") + "</script></head>")
                return self.send(html.encode(), "text/html")
            if url.path == "/avian/api/bundle-assets.php":
                # Included artwork uses the supported legacy table path.
                return self.send_error(404)
            if url.path == "/avian/api/birdnet-api.php":
                data = {}
                if urllib.parse.parse_qs(url.query).get("action") == ["stats"]:
                    time.sleep(state["stats_delay"])
                    state["stats_finished"] = True
                if urllib.parse.parse_qs(url.query).get("action") == ["recent"]:
                    state["recent_requests"] += 1
                    data = {"species": [{"sci": "Corvus brachyrhynchos",
                                         "com": "American Crow", "n": 20}], "hours": 24}
                    if state["many"]:
                        dims = json.loads((ROOT / "avian/frontend/dims.json").read_text())
                        names = [name for name in sorted(dims) if not name.endswith("-2")][:23]
                        data["species"] = [{"sci": name.replace("-", " ").capitalize(),
                                            "com": name.replace("-", " "), "n": 24 - i}
                                           for i, name in enumerate(names)]
                    if state["empty"]:
                        data["species"] = []
                return self.send(json.dumps(data).encode(), "application/json")
            if url.path == "/avian/api/cutout.php" and state["redirect"]:
                self.send_response(302)
                self.send_header("Location", "/redirect-bird.png?" + url.query)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if url.path in ("/avian/api/cutout.php", "/redirect-bird.png"):
                state["requests"].append(self.path)
                query = urllib.parse.parse_qs(url.query)
                name = re.sub("[^a-z0-9]+", "-", query["sci"][0].lower()).strip("-")
                if query.get("pose") == ["2"]:
                    name += "-2"
                data = (bird.parent / (name + ".png")).read_bytes()
                if state["malformed"] == "missing-rows":
                    return self.send(scanline_png(4, 4, 8, 6, bytes(17)), "image/png")
                if (state["malformed"] is True or state["malformed"] == "mixed" and name.removesuffix("-2") == "acanthis-flammea"
                        or state["once"] and state["requests"].count(self.path) > 1):
                    return self.send(data[:-12], "image/png")
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                split = len(data) // 12
                self.wfile.write(data[:split])
                self.wfile.flush()
                started.set()
                timer = None
                if state["release_after"] is not None:
                    timer = threading.Timer(state["release_after"], release.set)
                    timer.start()
                try:
                    if release.wait(15):
                        self.wfile.write(data[split:])
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    if timer:
                        timer.cancel()
                return
            if url.path.startswith("/fallback/"):
                state["requests"].append(self.path)
                return self.send((bird.parent / Path(url.path).name).read_bytes(), "image/png")
            if url.path.startswith("/avian/api/"):
                return self.send(b"{}", "application/json")
            self.path = self.path.removeprefix("/avian/frontend")
            return super().do_GET()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
        Handler, directory=str(ROOT / "avian/frontend")))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/", started, state, bird
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        worker.join()


def test_stalled_png_keeps_previous_capture(shooter, station, tmp_path, monkeypatch):
    url, started, _state, _bird = station
    output = tmp_path / "shot.png"
    previous = b"previous complete capture"
    output.write_bytes(previous)
    screenshots = []
    screenshot = pw.Page.screenshot

    def record(page, **kwargs):
        screenshots.append(True)
        return screenshot(page, **kwargs)

    monkeypatch.setattr(pw.Page, "screenshot", record)
    with pytest.raises(RuntimeError, match="collage not ready"):
        shooter.shoot(url, str(output), bird_names=True, timeout_ms=3000)
    assert started.is_set(), "the PNG must actually begin transferring"
    assert not screenshots
    assert output.read_bytes() == previous


def test_slow_png_captures_full_bird_after_transfer(shooter, station, tmp_path, monkeypatch):
    url, started, state, bird = station
    state["release_after"] = 0.75
    output = tmp_path / "shot.png"
    screenshot = pw.Page.screenshot
    captured = {}

    def record(page, **kwargs):
        captured.update(page.evaluate("""() => {
          const image = document.querySelector('#collage .gtile img');
          return {complete: image.complete, box: image.getBoundingClientRect().toJSON(),
            labels: document.querySelectorAll('#collage .gtile-label text').length};
        }"""))
        return screenshot(page, **kwargs)

    monkeypatch.setattr(pw.Page, "screenshot", record)
    shooter.shoot(url, str(output), bird_names=True, timeout_ms=10000, dsf=1)
    assert started.is_set()
    assert captured["complete"]
    assert captured["labels"] > 0
    box = captured["box"]
    with Image.open(output) as image, Image.open(bird) as source:
        assert image.size == (600, 800)
        # A partial PNG paints only its first rows. Check the lower half of the
        # actual bird, where neither that strip nor the name can satisfy this.
        width, height = round(box["width"]), round(box["height"])
        expected = source.convert("RGBA").resize((width, height))
        pixels = expected.load()
        expected_ink = sum(pixels[x, y][3] > 200 and max(pixels[x, y][:3]) < 170
                           for y in range(height // 2, height) for x in range(width))
        painted = image.convert("RGB").crop((round(box["x"]), round(box["y"]) + height // 2,
                                              round(box["x"]) + width, round(box["y"]) + height))
        pixels = painted.load()
        actual_ink = sum(max(pixels[x, y]) < 170
                         for y in range(painted.height) for x in range(painted.width))
        assert expected_ink > 100
        assert actual_ink >= expected_ink * 0.8


def test_complete_but_truncated_png_keeps_previous_capture(shooter, station, tmp_path):
    url, _started, state, _bird = station
    state["malformed"] = True
    output = tmp_path / "shot.png"
    output.write_bytes(b"last good frame")
    with pytest.raises(RuntimeError):
        shooter.shoot(url, str(output), bird_names=True, timeout_ms=3000)
    assert output.read_bytes() == b"last good frame"


def test_revised_snapshot_retries_without_publishing_the_raced_strip(
        shooter, station, tmp_path, monkeypatch):
    url, _started, state, _bird = station
    state["release_after"] = 0
    output = tmp_path / "shot.png"
    previous = b"previous complete capture"
    output.write_bytes(previous)
    capture = {}
    transitions = []
    screenshot = pw.Page.screenshot

    def rerender_during_capture(page, **kwargs):
        assert output.read_bytes() == previous
        png = screenshot(page, **kwargs)
        if not transitions:
            before = page.evaluate(shooter.FRAME_READY)
            page.evaluate("""() => {
              const c = document.getElementById('collage');
              c.dataset.frameRevision = String(Number(c.dataset.frameRevision) + 1);
            }""")
            transitions.append((before, page.evaluate(shooter.FRAME_READY)))
            return b"raced strip must not be published"
        return png

    monkeypatch.setattr(pw.Page, "screenshot", rerender_during_capture)
    shooter.shoot(url, str(output), bird_names=True, timeout_ms=10000, dsf=1,
                  capture=capture)
    assert transitions[0][0]["token"] == transitions[0][1]["token"]
    assert transitions[0][0]["revision"] != transitions[0][1]["revision"]
    assert capture["species"] == [
        {"sci": "Corvus brachyrhynchos", "com": "American Crow", "n": 20}]
    with Image.open(output) as image:
        assert image.size == (600, 800)


@pytest.mark.parametrize("graphics_mb", [None, 4])
def test_graphics_budget_keeps_all_source_art(shooter, station, tmp_path, monkeypatch, graphics_mb):
    url, _started, state, bird = station
    state.update(many=True, release_after=0)
    launch = pw.BrowserType.launch
    if graphics_mb:
        monkeypatch.setattr(pw.BrowserType, "launch", lambda self, **kw: launch(
            self, **{**kw, "args": kw.get("args", []) + [f"--force-gpu-mem-available-mb={graphics_mb}"]}))
    screenshot = pw.Page.screenshot
    layout = []

    def record(page, **kwargs):
        clip = kwargs["clip"]
        assert round(clip["width"] * 2) * round(clip["height"] * 2) <= 120000
        if not layout:
            layout.extend(page.evaluate("""() => [...document.querySelectorAll('#collage img')].map(i => ({
              src: i.currentSrc, box: i.getBoundingClientRect().toJSON()
            }))"""))
        return screenshot(page, **kwargs)

    monkeypatch.setattr(pw.Page, "screenshot", record)
    output = tmp_path / "shot.png"
    shooter.shoot(url, str(output), bird_names=True, timeout_ms=15000)
    assert len(layout) == 23
    assert any("pose=2" in item["src"] for item in layout)
    matches = {}
    with Image.open(output) as captured:
        assert captured.size == (1200, 1600)
        for item in layout:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(item["src"]).query)
            name = re.sub("[^a-z0-9]+", "-", query["sci"][0].lower()).strip("-")
            if query.get("pose") == ["2"]:
                name += "-2"
            box = item["box"]
            size = (round(box["width"] * 2), round(box["height"] * 2))
            with Image.open(bird.parent / (name + ".png")) as original:
                expected = original.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
            actual = captured.convert("RGB").crop((round(box["x"] * 2), round(box["y"] * 2),
                round(box["x"] * 2) + size[0], round(box["y"] * 2) + size[1]))
            ep, ap = expected.load(), actual.load()
            pairs = [(ep[x, y], ap[x, y]) for y in range(size[1]) for x in range(size[0])
                     if ep[x, y][3] > 240 and max(ep[x, y][:3]) < 180]
            assert len(pairs) > 100
            matched = sum(max(abs(a[c] - b[c]) for c in range(3)) < 45 for a, b in pairs)
            matches[name] = matched / len(pairs)
    assert min(matches.values()) > 0.75, matches


@pytest.mark.parametrize("redirect", [False, True])
def test_validates_exact_authenticated_response_without_refetch(shooter, station, tmp_path, redirect):
    url, _started, state, _bird = station
    state.update(auth=True, redirect=redirect, once=True, release_after=0)
    output = tmp_path / "shot.png"
    shooter.shoot(url, str(output), user="user", password="pass", timeout_ms=10000)
    assert len(state["requests"]) == 1
    with Image.open(output) as image:
        assert image.mode == "RGB" and image.size == (1200, 1600)


def test_wrong_auth_cannot_replace_previous_capture(shooter, station, tmp_path):
    url, _started, state, _bird = station
    state.update(auth=True, release_after=0)
    output = tmp_path / "shot.png"
    output.write_bytes(b"last good")
    with pytest.raises(Exception):
        shooter.shoot(url, str(output), user="user", password="wrong", timeout_ms=3000)
    assert not state["requests"]
    assert output.read_bytes() == b"last good"


def test_missing_png_rows_preserve_previous_capture(shooter, station, tmp_path):
    url, _started, state, _bird = station
    state.update(malformed="missing-rows", release_after=0)
    output = tmp_path / "shot.png"
    output.write_bytes(b"last good")
    output.chmod(0o664)
    previous = output.stat()
    with pytest.raises(Exception):
        shooter.shoot(url, str(output), timeout_ms=3000)
    assert output.read_bytes() == b"last good"
    assert output.stat().st_mode == previous.st_mode
    assert (output.stat().st_uid, output.stat().st_gid) == (previous.st_uid, previous.st_gid)


@pytest.mark.parametrize("dsf", [1, 1.25, 1.5, 2])
@pytest.mark.parametrize("empty", [False, True])
def test_labels_off_and_empty_nest_keep_dimensions(shooter, station, tmp_path, dsf, empty):
    url, _started, state, _bird = station
    state.update(empty=empty, release_after=0)
    output = tmp_path / "shot.png"
    shooter.shoot(url, str(output), bird_names=False, dsf=dsf, timeout_ms=10000)
    with Image.open(output) as image:
        assert image.size == (round(600 * dsf), round(800 * dsf))
        assert image.mode == "RGB"


@pytest.mark.parametrize("local", [False, True])
def test_birdweather_existing_cutout_routes_are_preserved(shooter, station, tmp_path, local):
    url, _started, state, bird = station
    output = tmp_path / "shot.png"
    shooter.shoot(url, str(output), bird_names=True, timeout_ms=10000,
                  species=[{"sci": "Corvus brachyrhynchos", "com": "Crow", "n": 4}],
                  cutout_base=url + "fallback/", cutout_local=str(bird.parent) if local else str(tmp_path))
    assert not state["requests"] if local else all(path == "/fallback/corvus-brachyrhynchos.png"
                                                   for path in state["requests"])
    if not local:
        assert state["requests"]
    with Image.open(output) as image:
        assert image.mode == "RGB" and image.size == (1200, 1600)


def test_mixed_invalid_birds_preserve_last_good_metadata(shooter, station, tmp_path):
    url, _started, state, _bird = station
    state.update(many=True, malformed="mixed", release_after=0)
    output = tmp_path / "shot.png"
    output.write_bytes(b"last good")
    output.chmod(0o640)
    before = output.stat()
    capture = {}
    with pytest.raises(RuntimeError):
        shooter.shoot(url, str(output), capture=capture, timeout_ms=15000)
    after = output.stat()
    assert output.read_bytes() == b"last good"
    assert (after.st_mode, after.st_uid, after.st_gid) == (before.st_mode, before.st_uid, before.st_gid)
    assert capture == {}


@pytest.mark.parametrize("mutation", ["source", "layout", "token", "label"])
def test_mid_strip_change_preserves_last_good_frame(shooter, station, tmp_path, monkeypatch, mutation):
    url, _started, state, _bird = station
    state.update(release_after=0)
    output = tmp_path / "shot.png"
    output.write_bytes(b"last good")
    output.chmod(0o640)
    before = output.stat()
    screenshot = pw.Page.screenshot
    changed = False

    def mutate(page, **kwargs):
        nonlocal changed
        result = screenshot(page, **kwargs)
        if not changed or mutation == "token":
            changed = True
            page.evaluate("""kind => {
              const image = document.querySelector('#collage img');
              if (kind === 'source') image.src += '&changed=1';
              if (kind === 'layout') image.style.transform = 'translateX(3px)';
              if (kind === 'token') {
                const c = document.getElementById('collage');
                c.dataset.frameRevision = String(Number(c.dataset.frameRevision) + 1);
              }
              if (kind === 'label') document.querySelector('.gtile-label textPath').textContent = 'Changed';
            }""", mutation)
        return result

    monkeypatch.setattr(pw.Page, "screenshot", mutate)
    with pytest.raises(RuntimeError, match="changed"):
        shooter.shoot(url, str(output), bird_names=True, timeout_ms=10000)
    after = output.stat()
    assert changed and output.read_bytes() == b"last good"
    assert (after.st_mode, after.st_uid, after.st_gid) == (before.st_mode, before.st_uid, before.st_gid)


def test_frame_waits_for_initial_metadata_before_capture(shooter, station, tmp_path, monkeypatch):
    url, _started, state, _bird = station
    state.update(release_after=0, stats_delay=3)
    screenshot = pw.Page.screenshot

    def settled(page, **kwargs):
        assert state["stats_finished"], "capture started before initial metadata settled"
        return screenshot(page, **kwargs)

    monkeypatch.setattr(pw.Page, "screenshot", settled)
    captured = {}
    shooter.shoot(url, str(tmp_path / "shot.png"), timeout_ms=10000, capture=captured)
    assert state["recent_requests"] == 1
    assert [item["sci"] for item in captured["species"]] == ["Corvus brachyrhynchos"]


@pytest.mark.parametrize("trigger", ["timer", "visibility"])
def test_frame_capture_keeps_snapshot_during_background_refresh(shooter, station, tmp_path, monkeypatch, trigger):
    url, _started, state, _bird = station
    state.update(release_after=0)
    output = tmp_path / "shot.png"
    screenshot = pw.Page.screenshot
    triggered = False

    def delayed(page, **kwargs):
        nonlocal triggered
        if not triggered:
            triggered = True
            state["empty"] = True
            if trigger == "timer":
                page.wait_for_timeout(31000)
            else:
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                page.wait_for_timeout(500)
        return screenshot(page, **kwargs)

    monkeypatch.setattr(pw.Page, "screenshot", delayed)
    captured = {}
    shooter.shoot(url, str(output), bird_names=True, timeout_ms=45000, capture=captured)
    assert triggered and state["recent_requests"] == 1
    assert [item["sci"] for item in captured["species"]] == ["Corvus brachyrhynchos"]
    with Image.open(output) as image:
        assert image.size == (1200, 1600)


def test_normal_page_still_polls_and_updates_collage(shooter, station):
    url, _started, state, _bird = station
    state.update(release_after=0)
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(url + "?labels=0")
            page.wait_for_function("() => document.querySelector('#collage .gtile img')?.naturalWidth > 0")
            state["empty"] = True
            page.wait_for_function("() => !!document.querySelector('#collage .nest-img')", timeout=40000)
            assert state["recent_requests"] >= 2
        finally:
            browser.close()


def test_four_mb_overlay_and_layout_match_healthy_capture(shooter, station, tmp_path, monkeypatch):
    url, _started, state, _bird = station
    state.update(many=True, release_after=0)
    capture_overlay = shooter.capture_text_overlay
    launch = pw.BrowserType.launch
    results = []

    def record(page, *args, **kwargs):
        layout = page.evaluate(shooter.CAPTURE_LAYOUT)
        overlay = capture_overlay(page, *args, **kwargs)
        saved = tmp_path / f"overlay-{len(results)}.png"
        overlay.save(saved)
        saved.with_suffix(".json").write_text(json.dumps(layout, indent=2))
        results.append((layout, saved))
        return overlay

    monkeypatch.setattr(shooter, "capture_text_overlay", record)
    for constrained in (False, True):
        if constrained:
            monkeypatch.setattr(pw.BrowserType, "launch", lambda self, **kw: launch(
                self, **{**kw, "args": kw.get("args", []) + ["--force-gpu-mem-available-mb=4"]}))
        shooter.shoot(url, str(tmp_path / f"{constrained}.png"), bird_names=True, timeout_ms=15000)
    def rendered_layout(layout):
        # Object identities and lpN IDs are local to one page/render. Compare
        # exact source, geometry, styles, paths and text across separate pages.
        ids = {}

        def path_id(match):
            key = match[2]
            if key not in ids:
                ids[key] = f"label-path-{len(ids)}"
            return match[1] + ids[key] + '"'

        return {
            "images": [{key: value for key, value in item.items() if key != "id"}
                       for item in layout["images"]],
            "labels": [{**item, "html": re.sub(r'\b(id="|href="#)(lp\d+)"', path_id, item["html"])}
                       for item in layout["labels"]],
        }

    assert rendered_layout(results[0][0]) == rendered_layout(results[1][0])
    with Image.open(results[0][1]) as healthy, Image.open(results[1][1]) as constrained:
        assert healthy.size == constrained.size
        assert healthy.tobytes() == constrained.tobytes()


def test_composition_releases_browser_and_driver_first(shooter, station, tmp_path, monkeypatch):
    url, _started, state, _bird = station
    state.update(release_after=0)
    compose = shooter.capture_art.compose_capture
    playwright = shooter.sync_playwright
    released = False
    composed = False

    class Lifecycle:
        def __enter__(self):
            self.context = playwright()
            return self.context.__enter__()

        def __exit__(self, *args):
            nonlocal released
            result = self.context.__exit__(*args)
            released = True
            return result

    def check(*args):
        nonlocal composed
        assert released, "full-frame composition must not overlap the browser/driver memory"
        composed = True
        return compose(*args)

    monkeypatch.setattr(shooter, "sync_playwright", Lifecycle)
    monkeypatch.setattr(shooter.capture_art, "compose_capture", check)
    shooter.shoot(url, str(tmp_path / "shot.png"), timeout_ms=10000)
    assert composed


def test_browser_does_not_paint_bitmap_art(shooter, station, tmp_path, monkeypatch):
    url, _started, state, _bird = station
    state.update(release_after=0)
    wait = pw.Page.wait_for_function
    checked = False

    def ready(page, expression, **kwargs):
        nonlocal checked
        result = wait(page, expression, **kwargs)
        if expression == shooter.FRAME_READY:
            checked = True
            images = page.evaluate("""() => [...document.querySelectorAll('#collage img')].map(i => ({
              visibility: getComputedStyle(i).visibility, width: i.naturalWidth
            }))""")
            assert images and all(i["visibility"] == "hidden" and i["width"] > 0 for i in images)
        return result

    monkeypatch.setattr(pw.Page, "wait_for_function", ready)
    output = tmp_path / "shot.png"
    shooter.shoot(url, str(output), timeout_ms=10000)
    assert checked and output.exists()


def test_repeated_four_mb_captures_keep_complete_identical_output(shooter, station, tmp_path, monkeypatch):
    url, _started, state, _bird = station
    state.update(many=True, release_after=0)
    launch = pw.BrowserType.launch
    monkeypatch.setattr(pw.BrowserType, "launch", lambda self, **kw: launch(
        self, **{**kw, "args": kw.get("args", []) + ["--force-gpu-mem-available-mb=4"]}))
    previous = None
    for attempt in range(4):
        output = tmp_path / f"shot-{attempt}.png"
        shooter.shoot(url, str(output), bird_names=True, timeout_ms=15000)
        current = output.read_bytes()
        if previous is not None:
            assert current == previous
        previous = current


def test_continually_changing_layout_obeys_capture_timeout(shooter, station, tmp_path, monkeypatch):
    url, _started, state, _bird = station
    state.update(release_after=0)
    output = tmp_path / "shot.png"
    output.write_bytes(b"last good")
    wait = pw.Page.wait_for_function
    entered = False

    def start_changing(page, expression, **kwargs):
        nonlocal entered
        if expression == shooter.FRAME_STABLE:
            entered = True
            page.evaluate("""() => {
              let x = 0;
              setInterval(() => document.querySelector('#collage img').style.transform =
                `translateX(${++x % 2}px)`, 16);
            }""")
        return wait(page, expression, **kwargs)

    monkeypatch.setattr(pw.Page, "wait_for_function", start_changing)
    started = time.monotonic()
    with pytest.raises(pw.TimeoutError):
        shooter.shoot(url, str(output), timeout_ms=1000)
    assert entered and time.monotonic() - started < 10
    assert output.read_bytes() == b"last good"


@pytest.mark.parametrize("failure", ["malformed", "source", "layout", "screenshot"])
def test_capture_failure_does_not_advance_real_display_state(shooter, station, tmp_path, monkeypatch, failure):
    import sys
    url, _started, state, _bird = station
    state.update(malformed=failure == "malformed", release_after=0)
    spec = importlib.util.spec_from_file_location("capture_display_browser", ROOT / "frame/display.py")
    display = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(display)
    monkeypatch.setitem(sys.modules, "shoot", shooter)
    output = tmp_path / "shot.png"
    output.write_bytes(b"last good")
    output.chmod(0o640)
    before = output.stat()
    state_file = tmp_path / "state.json"
    state_file.write_text('{"signature":"last-good","last_refresh":123}')
    original = state_file.read_bytes()
    screenshot = pw.Page.screenshot

    def interrupt(page, **kwargs):
        if failure == "screenshot":
            raise RuntimeError("injected browser screenshot failure")
        result = screenshot(page, **kwargs)
        if failure in ("source", "layout"):
            page.evaluate("""kind => {
              const image = document.querySelector('#collage img');
              if (kind === 'source') image.src += '&changed=1';
              else image.style.transform = 'translateX(3px)';
            }""", failure)
        return result

    monkeypatch.setattr(pw.Page, "screenshot", interrupt)
    cfg = dict(display.DEFAULTS, shoot=True, base_url=url, cache=str(tmp_path), state=str(state_file), timeout=3)
    display.run(cfg, force=True, use_signature=False)
    # This fork persists its mode state even when a capture fails, so the file
    # may be rewritten; what must not advance is the panel signature and time.
    saved = json.loads(state_file.read_bytes())
    assert (saved["signature"], saved["last_refresh"]) == ("last-good", 123), original
    assert output.read_bytes() == b"last good"
    after = output.stat()
    assert (after.st_mode, after.st_uid, after.st_gid) == (before.st_mode, before.st_uid, before.st_gid)


@pytest.mark.parametrize("safe", [(0, 0, 0, 0), (40, 30, 60, 50)])
def test_oversized_collage_is_shrunk_into_the_visible_box(shooter, safe):
    """A lone wide bird in the enlarged full layout must not leave the panel."""
    page_html = """<!doctype html><body style="margin:0">
      <div id="collage" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center">
        <div class="gcollage" style="position:relative;width:420px;height:300px;transform:scale(1.4);transform-origin:center center">
          <img style="position:absolute;left:-60px;top:40px;width:540px;height:220px"
               src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==">
        </div></div>"""
    measure = """() => { const r = document.querySelector('img').getBoundingClientRect();
                         return [r.left, r.top, r.right, r.bottom]; }"""
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 600, "height": 800})
            page.set_content(page_html)
            left, _top, right, _bottom = page.evaluate(measure)
            assert left < 0 and right > 600, "fixture must overflow before the fit"
            factor = page.evaluate(shooter.FIT_COLLAGE, [list(safe), False])
            assert 0.15 < factor < 1
            left, top, right, bottom = page.evaluate(measure)
            assert left >= safe[3] - 0.5 and right <= 600 - safe[1] + 0.5
            assert top >= safe[0] - 0.5 and bottom <= 800 - safe[2] + 0.5
            assert right - left > 0.9 * (600 - safe[1] - safe[3]), "no smaller than it has to be"
            assert page.evaluate(shooter.FIT_COLLAGE, [list(safe), False]) == 1, "already inside: left alone"
        finally:
            browser.close()


def test_collage_that_already_fits_is_untouched(shooter):
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 600, "height": 800})
            page.set_content("""<body style="margin:0"><div id="collage"><div class="gcollage"
              style="position:absolute;left:100px;top:100px;width:300px;height:300px;transform:scale(1.4)">
              <img style="width:200px;height:200px"
                   src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="></div></div>""")
            assert page.evaluate(shooter.FIT_COLLAGE, [[0, 0, 0, 0], False]) == 1
            assert "1.4" in page.evaluate("() => document.querySelector('.gcollage').style.transform")
            page.set_content("<body><div id='collage'></div>")
            assert page.evaluate(shooter.FIT_COLLAGE, [[0, 0, 0, 0], False]) is None
        finally:
            browser.close()


GIF = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="
ART_BOX = """() => { let l = 1e9, t = 1e9, r = -1e9, b = -1e9;
  for (const e of document.querySelectorAll('.gcollage img, .gtile-label text')) {
    const q = e.getBoundingClientRect();
    l = Math.min(l, q.left); t = Math.min(t, q.top); r = Math.max(r, q.right); b = Math.max(b, q.bottom); }
  return [l, t, r, b]; }"""


@pytest.mark.parametrize("birds", [
    # (left, top, width, height) of the two birds inside a 300 x 300 collage
    ((100, 120, 60, 40), (150, 170, 50, 30)),     # a small group, off centre: grows
    ((-200, 40, 700, 120), (20, 170, 50, 30)),    # far too wide: shrinks
    ((120, -300, 40, 900), (150, 170, 50, 30)),   # far too tall: shrinks
])
def test_margin_box_is_filled_by_the_birds(shooter, birds):
    """With margins set the group touches the box on its tighter axis, centred."""
    safe = (135, 50, 10, 50)  # top, right, bottom, left
    box = (50, 135, 550, 790)
    tiles = "".join(
        f'<button class="gtile" style="position:absolute;left:{x}px;top:{y}px;width:{w}px;height:{h}px;border:0;padding:0">'
        f'<img style="width:100%;height:100%" src="{GIF}"></button>' for x, y, w, h in birds)
    page_html = f"""<!doctype html><body style="margin:0"><div class="stage" style="position:absolute;inset:0">
      <div class="views" style="position:absolute;left:50px;top:175px;width:500px;height:655px;overflow:hidden">
        <div id="collage" class="gcollage" style="position:absolute;left:100px;top:150px;width:300px;height:300px;transform:scale(1.4);transform-origin:center center">{tiles}</div>
      </div></div>"""
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 600, "height": 800})
            page.set_content(page_html)
            before = page.evaluate(ART_BOX)
            factor = page.evaluate(shooter.FIT_COLLAGE, [list(safe), True])
            assert factor and factor != 1
            left, top, right, bottom = page.evaluate(ART_BOX)
            assert left >= box[0] - 0.01 and top >= box[1] - 0.01 and right <= box[2] + 0.01 and bottom <= box[3] + 0.01
            width_used, height_used = (right - left) / 500, (bottom - top) / 655
            assert max(width_used, height_used) > 0.99, "as large as the box allows"
            assert abs((left + right) / 2 - 300) < 0.6 and abs((top + bottom) / 2 - 462.5) < 0.6, "centred in the box"
            # The same proportions, only larger or smaller.
            assert abs((right - left) / (bottom - top) - (before[2] - before[0]) / (before[3] - before[1])) < 0.01
            # The collage's ancestors must not cut names that now sit outside them.
            assert page.evaluate("() => getComputedStyle(document.querySelector('.views')).overflow") == "visible"
            assert page.evaluate(shooter.FIT_COLLAGE, [list(safe), True]) == 1, "a second pass changes nothing"
            assert page.evaluate(ART_BOX) == [left, top, right, bottom]
        finally:
            browser.close()


def test_margin_box_fill_leaves_the_empty_nest_alone(shooter):
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 600, "height": 800})
            page.set_content(f"""<body style="margin:0"><div id="collage" class="gcollage"
              style="position:absolute;left:200px;top:300px;width:200px;height:200px">
              <div class="empty-nest"><img class="nest-img" style="width:120px;height:90px" src="{GIF}"></div></div>""")
            assert page.evaluate(shooter.FIT_COLLAGE, [[135, 50, 10, 50], True]) is None
            assert page.evaluate("() => document.querySelector('.gcollage').style.transform") == ""
        finally:
            browser.close()


FULL_LAYOUT = dict(pad_top_px=100, pad_side_px=0, pad_bottom_px=0, mat=0.0, title_gap_px=0,
                   full_y_shift_px=40, full_collage_vh=140, full_text_y_px=-60)


@pytest.mark.parametrize("many, safe", [
    (False, (135, 50, 10, 50)),    # one bird, the tall box of a 13.3-inch frame's mat
    (True, (135, 50, 10, 50)),     # a busy day in the same box
    (True, (200, 20, 300, 20)),    # a box wider than it is tall
])
def test_capture_draws_the_birds_as_large_as_the_margin_box_allows(shooter, station, tmp_path, many, safe):
    url, _started, state, _bird = station
    state.update(release_after=0, many=many)
    capture = {}
    shooter.shoot(url, str(tmp_path / "shot.png"), bird_names=True, timeout_ms=30000,
                  safe_px=safe, capture=capture, **FULL_LAYOUT)
    top, right, bottom, left = (2 * v for v in safe)  # the capture is at device scale 2
    box = (left, top, 1200 - right, 1600 - bottom)
    art = capture["art_box"]
    assert capture["art_size"] == (1200, 1600)
    assert art[0] >= box[0] - 1 and art[1] >= box[1] - 1 and art[2] <= box[2] + 1 and art[3] <= box[3] + 1
    used = ((art[2] - art[0]) / (box[2] - box[0]), (art[3] - art[1]) / (box[3] - box[1]))
    # Names count towards the fit but are not part of art_box, hence the slack.
    assert max(used) > 0.9, used
    if many:
        assert len(capture["species"]) == 23
        assert min(used) > 0.8, f"a flock fills the box both ways: {used}"


def test_capture_without_margins_keeps_the_collage_as_the_page_sized_it(shooter, station, tmp_path):
    url, _started, state, _bird = station
    state.update(release_after=0, many=True)
    plain, filled = {}, {}
    shooter.shoot(url, str(tmp_path / "plain.png"), timeout_ms=30000, capture=plain, **FULL_LAYOUT)
    shooter.shoot(url, str(tmp_path / "filled.png"), timeout_ms=30000, capture=filled,
                  safe_px=(135, 50, 10, 50), **FULL_LAYOUT)
    area = lambda b: (b[2] - b[0]) * (b[3] - b[1])
    assert area(plain["art_box"]) < 0.8 * 1200 * 1600, "no margins: the page's own airy sizing"
    box_area = (1200 - 200) * (1600 - 290)
    assert area(filled["art_box"]) > 0.8 * box_area


def test_room_kept_free_without_margins_bounds_the_birds_but_does_not_enlarge_them(shooter, station, tmp_path):
    """The activity graph on a frame without margins: its strip stays clear."""
    url, _started, state, _bird = station
    state.update(release_after=0, many=True)
    plain, kept = {}, {}
    shooter.shoot(url, str(tmp_path / "plain.png"), timeout_ms=30000, capture=plain, **FULL_LAYOUT)
    shooter.shoot(url, str(tmp_path / "kept.png"), timeout_ms=30000, capture=kept,
                  safe_px=(51, 0, 51, 0), safe_fill=False, **FULL_LAYOUT)
    art = kept["art_box"]
    assert art[1] >= 102 - 1 and art[3] <= 1600 - 102 + 1
    area = lambda b: (b[2] - b[0]) * (b[3] - b[1])
    assert area(art) <= area(plain["art_box"]) * 1.02, "kept clear, not blown up to fill the panel"


def test_empty_nest_is_still_captured_with_margins(shooter, station, tmp_path):
    url, _started, state, _bird = station
    state.update(release_after=0, empty=True)
    output = tmp_path / "shot.png"
    shooter.shoot(url, str(output), timeout_ms=30000, safe_px=(135, 50, 10, 50), **FULL_LAYOUT)
    with Image.open(output) as image:
        assert image.size == (1200, 1600)


@pytest.mark.parametrize("birds, expected", [(1, 1.4), (23, 1.4), (40, 1.0815), (500, 0.6)])
def test_crowded_collage_is_enlarged_less_to_leave_room_for_names(shooter, birds, expected):
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 600, "height": 800})
            page.set_content('<body style="margin:0"><div id="collage" style="position:absolute"></div>')
            page.evaluate(shooter.FILL_SIZE_JS % "[135, 50, 10, 50]")  # a 500 x 655 box
            width, height, transform = page.evaluate("""n => { window.__frameFillSize(n);
              const c = document.getElementById('collage');
              return [c.clientWidth, c.clientHeight, c.style.transform]; }""", birds)
            assert abs(float(re.fullmatch(r"scale\(([\d.]+)\)", transform).group(1)) - expected) < 1e-4
            assert abs(width - 500 / expected) <= 1 and abs(height - 655 / expected) <= 1
        finally:
            browser.close()
