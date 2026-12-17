"""Tenketsu DELTA VISION (17 Dec 2026): look only at what CHANGED on screen, not whole screenshots.

Rebuilt from the "Delta-Kinetic Vision Stream" idea: grab the app's own window pixels (PrintWindow, so other windows
on top don't matter), shrink them, and compare frames with numpy. Uses:
  wait_settle(w)      -> wait until the app stops changing (replaces fixed sleeps: fast apps go fast, slow apps wait)
  diff(a, b)          -> boxes of what changed between two frames (a menu opened, a page loaded, a click did nothing)
  frame(w)            -> one small grey frame of the window (numpy)
Nothing leaves the laptop: frames stay in memory and are never saved.
"""
import time

import numpy as np

SCALE = 4            # compare at 1/4 size: 16x fewer pixels, still sees a 1-line text change
CELL = 8             # change map is built from 8x8 cells of the small frame (= 32x32 real pixels)
THRESH = 12          # mean grey difference (0-255) for a cell to count as changed


def _pixels(w):
    import fastagent
    L, T, R, B = fastagent._win_rect(w)
    im = fastagent._window_pixels(w, L, T, R, B)
    return im, (L, T, R, B)


def frame(w):
    """Small grey numpy frame of the window + its screen rect."""
    im, rect = _pixels(w)
    if im is None:
        return None, rect
    small = im.convert("L").resize((max(1, im.width // SCALE), max(1, im.height // SCALE)))
    return np.asarray(small, dtype=np.int16), rect


def diff(a, b, rect=None):
    """Changed regions between two frames -> list of (l, t, r, b) in SCREEN pixels (or small-frame px if no rect)."""
    if a is None or b is None or a.shape != b.shape:
        return [(0, 0, 0, 0)] if (a is None) != (b is None) or (a is not None and a.shape != b.shape) else []
    d = np.abs(a - b)
    h, w = d.shape
    gh, gw = h // CELL, w // CELL
    if gh == 0 or gw == 0:
        return []
    cells = d[:gh * CELL, :gw * CELL].reshape(gh, CELL, gw, CELL).mean(axis=(1, 3)) > THRESH
    if not cells.any():
        return []
    # merge touching changed cells into boxes (tiny flood fill on the cell grid)
    seen = np.zeros_like(cells)
    boxes = []
    for y, x in zip(*np.nonzero(cells)):
        if seen[y, x]:
            continue
        stack, y0, y1, x0, x1 = [(y, x)], y, y, x, x
        seen[y, x] = True
        while stack:
            cy, cx = stack.pop()
            y0, y1, x0, x1 = min(y0, cy), max(y1, cy), min(x0, cx), max(x1, cx)
            for ny in (cy - 1, cy, cy + 1):
                for nx in (cx - 1, cx, cx + 1):
                    if 0 <= ny < gh and 0 <= nx < gw and cells[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        boxes.append((x0 * CELL, y0 * CELL, (x1 + 1) * CELL, (y1 + 1) * CELL))
    if rect:
        L, T = rect[0], rect[1]
        k = SCALE
        boxes = [(L + l * k, T + t * k, L + r * k, T + b * k) for l, t, r, b in boxes]
    return boxes


def wait_settle(w, before=None, timeout=2.5, quiet=0.12, poll=0.03):
    """Wait until the window stops changing. Returns {"changed": did anything change vs `before`,
    "boxes": what changed (screen px), "ms": how long it took}. With before=None it just waits for calm."""
    t0 = time.time()
    first, rect = (before, None) if before is not None else frame(w)
    prev, _ = frame(w)
    calm_since = time.time()
    while time.time() - t0 < timeout:
        time.sleep(poll)
        cur, rect = frame(w)
        if diff(prev, cur):
            calm_since = time.time()
        elif time.time() - calm_since >= quiet:
            break
        prev = cur
    boxes = diff(first, prev, rect) if first is not None else []
    return {"changed": bool(boxes), "boxes": boxes, "ms": int((time.time() - t0) * 1000)}
