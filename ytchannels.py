"""Top YouTube channels by niche: searches YouTube (official Data API) for channels in each niche
(ranking, ranking with commentary, text commentary, ...), saves them with their numbers, and
ranks them so members can study what works. Uses the same YOUTUBE_API_KEY and daily quota as
the clip finder.
"""
import datetime as dt
import json
import logging
import re

from sqlalchemy import BigInteger, DateTime, Integer, String, func, select
from sqlalchemy.orm import Mapped, mapped_column

import clipfinder
import db

log = logging.getLogger("ytchannels")

# niche -> searches that find its channels. The owner can add more on the dashboard.
DEFAULT_NICHES = {
    "Ranking": ["ranking videos channel", "tier list ranking", "ranking every"],
    "Ranking with commentary": ["ranking with commentary", "commentary ranking videos", "ranking reaction commentary"],
    "Text commentary": ["text commentary", "text story commentary", "reddit text story commentary"],
    "Commentary": ["commentary channel", "internet commentary", "drama commentary"],
    "Reaction": ["reaction channel", "reacts to", "reaction videos"],
    "Top 10 / Listicle": ["top 10 list channel", "top 10 facts", "top 10 scary"],
    "Storytime": ["storytime channel", "animated storytime", "reddit stories narration"],
    "Faceless facts": ["faceless facts channel", "did you know facts", "facts explained"],
}

# Words in a channel's name/description that point to a niche (used to double-check the match).
NICHE_HINTS = {
    "Ranking": r"rank|tier list|ranking",
    "Ranking with commentary": r"rank|tier|commentary",
    "Text commentary": r"text|reddit|story|commentary",
    "Commentary": r"commentary|comment|drama|internet",
    "Reaction": r"react",
    "Top 10 / Listicle": r"top\s*\d+|list|facts",
    "Storytime": r"story|stories|storytime|reddit",
    "Faceless facts": r"fact|explain|did you know|knowledge",
}


class YTChannel(db.Base):
    __tablename__ = "yt_channels"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    channel_id: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    handle: Mapped[str] = mapped_column(String(100), default="")
    description: Mapped[str] = mapped_column(String(500), default="")
    thumb: Mapped[str] = mapped_column(String(300), default="")
    subs: Mapped[int] = mapped_column(BigInteger, default=0)
    views: Mapped[int] = mapped_column(BigInteger, default=0)
    videos: Mapped[int] = mapped_column(Integer, default=0)
    country: Mapped[str] = mapped_column(String(10), default="")
    niche: Mapped[str] = mapped_column(String(60), default="", index=True)
    match: Mapped[int] = mapped_column(Integer, default=0)             # 0-100 how sure the niche is
    started_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    hidden: Mapped[int] = mapped_column(Integer, default=0)
    found_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/{self.handle}" if self.handle.startswith("@") else \
            f"https://www.youtube.com/channel/{self.channel_id}"

    @property
    def views_per_video(self) -> int:
        return int(self.views / self.videos) if self.videos else 0


def niches() -> dict:
    raw = db.get_setting("yt_niches", "")
    if raw:
        try:
            d = json.loads(raw)
            if isinstance(d, dict) and d:
                return {str(k): [str(q) for q in v][:6] for k, v in d.items()}
        except (ValueError, TypeError):
            pass
    return dict(DEFAULT_NICHES)


def save_niches(d: dict) -> None:
    db.set_setting("yt_niches", json.dumps(d))


def _match(niche: str, title: str, desc: str) -> int:
    pat = NICHE_HINTS.get(niche) or re.escape(niche.split()[0].lower())
    text = f"{title} {desc}".lower()
    hits = len(re.findall(pat, text, re.IGNORECASE))
    return min(100, 40 + hits * 20)


def find(niche: str, min_subs: int = 1000) -> int:
    """Search every query of one niche; save/refresh channels. Returns how many were new."""
    queries = niches().get(niche) or []
    if not queries:
        raise RuntimeError("That niche has no searches")
    found_ids: dict = {}
    for q in queries:
        if clipfinder.units_used() + 101 > clipfinder.DAILY_UNIT_LIMIT:
            break
        clipfinder._spend(100)
        res = clipfinder._get("search", {"part": "snippet", "type": "channel", "q": q[:200], "maxResults": 25,
                                         "order": "relevance"})
        for it in res.get("items", []):
            cid = it.get("id", {}).get("channelId") or it.get("snippet", {}).get("channelId")
            if cid:
                found_ids[cid] = q
    if not found_ids:
        return 0
    new = 0
    ids = list(found_ids)
    for i in range(0, len(ids), 50):
        clipfinder._spend(1)
        det = clipfinder._get("channels", {"part": "snippet,statistics,brandingSettings", "id": ",".join(ids[i:i + 50])})
        with db.Session.begin() as s:
            for ch in det.get("items", []):
                sn, st = ch.get("snippet", {}), ch.get("statistics", {})
                subs = 0 if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0) or 0)
                if subs < min_subs:
                    continue
                row = s.scalar(select(YTChannel).where(YTChannel.channel_id == ch["id"]))
                if row is None:
                    row = YTChannel(channel_id=ch["id"], niche=niche)
                    s.add(row)
                    new += 1
                th = sn.get("thumbnails", {})
                score = _match(niche, sn.get("title", ""), sn.get("description", ""))
                if row.niche != niche and score <= (row.match or 0):
                    score, keep_niche = row.match, row.niche      # keep the better-matching niche
                else:
                    keep_niche = niche
                row.title = sn.get("title", "")[:200]
                row.handle = (sn.get("customUrl") or "")[:100]
                row.description = (sn.get("description") or "")[:500]
                row.thumb = (th.get("high") or th.get("medium") or th.get("default") or {}).get("url", "")[:300]
                row.subs, row.views = subs, int(st.get("viewCount", 0) or 0)
                row.videos = int(st.get("videoCount", 0) or 0)
                row.country = (sn.get("country") or "")[:10]
                row.started_at = clipfinder._parse_time(sn.get("publishedAt", ""))
                row.niche, row.match, row.updated_at = keep_niche, score, db.utcnow()
    db.set_setting(f"yt_niche_run:{niche}", str(dt.datetime.now(dt.timezone.utc).timestamp()))
    log.info("Top channels: %s -> %d new", niche, new)
    return new


def ranking(niche: str = "", sort: str = "subs", q: str = "", limit: int = 200) -> list:
    with db.Session() as s:
        stmt = select(YTChannel).where(YTChannel.hidden == 0)
        if niche:
            stmt = stmt.where(YTChannel.niche == niche)
        for w in (q or "").lower().split()[:4]:
            stmt = stmt.where(func.lower(YTChannel.title + " " + YTChannel.description).like(f"%{w}%"))
        order = {"views": YTChannel.views.desc(), "videos": YTChannel.videos.desc(),
                 "new": YTChannel.started_at.desc()}.get(sort, YTChannel.subs.desc())
        rows = list(s.scalars(stmt.order_by(order).limit(limit)))
        for r in rows:
            s.expunge(r)
        return rows


def counts() -> dict:
    with db.Session() as s:
        return {n: c for n, c in s.execute(select(YTChannel.niche, func.count()).where(YTChannel.hidden == 0)
                                           .group_by(YTChannel.niche))}


def hide(cid: int) -> None:
    with db.Session.begin() as s:
        row = s.get(YTChannel, cid)
        if row:
            row.hidden = 1


def set_niche(cid: int, niche: str) -> None:
    with db.Session.begin() as s:
        row = s.get(YTChannel, cid)
        if row:
            row.niche, row.match = niche[:60], 100


def last_run(niche: str):
    try:
        ts = float(db.get_setting(f"yt_niche_run:{niche}", "0") or 0)
    except ValueError:
        ts = 0
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).replace(tzinfo=None) if ts else None


async def weekly_refresh() -> None:
    """Refresh each niche once a week so the numbers stay current."""
    import asyncio
    await asyncio.sleep(300)
    while True:
        try:
            if clipfinder.api_key():
                for n in niches():
                    lr = last_run(n)
                    if lr is None or (db.utcnow() - lr).days >= 7:
                        await asyncio.to_thread(find, n)
                        await asyncio.sleep(5)
        except Exception:
            log.exception("Top channels refresh failed")
        await asyncio.sleep(6 * 3600)
