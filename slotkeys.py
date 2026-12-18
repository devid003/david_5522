"""Slot keys: one key with a limited number of slots. The first N members who enter it on the website are
approved for the Discord server (first come, first served). Bans always win: a banned account can't use a key."""
import datetime as dt
import secrets

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String, select, update
from sqlalchemy.orm import Mapped, mapped_column

import db


class SlotKey(db.Base):
    __tablename__ = "slot_keys"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    label: Mapped[str] = mapped_column(String(100), default="")
    slots: Mapped[int] = mapped_column(Integer, default=10)
    used: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class SlotRedeem(db.Base):
    __tablename__ = "slot_redeems"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key_id: Mapped[int] = mapped_column(Integer, index=True)
    username: Mapped[str] = mapped_column(String(40), index=True)
    discord_id: Mapped[int] = mapped_column(BigInteger, default=0)
    discord_name: Mapped[str] = mapped_column(String(200), default="")
    slot_no: Mapped[int] = mapped_column(Integer, default=0)
    at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


db.Base.metadata.create_all(db.engine, tables=[SlotKey.__table__, SlotRedeem.__table__])


def _norm(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def create(slots: int, label: str = "") -> str:
    code = "DAVID_5522-" + "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
    with db.Session.begin() as s:
        s.add(SlotKey(code=_norm(code), label=(label or "")[:100], slots=max(1, min(10000, int(slots)))))
    return code


def pretty(code: str) -> str:
    if code.startswith("DAVID5522"):
        return "DAVID_5522-" + code[9:]
    return code[:4] + "-" + code[4:] if code.startswith("SLOT") else code


def all_keys() -> list:
    with db.Session() as s:
        keys = list(s.scalars(select(SlotKey).order_by(SlotKey.id.desc())))
        reds = list(s.scalars(select(SlotRedeem).order_by(SlotRedeem.id.desc()).limit(2000)))
        for x in keys + reds:
            s.expunge(x)
    by = {}
    for r in reds:
        by.setdefault(r.key_id, []).append(r)
    return [{"k": k, "code": pretty(k.code), "left": max(0, k.slots - k.used), "who": by.get(k.id, [])} for k in keys]


def set_active(kid: int, on: bool) -> None:
    with db.Session.begin() as s:
        k = s.get(SlotKey, kid)
        if k:
            k.active = on


def remove(kid: int) -> None:
    with db.Session.begin() as s:
        k = s.get(SlotKey, kid)
        if k:
            s.delete(k)


def redeem(code: str, username: str, discord_id: int, discord_name: str) -> tuple[bool, str]:
    """Takes one slot (atomic: two people can't get the last slot)."""
    norm = _norm(code)
    if norm.startswith("DAVD5522"):
        norm = "DAVID5522" + norm[8:]
    if len(norm) < 8:
        return False, "Enter the full slot key (for example DAVID_5522-AB7KQ2MX)."
    with db.Session.begin() as s:
        if s.scalars(select(SlotRedeem).where(SlotRedeem.username == username)).first():
            return False, "You already used a slot key."
        k = s.scalars(select(SlotKey).where(SlotKey.code == norm)).first()
        if k is None or not k.active:
            return False, "That slot key is not valid."
        res = s.execute(update(SlotKey).where(SlotKey.id == k.id, SlotKey.used < SlotKey.slots, SlotKey.active.is_(True))
                        .values(used=SlotKey.used + 1))
        if res.rowcount != 1:
            return False, "Sorry, all slots for this key are taken."
        s.flush()
        s.refresh(k)
        s.add(SlotRedeem(key_id=k.id, username=username, discord_id=int(discord_id or 0),
                         discord_name=(discord_name or "")[:200], slot_no=k.used))
        return True, f"You got slot {k.used} of {k.slots}!"
