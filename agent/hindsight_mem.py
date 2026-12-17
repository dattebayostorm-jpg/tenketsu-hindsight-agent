"""Hindsight memory for Tenketsu One (HackwithHyderabad 4.0).

Three banks, one per part of Tenketsu One:
  tk-user      facts + preferences about the person (from chat)
  tk-workflows how desktop/browser tasks were done, how long, what failed
  tk-defender  security incidents and how they were handled

retain()  -> store an experience
recall()  -> pull relevant memories before acting
reflect() -> ask Hindsight to reason over memories ("what's the fastest way to do X?")

If HINDSIGHT_API_KEY is missing or the network is down, retains are queued to
hindsight_queue.jsonl and flushed later, and recall falls back to local memory.py,
so Tenketsu One never breaks because memory is offline.

Config (env vars or .env next to this file):
  HINDSIGHT_API_KEY   from the Hindsight cloud dashboard
  HINDSIGHT_URL       default https://api.hindsight.ai
"""
import json
import os
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
QUEUE = os.path.join(HERE, "hindsight_queue.jsonl")

BANKS = {
    "user": ("tk-user", "Remember facts, preferences and ongoing projects of the person "
             "Tenketsu One works for, so it can personalise every answer."),
    "workflows": ("tk-workflows", "Remember how desktop and browser tasks were completed: "
                  "the steps, which buttons/controls worked, how long it took, what failed "
                  "and why, so the same task is faster and safer next time."),
    "defender": ("tk-defender", "Remember security incidents on this computer: what was "
                 "detected, what action was taken, and whether it was a false alarm, so "
                 "repeat threats are handled instantly and false alarms are not repeated."),
}


def _env(name, default=""):
    v = os.environ.get(name)
    if v:
        return v
    for p in (os.path.join(HERE, ".env"), os.path.join(HERE, "..", ".env")):   # agent/.env or the repo root
        if os.path.exists(p):
            for line in open(p, encoding="utf-8", errors="ignore"):
                if line.strip().startswith(name + "="):
                    return line.split("=", 1)[1].strip().strip('"')
    return default


import threading as _th

_local = _th.local()   # one client per thread: the SDK's HTTP session is tied to the thread's event loop
_ready_banks = set()


def client():
    c = getattr(_local, "client", None)
    if c is None:
        key = _env("HINDSIGHT_API_KEY")
        if not key:
            return None
        from hindsight_client import Hindsight
        c = Hindsight(base_url=_env("HINDSIGHT_URL", "https://api.hindsight.ai"),
                      api_key=key, timeout=60, max_attempts=2)
        _local.client = c
    return c


def enabled():
    return client() is not None


def _bank(kind):
    bank_id, mission = BANKS.get(kind, BANKS["user"])
    c = client()
    if c and bank_id not in _ready_banks:
        try:
            c.create_bank(bank_id, name=bank_id, mission=mission)
        except Exception:
            pass  # already exists
        _ready_banks.add(bank_id)
    return bank_id


def _queue(rec):
    with open(QUEUE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def retain(kind, content, context="", tags=None, metadata=None):
    """Store one experience. Never raises."""
    rec = {"kind": kind, "content": content, "context": context,
           "tags": tags or [], "metadata": {k: str(v) for k, v in (metadata or {}).items()},
           "ts": datetime.now(timezone.utc).isoformat()}
    c = client()
    if not c:
        _queue(rec)
        return {"ok": False, "queued": True}
    try:
        c.retain(_bank(kind), content, timestamp=rec["ts"], context=context or None,
                 tags=rec["tags"] or None, metadata=rec["metadata"] or None, retain_async=True)
        return {"ok": True}
    except Exception as e:
        _queue(rec)
        return {"ok": False, "queued": True, "error": str(e)[:200]}


def flush():
    """Send queued retains once the key/network is back."""
    c = client()
    if not c or not os.path.exists(QUEUE):
        return 0
    rows = [json.loads(l) for l in open(QUEUE, encoding="utf-8") if l.strip()]
    left, sent = [], 0
    for r in rows:
        try:
            c.retain(_bank(r["kind"]), r["content"], timestamp=r["ts"],
                     context=r.get("context") or None, tags=r.get("tags") or None,
                     metadata=r.get("metadata") or None, retain_async=True)
            sent += 1
        except Exception:
            left.append(r)
    with open(QUEUE, "w", encoding="utf-8") as f:
        for r in left:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return sent


def recall(kind, query, tags=None, max_tokens=1500):
    """Return a list of memory strings relevant to query."""
    c = client()
    if c:
        try:
            r = c.recall(_bank(kind), query, max_tokens=max_tokens, budget="mid",
                         tags=tags or None)
            return [x.text for x in (r.results or []) if getattr(x, "text", None)]
        except Exception:
            pass
    try:  # offline fallback: local keyword memory
        import memory
        ctx = memory.context(query, limit=8)
        return [ctx] if ctx else []
    except Exception:
        return []


def reflect(kind, question, context=""):
    """Ask Hindsight to reason over a bank. Returns text ('' if unavailable)."""
    c = client()
    if not c:
        return ""
    try:
        r = c.reflect(_bank(kind), question, budget="mid", context=context or None)
        return getattr(r, "text", "") or ""
    except Exception:
        return ""


# ---------- helpers the rest of Tenketsu One calls ----------

def remember_chat(user_text, reply=""):
    """After each chat turn: let Hindsight extract facts about the user."""
    if len(user_text.strip()) < 8:
        return
    body = f"User said: {user_text}"
    if reply:
        body += f"\nTenketsu One replied: {reply[:600]}"
    retain("user", body, context="chat turn")


def _goal_tag(goal):
    """Tag for an EXACT goal: readable start + a fingerprint of the whole text, so two long goals that begin the
    same way (same first words, different numbers) never share a replay."""
    import hashlib
    import re
    norm = re.sub(r"[^a-z0-9]+", "-", goal.lower()).strip("-")
    return "goal:" + norm[:40] + "-" + hashlib.sha1(norm.encode()).hexdigest()[:10]


def replay_steps(goal, app, seconds=4):
    """Exact past SUCCESS for this same goal+app? Return its steps (skip planning)."""
    if not enabled():
        return None
    tags = ["app:" + app.lower(), "ok", _goal_tag(goal)]

    def _go():
        r = client().recall(_bank("workflows"), goal, max_tokens=1000, budget="low",
                            tags=tags, tags_match="all_strict")
        for x in (r.results or []):
            s = (x.metadata or {}).get("steps")
            if s:
                return json.loads(s)
        return None
    return with_timeout(_go, seconds)


def task_memory(goal, app, seconds=2.0):
    """ONE fast recall before a task (no slow reflect): returns (replay_steps or None, hint_lines).
    replay = an exact past SUCCESS of this same goal in this app; hints = other relevant past experiences."""
    if not enabled():
        return None, []
    gtag = _goal_tag(goal)

    def _go():
        r = client().recall(_bank("workflows"), goal, max_tokens=1200, budget="low",
                            tags=["app:" + app.lower()] if app else None)
        replay, hints = None, []
        for x in (r.results or []):
            md, tg = (x.metadata or {}), (x.tags or [])
            if replay is None and gtag in tg and "ok" in tg and md.get("steps"):
                try:
                    replay = json.loads(md["steps"])
                except Exception:
                    pass
            if x.text and len(hints) < 8:
                hints.append(x.text)
        return replay, hints
    out = with_timeout(_go, seconds)
    return out if out else (None, [])


def similar_success(goal, app, seconds=2.5):
    """A past SUCCESSFUL task in this app that looks like `goal` but isn't identical (e.g. same budget, other
    numbers): returns {"goal": its goal, "steps": its steps} to use as a template, or None."""
    if not enabled():
        return None
    gtag = _goal_tag(goal)

    def _go():
        r = client().recall(_bank("workflows"), goal, max_tokens=2000, budget="low",
                            tags=["app:" + app.lower(), "verified"], tags_match="all_strict")
        for x in (r.results or []):
            md, tg = (x.metadata or {}), (x.tags or [])
            if gtag in tg or not md.get("steps") or not md.get("goal"):
                continue
            try:
                steps = json.loads(md["steps"])
            except Exception:
                continue
            if len(steps) >= 2:
                return {"goal": md["goal"], "steps": steps}
        return None
    return with_timeout(_go, seconds)


def remember_verified(goal, steps, seconds, app, check=""):
    """A task whose RESULT was checked in the app (not just 'every step ran'): the only kind used as a template."""
    retain("workflows", "VERIFIED task: %s\nApp: %s\nResult checked in the app: %s\nSteps: %s" %
           (goal, app, check, json.dumps(steps, ensure_ascii=False)[:2500]), context="verified task outcome",
           tags=["app:" + app.lower(), "ok", "verified", _goal_tag(goal)],
           metadata={"goal": goal, "steps": json.dumps(steps, ensure_ascii=False), "seconds": round(seconds, 1),
                     "ok": True})


def warm():
    """Open the HTTPS connections early (each worker thread has its own client), so the first task is fast."""
    if not enabled():
        return
    for _ in range(2):
        _pool().submit(_safe, lambda: client().recall(_bank("workflows"), "warm up", max_tokens=64, budget="low"))


def remember_task(goal, steps, ok, seconds, app="", error="", raw_steps=None):
    """After a desktop/browser task: store how it went."""
    lines = [f"Task: {goal}", f"App: {app or 'unknown'}",
             f"Result: {'SUCCESS' if ok else 'FAILED'} in {seconds:.1f}s"]
    if steps:
        lines.append("Steps that were used:")
        lines += [f"  {i+1}. {s}" for i, s in enumerate(steps[:30])]
    if error:
        lines.append(f"Failure reason: {error}")
    meta = {"seconds": round(seconds, 1), "ok": ok, "goal": goal}
    if ok and raw_steps:
        meta["steps"] = json.dumps(raw_steps, ensure_ascii=False)
    retain("workflows", "\n".join(lines), context="desktop task outcome",
           tags=[t for t in ["app:" + app.lower() if app else "", "ok" if ok else "failed",
                             _goal_tag(goal)] if t],
           metadata=meta)


def plan_hint(goal, app=""):
    """Before a task: what do we already know about doing this?"""
    mems = recall("workflows", goal, tags=["app:" + app.lower()] if app else None)
    if not mems:
        return ""
    advice = reflect("workflows",
                     f"I am about to do this task: '{goal}'. Based on past attempts, list the "
                     "fastest known steps and any steps that failed before and must be avoided. "
                     "Be short.")
    return advice or "\n".join(mems[:6])


def _alert_tags(alert):
    import hashlib
    t = ["kind:" + str(alert.get("kind", "?")),
         "key:" + hashlib.sha1(str(alert.get("key", "")).encode()).hexdigest()[:12]]
    if alert.get("ip"):
        t.append("ip:" + str(alert["ip"]))
    return t


def remember_alert(alert, event, note=""):
    """Defender memory. event: seen | false-alarm | threat-blocked | verdict"""
    lines = [f"Security alert ({alert.get('severity', '?')}): {alert.get('title', '')}",
             f"Kind: {alert.get('kind', '?')}" + (f", attacker IP {alert['ip']}" if alert.get("ip") else ""),
             f"Detail: {str(alert.get('detail', ''))[:300]}"]
    lines.append({"seen": "Event: the alert fired on this PC.",
                  "false-alarm": "Event: the owner reviewed it and DISMISSED it as a false alarm (safe).",
                  "threat-blocked": "Event: treated as a REAL THREAT; the attacker IP was blocked in the firewall.",
                  "verdict": "Event: the Sentinel security model gave its verdict."}.get(event, "Event: " + event))
    if note:
        lines.append("Note: " + str(note)[:400])
    tags = _alert_tags(alert) + ["event:" + event]
    if event == "false-alarm":
        tags.append("false-alarm")
    if event == "threat-blocked":
        tags.append("threat")
    retain("defender", "\n".join(lines), context="defender " + event, tags=tags,
           metadata={"alert_id": alert.get("id", ""), "event": event, "severity": alert.get("severity", "")})


def alert_history(alert, seconds=3.0):
    """What memory says about this same alert (same key or same attacker IP) from the past."""
    empty = {"seen": 0, "false_alarms": 0, "threats": 0, "notes": []}
    if not enabled():
        return empty
    tags = [t for t in _alert_tags(alert) if t.startswith(("key:", "ip:"))]

    def _go():
        r = client().recall(_bank("defender"), str(alert.get("title", "")), max_tokens=1200, budget="low",
                            tags=tags, tags_match="any_strict")
        h = {"seen": 0, "false_alarms": 0, "threats": 0, "notes": []}
        seen_ids = set()
        for x in (r.results or []):
            md, tg = (x.metadata or {}), (x.tags or [])
            k = (md.get("alert_id"), md.get("event"))   # one retain can become several facts: count it once
            if k in seen_ids:
                continue
            seen_ids.add(k)
            ev = md.get("event") or next((t[6:] for t in tg if t.startswith("event:")), "")
            if ev == "seen":
                h["seen"] += 1
            elif ev == "false-alarm":
                h["false_alarms"] += 1
            elif ev == "threat-blocked":
                h["threats"] += 1
            if x.text and len(h["notes"]) < 5:
                h["notes"].append(x.text)
        return h
    return with_timeout(_go, seconds) or empty


def bg(fn, *a, **kw):
    """Run a memory write in the background so Tenketsu One never waits on it."""
    _pool().submit(_safe, fn, *a, **kw)


def _safe(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except Exception:
        return None


def with_timeout(fn, seconds, *a, **kw):
    """Call fn but give up after `seconds` (returns None). Keeps chat snappy."""
    fut = _pool().submit(_safe, fn, *a, **kw)
    try:
        return fut.result(timeout=seconds)
    except Exception:
        return None


_POOL = None


def _pool():
    """Long-lived worker threads, so each keeps its own reusable client."""
    global _POOL
    if _POOL is None:
        import concurrent.futures as cf
        _POOL = cf.ThreadPoolExecutor(max_workers=2, thread_name_prefix="hindsight")
    return _POOL


def chat_context(user_text, seconds=2.5):
    """Hindsight memories about the user for this message (fast, may be empty)."""
    if not enabled() or len(user_text.strip()) < 4:
        return ""
    mems = with_timeout(recall, seconds, "user", user_text, None, 800) or []
    return "\n".join("- " + m for m in mems[:8])


def status():
    q = sum(1 for _ in open(QUEUE, encoding="utf-8")) if os.path.exists(QUEUE) else 0
    return {"enabled": enabled(), "queued": q, "banks": [b for b, _ in BANKS.values()]}


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "flush":
        print("flushed", flush())
    else:
        print(json.dumps(status(), indent=2))
