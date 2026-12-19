"""Members' AI chat (like ChatGPT / Claude), on free providers.

Gemini (free tier, the key the site already uses) answers first; if it is busy or out of quota, Groq (free tier,
GROQ_API_KEY) answers. Conversations are saved per member. Each member has a daily message limit.
"""
import datetime as dt
import json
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


db.Base.metadata.create_all(db.engine, tables=[ChatThread.__table__, ChatMsg.__table__])

SYSTEM = ("You are Devinity AI, the helpful assistant of the Devinity community website (made by David_5522). "
          "Be friendly, clear and practical. Reply in the language the user writes in (Tagalog, Taglish or English). "
          "Use short paragraphs, bullet lists and code blocks when they help. If you are not sure about a current fact, "
          "say so. Never claim to be ChatGPT or Claude.")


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


def _gemini(hist):
    key = apikeys.get("gemini")
    if not key:
        raise RuntimeError("no Gemini key")
    contents = [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["text"][:12000]}]} for m in hist]
    body = {"systemInstruction": {"parts": [{"text": SYSTEM}]}, "contents": contents,
            "generationConfig": {"temperature": 0.7, "maxOutputTokens": 4000}}
    good = db.get_setting("chat_model", "") or db.get_setting("pc_model", "")
    models = [m for m in dict.fromkeys([good, "gemini-flash-latest", "gemini-flash-lite-latest"]) if m]
    res, last = None, None
    for m in models[:3]:                     # quick: one try each, short timeout, no long retries
        try:
            res = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                        body, {"x-goog-api-key": key}, timeout=25)
            if m != good:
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


def _groq(hist):
    key = apikeys.env("GROQ_API_KEY")
    if not key:
        raise RuntimeError("no Groq key")
    msgs = [{"role": "system", "content": SYSTEM}] + [
        {"role": "user" if m["role"] == "user" else "assistant", "content": m["text"][:12000]} for m in hist]
    last = None
    for model in ("openai/gpt-oss-120b", "llama-3.3-70b-versatile"):
        try:
            res = _post("https://api.groq.com/openai/v1/chat/completions",
                        {"model": model, "messages": msgs, "temperature": 0.7, "max_tokens": 3000},
                        {"Authorization": "Bearer " + key, "User-Agent": "devinity-chat"})
            return res["choices"][0]["message"]["content"].strip(), "Groq"
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"Groq failed: {last}")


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
