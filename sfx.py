"""SFX library: sound effects and background music the admin uploads, which members can search,
preview and download on the member website. Files are stored the same way as Files (bucket when
FILES_S3_* is set, otherwise Render's disk)."""
import datetime as dt
import json
import logging

from sqlalchemy import BigInteger, DateTime, Integer, String, func, or_, select
from sqlalchemy.orm import Mapped, mapped_column

import db
import filehub

log = logging.getLogger("sfx")

MAX_BYTES = 60 * 1024 * 1024        # 60 MB per sound (long background tracks fit)
AUDIO_EXT = (".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac", ".opus", ".webm")

DEFAULT_CATEGORIES = [
    ("Whoosh / Swoosh", "Transitions and motion"), ("Swipe / Slide", "Transitions and motion"),
    ("Impact / Hit", "Transitions and motion"), ("Riser", "Transitions and motion"),
    ("Meme / Funny", "Commentary and reaction"), ("Fail / Wrong", "Commentary and reaction"),
    ("Success / Win", "Commentary and reaction"), ("Shock / Suspense", "Commentary and reaction"),
    ("Pop / Click", "Text and UI"), ("Typing / Keyboard", "Text and UI"), ("Notification", "Text and UI"),
    ("Music: Chill / Lo-fi", "Mood and background"), ("Music: Hype / Energetic", "Mood and background"),
    ("Music: Dark / Mystery", "Mood and background"), ("Music: Emotional", "Mood and background"),
    ("Ambience", "Mood and background"),
    ("Horror", "Faceless niche extras"), ("Cinematic", "Faceless niche extras"),
    ("Money / Business", "Faceless niche extras"),
]


class Sound(db.Base):
    __tablename__ = "sfx_sounds"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(160))
    category: Mapped[str] = mapped_column(String(80), index=True, default="")
    tags: Mapped[str] = mapped_column(String(300), default="")
    filename: Mapped[str] = mapped_column(String(255))
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    storage_key: Mapped[str] = mapped_column(String(300))
    in_bucket: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(200), default="")     # where it came from / license
    plays: Mapped[int] = mapped_column(Integer, default=0)
    downloads: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


def categories() -> list:
    """[(name, group)] in display order; the admin can add or remove names."""
    raw = db.get_setting("sfx_categories", "")
    if raw:
        try:
            data = json.loads(raw)
            return [(str(n), str(g)) for n, g in data]
        except (ValueError, TypeError):
            pass
    return list(DEFAULT_CATEGORIES)


def save_categories(cats: list) -> None:
    db.set_setting("sfx_categories", json.dumps(cats))


def add(**kw) -> Sound:
    with db.Session.begin() as s:
        row = Sound(**kw)
        s.add(row)
        s.flush()
        s.expunge(row)
        return row


def get(sid: int):
    with db.Session() as s:
        row = s.get(Sound, sid)
        if row is not None:
            s.expunge(row)
        return row


def search(q: str = "", category: str = "", sort: str = "new", limit: int = 400) -> list:
    with db.Session() as s:
        stmt = select(Sound)
        if category:
            stmt = stmt.where(Sound.category == category)
        for word in (q or "").lower().split()[:5]:
            like = f"%{word}%"
            stmt = stmt.where(or_(func.lower(Sound.title).like(like), func.lower(Sound.tags).like(like),
                                  func.lower(Sound.category).like(like)))
        order = {"popular": (Sound.downloads + Sound.plays).desc(), "az": Sound.title.asc()}.get(
            sort, Sound.created_at.desc())
        rows = list(s.scalars(stmt.order_by(order).limit(limit)))
        for r in rows:
            s.expunge(r)
        return rows


def counts_by_category() -> dict:
    with db.Session() as s:
        return {c: n for c, n in s.execute(select(Sound.category, func.count()).group_by(Sound.category))}


def bump(sid: int, field: str) -> None:
    with db.Session.begin() as s:
        row = s.get(Sound, sid)
        if row:
            setattr(row, field, (getattr(row, field) or 0) + 1)


def update(sid: int, **fields) -> None:
    with db.Session.begin() as s:
        row = s.get(Sound, sid)
        if row:
            for k, v in fields.items():
                setattr(row, k, v)


def remove(sid: int):
    with db.Session.begin() as s:
        row = s.get(Sound, sid)
        if row:
            s.delete(row)
            s.flush()
            s.expunge(row)
        return row


def total() -> int:
    with db.Session() as s:
        return int(s.scalar(select(func.count()).select_from(Sound)) or 0)


def url(sound, download: bool) -> str:
    """Signed bucket link: inline for the play button, attachment for Download."""
    if sound.in_bucket != 1:
        return ""
    filehub.load_settings()
    disp = f'attachment; filename="{sound.filename}"' if download else "inline"
    params = {"Bucket": filehub.S3_BUCKET, "Key": sound.storage_key, "ResponseContentDisposition": disp}
    return filehub._s3().generate_presigned_url("get_object", ExpiresIn=3600, Params=params)


def media_type(filename: str) -> str:
    ext = filename.lower().rsplit(".", 1)[-1]
    return {"mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg", "m4a": "audio/mp4", "aac": "audio/aac",
            "flac": "audio/flac", "opus": "audio/ogg", "webm": "audio/webm"}.get(ext, "application/octet-stream")
