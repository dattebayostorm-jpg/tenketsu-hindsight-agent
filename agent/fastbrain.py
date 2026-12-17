"""Fast-only LLM chain for planning (standalone build). Keys come from .env / environment, one key per provider.

Measured on the same planning prompt (17 Dec 2026): Groq gpt-oss-120b ~0.8 s, Groq gpt-oss-20b ~0.6 s,
Gemini Flash Lite ~0.6-1.5 s. A provider that answers 429 is benched for 60 s and the next one answers.
"""
import json
import time
import urllib.error
import urllib.request

from platform_win import env

CHAIN = [
    ("Groq", "https://api.groq.com/openai/v1/chat/completions", "GROQ_API_KEY", "openai/gpt-oss-120b"),
    ("Groq", "https://api.groq.com/openai/v1/chat/completions", "GROQ_API_KEY", "openai/gpt-oss-20b"),
    ("Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "GEMINI_API_KEY",
     "gemini-flash-lite-latest"),
]
_BENCH = {}


def complete(prompt, max_tokens=600, temperature=0.1, strong=False):
    """(text, label) from the first fast provider that answers."""
    errors = []
    for name, url, keyname, model in CHAIN:
        key = env(keyname)
        if not key or _BENCH.get(model, 0) > time.time():
            continue
        body = {"model": model, "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens, "temperature": temperature}
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={
            "Authorization": "Bearer " + key, "Content-Type": "application/json",
            "User-Agent": "tenketsu-hindsight-agent"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                txt = json.loads(r.read().decode())["choices"][0]["message"]["content"] or ""
            if txt.strip():
                return txt, "%s · %s" % (name, model)
        except urllib.error.HTTPError as e:
            _BENCH[model] = time.time() + (60 if e.code == 429 else 300)
            errors.append("%s %s: HTTP %s" % (name, model, e.code))
        except Exception as e:
            _BENCH[model] = time.time() + 20
            errors.append("%s %s: %s" % (name, model, str(e)[:80]))
    raise RuntimeError("no fast LLM answered (add GROQ_API_KEY or GEMINI_API_KEY to .env): " + "; ".join(errors))
