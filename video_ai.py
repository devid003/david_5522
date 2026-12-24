"""AI Video Studio for members, powered by Agnes AI (apihub.agnes-ai.com).

The owner pastes the Agnes AI key on the dashboard (API keys page) and picks the models,
the daily limit per member and whether the studio is on. Members type a prompt, pick model,
resolution, length and shape, and the page waits for the video and shows it with a download link.

Agnes flow: POST /v1/videos -> video_id, then poll GET /agnesapi?video_id=..&model_name=..
(older models answer on GET /v1/videos/<id>) until status is completed/failed; the video is in "url".
"""
import datetime as dt
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

import apikeys
import db

log = logging.getLogger("video_ai")
BASE = "https://apihub.agnes-ai.com"
DEFAULT_MODELS = "agnes-video-2.5-flash, agnes-video-3.0-preview"
FREE_MODEL = "agnes-video-2.5-flash"   # Agnes's free video model (4-12 s, 720P)
SIZES = ["720P", "1080P"]
SECONDS = ["5", "8", "10", "12"]
RATIOS = ["16:9", "9:16", "1:1"]


def settings() -> dict:
    v = db.get_setting("vgen_limit", "2")
    return {"on": db.get_setting("vgen_on", "1") == "1",
            "limit": int(v) if str(v).isdigit() else 2,
            "models": [m.strip() for m in (db.get_setting("vgen_models", DEFAULT_MODELS) or DEFAULT_MODELS).split(",")
                       if m.strip()][:10]}


def _today() -> str:
    return dt.datetime.utcnow().strftime("%Y-%m-%d")


def used_today(user: str) -> int:
    day, _, n = (db.get_setting(f"vgen_n:{user}", "") or "").partition("|")
    return int(n) if day == _today() and n.isdigit() else 0


def _count(user: str) -> None:
    db.set_setting(f"vgen_n:{user}", f"{_today()}|{used_today(user) + 1}")


def history(user: str) -> list:
    try:
        v = json.loads(db.get_setting(f"vgen_h:{user}", "[]") or "[]")
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def _save_history(user: str, items: list) -> None:
    db.set_setting(f"vgen_h:{user}", json.dumps(items[:12]))


def _call(method: str, url: str, payload=None, timeout=60) -> dict:
    headers = {"Authorization": f"Bearer {apikeys.get('agnes')}", "Accept": "application/json"}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def _reason(code: int, detail: str) -> str:
    d = (detail or "").lower()
    if code == 401:
        return "The video service key isn't working. Tell the owner (API keys → Agnes AI)."
    if code == 429:
        return "The video service is busy (too many requests). Try again in a minute."
    if code in (402, 403) or "quota" in d or "balance" in d or "credit" in d:
        return "The video service is out of credits or not allowed for this model. Tell the owner."
    if code == 400:
        msg = ""
        try:
            msg = json.loads(detail).get("error", {}).get("message", "")
        except Exception:
            pass
        return "The video service didn't accept that request" + (f": {msg[:160]}" if msg else ". Try a different model or setting.")
    return f"The video service answered with error {code}. Try again later."


def _payloads(model: str, prompt: str, size: str, seconds: str, ratio: str) -> list:
    """Agnes models take different request shapes. Returns the full payload, then simpler fallbacks."""
    m = model.lower()
    secs = max(4, min(int(seconds), 12))
    if "v2.0" in m or "video-v2" in m:
        # Legacy model: pixel size + frame count (24 fps). Agnes snaps to the nearest supported preset.
        base = {"720P": 720, "1080P": 1080}.get(size, 720)
        w, h = {"16:9": (base * 16 // 9, base), "9:16": (base, base * 16 // 9), "1:1": (base, base)}.get(ratio, (1280, 720))
        w, h = w // 32 * 32, h // 32 * 32
        return [{"model": model, "prompt": prompt, "width": w, "height": h, "num_frames": secs * 24 + 1, "frame_rate": 24},
                {"model": model, "prompt": prompt, "width": 1152, "height": 768, "num_frames": 121, "frame_rate": 24}]
    if "2.5" in m or "flash" in m:
        size = "720P"                       # the 2.5 series makes 720P clips
    full = {"model": model, "prompt": prompt, "seconds": str(secs), "size": size, "aspect_ratio": ratio}
    if "3.0" in m:
        full["mode"] = "text"
    return [full, {"model": model, "prompt": prompt, "seconds": "5", "size": "720P" if "3.0" not in m else "1080P",
                   "aspect_ratio": "16:9", **({"mode": "text"} if "3.0" in m else {})}]


def _detail(e) -> str:
    try:
        return e.read(600).decode("utf-8", "replace")
    except Exception:
        return ""


def create_sync(user: str, prompt: str, model: str, size: str, seconds: str, ratio: str) -> dict:
    res = _create_once(user, prompt, model, size, seconds, ratio)
    if not res.get("ok") and model != FREE_MODEL:
        m = res.get("message", "").lower()
        # Paid model out of credits or down: fall back to the free model automatically.
        if any(w in m for w in ("quota", "credits", "unavailable", "not allowed", "had a problem")):
            res2 = _create_once(user, prompt, FREE_MODEL, "720P", seconds, ratio)
            if res2.get("ok"):
                res2["note"] = f"{model} wasn't available, so this one is being made with the free {FREE_MODEL} (720P)."
                return res2
    return res


def _create_once(user: str, prompt: str, model: str, size: str, seconds: str, ratio: str) -> dict:
    data, last_code, last_detail = None, 0, ""
    for n, payload in enumerate(_payloads(model, prompt, size, seconds, ratio)):
        try:
            data = _call("POST", f"{BASE}/v1/videos", payload, timeout=120)
            break
        except urllib.error.HTTPError as e:
            last_code, last_detail = e.code, _detail(e)
            log.warning("Agnes create failed (try %s) %s: %s", n + 1, e.code, last_detail[:300])
            if e.code not in (400, 422, 500, 502, 503, 520):
                break                       # 401 / 402 / 429: a simpler request won't help
            time.sleep(2)
        except Exception as e:
            return {"ok": False, "message": f"Couldn't reach the video service ({type(e).__name__}). Try again."}
    if data is None:
        msg = _reason(last_code, last_detail)
        agnes = ""
        try:
            j = json.loads(last_detail)
            agnes = (j.get("error") or {}).get("message", "") if isinstance(j.get("error"), dict) else str(j.get("message") or j.get("error") or "")
        except Exception:
            s = last_detail.strip()
            agnes = s[:160] if s and "<" not in s and not s.startswith("{") else ""
        if "queue" in last_detail.lower():
            msg = "The video service queue is full right now. Nothing was used; try again in a few minutes."
        elif last_code >= 500:
            msg = ("The video service had a problem making this video, even with simpler settings. "
                   "Try a different model, a shorter length or 16:9, or try again in a few minutes.")
        if agnes:
            msg += f" (Agnes: {agnes[:160]})"
        return {"ok": False, "message": msg}
    vid = str(data.get("video_id") or data.get("id") or data.get("task_id") or "")
    if not vid:
        return {"ok": False, "message": "The video service didn't return a job ID. Try again."}
    _count(user)
    items = history(user)
    items.insert(0, {"id": vid, "model": model, "prompt": prompt[:300], "size": size, "seconds": seconds,
                     "ratio": ratio, "status": data.get("status", "queued"), "url": "", "at": int(time.time())})
    _save_history(user, items)
    return {"ok": True, "id": vid}


def status_sync(user: str, vid: str) -> dict:
    items = history(user)
    job = next((x for x in items if x.get("id") == vid), None)
    if job is None:
        return {"ok": False, "message": "Video not found."}
    if job.get("status") in ("completed", "failed") and (job.get("url") or job.get("status") == "failed"):
        return {"ok": True, **job}
    data = None
    for url in (f"{BASE}/agnesapi?video_id={urllib.parse.quote(vid)}&model_name={urllib.parse.quote(job['model'])}",
                f"{BASE}/agnesapi?video_id={urllib.parse.quote(vid)}",
                f"{BASE}/v1/videos/{urllib.parse.quote(vid)}"):
        try:
            data = _call("GET", url, timeout=30)
            break
        except urllib.error.HTTPError as e:
            if e.code in (404, 405):
                continue
            if e.code in (429, 500, 502, 503, 504):
                return {"ok": True, **job, "status": job.get("status") or "in_progress"}
            return {"ok": False, "message": _reason(e.code, "")}
        except Exception:
            return {"ok": True, **job}
    if data is None:
        return {"ok": True, **job}
    inner = data.get("data") if isinstance(data.get("data"), dict) else data
    st = str(inner.get("status") or job.get("status") or "in_progress").lower()
    st = {"succeeded": "completed", "success": "completed", "processing": "in_progress", "running": "in_progress",
          "pending": "queued", "error": "failed"}.get(st, st)
    link = inner.get("url") or inner.get("video_url") or ""
    if not link and isinstance(inner.get("output"), dict):
        link = inner["output"].get("url") or inner["output"].get("video_url") or ""
    job.update(status=st, url=link or job.get("url", ""), progress=inner.get("progress"),
               error=str((inner.get("error") or {}).get("message") if isinstance(inner.get("error"), dict)
                         else (inner.get("error") or ""))[:200])
    _save_history(user, items)
    return {"ok": True, **job}


def mark_logged(user: str, vid: str) -> bool:
    """Marks a finished video as reported. Returns True only the first time (so it's reported once)."""
    items = history(user)
    for x in items:
        if x.get("id") == vid:
            if x.get("logged"):
                return False
            x["logged"] = 1
            _save_history(user, items)
            return True
    return False


def set_drive(user: str, vid: str, link: str) -> None:
    """Remember where the finished video is in the member's Google Drive."""
    items = history(user)
    for x in items:
        if x.get("id") == vid:
            x["drive"] = link
            _save_history(user, items)
            return
