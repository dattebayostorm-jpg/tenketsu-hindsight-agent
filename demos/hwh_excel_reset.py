"""Demo helper: close Excel ONLY if it holds nothing but our unsaved test workbook (Book1) or the start screen.
Any other workbook title -> leave Excel alone and say so."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "agent"))

import subprocess
import sys
import time

import fastagent as f
import ghosthands as g
import platform_win as live_screen

titles = subprocess.run(["powershell", "-NoProfile", "-Command",
                         "(Get-Process EXCEL -EA SilentlyContinue | ? MainWindowTitle).MainWindowTitle"],
                        capture_output=True, text=True).stdout.split("\n")
titles = [t.strip() for t in titles if t.strip()]
if not titles:
    print("excel not running")
    sys.exit(0)
import re
if any(not re.fullmatch(r"(Excel|Book\d+( \(version \d+\))?( +- +Recovered)? +- +Excel)", t) for t in titles):
    print("another workbook is open, not touching Excel:", titles)
    sys.exit(1)
w = f.find_app_window("Excel")
f._front(w)
live_screen.act({"action": "key", "keys": "esc"})
time.sleep(0.2)
import ctypes
ctypes.windll.user32.PostMessageW(int(w.NativeWindowHandle), 0x0010, 0, 0)     # WM_CLOSE (normal close)
time.sleep(1.5)
w2 = f.find_app_window("Excel")
if w2:
    hit = [ctl for i, ctl in g.controls(w2, refresh=True) if i["name"] in ("Don't Save", "Don\u2019t Save")]
    if hit:
        hit[0].GetInvokePattern().Invoke(waitTime=0)
        print("closed test workbook without saving")
time.sleep(2)
if f.find_app_window("Excel") is not None:      # still there (backstage / dialog): only our test windows, so force it
    subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Process EXCEL -EA SilentlyContinue | Stop-Process -Force"])
    time.sleep(1.5)
    print("force-closed the test Excel")
# Excel sometimes keeps running with NO window after closing: that hidden instance blocks the next launch.
left = subprocess.run(["powershell", "-NoProfile", "-Command",
                       "Get-Process EXCEL -EA SilentlyContinue | ? { -not $_.MainWindowTitle } | % { $_.Id }"],
                      capture_output=True, text=True).stdout.split()
for pid in left:
    subprocess.run(["powershell", "-NoProfile", "-Command", "Stop-Process -Id %s -Force" % pid])
    print("stopped a leftover window-less Excel", pid)
print("excel still open:", f.find_app_window("Excel") is not None)
