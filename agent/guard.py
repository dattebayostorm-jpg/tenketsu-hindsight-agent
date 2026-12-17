"""You are always in control: press Esc twice, or move the mouse while the agent is clicking, and it stops."""
import ctypes
import threading
import time
from ctypes import wintypes

MOVE_PX = 40
S = {"stopped": False, "why": "", "ours": None, "busy_until": 0.0, "watching": False}


def _cursor():
    p = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def resume():
    S.update(stopped=False, why="", ours=None)


def stop(why):
    S.update(stopped=True, why=why)
    print("  [GUARD] stopped:", why)


def mark_ours():
    S["ours"] = _cursor()
    S["busy_until"] = time.time() + 2.5


def check():
    if S["stopped"]:
        return S["why"]
    if S["ours"] is not None and time.time() < S["busy_until"]:
        x, y = _cursor()
        if abs(x - S["ours"][0]) + abs(y - S["ours"][1]) > MOVE_PX:
            stop("You moved the mouse, so I stopped and handed control back.")
            return S["why"]
    return None


def _watch():
    last, was = 0.0, False
    while True:
        down = bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)
        if down and not was:
            if time.time() - last < 0.7:
                stop("Esc pressed twice: everything stopped.")
            last = time.time()
        was = down
        time.sleep(0.03)


def start():
    if not S["watching"]:
        S["watching"] = True
        threading.Thread(target=_watch, daemon=True).start()
