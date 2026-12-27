"""Studio Link: after the member presses Run once, the video makes itself.

Run → test stills → an AI looks at them → preview → time to watch it → HD → Google Drive. Nothing to press in between.
What comes next is also kept in the database, so a restart of the website does not lose it. The next step is started by the
open line of the member's own Blender (studio.poll), so nothing happens while Blender is closed.
The AI can start things too, with a line of its own in an answer: DO: preview, VOICE: Angelo, FACTS: what to look up.
"""
import logging
import re
import threading
import time

import db
import gdrive
import studio
import studio_video as V

log = logging.getLogger("panel")
WAIT = {"preview": 15, "fix": 60, "drive": 60}        # seconds before the next step starts by itself
WATCH = (90, 60, 240)                                 # after the preview: its length + 60 s, at least 90 s, at most 4 minutes
NAMES = {"stills": "test stills", "preview": "preview", "hd": "HD video", "hd30": "HD video (30 fps)", "hd60": "HD video (60 fps)"}
SAY = {"stills": "📸 Making the test stills.", "preview": "▶️ Making the preview.", "hd30": "🎬 Making the HD video, 30 fps.", "hd60": "🎬 Making the HD video, 60 fps."}
_NOW, _BUSY, _LOST, _LOCKS = {}, {}, {}, {}


def _lock(user: str):
    """One for each member: when Google is slow for one, the others go on."""
    return _LOCKS.setdefault(user, threading.RLock())


# ---------------------------------------------------------------- what comes next
def get(user: str) -> dict:
    if user not in _NOW:
        if len(_NOW) > 5000:
            _NOW.clear()
        _NOW[user] = V._get(user, "stauto")
    return _NOW[user]


def put(user: str, **k) -> dict:
    _NOW[user] = dict(get(user), **k)
    V._set(user, "stauto", _NOW[user])
    studio.touch(user)
    return _NOW[user]


def clear(user: str) -> None:
    _NOW[user] = {}
    V._set(user, "stauto", {})


def captions(user: str, on=None) -> bool:
    if on is not None:
        db.set_setting(f"stcaps:{user}", "" if on else "off")
    return db.get_setting(f"stcaps:{user}", "") != "off"


def busy(user: str, text: str = "") -> None:
    """A line under the chat while the website itself is working (searching, making the voice, looking at the stills)."""
    if text:
        _BUSY[user] = (text, time.time())
    else:
        _BUSY.pop(user, None)
    studio.touch(user)


def view(user: str) -> dict:
    """For the page."""
    a, now, b = get(user), time.time(), _BUSY.get(user)
    st = a.get("stage", "")
    return {"stage": st, "next": a.get("next", ""), "left": max(0, round(a.get("at", now) - now)) if st == "wait" else 0, "whole": bool(a.get("whole")),
            "why": a.get("why", ""), "caps": captions(user), "busy": b[0] if b and now - b[1] < 300 else ""}


def _hd(user: str) -> str:
    """60 frames a second when that takes an hour or less on this computer, or when the member asked for it. Else 30."""
    want = get(user).get("hd")
    if want in (30, 60):
        return f"hd{want}"
    return "hd60" if next(r["total"] for r in V.estimate(user)["rows"] if r["kind"] == "hd60") <= 3600 else "hd30"


# ---------------------------------------------------------------- the steps
def begin(user: str, rev: int, made: float, text: str) -> bool:
    """A script ran and there is a whole video in Blender now ("Ready: 60 seconds, 12 shots …")."""
    m = re.search(r"^Ready: ([\d.]+) seconds, [1-9]\d* shots", text or "", re.M)
    if not m:
        return False
    hd, v = re.search(r"HD at (30|60) fps", text), V._get(user, "stvoice")
    timed = 0 < (v.get("at") or 0) <= made and float(m.group(1)) >= float(v.get("seconds") or 0) - 0.6
    with _lock(user):
        # only a video that is timed to its voice (or has none on purpose) goes on to the preview and HD
        start(user, "stills", rev=int(rev), whole="No voice-over on purpose" in text or timed, hd=int(hd.group(1)) if hd else 0, tries=0)
    return True


def start(user: str, kind: str, **new) -> None:
    rev = new.get("rev", get(user).get("rev"))
    job = V._queue(user, "", f"import dv\ndv.render({kind!r}, captions={captions(user)}, again=True, rev={int(rev or 0)})", SAY[kind])
    put(user, stage="hd" if kind.startswith("hd") else kind, kind=kind, job=job["id"], next="", at=time.time(), why="", **new)


def after(user: str, kind: str, how: str, seconds: float, job: int = 0) -> dict:
    """A render ended. how: ok, stopped, error. → what the chat says next, and whether an AI should look at the stills now."""
    quiet = {"say": "", "buttons": []}
    with _lock(user):
        a = get(user)
        if a.get("job") and job and int(job) != a["job"]:          # news from an older render: a newer one is on its way
            return quiet
        if not a.get("stage"):                                     # the chat was cleared in the meantime: nothing follows
            return quiet
        if how == "stopped":
            put(user, stage="hold", next=kind, at=time.time(), why="You stopped it.")
            return {"say": "Say \"continue\" or press the button to go on from where it stopped.", "buttons": ["go"]}
        if how != "ok" or kind.startswith("hd"):
            put(user, stage="", next="", why="")
            return quiet
        if kind == "stills":
            put(user, stage="look", next="", at=time.time())
            return dict(quiet, look=True)
        wait = int(min(WATCH[2], max(WATCH[0], seconds + WATCH[1])))
        put(user, stage="wait", next="hd", at=time.time() + wait, due=time.time() + wait, whole=True, why="")
        hd = _hd(user)
        took = next(r["time"] for r in V.estimate(user)["rows"] if r["kind"] == hd)
        return {"say": f"Watch it now. The {NAMES[hd]} starts by itself in about {V.words_for(wait)} and takes about {took}.\nWant a change first? Just type it here.", "buttons": []}


def look(user: str, allowed: bool = True) -> None:
    """An AI looks at the new stills, then the next step is planned. Never stands in the way when that AI is busy."""
    a = get(user)
    if a.get("stage") != "look":
        return
    said = ""
    if allowed:
        busy(user, "An AI is looking at the test stills…")
        try:
            said = V.see(user)
        except Exception as e:  # noqa: BLE001
            log.warning("studio look: %s", str(e)[:150])
        busy(user)
    with _lock(user):
        if get(user).get("stage") == "look" and get(user).get("at") == a["at"]:     # nothing newer was started meanwhile
            _looked(user, said)


def _looked(user: str, said: str) -> None:
    a, bad = get(user), bool(said) and "stills are fine" not in said.lower()
    text = ("🔎 What an AI saw in your stills (you are the final judge):\n" + said[:3000]) if bad else "🔎 An AI looked at your stills: they are fine." if said else ""
    if a.get("whole"):
        wait = WAIT["fix" if bad else "preview"]
        put(user, stage="wait", next="preview", at=time.time() + wait, due=time.time() + wait, why="")
        text += f"\n\n▶️ The preview starts by itself in {wait} seconds." + (" To fix these first, press the button or type what to change." if bad else "")
    else:
        put(user, stage="", next="", why="")
        text += "\n\nAre the pictures okay? Say \"okay\" and " + ("the animation gets timed to your voice-over." if V._get(user, "stvoice").get("at") else "we go on with the voice-over.") + " Want a change? Just type it."
    V.note(user, text.strip(), None, ["fix", "preview"] if bad else ["preview"])


def due(user: str) -> bool:
    """Is it time for the next step? Memory only: the open line of Blender asks this five times a second."""
    a, now = _NOW.get(user) or {}, time.time()
    st = a.get("stage")
    if st in ("stills", "preview", "hd"):                     # Blender was closed in the middle and is back, but nothing renders
        if V.progress(user) or now - a.get("at", 0) < 90:
            _LOST.pop(user, None)
            return False
        return now - _LOST.setdefault(user, now) > 60
    return st in ("wait", "drive") and now >= a.get("at", 0) or st == "look" and now - a.get("at", 0) > 240


def go(user: str) -> None:
    """Start what is due."""
    if not due(user):
        return
    with _lock(user):
        if not due(user):
            return
        a = get(user)
        if a["stage"] == "look":                              # the website restarted while an AI was looking
            return _looked(user, "")
        if a["stage"] in ("stills", "preview", "hd"):
            _LOST.pop(user, None)
            if a.get("tries", 0) < 2 and a.get("kind") in SAY:
                return start(user, a["kind"], tries=a.get("tries", 0) + 1)
            put(user, stage="hold", next=a.get("kind", ""), why="Blender was closed in the middle.")
            return
        _start_next(user, a)


def _start_next(user: str, a: dict) -> None:
    kind = _hd(user) if a.get("next") == "hd" else a.get("next") or ""
    if kind not in SAY:
        put(user, stage="", next="")
        return
    if kind.startswith("hd") and not gdrive.verified(user):
        if a.get("stage") != "drive":
            V.note(user, "☁️ Link your Google Drive: your finished video is saved there. The HD video starts by itself after that.", None, ["drive"])
        put(user, stage="drive", next=kind, at=time.time() + WAIT["drive"], why="Waiting for your Google Drive.")
        return
    start(user, kind)


def failed(user: str, text: str) -> None:
    """Blender could not even begin the render."""
    lines = (text or "").strip().splitlines() or [""]
    put(user, stage="", next="", why=re.sub(r"^\w*(Error|Exception): ", "", lines[-1])[:200])


# ---------------------------------------------------------------- what the member or the AI says
def said(user: str) -> None:
    """The member is typing to the AI: don't start the next step in the middle of that."""
    a = get(user)
    if a.get("stage") == "wait":
        put(user, at=max(a["at"], time.time() + 180))


def answered(user: str, code: bool) -> None:
    a = get(user)
    if a.get("stage") not in ("wait", "hold", "drive"):
        return
    if code:                                                  # a change is coming: it all starts again after they press Run
        put(user, stage="hold", next="", why="A new script is waiting. Press ▶ Run and it goes on by itself.")
    elif a["stage"] == "wait":
        put(user, at=max(a.get("due", 0), time.time() + 20))


_PREVIEW_CMD = re.compile(r"^\s*(?:please\s+)?(?:render|make|start|press|gaw(?:a|in)|i-?render)\b[^\n]{0,60}?\bpreview\b", re.I)


def preview_command(text: str) -> bool:
    """A short chat order like "Render Preview now" — the website queues the render itself,
    instead of asking the AI (which would write a new scene script)."""
    t = (text or "").strip()
    return len(t) <= 300 and bool(_PREVIEW_CMD.match(t))


def order(user: str, what: str) -> dict:
    """DO: … from the AI, or a button."""
    with _lock(user):
        a = get(user)
        if what == "stop":
            return V.press(user, "stop")
        if what == "wait":
            if a.get("stage") == "wait":
                put(user, stage="hold", why="Waiting for you.")
            return {"ok": True}
        if not studio.status(user)["blender"]["online"]:
            return {"ok": False, "message": "Connect Blender first. The video is made on your own computer."}
        if what == "go" and not a.get("rev"):
            return {"ok": False, "message": "Run the script of your video first. After that it goes on by itself."}
        # stills / preview / HD can also be pressed by hand for the scene that is open now,
        # even when no script printed "Ready:" (rev 0 = render whatever scene is open)
        if what == "go":
            if a.get("stage") in ("hold", "wait", "drive") and a.get("next"):
                _start_next(user, dict(a, stage="" if a["stage"] == "hold" else a["stage"]))
                return {"ok": True}
            return {"ok": False, "message": "There is nothing to continue."}
        if what in SAY:
            if V.progress(user) and a.get("kind") == what:
                return {"ok": True}                           # it is already doing that
            put(user, whole=True, hd=int(what[2:]) if what.startswith("hd") else a.get("hd", 0))
            _start_next(user, dict(a, next=what, stage=""))
            return {"ok": True}
        return {"ok": False, "message": "Unknown button."}


_DO = re.compile(r"^[ \t>*`-]*(?:DO|BUTTON)[*]*:[*` \t]*(stills|preview|hd30|hd60|go|wait|stop)\b.*$", re.M)        # capitals only: "Voice: …" in a plan is not an order
_VOICE = re.compile(r"^[ \t>*`-]*VOICE[*]*:[*` \t]*(.+?)[*` \t]*$", re.M)
_FACTS = re.compile(r"^[ \t>*`-]*FACTS[*]*:[*` \t]*(.+?)[*` \t]*$", re.M)
_SCRIPT = re.compile(r"^\**SCRIPT:\**\s*\n([\s\S]*?)\n\s*\**END SCRIPT\**\s*$", re.M)


def take_orders(user: str, reply: str, code: str) -> tuple:
    """The lines in an AI's answer that the website has to do something with. → (the answer without them, {"do", "voice", "script", "facts"})."""
    todo = {}
    kinds = list(dict.fromkeys(m.group(1).lower() for m in _DO.finditer(reply)))
    if kinds and (code or len(kinds) == 1):                    # (two of them = the AI lets the member choose: those stay buttons)
        reply = _DO.sub("", reply)
        if not code:                                          # after a new script everything starts by itself when it ran
            todo["do"] = kinds[0]
    m = _VOICE.search(reply)
    pick = next((k for k, v in V.VOICES.items() if m and v.split(" ")[0].lower() in m.group(1).lower()), "")
    if pick:
        old = next((x for x in [reply] + [h["reply"] for h in reversed(studio.history(user, "blender", 60))] if _SCRIPT.search(x)), "")
        text = _SCRIPT.search(old).group(1).strip() if old else ""
        if text and V._get(user, "stvoice").get("src") == V.source(text, pick):          # it is made already, the AI only repeats itself
            reply = _VOICE.sub("", reply)
        elif text:
            todo.update(voice=pick, script=text)
            reply = _VOICE.sub(f"🎙 Making the voice-over with {V.VOICES[pick].split(' ')[0]}. It appears here in a moment.", reply, count=1)
    m = _FACTS.search(reply)
    if m and len(m.group(1)) > 4:
        todo["facts"] = m.group(1)[:400]
        reply = _FACTS.sub(lambda x: "🔎 Looking this up on the web: " + x.group(1), reply, count=1)
    return re.sub(r"\n{3,}", "\n\n", reply).strip(), todo


def for_ai(user: str) -> str:
    a, p = get(user), V.progress(user)
    st, nxt = a.get("stage", ""), NAMES.get(a.get("next", ""), "")
    if p:
        now = f"{NAMES.get(p['job'], 'something')} is rendering, {p['step'].lower()}, {p['done']} of {p['total']}" + (f", about {p['left']} left" if p.get("left") else "")
    else:
        now = {"stills": "the test stills are being made", "look": "an AI is looking at the test stills", "wait": f"the {nxt} starts by itself in {max(0, round(a.get('at', 0) - time.time()))} seconds",
               "preview": "the preview is being made", "hd": "the HD video is being made", "hold": f"it is on hold ({a.get('why', '')})" + (f", next is the {nxt}" if nxt else ""),
               "drive": "it waits until the member links Google Drive"}.get(st, "nothing is running")
    return "\nAUTOMATIC STEPS NOW: " + now + "."
