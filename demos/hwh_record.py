"""Record the HWH demo: screen capture (ffmpeg gdigrab) while the agent does the big Excel task twice.
Run 1 = fresh numbers (AI plans).  Run 2 = same goal again (Hindsight replay).  Real checks after each run.
Writes hwh_video/raw.mp4 and hwh_video/timeline.json (when each run started/ended, results)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "agent"))

import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "hwh_video")
os.makedirs(OUT, exist_ok=True)
os.environ.setdefault("BUDGET", "1800,600,90,200,70")

import guard  # noqa: E402
import hwh_excel_task as T  # noqa: E402
import fastagent as f  # noqa: E402


def reset_excel():
    subprocess.run([sys.executable, os.path.join(HERE, "hwh_excel_reset.py")], cwd=HERE)


def main():
    reset_excel()
    raw = os.path.join(OUT, "raw.mp4")
    ff = subprocess.Popen(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "gdigrab", "-framerate", "30",
                           "-draw_mouse", "1", "-i", "desktop", "-c:v", "libx264", "-preset", "ultrafast",
                           "-pix_fmt", "yuv420p", raw], stdin=subprocess.PIPE)
    t0 = time.time()
    tl = {"goal": T.GOAL, "runs": []}
    time.sleep(2.0)
    try:
        for run in (1, 2):
            guard.resume(); guard.start()
            s = time.time() - t0
            r = f.do_goal(T.GOAL)
            e = time.time() - t0
            time.sleep(1.5)
            chk = T.check()
            tl["runs"].append({"run": run, "start": round(s, 2), "end": round(e, 2), "seconds": r.get("seconds"),
                               "replay": r.get("replay"), "ok": r.get("ok"), "plans": r.get("plans"),
                               "steps": len(r.get("done", [])), "check": chk})
            print("run %d: %.1fs replay=%s ok=%s check=%s" % (run, e - s, r.get("replay"), r.get("ok"), chk), flush=True)
            time.sleep(3.0)                       # hold the finished result on screen
            good = chk.get("A1") == "Item" and chk.get("A7") == "Total" and str(chk.get("B7", "")).strip() not in ("", "?")
            tl["runs"][-1]["good"] = good
            if not good:
                print("run %d not fully correct -> stopping this take" % run, flush=True)
                break
            if run == 1:
                import hindsight_mem as hm
                hm.remember_verified(T.GOAL, [d["step"] for d in r.get("done", [])], r.get("seconds") or 0, "Excel",
                                     "A1=%s B1=%s A7=%s B7=%s" % (chk.get("A1"), chk.get("B1"), chk.get("A7"), chk.get("B7")))
                reset_excel()
                w0 = time.time()                  # wait until Hindsight can actually return the replay
                while time.time() - w0 < 60:
                    rep, _ = hm.task_memory(T.GOAL, "Excel", seconds=3)
                    if rep:
                        break
                    time.sleep(2)
                print("memory ready after %.1fs" % (time.time() - w0), flush=True)
                tl["reset_end"] = round(time.time() - t0, 2)
    finally:
        try:
            ff.stdin.write(b"q"); ff.stdin.flush()
        except Exception:
            pass
        ff.wait(timeout=30)
        tl["total"] = round(time.time() - t0, 2)
        json.dump(tl, open(os.path.join(OUT, "timeline.json"), "w"), indent=2)
        print("saved", raw)


if __name__ == "__main__":
    main()

