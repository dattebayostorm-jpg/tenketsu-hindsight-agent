"""Tenketsu FAST AGENT (17 Dec 2026): any app, no pre-learning, no mouse, seconds.

    1. Hindsight replay   - did this exact task in this app before? replay the steps, zero AI.
    2. Live controls      - read the app's controls through Windows UI Automation (in parallel with step 1).
    3. Groq plans         - ~1 s, text only, from the live control list (+ past lessons from Hindsight).
    4. UIA executes       - Invoke / Toggle / Select / Expand / set text: no mouse, no screenshots.
    5. Screen changed?    - a menu or new page appeared and the next control isn't there: re-read the controls and
                            re-plan only the rest (max 3 times).
    6. Remember           - the steps, the time and any failure go back to Hindsight.
Apps that draw their own UI (Blender, games) expose almost no controls -> fall back to actionmap (OCR map + mouse).

The blue ghost cursor (agent_cursor.py) glides to every control it presses so you can see what it did.
"""
import json
import os
import re
import threading
import time

import ghosthands

PLAN = (
    "You operate the Windows app window \"{title}\" through its accessibility controls, by NAME. No mouse.\n"
    "Controls on screen right now (name | role):\n{ctl}\n\n"
    "{done}"
    "Goal: {goal}\n\n"
    "Reply ONLY with a JSON array of steps. Step forms:\n"
    "  {{\"op\": \"press\", \"name\": \"exact control name\"}}   (also: toggle, select, expand)\n"
    "  {{\"op\": \"set\", \"name\": \"exact field name\", \"text\": \"...\"}}   (replace a field's text)\n"
    "  {{\"op\": \"append\", \"role\": \"Document\" or \"Edit\", \"text\": \"...\"}}   (type into the main text area)\n"
    "  {{\"key\": \"enter\"}}   (a keyboard key or shortcut, only when no control does it)\n"
    "  {{\"type\": \"text\"}}   (type into whatever has focus; in spreadsheets \\t = next cell, \\n = next row, "
    "e.g. \"Item\\tCost\\nRent\\t1200\\n\" fills two rows; start formulas with =)\n"
    "If the control you need is an ICON with no name in the list (a gear, a hamburger menu, the window's top-left "
    "system icon...), use {{\"op\": \"click_icon\", \"what\": \"short description of the icon and where it is\"}}.\n"
    "Items with role ScreenText were read off the screen (the app has no accessible button there): press them with "
    "{{\"op\": \"press\", \"name\": \"exact text\", \"role\": \"ScreenText\"}}.\n"
    "Use only names from the list. If the goal needs a control that will only appear after a click (a menu, a new "
    "page), plan up to and including that click; you will be shown the new screen next. "
    "Use the FEWEST steps that reach the goal and STOP as soon as it is reached: do not do extra things the goal "
    "didn't ask for. If the goal is already done on this screen, reply []. "
    "Never press anything that deletes, sends, pays, closes, signs out or submits.{memory}")

_LOG = []


def _now_ms(t0):
    return int((time.time() - t0) * 1000)


def _app_key(w, app_match):
    """Stable app name for memory tags: the part after the last ' - ' in the title (e.g. 'Notepad')."""
    t = (w.Name or app_match or "").strip()
    return (t.rsplit(" - ", 1)[-1] or app_match).strip()[:40] or app_match


def _relevant(rows, goal, keep=110):
    """Big apps (Excel's ribbon) expose hundreds of controls: keep the ones that share words with the goal,
    plus tabs, fields and menus, so the prompt is small, cheap and the plan is sharper."""
    if not goal or len(rows) <= keep:
        return rows
    words = {x for x in re.findall(r"[a-z0-9]+", goal.lower()) if len(x) > 2}

    def score(r):
        name, _, role = r.rpartition(" | ")
        nw = set(re.findall(r"[a-z0-9]+", name.lower()))
        sc = 3 * len(nw & words)
        if role in ("TabItem", "Edit", "ComboBox", "MenuItem", "ListItem", "Document"):
            sc += 1
        return sc
    ranked = sorted(range(len(rows)), key=lambda i: (-score(rows[i]), i))[:keep]
    return [rows[i] for i in sorted(ranked)]


def _ctl_text(ctrls, scr=None, goal=""):
    seen, rows = set(), []
    uia_names = {(i["name"] or "").lower() for i, _ in ctrls}
    extra = [("%s | %s" % (e["name"][:50], SCREEN_ROLE)) for k, e in (scr or {}).items()
             if k not in uia_names and not any(k in u or u in k for u in uia_names if len(u) > 6)]
    for i, _ in ctrls:
        n = i["name"] or ""
        k = (n, i["role"])
        if not n or k in seen:
            continue
        seen.add(k)
        rows.append("%s | %s" % (n[:60], i["role"]))
    n_uia = len(rows)
    rows = _relevant(rows, goal) + _relevant(extra, goal, keep=60)   # small prompt = fast + under rate limits
    return "\n".join(rows)[:4500], n_uia, len(rows)


def _brain(prompt, strong=False):
    import fastbrain
    txt, label = fastbrain.complete(prompt, max_tokens=900 if strong else 700, strong=strong)
    m = re.search(r"\[.*\]", txt or "", re.S)
    try:
        steps = json.loads(m.group(0)) if m else []
    except Exception:
        steps = []
    out = []
    for st in steps:                                   # the AI sometimes mixes step formats: normalise them
        if not isinstance(st, dict):
            continue
        nm = st.get("name")
        if isinstance(nm, str) and " | " in nm:          # the AI copied "Name | Role" from the list
            nm, _, rl = nm.partition(" | ")
            st = dict(st, name=nm.strip())
            if not st.get("role") and rl.strip():
                st["role"] = rl.strip()
        if "text" in st and "op" not in st and "type" not in st and "key" not in st:
            st = {"type": st["text"]}
        if st.get("type") in ("text", "keyboard") and "op" not in st:
            if not st.get("text"):
                continue                               # {"type": "text"} with nothing to type
            st = {"type": st["text"]}
        out.append(st)
    return out, label


def _ghost(w, ctrls, st):
    """Move the blue ghost cursor onto the control this step will press (visual only)."""
    try:
        import agent_cursor
        name, role = st.get("name", ""), st.get("role", "")
        c = ghosthands._match(ctrls, name, role)
        if c is None:
            return
        r = c.BoundingRectangle
        if r.right <= r.left:
            return
        op = st.get("op", "press")
        lbl = {"set": "Typing", "append": "Typing"}.get(op, op.capitalize() + "ing") + " " + (name or role)
        if op in ("set", "append") and st.get("text"):
            lbl = "Typing " + st["text"][:22]
        agent_cursor.press((r.left + r.right) // 2, (r.top + r.bottom) // 2, lbl[:40], ms=110)
        time.sleep(0.08)
    except Exception:
        pass


def _key(w, keys):
    import platform_win as live_screen
    try:
        w.SetActive()
        time.sleep(0.05)
    except Exception:
        pass
    try:
        import agent_cursor
        agent_cursor.say("Pressing " + keys)
    except Exception:
        pass
    return live_screen.act({"action": "key", "keys": keys})


# ---------------- vision fallback: icon-only buttons (no UIA name, no text) -> one look, then remembered
VISION_PROMPT = ("This is a screenshot of one app window ({w}x{h} px). Find: {what}.\n"
                 "Reply ONLY with JSON {{\"x\": <0-1000>, \"y\": <0-1000>, \"found\": true}} giving the CENTER of it as a "
                 "fraction of the image width/height times 1000, or {{\"found\": false}} if it is not visible.")


def _vision_find(w, what):
    """Ask the free vision model (NVIDIA VL) where an icon is. Returns absolute (x, y) or None."""
    import platform_win as actionmap
    L, T, R, B = _win_rect(w)
    im = _window_pixels(w, L, T, R, B)
    if im is None:
        return None, None
    W, H = im.size
    small = im if W <= 1400 else im.resize((1400, int(H * 1400 / W)))
    txt, _ = actionmap._vision(small, VISION_PROMPT.format(w=small.width, h=small.height, what=what), tokens=200)
    m = re.search(r"\{.*?\}", txt or "", re.S)
    try:
        j = json.loads(m.group(0)) if m else {}
    except Exception:
        j = {}
    if not j.get("found") or j.get("x") is None:
        return None, None
    rx, ry = max(0.0, min(1.0, float(j["x"]) / 1000)), max(0.0, min(1.0, float(j["y"]) / 1000))
    return (int(L + rx * W), int(T + ry * H)), [round(rx, 4), round(ry, 4)]


def _click_icon(w, st):
    """click_icon step: replay a remembered spot (no AI) or look once with vision, then click and check it changed."""
    import delta_vision
    L, T, R, B = _win_rect(w)
    xy, rel, how = None, st.get("rel"), "vision"
    if rel:
        xy, how = (int(L + rel[0] * (R - L)), int(T + rel[1] * (B - T))), "icon-memory"
    else:
        xy, rel = _vision_find(w, st.get("what", st.get("name", "")))
    if not xy:
        return {"ok": False, "error": "couldn't find the icon: %s" % st.get("what", "")}
    before, _ = delta_vision.frame(w)
    r = _screen_click(w, {"name": st.get("what", "icon")[:30], "x": xy[0], "y": xy[1]})
    if not r.get("ok"):
        return r
    chk = delta_vision.wait_settle(w, before=before, timeout=1.5)
    st["rel"] = rel                                   # remembered: the replay clicks here with no vision call
    return {"ok": True, "how": how, "changed": chk["changed"], "settle_ms": chk["ms"]}


def _exact_uia(ctrls, name):
    n = str(name or "").strip().lower()
    return any((i["name"] or "").lower() == n or (i["aid"] or "").lower() == n for i, _ in ctrls)


def _type_fallback(w, ctrls, st, scr=None):
    """The field won't take text through UIA (Chromium/Electron/custom UIs): focus it, then type with the keyboard."""
    import platform_win as live_screen
    c = ghosthands._match(ctrls, st.get("name", ""), st.get("role", ""))
    focused = False
    try:
        w.SetActive()
    except Exception:
        pass
    if c is not None:
        try:
            c.SetFocus()
            focused = True
        except Exception:
            focused = False
    if not focused:
        el = _lookup_screen(scr or _screen_elements(w), st.get("name", ""))
        if el:
            _screen_click(w, el)
            focused = True
    if not focused:
        return {"ok": False, "error": "couldn't put the cursor in '%s'" % st.get("name", "")}
    time.sleep(0.05)
    if st.get("op") == "set":
        live_screen.act({"action": "key", "keys": "ctrl+a"})
    r = live_screen.act({"action": "type", "text": st["text"]})
    return {"ok": bool(r.get("ok")), "how": "keyboard", **({"error": r.get("error")} if not r.get("ok") else {})}


def _type(w, text):
    """Keyboard typing into the focused app; tab / newline become real Tab / Enter key presses."""
    import platform_win as live_screen
    if not _front(w):
        return {"ok": False, "error": "couldn't bring the app to the front to type"}
    try:
        import agent_cursor
        agent_cursor.say(("Typing " + text.replace("\t", " ").replace("\n", " "))[:40])
    except Exception:
        pass
    for part in re.split(r"(\t|\n)", text):
        if part == "\t":
            live_screen.act({"action": "key", "keys": "tab"})
        elif part == "\n":
            live_screen.act({"action": "key", "keys": "enter"})
        elif part:
            r = live_screen.act({"action": "type", "text": part})
            if not r.get("ok"):
                return r
        time.sleep(0.02)
    return {"ok": True, "how": "keyboard"}


def _settle(w, timeout=2.5):
    """Keyboard input lands wherever focus is: wait until the app has finished changing (new document, dialog)."""
    try:
        import delta_vision
        delta_vision.wait_settle(w, timeout=timeout, quiet=0.25)
    except Exception:
        time.sleep(0.4)


def _step(w, ctrls, st, scr=None):
    if "key" in st:
        _settle(w, 1.5)
        return _key(w, str(st["key"]))
    if "type" in st and "op" not in st:
        txt = st.get("text") if st.get("type") in ("text", "keyboard") and st.get("text") else st["type"]
        _settle(w)
        return _type(w, str(txt))
    if "wait" in st:
        time.sleep(max(0, min(2, float(st["wait"]))))
        return {"ok": True}
    op, name = st.get("op", "press"), st.get("name", "")
    if re.fullmatch(r"(window )?system( menu| menu ?bar)?", str(name or st.get("what", "")).strip(), re.I):
        return _key(w, "alt+space")                   # the window menu has no position in modern apps: shortcut
    if op == "click_icon":
        return _click_icon(w, st)
    on_screen = op in ("press", "select", "expand", "toggle") and (
        st.get("role") == SCREEN_ROLE or (scr and not _exact_uia(ctrls, name) and _lookup_screen(scr, name)))
    if on_screen:
        el = _lookup_screen(scr or _screen_elements(w), name)
        if el is None:                                  # moved / new screen: read it again once
            el = _lookup_screen(_screen_elements(w), name)
        if el is None:
            return {"ok": False, "error": "no control '%s' on screen" % name}
        return _screen_click(w, el)
    _ghost(w, ctrls, st)
    r = ghosthands.do(w, name, op, st.get("text", ""), st.get("role", ""), keep_focus=False)
    if not r.get("ok") and op in ("set", "append") and st.get("text"):
        r = _type_fallback(w, ctrls, st, scr)
    if not r.get("ok") and op in ("press", "select", "expand", "toggle") and "can't be pressed" in str(r.get("error", "")):
        el = _lookup_screen(scr or _screen_elements(w), name)    # exposed but not pressable -> click it
        if el:
            return _screen_click(w, el)
        c = ghosthands._match(ctrls, name, st.get("role", ""))   # UIA knows WHERE it is: click its centre
        try:
            rr = c.BoundingRectangle if c is not None else None
            if rr is not None and rr.right > rr.left:
                L, T, R, B = _win_rect(w)
                cx, cy = (rr.left + rr.right) // 2, (rr.top + rr.bottom) // 2
                st2 = dict(st, op="click_icon", what=name, rel=[round((cx - L) / max(1, R - L), 4),
                                                                 round((cy - T) / max(1, B - T), 4)])
                r2 = _click_icon(w, st2)
                if r2.get("ok"):
                    st.update(op="click_icon", what=name, rel=st2["rel"])
                    return r2
        except Exception:
            pass
        return _click_icon(w, dict(st, op="click_icon", what=name + " (" + st.get("role", "button") + ")"))
    return r


# ---------------- screen-text path: apps with few/no UIA controls (Blender, games, custom UIs)
SCREEN_ROLE = "ScreenText"
_NEVER = re.compile(r"^(close|minimi[sz]e|maximi[sz]e|restore|quit|exit|x)$", re.I)


def _win_rect(w):
    r = w.BoundingRectangle
    return int(r.left), int(r.top), int(r.right), int(r.bottom)


def _front(w):
    """Bring the app to the front and confirm it really is the foreground window."""
    import ctypes
    h = int(w.NativeWindowHandle or 0)
    u = ctypes.windll.user32
    if h and u.GetForegroundWindow() == h:
        return True
    try:
        w.SetActive()
    except Exception:
        pass
    if h and u.GetForegroundWindow() != h:
        # Windows blocks focus-stealing from background processes: tap Alt (unlocks SetForegroundWindow) and
        # attach to the current foreground thread, then bring ours forward.
        k = ctypes.windll.kernel32
        fg = u.GetForegroundWindow()
        t_fg = u.GetWindowThreadProcessId(fg, None)
        t_me = k.GetCurrentThreadId()
        u.keybd_event(0x12, 0, 0, 0); u.keybd_event(0x12, 0, 2, 0)          # Alt down/up
        u.AttachThreadInput(t_me, t_fg, True)
        try:
            if u.IsIconic(h):
                u.ShowWindow(h, 9)
            u.BringWindowToTop(h)
            u.SetForegroundWindow(h)
        finally:
            u.AttachThreadInput(t_me, t_fg, False)
    for _ in range(15):
        if h and u.GetForegroundWindow() == h:
            return True
        time.sleep(0.03)
    return bool(h) and u.GetForegroundWindow() == h


def _window_pixels(w, L, T, R, B):
    """The app's OWN pixels (PrintWindow, full content), never whatever window happens to sit on top of it."""
    import ctypes
    from PIL import Image
    h = int(w.NativeWindowHandle or 0)
    W, H = R - L, B - T
    if h:
        u, g = ctypes.windll.user32, ctypes.windll.gdi32
        vp = ctypes.c_void_p
        u.GetWindowDC.restype = vp; u.GetWindowDC.argtypes = [vp]
        g.CreateCompatibleDC.restype = vp; g.CreateCompatibleDC.argtypes = [vp]
        g.CreateCompatibleBitmap.restype = vp; g.CreateCompatibleBitmap.argtypes = [vp, ctypes.c_int, ctypes.c_int]
        g.SelectObject.restype = vp; g.SelectObject.argtypes = [vp, vp]
        g.DeleteObject.argtypes = [vp]; g.DeleteDC.argtypes = [vp]; u.ReleaseDC.argtypes = [vp, vp]
        u.PrintWindow.argtypes = [vp, vp, ctypes.c_uint]
        g.GetDIBits.argtypes = [vp, vp, ctypes.c_uint, ctypes.c_uint, vp, vp, ctypes.c_uint]
        wdc = u.GetWindowDC(h); mdc = g.CreateCompatibleDC(wdc); bmp = g.CreateCompatibleBitmap(wdc, W, H)
        g.SelectObject(mdc, bmp)
        ok = u.PrintWindow(h, mdc, 2)                      # PW_RENDERFULLCONTENT: works for Chromium/Electron too
        bi = (ctypes.c_uint32 * 10)(40, W, (-H) & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(W * H * 4)
        got = g.GetDIBits(mdc, bmp, 0, H, buf, bi, 0)
        g.DeleteObject(bmp); g.DeleteDC(mdc); u.ReleaseDC(h, wdc)
        if ok and got:
            im = Image.frombuffer("RGBA", (W, H), buf, "raw", "BGRA", 0, 1).convert("RGB")
            if im.getbbox() and im.convert("L").getextrema()[1] > 10:      # not an all-black capture
                return im
    if not _front(w):
        return None
    from PIL import ImageGrab
    return ImageGrab.grab(bbox=(L, T, R, B), all_screens=True)


def _screen_elements(w):
    """Every visible text label in the window via LOCAL OCR (Windows.Media.Ocr, ~0.3 s, no AI, nothing uploaded).
    Returns {lower_name: {"name", "x", "y"}} in absolute screen pixels."""
    import platform_win as actionmap
    L, T, R, B = _win_rect(w)
    if R - L < 20 or B - T < 20:
        return {}
    shot = _window_pixels(w, L, T, R, B)
    if shot is None:
        return {}
    out = {}
    for ln in actionmap.ocr(shot):
        t = ln["text"].strip(" .:|>")
        if not (2 <= len(t) <= 40) or _NEVER.match(t) or ghosthands.DANGER.search(t) or not re.search(r"[A-Za-z0-9]", t):
            continue
        l, tp, r, b = ln["rect"]
        k = t.lower()
        if k not in out:
            out[k] = {"name": t, "x": L + (l + r) // 2, "y": T + (tp + b) // 2}
    return out


def _screen_click(w, el, label=""):
    """Real mouse click on an OCR'd label: fast glide (70 ms), the ghost cursor rides along."""
    import platform_win as airmouse
    try:
        import guard
    except Exception:
        guard = None
    if not _front(w):          # never click unless the app itself is the window in front
        return {"ok": False, "error": "couldn't bring the app to the front, so I didn't click"}
    try:
        import agent_cursor
        agent_cursor.say(("Clicking " + el["name"])[:40])
    except Exception:
        pass
    airmouse._setup(); airmouse._park_glide()
    airmouse._agent_glide(el["x"], el["y"], ms=70)
    airmouse.click_px(el["x"], el["y"])
    if guard:
        guard.mark_ours()
    return {"ok": True, "how": "screen-click", "x": el["x"], "y": el["y"]}


def _lookup_screen(scr, name):
    n = str(name or "").strip().lower()
    if n in scr:
        return scr[n]
    import difflib
    close = difflib.get_close_matches(n, list(scr), n=1, cutoff=0.8)
    return scr[close[0]] if close else None


BROWSERS = ("chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc")


def find_app_window(match):
    """The REAL app's window: prefer a window whose process name matches (spotify.exe for 'Spotify'), then a
    title ending in ' - <app>' / equal to it; browser windows only when the person asked for a browser."""
    import uiautomation as auto
    try:
        import psutil
    except Exception:
        psutil = None
    m = str(match or "").strip().lower()
    want_browser = any(b in m for b in BROWSERS + ("browser", "edge", "web"))
    best, best_score = None, -1
    for w in auto.GetRootControl().GetChildren():
        try:
            title = (w.Name or "").strip()
            if not title or w.IsOffscreen:
                continue
            exe = ""
            if psutil:
                try:
                    exe = psutil.Process(w.ProcessId).name().lower()
                except Exception:
                    exe = ""
            t = title.lower()
            is_browser = any(exe.startswith(b) for b in BROWSERS)
            penalty = 60 if (is_browser and not want_browser) else 0   # real apps first; a browser only if nothing else matches
            score = -1
            key = m.replace(" ", "")
            if exe and key and key in exe.replace(" ", ""):
                score = 100
            elif t == m or t.endswith(" - " + m) or t.startswith(m + " - "):
                score = 80
            elif m and m in t:
                score = 50
            if score >= 0:
                score -= penalty
                score = max(score, 0)
            if score > best_score:
                best, best_score = w, score
        except Exception:
            continue
    return best if best_score >= 0 else None


# learning mode: navigation only, enforced here (not just asked of the AI)
SAFE_BLOCK = re.compile(r"\b(save|sign ?in|log ?in|sign ?up|buy|purchase|install|download|upload|share|print|send|"
                        r"delete|remove|clear|reset|erase|new|create|add|record|camera|microphone|play|sync|update|"
                        r"turn (on|off)|enable|disable|allow|block|uninstall|restart|shut|submit|pay|subscribe|"
                        r"rename|move|copy|paste|cut|undo|redo|apply|ok|yes|accept|agree|connect|pair|forget)\b", re.I)
SAFE_KEYS = {"alt+space", "esc", "escape", "tab", "shift+tab", "up", "down", "left", "right", "home", "end", "pageup", "pagedown"}


def _safe_ok(st):
    if "wait" in st:
        return True
    if re.fullmatch(r"(window )?system( menu| menu ?bar)?", str(st.get("name", "")).strip(), re.I):
        return True
    if "key" in st:
        return str(st["key"]).strip().lower() in SAFE_KEYS
    if st.get("op", "press") not in ("press", "select", "expand", "click_icon"):
        return False                          # no typing, no toggles while learning
    return not SAFE_BLOCK.search(str(st.get("name", "")) + " " + str(st.get("what", "")))


def run(app_match, goal, max_replans=8, window=None, safe=False, preset=None, replay_steps=None):
    """Do `goal` in the open window whose title contains `app_match`. Returns timings + steps."""
    t0 = time.time()
    try:
        import guard
        guard.resume(); guard.start()
    except Exception:
        guard = None
    w = window if window is not None else find_app_window(app_match)
    if w is None:
        return {"ok": False, "error": "no open window matching '%s'" % app_match}
    app = _app_key(w, app_match)

    # 1 + 2 in parallel: memory recall and the live control scan
    box = {}

    def _mem():
        try:
            import hindsight_mem as hm
            box["mem"] = hm.task_memory(goal, app)
        except Exception:
            box["mem"] = (None, [])

    def _ocr():
        try:
            ts = time.time()
            box["scr"] = _screen_elements(w)
            box["ocr_ms"] = _now_ms(ts)
        except Exception:
            box["scr"] = None

    th = threading.Thread(target=_mem, daemon=True)
    th.start()
    th2 = threading.Thread(target=_ocr, daemon=True)   # read the screen too: catches anything drawn by hand
    th2.start()
    try:
        import agent_cursor
        r = w.BoundingRectangle
        agent_cursor.press((r.left + r.right) // 2, (r.top + r.bottom) // 2, "Thinking...", ms=180)
    except Exception:
        pass
    ctrls = ghosthands.controls(w, refresh=True, budget=2.0)
    scan_ms = _now_ms(t0)
    th.join(2.5)
    th2.join(2.0)
    replay, hints = box.get("mem") or (None, [])
    if replay_steps and not replay:          # the caller already found the exact replay: don't wait for it twice
        replay = list(replay_steps)
    mem_ms = _now_ms(t0)

    done, brains, plans, replayed = [], [], 0, False
    scr, ocr_ms = box.get("scr"), box.get("ocr_ms", 0)
    already = False
    if preset and not replay:                     # steps adapted from a similar past success (memory template)
        replay, replayed_from_template = None, True
        steps = list(preset)
        brains.append("memory-template")
    if replay:
        steps, replayed = list(replay), True
        if any(isinstance(x, dict) and x.get("role") == SCREEN_ROLE for x in steps):
            ts = time.time(); scr = _screen_elements(w); ocr_ms += _now_ms(ts)
        brains.append("hindsight-replay")
    elif not preset:
        steps = None
    plan_ms = 0
    while True:
        if steps is None:
            if plans > max_replans:
                break
            _, n_uia, _ = _ctl_text(ctrls)
            if n_uia < 15 and scr is None:   # app draws its own UI (or very little UIA): read the screen too
                ts = time.time()
                scr = _screen_elements(w)
                ocr_ms += _now_ms(ts)
            ctl, n_uia, n = _ctl_text(ctrls, scr, goal)
            if n < 2:
                return {"ok": False, "error": "nothing readable in this window (icons only): needs the vision path",
                        "seconds": round(time.time() - t0, 2)}
            did = ""
            if done:
                did = ("Already done (do NOT repeat): " + json.dumps([d["step"] for d in done if d["ok"]])[:1800] +
                       "\nLook at the controls now: if every part of the goal is finished, reply []. Otherwise plan "
                       "ONLY the remaining parts.\n\n")
            memory = ("\n\nPAST EXPERIENCE (Hindsight memory):\n" + "\n".join("- " + h for h in hints[:8])) if hints else ""
            tp = time.time()
            steps, label = _brain(PLAN.format(title=(w.Name or app)[:80], ctl=ctl, done=did, goal=goal, memory=memory),
                                  strong=len(goal) > 120 or goal.lower().count(" and ") >= 2)
            plan_ms += _now_ms(tp)
            plans += 1
            brains.append(label.split("·")[0].strip() if label else "?")
            if not steps:
                already = already or plans == 1     # the brain says the goal is already done on this screen
                break
        need_replan = False
        for st in steps[:40]:
            if guard and guard.check():
                done.append({"step": st, "ok": False, "error": "stopped by you"})
                steps = []
                break
            if safe and not _safe_ok(st):
                done.append({"step": st, "ok": False, "error": "blocked in learning mode (not navigation-only)"})
                steps = []
                break
            try:
                r = _step(w, ctrls, st, scr)
            except Exception as e:              # the window was rebuilt under us (COM error): find it again, retry once
                time.sleep(0.4)
                w = (window if window is not None else None) or find_app_window(app_match) or w
                ctrls = ghosthands.controls(w, refresh=True, budget=2.0)
                try:
                    r = _step(w, ctrls, st, scr)
                except Exception as e2:
                    r = {"ok": False, "error": "app window error: %s" % str(e2)[:120]}
            ok = bool(r.get("ok"))
            if not ok and "no control" in str(r.get("error", "")):
                # the screen changed (menu / new page): look again, then re-plan the rest
                time.sleep(0.15)
                ctrls = ghosthands.controls(w, refresh=True, budget=2.0)
                if scr is not None or st.get("role") == SCREEN_ROLE:
                    scr = _screen_elements(w)
                r = _step(w, ctrls, st, scr)
                ok = bool(r.get("ok"))
                if not ok:
                    need_replan = True
                    break
            if r.get("how") == "screen-click" and st.get("op") != "click_icon":
                st = dict(st, role=SCREEN_ROLE)        # remembered so a replay clicks it on screen again
            done.append({"step": st, "ok": ok, "how": r.get("how", ""), "ms": r.get("ms"),
                         **({"error": r.get("error")} if not ok else {})})
            if not ok:
                break
            if r.get("how") in ("screen-click", "vision", "icon-memory"):
                try:
                    import delta_vision
                    delta_vision.wait_settle(w, timeout=1.5)               # continue the moment the app is calm
                except Exception:
                    time.sleep(0.15)
                scr = None if scr is None else _screen_elements(w)       # the screen changed under the click
            elif st.get("op", "press") in ("press", "expand", "select", "toggle"):
                ctrls = ghosthands.controls(w, refresh=False)   # cached 8 s; refreshed on a miss above
        else:
            # plan finished; if it stopped at a click that opens something new, look again and continue
            last = steps[-1] if steps else {}
            if (not replayed and plans <= max_replans and (_multi_part(goal) or last.get("op") in ("press", "expand"))
                    and _goal_open(goal, done)):
                time.sleep(0.2)
                ctrls = ghosthands.controls(w, refresh=True, budget=2.0)
                scr = _screen_elements(w) if scr is not None else None
                steps = None
                continue
            break
        if need_replan and not replayed:
            steps = None
            continue
        if need_replan and replayed:            # the app changed since last time: plan fresh
            replayed, steps = False, None
            ctrls = ghosthands.controls(w, refresh=True, budget=2.0)
            continue
        break
    ok = (bool(done) and all(d["ok"] for d in done)) or (already and not done)
    secs = time.time() - t0
    try:
        import hindsight_mem as hm
        hm.bg(hm.remember_task, goal,
              [json.dumps(d["step"], ensure_ascii=False) + ("" if d["ok"] else "  <- FAILED: " + str(d.get("error")))
               for d in done], ok, secs, app=app, error=next((d.get("error", "") for d in done if not d["ok"]), ""),
              raw_steps=[d["step"] for d in done])
    except Exception:
        pass
    out = {"ok": ok, "app": app, "seconds": round(secs, 2), "scan_ms": scan_ms, "memory_ms": mem_ms,
           "plan_ms": plan_ms, "ocr_ms": ocr_ms, "plans": plans,
           "screen_clicks": sum(1 for d in done if d.get("how") == "screen-click"),
           "vision_looks": sum(1 for d in done if d.get("how") == "vision"), "replay": replayed, "brain": brains, "steps": len(done), "done": done}
    _LOG.append(out); del _LOG[:-50]
    return out


def _multi_part(goal):
    g = goal.lower()
    return any(w in g for w in (" and ", " then ", ", "))


def _goal_open(goal, done):
    """Heuristic: did the plan end on a navigation click (open/go to a page) rather than finishing the job?"""
    g = goal.lower()
    return any(w in g for w in (" then ", " and ", "type", "write", "set ", "turn ", "search")) and len(done) < 25


# ---------------- chat entry point: "open calculator and work out 25 times 4" -> the right app, opened if needed
COMMON = {"calculator": "calc.exe", "calc": "calc.exe", "notepad": "notepad.exe", "paint": "mspaint.exe",
          "file explorer": "explorer.exe", "explorer": "explorer.exe", "settings": "start ms-settings:",
          "task manager": None, "word": "start winword", "excel": "start excel", "powerpoint": "start powerpnt",
          "vs code": "code", "visual studio code": "code", "clock": "start ms-clock:", "photos": "start ms-photos:",
          "microsoft store": "start ms-windows-store:", "store": "start ms-windows-store:",
          "snipping tool": "start ms-screenclip:", "control panel": "control"}


def _pick_app(goal):
    """Which app does the goal mean? Longest app name found in the goal (installed apps + common ones)."""
    g = " " + goal.lower() + " "
    names = set(COMMON)
    try:
        import applearn
        names |= {l.lower() for _, l, _ in applearn.apps()}
    except Exception:
        pass
    hits = sorted((n for n in names if re.search(r"\b" + re.escape(n) + r"\b", g)), key=len, reverse=True)
    return hits[0] if hits else None


def _launch(app):
    import subprocess
    cmd = COMMON.get(app)
    if cmd:
        subprocess.Popen(cmd, shell=True)
    else:
        try:                                  # inside Tenketsu One: its installed-apps index can launch anything
            import applearn
            import dkvs
            entry = next((e for _, l, e in applearn.apps() if l.lower() == app), None)
            if entry is None:
                return False
            dkvs.launch_pc(entry)
        except ImportError:
            subprocess.Popen('start "" "%s"' % app, shell=True)
    t = time.time()
    while time.time() - t < 15:
        w = find_app_window(app)
        if w is not None:
            if os.environ.get("TK_MAXIMIZE"):     # demos / recordings: the app fills the screen
                try:
                    import ctypes
                    ctypes.windll.user32.ShowWindow(int(w.NativeWindowHandle), 3)
                except Exception:
                    pass
            time.sleep(0.8)
            return True
        time.sleep(0.3)
    return False


def do_goal(goal):
    """Chat/voice entry: pick the app, open it if needed, run the fast agent. Returns None if no app was named
    (the caller then uses the general desktop agent)."""
    app = _pick_app(goal)
    if not app:
        return None
    t0 = time.time()
    if find_app_window(app) is None and not _launch(app):
        return {"ok": False, "error": "couldn't open %s" % app}
    task = re.sub(r"^\s*(please\s+)?(open|launch|start)\s+(the\s+)?" + re.escape(app) + r"\s*(app)?\s*(and|,|then)?\s*",
                  "", goal, flags=re.I).strip() or goal
    big = len(task) > 120 or task.lower().count(" and ") + task.lower().count(", ") >= 3
    r = run_big(app, task) if big else run(app, task)
    r["app_opened_in_s"] = round(time.time() - t0 - (r.get("seconds") or 0), 2)
    return r


# ---------------- big tasks: split into small sub-tasks (each easy for a fast model), remember the whole job
SPLIT = ("Split this computer task into 3-6 ordered sub-tasks a person would do in the app \"{app}\". "
         "Keep every detail (names, numbers, formulas) inside the sub-task that needs it. Group all typing of one "
         "table into ONE sub-task (type it in one go, starting at the first cell). Do not add anything the task didn't "
         "ask for. Task: {goal}\nReply ONLY with a JSON array of strings.")


def split_goal(app, goal):
    import fastbrain
    txt, _ = fastbrain.complete(SPLIT.format(app=app, goal=goal), max_tokens=500)
    m = re.search(r"\[.*\]", txt or "", re.S)
    try:
        parts = [p.strip() for p in json.loads(m.group(0)) if isinstance(p, str) and p.strip()] if m else []
    except Exception:
        parts = []
    return parts or [goal]


ADAPT = ("A similar task was done successfully before in \"{app}\".\nPast task: {pgoal}\nSteps that worked (JSON): "
         "{psteps}\n\nNew task: {goal}\nReply ONLY with the JSON array of steps for the NEW task: keep the same "
         "structure and controls, change only the details (text, numbers, names) to match the new task.")


def run_big(app, goal):
    """Whole-job replay from memory if this exact big task was done before; else split -> run each part -> remember
    the whole job as one replay."""
    t0 = time.time()
    try:
        import hindsight_mem as hm
        rep, _ = hm.task_memory(goal, app)
    except Exception:
        rep = None
    if rep:
        r = run(app, goal, replay_steps=rep)   # exact replay from memory, no AI
        r["big"] = True
        return r
    try:                                     # learn from a SIMILAR past success: adapt its steps (one quick call)
        import hindsight_mem as hm
        sim = hm.similar_success(goal, _app_key(find_app_window(app), app) if find_app_window(app) else app)
    except Exception:
        sim = None
    if sim:
        try:
            import agent_cursor
            agent_cursor.say("Adapting a past success")
        except Exception:
            pass
        steps, label = _brain(ADAPT.format(app=app, pgoal=sim["goal"], psteps=json.dumps(sim["steps"])[:3000],
                                           goal=goal))
        if steps:
            r = run(app, goal, preset=steps)
            r.update(big=True, adapted_from=sim["goal"], adapt_brain=label)
            if r.get("ok"):
                return r
    parts = split_goal(app, goal)
    try:
        import agent_cursor
        agent_cursor.say("Plan: %d parts" % len(parts))
    except Exception:
        pass
    done, ok, plans, brains = [], True, 0, []
    for p in parts:
        r = run(app, p)
        if not r.get("ok"):                 # one retry: the screen has changed, a fresh look usually fixes it
            done += [d for d in r.get("done", []) if d.get("ok")]
            r = run(app, p)
        done += r.get("done", [])
        plans += r.get("plans") or 0
        brains += r.get("brain") or []
        if not r.get("ok"):
            ok = False
            break
    secs = time.time() - t0
    if ok and done:
        try:
            import hindsight_mem as hm
            hm.bg(hm.remember_task, goal, [json.dumps(d["step"], ensure_ascii=False) for d in done], True, secs,
                  app=_app_key(find_app_window(app), app) if find_app_window(app) else app,
                  raw_steps=[d["step"] for d in done])
        except Exception:
            pass
    return {"ok": ok, "app": app, "seconds": round(secs, 2), "replay": False, "parts": parts, "plans": plans,
            "brain": brains, "done": done, "big": True}
