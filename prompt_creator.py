"""Prompt Creator: a member uploads one short raw video and gets ready-to-use AI prompts
(image prompt and video prompt) that describe it, made by Google Gemini (free tier).

Access needs a one-time key the owner makes on the dashboard, in the form DAVID_5522-12345678.
Each result is saved in the member's history and reported to the AI studio log channel.
"""
import base64
import datetime as dt
import json
import logging
import secrets
import time
import urllib.error
import urllib.request

import apikeys
import db

log = logging.getLogger("prompt_creator")
KEY_PREFIX = "DAVID_5522-"
MAX_VIDEO = 19 * 1024 * 1024          # Gemini accepts up to ~20 MB sent inline with the request
VIDEO_TYPES = {"video/mp4", "video/quicktime", "video/webm", "video/x-matroska", "video/3gpp", "video/mpeg"}
OUTPUTS = {"both": "Image + video prompt", "video": "Video prompt only", "image": "Image prompt only"}
_last: dict = {}

INSTRUCTION = """You are a prompt engineer for AI image and video generators.
Watch this video carefully and write prompts that would recreate it as closely as possible.
Describe only what is visible: subjects (age range, look, clothing, expressions), action and motion,
setting, time of day, lighting, colors, camera angle and camera movement, lens/shot type, mood and style.
Do not name real people, brands or logos. Do not add text overlays or watermarks to the prompts.
Answer in English, as JSON only, with these keys:
{"title": "3-6 word title", "image_prompt": "one detailed paragraph for a still image of the key moment",
 "video_prompt": "one detailed paragraph for an AI video generator, including motion and camera movement",
 "negative_prompt": "short list of things to avoid", "duration_seconds": number, "aspect_ratio": "16:9 or 9:16 or 1:1"}"""


def settings() -> dict:
    v = db.get_setting("pc_limit", "10")
    return {"on": db.get_setting("pc_on", "1") == "1", "limit": int(v) if str(v).isdigit() else 10,
            "model": db.get_setting("pc_model", "gemini-2.5-flash") or "gemini-2.5-flash"}


def ready() -> bool:
    return bool(apikeys.get("gemini"))


# ---------------- access keys ----------------
def _keys() -> dict:
    try:
        v = json.loads(db.get_setting("pc_keys", "{}") or "{}")
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def _save_keys(keys: dict) -> None:
    db.set_setting("pc_keys", json.dumps(keys))


def make_keys(n: int, note: str = "") -> list:
    keys = _keys()
    out = []
    for _ in range(max(1, min(n, 50))):
        k = KEY_PREFIX + f"{secrets.randbelow(10**8):08d}"
        while k in keys:
            k = KEY_PREFIX + f"{secrets.randbelow(10**8):08d}"
        keys[k] = {"created": int(time.time()), "note": note[:60], "used_by": "", "used_at": 0}
        out.append(k)
    _save_keys(keys)
    return out


def list_keys() -> list:
    return sorted(({"key": k, **v} for k, v in _keys().items()), key=lambda x: -x.get("created", 0))


def revoke(key: str) -> bool:
    keys = _keys()
    rec = keys.pop(key, None)
    if rec is None:
        return False
    _save_keys(keys)
    if rec.get("used_by"):
        db.set_setting(f"pc_access:{rec['used_by']}", "")
    return True


def has_access(user: str) -> bool:
    k = db.get_setting(f"pc_access:{user}", "") if user else ""
    return bool(k) and k in _keys()


def redeem(user: str, key: str) -> str:
    key = (key or "").strip().upper().replace(" ", "")
    if key.startswith("DAVID5522"):
        key = KEY_PREFIX + key[len("DAVID5522"):].lstrip("-_")
    keys = _keys()
    rec = keys.get(key)
    if rec is None:
        return "That key isn't valid. Check it and try again."
    if rec.get("used_by") and rec["used_by"] != user:
        return "That key was already used by another account."
    rec.update(used_by=user, used_at=int(time.time()))
    _save_keys(keys)
    db.set_setting(f"pc_access:{user}", key)
    return ""


# ---------------- history and limits ----------------
def history(user: str) -> list:
    try:
        v = json.loads(db.get_setting(f"pc_h:{user}", "[]") or "[]")
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def used_today(user: str) -> int:
    since = time.time() - 86400
    return sum(1 for h in history(user) if h.get("at", 0) >= since)


def _reason(code: int, body: str) -> str:
    b = (body or "").lower()
    if code in (400,) and "api key" in b:
        return "The prompt creator key isn't working. Tell the owner (API keys → Google Gemini)."
    if code == 403:
        return "The prompt creator key isn't allowed. Tell the owner (API keys → Google Gemini)."
    if code == 429 or "quota" in b or "exhausted" in b:
        return "The free daily limit of the prompt creator is used up. Try again later."
    if code == 413 or "too large" in b:
        return "That video is too big. Use a clip under 19 MB (about 1 minute or less)."
    if code == 400:
        return "Gemini couldn't read that video. Try an MP4 under 1 minute."
    if code >= 500:
        return "The prompt creator had a problem. Try again in a minute."
    return f"The prompt creator answered with error {code}."


def create(user: str, video: bytes, mime: str, filename: str, output: str, is_owner: bool = False) -> dict:
    cfg = settings()
    if not cfg["on"] or not ready():
        return {"ok": False, "message": "The prompt creator is switched off right now."}
    if not is_owner and not has_access(user):
        return {"ok": False, "message": "Redeem your Prompt Creator key first."}
    mime = (mime or "").lower().split(";")[0]
    if mime not in VIDEO_TYPES:
        return {"ok": False, "message": "Upload a video file (MP4, MOV or WEBM)."}
    if len(video) < 10_000:
        return {"ok": False, "message": "That video looks empty. Try another file."}
    if len(video) > MAX_VIDEO:
        return {"ok": False, "message": "That video is too big. Use a clip under 19 MB (about 1 minute or less)."}
    output = output if output in OUTPUTS else "both"
    if not is_owner:
        if used_today(user) >= cfg["limit"]:
            return {"ok": False, "message": f"You made {cfg['limit']} prompts in the last 24 hours. Try again later."}
        if time.monotonic() - _last.get(user, -99) < 20:
            return {"ok": False, "message": "Wait a few seconds before the next video."}
    _last[user] = time.monotonic()

    body = {"contents": [{"role": "user", "parts": [
        {"inline_data": {"mime_type": mime, "data": base64.b64encode(video).decode()}},
        {"text": INSTRUCTION}]}],
        "generationConfig": {"temperature": 0.6, "responseMimeType": "application/json"}}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{cfg['model']}:generateContent"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "x-goog-api-key": apikeys.get("gemini"), "Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            data = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read(800).decode("utf-8", "replace")
        except Exception:
            pass
        log.warning("Gemini prompt creator failed %s: %s", e.code, detail[:300])
        return {"ok": False, "message": _reason(e.code, detail)}
    except TimeoutError:
        return {"ok": False, "message": "That took too long. Try a shorter clip."}
    except Exception as e:
        return {"ok": False, "message": f"Couldn't reach the prompt creator ({type(e).__name__}). Try again."}
    try:
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        out = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except Exception:
        fb = (data.get("promptFeedback") or {}).get("blockReason")
        return {"ok": False, "message": "Gemini wouldn't describe that video." if fb else
                "Gemini's answer couldn't be read. Try again."}
    res = {"title": str(out.get("title", "Video prompt"))[:80],
           "image_prompt": str(out.get("image_prompt", ""))[:3000] if output in ("both", "image") else "",
           "video_prompt": str(out.get("video_prompt", ""))[:3000] if output in ("both", "video") else "",
           "negative_prompt": str(out.get("negative_prompt", ""))[:600],
           "aspect_ratio": str(out.get("aspect_ratio", ""))[:8], "duration": str(out.get("duration_seconds", ""))[:6],
           "file": (filename or "video")[:80], "model": cfg["model"], "at": int(time.time()),
           "secs": round(time.monotonic() - started, 1)}
    if not (res["image_prompt"] or res["video_prompt"]):
        return {"ok": False, "message": "Gemini's answer was empty. Try again."}
    items = history(user)
    items.insert(0, res)
    db.set_setting(f"pc_h:{user}", json.dumps(items[:30]))
    return {"ok": True, **res}


def stamp(ts: int, tz) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone(tz).strftime("%Y-%m-%d %I:%M:%S %p")
