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
import time
import uuid
from pathlib import Path

from sqlalchemy import BigInteger, DateTime, Integer, String, Text, func, select
from sqlalchemy.orm import Mapped, mapped_column

import db
import databases

log = logging.getLogger("filehub")

MAX_BYTES = 1024 ** 3            # 1 GB
PART_BYTES = 16 * 1024 * 1024    # multipart chunk for the bucket upload

def _clean(name: str) -> str:
    import apikeys
    return apikeys.env(name)


S3_BUCKET = S3_ENDPOINT = S3_KEY_ID = S3_SECRET = S3_REGION = ""
_loaded = 0.0


def load_settings(force: bool = False) -> None:
    """Read the bucket settings again every minute, so a change on the API keys page works without a restart."""
    global S3_BUCKET, S3_ENDPOINT, S3_KEY_ID, S3_SECRET, S3_REGION, _loaded
    if not force and time.time() - _loaded < 60:
        return
    _loaded = time.time()
    # Accept the endpoint the way providers show it: with or without https://, with a trailing slash,
    # or with the bucket name stuck in front ("bucket.s3.us-west-004.backblazeb2.com").
    bucket, ep = _clean("FILES_S3_BUCKET"), _clean("FILES_S3_ENDPOINT").rstrip("/")
    if ep and "://" not in ep:
        ep = "https://" + ep
    if bucket and f"://{bucket}." in ep:
        ep = ep.replace(f"://{bucket}.", "://", 1)
    ep = re.sub(r"(https?://[^/]+)/.*$", r"\1", ep)          # drop any path after the host
    S3_BUCKET, S3_ENDPOINT = bucket, ep
    S3_KEY_ID, S3_SECRET = _clean("FILES_S3_KEY_ID"), _clean("FILES_S3_SECRET")
    m = re.search(r"s3\.([a-z0-9-]+)\.backblazeb2\.com", ep)
    # Backblaze: the region is the one in the endpoint (a different one typed in the settings can't work); R2 uses "auto"
    S3_REGION = m.group(1) if m else (_clean("FILES_S3_REGION") or "auto")


def test_bucket() -> tuple:
    """(works?, what to tell the owner): writes, reads and deletes one tiny file."""
    load_settings(True)
    if not bucket_ready():
        return False, "the storage settings are not complete"
    try:
        c, key = _s3(), f"files/_test_{uuid.uuid4().hex}.txt"
        c.put_object(Bucket=S3_BUCKET, Key=key, Body=b"ok")
        good = c.get_object(Bucket=S3_BUCKET, Key=key)["Body"].read() == b"ok"
        c.delete_object(Bucket=S3_BUCKET, Key=key)
        return good, "saving, reading and deleting work"
    except Exception as e:  # noqa: BLE001
        return False, str(e).replace(S3_SECRET, "***")[:200]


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
    load_settings()
    return bool(S3_ENDPOINT and S3_BUCKET and S3_KEY_ID and S3_SECRET)


def _s3():
    load_settings()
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
        # storage_kind: 1 = R2/S3 bucket, 2 = 'File storage' database, 0 = local disk.
        # The database kind is what saves uploads when no bucket is set (Render disk is
        # wiped on redeploy): a big VPS Postgres holds the file in 4 MB chunks.
        self._db_url = "" if bucket_ready() else databases.file_url()
        self.storage_kind = 1 if bucket_ready() else (2 if self._db_url else 0)
        self.in_bucket = self.storage_kind == 1
        self._buf = bytearray()
        self._parts = []
        self._seq = 0
        if self.in_bucket:
            self._c = _s3()
            self._mp = self._c.create_multipart_upload(Bucket=S3_BUCKET, Key=self.key)["UploadId"]
        elif self.storage_kind == 2:
            pass
        else:
            self.path = LOCAL_DIR / self.key
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "wb")

    def write(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > MAX_BYTES:
            raise ValueError("too_big")
        if self.storage_kind == 0:
            self._fh.write(chunk)
            return
        self._buf += chunk
        if len(self._buf) >= (PART_BYTES if self.in_bucket else 4 * 1024 * 1024):
            self._flush()

    def _flush(self) -> None:
        if self.storage_kind == 2:
            databases.put_blob_chunk(self._db_url, self.key, self._seq, bytes(self._buf))
            self._seq += 1
            self._buf = bytearray()
            return
        n = len(self._parts) + 1
        r = self._c.upload_part(Bucket=S3_BUCKET, Key=self.key, UploadId=self._mp, PartNumber=n,
                                Body=bytes(self._buf))
        self._parts.append({"ETag": r["ETag"], "PartNumber": n})
        self._buf = bytearray()

    def finish(self) -> None:
        if self.storage_kind == 0:
            self._fh.close()
            return
        if self.storage_kind == 2:
            if self._buf or self._seq == 0:
                self._flush()
            return
        if self._buf or not self._parts:
            self._flush()
        self._c.complete_multipart_upload(Bucket=S3_BUCKET, Key=self.key, UploadId=self._mp,
                                          MultipartUpload={"Parts": self._parts})

    def abort(self) -> None:
        try:
            if self.in_bucket:
                self._c.abort_multipart_upload(Bucket=S3_BUCKET, Key=self.key, UploadId=self._mp)
            elif self.storage_kind == 2:
                databases.delete_blob(self.key)
            else:
                self._fh.close()
                self.path.unlink(missing_ok=True)
        except Exception:
            log.exception("Could not clean up a cancelled upload")


def download_url(f: SharedFile) -> str:
    """A short-lived signed link straight to the bucket (empty for local files)."""
    if f.in_bucket != 1:
        return ""
    return _s3().generate_presigned_url(
        "get_object", ExpiresIn=3600,
        Params={"Bucket": S3_BUCKET, "Key": f.storage_key,
                "ResponseContentDisposition": f'attachment; filename="{f.filename}"'})


def local_path(f: SharedFile) -> Path | None:
    p = LOCAL_DIR / f.storage_key
    return p if (f.in_bucket == 0 and p.is_file()) else None


def delete_stored(f: SharedFile) -> None:
    try:
        if f.in_bucket == 1:
            _s3().delete_object(Bucket=S3_BUCKET, Key=f.storage_key)
        elif f.in_bucket == 2:
            databases.delete_blob(f.storage_key)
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








async def db_run(fn, *a):
    import asyncio
    return await asyncio.to_thread(fn, *a)


def iter_stored(f):
    """Stream a file stored in a 'File storage' database (in_bucket == 2)."""
    yield from databases.iter_blob(f.storage_key)


def storage_ready() -> bool:
    """True when uploads land somewhere permanent: bucket or File storage database."""
    return bucket_ready() or bool(databases.file_url())
