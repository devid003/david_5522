"""Auto clip finder: the admin types topics ("funny cat moments"), and the site keeps searching
YouTube through the official YouTube Data API and saves every new video it finds (link, title,
channel, views, length) to the database. Nothing is downloaded.

Needs YOUTUBE_API_KEY (free, Google Cloud: YouTube Data API v3). The free quota is 10,000 units a
day; one search costs about 101 units (search 100 + details 1), so roughly 90 searches a day.
"""
import asyncio
import datetime as dt
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from sqlalchemy import BigInteger, DateTime, Integer, String, func, select
from sqlalchemy.orm import Mapped, mapped_column

import db

log = logging.getLogger("clipfinder")

API = "https://www.googleapis.com/youtube/v3"
DAILY_UNIT_LIMIT = int(os.getenv("YOUTUBE_DAILY_UNITS", "9500"))   # stay under the free 10,000
SEARCH_COST = 101
STATUS: dict = {"last_run": None, "last_error": "", "running": False}


def api_key() -> str:
    return (os.getenv("YOUTUBE_API_KEY") or "").strip()


class ClipTopic(db.Base):
    __tablename__ = "clip_topics"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    query: Mapped[str] = mapped_column(String(200))
    tag: Mapped[str] = mapped_column(String(60), default="")
    length: Mapped[str] = mapped_column(String(10), default="any")      # any | short | medium | long
    order: Mapped[str] = mapped_column(String(12), default="viewCount")  # viewCount | date | relevance
    days: Mapped[int] = mapped_column(Integer, default=30)               # only videos from the last N days (0 = any)
    cc_only: Mapped[int] = mapped_column(Integer, default=0)             # Creative Commons only
    every_hours: Mapped[int] = mapped_column(Integer, default=12)
    active: Mapped[int] = mapped_column(Integer, default=1)
    found: Mapped[int] = mapped_column(Integer, default=0)
    last_run: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    last_error: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class FoundClip(db.Base):
    __tablename__ = "found_clips"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    video_id: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    channel: Mapped[str] = mapped_column(String(200), default="")
    channel_id: Mapped[str] = mapped_column(String(40), default="")
    views: Mapped[int] = mapped_column(BigInteger, default=0)
    likes: Mapped[int] = mapped_column(BigInteger, default=0)
    seconds: Mapped[int] = mapped_column(Integer, default=0)
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    thumb: Mapped[str] = mapped_column(String(300), default="")
    license: Mapped[str] = mapped_column(String(30), default="youtube")
    tag: Mapped[str] = mapped_column(String(60), default="", index=True)
    topic: Mapped[str] = mapped_column(String(200), default="")
    starred: Mapped[int] = mapped_column(Integer, default=0)
    hidden: Mapped[int] = mapped_column(Integer, default=0)
    found_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow, index=True)

    @property
    def url(self) -> str:
        return (f"https://www.youtube.com/shorts/{self.video_id}" if 0 < self.seconds <= 60
                else f"https://www.youtube.com/watch?v={self.video_id}")


# ---------------- database helpers ----------------

def _detach(s, rows):
    for r in rows:
        s.expunge(r)
    return rows


def topics() -> list:
    with db.Session() as s:
        return _detach(s, list(s.scalars(select(ClipTopic).order_by(ClipTopic.created_at.desc()))))


def add_topic(**kw) -> None:
    with db.Session.begin() as s:
        s.add(ClipTopic(**kw))


def update_topic(tid: int, **kw) -> None:
    with db.Session.begin() as s:
        t = s.get(ClipTopic, tid)
        if t:
            for k, v in kw.items():
                setattr(t, k, v)


def delete_topic(tid: int) -> None:
    with db.Session.begin() as s:
        t = s.get(ClipTopic, tid)
        if t:
            s.delete(t)


def clips(tag: str = "", q: str = "", sort: str = "new", starred: bool = False, length: str = "",
          limit: int = 300) -> list:
    with db.Session() as s:
        stmt = select(FoundClip).where(FoundClip.hidden == 0)
        if tag:
            stmt = stmt.where(FoundClip.tag == tag)
        if starred:
            stmt = stmt.where(FoundClip.starred == 1)
        if length == "short":
            stmt = stmt.where(FoundClip.seconds > 0, FoundClip.seconds <= 60)
        elif length == "long":
            stmt = stmt.where(FoundClip.seconds > 60)
        for w in (q or "").lower().split()[:5]:
            stmt = stmt.where(func.lower(FoundClip.title + " " + FoundClip.channel).like(f"%{w}%"))
        order = {"views": FoundClip.views.desc(), "published": FoundClip.published_at.desc()}.get(
            sort, FoundClip.found_at.desc())
        return _detach(s, list(s.scalars(stmt.order_by(order).limit(limit))))


def tags() -> list:
    with db.Session() as s:
        return [(t, n) for t, n in s.execute(select(FoundClip.tag, func.count()).where(FoundClip.hidden == 0)
                                             .group_by(FoundClip.tag).order_by(func.count().desc())) if t]


def total() -> int:
    with db.Session() as s:
        return int(s.scalar(select(func.count()).select_from(FoundClip).where(FoundClip.hidden == 0)) or 0)


def set_clip(cid: int, **kw) -> None:
    with db.Session.begin() as s:
        c = s.get(FoundClip, cid)
        if c:
            for k, v in kw.items():
                setattr(c, k, v)


def _save(items: list, tag: str, topic: str) -> int:
    """Insert videos not seen before (hidden ones stay hidden). Returns how many were new."""
    if not items:
        return 0
    with db.Session.begin() as s:
        known = set(s.scalars(select(FoundClip.video_id).where(FoundClip.video_id.in_([i["video_id"] for i in items]))))
        new = 0
        for i in items:
            if i["video_id"] in known:
                row = s.scalar(select(FoundClip).where(FoundClip.video_id == i["video_id"]))
                if row:
                    row.views, row.likes = i["views"], i["likes"]   # refresh the numbers
                continue
            s.add(FoundClip(tag=tag, topic=topic, **i))
            known.add(i["video_id"])
            new += 1
        return new


# ---------------- quota ----------------

def _today() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def units_used() -> int:
    raw = db.get_setting("yt_units", "")
    try:
        day, n = raw.split(":", 1)
        return int(n) if day == _today() else 0
    except ValueError:
        return 0


def _spend(n: int) -> None:
    db.set_setting("yt_units", f"{_today()}:{units_used() + n}")


# ---------------- YouTube API ----------------

def _get(path: str, params: dict) -> dict:
    params = dict(params, key=api_key())
    req = urllib.request.Request(f"{API}/{path}?{urllib.parse.urlencode(params)}",
                                 headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        raise RuntimeError(f"YouTube API HTTP {e.code}: {re.sub('<[^>]+>', '', msg)[:200]}") from None


def _seconds(iso: str) -> int:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def _parse_time(s: str):
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(dt.timezone.utc).replace(tzinfo=None)
    except (ValueError, AttributeError):
        return None


def search(query: str, length: str = "any", order: str = "viewCount", days: int = 30, cc_only: bool = False,
           limit: int = 25) -> list:
    """One YouTube search plus a details lookup. Returns video dicts ready to save."""
    if not api_key():
        raise RuntimeError("No YOUTUBE_API_KEY set on Render")
    if units_used() + SEARCH_COST > DAILY_UNIT_LIMIT:
        raise RuntimeError("Today's free YouTube quota is used up; it resets at 8 AM (Philippine time)")
    p = {"part": "snippet", "type": "video", "q": query[:200], "maxResults": max(1, min(50, limit)),
         "order": order if order in ("viewCount", "date", "relevance") else "viewCount",
         "safeSearch": "moderate", "videoEmbeddable": "true"}
    if length in ("short", "medium", "long"):
        p["videoDuration"] = length
    if cc_only:
        p["videoLicense"] = "creativeCommon"
    if days:
        since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
        p["publishedAfter"] = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    _spend(100)
    found = _get("search", p)
    ids = [i["id"]["videoId"] for i in found.get("items", []) if i.get("id", {}).get("videoId")]
    if not ids:
        return []
    _spend(1)
    det = _get("videos", {"part": "snippet,statistics,contentDetails,status", "id": ",".join(ids)})
    out = []
    for v in det.get("items", []):
        sn, st, cd = v.get("snippet", {}), v.get("statistics", {}), v.get("contentDetails", {})
        thumbs = sn.get("thumbnails", {})
        thumb = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
        out.append({"video_id": v["id"], "title": sn.get("title", "")[:300], "channel": sn.get("channelTitle", "")[:200],
                    "channel_id": sn.get("channelId", "")[:40], "views": int(st.get("viewCount", 0) or 0),
                    "likes": int(st.get("likeCount", 0) or 0), "seconds": _seconds(cd.get("duration", "")),
                    "published_at": _parse_time(sn.get("publishedAt", "")), "thumb": thumb[:300],
                    "license": (v.get("status", {}).get("license") or "youtube")[:30]})
    return out


def run_topic(t: ClipTopic) -> int:
    """Search one topic now and save what's new. Returns the number of new videos."""
    try:
        items = search(t.query, t.length, t.order, t.days, bool(t.cc_only))
        new = _save(items, t.tag or t.query[:60], t.query)
        update_topic(t.id, last_run=db.utcnow(), last_error="", found=(t.found or 0) + new)
        log.info("Clip finder: '%s' found %d new of %d", t.query, new, len(items))
        return new
    except Exception as ex:
        update_topic(t.id, last_run=db.utcnow(), last_error=str(ex)[:300])
        log.warning("Clip finder: '%s' failed: %s", t.query, ex)
        raise


async def monitor() -> None:
    """Runs every topic whose time has come (each topic has its own 'every N hours')."""
    await asyncio.sleep(60)
    while True:
        try:
            if api_key():
                STATUS["running"] = True
                now = db.utcnow()
                for t in await asyncio.to_thread(topics):
                    if not t.active:
                        continue
                    due = t.last_run is None or (now - t.last_run).total_seconds() >= max(1, t.every_hours) * 3600
                    if not due:
                        continue
                    try:
                        await asyncio.to_thread(run_topic, t)
                    except Exception as ex:
                        STATUS["last_error"] = str(ex)[:300]
                        if "quota" in str(ex).lower():
                            break
                    await asyncio.sleep(2)
                STATUS.update(last_run=db.utcnow(), running=False)
        except Exception:
            log.exception("Clip finder loop failed")
            STATUS["running"] = False
        await asyncio.sleep(600)   # check every 10 minutes which topics are due
