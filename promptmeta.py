"""Where each prompt comes from: 'original' (made by us) or 'leaked' (from someone else, with their name)."""
import random

from sqlalchemy import Integer, String, select
from sqlalchemy.orm import Mapped, mapped_column

import db


class PromptOrigin(db.Base):
    __tablename__ = "prompt_origins"
    prompt_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(12), default="original")      # original / leaked
    source: Mapped[str] = mapped_column(String(120), default="")           # who it came from (leaked)


def set_origin(prompt_id: int, kind: str, source: str) -> None:
    kind = "leaked" if kind == "leaked" else "original"
    with db.Session.begin() as s:
        s.merge(PromptOrigin(prompt_id=prompt_id, kind=kind, source=(source or "").strip()[:120] if kind == "leaked" else ""))


def origins(ids) -> dict:
    ids = list(ids)
    if not ids:
        return {}
    with db.Session() as s:
        rows = {r.prompt_id: r for r in s.scalars(select(PromptOrigin).where(PromptOrigin.prompt_id.in_(ids)))}
    return {i: {"kind": rows[i].kind if i in rows else "original", "source": rows[i].source if i in rows else ""} for i in ids}


def random_prompt(niche: str, kind: str = ""):
    """A random active prompt of the niche, only 'original' or only 'leaked' when asked."""
    rows = db.list_prompts(niche, True)
    if kind in ("original", "leaked"):
        meta = origins(p.id for p in rows)
        rows = [p for p in rows if meta[p.id]["kind"] == kind]
    return random.choice(rows) if rows else None


def counts(niche: str) -> dict:
    rows = db.list_prompts(niche, True)
    meta = origins(p.id for p in rows)
    out = {"original": 0, "leaked": 0}
    for p in rows:
        out[meta[p.id]["kind"]] += 1
    return out


def niche_kinds(keys) -> dict:
    """{niche_key: {'original': n, 'leaked': n}} counting active prompts."""
    return {k: counts(k) for k in keys}
