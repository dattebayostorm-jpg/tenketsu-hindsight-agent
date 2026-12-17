"""Hardest case: Canvas Lab is drawn entirely on a <canvas>, so Windows UI Automation sees ZERO buttons
(like a game or a custom-drawn app). The agent reads the window's own pixels with local OCR and clicks.
The page title mirrors the real state, so the check below is the app's truth, not the agent's opinion."""
import os
import pathlib
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent"))
import fastagent  # noqa: E402
import guard  # noqa: E402

if __name__ == "__main__":
    guard.resume(); guard.start()
    url = pathlib.Path(__file__).with_name("canvas_lab.html").resolve().as_uri()
    edge = shutil.which("msedge") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    subprocess.Popen([edge, "--new-window", url]); time.sleep(4)
    title = lambda: fastagent.find_app_window("Canvas Lab").Name.split(" - ")[0]  # noqa: E731
    goal = "switch to Square Mode, add 3 shapes, then paint them green"
    for run in (1, 2):
        fastagent.run("Canvas Lab", "press Reset Canvas"); time.sleep(0.5)
        r = fastagent.run("Canvas Lab", goal)
        print("Run %d: %.2fs replay=%s screen_clicks=%s -> REAL STATE: %s" % (run, r["seconds"], r["replay"],
                                                                         r.get("screen_clicks"), title()))
        time.sleep(9)
