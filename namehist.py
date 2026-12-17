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
