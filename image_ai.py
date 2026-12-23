"""AI Image studio for members, powered by Cloudflare Workers AI (free daily allowance).

Credentials: Cloudflare Account ID + API Token, pasted on the dashboard (API keys page) or set as
Render variables CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN. They are only used here, on the server.

Models differ in what they return:
- flux-1-schnell answers JSON: {"result": {"image": "<base64 JPEG>"}, "success": true}
- the Stable Diffusion models answer the raw PNG bytes (Content-Type image/png)
Both are handled. Images are stored in the database so members keep a history.
"""
import base64
import datetime as dt
import json
import logging
import time
import urllib.error
import urllib.request

from sqlalchemy import DateTime, Integer, LargeBinary, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

import apikeys
import db

log = logging.getLogger("image_ai")

MODELS = {
    "@cf/black-forest-labs/flux-1-schnell": {"label": "FLUX.1 schnell (best)", "kind": "json", "steps": (4, 8)},
    "@cf/bytedance/stable-diffusion-xl-lightning": {"label": "SDXL Lightning (fast)", "kind": "binary", "steps": None},
    "@cf/lykon/dreamshaper-8-lcm": {"label": "DreamShaper 8 (artistic)", "kind": "binary", "steps": None},
    "@cf/stabilityai/stable-diffusion-xl-base-1.0": {"label": "Stable Diffusion XL", "kind": "binary", "steps": None},
}
SIZES = {"1:1": (1024, 1024), "16:9": (1344, 768), "9:16": (768, 1344), "4:3": (1152, 896)}

# Pollinations (gen.pollinations.ai). Model IDs come from Pollinations' live list; the owner can edit them.
POLL_BASE = "https://gen.pollinations.ai"
POLL_DEFAULT = "flux, gptimage-large, seedream, kontext, turbo"
_POLL_OLD = ("black-forest-labs/", "tongyi-mai/", "bytedance/", "google/")      # old IDs Pollinations doesn't know

# Filipino drama presets: a full starting prompt members can edit freely.
PRESETS = {
    "Poor Girl vs Billionaire": "A humble young Filipina in a faded dress standing in the rain outside a luxury mansion gate, "
        "a cold billionaire in a tailored suit looking down at her from beside a black car, tears on her cheeks, defiant eyes",
    "Secret DNA Test": "A shocked Filipino family gathered in a hospital hallway, a mother clutching an opened DNA test result "
        "envelope, a young man staring in disbelief, a nurse in the background, tense silence",
    "Cheating Husband": "A heartbroken Filipina wife in a dim bedroom holding her husband's phone showing another woman's "
        "messages, the guilty husband frozen in the doorway, tears and anger",
    "Rich Mistress Confrontation": "A glamorous mistress in designer clothes and the betrayed wife facing each other in a "
        "luxury restaurant, a wine glass tipped over, onlookers gasping, intense eye contact",
    "Hidden Inheritance": "A lawyer reading a will in an old Filipino ancestral house, greedy relatives in shock, a quiet "
        "young caregiver realizing she inherited everything, sepia sunlight through capiz windows",
    "Family Betrayal": "An elderly Filipino father on his knees in a rainy driveway as his own children drive away with his "
        "belongings, a single daughter running back to him, heartbreaking moment",
    "Mansion Confrontation": "A grand staircase inside a Filipino mansion, a rich matriarch in pearls pointing at a crying "
        "young woman holding a baby, family members watching from the hall, dramatic tension",
}
ENHANCE = ("cinematic Filipino teleserye scene, photorealistic, emotional facial expressions, dramatic lighting, "
           "shallow depth of field, 35mm film look, high detail, sharp focus, rich colors, viral Facebook drama "
           "thumbnail composition")


def enhance(prompt: str) -> str:
    """Our own prompt booster (added on the server, shown to the member); not a provider feature."""
    p = prompt.strip().rstrip(".")
    return p if ENHANCE[:20].lower() in p.lower() else f"{p}, {ENHANCE}"
MAX_PROMPT = 2048
_last: dict = {}


class GenImage(db.Base):
    __tablename__ = "image_studio"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(40), index=True)
    prompt: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(80), default="")
    ratio: Mapped[str] = mapped_column(String(8), default="1:1")
    mime: Mapped[str] = mapped_column(String(30), default="image/jpeg")
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow, index=True)


def ensure() -> None:
    GenImage.__table__.create(db.engine, checkfirst=True)


def settings() -> dict:
    v = db.get_setting("istudio_limit", "20")
    on = [m.strip() for m in (db.get_setting("istudio_models", "") or ",".join(MODELS)).split(",") if m.strip() in MODELS]
    raw = db.get_setting("istudio_poll_models", "") or POLL_DEFAULT
    if any(o in raw for o in _POLL_OLD):            # saved before the model names were fixed: use the real ones
        raw = POLL_DEFAULT
    poll = [m.strip() for m in raw.split(",") if m.strip()][:12]
    return {"on": db.get_setting("istudio_on", "1") == "1", "limit": int(v) if str(v).isdigit() else 20,
            "models": on or list(MODELS), "poll_models": poll}


def cf_ready() -> bool:
    return bool(apikeys.get("cf_account") and apikeys.get("cf_token"))


def poll_ready() -> bool:
    return bool(apikeys.get("pollinations"))


def ready() -> bool:
    return cf_ready() or poll_ready()


def choices(cfg: dict | None = None) -> list:
    """[(value, label)] of every model members can pick right now, Pollinations first when set up."""
    cfg = cfg or settings()
    out = []
    if poll_ready():
        out += [("pollinations:" + m, "Pollinations · " + m.split("/")[-1]) for m in cfg["poll_models"]]
    if cf_ready():
        out += [(m, "Cloudflare · " + MODELS[m]["label"]) for m in cfg["models"]]
    return out


def label(model: str) -> str:
    if model.startswith("pollinations:"):
        return "Pollinations · " + model.split("/")[-1]
    return MODELS.get(model, {}).get("label", model)


def used_today(user: str) -> int:
    since = db.utcnow() - dt.timedelta(hours=24)
    with db.Session() as s:
        return len(s.scalars(select(GenImage.id).where(GenImage.username == user, GenImage.created_at >= since)).all())


def history(user: str, limit: int = 24) -> list:
    with db.Session() as s:
        rows = s.execute(select(GenImage.id, GenImage.prompt, GenImage.model, GenImage.ratio, GenImage.created_at)
                         .where(GenImage.username == user).order_by(GenImage.id.desc()).limit(limit)).all()
    return [{"id": r[0], "prompt": r[1], "model": label(r[2]), "ratio": r[3], "at": r[4]}
            for r in rows]


def get_image(user: str, image_id: int, owner: bool = False):
    with db.Session() as s:
        row = s.get(GenImage, image_id)
        if row is None or (row.username != user and not owner):
            return None
        return row.mime, row.data


def _prune(user: str, keep: int = 12) -> None:     # small: the images also go to the member's Drive
    with db.Session.begin() as s:
        ids = s.scalars(select(GenImage.id).where(GenImage.username == user).order_by(GenImage.id.desc())
                        .offset(keep)).all()
        if ids:
            s.query(GenImage).filter(GenImage.id.in_(ids)).delete(synchronize_session=False)


def _reason(code: int, body: str) -> str:
    b = (body or "").lower()
    if code in (401, 403) or "authentication" in b:
        return "The image service key isn't working. Tell the owner (API keys → Cloudflare)."
    if code == 429 or "neuron" in b or "quota" in b or "limit" in b:
        return "Today's free image allowance is used up. Try again tomorrow."
    if code == 400 and ("nsfw" in b or "safety" in b or "flagged" in b):
        return "That prompt was blocked by the image service's safety filter. Try different wording."
    if code == 400:
        return "The image service didn't accept that prompt. Try rewording it."
    if code >= 500:
        return "The image service had a problem. Try again in a minute."
    return f"The image service answered with error {code}."


def generate(user: str, prompt: str, model: str, ratio: str, is_owner: bool = False) -> dict:
    """Calls Cloudflare and stores the image. Returns {"ok": True, "id": ...} or {"ok": False, "message": ...}."""
    cfg = settings()
    if not cfg["on"] or not ready():
        return {"ok": False, "message": "The image studio is switched off right now."}
    prompt = " ".join((prompt or "").split())
    if len(prompt) < 3:
        return {"ok": False, "message": "Describe the image in a few words."}
    if len(prompt) > MAX_PROMPT:
        return {"ok": False, "message": f"Keep the prompt under {MAX_PROMPT} characters."}
    valid = [v for v, _ in choices(cfg)]
    if not valid:
        return {"ok": False, "message": "The image studio is switched off right now."}
    if model not in valid:
        model = valid[0]
    ratio = ratio if ratio in SIZES else "1:1"
    if not is_owner:
        if used_today(user) >= cfg["limit"]:
            return {"ok": False, "message": f"You made {cfg['limit']} images in the last 24 hours. Try again later."}
        if time.monotonic() - _last.get(user, -99) < 8:
            return {"ok": False, "message": "Wait a few seconds between images."}
    _last[user] = time.monotonic()

    if model.startswith("pollinations:"):
        got = _poll_image(model.split(":", 1)[1], prompt, ratio)
        if not got.get("ok"):
            return got
        return _store(user, prompt, model, ratio, got["mime"], got["data"])
    info = MODELS[model]
    w, h = SIZES[ratio]
    payload = {"prompt": prompt}
    if info["kind"] == "json":
        payload["steps"] = 6           # flux-1-schnell allows up to 8; 6 is a good quality/speed balance
    else:
        payload.update({"width": w, "height": h})
    url = (f"https://api.cloudflare.com/client/v4/accounts/{apikeys.get('cf_account')}/ai/run/{model}")
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST", headers={
        "Authorization": f"Bearer {apikeys.get('cf_token')}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            raw = r.read(25 * 1024 * 1024)
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read(800).decode("utf-8", "replace")
        except Exception:
            pass
        log.warning("Cloudflare image failed %s: %s", e.code, body[:300])
        return {"ok": False, "message": _reason(e.code, body)}
    except TimeoutError:
        return {"ok": False, "message": "The image took too long. Try again."}
    except Exception as e:
        return {"ok": False, "message": f"Couldn't reach the image service ({type(e).__name__}). Try again."}

    if ctype.startswith("image/"):
        data, mime = raw, ctype.split(";")[0]
    else:
        try:
            j = json.loads(raw or b"{}")
        except ValueError:
            return {"ok": False, "message": "The image service sent something unexpected. Try again."}
        if not j.get("success", True) and j.get("errors"):
            return {"ok": False, "message": _reason(400, json.dumps(j["errors"]))}
        b64 = (j.get("result") or {}).get("image") if isinstance(j.get("result"), dict) else j.get("image")
        if not b64:
            return {"ok": False, "message": "The image service didn't send an image. Try again."}
        try:
            data = base64.b64decode(b64)
        except Exception:
            return {"ok": False, "message": "The image service sent a broken image. Try again."}
        mime = "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
    return _store(user, prompt, model, ratio, mime, data)


def _poll_reason(code: int, body: str) -> str:
    b = (body or "").lower()
    if code == 401:
        return "The Pollinations key isn't working. Tell the owner (API keys → Pollinations)."
    if code == 402 or "pollen" in b or "balance" in b or "insufficient" in b:
        return "The Pollinations account is out of Pollen (credits). Tell the owner, or pick a Cloudflare model."
    if code == 403:
        return "The Pollinations key isn't allowed to use that model. Pick another model."
    if code == 429:
        return "Pollinations is busy (rate limit). Wait a minute and try again."
    if code == 400:
        return "Pollinations didn't accept that prompt or setting. Try rewording it or another shape."
    if code >= 500:
        return "Pollinations had a problem. Try again in a minute or pick another model."
    return f"Pollinations answered with error {code}."


def _poll_image(model: str, prompt: str, ratio: str) -> dict:
    import random
    import urllib.parse
    w, h = SIZES[ratio]
    # nologo: no watermark (works with the owner's key); private: never shown in Pollinations' public feed
    q = urllib.parse.urlencode({"model": model, "width": w, "height": h, "seed": random.randint(1, 2_000_000_000),
                                "nologo": "true", "private": "true"})
    url = f"{POLL_BASE}/image/{urllib.parse.quote(prompt[:1500], safe='')}?{q}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {apikeys.get('pollinations')}",
                                               "Accept": "image/*"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            ctype = (r.headers.get("Content-Type") or "").lower().split(";")[0]
            raw = r.read(25 * 1024 * 1024)
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read(600).decode("utf-8", "replace")
        except Exception:
            pass
        log.warning("Pollinations image failed %s: %s", e.code, body[:300])
        return {"ok": False, "message": _poll_reason(e.code, body)}
    except TimeoutError:
        return {"ok": False, "message": "The image took too long. Try again."}
    except Exception as e:
        return {"ok": False, "message": f"Couldn't reach Pollinations ({type(e).__name__}). Try again."}
    if not ctype.startswith("image/"):
        return {"ok": False, "message": "Pollinations didn't send an image. Try another model."}
    return {"ok": True, "mime": ctype, "data": raw}


def _store(user: str, prompt: str, model: str, ratio: str, mime: str, data: bytes) -> dict:
    if len(data) < 1000:
        return {"ok": False, "message": "The image service sent an empty image. Try again."}
    with db.Session.begin() as s:
        row = GenImage(username=user, prompt=prompt, model=model, ratio=ratio, mime=mime, data=data)
        s.add(row)
        s.flush()
        new_id = row.id
    _prune(user)
    return {"ok": True, "id": new_id}


try:
    ensure()
except Exception:
    log.exception("Could not create the image_studio table")
