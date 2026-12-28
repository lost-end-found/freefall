"""One app and nothing else: the session behind `freefall mcp --app` and
`freefall app`.

It does not use Freefall.app, its session or its settings, and it asks no
model: the MCP client (or the shell) decides, this looks and acts.

- Capture: ScreenCaptureKit with only the app's windows. The rest of the
  picture is black. When the app is not running there is no picture; it never
  falls back to the whole screen.
- Input: off unless the user started it with `--drive`. Then the real pointer
  and keyboard, and each event is checked right before it is posted: a click,
  scroll or drag must land on the app (or on its open and save panel), a key
  goes out only while the app is in front.
- With `--background` instead, the pointer is never touched and the app does
  not come to the front: see `background.py`. A line it has no way for is
  refused.
- A marker on the screen shows where it looks or acts: see `marker.py`.
- The safety gate, the lock for one acting agent and Esc twice work as in
  `freefall run --live`. Nobody can be asked here, so a line that needs a
  confirmation is refused.

macOS only.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, replace
from pathlib import Path

from PIL import Image

from .act.events import OSEvent
from .act.executor import Executor, ExecResult
from .act.mapping import Mapping
from .background import AX, Background, ProcessKeys, Refused
from .capture.backends import CaptureError, SCKBackend, _cgimage_to_pil, _wait
from .capture.gate import encode_jpeg, fit_size
from .commands import POINTER, Command, element_describe, parse_line
from .marker import FLY_S, follow, show
from .types import DisplayGeometry, Frame

# The panel's content is drawn by this process, in the app's own window.
PANEL_SERVICE = "com.apple.appkit.xpc.openAndSavePanelService"
# With one of these held, Space and Tab leave the app (Spotlight, the app
# switcher, the input menu) while it still counts as the app in front.
LEAVES_APP_KEYS = {"space", "tab"}
MAX_EDGE = 1280
DRAG_STEPS, DRAG_STEP_MS = 25, 16  # 0.4 s, so a person can follow it
SETTLE_S = 0.4  # after the last line, before the picture that shows its result


class OutsideApp(Exception):
    """The event would have reached something other than the app."""


class Moved(ValueError):
    """The picture no longer shows where things are."""


class OneAppCapture(SCKBackend):
    """The app's windows on one display, everything else black."""

    name = "screencapturekit-one-app"

    def __init__(self, bundle_id: str):
        super().__init__()
        self.bundle_id = bundle_id
        self.shows_cursor = True
        self.app_name = bundle_id

    def find(self):
        """(shareable content, the running app). Read each time: the app may
        have quit, and a filter names one process."""
        content = self._content()
        app = next((a for a in content.applications() if a.bundleIdentifier() == self.bundle_id), None)
        if app is None:
            raise CaptureError(f"{self.bundle_id} is not running or has no window. Nothing was captured.")
        self.app_name = str(app.applicationName())
        return content, app

    def pid(self) -> int:
        return int(self.find()[1].processID())

    def windows(self) -> list[list[float]]:
        """Where the app's windows are now, front to back."""
        return self._windows(*self.find())

    @staticmethod
    def _windows(content, app) -> list[list[float]]:
        return [_rect(w.frame()) for w in content.windows() if w.owningApplication() == app]

    def frame(self, displays: list[DisplayGeometry], max_edge: int = MAX_EDGE) -> Frame:
        """The area around the app's windows, on the display with its largest
        one. The area is set here and not left to ScreenCaptureKit, which crops
        to the windows while it reports the whole display: clicks are mapped
        from this area."""
        import ScreenCaptureKit as SCK

        content, app = self.find()
        windows = self._windows(content, app)
        display, area = window_area(windows, displays)
        shown = next((d for d in content.displays() if int(d.displayID()) == display.display_id), None)
        if shown is None:
            raise CaptureError(f"display {display.display_id} not shareable")
        only = SCK.SCContentFilter.alloc().initWithDisplay_includingApplications_exceptingWindows_(shown, [app], [])
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setSourceRect_(((area.x - display.x, area.y - display.y), (area.width_pt, area.height_pt)))
        w, h = fit_size(int(area.width_pt * area.scale), int(area.height_pt * area.scale), max_edge)
        cfg.setWidth_(w)
        cfg.setHeight_(h)
        cfg.setScalesToFit_(True)
        cfg.setShowsCursor_(self.shows_cursor)
        image, error = _wait(
            lambda hnd: SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(only, cfg, hnd)
        )
        if image is None:
            raise CaptureError(f"capture failed: {error}")
        img = _cgimage_to_pil(image)
        return Frame(
            jpeg=encode_jpeg(img, 80),
            width=img.width,
            height=img.height,
            t=time.monotonic(),
            display=area,
            meta={"windows": windows},
        )


def _rect(r) -> list[float]:
    return [r.origin.x, r.origin.y, r.size.width, r.size.height]


def window_area(rects: list[list[float]], displays: list[DisplayGeometry]) -> tuple[DisplayGeometry, DisplayGeometry]:
    """(the display with the largest window, the part of it all windows cover)."""
    rects = [r for r in rects if r[2] > 0 and r[3] > 0]
    if not rects or not displays:
        raise CaptureError("the app has no window on screen. Nothing was captured.")
    x, y, w, h = max(rects, key=lambda r: r[2] * r[3])
    cx, cy = x + w / 2, y + h / 2
    d = next(
        (d for d in displays if d.x <= cx < d.x + d.width_pt and d.y <= cy < d.y + d.height_pt),
        displays[0],
    )
    left = max(d.x, min(r[0] for r in rects))
    top = max(d.y, min(r[1] for r in rects))
    right = min(d.x + d.width_pt, max(r[0] + r[2] for r in rects))
    bottom = min(d.y + d.height_pt, max(r[1] + r[3] for r in rects))
    if right <= left or bottom <= top:
        raise CaptureError("the app has no window on screen. Nothing was captured.")
    return d, replace(d, x=left, y=top, width_pt=right - left, height_pt=bottom - top)


class OneAppInput:
    """Wraps the live backend and refuses every event the app would not get."""

    name = "one-app"

    def __init__(self, backend, pid: int, owner_at, front_pid):
        self.backend = backend
        self.pid = pid
        self.owner_at = owner_at
        self.front_pid = front_pid

    def post(self, e: OSEvent) -> None:
        if e.kind in {"mouse_down", "mouse_drag", "scroll"}:
            if e.x is None or self.owner_at(e.x, e.y) != self.pid:
                raise OutsideApp("that point is not in the app (another window or app is there)")
        elif e.kind in {"key_down", "unicode"}:
            if self.front_pid() != self.pid:
                raise OutsideApp("the app is not in front, so the keys would go to another one")
            if e.kind == "key_down" and e.key in LEAVES_APP_KEYS and e.flags & self._leaving_flags():
                raise OutsideApp("that shortcut belongs to macOS, not to the app")
        # mouse_up and key_up always go out: they only let go.
        self.backend.post(e)
        if e.kind == "mouse_drag":
            follow(e.x, e.y)

    @staticmethod
    def _leaving_flags() -> int:
        import Quartz as Q

        return Q.kCGEventFlagMaskCommand | Q.kCGEventFlagMaskControl | Q.kCGEventFlagMaskAlternate


def slow_drag(events: list[OSEvent]) -> list[OSEvent]:
    """The planned drag (move, down, a pause, its steps, up) in more and
    slower steps."""
    start, step, end = events[1], events[3], events[-1]
    slow = []
    for i in range(1, DRAG_STEPS + 1):
        x, y = (a + (b - a) * i / DRAG_STEPS for a, b in ((start.x, end.x), (start.y, end.y)))
        slow += [replace(step, x=x, y=y), OSEvent("sleep", ms=DRAG_STEP_MS)]
    return events[:3] + slow + [end]


class OneAppExecutor(Executor):
    async def _post_events(self, res: ExecResult) -> None:
        if res.command.verb == "drag":
            res.events = slow_drag(res.events)
        await super()._post_events(res)


def owner_at(x: float, y: float) -> int | None:
    """The process that gets a click at a global point. The open and save
    panel counts as the app whose window it is in."""
    import ApplicationServices as AS

    err, el = AS.AXUIElementCopyElementAtPosition(AS.AXUIElementCreateSystemWide(), x, y, None)
    if err != 0 or el is None:
        return None
    err, pid = AS.AXUIElementGetPid(el, None)
    if err != 0:
        return None
    return _window_owner(x, y, pid) if _bundle_id(pid) == PANEL_SERVICE else int(pid)


def secure_input() -> bool:
    """macOS protects the keyboard, as it does while a password field has the
    focus. Asked when the focused field itself cannot be read."""
    import ctypes
    import ctypes.util

    carbon = ctypes.CDLL(ctypes.util.find_library("Carbon"))
    carbon.IsSecureEventInputEnabled.restype = ctypes.c_bool
    return bool(carbon.IsSecureEventInputEnabled())


def _bundle_id(pid: int) -> str | None:
    from AppKit import NSRunningApplication

    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    return app.bundleIdentifier() if app is not None else None


def _window_owner(x: float, y: float, service: int) -> int | None:
    """The app behind the panel service: the owner of the first ordinary
    window at the point that is not the service's own."""
    import Quartz as Q

    options = Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements
    for w in Q.CGWindowListCopyWindowInfo(options, Q.kCGNullWindowID) or []:
        b = w["kCGWindowBounds"]
        if w["kCGWindowLayer"] or w["kCGWindowOwnerPID"] == service:
            continue
        if b["X"] <= x < b["X"] + b["Width"] and b["Y"] <= y < b["Y"] + b["Height"]:
            return int(w["kCGWindowOwnerPID"])
    return None


def marker_label(cmd: Command) -> str:
    """What the marker says for a line. Typed text is never shown, nor a
    single letter pressed, which may be part of a password."""
    if cmd.verb == "press" and (len(cmd.args["keys"]) > 1 or len(cmd.args["keys"][0]) > 1):
        return f"Press {'+'.join(cmd.args['keys'])}"
    if cmd.verb == "click" and cmd.args.get("button") == "right":
        return "Right-click"
    return {"double": "Double-click", "press": "Press a key"}.get(cmd.verb, cmd.verb.capitalize())


def save_picture(path: Path, frame: Frame) -> None:
    """The JPEG with the place of the windows in its comment, so a later
    `freefall app` run knows what the coordinates read from it mean."""
    note = json.dumps({"area": asdict(frame.display), "windows": frame.meta["windows"]}).encode()
    path.write_bytes(frame.jpeg[:2] + b"\xff\xfe" + (len(note) + 2).to_bytes(2, "big") + note + frame.jpeg[2:])


def load_picture(path: Path) -> Frame | None:
    """The picture `save_picture` wrote, None for any other file."""
    try:
        with Image.open(path) as img:
            note = json.loads(img.info["comment"])
            area, meta = DisplayGeometry(**note["area"]), {"windows": note["windows"]}
            return Frame(jpeg=b"", width=img.width, height=img.height, t=0.0, display=area, meta=meta)
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _point(cmd: Command, frame: Frame) -> tuple[float, float] | None:
    """Where a line points, in global points; the start of a drag."""
    a = cmd.args
    x, y = a.get("x", a.get("x1")), a.get("y", a.get("y1"))
    return None if x is None else Mapping.for_frame(frame).to_global(x, y)


class BackgroundExecutor:
    """`Background` behind the executor's interface."""

    def __init__(self, pid: int, killswitch):
        self.ax = AX(pid)
        self.killswitch = killswitch
        self.background = Background(self.ax, ProcessKeys(pid))

    async def execute(self, cmd: Command, frame: Frame) -> ExecResult:
        if cmd.verb == "wait":
            until = time.monotonic() + cmd.args["ms"] / 1000
            while time.monotonic() < until and not self.killswitch.stopped:
                await asyncio.sleep(0.05)
        elif not self.killswitch.stopped:
            scale = frame.display.width_pt / frame.width
            await asyncio.to_thread(self.background.run, cmd, _point(cmd, frame), scale)
        return ExecResult(cmd)

    def release_all(self) -> None:
        self.background.held.clear()


class OneApp:
    def __init__(self, bundle_id: str, *, drive: bool = False, background: bool = False, confirmations: bool = True):
        self.bundle_id = bundle_id
        self.drive = drive
        self.background = background
        self.confirmations = confirmations
        self.capture = OneAppCapture(bundle_id)
        self.capture.shows_cursor = not background  # there it is only the person's own
        self.frame: Frame | None = None
        self.killswitch = None  # of the act that is running
        self.acted = False  # since the last picture

    def _grab(self) -> Frame:
        from .capture.displays import list_displays

        self.frame = self.capture.frame(list_displays())
        if not self.acted:
            self._mark(self.frame)
        self.acted = False
        return self.frame

    def _mark(self, frame: Frame, cmd: Command | None = None) -> None:
        """Shows the marker where the line points. Keys leave it where it is;
        a look puts it on the middle of the windows."""
        d = frame.display
        at = _point(cmd, frame) if cmd else None
        x, y = at or (d.x + d.width_pt / 2, d.y + d.height_pt / 2)
        label = marker_label(cmd) if cmd else "Looking"
        click = cmd is not None and cmd.verb in {"click", "double"}
        show(x, y, f"{label} · {self.capture.app_name}", click=click, stay=cmd is not None and at is None)

    async def observe(self) -> Frame:
        return await asyncio.to_thread(self._grab)

    def stop(self) -> bool:
        """Stops the act that is running; False when there is none."""
        if self.killswitch is None:
            return False
        self.killswitch.trigger("stopped")
        return True

    async def act(self, lines: list[str]) -> list[str]:
        """Runs the lines in order and stops at the first that fails. The
        coordinates are pixels of the last picture."""
        frame = self.frame or await self.observe()
        commands = [parse_line(line, width=frame.width, height=frame.height) for line in lines]
        for line, cmd in zip(lines, commands):
            if not isinstance(cmd, Command) or "\n" in line or "\r" in line:
                raise ValueError(f"not a command: {line!r}. Nothing was run.")
        if not commands:
            raise ValueError("no commands")
        if not (self.drive or self.background):
            return [f"{c.raw} (not sent: start with --background or --drive to allow input)" for c in commands]
        from .safety.acting import acting

        if any(c.verb in POINTER for c in commands):
            if await asyncio.to_thread(self.capture.windows) != frame.meta["windows"]:
                raise Moved(
                    "The app's windows moved, opened or closed since that picture. Nothing was run. Look again."
                )
        with acting():
            return await self._run(commands, frame)

    async def _run(self, commands: list[Command], frame: Frame) -> list[str]:
        from .act.interrupt import UserInputMonitor
        from .safety import KillSwitch, SafetyGate

        killswitch = KillSwitch()
        pid = await asyncio.to_thread(self.capture.pid)
        if self.background:
            executor, took_over = BackgroundExecutor(pid, killswitch), None  # the person keeps working
        else:
            executor = await self._in_front(pid, killswitch)

            def took_over(kind, *_):
                killswitch.trigger(f"you took over ({kind})")

        self.killswitch = killswitch
        gate = SafetyGate(live=True, confirmations=self.confirmations)
        monitor = UserInputMonitor(killswitch, on_user_input=took_over).start()
        out = []
        try:
            if monitor.error:
                raise ValueError(f"{monitor.error}. Without it Esc twice could not stop this, so nothing was run.")
            for cmd in commands:
                error = await self._line(cmd, frame, gate, executor)
                if killswitch.stopped:
                    error = killswitch.reason
                out.append(f"{cmd.raw} ({error or 'ok'})")
                if error:
                    break
            await asyncio.sleep(SETTLE_S)
            return out
        finally:
            executor.release_all()
            monitor.stop()
            self.killswitch = None

    async def _in_front(self, pid: int, killswitch):
        from .act.backend import live_backend
        from .act.focus import bring_to_front, make_front_app
        from .clock import SessionClock

        front = make_front_app()
        if await asyncio.to_thread(bring_to_front, front, pid) is None:
            now = front.app_name(front.front_pid() or 0) or "another app"
            raise ValueError(f"{self.bundle_id} did not come to the front ({now} is there). Nothing was run.")
        return OneAppExecutor(
            OneAppInput(live_backend(), pid, owner_at, front.front_pid), SessionClock(), killswitch, live=True
        )

    async def _line(self, cmd: Command, frame: Frame, gate, executor) -> str | None:
        """None when the line ran, else why it did not."""
        ax = getattr(executor, "ax", None)
        try:
            targets = await asyncio.to_thread(self._targets, cmd, frame, ax)
        except Refused as exc:
            return f"refused: {exc}"
        if cmd.verb == "type" and not targets and secure_input():
            return "refused: a password field may have the focus"
        under = " in ".join(element_describe(t) for t in targets if t["title"])
        verdict = await gate.finalize(
            cmd, await gate.assess(cmd, frame, under=under, targets=targets[:1], app=self.bundle_id)
        )
        if verdict.action == "deny":
            return f"refused: {verdict.reason}"
        if cmd.verb not in {"hold", "release", "wait"}:
            await asyncio.to_thread(self._mark, frame, cmd)
            self.acted = True
            await asyncio.sleep(FLY_S if _point(cmd, frame) else 0)
        try:
            return (await executor.execute(cmd, frame)).error
        except (OutsideApp, Refused) as exc:
            return f"refused: {exc}"

    def _targets(self, cmd: Command, frame: Frame, ax: AX | None = None) -> list[dict]:
        """What the line lands on, for the safety gate: the element under a
        click (innermost first), or the one with keyboard focus for keys.
        With `ax`, in that app, whatever is in front of it."""
        import ApplicationServices as AS

        from .act.ax import _attr, _describe, element_chain

        if cmd.verb in {"click", "double"}:
            at = _point(cmd, frame)
            found = [_describe(AS, e) for e in ax.chain(*at)] if ax else element_chain(*at)
        elif cmd.verb in {"type", "press", "hold"}:
            focus = _attr(AS, ax.app if ax else AS.AXUIElementCreateSystemWide(), "AXFocusedUIElement")
            found = [_describe(AS, focus)] if focus is not None else []
        else:
            found = []
        return [
            {
                "role": e.role,
                "subrole": str(_attr(AS, e.ref, "AXSubrole") or ""),  # AXSecureTextField: a password
                "title": (e.title or e.description or e.value)[:80],
            }
            for e in found
        ]
