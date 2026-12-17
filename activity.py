"""Member activity for the owner's secret-link activity page.

Everything comes from what the website already records: logins and page visits, prompts,
raw clips, image tools, voice over, AI video, prompt creator and auto edit. No IP addresses
or locations are shown on this page.
"""
import datetime as dt
import json
import secrets
import time

from sqlalchemy import DateTime, String, func, select
from sqlalchemy.orm import Mapped, mapped_column

import db
import gateway

TOKEN_KEY = "activity_token"


class MemberSeen(db.Base):
    """When each website member was last active, and on which page."""
    __tablename__ = "member_seen"
    username: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_active: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow, index=True)
    last_page: Mapped[str] = mapped_column(String(120), default="")
    first_seen: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


_TOUCHED: dict = {}

_PAGE_NAMES = (("/watch/prompts", "Prompt library"), ("/watch/clips", "Raw clips"), ("/watch/upload-times", "Upload times"),
               ("/watch/sfx", "SFX library"), ("/watch/files", "Downloads"), ("/watch/downloader", "Video downloader"),
               ("/watch/image", "AI images"), ("/watch/imagine", "Create images"), ("/watch/video", "AI video"),
               ("/watch/aivideo", "AI video"), ("/watch/voiceover", "Voice over"), ("/watch/prompt-creator", "Prompt creator"),
               ("/watch/autoedit", "Auto edit"), ("/watch/top-channels", "Top channels"), ("/watch/feedback", "Feedback"),
               ("/voiceover", "Voice over"), ("/video-studio", "AI video"), ("/image-studio", "AI images"),
               ("/prompt-creator", "Prompt creator"), ("/gateway", "Gateway"), ("/watch", "Lessons"))


def page_name(path: str) -> str:
    for prefix, name in _PAGE_NAMES:
        if path == prefix or path.startswith(prefix + "/") or path.startswith(prefix + "?"):
            return name
    return ""


def touch(username: str, path: str) -> None:
    """Record that a member is active. Writes at most once every 30 s per member (or when the page changes)."""
    name = page_name(path)
    if not username or not name:
        return
    now = time.time()
    last = _TOUCHED.get(username)
    if last and now - last[0] < 30 and last[1] == name:
        return
    _TOUCHED[username] = (now, name)
    if len(_TOUCHED) > 20000:
        _TOUCHED.clear()
    with db.Session.begin() as s:
        row = s.get(MemberSeen, username)
        if row is None:
            s.add(MemberSeen(username=username[:40], last_page=name))
        else:
            row.last_active = db.utcnow()
            row.last_page = name


def token() -> str:
    t = db.get_setting(TOKEN_KEY, "")
    if not t:
        t = secrets.token_urlsafe(24)
        db.set_setting(TOKEN_KEY, t)
    return t


def new_token() -> str:
    t = secrets.token_urlsafe(24)
    db.set_setting(TOKEN_KEY, t)
    return t


def _aware(d):
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def ago(d) -> str:
    d = _aware(d)
    if d is None:
        return "never"
    s = int((dt.datetime.now(dt.timezone.utc) - d).total_seconds())
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min{'s' if s // 60 != 1 else ''} ago"
    if s < 86400:
        return f"{s // 3600} hr{'s' if s // 3600 != 1 else ''} ago"
    return f"{s // 86400} day{'s' if s // 86400 != 1 else ''} ago"


def _count_by(s, col, *where):
    q = select(col, func.count()).group_by(col)
    for w in where:
        q = q.where(w)
    return {k: v for k, v in s.execute(q).all()}


def build(owner_ids: set) -> dict:
    """Everything the activity page shows."""
    import clipfinder
    import image_ai
    import autoedit
    import bridge
    invites = gateway.invites_map()
    devices = gateway.signup_info()
    users = [u for u in db.list_web_users(100000) if int(u.discord_user_id or 0) not in owner_ids]
    by_uid = {int(u.discord_user_id): u.username for u in users if u.discord_user_id}
    now = dt.datetime.now(dt.timezone.utc)
    with db.Session() as s:
        seen = {r.username: r for r in s.scalars(select(MemberSeen))}
        prompts_by_uid = _count_by(s, db.PromptLog.user_id)
        clips = _count_by(s, clipfinder.FoundClip.claimed_by, clipfinder.FoundClip.claimed_by != "")
        create_imgs = _count_by(s, db.ImageGen.username, db.ImageGen.ok.is_(True))
        ai_imgs = _count_by(s, image_ai.GenImage.username)
        autoedits = _count_by(s, autoedit.AutoJob.username)
        views = dict(s.execute(select(db.VideoView.username, func.max(db.VideoView.last_seen))
                               .group_by(db.VideoView.username)).all())
        watch_secs = dict(s.execute(select(db.VideoView.username, func.sum(db.VideoView.seconds))
                                    .group_by(db.VideoView.username)).all())
        voice_rows = list(s.scalars(select(db.DeviceLog).where(db.DeviceLog.event_type == "voiceover_success")
                                    .order_by(db.DeviceLog.created_at.desc()).limit(2000)))
        prompt_feed = list(s.scalars(select(db.PromptLog).order_by(db.PromptLog.created_at.desc()).limit(150)))
        clip_feed = list(s.scalars(select(clipfinder.FoundClip).where(clipfinder.FoundClip.claimed_by != "")
                                   .order_by(clipfinder.FoundClip.claimed_at.desc()).limit(60)))
        img_feed = list(s.execute(select(db.ImageGen.username, db.ImageGen.prompt, db.ImageGen.created_at)
                                  .where(db.ImageGen.ok.is_(True)).order_by(db.ImageGen.created_at.desc()).limit(60)).all())
    voice = {}
    voice_feed = []
    for r in voice_rows:
        parts = (r.message or "").split(" · ")
        user = parts[1].strip() if len(parts) > 1 else ""
        if user:
            voice[user] = voice.get(user, 0) + 1
            if len(voice_feed) < 60:
                voice_feed.append({"t": _aware(r.created_at), "user": user, "what": "Voice over", "detail": ""})
    try:
        genlog = json.loads(db.get_setting("genlog", "[]") or "[]")
    except ValueError:
        genlog = []
    gen = {}
    for e in genlog:
        if e.get("ok"):
            k = (e.get("user", ""), e.get("tool", ""))
            gen[k] = gen.get(k, 0) + 1

    rows = []
    for u in users:
        name = u.username
        uid = int(u.discord_user_id or 0)
        sr = seen.get(name)
        last = max([d for d in (_aware(sr.last_active) if sr else None, _aware(views.get(name))) if d],
                   default=None)
        created = _aware(u.created_at)
        rows.append({
            "username": name, "discord": u.discord_name or "", "status": gateway.status_for(name, uid),
            "last": last, "last_txt": ago(last), "online": bool(last and (now - last).total_seconds() < 180),
            "page": sr.last_page if sr else "",
            "days": (now - created).days if created else 0,
            "prompts": prompts_by_uid.get(uid, 0) if uid else 0,
            "clips": clips.get(name, 0), "create_images": create_imgs.get(name, 0),
            "ai_images": ai_imgs.get(name, 0), "voice": voice.get(name, 0),
            "ai_video": gen.get((name, "video"), 0), "prompt_creator": gen.get((name, "prompt"), 0),
            "auto_edit": autoedits.get(name, 0), "watch_min": int((watch_secs.get(name) or 0) // 60),
            "inviter": (invites[name].inviter_name or invites[name].inviter_username) if name in invites else "",
            "device": devices[name].device if name in devices else "",
        })
    rows.sort(key=lambda r: r["last"] or dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc), reverse=True)

    feed = []
    for p in prompt_feed:
        if int(p.user_id) in owner_ids:
            continue
        feed.append({"t": _aware(p.created_at), "user": by_uid.get(int(p.user_id), p.username or str(p.user_id)),
                     "what": "Prompt", "detail": p.niche_label or p.niche})
    for c in clip_feed:
        feed.append({"t": _aware(c.claimed_at), "user": c.claimed_by, "what": "Raw clip", "detail": (c.title or "")[:80]})
    for name, prompt, t in img_feed:
        feed.append({"t": _aware(t), "user": name, "what": "Create image", "detail": (prompt or "")[:80]})
    feed += voice_feed
    for j in bridge.recent_joins(80):
        who = j.discord_name or str(j.discord_user_id)
        feed.append({"t": _aware(j.joined_at), "user": who, "what": "Hop in",
                     "detail": (f"joined Discord · invite {j.invite_code}" + (f" by {j.inviter_name}" if j.inviter_name else ""))
                     if j.invite_code else "joined Discord"})
    for name, inv in invites.items():
        feed.append({"t": _aware(inv.created_at), "user": name, "what": "Invite",
                     "detail": f"invited by {inv.inviter_name or inv.inviter_username}"})
    tool_name = {"image": "AI image", "video": "AI video", "prompt": "Prompt creator"}
    for e in genlog[:150]:
        try:
            t = dt.datetime.fromisoformat(e.get("t", ""))
        except ValueError:
            continue
        if not e.get("ok"):
            continue
        feed.append({"t": _aware(t), "user": e.get("user", ""), "what": tool_name.get(e.get("tool"), e.get("tool", "")),
                     "detail": (e.get("prompt") or "")[:80]})
    owner_names = {u.username for u in db.list_web_users(100000) if int(u.discord_user_id or 0) in owner_ids}
    feed = [f for f in feed if f["t"] and f["user"] not in owner_names and "owner (test)" not in f["user"]]
    feed.sort(key=lambda f: f["t"], reverse=True)
    for f in feed:
        f["ago"] = ago(f["t"])

    online = sum(1 for r in rows if r["online"])
    totals = {k: sum(r[k] for r in rows) for k in ("prompts", "clips", "create_images", "ai_images", "voice",
                                                   "ai_video", "prompt_creator", "auto_edit")}
    active24 = sum(1 for r in rows if r["last"] and (now - r["last"]).total_seconds() < 86400)
    for r in rows:
        r["last"] = r["last"].isoformat() if r["last"] else None
    for f in feed[:200]:
        f["t"] = f["t"].isoformat()
    return {"rows": rows, "feed": feed[:200], "online": online, "members": len(rows), "totals": totals,
            "active24": active24}
