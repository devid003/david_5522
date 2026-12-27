import re
"""Members' AI chat (like ChatGPT / Claude), on free providers.

Gemini (free tier, the key the site already uses) answers first; if it is busy or out of quota, Groq (free tier,
GROQ_API_KEY) answers. Conversations are saved per member. Each member has a daily message limit.
"""
import datetime as dt
import json
import threading
import time
import urllib.error
import urllib.request

from sqlalchemy import DateTime, Integer, String, Text, delete, func, select
from sqlalchemy.orm import Mapped, mapped_column

import apikeys
import db


class ChatThread(db.Base):
    __tablename__ = "chat_threads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(120), default="New chat")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow, index=True)


class ChatMsg(db.Base):
    __tablename__ = "chat_msgs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    thread_id: Mapped[int] = mapped_column(Integer, index=True)
    username: Mapped[str] = mapped_column(String(40), index=True)
    role: Mapped[str] = mapped_column(String(10))           # user | ai
    text: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(60), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow, index=True)


db.safe_create_all(tables=[ChatThread.__table__, ChatMsg.__table__])

SYSTEM = ("You are Devinity AI, the helpful assistant of the Devinity community website (made by David_5522). "
          "Be friendly, clear and practical. Always reply in English, even when the user writes in Tagalog or Taglish "
          "(you understand them fine; just answer in clear, simple English). "
          "Use short paragraphs, bullet lists and code blocks when they help. If you are not sure about a current fact, "
          "say so. Never claim to be ChatGPT or Claude. "
          "You can't make videos or images inside this chat, but the website can: when someone asks for a video, point "
          "them to the site's own tools first (Skill video, Animation, Auto clip, Auto edit, Long Form, Video AI) and "
          "give them a ready prompt to paste there, instead of sending them to other apps.")


def daily_limit() -> int:
    try:
        return int(db.get_setting("chat_daily", "60") or 60)
    except ValueError:
        return 60


def used_today(user: str) -> int:
    day = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
    with db.Session() as s:
        return s.scalar(select(func.count(ChatMsg.id)).where(ChatMsg.username == user, ChatMsg.role == "user",
                                                             ChatMsg.created_at >= day)) or 0


def threads(user: str) -> list:
    with db.Session() as s:
        rows = list(s.scalars(select(ChatThread).where(ChatThread.username == user).order_by(ChatThread.updated_at.desc()).limit(60)))
        return [{"id": t.id, "title": t.title} for t in rows]


def messages(user: str, tid: int) -> list:
    with db.Session() as s:
        t = s.get(ChatThread, tid)
        if t is None or t.username != user:
            return []
        return [{"role": m.role, "text": m.text} for m in
                s.scalars(select(ChatMsg).where(ChatMsg.thread_id == tid).order_by(ChatMsg.id).limit(400))]


def delete_thread(user: str, tid: int) -> None:
    with db.Session.begin() as s:
        t = s.get(ChatThread, tid)
        if t is not None and t.username == user:
            s.execute(delete(ChatMsg).where(ChatMsg.thread_id == tid))
            s.delete(t)


def _post(url, body, headers, timeout=90):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers=dict({"Content-Type": "application/json"}, **headers))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


_ROOM = threading.local()              # .big = whole script; .fast = Studio Link fast mode (short timeouts, fastest models first)


def _big() -> bool:
    return bool(getattr(_ROOM, "big", False))


def _fast() -> bool:
    return bool(getattr(_ROOM, "fast", False))


def _gemini(hist, system=None):
    key = apikeys.get("gemini")
    if not key:
        raise RuntimeError("no Gemini key")
    contents = [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["text"][:12000]}]} for m in hist]
    gen = {"temperature": 0.45 if _fast() else 0.7,
           "maxOutputTokens": (12000 if _big() else 2500) if _fast() else (24000 if _big() else 4000)}
    if _fast():
        gen["thinkingConfig"] = {"thinkingBudget": 0}      # no long hidden thinking in Studio Link
    body = {"systemInstruction": {"parts": [{"text": system or SYSTEM}]}, "contents": contents, "generationConfig": gen}
    good = db.get_setting("chat_model", "") or db.get_setting("pc_model", "")
    models = (["gemini-flash-lite-latest", "gemini-flash-latest"] if _fast()
              else [m for m in dict.fromkeys([good, "gemini-flash-latest", "gemini-flash-lite-latest"]) if m])
    res, last = None, None
    for m in models[:3]:                     # quick: one try each, short timeout, no long retries
        try:
            try:
                res = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                            body, {"x-goog-api-key": key}, timeout=(45 if _big() else 18) if _fast() else (150 if _big() else 25))
            except urllib.error.HTTPError as e:
                if not (_fast() and e.code == 400):        # older model rejects thinkingConfig: retry once without it
                    raise
                plain = dict(body, generationConfig={k: v for k, v in gen.items() if k != "thinkingConfig"})
                res = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                            plain, {"x-goog-api-key": key}, timeout=45 if _big() else 18)
            if m != good and not _fast():
                db.set_setting("chat_model", m)
            break
        except Exception as e:  # noqa: BLE001
            last = e
    if res is None:
        raise RuntimeError(f"Gemini failed: {last}")
    text = "".join(p.get("text", "") for p in res["candidates"][0]["content"]["parts"] if not p.get("thought")).strip()
    if not text:
        raise RuntimeError("empty answer")
    return text, "Gemini"


def _groq(hist, system=None):
    key = apikeys.env("GROQ_API_KEY")
    if not key:
        raise RuntimeError("no Groq key")
    msgs = [{"role": "system", "content": system or SYSTEM}] + [
        {"role": "user" if m["role"] == "user" else "assistant", "content": m["text"][:12000]} for m in hist]
    last = None
    for model in (("openai/gpt-oss-20b", "llama-3.1-8b-instant") if _fast() else ("openai/gpt-oss-120b", "llama-3.3-70b-versatile")):
        try:
            res = _post("https://api.groq.com/openai/v1/chat/completions",
                        {"model": model, "messages": msgs, "temperature": 0.45 if _fast() else 0.7,
                         "max_tokens": (8000 if _big() else 2500) if _fast() else (8000 if _big() else 3000)},
                        {"Authorization": "Bearer " + key, "User-Agent": "devinity-chat"},
                        timeout=(45 if _big() else 18) if _fast() else 90)
            return res["choices"][0]["message"]["content"].strip(), "Groq"
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"Groq failed: {last}")


def _oai(url, key, model, hist, system, name, max_tokens=4000):
    msgs = [{"role": "system", "content": system or SYSTEM}] + [
        {"role": "user" if m["role"] == "user" else "assistant", "content": m["text"][:12000]} for m in hist]
    head = {"Authorization": "Bearer " + key, "User-Agent": "devinity-chat"}
    try:
        res = _post(url, {"model": model, "messages": msgs, "temperature": 0.45 if _fast() else 0.6,
                          "max_tokens": (10000 if _big() else 2500) if _fast() else (16000 if _big() else max_tokens)},
                    head, timeout=(50 if _big() else 20) if _fast() else (200 if _big() else 120))
    except urllib.error.HTTPError as e:
        if not _big() or e.code not in (400, 422):
            raise
        res = _post(url, {"model": model, "messages": msgs, "temperature": 0.6, "max_tokens": 8000}, head, timeout=50 if _fast() else 200)   # smaller limit
    text = (res["choices"][0]["message"].get("content") or "").strip()
    if not text:
        raise RuntimeError("empty answer")
    return text, name


def _deepseek(hist, system=None):
    key = apikeys.get("tokenharbor")
    if not key:
        raise RuntimeError("no TokenHarbor key")
    return _oai("https://tokenharbor.ai/v1/chat/completions", key, apikeys.get("tokenharbor_model") or "deepseek-v4-flash",
                hist, system, "DeepSeek")


def _sandbase(hist, system=None):
    key = apikeys.get("sandbase")
    if not key:
        raise RuntimeError("no SandBase key")
    return _oai("https://api.sandbase.ai/v1/chat/completions", key, "deepseek/deepseek-v4.1-flash:free", hist, system, "DeepSeek Free")


def _onemin(hist, system=None):
    """1min.AI (its own API, not OpenAI style): one prompt with the chat written out."""
    key = apikeys.get("onemin")
    if not key:
        raise RuntimeError("no 1min.AI key")
    model = apikeys.get("onemin_model") or "gpt-4o-mini"
    try:                                     # 1min.AI's OpenAI-style endpoint first
        return _oai("https://api.1min.ai/openai/v1/chat/completions", key, model, hist, system, "1min.AI")
    except Exception:  # noqa: BLE001
        pass
    talk = "\n\n".join(("User: " if m["role"] == "user" else "Assistant: ") + m["text"][:8000] for m in hist[-16:])
    talk = talk[-30000:]                     # long instructions must never push out what the member just asked
    prompt = (system or SYSTEM)[:60000 - len(talk) - 40] + "\n\n" + talk + "\n\nAssistant:"
    res = _post("https://api.1min.ai/api/features", {"type": "CHAT_WITH_AI", "model": model,
                "promptObject": {"prompt": prompt[:60000], "isMixed": False, "webSearch": False}},
                {"API-KEY": key}, timeout=45 if _fast() else 150)
    rec = res.get("aiRecord") or {}
    out = ((rec.get("aiRecordDetail") or {}).get("resultObject") or [])
    text = ("".join(out) if isinstance(out, list) else str(out)).strip()
    if not text:
        raise RuntimeError("empty answer")
    return text, "1min.AI"


# Every chat model the website can use. key = what the member picks.
PROVIDERS = {"gemini": ("✨ Gemini", _gemini), "groq": ("🚀 Groq", _groq), "deepseek": ("🐋 DeepSeek", _deepseek),
             "sandbase": ("🐳 DeepSeek Free", _sandbase), "onemin": ("🧠 1min.AI", _onemin)}


def available() -> list:
    have = {"gemini": apikeys.get("gemini"), "groq": apikeys.env("GROQ_API_KEY"), "deepseek": apikeys.get("tokenharbor"),
            "sandbase": apikeys.get("sandbase"), "onemin": apikeys.get("onemin")}
    out, off = [], []
    for k, (label, _fn) in PROVIDERS.items():
        if k == "onemin":
            label = "🧠 " + (apikeys.get("onemin_model") or "1min.AI")
        if have.get(k):
            out.append({"key": k, "label": label, "off": False})
        else:                                   # still listed (greyed out), so members see every choice
            off.append({"key": k, "label": label + " (not set up yet)", "off": True})
    return out + off


def call(pick: str, hist, system=None, big: bool = False, fast: bool = False):
    """The member's chosen model first; the others step in when it fails. big = a whole script is expected.
    fast = Studio Link: fastest models first, short timeouts, Gemini+Groq raced when no model was picked."""
    _ROOM.big, _ROOM.fast = big, fast
    try:
        return _call(pick, hist, system)
    finally:
        _ROOM.big = _ROOM.fast = False


def _race(hist, system):
    """Gemini and Groq at the same time; first good answer wins (fast mode, no explicit pick)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    big = _big()

    def one(k):
        _ROOM.big, _ROOM.fast = big, True
        return PROVIDERS[k][1](hist, system)

    errs = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(one, k) for k in ("gemini", "groq")]
        try:
            for f in as_completed(futs, timeout=55 if big else 25):
                try:
                    return f.result()
                except Exception as e:  # noqa: BLE001
                    errs.append(str(e)[:80])
        except Exception:  # noqa: BLE001  (both too slow: fall through to the next fast model)
            errs.append("gemini/groq slow")
    raise RuntimeError("; ".join(errs))


def _call(pick: str, hist, system=None):
    if _fast():
        if pick not in PROVIDERS:                  # auto: race the two fastest, then the rest in speed order
            try:
                return _race(hist, system)
            except Exception as e:  # noqa: BLE001
                errs, order = [str(e)[:120]], ["deepseek", "sandbase", "onemin"]
        else:                                      # a slow pick never blocks: fast models go first
            errs = []
            order = [k for k in ("gemini", "groq", pick, "deepseek", "sandbase", "onemin") if k in PROVIDERS]
            order = list(dict.fromkeys(order))
    else:
        order = [pick] if pick in PROVIDERS else []
        order += [k for k in ("sandbase", "gemini", "deepseek", "groq", "onemin") if k not in order]
        errs = []
    for k in order:
        try:
            return PROVIDERS[k][1](hist, system)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{k}: {str(e)[:80]}")
    raise RuntimeError("; ".join(errs))


def ask(user: str, tid: int, text: str) -> dict:
    text = text.strip()[:6000]
    with db.Session.begin() as s:
        t = s.get(ChatThread, tid) if tid else None
        if t is None or t.username != user:
            t = ChatThread(username=user, title=(text[:60] + ("…" if len(text) > 60 else "")) or "New chat")
            s.add(t)
            s.flush()
        tid = t.id
        s.add(ChatMsg(thread_id=tid, username=user, role="user", text=text))
        t.updated_at = db.utcnow()
    hist = messages(user, tid)[-30:]
    reply, model, errors = "", "", []
    for fn in (_gemini, _groq):
        try:
            reply, model = fn(hist)
            break
        except urllib.error.HTTPError as e:
            errors.append(f"{fn.__name__[1:]} {e.code}")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{fn.__name__[1:]}: {str(e)[:60]}")
    if not reply:
        reply = "Sorry, the AI is busy right now. Try again in a minute. (" + "; ".join(errors)[:160] + ")"
    with db.Session.begin() as s:
        s.add(ChatMsg(thread_id=tid, username=user, role="ai", text=reply, model=model))
    return {"thread": tid, "reply": reply, "model": model, "ts": int(time.time())}


SKILL_CHAT = """You are the assistant for a member's video SKILL on the Devinity website. The skill below is the
member's own rules for their videos. Your job: interview the member, step by step, to get everything THIS skill
needs to make one short video (max 90 seconds): the topic, the story or points, names, places, characters,
tone, references - whatever the skill itself asks for or depends on.

Rules:
- Ask 1 or 2 short questions at a time. Always talk in clear, simple English (you understand Tagalog and Taglish).
- Use the skill's own words and options when you ask (e.g. if the skill has a list of characters or formats,
  offer them as choices like "A) ... B) ...").
- Do not invent facts the member did not give. Do not write the script yet unless they ask.
- Usually 2-4 rounds is enough. When you have enough, reply with ONE short line saying it's ready, then a line
  that starts exactly with BRIEF: followed by the full brief for the video (topic, story/points in order,
  names, places, characters, tone, must-show things, and how the skill's rules apply). Plain text, no markdown.
- If the member says "go", "ok na", "gawin mo na", "make it now" or similar, write the BRIEF right away with what you have.

THE SKILL:
"""


def skill_chat(skill_text: str, hist: list, readme: str = "", model: str = "") -> tuple:
    """One turn of the skill interview. hist: [{"role": "user"|"ai", "text": ...}]. Returns (reply, brief or '').
    readme: an optional README.txt the member attached: their own rules the AI must follow."""
    system = SKILL_CHAT + (skill_text or "")[:20000]
    if readme.strip():
        system += ("\n\nTHE MEMBER ATTACHED A README.txt. Follow every instruction in it exactly (it overrides the skill "
                   "where they differ), answer questions about it and about the prompt, and put all its requirements "
                   "into the BRIEF:\n" + readme[:20000])
    hist = [m for m in hist if m.get("text")][-24:] or [{"role": "user", "text": "Hi! Ask me what you need for my video."}]
    if hist[0]["role"] != "user":
        hist = [{"role": "user", "text": "Hi! Ask me what you need for my video."}] + hist
    reply = ""
    try:
        reply, _m = call(model or "gemini", hist, system)
    except Exception:  # noqa: BLE001
        reply = ""
    if not reply:
        return "Sorry, the AI is busy right now. Try again in a minute, or tap Skip and write the topic yourself.", ""
    brief = ""
    if "BRIEF:" in reply:
        head, brief = reply.split("BRIEF:", 1)
        reply, brief = head.strip() or "Ready! Check the brief below.", brief.strip()[:3000]
    return reply, brief


SKILL_REVIEW = """You check a "skill" (instructions a member uploaded so an AI makes short videos in a certain style).
Judge it for making GOOD short videos: is it clear, specific about look, voice, pacing and story, and complete?
First decide if it really IS a video skill (style/how-to instructions for making videos). Random text, a story,
a song, code, a homework, a recipe, an empty template or spam is NOT a skill.
Reply ONLY with JSON: {"is_skill": true|false, "score": 1-10, "verdict": "GOOD"|"OKAY"|"WEAK", "summary": "one short line",
"good": ["up to 3 short strengths"], "bad": ["up to 3 short problems or missing things"]}.
Write the short lines in simple English. Skill:
"""


def skill_review(text: str) -> dict:
    """Quick AI check of an uploaded skill: score, verdict and short good/bad lines."""
    hist = [{"role": "user", "text": (text or "")[:15000]}]
    for fn in (_gemini, _groq):
        try:
            raw, who = fn(hist, SKILL_REVIEW)
            m = re.search(r"\{.*\}", raw, re.S)
            d = json.loads(m.group(0)) if m else {}
            sc = max(1, min(10, int(d.get("score", 5))))
            vd = str(d.get("verdict", "")).upper()
            if vd not in ("GOOD", "OKAY", "WEAK"):
                vd = "GOOD" if sc >= 8 else ("OKAY" if sc >= 5 else "WEAK")
            return {"is_skill": d.get("is_skill") is not False, "score": sc, "verdict": vd, "summary": str(d.get("summary", ""))[:200],
                    "good": [str(x)[:160] for x in (d.get("good") or [])][:3],
                    "bad": [str(x)[:160] for x in (d.get("bad") or [])][:3], "by": who}
        except Exception:  # noqa: BLE001
            continue
    return {}


MEGA_CHAT = """You are the Mega Editzz assistant on the Devinity website. Mega Editzz videos are Klasky Csupo /
"G Major" style YouTube effect edits: ONE short clip is played again and again, each time with a different mix of
visual and sound effects, all in one video (max 3 minutes).

Your job: ask the member, step by step, which effects they want, OR tell them they can attach a reference video
(the website copies its effects). Always talk in clear, simple English (you understand Tagalog and Taglish). 1-2 short questions at a time.
Offer choices like "A) ... B) ...". The effects you can use:
VIDEO: hue/G Major colours, invert, grayscale, sepia, saturate, contrast, tint, channel swap, RGB split glitch, mirror,
mirror top/bottom, flip, upside down, zoom, pixelate, blur, cartoon edges, posterize, vignette, speed up/slow down,
reverse, shake.
SOUND: higher/lower pitch, chipmunk, deep voice, echo, chorus, flanger, phaser, vibrato, tremolo, bass boost, treble,
bit-crush distortion, muffled, phone voice, louder/quieter, mute.
Ask: what the clip is, how many variations (or auto = as many as fit in 3 minutes), the effects or style per variation
(e.g. "G Major 1-7", "Confusion", "Low voice", "Inverted"), any order they want. Never promise effects not in the list;
say the closest one instead.
When you have enough, reply with ONE short line saying it's ready, then a line that starts exactly with BRIEF: followed
by the full plan in plain text (variation by variation if they gave one). If they say "go", "ok na", "gawin mo na",
write the BRIEF right away."""


def mega_chat(hist: list) -> tuple:
    hist = [m for m in hist if m.get("text")][-24:] or [{"role": "user", "text": "Hi! Help me plan my Long Form effects video."}]
    if hist[0]["role"] != "user":
        hist = [{"role": "user", "text": "Hi! Help me plan my Long Form effects video."}] + hist
    reply = ""
    for fn in (_gemini, _groq):
        try:
            reply, _m = fn(hist, MEGA_CHAT)
            break
        except Exception:  # noqa: BLE001
            continue
    if not reply:
        return "Sorry, the AI is busy right now. Try again in a minute, or write what you want in the box below.", ""
    brief = ""
    if "BRIEF:" in reply:
        head, brief = reply.split("BRIEF:", 1)
        reply, brief = head.strip() or "Ready! Check the plan below.", brief.strip()[:3000]
    return reply, brief


def explainer_script(topic: str, lang: str, secs: int) -> str:
    """A spoken script for the Explainer video page: plain sentences only. '' when no AI answers."""
    words = int(secs * 2.4)
    system = (f"You write voice-over scripts for short, funny, clear cartoon explainer videos. Write in {lang}. About {words} words "
              f"({secs} seconds spoken). Start with a hook question or a surprising TRUE fact, explain the idea in simple steps with one everyday example, "
              "and end with a short takeaway. Short sentences, one idea each, easy to say aloud. Only facts you are sure of: never invent numbers, studies or quotes. "
              "Return ONLY the words to speak: no title, no scene notes, no emojis, no markdown, no quotation marks around it.")
    for fn in (_gemini, _groq):
        try:
            text, _m = fn([{"role": "user", "text": "Topic: " + topic}], system)
            text = re.sub(r"[*_#`>]+", "", text).strip().strip('"')
            if len(text.split()) >= 15:
                return text[:6000]
        except Exception:  # noqa: BLE001
            continue
    return ""
