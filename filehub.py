"""File uploads: the admin uploads a file (up to 1 GB) on the dashboard, the bot posts it in the
channel set for its category, members download it from the member website, and every download
is recorded in the download history.

Storage: an S3-compatible bucket (Cloudflare R2, Backblaze B2, AWS S3) when FILES_S3_* is set,
because Render's own disk is wiped on every redeploy. Without it, files go to FILES_DIR on the
local disk and are lost on the next deploy (the dashboard says so).
"""
import datetime as dt
import logging
import os
import re
import uuid
from pathlib import Path

from sqlalchemy import BigInteger, DateTime, Integer, String, Text, func, select
from sqlalchemy.orm import Mapped, mapped_column

import db

log = logging.getLogger("filehub")

MAX_BYTES = 1024 ** 3            # 1 GB
PART_BYTES = 16 * 1024 * 1024    # multipart chunk for the bucket upload

def _clean(name: str) -> str:
    return os.getenv(name, "").strip().strip('"').strip("'").strip()


# Accept the endpoint the way providers show it: with or without https://, with a trailing slash,
# or with the bucket name stuck in front ("bucket.s3.us-west-004.backblazeb2.com").
S3_BUCKET = _clean("FILES_S3_BUCKET")
_ep = _clean("FILES_S3_ENDPOINT").rstrip("/")
if _ep and "://" not in _ep:
    _ep = "https://" + _ep
if S3_BUCKET and f"://{S3_BUCKET}." in _ep:
    _ep = _ep.replace(f"://{S3_BUCKET}.", "://", 1)
_ep = re.sub(r"(https?://[^/]+)/.*$", r"\1", _ep)   # drop any path after the host
S3_ENDPOINT = _ep
S3_KEY_ID = _clean("FILES_S3_KEY_ID")
S3_SECRET = _clean("FILES_S3_SECRET")
S3_REGION = _clean("FILES_S3_REGION")
if not S3_REGION or S3_REGION == "auto":
    _m = re.search(r"s3\.([a-z0-9-]+)\.backblazeb2\.com", S3_ENDPOINT)
    S3_REGION = _m.group(1) if _m else "auto"   # Backblaze needs its real region; R2 uses "auto"
LOCAL_DIR = Path(os.getenv("FILES_DIR", "data/files"))


class SharedFile(db.Base):
    __tablename__ = "shared_files"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(80), default="", index=True)
    filename: Mapped[str] = mapped_column(String(255))
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    storage_key: Mapped[str] = mapped_column(String(300))
    in_bucket: Mapped[int] = mapped_column(Integer, default=0)
    channel_id: Mapped[int] = mapped_column(BigInteger, default=0)
    message_id: Mapped[int] = mapped_column(BigInteger, default=0)
    downloads: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class FileDownload(db.Base):
    __tablename__ = "file_downloads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    file_id: Mapped[int] = mapped_column(Integer, index=True)
    file_title: Mapped[str] = mapped_column(String(200), default="")
    username: Mapped[str] = mapped_column(String(120), default="", index=True)
    discord_user_id: Mapped[int] = mapped_column(BigInteger, default=0)
    ip_address: Mapped[str] = mapped_column(String(80), default="")
    device: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow, index=True)


# ---------- storage ----------

def bucket_ready() -> bool:
    return bool(S3_ENDPOINT and S3_BUCKET and S3_KEY_ID and S3_SECRET)


def _s3():
    import boto3
    from botocore.config import Config
    return boto3.client("s3", endpoint_url=S3_ENDPOINT, aws_access_key_id=S3_KEY_ID,
                        aws_secret_access_key=S3_SECRET, region_name=S3_REGION,
                        config=Config(signature_version="s3v4", retries={"max_attempts": 3}))


def safe_name(name: str) -> str:
    name = os.path.basename(name or "").strip() or "file"
    name = re.sub(r"[^A-Za-z0-9._ ()-]+", "_", name)
    return name[:180]


class Upload:
    """Receives the file in chunks and writes it to the bucket (multipart) or the local disk."""

    def __init__(self, filename: str):
        self.filename = safe_name(filename)
        self.key = f"files/{uuid.uuid4().hex}/{self.filename}"
        self.size = 0
        self.in_bucket = bucket_ready()
        self._buf = bytearray()
        self._parts = []
        if self.in_bucket:
            self._c = _s3()
            self._mp = self._c.create_multipart_upload(Bucket=S3_BUCKET, Key=self.key)["UploadId"]
        else:
            self.path = LOCAL_DIR / self.key
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "wb")

    def write(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > MAX_BYTES:
            raise ValueError("too_big")
        if not self.in_bucket:
            self._fh.write(chunk)
            return
        self._buf += chunk
        if len(self._buf) >= PART_BYTES:
            self._flush()

    def _flush(self) -> None:
        n = len(self._parts) + 1
        r = self._c.upload_part(Bucket=S3_BUCKET, Key=self.key, UploadId=self._mp, PartNumber=n,
                                Body=bytes(self._buf))
        self._parts.append({"ETag": r["ETag"], "PartNumber": n})
        self._buf = bytearray()

    def finish(self) -> None:
        if not self.in_bucket:
            self._fh.close()
            return
        if self._buf or not self._parts:
            self._flush()
        self._c.complete_multipart_upload(Bucket=S3_BUCKET, Key=self.key, UploadId=self._mp,
                                          MultipartUpload={"Parts": self._parts})

    def abort(self) -> None:
        try:
            if self.in_bucket:
                self._c.abort_multipart_upload(Bucket=S3_BUCKET, Key=self.key, UploadId=self._mp)
            else:
                self._fh.close()
                self.path.unlink(missing_ok=True)
        except Exception:
            log.exception("Could not clean up a cancelled upload")


def download_url(f: SharedFile) -> str:
    """A short-lived signed link straight to the bucket (empty for local files)."""
    if not f.in_bucket:
        return ""
    return _s3().generate_presigned_url(
        "get_object", ExpiresIn=3600,
        Params={"Bucket": S3_BUCKET, "Key": f.storage_key,
                "ResponseContentDisposition": f'attachment; filename="{f.filename}"'})


def local_path(f: SharedFile) -> Path | None:
    p = LOCAL_DIR / f.storage_key
    return p if (not f.in_bucket and p.is_file()) else None


def delete_stored(f: SharedFile) -> None:
    try:
        if f.in_bucket:
            _s3().delete_object(Bucket=S3_BUCKET, Key=f.storage_key)
        else:
            (LOCAL_DIR / f.storage_key).unlink(missing_ok=True)
    except Exception:
        log.exception("Could not delete stored file %s", f.storage_key)


# ---------- database ----------

def add_file(**kw) -> SharedFile:
    with db.Session.begin() as s:
        f = SharedFile(**kw)
        s.add(f)
        s.flush()
        return f


def get_file(fid: int) -> SharedFile | None:
    with db.Session() as s:
        return s.get(SharedFile, fid)


def list_files() -> list:
    with db.Session() as s:
        return list(s.scalars(select(SharedFile).order_by(SharedFile.created_at.desc())).all())


def set_post(fid: int, channel_id: int, message_id: int) -> None:
    with db.Session.begin() as s:
        f = s.get(SharedFile, fid)
        if f:
            f.channel_id, f.message_id = channel_id, message_id


def remove_file(fid: int) -> SharedFile | None:
    with db.Session.begin() as s:
        f = s.get(SharedFile, fid)
        if f:
            s.delete(f)
        return f


def record_download(f: SharedFile, username: str, uid: int, ip: str, device: str) -> None:
    with db.Session.begin() as s:
        row = s.get(SharedFile, f.id)
        if row:
            row.downloads = (row.downloads or 0) + 1
        s.add(FileDownload(file_id=f.id, file_title=f.title[:200], username=(username or "")[:120],
                           discord_user_id=uid or 0, ip_address=(ip or "")[:80], device=(device or "")[:200]))


def download_history(limit: int = 300) -> list:
    with db.Session() as s:
        return list(s.scalars(select(FileDownload).order_by(FileDownload.created_at.desc()).limit(limit)).all())


def download_total() -> int:
    with db.Session() as s:
        return int(s.scalar(select(func.count()).select_from(FileDownload)) or 0)


def clear_history() -> int:
    with db.Session.begin() as s:
        rows = s.scalars(select(FileDownload)).all()
        for r in rows:
            s.delete(r)
        return len(rows)


# ---------- categories: name -> channel ----------

def categories() -> dict:
    import json
    try:
        data = json.loads(db.get_setting("files_categories", "") or "{}")
        return {str(k): int(v or 0) for k, v in data.items()} if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def save_categories(data: dict) -> None:
    import json
    db.set_setting("files_categories", json.dumps({k: str(v) for k, v in data.items()}))


def human_size(n: int) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


# ---------- Discord post ----------

POST_ERRORS: dict = {}   # file id -> why its last Discord post failed (shown on the Files page)


async def post_to_discord(f: SharedFile, channel_id: int, site_url: str) -> str:
    """Post the file announcement with a Download button. Returns '' or an error message."""
    err = await _post(f, channel_id, site_url)
    if err:
        POST_ERRORS[f.id] = err
        log.warning("File %s not posted to Discord: %s", f.id, err)
    else:
        POST_ERRORS.pop(f.id, None)
    return err


async def _post(f: SharedFile, channel_id: int, site_url: str) -> str:
    import discord
    import discord_bot
    b = discord_bot.bot
    if not channel_id:
        return "No channel set for this category."
    if not b.is_ready():
        return "The bot is offline."
    ch = b.get_channel(channel_id)
    if ch is None:
        try:
            ch = await b.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return "The bot can't see that channel."
    link = f"{site_url.rstrip('/')}/watch/files#file-{f.id}" if site_url else ""
    e = discord.Embed(title=f.title[:250], description=(f.description or "")[:3500], color=0x2747C7)
    e.add_field(name="File", value=f"`{f.filename[:90]}`", inline=True)
    e.add_field(name="Size", value=human_size(f.size), inline=True)
    if f.category:
        e.add_field(name="Category", value=f.category[:100], inline=True)
    e.set_footer(text="Members only: log in on the website to download.")
    view = None
    if link.startswith("http"):
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Download", url=link, emoji="⬇️"))
    try:
        msg = await ch.send(embed=e, view=view) if view else await ch.send(embed=e)
    except discord.Forbidden:
        return "The bot isn't allowed to post in that channel."
    except discord.HTTPException as ex:
        return f"Discord error: {ex}"
    await db_run(set_post, f.id, ch.id, msg.id)
    return ""


async def delete_post(f: SharedFile) -> None:
    import discord
    import discord_bot
    if not (f.channel_id and f.message_id and discord_bot.bot.is_ready()):
        return
    try:
        ch = discord_bot.bot.get_channel(f.channel_id) or await discord_bot.bot.fetch_channel(f.channel_id)
        msg = await ch.fetch_message(f.message_id)
        await msg.delete()
    except (discord.NotFound, discord.Forbidden, discord.HTTPException, AttributeError):
        pass


async def db_run(fn, *a):
    import asyncio
    return await asyncio.to_thread(fn, *a)
