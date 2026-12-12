"""Boundary mode: the frame holds the red margin box while the margins are set."""
import importlib.util
import json
import pathlib
import sys
import threading
import time
from unittest import mock

from PIL import Image
import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]


def load(name, path, monkeypatch):
    # display.py imports its siblings (bundle_runtime, shoot) while it runs, and
    # a dataclass needs its module registered, so keep both for the whole test.
    monkeypatch.syspath_prepend(str(ROOT / "frame"))
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def display(monkeypatch):
    return load("boundary_display", "frame/display.py", monkeypatch)


@pytest.fixture
def settings_web(monkeypatch):
    return load("boundary_settings_web", "frame/settings_web.py", monkeypatch)


def frame_config(display, tmp_path):
    return dict(
        display.DEFAULTS,
        state=str(tmp_path / "state.json"),
        cache=str(tmp_path),
        base_url="http://station.invalid",
        shoot=True,
        layout_mode="full",
    )


def stored(tmp_path):
    return json.loads((tmp_path / "state.json").read_text())


def test_boundary_picture_is_held_until_a_forced_redraw(display, tmp_path):
    cfg = frame_config(display, tmp_path)
    display.save_state(cfg["state"], "abc", 123.0, {"window_mode": "today"})
    pushed = []
    with mock.patch.object(display, "push_panel", side_effect=lambda image, *rest: pushed.append(image.size)):
        assert display.show_margin_guides(cfg, (40, 60, 80, 100), hold=True)
    assert pushed == [(display.PANEL_W, display.PANEL_H)]
    state = stored(tmp_path)
    assert state["signature"] is None, "the birds come back once the hold ends"
    assert state["window_mode"] == "today"
    assert time.time() + 60 < state["boundary_until"] <= time.time() + display.BOUNDARY_HOLD_SECONDS

    # A scheduled run leaves the red box alone and does not even ask the station.
    with mock.patch.object(display, "fetch_species", side_effect=AssertionError("fetched")), \
            mock.patch.object(display, "push_panel", side_effect=AssertionError("pushed")):
        assert display.run(dict(cfg)) is True
    assert stored(tmp_path)["boundary_until"] == state["boundary_until"]

    # A forced redraw puts the birds back and ends the mode.
    bird = Image.new("RGB", (display.PANEL_W, display.PANEL_H), "white")
    with mock.patch.object(display, "fetch_species", return_value=[{"sci": "Pica pica", "com": "Ekster", "n": 1}]), \
            mock.patch.object(display, "obtain_image", return_value=bird), \
            mock.patch.object(display, "push_panel") as push:
        assert display.run(dict(cfg), force=True) is True
    assert push.call_count == 1
    assert "boundary_until" not in stored(tmp_path)


def test_hold_runs_out_by_itself_and_a_one_off_picture_never_holds(display, tmp_path):
    cfg = frame_config(display, tmp_path)
    with mock.patch.object(display, "push_panel"):
        assert display.show_margin_guides(cfg, (0, 0, 0, 0), hold=True)
        assert display.boundary_mode_active(stored(tmp_path))
        assert display.show_margin_guides(cfg, (0, 0, 0, 0))
    assert "boundary_until" not in stored(tmp_path), "a one-off calibration picture ends the hold"

    display.save_state(cfg["state"], None, 0, {"boundary_until": time.time() - 1})
    assert not display.boundary_mode_active(stored(tmp_path))
    bird = Image.new("RGB", (display.PANEL_W, display.PANEL_H), "white")
    with mock.patch.object(display, "fetch_species", return_value=[{"sci": "Pica pica", "com": "Ekster", "n": 1}]), \
            mock.patch.object(display, "obtain_image", return_value=bird), \
            mock.patch.object(display, "in_quiet_hours", return_value=False), \
            mock.patch.object(display, "push_panel") as push:
        assert display.run(dict(cfg)) is True
    assert push.call_count == 1, "an expired hold lets the next scheduled run redraw the birds"
    assert "boundary_until" not in stored(tmp_path)
    assert not display.boundary_mode_active({"boundary_until": "soon"})


def test_failed_push_does_not_enter_boundary_mode(display, tmp_path):
    cfg = frame_config(display, tmp_path)
    with mock.patch.object(display, "push_panel", side_effect=RuntimeError("panel busy")):
        assert display.show_margin_guides(cfg, (0, 0, 0, 0), hold=True) is False
    assert not (tmp_path / "state.json").exists()


def test_panel_queue_draws_one_at_a_time_and_keeps_only_the_newest(settings_web):
    started, release, drawn = threading.Event(), threading.Event(), []

    def draw(extra):
        drawn.append(extra)
        started.set()
        assert release.wait(5)

    queue = settings_web.PanelQueue(pathlib.Path("config.toml"), run=draw)
    queue.submit(("--show-margins", "1,1,1,1", "--hold-boundary"))
    assert started.wait(5) and queue.busy
    # The sliders move on while the panel is still drawing the first picture.
    queue.submit(("--show-margins", "2,2,2,2", "--hold-boundary"))
    queue.submit(("--show-margins", "3,3,3,3", "--hold-boundary"))
    queue.submit(settings_web.PanelQueue.REDRAW)  # ...and then the mode is left
    release.set()
    deadline = time.time() + 5
    while queue.busy and time.time() < deadline:
        time.sleep(0.01)
    assert not queue.busy
    assert drawn == [("--show-margins", "1,1,1,1", "--hold-boundary"), ("--force",)]


def test_panel_queue_survives_a_failed_picture(settings_web):
    drawn = []

    def draw(extra):
        drawn.append(extra)
        if len(drawn) == 1:
            raise RuntimeError("display.py failed")

    queue = settings_web.PanelQueue(pathlib.Path("config.toml"), run=draw)
    for spec in ("1,1,1,1", "2,2,2,2"):
        queue.submit(("--show-margins", spec))
        deadline = time.time() + 5
        while queue.busy and time.time() < deadline:
            time.sleep(0.01)
    assert [extra[1] for extra in drawn] == ["1,1,1,1", "2,2,2,2"]


def test_settings_app_reports_and_drives_boundary_mode(settings_web, tmp_path):
    config = tmp_path / "config.toml"
    state = tmp_path / "state.json"
    config.write_text(f'state = "{state}"\ncache = "{tmp_path}"\nmargin_left = 10\n')
    submitted = []

    class Queue:
        busy = False

        def submit(self, extra):
            submitted.append(tuple(extra))

    app = settings_web.SettingsApp(config, panel_queue=Queue())
    assert app.status()["boundary"] is False

    margins = app.show_boundary({"margin_left": 44, "margin_top": "20", "right": 6})
    assert margins == {"margin_left": 44, "margin_top": 20, "margin_right": 6, "margin_bottom": 0}
    assert submitted == [("--show-margins", "44,20,6,0", "--hold-boundary")]
    assert 'margin_left = 10' in config.read_text(), "trying a margin on the frame does not save it"

    state.write_text(json.dumps({"last_refresh": 5, "boundary_until": time.time() + 600}))
    assert app.status()["boundary"] is True
    state.write_text(json.dumps({"last_refresh": 5, "boundary_until": time.time() - 1}))
    assert app.status()["boundary"] is False

    app.leave_boundary()
    assert submitted[-1] == ("--force",)

    # While a boundary picture is still being drawn, a normal redraw queues
    # behind it instead of racing it for the panel.
    Queue.busy = True
    with mock.patch.object(settings_web, "_refresh_now", side_effect=AssertionError("raced")):
        app.trigger_refresh()
    assert submitted[-1] == ("--force",) and len(submitted) == 3
    Queue.busy = False
    with mock.patch.object(settings_web, "_refresh_now") as direct:
        app.trigger_refresh()
    assert direct.call_count == 1


def test_margin_api_actions_map_to_boundary_mode(settings_web):
    source = (ROOT / "frame/settings_web.py").read_text()
    page = settings_web._render_margin_editor(dict(settings_web.load_config(pathlib.Path("/nonexistent.toml"))))
    for action in ("boundary_on", "boundary_off", "save_refresh", "save", "reset"):
        assert f'data-margin-action="{action}"' in page
    assert 'id="boundary-mode"' in page and 'id="boundary-off"' in page
    assert '"boundary_update"' in source
    script = (ROOT / "frame/webui/app.js").read_text()
    assert "action: 'boundary_update'" in script and "setBoundaryMode" in script
