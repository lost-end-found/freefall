"""The marker: a small paw with a label that shows where `freefall app` is
looking or acting, so a person at the Mac can follow it.

`freefall app` runs once per step, so the marker is a process of its own that
stays between steps and leaves after IDLE_S without news. It never takes a
click or the focus, and pictures of the one app do not show it. It is only a
view: when it cannot start, the work goes on without it.

macOS only.
"""

from __future__ import annotations

import json
import math
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

IDLE_S = 12.0
FLY_S = 0.25
START_S = 1.5
SOCKET = Path.home() / ".freefall" / "marker.sock"
TAP_S = 0.45
WIDTH, HEIGHT = 560.0, 180.0  # of its window; the tip is in the middle

# The paw, pointing up with the tip of its toes at 0, 0: circles and ovals as
# x, y of the middle, width, height. Drawn as one shape with one outline, at
# SIZE of these numbers.
SIZE = 0.66
TOES = ((-12.5, 13, 11, 15), (-4.6, 7.5, 11, 15), (4.6, 7.5, 11, 15), (12.5, 13, 11, 15))
PALM = ((0, 22, 29, 25), (0, 35, 20, 26))
CUFF = ((-9, 47, 15, 14), (9, 47, 15, 14), (0, 49, 17, 16))
PADS = ((-12.2, 12.5, 4.6, 6.4), (-4.5, 7.5, 4.8, 6.8), (4.5, 7.5, 4.8, 6.8), (12.2, 12.5, 4.6, 6.4))
PALM_PAD = ((-4.2, 25.2, 8.4, 8), (4.2, 25.2, 8.4, 8), (0, 21.6, 10, 9))
TILT = -34.0  # degrees: it reaches in from the lower right


def _send(message: dict) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(json.dumps(message).encode(), str(SOCKET))
        return True
    except OSError:
        return False


def show(x: float, y: float, label: str, *, click: bool = False, stay: bool = False) -> None:
    """Flies the marker to a global point (top-left origin). With `stay` it
    only changes the label, when it is already somewhere. Starts it when it is
    not there. Never raises."""
    message = {"x": x, "y": y, "label": label, "click": click, "stay": stay}
    if _send(message):
        return
    try:
        SOCKET.parent.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [sys.executable, "-m", "freefall.marker"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return
    until = time.monotonic() + START_S
    while time.monotonic() < until:
        time.sleep(0.03)
        if _send(message):
            return


def follow(x: float, y: float) -> None:
    """Puts the marker, when there is one, right at a point: the pointer is on
    its way there in small steps. The label stays. Never raises."""
    _send({"x": x, "y": y, "follow": True})


def ease(t: float) -> float:
    return 1 - (1 - min(1.0, max(0.0, t))) ** 3


def draw(cx: float, cy: float, label: str, tap: float | None, room_right: bool, room_below: bool) -> None:
    """The paw with its tip at cx, cy (y down), and the label beside it. `tap`
    is how far a click has got, 0 to 1."""
    from AppKit import (
        NSAffineTransform,
        NSBezierPath,
        NSColor,
        NSFont,
        NSFontAttributeName,
        NSForegroundColorAttributeName,
        NSGraphicsContext,
        NSMakeRect,
    )
    from Foundation import NSAttributedString

    def colour(rgb: int, alpha: float = 1.0):
        return NSColor.colorWithSRGBRed_green_blue_alpha_(
            (rgb >> 16) / 255, (rgb >> 8 & 255) / 255, (rgb & 255) / 255, alpha
        )

    ink, fur, fluff, pink, gold = (colour(c) for c in (0x231A17, 0xFFE8C9, 0xFFF4E3, 0xF2928C, 0xF0B33C))

    def ovals(places):
        return [NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(x - w / 2, y - h / 2, w, h)) for x, y, w, h in places]

    def sticker(paths, line: float, rim: float) -> None:
        for shade, width in ((NSColor.whiteColor(), 2 * (line + rim)), (ink, 2 * line)):
            shade.setStroke()
            for path in paths:
                path.setLineWidth_(width)
                path.stroke()

    if tap is not None and tap < 1:
        # Short strokes that fly off the tip, on the side the paw does not cover.
        colour(0xF0B33C, 1 - tap**3).setStroke()
        for degrees in (150, 185, 220, 255, 290):
            a, r = math.radians(degrees), 7 + 8 * ease(tap)
            stroke = NSBezierPath.bezierPath()
            stroke.moveToPoint_((cx + r * math.cos(a), cy + r * math.sin(a)))
            stroke.lineToPoint_((cx + (r + 6) * math.cos(a), cy + (r + 6) * math.sin(a)))
            stroke.setLineWidth_(3)
            stroke.setLineCapStyle_(1)
            stroke.stroke()

    NSGraphicsContext.saveGraphicsState()
    turn = NSAffineTransform.transform()
    turn.translateXBy_yBy_(cx, cy)
    turn.rotateByDegrees_(TILT)
    turn.scaleBy_(SIZE if tap is None else SIZE * (1 - 0.16 * math.sin(math.pi * min(1.0, tap * 1.5))))
    turn.concat()
    paw, cuff = ovals(PALM + TOES), ovals(CUFF)
    sticker(paw + cuff, 2.3, 1.5 / SIZE)
    fur.setFill()
    for path in paw:
        path.fill()
    pink.setFill()
    for path in ovals(PADS + PALM_PAD):
        path.fill()
    ink.setStroke()  # again, over the arm it covers
    for path in cuff:
        path.stroke()
    fluff.setFill()
    for path in cuff:
        path.fill()
    NSGraphicsContext.restoreGraphicsState()

    text = NSAttributedString.alloc().initWithString_attributes_(
        label, {NSFontAttributeName: NSFont.systemFontOfSize_weight_(11, 0.4), NSForegroundColorAttributeName: ink}
    )
    w, h = text.size().width + 16, text.size().height + 6
    left = cx + 32 if room_right else cx - w - 10
    top = cy + 14 if room_below else cy - h - 10
    pill = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(left, top, w, h), h / 2, h / 2)
    sticker([pill], 1.6, 1.5)
    gold.setFill()
    pill.fill()
    text.drawAtPoint_((left + 8, top + 3))


def main() -> None:
    from AppKit import (
        NSApplication,
        NSApplicationActivationPolicyAccessory,
        NSBackingStoreBuffered,
        NSColor,
        NSEvent,
        NSMakeRect,
        NSPanel,
        NSScreen,
        NSScreenSaverWindowLevel,
        NSView,
        NSWindowCollectionBehaviorCanJoinAllSpaces,
        NSWindowCollectionBehaviorFullScreenAuxiliary,
        NSWindowCollectionBehaviorIgnoresCycle,
        NSWindowStyleMaskBorderless,
        NSWindowStyleMaskNonactivatingPanel,
        NSWorkspace,
    )
    from Foundation import NSObject, NSTimer

    # One marker at a time: whoever holds the socket answers here.
    if _send({"ping": True}):
        return
    inbox = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    inbox.setblocking(False)

    state = {"label": "", "at": None, "from": None, "to": None, "t0": 0.0, "ring": None}
    state.update(seen=time.monotonic(), room_right=True, room_below=True, click=False)

    class MarkerView(NSView):
        def isFlipped(self):
            return True

        def drawRect_(self, _rect):
            tap = None if state["ring"] is None else (time.monotonic() - state["ring"]) / TAP_S
            draw(WIDTH / 2, HEIGHT / 2, state["label"], tap, state["room_right"], state["room_below"])

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, WIDTH, HEIGHT),
        NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
        NSBackingStoreBuffered,
        False,
    )
    panel.setLevel_(NSScreenSaverWindowLevel)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    panel.setHasShadow_(False)
    panel.setIgnoresMouseEvents_(True)
    panel.setHidesOnDeactivate_(False)
    panel.setCollectionBehavior_(
        NSWindowCollectionBehaviorCanJoinAllSpaces
        | NSWindowCollectionBehaviorFullScreenAuxiliary
        | NSWindowCollectionBehaviorIgnoresCycle
    )
    view = MarkerView.alloc().initWithFrame_(NSMakeRect(0, 0, WIDTH, HEIGHT))
    panel.setContentView_(view)

    def place(x: float, y: float) -> None:
        # Quartz points count down from the top of the first screen, AppKit's up.
        flipped = NSScreen.screens()[0].frame().size.height - y
        for screen in NSScreen.screens():
            f = screen.frame()
            if f.origin.x <= x < f.origin.x + f.size.width and f.origin.y < flipped <= f.origin.y + f.size.height:
                state["room_right"] = x + WIDTH / 2 <= f.origin.x + f.size.width
                state["room_below"] = flipped - HEIGHT / 2 >= f.origin.y
        panel.setFrameOrigin_((x - WIDTH / 2, flipped - HEIGHT / 2))

    def receive(now: float) -> None:
        while True:
            try:
                m = json.loads(inbox.recv(4096))
            except (BlockingIOError, ValueError):
                return
            state["seen"] = now
            if "x" not in m:
                continue
            if "follow" in m:
                if state["at"] is not None:
                    state["at"] = state["from"] = state["to"] = (m["x"], m["y"])
                continue
            if m["stay"] and state["at"] is not None:
                m["x"], m["y"] = state["to"] or state["at"]
            if state["at"] is None:
                p = NSEvent.mouseLocation()
                state["at"] = (p.x, NSScreen.screens()[0].frame().size.height - p.y)
            state.update(label=str(m["label"])[:48], to=(m["x"], m["y"]), t0=now, click=bool(m["click"]))
            state["from"] = state["at"]
            state["ring"] = None
            panel.setAlphaValue_(1.0)
            panel.orderFrontRegardless()

    still = NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion()

    class Ticker(NSObject):
        def tick_(self, _timer):
            now = time.monotonic()
            receive(now)
            if state["to"] is not None:
                t = 1.0 if still else ease((now - state["t0"]) / FLY_S)
                (x0, y0), (x1, y1) = state["from"], state["to"]
                state["at"] = (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)
                place(*state["at"])
                if t >= 1.0:
                    state["to"] = None
                    if state["click"]:
                        state["ring"] = now
                view.setNeedsDisplay_(True)
            elif state["ring"] is not None:
                view.setNeedsDisplay_(True)
                if now - state["ring"] > TAP_S:
                    state["ring"] = None
            quiet = now - state["seen"]
            if quiet > IDLE_S:
                SOCKET.unlink(missing_ok=True)
                app.terminate_(None)
            elif quiet > IDLE_S - 0.5:
                panel.setAlphaValue_(max(0.0, (IDLE_S - quiet) / 0.5))

    ticker = Ticker.alloc().init()
    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(1 / 60, ticker, "tick:", None, True)
    # Last, so the first message is not taken before there is something to show.
    SOCKET.unlink(missing_ok=True)
    inbox.bind(str(SOCKET))
    os.chmod(SOCKET, 0o600)
    app.run()


if __name__ == "__main__":
    main()
