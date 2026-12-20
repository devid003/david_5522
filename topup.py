"""Top up credits: members pay the owner by GCash / Maya / PayPal / GoTyme (QR codes the owner uploads),
send a screenshot of the payment, and the owner approves it (adds credits) or rejects it.
The website never touches the money: it only shows the owner's QR codes and keeps the requests."""
import datetime as dt
import json

from sqlalchemy import DateTime, Integer, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

import db

METHODS = {"gcash": "GCash", "maya": "Maya", "paypal": "PayPal", "gotyme": "GoTyme"}


class TopupRequest(db.Base):
    __tablename__ = "topup_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(40), index=True)
    method: Mapped[str] = mapped_column(String(12), default="")
    amount: Mapped[str] = mapped_column(String(40), default="")
    ref_no: Mapped[str] = mapped_column(String(60), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    proof: Mapped[str] = mapped_column(Text, default="")              # small JPEG data URL, dropped once decided
    status: Mapped[str] = mapped_column(String(10), default="pending")
    credits: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=lambda: db.utcnow())
    decided_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=True)


def _ensure():
    TopupRequest.__table__.create(db.engine, checkfirst=True)


def cfg() -> dict:
    try:
        c = json.loads(db.get_setting("topup_cfg", "{}") or "{}")
    except ValueError:
        c = {}
    c.setdefault("note", "")
    c.setdefault("methods", {})
    for k in METHODS:
        c["methods"].setdefault(k, {"name": "", "number": "", "qr": ""})
    c["any"] = any(m.get("qr") or m.get("number") for m in c["methods"].values())
    return c


def save_cfg(note: str, method: str, name: str, number: str, qr: str | None, clear_qr: bool = False) -> None:
    c = cfg()
    c.pop("any", None)
    c["note"] = (note or "")[:600]
    if method in METHODS:
        m = c["methods"][method]
        m["name"], m["number"] = (name or "")[:80], (number or "")[:120]
        if qr:
            m["qr"] = qr
        if clear_qr:
            m["qr"] = ""
    db.set_setting("topup_cfg", json.dumps(c))


def add(user: str, method: str, amount: str, ref_no: str, note: str, proof: str) -> int:
    _ensure()
    with db.Session.begin() as s:
        n = len(list(s.scalars(select(TopupRequest.id).where(TopupRequest.username == user, TopupRequest.status == "pending"))))
        if n >= 3:
            return -1
        r = TopupRequest(username=user, method=method if method in METHODS else "", amount=(amount or "")[:40],
                         ref_no=(ref_no or "")[:60], note=(note or "")[:300], proof=proof or "")
        s.add(r)
        s.flush()
        return r.id


def pending() -> list:
    _ensure()
    with db.Session() as s:
        return list(s.scalars(select(TopupRequest).where(TopupRequest.status == "pending").order_by(TopupRequest.id)))


def recent(limit: int = 30) -> list:
    _ensure()
    with db.Session() as s:
        return list(s.scalars(select(TopupRequest).where(TopupRequest.status != "pending")
                              .order_by(TopupRequest.decided_at.desc()).limit(limit)))


def mine(user: str, limit: int = 5) -> list:
    _ensure()
    with db.Session() as s:
        rows = list(s.scalars(select(TopupRequest).where(TopupRequest.username == user)
                              .order_by(TopupRequest.id.desc()).limit(limit)))
    return [{"id": r.id, "method": METHODS.get(r.method, r.method), "amount": r.amount, "status": r.status,
             "credits": r.credits, "at": r.created_at.strftime("%b %d %I:%M %p") if r.created_at else ""} for r in rows]


def decide(rid: int, approve: bool, credits_add: int = 0):
    """Returns the request (or None). Drops the screenshot once decided, to keep the database small."""
    _ensure()
    with db.Session.begin() as s:
        r = s.get(TopupRequest, int(rid or 0))
        if r is None or r.status != "pending":
            return None
        r.status = "approved" if approve else "rejected"
        r.credits = max(0, int(credits_add or 0)) if approve else 0
        r.decided_at = db.utcnow()
        r.proof = ""
        s.flush()
        s.expunge(r)
        return r
