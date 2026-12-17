"""Raw video -> Claude skill.

A member uploads a video (up to 1 GB). Gemini (the same API key and model as the Prompt Creator)
studies it, and the website builds a Claude skill (.skill file = a zip with SKILL.md) that teaches
Claude to write prompts and plans for videos in that exact style. The member downloads the file and
adds it to their own Claude. No Prompt Creator subscription is needed.
"""
import base64
import io
import json
import logging
import re
import time
import urllib.error
import urllib.request
import zipfile

import datetime as dt

from sqlalchemy import Column, DateTime, Integer, String, Text, select

import apikeys
import db
import prompt_creator as pc

log = logging.getLogger("videoskill")


class SkillHistory(db.Base):
    __tablename__ = "video_skill_history"
    id = Column(Integer, primary_key=True)
    username = Column(String(64), index=True)
    name = Column(String(80))
    title = Column(String(120))
    source = Column(String(120))
    md = Column(Text)
    created_at = Column(DateTime, default=lambda: dt.datetime.now(dt.timezone.utc))


def save_history(user, name, title, source, md):
    with db.Session.begin() as s:
        s.add(SkillHistory(username=user, name=name, title=title[:120], source=(source or "")[:120], md=md))


def history(user, limit=50):
    with db.Session() as s:
        return list(s.scalars(select(SkillHistory).where(SkillHistory.username == user)
                              .order_by(SkillHistory.id.desc()).limit(limit)))


def get_history(user, hid):
    with db.Session() as s:
        return s.scalar(select(SkillHistory).where(SkillHistory.id == hid, SkillHistory.username == user))

MAX_VIDEO = pc.MAX_VIDEO
DAILY = 5                      # skills per member per day (owner: no limit)

INSTRUCTION = """You are building a reusable "style skill" from this video for another AI assistant (Claude).
Watch the whole video carefully, including the sound, and return ONLY JSON with these keys:
{
 "name": "kebab-case skill name, 3-5 words, e.g. cozy-cat-vlog-style",
 "title": "short human title",
 "description": "one sentence: when Claude should use this skill (what kind of video it helps make)",
 "summary": "2-3 sentences: what the video is and why it works",
 "style": {"look": "...", "camera": "...", "lighting": "...", "color": "...", "editing_pace": "...",
           "audio": "...", "text_on_screen": "...", "mood": "..."},
 "shot_list": ["shot 1: what is seen, framing, movement, length", "..."],
 "image_prompt": "one detailed text-to-image prompt that recreates the key frame",
 "video_prompt": "one detailed text-to-video prompt that recreates the clip (subject, action, camera, lighting, style, duration)",
 "negative_prompt": "things to avoid",
 "hooks": ["3 hook ideas for the first 2 seconds in this style"],
 "captions": ["3 caption ideas in this style"],
 "hashtags": ["5-8 hashtags that fit"],
 "variations": ["5 new video ideas in the same style"],
 "aspect_ratio": "9:16 / 16:9 / 1:1",
 "duration_seconds": "number"
}
Describe only what is really in the video. No real people's names. Write everything in English."""


def _slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", (s or "").lower()).strip("-")
    s = re.sub(r"-{2,}", "-", s)[:50].strip("-")
    return s or "video-style"


def used_today(user: str) -> int:
    day = time.strftime("%Y-%m-%d")
    try:
        d = json.loads(db.get_setting(f"vs_count:{user}", "{}") or "{}")
    except ValueError:
        d = {}
    return int(d.get(day, 0))


def _count(user: str) -> None:
    day = time.strftime("%Y-%m-%d")
    db.set_setting(f"vs_count:{user}", json.dumps({day: used_today(user) + 1}))


def _lines(items) -> str:
    return "\n".join(f"- {str(x).strip()}" for x in (items or []) if str(x).strip())


def build_skill_md(out: dict, source: str) -> tuple[str, str]:
    """(skill name, SKILL.md text)."""
    name = _slug(out.get("name") or out.get("title") or "video-style")
    title = str(out.get("title") or name).strip()[:80]
    desc = str(out.get("description") or f"Make videos in the style of {title}.").strip().replace("\n", " ")[:300]
    desc = re.sub(r"<[^>]*>", "", desc).replace("<", "").replace(">", "")
    st = out.get("style") or {}
    style = "\n".join(f"- **{k.replace('_', ' ').capitalize()}:** {str(v).strip()}" for k, v in st.items() if str(v).strip())
    shots = "\n".join(f"{i}. {str(s).strip()}" for i, s in enumerate(out.get("shot_list") or [], 1) if str(s).strip())
    md = f"""---
name: {name}
description: {desc}
---

# {title}

{str(out.get("summary") or "").strip()}

Made from the video "{source}". Use this skill when the user wants a video, script, shot list, caption
or AI prompt in this style.

## The style
{style or "- (no details)"}

Format: {out.get("aspect_ratio") or "?"} · about {out.get("duration_seconds") or "?"} seconds.

## Shot list of the original
{shots or "- (no shots listed)"}

## Ready prompts (recreate the original)
**Image prompt**
```
{str(out.get("image_prompt") or "").strip()}
```

**Video prompt**
```
{str(out.get("video_prompt") or "").strip()}
```

**Negative prompt:** {str(out.get("negative_prompt") or "—").strip()}

## Hooks that fit
{_lines(out.get("hooks"))}

## Captions that fit
{_lines(out.get("captions"))}

## Hashtags
{" ".join(str(h).strip() if str(h).strip().startswith("#") else "#" + str(h).strip() for h in (out.get("hashtags") or []) if str(h).strip())}

## New ideas in this style
{_lines(out.get("variations"))}

## How to help the user
1. When asked for a new video in this style, keep the look, camera, lighting, color, pace, audio and mood above,
   and change only the subject or story the user gives.
2. Give: a short shot list, one image prompt, one video prompt (and the negative prompt), a hook and a caption.
3. Keep prompts concrete: subject, action, framing, camera movement, lighting, style, duration and aspect ratio.
4. Don't copy real people, brands or copyrighted characters into prompts.
"""
    return name, md


def make_zip(name: str, md: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{name}/SKILL.md", md)
    return buf.getvalue()


def _with_notes(notes: str) -> str:
    notes = (notes or "").strip()[:4000]
    if not notes:
        return INSTRUCTION
    return (INSTRUCTION + "\n\nTHE MEMBER'S OWN INSTRUCTIONS — FOLLOW ALL OF THEM EXACTLY. They take priority over "
            "the defaults above (name, style, language, length, topics, rules to put in the skill):\n" + notes)


TEXT_INSTRUCTION = INSTRUCTION.replace(
    "Watch the whole video carefully, including the sound, and return ONLY JSON with these keys:",
    "There is no video. Build the skill only from the member's instructions below. Return ONLY JSON with these keys:"
).replace("Describe only what is really in the video.", "Invent details that fit the member's request.")


def create_from_text(user: str, notes: str, is_owner: bool = False) -> dict:
    """No video: a skill made only from what the member typed in the chat box."""
    if not pc.ready():
        return {"ok": False, "message": "The skill maker isn't set up yet (Gemini API key missing). Tell the owner."}
    notes = (notes or "").strip()
    if len(notes) < 10:
        return {"ok": False, "message": "Tell me a bit more about the skill you want (at least a sentence)."}
    if not is_owner and used_today(user) >= DAILY:
        return {"ok": False, "message": f"You made {DAILY} skills today. Come back tomorrow."}
    body = {"contents": [{"role": "user", "parts": [{"text": TEXT_INSTRUCTION.split("Describe only")[0] +
                                                     "\n\nTHE MEMBER'S INSTRUCTIONS — FOLLOW ALL OF THEM EXACTLY:\n" + notes[:4000]}]}],
            "generationConfig": {"temperature": 0.7, "responseMimeType": "application/json"}}
    try:
        data = pc.gemini_generate(pc.settings()["model"], body, timeout=180)
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        out = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except urllib.error.HTTPError as e:
        try:
            detail = e.read(800).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            detail = ""
        return {"ok": False, "message": pc._reason(e.code, detail)}
    except (KeyError, IndexError, ValueError):
        return {"ok": False, "message": "Gemini couldn't make that skill. Try saying it another way."}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"Something went wrong ({type(e).__name__}). Try again."}
    name, md = build_skill_md(out, "your instructions")
    _count(user)
    try:
        save_history(user, name, str(out.get("title") or name)[:80], "💬 " + notes[:100], md)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "name": name, "title": str(out.get("title") or name)[:80], "md": md,
            "zip": base64.b64encode(make_zip(name, md)).decode()}


def create(user: str, fileobj, size: int, mime: str, filename: str, is_owner: bool = False, notes: str = "") -> dict:
    """Video -> {"ok", "name", "title", "md", "zip"(base64)} or {"ok": False, "message"}."""
    if not pc.ready():
        return {"ok": False, "message": "The video tools aren't set up yet (Gemini API key missing). Tell the owner."}
    mime = (mime or "").split(";")[0].strip().lower()
    if mime not in pc.VIDEO_TYPES:
        return {"ok": False, "message": "Upload an MP4, MOV or WEBM video."}
    if size < 10_000:
        return {"ok": False, "message": "That file is empty or too small."}
    if size > MAX_VIDEO:
        return {"ok": False, "message": "That video is too big. Use a video under 1 GB."}
    if not is_owner and used_today(user) >= DAILY:
        return {"ok": False, "message": f"You made {DAILY} skills today. Come back tomorrow."}
    cfg = pc.settings()
    uploaded = None
    try:
        if size <= pc.INLINE_MAX:
            fileobj.seek(0)
            part = {"inline_data": {"mime_type": mime, "data": base64.b64encode(fileobj.read()).decode()}}
        else:
            uploaded = pc._upload_file(fileobj, size, mime, filename)
            part = {"file_data": {"mime_type": uploaded.get("mimeType") or mime, "file_uri": uploaded["uri"]}}
        body = {"contents": [{"role": "user", "parts": [part, {"text": _with_notes(notes)}]}],
                "generationConfig": {"temperature": 0.6, "responseMimeType": "application/json"}}
        data = pc.gemini_generate(cfg["model"], body, timeout=240 if size <= pc.INLINE_MAX else 600)
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        out = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except urllib.error.HTTPError as e:
        try:
            detail = e.read(800).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            detail = ""
        log.warning("Gemini video skill failed %s: %s", e.code, detail[:300])
        return {"ok": False, "message": pc._reason(e.code, detail)}
    except TimeoutError:
        return {"ok": False, "message": "That took too long. Try a shorter video."}
    except (KeyError, IndexError, ValueError):
        return {"ok": False, "message": "Gemini couldn't describe that video. Try another one."}
    except Exception as e:  # noqa: BLE001
        log.warning("Video skill failed: %s", e)
        return {"ok": False, "message": f"Something went wrong ({type(e).__name__}). Try again."}
    finally:
        if uploaded:
            pc._delete_file(uploaded["name"])
    name, md = build_skill_md(out, (filename or "video")[:80])
    _count(user)
    try:
        save_history(user, name, str(out.get("title") or name)[:80], filename, md)
    except Exception as e:  # noqa: BLE001
        log.warning("skill history save failed: %s", e)
    return {"ok": True, "name": name, "title": str(out.get("title") or name)[:80], "md": md,
            "zip": base64.b64encode(make_zip(name, md)).decode()}
