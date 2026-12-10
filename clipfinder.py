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
SEARCH_COST = 102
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
    raw_only: Mapped[int] = mapped_column(Integer, default=1)            # keep only clean, original clips
    owner: Mapped[str] = mapped_column(String(60), default="", index=True)  # member who typed it ('' = admin)
    platform: Mapped[str] = mapped_column(String(20), default="youtube")   # youtube | instagram (hashtag)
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
    raw: Mapped[int] = mapped_column(Integer, default=1)                 # looks like an original, not a compilation
    claimed_by: Mapped[str] = mapped_column(String(60), default="", index=True)   # website account that took it
    claimed_uid: Mapped[int] = mapped_column(BigInteger, default=0)
    claimed_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    platform: Mapped[str] = mapped_column(String(20), default="youtube", index=True)   # youtube | tiktok | instagram
    source_url: Mapped[str] = mapped_column(String(400), default="")     # the original link (TikTok/IG)
    approved: Mapped[int] = mapped_column(Integer, default=1)            # member submissions wait for the owner
    submitted_by: Mapped[str] = mapped_column(String(60), default="")

    @property
    def url(self) -> str:
        if self.source_url:
            return self.source_url
        return (f"https://www.youtube.com/shorts/{self.video_id}" if 0 < self.seconds <= 60
                else f"https://www.youtube.com/watch?v={self.video_id}")

    @property
    def platform_label(self) -> str:
        return {"tiktok": "TikTok", "instagram": "Instagram"}.get(self.platform or "", "YouTube")


_NEW_COLUMNS = {"raw": "INTEGER NOT NULL DEFAULT 1", "claimed_by": "VARCHAR(60) NOT NULL DEFAULT ''",
                "claimed_uid": "BIGINT NOT NULL DEFAULT 0", "claimed_at": "TIMESTAMP NULL",
                "platform": "VARCHAR(20) NOT NULL DEFAULT 'youtube'", "source_url": "VARCHAR(400) NOT NULL DEFAULT ''",
                "approved": "INTEGER NOT NULL DEFAULT 1", "submitted_by": "VARCHAR(60) NOT NULL DEFAULT ''"}
_TOPIC_COLUMNS = {"raw_only": "INTEGER NOT NULL DEFAULT 1", "owner": "VARCHAR(60) NOT NULL DEFAULT ''",
                  "platform": "VARCHAR(20) NOT NULL DEFAULT 'youtube'"}


def rescore_existing() -> int:
    """Re-check clips saved before the stricter raw check; ones that fail stop being offered."""
    if db.get_setting("clipfinder_rescored", "") == "2":
        return 0
    n = 0
    with db.Session.begin() as s:
        for c in s.scalars(select(FoundClip).where(FoundClip.raw == 1, FoundClip.claimed_by == "")):
            if not looks_raw(c.title, c.seconds):
                c.raw = 0
                n += 1
    db.set_setting("clipfinder_rescored", "2")
    return n


def ensure_columns() -> None:
    """Add columns that arrived after the tables were first created (create_all never alters tables)."""
    from sqlalchemy import inspect, text
    insp = inspect(db.engine)
    for table, cols in (("found_clips", _NEW_COLUMNS), ("clip_topics", _TOPIC_COLUMNS)):
        if table not in insp.get_table_names():
            continue
        have = {c["name"] for c in insp.get_columns(table)}
        with db.engine.begin() as conn:
            for name, sql in cols.items():
                if name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql}"))
    try:
        rescore_existing()
    except Exception:
        log.exception("Clip finder: rescoring old clips failed")


# Words that usually mean a reupload, compilation or already-edited video rather than a raw clip.
_USED_WORDS = re.compile(
    r"compil|best of|top\s*\d+|try not to laugh|ttntl|reaction|react|reupload|re-upload|mashup|meme|"
    r"\bedit\b|edits|edited|part\s*\d+|pt\.?\s*\d+|episode|ep\.?\s*\d+|funniest|funny moments|moments|"
    r"\d+\s*(hour|hr|minutes?|mins?)\b|you laugh you lose|ylyl|vines?\b|fails? of|of the (week|month|year)|"
    r"\bvs\.?\b|ranking|tier list|ai\b|animation|animated|cartoon|asmr|music|song|remix|slowed|sped up|"
    r"phonk|lyrics?|tiktok|instagram|reels?|#\w*(compilation|edit|meme|viral|fyp|foryou)",
    re.IGNORECASE)
# Things people write when they upload their own footage.
_OWN_WORDS = re.compile(
    r"\b(my|our|mine)\b|caught on (camera|cam|video)|ring (camera|doorbell)|doorbell|dashcam|dash cam|"
    r"security (camera|cam)|cctv|trail cam|baby monitor|home video|unedited|raw footage|original video|"
    r"\b(img|vid|mov|mvi|dsc|pxl)[_\-\s]?\d{3,}", re.IGNORECASE)
_CAMERA_FILE = re.compile(r"^\s*(img|vid|mov|mvi|dsc|pxl|gopr|dji)[_\-\s]?\d{3,}", re.IGNORECASE)


def raw_score(title: str, seconds: int, description: str = "", channel_videos: int = 0,
              channel_subs: int = 0, tags: int = 0) -> int:
    """0-100: how likely this is an original, unedited clip (not a compilation, edit or reupload).
    It's a best guess from the title, length, description and the uploading channel."""
    t = title or ""
    if not (0 < seconds <= 180) or _USED_WORDS.search(t):
        return 0
    score = 40
    score += 15 if seconds <= 60 else 5
    if _CAMERA_FILE.search(t):
        score += 35                         # untouched camera file name: almost always raw
    if _OWN_WORDS.search(t) or _OWN_WORDS.search((description or "")[:300]):
        score += 20
    hashtags = len(re.findall(r"#\w+", t + " " + (description or "")[:500]))
    score -= min(30, max(0, hashtags - 2) * 6)          # hashtag spam = repost channels
    if re.search(r"[\U0001F300-\U0001FAFF]{2,}", t) or sum(ch.isupper() for ch in t) > max(12, len(t) * 0.6):
        score -= 15                         # clickbait styling is typical of edit/repost channels
    if re.search(r"(credit|cr:|via @|source:|dm for removal|all rights|copyright)", (description or ""), re.IGNORECASE):
        score -= 30                         # reposting someone else's clip
    if channel_videos:
        if channel_videos <= 50:
            score += 15                     # ordinary people upload a few videos
        elif channel_videos >= 400:
            score -= 25                     # high-volume channels are usually compilers/reposters
    if channel_subs >= 500000:
        score -= 15
    if tags > 25:
        score -= 10
    return max(0, min(100, score))


RAW_MIN_SCORE = int(os.getenv("CLIPFINDER_RAW_SCORE", "60"))


def looks_raw(title: str, seconds: int) -> bool:
    return raw_score(title, seconds) >= RAW_MIN_SCORE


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
          limit: int = 300, state: str = "", member: str = "", platform: str = "") -> list:
    """state: '' all, 'free' not taken yet, 'taken' already used. member: only that account's clips."""
    with db.Session() as s:
        stmt = select(FoundClip).where(FoundClip.hidden == 0)
        if state == "free":
            stmt = stmt.where(FoundClip.claimed_by == "")
        elif state == "taken":
            stmt = stmt.where(FoundClip.claimed_by != "")
        if platform:
            stmt = stmt.where(FoundClip.platform == platform)
        if member:
            stmt = stmt.where(FoundClip.claimed_by == member)
        if state == "free":
            stmt = stmt.where(FoundClip.raw == 1, FoundClip.approved == 1)   # passed the raw check / owner approved
        elif state == "review":
            stmt = stmt.where(FoundClip.approved == 0)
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
        order = {"views": FoundClip.views.desc(), "published": FoundClip.published_at.desc(),
                 "claimed": FoundClip.claimed_at.desc()}.get(sort, FoundClip.found_at.desc())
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


def _save(items: list, tag: str, topic: str, raw_only: bool = False) -> int:
    """Insert videos not seen before (hidden ones stay hidden). Returns how many were new."""
    for i in items:
        i["raw"] = 1 if int(i.pop("raw_score", raw_score(i["title"], i["seconds"]))) >= RAW_MIN_SCORE else 0
    if raw_only:
        items = [i for i in items if i["raw"]]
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
           limit: int = 25, raw_only: bool = False) -> list:
    """One YouTube search plus a details lookup. Returns video dicts ready to save."""
    if not api_key():
        raise RuntimeError("No YOUTUBE_API_KEY set on Render")
    if units_used() + SEARCH_COST > DAILY_UNIT_LIMIT:
        raise RuntimeError("Today's free YouTube quota is used up; it resets at 8 AM (Philippine time)")
    q = query[:200]
    if raw_only:   # ask YouTube itself to leave out the usual edited/reposted videos
        q += " -compilation -edit -meme -reaction -funniest -\"try not to laugh\""
        limit = 50     # more candidates, because many get filtered out
    p = {"part": "snippet", "type": "video", "q": q, "maxResults": max(1, min(50, limit)),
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
    ch_ids = sorted({v.get("snippet", {}).get("channelId", "") for v in det.get("items", [])} - {""})
    ch_stats = {}
    if ch_ids:
        _spend(1)
        for c in _get("channels", {"part": "statistics", "id": ",".join(ch_ids[:50])}).get("items", []):
            st = c.get("statistics", {})
            ch_stats[c["id"]] = (int(st.get("videoCount", 0) or 0), int(st.get("subscriberCount", 0) or 0))
    out = []
    for v in det.get("items", []):
        sn, st, cd = v.get("snippet", {}), v.get("statistics", {}), v.get("contentDetails", {})
        thumbs = sn.get("thumbnails", {})
        thumb = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
        out.append({"video_id": v["id"], "title": sn.get("title", "")[:300], "channel": sn.get("channelTitle", "")[:200],
                    "channel_id": sn.get("channelId", "")[:40], "views": int(st.get("viewCount", 0) or 0),
                    "likes": int(st.get("likeCount", 0) or 0), "seconds": _seconds(cd.get("duration", "")),
                    "published_at": _parse_time(sn.get("publishedAt", "")), "thumb": thumb[:300],
                    "license": (v.get("status", {}).get("license") or "youtube")[:30],
                    "raw_score": raw_score(sn.get("title", ""), _seconds(cd.get("duration", "")), sn.get("description", ""),
                                           *ch_stats.get(sn.get("channelId", ""), (0, 0)), len(sn.get("tags") or []))})
    return out


def run_topic(t: ClipTopic) -> int:
    """Search one topic now and save what's new. Returns the number of new videos."""
    try:
        if getattr(t, "platform", "youtube") == "instagram":
            items = ig_hashtag_search(t.query, t.days)
            new = _save(items, t.tag or t.query[:60], t.query, bool(getattr(t, "raw_only", 1)))
            update_topic(t.id, last_run=db.utcnow(), last_error="", found=(t.found or 0) + new)
            return new
        items = search(t.query, t.length, t.order, t.days, bool(t.cc_only),
                       raw_only=bool(getattr(t, "raw_only", 1)))
        new = _save(items, t.tag or t.query[:60], t.query, bool(getattr(t, "raw_only", 1)))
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
            if api_key() or ig_ready():
                STATUS["running"] = True
                now = db.utcnow()
                for t in await asyncio.to_thread(topics):
                    if not t.active:
                        continue
                    if (getattr(t, "platform", "youtube") == "instagram" and not ig_ready()) or \
                            (getattr(t, "platform", "youtube") != "instagram" and not api_key()):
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


# ---------------- members take clips ----------------

def claim(cid: int, username: str, uid: int):
    """Give one free clip to a member. Returns (clip, '') or (None, reason). A clip goes to one person only."""
    with db.Session.begin() as s:
        c = s.get(FoundClip, cid, with_for_update=True) if not db.IS_SQLITE else s.get(FoundClip, cid)
        if c is None or c.hidden:
            return None, "That clip was removed."
        if c.claimed_by:
            return None, "Someone already took that clip. Pick another one."
        c.claimed_by, c.claimed_uid, c.claimed_at = username[:60], uid or 0, db.utcnow()
        s.flush()
        s.expunge(c)
        return c, ""


def claimed_count() -> int:
    with db.Session() as s:
        return int(s.scalar(select(func.count()).select_from(FoundClip).where(FoundClip.claimed_by != "")) or 0)


def claimed_last_hour() -> int:
    since = db.utcnow() - dt.timedelta(hours=1)
    with db.Session() as s:
        return int(s.scalar(select(func.count()).select_from(FoundClip).where(FoundClip.claimed_at >= since)) or 0)


def member_clip_count(username: str) -> int:
    with db.Session() as s:
        return int(s.scalar(select(func.count()).select_from(FoundClip).where(FoundClip.claimed_by == username)) or 0)


def taken_today(username: str) -> int:
    since = db.utcnow() - dt.timedelta(hours=24)
    with db.Session() as s:
        return int(s.scalar(select(func.count()).select_from(FoundClip).where(
            FoundClip.claimed_by == username, FoundClip.claimed_at >= since)) or 0)


def fmt_len(seconds: int) -> str:
    return f"{seconds // 60}m {seconds % 60}s" if seconds >= 60 else f"{seconds}s"


async def post_claim_log(clip, username: str, uid: int, number: int, member_no: int) -> None:
    """Live logcat in the channel the admin picked: who took which clip, with timestamps."""
    import discord
    import discord_bot
    cid = int(db.get_setting("clipfinder_log_channel", "") or 0)
    b = discord_bot.bot
    if not cid or not b.is_ready():
        return
    ch = b.get_channel(cid)
    if ch is None:
        try:
            ch = await b.fetch_channel(cid)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return
    found = int(clip.found_at.replace(tzinfo=dt.timezone.utc).timestamp()) if clip.found_at else 0
    taken = int(clip.claimed_at.replace(tzinfo=dt.timezone.utc).timestamp()) if clip.claimed_at else 0
    kind = "Short" if 0 < clip.seconds <= 60 else "Video"
    e = discord.Embed(
        title=f"\U0001f4e5 {clip.title[:200]}", url=clip.url, color=0x2FA37C,
        description=(f"**{username}** picked this clip" + (f" (<@{uid}>)" if uid else "") +
                     (f" <t:{taken}:R>." if taken else ".") + " It's theirs now and hidden from other members."))
    e.add_field(name="Details", value=f"{kind} \u2022 {fmt_len(clip.seconds)} \u2022 {clip.views:,} views", inline=True)
    e.add_field(name="Topic", value=clip.tag or "\u2014", inline=True)
    e.add_field(name="Channel", value=clip.channel[:100] or "\u2014", inline=True)
    e.add_field(name="Timeline", value=(f"Found <t:{found}:f>\n" if found else "") + (f"Picked <t:{taken}:f>" if taken else ""),
                inline=False)
    e.add_field(name="Counts", value=f"Picked in the last hour: {await asyncio.to_thread(claimed_last_hour)}\n"
                                     f"All clips picked: {number:,}\n{username}'s clips: {member_no}", inline=False)
    if clip.thumb:
        e.set_thumbnail(url=clip.thumb)
    e.set_footer(text="$yndicate clip log \u2022 Owner: David")
    try:
        await ch.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.HTTPException):
        log.warning("Clip finder: could not post the claim log in %s", cid)



# ---------------- access: the owner decides who may use the clip finder ----------------

class ClipAccess(db.Base):
    """One member's access to Raw clips. The owner creates it for a Discord user ID; the member
    redeems the key on the website, which unlocks the page and gives them the Discord role."""
    __tablename__ = "clip_access"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    discord_user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    key_hash: Mapped[str] = mapped_column(String(64), default="")
    note: Mapped[str] = mapped_column(String(100), default="")
    username: Mapped[str] = mapped_column(String(60), default="")      # website account that redeemed it
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)
    redeemed_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    role_note: Mapped[str] = mapped_column(String(200), default="")
    revoked: Mapped[int] = mapped_column(Integer, default=0)


def _key_hash(key: str) -> str:
    import hashlib
    import hmac
    norm = "".join(ch for ch in (key or "").upper() if ch.isalnum())
    secret = (os.getenv("SECRET_KEY") or "clip-access").encode()
    return hmac.new(secret, ("clip:" + norm).encode(), hashlib.sha256).hexdigest()


def new_key() -> str:
    import secrets
    abc = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "CLIP-" + "".join(secrets.choice(abc) for _ in range(4)) + "-" + "".join(secrets.choice(abc) for _ in range(4))


def grant(uid: int, note: str = "") -> str:
    """Create (or replace) a waiting key for this Discord user. Returns the key (shown once)."""
    key = new_key()
    with db.Session.begin() as s:
        for old in s.scalars(select(ClipAccess).where(ClipAccess.discord_user_id == uid, ClipAccess.redeemed_at.is_(None),
                                                      ClipAccess.revoked == 0)):
            old.revoked = 1
        s.add(ClipAccess(discord_user_id=uid, key_hash=_key_hash(key), note=note[:100]))
    return key


def access_list() -> list:
    with db.Session() as s:
        return _detach(s, list(s.scalars(select(ClipAccess).where(ClipAccess.revoked == 0)
                                         .order_by(ClipAccess.created_at.desc()))))


def has_access(uid: int) -> bool:
    if not uid:
        return False
    with db.Session() as s:
        return s.scalar(select(ClipAccess.id).where(ClipAccess.discord_user_id == uid, ClipAccess.revoked == 0,
                                                    ClipAccess.redeemed_at.is_not(None)).limit(1)) is not None


def redeem(uid: int, key: str, username: str):
    """Returns (row, '') or (None, reason). The key only works for the Discord ID it was made for."""
    with db.Session.begin() as s:
        row = s.scalar(select(ClipAccess).where(ClipAccess.discord_user_id == uid, ClipAccess.revoked == 0,
                                                ClipAccess.key_hash == _key_hash(key)))
        if row is None:
            return None, "That key isn't valid for your account. Check it, or ask the owner for a new one."
        if row.redeemed_at:
            return None, "This key was already used."
        row.redeemed_at, row.username = db.utcnow(), username[:60]
        s.flush()
        s.expunge(row)
        return row, ""


def revoke(aid: int):
    with db.Session.begin() as s:
        row = s.get(ClipAccess, aid)
        if row:
            row.revoked = 1
            s.flush()
            s.expunge(row)
        return row


def set_role_note(aid: int, note: str) -> None:
    with db.Session.begin() as s:
        row = s.get(ClipAccess, aid)
        if row:
            row.role_note = note[:200]


async def set_role(uid: int, give: bool) -> str:
    """Give or remove the clip-finder role in the configured server. Returns a short result."""
    import discord
    import discord_bot
    gid = int(db.get_setting("clipfinder_role_guild", "") or 0)
    rid = int(db.get_setting("clipfinder_role", "") or 0)
    b = discord_bot.bot
    if not (gid and rid):
        return "no role set"
    if not b.is_ready():
        return "bot offline"
    g = b.get_guild(gid)
    role = g.get_role(rid) if g else None
    if role is None:
        return "role not found"
    m = g.get_member(uid)
    if m is None:
        try:
            m = await g.fetch_member(uid)
        except (discord.NotFound, discord.HTTPException):
            return "not in the server"
    try:
        if give:
            await m.add_roles(role, reason="Clip finder access redeemed")
        else:
            await m.remove_roles(role, reason="Clip finder access removed")
        return f"role {'given' if give else 'removed'}"
    except discord.Forbidden:
        return "bot can't manage that role (move the bot's role above it)"
    except discord.HTTPException as ex:
        return f"Discord error {ex.status}"



# ---------------- members type their own searches ----------------

def member_topics(username: str) -> list:
    with db.Session() as s:
        return _detach(s, list(s.scalars(select(ClipTopic).where(ClipTopic.owner == username)
                                         .order_by(ClipTopic.created_at.desc()))))


def member_searches_today(username: str) -> int:
    since = db.utcnow() - dt.timedelta(hours=24)
    with db.Session() as s:
        return int(s.scalar(select(func.count()).select_from(ClipTopic).where(
            ClipTopic.owner == username, ClipTopic.created_at >= since)) or 0)


def add_member_topic(username: str, query: str, length: str = "short") -> ClipTopic:
    with db.Session.begin() as s:
        t = ClipTopic(query=query[:200], tag=query[:60], length=length if length in ("any", "short", "medium") else "short",
                      order="viewCount", days=30, cc_only=0, every_hours=24, raw_only=1, owner=username[:60])
        s.add(t)
        s.flush()
        s.expunge(t)
        return t


def delete_member_topic(tid: int, username: str) -> bool:
    with db.Session.begin() as s:
        t = s.get(ClipTopic, tid)
        if t and t.owner == username:
            s.delete(t)
            return True
        return False



# ---------------- links from TikTok, Instagram and YouTube ----------------

_TT = re.compile(r"https?://(?:www\.|m\.|vm\.|vt\.)?tiktok\.com/[^\s]+", re.I)
_IG = re.compile(r"https?://(?:www\.)?instagram\.com/(?:reel|reels|p|tv)/([A-Za-z0-9_-]{5,})", re.I)
_YT = re.compile(r"(?:youtube\.com/(?:watch\?v=|shorts/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})", re.I)


def parse_link(link: str):
    """(platform, key, clean_url) or (None, reason, '')."""
    link = (link or "").strip()
    m = _YT.search(link)
    if m:
        return "youtube", m.group(1), f"https://www.youtube.com/watch?v={m.group(1)}"
    m = _IG.search(link)
    if m:
        return "instagram", m.group(1), f"https://www.instagram.com/reel/{m.group(1)}/"
    m = _TT.search(link)
    if m:
        url = m.group(0).split("?")[0].rstrip("/")
        vid = re.search(r"/video/(\d{8,25})", url)
        return "tiktok", (vid.group(1) if vid else url), url
    return None, "Paste a TikTok, Instagram (reel) or YouTube link.", ""


def _short_id(platform: str, key: str) -> str:
    import hashlib
    if platform == "youtube":
        return key[:20]
    return (platform[:2] + hashlib.sha1(key.encode()).hexdigest())[:20]


def _tiktok_oembed(url: str) -> dict:
    """TikTok's public oEmbed: title, author and thumbnail for a video link (no scraping)."""
    try:
        req = urllib.request.Request("https://www.tiktok.com/oembed?url=" + urllib.parse.quote(url, safe=""),
                                     headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=12) as r:
            d = json.loads(r.read().decode())
        return {"title": (d.get("title") or "")[:300], "channel": (d.get("author_name") or "")[:200],
                "thumb": (d.get("thumbnail_url") or "")[:300]}
    except Exception:
        return {}


def submit_link(link: str, tag: str, by: str, approved: bool):
    """Add a clip from a link. Returns (clip, '') or (None, reason)."""
    platform, key, url = parse_link(link)
    if platform is None:
        return None, key
    vid = _short_id(platform, key)
    with db.Session() as s:
        if s.scalar(select(FoundClip.id).where(FoundClip.video_id == vid)) is not None:
            return None, "That clip is already in Raw clips."
    meta = {"title": "", "channel": "", "thumb": "", "seconds": 0, "views": 0, "published_at": None}
    if platform == "youtube" and api_key():
        try:
            d = _get("videos", {"part": "snippet,statistics,contentDetails", "id": key}).get("items", [])
            _spend(1)
            if d:
                sn, st, cd = d[0]["snippet"], d[0].get("statistics", {}), d[0].get("contentDetails", {})
                th = sn.get("thumbnails", {})
                meta.update(title=sn.get("title", "")[:300], channel=sn.get("channelTitle", "")[:200],
                            thumb=(th.get("high") or th.get("default") or {}).get("url", "")[:300],
                            seconds=_seconds(cd.get("duration", "")), views=int(st.get("viewCount", 0) or 0),
                            published_at=_parse_time(sn.get("publishedAt", "")))
        except Exception:
            pass
    elif platform == "tiktok":
        meta.update(_tiktok_oembed(url))
    if not meta["title"]:
        meta["title"] = f"{ {'tiktok': 'TikTok', 'instagram': 'Instagram'}.get(platform, 'YouTube') } clip"
    with db.Session.begin() as s:
        c = FoundClip(video_id=vid, platform=platform, source_url="" if platform == "youtube" else url,
                      title=meta["title"], channel=meta["channel"], thumb=meta["thumb"], seconds=meta["seconds"],
                      views=meta["views"], published_at=meta["published_at"], tag=(tag or "")[:60],
                      topic="submitted", raw=1, approved=1 if approved else 0, submitted_by=(by or "")[:60])
        s.add(c)
        s.flush()
        s.expunge(c)
        return c, ""


def review_count() -> int:
    with db.Session() as s:
        return int(s.scalar(select(func.count()).select_from(FoundClip).where(
            FoundClip.approved == 0, FoundClip.hidden == 0)) or 0)


# ---------------- Instagram hashtag search (official Graph API) ----------------
# Needs an Instagram Business/Creator account linked to a Facebook Page, a Meta app with the
# "Instagram Public Content Access" feature approved, and:
#   IG_USER_ID       the Instagram business account ID
#   IG_ACCESS_TOKEN  a long-lived token for that account
# Meta allows 30 different hashtags per 7 days per account.

IG_API = "https://graph.facebook.com/v21.0"


def ig_ready() -> bool:
    return bool(os.getenv("IG_USER_ID", "").strip() and os.getenv("IG_ACCESS_TOKEN", "").strip())


def _ig_get(path: str, params: dict) -> dict:
    params = dict(params, access_token=os.getenv("IG_ACCESS_TOKEN", "").strip())
    req = urllib.request.Request(f"{IG_API}/{path}?{urllib.parse.urlencode(params)}")
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        raise RuntimeError(f"Instagram API HTTP {e.code}: {msg[:200]}") from None


def ig_hashtags_this_week() -> list:
    raw = db.get_setting("ig_hashtags_used", "")
    try:
        items = json.loads(raw) if raw else []
    except ValueError:
        items = []
    week = dt.datetime.now(dt.timezone.utc).timestamp() - 7 * 86400
    return [x for x in items if x[1] >= week]


def ig_hashtag_search(tag: str, days: int = 30) -> list:
    """Recent Instagram videos (reels) for one hashtag, ready to save."""
    if not ig_ready():
        raise RuntimeError("Instagram isn't connected yet (IG_USER_ID and IG_ACCESS_TOKEN on Render)")
    h = re.sub(r"[^A-Za-z0-9_]", "", (tag or "").lstrip("#")).lower()
    if not h:
        raise RuntimeError("Use a single hashtag word, like catvideo")
    used = ig_hashtags_this_week()
    names = {x[0] for x in used}
    if h not in names and len(names) >= 30:
        raise RuntimeError("Instagram allows 30 different hashtags per 7 days; that limit is reached")
    uid = os.getenv("IG_USER_ID", "").strip()
    found = _ig_get("ig_hashtag_search", {"user_id": uid, "q": h}).get("data", [])
    if not found:
        return []
    if h not in names:
        used.append([h, dt.datetime.now(dt.timezone.utc).timestamp()])
        db.set_setting("ig_hashtags_used", json.dumps(used))
    media = _ig_get(f"{found[0]['id']}/recent_media", {
        "user_id": uid, "limit": 50,
        "fields": "id,media_type,permalink,caption,timestamp,like_count,comments_count"}).get("data", [])
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days or 3650)
    out = []
    for m in media:
        if m.get("media_type") != "VIDEO" or not m.get("permalink"):
            continue
        when = _parse_time(m.get("timestamp", ""))
        if when and when.replace(tzinfo=dt.timezone.utc) < since:
            continue
        caption = (m.get("caption") or "").strip()
        title = (caption.split("\n")[0] or "Instagram reel")[:300]
        p, key, url = parse_link(m["permalink"])
        if p != "instagram":
            continue
        out.append({"video_id": _short_id("instagram", key), "platform": "instagram", "source_url": url,
                    "title": title, "channel": "", "channel_id": "", "views": 0, "likes": int(m.get("like_count", 0) or 0),
                    "seconds": 0, "published_at": when, "thumb": "", "license": "instagram",
                    # Instagram doesn't give the length or uploader; judge by the caption only, and
                    # treat it as short (reels are short) so the raw check can run.
                    "raw_score": raw_score(title, 30, caption)})
    return out
