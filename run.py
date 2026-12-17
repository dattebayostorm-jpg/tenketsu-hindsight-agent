"""Tenketsu Hindsight Agent: do a task in any Windows app, and remember it.

    python run.py "open calculator and calculate 12 times 12"
    python run.py "open clock and go to the timer page"
Run it twice: the second time the steps come straight from Hindsight memory (no AI call).
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import fastagent  # noqa: E402
import guard  # noqa: E402

if __name__ == "__main__":
    goal = " ".join(sys.argv[1:]).strip() or "open calculator and calculate 12 times 12"
    guard.resume(); guard.start()
    r = fastagent.do_goal(goal)
    if r is None:
        print("Name the app in the goal, e.g. 'open notepad and ...'"); sys.exit(1)
    print(json.dumps({k: r.get(k) for k in ("ok", "app", "seconds", "replay", "plans", "plan_ms", "scan_ms",
                                            "ocr_ms", "screen_clicks", "vision_looks", "brain", "error")}, indent=2))
    for d in r.get("done", []):
        print("  ", "OK " if d["ok"] else "ERR", json.dumps(d["step"], ensure_ascii=False), d.get("how", ""),
              d.get("error", "") or "")
