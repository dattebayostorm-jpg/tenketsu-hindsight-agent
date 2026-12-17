"""
Tenketsu Action Map (15 Dec 2026): learn an app's buttons ONCE, then press them live by name, like a human, fast.

Why: screen agents (Skydive and co.) ask a big vision model "where is the button?" before EVERY click. Tenketsu learns
every button, menu and tab of an app once, checks each one in a feedback loop until it's sure, and saves the map.
After that a cheap brain plans by button NAMES and the hands click known positions on screen, visibly, one by one,
with no big-model thinking between clicks. The eyes (Live Screen) only confirm.

Learning (read-only: it hovers, it never clicks):
  1. Accessibility tree (UI Automation) where the app has one: exact names + rectangles.
  2. Vision pass for custom-drawn UIs (Blender, games, Adobe panels): a vision model lists the visible controls.
  3. FEEDBACK LOOP: every control is re-checked PASSES times. UIA controls: ask Windows what is under that point.
     Vision controls: hover there and look again at a zoomed crop (tooltips appear on hover in most pro apps).
     A control is kept only if it is confirmed in most passes; its position is the average of the confirmed passes.
     Controls that fail are re-located and retried, up to RETRIES rounds.
Positions are stored RELATIVE to the app window, so the map still works when the window moves or resizes.
"""
import base64
import difflib
import io
import json
import os
import re
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MAP_DIR = os.path.join(HERE, "action_maps")
_WARM = {"done": False}


def _warm_memory():
    """Open the Hindsight connection as soon as Action Map loads, so the first task doesn't pay for it."""
    if _WARM["done"]:
        return
    _WARM["done"] = True
    try:
        import hindsight_mem as hm
        hm.warm()
    except Exception:
        pass
PASSES = 3
RETRIES = 2
S = {"running": False, "stop": False, "app": "", "phase": "", "log": []}
_LOCK = threading.Lock()


def _log(msg):
    S["log"].append(time.strftime("%H:%M:%S ") + msg); del S["log"][:-200]
    print("  [ACTIONMAP] " + msg)


def _slug(app):
    return re.sub(r"[^a-z0-9]+", "-", str(app).lower()).strip("-")[:40] or "app"


def load(app):
    p = os.path.join(MAP_DIR, _slug(app) + ".json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return None


def save(m):
    os.makedirs(MAP_DIR, exist_ok=True)
    m["updated"] = time.time()
    p = os.path.join(MAP_DIR, _slug(m["app"]) + ".json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
    return p


def maps():
    if not os.path.isdir(MAP_DIR):
        return []
    out = []
    for fn in sorted(os.listdir(MAP_DIR)):
        if fn.endswith(".json"):
            try:
                m = json.load(open(os.path.join(MAP_DIR, fn), encoding="utf-8"))
                out.append({"app": m.get("app"), "controls": len(m.get("controls", {})),
                            "verified": sum(1 for c in m.get("controls", {}).values() if c.get("ok")),
                            "updated": m.get("updated")})
            except Exception:
                pass
    return out


# ---------------- windows ----------------
def find_window(match):
    """Top-level window whose title contains `match` (case-insensitive). Returns uiautomation control or None."""
    import uiautomation as auto
    match = str(match or "").lower()
    for w in auto.GetRootControl().GetChildren():
        try:
            if match and match in (w.Name or "").lower() and not w.IsOffscreen:
                return w
        except Exception:
            continue
    return None


def _rect(w):
    r = w.BoundingRectangle
    return int(r.left), int(r.top), int(r.right), int(r.bottom)


def _focus(w):
    try:
        w.SetActive(); time.sleep(0.3)
    except Exception:
        pass


def _grab(rect):
    from PIL import ImageGrab
    return ImageGrab.grab(bbox=rect, all_screens=True).convert("RGB")


def _b64(im, q=70):
    b = io.BytesIO(); im.save(b, "JPEG", quality=q)
    return base64.b64encode(b.getvalue()).decode()


def _vision(image, prompt, tokens=6000):
    import brain
    txt, label = brain.complete([{"role": "user", "content": prompt, "images": [_b64(image)]}],
                                model="cloud:nvidia", want_vision=True, temperature=0.1, max_tokens=tokens)
    return txt or "", label


def _json(txt):
    m = re.search(r"[\[{].*[\]}]", txt or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        pass
    # broken or cut-off JSON from a vision model: rescue every complete {...} object inside it
    items = []
    for o in re.findall(r"\{[^{}]*\}", m.group(0)):
        try:
            items.append(json.loads(o))
        except Exception:
            continue
    if items and m.group(0).lstrip().startswith("["):
        return items
    return items[0] if len(items) == 1 else (items or None)


# ---------------- local OCR (Windows' own engine: free, offline, ~50 ms) ----------------
def ocr(image):
    """[{text, rect:[l,t,r,b]}] lines of text in a PIL image, using Windows.Media.Ocr."""
    import asyncio
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
    from winrt.windows.storage.streams import DataWriter
    im = image.convert("RGBA")
    scale = 1.0
    if im.width < 1600:                               # OCR reads small UI text far better when upscaled
        scale = 2.0; im = im.resize((im.width * 2, im.height * 2))
    r, g, b, a = im.split(); bgra = __import__("PIL.Image", fromlist=["Image"]).merge("RGBA", (b, g, r, a)).tobytes()
    dw = DataWriter(); dw.write_bytes(list(bgra) if False else bgra)
    bmp = SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.BGRA8, im.width, im.height,
                                                 BitmapAlphaMode.PREMULTIPLIED)
    eng = OcrEngine.try_create_from_user_profile_languages()

    async def go():
        return await eng.recognize_async(bmp)
    res = asyncio.run(go())
    out = []
    for line in res.lines:
        words = list(line.words)
        if not words:
            continue
        # split a line into groups where words are far apart (menu bars put several buttons on one OCR line)
        group = [words[0]]
        for w in words[1:]:
            prev = group[-1].bounding_rect
            gap = w.bounding_rect.x - (prev.x + prev.width)
            if gap > 1.2 * prev.height:
                out.append(group); group = [w]
            else:
                group.append(w)
        out.append(group)
    lines = []
    for grp in out:
        xs = [w.bounding_rect for w in grp]
        l, t = min(r.x for r in xs), min(r.y for r in xs)
        rr, bb = max(r.x + r.width for r in xs), max(r.y + r.height for r in xs)
        lines.append({"text": " ".join(w.text for w in grp).strip(),
                      "rect": [int(l / scale), int(t / scale), int(rr / scale), int(bb / scale)]})
    return lines


# ---------------- learning ----------------
NEVER = re.compile(r"^(close|minimi[sz]e|maximi[sz]e|restore|system|quit|exit)$", re.I)


def _uia_controls(w, limit=400, budget=6.0):
    """Every named, enabled control in the window's accessibility tree, with its rectangle."""
    INTER = {"Button", "MenuItem", "TabItem", "CheckBox", "RadioButton", "ComboBox", "Edit", "ListItem", "TreeItem",
             "Hyperlink", "SplitButton", "MenuBar", "Slider", "Spinner"}
    out, stack, t_end = [], [(w, 0)], time.time() + budget
    while stack and len(out) < limit and time.time() < t_end:
        c, d = stack.pop()
        try:
            kids = c.GetChildren() if d < 25 else []
        except Exception:
            kids = []
        stack.extend((k, d + 1) for k in reversed(kids))
        try:
            role = c.ControlTypeName.replace("Control", "")
            name = (c.Name or "").strip()
            if role not in INTER or not name or c.IsOffscreen or NEVER.match(name):
                continue
            r = c.BoundingRectangle
            if r.right - r.left < 3 or r.bottom - r.top < 3:
                continue
            out.append({"name": name[:80], "role": role, "rect": [int(r.left), int(r.top), int(r.right), int(r.bottom)],
                        "aid": (c.AutomationId or "")[:60]})
        except Exception:
            continue
    return out


VISION_LIST = (
    "This is a screenshot of the {app} window. List EVERY clickable control you can see: menus, menu-bar items, buttons, "
    "tabs, icons in toolbars, mode selectors, dropdowns, panel headers. Reply ONLY with a JSON array of "
    "{{\"name\": \"what a user would call it (use the visible text, or the icon's meaning)\", \"kind\": \"menu|button|tab|"
    "icon|dropdown|field\", \"box\": [left, top, right, bottom]}} with boxes on a 0-1000 grid of this image (whole numbers). "
    "Up to 90 items, compact JSON on one line, no comments. Be precise with boxes.")

VISION_CHECK = (
    "This is a zoomed crop of the {app} window, centred where the mouse is hovering (a tooltip may be showing). "
    "Is the control at the CENTRE of this crop \"{name}\"? Reply ONLY JSON {{\"same\": true|false, \"actual\": \"name of "
    "the control at the centre or in the tooltip\"}}.")


def _rel(rect, win):
    L, T, R, B = win
    W, H = max(1, R - L), max(1, B - T)
    cx, cy = (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0
    return [round((cx - L) / W, 4), round((cy - T) / H, 4)]


def _abs(rel, win):
    L, T, R, B = win
    return int(L + rel[0] * (R - L)), int(T + rel[1] * (B - T))


def _hover(x, y):
    import airmouse
    import guard
    guard.start()
    why = guard.check()
    if why:
        S["stop"] = True
        raise RuntimeError(why)
    airmouse._setup(); airmouse._park_glide(); airmouse._set_pos(x, y)
    guard.mark_ours()


def _check_uia(name, x, y):
    import uiautomation as auto
    try:
        c = auto.ControlFromPoint(x, y)
        for _ in range(4):                       # the point may land on a child (an icon or text inside the button)
            if c is None:
                break
            if (c.Name or "").strip().lower() == name.lower():
                return True
            c = c.GetParentControl()
    except Exception:
        pass
    return False


def _check_ocr(name, x, y):
    """Hover, then read the text right there (and any tooltip) with local OCR. Pass if the name is seen."""
    _hover(x, y); time.sleep(0.45)
    try:
        lines = ocr(_grab((x - 220, y - 60, x + 220, y + 120)))
    except Exception:
        return False, ""
    seen = " | ".join(l["text"] for l in lines)
    n = name.lower()
    for l in lines:
        t = l["text"].lower()
        if n in t or difflib.SequenceMatcher(None, n, t).ratio() > 0.8:
            return True, l["text"]
    return False, seen[:80]


def _check_vision(app, name, x, y):
    _hover(x, y); time.sleep(0.9)               # tooltips need a moment
    im = _grab((x - 160, y - 90, x + 160, y + 90)).resize((640, 360))
    try:
        res = _json(_vision(im, VISION_CHECK.format(app=app, name=name), tokens=200)[0]) or {}
    except Exception:
        res = {}
    same = bool(res.get("same"))
    actual = str(res.get("actual") or "")
    if not same and actual and difflib.SequenceMatcher(None, actual.lower(), name.lower()).ratio() > 0.75:
        same = True
    return same, actual


def learn(app_match, app_name="", use_vision=True, passes=PASSES):
    """Learn one open app window. Read-only: hovers, never clicks. Returns the saved map summary."""
    with _LOCK:
        if S["running"]:
            return {"ok": False, "error": "already learning " + S["app"]}
        S.update(running=True, stop=False, app=app_name or app_match, phase="starting")
        import guard; guard.resume(); guard.start()
    try:
        import approvals
        if approvals.auto_pc_paused():
            return {"ok": False, "error": "PC control is paused: say 'resume pc control' first (learning moves the mouse)"}
        w = find_window(app_match)
        if w is None:
            return {"ok": False, "error": "no open window matching '%s'" % app_match}
        app = app_name or app_match
        _focus(w)
        win = _rect(w)
        m = load(app) or {"app": app, "controls": {}}
        m["window_match"] = app_match
        m["learned_at_size"] = [win[2] - win[0], win[3] - win[1]]
        found = {}
        # 1) accessibility tree
        S["phase"] = "reading the accessibility tree"
        for c in _uia_controls(w):
            found.setdefault(c["name"], {"name": c["name"], "role": c["role"], "how": "uia", "tries": [_rel(c["rect"], win)]})
        _log("%s: %d controls from the accessibility tree" % (app, len(found)))
        # 2) local OCR: every text label in the window (menus, tabs, buttons with words), exact boxes, no AI
        S["phase"] = "reading every label (local OCR)"
        try:
            shot = _grab(win)
            for ln in ocr(shot):
                t = ln["text"].strip(" .:|")
                if len(t) < 2 or len(t) > 40 or NEVER.match(t) or not re.search(r"[A-Za-z]", t):
                    continue
                rr = ln["rect"]; rect = [win[0] + rr[0], win[1] + rr[1], win[0] + rr[2], win[1] + rr[3]]
                found.setdefault(t, {"name": t, "role": "label", "how": "ocr", "tries": []})["tries"].append(_rel(rect, win))
            _log("%s: %d controls after local OCR" % (app, len(found)))
        except Exception as e:
            _log("OCR failed: %s" % e)
        # 3) vision, only for icon-heavy UIs where OCR found little
        if use_vision and len(found) < 25:
            S["phase"] = "looking at the window (vision)"
            shot = _grab(win)
            for p in range(2):                          # two independent looks, merged
                try:
                    items = _json(_vision(shot, VISION_LIST.format(app=app))[0]) or []
                except Exception as e:
                    _log("vision list failed: %s" % e); items = []
                for it in items if isinstance(items, list) else []:
                    try:
                        nm = str(it["name"]).strip()[:80]; bx = [float(v) for v in it["box"]]
                    except Exception:
                        continue
                    if not nm or NEVER.match(nm):
                        continue
                    W, H = win[2] - win[0], win[3] - win[1]
                    rect = [win[0] + bx[0] / 1000 * W, win[1] + bx[1] / 1000 * H, win[0] + bx[2] / 1000 * W, win[1] + bx[3] / 1000 * H]
                    e = found.setdefault(nm, {"name": nm, "role": it.get("kind", "control"), "how": "vision", "tries": []})
                    e["tries"].append(_rel(rect, win))
            _log("%s: %d controls after the vision pass" % (app, len(found)))
        # 3) feedback loop: confirm every control PASSES times; re-locate and retry the failures
        S["phase"] = "checking every control (feedback loop)"
        kept = 0
        for i, (nm, e) in enumerate(list(found.items())):
            if S["stop"]:
                break
            S["phase"] = "checking %d/%d: %s" % (i + 1, len(found), nm)
            base = [sum(t[0] for t in e["tries"]) / len(e["tries"]), sum(t[1] for t in e["tries"]) / len(e["tries"])]
            good, actual_last = [], ""
            for rnd in range(RETRIES + 1):
                if S["stop"]:
                    break
                good = []
                for p in range(passes):
                    win = _rect(w)
                    x, y = _abs(base, win)
                    if e["how"] == "uia":
                        ok = _check_uia(nm, x, y)
                    else:
                        ok, actual_last = _check_ocr(nm, x, y)
                        if not ok and e["how"] == "vision" and use_vision:
                            ok, actual_last = _check_vision(app, nm, x, y)
                    if ok:
                        good.append(base)
                if len(good) * 2 > passes:
                    break
                if e["how"] == "uia":                    # re-read its rectangle and try again
                    hits = [c for c in _uia_controls(w, budget=2.0) if c["name"] == nm]
                    if hits:
                        base = _rel(hits[0]["rect"], _rect(w))
                else:                                    # nudge: search a small ring around the guess
                    base = [base[0] + (0.004 if rnd % 2 == 0 else -0.004), base[1] + 0.004]
            ok = len(good) * 2 > passes
            prev = m["controls"].get(nm, {})
            m["controls"][nm] = {"role": e["role"], "how": e["how"], "rel": [round(base[0], 4), round(base[1], 4)],
                                 "ok": ok, "confirmed": len(good), "passes": passes,
                                 "uses": prev.get("uses", 0), "misses": prev.get("misses", 0),
                                 **({"seen_as": actual_last} if (not ok and actual_last) else {})}
            kept += ok
        p = save(m)
        _log("%s: %d/%d controls confirmed, saved %s" % (app, kept, len(found), os.path.basename(p)))
        return {"ok": True, "app": app, "controls": len(found), "confirmed": kept, "file": p}
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}
    finally:
        S.update(running=False, phase="")
        try:
            import guard; guard.S["ours"] = None      # learning over: stop watching the mouse
        except Exception:
            pass


def learn_bg(app_match, app_name="", use_vision=True):
    if S["running"]:
        return {"ok": False, "error": "already learning " + S["app"]}
    threading.Thread(target=learn, args=(app_match, app_name, use_vision), daemon=True, name="actionmap-learn").start()
    return {"ok": True, "started": app_name or app_match}


def stop():
    S["stop"] = True
    return {"ok": True}


# ---------------- pressing by name ----------------
def find(m, name):
    names = list(m.get("controls", {}))
    if name in names:
        return name
    low = {n.lower(): n for n in names}
    if name.lower() in low:
        return low[name.lower()]
    hit = difflib.get_close_matches(name.lower(), list(low), n=1, cutoff=0.6)
    return low[hit[0]] if hit else None


def press(app, name, how="click"):
    """Press a learned control by name, visibly, with the real mouse. Updates the map's use/miss counts."""
    import approvals
    import airmouse
    if approvals.auto_pc_paused():
        return {"ok": False, "error": "PC control is paused"}
    m = load(app)
    if not m:
        return {"ok": False, "error": "no action map for %s yet: learn it first" % app}
    nm = find(m, name)
    if not nm:
        return {"ok": False, "error": "'%s' isn't in the %s map" % (name, app), "known": list(m["controls"])[:60]}
    c = m["controls"][nm]
    w = find_window(m.get("window_match") or app)
    if w is None:
        return {"ok": False, "error": "%s isn't open" % app}
    _focus(w)
    x, y = _abs(c["rel"], _rect(w))
    import guard
    guard.start()
    why = guard.check()
    if why:
        return {"ok": False, "stopped_by_user": True, "error": why}
    try:
        import agent_cursor
        agent_cursor.say(("Pressing " + nm) if len(nm) < 34 else "Pressing")
    except Exception:
        pass
    airmouse.move_px(x, y); guard.mark_ours(); time.sleep(0.12)
    if how == "double":
        airmouse.click_px(x, y, double=True)
    elif how == "right":
        airmouse.click_px(x, y, button="right")
    else:
        airmouse.click_px(x, y)
    guard.mark_ours()
    c["uses"] = c.get("uses", 0) + 1
    save(m)
    return {"ok": True, "pressed": nm, "x": x, "y": y, "verified_map": c.get("ok", False)}


def press_fast(app, name, w=None):
    """Press through Windows UI Automation (ghosthands): no mouse, no focus wait, milliseconds.
    The blue ghost cursor glides to the control so you still SEE what the AI pressed."""
    import ghosthands
    m = load(app) or {}
    nm = find(m, name) if m else None
    w = w or find_window(m.get("window_match") or app)
    if w is None:
        return {"ok": False, "error": "%s isn't open" % app}
    label = "Pressing " + (nm or name)
    try:
        c = (m.get("controls") or {}).get(nm) if nm else None
        if c and c.get("rel"):
            import agent_cursor
            x, y = _abs(c["rel"], _rect(w))
            agent_cursor.press(x, y, label if len(label) < 40 else "Pressing", ms=110)
            time.sleep(0.09)                      # let the ghost arrive, then press
    except Exception:
        pass
    r = ghosthands.do(w, nm or name, "press")
    if r.get("ok") and nm:
        m["controls"][nm]["uses"] = m["controls"][nm].get("uses", 0) + 1
    return r


def miss(app, name):
    """The eyes saw a press go wrong: count it; after 2 misses the control is marked for re-learning."""
    m = load(app)
    if not m:
        return {"ok": False}
    nm = find(m, name)
    if nm:
        c = m["controls"][nm]; c["misses"] = c.get("misses", 0) + 1
        if c["misses"] >= 2:
            c["ok"] = False
        save(m)
    return {"ok": True}


# ---------------- app knowledge (dumped from the app itself, in the background) ----------------
def knowledge(app):
    p = os.path.join(MAP_DIR, _slug(app) + "_knowledge.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return None


def relevant_ops(app, goal, n=90):
    """Pick the operators that matter for this goal (keyword overlap), so a cheap brain sees ~90 lines, not 2,560."""
    k = knowledge(app)
    if not k:
        return []
    words = [w for w in re.findall(r"[a-z]+", goal.lower()) if len(w) > 2]
    stems = {w[:5] for w in words}
    scored = []
    for o in k.get("operators", []):
        lab = (o.get("label") or "").lower()
        if not lab or lab.startswith("(") or o["id"].startswith(("ui.", "wm.call", "screen.space", "anim.channels_")):
            continue
        text = lab + " " + (o.get("desc") or "").lower()
        sc = sum(3 for w in words if w in lab) + sum(1 for st in stems if st in text)
        if sc:
            scored.append((sc, o))
    scored.sort(key=lambda t: -t[0])
    seen, out = set(), []
    for _, o in scored:
        if o["label"] not in seen:
            seen.add(o["label"]); out.append(o)
        if len(out) >= n:
            break
    return out


def _keytype(text):
    """Type with real virtual-key presses, one key at a time (Blender and many pro apps ignore Unicode bursts)."""
    import win32_input
    for ch in text:
        k = "space" if ch == " " else ch.lower()
        if not (k == "space" or k.isalnum() or k in "-.,/"):
            continue
        win32_input.press_key(k)          # lowercase only: search is case-blind, and Caps Lock can't flip it
        time.sleep(0.025)


def run_op(app, label, area=(0.42, 0.45)):
    """Run ANY app action the human way. Blender: hover the 3D view, F3 (menu search), type the action's name,
    check the result list with local OCR, Enter. Every keystroke is visible on screen."""
    import approvals
    import live_screen
    if approvals.auto_pc_paused():
        return {"ok": False, "error": "PC control is paused"}
    m = load(app) or {}
    w = find_window(m.get("window_match") or app)
    if w is None:
        return {"ok": False, "error": "%s isn't open" % app}
    _focus(w)
    win = _rect(w)
    x, y = _abs(list(area), win)
    _hover(x, y); time.sleep(0.15)
    live_screen.act({"action": "key", "keys": "f3"}); time.sleep(0.35)
    # people search by key words, and when the exact name isn't there they try a shorter word and pick from the list
    base = re.sub(r"^(add|set|toggle|new|apply)\s+", "", label.strip(), flags=re.I) or label
    words = base.split()
    queries = [base] + ([words[0]] if len(words) > 1 else [])
    chosen = None
    for qi, q in enumerate(queries):
        if qi:
            live_screen.act({"action": "key", "keys": "esc"}); time.sleep(0.2)
            _hover(x, y); live_screen.act({"action": "key", "keys": "f3"}); time.sleep(0.35)
        _keytype(q); time.sleep(0.55)
        try:
            lines = ocr(_grab((x - 450, y - 360, x + 450, y + 360)))
        except Exception:
            lines = []
        ql = q.lower()
        # result rows (not the search box itself, which just shows what was typed)
        rows = [l for l in lines if ql in l["text"].lower() and l["text"].strip().lower() != ql]
        rows.sort(key=lambda l: l["rect"][1])
        if rows:
            chosen = rows[0]["text"]          # Blender highlights the first result; Enter runs it
            break
    if not chosen:
        live_screen.act({"action": "key", "keys": "esc"})
        return {"ok": False, "error": "'%s' isn't in Blender's search here" % label}
    live_screen.act({"action": "key", "keys": "enter"}); time.sleep(0.5)
    # the eyes: read the status bar along the bottom of the window; Blender reports failures there
    try:
        L, T, R, B = _rect(w)
        bar = " ".join(l["text"] for l in ocr(_grab((L, B - 45, R, B))))
    except Exception:
        bar = ""
    if re.search(r"failed|error|cannot|can't|unable|not found|no active|context is incorrect", bar, re.I):
        return {"ok": False, "error": "Blender said: " + bar[:160], "ran": label, "picked": chosen}
    return {"ok": True, "ran": label, "picked": chosen}


PLAN_PROMPT = (
    "You control {app} by pressing its controls BY NAME, like a person, one at a time. Known controls (name: role):\n"
    "{controls}\n\nACTIONS you can run by name (the app's own search runs them, exactly as named):\n{ops}\n\n"
    "Step types: {{\"press\": \"control name\"}}, {{\"op\": \"exact action name from ACTIONS\"}}, "
    "{{\"key\": \"a shortcut like ctrl+s, tab, g, s, r\"}}, {{\"type\": \"text or numbers\"}}, {{\"wait\": seconds}}.\n"
    "Goal: {goal}\nReply ONLY with a JSON array of steps, each {{\"press\": \"exact control name\"}} or a key/type/wait step. "
    "Prefer \"op\" steps for actions. Use only names from the lists. Never press anything that deletes, sends, pays, publishes or quits.")


def plan(app, goal):
    """The CHEAP brain: plan a goal as a list of control names (text only, no images)."""
    import brain
    m = load(app)
    if not m:
        return {"ok": False, "error": "no action map for " + app}
    ctl = "\n".join("- %s: %s" % (n, c.get("role")) for n, c in m["controls"].items() if c.get("ok"))[:6000]
    ops = "\n".join("- %s: %s" % (o["label"], o.get("desc", "")[:70]) for o in relevant_ops(app, goal))
    t0 = time.time()
    hint = ""
    try:  # Hindsight: ONE fast recall (~1 s) = exact replay if we did this before, else past lessons as hints
        import hindsight_mem as hm
        rep, hints = hm.task_memory(goal, app)
        if isinstance(rep, list) and rep:  # exact past success -> no AI planning needed
            return {"ok": True, "steps": rep, "brain": "hindsight-replay",
                    "ms": int((time.time() - t0) * 1000), "memory_hint": "replay", "replay": True}
        hint = "\n".join("- " + h for h in hints)
    except Exception:
        hint = ""
    prompt = PLAN_PROMPT.format(app=app, controls=ctl, ops=ops or "(none known)", goal=goal)
    if hint:
        prompt += ("\n\nPAST EXPERIENCE from memory (reuse steps that worked, avoid steps that failed):\n"
                   + hint[:2500])
    # Speed (17 Dec): Groq gpt-oss-120b plans in ~0.9 s vs 6-16 s on NVIDIA, same plans in tests;
    # brain.py keeps the other providers as automatic backups if Groq fails.
    import fastbrain
    txt, label = fastbrain.complete(prompt, max_tokens=600)
    steps = _json(txt) or []
    return {"ok": isinstance(steps, list), "steps": steps if isinstance(steps, list) else [], "brain": label,
            "ms": int((time.time() - t0) * 1000), "memory_hint": hint}


def run(app, goal):
    """Plan with the cheap brain, then press every step live."""
    import live_screen
    import guard
    guard.resume(); guard.start(); S["stop"] = False
    t_start = time.time()
    _warm_memory()
    # while the brain plans, the ghost cursor sits on the app and pulses "Thinking…" so it never looks frozen
    busy = {"on": True}

    def _thinking():
        try:
            import agent_cursor
            mm = load(app) or {}
            w0 = find_window(mm.get("window_match") or app)
            L, T, R, B = _rect(w0) if w0 is not None else (400, 300, 800, 600)
            n = 0
            while busy["on"]:
                agent_cursor.press((L + R) // 2, (T + B) // 2, "Thinking" + "." * (n % 3 + 1), ms=200)
                n += 1
                time.sleep(0.8)
        except Exception:
            pass
    threading.Thread(target=_thinking, daemon=True).start()
    try:
        p = plan(app, goal)
    finally:
        busy["on"] = False
    if not p.get("ok"):
        return p
    try:
        import agent_cursor
        agent_cursor.say("Replaying from memory" if p.get("replay") else "Got a plan: %d steps" % len(p.get("steps", [])))
    except Exception:
        pass
    done = []
    win, n_fast = None, 0
    for st in p["steps"][:40]:
        fast = False
        why = guard.check()
        if S["stop"] or why:
            done.append({"step": st, "ok": False, "error": why or "stopped"})
            break
        if "press" in st:
            if win is None:
                mm = load(app) or {}
                win = find_window(mm.get("window_match") or app)
            r = press_fast(app, st["press"], win)          # UIA first: no mouse, milliseconds
            if not r.get("ok"):
                r = press(app, st["press"])                # app draws its own UI -> real mouse
            fast = bool(r.get("how"))
        elif "op" in st:
            r = run_op(app, st["op"])
        elif "key" in st:
            r = live_screen.act({"action": "key", "keys": st["key"]})
        elif "type" in st:
            r = live_screen.act({"action": "type", "text": st["type"]})
        elif "wait" in st:
            time.sleep(max(0, min(3, float(st["wait"])))); r = {"ok": True}
        else:
            r = {"ok": False, "error": "bad step"}
        done.append({"step": st, "ok": r.get("ok"), **({"error": r["error"]} if not r.get("ok") and r.get("error") else {})})
        if not r.get("ok"):
            break
        n_fast += 1 if fast else 0
        time.sleep(0.03 if fast else 0.25)
    ok = all(d["ok"] for d in done) and bool(done)
    secs = time.time() - t_start
    try:  # Hindsight: remember how this went, so next time is faster
        import hindsight_mem as hm
        steps_txt = [json.dumps(d["step"], ensure_ascii=False) + ("" if d["ok"] else "  <- FAILED: " + d.get("error", ""))
                     for d in done]
        err = next((d.get("error", "") for d in done if not d["ok"]), "")
        hm.bg(hm.remember_task, goal, steps_txt, ok, secs, app=app, error=err,
              raw_steps=[d["step"] for d in done])
    except Exception:
        pass
    return {"ok": ok, "brain": p.get("brain"), "plan_ms": p.get("ms"), "done": done,
            "seconds": round(secs, 1), "used_memory": bool(p.get("memory_hint")), "uia_presses": n_fast,
            "replay": bool(p.get("replay"))}


threading.Thread(target=_warm_memory, daemon=True).start()
