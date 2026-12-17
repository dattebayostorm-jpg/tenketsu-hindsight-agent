"""The big demo task (Excel budget + chart), with real checks read back from Excel afterwards."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "agent"))

import json
import sys
import time

import fastagent as f
import ghosthands as g
import guard

import os
V = (os.environ.get("BUDGET") or "1200,450,60,120,40").split(",")
GOAL = ("open excel and create a blank workbook, then make a monthly budget: headers Item and Cost, rows Rent %s, "
        "Food %s, Internet %s, Transport %s, Phone %s, then a Total row with a SUM formula, and make the header row "
        "(A1:B1) bold" % tuple(V))


def check():
    w = f.find_app_window("Excel")
    out = {"title": w.Name if w else None}
    if not w:
        return out
    c = g.controls(w, refresh=True, budget=3)
    for k in ("A1", "B1", "A7", "B7"):
        m = [ctl for i, ctl in c if i["name"] == k]
        try:
            out[k] = m[0].GetValuePattern().Value if m else "?"
        except Exception:
            out[k] = "?"
    names = " | ".join(i["name"] for i, _ in c).lower()
    scr = f._screen_elements(w)
    out["chart"] = ("chart title" in " ".join(scr)) or ("chart area" in names) or ("chart 1" in names)
    return out


if __name__ == "__main__":
    guard.resume(); guard.start()
    t = time.time()
    r = f.do_goal(GOAL)
    print("TOTAL %.1fs ok=%s replay=%s plans=%s plan_ms=%s" % (time.time() - t, r.get("ok"), r.get("replay"),
                                                                r.get("plans"), r.get("plan_ms")), flush=True)
    for d in r.get("done", []):
        print("  ", "OK " if d["ok"] else "ERR", json.dumps(d["step"])[:110], d.get("how", ""), (d.get("error") or "")[:80])
    time.sleep(1)
    print("CHECK:", json.dumps(check()))
