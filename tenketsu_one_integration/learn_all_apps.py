"""Tenketsu ALL-APPS LEARNER (17 Dec 2026, HWH): pre-learn every everyday + dev app so tasks there are instant replays.

For each safe installed app (applearn.apps() list: no terminals, messaging, browsers, banking, passwords, camera,
system tools) + dev apps (VS Code):
  1. open it in a NEW window,
  2. Groq reads its controls and writes 4 harmless NAVIGATION tasks (open a tab / page / menu / view),
  3. fastagent runs each task in SAFE mode (navigation only, enforced in code: no typing, no toggles, no
     save/sign-in/buy/install/delete/share/play/...), then runs it AGAIN to prove the Hindsight replay works,
  4. closes only the windows it opened.
Results: apps_learned_fast.json. Progress: learn_all_apps.log. Moving your mouse during a click, or pressing Esc
twice, stops it (guard). Run:  python learn_all_apps.py   [--only "Paint,Clock"]
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
OUT = os.path.join(HERE, "apps_learned_fast.json")
LOG = os.path.join(HERE, "learn_all_apps.log")

# account / media-stream apps: their screens depend on your login, skip them
EXTRA_SKIP = re.compile(r"calendar|chatgpt|spotify|crunchyroll|onedrive|tenketsu learn|user documentation", re.I)
DEV_APPS = [("visual studio code", "Visual Studio Code", "shell:AppsFolder\\Microsoft.VisualStudioCode")]

TASK_PROMPT = (
    "App: {app}. Its controls right now (name | role):\n{ctl}\n\n"
    "Write 4 short, DIFFERENT everyday tasks a person might ask in this app that are PURE NAVIGATION: open a tab, "
    "page, section, view or menu that exists in the list (or obviously exists in this app). "
    "NOT allowed: typing text, toggles/switches, saving, creating, deleting, signing in, buying, installing, "
    "downloading, sharing, printing, playing media, changing any setting value.\n"
    "Reply ONLY with a JSON array of 4 strings, e.g. [\"open the History tab\", \"go to the Settings page\"].")


def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def gen_tasks(app, w):
    import brain
    import fastagent
    import ghosthands
    ctrls = ghosthands.controls(w, refresh=True, budget=2.5)
    scr = fastagent._screen_elements(w)
    ctl, _, _ = fastagent._ctl_text(ctrls, scr)
    import fastbrain
    txt, _ = fastbrain.complete(TASK_PROMPT.format(app=app, ctl=ctl[:3500]), max_tokens=300, temperature=0.3)
    m = re.search(r"\[.*\]", txt or "", re.S)
    try:
        tasks = [t for t in json.loads(m.group(0)) if isinstance(t, str)] if m else []
    except Exception:
        tasks = []
    return [t for t in tasks if not fastagent.SAFE_BLOCK.search(t.replace("open", ""))][:4]


def stopped():
    try:
        import guard
        return bool(guard.S.get("stopped"))
    except Exception:
        return False


def learn_app(key, label, entry, results):
    import agent
    import applearn
    import dkvs
    import fastagent
    import subprocess
    before = agent._window_handles()
    try:
        if isinstance(entry, str):
            subprocess.Popen("explorer.exe " + entry, shell=True)
        else:
            dkvs.launch_pc(entry)
        w = applearn._wait_new_window(before, timeout=25, label=label)
    except Exception as e:
        log(f"  {label}: could not open ({str(e)[:80]})")
        return
    if w is None:
        log(f"  {label}: no new window appeared, skipped (never touches windows you had open)")
        applearn._close_new(before)
        return
    time.sleep(2.0)                                  # let it finish drawing
    app_res = {"label": label, "title": w.Name, "tasks": [], "when": time.strftime("%Y-%m-%d %H:%M")}
    try:
        tasks = []
        for attempt in range(3):                    # free AI tiers get busy: wait and try again, don't hang
            tasks = gen_tasks(label, w)
            if tasks:
                break
            log(f"  {label}: AI busy, retrying in 20 s")
            time.sleep(20)
        if not tasks:
            log(f"  {label}: no tasks (AI unavailable), skipped")
        log(f"  {label}: tasks {tasks}")
        for t in tasks:
            if stopped():
                break
            r1 = fastagent.run(label, t, window=w, safe=True)
            row = {"task": t, "fresh_s": r1.get("seconds"), "fresh_ok": r1.get("ok"),
                   "steps": [d["step"] for d in r1.get("done", [])],
                   "error": next((d.get("error") for d in r1.get("done", []) if not d.get("ok")), r1.get("error", ""))}
            if r1.get("ok") and r1.get("done"):
                time.sleep(7)                        # Hindsight indexes the success
                try:
                    import live_screen
                    fastagent._front(w); live_screen.act({"action": "key", "keys": "esc"})
                except Exception:
                    pass
                r2 = fastagent.run(label, t, window=w, safe=True)
                row.update(replay_s=r2.get("seconds"), replay_ok=r2.get("ok"), replayed=r2.get("replay"))
            app_res["tasks"].append(row)
            log(f"    {t!r}: fresh {row['fresh_s']}s ok={row['fresh_ok']}"
                + (f" | replay {row.get('replay_s')}s ok={row.get('replay_ok')} from_memory={row.get('replayed')}"
                   if "replay_s" in row else f" | {str(row['error'])[:70]}"))
    except Exception as e:
        log(f"  {label}: error {str(e)[:120]}")
    finally:
        try:
            applearn._close(int(w.NativeWindowHandle))
            time.sleep(0.8)
            applearn._close_new(before)              # only windows this run opened
        except Exception:
            pass
    results[key] = app_res
    json.dump(results, open(OUT, "w", encoding="utf-8"), indent=2, ensure_ascii=False)


def main():
    import applearn
    import uiautomation as auto
    only = None
    if "--only" in sys.argv:
        only = {x.strip().lower() for x in sys.argv[sys.argv.index("--only") + 1].split(",")}
    apps = [(k, l, e) for k, l, e in applearn.apps() if not EXTRA_SKIP.search(l)] + DEV_APPS
    if only:
        apps = [a for a in apps if a[1].lower() in only]
    results = json.load(open(OUT, encoding="utf-8")) if os.path.exists(OUT) else {}
    done_keys = {k for k, v in results.items() if any(t.get("replay_ok") for t in v.get("tasks", []))}
    apps = [a for a in apps if a[0] not in done_keys]          # restart = continue where it left off
    log(f"ALL-APPS LEARNER: {len(apps)} apps: {[l for _, l, _ in apps]}")
    try:
        import guard
        guard.resume(); guard.start()
    except Exception:
        pass
    with auto.UIAutomationInitializerInThread():
        for i, (k, l, e) in enumerate(apps, 1):
            if stopped():
                log("STOPPED by you (mouse moved during a click, or Esc twice)."); break
            log(f"[{i}/{len(apps)}] {l}")
            learn_app(k, l, e, results)
    ok = sum(1 for a in results.values() for t in a["tasks"] if t.get("replay_ok"))
    tot = sum(len(a["tasks"]) for a in results.values())
    log(f"DONE: {ok}/{tot} tasks learned and replayed from memory across {len(results)} apps -> {OUT}")


if __name__ == "__main__":
    main()
