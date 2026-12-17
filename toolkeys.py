"""One-time access keys for member tools, like DAVID_5522-48271935.

The owner makes keys on the dashboard; a member enters one once and it unlocks that tool for
their website account only (a used key can't unlock anyone else). Deleting a key removes access.
"""
import json
import secrets
import time

import datetime as dt

from sqlalchemy import Column, DateTime, Integer, String, select

import db


class RedeemLog(db.Base):
    """Every try to enter a code (worked or not), plus deletes, for the owner's history."""
    __tablename__ = "toolkey_redeem_log"
    id = Column(Integer, primary_key=True)
    at = Column(DateTime, default=lambda: dt.datetime.now(dt.timezone.utc), index=True)
    tool = Column(String(8))
    username = Column(String(64), default="")
    code = Column(String(40), default="")
    result = Column(String(20))          # ok | invalid | taken | deleted | made
    note = Column(String(120), default="")


def log(tool, user, code, result, note=""):
    try:
        with db.Session.begin() as s:
            s.add(RedeemLog(tool=tool, username=(user or "")[:64], code=(code or "")[:40], result=result, note=(note or "")[:120]))
    except Exception:  # noqa: BLE001
        pass


def history(limit=300):
    with db.Session() as s:
        return list(s.scalars(select(RedeemLog).order_by(RedeemLog.id.desc()).limit(limit)))

PREFIX = "DAVID_5522-"
TOOLS = {"pg": "Prompt generation", "ac": "Auto clip"}


def _keys(tool: str) -> dict:
    try:
        v = json.loads(db.get_setting(f"tk:{tool}", "{}") or "{}")
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def _save(tool: str, keys: dict) -> None:
    db.set_setting(f"tk:{tool}", json.dumps(keys))


def required(tool: str) -> bool:
    return db.get_setting(f"tk_on:{tool}", "1" if tool == "ac" else "0") == "1"   # Auto clip: on by default   # off: the redeem access code already unlocks prompts


def set_required(tool: str, on: bool) -> None:
    db.set_setting(f"tk_on:{tool}", "1" if on else "0")


def make(tool: str, n: int, note: str = "") -> list:
    keys = _keys(tool)
    out = []
    for _ in range(max(1, min(int(n), 50))):
        k = PREFIX + f"{secrets.randbelow(10**8):08d}"
        while k in keys:
            k = PREFIX + f"{secrets.randbelow(10**8):08d}"
        keys[k] = {"created": int(time.time()), "note": note[:60], "used_by": "", "used_at": 0}
        out.append(k)
    _save(tool, keys)
    log(tool, "", f"{len(out)} code(s)", "made", note)
    return out


def all_keys(tool: str) -> list:
    return sorted(({"key": k, **v} for k, v in _keys(tool).items()), key=lambda x: -x.get("created", 0))


def delete(tool: str, key: str) -> bool:
    keys = _keys(tool)
    rec = keys.pop(key, None)
    if rec is None:
        return False
    _save(tool, keys)
    log(tool, rec.get("used_by", ""), key, "deleted", rec.get("note", ""))
    if rec.get("used_by"):
        db.set_setting(f"tk_acc:{tool}:{rec['used_by']}", "")
    return True


def has_access(tool: str, user: str) -> bool:
    if not required(tool):
        return True
    k = db.get_setting(f"tk_acc:{tool}:{user}", "") if user else ""
    return bool(k) and k in _keys(tool)


def normalize(key: str) -> str:
    key = (key or "").strip().upper().replace(" ", "")
    for alias in ("DAVID5522", "DAVD_5522", "DAVID_5522"):
        if key.startswith(alias):
            return PREFIX + key[len(alias):].lstrip("-_")
    return key


def redeem(tool: str, user: str, key: str) -> str:
    key = normalize(key)
    keys = _keys(tool)
    rec = keys.get(key)
    if rec is None:
        log(tool, user, key, "invalid")
        return "That key isn't valid. Check it and try again."
    if rec.get("used_by") and rec["used_by"] != user:
        log(tool, user, key, "taken", "already used by " + rec["used_by"])
        return "That key was already used by another account."
    rec.update(used_by=user, used_at=int(time.time()))
    _save(tool, keys)
    db.set_setting(f"tk_acc:{tool}:{user}", key)
    log(tool, user, key, "ok", rec.get("note", ""))
    return ""


def summary() -> list:
    """Every tool with its key counts, for the owner."""
    out = []
    for t, label in TOOLS.items():
        ks = all_keys(t)
        used = sum(1 for k in ks if k.get("used_by"))
        out.append({"tool": t, "label": label, "total": len(ks), "used": used, "free": len(ks) - used,
                    "required": required(t)})
    return out
