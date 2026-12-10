"""Spam lock for the website Prompt Library.

If a member asks for prompts too fast (default: 3 tries within 20 seconds), their prompt access is
locked for a while. They see a notice on the Prompts page and can send an appeal explaining what
happened. The owner changes the rules, unlocks, changes the lock time or answers appeals on the
dashboard (Prompts page). The owner's own accounts are never locked.
"""
import json
import time
from collections import defaultdict, deque

import db

UNITS = {"minutes": 60, "hours": 3600, "days": 86400, "months": 2592000}
_hits: dict[str, deque] = defaultdict(deque)


def config() -> dict:
    def num(key, default):
        v = db.get_setting(key, str(default))
        return int(v) if str(v).isdigit() else default
    return {"on": db.get_setting("pspam_on", "1") == "1", "tries": max(2, num("pspam_tries", 3)),
            "window": max(5, num("pspam_window", 20)), "lock": num("pspam_lock", 3600),
            "unit": db.get_setting("pspam_unit", "hours") or "hours"}


def _key(username: str) -> str:
    return f"plock:{username}"[:50]


def _load(username: str) -> dict | None:
    try:
        rec = json.loads(db.get_setting(_key(username), "") or "null")
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None


def _store(username: str, rec: dict | None) -> None:
    db.set_setting(_key(username), json.dumps(rec) if rec else "")


def get_lock(username: str) -> dict | None:
    """The member's lock if it's still active (until 0 = until the owner unlocks), else None."""
    rec = _load(username)
    if not rec or rec.get("unlocked"):
        return None
    until = float(rec.get("until") or 0)
    if until and until <= time.time():
        return None
    rec["left"] = int(until - time.time()) if until else 0
    return rec


def lock(username: str, secs: int, reason: str) -> dict:
    now = time.time()
    rec = {"at": now, "until": (now + secs) if secs > 0 else 0, "reason": reason[:200], "appeal": None}
    _store(username, rec)
    _hits.pop(username, None)
    return rec


def note_attempt(username: str) -> dict | None:
    """Count one prompt request. Returns the new lock if this request crossed the spam limit."""
    cfg = config()
    if not cfg["on"]:
        return None
    now = time.time()
    q = _hits[username]
    q.append(now)
    while q and now - q[0] > cfg["window"]:
        q.popleft()
    if len(q) >= cfg["tries"]:
        return lock(username, cfg["lock"], f"{len(q)} prompt requests within {cfg['window']} seconds")
    return None


def unlock(username: str, note: str = "") -> None:
    rec = _load(username)
    if not rec:
        return
    rec["unlocked"] = time.time()
    if rec.get("appeal") and rec["appeal"].get("status") == "pending":
        rec["appeal"]["status"] = "approved"
        rec["appeal"]["reply"] = note[:300]
    _store(username, rec)
    _hits.pop(username, None)


def set_lock_time(username: str, secs: int) -> None:
    rec = _load(username)
    if not rec:
        return
    rec.pop("unlocked", None)
    rec["until"] = (time.time() + secs) if secs > 0 else 0
    _store(username, rec)


def appeal(username: str, text: str) -> str:
    """Saves the member's explanation. Returns '' on success, or why it wasn't accepted."""
    rec = _load(username)
    if not rec or not get_lock(username):
        return "Your prompt access isn't locked."
    text = " ".join(text.split())[:1000]
    if len(text) < 20:
        return "Explain what happened in at least 20 characters."
    ap = rec.get("appeal") or {}
    if ap.get("status") == "pending":
        return "Your appeal is already waiting for the owner."
    if ap.get("status") == "denied" and ap.get("count", 1) >= 2:
        return "You already appealed twice for this lock. Wait for it to end."
    rec["appeal"] = {"text": text, "at": time.time(), "status": "pending", "reply": "",
                     "count": int(ap.get("count", 0)) + 1}
    _store(username, rec)
    return ""


def deny(username: str, reply: str = "") -> None:
    rec = _load(username)
    if rec and rec.get("appeal"):
        rec["appeal"]["status"] = "denied"
        rec["appeal"]["reply"] = reply[:300]
        _store(username, rec)


def all_locks() -> list[dict]:
    """Active locks plus recently ended ones with an appeal, newest first."""
    out = []
    for k in db.settings_with_prefix("plock:"):
        username = k[len("plock:"):]
        rec = _load(username)
        if not rec:
            continue
        active = get_lock(username)
        if not active and time.time() - float(rec.get("at", 0)) > 7 * 86400:
            continue
        rec["username"], rec["active"] = username, bool(active)
        rec["left"] = active["left"] if active else 0
        out.append(rec)
    out.sort(key=lambda r: (not r["active"], -(r.get("appeal") or {}).get("at", 0) if r.get("appeal") else 0,
                            -float(r.get("at", 0))))
    return out


def fmt_left(secs: int) -> str:
    return db.fmt_wait(secs) if secs > 0 else "until the owner unlocks it"
