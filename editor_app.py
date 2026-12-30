"""Devinity Editors: a separate website for clip editors / posters.

Lives at /editors on the main website's address (Caddy sends /editors here), as its own program from this same repo
(the "editors" service in deploy/docker-compose.yml), so it has its own accounts and can't slow the website down:
    uvicorn editor_app:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips="*"
    Environment: DATABASE_URL, SECRET_KEY, ADMIN_PASSWORD, the same values as the main website.

People apply on the login page, the owner approves them, then they see raw clips, send the link of every
post (Instagram, TikTok, YouTube), and see views, earnings this month and the standings.
The owner's side is /editors/owner (same password as the admin dashboard).

Money: this site only counts. It never sends, holds or asks for money. "Paid" is a note the owner writes.
Views: YouTube is read from the official API. TikTok and Instagram give no public view count, so the
editor types the number and it counts only after the owner confirms it.
"""
import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

from sqlalchemy import BigInteger, Date, DateTime, Integer, String, Text, UniqueConstraint, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from markupsafe import Markup

import bridge
import clipfinder
import gdrive
import db
import gateway

log = logging.getLogger("editors")
SECRET_KEY = os.getenv("SECRET_KEY", "") or secrets.token_hex(32)
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
SITE = os.getenv("EDITOR_SITE_NAME", "Devinity Editors")
PUBLIC_URL = os.getenv("PUBLIC_URL", "").strip().rstrip("/")
B = "/editors"          # every page is under this path
TZ = ZoneInfo(os.getenv("DISPLAY_TZ", "Asia/Manila"))
MIN_AGE = 18
OWNER_IDS = sorted(gateway.DEFAULT_OWNER_IDS |
                   {int(x) for x in re.findall(r"\d{15,22}", os.getenv("OWNER_IDS", ""))})
PLATFORMS = {"instagram": "Instagram", "tiktok": "TikTok", "youtube": "YouTube"}
WACC = "whop"          # EdLogin.platform of a Whop account; its name is the email
PASSED = "passed"      # EdAccount.code of a page the owner already looked at in the application
MAX_VIEWS = 5_000_000_000
FILES = os.getenv("EDITOR_FILES", "data_editors")      # analytics recordings; kept 30 days
FACE_DRIVE_FOLDER = "1szrAQ_JEE_KUWG_-EFnWRO8v1ywCA1Cx"  # Dave's Drive folder for live Face ID captures (Settings can change it)
FILE_MAX = 100 * 1024 * 1024
TYPES = {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm", "jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
TAKE_MAX = 10          # raw clips one editor can hold without a post yet


# ---------------- tables (new ones only; created by create_all) ----------------
class Editor(db.Base):
    __tablename__ = "ed_users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    full_name: Mapped[str] = mapped_column(String(80), default="")
    born: Mapped[dt.date] = mapped_column(Date)
    country: Mapped[str] = mapped_column(String(60), default="")
    discord: Mapped[str] = mapped_column(String(60), default="")
    instagram: Mapped[str] = mapped_column(String(60), default="")
    tiktok: Mapped[str] = mapped_column(String(60), default="")
    youtube: Mapped[str] = mapped_column(String(60), default="")
    about: Mapped[str] = mapped_column(String(600), default="")
    # the gateway: the Discord account (proved with a Discord login; it can never be changed) and where they came from
    dc_id: Mapped[str | None] = mapped_column(String(22), unique=True, nullable=True, default=None)
    dc_pic: Mapped[str] = mapped_column(String(300), default="")
    dc_joined: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    ip: Mapped[str] = mapped_column(String(64), default="")
    place: Mapped[str] = mapped_column(String(300), default="")
    isp: Mapped[str] = mapped_column(String(200), default="")
    device: Mapped[str] = mapped_column(String(200), default="")
    dev: Mapped[str] = mapped_column(String(64), default="", index=True)
    hwid: Mapped[str] = mapped_column(String(64), default="")
    whop_name: Mapped[str] = mapped_column(String(60), default="")
    whop_id: Mapped[str | None] = mapped_column(String(60), unique=True, nullable=True, default=None)   # set only by Whop sign-in
    whop_mode: Mapped[str] = mapped_column(String(12), default="")   # poster choice: "personal" (own Whop, pays owner) or "owner" (owner-given Whop)
    owner_poster: Mapped[int] = mapped_column(Integer, default=0)    # 1 = the owner/admin profile: can pick + post clips, 100% owner, Face ID exempt
    shots: Mapped[str] = mapped_column(String(200), default="")     # files in FILES: how their theme page is doing, sent with the application
    # Face ID verification: one LIVE camera capture (face + valid ID), owner-checked
    id_type: Mapped[str] = mapped_column(String(40), default="")
    id_files: Mapped[str] = mapped_column(String(200), default="")
    id_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    id_flags: Mapped[str] = mapped_column(String(600), default="")
    id_status: Mapped[str] = mapped_column(String(12), default="")
    id_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    id_drive: Mapped[str] = mapped_column(String(200), default="")
    split: Mapped[int] = mapped_column(Integer, default=-1)         # the editor's share in % they agreed to; asked again when it changes
    split_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    gcash: Mapped[str] = mapped_column(String(11), default="")      # where the owner sends the pay; only the owner and the editor see it
    gcash_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    pages: Mapped[str] = mapped_column(String(400), default="")     # "tiktok:funnyph instagram:funny.ph": where the owner wants the posts
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)   # pending approved rejected paused
    late: Mapped[str] = mapped_column(String(200), default="")     # why the 24-hour rule paused them; "" = it didn't
    missed: Mapped[int] = mapped_column(Integer, default=0)        # clips taken whose time ran out without a link
    let_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)     # the owner let them back in: the 24 hours start again
    rate: Mapped[int] = mapped_column(Integer, default=0)      # cents per 1,000 views; 0 = the site's rate
    ver: Mapped[int] = mapped_column(Integer, default=0)       # goes up to log every device out
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)
    last_login_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)

    @property
    def age(self) -> int:
        return age_of(self.born)


class EdClip(db.Base):
    __tablename__ = "ed_clips"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    url: Mapped[str] = mapped_column(String(600))
    thumb: Mapped[str] = mapped_column(String(400), default="")
    note: Mapped[str] = mapped_column(String(400), default="")
    kind: Mapped[str] = mapped_column(String(40), default="", index=True)     # "Funny", "Podcast"...: the owner's own words
    camp: Mapped[str] = mapped_column(String(80), default="")      # the campaign it is for, as the owner names it
    ig: Mapped[str] = mapped_column(Text, default="")      # ready descriptions; an empty one uses the first that is filled in
    tt: Mapped[str] = mapped_column(Text, default="")
    yt: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[str] = mapped_column(String(400), default="")
    hd: Mapped[str] = mapped_column(String(24), default="")        # what the file really is, "1080x1920@60"; "" = not looked at yet, "-" = can't be read
    file: Mapped[str] = mapped_column(String(200), default="")     # owner-uploaded video file name in FILES (private, never a public link)
    plats: Mapped[str] = mapped_column(String(60), default="tiktok,instagram,youtube")   # allowed platforms
    theme: Mapped[int] = mapped_column(Integer, default=1)         # 1 = theme page posters may post it
    drive: Mapped[str] = mapped_column(String(200), default="")    # Drive copy file id, or "pending"
    taken_by: Mapped[int] = mapped_column(Integer, default=0, index=True)     # 0 = free for everyone, -1 = its time ran out
    taken_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class EdPost(db.Base):
    __tablename__ = "ed_posts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    clip_id: Mapped[int] = mapped_column(Integer, default=0)
    camp: Mapped[str] = mapped_column(String(80), default="")      # its clip's campaign, kept when the clip is removed
    platform: Mapped[str] = mapped_column(String(12))
    key: Mapped[str] = mapped_column(String(80), unique=True)      # one post can be sent only once, by anyone
    url: Mapped[str] = mapped_column(String(600))
    title: Mapped[str] = mapped_column(String(300), default="")
    channel: Mapped[str] = mapped_column(String(200), default="")
    handle: Mapped[str] = mapped_column(String(60), default="")    # the account it was posted on, when the link tells (never for Instagram)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)   # pending approved rejected
    reason: Mapped[str] = mapped_column(String(200), default="")
    views: Mapped[int] = mapped_column(BigInteger, default=0)      # confirmed: these count
    said: Mapped[int] = mapped_column(BigInteger, default=0)       # typed by the editor (or read from YouTube), not counted yet
    rate: Mapped[int] = mapped_column(Integer, default=0)          # cents per 1,000 views, fixed when approved
    proof: Mapped[str] = mapped_column(String(600), default="")   # analytics of this video: a file name in FILES, or an https link
    proof_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    proof_new: Mapped[int] = mapped_column(Integer, default=0)    # 1 = the owner hasn't looked yet
    tier_said: Mapped[int] = mapped_column(Integer, default=-1)   # % of viewers in Tier 1 countries, as the editor counted
    tier: Mapped[int] = mapped_column(Integer, default=-1)        # the same, confirmed by the owner
    whop_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)   # confirmed submitted on Whop
    auto_state: Mapped[str] = mapped_column(String(20), default="")   # queued sending waiting failed done
    auto_err: Mapped[str] = mapped_column(String(300), default="")
    auto_tries: Mapped[int] = mapped_column(Integer, default=0)
    auto_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    checked_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    confirmed_views: Mapped[int] = mapped_column(BigInteger, default=-1)   # views the owner pressed Confirm views on; -1 = never confirmed
    confirmed_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    freed: Mapped[int] = mapped_column(BigInteger, default=0)      # cents of this post whose money reached the owner: only these can be asked for
    sent: Mapped[int] = mapped_column(BigInteger, default=0)       # cents of this post that were in the owner's last cash-out
    said_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)     # somebody typed the views, 0 too
    warned: Mapped[int] = mapped_column(Integer, default=0)        # 1 = told on Discord that the 24 hours are running out
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class EdViews(db.Base):
    """Views a post won in one month, so a clip that keeps going next month is counted in the right month."""
    __tablename__ = "ed_views"
    __table_args__ = (UniqueConstraint("post_id", "month"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    month: Mapped[str] = mapped_column(String(7), index=True)
    views: Mapped[int] = mapped_column(BigInteger, default=0)


class EdDay(db.Base):
    """The same views by day (counted since Dec 25, 2026)."""
    __tablename__ = "ed_days"
    __table_args__ = (UniqueConstraint("post_id", "day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    day: Mapped[str] = mapped_column(String(10), index=True)
    views: Mapped[int] = mapped_column(BigInteger, default=0)


class EdStep(db.Base):
    """The progress of a video: its views on each day, typed by the editor or read from YouTube. Not what is paid."""
    __tablename__ = "ed_steps"
    __table_args__ = (UniqueConstraint("post_id", "day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    day: Mapped[str] = mapped_column(String(10))
    views: Mapped[int] = mapped_column(BigInteger, default=0)
    at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class EdLogin(db.Base):
    """An account of the owner with its login, encrypted: a Whop account to submit on, or a page (TikTok, Instagram, YouTube).
    One editor gets it, once."""
    __tablename__ = "ed_logins"
    __table_args__ = (UniqueConstraint("platform", "name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(12))
    name: Mapped[str] = mapped_column(String(60))
    login: Mapped[str] = mapped_column(Text, default="")           # encrypted email or username
    secret: Mapped[str] = mapped_column(Text, default="")          # encrypted password
    state: Mapped[str] = mapped_column(String(8), default="free", index=True)     # free, used, old (somebody saw the password: needs a new one)
    user_id: Mapped[int] = mapped_column(Integer, default=0, index=True)
    who: Mapped[str] = mapped_column(String(30), default="")       # the last editor, kept after they are gone
    given_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    seen_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)     # the editor opened the login
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class EdPay(db.Base):
    __tablename__ = "ed_pay"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    cents: Mapped[int] = mapped_column(BigInteger)
    note: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class EdAsk(db.Base):
    """An editor asks for their earnings. The site moves no money: the owner sends it on GCash and marks it here."""
    __tablename__ = "ed_asks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    cents: Mapped[int] = mapped_column(BigInteger)
    gcash: Mapped[str] = mapped_column(String(11))         # the number at that moment
    status: Mapped[str] = mapped_column(String(8), default="new", index=True)       # new, sent, no, back (taken back by the editor)
    one: Mapped[int | None] = mapped_column(Integer, unique=True, nullable=True)     # the editor's id while it is open: only one open request each
    note: Mapped[str] = mapped_column(String(120), default="")      # GCash reference, or why not
    pay_id: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)
    done_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)


class EdAccount(db.Base):
    """A TikTok, Instagram or YouTube page of an editor. With "give" the editor links it on the Whop account they were given.
    Without it the owner links it on his own Whop: he gets a code there and the editor puts it in the bio."""
    __tablename__ = "ed_accounts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    platform: Mapped[str] = mapped_column(String(12))
    name: Mapped[str] = mapped_column(String(60))
    code: Mapped[str] = mapped_column(String(80), default="")      # from the owner's Whop / Content Rewards profile
    theme: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(8), default="ask", index=True)     # ask (the owner gets the code), new (code not placed yet), check (the owner looks), seen (code found on YouTube, the owner looks at the page), ok
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


MAX_ACCOUNTS = 10
TABLES = [t.__table__ for t in (Editor, EdClip, EdPost, EdViews, EdPay, EdAccount, EdAsk, EdDay, EdLogin, EdStep)]


def make_tables() -> None:
    db.safe_create_all(tables=TABLES)
    from sqlalchemy import inspect, text
    for table, col, kind in (("ed_users", "late", "VARCHAR(200) NOT NULL DEFAULT ''"), ("ed_users", "missed", "INTEGER NOT NULL DEFAULT 0"), ("ed_users", "let_at", "TIMESTAMP NULL"),
                             ("ed_posts", "freed", "BIGINT NOT NULL DEFAULT 0"), ("ed_posts", "warned", "INTEGER NOT NULL DEFAULT 0"), ("ed_posts", "sent", "BIGINT NOT NULL DEFAULT 0"), ("ed_posts", "said_at", "TIMESTAMP NULL"), ("ed_clips", "camp", "VARCHAR(80) NOT NULL DEFAULT ''"), ("ed_posts", "camp", "VARCHAR(80) NOT NULL DEFAULT ''"), ("ed_clips", "hd", "VARCHAR(24) NOT NULL DEFAULT ''"), ("ed_clips", "kind", "VARCHAR(40) NOT NULL DEFAULT ''"), ("ed_clips", "ig", "TEXT NOT NULL DEFAULT ''"),
                             ("ed_clips", "tt", "TEXT NOT NULL DEFAULT ''"), ("ed_clips", "yt", "TEXT NOT NULL DEFAULT ''"), ("ed_clips", "tags", "VARCHAR(400) NOT NULL DEFAULT ''"), ("ed_clips", "file", "VARCHAR(200) NOT NULL DEFAULT ''"),
                             ("ed_clips", "plats", "VARCHAR(60) NOT NULL DEFAULT 'tiktok,instagram,youtube'"), ("ed_clips", "theme", "INTEGER NOT NULL DEFAULT 1"),
                             ("ed_clips", "drive", "VARCHAR(200) NOT NULL DEFAULT ''"),       # columns added after the first version
                             ("ed_users", "whop_mode", "VARCHAR(12) NOT NULL DEFAULT ''"), ("ed_users", "owner_poster", "INTEGER NOT NULL DEFAULT 0"),
                             ("ed_users", "id_type", "VARCHAR(40) NOT NULL DEFAULT ''"), ("ed_users", "id_files", "VARCHAR(200) NOT NULL DEFAULT ''"),
                             ("ed_users", "id_hash", "VARCHAR(64) NOT NULL DEFAULT ''"), ("ed_users", "id_flags", "VARCHAR(600) NOT NULL DEFAULT ''"),
                             ("ed_users", "id_status", "VARCHAR(12) NOT NULL DEFAULT ''"), ("ed_users", "id_at", "TIMESTAMP NULL"), ("ed_users", "id_drive", "VARCHAR(200) NOT NULL DEFAULT ''"), ("ed_users", "gcash", "VARCHAR(11) NOT NULL DEFAULT ''"), ("ed_users", "gcash_at", "TIMESTAMP NULL"),
                             ("ed_posts", "whop_at", "TIMESTAMP NULL"), ("ed_posts", "auto_state", "VARCHAR(20) NOT NULL DEFAULT ''"),
                             ("ed_posts", "auto_err", "VARCHAR(300) NOT NULL DEFAULT ''"), ("ed_posts", "auto_tries", "INTEGER NOT NULL DEFAULT 0"),
                             ("ed_posts", "auto_at", "TIMESTAMP NULL"),
                             ("ed_posts", "confirmed_views", "BIGINT NOT NULL DEFAULT -1"), ("ed_posts", "confirmed_at", "TIMESTAMP NULL"),
                             ("ed_users", "pages", "VARCHAR(400) NOT NULL DEFAULT ''"), ("ed_posts", "handle", "VARCHAR(60) NOT NULL DEFAULT ''"),
                             ("ed_accounts", "theme", "VARCHAR(40) NOT NULL DEFAULT ''"),
                             ("ed_posts", "proof", "VARCHAR(600) NOT NULL DEFAULT ''"), ("ed_posts", "proof_at", "TIMESTAMP NULL"),
                             ("ed_posts", "proof_new", "INTEGER NOT NULL DEFAULT 0"), ("ed_posts", "tier_said", "INTEGER NOT NULL DEFAULT -1"),
                             ("ed_posts", "tier", "INTEGER NOT NULL DEFAULT -1"),
                             ("ed_users", "dc_id", "VARCHAR(22) NULL"), ("ed_users", "split", "INTEGER NOT NULL DEFAULT -1"), ("ed_users", "shots", "VARCHAR(200) NOT NULL DEFAULT ''"), ("ed_users", "split_at", "TIMESTAMP NULL"), ("ed_users", "dc_joined", "TIMESTAMP NULL"),
                             *(("ed_users", c, f"VARCHAR({n}) NOT NULL DEFAULT ''") for c, n in (("dc_pic", 300), ("ip", 64), ("place", 300),
                               ("isp", 200), ("device", 200), ("dev", 64), ("hwid", 64)))):
        if col not in {c["name"] for c in inspect(db.engine).get_columns(table)}:
            with db.engine.begin() as c:
                c.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {kind}"))
    if db.engine.dialect.name == "postgresql":
        with db.engine.begin() as c:
            c.execute(text("ALTER TABLE ed_accounts ALTER COLUMN code TYPE VARCHAR(80)"))
    if not cfg()["own"]:            # Dec 25, 2026: the pages are the editors' own and get linked to the owner's Whop with a code from there
        save_cfg(mine=False, own=True)
        with db.Session.begin() as s:
            s.execute(EdAccount.__table__.update().values(status="ask", code=""))
    if not cfg()["gave"]:           # Dec 25, 2026: every poster gets a Whop account of the owner and submits there by themselves
        save_cfg(gave=True)
        who_submits(True)
    if not cfg()["acctset"]:        # Dec 27, 2026: poster chooses personal Whop or owner-given Whop
        with db.Session.begin() as s:
            s.execute(Editor.__table__.update().where(Editor.whop_id.is_not(None)).values(whop_mode="personal"))
            given_ids = select(EdLogin.user_id).where(EdLogin.platform == WACC, EdLogin.state == "used")
            s.execute(Editor.__table__.update().where(Editor.id.in_(given_ids), Editor.whop_mode == "").values(whop_mode="owner"))
        save_cfg(acct="choice", acctset=True, give=True)
    if not cfg()["sharedset"]:      # Dec 27, 2026: ONE owner Whop shared by all members (10 posters, own YT/TikTok/IG each)
        with db.Session.begin() as s:
            s.execute(Editor.__table__.update().values(whop_mode="personal", whop_id=None, whop_name=""))
            s.execute(EdAccount.__table__.update().values(status="ask", code=""))   # relink every posting page on the one Whop
            s.execute(EdLogin.__table__.update().where(EdLogin.platform == WACC, EdLogin.state == "used").values(state="old", user_id=0))
        save_cfg(acct="owner", acctset=True, give=False, sharedset=True, whopreq=False)
    if not cfg()["indivset"]:      # Dec 27, 2026: INDIVIDUAL Whop per poster, no username/bio-code connect
        with db.Session.begin() as s:
            s.execute(Editor.__table__.update().values(whop_mode="personal", whop_id=None, whop_name=""))
            s.execute(EdAccount.__table__.update().values(status="ok", code=""))   # their own pages, declared for match checks
            s.execute(EdLogin.__table__.update().where(EdLogin.platform == WACC, EdLogin.state == "used").values(state="old", user_id=0))
        save_cfg(acct="personal", acctset=True, give=True, sharedset=True, indivset=True, whopreq=False, relay="", relay_secret="")
    if not cfg()["since"]:          # the 24-hour rule and the cash-out days count from the first start with them
        save_cfg(since=time.time(), out=time.time())
    with db.engine.begin() as c:
        c.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ed_users_dc_id_one ON ed_users (dc_id)"))
    with db.Session.begin() as s:          # the progress starts with the numbers already known
        if s.scalar(select(EdStep.id).limit(1)) is None:
            for p in s.scalars(select(EdPost).where(EdPost.status != "rejected", (EdPost.said > 0) | (EdPost.views > 0))):
                at = p.checked_at or p.created_at
                s.add(EdStep(post_id=p.id, user_id=p.user_id, views=max(p.said, p.views), at=at,
                             day=at.replace(tzinfo=dt.timezone.utc).astimezone(TZ).strftime("%Y-%m-%d")))
    with db.Session.begin() as s:          # details once typed in the note get their own fields
        for c in s.scalars(select(EdClip).where(EdClip.note.like("%escription:%"), EdClip.ig == "", EdClip.tt == "", EdClip.yt == "")):
            d = split_note(c.note)
            c.title, c.tags, c.note, c.ig = c.title or d["title"], c.tags or d["tags"], d["note"], d["ig"]


def who_submits(give: bool) -> None:
    """The posters on the Whop accounts they get (give), or the owner on his own. A page can be linked to one Whop only,
    so every page has to be linked again."""
    save_cfg(give=give)
    with db.Session.begin() as s:
        for a in s.scalars(select(EdAccount)):
            a.code, a.status = (PASSED if a.status == "ok" else "", "new") if give else ("", "ask")


def split_note(text: str) -> dict:
    """'Title: A Description: B Hashtags: #c Requirements: D' -> its parts."""
    out = {"title": "", "ig": "", "tags": "", "note": ""}
    where = {"title": "title", "description": "ig", "descriptions": "ig", "caption": "ig", "hashtags": "tags", "hashtag": "tags", "requirements": "note", "note": "note"}
    parts = re.split(r"(?i)(?:^|(?<=\s))(titles?|descriptions?|captions?|hashtags?|requirements?|notes?)\s*:\s*", str(text or ""))
    if len(parts) < 3:
        return {**out, "note": clean(text, 400)}
    out["note"] = clean(parts[0], 400)
    for k, v in zip(parts[1::2], parts[2::2]):
        f = where.get(k.lower()) or where[k.lower().rstrip("s")] if k.lower().rstrip("s") in where or k.lower() in where else "note"
        out[f] = (out[f] + " " + v.strip()).strip()
    return {"title": clean(out["title"], 300), "ig": out["ig"][:2200], "tags": tags_of(out["tags"]), "note": clean(out["note"], 400)}


def tags_of(text) -> str:
    """'cats, #funny  fyp' -> '#cats #funny #fyp'."""
    out = []
    for t in re.split(r"[\s,]+", str(text or "")):
        t = t.strip("#")
        if t and "#" + t not in out:
            out.append("#" + t)
    return " ".join(out)[:400]


def long_text(v, n: int) -> str:
    """Text whose lines stay as they were typed."""
    t = re.sub(r"\n{3,}", "\n\n", str(v or "").replace("\r\n", "\n").replace("\r", "\n"))
    return "\n".join(x.rstrip() for x in t.split("\n")).strip()[:n]


def details_of(f) -> dict:
    """Title, descriptions, hashtags and note from a form. A block with 'Title: ... Description: ...' in the note is split up."""
    d = split_note(str(f.get("note", ""))[:4000])
    return {"title": clean(f.get("title"), 300) or d["title"], "ig": long_text(f.get("ig"), 2200) or d["ig"], "tt": long_text(f.get("tt"), 2200),
            "yt": long_text(f.get("yt"), 5000), "tags": tags_of(f.get("tags")) or d["tags"], "note": d["note"]}


def captions(c: EdClip) -> list[dict]:
    """What to paste on every platform: the description with the hashtags under it."""
    first = c.ig or c.tt or c.yt
    allowed = {x.strip() for x in (getattr(c, "plats", "") or "tiktok,instagram,youtube").split(",")}
    return [{"plat": n, "text": "\n\n".join(x for x in (t or first, c.tags) if x)} for k, n, t in (("instagram", "Instagram", c.ig), ("tiktok", "TikTok", c.tt), ("youtube", "YouTube", c.yt)) if k in allowed] if first else []


def drive_id(url: str) -> str:
    m = re.search(r"^https://drive\.google\.com/(?:file/(?:u/\d+/)?d/|open\?id=|uc\?(?:.*&)?id=)([\w-]{20,})", url or "")
    return m[1] if m else ""


def direct(url: str) -> str:
    """The address that downloads the original file as it is (Drive's own player shows a smaller copy). "" when it isn't a Drive file."""
    i = drive_id(url)
    if not i:
        return ""
    key = re.search(r"[?&]resourcekey=([\w-]+)", url)
    return f"https://drive.usercontent.google.com/download?id={i}&export=download&confirm=t" + (f"&resourcekey={key[1]}" if key else "")


def play(url: str) -> str:
    """Stream address for watching inline on the clips page, so Watch never sends the poster to Drive."""
    return direct(url) or (url if re.search(r"\.(mp4|webm|mov)(\?|$)", url or "", re.I) else "")


def playable(url: str) -> bool:
    return bool(play(url))


def thumb_src(c) -> str:
    """Thumbnail through this site when it would reveal the Drive file id."""
    return f"{B}/clips/{c.id}/thumb" if c.thumb and ("drive.google" in c.thumb or "googleusercontent" in c.thumb or c.thumb.startswith("clipthumb-")) else c.thumb


def read_hd(address: str) -> str:
    """Size and frames per second of a video, from its header only: "1080x1920@60", or "-"."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,avg_frame_rate", "-of", "json", address],
                             capture_output=True, timeout=40, check=True).stdout
        v = json.loads(out)["streams"][0]
        a, b = (v.get("avg_frame_rate") or "0/1").split("/")
        return f"{int(v['width'])}x{int(v['height'])}@{round(int(a) / (int(b) or 1))}"
    except Exception:  # noqa: BLE001
        return "-"


def hd_of(text: str) -> dict | None:
    """What to show for a clip: {"name": "1080p 60fps", "full": True}."""
    m = re.fullmatch(r"(\d+)x(\d+)@(\d+)", text or "")
    if not m:
        return None
    w, h, fps = map(int, m.groups())
    return {"name": f"{min(w, h)}p" + (f" {fps}fps" if fps else ""), "full": min(w, h) >= 1080 and fps >= 59}


def check_hd() -> None:
    """Look at the files of new clips, one by one. A file that couldn't be read is tried again for a day."""
    with db.Session() as s:
        todo = s.execute(select(EdClip.id, EdClip.url).where((EdClip.hd == "") | (EdClip.hd == "-") & (EdClip.created_at > db.utcnow() - dt.timedelta(days=1)))
                         .order_by(EdClip.id.desc()).limit(60)).all()
    for i, url in todo:
        hd = read_hd(direct(url)) if direct(url) else "none" if not url.startswith("local:") else read_hd(os.path.join(FILES, url[6:]))
        with db.Session.begin() as s:
            s.execute(EdClip.__table__.update().where(EdClip.id == i).values(hd=hd))


_HD: set = set()


async def look_hd() -> None:
    """Check new clips without making the page wait. Only one check runs at a time."""
    if not _HD:
        t = asyncio.create_task(run(check_hd))
        _HD.add(t)
        t.add_done_callback(_HD.discard)


def kinds(free: bool = False) -> list[tuple[str, int]]:
    """Every kind of clip and how many there are (free = only those nobody took)."""
    q = select(EdClip.kind, func.count()).group_by(EdClip.kind)
    if free:
        q = q.where(EdClip.taken_by == 0)
    with db.Session() as s:
        return sorted([(k, n) for k, n in s.execute(q)], key=lambda r: (not r[0], r[0].lower()))


def kind_of(text) -> str:
    """The kind as typed, or the same one already in use ("funny" -> "Funny")."""
    t = clean(text, 40)
    return next((k for k, _ in kinds() if k.lower() == t.lower()), t)


def camps() -> list[str]:
    """The campaigns already used, newest first."""
    with db.Session() as s:
        return list(s.scalars(select(EdClip.camp).where(EdClip.camp != "").group_by(EdClip.camp).order_by(func.max(EdClip.id).desc()).limit(60)))


def camp_links() -> dict:
    """{campaign: its page on Whop}, for the editors to read the rules and join."""
    try:
        d = json.loads(db.get_setting("ed_camps", "{}") or "{}")
        return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
    except ValueError:
        return {}


def save_camp_link(camp: str, link: str) -> None:
    d = camp_links()
    d.pop(camp, None)
    if link:
        d[camp] = link
    db.set_setting("ed_camps", json.dumps(dict(list(d.items())[-300:])))


def camp_pay() -> dict:
    """{campaign: cents the owner gets per 1,000 views, after fees}, for campaigns that don't pay the usual rate."""
    try:
        return {str(k): int(v) for k, v in json.loads(db.get_setting("ed_camp_pay", "{}") or "{}").items() if int(v) > 0}
    except (ValueError, AttributeError, TypeError):
        return {}


def save_camp_pay(camp: str, cents: int) -> None:
    d = camp_pay()
    d.pop(camp, None)
    if cents:
        d[camp] = cents
    db.set_setting("ed_camp_pay", json.dumps(dict(list(d.items())[-300:])))


def relay_secret() -> str:
    try:
        raw = json.loads(db.get_setting("ed_cfg", "{}") or "{}")
        return unlock(str(raw.get("relay_secret") or "")) if raw.get("relay_secret") else ""
    except Exception:  # noqa: BLE001
        return ""


def match_check(s, p: EdPost) -> str:
    """Why this submission does not match the clip the poster took, or ''.
    Only what this site can prove: exact taken clip, one live submission per clip,
    campaign from that clip, declared posting page, analytics sent. The owner
    still eyeballs the actual video/caption on the post before approving."""
    u = s.get(Editor, p.user_id)
    if p.status == "rejected":
        return "This post was rejected."
    if u is None or u.status != "approved":
        return "The poster is not approved."
    clip = s.get(EdClip, p.clip_id) if p.clip_id else None
    if clip is None or clip.taken_by != p.user_id:
        return "Mismatch: this link is not tied to a clip this poster took."
    if (clip.camp or "") != (p.camp or ""):
        return "Mismatch: campaign does not match the taken clip."
    dupe = s.scalar(select(EdPost.id).where(EdPost.clip_id == p.clip_id, EdPost.id != p.id,
                                            EdPost.status != "rejected").limit(1))
    if dupe:
        return "Mismatch: that clip already has a submission."
    if cfg()["tier"] and not p.proof and p.tier_said < 0 and p.tier < 0:
        return "No analytics/demographics yet."
    accs = list(s.scalars(select(EdAccount).where(EdAccount.user_id == p.user_id, EdAccount.status == "ok")))
    if not cfg()["mine"]:
        mine = [a for a in accs if a.platform == p.platform]
        if not mine:
            return f"Mismatch: no {PLATFORMS[p.platform]} page declared in Profile."
        if p.handle and p.handle.lower() not in {a.name.lower() for a in mine}:
            return "Mismatch: posted on a page that is not declared in Profile."
    return ""


def auto_check(s, p: EdPost) -> str:
    return match_check(s, p)


def approve_auto(pid: int) -> tuple[str, bool]:
    """Owner verifies the match. The poster already submitted on their own Whop;
    no relay, no Whop username/password is involved on this site."""
    with db.Session.begin() as s:
        p = s.get(EdPost, pid)
        if p is None:
            return "That post is gone.", False
        if why := match_check(s, p):
            p.auto_state, p.auto_err = "waiting", why
            return why, False
        p.auto_state, p.auto_err, p.auto_at = "done", "", db.utcnow()
        p.whop_at = p.whop_at or db.utcnow()
        return "Match verified. Poster submitted on their own Whop.", True


def auto_submit(pid: int) -> bool:
    """No relay anymore: posters submit on their own individual Whop account."""
    return False


def auto_retry_due() -> int:
    return 0


def campaigns(everything: bool = False, own: int = 0, full: bool = False) -> list[dict]:
    """Every campaign: its free clips, its link and what an editor earns per 1,000 views. Editors see the ones they can work on."""
    c, links, pay = cfg(), camp_links(), camp_pay()
    with db.Session() as s:
        free = dict(s.execute(select(EdClip.camp, func.count()).where(EdClip.taken_by == 0).group_by(EdClip.camp)).all())
    out = [{"name": k, "free": free.get(k, 0), "link": links.get(k, ""), "gross": pay.get(k, 0),
            "rate": (pay[k] if full else round(pay[k] * c["share"] / 100)) if k in pay else (c["gross"] or own or c["rate"]) if full else own or c["rate"]} for k in camps()]
    return out if everything else [r for r in out if r["free"] or r["link"]]


def camp_of(text) -> str:
    """The campaign as typed, or the same one already in use ("bad taste" -> "Bad Taste")."""
    t = clean(text, 80)
    return next((c for c in camps() if c.lower() == t.lower()), t)


# ---------------- small helpers ----------------
async def run(fn, *a, **kw):
    return await asyncio.to_thread(fn, *a, **kw)


def age_of(born: dt.date, today: dt.date | None = None) -> int:
    t = today or dt.datetime.now(TZ).date()
    return t.year - born.year - ((t.month, t.day) < (born.month, born.day))


def month_now() -> str:
    return dt.datetime.now(TZ).strftime("%Y-%m")


def months_back(n: int) -> list[str]:
    y, m = map(int, month_now().split("-"))
    out = []
    for _ in range(n):
        out.append(f"{y}-{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out[::-1]


def month_name(m: str, short: bool = False) -> str:
    return dt.date(int(m[:4]), int(m[5:]), 1).strftime("%b" if short else "%B %Y")


RULES = """A theme page that posts one kind of clip or mixed clips, not your personal account
Public, with a clear name, a photo and a bio
You own it and can log in to it
No bought followers, likes or views
Your own edits, without another page's watermark
Keep the same username while a campaign is running"""


def whole(v, low: int, high: int, other: int) -> int:
    t = str(v if v is not None else "").strip().rstrip("%").strip()
    return min(high, max(low, int(float(t)))) if re.fullmatch(r"\d{1,4}(\.\d+)?", t) else other


def cfg() -> dict:
    try:
        c = json.loads(db.get_setting("ed_cfg", "{}") or "{}")
    except ValueError:
        c = {}
    share = whole(c.get("share"), 0, 100, 40)
    # Locked Dec 27, 2026: INDIVIDUAL Whop/Content Rewards account per poster.
    # They sign in there themselves with an email code; this site never asks for a
    # Whop username/password and there is no bio-code connect flow. give=True =
    # the poster submits on their own Whop, then sends link + analytics here and
    # it must match the clip they took. Money lands with the poster: 60/40 notice.
    return {"give": True, "acct": "personal", "shared": False, "sharedset": bool(c.get("sharedset", False)), "indivset": bool(c.get("indivset", False)), "acctset": True, "gave": bool(c.get("gave", False)), "askwhop": False, "share": share, "gross": int(c.get("gross") or (int(c.get("rate") or 0) * 100 // share if share else c.get("rate") or 0)),
            "rate": int(c.get("rate") or 0), "cur": "$" if c.get("cur") == "$" else "₱",
            "open": c.get("open", True), "whop": str(c.get("whop") or ""), "whopreq": False, "mine": bool(c.get("mine", False)), "own": bool(c.get("own", False)), "news": str(c.get("news") or ""), "rules": str(c.get("rules") or RULES),
            "least": int(c.get("least") or (200 if c.get("cur") == "$" else 10000)), "hours": whole(c.get("hours"), 0, 720, 8), "strict": whole(c.get("strict"), 0, 720, 24), "every": whole(c.get("every"), 1, 365, 20),
            "since": float(c.get("since") or 0), "out": float(c.get("out") or 0), "way": float(c.get("way") or 0), "told": float(c.get("told") or 0), "tier": whole(c.get("tier"), 0, 100, 40), "role": str(c.get("role") or ""),
            "lands": str(c.get("lands") or "US, UK, Canada, Australia"),
            "relay": str(c.get("relay") or ""), "relay_set": bool(c.get("relay_secret")), "iddrive": gdrive.folder_id(str(c.get("iddrive") or "")) or FACE_DRIVE_FOLDER,
            "until": float(c.get("until") or 0), "here": float(c.get("until") or 0) > time.time()}


def mode_of(u, c: dict | None = None) -> str:
    """Every poster uses their own individual Whop account. No choice, no connect flow."""
    return "personal"


def whop_due(u: Editor) -> bool:
    """True while a personal-account poster still has to connect Whop. Never when sign-in isn't set up."""
    c = cfg()
    return False   # individual Whop: sign-in happens on Whop with an email code, never here


def save_cfg(**kw) -> None:
    try:
        raw = json.loads(db.get_setting("ed_cfg", "{}") or "{}")
    except ValueError:
        raw = {}
    c = {k: v for k, v in cfg().items() if k not in ("here", "askwhop", "relay_set")}
    db.set_setting("ed_cfg", json.dumps({**raw, **c, **kw}))


def switch_open(on: bool) -> None:
    save_cfg(open=bool(on))


def money(cents: int, cur: str = "₱") -> str:
    return f"{'-' if cents < 0 else ''}{cur}{abs(int(cents)) / 100:,.2f}"


def short(n: int) -> str:
    n = int(n or 0)
    for size, mark in ((10**9, "B"), (10**6, "M"), (10**3, "K")):
        if n >= size:
            return f"{int(n / size * 10) / 10:g}{mark}"
    return str(n)


def cents_of(text: str) -> int | None:
    """'1,250.50' -> 125050. None when it isn't an amount."""
    t = str(text or "").strip().replace(",", "").lstrip("₱$").strip()
    return round(float(t) * 100) if re.fullmatch(r"\d{1,9}(\.\d{1,2})?", t) else None


def count_of(text: str) -> int | None:
    """'12,400', '12.4K', '1.2m' -> a number of views."""
    m = re.fullmatch(r"(\d{1,12}(?:\.\d+)?)\s*([kmb]?)", str(text or "").strip().replace(",", "").lower())
    if not m:
        return None
    n = round(float(m[1]) * {"": 1, "k": 10**3, "m": 10**6, "b": 10**9}[m[2]])
    return n if n <= MAX_VIEWS else None


def clean(v, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def handle(v) -> str:
    """An @name or a profile link -> just the name."""
    t = clean(v, 200).split("?")[0].rstrip("/")
    t = t.rsplit("/", 1)[-1].lstrip("@")
    return t[:60] if re.fullmatch(r"[\w.\-]{1,60}", t) else ""


def gcash_no(v) -> str | None:
    """'+63 917 123 4567' -> '09171234567'. '' when empty, None when it isn't a Philippine mobile number."""
    t = re.sub(r"[\s\-()]", "", str(v or ""))
    t = re.sub(r"^\+?63(?=9)", "0", t)
    return t if not t or re.fullmatch(r"09\d{9}", t) else None


def read_pages(text) -> tuple[str, str]:
    """Page links, one per line -> ("tiktok:name instagram:name", the first line that isn't a page)."""
    out = []
    for line in str(text or "").split():
        m = re.fullmatch(r"(?:https?://)?(?:www\.|m\.)?(instagram|tiktok|youtube)\.com/@?([\w.\-]{1,60})/?(?:\?\S*)?", line, re.I)
        if not m or m[2].lower() in ("reel", "p", "watch", "shorts", "channel", "c"):
            return "", line[:80]
        k = f"{m[1].lower()}:{m[2].lower()}"
        if k not in out:
            out.append(k)
    return " ".join(out[:6]), ""


def pages_of(text: str) -> list[dict]:
    out = []
    for k in (text or "").split():
        plat, _, name = k.partition(":")
        out.append({"plat": plat, "platform": PLATFORMS.get(plat, plat), "name": name,
                    "url": f"https://www.{plat}.com/{'' if plat == 'instagram' else '@'}{name}"})
    return out


def wrong_page(pages: str, plat: str, by: str) -> bool:
    """True when the editor has a page for this platform and the post is on another account."""
    mine = [p["name"] for p in pages_of(pages)]
    here = [p["name"] for p in pages_of(pages) if p["plat"] == plat]
    return bool(mine) and (not here or bool(by) and by.lower() not in here)


NO_LINK = "Add your posting page in Profile first (TikTok, Instagram or YouTube). You post on your own page and submit on your own Whop account."
NO_WHOP = "Use your own Whop/Content Rewards account and sign in there with your email code."
NO_PAGE = "The owner hasn't given you a page to post on yet. Message David_5522 on Discord."


def web_link(v) -> str:
    t = str(v or "").strip()[:600]
    try:
        u = urllib.parse.urlsplit(t)
        return t if u.scheme == "https" and "." in (u.hostname or "") and not re.search(r"[\s<>\"']", t) else ""
    except ValueError:
        return ""


def hash_pw(password: str) -> str:
    salt = secrets.token_hex(16)
    return f"pbkdf2${salt}${hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 240000).hex()}"


_NOBODY = hash_pw(secrets.token_hex(8))     # checked when the name doesn't exist, so both answers take as long


def check_pw(stored: str, password: str) -> bool:
    try:
        _, salt, want = stored.split("$", 2)
        got = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 240000).hex()
        return hmac.compare_digest(got, want)
    except ValueError:
        return False


# ---------------- data ----------------
def get_editor(uid: int):
    with db.Session() as s:
        u = s.get(Editor, uid)
        if u is not None:
            s.expunge(u)
        return u


def by_name(name: str):
    with db.Session() as s:
        u = s.scalars(select(Editor).where(Editor.username == name.lower())).first()
        if u is not None:
            s.expunge(u)
        return u


def owner_profile():
    """The owner/admin poster profile, made once: Dave can pick clips and post
    like a poster, marked OWNER / 100% owner, Face ID exempt. It has no usable
    poster password; only the owner login session can use it."""
    for _ in range(2):
        try:
            with db.Session.begin() as s:
                u = s.scalars(select(Editor).where(Editor.owner_poster == 1)).first()
                if u is None:
                    name = "owner" if s.scalars(select(Editor.id).where(Editor.username == "owner")).first() is None else "owner.admin"
                    u = Editor(username=name, password_hash=hash_pw(secrets.token_urlsafe(32)), full_name="OWNER",
                               born=dt.date(2000, 1, 1), country="", whop_mode="personal", owner_poster=1,
                               status="approved", id_status="verified", split=100, split_at=db.utcnow())
                    s.add(u)
                    s.flush()
                else:
                    u.full_name, u.status, u.id_status, u.split = "OWNER", "approved", "verified", 100
                uid = u.id
            return get_editor(uid)
        except IntegrityError:
            continue
    return None


def change(uid: int, **kw) -> None:
    with db.Session.begin() as s:
        u = s.get(Editor, uid)
        if u is not None:
            for k, v in kw.items():
                setattr(u, k, v)


def accounts(uid: int = 0, status: str = "") -> list[dict]:
    q = select(EdAccount, Editor.username).join(Editor, Editor.id == EdAccount.user_id).order_by(EdAccount.id)
    if uid:
        q = q.where(EdAccount.user_id == uid)
    if status:
        q = q.where(EdAccount.status.in_(("ask", "check", "seen") if status == "check" else (status,)))
    with db.Session() as s:
        return [{**pages_of(f"{a.platform}:{a.name}")[0], "id": a.id, "uid": a.user_id, "user": n, "code": a.code, "theme": a.theme, "status": a.status}
                for a, n in s.execute(q.limit(500))]


def _taken(s, plat: str, name: str, uid: int) -> bool:
    return s.scalar(select(EdAccount.id).where(EdAccount.platform == plat, EdAccount.name == name, EdAccount.status == "ok",
                                               EdAccount.user_id != uid)) is not None


_SWEPT = {"at": -1e9}


def sweep(force: bool = False) -> None:
    """The time limit of a taken clip. No post was sent in time: it goes back on the list for the others (or, if the owner
    gave it to that one person, it just ends). A clip on the list has no limit: it leaves only when somebody takes it."""
    if not force and time.monotonic() - _SWEPT["at"] < 20:
        return
    _SWEPT["at"] = time.monotonic()
    hours = cfg()["hours"]
    if not hours:
        return
    now, T = db.utcnow(), EdClip.__table__
    old = now - dt.timedelta(hours=hours)
    late = (EdClip.taken_by > 0) & (EdClip.taken_at < old) & ~select(EdPost.id).where(EdPost.clip_id == EdClip.id).exists() & ~select(Editor.id).where(Editor.id == EdClip.taken_by, Editor.owner_poster == 1).exists()   # owner/admin exempt from the take deadline
    with db.Session.begin() as s:
        for (uid,) in s.execute(select(EdClip.taken_by).where(late, EdClip.taken_at > EdClip.created_at)).all():
            s.execute(Editor.__table__.update().where(Editor.id == uid).values(missed=Editor.missed + 1))
        s.execute(T.update().where(late, EdClip.taken_at <= EdClip.created_at).values(taken_by=-1))
        s.execute(T.update().where(late).values(taken_by=0, taken_at=None, created_at=now))


def left(since, hours: int) -> str:
    """'5 h left' of a clip's time."""
    if not hours or since is None:
        return ""
    m = max(1, int(hours * 60 - (db.utcnow() - since).total_seconds() / 60))
    return f"{m // 60} h left" if m >= 60 else f"{m} min left"


_LIVE: dict = {"at": 0.0, "v": None}


def live_clips() -> dict:
    """Free clips and who took the latest ones. Asked by every open page, so the database is read at most once a second."""
    if _LIVE["v"] is None or time.monotonic() - _LIVE["at"] > 1:
        sweep()
        with db.Session() as s:
            free = [[i, k] for i, k in s.execute(select(EdClip.id, EdClip.kind).where(EdClip.taken_by == 0).order_by(EdClip.id.desc()).limit(3000))]
            # taken_at > created_at: clips the owner gave to one person were never on the list, so they stay private
            posted_ids = {i for (i,) in s.execute(select(EdPost.clip_id).where(EdPost.clip_id > 0))}
            took = [{"id": i, "title": t or "Raw clip", "by": n, "status": "POSTED" if i in posted_ids else "PENDING", "mins": max(0, int((db.utcnow() - at).total_seconds() // 60))} for i, t, n, at in s.execute(
                select(EdClip.id, EdClip.title, Editor.username, EdClip.taken_at).join(Editor, Editor.id == EdClip.taken_by)
                .where(EdClip.taken_at > EdClip.created_at, EdClip.taken_at > db.utcnow() - dt.timedelta(hours=cfg()["hours"] or 24)).order_by(EdClip.taken_at.desc()).limit(40))]
        _LIVE.update(at=time.monotonic(), v={"free": free, "took": took})
    return _LIVE["v"]


def link_account(uid: int, link: str, theme: str) -> str:
    """Start linking an account. Returns '' or why not."""
    got, bad = read_pages(link)
    if bad or not got or " " in got:
        return "Paste one profile link, like https://www.tiktok.com/@name"
    plat, _, name = got.partition(":")
    with db.Session.begin() as s:
        mine = list(s.scalars(select(EdAccount).where(EdAccount.user_id == uid)))
        if any(a.platform == plat and a.name == name for a in mine):
            return "That account is already in your list."
        if len(mine) >= MAX_ACCOUNTS:
            return f"You can link up to {MAX_ACCOUNTS} accounts."
        if _taken(s, plat, name, uid):
            return "Another editor already linked that account."
        s.add(EdAccount(user_id=uid, platform=plat, name=name, theme=theme, code="", status="ok"))   # their own page, declared for match checks
    return ""


def give_code(aid: int, code: str) -> tuple[str, str, str]:
    """The owner typed the code his Whop profile shows for this page. Returns (why not, the editor's Discord, the page)."""
    if not re.fullmatch(r"[^\s<>]{3,80}", code):
        return "Paste only the code, without spaces.", "", ""
    with db.Session.begin() as s:
        a = s.get(EdAccount, aid)
        if a is None or a.status == "ok":
            return "That page isn't waiting anymore.", "", ""
        a.code, a.status = code, "new"
        u = s.get(Editor, a.user_id)
        return "", (u.dc_id or "") if u is not None else "", f"{PLATFORMS[a.platform]} @{a.name}"


def pages_applied(uid: int) -> None:
    """The owner just accepted the pages in the application: they only have to be linked on the Whop account."""
    with db.Session.begin() as s:
        u = s.get(Editor, uid)
        have = {(a.platform, a.name) for a in s.scalars(select(EdAccount).where(EdAccount.user_id == uid))}
        for plat in PLATFORMS:
            name = (getattr(u, plat) or "").lower()
            if (not re.fullmatch(r"[\w.\-]{1,60}", name) or plat == "youtube" and re.fullmatch(r"uc[\w\-]{22}", name)
                    or (plat, name) in have or _taken(s, plat, name, uid)):
                continue
            s.add(EdAccount(user_id=uid, platform=plat, name=name, theme="", code="", status="ok"))   # their own page, declared for match checks


def no_page(u) -> str:
    """Why this editor can't take clips or send links yet, or ''."""
    if cfg()["mine"]:
        return "" if u.pages else NO_PAGE
    with db.Session() as s:
        return "" if s.scalar(select(EdAccount.id).where(EdAccount.user_id == u.id, EdAccount.status == "ok").limit(1)) else NO_LINK


def check_account(uid: int, aid: int) -> tuple[str, bool, str]:
    """The editor says the page is linked, or the code is in the bio. YouTube is read here; the others wait for the owner.
    (text, good, what the owner is told: "" linked look code)"""
    with db.Session() as s:
        a = s.get(EdAccount, aid)
        if a is None or a.user_id != uid or a.status != "new":
            return "That account isn't waiting for a check.", False, ""
        plat, name, code = a.platform, a.name, a.code
    status = "check"
    if plat == "youtube" and clipfinder.api_key():
        try:
            d = clipfinder._get("channels", {"part": "snippet", "forHandle": "@" + name})
            clipfinder._spend(1)
            if not any(code in x["snippet"].get("description", "") for x in d.get("items", [])):
                return f"The code {code} isn't in the channel description yet. YouTube can take a few minutes to show it.", False, ""
            status = "seen"
        except Exception as e:  # noqa: BLE001
            log.warning("channel check: %s", str(e)[:150])
    with db.Session.begin() as s:
        if _taken(s, plat, name, uid):
            return "Another editor already linked that account.", False, ""
        a = s.get(EdAccount, aid)
        if a is None:
            return "That account is gone.", False, ""
        a.status = status
    if status == "seen":
        return "Code found. Keep it there until the owner confirms the page.", True, "code"
    return "Sent. Keep the code in your bio until the owner confirms it.", True, "code"


def set_views(s, p: EdPost, total: int) -> None:
    """The post now has `total` confirmed views: the difference goes to the current month."""
    total = max(0, min(int(total), MAX_VIEWS))
    diff = total - int(p.views or 0)
    p.views, p.checked_at = total, db.utcnow()
    p.confirmed_views, p.confirmed_at = total, p.checked_at
    if not diff:
        return
    m = month_now()
    row = s.scalars(select(EdViews).where(EdViews.post_id == p.id, EdViews.month == m)).first()
    if row is None:
        s.add(EdViews(post_id=p.id, user_id=p.user_id, month=m, views=diff))
    else:
        row.views += diff
    today = day_now()
    d = s.scalars(select(EdDay).where(EdDay.post_id == p.id, EdDay.day == today)).first()
    if d is None:
        s.add(EdDay(post_id=p.id, user_id=p.user_id, day=today, views=diff))
    else:
        d.views += diff


def step(s, p: EdPost, views: int) -> None:
    """Today's number of a video. Only the last one of a day is kept."""
    q = select(EdStep).where(EdStep.post_id == p.id, EdStep.day == day_now())
    r = s.scalars(q).first()
    if r is None:
        try:
            with s.begin_nested():
                s.add(EdStep(post_id=p.id, user_id=p.user_id, day=day_now(), views=int(views)))
            return
        except IntegrityError:          # pressed twice at the same moment
            r = s.scalars(q).first()
    r.views, r.at = int(views), db.utcnow()


STEP_DAYS = 14          # so long a TikTok or Instagram video needs new views every day


def progress(ids: list[int]) -> dict:
    """{post: its last days [{d, views, up}], when it was updated}."""
    out: dict = {}
    names = {day_now(): "Today", day_now(1): "Yesterday"}
    with db.Session() as s:
        for r in s.scalars(select(EdStep).where(EdStep.post_id.in_(ids)).order_by(EdStep.day)) if ids else []:
            o = out.setdefault(r.post_id, {"steps": [], "at": r.at, "seen": ""})
            o["steps"].append({"d": names.get(r.day) or dt.date.fromisoformat(r.day).strftime("%b %-d"), "views": r.views, "up": r.views - o["steps"][-1]["views"] if o["steps"] else 0})
            o["at"], o["seen"] = r.at, o["steps"][-1]["d"]
    for o in out.values():
        o["steps"] = o["steps"][-6:]
    return out


def day_now(back: int = 0) -> str:
    return (dt.datetime.now(TZ) - dt.timedelta(days=back)).strftime("%Y-%m-%d")


def spans(uid: int = 0) -> dict:
    """Views and cents of one editor (0 = everybody): today, this month, this year, all time, and the last 14 days."""
    m, out = month_now(), {k: [0, 0] for k in ("today", "month", "year", "all")}
    days = {day_now(i): [0, 0] for i in range(13, -1, -1)}
    q = select(EdDay.day, EdDay.views, EdPost.rate).join(EdPost, EdPost.id == EdDay.post_id).where(EdPost.status == "approved", EdDay.day >= next(iter(days)))
    with db.Session() as s:
        for _, mon, _, v, rate in s.execute(_counted().where(EdViews.user_id == uid) if uid else _counted()):
            for k in ["all"] + ["year"] * (mon[:4] == m[:4]) + ["month"] * (mon == m):
                out[k][0] += v
                out[k][1] += _worth(v, rate)
        for day, v, rate in s.execute(q.where(EdDay.user_id == uid) if uid else q):
            if day in days:
                days[day][0] += v
                days[day][1] += _worth(v, rate)
    out["today"] = days[day_now()]
    top = max([v[1] for v in days.values()] + [1])
    out["days"] = [{"d": int(k[8:]), "full": dt.date.fromisoformat(k).strftime("%b %d"), "views": v[0], "cents": v[1], "h": max(1, round(max(0, v[1]) / top * 70)), "now": k == day_now()} for k, v in days.items()]
    return out


def _counted():
    """(user, month, views, cents) for approved posts."""
    return (select(EdViews.user_id, EdViews.month, EdPost.platform, EdViews.views, EdPost.rate)
            .join(EdPost, EdPost.id == EdViews.post_id).where(EdPost.status == "approved"))


def _worth(views: int, rate: int) -> int:
    return int(views) * int(rate) // 1000


def stats(uid: int) -> dict:
    """One editor's numbers: this month, every month, every platform, and what is still to be paid."""
    m, months = month_now(), months_back(6)
    out = {"views": 0, "cents": 0, "all_views": 0, "all_cents": 0, "plat": dict.fromkeys(PLATFORMS, 0),
           "months": {k: [0, 0] for k in months}}
    with db.Session() as s:
        for _, mon, plat, v, rate in s.execute(_counted().where(EdViews.user_id == uid)):
            c = _worth(v, rate)
            out["all_views"] += v
            out["all_cents"] += c
            if mon in out["months"]:
                out["months"][mon][0] += v
                out["months"][mon][1] += c
            if mon == m:
                out["views"] += v
                out["cents"] += c
                out["plat"][plat] = out["plat"].get(plat, 0) + v
        out["paid"] = int(s.scalar(select(func.coalesce(func.sum(EdPay.cents), 0)).where(EdPay.user_id == uid)) or 0)
        out["posts"] = int(s.scalar(select(func.count()).select_from(EdPost).where(
            EdPost.user_id == uid, EdPost.status == "approved")) or 0)
        out["waiting"] = int(s.scalar(select(func.count()).select_from(EdPost).where(
            EdPost.user_id == uid, EdPost.status == "pending")) or 0)
        ready = out["coming"] = 0
        for f, sent, v, r in s.execute(select(EdPost.freed, EdPost.sent, EdPost.views, EdPost.rate).where(EdPost.user_id == uid, EdPost.status == "approved")):
            ready += max(0, min(int(f), _worth(v, r)))
            out["coming"] += max(0, min(int(sent), _worth(v, r)) - int(f))       # cashed out, on the way to the owner's bank
    _u = get_editor(uid)
    if _u is not None and _u.owner_poster:
        out["paid"] = out["coming"] = 0   # OWNER: 100% owner, never a payout to self
    out["due"] = 0 if _u is not None and _u.owner_poster else out["all_cents"] - out["paid"]
    out["ready"] = max(0, min(ready - out["paid"], out["due"]))         # the money is with the owner: this much can be asked for
    top = max([v[0] for v in out["months"].values()] + [1])
    out["bars"] = [{"m": month_name(k, True), "full": month_name(k), "views": v[0], "cents": v[1],
                    "h": max(0, round(v[0] / top * 100)), "now": k == m} for k, v in out["months"].items()]
    return out


def asks(uid: int = 0, limit: int = 30) -> list[dict]:
    """Payout requests: one editor's latest, or (for the owner) every open one, oldest first."""
    q = select(EdAsk, Editor.username, Editor.full_name, Editor.gcash_at).join(Editor, Editor.id == EdAsk.user_id)
    q = q.where(EdAsk.user_id == uid).order_by(EdAsk.id.desc()) if uid else q.where(EdAsk.status == "new").order_by(EdAsk.id)
    with db.Session() as s:
        rows = [{"id": a.id, "uid": a.user_id, "user": n, "nick": nick, "cents": a.cents, "gcash": a.gcash, "status": a.status, "note": a.note, "at": a.created_at,
                 "fresh": bool(at and a.created_at - at < dt.timedelta(days=2))} for a, n, nick, at in s.execute(q.limit(limit))]
    if not uid:
        for r in rows:
            r["due"] = stats(r["uid"])["ready"]
    return rows


def ask_payout(uid: int, cents: int | None) -> str:
    """Save a payout request. Returns '' or why not."""
    c, u, due = cfg(), get_editor(uid), stats(uid)["ready"]
    if u is not None and u.owner_poster:
        return "OWNER posts are 100% owner. No payout to yourself."
    if not u.gcash:
        return "Save your GCash number in Profile first."
    if not cents:
        return "Type an amount like 500."
    if cents < c["least"]:
        return f"The smallest payout is {money(c['least'], c['cur'])}."
    if cents > due:
        return f"You can ask for up to {money(max(due, 0), c['cur'])} now. The rest waits for the owner's cash-out."
    try:
        with db.Session.begin() as s:
            s.add(EdAsk(user_id=uid, cents=cents, gcash=u.gcash, one=uid))
    except IntegrityError:
        return "You already have an open request. Wait for the owner or cancel it first."
    return ""


def end_ask(aid: int, status: str, note: str = "", uid: int = 0) -> tuple[str, bool]:
    """Close a request once: 'sent' also notes the payment, in the same step, so it can't be counted twice."""
    with db.Session.begin() as s:
        a = s.get(EdAsk, aid)
        if a is None or (uid and a.user_id != uid):
            return "That request isn't there.", False
        if status == "sent" and a.cents > stats(a.user_id)["ready"]:
            return "They have less than that to be paid now. Decline it, so they can ask again.", False
        if not s.execute(EdAsk.__table__.update().where(EdAsk.id == aid, EdAsk.status == "new").values(status=status, one=None, note=note, done_at=db.utcnow())).rowcount:
            return "That request is already closed.", False
        if status == "sent":
            p = EdPay(user_id=a.user_id, cents=a.cents, note=("GCash " + note).strip()[:120])
            s.add(p)
            s.flush()
            s.execute(EdAsk.__table__.update().where(EdAsk.id == aid).values(pay_id=p.id))
    return {"sent": "Marked as sent. It is in their payments now.", "no": "Declined. The editor sees your reason.", "back": "Request cancelled."}[status], True


def _box():
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"poster-pages:" + SECRET_KEY.encode()).digest()))


def lock(text: str) -> str:
    return _box().encrypt(text.encode()).decode()


def unlock(text: str) -> str:
    try:
        return _box().decrypt(text.encode()).decode()
    except Exception:  # noqa: BLE001 - the server's SECRET_KEY changed
        return ""


def give_pages(uid: int) -> list[str]:
    """One random free account of every kind this editor still needs: a Whop account, and pages when the owner owns them.
    Nobody else can get it afterwards."""
    got, c = [], cfg()
    with db.Session.begin() as s:
        s.execute(Editor.__table__.update().where(Editor.id == uid).values(ver=Editor.ver))      # one at a time per editor
        u = s.get(Editor, uid)
        if u is None or u.status != "approved":
            return []
        for plat in list(PLATFORMS) * c["mine"]:   # never a Whop login: individual Whop per poster
            if (s.scalar(select(EdLogin.id).where(EdLogin.platform == WACC, EdLogin.user_id == uid, EdLogin.state == "used").limit(1)) if plat == WACC
                    else any(k.startswith(plat + ":") for k in u.pages.split())):
                continue
            free = [r for r in s.execute(select(EdLogin.id, EdLogin.name).where(EdLogin.platform == plat, EdLogin.state == "free"))]
            secrets.SystemRandom().shuffle(free)
            for i, name in free:
                if s.execute(EdLogin.__table__.update().where(EdLogin.id == i, EdLogin.state == "free").values(
                        state="used", user_id=uid, who=u.username, given_at=db.utcnow(), seen_at=None)).rowcount:
                    if plat != WACC:
                        u.pages = (u.pages + f" {plat}:{name}").strip()
                    got.append(f"Whop {name}" if plat == WACC else f"{PLATFORMS[plat]} @{name}")
                    break
    return got


def give_waiting() -> list[tuple[str, str, list[str]]]:
    """New accounts came in: accepted editors who have none get theirs, the longest waiting first."""
    c = cfg()
    with db.Session() as s:
        has = set(s.scalars(select(EdLogin.user_id).where(EdLogin.platform == WACC, EdLogin.state == "used")))
        wait = [(i, d, n) for i, d, n, pg, wm, wid in s.execute(select(Editor.id, Editor.dc_id, Editor.username, Editor.pages, Editor.whop_mode, Editor.whop_id).where(Editor.status == "approved", Editor.owner_poster == 0).order_by(Editor.id))
                if c["mine"] and not pg]
    return [(n, d or "", got) for i, d, n in wait if (got := give_pages(i))]


def take_back(uid: int = 0, lid: int = 0) -> int:
    """The editor loses these pages. They saw the password, so a page is given out again only after the owner types a new one."""
    with db.Session.begin() as s:
        rows = list(s.scalars(select(EdLogin).where(EdLogin.state == "used", EdLogin.id == lid if lid else EdLogin.user_id == uid)))
        for r in rows:
            u = s.get(Editor, r.user_id)
            if u is not None:
                u.pages = " ".join(k for k in u.pages.split() if k != f"{r.platform}:{r.name}")
            r.state, r.user_id = "old", 0
        return len(rows)


def _shown(r: EdLogin) -> dict:
    if r.platform == WACC:
        return {"plat": WACC, "platform": "Whop", "name": r.name, "url": "", "label": r.name}
    p = pages_of(f"{r.platform}:{r.name}")[0]
    return {**p, "label": f"{p['platform']} @{r.name}"}


def whop_of(uid: int) -> dict | None:
    """The Whop account this editor was given."""
    return next((r for r in logins(uid) if r["plat"] == WACC), None)


def logins(uid: int = 0) -> list[dict]:
    q = select(EdLogin).where(EdLogin.platform != WACC).order_by(EdLogin.state, EdLogin.id.desc())   # individual Whop: no Whop logins stored/given
    with db.Session() as s:
        return [{**_shown(r), "id": r.id, "state": r.state, "uid": r.user_id, "who": r.who, "given": r.given_at, "seen": r.seen_at, "pw": bool(r.secret)}
                for r in s.scalars(q.where(EdLogin.user_id == uid, EdLogin.state == "used") if uid else q)]


def claim(uid: int, pages: str) -> None:
    """The owner typed an editor's pages by hand: the list of logins follows."""
    keys = set(pages.split())
    for r in logins(uid):
        if r["plat"] != WACC and f"{r['plat']}:{r['name']}" not in keys:
            take_back(0, r["id"])
    with db.Session.begin() as s:
        u = s.get(Editor, uid)
        for r in s.scalars(select(EdLogin).where(EdLogin.state == "free")):
            if f"{r.platform}:{r.name}" in keys:
                r.state, r.user_id, r.who, r.given_at, r.seen_at = "used", uid, u.username, db.utcnow(), None


def cash_out(uid: int = 0) -> int:
    """The owner takes the money out of Whop (uid: only out of that editor's account): remember what each post had earned,
    so later earnings wait for the next cash-out."""
    total = 0
    q = select(EdPost).join(Editor, Editor.id == EdPost.user_id).where(EdPost.status == "approved", Editor.owner_poster == 0)
    with db.Session.begin() as s:
        for p in s.scalars(q.where(EdPost.user_id == uid) if uid else q):
            p.sent = _worth(p.views, p.rate)
            total += max(0, p.sent - p.freed)
    return total


def to_arrive(coming: bool = False) -> dict:
    """{campaign: cents of the editors} whose money didn't reach the owner yet. coming = only what was cashed out and is on the way."""
    out: dict = {}
    with db.Session() as s:
        for camp, v, r, f, sent in s.execute(select(EdPost.camp, EdPost.views, EdPost.rate, EdPost.freed, EdPost.sent).join(Editor, Editor.id == EdPost.user_id).where(EdPost.status == "approved", Editor.owner_poster == 0)):
            if (n := min(_worth(v, r), int(sent) if coming else 1 << 60) - int(f)) > 0:
                out[camp] = out.get(camp, 0) + n
    return out


def arriving(coming: bool = False) -> list[dict]:
    """The same per editor, with the Whop account they were given."""
    out: dict = {}
    with db.Session() as s:
        for uid, v, r, f, sent in s.execute(select(EdPost.user_id, EdPost.views, EdPost.rate, EdPost.freed, EdPost.sent).join(Editor, Editor.id == EdPost.user_id).where(EdPost.status == "approved", Editor.owner_poster == 0)):
            if (n := min(_worth(v, r), int(sent) if coming else 1 << 60) - int(f)) > 0:
                out[uid] = out.get(uid, 0) + n
        names = dict(s.execute(select(Editor.id, Editor.username)).all())
    acc = {r["uid"]: r["name"] for r in logins() if r["plat"] == WACC and r["state"] == "used"}
    return [{"uid": i, "user": names.get(i, "?"), "acc": acc.get(i, ""), "cents": n} for i, n in sorted(out.items(), key=lambda x: -x[1])]


def arrived(camp: str | None, uid: int = 0) -> tuple[int, list[tuple[int, str]]]:
    """The money is with the owner (camp None = of every campaign, uid 0 = of every editor): the editors can ask for their part."""
    total, who, way = 0, set(), cfg()["way"]
    with db.Session.begin() as s:
        q = select(EdPost).join(Editor, Editor.id == EdPost.user_id).where(EdPost.status == "approved", Editor.owner_poster == 0)
        q = q.where(EdPost.user_id == uid) if uid else q
        for p in s.scalars(q if camp is None else q.where(EdPost.camp == camp)):
            n = min(_worth(p.views, p.rate), p.sent) if way else _worth(p.views, p.rate)
            if n > p.freed:
                total += n - p.freed
                p.freed = n
                who.add(p.user_id)
        ids = list(s.execute(select(Editor.id, Editor.dc_id).where(Editor.id.in_(who), Editor.dc_id.is_not(None)))) if who else []
        ids = [(i, d) for i, d in ids]
    return total, ids


def missing(p: EdPost, tier: int) -> str:
    """What a sent post still lacks to be tracked."""
    out = []
    if p.platform != "youtube" and p.said_at is None and not p.said and not p.views:
        out.append("the views")
    if tier and p.tier < 0 and not p.proof:
        out.append("the audience (Tier 1 analytics)")
    return " and ".join(out)


MISS_MAX = 3


def strict() -> tuple[list[dict], list[dict]]:
    """The 24-hour rule. Returns (editors to warn, editors paused now). A pause can be lifted; only the owner bans for good."""
    c = cfg()
    if not c["strict"]:
        return [], []
    own = {str(i) for i in OWNER_IDS}
    now, start = db.utcnow(), dt.datetime.fromtimestamp(c["since"] or time.time(), dt.timezone.utc).replace(tzinfo=None)
    limit, warn, out = dt.timedelta(hours=c["strict"]), [], []
    with db.Session.begin() as s:
        for u in s.scalars(select(Editor).where(Editor.status == "approved")):
            if u.dc_id in own or u.owner_poster:
                continue
            why, tell = "", []
            for p in s.scalars(select(EdPost).where(EdPost.user_id == u.id, EdPost.status.in_(("pending", "approved")), EdPost.created_at > start)):          # not the posts from before this rule
                lack = missing(p, c["tier"])
                age = now - max([p.created_at] + ([u.let_at] if u.let_at else []))
                if lack and age > limit:
                    why = why or f"You didn't send {lack} of this post within {c['strict']} hours: {p.url}"[:200]
                elif lack and age > limit / 2 and not p.warned:
                    p.warned = 1
                    tell.append(f"{p.url}\nMissing: {lack}. {max(1, int((limit - age).total_seconds() // 3600))} h left.")
            if not why and u.missed >= MISS_MAX:
                why = f"You took {u.missed} clips and sent no link in time."
            if why:
                u.status, u.late = "paused", why
                out.append({"id": u.id, "dc": u.dc_id or "", "user": u.username, "why": why})
            elif tell:
                warn.append({"dc": u.dc_id or "", "text": "\n\n".join(tell)})
    return warn, out


def standings(month: str = "") -> list[dict]:
    """Approved editors by confirmed views this month. Usernames and views only: earnings stay private."""
    month = month or month_now()
    with db.Session() as s:
        got: dict = {}
        for uid, _, _, v, rate in s.execute(_counted().where(EdViews.month == month)):
            g = got.setdefault(uid, [0, 0])
            g[0] += v
            g[1] += _worth(v, rate)
        rows = [{"id": i, "name": n, "views": max(0, got.get(i, [0, 0])[0]), "cents": got.get(i, [0, 0])[1]}
                for i, n in s.execute(select(Editor.id, Editor.username).where(Editor.status == "approved", Editor.owner_poster == 0))]
    rows.sort(key=lambda r: (-r["views"], r["name"]))
    top, rank, last = max([r["views"] for r in rows] + [1]), 0, None
    for n, r in enumerate(rows, 1):
        if r["views"] != last:
            rank, last = n, r["views"]
        r["rank"], r["w"] = (rank if r["views"] else 0), round(r["views"] / top * 100, 1)
    return rows


def posts(uid: int = 0, status: str = "", limit: int = 100) -> list[dict]:
    q = select(EdPost, Editor.username, Editor.pages, Editor.full_name, Editor.discord, Editor.owner_poster).join(Editor, Editor.id == EdPost.user_id)
    if uid:
        q = q.where(EdPost.user_id == uid)
    if status == "whop":        # links the owner still has to submit on Whop, oldest first
        q = q.where(EdPost.status == "pending", EdPost.whop_at.is_(None)).order_by(EdPost.id)
    if status == "proof":
        q = q.where(EdPost.proof_new == 1, (EdPost.status == "approved") | (EdPost.status == "pending") & EdPost.whop_at.is_not(None)).order_by(EdPost.proof_at)
    if status == "progress":    # every video of the last 30 days
        q = q.where(EdPost.status != "rejected", EdPost.created_at > db.utcnow() - dt.timedelta(days=30))
    if status == "check":       # submitted posts, and new numbers typed for approved ones
        q = q.where(((EdPost.status == "pending") & EdPost.whop_at.is_not(None)) | ((EdPost.status == "approved") & (EdPost.said > 0) & (EdPost.said != EdPost.views) & (EdPost.platform != "youtube")))
    linked: dict = {}
    mine = cfg()["mine"]
    for a in [] if mine else accounts(uid, "ok"):
        linked[a["uid"]] = linked.get(a["uid"], "") + f" {a['plat']}:{a['name']}"
    with db.Session() as s:
        clips = {c.id: c for c in s.scalars(select(EdClip))}
    with db.Session() as s:
        rows = [{"id": p.id, "user": n, "nick": nick, "discord": disc, "uid": p.user_id, "plat": p.platform, "platform": PLATFORMS[p.platform],
                 "url": p.url, "title": p.title, "channel": p.channel, "status": p.status, "reason": p.reason,
                 "views": p.views, "said": p.said, "confirmed_views": p.confirmed_views, "checked_at": p.checked_at, "cents": _worth(p.views, p.rate) if p.status == "approved" else 0,
                 "proof": p.proof, "proof_new": p.proof_new, "tier": p.tier, "tier_said": p.tier_said, "whop": p.whop_at, "handle": p.handle, "camp": p.camp, "auto": p.auto_state, "auto_err": p.auto_err, "auto_tries": p.auto_tries, "wrong": mine and not pg or wrong_page(pg + linked.get(p.user_id, ""), p.platform, p.handle),
                 "owner": bool(ownp), "clip": (clips[p.clip_id].title or "Raw clip") if p.clip_id in clips else "", "clip_id": p.clip_id, "match": match_check(s, p) if p.status != "rejected" else "", "mins": int((db.utcnow() - p.created_at).total_seconds() // 60), "left": max(0, 30 - int((db.utcnow() - p.created_at).total_seconds() // 60)),
                 "at": p.created_at} for p, n, pg, nick, disc, ownp in s.execute(q.order_by(EdPost.id.desc()).limit(limit))]
    known, now = progress([r["id"] for r in rows]), db.utcnow()
    for r in rows:
        cv = r["confirmed_views"] if r["confirmed_views"] is not None and r["confirmed_views"] >= 0 else (r["views"] if r["status"] == "approved" and r["checked_at"] else -1)   # posts confirmed before confirmed_views existed
        awaiting = r["status"] == "approved" and cv >= 0 and ((r["plat"] != "youtube" and r["said"] > 0 and r["said"] != cv) or (r["plat"] == "youtube" and r["said"] > cv))
        r["confirmed"] = r["status"] == "approved" and cv >= 0 and not awaiting
        r["confirmed_views"] = cv if r["confirmed"] else 0
        o = known.get(r["id"], {"steps": [], "at": None, "seen": ""})
        r["steps"], r["seen"] = o["steps"], o["seen"]
        r["stale"] = (r["plat"] != "youtube" and r["status"] != "rejected" and r["at"] > now - dt.timedelta(days=STEP_DAYS)
                      and (now - o["at"] > dt.timedelta(hours=24) if o["at"] else r["mins"] > 60))
    return rows


def kind_of_file(head: bytes) -> str:
    """The real type of an uploaded file, from its first bytes. '' = not a video or picture we take."""
    if head[4:8] == b"ftyp":
        return "mov" if head[8:10] == b"qt" else "mp4"
    if head[:4] == b"\x1aE\xdf\xa3":
        return "webm"
    if head[:3] == b"\xff\xd8\xff":
        return "jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    return "webp" if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else ""


def drop_file(name: str) -> None:
    if re.fullmatch(r"(?:id-face-|clip-|clipthumb-)?[0-9a-f]{32}\.[a-z0-9]{3,4}", name or ""):
        with contextlib.suppress(OSError):
            os.remove(os.path.join(FILES, name))


def last_proof(uid: int, plat: str):
    """This editor's newest demographics for the platform, when they are at most 7 days old: (file or link, percent), or None."""
    with db.Session() as s:
        p = s.scalars(select(EdPost).where(EdPost.user_id == uid, EdPost.platform == plat, EdPost.proof != "", EdPost.proof_at > db.utcnow() - dt.timedelta(days=7))
                      .order_by(EdPost.proof_at.desc()).limit(1)).first()
        return (p.proof, p.tier if p.tier >= 0 else p.tier_said) if p is not None else None


def reuse_proof(uid: int, pid: int, old: tuple[str, int]) -> None:
    """The same recording for another post, as its own file, so deleting one never breaks the other. Its age stays."""
    name, tier = old
    new = name
    if not name.startswith("https://"):
        new = f"{secrets.token_hex(16)}.{name.rsplit('.', 1)[-1]}"
        try:
            os.link(os.path.join(FILES, name), os.path.join(FILES, new))
        except OSError:
            shutil.copyfile(os.path.join(FILES, name), os.path.join(FILES, new))
    with db.Session.begin() as s:
        at = s.scalar(select(EdPost.proof_at).where(EdPost.user_id == uid, EdPost.proof == name))
        p = s.get(EdPost, pid)
        p.proof, p.proof_at, p.proof_new, p.tier_said, p.tier = new, at or db.utcnow(), 1, tier, -1


def keep_proof(uid: int, pid: int, src, link: str, tier: int) -> str:
    """Save the analytics of one post: an uploaded recording or a link to it. Returns '' or why not."""
    name = ""
    if src is not None:
        ext = kind_of_file(src.read(16))
        if not ext:
            return "Send a screen recording (mp4, mov, webm) or a picture (jpg, png, webp)."
        os.makedirs(FILES, exist_ok=True)
        if shutil.disk_usage(FILES).free < 3 * 1024**3:
            return "The server has no room for files right now. Put the recording in Google Drive and paste the link."
        src.seek(0)
        name = f"{secrets.token_hex(16)}.{ext}"
        with open(os.path.join(FILES, name), "wb") as out:
            shutil.copyfileobj(src, out, 1 << 20)
    with db.Session.begin() as s:
        p = s.get(EdPost, pid)
        if p is None or p.user_id != uid or p.status == "rejected":
            drop_file(name)
            return "That post can't take analytics."
        old = p.proof
        p.proof, p.proof_at, p.proof_new, p.tier_said, p.tier = name or link, db.utcnow(), 1, tier, -1
    drop_file(old)
    return ""


SHOTS, SHOTS_MAX = 3, 40 * 1024 * 1024


def keep_shots(files: list) -> tuple[list[str], str]:
    """Save the pictures (or a recording) of an applicant's theme page: (file names, why not)."""
    kinds_ = []
    for x in files:
        kinds_.append(kind_of_file(x.file.read(16)))
        x.file.seek(0)
    if not all(kinds_):
        return [], "The theme page proof must be pictures (jpg, png, webp) or a screen recording (mp4, mov, webm)."
    os.makedirs(FILES, exist_ok=True)
    if shutil.disk_usage(FILES).free < 3 * 1024**3:
        return [], "The server has no room for files right now. Try again later or tell the owner."
    names = []
    for x, ext in zip(files, kinds_):
        names.append(f"{secrets.token_hex(16)}.{ext}")
        with open(os.path.join(FILES, names[-1]), "wb") as out:
            shutil.copyfileobj(x.file, out, 1 << 20)
    return names, ""


def drop_shots(uid: int) -> None:
    with db.Session.begin() as s:
        u = s.get(Editor, uid)
        if u is not None and u.shots:
            for n in u.shots.split(","):
                drop_file(n)
            u.shots = ""


EDIT_MARKS = (b"photoshop", b"adobe", b"gimp", b"canva", b"picsart", b"pixlr", b"snapseed", b"lightroom", b"facetune", b"remini", b"fotor", b"inshot", b"capcut", b"remove.bg", b"befunky", b"photopea", b"paint.net", b"midjourney", b"dall-e", b"stable diffusion")


def live_photo(value) -> bytes:
    """The LIVE-camera Face ID capture sent by the browser as a JPEG data URL.
    There is no manual upload/gallery for this photo; anything else is refused."""
    text = str(value or "")
    head, sep, body = text.partition(",")
    if head != "data:image/jpeg;base64" or not sep or not body or len(body) > 22 * 1024 * 1024:
        return b""
    try:
        return base64.b64decode(body, validate=True)
    except Exception:  # noqa: BLE001
        return b""


def face_check(data: bytes) -> tuple[list[str], str]:
    """Clarity + anti-edit gate for the live Face ID capture: (owner notes, why not).
    DAPAT CLEAR: too dark, glare, blurry/low-detail or small captures are refused
    with a retake message. Heuristics only -- not biometric liveness/face-match;
    the owner still compares the face and the ID by eye."""
    head = (data[:262144] + data[-65536:]).lower()
    marks = sorted({m.decode() for m in EDIT_MARKS if m in head})
    if marks:
        return [f"editing software trace: {', '.join(marks)}"], ("Your Face ID capture looks edited (" + ", ".join(marks) +
                "). Edited, filtered or AI photos are not accepted. Retake it LIVE here, no edits, no filter, no crop.")
    try:
        import io
        from PIL import Image, ImageFilter, ImageStat
        img = Image.open(io.BytesIO(data))
        img.verify()
        img = Image.open(io.BytesIO(data)).convert("L")
    except Exception:  # noqa: BLE001
        return [], "Your Face ID capture could not be read. Retake it LIVE here, clear and bright."
    w, h = img.size
    if min(w, h) < 720 or max(w, h) < 960:
        return [f"low resolution {w}x{h}"], (f"Your Face ID capture is too small ({w}x{h}), so the ID text may not be readable. "
                "DAPAT CLEAR: use the back/front camera closer, face + ID big in frame, then Retake LIVE.")
    small = img.resize((320, max(1, round(320 * h / w))))
    stat = ImageStat.Stat(small)
    mean, spread = stat.mean[0], stat.stddev[0]
    detail = ImageStat.Stat(small.filter(ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128))).stddev[0]  # Laplacian: blur collapses this
    notes = [f"live camera capture in browser, no manual upload", f"{w}x{h}", f"brightness {mean:.0f}", f"detail {detail:.1f}"]
    if mean < 45:
        return notes, "Your Face ID capture is too dark. DAPAT CLEAR: face a bright light/window, no shadow on face or ID, then Retake LIVE."
    if mean > 232:
        return notes, "Your Face ID capture is too bright/glare, the ID text is washed out. Move away from direct light, tilt the ID a little, then Retake LIVE."
    if spread < 16 or detail < 10:
        return notes, "Your Face ID capture is blurry or low-detail. DAPAT CLEAR: hold the phone steady, clean the lens, ID close and readable, then Retake LIVE."
    return notes, ""


def keep_face(data: bytes) -> tuple[str, str, str, str]:
    """Save the one live Face ID capture: (file name, hash, owner notes, why not)."""
    if not data or kind_of_file(data[:16]) != "jpg":
        return "", "", "", "Capture your Face ID with the LIVE camera here. Manual upload/gallery is not accepted."
    if len(data) > 15 * 1024 * 1024:
        return "", "", "", "Your Face ID capture is over 15 MB. Retake it LIVE here."
    if len(data) < 40_000:
        return "", "", "", "Your Face ID capture is too small/compressed to read. DAPAT CLEAR: retake LIVE, closer and brighter."
    notes, why = face_check(data)
    if why:
        return "", "", "", why
    os.makedirs(FILES, exist_ok=True)
    if shutil.disk_usage(FILES).free < 3 * 1024**3:
        return "", "", "", "The server has no room for files right now. Try again later or tell the owner."
    name = f"id-face-{secrets.token_hex(16)}.jpg"
    with open(os.path.join(FILES, name), "wb") as out:
        out.write(data)
    return name, hashlib.sha256(data).hexdigest(), ("Face ID: " + ", ".join(notes))[:600], ""


def owner_drive_user() -> str:
    return db.get_setting("owner_member", "") or os.getenv("OWNER_MEMBER", "") or "david_5522"


def id_drive_copy(username: str, names: list) -> tuple[str, str]:
    """Copy the live Face ID capture to Dave's Drive folder, subfolder per poster,
    file <username>-face-id.jpg. Private server copy stays as fallback.
    Returns (drive file id, owner note). Never blocks the application: when the
    owner Drive is not linked / folder not allowed, it is marked pending."""
    face = next((n for n in names if n.startswith("id-face-")), names[0] if names else "")
    if not face:
        return "", ""
    owner, folder = owner_drive_user(), cfg()["iddrive"]
    if not gdrive.status(owner)["linked"]:
        return "", f"Drive copy pending: link Google Drive on the main website as {owner}, allow the Face ID folder, then Settings > Send Face ID photos to Drive."
    path = os.path.join(FILES, face)
    if not os.path.isfile(path):
        return "", "Drive copy pending: Face ID file missing on server."
    try:
        with open(path, "rb") as fh:
            got = gdrive.upload_into(owner, folder, username, f"{username}-face-id.jpg", fh.read(), "image/jpeg")
        return got["id"], f"Face ID saved to owner Drive / {username} / {username}-face-id.jpg"
    except Exception as e:  # noqa: BLE001
        return "", f"Drive copy pending: {str(e)[:160]} (allow the Face ID folder on Google's page, then Settings > Send Face ID photos to Drive)"


def id_drive_drop(drive_file_id: str) -> None:
    if drive_file_id:
        try:
            gdrive.delete_file(owner_drive_user(), drive_file_id)
        except Exception:  # noqa: BLE001
            pass


CLIP_MAX = 200 * 1024 * 1024


def clip_drive_copy(path: str, name: str, mime: str) -> str:
    """Copy an owner-uploaded clip to the owner's Drive (Owner clips folder).
    Returns the Drive file id, or "pending" when Drive is not linked / fails.
    The private server copy always stays, so posters are never blocked."""
    owner = owner_drive_user()
    try:
        if not gdrive.status(owner)["linked"]:
            return "pending"
        return gdrive.upload(owner, name, path, mime, folder_name="Owner clips")["id"]
    except Exception:  # noqa: BLE001
        return "pending"


def drop_clip_files(rows) -> None:
    """Delete owner-uploaded clip files + thumbnails + Drive copies."""
    for file_name, thumb, drive_id_ in rows:
        drop_file(file_name)
        drop_file(thumb)
        if drive_id_ and drive_id_ != "pending":
            id_drive_drop(drive_id_)


def make_clip_thumb(path: str) -> str:
    """One frame as the clip thumbnail, or '' when ffmpeg can't read it."""
    name = f"clipthumb-{secrets.token_hex(16)}.jpg"
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", path, "-frames:v", "1",
                        "-vf", "scale=480:-2", os.path.join(FILES, name)],
                       capture_output=True, timeout=60, check=True)
        return name if os.path.getsize(os.path.join(FILES, name)) > 1000 else ""
    except Exception:  # noqa: BLE001
        drop_file(name)
        return ""


def id_owner_of(id_hash: str, uid: int = 0) -> str:
    """Username already using this exact Face ID capture, '' when nobody (or only uid)."""
    if not id_hash:
        return ""
    with db.Session() as s:
        return s.scalar(select(Editor.username).where(Editor.id_hash == id_hash, Editor.id != uid)) or ""


def drop_id(uid: int) -> None:
    """Delete the Face ID capture on the server AND its Drive copy."""
    with db.Session.begin() as s:
        u = s.get(Editor, uid)
        if u is not None and (u.id_files or u.id_drive):
            for n in u.id_files.split(",") if u.id_files else []:
                drop_file(n)
            u.id_files = ""
            drive_file_id, u.id_drive = u.id_drive, ""
        else:
            drive_file_id = ""
    id_drive_drop(drive_file_id)


def old_files() -> None:
    """Recordings are kept 30 days, then deleted. The confirmed number stays."""
    now = db.utcnow()
    with db.Session() as s:         # applications: 30 days too, or 7 days when Discord was never linked
        late = [i for i in s.scalars(select(Editor.id).where(Editor.shots != "", (Editor.created_at < now - dt.timedelta(days=30)) & (Editor.status != "pending")
                | (Editor.created_at < now - dt.timedelta(days=7)) & Editor.dc_id.is_(None)))]
    for i in late:
        drop_shots(i)
    with db.Session.begin() as s:
        for p in s.scalars(select(EdPost).where(EdPost.proof != "", EdPost.proof_at < db.utcnow() - dt.timedelta(days=30)).limit(500)):
            drop_file(p.proof)
            p.proof, p.proof_new = "", 0


def add_post(uid: int, link: str, clip_id: int, said: int, done: bool = False) -> str:
    """Save a post (done: the editor already submitted it on Whop). Returns '' or why not."""
    plat, key, url = clipfinder.parse_link(link)
    if plat not in PLATFORMS or not web_link(url if url.startswith("http") else "https://" + url):
        return "Paste the link of your Instagram reel, TikTok or YouTube post."
    url = url if url.startswith("http") else "https://" + url
    uniq = f"{plat[:2]}:{hashlib.sha1(key.encode()).hexdigest()}"
    title = channel = by = ""
    views = 0
    if plat == "youtube":
        got = youtube([key], True)
        if got is not None:
            if key not in got:
                return "YouTube can't find that video. Make sure it is public, then send it again."
            title, channel, views, by = got[key]
    elif plat == "tiktok":
        d = clipfinder._tiktok_oembed(url)
        title, channel = d.get("title", ""), d.get("channel", "")
        m = re.search(r"tiktok\.com/@([\w.\-]+)", url)
        by = m[1] if m else d.get("handle", "")
    try:
        with db.Session.begin() as s:
            c = s.get(EdClip, clip_id) if clip_id else None
            if c is None or c.taken_by != uid:
                return "Mismatch: choose the exact clip you took. Only that clip can be submitted."
            if s.scalar(select(EdPost.id).where(EdPost.clip_id == c.id, EdPost.status != "rejected").limit(1)):
                return "Mismatch: that clip already has a submission. One submission per taken clip."
            if not cfg()["mine"]:
                accs = [a for a in s.scalars(select(EdAccount).where(EdAccount.user_id == uid, EdAccount.status == "ok")) if a.platform == plat]
                if not accs:
                    return f"Add your {PLATFORMS[plat]} page in Profile first, then post on that page."
                if by and by.lower() not in {a.name.lower() for a in accs}:
                    return "Mismatch: that post is not on your declared page. Post on your Profile page."
            p = EdPost(user_id=uid, clip_id=c.id, camp=c.camp, platform=plat, key=uniq,
                         url=url[:600], title=title[:300], channel=channel[:200], handle=by[:60], said=views or said or 0, said_at=db.utcnow() if said is not None else None, whop_at=db.utcnow() if done else None)
            s.add(p)
            s.flush()
            if views or said is not None:
                step(s, p, views or said or 0)
    except IntegrityError:
        return "That post was already sent."
    return ""


def youtube(ids: list[str], names: bool = False):
    """{video id: (title, channel, views, @handle)} from the official API, or None when it can't be asked."""
    if not clipfinder.api_key():
        return None
    out = {}
    try:
        chans: dict = {}
        for i in range(0, len(ids), 50):
            d = clipfinder._get("videos", {"part": "snippet,statistics", "id": ",".join(ids[i:i + 50])})
            clipfinder._spend(1)
            if names and d.get("items"):
                c = clipfinder._get("channels", {"part": "snippet", "id": ",".join({v["snippet"].get("channelId", "") for v in d["items"]})})
                clipfinder._spend(1)
                chans = {x["id"]: x["snippet"].get("customUrl", "").lstrip("@") for x in c.get("items", [])}
            for v in d.get("items", []):
                out[v["id"]] = (v["snippet"].get("title", ""), v["snippet"].get("channelTitle", ""),
                                int(v.get("statistics", {}).get("viewCount", 0) or 0),
                                chans.get(v["snippet"].get("channelId", ""), ""))
    except Exception as e:  # noqa: BLE001
        log.warning("YouTube views: %s", str(e)[:150])
        return None
    return out


def refresh_youtube() -> int:
    """New view counts for every YouTube post of the last 90 days. Only shown: the owner confirms the views that pay,
    because a campaign pays a clip up to a maximum and earnings must never grow past that by themselves."""
    since = db.utcnow() - dt.timedelta(days=90)
    with db.Session() as s:
        rows = [(p.id, clipfinder.parse_link(p.url)[1]) for p in s.scalars(select(EdPost).where(
            EdPost.platform == "youtube", EdPost.status != "rejected", EdPost.created_at > since).limit(5000))]
    got = youtube([k for _, k in rows]) if rows else {}
    n = 0
    for pid, k in rows:
        if got and k in got:
            with db.Session.begin() as s:
                p = s.get(EdPost, pid)
                if p is None:
                    continue
                p.said, p.checked_at = got[k][2], db.utcnow()
                step(s, p, p.said)
                n += 1
    return n


def rate_for(s, uid: int, camp: str = "") -> int:
    """Cents per 1,000 views: the campaign's own pay first, then the editor's own rate, then the usual one.
    OWNER posts keep 100% of the campaign pay, never the poster share."""
    u = s.get(Editor, uid)
    if gross := camp_pay().get(camp, 0):
        return gross if u is not None and u.owner_poster else round(gross * cfg()["share"] / 100)
    if u is not None and u.owner_poster:
        return cfg()["gross"] or cfg()["rate"]
    return (u.rate if u is not None and u.rate else 0) or cfg()["rate"]


def fill_rates() -> int:
    """Posts approved while no rate was set earn 0. Once there is a rate they get it; every other approved post keeps its own."""
    n = 0
    with db.Session.begin() as s:
        for p in s.scalars(select(EdPost).where(EdPost.status == "approved", EdPost.rate == 0)):
            p.rate = rate_for(s, p.user_id, p.camp)
            n += p.rate > 0
    return n


_BG: set = set()


def hello(got: list[str], c: dict) -> str:
    """What an accepted editor gets, for the Discord message."""
    pages = [g for g in got if not g.startswith("Whop ")]
    out = ["💜 Individual Whop: use your OWN Whop/Content Rewards account (sign in there with your email code; we never ask your Whop username or password). Take a clip here, post it on your own page, submit it on your Whop, then send the same link + analytics here. It must match the clip you took. Campaign money lands with you: keep 40%, send the owner 60% after fees with proof."]
    if pages:
        out.append(f"Your page: {', '.join(pages)}. Its login is in your Profile.")
    if not c["mine"]:
        out.append(f"Add your posting page: {PUBLIC_URL}{B}/profile#accounts")
    return "\n".join(out + [""]) if out else ""


def ready_dm(got: list[str]) -> tuple[str, str]:
    acc = next((g[5:] for g in got if g.startswith("Whop ")), "")
    if acc:
        return "💜 Use your own Whop", "Sign in on Whop/Content Rewards with your email code. We never ask your Whop username or password."
    return "📄 You have a page now", f"{', '.join(got)}\nIts login is in your Profile: {PUBLIC_URL}{B}/profile#accounts"


def next_out() -> dict:
    c = cfg()
    at = (c["out"] or time.time()) + c["every"] * 86400
    return {"at": dt.datetime.fromtimestamp(at, TZ), "days": max(0, int((at - time.time()) // 86400) + 1) if at > time.time() else 0, "stamp": at}


def later(fn, *a) -> None:
    """Something slow, done behind the page."""
    t = asyncio.create_task(run(fn, *a))
    _BG.add(t)
    t.add_done_callback(lambda t: (_BG.discard(t), t.cancelled() or t.exception()))


def tell_owner(title: str, text: str) -> None:
    """A Discord message to the owner, sent behind the page so nobody waits for it."""
    def send():
        for uid in OWNER_IDS:
            ok, why = bridge.dm(uid, title, text)
            if not ok:
                log.warning("Discord message to the owner: %s", str(why)[:150])
    if OWNER_IDS and bridge.ready():
        t = asyncio.create_task(run(send))
        _BG.add(t)
        t.add_done_callback(lambda t: (_BG.discard(t), t.cancelled() or t.exception()))


# ---------------- web ----------------
templates = Jinja2Templates(directory=["templates/editors", "templates"])       # the second for the main website's animated guide
templates.env.filters.update(with_nonce=lambda html, n: Markup(str(html).replace("<script>", f'<script nonce="{n}">')), short=short, commas=lambda n: f"{int(n or 0):,}",
                             day=lambda v: v.replace(tzinfo=dt.timezone.utc).astimezone(TZ).strftime("%b %d, %Y") if v else "—")
templates.env.globals.update(pages_of=pages_of, clock=lambda t: dt.datetime.fromtimestamp(t, TZ).strftime("%I:%M %p").lstrip("0"),
                             site=SITE, B=B, PLATFORMS=PLATFORMS, MIN_AGE=MIN_AGE)

_HITS: dict[str, list[float]] = {}


def limited(key: str, most: int, per: int) -> bool:
    now = time.time()
    if len(_HITS) > 5000:
        for k in [k for k, v in _HITS.items() if not v or now - v[-1] > 3600]:
            _HITS.pop(k, None)
    got = [t for t in _HITS.get(key, []) if now - t < per]
    full = len(got) >= most
    if not full:
        got.append(now)
    _HITS[key] = got
    return full


def who(request: Request) -> str:
    """Real client IP behind Caddy: last X-Forwarded-For entry (appended by our
    proxy, not spoofable), validated. Was the proxy's own address for everyone,
    which made IP bans hit nobody / everybody at once."""
    import ipaddress
    def _valid(v: str) -> str:
        try:
            return str(ipaddress.ip_address((v or "").strip().strip('"').strip("[]")))
        except ValueError:
            return ""
    xff = [x for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
    if xff and (ip := _valid(xff[-1])):
        return ip
    if ip := _valid(request.headers.get("x-real-ip", "")):
        return ip
    return _valid(request.client.host if request.client else "") or "?"


def csrf(request: Request) -> str:
    if not request.session.get("csrf"):
        request.session["csrf"] = secrets.token_urlsafe(24)
    return request.session["csrf"]


def flash(request: Request, text: str, good: bool = False) -> None:
    request.session["flash"] = [text, good]


def go(path: str) -> RedirectResponse:
    return RedirectResponse(B + path, 303)


async def form_of(request: Request):
    f = await request.form()
    ok = request.session.get("csrf", "")
    if not ok or not hmac.compare_digest(str(f.get("csrf", "")).encode(), ok.encode()):
        flash(request, "The page was open too long. Please try again.")
        return None
    return f


async def page(request: Request, name: str, status: int = 200, **kw):
    c = await run(cfg)
    kw.update(csrf=csrf(request), flash=request.session.pop("flash", None), cfg=c, owner=is_owner(request),
              money=lambda v: money(v, c["cur"]), month=month_name(month_now()), path=request.url.path.removeprefix(B), nonce=request.scope.get("nonce", ""))
    u = kw.get("me")
    kw["guide"] = "" if name in ("terms.html", "split.html", "banned.html", "login.html", "owner_login.html") else "owner" if name.startswith("owner") else "post" if u is not None and u.status == "approved" and u.dc_id else "join"
    return templates.TemplateResponse(request, name, kw, status_code=status)


def owner_mark() -> str:
    return hmac.new(SECRET_KEY.encode(), ("editors-owner:" + ADMIN_PASSWORD).encode(), hashlib.sha256).hexdigest()[:40]


def is_owner(request: Request) -> bool:
    return bool(ADMIN_PASSWORD) and hmac.compare_digest(str(request.session.get("owner", "")), owner_mark())


async def me(request: Request):
    uid = request.session.get("ed")
    u = await run(get_editor, uid) if uid else None
    tok = request.cookies.get(DEV_COOKIE, "")
    if u is not None and (not await run(still_welcome, u) or await run(gateway.is_device_banned, hashlib.sha256(tok.encode()).hexdigest() if tok else "", who(request))):
        u = None
    if u is not None and getattr(u, "owner_poster", 0) and not is_owner(request):
        u = None   # the OWNER profile only works inside the owner login session
    if u is None or u.ver != request.session.get("ver") or not (u.status in ("approved", "pending") or u.status == "paused" and u.late):
        for k in ("ed", "ver"):
            request.session.pop(k, None)
        return None
    return u


def editor_page(fn):
    """Only for approved editors; people still waiting see the waiting page."""
    async def inner(request: Request):
        u = await me(request)
        if u is None and is_owner(request):
            u = await run(owner_profile)   # admin already logged in: link the OWNER profile
            if u is not None:
                request.session.update(ed=u.id, ver=u.ver)
        if u is None:
            return go("/login")
        if getattr(u, "owner_poster", 0):
            f = None
            if request.method == "POST" and (f := await form_of(request)) is None:
                return go(request.headers.get("x-back", "/clips"))
            return await fn(request, u, f)   # OWNER: no Discord/Face ID/split gate
        if not u.dc_id:
            return go("/link")
        if await run(whop_due, u):
            return go("/whop")
        if u.status != "approved":
            return go("/waiting")
        if u.id_status != "verified" and int(u.dc_id) not in OWNER_IDS:
            return go("/verify")   # Face ID first: no clips until the owner verified the live capture
        # Strict, same as members: approved is not enough. A poster must be in
        # the owner's Discord server, entered through this website (dc_joined
        # is only set by the website join). Someone else's invite never counts,
        # and leaving the server closes the work pages again.
        if int(u.dc_id) not in OWNER_IDS:
            home = request.url.path.rstrip("/") in ("", B)
            if not u.dc_joined:
                if not home:
                    flash(request, "Join the Discord server from Home first. An invite from someone else doesn't count.")
                    return go("/")
            elif await run(gateway.server_presence, int(u.dc_id)) is False:
                joined_at = u.dc_joined
                if joined_at.tzinfo is None:
                    joined_at = joined_at.replace(tzinfo=dt.timezone.utc)
                if (dt.datetime.now(dt.timezone.utc) - joined_at).total_seconds() > 900:
                    await run(change, u.id, dc_joined=None)
                    u.dc_joined = None
                    if not home:
                        flash(request, "You're not in the Discord server any more. Join again from Home.")
                        return go("/")
        if u.split != (await run(cfg))["share"]:
            return go("/split")
        f = None
        if request.method == "POST":
            if (f := await form_of(request)) is None:
                return go(request.headers.get("x-back", "/"))
        return await fn(request, u, f)
    return inner


def owner_page(fn):
    async def inner(request: Request):
        if not is_owner(request):
            return go("/owner/login")
        if not request.session.get("owner_poster"):
            u = await run(owner_profile)
            if u is not None:
                request.session.update(ed=u.id, ver=u.ver, owner_poster=1)
        f = None
        if request.method == "POST" and (f := await form_of(request)) is None:
            return go("/owner")
        return await fn(request, f)
    return inner


# ---------------- the gateway: device, place and Discord, the same rules and ban lists as the main website ----------------
DEV_COOKIE = "sdev"         # the main website's device cookie (same address, so it is one device for both)


def linked_posters() -> list[dict]:
    """Accepted posters with their Discord. The main website gives this to the bot, so it never kicks them."""
    from sqlalchemy import inspect
    look = inspect(db.engine)
    if not look.has_table("ed_users") or "dc_id" not in {c["name"] for c in look.get_columns("ed_users")}:
        return []           # this server doesn't have the editors' tables (yet)
    with db.Session() as s:
        return [{"id": i, "joined": bool(j)} for i, j in s.execute(select(Editor.dc_id, Editor.dc_joined).where(
            Editor.status == "approved", Editor.dc_id.is_not(None), Editor.owner_poster == 0))]


def poster_role() -> str:
    return cfg()["role"]


_ROLES: dict = {"at": -1e9, "v": []}


def server_roles() -> list[dict]:
    """The Discord server's roles for the Settings page (asked at most every 5 minutes)."""
    if time.monotonic() - _ROLES["at"] > 300 and bridge.ready():
        ok, got = bridge.call("roles", 8, guild_id=bridge.setting(bridge.GUILD_KEY))
        mine = (bridge.setting(bridge.ROLE_KEY), db.get_setting("gw_protect_role", ""))
        _ROLES.update(at=time.monotonic(), v=[x for x in got if x.get("id") not in mine] if ok and isinstance(got, list) else [])
    return _ROLES["v"]


def set_poster_role(dc_id: str, give: bool) -> None:
    role, guild = poster_role(), bridge.setting(bridge.GUILD_KEY)
    if dc_id and role and guild and bridge.ready():
        ok, why = bridge.send("add_role" if give else "remove_role", guild_id=guild, user_id=dc_id, role_id=role)
        if not ok:
            log.warning("poster role: %s", str(why)[:150])


def device_of(request: Request) -> dict:
    """Who is asking: address, device cookie (made when missing), hardware ID and a readable name."""
    tok, new = request.cookies.get(DEV_COOKIE, ""), ""
    if not 20 <= len(tok) <= 100:
        tok = new = secrets.token_urlsafe(32)
    hw = request.cookies.get("shw", "")
    ua = request.headers.get("user-agent", "")[:500]
    kind = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"), ("Mac", "Mac"), ("Linux", "Linux")) if k in ua), "Other")
    seen = next((n for k, n in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("CriOS", "Chrome"), ("Chrome/", "Chrome"), ("Safari/", "Safari")) if k in ua), "Browser")
    m = re.search(r"Android[^;)]*;\s*([^;)]+)", ua)
    _model = request.headers.get("sec-ch-ua-model", "").strip().strip('"')[:80]
    return {"ip": who(request)[:64], "dev": hashlib.sha256(tok.encode()).hexdigest(), "new": new, "hw": hw if re.fullmatch(r"[0-9a-f]{40}", hw) else "",
            "ua": ua, "platform": kind, "browser": seen, "label": f"{_model or (m[1].strip() if m else kind)} · {seen}"[:200]}


def keep_device(resp, d: dict):
    if d["new"]:
        resp.set_cookie(DEV_COOKIE, d["new"], max_age=60 * 60 * 24 * 400, httponly=True, secure=PUBLIC_URL.startswith("https://"), samesite="lax", path="/")
    return resp


def barred(d: dict) -> bool:
    """This device or network is on the owner's ban list."""
    return gateway.is_device_banned(d["dev"], d["ip"]) or bool(gateway.hw_ban_reason(d["hw"], d["ip"]))


def seen(d: dict, what: str, text: str) -> None:
    """A line in Device logs on the owner's dashboard."""
    db.add_device_log(d["platform"], d["browser"], d["label"], what, text[:300], "/editors", d["ua"], d["ip"])


def same_device(d: dict, but: int = 0) -> str:
    """The poster account already made on this phone or PC, or ''."""
    with db.Session() as s:
        q = select(Editor.username).where(Editor.id != but, (Editor.dev == d["dev"]) | ((Editor.hwid == d["hw"]) & (Editor.hwid != "") & (Editor.ip == d["ip"])))
        return s.scalar(q.limit(1)) or ""


def link_discord(uid: int, me: dict, d: dict) -> str:
    """Tie this Discord account to the poster, for good. Returns '' or why not."""
    geo = gateway.geolocate(d["ip"])
    place = gateway.location_text(geo)
    try:
        with db.Session.begin() as s:
            u = s.get(Editor, uid)
            if u is None:
                return "Your account is gone. Apply again."
            if u.dc_id:
                return "" if u.dc_id == str(me["id"]) else "Your account is already linked to another Discord account. It can't be changed."
            if int(me["id"]) in OWNER_IDS:
                # Owner's own Discord (OAuth-proved): move the link to this
                # poster account instead of "second account" ban/reject.
                for other in s.scalars(select(Editor).where(
                        Editor.dc_id == str(me["id"]), Editor.id != u.id)):
                    other.dc_id = None
                s.flush()
            u.dc_id, u.dc_pic, u.discord = str(me["id"]), str(me.get("avatar") or "")[:300], str(me.get("username") or me["name"])[:60]
            u.ip, u.place, u.isp, u.device, u.dev, u.hwid = d["ip"], place[:300], str(geo.get("isp") or "")[:200], d["label"], d["dev"], d["hw"]
            name = u.username
    except IntegrityError:
        return "That Discord account already belongs to another poster account. One person, one account."
    seen(d, "poster_linked", f"Poster {name} linked Discord {me['id']} ({me['name']}) · {place or 'location unknown'}")
    return ""


def owner_of_discord(uid: int) -> str:
    with db.Session() as s:
        return s.scalar(select(Editor.username).where(Editor.dc_id == str(uid))) or ""


def dc_banned(uid: int) -> bool:
    if uid in OWNER_IDS:
        return False
    if db.discord_user_is_banned(uid) or gateway.is_banned(uid):
        return True
    if bridge.ready():          # Discord's own ban list too
        ok, got = bridge.call("ban_check", 8, guild_id=bridge.setting(bridge.GUILD_KEY), user_id=str(uid))
        return bool(ok and isinstance(got, dict) and got.get("banned"))
    return False


def ban_poster(username: str, dc_id: int, dc_name: str, d: dict, reason: str, discord_too: bool) -> None:
    """On the main website's ban list: this device and network, and (discord_too) the Discord account, in the server as well.
    Stored as "poster:name", so lifting it never touches a member who happens to have the same username."""
    if dc_id in OWNER_IDS:
        return
    who_ = f"poster:{username}"[:40]
    if d["dev"] or d["ip"]:
        gateway.ban_device(d["dev"], d["ip"], who_, dc_id, d["label"], reason)
    gateway.hw_record(d["hw"], who_, d["ip"], True, reason)
    result = "website"
    if discord_too and dc_id:
        bid = gateway.add_ban(dc_id, who_, dc_name, reason)
        if bridge.ready():
            bridge.dm(dc_id, "🚫 You are banned", "Your poster account and this Discord account are banned. Only the owner can lift this.")
            ok, msg = bridge.ban(dc_id, reason)
            result = "banned in Discord" if ok else f"Discord: {msg}"
        gateway.set_ban_result(bid, result)
    if bridge.ready():
        bridge.log_line("hopin", f"🚫 **POSTER BANNED** · **{username}**" + (f" (<@{dc_id}>)" if dc_id else "") + f"\nReason: {reason}", 0xFF4D4D)


_OK: dict[int, float] = {}


def still_welcome(u) -> bool:
    """Asked at most once a minute for each poster: was this Discord account banned after they logged in?"""
    if not u.dc_id or int(u.dc_id) in OWNER_IDS or _OK.get(u.id, 0) > time.monotonic():
        return True
    if gateway.is_banned(int(u.dc_id)) or db.discord_user_is_banned(int(u.dc_id)):
        return False
    _OK[u.id] = time.monotonic() + 60
    return True


async def banned_page(request: Request):
    for k in ("ed", "ver"):
        request.session.pop(k, None)
    return await page(request, "banned.html", 403)


async def link_page(request: Request):
    u = await me(request)
    if u is None:
        return go("/login")
    return go("/") if u.dc_id else await page(request, "link.html", me=u, ready=await run(gateway.oauth_ready))


async def discord_go(request: Request):
    """To Discord's login. ?join: also ask to add them to the server (accepted posters only)."""
    u = await me(request)
    if u is None:
        return go("/login")
    if await form_of(request) is None:
        return go("/link")
    join = bool(u.dc_id)
    if join and u.status != "approved":
        return go("/waiting")
    if not await run(gateway.oauth_ready):
        flash(request, "Discord linking isn't set up yet. Tell the owner.")
        return go("/link" if not join else "/")
    st = "ed." + secrets.token_urlsafe(24)          # the main website's callback sends "ed." answers here
    request.session["dc"] = [st, join, int(time.time())]
    return RedirectResponse("https://discord.com/oauth2/authorize?" + urllib.parse.urlencode({
        "client_id": await run(gateway.client_id), "response_type": "code", "scope": "identify guilds.join" if join else "identify",
        "redirect_uri": gateway.redirect_uri(str(request.base_url)), "state": st, "prompt": "consent"}), 303)


async def discord_back(request: Request):
    u = await me(request)
    if u is None:
        return go("/login")
    st, join, at = request.session.pop("dc", None) or ("", False, 0)
    q, back = request.query_params, "/" if join else "/link"
    if q.get("error"):
        flash(request, "Discord was cancelled. Press the button to try again.")
        return go(back)
    if not st or not hmac.compare_digest(q.get("state", "").encode(), st.encode()) or not q.get("code") or time.time() - at > 900:
        flash(request, "That took too long. Press the button to try again.")
        return go(back)
    if limited(f"dc:{u.id}", 10, 600):
        flash(request, "Too many tries. Wait a few minutes.")
        return go(back)
    try:
        dc = await run(gateway.exchange_code, q["code"], str(request.base_url))
    except Exception as e:  # noqa: BLE001
        log.warning("Discord login: %s", str(e)[:150])
        flash(request, "Discord didn't answer correctly. Try again in a minute.")
        return go(back)
    d = device_of(request)
    tag = await run(gateway.blocked_tag, dc, await run(bridge.setting, bridge.GUILD_KEY)) if dc["id"] not in OWNER_IDS else ""
    why = ""
    if await run(dc_banned, dc["id"]):
        why = f"Banned Discord account {dc['id']} tried to come back with poster account '{u.username}'"
    elif tag:
        why = f"Tag ban: wears server tag {tag}"
    elif dc["id"] not in OWNER_IDS and not u.dc_id and (first := await run(owner_of_discord, dc["id"])):
        why = f"Tried to link Discord {dc['id']} that already belongs to poster '{first}' (second account)"
    if why:
        await run(ban_poster, u.username, dc["id"], dc["name"], d, why, bool(tag))
        await run(change, u.id, status="rejected", ver=u.ver + 1)
        await run(seen, d, "device_banned", why)
        tell_owner("🚫 Bypass blocked", f"Poster account {u.username}, Discord {dc['name']}\n{why}\nThe device and network are banned. Lift it here: {PUBLIC_URL}{B}/owner/banned")
        return await banned_page(request)
    if join:
        if str(dc["id"]) != u.dc_id:
            flash(request, "That is another Discord account. Use the one you linked.")
            return go("/")
        role = await run(poster_role)
        ok, msg = await run(bridge.call, "join_guild", guild_id=await run(bridge.setting, bridge.GUILD_KEY), user_id=u.dc_id,
                            access_token=(dc.get("token") or {}).get("access_token", ""), role_id=role or None)
        if ok:
            await run(change, u.id, dc_joined=db.utcnow())
        else:
            log.warning("join server: %s", str(msg)[:200])
        flash(request, "You're in the Discord server" + (" with your poster role." if role else ".") if ok else
              "Couldn't add you to the server. Try again in a minute, or tell the owner.", ok)
        return go("/")
    why = await run(link_discord, u.id, dc, d)
    if why:
        flash(request, why)
        return go("/link")
    if u.status == "pending":
        tell_owner("🆕 New poster application", f"{u.full_name} ({u.username}), Discord {dc['name']}\nAccept or reject: {PUBLIC_URL}{B}/owner")
    else:
        await run(set_poster_role, str(dc["id"]), True)
    flash(request, "Discord linked. It stays linked to this account.", True)
    return go("/")


_TICKETS: dict[str, float] = {}


def ticket_for(username: str, password: str) -> str:
    """The main login page took a poster's name and password: a pass for /editors/enter, good for 30 seconds. '' = no such poster."""
    u = by_name(username.lower()[:30])
    if u is None or getattr(u, "owner_poster", 0) or not check_pw(u.password_hash, password[:200]):
        return ""
    body = f"{u.id}.{u.ver}.{int(time.time())}.{secrets.token_hex(8)}"
    return f"{body}.{hmac.new(SECRET_KEY.encode(), ('ed-enter:' + body).encode(), hashlib.sha256).hexdigest()}"


async def enter(request: Request):
    t = request.query_params.get("t", "")
    body, _, sig = t.rpartition(".")
    good = hmac.new(SECRET_KEY.encode(), ("ed-enter:" + body).encode(), hashlib.sha256).hexdigest()
    now = time.time()
    for k in [k for k, v in _TICKETS.items() if now - v > 60]:
        _TICKETS.pop(k, None)
    p = body.split(".")
    if len(p) != 4 or not hmac.compare_digest(sig.encode(), good.encode()) or now - int(p[2]) > 30 or body in _TICKETS:
        flash(request, "That login expired. Log in again.")
        return go("/login")
    _TICKETS[body] = now            # works once
    u = await run(get_editor, int(p[0]))
    if u is None or u.ver != int(p[1]):
        return go("/login")
    return await let_in(request, u)


async def let_in(request: Request, u):
    """A right name and password: check the device, note the login, open the session."""
    d = device_of(request)
    if await run(barred, d) or not await run(still_welcome, u):
        return await banned_page(request)
    if u.status == "rejected" or u.status == "paused" and not u.late:        # blocked by the 24-hour rule: they get in as far as the page that says why
        flash(request, "Your application was not accepted." if u.status == "rejected" else "Your account is paused. Ask the owner.")
        return go("/login")
    request.session.clear()
    request.session.update(ed=u.id, ver=u.ver)
    await run(change, u.id, last_login_at=db.utcnow())
    await run(seen, d, "poster_login", f"Poster: {u.username}")
    return keep_device(go("/"), d)


# ---------------- login and apply ----------------
async def login(request: Request):
    if request.method == "GET":
        if await me(request):
            return go("/")
        return await page(request, "login.html")
    if (f := await form_of(request)) is None:
        return go("/login")
    name = clean(f.get("username"), 30).lower()
    if limited("in:" + who(request), 10, 600) or limited("name:" + name, 10, 600):
        flash(request, "Too many tries. Wait 10 minutes, then try again.")
        return go("/login")
    u = await run(by_name, name)
    ok = await run(check_pw, u.password_hash if u else _NOBODY, str(f.get("password", ""))[:200])
    if not u or getattr(u, "owner_poster", 0) or not ok:
        flash(request, "Wrong username or password.")
        return go("/login")
    return await let_in(request, u)


async def logout(request: Request):
    if await form_of(request) is not None:
        request.session.clear()
    return go("/login")


def read_info(f, pages: bool = True) -> tuple[dict, str]:
    """The details an editor gives about themself."""
    d = {"full_name": clean(f.get("full_name"), 30), "country": clean(f.get("country"), 60),
         "about": clean(f.get("about"), 600),
         **{p: handle(f.get(p)) for p in PLATFORMS}}
    if len(d["full_name"]) < 2 or not d["country"]:
        return d, "Fill in your nickname and country."
    if pages and not any(d[p] for p in PLATFORMS):
        return d, "Add at least one account you post on: Instagram, TikTok or YouTube."
    return d, ""


async def apply(request: Request):
    if request.method == "GET":
        return await page(request, "apply.html", v={})
    size = request.headers.get("content-length", "")
    if not size.isdigit() or int(size) > SHOTS_MAX + 32 * 1024 * 1024 + 100_000:
        flash(request, "Your files are too big together. Send smaller pictures or a shorter recording.")
        return go("/apply")
    if (f := await form_of(request)) is None:
        return go("/apply")
    if not (await run(cfg))["open"]:
        return go("/apply")
    v = {k: str(x)[:600] for k, x in f.items() if k not in ("password", "csrf", "id_selfie_data") and isinstance(x, str)}
    name, pw = clean(f.get("username"), 30).lower(), str(f.get("password", ""))
    mine = (await run(cfg))["mine"]          # the owner gives out the pages: nothing to show here
    d, why = read_info(f, not mine)
    try:
        born = dt.date.fromisoformat(str(f.get("born", "")))
        age = age_of(born)
    except ValueError:
        born, age = None, -1
    if name in ("owner", "owner.admin", "admin"):
        why = "That username is reserved for the owner. Pick another one."
    elif not re.fullmatch(r"[a-z0-9_.]{3,30}", name):
        why = "Your username needs 3 to 30 letters, numbers, dots or underscores."
    elif not 10 <= len(pw) <= 200:
        why = "Your password needs at least 10 characters."
    elif born is None or not 0 <= age <= 100:
        why = "Check your birth date."
    elif not f.get("agree"):
        why = "Read the Terms and FAQ, then tick the box to agree."
    elif not f.get("aware") or str(f.get("share")) != str((await run(cfg))["share"]):
        why = "Tick the box about how the earnings are split."
    if not why and age < MIN_AGE:
        flash(request, f"You need to be {MIN_AGE} or older to apply. Nothing was saved.")
        return go("/apply")
    id_live = live_photo(f.get("id_selfie_data"))
    if not why and not id_live:
        why = "Capture your Face ID with the LIVE camera: hold your valid ID beside your face, clear and readable. Manual upload/gallery is not accepted."
    ups = [x for x in f.getlist("shots") if hasattr(x, "file") and x.filename and x.size]
    if mine:
        ups = []
    elif not why and not ups:
        why = "Attach the status of your theme page. It is required."
    elif not why and len(ups) > SHOTS:
        why = f"Attach up to {SHOTS} files."
    dv = device_of(request)
    if not why and await run(barred, dv):
        return await banned_page(request)
    if not why and (other := await run(same_device, dv)):
        why = f"This phone or PC already has a poster account ({other}). Log in to that one. One person, one account."
        await run(seen, dv, "poster_second", f"Second poster account '{name}' refused: this device already has {other}")
        if not limited("second:" + dv["dev"], 1, 86400):
            tell_owner("⚠️ Second account refused", f"Someone on {other}'s device tried to apply again as {name}. Nothing was made. If it is a bypass, open {other} and press Ban: {PUBLIC_URL}{B}/owner")
    if not why and limited("apply:" + who(request), 4, 3600):
        why = "Too many applications from here. Try again in an hour."
    shots: list = []
    id_name = id_hash = id_flags = ""
    if not why:
        id_name, id_hash, id_flags, why = await run(keep_face, id_live)
    if not why and (other_id := await run(id_owner_of, id_hash)):
        why = "That Face ID capture is already used by another poster account. One person, one account. Message the owner if this is you."
        await run(seen, dv, "poster_id_reuse", f"Apply as '{name}' refused: Face ID capture already on {other_id}")
    if not why:
        shots, why = await run(keep_shots, ups)
    if not why:
        def save():
            with db.Session.begin() as s:
                u = Editor(id_files=id_name, id_hash=id_hash, id_flags=id_flags, id_status="pending", id_at=db.utcnow(), shots=",".join(shots), split=int(f["share"]), split_at=db.utcnow(), username=name, password_hash=hash_pw(pw), born=born, whop_name="", whop_mode="personal",
                           ip=dv["ip"], device=dv["label"], dev=dv["dev"], hwid=dv["hw"], **d)
                s.add(u)
                s.flush()
                return u.id
        try:
            uid = await run(save)
            drive_file_id, note = await run(id_drive_copy, name, [id_name])
            if drive_file_id or note:
                await run(change, uid, id_drive=drive_file_id, id_flags=(id_flags + "; " + note)[:600] if note else id_flags)
        except IntegrityError:
            why = "That username is taken. Pick another one."
            for n in shots:
                drop_file(n)
    if why:
        if id_name:
            drop_file(id_name)
        request.session["flash"] = [why + (" Choose your files and capture Face ID again too." if ups or id_live else ""), False]
        return await page(request, "apply.html", 400, v=v)
    request.session.clear()
    request.session.update(ed=uid, ver=0)
    await run(seen, dv, "poster_signup", f"Poster account made: {name}")
    return keep_device(go("/link"), dv)



async def verify_page(request: Request):
    """Face ID verification: one LIVE camera capture, face + valid ID, clear.
    Required before clips (new and existing posters); the owner compares face
    and ID by eye. Saved private on the server + copied to Dave's Drive folder."""
    u = await me(request)
    if u is None:
        return go("/login")
    if request.method == "POST":
        size = request.headers.get("content-length", "")
        if not size.isdigit() or int(size) > 32 * 1024 * 1024 + 100_000:
            flash(request, "Your Face ID capture is too big. Retake it LIVE here.")
            return go("/verify")
        if (f := await form_of(request)) is None:
            return go("/verify")
        live = live_photo(f.get("id_selfie_data"))
        if not live:
            flash(request, "Capture your Face ID with the LIVE camera: hold your valid ID beside your face, clear and readable. Manual upload/gallery is not accepted.")
            return go("/verify")
        name, id_hash, flags, why = await run(keep_face, live)
        if not why and (other := await run(id_owner_of, id_hash, u.id)):
            why = "That Face ID capture is already used by another poster account. One person, one account. Message the owner if this is you."
        if why:
            if name:
                drop_file(name)
            flash(request, why)
            return go("/verify")
        old, old_drive = u.id_files, u.id_drive
        drive_file_id, note = await run(id_drive_copy, u.username, [name])
        await run(change, u.id, id_files=name, id_hash=id_hash, id_drive=drive_file_id,
                  id_flags=(flags + "; " + note)[:600] if note else flags, id_status="pending", id_at=db.utcnow())
        for n in old.split(",") if old else []:
            drop_file(n)
        await run(id_drive_drop, old_drive)
        flash(request, "Face ID sent. The owner checks your face and ID, then your clips open.", True)
        return go("/verify")
    return await page(request, "verify.html", me=u)


async def split_page(request: Request):
    """Every editor says yes to the split before working, and again if the owner changes it."""
    u = await me(request)
    if u is None:
        return go("/login")
    if not u.dc_id or u.status != "approved":
        return go("/waiting")
    if u.id_status != "verified" and int(u.dc_id) not in OWNER_IDS:
        return go("/verify")
    share = (await run(cfg))["share"]
    if request.method == "POST":
        if (f := await form_of(request)) is None:
            return go("/split")
        if f.get("aware") and str(f.get("share")) == str(share):        # the number they saw, not one changed meanwhile
            await run(change, u.id, split=share, split_at=db.utcnow())
            return go("/")
        flash(request, "Tick the box to continue.")
        return go("/split")
    return go("/") if u.split == share else await page(request, "split.html", me=u)


async def terms(request: Request):
    return await page(request, "terms.html", me=await me(request))


async def waiting(request: Request):
    u = await me(request)
    if u is None:
        return go("/login")
    if not u.dc_id:
        return go("/link")
    if await run(whop_due, u):
        return go("/whop")
    if u.status == "approved":
        return go("/verify" if u.id_status != "verified" and int(u.dc_id) not in OWNER_IDS else "/")
    return await page(request, "waiting.html", me=u)


async def whop_page(request: Request):
    """The step between Discord and the owner's yes: connect Whop."""
    u = await me(request)
    if u is None:
        return go("/login")
    if not u.dc_id:
        return go("/link")
    return await page(request, "whop.html", me=u) if await run(whop_due, u) else go("/")


# ---------------- editor pages ----------------
@editor_page
async def home(request: Request, u, f):
    st, table, mine = await run(stats, u.id), await run(standings), await run(posts, u.id, "", 6)
    my = next((r for r in table if r["id"] == u.id), {"rank": 0})
    return await page(request, "home.html", stale=len([1 for p in await run(posts, u.id, "progress", 100) if p["stale"]]), wacc=await run(whop_of, u.id), sp=await run(spans, u.id), nextout=await run(next_out), nopage=await run(no_page, u), me=u, st=st, table=table[:10], my=my, total=len(table), posts=mine)


@editor_page
async def clips_page(request: Request, u, f):
    if f is not None:
        cid, back = int(f.get("id") or 0) if str(f.get("id", "")).isdigit() else 0, f.get("do") == "back"
        if not back and (why := await run(no_page, u)):
            flash(request, why)
            return go("/clips")

        def act():
            with db.Session.begin() as s:
                if back:
                    s.execute(EdClip.__table__.update().where(EdClip.id == cid, EdClip.taken_by == u.id,
                              ~select(EdPost.id).where(EdPost.clip_id == cid).exists()).values(taken_by=0, taken_at=None, created_at=db.utcnow()))
                    return ""
                held = s.scalar(select(func.count()).select_from(EdClip).where(
                    EdClip.taken_by == u.id, ~select(EdPost.id).where(EdPost.clip_id == EdClip.id).exists()))
                if held >= TAKE_MAX and not u.owner_poster:
                    return f"You already hold {TAKE_MAX} clips without a post. Post one or give one back first."
                got = s.execute(EdClip.__table__.update().where(EdClip.id == cid, EdClip.taken_by == 0)
                                .values(taken_by=u.id, taken_at=db.utcnow())).rowcount
                if got:
                    return ""
                n = s.scalar(select(Editor.username).join(EdClip, EdClip.taken_by == Editor.id).where(EdClip.id == cid))
                return "You already have that clip." if n == u.username else f"Too late: {n} got that clip first." if n else "That clip is gone."
        why = await run(act)
        _LIVE["v"] = None
        flash(request, why or ("The clip is free again." if back else "OWNER clip is yours. Download it, post it, then send the link in My posts." if u.owner_poster else "The clip is yours. Nobody else can take it now."), not why)
        k = clean(f.get("k"), 40)
        return go("/clips" + ("?" + urllib.parse.urlencode({"k": k}) if k and not back else ""))
    pick, one = clean(request.query_params.get("k"), 40), clean(request.query_params.get("c"), 80)

    def load():
        sweep()
        hours = cfg()["hours"]
        with db.Session() as s:
            row = lambda c: {"left": "" if u.owner_poster else left(c.taken_at, hours) if c.taken_by else "", "file": f"{B}/clips/{c.id}/download" if playable(c.url) or c.file else "", "play": f"{B}/clips/{c.id}/watch" if playable(c.url) or c.file else "", "plats": " · ".join(PLATFORMS[x] for x in (c.plats or "").split(",") if x in PLATFORMS), "theme": bool(c.theme), "hd": hd_of(c.hd), "caps": captions(c), "pairs": [(x["plat"], x["text"]) for x in captions(c)], "tags": c.tags, "named": bool(c.title), "id": c.id, "title": c.title or "Raw clip", "thumb": thumb_src(c), "note": c.note, "kind": c.kind, "camp": c.camp, "at": c.created_at}  # noqa: E731
            subs = {}
            for q in s.scalars(select(EdPost).where(EdPost.user_id == u.id, EdPost.clip_id > 0).order_by(EdPost.id)):
                subs[q.clip_id] = q          # latest submission wins
            mine = []
            for c in s.scalars(select(EdClip).where(EdClip.taken_by == u.id).order_by(EdClip.taken_at.desc()).limit(60)):
                q = subs.get(c.id)
                mine.append(dict(row(c), posted=bool(q), status=q.status if q else "pending",
                                 status_label="POSTED" if q else "PENDING",
                                 status_note=("Approved" if q.status == "approved" else "Rejected — check My posts" if q.status == "rejected" else "Waiting for owner approval") if q else "Taken — post it, then send the link",
                                 post_url=q.url if q else "", post_plat=PLATFORMS.get(q.platform, "") if q else "",
                                 post_views=q.views if q else 0))
            q = select(EdClip).where(EdClip.taken_by == 0)
            if pick:
                q = q.where(EdClip.kind == ("" if pick == "other" else pick))
            if one:
                q = q.where(EdClip.camp == one)
            return mine, [row(c) for c in s.scalars(q.order_by(EdClip.id.desc()).limit(90))]
    mine, free = await run(load)
    return await page(request, "clips.html", links=await run(camp_links), me=u, mine=mine, free=free, kinds=await run(kinds, True), pick=pick, one=one, list=await run(campaigns, False, u.rate, bool(u.owner_poster)), took=(await run(live_clips))["took"][:12])


@editor_page
async def clips_live(request: Request, u, f):
    return JSONResponse(await run(live_clips))


def _clip_file(cid: int, uid: int, what: str):
    """(source address, title) for the proxy, or ("", ""): watch/thumb for free or own clips,
    download only for the poster who took it. The Drive address never reaches the poster."""
    with db.Session() as s:
        c = s.get(EdClip, cid)
        if c is None or (c.taken_by not in (0, uid) if what != "download" else c.taken_by != uid):
            return "", ""
        if what == "thumb" and c.thumb.startswith("clipthumb-"):
            return "local:" + c.thumb, c.title or "clip"
        if what != "thumb" and c.file:
            return "local:" + c.file, c.title or "clip"
        src = c.thumb if what == "thumb" else play(c.url)
        return (src, c.title or "clip") if src else ("", "")


@editor_page
async def clip_file(request: Request, u, f):
    what = request.path_params["what"]
    if what not in ("watch", "download", "thumb"):
        return PlainTextResponse("Not found", status_code=404)
    src, title = await run(_clip_file, request.path_params["cid"], u.id, what)
    if not src:
        return PlainTextResponse("Not found", status_code=404)
    if src.startswith("local:"):
        path = os.path.join(FILES, src[6:])
        if not os.path.isfile(path):
            return PlainTextResponse("Not found", status_code=404)
        ext = path.rsplit(".", 1)[-1].lower()
        name = re.sub(r"[^A-Za-z0-9 _-]", "", title).strip()[:80] or "clip"
        return FileResponse(path, media_type=TYPES.get(ext, "video/mp4"),
                            filename=f"{name}.{ext}" if what == "download" else None)

    def fetch():
        req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0",
                                      **({"Range": request.headers["range"]} if request.headers.get("range") else {})})
        return urllib.request.urlopen(req, timeout=30)
    try:
        r = await run(fetch)
    except Exception:  # noqa: BLE001
        return PlainTextResponse("The clip could not be loaded. Try again.", status_code=502)
    def body():
        with r:
            while chunk := r.read(256 * 1024):
                yield chunk
    h = {k: r.headers[k] for k in ("Content-Length", "Content-Range", "Accept-Ranges") if r.headers.get(k)}
    if what == "download":
        name = re.sub(r"[^A-Za-z0-9 _-]", "", title).strip()[:80] or "clip"
        h["Content-Disposition"] = f'attachment; filename="{name}.mp4"'
    return StreamingResponse(body(), status_code=getattr(r, "status", 200),
                             media_type=r.headers.get_content_type() or "video/mp4", headers=h)


@editor_page
async def posts_page(request: Request, u, f):
    if f is not None:
        if limited(f"post:{u.id}", 60, 3600):
            flash(request, "That's a lot of posts in one hour. Try again later.")
            return go("/posts")
        said = count_of(f.get("views")) if str(f.get("views", "")).strip() else 0
        pid = str(f.get("id", ""))
        if said is None:
            flash(request, "Type the views as a number, like 12400 or 12.4K.")
        elif pid.isdigit():           # a new number for a post already sent (new posts go to send_post)
            def up():
                with db.Session.begin() as s:
                    p = s.get(EdPost, int(pid))
                    if p is None or p.user_id != u.id or p.status == "rejected" or p.platform == "youtube":
                        return False
                    p.said, p.said_at = said, db.utcnow()
                    step(s, p, said)
                    return True
            ok = await run(up)
            flash(request, "Sent. The new views count after the owner checks them." if ok else "That post can't be changed.", ok)
        return go("/posts")

    def load():
        with db.Session() as s:
            return [(c.id, c.title or "Raw clip") for c in s.scalars(select(EdClip).where(
                EdClip.taken_by == u.id).order_by(EdClip.taken_at.desc()).limit(60))]
    have = {k: v[1] for k in PLATFORMS if (v := await run(last_proof, u.id, k))}
    return await page(request, "posts.html", wacc=await run(whop_of, u.id), me=u, have=have, posts=await run(posts, u.id), clips=await run(load),
                      pick=request.query_params.get("clip", ""))


async def analytics(request: Request):
    """One post's analytics. The size is checked before the file is read."""
    if request.method == "GET":        # the "Updating" page opened the address again
        return go("/posts")
    size = request.headers.get("content-length", "")
    if not size.isdigit() or int(size) > FILE_MAX:
        flash(request, "That file is over 100 MB. Record a shorter video, or paste a Google Drive link.")
        return go("/posts")
    return await _analytics(request)


@editor_page
async def _analytics(request: Request, u, f):
    if f is None:
        return go("/posts")
    up, link, tier = f.get("file"), web_link(f.get("link")), whole(f.get("tier"), 0, 100, -1)
    has = hasattr(up, "file") and bool(up.filename) and bool(up.size)
    if not request.path_params["pid"]:
        return await send_post(request, u, f, up if has else None, link, tier)
    if tier < 0:
        why = "Type the Tier 1 share as a number from 0 to 100."
    elif not has and not link:
        why = "Choose the screen recording, or paste an https link to it."
    elif limited(f"proof:{u.id}", 40, 3600):
        why = "Too many files in one hour. Try again later."
    else:
        why = await run(keep_proof, u.id, request.path_params["pid"], up.file if has else None, link, tier)
        if not why and not u.owner_poster:
            tell_owner("📊 Analytics to check", f"From {u.username}: Tier 1 is {tier}%.\nCheck it: {PUBLIC_URL}{B}/owner")
    flash(request, why or "Analytics sent. The owner checks it.", not why)
    return go("/posts")


async def send_post(request: Request, u, f, up, link: str, tier: int):
    """A new post: its link, and the demographics Whop asks for in the same 30 minutes."""
    typed = str(f.get("views", "")).strip()
    said = count_of(typed) if typed else 0
    url, cid, c = str(f.get("url", "")).strip()[:600], str(f.get("clip", "")), await run(cfg)
    need = c["tier"]          # analytics always sent to the owner here, so the match can be checked
    plat = clipfinder.parse_link(url)[0]
    fresh, old = bool(up or link), None
    if why := await run(no_page, u):
        pass
    elif said is None:
        why = "Type the views as a number, like 12400 or 12.4K."
    elif limited(f"post:{u.id}", 60, 3600):
        why = "That's a lot of posts in one hour. Try again later."
    elif c["give"] and not f.get("sub"):
        why = "Submit the link on your own Whop account first, then tick the box."
    elif need and fresh and tier < 0:
        why = "Type the Tier 1 share as a number from 0 to 100."
    elif need and not fresh and plat in PLATFORMS and not (old := await run(last_proof, u.id, plat)):
        why = f"Add your {PLATFORMS[plat]} demographics: a screen recording, a picture or a link. You can use it again for 7 days."
    else:
        why = await run(add_post, u.id, url, int(cid) if cid.isdigit() else 0, said if typed else None, c["give"])
    if why:
        flash(request, why)
        return go("/posts")
    new = (await run(posts, u.id, "", 1))[0]
    bad = ""
    if fresh:
        bad = await run(keep_proof, u.id, new["id"], up.file if up else None, link, max(tier, 0))
    elif old:
        await run(reuse_proof, u.id, new["id"], old)
        tier = old[1]
    new = (await run(posts, u.id, "", 1))[0]   # match again now analytics are saved
    on = f"{new['platform']} @{new['handle']}" if new["handle"] else new["platform"]
    page_of = (await run(camp_links)).get(new["camp"], "")
    if not u.owner_poster:
        tell_owner("🔗 New clip link: check the match", f"Campaign: {new['camp'] or 'not known'}\nClip taken: {new['clip'] or '?'}\n" + (f"Open the campaign: {page_of}\n" if page_of else "") + f"From: {u.full_name} ({u.username}), Discord {u.discord}\nPosted on: {on}\n{url}\n"
               + (f"Tier 1: {tier}%\nDemographics: {PUBLIC_URL}{B}/proof/{new['id']}\n" if (fresh or old) and not bad else "")
               + (f"⚠️ {new['match']}\n" if new["match"] else "✓ Match checks pass (clip, campaign, page, analytics). Eyeball the video/caption, then approve.\n")
               + f"Submitted by the poster on their own Whop. Money lands with them: collect 60% after fees + proof.\nCheck it: {PUBLIC_URL}{B}/owner#checks")
    if bad:
        flash(request, "The link was sent, but not the demographics. " + bad)
    elif new["wrong"]:
        flash(request, "OWNER link sent, but the match check flagged it. Post only on your declared page." if u.owner_poster else "Link sent, but the match check flagged it. The owner will look; post only on your declared page.")
    else:
        flash(request, "OWNER link sent. 100% owner, no 60/40. Confirm views in Admin when ready." if u.owner_poster else "Link sent. The owner checks it matches the clip you took. Keep 40%, send the owner 60% after fees with proof.", True)
    return go("/posts")


async def proof(request: Request):
    """The recording, only for the owner and the editor who sent it."""
    u = None if is_owner(request) else await me(request)

    def find():
        with db.Session() as s:
            p = s.get(EdPost, request.path_params["pid"])
            return (p.proof, p.user_id) if p is not None else ("", 0)
    name, uid = await run(find)
    if not name or not (is_owner(request) or u is not None and u.id == uid):
        return PlainTextResponse("Not found", 404)
    if name.startswith("https://"):
        return RedirectResponse(name, 303)
    path = os.path.join(FILES, name)
    if not os.path.isfile(path):
        return PlainTextResponse("Not found", 404)
    ext = name.rsplit(".", 1)[-1]
    return FileResponse(path, media_type=TYPES[ext], filename=f"analytics-{request.path_params['pid']}.{ext}",
                        content_disposition_type="attachment" if request.query_params.get("save") else "inline")


@editor_page
async def discord_open(request: Request, u: Editor, f):
    """The Discord logo. The page only holds this address, so a copied link is useless to anybody else."""
    guild = await run(bridge.setting, bridge.GUILD_KEY)
    if not u.dc_joined or not guild:
        return go("/")
    return RedirectResponse(f"https://discord.com/channels/{guild}", 303)


@owner_page
async def owner_shot(request: Request, f):
    """One file of an application. Only for the owner."""
    u = await run(get_editor, request.path_params["uid"])
    names, n = (u.shots.split(",") if u is not None and u.shots else []), request.path_params["n"]
    path = os.path.join(FILES, names[n]) if n < len(names) else ""
    if not path or not os.path.isfile(path):
        return PlainTextResponse("Not found", 404)
    ext = names[n].rsplit(".", 1)[-1]
    return FileResponse(path, media_type=TYPES[ext], filename=f"page-{u.username}-{n + 1}.{ext}", content_disposition_type="inline")


@owner_page
async def owner_id_photo(request: Request, f):
    """The live Face ID capture. Only for the owner, never public."""
    u = await run(get_editor, request.path_params["uid"])
    names, n = (u.id_files.split(",") if u is not None and u.id_files else []), request.path_params["n"]
    path = os.path.join(FILES, names[n]) if n < len(names) and re.fullmatch(r"id-face-[0-9a-f]{32}\.jpg", names[n]) else ""
    if not path or not os.path.isfile(path):
        return PlainTextResponse("Not found", 404)
    return FileResponse(path, media_type="image/jpeg", filename=f"{u.username}-face-id.jpg", content_disposition_type="inline")


@editor_page
async def standings_page(request: Request, u, f):
    m = request.query_params.get("m", "")
    ms = months_back(6)[::-1]
    m = m if m in ms else ms[0]
    return await page(request, "standings.html", me=u, table=await run(standings, m), m=m,
                      months=[(k, month_name(k)) for k in ms])


@editor_page
async def profile(request: Request, u, f):
    if f is not None:
        do = f.get("do")
        if do == "info":
            d, why = read_info(f, not (await run(cfg))["mine"])
            if (await run(cfg))["mine"]:           # those fields aren't shown now, so they stay as they were
                for p in PLATFORMS:
                    d.pop(p)
            if not why:
                pass   # individual Whop: never ask/store a Whop username here
                await run(change, u.id, **d)
            flash(request, why or "Saved.", not why)
        elif do == "link" and (await run(cfg))["mine"]:
            flash(request, "The owner gives you the pages to post on.")
        elif do == "link":
            theme = clean(f.get("theme"), 40)
            why = ("Type what the page is about, like Funny or Mixed." if not theme else "Tick the box: only theme pages that follow the requirements can be linked."
                   if not f.get("agree") else await run(link_account, u.id, str(f.get("link", ""))[:300], theme))
            if not why and not u.owner_poster:
                tell_owner("📄 Posting page added", f"{u.username} ({u.full_name}, Discord {u.discord}) added their posting page: {str(f.get('link', ''))[:200]}\nThey post there and submit on their own Whop; submissions must match this page.")
            flash(request, why or ("OWNER page added. You can pick clips and post on this page." if u.owner_poster else "Page added. Post only on this page, submit on your own Whop, then send the link + analytics here."), not why)
            return go("/profile#accounts")
        elif do in ("placed", "unlink") and str(f.get("id", "")).isdigit():
            aid = int(f["id"])
            if do == "unlink":
                def off():
                    with db.Session.begin() as s:
                        a = s.get(EdAccount, aid)
                        if a is None or a.user_id != u.id:
                            return "", True
                        s.delete(a)   # their own declared page: they can remove it
                        return f"{PLATFORMS[a.platform]} @{a.name}" if a.status in ("check", "seen") else "", True
                was, free = await run(off)
                if not free:
                    flash(request, "That page is not yours.")
                    return go("/profile#accounts")
                if was and not (await run(cfg))["give"]:             # the owner may have verified it on Whop a moment ago
                    tell_owner("➖ Page removed", f"{u.username} removed {was}. If you already verified it on your Content Rewards profile, remove it there too.")
                flash(request, "Page removed.", True)
            elif limited(f"bio:{u.id}", 20, 3600):
                flash(request, "Too many checks. Try again in an hour.")
            else:
                text, good, tell = await run(check_account, u.id, aid)
                if tell in ("linked", "look"):
                    pg = next((a for a in await run(accounts, u.id) if a["id"] == aid), {"platform": "", "name": "?"})
                    acc = (await run(whop_of, u.id) or {}).get("name", "no Whop account")
                    tell_owner("🔗 Page linked" if tell == "linked" else "🔎 Page to check", f"{u.username} linked {pg['platform']} @{pg['name']} on {acc}."
                               + ("" if tell == "linked" else f"\nIt wasn't in their application. Look at it: {PUBLIC_URL}{B}/owner#pages"))
                elif tell:
                    tell_owner("🔎 Account to check", f"{u.username} put the code in the bio. Press Verify on your Content Rewards profile now, then Linked here: {PUBLIC_URL}{B}/owner#pages")
                flash(request, text, good)
            return go("/profile#accounts")
        elif do == "whop_off" and (await run(cfg))["whopreq"]:
            flash(request, "A Whop account is required. To use another one, message the owner.")
        elif do == "whop_off":
            await run(change, u.id, whop_id=None, whop_name="")
            flash(request, "Whop disconnected.", True)
        return go("/profile")

    return await show_profile(request, u)


async def show_profile(request: Request, u, opened: dict | None = None):
    def pays():
        with db.Session() as s:
            return [{"cents": p.cents, "note": p.note, "at": p.created_at} for p in s.scalars(
                select(EdPay).where(EdPay.user_id == u.id).order_by(EdPay.id.desc()).limit(50))]
    return await page(request, "profile.html", me=u, accs=await run(accounts, u.id), st=await run(stats, u.id), pays=await run(pays), asks=await run(asks, u.id, 6), sp=await run(spans, u.id), wacc=await run(whop_of, u.id), mypg=[r for r in await run(logins, u.id) if r["plat"] != WACC], opened=opened, nextout=await run(next_out))


# ---------------- Whop: "Sign in with Whop" (OAuth 2.1 + PKCE) proves whose account it is ----------------
WHOP = "https://api.whop.com/oauth/"


def back_url() -> str:
    return f"{PUBLIC_URL}{B}/whop/back" if PUBLIC_URL.startswith("https://") else ""


def _whop(path: str, body: dict | None = None, token: str = "") -> dict:
    req = urllib.request.Request(WHOP + path, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": "DevinityEditors/1.0", **({"Authorization": "Bearer " + token} if token else {})})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read(200_000).decode())


async def whop_go(request: Request):
    flash(request, "Individual Whop: sign in on Whop/Content Rewards with your email code. Nothing to connect here, and we never ask your Whop username or password.")
    return go("/profile")


async def whop_back(request: Request):
    return go("/profile")


# ---------------- owner ----------------
async def owner_login(request: Request):
    if request.method == "GET":
        return go("/owner") if is_owner(request) else await page(request, "owner_login.html")
    if (f := await form_of(request)) is None:
        return go("/owner/login")
    if limited("owner:" + who(request), 5, 900) or limited("owner:all", 30, 900):
        flash(request, "Too many tries. Wait 15 minutes.")
    elif ADMIN_PASSWORD and hmac.compare_digest(str(f.get("password", "")).encode(), ADMIN_PASSWORD.encode()):
        request.session.clear()
        request.session["owner"] = owner_mark()
        u = await run(owner_profile)
        if u is not None:
            request.session.update(ed=u.id, ver=u.ver, owner_poster=1)
        return go("/owner")
    else:
        flash(request, "Wrong password.")
    return go("/owner/login")


@owner_page
async def owner_home(request: Request, f):
    if f is not None:
        if f.get("do") == "acc_code" and str(f.get("id", "")).isdigit():
            code = str(f.get("code", "")).strip()
            why, dc, pg = await run(give_code, int(f["id"]), code)
            if not why and dc and bridge.ready():
                later(bridge.dm, int(dc), "🔗 Put this code in your bio", f"Page: {pg}\nCode: {code}\nSave your bio, then press Done here: {PUBLIC_URL}{B}/profile#accounts\nKeep the code there until the page is linked.")
            flash(request, why or "Sent to the editor. You get a message when the code is in the bio.", not why)
            return go("/owner#pages")
        if f.get("do") in ("acc_ok", "acc_no") and str(f.get("id", "")).isdigit():
            def act():
                with db.Session.begin() as s:
                    a = s.get(EdAccount, int(f["id"]))
                    if a is None or a.status not in ("check", "seen"):
                        return "That account isn't waiting anymore.", False
                    if f["do"] == "acc_no":
                        a.status = "new"
                        return "Sent back. The editor can fix it and press Done again.", True
                    if _taken(s, a.platform, a.name, a.user_id):
                        return "Another editor already linked that account.", False
                    a.status = "ok"
                    u = s.get(Editor, a.user_id)
                    if u is not None and u.dc_id and bridge.ready():
                        told.append((int(u.dc_id), f"{PLATFORMS[a.platform]} @{a.name}"))
                    return f"@{a.name} is linked.", True
            told: list = []
            give = (await run(cfg))["give"]
            flash(request, *(await run(act)))
            for dc, pg in told:
                later(bridge.dm, dc, "✅ Your page is linked", f"{pg}\nYou can {'' if give else 'take the code out of your bio and '}start: {PUBLIC_URL}{B}/clips\n\n🔒 From now on only the owner can unlink this page.")
            return go("/owner#pages")
        if f.get("do") in ("ask_sent", "ask_no") and str(f.get("id", "")).isdigit():
            sent, note = f["do"] == "ask_sent", clean(f.get("note"), 100)
            if not note:
                flash(request, "Type the GCash reference number." if sent else "Type why, so the editor knows.")
            else:
                flash(request, *(await run(end_ask, int(f["id"]), "sent" if sent else "no", note)))
            return go("/owner#payouts")
        who = int(f["who"]) if str(f.get("who", "")).isdigit() else 0          # one editor's Whop account, 0 = all
        if f.get("do") == "cashout":
            total = await run(cash_out, who)
            await run(save_cfg, out=time.time(), way=time.time() if total or await run(to_arrive, True) else 0, told=0)
            flash(request, f"Noted: {money(total, (await run(cfg))['cur'])} of it is for your editors. Press Money arrived when it is in your bank. The editors see that it is on the way.", True)
            return go("/owner#cash")
        if f.get("do") == "arrived":
            camp = str(f.get("camp", "*"))[:80]
            total, ids = await run(arrived, None if camp == "*" else camp, who)
            if not await run(to_arrive, True):
                await run(save_cfg, way=0)
            cur = (await run(cfg))["cur"]
            for uid, dc in ids[:200] if bridge.ready() else []:
                r = (await run(stats, uid))["ready"]
                later(bridge.dm, int(dc), "💸 Your earnings are ready", f"You can ask for {money(r, cur)} now: {PUBLIC_URL}{B}/profile#earnings")
            flash(request, f"{money(total, cur)} is ready for {len(ids)} editor{'s' if len(ids) != 1 else ''}. They can request it now." if total else "There was nothing waiting there.", bool(total))
            return go("/owner#cash")
        if f.get("do") == "apps":
            now = not (await run(cfg))["open"]
            await run(save_cfg, open=now)
            flash(request, "Poster applications are open again." if now else "Poster applications are disabled. New people see that they are closed.", True)
            return go("/owner")
        h = {"2": 2, "4": 4, "8": 8}.get(str(f.get("hours")), 0)
        await run(save_cfg, until=time.time() + h * 3600 if h else 0)
        flash(request, "You are open. It closes by itself." if h else "You are closed. Editors are told not to post now.", True)
        return go("/owner")
    def load():
        table = {r["id"]: r for r in standings()}
        with db.Session() as s:
            everyone = list(s.scalars(select(Editor).where(Editor.owner_poster == 0).order_by(Editor.id.desc()).limit(1000)))
            s.expunge_all()
            nets: dict = {}
        for u in everyone:
            if u.ip:
                nets.setdefault(u.ip, []).append(u.username)
        c = cfg()
        need = bool(c["askwhop"] and back_url())  # per-poster below: only personal choosers wait for Whop
        for u in everyone:
            u.near = [n for n in nets.get(u.ip, []) if n != u.username][:5]
        return ([u for u in everyone if u.status == "pending" and u.dc_id and not (need and mode_of(u, c) == "personal" and not u.whop_id)], [u for u in everyone if u.status == "pending" and (not u.dc_id or need and mode_of(u, c) == "personal" and not u.whop_id)],
                sorted(({"u": u, **table.get(u.id, {"views": 0, "cents": 0, "rank": 0})} for u in everyone if u.status in ("approved", "paused")),
                       key=lambda r: -r["views"]),
                len([1 for u in everyone if u.status == "rejected"]))
    wait, nolink, eds, no = await run(load)
    given = await run(logins)
    return await page(request, "owner.html", camplinks=await run(camp_links), sp=await run(spans), wayto=await run(to_arrive), coming=await run(to_arrive, True), nextout=await run(next_out), free=len([1 for r in given if r["state"] == "free" and r["plat"] != WACC]), freew=len([1 for r in given if r["state"] == "free" and r["plat"] == WACC]),
                      accof={r["uid"]: r["name"] for r in given if r["plat"] == WACC and r["state"] == "used"}, bywait=await run(arriving), bycome=await run(arriving, True), asks=await run(asks, 0, 200), accs=[], wait=wait, nolink=nolink, eds=eds, no=no, checks=await run(posts, 0, "check", 60), links=await run(posts, 0, "whop", 100), proofs=await run(posts, 0, "proof", 60), prog=await run(posts, 0, "progress", 100), dms=bool(OWNER_IDS) and await run(bridge.ready))


@owner_page
async def owner_editor(request: Request, f):
    uid = request.path_params["uid"]
    u = await run(get_editor, uid)
    if u is None:
        return go("/owner")
    if getattr(u, "owner_poster", 0):
        flash(request, "That is your OWNER profile. Pick clips in My clips, post in My posts, add pages in My pages.", True)
        return go("/profile")
    if f is not None:
        do, back = f.get("do"), f"/owner/editor/{uid}"
        if do in ("approved", "rejected", "paused"):
            if do == "approved" and not u.dc_id:
                flash(request, f"{u.username} hasn't linked Discord yet. You can accept them after that.")
                return go(back if u.status != "pending" else "/owner")
            if do == "approved" and u.id_status != "verified":
                flash(request, f"{u.username}'s Face ID is not verified yet. Check the live capture below and press Face ID verified first.")
                return go(back)
            if do == "approved" and await run(whop_due, u):
                flash(request, f"{u.username} hasn't connected Whop yet. You can accept them after that.")
                return go(back if u.status != "pending" else "/owner")
            back_in = {"late": "", "missed": 0, "let_at": db.utcnow()} if do == "approved" and u.status == "paused" else {}
            await run(change, uid, status=do, ver=u.ver + (do != "approved"), **back_in)
            if back_in:
                def again():
                    with db.Session.begin() as s:
                        s.execute(EdPost.__table__.update().where(EdPost.user_id == uid).values(warned=0))
                await run(again)
            c = await run(cfg)
            if do == "approved" and c["give"] and not c["mine"] and u.status == "pending":
                await run(pages_applied, uid)
            got = await run(give_pages, uid) if do == "approved" else []
            if do == "rejected":
                await run(take_back, uid)
            await run(set_poster_role, u.dc_id or "", do == "approved")
            if do == "rejected":
                await run(drop_shots, uid)
                await run(drop_id, uid)
            if do == "approved" and u.status == "pending" and bridge.ready():
                await run(bridge.dm, int(u.dc_id), "✅ You're accepted as a poster", hello(got, c) + f"Open {PUBLIC_URL}{B}/ and press Join server. You will enter our private Discord server with your poster role.")
            flash(request, f"{u.username}: {do}." + (f" They got {', '.join(got)}." if got else " No free account was left to give. Add one in Accounts." if do == "approved" and (c["mine"] and not u.pages or c["give"] and await run(whop_of, uid) is None) else ""), True)
            return go("/owner" if u.status == "pending" else back)
        if do in ("id_ok", "id_no"):
            if do == "id_ok" and not u.id_files:
                flash(request, f"{u.username} has not sent a Face ID capture yet.")
                return go(back)
            await run(change, uid, id_status="verified" if do == "id_ok" else "rejected", id_at=db.utcnow())
            if do == "id_no":
                await run(drop_id, uid)
            flash(request, f"{u.username}: Face ID {'verified' if do == 'id_ok' else 'rejected; capture deleted here and in Drive, they must retake it LIVE and clear'}.", do == "id_ok")
            return go(back)
        if do == "give":
            got = await run(give_pages, uid)
            if got and u.dc_id and bridge.ready():
                later(bridge.dm, int(u.dc_id), *ready_dm(got))
            flash(request, f"{u.username} got {', '.join(got)}." if got else "Nothing to give: no account is free, or they already have one.", bool(got))
            return go(back)
        if do == "whop_reset":
            await run(change, uid, whop_id=None, whop_name="")
            flash(request, f"{u.username} can connect another Whop account now.", True)
            return go(back)
        if do == "ban":
            why = clean(f.get("reason"), 200) or "Banned by the owner"
            if u.dc_id and int(u.dc_id) in OWNER_IDS:
                flash(request, "That is your own Discord account.")
                return go(back)
            await run(change, uid, status="rejected", ver=u.ver + 1)
            await run(take_back, uid)
            await run(drop_id, uid)
            await run(ban_poster, u.username, int(u.dc_id or 0), u.discord, {"dev": u.dev, "ip": u.ip, "hw": u.hwid, "label": u.device}, why, True)
            flash(request, f"{u.username} is banned: Discord, device and network. You can lift it under Banned.", True)
            return go(back)
        if do == "pages":
            got, bad = read_pages(f.get("pages"))
            if not bad:
                await run(change, uid, pages=got)
                await run(claim, uid, got)

                def others():
                    with db.Session() as s:
                        return sorted({n for n, pg in s.execute(select(Editor.username, Editor.pages).where(Editor.id != uid, Editor.status.in_(("approved", "paused")), Editor.pages != ""))
                                       if set(pg.split()) & set(got.split())})
                same = await run(others) if got else []
            flash(request, f"This isn't a page link: {bad}. Use one like https://www.tiktok.com/@name" if bad else "Pages saved." + (f" {', '.join(same)} also has one of these pages. If you moved it, remove it there and change its password." if same else ""), not bad)
        elif do == "acc_unlink" and str(f.get("id", "")).isdigit():
            def cut():
                with db.Session.begin() as s:
                    a = s.get(EdAccount, int(f["id"]))
                    if a is None or a.user_id != uid:
                        return ""
                    s.delete(a)
                    return f"{PLATFORMS[a.platform]} @{a.name}"
            was = await run(cut)
            if was and u.dc_id and bridge.ready():
                later(bridge.dm, int(u.dc_id), "🔓 Your page is unlinked", f"{was}\nThe owner unlinked it. Link a page again before you take clips: {PUBLIC_URL}{B}/profile#accounts")
            flash(request, f"{was} is unlinked here. Remove it from Linked Accounts on {'their Whop account' if (await run(cfg))['give'] else 'your Content Rewards profile'} too, else it stays there." if was else "That page isn't linked anymore.", bool(was))
        elif do == "rate":
            c = cents_of(f.get("rate")) if str(f.get("rate", "")).strip() else 0
            if c is not None:
                await run(change, uid, rate=c)
                await run(fill_rates)
            flash(request, "Type an amount like 50 or 1.25." if c is None else "Rate saved. It is used for posts you approve from now on.", c is not None)
        elif do == "pay":
            c = cents_of(f.get("amount"))
            if not c:
                flash(request, "Type the amount you paid, like 500.")
            else:
                def pay():
                    with db.Session.begin() as s:
                        s.add(EdPay(user_id=uid, cents=c, note=clean(f.get("note"), 120)))
                await run(pay)
                flash(request, "Payment noted.", True)
        elif do == "unpay" and str(f.get("id", "")).isdigit():
            def undo():
                with db.Session.begin() as s:
                    s.execute(delete(EdPay).where(EdPay.id == int(f["id"]), EdPay.user_id == uid))
            await run(undo)
            flash(request, "Payment note removed.", True)
        elif do == "password":
            new = secrets.token_urlsafe(9)
            await run(change, uid, password_hash=await run(hash_pw, new), ver=u.ver + 1)
            flash(request, f"New password for {u.username}: {new} (shown only once)", True)
        elif do == "delete":
            if clean(f.get("sure"), 30).lower() != u.username:
                flash(request, "Type the username to delete the account.")
            else:
                await run(drop_shots, uid)
                await run(drop_id, uid)
                await run(take_back, uid)

                def gone():
                    with db.Session.begin() as s:
                        for n in s.scalars(select(EdPost.proof).where(EdPost.user_id == uid)):
                            drop_file(n)
                        s.execute(EdClip.__table__.update().where(EdClip.taken_by == uid).values(taken_by=0, taken_at=None, created_at=db.utcnow()))
                        for t in (EdViews, EdDay, EdStep, EdPost, EdPay, EdAccount, EdAsk):
                            s.execute(delete(t).where(t.user_id == uid))
                        s.execute(delete(Editor).where(Editor.id == uid))
                await run(set_poster_role, u.dc_id or "", False)
                await run(gone)
                flash(request, f"{u.username} and everything saved about them is deleted.", True)
                return go("/owner")
        return go(back)

    def pays():
        with db.Session() as s:
            return [{"id": p.id, "cents": p.cents, "note": p.note, "at": p.created_at} for p in s.scalars(
                select(EdPay).where(EdPay.user_id == uid).order_by(EdPay.id.desc()).limit(50))]
    table = await run(standings)
    return await page(request, "owner_editor.html", wacc=await run(whop_of, uid), u=u, accs=await run(accounts, uid), st=await run(stats, uid), posts=await run(posts, uid), pays=await run(pays),
                      rank=next((r["rank"] for r in table if r["id"] == uid), 0))


@owner_page
async def owner_post(request: Request, f):
    if f is None:
        return go("/owner")
    pid, do = request.path_params["pid"], f.get("do")
    n = count_of(f.get("views")) if str(f.get("views", "")).strip() else None

    def act():
        with db.Session.begin() as s:
            p = s.get(EdPost, pid)
            if p is None:
                return "That post is gone.", False
            if do == "tier":
                t = whole(f.get("tier"), 0, 100, -1)
                if t < 0:
                    return "Type the Tier 1 share as a number from 0 to 100.", False
                p.tier, p.proof_new, need = t, 0, cfg()["tier"]
                return f"Tier 1: {t}%. " + ("It passes." if t >= need else f"It is below {need}%."), True
            if do == "whop":
                p.whop_at, p.auto_state, p.auto_err = p.whop_at or db.utcnow(), "done", ""
                return "Marked as submitted on Whop.", True
            if do == "no":
                p.status, p.reason, p.said, p.auto_state = "rejected", clean(f.get("reason"), 200), 0, ""
                p.confirmed_views, p.confirmed_at = -1, None
                return "Post not accepted.", True
            if do != "ok" or n is None:
                return "Type the views as a number, like 12400 or 12.4K.", False
            if why := match_check(s, p):
                return why + " Fix/reject it first; approval is blocked.", False
            was = p.status == "approved"
            if not was or not p.rate:
                p.rate = rate_for(s, p.user_id, p.camp)
            p.status, p.reason = "approved", ""
            if p.platform != "youtube":
                p.said, p.said_at = 0, p.said_at or db.utcnow()
            set_views(s, p, n)
            return f"{'CONFIRMED' if was else 'Approved. CONFIRMED'} {n:,} views." + ("" if p.rate else " No rate is set yet, so it earns 0. Set one in Settings."), True
    if do in ("whop_approve", "whop_retry"):
        text, good = await run(approve_auto, pid)
        flash(request, text, good)
    else:
        flash(request, *(await run(act)))
    back = str(f.get("back", ""))
    return go(back if re.fullmatch(r"/owner(/editor/\d+)?", back) else "/owner")


@owner_page
async def owner_clip_watch(request: Request, f):
    """Owner-only preview of an uploaded clip file."""
    def find():
        with db.Session() as s:
            c = s.get(EdClip, request.path_params["cid"])
            return (c.file, c.title or "clip") if c is not None and c.file else ("", "")
    name, title = await run(find)
    path = os.path.join(FILES, name) if name else ""
    if not name or not os.path.isfile(path):
        return PlainTextResponse("Not found", status_code=404)
    ext = path.rsplit(".", 1)[-1].lower()
    return FileResponse(path, media_type=TYPES.get(ext, "video/mp4"))


@owner_page
async def owner_clips(request: Request, f):
    if f is not None:
        do = f.get("do")
        uid = int(f["uid"]) if str(f.get("uid", "")).isdigit() else 0

        def act():
            if do == "delete" and str(f.get("id", "")).isdigit():
                with db.Session.begin() as s:
                    gone = s.execute(select(EdClip.file, EdClip.thumb, EdClip.drive).where(EdClip.id == int(f["id"]))).all()
                    s.execute(delete(EdClip).where(EdClip.id == int(f["id"])))
                drop_clip_files(gone)
                return "Clip removed.", True
            if do == "delete_many":
                ids = [int(i) for i in f.getlist("ids") if str(i).isdigit()][:200]
                if not ids:
                    return "Tick the clips to remove first.", False
                with db.Session.begin() as s:
                    gone = s.execute(select(EdClip.file, EdClip.thumb, EdClip.drive).where(EdClip.id.in_(ids))).all()
                    n = s.execute(delete(EdClip).where(EdClip.id.in_(ids))).rowcount
                drop_clip_files(gone)
                return f"{n} clip{'s' if n != 1 else ''} removed.", True
            if do == "delete_camp":
                camp = camp_of(f.get("camp"))
                if not camp:
                    return "That campaign has no clips.", False
                with db.Session.begin() as s:
                    gone = s.execute(select(EdClip.file, EdClip.thumb, EdClip.drive).where(EdClip.camp == camp, EdClip.taken_by == 0)).all()
                    n = s.execute(delete(EdClip).where(EdClip.camp == camp, EdClip.taken_by == 0)).rowcount
                drop_clip_files(gone)
                return f"{n} free clip{'s' if n != 1 else ''} of {camp} removed. Clips a poster already took were kept.", True
            if do == "again" and str(f.get("id", "")).isdigit():
                with db.Session.begin() as s:
                    s.execute(EdClip.__table__.update().where(EdClip.id == int(f["id"]), EdClip.taken_by == -1).values(
                        taken_by=0, taken_at=None, created_at=db.utcnow()))
                return "The clip is on the list again.", True
            kind, camp = kind_of(f.get("kind")), camp_of(f.get("camp"))
            typed = str(f.get("camp_link", "")).strip()
            if typed and not web_link(typed):
                return "The campaign link must start with https://", False
            money_in = cents_of(f.get("camp_pay")) if str(f.get("camp_pay", "")).strip() else 0
            if money_in is None:
                return "Type the pay as an amount, like 0.90.", False
            if do == "camp_link":
                if camp not in camps():
                    return "That campaign has no clips.", False
                save_camp_link(camp, typed)
                save_camp_pay(camp, money_in)
                fill_rates()
                return f"{camp} saved." + (" Posts you approve from now on use this pay." if money_in else ""), True
            info = details_of(f)
            if do == "edit" and str(f.get("id", "")).isdigit():
                with db.Session.begin() as s:
                    s.execute(EdClip.__table__.update().where(EdClip.id == int(f["id"])).values(kind=kind, camp=camp, hd="", **info))
                    s.execute(EdPost.__table__.update().where(EdPost.clip_id == int(f["id"])).values(camp=camp))
                return "Saved.", True
            if not camp:
                return "Pick or type the campaign first, so you know where to submit the posts.", False
            if do == "upload":       # OWNER ONLY: Dave uploads the edited clip file himself
                up = f.get("video")
                if not (hasattr(up, "file") and up.filename and up.size):
                    return "Choose the video file first (mp4, mov or webm).", False
                if up.size > CLIP_MAX:
                    return "That file is over 200 MB. Upload a smaller clip, or post it as a Drive link below.", False
                ext = kind_of_file(up.file.read(16))
                up.file.seek(0)
                if ext not in ("mp4", "mov", "webm"):
                    return "Only mp4, mov or webm video files can be uploaded.", False
                os.makedirs(FILES, exist_ok=True)
                if shutil.disk_usage(FILES).free < up.size + 200 * 1024 * 1024:
                    return "The server has no room for this file right now. Try again later.", False
                plats = ",".join(x for x in f.getlist("plats") if x in PLATFORMS) or "tiktok,instagram,youtube"
                name = f"clip-{secrets.token_hex(16)}.{ext}"
                path = os.path.join(FILES, name)
                with open(path, "wb") as out:
                    shutil.copyfileobj(up.file, out, 1 << 20)
                thumb = make_clip_thumb(path)
                if typed:
                    save_camp_link(camp, typed)
                if money_in:
                    save_camp_pay(camp, money_in)
                    fill_rates()
                title = info["title"] or clean(os.path.splitext(up.filename)[0], 300) or "Raw clip"
                drive_id_ = clip_drive_copy(path, f"{title}.{ext}", TYPES[ext])
                with db.Session.begin() as s:
                    s.add(EdClip(**{**info, "title": title}, url="local:" + name, thumb=thumb, kind=kind, camp=camp,
                                 taken_by=uid, taken_at=db.utcnow() if uid else None, hd=read_hd(path),
                                 file=name, plats=plats, theme=1 if f.get("theme") else 0, drive=drive_id_))
                return ("Clip uploaded. It is now in the free clips for posters." if not uid else "Clip uploaded and given to that poster.") + \
                    (" Drive copy saved." if drive_id_ != "pending" else " Saved on the server; Drive copy pending (link Google Drive on the main website)."), True
            rows = []
            if do == "found":
                ids = [int(i) for i in f.getlist("found") if str(i).isdigit()][:60]
                with db.Session() as s:
                    rows = [(c.title, c.url, c.thumb, c.tag) for c in s.scalars(select(clipfinder.FoundClip).where(clipfinder.FoundClip.id.in_(ids)))]
            elif do == "links":
                for line in str(f.get("links", "")).splitlines()[:60]:
                    m = re.search(r"https://\S+", line)
                    if m and web_link(m[0]):
                        t = clean(line.replace(m[0], "").strip(" -|:"), 300)
                        yt = clipfinder.parse_link(m[0])
                        gd = drive_id(m[0])
                        rows.append((t, m[0], f"https://i.ytimg.com/vi/{yt[1]}/hqdefault.jpg" if yt[0] == "youtube" else
                                     f"https://drive.google.com/thumbnail?id={gd}&sz=w480" if gd else "", ""))
            if not rows:
                return "Nothing to add. Links must start with https://", False
            if typed:
                save_camp_link(camp, typed)
            if money_in:
                save_camp_pay(camp, money_in)
                fill_rates()
            new = 0
            with db.Session.begin() as s:
                now = db.utcnow()
                new += s.execute(EdClip.__table__.update().where(EdClip.url.in_([r[1] for r in rows]), EdClip.taken_by == -1).values(
                    taken_by=uid, taken_at=now if uid else None, created_at=now, camp=camp)).rowcount        # its time ran out: post it again
                have = set(s.scalars(select(EdClip.url).where(EdClip.url.in_([r[1] for r in rows]))))
                for t, url, th, tag in rows:
                    if url not in have:
                        have.add(url)
                        new += 1
                        s.add(EdClip(**{**info, "title": t[:300] or info["title"]}, url=url, thumb=web_link(th), kind=kind or clean(tag, 40), camp=camp, taken_by=uid,
                                     taken_at=db.utcnow() if uid else None))
            return f"{new} clip{'s' if new != 1 else ''} added." + (f" {len(rows) - new} were already here." if new < len(rows) else ""), True
        flash(request, *(await run(act)))
        await look_hd()
        return go("/owner/clips")

    def load():
        sweep(True)
        with db.Session() as s:
            names = dict(s.execute(select(Editor.id, Editor.username).where(Editor.status == "approved").order_by(Editor.username)).all())
            have = [{"id": c.id, "title": c.title or "Raw clip", "url": "" if c.file else c.url, "uploaded": bool(c.file), "drive": c.drive, "hd": hd_of(c.hd), "bad": c.hd == "-", "kind": c.kind, "camp": c.camp, "raw": {k: getattr(c, k) for k in ("title", "ig", "tt", "yt", "tags", "note")}, "ended": c.taken_by == -1, "who": names.get(c.taken_by, "someone") if c.taken_by > 0 else "", "at": c.created_at}
                    for c in s.scalars(select(EdClip).order_by(EdClip.id.desc()).limit(200))]
            urls = {c["url"] for c in have}
            try:
                F = clipfinder.FoundClip
                found = [{"id": c.id, "title": c.title, "views": c.views, "thumb": c.thumb, "url": c.url, "len": c.seconds} for c in s.scalars(
                    select(F).where(F.raw == 1, F.approved == 1, F.hidden == 0, F.claimed_by == "").order_by(F.id.desc()).limit(80)) if c.url not in urls][:40]
            except Exception:  # noqa: BLE001
                found = []
        return names, have, found
    names, have, found = await run(load)
    return await page(request, "owner_clips.html", names=names, clips=have, found=found, camps=await run(camps), list=await run(campaigns, True), kinds=[k for k, _ in await run(kinds) if k])


def poster_bans() -> list[dict]:
    """Every banned poster: what is banned (Discord, hardware, IP), why and when."""
    out: dict = {}
    with db.Session() as s:
        ids = {f"poster:{n}"[:40]: i for i, n in s.execute(select(Editor.id, Editor.username))}
    for b in gateway.list_bans():
        if b.username.startswith("poster:"):
            r = out.setdefault(b.username, {"parts": [], "discord": "", "reason": b.reason, "at": b.created_at})
            r["discord"] = str(b.discord_user_id or "")
    for b in gateway.list_device_bans():
        if b.username.startswith("poster:"):
            r = out.setdefault(b.username, {"parts": [], "discord": "", "reason": b.reason, "at": b.created_at})
            r["parts"].append({"id": b.id, "hw": bool(b.device_hash), "ip": b.ip_address, "device": b.device, "uid": str(b.discord_user_id or "")})
    return sorted(({**v, "key": k, "name": k[7:], "uid": ids.get(k, 0)} for k, v in out.items()), key=lambda r: r["at"], reverse=True)


@owner_page
async def owner_banned(request: Request, f):
    if f is not None:
        key, part, bid = str(f.get("key", ""))[:40], f.get("do"), str(f.get("id", ""))
        row = next((b for b in await run(poster_bans) if b["key"] == key), None)
        if row is None:
            flash(request, "That ban is already gone.")
        elif part in ("hw", "ip") and bid.isdigit() and int(bid) in [x["id"] for x in row["parts"]]:
            await run(gateway.unban_part, int(bid), part)
            flash(request, "Hardware unbanned." if part == "hw" else "IP address unbanned.", True)
        elif part == "all":
            def lift():
                for b in gateway.list_bans():
                    if b.username == key:
                        gateway.remove_ban(b.id)
                gateway.remove_device_bans_of(key, 0)
                if row["discord"] and bridge.ready():
                    bridge.unban(int(row["discord"]))
            await run(lift)
            _OK.clear()
            flash(request, f"{row['name']} is unbanned." + (" Open their page and press Accept to let them back in." if row["uid"] else ""), True)
        return go("/owner/banned")
    return await page(request, "owner_banned.html", bans=await run(poster_bans))


@owner_page
async def owner_accounts(request: Request, f):
    """The owner's Whop accounts (and pages) with their logins. Each goes to one editor, by chance, when they are accepted."""
    if f is not None:
        do, lid = f.get("do"), int(f["id"]) if str(f.get("id", "")).isdigit() else 0
        login, secret = str(f.get("login", "")).strip()[:200], str(f.get("secret", "")).strip()[:200]
        if do in ("add", "add_whop", "new") and not os.getenv("SECRET_KEY"):          # the logins would be unreadable after the next restart
            flash(request, "Nothing was saved: SECRET_KEY is empty in the server's .env file. Fill it in first, then add the page again.")
            return go("/owner/accounts")
        if do == "add":
            got, bad = read_pages(f.get("page"))
            if bad or len(got.split()) != 1:
                flash(request, "Paste one page link, like https://www.tiktok.com/@name")
                return go("/owner/accounts")
            plat, _, name = got.partition(":")
            if not login or not secret:
                flash(request, "Type the login and the password of that page.")
                return go("/owner/accounts")

            def add():
                with db.Session.begin() as s:
                    has = s.scalar(select(Editor.username).where(Editor.status.in_(("approved", "paused")), (" " + Editor.pages + " ").contains(f" {got} ", autoescape=True)))
                    if has:
                        return f"{has} already posts on that page. Take it back from them first."
                    s.add(EdLogin(platform=plat, name=name, login=lock(login), secret=lock(secret)))
                    return ""
            try:
                why = await run(add)
            except IntegrityError:
                why = "That page is already in the list."
            flash(request, why or f"@{name} is added.", not why)
        elif do == "add_whop":
            name = login.lower()
            if not re.fullmatch(r"[\w.+\-]{1,64}@[\w\-]+(\.[\w\-]+)+|[\w.\-]{3,60}", name) or len(name) > 60:
                flash(request, "Type the email of the Whop account, like poster01@gmail.com")
                return go("/owner/accounts")

            def add_whop():
                with db.Session.begin() as s:
                    s.add(EdLogin(platform=WACC, name=name, login=lock(login), secret=lock(secret) if secret else ""))
            try:
                await run(add_whop)
                why = ""
            except IntegrityError:
                why = "That Whop account is already in the list."
            flash(request, why or f"{name} is added.", not why)
        elif do == "new" and lid:
            def new():
                with db.Session.begin() as s:
                    r = s.get(EdLogin, lid)
                    if r is None or not secret and r.platform != WACC:
                        return "Type the new password."
                    r.secret, r.seen_at = lock(secret) if secret else "", None
                    if login:
                        r.login = lock(login)
                    if r.state == "old":
                        r.state = "free"
                    return ""
            why = await run(new)
            flash(request, why or "Saved.", not why)
            r = next((r for r in await run(logins) if r["id"] == lid and r["state"] == "used"), None)
            who = await run(get_editor, r["uid"]) if r and not why else None
            if who is not None and who.dc_id and bridge.ready():
                later(bridge.dm, int(who.dc_id), "🔑 Your login changed", f"{r['label']} has a new password. Open it again: {PUBLIC_URL}{B}/{'' if r['plat'] == WACC else 'profile#accounts'}")
        elif do == "back" and lid:
            n = await run(take_back, 0, lid)
            flash(request, "Taken back. Change its password there now, then type the new one here." if n else "Nobody has that account.", bool(n))
        elif do == "remove" and lid:
            await run(take_back, 0, lid)

            def off():
                with db.Session.begin() as s:
                    s.execute(delete(EdLogin).where(EdLogin.id == lid))
            await run(off)
            flash(request, "Removed from the list.", True)
        if do in ("add", "add_whop", "new"):
            for n, dc, got in await run(give_waiting):
                request.session["flash"] = [f"Saved. {n} was waiting and got {', '.join(got)}.", True]
                if dc and bridge.ready():
                    later(bridge.dm, int(dc), *ready_dm(got))
        return go("/owner/accounts")
    return await page(request, "owner_accounts.html", rows=await run(logins))


@owner_page
async def owner_settings(request: Request, f):
    if f is not None and f.get("do") == "id_drive_all":
        folder = gdrive.folder_id(str(f.get("iddrive") or ""))
        if folder:
            await run(save_cfg, iddrive=folder)
        def send_all():
            done = miss = 0
            with db.Session() as s:
                rows = [(u.id, u.username, u.id_files) for u in s.scalars(select(Editor).where(Editor.id_files != "", Editor.id_drive == ""))]
            for uid, username, files in rows:
                drive_file_id, note = id_drive_copy(username, files.split(","))
                if drive_file_id:
                    change(uid, id_drive=drive_file_id)
                    done += 1
                else:
                    miss += 1
            return done, miss
        done, miss = await run(send_all)
        flash(request, f"Face ID photo sent to your Drive folder for {done} poster(s)." + (f" {miss} pending: link Drive as the owner on the main website and allow the Face ID folder on Google's page first." if miss else ""), bool(done) or not miss)
        return go("/owner/settings")
    if f is not None:
        # typed: what the owner receives per 1,000 views; kept: the editor's part of it, which every post is counted with
        gross, share, whop = cents_of(f.get("gross") or "0"), whole(f.get("share"), 1, 100, 40), clean(f.get("whop"), 80)
        rate = None if gross is None else round(gross * share / 100)
        role = clean(f.get("role"), 22)
        if role and not re.fullmatch(r"\d{15,22}", role):
            flash(request, "The poster role must be a role ID (17 to 20 digits). In Discord: Developer Mode on, right-click the role, Copy Role ID.")
        elif role and role in (await run(bridge.setting, bridge.ROLE_KEY), await run(db.get_setting, "gw_protect_role", "")):
            flash(request, "That is the main members' role. Use another role ID for posters, so they stay separate.")
        elif rate is None or (whop and not re.fullmatch(r"[\w\-]{4,80}", whop)):
            flash(request, "Check the rate (like 50 or 1.25) and the Whop client ID (starts with app_).")
        else:
            acct = "personal"   # locked: individual Whop per poster, no username/bio-code/relay
            await run(save_cfg, acct=acct, acctset=True, give=True, sharedset=True, indivset=True, rate=rate, gross=gross, share=share, cur="$" if f.get("cur") == "$" else "₱", whop=whop, whopreq=False, mine=f.get("mine") != "0", strict=whole(f.get("strict"), 0, 720, 24), every=whole(f.get("every"), 1, 365, 20), least=max(100, cents_of(f.get("least")) or (await run(cfg))["least"]), news=clean(f.get("news"), 400),
                      hours=whole(f.get("hours"), 0, 720, 8), tier=whole(f.get("tier"), 0, 100, 40), lands=clean(f.get("lands"), 200), role=clean(f.get("role"), 22),
                      rules="\n".join(t for t in (clean(x, 160) for x in str(f.get("rules", "")).splitlines()[:12]) if t), relay="", relay_secret="",
                      iddrive=gdrive.folder_id(str(f.get("iddrive") or "")) or FACE_DRIVE_FOLDER)
            if True:
                for n, dc, got in await run(give_waiting):
                    if dc and bridge.ready():
                        later(bridge.dm, int(dc), *ready_dm(got))
            fixed = await run(fill_rates)
            flash(request, "Saved." + (f" {fixed} post{'s' if fixed != 1 else ''} approved before a rate was set now count{'' if fixed != 1 else 's'} too." if fixed else ""), True)
        return go("/owner/settings")
    owner_user = await run(owner_drive_user)
    return await page(request, "owner_settings.html", tagban=gateway.tag_ban_cfg(await run(db.get_setting, "gw_tag_ban", "{}")), roles=await run(server_roles), back=back_url(), yt=bool(await run(clipfinder.api_key)),
                      iddrive_user=owner_user, iddrive_status=await run(gdrive.status, owner_user))


# ---------------- app ----------------
async def health(request: Request):
    return PlainTextResponse("ok")


async def _views_loop() -> None:
    await asyncio.sleep(60)
    while True:
        try:
            await run(old_files)
            await look_hd()
            if n := await run(refresh_youtube):
                log.info("YouTube views updated for %s posts", n)
        except Exception as e:  # noqa: BLE001
            log.warning("views loop: %s", str(e)[:200])
        await asyncio.sleep(3 * 3600)


async def _auto_loop() -> None:
    await asyncio.sleep(20)
    while True:
        try:
            await run(auto_retry_due)
        except Exception as e:  # noqa: BLE001
            log.warning("auto-submit loop: %s", str(e)[:200])
        await asyncio.sleep(60)


async def _strict_loop() -> None:
    """Every 10 minutes: the 24-hour rule, and a reminder on the cash-out day."""
    await asyncio.sleep(90)
    while True:
        try:
            await run(sweep, True)
            warn, out = await run(strict)
            for w in warn if bridge.ready() else []:
                if w["dc"]:
                    await run(bridge.dm, int(w["dc"]), "⏰ Send this today", w["text"] + f"\n\nSend it here: {PUBLIC_URL}{B}/posts\nIf nothing comes, your account is blocked.")
            for x in out:
                await run(set_poster_role, x["dc"], False)
                if x["dc"] and bridge.ready():
                    await run(bridge.dm, int(x["dc"]), "⛔ Your account is blocked", x["why"] + "\n\nMessage David_5522 on Discord if you want to come back.")
                tell_owner("⛔ Blocked by the 24-hour rule", f"{x['user']}: {x['why']}\nLet them back in or ban them for good: {PUBLIC_URL}{B}/owner/editor/{x['id']}\nChange the password of the account you gave them if they don't come back.")
            c, n = await run(cfg), await run(next_out)
            if n["stamp"] <= time.time() and c["told"] < c["out"] + 1 and await run(to_arrive):
                await run(save_cfg, told=time.time())
                tell_owner("🏦 Cash-out day", f"{c['every']} days have passed. Cash out on Whop, then press I cashed out: {PUBLIC_URL}{B}/owner#cash")
        except Exception as e:  # noqa: BLE001
            log.warning("24-hour rule: %s", str(e)[:200])
        await asyncio.sleep(600)


@contextlib.asynccontextmanager
async def _life(app):
    await run(make_tables)
    t = [asyncio.create_task(_views_loop()), asyncio.create_task(_strict_loop()), asyncio.create_task(_auto_loop())]
    yield
    for x in t:
        x.cancel()


class Headers:
    CSP = ("default-src 'self'; img-src 'self' https: data:; media-src 'self' blob:; "
           "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
           "font-src https://fonts.gstatic.com; script-src 'self' 'nonce-%s'; frame-ancestors 'none'; base-uri 'none'; form-action 'self' https://api.whop.com https://whop.com https://discord.com")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        scope["nonce"] = secrets.token_urlsafe(16)          # only our own inline scripts run

        async def out(m):
            if m["type"] == "http.response.start":
                h = m.setdefault("headers", [])
                h += [(b"content-security-policy", (self.CSP % scope["nonce"]).encode()), (b"x-content-type-options", b"nosniff"),
                      (b"referrer-policy", b"no-referrer"), (b"x-robots-tag", b"noindex")]
                if not scope.get("path", "").startswith(B + "/static"):
                    h.append((b"cache-control", b"no-store"))
            await send(m)
        await self.app(scope, receive, out if scope["type"] == "http" else send)


GP = ["GET", "POST"]
app = Starlette(
    routes=[Mount(B, routes=[Route("/", home), Route("/login", login, methods=GP), Route("/logout", logout, methods=["POST"]), Route("/apply", apply, methods=GP),
            Route("/waiting", waiting), Route("/verify", verify_page, methods=GP), Route("/terms", terms), Route("/split", split_page, methods=GP), Route("/clips", clips_page, methods=GP), Route("/clips/live", clips_live), Route("/clips/{cid:int}/{what}", clip_file), Route("/posts/analytics/{pid:int}", analytics, methods=GP), Route("/proof/{pid:int}", proof), Route("/posts", posts_page, methods=GP),
            Route("/standings", standings_page), Route("/profile", profile, methods=GP), Route("/whop", whop_page), Route("/whop/connect", whop_go, methods=["POST"]),
            Route("/whop/back", whop_back), Route("/link", link_page), Route("/discord/go", discord_go, methods=["POST"]),
            Route("/discord/back", discord_back), Route("/discord/open", discord_open), Route("/enter", enter), Route("/owner/login", owner_login, methods=GP), Route("/owner", owner_home, methods=GP),
            Route("/owner/shot/{uid:int}/{n:int}", owner_shot), Route("/owner/id/{uid:int}/{n:int}", owner_id_photo), Route("/owner/editor/{uid:int}", owner_editor, methods=GP), Route("/owner/post/{pid:int}", owner_post, methods=GP),
            Route("/owner/clips", owner_clips, methods=GP), Route("/owner/clips/{cid:int}/watch", owner_clip_watch, methods=["GET"]), Route("/owner/banned", owner_banned, methods=GP), Route("/owner/settings", owner_settings, methods=GP), Route("/owner/accounts", owner_accounts, methods=GP),
            Mount("/static", StaticFiles(directory="static/editors"))]), Route("/health", health)],
    middleware=[Middleware(Headers), Middleware(SessionMiddleware, secret_key=SECRET_KEY + ":editors", session_cookie="ed_session",
                                                https_only=PUBLIC_URL.startswith("https://"), same_site="lax", path=B, max_age=14 * 86400)],
    lifespan=_life,
)
