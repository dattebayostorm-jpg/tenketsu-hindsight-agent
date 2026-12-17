# How the agent plugs into Tenketsu One

These files are copies from Tenketsu One (my full assistant), included so the memory wiring can be checked.
They import other Tenketsu One modules, so they do not run on their own: the standalone agent is in `../agent/`.

| Where | Hindsight hook |
|---|---|
| **Chat** (`server.py`, `_inject_memory`) | Every message: `hindsight_mem.chat_context()` recalls facts about the person from the `tk-user` bank (2.5 s timeout, ~0.6–1 s in practice) and adds them to the system prompt; the message is retained in the background. |
| **Chat → desktop** (`toolbrain.py`, `desktop_task` tool) | The chat brain calls `fastagent.do_goal(goal)` first: picks the app from the sentence, opens it if needed, runs the agent. The older screenshot agent is only the fallback. |
| **Action Map** (`actionmap.py`) | `plan()` asks `hindsight_mem.task_memory()` for an exact replay or hints; `run()` retains the outcome with the exact steps. Presses go through UI Automation first (`press_fast`). |
| **All-apps learner** (`learn_all_apps.py`) | Opens each everyday/dev app, writes 4 navigation tasks, runs each in navigation-only safe mode, then replays it from memory to prove it was learned. |
| **Defender** (`defender.py`) | New alert → `alert_history()` (seen before? dismissed as safe? blocked?) attached to the alert; dismiss → retained as `false-alarm`; firewall block → `threat-blocked`; security model verdict → `verdict`. Medium alerts dismissed twice skip the pop-up; high alerts always pop up. |
