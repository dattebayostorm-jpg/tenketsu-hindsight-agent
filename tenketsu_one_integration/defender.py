"""
Tenketsu One Defender: an always-on guard for the user's OWN computer.

    WATCH  -> every 30 s, read-only checks of this PC:
              * inbound connections to risky ports (RDP 3389, SMB 445, SSH 22, WinRM...) from the internet
              * failed Windows logins (brute force)            [needs admin to read the Security log]
              * Microsoft Defender detections
              * new programs added to startup (how malware stays after a restart)
              * risky new downloads (.exe .scr .bat .ps1 ...) with their SHA-256 and the website they came from
              * new open (listening) ports
    PROTECT -> block an attacker's IP in Windows Firewall, only with the user's OK
               (or automatically, only if the user turned auto-block on). Always reversible.
    TRACE   -> collect the clues the attacker left HERE: IP, ports, times, counts, file hashes, download source,
               plus PUBLIC lookups of the attacker's IP (reverse DNS, registry/RDAP: network owner, country, abuse contact).
    REPORT  -> an evidence report with a SHA-256 seal, ready for cybercrime.gov.in / 1930. The USER files it.

What it never does: attack back, scan or break into the attacker, send trap links, or send the user's data
anywhere. The only thing that ever leaves the PC is the attacker's IP, in a public lookup the user asks for.
Tracing a person from an IP is the police's job (they can legally ask the internet provider).
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import ipaddress
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(ROOT, "defender")
STATE = os.path.join(DIR, "state.json")
ALERTS = os.path.join(DIR, "alerts.jsonl")
REPORTS = os.path.join(DIR, "reports")
RULE_PREFIX = "TenketsuDefender-Block-"
INTERVAL = 30
NOWIN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

RISKY_PORTS = {3389: "Remote Desktop (RDP)", 445: "Windows file sharing (SMB)", 139: "NetBIOS", 22: "SSH",
               23: "Telnet", 21: "FTP", 5985: "WinRM", 5986: "WinRM", 5900: "VNC", 135: "Windows RPC",
               18765: "Tenketsu One", 8765: "Tenketsu One"}
RISKY_EXT = {".exe", ".scr", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".msi", ".hta", ".lnk", ".jar", ".wsf", ".com", ".pif"}
BRUTE_LOGINS = 8      # failed logins from one place in one check window = brute force
BRUTE_CONNS = 5       # simultaneous inbound connections from one IP to a risky port

_lock = threading.Lock()
_thread = None
_stop = threading.Event()


# ---------------------------------------------------------------- helpers (tests replace _ps)
def _ps(script, timeout=25):
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, text=True, timeout=timeout, creationflags=NOWIN)
        return {"ok": p.returncode == 0, "out": (p.stdout or "").strip(), "err": (p.stderr or "").strip()}
    except Exception as e:
        return {"ok": False, "out": "", "err": str(e)[:200]}


def _json(out):
    try:
        v = json.loads(out) if out else []
    except ValueError:
        return []
    return v if isinstance(v, list) else [v]


def _now():
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _load():
    try:
        with open(STATE, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    st.setdefault("settings", {"watch": True, "auto_block": False, "notify": True, "allowlist": []})
    st["settings"].setdefault("ai_triage", True)       # Sentinel explains new alerts (local model, nothing leaves the PC)
    st["settings"].setdefault("ai_lang", "English")
    st.setdefault("baseline", {})
    st.setdefault("seen", {})
    st.setdefault("blocked", {})
    st.setdefault("sensors", {})
    return st


def _save(st):
    os.makedirs(DIR, exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATE)


def is_public_ip(ip):
    try:
        a = ipaddress.ip_address(str(ip).split("%")[0])
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_global and not a.is_multicast


def is_admin():
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ---------------------------------------------------------------- alerts
def _alerts():
    out = []
    try:
        with open(ALERTS, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def _write_alerts(items):
    os.makedirs(DIR, exist_ok=True)
    with open(ALERTS, "w", encoding="utf-8") as f:
        for a in items:
            f.write(json.dumps(a, ensure_ascii=False) + "\n")


def _add_alert(st, kind, severity, title, detail, evidence, key, ip=None):
    """Add an alert once per key (the same attacker doing the same thing just updates the count)."""
    items = _alerts()
    for a in items:
        if a.get("key") == key and a.get("status") == "open":
            a["count"] = a.get("count", 1) + 1
            a["last_seen"] = _now()
            a["evidence"].append({"time": _now(), **evidence})
            a["evidence"] = a["evidence"][-50:]
            _write_alerts(items)
            return a, False
    a = {"id": hashlib.sha1(f"{key}{time.time()}".encode()).hexdigest()[:10], "key": key, "kind": kind,
         "severity": severity, "title": title, "detail": detail, "ip": ip, "first_seen": _now(), "last_seen": _now(),
         "count": 1, "status": "open", "evidence": [{"time": _now(), **evidence}], "actions": []}
    items.append(a)
    _write_alerts(items[-500:])
    return a, True


# ---------------------------------------------------------------- sensors (all read-only)
def sense_connections(st):
    r = _ps("$l=@(Get-NetTCPConnection -State Listen -EA SilentlyContinue | % LocalPort | sort -Unique);"
            "$c=Get-NetTCPConnection -State Established,SynReceived -EA SilentlyContinue | "
            "? { $l -contains $_.LocalPort } | select LocalPort,RemoteAddress,RemotePort,State,OwningProcess;"
            "[pscustomobject]@{listen=$l;conns=@($c)} | ConvertTo-Json -Depth 3 -Compress")
    if not r["ok"]:
        return "error: " + r["err"][:80]
    data = (_json(r["out"]) or [{}])[0]
    listen = set(int(p) for p in (data.get("listen") or []) if str(p).isdigit())
    new = []
    per_ip = {}
    for c in data.get("conns") or []:
        ip, port = c.get("RemoteAddress"), int(c.get("LocalPort") or 0)
        if not is_public_ip(ip) or port not in RISKY_PORTS:
            continue
        per_ip.setdefault((ip, port), []).append(c)
    for (ip, port), conns in per_ip.items():
        sev = "high" if len(conns) >= BRUTE_CONNS or port in (3389, 445, 22, 23, 5985, 5986, 5900) else "medium"
        a, fresh = _add_alert(st, "inbound", sev, f"Someone from the internet is connecting to your {RISKY_PORTS[port]}",
                              f"{ip} has {len(conns)} connection(s) to port {port}.",
                              {"remote_ip": ip, "local_port": port, "connections": len(conns),
                               "states": sorted({c.get('State') for c in conns}), "pid": conns[0].get("OwningProcess")},
                              key=f"inbound:{ip}:{port}", ip=ip)
        new.append((a, fresh))
    base = st["baseline"].get("listen")
    if base is None:
        st["baseline"]["listen"] = sorted(listen)
    else:
        for port in sorted(listen - set(base)):
            a, fresh = _add_alert(st, "new_port", "medium", f"A program opened a new door (port {port}) on this PC",
                                  "New listening ports can be normal (a new app) or a backdoor. Check which app it is.",
                                  {"port": port}, key=f"port:{port}")
            new.append((a, fresh))
        st["baseline"]["listen"] = sorted(set(base) | listen)
    return new


def sense_logins(st):
    # Without admin, Windows answers "No events were found" instead of "access denied", which would look like
    # "all clear" while we are actually blind. So say it honestly.
    if not is_admin():
        return "needs admin"
    since = st["seen"].get("logins_since") or (_dt.datetime.now() - _dt.timedelta(minutes=10)).isoformat(timespec="seconds")
    st["seen"]["logins_since"] = _dt.datetime.now().isoformat(timespec="seconds")
    script = ("Get-WinEvent -FilterHashtable @{LogName='Security';Id=4625;StartTime=[datetime]'SINCE'} -MaxEvents 500 -EA Stop | "
              "ForEach-Object { $x=[xml]$_.ToXml(); $d=@{}; $x.Event.EventData.Data | ForEach-Object { $d[$_.Name]=$_.'#text' }; "
              "[pscustomobject]@{t=$_.TimeCreated.ToString('o');ip=$d.IpAddress;user=$d.TargetUserName;type=$d.LogonType} } | "
              "ConvertTo-Json -Compress")
    r = _ps(script.replace("SINCE", since))
    if not r["ok"]:
        if "No events were found" in r["err"]:
            return []
        return "needs admin" if ("unauthorized" in r["err"].lower() or "privilege" in r["err"].lower()) else "error: " + r["err"][:80]
    groups = {}
    for e in _json(r["out"]):
        groups.setdefault(e.get("ip") or "-", []).append(e)
    new = []
    for ip, evs in groups.items():
        if len(evs) < BRUTE_LOGINS:
            continue
        public = is_public_ip(ip)
        a, fresh = _add_alert(st, "brute_force", "high", "Someone is trying to guess your Windows password",
                              f"{len(evs)} failed logins" + (f" from {ip}" if ip not in ("-", "::1", "127.0.0.1") else " on this PC") + ".",
                              {"remote_ip": ip, "failed_logins": len(evs), "users_tried": sorted({e.get('user') or '?' for e in evs})[:10],
                               "first": evs[0].get("t"), "last": evs[-1].get("t")},
                              key=f"brute:{ip}", ip=ip if public else None)
        new.append((a, fresh))
    return new


def sense_defender(st):
    r = _ps("Get-MpThreatDetection -EA Stop | select ThreatID,InitialDetectionTime,ActionSuccess,"
            "@{n='res';e={$_.Resources -join ' | '}},ProcessName | ConvertTo-Json -Compress")
    if not r["ok"]:
        return "needs admin" if "denied" in r["err"].lower() else "error: " + r["err"][:80]
    seen = set(st["seen"].get("defender", []))
    new = []
    names = {}
    for d in _json(r["out"]):
        k = f"{d.get('ThreatID')}:{d.get('InitialDetectionTime')}"
        if k in seen:
            continue
        seen.add(k)
        if not st["seen"].get("defender_init"):
            continue  # first run: remember old detections, don't alarm about them
        tid = d.get("ThreatID")
        if tid not in names:
            n = _ps(f"(Get-MpThreat -ThreatID {int(tid or 0)} -EA SilentlyContinue).ThreatName")
            names[tid] = n["out"] or f"threat {tid}"
        a, fresh = _add_alert(st, "malware", "high", f"Microsoft Defender caught malware: {names[tid]}",
                              "Defender " + ("removed/blocked it." if d.get("ActionSuccess") else "found it but the action may not have worked. Run a full scan."),
                              {"threat": names[tid], "where": (d.get("res") or "")[:300], "process": d.get("ProcessName"),
                               "detected": str(d.get("InitialDetectionTime"))}, key=f"malware:{k}")
        new.append((a, fresh))
    st["seen"]["defender"] = sorted(seen)[-300:]
    st["seen"]["defender_init"] = True
    return new


def _startup_items():
    r = _ps("$o=@(); foreach($k in 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run','HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run',"
            "'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Run'){ $p=Get-ItemProperty $k -EA SilentlyContinue; "
            "if($p){ $p.PSObject.Properties | ? { $_.Name -notlike 'PS*' } | % { $o+=[pscustomobject]@{where=$k;name=$_.Name;cmd=[string]$_.Value} } } };"
            "foreach($d in [Environment]::GetFolderPath('Startup'),[Environment]::GetFolderPath('CommonStartup')){ "
            "Get-ChildItem $d -File -EA SilentlyContinue | % { $o+=[pscustomobject]@{where=$d;name=$_.Name;cmd=$_.FullName} } };"
            "$o | ConvertTo-Json -Compress")
    return _json(r["out"]) if r["ok"] else None


def sense_startup(st):
    items = _startup_items()
    if items is None:
        return "error"
    now = {f"{i.get('where')}|{i.get('name')}": i for i in items}
    base = st["baseline"].get("startup")
    new = []
    if base is not None:
        for k in sorted(set(now) - set(base)):
            i = now[k]
            a, fresh = _add_alert(st, "persistence", "medium", f"A new program was added to startup: {i.get('name')}",
                                  "Malware adds itself here to come back after every restart. If you didn't just install something, check it.",
                                  {"name": i.get("name"), "command": (i.get("cmd") or "")[:300], "where": i.get("where")},
                                  key=f"startup:{k}")
            new.append((a, fresh))
    st["baseline"]["startup"] = sorted(now)
    return new


def _download_source(path):
    """Windows saves where a downloaded file came from (Mark of the Web). Read it, don't trust it blindly."""
    try:
        with open(path + ":Zone.Identifier", encoding="utf-8", errors="ignore") as f:
            info = dict(line.strip().split("=", 1) for line in f if "=" in line)
        return {"zone": info.get("ZoneId"), "from_url": info.get("HostUrl"), "page": info.get("ReferrerUrl")}
    except OSError:
        return {}


def sha256_file(path, limit=200 * 1024 * 1024):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        n = 0
        while chunk := f.read(1 << 20):
            h.update(chunk)
            n += len(chunk)
            if n > limit:
                return None
    return h.hexdigest()


def sense_downloads(st, folder=None):
    folder = folder or os.path.join(os.path.expanduser("~"), "Downloads")
    last = st["seen"].get("downloads_mtime")
    newest = last or time.time()
    new = []
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return "no Downloads folder"
    for e in entries:
        try:
            if not e.is_file() or os.path.splitext(e.name)[1].lower() not in RISKY_EXT:
                continue
            m = e.stat().st_mtime
        except OSError:
            continue
        newest = max(newest, m)
        if last is None or m <= last:
            continue
        src = _download_source(e.path)
        sev = "medium" if src.get("zone") in ("3", "4") else "low"
        try:
            digest = sha256_file(e.path)
        except OSError:
            digest = None
        a, fresh = _add_alert(st, "download", sev, f"New program file downloaded: {e.name}",
                              "Only open it if you trust where it came from. Scan it with Microsoft Defender first.",
                              {"file": e.path, "sha256": digest, "size": e.stat().st_size, **src},
                              key=f"dl:{e.path}:{int(m)}")
        new.append((a, fresh))
    st["seen"]["downloads_mtime"] = newest
    return new


SENSORS = {"connections": sense_connections, "logins": sense_logins, "defender": sense_defender,
           "startup": sense_startup, "downloads": sense_downloads}


# ---------------------------------------------------------------- protect (reversible, needs OK)
def block_ip(ip, reason="", by="user"):
    with _lock:
        st = _load()
        if not is_public_ip(ip):
            return {"ok": False, "error": f"{ip} is not a public internet address. Tenketsu never blocks local/home-network addresses."}
        if ip in st["settings"].get("allowlist", []):
            return {"ok": False, "error": f"{ip} is on your allow list."}
        if ip in st["blocked"]:
            return {"ok": True, "already": True}
        if not is_admin():
            return {"ok": False, "needs_admin": True,
                    "error": "Blocking needs Tenketsu One to run as administrator (right-click > Run as administrator)."}
        name = RULE_PREFIX + ip
        r = _ps(f"New-NetFirewallRule -DisplayName '{name}' -Direction Inbound -Action Block -RemoteAddress '{ip}' -Profile Any | Out-Null; "
                f"New-NetFirewallRule -DisplayName '{name}-out' -Direction Outbound -Action Block -RemoteAddress '{ip}' -Profile Any | Out-Null; 'ok'")
        if not r["ok"]:
            return {"ok": False, "error": r["err"][:200]}
        st["blocked"][ip] = {"time": _now(), "reason": reason, "by": by}
        _save(st)
        items = _alerts()
        for a in items:
            if a.get("ip") == ip:
                a["actions"].append({"time": _now(), "action": f"blocked {ip} in Windows Firewall", "by": by})
        _write_alerts(items)
        hit = next((a for a in items if a.get("ip") == ip), None)
        if hit:
            _remember(hit, "threat-blocked", f"blocked by {by}: {reason}")
        return {"ok": True, "blocked": ip}


def unblock_ip(ip):
    with _lock:
        st = _load()
        if not is_admin():
            return {"ok": False, "needs_admin": True, "error": "Unblocking needs administrator rights."}
        _ps(f"Remove-NetFirewallRule -DisplayName '{RULE_PREFIX}{ip}','{RULE_PREFIX}{ip}-out' -EA SilentlyContinue; 'ok'")
        st["blocked"].pop(ip, None)
        _save(st)
        return {"ok": True, "unblocked": ip}


# ---------------------------------------------------------------- trace (public info about the ATTACKER's IP only)
def lookup(ip):
    """Reverse DNS + RDAP (the public internet registry). Sends nothing but the attacker's IP."""
    if not is_public_ip(ip):
        return {"ip": ip, "note": "not a public internet address"}
    out = {"ip": ip}
    try:
        socket.setdefaulttimeout(4)
        out["reverse_dns"] = socket.gethostbyaddr(ip)[0]
    except Exception:
        out["reverse_dns"] = None
    finally:
        socket.setdefaulttimeout(None)
    try:
        req = urllib.request.Request(f"https://rdap.org/ip/{ip}", headers={"User-Agent": "TenketsuDefender/1.0",
                                                                             "Accept": "application/rdap+json"})
        d = json.load(urllib.request.urlopen(req, timeout=8))
        out["network"] = d.get("name")
        out["range"] = f"{d.get('startAddress')} - {d.get('endAddress')}"
        out["country"] = d.get("country")
        abuse = []
        for ent in d.get("entities") or []:
            for sub in [ent] + (ent.get("entities") or []):
                if "abuse" in (sub.get("roles") or []):
                    for v in (sub.get("vcardArray") or [None, []])[1]:
                        if v and v[0] == "email":
                            abuse.append(v[3])
        out["abuse_contact"] = sorted(set(abuse))[:3]
        out["registry_source"] = "rdap.org"
    except Exception as e:
        out["lookup_error"] = str(e)[:120]
    return out


# ---------------------------------------------------------------- report
def report(alert_ids=None, do_lookup=True):
    items = [a for a in _alerts() if not alert_ids or a["id"] in alert_ids]
    if not items:
        return {"ok": False, "error": "no alerts to report"}
    ips = sorted({a["ip"] for a in items if a.get("ip")})
    looks = {ip: lookup(ip) for ip in ips} if do_lookup else {}
    lines = ["# Cyber incident evidence report", "",
             f"Made by Tenketsu One Defender on {_now()} (computer: {socket.gethostname()}).",
             "Everything below was recorded on the victim's own computer. Nothing was done to the attacker's systems.", "",
             "## Summary", ""]
    for a in items:
        lines.append(f"- **[{a['severity'].upper()}] {a['title']}**: {a['detail']} "
                     f"(first {a['first_seen']}, last {a['last_seen']}, seen {a['count']}x)")
    if ips:
        lines += ["", "## Attacker addresses (public registry info)", "",
                  "| IP | Reverse DNS | Network | Country | Abuse contact |", "|---|---|---|---|---|"]
        for ip in ips:
            L = looks.get(ip, {})
            lines.append(f"| {ip} | {L.get('reverse_dns') or '-'} | {L.get('network') or '-'} | {L.get('country') or '-'} | "
                         f"{', '.join(L.get('abuse_contact') or []) or '-'} |")
        lines.append("\nAn IP address does not name a person. The police can ask the internet provider who used it at these times.")
    lines += ["", "## Timeline and raw evidence", ""]
    for a in items:
        lines.append(f"### {a['title']} (alert {a['id']})")
        for ev in a["evidence"]:
            lines.append("- " + ", ".join(f"{k}: {v}" for k, v in ev.items() if v not in (None, "", [])))
        for act in a.get("actions", []):
            lines.append(f"- ACTION {act['time']}: {act['action']} (by {act['by']})")
        lines.append("")
    lines += ["## What to do now", "",
              "1. If money was lost: call **1930** right away (the first hours matter most).",
              "2. File a complaint at **https://cybercrime.gov.in** and attach this report.",
              "3. Do not delete the files, messages or logs mentioned here. They are evidence.",
              "4. Change passwords from a safe device and turn on 2-step verification.", ""]
    body = "\n".join(lines)
    seal = hashlib.sha256(body.encode("utf-8")).hexdigest()
    body += f"\n---\nSHA-256 of this report above this line: `{seal}`\n(If even one character is changed, this number changes. Keep the original file.)\n"
    os.makedirs(REPORTS, exist_ok=True)
    name = "incident-" + _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(REPORTS, name + ".md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    with open(os.path.join(REPORTS, name + ".json"), "w", encoding="utf-8") as f:
        json.dump({"alerts": items, "lookups": looks, "sha256": seal}, f, indent=1, ensure_ascii=False)
    return {"ok": True, "path": path, "sha256": seal, "text": body, "police_url": "https://cybercrime.gov.in", "helpline": "1930"}


# ---------------------------------------------------------------- Sentinel: the local AI analyst
# Tenketsu Sentinel = DeepHat-V1-7B fine-tuned by us (finetune/sentinel). It runs in Ollama on THIS PC, so the alert
# never leaves the computer. It only ADVISES: a block still needs the user's OK (or the rule-based auto-block),
# and it can never pick an IP to block that isn't the alert's own public IP.
SENTINEL_MODEL = os.environ.get("TENKETSU_SENTINEL", "tenketsu-sentinel")
OLLAMA = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not OLLAMA.startswith("http"):
    OLLAMA = "http://" + OLLAMA
SENTINEL_SYS = ("You are Tenketsu Sentinel, the security brain of Tenketsu One's Defender. You protect the user's OWN computer. "
                "For an ALERT, answer ONLY with JSON: {\"verdict\": \"real_attack\"|\"suspicious\"|\"likely_safe\", \"confidence\": 0-100, "
                "\"why\": \"...\", \"do_now\": [\"...\"], \"block_ip\": \"<ip>\" or null, \"explain\": \"...\"}. block_ip is only ever a "
                "public internet IP of an attacker. \"explain\" is 1-3 simple sentences for a non-expert, in the language asked. You never "
                "attack anyone back; reporting goes to cybercrime.gov.in or 1930 in India.")
AI_LANGS = ("English", "Hinglish", "Telugu-English")
_ai_lock = threading.Lock()


def _ollama_chat(model, messages, timeout=240):
    """One non-streaming chat call to the local Ollama (tests replace this)."""
    body = {"model": model, "stream": False, "messages": messages, "options": {"temperature": 0.2, "num_predict": 400}}
    req = urllib.request.Request(OLLAMA + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["message"]["content"]


def _ollama_models():
    try:
        with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=3) as r:
            return [m["name"] for m in json.loads(r.read()).get("models", [])]
    except Exception:
        return None


def sentinel_available():
    names = _ollama_models()
    if names is None:
        return False
    return any(n == SENTINEL_MODEL or n.split(":")[0] == SENTINEL_MODEL for n in names)


def _clean_verdict(txt, alert):
    """Parse + sanitise the model's JSON. The model can't widen what Defender does."""
    import re
    m = re.search(r"\{.*\}", txt or "", re.S)
    try:
        j = json.loads(m.group(0)) if m else None
    except ValueError:
        j = None
    if not isinstance(j, dict) or j.get("verdict") not in ("real_attack", "suspicious", "likely_safe"):
        return None
    try:
        conf = max(0, min(100, int(j.get("confidence", 50))))
    except (TypeError, ValueError):
        conf = 50
    ip = j.get("block_ip")
    # only ever the alert's own attacker IP, only if public, never an allow-listed one
    allow = _load()["settings"].get("allowlist", [])
    if not (ip and ip == alert.get("ip") and is_public_ip(ip) and ip not in allow):
        ip = None
    do_now = [str(x)[:200] for x in (j.get("do_now") or []) if isinstance(x, (str, int, float))][:6]
    return {"verdict": j["verdict"], "confidence": conf, "why": str(j.get("why", ""))[:600],
            "do_now": do_now, "block_ip": ip, "explain": str(j.get("explain", ""))[:600]}


def triage(alert_id, lang=None):
    """Ask Sentinel about one alert. Saves the answer on the alert and returns it."""
    lang = lang if lang in AI_LANGS else _load()["settings"].get("ai_lang", "English")
    a = next((x for x in _alerts() if x.get("id") == alert_id), None)
    if not a:
        return {"ok": False, "error": "no such alert"}
    if not sentinel_available():
        return {"ok": False, "error": f"Sentinel model '{SENTINEL_MODEL}' isn't installed in Ollama yet"}
    ev = dict((a.get("evidence") or [{}])[-1])
    ev.pop("time", None)
    compact = {"kind": a["kind"], "severity": a["severity"], "title": a["title"], "detail": a["detail"],
               "ip": a.get("ip"), "count": a.get("count", 1), "evidence": [ev]}
    msgs = [{"role": "system", "content": SENTINEL_SYS},
            {"role": "user", "content": "ALERT:\n" + json.dumps(compact, ensure_ascii=False) + "\nExplain in: " + lang}]
    t0 = time.time()
    with _ai_lock:                                  # one model call at a time (a 7B model fills the GPU)
        try:
            raw = _ollama_chat(SENTINEL_MODEL, msgs)
        except Exception as e:
            return {"ok": False, "error": "Sentinel didn't answer: " + str(e)[:120]}
    v = _clean_verdict(raw, a)
    if not v:
        return {"ok": False, "error": "Sentinel's answer wasn't valid"}
    v.update(model=SENTINEL_MODEL, lang=lang, time=_now(), seconds=round(time.time() - t0, 1))
    with _lock:
        items = _alerts()
        for x in items:
            if x.get("id") == alert_id:
                x["sentinel"] = v
        _write_alerts(items)
    _remember(alert_id, "verdict", json.dumps({k: v.get(k) for k in ("verdict", "risk", "summary", "what_to_do")
                                                if v.get(k)}, ensure_ascii=False)[:400])
    return {"ok": True, "id": alert_id, **v}


def _auto_triage(alerts):
    for a in alerts:
        try:
            triage(a["id"])
        except Exception as e:
            print("  Sentinel triage failed:", str(e)[:100])


def _set_memory(alert_id, h):
    with _lock:
        items = _alerts()
        for x in items:
            if x.get("id") == alert_id:
                x["memory"] = {"seen_before": h["seen"], "dismissed_as_safe": h["false_alarms"],
                               "blocked_as_threat": h["threats"], "notes": h["notes"][:5]}
        _write_alerts(items)


def _remember(alert_or_id, event, note=""):
    try:
        import hindsight_mem as hm
        a = alert_or_id if isinstance(alert_or_id, dict) else next(
            (x for x in _alerts() if x.get("id") == alert_or_id), None)
        if a:
            hm.bg(hm.remember_alert, a, event, note)
    except Exception:
        pass


# ---------------------------------------------------------------- the 24/7 loop
def _notify(a):
    try:
        if sys.platform == "win32":
            import pc_control
            pc_control.notify("🛡️ Tenketsu Defender", a["title"][:180])
    except Exception:
        pass


def tick():
    """One round of checks. Returns the new alerts."""
    with _lock:
        st = _load()
        fresh_alerts = []
        for name, fn in SENSORS.items():
            try:
                res = fn(st)
            except Exception as e:
                res = "error: " + str(e)[:80]
            if isinstance(res, str):
                st["sensors"][name] = res
                continue
            st["sensors"][name] = "ok"
            fresh_alerts += [a for a, fresh in res if fresh]
        st["last_tick"] = _now()
        _save(st)
    s = st["settings"]
    for a in fresh_alerts:
        quiet = False
        try:  # Hindsight memory (HWH 17 Dec): have we seen this exact alert / attacker before?
            import hindsight_mem as hm
            h = hm.alert_history(a)
            if h["seen"] or h["false_alarms"] or h["threats"]:
                _set_memory(a["id"], h)
            # a MEDIUM alert the owner already dismissed as safe twice: keep it in the list, skip the pop-up.
            # HIGH alerts always pop up: memory never hides real danger.
            quiet = a["severity"] == "medium" and h["false_alarms"] >= 2 and not h["threats"]
            hm.bg(hm.remember_alert, a, "seen")
        except Exception:
            pass
        if a["severity"] in ("high", "medium") and s.get("notify", True) and not quiet:
            _notify(a)
        if a["severity"] == "high" and a.get("ip") and s.get("auto_block"):
            block_ip(a["ip"], reason=a["title"], by="auto-block")
    todo = [a for a in fresh_alerts if a["severity"] in ("high", "medium")]
    if todo and s.get("ai_triage", True) and sentinel_available():
        threading.Thread(target=_auto_triage, args=(todo[:10],), daemon=True, name="sentinel").start()
    return fresh_alerts


def _loop():
    while not _stop.is_set():
        try:
            tick()
        except Exception as e:
            print("  Defender tick failed:", str(e)[:100])
        _stop.wait(INTERVAL)


def start():
    global _thread
    if _thread and _thread.is_alive():
        return {"ok": True, "running": True}
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="defender")
    _thread.start()
    return {"ok": True, "running": True}


def stop():
    _stop.set()
    return {"ok": True, "running": False}


def autostart():
    if _load()["settings"].get("watch", True):
        return start()
    return {"ok": True, "running": False}


def settings(**kw):
    with _lock:
        st = _load()
        s = st["settings"]
        for k in ("watch", "auto_block", "notify", "ai_triage"):
            if k in kw:
                s[k] = bool(kw[k])
        if kw.get("ai_lang") in AI_LANGS:
            s["ai_lang"] = kw["ai_lang"]
        if "allowlist" in kw:
            s["allowlist"] = [ip for ip in kw["allowlist"] if isinstance(ip, str)][:100]
        _save(st)
    if "watch" in kw:
        (start if s["watch"] else stop)()
    return status()


def dismiss(alert_id):
    with _lock:
        items = _alerts()
        hit = None
        for a in items:
            if a["id"] == alert_id:
                a["status"] = "dismissed"
                hit = a
        _write_alerts(items)
    if hit:
        _remember(hit, "false-alarm")
    return {"ok": True}


def status():
    st = _load()
    items = _alerts()
    open_ = [a for a in items if a.get("status") == "open"]
    open_.sort(key=lambda a: a["last_seen"], reverse=True)                               # newest first...
    open_.sort(key=lambda a: {"high": 0, "medium": 1, "low": 2}.get(a["severity"], 3))   # ...within each severity
    return {"running": bool(_thread and _thread.is_alive()), "admin": is_admin(), "settings": st["settings"],
            "sensors": st["sensors"], "last_tick": st.get("last_tick"), "blocked": st["blocked"],
            "open": len(open_), "high": sum(a["severity"] == "high" for a in open_),
            "alerts": [{k: a.get(k) for k in ("id", "severity", "title", "detail", "ip", "first_seen", "last_seen",
                                               "count", "kind", "actions", "sentinel")} for a in open_[:50]],
            "sentinel": {"model": SENTINEL_MODEL, "installed": sentinel_available()}}
