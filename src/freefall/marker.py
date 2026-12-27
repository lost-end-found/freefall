"""The marker: a small pointer with a label that shows where `freefall app` is
looking or acting, so a person at the Mac can follow it.

`freefall app` runs once per step, so the marker is a process of its own that
stays between steps and leaves after IDLE_S without news. It never takes a
click or the focus, and pictures of the one app do not show it. It is only a
view: when it cannot start, the work goes on without it.

macOS only.
"""

from __future__ import annotations

import json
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
WIDTH, HEIGHT = 520.0, 120.0  # of its window; the tip is in the middle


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


def ease(t: float) -> float:
    return 1 - (1 - min(1.0, max(0.0, t))) ** 3


def main() -> None:
    from AppKit import (
        NSApplication,
        NSApplicationActivationPolicyAccessory,
        NSBackingStoreBuffered,
        NSBezierPath,
        NSColor,
        NSEvent,
        NSFont,
        NSFontAttributeName,
        NSForegroundColorAttributeName,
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
    from Foundation import NSAttributedString, NSObject, NSTimer

    # One marker at a time: whoever holds the socket answers here.
    if _send({"ping": True}):
        return
    inbox = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    inbox.setblocking(False)

    orange = NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.384, 0.2, 1.0)
    state = {"label": "", "at": None, "from": None, "to": None, "t0": 0.0, "ring": None}
    state.update(seen=time.monotonic(), room_right=True, room_below=True, click=False)

    class MarkerView(NSView):
        def isFlipped(self):
            return True

        def drawRect_(self, _rect):
            cx, cy = WIDTH / 2, HEIGHT / 2
            if state["ring"] is not None:
                t = min(1.0, (time.monotonic() - state["ring"]) / 0.45)
                r = 6 + 20 * ease(t)
                ring = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(cx - r, cy - r, 2 * r, 2 * r))
                ring.setLineWidth_(3)
                orange.colorWithAlphaComponent_(1 - t).setStroke()
                ring.stroke()
            arrow = NSBezierPath.bezierPath()
            for i, (dx, dy) in enumerate(
                ((0, 0), (0, 21), (5.5, 16), (9.5, 24.5), (13.5, 22.5), (9.5, 14.5), (16, 14))
            ):
                (arrow.moveToPoint_ if i == 0 else arrow.lineToPoint_)((cx + dx, cy + dy))
            arrow.closePath()
            arrow.setLineJoinStyle_(1)
            arrow.setLineWidth_(3)
            NSColor.whiteColor().setStroke()
            arrow.stroke()
            orange.setFill()
            arrow.fill()
            text = NSAttributedString.alloc().initWithString_attributes_(
                state["label"],
                {
                    NSFontAttributeName: NSFont.systemFontOfSize_weight_(12, 0.3),
                    NSForegroundColorAttributeName: NSColor.whiteColor(),
                },
            )
            w, h = text.size().width + 18, text.size().height + 8
            left = cx + 18 if state["room_right"] else cx - w - 8
            top = cy + 18 if state["room_below"] else cy - h - 8
            pill = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(left, top, w, h), h / 2, h / 2)
            orange.setFill()
            pill.fill()
            text.drawAtPoint_((left + 9, top + 4))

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
                if now - state["ring"] > 0.5:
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
