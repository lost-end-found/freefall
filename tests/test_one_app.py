"""One-app session (`freefall mcp --app`, `freefall app`): what it shows and what it refuses."""

import asyncio
import contextlib
from types import SimpleNamespace

import pytest
from brain_host import as_brain_host
from PIL import Image

from freefall import one_app
from freefall.act.events import OSEvent
from freefall.capture.backends import CaptureError
from freefall.capture.gate import encode_jpeg
from freefall.cli import main
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.one_app import (
    Moved,
    OneApp,
    OneAppExecutor,
    OneAppInput,
    OutsideApp,
    load_picture,
    save_picture,
    window_area,
)
from freefall.safety import KillSwitch
from freefall.types import DisplayGeometry, Frame

APP, OTHER = 10, 20
CMD = 0x100000  # kCGEventFlagMaskCommand
MAIN = DisplayGeometry(1, 0.0, 0.0, 1470.0, 956.0, 2.0)
SIDE = DisplayGeometry(2, 1470.0, 0.0, 1920.0, 1080.0, 1.0)


class Posted(list):
    def post(self, e):
        self.append(e.kind)


def guarded(monkeypatch, owner=APP, front=APP):
    monkeypatch.setattr(OneAppInput, "_leaving_flags", staticmethod(lambda: CMD))
    out = Posted()
    return OneAppInput(out, APP, lambda x, y: owner, lambda: front), out


@pytest.mark.parametrize("kind", ["mouse_down", "mouse_drag", "scroll"])
@pytest.mark.parametrize("owner", [OTHER, None])
def test_pointer_events_outside_the_app_are_refused(monkeypatch, kind, owner):
    guard, out = guarded(monkeypatch, owner=owner)
    with pytest.raises(OutsideApp):
        guard.post(OSEvent(kind, 5, 5))
    assert out == []


def test_the_marker_follows_a_drag_that_was_sent(monkeypatch):
    seen = []
    monkeypatch.setattr(one_app, "follow", lambda x, y: seen.append((x, y)))
    guard, _ = guarded(monkeypatch)
    for e in (OSEvent("mouse_down", 1, 1), OSEvent("mouse_drag", 2, 3), OSEvent("mouse_up", 2, 3)):
        guard.post(e)
    outside, _ = guarded(monkeypatch, owner=OTHER)
    with pytest.raises(OutsideApp):
        outside.post(OSEvent("mouse_drag", 4, 5))
    assert seen == [(2, 3)]


def test_a_drag_is_slow_enough_to_follow():
    clock, stop, sent = SessionClock(), KillSwitch(), []
    backend = SimpleNamespace(post=sent.append)
    drag = parse_line("drag 10 20 110 70", width=1470, height=956)
    frame = Frame(jpeg=b"", width=1470, height=956, t=0.0, display=MAIN)
    res = asyncio.run(OneAppExecutor(backend, clock, stop, live=True).execute(drag, frame))
    assert res.error is None
    assert [e.kind for e in sent] == ["mouse_move", "mouse_down"] + ["mouse_drag"] * one_app.DRAG_STEPS + ["mouse_up"]
    assert [(e.x, e.y) for e in (sent[1], sent[-2], sent[-1])] == [
        (10.5, 20.5),  # the middle of the pixel
        (110.5, 70.5),
        (110.5, 70.5),
    ]
    assert 300 <= sum(e.ms for e in res.events) <= 600


def test_keys_are_refused_when_another_app_is_in_front(monkeypatch):
    guard, out = guarded(monkeypatch, front=OTHER)
    for e in (OSEvent("key_down", key="a"), OSEvent("unicode", text="a")):
        with pytest.raises(OutsideApp):
            guard.post(e)
    assert out == []


@pytest.mark.parametrize("key", ["space", "tab"])
def test_shortcuts_that_leave_the_app_are_refused(monkeypatch, key):
    guard, out = guarded(monkeypatch)
    with pytest.raises(OutsideApp):
        guard.post(OSEvent("key_down", key=key, flags=CMD))
    guard.post(OSEvent("key_down", key=key))
    assert out == ["key_down"]


def test_letting_go_is_never_refused(monkeypatch):
    guard, out = guarded(monkeypatch, owner=OTHER, front=OTHER)
    guard.post(OSEvent("mouse_up", 5, 5))
    guard.post(OSEvent("key_up", key="shift"))
    assert out == ["mouse_up", "key_up"]


def test_area_covers_the_windows_on_the_display_of_the_largest():
    display, area = window_area([(285, 229, 900, 552), (1100, 700, 200, 150)], [MAIN, SIDE])
    assert display is MAIN
    assert (area.x, area.y, area.width_pt, area.height_pt) == (285, 229, 1015, 621)
    display, area = window_area([(1400, 100, 1000, 500)], [MAIN, SIDE])
    assert display is SIDE
    assert (area.x, area.width_pt) == (1470, 930)


@pytest.mark.parametrize("rects", [[], [(0, 0, 0, 0)], [(-500, -500, 100, 100)]])
def test_no_window_means_no_picture(rects):
    with pytest.raises(CaptureError):
        window_area(rects, [MAIN])


def test_app_that_is_not_running_never_becomes_the_whole_screen(monkeypatch):
    class Content:
        def applications(self):
            return []

    monkeypatch.setattr(one_app.SCKBackend, "__init__", lambda self: None)
    session = OneApp("com.example.gone", drive=True)
    monkeypatch.setattr(session.capture, "_content", lambda: Content())
    monkeypatch.setattr("freefall.capture.displays.list_displays", lambda: [MAIN])
    with pytest.raises(CaptureError, match="Nothing was captured"):
        asyncio.run(session.observe())


@pytest.fixture(autouse=True)
def no_marker(monkeypatch):
    monkeypatch.setattr(OneApp, "_mark", lambda *a: None)


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(one_app.SCKBackend, "__init__", lambda self: None)
    s = OneApp("com.example.app")
    s.frame = Frame(jpeg=b"", width=100, height=100, t=0.0, display=MAIN)
    return s


def test_without_drive_nothing_is_sent(session, monkeypatch):
    monkeypatch.setattr(session, "_run", lambda *a: pytest.fail("sent input"))
    assert asyncio.run(session.act(["click 5 5"])) == [
        "click 5 5 (not sent: start with --background or --drive to allow input)"
    ]


@pytest.mark.parametrize("lines", [[], ["click 5 5", "hello there"], ["click 5 5\nclick 6 6"]])
def test_a_bad_batch_runs_nothing(session, monkeypatch, lines):
    session.drive = True
    monkeypatch.setattr(session, "_run", lambda *a: pytest.fail("sent input"))
    with pytest.raises(ValueError):
        asyncio.run(session.act(lines))


@pytest.mark.parametrize("args", [["--drive"], ["--no-confirm"], ["--app", "com.example.app", "--http", "127.0.0.1:1"]])
def test_flags_that_do_not_go_together(args, capsys):
    assert main(["mcp", *args]) == 2


def test_mcp_offers_only_the_one_app_tools(session):
    from freefall.mcp import build_one_app

    names = {t.name for t in asyncio.run(build_one_app(session).list_tools())}
    assert names == {"freefall_observe", "freefall_act", "freefall_stop"}


class NoInput:
    async def execute(self, *a):
        pytest.fail("sent input")


@pytest.mark.parametrize("confirmations", [True, False])
def test_typing_a_password_is_refused(session, monkeypatch, confirmations):
    from freefall.safety import SafetyGate

    as_brain_host(monkeypatch, "macos")
    gate = SafetyGate(live=True, confirmations=confirmations)
    cmd = one_app.parse_line('type "hunter2"', width=100, height=100)
    field = {"role": "AXTextField", "subrole": "AXSecureTextField", "title": ""}
    monkeypatch.setattr(session, "_targets", lambda *a: [field])
    assert "refused" in asyncio.run(session._line(cmd, session.frame, gate, NoInput()))
    # The field cannot be read, but macOS protects the keyboard.
    monkeypatch.setattr(session, "_targets", lambda *a: [])
    monkeypatch.setattr(one_app, "secure_input", lambda: True)
    assert "refused" in asyncio.run(session._line(cmd, session.frame, gate, NoInput()))


def test_clicks_from_an_old_picture_are_refused_and_keys_are_not(session, monkeypatch):
    async def ran(commands, frame):
        return [c.raw for c in commands]

    session.drive = True
    monkeypatch.setattr(session, "_run", ran)
    monkeypatch.setattr("freefall.safety.acting.acting", contextlib.nullcontext)
    small, large = [10, 10, 20, 20], [0, 0, 100, 100]
    session.frame.meta["windows"] = [small, large]
    monkeypatch.setattr(session.capture, "windows", lambda: [small, large])
    assert asyncio.run(session.act(["click 5 5"])) == ["click 5 5"]
    # The small one moved in front of the large one: the area is the same.
    monkeypatch.setattr(session.capture, "windows", lambda: [[30, 10, 20, 20], large])
    with pytest.raises(Moved):
        asyncio.run(session.act(["press cmd+a", "click 5 5"]))
    assert asyncio.run(session.act(["press cmd+a"])) == ["press cmd+a"]


def test_a_saved_picture_remembers_its_area(tmp_path):
    image = Image.new("RGB", (64, 32))
    frame = Frame(encode_jpeg(image), 64, 32, 1.0, display=SIDE, meta={"windows": [[1.5, 2, 3, 4]]})
    save_picture(tmp_path / "a.jpg", frame)
    back = load_picture(tmp_path / "a.jpg")
    assert (back.width, back.height, back.display, back.meta) == (64, 32, SIDE, frame.meta)
    image.save(tmp_path / "other.jpg")
    assert load_picture(tmp_path / "other.jpg") is None
    assert load_picture(tmp_path / "none.jpg") is None
