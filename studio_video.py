"""Studio Link's video maker: the member's own Blender renders, the website guides.

- blender_kit/dv.py (building blocks + background renderer) travels with every script, so members never re-install for a new version.
- Test stills, the preview and the voice-over are kept on the website for a few days; the HD video goes straight from the
  member's computer to their own Google Drive.
- Render times are measured on the member's computer. Before that, a rough guess from the kind of graphics it has.
"""
import asyncio
import collections
import hashlib
import json
import logging
import os
import re
import secrets
import time
import urllib.request
from pathlib import Path

import apikeys
import autoclipper
import db
import studio

log = logging.getLogger("panel")
KIT = (Path(__file__).parent / "blender_kit" / "dv.py").read_text(encoding="utf-8")
GPU_WATCH = (Path(__file__).parent / "blender_kit" / "gpu_watch.py").read_text(encoding="utf-8")
ROOT = os.path.join(autoclipper.LOCAL_CLIPS, "_studio")
KEEP_DAYS = 4
FPS = {"preview": 15, "hd30": 30, "hd60": 60}
# seconds for one frame, before this computer was measured: (real graphics card, graphics inside the processor)
ROUGH = {"preview": (0.8, 3.0), "hd30": (3.0, 12.0)}
VOICES = {"fil-PH-AngeloNeural": "Angelo · man, Filipino", "fil-PH-BlessicaNeural": "Blessica · woman, Filipino",
          "en-US-AndrewMultilingualNeural": "Andrew · man, English", "en-US-AvaMultilingualNeural": "Ava · woman, English",
          "en-US-BrianMultilingualNeural": "Brian · man, English", "en-US-EmmaMultilingualNeural": "Emma · woman, English"}
AUDIO = (".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac")
_PROG = {}                 # user -> what is rendering now (memory only)


# ---------------------------------------------------------------- scripts on their way to Blender
def wrap(code: str, cid: int, user: str = "", console: bool = False) -> str:
    """The toolkit first (as `import dv`), then the script. The add-on's own address and key are used, never written in the chat."""
    own = re.match(r"import dv\ndv\.(render|cancel|hello|voice|monitor|install_asset)\(", code)
    boot = ("import sys,types\n"
            "g=sys._getframe(2).f_globals\n"
            "o=sys.modules.get('dv')\nm=types.ModuleType('dv')\n"
            f"s={KIT!r}\n"
            "exec(compile(s,'dv.py','exec'),m.__dict__)\n"
            "for k in ('_run','_mon'):\n if hasattr(o,k): setattr(m,k,getattr(o,k))\n"
            f"m.CTX.update(site=str(g.get('SITE','')),key=str(g.get('KEY','')),id={int(cid)},src=s,exe=str(g.get('DV_EXE','')))\n"
            "sys.modules['dv']=m\n")
    if code.startswith("import dv\ndv.render("):               # a render also needs the hardware protection (not kept in the database)
        boot += f"m.CTX['watch']={GPU_WATCH!r}\n"
        if user and (v := _voice_words(user)):                 # Blender may have been closed since the voice-over was made
            boot += f"m.CTX['voice']={v!r}\n"
    if not own:                                               # a script may change the scene: old frames can't be reused
        boot += f"import bpy\nbpy.context.scene['{'dv_touch' if console else 'dv_rev'}']={int(cid)}\n"
    return f"exec({boot!r},{{}})\n{code}" + ("" if own or console else "\nimport sys as _dvs\n_dvs.modules['dv']._after()\n")


def _voice_words(user: str):
    """(file name, words with their times) of the voice-over, when it is still here."""
    p = path_of(user, _get(user, "stvoice").get("name", ""))
    try:
        with open(p + ".json", encoding="utf-8") as f:
            return os.path.basename(p), json.load(f)
    except (OSError, TypeError, ValueError):
        return None


# ---------------------------------------------------------------- files
def folder(user: str) -> str:
    d = os.path.join(ROOT, hashlib.sha256(user.encode()).hexdigest()[:24])
    os.makedirs(d, exist_ok=True)
    return d


def path_of(user: str, name: str):
    name = os.path.basename(name or "")
    p = os.path.join(folder(user), name)
    return p if re.fullmatch(r"[\w.-]{5,80}", name) and os.path.isfile(p) else None


def new_name(user: str, ext: str) -> str:
    """A name nobody can guess; old files go."""
    d, now = folder(user), time.time()
    files = sorted(((os.path.getmtime(os.path.join(d, f)), f) for f in os.listdir(d)), reverse=True)
    videos = 0
    for i, (at, f) in enumerate(files):
        videos += f.endswith(".mp4")
        if now - at > KEEP_DAYS * 86400 or i > 80 or (f.endswith(".mp4") and videos > 2):
            try:
                os.remove(os.path.join(d, f))
            except OSError:
                pass
    return secrets.token_hex(10) + ext


def forget(user: str) -> None:
    import shutil
    shutil.rmtree(folder(user), ignore_errors=True)
    db.set_setting(f"stvoice:{user}", "")


# ---------------------------------------------------------------- chat lines that come from the website or from Blender
def note(user: str, text: str, media=None, buttons=None) -> int:
    with db.Session() as s:
        row = studio.StudioCmd(username=user, target="blender", ask="", code="", status="done", model="Studio Link", done_at=studio.dt.datetime.utcnow(),
                               reply=text + ("\nMEDIA: " + "|".join(media) if media else "") + "".join("\nBUTTON: " + b for b in buttons or []))
        s.add(row)
        s.commit()
        cid = row.id
    studio.touch(user)
    return cid


def _set(user: str, key: str, d) -> None:
    db.set_setting(f"{key}:{user}", json.dumps(d, ensure_ascii=False) if d else "")


def _get(user: str, key: str) -> dict:
    try:
        d = json.loads(db.get_setting(f"{key}:{user}", "") or "{}")
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


# ---------------------------------------------------------------- this computer, and how long a render takes
def save_pc(user: str, p: dict) -> None:
    old = _get(user, "stpc")
    d = {k: str(p.get(k, ""))[:120] for k in ("os", "blender", "gpu", "kind", "better")}
    d["threads"] = int(p.get("threads") or 0)
    d["seconds"] = float(p.get("seconds") or 0)
    if old.get("gpu") == d["gpu"]:
        d["times"] = old.get("times", {})
    d["used"] = old.get("used", "")
    _set(user, "stpc", d)
    studio.touch(user)


def save_times(user: str, times: dict, seconds: float = 0) -> None:
    d = _get(user, "stpc")
    t = d.setdefault("times", {})
    for k, v in (times or {}).items():
        k = "hd30" if k == "hd60" else k                    # one frame costs the same; 60 fps just has twice as many
        try:
            if k in ROUGH and 0.01 < float(v) < 3600:
                t[k] = round(float(v), 3)
        except (TypeError, ValueError):
            pass
    if seconds:
        d["seconds"] = seconds
    _set(user, "stpc", d)


def words_for(sec: float) -> str:
    m = max(1, round(sec / 60))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min" if m % 60 else f"{m // 60} h"


def estimate(user: str) -> dict:
    """For the page and for the AI: this computer and what each render costs in time."""
    d = _get(user, "stpc")
    kind = d.get("kind") or "unknown"
    if kind == "unknown":                                    # Blender did not say it: the live numbers show which chip it really uses
        kind = {"gpu": "gpu", "igpu": "integrated"}.get(d.get("used", ""), kind)
    v = _get(user, "stvoice")
    length = float(d.get("seconds") or 0) or float(v.get("seconds") or 0)
    real = length >= 5
    sec = length if real else 60
    t, rows = d.get("times") or {}, []
    for k, label in (("preview", "Preview (fast proxy, 15 fps)"), ("hd30", "HD (1080p, 30 fps)"), ("hd60", "HD (1080p, 60 fps)")):
        base = "hd30" if k == "hd60" else k
        spf = t.get(base) or ROUGH[base][0 if kind == "gpu" else 1]
        rows.append({"kind": k, "label": label, "spf": spf, "total": round(sec * FPS[k] * spf * 1.05), "time": words_for(sec * FPS[k] * spf * 1.05), "measured": base in t})
    return {"gpu": d.get("gpu", ""), "os": d.get("os", ""), "kind": kind, "better": d.get("better", ""),
            "threads": d.get("threads", 0), "blender": d.get("blender", ""), "seconds": round(sec), "real": real, "rows": rows,
            "voice": {"name": v.get("name", ""), "seconds": v.get("seconds", 0), "label": v.get("label", "")} if v.get("name") else None}


def for_ai(user: str) -> str:
    e = estimate(user)
    pc = {"gpu": "a real graphics card", "integrated": "only integrated graphics (slow)", "none": "no graphics card (very slow)"}.get(e["kind"], "unknown graphics")
    on = studio.status(user)["blender"]["online"]
    out = f"\n\nTHIS MEMBER'S COMPUTER: Blender {e['blender'] + ' ' if e['blender'] else ''}is {'CONNECTED now' if on else 'NOT connected: ask them to press Connect in Blender'}. It has {pc}{' (' + e['gpu'] + ')' if e['gpu'] else ''}. " + \
          f"Render time for {'this ' + str(e['seconds']) + '-second video' if e['real'] else 'each minute of video'}: " + \
          "; ".join(f"{r['label']} about {r['time']}{'' if r['measured'] else ' (rough guess, not measured yet)'}" for r in e["rows"]) + ". Use these numbers, never others. " + \
          "Hardware protection by david_5522 is always on while rendering: at 90% use of the GPU, iGPU or CPU it rests a moment between frames, and when it is hot it waits until it is cooler."
    v = _get(user, "stvoice")
    if v.get("lines"):
        out += f"\nVOICE-OVER IS READY ({v['seconds']:.1f} seconds). Time every shot, movement and label to it:\n" + \
               "\n".join(f"{a:.1f}-{b:.1f} s: {t}" for a, b, t in v["lines"])[:6000]
    return out


# ---------------------------------------------------------------- live graphics use (blender_kit/gpu_watch.py sends it, memory only)
_GPU = {}                  # user -> {"seen": a page looked, "at": last numbers, "asked", "n", "rows", "error"}


def _gpu(user: str) -> dict:
    if len(_GPU) > 2000:
        for u in [u for u, g in _GPU.items() if time.time() - max(g["seen"], g["at"]) > 600]:
            _GPU.pop(u, None)
    return _GPU.setdefault(user, {"seen": 0.0, "at": 0.0, "asked": 0.0, "n": 0, "rows": collections.deque(maxlen=90), "error": "", "every": 2})


def gpu_news(user: str, d: dict) -> dict:
    """New numbers from the member's computer. The answer tells it to go on, to send less often, or to stop."""
    def num(x, top=100.0, low=0.0):
        try:
            v = float(x)
            return round(min(top, max(low, v)), 1) if v == v else low
        except (TypeError, ValueError):
            return low
    g, now = _gpu(user), time.time()
    if now - g["at"] > g["every"] * 1.5 + 5:                # it was off for a while: old numbers would look like now
        g["rows"].clear()
    rows = d.get("samples") if isinstance(d.get("samples"), list) else []
    for r in rows[-10:]:
        if not isinstance(r, dict):
            continue
        g["n"] += 1
        g["rows"].append({"n": g["n"], "cpu": num(r.get("cpu")), "ram": num(r.get("ram")), "gpus": [
            {"id": str(x.get("id", ""))[:20], "name": str(x.get("name", ""))[:70], "kind": x.get("kind") if x.get("kind") in ("gpu", "igpu") else "unknown", "use": num(x.get("use")),
             "blender": num(x.get("blender"), low=-1.0), "mem": num(x.get("mem"), 1e6), "memtotal": num(x.get("memtotal"), 1e6), "temp": num(x.get("temp"), 150)}
            for x in (r.get("gpus") if isinstance(r.get("gpus"), list) else [])[:4] if isinstance(x, dict)]})
    if rows:
        g["at"] = now
        best = max((x for r in list(g["rows"])[-4:] for x in r["gpus"]), key=lambda x: x["blender"], default=None)
        if best and best["blender"] >= 8 and best["kind"] != "unknown" and g.get("used") != best["kind"]:
            g["used"] = best["kind"]
            d_ = _get(user, "stpc")
            if d_ and d_.get("used") != best["kind"]:
                _set(user, "stpc", dict(d_, used=best["kind"]))
    g["error"] = str(d.get("error", ""))[:160]
    looked = now - g["seen"]
    g["every"] = 10 if looked > 20 else 2                   # nobody looks at the page: a render only needs its protection
    return {"ok": True, "go": looked < 45 or bool(progress(user)), "slow": looked > 20}


def gpu_look(user: str, after: int) -> dict:
    """What a page that is looking gets. Starts the small program on the member's computer when it is not running."""
    g, now = _gpu(user), time.time()
    g["seen"] = now
    on, live = studio.online(user, "blender"), now - g["at"] < g["every"] * 1.5 + 5
    if not on and not live:
        return {"state": "off"}
    if not live and now - g["asked"] > 20:
        g["asked"] = now
        studio.quiet(user, "import dv\ndv.monitor(" + repr(GPU_WATCH) + ")")
    if not live:
        return {"state": "wait", "error": g["error"]}
    new = [r for r in g["rows"] if r["n"] > after or after > g["n"]]
    return {"state": "live", "error": g["error"], "rows": new}


async def gpu_stream(user: str, seconds: float = 300):
    """One request stays open and the numbers flow to the page as they come (then the page asks again)."""
    last, state, said, end, prog = 0, "", time.time(), time.time() + seconds, None
    yield b"retry: 2000\n\n"
    while time.time() < end:
        p = _PROG.get(user) or {}
        if p.get("at") != prog:                             # the render: how far, how long, how hot
            prog, said = p.get("at"), time.time()
            yield f"event: render\ndata: {json.dumps(for_page(p) if p else None, separators=(',', ':'))}\n\n".encode()
        d = gpu_look(user, last)
        now = d["state"] + d.get("error", "")
        if d.get("rows") or now != state:
            state, said = now, time.time()
            last = d["rows"][-1]["n"] if d.get("rows") else last
            yield f"data: {json.dumps(d, separators=(',', ':'))}\n\n".encode()
        elif time.time() - said > 15:                       # keeps the line open, and notices when the page is gone
            said = time.time()
            yield b": ok\n\n"
        await asyncio.sleep(0.5)


# ---------------------------------------------------------------- buttons
def _queue(user: str, ask: str, code: str, reply: str = "") -> dict:
    with db.Session() as s:
        row = studio.StudioCmd(username=user, target="blender", ask=ask, reply=reply, code=code, status="queued", model="Studio Link")
        s.add(row)
        s.commit()
        cid = row.id
    studio.touch(user, "blender", pending=True)
    return {"ok": True, "id": cid}


def press(user: str, what: str) -> dict:
    if what == "pc":
        return _queue(user, "💻 Check my computer", "import dv\ndv.hello()")
    if what == "stop":
        return _queue(user, "⏹ Stop the render", "import dv\ndv.cancel()")
    import studio_auto
    return studio_auto.order(user, what)


# ---------------------------------------------------------------- news from the hidden Blender
def progress(user: str):
    p = _PROG.get(user)
    if p and (p.get("end") or time.time() - p["at"] > 120):  # finished, or Blender / the computer was closed
        if time.time() - p["at"] > 120:
            _PROG.pop(user, None)
        return None
    return p


def for_page(p: dict) -> dict:
    """How long ago is safer than a clock time: the member's computer can have another clock."""
    now = time.time()
    return dict({k: v for k, v in p.items() if k not in ("at", "began")}, age=round(now - p["at"], 1), ran=round(p["at"] - p["began"]))


def set_progress(user: str, d: dict) -> None:
    def n(k):
        try:
            return max(0, float(d.get(k) or 0))
        except (TypeError, ValueError):
            return 0
    old, now = progress(user) or {}, time.time()
    kind, step, g = str(d.get("kind", ""))[:10], str(d.get("step", ""))[:80], d.get("guard") if isinstance(d.get("guard"), dict) else {}
    lv = g.get("level") if g.get("level") in (-1, 0, 1, 2, 3) else -1
    _PROG[user] = {"at": now, "began": old.get("began", now) if old.get("kind") == kind or kind == "drive" else now, "kind": kind, "job": kind if kind != "drive" else old.get("job", "hd30"),
                   "done": int(n("done")), "total": int(n("total")), "spf": round(n("spf"), 2), "secs": round(n("left")), "left": words_for(n("left")) if n("left") else "", "step": step,
                   "two": bool(d.get("two")), "guard": {"level": lv, "what": g.get("what") if g.get("what") in ("GPU", "iGPU", "CPU") else "graphics",
                                                         **{k: int(min(150, max(0, x))) if isinstance(x := g.get(k), (int, float)) and x == x else 0 for k in ("use", "temp", "body", "brake")}}}
    if (old.get("kind"), old.get("step")) != (kind, step):  # the numbers in between go through the open line of the page (no database)
        studio.touch(user)


_STILLS = {}               # (user, command) -> the pictures so far


def got_media(user: str, info: dict, name: str) -> None:
    key = (user, int(info.get("id") or 0))
    if info.get("kind") == "preview":
        _STILLS[(user, "preview")] = name
        return
    _STILLS.setdefault(key, []).append(name)
    if len(_STILLS) > 500:
        _STILLS.clear()


def finished(user: str, d: dict) -> bool:
    """A render ended: say it in the chat, and let the next step begin by itself. True = an AI should look at the stills now."""
    import studio_auto
    kind, err, now = str(d.get("kind", ""))[:10], str(d.get("error", ""))[:300], time.time()
    was = _PROG.get(user) or {}
    how = "stopped" if d.get("stopped") else "error" if err and not d.get("file") else "ok"
    try:
        length = min(3600.0, float(d.get("seconds") or 0))
    except (TypeError, ValueError):
        length = 0
    save_times(user, d.get("times") or {}, length)
    pics = _STILLS.pop((user, int(d.get("id") or 0)), [])
    if kind == "stills" and how == "ok" and not pics:
        how, err = "error", "No pictures came back."
    _PROG[user] = {"at": now, "began": was.get("began", now), "kind": kind, "job": kind, "end": how}
    nxt = studio_auto.after(user, kind, how, length, int(d.get("id") or 0))
    e = {r["kind"]: r for r in estimate(user)["rows"]}
    hot, avg, top = (int(x) if isinstance(x, (int, float)) and 0 < x <= 150 else 0 for x in (d.get("hot"), d.get("avg"), d.get("top")))
    safe = "\n🛡 Hardware protection: " + ", ".join(([f"average use {avg}%", f"highest {top}%"] if avg else ["on"]) + ([f"hottest {hot} °C"] if hot else [])) + "."
    more = "\n\n" + nxt["say"] if nxt["say"] else ""
    if how == "stopped":
        note(user, "⏹ Stopped. " + nxt["say"], None, nxt["buttons"])
    elif how == "error":
        note(user, "❌ The render stopped: " + (err or "unknown reason") + "\nSay \"fix this\" and I will change the script.")
    elif kind == "stills":
        note(user, f"📸 {len(pics)} test stills (low quality, only to check).\nMeasured on your computer: preview about {e['preview']['time']}, "
                   f"HD at 30 fps about {e['hd30']['time']}, HD at 60 fps about {e['hd60']['time']}." + more, pics, nxt["buttons"])
    elif kind == "preview":
        name = _STILLS.pop((user, "preview"), "")
        note(user, f"▶️ The preview is ready. It is also on your computer: {str(d.get('file', ''))[:200]}" + safe + more, [name] if name else None, nxt["buttons"])
    else:
        link = str(d.get("link", ""))
        ok = link.startswith("https://drive.google.com/")
        note(user, f"🎬 Your HD video is ready on your computer: {str(d.get('file', ''))[:200]}\n" + (f"✅ Saved in your Google Drive: {link}" if ok else "⚠️ " + (err or "It was not saved to Google Drive.")) + safe
             + ("\nWant it in 60 fps too? Just say \"60 fps\"." if kind == "hd30" else ""))
    return bool(nxt.get("look"))


# ---------------------------------------------------------------- voice-over
def _lines(words: list) -> list:
    """Sentences with their start and end, for the AI."""
    out, cur = [], []
    for w, a, b in words:
        if cur and (a - cur[-1][2] > 0.6 or cur[-1][0][-1:] in ".!?" or len(cur) >= 22):
            out.append(cur)
            cur = []
        cur.append((w, a, b))
    if cur:
        out.append(cur)
    return [[round(c[0][1], 2), round(c[-1][2], 2), " ".join(x[0] for x in c)] for c in out]


def _with_marks(words: list, script: str) -> list:
    """The voice service gives words without . , ! ? : put the script's own spelling back when it fits."""
    clean = (lambda x: re.sub(r"[^\w]", "", x).lower())
    toks, out, i = script.split(), [], 0
    for w, a, b in words:
        for j in range(i, min(i + 4, len(toks))):
            if clean(toks[j]) == clean(w) and clean(w):
                w, i = toks[j], j + 1
                break
        out.append([w, a, b])
    return out


async def _speak(script: str, voice: str) -> tuple:
    import edge_tts
    raw, words = b"", []
    async for c in edge_tts.Communicate(script, voice, boundary="WordBoundary").stream():
        if c["type"] == "audio":
            raw += c["data"]
        elif c["type"] == "WordBoundary":
            a = c["offset"] / 1e7
            words.append([str(c["text"]), round(a, 2), round(a + c["duration"] / 1e7, 2)])
    return raw, _with_marks(words, script)


def _listen(path: str) -> list:
    """The member's own recording → words with times (Groq Whisper)."""
    key = apikeys.env("GROQ_API_KEY")
    if not key:
        raise RuntimeError("The website has no listening service set up. Tell the owner.")
    b = secrets.token_hex(12)
    with open(path, "rb") as f:
        audio = f.read()
    form = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in (
        ("model", "whisper-large-v3"), ("response_format", "verbose_json"), ("timestamp_granularities[]", "word"))) + \
        f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="voice{os.path.splitext(path)[1]}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + audio + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request("https://api.groq.com/openai/v1/audio/transcriptions", data=form, headers={
        "Authorization": "Bearer " + key, "Content-Type": "multipart/form-data; boundary=" + b, "User-Agent": "devinity"})
    with urllib.request.urlopen(req, timeout=180) as r:
        d = json.loads(r.read())
    return [[str(w["word"]).strip(), round(float(w["start"]), 2), round(float(w["end"]), 2)] for w in d.get("words") or []]


def source(script: str, voice: str) -> str:
    return hashlib.sha1((voice + "|" + re.sub(r"\s+", " ", script).strip()).encode()).hexdigest()[:16]


async def make_voice(user: str, run, script: str = "", voice: str = "", up=None) -> dict:
    """A free AI voice from the script, or the member's own recording. Then it goes into Blender."""
    if up is not None:
        ext = os.path.splitext(up.filename or "")[1].lower()
        if ext not in AUDIO:
            return {"ok": False, "message": "Use an MP3, WAV, M4A, OGG, AAC or FLAC file."}
        raw = await up.read(25 * 1024 * 1024 + 1)
        if len(raw) > 25 * 1024 * 1024:
            return {"ok": False, "message": "That recording is too big (max 25 MB). Save it as MP3."}
        label = "Your own voice"
    else:
        script = re.sub(r"\s+", " ", script).strip()
        if len(script.split()) < 5:
            return {"ok": False, "message": "Put the narration in the box first."}
        if len(script) > 6000:
            return {"ok": False, "message": "That script is too long (max 6,000 characters, about 6 minutes)."}
        if voice not in VOICES:
            return {"ok": False, "message": "Pick a voice."}
        try:
            raw, words = await asyncio.wait_for(_speak(script, voice), 150)
        except Exception as e:  # noqa: BLE001
            log.warning("studio voice: %s", str(e)[:150])
            return {"ok": False, "message": "The free voice service did not answer. Try again, or upload your own recording."}
        ext, label = ".mp3", VOICES[voice].split(" · ")[0]
    if len(raw) < 1000:
        return {"ok": False, "message": "No sound came back. Try again."}
    name = await run(new_name, user, ext)
    path = os.path.join(folder(user), name)

    def save():
        with open(path, "wb") as f:
            f.write(raw)
    await run(save)
    if up is not None:
        try:
            words = await run(_listen, path)
        except Exception as e:  # noqa: BLE001
            log.warning("studio listen: %s", str(e)[:150])
            return {"ok": False, "message": "Your recording could not be read: " + str(e)[:120]}
    if not words:
        return {"ok": False, "message": "No words were heard in that sound."}
    secs = words[-1][2]

    def keep():
        with open(path + ".json", "w", encoding="utf-8") as f:
            json.dump(words, f, ensure_ascii=False)
        _set(user, "stvoice", {"name": name, "seconds": secs, "label": label, "lines": _lines(words), "at": time.time(), "src": source(script, voice) if up is None else ""})
        note(user, f"🎙 Voice-over ready: {label}, {secs:.0f} seconds. The whole animation is timed to it. Want another voice or other words? Just say it.", [name])
        _queue(user, "🎙 Put the voice-over in Blender", f"import dv\ndv.voice({name!r}, {json.dumps(words, ensure_ascii=False)})")
    await run(keep)
    return {"ok": True}


# ---------------------------------------------------------------- facts from the web, and a second pair of eyes on the stills (Gemini)
def _gemini(parts: list, tools=None, timeout=90) -> dict:
    key = apikeys.get("gemini")
    if not key:
        raise RuntimeError("no Gemini key")
    body, last = {"contents": [{"role": "user", "parts": parts}], "generationConfig": {"temperature": 0.3, "maxOutputTokens": 6000}}, None
    if tools:
        body["tools"] = tools
    for m in dict.fromkeys([db.get_setting("chat_model", ""), "gemini-flash-latest", "gemini-flash-lite-latest"]):
        if not m:
            continue
        try:
            req = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "x-goog-api-key": key})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())["candidates"][0]
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"Gemini: {last}")


def _said(c: dict) -> str:
    return "".join(p.get("text", "") for p in c.get("content", {}).get("parts", []) if not p.get("thought")).strip()


def facts(user: str, q: str) -> dict:
    q = re.sub(r"\s+", " ", q).strip()[:400]
    if len(q) < 4:
        return {"ok": False, "message": "Say the topic first."}
    try:
        c = _gemini([{"text": "Search the web and list 5 to 8 checked facts for a short explainer video, Philippine sources first when they exist. One line each, "
                              "with the number and unit when there is one, simple English. Leave out anything the sources do not clearly say. Topic: " + q}],
                    [{"google_search": {}}])
        text = _said(c)
        src = [(w["web"].get("title") or "source", w["web"]["uri"]) for w in (c.get("groundingMetadata") or {}).get("groundingChunks", []) if (w.get("web") or {}).get("uri")]
    except Exception as e:  # noqa: BLE001
        log.warning("studio facts: %s", str(e)[:150])
        return {"ok": False, "message": "The web check is not available right now. Check the facts yourself before you use them in the script."}
    if not text or not src:                                 # an answer without sources is only the AI's memory: don't call it checked
        return {"ok": False, "message": "No web sources came back, so nothing was checked. Try again, or check the facts yourself."}
    seen = dict((u, t) for t, u in src)
    note(user, f"🔎 Facts from the web about: {q}\n\n{text[:4000]}\n\nSources:\n" + "\n".join(f"{t[:80]}: {u}" for u, t in list(seen.items())[:8])
         + "\n\nOpen a source or two to make sure before you use a number.")
    return {"ok": True}


def see(user: str) -> str:
    """Show the newest test stills to an AI that can see. → what should be fixed ("All stills are fine." when nothing), "" when it can't look now."""
    import base64
    pics = []
    for h in reversed(studio.history(user, "blender", 40)):
        m = re.search(r"^MEDIA: (.+)$", h["reply"], re.M)
        if m and ".jpg" in m.group(1):
            pics = [p for p in (path_of(user, x) for x in m.group(1).split("|")) if p]
            break
    if not pics:
        return ""
    parts = [{"text": "These are test stills, in order, from a low-poly 3D explainer video. The empty space under the middle is for captions. Say what is wrong in each "
                      "picture that has a problem: something cut off, hidden, floating, sunk in the ground, inside another thing, too small, too dark, too bright, "
                      "a label that covers something or can't be read, a picture where the subject is not clear. One line per problem: 'Still N: problem → fix'. "
                      "Do not mention pictures that are fine. No praise. If all are fine say: All stills are fine."}]
    for p in pics[:12]:
        with open(p, "rb") as f:
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(f.read()).decode()}})
    return _said(_gemini(parts, timeout=60))


# ---------------------------------------------------------------- what the AI knows about all this
KIT_RULES = '''
USE ONLY THE TOOLKIT `dv` (always there, `import dv`). STRICT dv-only: NEVER import or use bpy (no `import bpy`, no `bpy.`),
scripts with bpy are rejected before Blender. Build a missing thing from dv.box / dv.cylinder / dv.ball parts inside a dv.group.
VOICE: never dv.voice("some text") - wrong, it errors. The website makes the English voice-over from your SCRIPT: block and
VOICE: Andrew (Ava/Brian/Emma) line, and only the website calls the internal dv.voice("voice.mp3", [["word",0.0,0.4],...])
(file name + word timings). Your script only ends with dv.finish(). Never dv.render; the website renders.
FRAMING-SAFE TEMPLATE (9:16): dv.house((0,5,0),...) BEHIND, roof far behind/above nobody; characters FRONT YARD y=-2 to -4,
x -1.6..1.6, feet z=0, fully inside frame with head room; chicken/animals z=0 front yard; camera
dv.shot(t0,t1,(0,-13,3.2),(0,-1,1.2)) group, (0,-8,2.4)->(0,-2.5,1.1) close-up; bottom fifth empty for captions;
never a character inside/under/in front of the roof, never cut-off heads or feet. ASSET SCENE: installed rigs survive
dv.start; in a Spring scene call dv.show_asset("spring") then dv.animate_asset("spring", action="walk") right after dv.start - the Spring girl stands clearly visible
in the CENTRE at (0,-2.5,0). LOCKED ASSET CAMERA: dv.asset_camera(t0,t1) for every shot (style="close"/"wide" only when asked) - full body centre, 40-60% of frame height, head/feet/hands inside, caption space below; dv.shot() is clamped to the same framing, never invent far/close cameras for her. ENVIRONMENT BEHIND: trees/props/houses y>=0 behind her or far sides |x|>=3, NOTHING between camera and her. FROZEN FOREST/SPIRIT: dv.frozen_forest() and dv.spirit() are safe built-ins - never invent snow/spirit code from parts (that errors). Rain/Snow hidden, viewport simplified (stills/preview use a fast Eevee proxy, HD keeps full quality).
Never a dv.person stand-in when the Spring rig is installed. Times are SECONDS, sizes are metres, z is up, the front looks to -Y, so cameras stand at negative Y.
Start of a video (this empties the scene): dv.start(seconds, size="9:16"|"16:9"|"1:1", mood="day"|"morning"|"sunset"|"night"|"storm"|"studio", name="title", ground="grass")
End of every video script: dv.finish()   (dv.finish(voice=False) when the member wants no voice-over; dv.finish(hd=60) only when they asked for 60 fps)
Things, each returns an object you can move: dv.house(loc,w,d,h,wall,roof,kind="house"|"open",cut=False,rot=0)  (kind="open" = coop, shed, stall; cut=True opens the front)
 dv.person(loc,shirt,pants,rot=0,hat=None)  dv.chicken(loc,size,color,rot)  dv.fish(loc,size,color)  dv.car(loc,color,rot)  dv.tree(loc,h)  dv.palm(loc,h)  dv.bush(loc,size)  dv.rock(loc,size)
 dv.cloud(loc,size)  dv.fence(a,b,h)  dv.road(a,b,width)  dv.pond(loc,size)  dv.patch(loc,(w,d),color)  dv.drum(loc,color,h,words)  dv.sign(words,loc,size,rot=0)  dv.thermometer(loc,h,level)
 dv.nature(spread,count,keep) = trees around the stage, keep = empty radius.  dv.lamp(loc,color,power)
 dv.asset_camera(t0,t1,style="full") locked rig camera.  dv.frozen_forest() snow forest behind her.  dv.spirit() glowing ancient spirit beside her.
 dv.box(size,loc,color,rot,parent)  dv.cylinder(r,h,loc,color,rot,parent,top=)  dv.ball(r,loc,color,squash,parent=)  dv.line(points,color,r)  dv.text(words,loc,size,color)  dv.group(name,loc)
 loc of box, cylinder and ball is their MIDDLE. Extra looks: glow=0.5, alpha=0.4, metal=1, rough=0.2. Colours: white black gray dark red orange yellow green darkgreen lime blue sky navy teal
 purple pink brown wood sand soil grass concrete metal skin water hot cold cream, or "#RRGGBB".
Movement: dv.move(o,t0,t1,to)  dv.turn(o,t0,t1,deg,axis="z")  dv.resize(o,t0,t1,scale)  dv.pop(o,t) appear  dv.show(o,t0,t1) only visible then  dv.hide(o,t)  dv.bob(o,t0,t1,height)  dv.fill(thermometer,t0,t1,level 0-1)
 dv.walk(person,t0,t1,to)  dv.wave(person,t0,t1)  dv.point(person,t0,t1)  dv.nod(person or chicken,t0,t1,deg)  (deg=60 = a chicken pecking)
 dv.flow(points,t0,t1,color="cold"|"hot"|"water"|"yellow",count,speed,size) arrows that keep moving: air, heat, water, electricity.  dv.arrow(a,b,color,t)  dv.smoke(loc,t0,t1,color)
Camera: dv.shot(t0,t1,cam,look,cam2=None,look2=None,lens=35) one per shot, no gaps, from 0 to the end; cam2/look2 = slow move. In 9:16 a person needs about 5 m distance, a house 12 to 14 m.
Labels: dv.label(words,at,t0,t1,color,ink) short name tags (max 18 letters); they stay inside the picture by themselves. Do not make captions: they are added from the voice-over.
A good video: something new to look at every 3 to 6 seconds, the subject big in the picture, things that touch the ground really at z=0 (a house floor is at z=0.2), before and after shown as two versions with dv.show.
The website renders the video by itself after the script ran. Never call dv.render, never set render paths, never render in a script.
Example:
import dv
dv.start(10, mood="day", name="Hangin sa manukan")
dv.patch((0,-1,0),(12,13),"soil"); dv.nature(18,18,8); dv.cloud((-8,22,13),2.4)
coop = dv.house((0,0,0),4,6,2.4,roof="red",kind="open",cut=True)
for i,(x,y) in enumerate(((-1.2,-1.6),(0.3,-2.2),(1.1,0.4))): dv.nod(dv.chicken((x,y,0.2),0.55,rot=i*50),0,10,60,1.1+i*0.1)
dv.flow([(-7,0,1.7),(0,0,1.9),(7,0,1.8)],5,10,"cold",6,2.4,0.24)
dv.shot(0,5,(7.5,-14,6),(0,-0.5,1.6),(5.5,-12,5)); dv.shot(5,10,(0.6,-11.5,3.4),(0,0,1.9))
dv.label("Malamig na hangin",(-3,0,2),5.5,9.5,"cold")
dv.finish()
'''

VIDEO_TALK = '''
WHAT YOU CAN PUT IN A MESSAGE. Each on lines of its own, exactly like this, at the end:
OPTIONS:
* 1 minute :: Fits 2 ideas and a payoff
- 30 seconds :: One idea only
(the member can press one; "*" is the one you recommend; after "::" a short reason; 2 to 13 options, plus they can always type something else)
FACTS: what to look up, in English      (the website searches the web by itself, the facts with their sources come into the chat, and then it is your turn again)
VOICE: Angelo      (the website makes the voice-over from your last SCRIPT by itself. Filipino: Angelo or Blessica. English: Andrew, Ava, Brian or Emma)
BUTTON: voice      (only for "my own recording": opens the box where they upload it)
DO: stills    DO: preview    DO: hd30    DO: hd60    DO: go    DO: wait    DO: stop
(the website does it at once; one per message, and only when the member asks for it: "render it again", "HD in 60 fps", "continue", "wait", "stop")
Results come into the chat as [Studio Link]. Never write that you made, saw or checked something yourself.

EVERYTHING AFTER ▶ RUN IS AUTOMATIC. When your video script ran, the website makes the test stills, lets an AI look at them, makes the preview, gives the
member a few minutes to watch it, then makes the HD video and saves it in their Google Drive. Never tell them to press a button for any of that. ▶ Run is the only
thing they press. There is NO Render Preview button inside Blender: never tell them to press one there. If they ask for the preview, write DO: preview
(or they press ▶ Render Preview on this website, or type "Render Preview" in the chat — the website queues it in their Blender by itself). If they want a change at any moment: write the whole script again; after Run everything starts again by itself with the new version.
ASSET LIBRARY: free CC-BY Blender Studio rigs (Spring, Rain) install from the Asset Library card on this website, or the member types "Install Spring rig" / "install all assets" in the chat and the website queues it in their Blender by itself. Never write download code yourself. Their credit must be included in the video description. In a Spring scene the installed Spring girl is the star: dv.show_asset("spring") then dv.animate_asset("spring", action="walk") after dv.start, centre frame and clearly visible, Rain hidden, viewport simplified so Blender does not lag. The character MUST move (walk/arm/head/blink via dv.animate_asset), never only the camera; LOCKED dv.asset_camera(t0,t1) every shot frames her fully - feet and hands inside the 9:16 frame, head room above, environment behind her, dv.frozen_forest()/dv.spirit() for frozen forest/spirit scenes.
The render keeps their computer under 90% use by itself (hardware protection by david_5522). There is nothing to switch on.

A 3D EXPLAINER VIDEO goes like this. If the member's own instructions have other steps, follow theirs, but keep the voice-over before the Blender script.
Begin every message with one line: STEP: number/12 name
1 Category: options such as House and building, Water and plumbing, Electricity, Machines and cars, Farming and plants, Animals, Kitchen and food, Gadgets, Body and health, Science and nature, Money, Safety and disasters, Roads and cities.
2 Topic: 4 or 5 strong ideas in that category, each a question people really wonder about.
3 Length: 30 seconds, 1, 2 or 3 minutes. Say how long the preview and the HD take on THIS computer for each one (numbers below; the time grows with the length).
4 Name of their channel, for the signs and things in the 3D world.
5 Facts: write FACTS: with what to look up. Use only facts that came back or that the member gave.
6 Script: hook in the first sentence, then the ideas one by one, a payoff, and a last line that leads back into the first. About 150 words a minute, in the member's language, simple words. Put it between these two lines so the voice-over can use it:
SCRIPT:
...
END SCRIPT
  Ask if it is okay.
7 Voice: options: the two voices of their language, "My own recording", "No voice-over". After they choose a voice write VOICE: with its name, and in the same message go on with step 8.
  For their own recording: BUTTON: voice, and wait until it is in the chat.
8 Shot plan: a numbered list, each shot with seconds, what is seen, camera. Ask if it is okay.
9 World and animation: after their yes, when the voice-over is ready, write the whole script for Blender once, with every shot, movement and label on the real times of the voice-over.
  dv.start gets the voice-over's length + 0.5. In the same message: 5 titles and a short description with hashtags. Then they press ▶ Run.
10 Test stills, 11 Preview, 12 HD: automatic. If the AI that looked at the stills or the member found something wrong, write the whole script again with the fix.
'''
