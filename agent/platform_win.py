"""Standalone Windows layer for the open-source build (inside Tenketsu One these come from its own modules).

Provides exactly what fastagent.py needs, under the same names Tenketsu One uses, so the agent code is identical:
  ocr(image)                 local text + boxes via Windows.Media.Ocr (nothing uploaded)
  _vision(image, prompt)     ask a free vision model (NVIDIA VL or Gemini) about a screenshot
  act({"action": "key"|"type", ...})   keyboard: shortcuts and Unicode typing (SendInput)
  _setup/_park_glide/_agent_glide/click_px   real mouse: fast ease-out glide + click (ghost cursor rides along)
"""
import base64
import ctypes
import io
import json
import os
import time
import urllib.request
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
u32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        u32.SetProcessDPIAware()
    except Exception:
        pass


def env(name, default=""):
    v = os.environ.get(name)
    if v:
        return v
    for p in (os.path.join(HERE, ".env"), os.path.join(HERE, "..", ".env")):
        if os.path.exists(p):
            for line in open(p, encoding="utf-8", errors="ignore"):
                if line.strip().startswith(name + "="):
                    return line.split("=", 1)[1].strip().strip('"')
    return default


# ---------------------------------------------------------------- OCR (local)
def ocr(image):
    """[{text, rect:[l,t,r,b]}] text lines in a PIL image, grouped so menu bars split into separate buttons."""
    import asyncio
    from PIL import Image
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
    from winrt.windows.storage.streams import DataWriter
    im = image.convert("RGBA")
    scale = 1.0
    if im.width < 1600:
        scale = 2.0
        im = im.resize((im.width * 2, im.height * 2))
    r, g, b, a = im.split()
    bgra = Image.merge("RGBA", (b, g, r, a)).tobytes()
    dw = DataWriter()
    dw.write_bytes(bgra)
    bmp = SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.BGRA8, im.width, im.height,
                                                 BitmapAlphaMode.PREMULTIPLIED)
    eng = OcrEngine.try_create_from_user_profile_languages()

    async def go():
        return await eng.recognize_async(bmp)
    res = asyncio.run(go())
    groups = []
    for line in res.lines:
        words = list(line.words)
        if not words:
            continue
        grp = [words[0]]
        for w in words[1:]:
            prev = grp[-1].bounding_rect
            if w.bounding_rect.x - (prev.x + prev.width) > 1.2 * prev.height:
                groups.append(grp)
                grp = [w]
            else:
                grp.append(w)
        groups.append(grp)
    out = []
    for grp in groups:
        rs = [w.bounding_rect for w in grp]
        l, t = min(x.x for x in rs), min(x.y for x in rs)
        rr, bb = max(x.x + x.width for x in rs), max(x.y + x.height for x in rs)
        out.append({"text": " ".join(w.text for w in grp).strip(),
                    "rect": [int(l / scale), int(t / scale), int(rr / scale), int(bb / scale)]})
    return out


# ---------------------------------------------------------------- vision (fallback only)
def _b64(im, q=70):
    b = io.BytesIO()
    im.convert("RGB").save(b, "JPEG", quality=q)
    return base64.b64encode(b.getvalue()).decode()


def _post(url, key, body, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "tenketsu-hindsight-agent"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _vision(image, prompt, tokens=300):
    """(text, label). NVIDIA Nemotron VL (free key) first, then Gemini Flash."""
    content = [{"type": "text", "text": prompt},
               {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _b64(image)}}]
    for name, url, key, model in (
            ("NVIDIA", "https://integrate.api.nvidia.com/v1/chat/completions", env("NVIDIA_API_KEY"),
             "nvidia/nemotron-3.5-super-vl-120b-a12b"),
            ("Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", env("GEMINI_API_KEY"),
             "gemini-flash-lite-latest")):
        if not key:
            continue
        try:
            j = _post(url, key, {"model": model, "messages": [{"role": "user", "content": content}],
                                 "max_tokens": tokens, "temperature": 0.1})
            return j["choices"][0]["message"]["content"] or "", name + " · " + model
        except Exception:
            continue
    return "", "no vision key"


# ---------------------------------------------------------------- keyboard
class _KI(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _MI(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("ki", _KI), ("mi", _MI), ("pad", ctypes.c_byte * 32)]


class _IN(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _send(*inputs):
    arr = (_IN * len(inputs))(*inputs)
    u32.SendInput(len(inputs), arr, ctypes.sizeof(_IN))


def _vk(vk, up=False):
    return _IN(1, _U(ki=_KI(vk, 0, 2 if up else 0, 0, 0)))


VK = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "enter": 0x0D, "return": 0x0D,
      "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "up": 0x26,
      "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22}
VK.update({"f%d" % i: 0x6F + i for i in range(1, 13)})


def key(combo):
    parts = [p.strip().lower() for p in combo.replace("-", "+").split("+") if p.strip()]
    vks = [VK.get(p) or (ord(p.upper()) if len(p) == 1 else None) for p in parts]
    if None in vks:
        return {"ok": False, "error": "unknown key in %r" % combo}
    _send(*[_vk(v) for v in vks])
    time.sleep(0.02)
    _send(*[_vk(v, True) for v in reversed(vks)])
    return {"ok": True}


def type_text(text):
    for ch in text:
        c = ord(ch)
        _send(_IN(1, _U(ki=_KI(0, c, 4, 0, 0))), _IN(1, _U(ki=_KI(0, c, 4 | 2, 0, 0))))   # KEYEVENTF_UNICODE
        time.sleep(0.004)
    return {"ok": True}


def act(d):
    a = d.get("action")
    if a == "key":
        return key(str(d.get("keys", "")))
    if a == "type":
        return type_text(str(d.get("text", "")))
    return {"ok": False, "error": "unsupported action %r" % a}


# ---------------------------------------------------------------- mouse
def _setup():
    return True


def _park_glide():
    pass


def _get_pos():
    p = wintypes.POINT()
    u32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def _agent_glide(x, y, ms=120):
    try:
        import agent_cursor
        agent_cursor.goto(x, y, ms=ms)
    except Exception:
        pass
    sx, sy = _get_pos()
    steps = max(4, min(14, int((abs(x - sx) + abs(y - sy)) / 40)))
    for i in range(1, steps):
        e = 1 - (1 - i / steps) ** 3
        u32.SetCursorPos(int(sx + (x - sx) * e), int(sy + (y - sy) * e))
        time.sleep(ms / 1000.0 / steps)
    u32.SetCursorPos(int(x), int(y))


def click_px(x, y):
    u32.SetCursorPos(int(x), int(y))
    time.sleep(0.03)
    _send(_IN(0, _U(mi=_MI(0, 0, 0, 0x0002, 0, 0))))      # left down
    time.sleep(0.02)
    _send(_IN(0, _U(mi=_MI(0, 0, 0, 0x0004, 0, 0))))      # left up
    try:
        import agent_cursor
        agent_cursor.clicked()
    except Exception:
        pass
    return True
