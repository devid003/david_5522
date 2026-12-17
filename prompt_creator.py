"""Prompt Creator: a member uploads one short raw video and gets ready-to-use AI prompts
(image prompt and video prompt) that describe it, made by Google Gemini (free tier).

Access needs a one-time key the owner makes on the dashboard, in the form DAVID_5522-12345678.
Each result is saved in the member's history and reported to the AI studio log channel.
"""
import base64
import datetime as dt
import json
import re
import logging
import secrets
import time
import urllib.error
import urllib.request

import apikeys
import db

log = logging.getLogger("prompt_creator")
KEY_PREFIX = "DAVID_5522-"
MAX_VIDEO = 1024 * 1024 * 1024        # 1 GB. Big files go through Gemini's File API (up to 2 GB)
INLINE_MAX = 19 * 1024 * 1024         # up to this size the video is sent inline with the request
_CHUNK = 8 * 1024 * 1024              # upload big files in 8 MB pieces so memory stays low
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
            "model": db.get_setting("pc_model", "gemini-3.8-flash") or "gemini-3.8-flash"}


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


KEY_TTL = 300          # a key must be redeemed within 5 minutes


def make_key(for_uid: int, note: str = "") -> str:
    """One key for one Discord user ID. It works only on the website account linked to that ID
    and only within 5 minutes."""
    keys = _keys()
    k = KEY_PREFIX + f"{secrets.randbelow(10**8):08d}"
    while k in keys:
        k = KEY_PREFIX + f"{secrets.randbelow(10**8):08d}"
    now = int(time.time())
    keys[k] = {"created": now, "expires": now + KEY_TTL, "for_uid": str(for_uid), "note": note[:60],
               "used_by": "", "used_at": 0, "dm": ""}
    # keep the list tidy: forget unused keys that expired more than a week ago
    keys = {key: v for key, v in keys.items() if v.get("used_by") or v.get("expires", now) > now - 7 * 86400}
    _save_keys(keys)
    return k


def set_dm_result(key: str, result: str) -> None:
    keys = _keys()
    if key in keys:
        keys[key]["dm"] = result[:40]
        _save_keys(keys)


def list_keys() -> list:
    now = int(time.time())
    out = []
    for k, v in _keys().items():
        st = "used" if v.get("used_by") else ("expired" if v.get("expires") and v["expires"] <= now else "waiting")
        out.append({"key": k, **v, "status": st, "left": max(0, int(v.get("expires", 0)) - now)})
    return sorted(out, key=lambda x: -x.get("created", 0))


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


def redeem(user: str, key: str, user_discord_id: int = 0) -> str:
    key = (key or "").strip().upper().replace(" ", "")
    for alias in ("DAVID5522", "DAVD_5522", "DAVD5522", "DAVID_5522"):
        if key.startswith(alias):
            key = KEY_PREFIX + key[len(alias):].lstrip("-_")
            break
    keys = _keys()
    rec = keys.get(key)
    if rec is None:
        return "That key isn't valid. Check it and try again."
    if rec.get("used_by"):
        return "That key was already used." if rec["used_by"] != user else ""
    if rec.get("for_uid") and str(user_discord_id) != str(rec["for_uid"]):
        return "This key isn't for your Discord account. Ask the owner for your own key."
    if rec.get("expires") and rec["expires"] <= time.time():
        return "That key expired (keys work for 5 minutes). Ask the owner for a new one."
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
    if code == 404:
        return "No working Gemini model was found for this key. Tell the owner (API keys → Google Gemini)."
    return f"The prompt creator answered with error {code}."


_API = "https://generativelanguage.googleapis.com"


def _upload_file(fileobj, size: int, mime: str, filename: str) -> dict:
    """Resumable upload to the Gemini File API, in pieces. Returns the file resource (name, uri, state)."""
    key = apikeys.get("gemini")
    start = urllib.request.Request(f"{_API}/upload/v1beta/files", method="POST", data=json.dumps(
        {"file": {"display_name": (filename or "video")[:100]}}).encode(), headers={
        "x-goog-api-key": key, "X-Goog-Upload-Protocol": "resumable", "X-Goog-Upload-Command": "start",
        "X-Goog-Upload-Header-Content-Length": str(size), "X-Goog-Upload-Header-Content-Type": mime,
        "Content-Type": "application/json"})
    with urllib.request.urlopen(start, timeout=60) as r:
        upload_url = r.headers.get("X-Goog-Upload-URL") or r.headers.get("x-goog-upload-url")
    if not upload_url:
        raise RuntimeError("no upload address")
    fileobj.seek(0)
    offset = 0
    info = {}
    while offset < size:
        piece = fileobj.read(_CHUNK)
        if not piece:
            break
        last = offset + len(piece) >= size
        req = urllib.request.Request(upload_url, method="POST", data=piece, headers={
            "Content-Length": str(len(piece)), "X-Goog-Upload-Offset": str(offset),
            "X-Goog-Upload-Command": "upload, finalize" if last else "upload"})
        with urllib.request.urlopen(req, timeout=300) as r:
            body = r.read()
        offset += len(piece)
        if last:
            info = (json.loads(body or b"{}") or {}).get("file", {})
    if not info.get("name"):
        raise RuntimeError("upload not finished")
    # Wait until Gemini has processed the video.
    for _ in range(120):
        if info.get("state") == "ACTIVE":
            return info
        if info.get("state") == "FAILED":
            raise RuntimeError("Gemini could not process the video")
        time.sleep(3)
        req = urllib.request.Request(f"{_API}/v1beta/{info['name']}", headers={"x-goog-api-key": key})
        with urllib.request.urlopen(req, timeout=30) as r:
            info = json.loads(r.read() or b"{}")
    raise TimeoutError()


def _delete_file(name: str) -> None:
    try:
        req = urllib.request.Request(f"{_API}/v1beta/{name}", method="DELETE",
                                     headers={"x-goog-api-key": apikeys.get("gemini")})
        urllib.request.urlopen(req, timeout=30).close()
    except Exception:  # noqa: BLE001
        log.warning("Could not delete Gemini file %s", name)


def create(user: str, video, mime: str, filename: str, output: str, is_owner: bool = False,
           size: int | None = None) -> dict:
    """video is the bytes, or an open file (then pass size). Files over 19 MB use the File API."""
    cfg = settings()
    if not cfg["on"] or not ready():
        return {"ok": False, "message": "The prompt creator is switched off right now."}
    if not is_owner and not has_access(user):
        return {"ok": False, "message": "Redeem your Prompt Creator key first."}
    mime = (mime or "").lower().split(";")[0]
    if mime not in VIDEO_TYPES:
        return {"ok": False, "message": "Upload a video file (MP4, MOV or WEBM)."}
    fileobj = None if isinstance(video, (bytes, bytearray)) else video
    size = len(video) if fileobj is None else int(size or 0)
    if size < 10_000:
        return {"ok": False, "message": "That video looks empty. Try another file."}
    if size > MAX_VIDEO:
        return {"ok": False, "message": "That video is too big. Use a video under 1 GB."}
    output = output if output in OUTPUTS else "both"
    if not is_owner:
        if used_today(user) >= cfg["limit"]:
            return {"ok": False, "message": f"You made {cfg['limit']} prompts in the last 24 hours. Try again later."}
        if time.monotonic() - _last.get(user, -99) < 20:
            return {"ok": False, "message": "Wait a few seconds before the next video."}
    _last[user] = time.monotonic()

    uploaded = None
    if size <= INLINE_MAX:
        raw = video if fileobj is None else (fileobj.seek(0) or fileobj.read())
        part = {"inline_data": {"mime_type": mime, "data": base64.b64encode(raw).decode()}}
    else:
        try:
            uploaded = _upload_file(fileobj or __import__("io").BytesIO(video), size, mime, filename)
        except urllib.error.HTTPError as e:
            log.warning("Gemini file upload failed %s", e.code)
            return {"ok": False, "message": _reason(e.code, "")}
        except TimeoutError:
            return {"ok": False, "message": "Gemini took too long to process that video. Try a shorter one."}
        except Exception as e:  # noqa: BLE001
            log.warning("Gemini file upload failed: %s", e)
            return {"ok": False, "message": f"Couldn't upload the video ({str(e)[:80]}). Try again."}
        part = {"file_data": {"mime_type": uploaded.get("mimeType") or mime, "file_uri": uploaded["uri"]}}
    try:
        return _ask(user, part, mime, filename, output, cfg)
    finally:
        if uploaded:
            _delete_file(uploaded["name"])


_MODEL_CACHE = {"name": "", "at": 0.0}


FALLBACK_MODELS = ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash",
                   "gemini-flash-latest", "gemini-3.5-flash-lite"]


def _candidates() -> list:
    """Models to try, newest 'flash' first: the live list from Google plus a fixed backup list."""
    found = []
    try:
        req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                                     headers={"x-goog-api-key": apikeys.get("gemini")})
        with urllib.request.urlopen(req, timeout=30) as r:
            models = json.loads(r.read() or b"{}").get("models", [])
        bad = ("preview", "exp", "tts", "image", "live", "embedding", "audio", "transcribe", "robotics", "omni")
        for m in models:
            n = m.get("name", "").split("/", 1)[-1]
            if "generateContent" in (m.get("supportedGenerationMethods") or []) and "flash" in n \
                    and not any(w in n for w in bad) and not n.startswith(("gemini-1", "gemini-2")):
                found.append(n)
        def ver(n):
            v = re.findall(r"(\d+(?:\.\d+)?)", n)
            return (float(v[0]) if v else 0, "lite" not in n)
        found.sort(key=ver, reverse=True)
    except Exception as e:  # noqa: BLE001
        log.warning("ListModels failed: %s", e)
    out = []
    for n in found + FALLBACK_MODELS:
        if n not in out:
            out.append(n)
    return out[:8]


def gemini_generate(model: str, body: dict, timeout: int = 600) -> dict:
    """POST generateContent. If the model is gone (404), try newer models until one works and remember it."""
    def call(m):
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
            data=json.dumps(body).encode(), method="POST",
            headers={"x-goog-api-key": apikeys.get("gemini"), "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    def mark(ok, msg=""):
        try:
            db.set_setting("gemini_health", json.dumps({"ok": ok, "msg": msg[:200], "at": int(time.time())}))
        except Exception:  # noqa: BLE001
            pass
    # Busy (503/500/502/504) -> wait and retry, then move to other models. Gone (404) -> other models.
    last = None
    tried = [model] + [m for m in _candidates() if m != model]
    for i, m in enumerate(tried[:6]):
        for attempt in range(3 if i == 0 else 2):
            try:
                out = call(m)
                if m != model:
                    log.warning("Gemini %s failed; now using %s", model, m)
                    try:
                        db.set_setting("pc_model", m)
                    except Exception:  # noqa: BLE001
                        pass
                mark(True)
                return out
            except urllib.error.HTTPError as e:
                last = e
                if e.code in (500, 502, 503, 504):
                    time.sleep(2 + attempt * 4)
                    continue
                if e.code == 404:
                    break
                mark(e.code == 429, f"error {e.code}")
                raise
            except TimeoutError as e:
                last = e
                break
    if isinstance(last, urllib.error.HTTPError) and last.code != 404:
        mark(True, f"Google busy (error {last.code}) — retried, try again soon")
        raise last
    mark(False, "no working model (404)")
    raise last

def _ask(user: str, part: dict, mime: str, filename: str, output: str, cfg: dict) -> dict:
    body = {"contents": [{"role": "user", "parts": [part, {"text": INSTRUCTION}]}],
        "generationConfig": {"temperature": 0.6, "responseMimeType": "application/json"}}
    started = time.monotonic()
    try:
        data = gemini_generate(cfg["model"], body)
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
