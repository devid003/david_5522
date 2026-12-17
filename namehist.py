"""Every name a Discord member has used, with when it was first seen (scam / name-changer tracker)."""
import datetime as dt

from sqlalchemy import Column, DateTime, Integer, String, select

import db


class NameSeen(db.Base):
    __tablename__ = "discord_name_history"
    id = Column(Integer, primary_key=True)
    discord_id = Column(String(24), index=True)
    username = Column(String(40))
    display = Column(String(40))
    first_seen = Column(DateTime, default=lambda: dt.datetime.now(dt.timezone.utc))


def record(rows) -> None:
    """rows: [[id, username, nick/global name], ...] from the bot. Adds a line only when a name changed."""
    last = {}
    with db.Session() as s:
        for r in s.scalars(select(NameSeen).order_by(NameSeen.id)):
            last[r.discord_id] = (r.username, r.display)
    with db.Session.begin() as s:
        for x in rows[:20000]:
            if not isinstance(x, list) or len(x) < 3:
                continue
            uid, un, disp = str(x[0])[:24], str(x[1])[:40], str(x[2])[:40]
            if last.get(uid) != (un, disp):
                s.add(NameSeen(discord_id=uid, username=un, display=disp))


def all_history() -> dict:
    out = {}
    with db.Session() as s:
        for r in s.scalars(select(NameSeen).order_by(NameSeen.id)):
            out.setdefault(r.discord_id, []).append(r)
    return out


class TagSeen(db.Base):
    """Every Server Tag a Discord member was seen wearing (from the bot's sync and from linking on the website)."""
    __tablename__ = "discord_tag_history"
    id = Column(Integer, primary_key=True)
    discord_id = Column(String(24), index=True)
    username = Column(String(40), default="")
    tag = Column(String(12), default="")          # "" = took the tag off
    tag_guild = Column(String(24), default="")
    source = Column(String(10), default="sync")   # sync | link
    first_seen = Column(DateTime, default=lambda: dt.datetime.now(dt.timezone.utc), index=True)


def _last_tags() -> dict:
    out = {}
    with db.Session() as s:
        for r in s.scalars(select(TagSeen).order_by(TagSeen.id)):
            out[r.discord_id] = (r.tag, r.tag_guild)
    return out


def record_tags(rows, source="sync") -> None:
    """rows: [[id, username, nick, tag, tag_guild], ...]. Adds a line only when someone's tag changed."""
    last = _last_tags()
    with db.Session.begin() as s:
        for x in rows[:20000]:
            if not isinstance(x, list) or len(x) < 5:
                continue
            uid, tag, g = str(x[0])[:24], str(x[3] or "")[:12], str(x[4] or "")[:24]
            prev = last.get(uid)
            if prev is None and not tag:
                continue                      # never wore a tag: nothing to show
            if prev != (tag, g):
                s.add(TagSeen(discord_id=uid, username=str(x[1])[:40], tag=tag, tag_guild=g, source=source))
                last[uid] = (tag, g)


def tag_history(discord_id: str = "", limit: int = 2000) -> list:
    with db.Session() as s:
        q = select(TagSeen).order_by(TagSeen.id.desc())
        if discord_id:
            q = q.where(TagSeen.discord_id == str(discord_id))
        return list(s.scalars(q.limit(limit)))


def tags_by_member() -> dict:
    out = {}
    for r in reversed(tag_history()):
        out.setdefault(r.discord_id, []).append(r)
    return out


class KickLog(db.Base):
    """Every kick / auto-removal from the Discord server (manual, auto-kick, website-only, tag, hardware ban)."""
    __tablename__ = "discord_kick_log"
    id = Column(Integer, primary_key=True)
    at = Column(DateTime, default=lambda: dt.datetime.now(dt.timezone.utc), index=True)
    discord_id = Column(String(24), index=True)
    name = Column(String(60), default="")
    kind = Column(String(16), default="manual")   # manual | auto | web_only | tag | hardware
    action = Column(String(8), default="kick")    # kick | ban
    reason = Column(String(200), default="")


def log_kick(discord_id, name="", kind="manual", reason="", action="kick"):
    try:
        with db.Session.begin() as s:
            s.add(KickLog(discord_id=str(discord_id)[:24], name=str(name or "")[:60], kind=kind, action=action,
                          reason=str(reason or "")[:200]))
    except Exception:  # noqa: BLE001
        pass


def kick_history(limit=1000) -> list:
    with db.Session() as s:
        return list(s.scalars(select(KickLog).order_by(KickLog.id.desc()).limit(limit)))
