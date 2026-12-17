"""Tenketsu One's ghost cursor (17 Dec 2026, v2).

Tenketsu One has its OWN cursor, separate from yours: a blue pointer that glides to whatever the AI is about to
press, shows a label ("Pressing Equals"), and ripples when it presses. Most presses go through Windows UI
Automation (ghosthands.py) so your real mouse never moves; when a real mouse click is needed (apps that draw
their own UI), the ghost cursor simply travels with it.

One tiny always-on-top, click-through, per-pixel-alpha window (Windows layered window) in its own process.
Other modules only call:  goto(x, y, label) / press(x, y, label) / say(label) / hide()
(UDP to 127.0.0.1:18799, never blocks). Disable with env TK_NO_AGENT_CURSOR=1.
"""
import json
import os
import socket
import subprocess
import sys
import time

PORT = 18799
HERE = os.path.dirname(os.path.abspath(__file__))
_NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_last_spawn = [0.0]
_sock = None


# ------------------------------------------------------------------ client side (called by the agent)
def _send(msg):
    global _sock
    if os.name != "nt" or os.environ.get("TK_NO_AGENT_CURSOR"):
        return
    try:
        if _sock is None:
            _sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        _ensure()
        _sock.sendto(json.dumps(msg).encode(), ("127.0.0.1", PORT))
    except Exception:
        pass


def _running():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("127.0.0.1", PORT))
        return False
    except OSError:
        return True
    finally:
        s.close()


def _ensure():
    if time.time() - _last_spawn[0] < 3:
        return
    if _running():
        return
    _last_spawn[0] = time.time()
    exe = sys.executable
    pyw = exe.replace("python.exe", "pythonw.exe")
    subprocess.Popen([pyw if os.path.exists(pyw) else exe, os.path.join(HERE, "agent_cursor.py"), "--run"],
                     creationflags=_NO_WIN, cwd=HERE)
    time.sleep(0.4)


def goto(x, y, label=None, ms=160):
    """Glide the ghost cursor to screen pixel (x, y)."""
    m = {"t": "goto", "x": int(x), "y": int(y), "ms": int(ms)}
    if label is not None:
        m["label"] = str(label)[:44]
    _send(m)


def press(x, y, label=None, ms=160):
    """Glide to (x, y) and play the press ripple on arrival."""
    m = {"t": "goto", "x": int(x), "y": int(y), "ms": int(ms), "click": True}
    if label is not None:
        m["label"] = str(label)[:44]
    _send(m)


def say(label=""):
    _send({"t": "say", "label": str(label)[:44]})


def hide():
    _send({"t": "hide"})


# old names kept so older callers don't break
def moved():
    _send({"t": "say"})


def clicked(label=None):
    m = {"t": "click"}
    if label is not None:
        m["label"] = str(label)[:44]
    _send(m)


# ------------------------------------------------------------------ drawing
W, H = 300, 112          # overlay window size
HX, HY = 34, 30          # cursor tip inside the window
SS = 4                   # supersampling

BLUE = (37, 99, 235)
SKY = (56, 189, 248)
INK = (15, 23, 42)

# a rounded, slightly chunky pointer (tip at 0,0), in "cursor units"
ARROW = [(0, 0), (0, 21), (5.4, 16.2), (9.2, 24.6), (13, 23), (9.3, 14.8), (16.4, 14.8)]


def _font(px):
    from PIL import ImageFont
    for f in ("segoeuisb.ttf", "seguisb.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(f, px)
        except Exception:
            continue
    return ImageFont.load_default()


def _render(label, ripple):
    """RGBA frame: ripple (0..1 or None), pointer, label pill."""
    from PIL import Image, ImageDraw, ImageFilter
    s = SS
    big = Image.new("RGBA", (W * s, H * s), (0, 0, 0, 0))

    # press ripple: two soft rings expanding from the tip
    if ripple is not None:
        d = ImageDraw.Draw(big)
        for k, delay in ((1.0, 0.0), (0.7, 0.25)):
            p = max(0.0, min(1.0, (ripple - delay) / (1 - delay)))
            if p <= 0:
                continue
            r = (6 + 26 * p) * s
            a = int(170 * (1 - p) * k)
            d.ellipse([HX * s - r, HY * s - r, HX * s + r, HY * s + r], outline=BLUE + (a,), width=int(2.2 * s))
        core = 1 - ripple
        if core > 0:
            r = 7 * s * (0.6 + 0.4 * core)
            d.ellipse([HX * s - r, HY * s - r, HX * s + r, HY * s + r], fill=SKY + (int(110 * core),))

    k = 1.25 * s
    poly = [(HX * s + x * k, HY * s + y * k) for x, y in ARROW]

    # soft drop shadow
    sh = Image.new("RGBA", big.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).polygon([(x + 1.5 * s, y + 3 * s) for x, y in poly], fill=INK + (90,))
    sh = sh.filter(ImageFilter.GaussianBlur(3.2 * s))
    big = Image.alpha_composite(big, sh)

    # white rim with rounded joins, then the gradient body
    rim = Image.new("RGBA", big.size, (0, 0, 0, 0))
    rd = ImageDraw.Draw(rim)
    rd.polygon(poly, fill=(255, 255, 255, 255))
    rd.line(poly + [poly[0]], fill=(255, 255, 255, 255), width=int(4.2 * s), joint="curve")
    big = Image.alpha_composite(big, rim)

    mask = Image.new("L", big.size, 0)
    ImageDraw.Draw(mask).polygon(poly, fill=255)
    grad = Image.new("RGBA", big.size, BLUE + (255,))
    gd = ImageDraw.Draw(grad)
    top, bot = HY * s, (HY + 25 * 1.25) * s
    for yy in range(int(top), int(bot) + 1, 2):
        t = (yy - top) / max(1, bot - top)
        c = tuple(int(SKY[i] * (1 - t) + BLUE[i] * t) for i in range(3))
        gd.line([(0, yy), (W * s, yy)], fill=c + (255,), width=2)
    big.paste(grad, (0, 0), mask)

    # label pill: dark glass, white text, blue dot (readable on any background)
    if label:
        d = ImageDraw.Draw(big)
        font = _font(int(12.5 * s))
        tw = d.textlength(label, font=font)
        x0, y0 = (HX + 18) * s, (HY + 30) * s
        x1 = min(x0 + tw + 34 * s, (W - 6) * s)
        y1 = y0 + 26 * s
        sh = Image.new("RGBA", big.size, (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle([x0, y0 + 3 * s, x1, y1 + 3 * s], radius=13 * s, fill=INK + (60,))
        sh = sh.filter(ImageFilter.GaussianBlur(4 * s))
        big = Image.alpha_composite(big, sh)
        d = ImageDraw.Draw(big)
        d.rounded_rectangle([x0, y0, x1, y1], radius=13 * s, fill=INK + (232,), outline=(255, 255, 255, 46),
                            width=int(1.2 * s))
        cx, cy = x0 + 13 * s, (y0 + y1) / 2
        d.ellipse([cx - 6 * s, cy - 6 * s, cx + 6 * s, cy + 6 * s], fill=BLUE + (90,))
        d.ellipse([cx - 3.4 * s, cy - 3.4 * s, cx + 3.4 * s, cy + 3.4 * s], fill=SKY + (255,))
        d.text((x0 + 24 * s, cy), label, font=font, fill=(255, 255, 255, 255), anchor="lm")
    return big.resize((W, H), Image.LANCZOS)


# ------------------------------------------------------------------ overlay process
def _run():
    import ctypes
    from ctypes import wintypes
    import tkinter as tk

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", PORT))
    except OSError:
        return
    sock.setblocking(False)

    u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.geometry("%dx%d+-3000+-3000" % (W, H))
    root.update_idletasks()
    hwnd = u32.GetParent(root.winfo_id()) or root.winfo_id()
    ex = u32.GetWindowLongW(hwnd, -20)
    ex |= 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000 | 0x00000008   # LAYERED|TRANSPARENT|TOOLWINDOW|NOACTIVATE|TOPMOST
    u32.SetWindowLongW(hwnd, -20, ex)

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("fmt", ctypes.c_ubyte)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    vp = ctypes.c_void_p
    g32.CreateDIBSection.restype = vp
    g32.CreateDIBSection.argtypes = [vp, vp, wintypes.UINT, ctypes.POINTER(vp), vp, wintypes.DWORD]
    g32.CreateCompatibleDC.restype = vp
    g32.CreateCompatibleDC.argtypes = [vp]
    g32.SelectObject.argtypes = [vp, vp]
    g32.SelectObject.restype = vp
    g32.DeleteObject.argtypes = [vp]
    g32.DeleteDC.argtypes = [vp]
    u32.GetDC.restype = vp
    u32.GetDC.argtypes = [vp]
    u32.UpdateLayeredWindow.argtypes = [wintypes.HWND, vp, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
                                        vp, ctypes.POINTER(wintypes.POINT), wintypes.DWORD,
                                        ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]

    sdc = u32.GetDC(None)
    surf = {}            # frame key -> (memory DC, bitmap): rendered once, reused; moving is just a new position

    def surface(key, img):
        if key in surf:
            return surf[key][0]
        from PIL import Image, ImageChops
        r, g, b, a = img.split()
        r, g, b = (ImageChops.multiply(c, a) for c in (r, g, b))
        data = Image.merge("RGBA", (b, g, r, a)).tobytes()
        if len(surf) > 48:
            for m2, b2 in surf.values():
                g32.DeleteObject(b2)
                g32.DeleteDC(m2)
            surf.clear()
        mdc = g32.CreateCompatibleDC(sdc)
        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), W, -H, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = vp()
        hbmp = g32.CreateDIBSection(mdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        ctypes.memmove(bits, data, len(data))
        g32.SelectObject(mdc, hbmp)
        surf[key] = (mdc, hbmp)
        return mdc

    bf = BLENDFUNCTION(0, 0, 255, 1)
    size = wintypes.SIZE(W, H)
    zero = wintypes.POINT(0, 0)
    frames = {}

    def frame(label, ripple):
        key = (label, ripple)
        if key not in frames:
            if len(frames) > 48:
                frames.clear()
            frames[key] = _render(label, ripple)
        return key, frames[key]

    def put(key, img, x, y, alpha):
        mdc = surface(key, img)
        bf.alpha = max(0, min(255, int(alpha)))
        u32.UpdateLayeredWindow(hwnd, sdc, ctypes.byref(wintypes.POINT(int(x), int(y))), ctypes.byref(size),
                                mdc, ctypes.byref(zero), 0, ctypes.byref(bf), 2)

    pt = wintypes.POINT()
    u32.GetCursorPos(ctypes.byref(pt))
    st = {"x": float(pt.x), "y": float(pt.y), "fx": float(pt.x), "fy": float(pt.y), "tx": float(pt.x),
          "ty": float(pt.y), "t0": 0.0, "dur": 0.16, "label": "", "click_at": None, "ripple_t": -9.0, "last": 0.0,
          "born": time.time(), "shown": False, "fade": 0.0, "drawn": None, "quit": False}

    for lbl in ("", "Tenketsu One"):            # warm the cache so the first appearance is instant
        frame(lbl, None)

    def step():
        now = time.time()
        while True:
            try:
                data, _ = sock.recvfrom(2048)
            except (BlockingIOError, OSError):
                break
            try:
                m = json.loads(data.decode())
            except Exception:
                continue
            t = m.get("t")
            if t == "hide":
                st["last"] = 0.0
                continue
            st["last"] = now
            if "label" in m:
                st["label"] = m["label"] or ""
            if t == "goto":
                if st["fade"] < .05:                 # (re)appearing: start from the person's mouse
                    u32.GetCursorPos(ctypes.byref(pt))
                    st["x"], st["y"] = float(pt.x), float(pt.y)
                st["fx"], st["fy"] = st["x"], st["y"]
                st["tx"], st["ty"] = float(m["x"]), float(m["y"])
                st["t0"], st["dur"] = now, max(0.04, m.get("ms", 160) / 1000.0)
                st["click_at"] = (st["t0"] + st["dur"]) if m.get("click") else None
            elif t == "click":
                st["ripple_t"] = now
        p = min(1.0, (now - st["t0"]) / st["dur"]) if st["dur"] else 1.0
        e = 1 - (1 - p) ** 3                         # ease-out glide
        st["x"] = st["fx"] + (st["tx"] - st["fx"]) * e
        st["y"] = st["fy"] + (st["ty"] - st["fy"]) * e
        if st["click_at"] and now >= st["click_at"]:
            st["ripple_t"], st["click_at"] = now, None
        active = now - st["last"] < 2.2
        st["fade"] = min(1.0, st["fade"] + 0.3) if active else max(0.0, st["fade"] - 0.07)
        if st["fade"] > 0 and not st["shown"]:
            u32.ShowWindow(hwnd, 8)
            st["shown"] = True
        if st["fade"] <= 0 and st["shown"]:
            u32.ShowWindow(hwnd, 0)
            st["shown"] = False
        if st["shown"]:
            rt = now - st["ripple_t"]
            ripple = round(rt / 0.5 * 10) / 10 if rt < 0.5 else None
            key, img = frame(st["label"], ripple)
            want = (key, int(st["x"]), int(st["y"]), round(st["fade"], 2))
            if want != st["drawn"]:
                put(key, img, st["x"] - HX, st["y"] - HY, 255 * st["fade"])
                st["drawn"] = want
        if not st["shown"] and now - max(st["last"], st["born"]) > 600:
            st["quit"] = True

    def tick():
        try:
            step()
        except Exception:
            pass
        if st["quit"]:
            root.destroy()
            return
        root.after(8 if st["shown"] else 50, tick)

    root.after(10, tick)
    root.mainloop()


if __name__ == "__main__":
    if "--run" in sys.argv:
        _run()
    elif "--demo" in sys.argv:            # visual check only: the ghost cursor moves, nothing is clicked
        for lbl, (x, y) in [("Opening Calculator", (420, 320)), ("Pressing 7", (760, 520)),
                            ("Pressing Multiply by", (980, 430)), ("Pressing Equals", (900, 700))]:
            press(x, y, lbl)
            time.sleep(0.7)
        time.sleep(2.6)
