"""
Tenketsu GHOST HANDS (15 Dec 2026): use apps WITHOUT the mouse, without screenshots, without stealing focus.

Screen agents (Skydive and co.) watch video and move YOUR mouse; while they work you can't use your own computer.
Ghost Hands talks straight to each app's controls through Windows UI Automation and window messages:
  - press / toggle / select / expand a control by its NAME (Invoke, Toggle, SelectionItem, ExpandCollapse patterns,
    LegacyIAccessible default action as the fallback),
  - put text straight into fields (Value pattern, or WM_SETTEXT / EM_REPLACESEL to the control's window),
  - works on windows that are NOT in front, so the person keeps using their own mouse and keyboard meanwhile.
Every change still shows up live inside the app; only the cursor doesn't move.

Limits (honest): apps that draw their own UI (Blender, games, some Adobe panels) expose no controls; for those Tenketsu
uses the Action Map + local OCR + real mouse instead (actionmap.py). Dangerous controls are refused by name.
"""
import ctypes
import difflib
import re
import time

DANGER = re.compile(r"\b(delete|remove|erase|send|post|publish|pay|buy|purchase|checkout|submit|uninstall|format|"
                    r"close|exit|quit|sign out|log ?out|shut ?down|restart|empty recycle)\b", re.I)
_CACHE = {}          # window handle -> {"t": time, "controls": [(info, ctrl)]}
LOG = []


def _auto():
    import uiautomation as auto
    try:
        auto.SetGlobalSearchTimeout(0.3)
    except Exception:
        pass
    return auto


def windows(limit=25):
    auto = _auto()
    out = []
    for w in auto.GetRootControl().GetChildren():
        try:
            t = (w.Name or "").strip()
            if t and not w.IsOffscreen and t not in ("Program Manager", "Taskbar"):
                out.append({"title": t[:90], "handle": int(w.NativeWindowHandle or 0)})
        except Exception:
            continue
        if len(out) >= limit:
            break
    return out


def find_window(match):
    auto = _auto()
    m = str(match or "").lower()
    best = None
    for w in auto.GetRootControl().GetChildren():
        try:
            t = (w.Name or "").lower()
            if m and m in t:
                return w
            if m and best is None and difflib.SequenceMatcher(None, m, t).ratio() > 0.6:
                best = w
        except Exception:
            continue
    return best


def _patterns(c):
    pats = []
    for nm, get in (("invoke", "GetInvokePattern"), ("toggle", "GetTogglePattern"), ("select", "GetSelectionItemPattern"),
                    ("expand", "GetExpandCollapsePattern"), ("value", "GetValuePattern"), ("text", "GetTextPattern")):
        try:
            if getattr(c, get)():
                pats.append(nm)
        except Exception:
            pass
    return pats


def controls(w, refresh=False, limit=600, budget=3.0):
    """Every named control in the window (even ones scrolled out of view), with what can be done to it."""
    h = int(w.NativeWindowHandle or 0)
    hit = _CACHE.get(h)
    if hit and not refresh and time.time() - hit["t"] < 8:
        return hit["controls"]
    out, stack, t_end = [], [(w, 0)], time.time() + budget
    while stack and len(out) < limit and time.time() < t_end:
        c, d = stack.pop()
        try:
            kids = c.GetChildren() if d < 30 else []
        except Exception:
            kids = []
        stack.extend((k, d + 1) for k in reversed(kids))
        try:
            role = c.ControlTypeName.replace("Control", "")
            name = (c.Name or "").strip()
            aid = (c.AutomationId or "").strip()
            if not (name or aid) or role in ("Text", "Pane", "Group", "Image", "Separator", "Custom", "ScrollBar", "TitleBar"):
                if role not in ("Edit", "Document"):
                    continue
            out.append(({"name": name[:80], "role": role, "aid": aid[:60]}, c))
        except Exception:
            continue
    _CACHE[h] = {"t": time.time(), "controls": out}
    return out


def _match(ctrls, name, role=""):
    n = str(name or "").strip().lower()
    if not n and role:
        return next((c for i, c in ctrls if i["role"].lower() == role.lower()), None)
    exact = [(i, c) for i, c in ctrls if i["name"].lower() == n or i["aid"].lower() == n]
    if role:
        exact = [(i, c) for i, c in exact if i["role"].lower() == role.lower()] or exact
    if exact:
        return exact[0][1]
    names = [i["name"].lower() for i, _ in ctrls]
    close = difflib.get_close_matches(n, names, n=1, cutoff=0.72)
    if close:
        return next(c for i, c in ctrls if i["name"].lower() == close[0])
    part = [(i, c) for i, c in ctrls if n and n in i["name"].lower()]
    return part[0][1] if part else None


def _settext_hwnd(c, text, append):
    """Background typing for classic edit boxes (Notepad, dialogs): window messages, no focus, no keyboard."""
    h = int(c.NativeWindowHandle or 0)
    if not h:
        return False
    u = ctypes.windll.user32
    WM_SETTEXT, EM_SETSEL, EM_REPLACESEL, WM_GETTEXTLENGTH = 0x000C, 0x00B1, 0x00C2, 0x000E
    if append:
        n = u.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0)
        u.SendMessageW(h, EM_SETSEL, n, n)
        u.SendMessageW(h, EM_REPLACESEL, 1, ctypes.c_wchar_p(text))
    else:
        u.SendMessageW(h, WM_SETTEXT, 0, ctypes.c_wchar_p(text))
    return True


def _front():
    return ctypes.windll.user32.GetForegroundWindow()


def _give_back(h):
    """Some apps (modern UWP ones like Calculator) jump to the front when a control is pressed. Hand the focus straight
    back to the window the person was using, so their keyboard and mouse stay in their own app."""
    if not h or _front() == h:
        return False
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    t1 = u.GetWindowThreadProcessId(_front(), None); t2 = k.GetCurrentThreadId()
    u.AttachThreadInput(t2, t1, True)
    try:
        u.SetForegroundWindow(h); u.BringWindowToTop(h)
    finally:
        u.AttachThreadInput(t2, t1, False)
    return True


def do(window, name="", op="press", text="", role="", keep_focus=True):
    """One action on one control, by name, with no mouse and no focus change.
    op: press | toggle | select | expand | collapse | set (replace text) | append (add text) | read"""
    t0 = time.time()
    try:
        import guard
        why = guard.check() if guard.S.get("stopped") else None
        if why:
            return {"ok": False, "stopped_by_user": True, "error": why}
    except Exception:
        pass
    w = window if hasattr(window, "GetChildren") else find_window(window)
    if w is None:
        return {"ok": False, "error": "no window matching '%s'" % window}
    was_front = _front()
    target_h = int(w.NativeWindowHandle or 0)
    if op in ("press", "toggle", "select", "expand") and DANGER.search(str(name)):
        return {"ok": False, "error": "'%s' looks irreversible: ask the user to do it" % name}
    ctrls = controls(w)
    c = _match(ctrls, name, role)
    if c is None:
        ctrls = controls(w, refresh=True)
        c = _match(ctrls, name, role)
    if c is None:
        return {"ok": False, "error": "no control '%s' in %s" % (name or role, (w.Name or "")[:40]),
                "known": [i["name"] for i, _ in ctrls if i["name"]][:40]}
    how = ""
    try:
        if op == "read":
            val = ""
            for get in ("GetValuePattern", "GetTextPattern"):
                try:
                    p = getattr(c, get)()
                    val = p.Value if get == "GetValuePattern" else p.DocumentRange.GetText(4000)
                    break
                except Exception:
                    continue
            return {"ok": True, "text": (val or c.Name or "")[:4000], "ms": int((time.time() - t0) * 1000)}
        if op in ("set", "append"):
            done = False
            target = c
            if not int(c.NativeWindowHandle or 0):                # the text area may be a child window
                for k in c.GetChildren():
                    if int(k.NativeWindowHandle or 0):
                        target = k; break
            if int(target.NativeWindowHandle or 0) and target.ControlTypeName in ("DocumentControl", "EditControl"):
                done = _settext_hwnd(target, text, op == "append"); how = "message"     # true background, no focus
            if not done:
                try:
                    vp = c.GetValuePattern()
                    if not vp.IsReadOnly:
                        vp.SetValue((vp.Value + text) if op == "append" else text, waitTime=0); done = True; how = "value"
                except Exception:
                    pass
            if not done:
                return {"ok": False, "error": "that field won't take text without the keyboard"}
        else:
            order = {"press": ["invoke", "toggle", "select", "expand", "legacy"], "toggle": ["toggle", "invoke"],
                     "select": ["select", "invoke"], "expand": ["expand", "invoke"], "collapse": ["collapse"]}[op]
            for k in order:
                try:
                    # waitTime=0: the library otherwise sleeps 0.5 s after every action
                    if k == "invoke": c.GetInvokePattern().Invoke(waitTime=0)
                    elif k == "toggle": c.GetTogglePattern().Toggle(waitTime=0)
                    elif k == "select": c.GetSelectionItemPattern().Select(waitTime=0)
                    elif k == "expand": c.GetExpandCollapsePattern().Expand(waitTime=0)
                    elif k == "collapse": c.GetExpandCollapsePattern().Collapse(waitTime=0)
                    elif k == "legacy": c.GetLegacyIAccessiblePattern().DoDefaultAction(waitTime=0)
                    how = k; break
                except Exception:
                    continue
            if not how:
                return {"ok": False, "error": "'%s' can't be pressed without the mouse" % name}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    gave_back = False
    if keep_focus and was_front and was_front != target_h:
        time.sleep(0.02)
        gave_back = _give_back(was_front)
    r = {"ok": True, "op": op, "name": name, "how": how, "ms": int((time.time() - t0) * 1000),
         **({"focus_returned": True} if gave_back else {})}
    LOG.append(r); del LOG[:-100]
    return r


PLAN = ("You control the app window \"{title}\" through its controls, by NAME, without a mouse. Controls (name | role):\n"
        "{ctl}\n\nGoal: {goal}\nReply ONLY with a JSON array of steps: {{\"op\": \"press|toggle|select|expand|set|append\", "
        "\"name\": \"exact control name\", \"text\": \"for set/append\"}}. To write text into the main text area use "
        "{{\"op\": \"append\", \"role\": \"Document\" or \"Edit\", \"text\": \"...\"}}. Use only names from the list. "
        "Never press anything that deletes, sends, pays, closes or submits.")


def run(window_match, goal):
    """Cheap brain plans from the live control list (text only), then every step runs with no mouse."""
    import json
    import brain
    w = find_window(window_match)
    if w is None:
        return {"ok": False, "error": "no window matching '%s'" % window_match}
    ctl = "\n".join("%s | %s" % (i["name"], i["role"]) for i, _ in controls(w, refresh=True) if i["name"])[:7000]
    t0 = time.time()
    txt, label = brain.complete([{"role": "user", "content": PLAN.format(title=w.Name, ctl=ctl, goal=goal)}],
                                model="cloud:fast", temperature=0.1, max_tokens=900)
    plan_ms = int((time.time() - t0) * 1000)
    m = re.search(r"\[.*\]", txt or "", re.S)
    steps = json.loads(m.group(0)) if m else []
    done = []
    t1 = time.time()
    for st in steps[:40]:
        r = do(w, st.get("name", ""), st.get("op", "press"), st.get("text", ""), st.get("role", ""))
        done.append({"step": st, "ok": r.get("ok"), "ms": r.get("ms"), **({"error": r["error"]} if not r.get("ok") else {})})
        if not r.get("ok"):
            break
    return {"ok": bool(done) and all(d["ok"] for d in done), "brain": label, "plan_ms": plan_ms,
            "act_ms": int((time.time() - t1) * 1000), "done": done}
