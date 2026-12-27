"""`freefall app --background`: what a line does through Accessibility, and what it refuses."""

import pytest

from freefall import marker, one_app
from freefall.background import Background, Refused
from freefall.cli import main
from freefall.commands import parse_line


class El(dict):
    """An element: its attributes, `actions` it has and `settable` ones."""

    def __init__(self, role, actions=(), settable=(), **attrs):
        super().__init__(AXRole=role, **attrs)
        self.actions, self.settable, self.done = list(actions), set(settable), []

    __hash__ = object.__hash__

    def __eq__(self, other):
        return self is other


class FakeAX:
    def __init__(self, *chain, focused=None):
        self.app = El("AXApplication")
        self.at = list(chain)
        self.focus = focused

    def get(self, e, name):
        return e.get(name)

    def set(self, e, name, value):
        if name == "AXSelectedText" and not e.get("ignores"):
            e["AXValue"] = e.get("AXValue", "") + value
        elif name == "AXSelectedRows" and e.get("single"):
            value = value[-1:]
        e[name] = value
        return True

    def settable(self, e, name):
        return name in e.settable

    def actions(self, e):
        return e.actions

    def perform(self, e, action):
        e.done.append(action)
        return True

    def focused(self):
        return self.focus

    def chain(self, x, y):
        return self.at

    def rows(self, table, first, count):
        return table["AXRows"][first : first + count]

    def row_count(self, table):
        return len(table["AXRows"])

    def size(self, e):
        return e.get("size")

    def position(self, e):
        return e.get("position")


def background(ax):
    sent = []
    b = Background(ax, lambda cmd, held: sent.append((cmd.raw, list(held))), sleep=lambda s: None)
    return b, sent


def run(b, *lines):
    for line in lines:
        b.run(parse_line(line, width=100, height=100), (5.0, 5.0))


def table(n=6, **attrs):
    t = El("AXTable", ["AXShowMenu"], ["AXSelectedRows"], AXSelectedRows=[], **attrs)
    t["AXRows"] = [El("AXRow", AXParent=t, AXIndex=i, position=(0, 20 * i), size=(100, 20)) for i in range(n)]
    return t


def on(ax, t, i):
    row = t["AXRows"][i]
    ax.at = [El("AXStaticText"), El("AXCell"), row, t]


def picked(t):
    return [r["AXIndex"] for r in t["AXSelectedRows"]]


def test_a_button_is_pressed_and_a_disabled_one_is_not():
    button = El("AXButton", ["AXPress"])
    b, sent = background(FakeAX(El("AXStaticText"), button))
    run(b, "click 5 5")
    assert button.done == ["AXPress"] and sent == []
    button["AXEnabled"] = False
    with pytest.raises(Refused):
        run(b, "click 5 5")


def test_rows_are_selected_like_with_the_mouse():
    t, ax = table(), FakeAX()
    b, _ = background(ax)
    on(ax, t, 1)
    run(b, "click 5 5")
    assert picked(t) == [1]
    on(ax, t, 3)
    run(b, "hold shift", "click 5 5", "release shift")
    assert picked(t) == [1, 2, 3]
    on(ax, t, 5)
    run(b, "hold cmd", "click 5 5")
    assert picked(t) == [1, 2, 3, 5]
    on(ax, t, 2)
    run(b, "click 5 5", "release all")
    assert picked(t) == [1, 3, 5]
    run(b, "click 5 5")
    assert picked(t) == [2]


def test_a_list_that_does_not_take_the_selection_is_not_ok():
    t, ax = table(single=True), FakeAX()
    b, _ = background(ax)
    on(ax, t, 1)
    run(b, "click 5 5")
    on(ax, t, 3)
    with pytest.raises(Refused):
        run(b, "hold cmd", "click 5 5")


def test_a_menu_keeps_the_selection_it_is_opened_on():
    t, ax = table(), FakeAX()
    b, _ = background(ax)
    t["AXSelectedRows"] = t["AXRows"][1:3]
    on(ax, t, 2)
    run(b, "click 5 5 right")
    assert picked(t) == [1, 2] and t.done == ["AXShowMenu"]
    on(ax, t, 4)
    run(b, "click 5 5 right")
    assert picked(t) == [4]


def test_a_row_never_opens_the_menu_of_what_its_list_is_in():
    t, ax = table(), FakeAX()
    t.actions = []
    outer = El("AXGroup", ["AXShowMenu"])
    b, _ = background(ax)
    on(ax, t, 0)
    ax.at += [El("AXScrollArea"), outer]
    with pytest.raises(Refused):
        run(b, "click 5 5 right")
    assert outer.done == []


@pytest.mark.parametrize("line", ["double 5 5", "drag 5 5 9 9", "move 5 5", "hold mouse", "hold option", "click 5 5"])
def test_what_has_no_way_is_refused(line):
    b, sent = background(FakeAX(El("AXGroup")))
    with pytest.raises(Refused, match="--drive"):
        run(b, line)
    assert sent == []


def test_text_goes_into_the_field_once():
    field = El("AXTextField", settable=["AXSelectedText"], AXValue="")
    b, sent = background(FakeAX(field, focused=field))
    run(b, "click 5 5", 'type "Maria"')
    assert field["AXValue"] == "Maria" and field["AXFocused"] is True and sent == []
    field["ignores"] = True  # then as keys
    run(b, 'type "x"')
    assert sent == [('type "x"', [])]


def test_a_panel_field_takes_text_but_no_keys():
    field = El("AXTextField", settable=["AXSelectedText"], AXValue="")
    b, sent = background(FakeAX(field))
    with pytest.raises(Refused, match="same call"):
        run(b, 'type "a"')
    run(b, "click 5 5", 'type "a"')
    assert field["AXValue"] == "a"
    with pytest.raises(Refused):
        run(b, "press cmd+a")
    assert sent == []


def test_a_password_field_gets_no_text():
    field = El("AXTextField", settable=["AXSelectedText"], AXSubrole="AXSecureTextField", AXValue="")
    b, sent = background(FakeAX(field))
    with pytest.raises(Refused, match="password"):
        run(b, "click 5 5", 'type "a"')
    assert field["AXValue"] == "" and sent == []


def test_held_keys_go_with_a_press():
    b, sent = background(FakeAX(focused=El("AXTable")))
    run(b, "hold shift", "press down")
    assert sent == [("press down", ["shift"])]


def test_scrolling_a_long_list_goes_by_its_rows():
    t = table(100)  # 2000 points, 200 shown
    bar = El("AXScrollBar", settable=["AXValue"], AXValue=0.0)
    bar["AXChildren"] = [El("AXValueIndicator", size=(6, 50)), El("AXButton", size=(6, 150))]
    area = El("AXScrollArea", AXVerticalScrollBar=bar, AXChildren=[t, bar], size=(100, 200))
    b, _ = background(FakeAX(t, area))
    run(b, "scroll 5 5 0 180")
    assert bar["AXValue"] == pytest.approx(0.1)
    run(b, "scroll 5 5 0 -900")
    assert bar["AXValue"] == 0.0


@pytest.mark.parametrize("args", [["app", "com.example.app"], ["mcp", "--app", "com.example.app"]])
def test_background_and_drive_do_not_go_together(args):
    assert main([*args, "--background", "--drive"]) == 2


def test_the_marker_never_shows_what_is_typed():
    label = lambda line: one_app.marker_label(parse_line(line, width=100, height=100))  # noqa: E731
    assert label('type "hunter2"') == "Type"
    assert label("press h") == "Press a key"
    assert label("press cmd+a") == "Press cmd+a"
    assert label("click 5 5 right") == "Right-click"


def test_work_goes_on_without_the_marker(monkeypatch, tmp_path):
    def fails(*a, **k):
        raise OSError

    monkeypatch.setattr(marker, "SOCKET", tmp_path / "marker.sock")
    monkeypatch.setattr(marker.subprocess, "Popen", fails)
    marker.show(1, 2, "Looking")
