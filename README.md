# Tenketsu Hindsight Agent

**A Windows computer-use agent that remembers.** It does tasks inside any desktop app, and every task it finishes
is stored in [Hindsight](https://hindsight.ai) memory. The next time it gets the same task, it skips the AI
completely and replays what worked, so it gets faster the more you use it.

Built for **HackwithHyderabad 4.0** (problem statement: AI agents with persistent Hindsight memory).
It is the computer-use engine of **Tenketsu One**, my personal AI assistant for Windows.

| Same task, 3 times (Calculator, answer read back from the app) | Time | How |
|---|---|---|
| Run 1 | 4.0 s | AI plans the steps |
| Run 2 | **1.27 s** | Hindsight replay, no AI call |
| Run 3 | **1.25 s** | Hindsight replay, no AI call |

**Bigger task, one sentence:** *"open excel and create a blank workbook, then make a monthly budget: headers Item and
Cost, rows Rent 1950, Food 640, Internet 99, Transport 210, Phone 75, then a Total row with a SUM formula, and make the
header row (A1:B1) bold"*

| Run | Time (stopwatch, incl. opening Excel) | How | Result read back from Excel |
|---|---|---|---|
| 1 | 20.4 s | Hindsight found a **verified similar task** (other numbers); the AI adapted it | Total 2974 ✅ |
| 2 | **9.5 s** | Exact replay from Hindsight, no AI call | Total 2974 ✅ |

*Measured on my laptop (Windows 11, Core 7 240H) on 17 Dec 2026. Numbers vary with network and the free API tiers.
Demo video: `demos/hwh_record.py` + `demos/hwh_make_video.py` recorded and edited it.*

---

## Why memory matters for computer use

Most computer-use agents treat every task as brand new: screenshot, think, click, screenshot, think, click.
People don't work like that. We repeat the same tasks every day, and the second time is always faster.

This agent gets that behaviour from Hindsight:

1. **Before acting**, it asks Hindsight: *"Have I done this exact task in this app before?"*
2. **If yes**, it replays the exact steps that worked last time. No AI planning at all.
3. **If no**, the AI plans the task, and the plan gets **past lessons from memory** as hints
   ("last time 'Export' didn't exist, use File → Print → Microsoft Print to PDF").
4. **After acting**, it stores the result in Hindsight: the steps, the time it took, what failed and why.

## How memory is used (the part judges asked about)

Three separate Hindsight **memory banks**, each with its own mission:

| Bank | What goes in | What comes out |
|---|---|---|
| `tk-workflows` | Every task: goal, app, steps, success/failure, seconds, failure reason. Tagged `app:<name>`, `goal:<slug>`, `ok`/`failed`; the exact steps are kept in metadata. | **Exact replay** (same goal + app + `ok` tag → steps from metadata) and **hints** (related past tasks, including failures to avoid) |
| `tk-user` | What the person says in chat (Hindsight extracts the facts). | Personal context for every chat reply ("you're building Tenketsu One for HackwithHyderabad, you prefer short answers") |
| `tk-defender` | Security alerts on the PC and what happened next: dismissed as a false alarm, IP blocked as a real threat, or the security model's verdict. Tagged by alert key and attacker IP. | **Alert history** in ~0.8 s: "seen 3× before, you dismissed it as safe twice". Medium alerts dismissed twice stop popping up; **high alerts always pop up**, so memory never hides real danger. |

Two more memory behaviours for **big tasks**:

- **Verified templates.** "Every step ran" is not proof. A task whose *result was checked in the app* is stored with a
  `verified` tag. When a new task looks like a verified one (same app, different details), Hindsight returns it and
  the AI only adapts the details in one quick call, instead of inventing a 20-step plan.
- **Exact-goal fingerprints.** Replays are keyed by a hash of the whole goal, so two long goals that start the same
  way (same words, different numbers) never share a replay. (This was a real bug found while testing.)
- If there is no similar task, a big goal is **split into small sub-tasks**, each easy for a fast model.

Hindsight calls used: `retain` (async, so the agent never waits on it), `recall` with **tags** (one fast call
returns the exact replay *and* the hints), and `reflect` (asked once in an earlier version; removed from the hot
path because it took ~6.6 s, while `recall` takes ~1 s).

If Hindsight is unreachable, memories are queued to disk and sent later, and the agent keeps working.

## How it works on ANY app

```
goal ──► Hindsight recall ───────────────► exact replay? ──yes──► do the steps (no AI)
              ║ (in parallel)                     │no
              ╚► read the app:                     ▼
                  1. Windows UI Automation   fast LLM plans from the
                     (button names, ~0.1 s)  control list + memory hints (~1 s)
                  2. local OCR of the app's        │
                     OWN pixels (~0.2 s)           ▼
                                             execute each step:
                                               UIA press (no mouse) ─► OCR click ─► vision for icons
                                                   │
                                   screen changed? ◄┘ (delta vision) → re-read + re-plan the rest
                                                   │
                                                   ▼
                                       Hindsight retain (steps, time, result)
```

- **UI Automation first.** Windows already knows every button's name and position, so most presses happen
  **without moving the mouse**, and you can keep using your own mouse while it works.
- **Local OCR for custom-drawn apps.** If an app draws its own buttons, it reads the app's own window pixels with
  Windows' built-in OCR (nothing uploaded), then makes a real click. Proven on `demos/canvas_lab.html`, an app
  drawn entirely on a canvas where UI Automation sees **zero** buttons:
  5.2 s first time → **1.8 s** from memory, with the real state checked from the app.
- **Vision only as a last resort.** For icon-only buttons with no name and no text, a free vision model looks
  once (~7 s). The position is then saved in memory, so it never needs to look again.
- **Delta vision.** Instead of fixed waits, it compares frames of the app window (numpy) and continues the moment
  the app stops changing. It also tells whether a click actually changed anything.
- **Fast-only planner chain.** Groq gpt-oss-120b → Groq gpt-oss-20b → Gemini Flash Lite. If one is rate-limited
  (HTTP 429), it is benched for 60 s and the next one answers. It never falls back to slow models for planning.
- **Ghost cursor.** A blue cursor glides to whatever the agent presses, with a label ("Pressing Equals"), so you
  can always see what it is doing.

## Results (all measured on one laptop, 17 Dec 2026)

**Learner across everyday + dev apps:** 63 of 82 navigation tasks learned and replayed from memory across 21 apps
(Word, Excel, PowerPoint, VS Code, Microsoft Store, Photos, Paint, Control Panel, File Explorer…).
Most replays take **0.6–1.8 s**. Full per-task data: [`results/apps_learned_fast.json`](results/apps_learned_fast.json).

| App | Task | First time | From memory |
|---|---|---|---|
| VS Code | open the Explorer tab | 9.7 s | 0.83 s |
| Word | open the Account page | 10.9 s | 0.75 s |
| PowerPoint | open the Favorites tab | 25.4 s | 1.07 s |
| Microsoft Store | open the Downloads page | 2.4 s | 0.88 s |
| Canvas Lab (0 UIA buttons) | Square Mode, add 3 shapes, paint green | 5.2 s | 1.8 s |

**Honest limits:** tasks tested so far are short (1–6 steps). Icon-only buttons need the slower vision fallback the
first time. Some first runs were slow when the free API tiers were rate-limited. It is Windows-only.

## Safety

- Anything that looks irreversible (delete, send, pay, close, sign out, submit…) is **refused in code**, not just
  discouraged in the prompt.
- Learning mode is **navigation-only**, enforced in code: no typing, no toggles, no save/install/buy/share.
- It never clicks unless the target app is really the front window.
- **Press Esc twice, or move the mouse while it is clicking, and it stops.**

## Run it

Windows 10/11, Python 3.11+.

```powershell
pip install -r requirements.txt
copy .env.example .env      # then add your keys (Hindsight + Groq or Gemini; NVIDIA for the vision fallback)
python run.py "open calculator and calculate 12 times 12"
python run.py "open calculator and calculate 12 times 12"     # second time: replayed from Hindsight
python demos\demo_speed.py      # same task 3x, answer checked each time
python demos\demo_canvas.py     # custom-drawn app with zero accessible buttons
```

## Repo map

| Path | What |
|---|---|
| `agent/fastagent.py` | The agent: memory → read app → plan → act → re-plan → remember |
| `agent/hindsight_mem.py` | Hindsight banks, retain/recall, task replay, defender memory, offline queue |
| `agent/ghosthands.py` | UI Automation: press, toggle, select, set text without the mouse |
| `agent/delta_vision.py` | Frame-difference "what changed" + wait-until-settled |
| `agent/fastbrain.py` | Fast-only LLM chain with rate-limit benching |
| `agent/agent_cursor.py` | The blue ghost cursor overlay |
| `agent/platform_win.py`, `agent/guard.py` | Standalone OCR, keyboard, mouse, vision, and the Esc/mouse stop guard |
| `tenketsu_one_integration/` | How it plugs into Tenketsu One (Action Map, the all-apps learner) |
| `results/` | Raw benchmark output |

## Credits

Built by Udith (Tenketsu Systems, Hyderabad), with help from AI coding assistants.
Memory by [Hindsight](https://hindsight.ai) (Vectorize). Planning by Groq and Google Gemini; vision fallback by
NVIDIA Nemotron VL. UI Automation via [`uiautomation`](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows).
