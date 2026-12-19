"""Skill video credits.

Every member gets DAILY credits (default 60). One Skill video costs COST (default 30).
The 24-hour clock starts at a member's first video after a reset; 24 hours later their daily credits come back.
Bonus credits (bought from the owner) never expire and are used after the daily ones.
The owner can change the default, the cost, and any member's own daily amount, and add bonus credits.
"""
import json
import time

import db

DAY = 24 * 3600


def cfg() -> dict:
    try:
        c = json.loads(db.get_setting("credits_cfg", "{}") or "{}")
    except ValueError:
        c = {}
    return {"daily": int(c.get("daily", 60)), "cost": int(c.get("cost", 30)), "contact": str(c.get("contact", ""))}


def save_cfg(daily: int, cost: int, contact: str) -> None:
    db.set_setting("credits_cfg", json.dumps({"daily": max(0, min(100000, int(daily))), "cost": max(1, min(100000, int(cost))),
                                              "contact": contact.strip()[:300]}))


def _get(user: str) -> dict:
    try:
        r = json.loads(db.get_setting(f"cr:{user}", "{}") or "{}")
    except ValueError:
        r = {}
    return {"used": int(r.get("used", 0)), "start": float(r.get("start", 0)), "bonus": int(r.get("bonus", 0)),
            "daily": r.get("daily")}


def _put(user: str, r: dict) -> None:
    db.set_setting(f"cr:{user}", json.dumps(r))


def status(user: str) -> dict:
    c, r = cfg(), _get(user)
    daily = int(r["daily"]) if r["daily"] is not None else c["daily"]
    if r["start"] and time.time() - r["start"] >= DAY:      # the day is over: daily credits come back
        r["used"], r["start"] = 0, 0
        _put(user, r)
    left_daily = max(0, daily - r["used"])
    return {"daily": daily, "left": left_daily + r["bonus"], "left_daily": left_daily, "bonus": r["bonus"],
            "cost": c["cost"], "reset_in": int(DAY - (time.time() - r["start"])) if r["start"] else 0,
            "own_daily": r["daily"] is not None, "contact": c["contact"]}


def _log(user: str, text: str, status: str) -> None:
    """Shows in the Global Logcat, e.g. '-30 credits (Skill video) · 30 left'."""
    try:
        import db as _db
        _db.log_usage(0, user, 0, "", "⚡ Credits", text, status, 0)
    except Exception:  # noqa: BLE001
        pass


def spend(user: str) -> tuple[bool, dict]:
    st = status(user)
    if st["left"] < st["cost"]:
        return False, st
    r = _get(user)
    take = min(st["cost"], st["left_daily"])
    r["used"] += take
    r["bonus"] -= st["cost"] - take
    if not r["start"]:
        r["start"] = time.time()
    _put(user, r)
    st2 = status(user)
    _log(user, f"-{st['cost']} credits (Skill video) · {st2['left']} left", "spent")
    return True, st2


def refund(user: str) -> None:
    """Give the credits back when a video fails (to the daily pool first)."""
    c, r = cfg(), _get(user)
    give = c["cost"]
    back = min(give, r["used"])
    r["used"] -= back
    r["bonus"] += give - back
    _put(user, r)
    _log(user, f"+{give} credits back (video failed) · {status(user)['left']} left", "refund")


def set_member(user: str, daily=None, add_bonus: int = 0, reset: bool = False) -> dict:
    r = _get(user)
    if daily == "default":
        r["daily"] = None
    elif daily is not None:
        r["daily"] = max(0, min(100000, int(daily)))
    r["bonus"] = max(0, r["bonus"] + int(add_bonus or 0))
    if reset:
        r["used"], r["start"] = 0, 0
    _put(user, r)
    st = status(user)
    bits = ([f"+{int(add_bonus)} bonus"] if add_bonus else []) + ([f"daily set to {st['daily']}"] if daily is not None else []) + (["refilled"] if reset else [])
    if bits:
        _log(user, "Owner: " + ", ".join(bits) + f" · {st['left']} left", "admin")
    return st
