"""Acting in one app without the pointer and without bringing it to the front
(`freefall app --background`).

Everything goes through Accessibility: a button or menu item is pressed, a
list row is selected, a text field gets the focus and the text, a scroll bar
is set. No mouse event is ever posted. Events posted to an app that is not in
front are ignored by lists and fall through open menus, so where Accessibility
has no way the line is refused instead. Only keys are posted, to the app's
process alone.

macOS only.
"""

from __future__ import annotations

import time

from .commands import Command

LEVELS = 12  # how far from the hit something to act on is looked for
MOST = 200  # children of one element that are looked at
AX_TIMEOUT_S = 1.0
CANNOT_COMPLETE = -25204  # no answer in time: it hangs, or is showing the menu it was asked for
TEXT_ROLES = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"}
LIST_ROLES = {"AXOutline", "AXTable", "AXList"}
STOP_ROLES = {"AXWindow", "AXSheet", "AXApplication"}
USE_DRIVE = "use --drive for it"


class Refused(Exception):
    """This line has no way in the background. Nothing was done."""


class AX:
    """The Accessibility calls, for one process."""

    def __init__(self, pid: int):
        import ApplicationServices as AS

        self.AS = AS
        self.pid = pid
        self.app = AS.AXUIElementCreateApplication(pid)
        AS.AXUIElementSetMessagingTimeout(AS.AXUIElementCreateSystemWide(), AX_TIMEOUT_S)  # for every element

    def get(self, e, name: str):
        err, value = self.AS.AXUIElementCopyAttributeValue(e, name, None)
        return value if err == 0 else None

    def set(self, e, name: str, value) -> bool:
        return self.AS.AXUIElementSetAttributeValue(e, name, value) == 0

    def settable(self, e, name: str) -> bool:
        err, yes = self.AS.AXUIElementIsAttributeSettable(e, name, None)
        return err == 0 and bool(yes)

    def actions(self, e) -> list[str]:
        err, names = self.AS.AXUIElementCopyActionNames(e, None)
        return list(names or []) if err == 0 else []

    def perform(self, e, action: str) -> bool:
        return self.AS.AXUIElementPerformAction(e, action) in {0, CANNOT_COMPLETE}

    def focused(self):
        return self.get(self.app, "AXFocusedUIElement")

    def hit(self, x: float, y: float):
        """The app's own element at a global point, also when another app's
        window covers it."""
        err, e = self.AS.AXUIElementCopyElementAtPosition(self.app, x, y, None)
        if err == CANNOT_COMPLETE:
            raise Refused("the app is not responding: wait, then look again")
        return e if err == 0 else None

    def _deepest(self, e, x: float, y: float):
        """SwiftUI may answer a hit with the group around a list or a field.
        Goes on down through what is at the point, the smallest one first."""
        for _ in range(LEVELS):
            within = None
            if e is not None:
                rows = self.get(e, "AXVisibleRows") if self.get(e, "AXRole") in LIST_ROLES else None
                within = [c for c in list(rows or self.get(e, "AXChildren") or [])[:MOST] if self._covers(c, x, y)]
            if not within:
                break
            e = min(within, key=lambda c: self.size(c)[0] * self.size(c)[1])
        return e

    def _covers(self, e, x: float, y: float) -> bool:
        p, s = self.position(e), self.size(e)
        return bool(p and s) and p[0] <= x < p[0] + s[0] and p[1] <= y < p[1] + s[1]

    def rows(self, table, first: int, count: int) -> list:
        err, rows = self.AS.AXUIElementCopyAttributeValues(table, "AXRows", first, count, None)
        return list(rows or []) if err == 0 else []

    def row_count(self, table) -> int:
        err, n = self.AS.AXUIElementGetAttributeValueCount(table, "AXRows", None)
        return int(n) if err == 0 else 0

    def size(self, e) -> tuple[float, float] | None:
        value = self.get(e, "AXSize")
        ok, s = self.AS.AXValueGetValue(value, self.AS.kAXValueCGSizeType, None) if value is not None else (0, None)
        return (float(s.width), float(s.height)) if ok else None

    def position(self, e) -> tuple[float, float] | None:
        value = self.get(e, "AXPosition")
        ok, p = self.AS.AXValueGetValue(value, self.AS.kAXValueCGPointType, None) if value is not None else (0, None)
        return (float(p.x), float(p.y)) if ok else None

    def chain(self, x: float, y: float) -> list:
        """The element at the point, then what it is in, up to the window."""
        out, e = [], self._deepest(self.hit(x, y), x, y)
        while e is not None and len(out) < LEVELS and self.get(e, "AXRole") not in STOP_ROLES:
            out.append(e)
            e = self.get(e, "AXParent")
        return out


class Background:
    """Runs command lines in the app `ax` reads. `keys(command, held)` posts
    a line's key events to the app's process."""

    def __init__(self, ax, keys, sleep=time.sleep):
        self.ax = ax
        self.keys = keys
        self.sleep = sleep
        self.held: list[str] = []
        self.anchor: int | None = None  # row a shift-click extends from
        self.field = None  # the text field clicked last

    def run(self, cmd: Command, point: tuple[float, float] | None, scale: float = 1.0) -> None:
        """Does the line or raises `Refused`. `point` is global; `scale` is
        points per picture pixel."""
        a = cmd.args
        if cmd.verb == "click" and a.get("count", 1) == 1:
            button = a.get("button", "left")
            if button == "left":
                return self.click(*point)
            if button == "right":
                return self.menu(*point)
        if cmd.verb in {"click", "double"}:
            raise Refused(
                f"no double-click in the background: click, then press return if that opens it, or {USE_DRIVE}"
            )
        if cmd.verb == "scroll":
            return self.scroll(*point, a["dx"] * scale, a["dy"] * scale)
        if cmd.verb == "type":
            return self.type(a["text"], cmd)
        if cmd.verb == "press":
            if self.field is not None and self.ax.focused() is None:
                raise Refused(f"no keys in an open or save panel in the background: click its buttons, or {USE_DRIVE}")
            return self.keys(cmd, self.held)
        if cmd.verb == "hold" and a["key"] in {"shift", "cmd"}:
            return self.held.append(a["key"])
        if cmd.verb == "release" and a["key"] != "mouse":
            self.held = [] if a["key"] == "all" else [k for k in self.held if k != a["key"]]
            return None
        raise Refused(f"no {cmd.verb} in the background: {USE_DRIVE}")

    def click(self, x: float, y: float) -> None:
        ax, chain = self.ax, self.ax.chain(x, y)
        row = self._row(chain)
        self.field = None
        for e in chain:
            if e == row:
                return self.select(row)
            if ax.get(e, "AXRole") in TEXT_ROLES and row is None:
                # A field in a list row is the row's label: a click selects the row.
                if ax.set(e, "AXFocused", True):
                    self.field = e
                    return None
                break
            if "AXPress" in ax.actions(e):
                if self.held:
                    raise Refused(f"no {'+'.join(self.held)}-click there in the background: {USE_DRIVE}")
                if ax.get(e, "AXEnabled") is False:
                    raise Refused("that control is disabled")
                if ax.perform(e, "AXPress"):
                    return None
                break
        raise Refused(f"nothing there can be clicked in the background: {USE_DRIVE}")

    def _row(self, chain: list):
        return next((e for e in chain if self.ax.get(e, "AXRole") == "AXRow"), None)

    def select(self, row) -> None:
        """Selects like a click, a cmd-click or a shift-click on the row. The
        whole selection is set at once: adding `AXSelected` to a row that is
        already part of one clears it."""
        ax, table = self.ax, self.ax.get(row, "AXParent")
        while table is not None and ax.get(table, "AXRole") == "AXRow":
            table = ax.get(table, "AXParent")
        if table is None or not ax.settable(table, "AXSelectedRows"):
            raise Refused(f"that list cannot be selected in the background: {USE_DRIVE}")
        now = list(ax.get(table, "AXSelectedRows") or [])
        index = ax.get(row, "AXIndex")
        if "shift" in self.held and now and index is not None:
            anchor = self.anchor if self.anchor is not None else ax.get(now[0], "AXIndex")
            if anchor is None:
                raise Refused(f"no shift-click in that list in the background: {USE_DRIVE}")
            first = min(anchor, index)
            want = ax.rows(table, first, abs(anchor - index) + 1)
        else:
            if "cmd" in self.held:
                want = [r for r in now if r != row] if row in now else [*now, row]
            else:
                want = [row]
            self.anchor = index
        ax.set(table, "AXFocused", True)  # the keys that follow go to the list
        ax.set(table, "AXSelectedRows", want)
        self.sleep(0.05)
        got = list(ax.get(table, "AXSelectedRows") or [])
        if len(got) != len(want) or any(r not in got for r in want[:50]):
            raise Refused(f"the list did not take the selection: {USE_DRIVE}")

    def menu(self, x: float, y: float) -> None:
        """Opens the context menu. On a row outside the selection the row is
        selected first, since the menu is asked of the list."""
        ax, chain = self.ax, self.ax.chain(x, y)
        row = self._row(chain)
        if row is not None and row not in list(ax.get(ax.get(row, "AXParent"), "AXSelectedRows") or []):
            self.select(row)
        for e in chain if row is None else chain[: chain.index(row) + 3]:  # not the menu of what the list is in
            if "AXShowMenu" in ax.actions(e) and ax.perform(e, "AXShowMenu"):
                return self.sleep(0.2)
        raise Refused(f"no menu can be opened there in the background: {USE_DRIVE}")

    def type(self, text: str, cmd: Command) -> None:
        ax = self.ax
        # The fields of an open or save panel belong to another process and
        # never count as the app's focus: there it is the one just clicked.
        field = ax.focused() or self.field
        if field is None:
            raise Refused("nothing in the app has the focus: click the field and type in the same call")
        if ax.get(field, "AXSubrole") == "AXSecureTextField":
            raise Refused("a password field has the focus")
        if ax.get(field, "AXRole") in TEXT_ROLES and ax.settable(field, "AXSelectedText"):
            before = ax.get(field, "AXValue")
            if ax.set(field, "AXSelectedText", text):
                for _ in range(6):  # some apps take the text a moment later
                    if ax.get(field, "AXValue") != before:
                        return None
                    self.sleep(0.05)
        if ax.focused() is None:
            raise Refused(f"that field did not take the text: {USE_DRIVE}")
        self.keys(cmd, [])

    def scroll(self, x: float, y: float, dx: float, dy: float) -> None:
        for by, bar_name, axis in ((dy, "AXVerticalScrollBar", 1), (dx, "AXHorizontalScrollBar", 0)):
            if by:
                self._scroll(self.ax.chain(x, y), by, bar_name, axis)

    def _scroll(self, chain: list, by: float, bar_name: str, axis: int) -> None:
        ax = self.ax
        for area in chain:
            bar = ax.get(area, bar_name) if ax.get(area, "AXRole") == "AXScrollArea" else None
            value = ax.get(bar, "AXValue") if bar is not None else None
            if value is None or not ax.settable(bar, "AXValue"):
                continue
            hidden = max(self._hidden(area, bar, axis), self._hidden_rows(area) if axis else 0)
            if hidden <= 1:
                continue
            if ax.set(bar, "AXValue", min(1.0, max(0.0, float(value) + by / hidden))):
                return self.sleep(0.05)
        raise Refused(f"nothing there can be scrolled in the background: {USE_DRIVE}")

    def _hidden(self, area, bar, axis: int) -> float:
        """How much the area does not show, from the lengths of the bar's
        thumb and of the track around it."""
        parts = [(self.ax.get(p, "AXRole"), self.ax.size(p) or (0, 0)) for p in self.ax.get(bar, "AXChildren") or []]
        thumb = sum(size[axis] for role, size in parts if role == "AXValueIndicator")
        track = sum(size[axis] for role, size in parts if role != "AXValueIndicator")
        shown = self.ax.size(area)
        return shown[axis] * track / thumb if shown and thumb else 0

    def _hidden_rows(self, area) -> float:
        """The same for a list, from its rows: in a long one the thumb has its
        smallest length and says too little."""
        ax = self.ax
        table = next((c for c in ax.get(area, "AXChildren") or [] if ax.get(c, "AXRole") in LIST_ROLES), None)
        count = ax.row_count(table) if table is not None else 0
        ends = [r for i in (0, count - 1) for r in ax.rows(table, i, 1)] if count else []
        places = [(ax.position(r), ax.size(r)) for r in ends]
        shown = ax.size(area)
        if len(places) < 2 or not shown or not all(p and s for p, s in places):
            return 0
        (first, _), (last, size) = places
        return last[1] + size[1] - first[1] - shown[1]


class ProcessKeys:
    """Posts the planned key events of a line to one process."""

    def __init__(self, pid: int):
        from .act.quartz import QuartzBackend

        class ToProcess(QuartzBackend):
            def _post(self, ev, flags: int) -> None:
                self.Q.CGEventSetFlags(ev, flags)
                self._tag(ev)
                self.Q.CGEventPostToPid(pid, ev)
                time.sleep(0.01)

        self.backend = ToProcess()

    def __call__(self, cmd: Command, held: list[str]) -> None:
        from .act.events import HeldState, plan_events

        for e in plan_events(cmd, None, HeldState(keys=list(held))):
            self.backend.post(e)
