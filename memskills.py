"""Members' own saved skills (.skill / style prompts) for Skill video, so they upload once and pick later."""
import datetime as dt
import hashlib
import re

from sqlalchemy import DateTime, Integer, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

import db

MAX_PER_MEMBER = 30


class MemberSkill(db.Base):
    __tablename__ = "member_skills"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    digest: Mapped[str] = mapped_column(String(40), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=lambda: db.utcnow())


def _ensure():
    MemberSkill.__table__.create(db.engine, checkfirst=True)


def _name_from(text: str, filename: str = "") -> str:
    m = re.search(r"^\s*name\s*:\s*(.+)$", text, re.M)              # SKILL.md front matter
    if m:
        return m.group(1).strip()[:120]
    m = re.search(r"^\s*#\s+(.+)$", text, re.M)                     # first heading
    if m:
        return m.group(1).strip()[:120]
    if filename:
        return re.sub(r"\.(skill|zip|md|txt)$", "", filename, flags=re.I)[:120]
    return (" ".join(text.split())[:40] or "My skill")


def save(user: str, text: str, filename: str = "") -> int:
    """Keep a skill in the member's library (same text again = the same entry). Returns its id."""
    _ensure()
    text = (text or "").strip()[:20000]
    if len(text) < 20:
        return 0
    dg = hashlib.sha1(text.encode()).hexdigest()
    with db.Session.begin() as s:
        old = s.scalars(select(MemberSkill).where(MemberSkill.username == user, MemberSkill.digest == dg)).first()
        if old:
            return old.id
        rows = list(s.scalars(select(MemberSkill).where(MemberSkill.username == user).order_by(MemberSkill.created_at)))
        for r in rows[:max(0, len(rows) - MAX_PER_MEMBER + 1)]:
            s.delete(r)
        r = MemberSkill(username=user, name=_name_from(text, filename), digest=dg, text=text)
        s.add(r)
        s.flush()
        return r.id


def get(user: str, sid: int):
    _ensure()
    with db.Session() as s:
        r = s.get(MemberSkill, int(sid or 0))
        return r if r and r.username == user else None


def delete(user: str, sid: int) -> bool:
    _ensure()
    with db.Session.begin() as s:
        r = s.get(MemberSkill, int(sid or 0))
        if r and r.username == user:
            s.delete(r)
            return True
    return False


def rename(user: str, sid: int, name: str) -> bool:
    _ensure()
    with db.Session.begin() as s:
        r = s.get(MemberSkill, int(sid or 0))
        if r and r.username == user and name.strip():
            r.name = name.strip()[:120]
            return True
    return False


def _sections(text: str) -> list:
    return [h.strip()[:60] for h in re.findall(r"^\s*#{1,3}\s+(.+)$", text, re.M)][:12]


def listing(user: str) -> list:
    _ensure()
    with db.Session() as s:
        rows = list(s.scalars(select(MemberSkill).where(MemberSkill.username == user)
                              .order_by(MemberSkill.created_at.desc())))
    return [{"id": r.id, "name": r.name, "chars": len(r.text), "sections": _sections(r.text),
             "text": r.text, "created": r.created_at.strftime("%Y-%m-%d") if r.created_at else ""} for r in rows]
