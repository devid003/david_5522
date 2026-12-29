"""Devinity public tools: a small public area on the same domain.

Only Auto Clip, Studio Link and Auto Edit are exposed here.  This module is
intentionally separate from the private member area: a public Gmail session
never grants member/admin access, and the private tools are not linked.

Ad policy notes (important):
* AdSense is display-only here.  Nothing asks a visitor to interact with an
  ad, ads are labelled, separated from buttons/forms, and never gate a
  download or credit.  Credits are enforced server-side only.
* No ad units on login, admin, download, error or locked screens. The
  verification script is in the head of public content pages for the crawler.
"""
from __future__ import annotations

import asyncio
import http.cookiejar
import ipaddress
import shutil
import socket
import subprocess
import tempfile
import traceback
import urllib.error
import zipfile
import datetime as dt
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route

TZ = ZoneInfo("Asia/Manila")
TOOLS = {
    "auto-clip": {
        "name": "Auto Clip",
        "tagline": "Turn a long video you own into short, vertical clips.",
        "input_label": "Public video URL you own or have permission to edit",
        "placeholder": "https://…",
        "guide": [
            ("Start with rights and a clear moment", "Use only a video you recorded, licensed, or have written permission to edit. The strongest clips usually contain one complete idea: a question and answer, a before-and-after, a mistake and correction, or a short story with a payoff. Avoid starting in the middle of a sentence."),
            ("Choose the source", "Paste a public HTTPS link to your source. Private, login-only, paywalled and DRM-protected material is not accepted. A clean original file or a public link from your own channel works best."),
            ("Frame for vertical viewing", "Keep faces, hands and the product away from the extreme edges. Leave room at the bottom for captions and platform controls. If the important action is wide, a centre crop may cut it off, so choose a moment that still reads on a phone."),
            ("Captions and sound", "Check names, numbers and product words in captions. Keep speech clear above music, remove long silence, and do not add music or sound effects unless you have the right to use them commercially."),
            ("Review before publishing", "Watch the whole clip once. Confirm the first two seconds make sense without context, the ending is complete, no private information is visible, and the title does not promise something the clip does not show."),
        ],
    },
    "studio-link": {
        "name": "Studio Link",
        "tagline": "Plan and queue a Blender or studio scene from the browser.",
        "input_label": "Scene brief (characters, setting, action, camera and duration)",
        "placeholder": "Example: 9:16, 12 seconds, a small robot walks through a rainy market, slow push-in…",
        "guide": [
            ("Write a shootable brief", "Name the format, duration, characters, setting, one main action and the camera move. A brief such as “9:16, 12 seconds, a robot crosses a rainy market while the camera slowly pushes in” is easier to build than a long list of unrelated effects."),
            ("Separate character motion from camera motion", "Say what the character does and what the camera does. Walking, turning, waving, picking up an object and reacting are character actions; pan, tilt, dolly and orbit are camera actions. A good scene normally needs both."),
            ("Keep assets legal and consistent", "Use characters, fonts, textures, music and models you created or are licensed to use. Keep character colours, clothing and proportions consistent from scene to scene, and credit assets when their licence requires it."),
            ("Preview before a final render", "Check framing, feet contact, hand grips, lip movement, captions and spelling in a fast preview. Fixing a stiff pose or cropped head in preview is much cheaper than discovering it after a final render."),
            ("Prepare the delivery", "State the final size, frame rate, caption language and whether you need voice, music and sound effects as separate files. Keep a copy of the project and the approved preview with the final video."),
        ],
    },
    "auto-edit": {
        "name": "Auto Edit",
        "tagline": "Assemble a clean edit from a source you have the right to use.",
        "input_label": "Public source URL you own or have permission to edit",
        "placeholder": "https://…",
        "guide": [
            ("Define the finished video first", "Write the audience, length, format and one-sentence promise before editing. Every cut should support that promise. If a section does not add information, emotion or proof, it is a candidate to remove."),
            ("Build a clean structure", "Open with the result or problem, show the process in logical order, then finish with the outcome and one clear next step. Avoid repeating the same point in the hook, body and ending."),
            ("Protect picture and audio quality", "Use the best source available, keep faces in frame, balance dialogue, and avoid stretching vertical or horizontal video. Captions should be readable on a phone and should not cover faces or important action."),
            ("Use only cleared material", "Music, clips, images, fonts and voice recordings need a licence that covers your intended use. Keep licence receipts and source links with the project."),
            ("Final quality check", "Check the first frame, captions, spelling, audio peaks, black frames, frozen frames, export size and the final second. Publish only after watching the exported file, not only the editor preview."),
        ],
    },
}
DAILY_LIMIT = 2
CAPACITY_SOFT = 15          # show the "15-20 members" notice from here
CAPACITY_MAX = 20           # at 20 active public users, new jobs waitlist
WAITLIST_MESSAGE = "BE RIGHT BACK at your service TIKTOK: @_Devidz"
OWNER_DRIVE_FOLDER_ID = "1yW9FE85jQpPNeW8LbN5Atp21_1xvoVcY"
OWNER_LOG_DRIVE_FOLDER_ID = "1XeFt6EFH5JTdNeI9QVfF_RIbJ7MgfkcW"
WORKERS = ("interserver", "github", "contabo")
WORKER_LABELS = {"interserver": "Server 1 TikTok @_Devidz",
                 "github": "Server 2 TikTok @_Devidz",
                 "contabo": "Server 3 TikTok @_Devidz"}
_LOCK = threading.RLock()
_ENGINE = None
_RATES: dict[str, list[float]] = {}


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _secret() -> bytes:
    return (_env("SECRET_KEY") or "devinity-public-tools-local-secret").encode()


def _hash(value: str, label: str = "") -> str:
    return hmac.new(_secret(), f"{label}:{value}".encode(), hashlib.sha256).hexdigest()


def _now() -> dt.datetime:
    return dt.datetime.now(TZ)


def _today() -> str:
    return _now().date().isoformat()


def _iso() -> str:
    return _now().isoformat(timespec="seconds")


def canonical_email(email: str) -> str:
    email = (email or "").strip().lower()
    local, sep, domain = email.partition("@")
    if not sep:
        return email
    if domain in {"gmail.com", "googlemail.com"}:
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def is_gmail(email: str) -> bool:
    return bool(re.fullmatch(r"[^@\s]+@(gmail\.com|googlemail\.com)", (email or "").strip().lower()))


def owner_emails() -> set[str]:
    raw = _env("PUBLIC_TOOLS_OWNER_EMAILS") or _env("PUBLIC_TOOLS_OWNER_EMAIL")
    return {canonical_email(x) for x in re.split(r"[,;\s]+", raw) if x.strip()}


def is_owner(email: str) -> bool:
    return canonical_email(email) in owner_emails()


def _engine():
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE
    with _LOCK:
        if _ENGINE is not None:
            return _ENGINE
        url = _env("PUBLIC_TOOLS_DATABASE_URL")
        if url:
            if url.startswith("postgres://"):
                url = "postgresql+psycopg2://" + url[len("postgres://"):]
            elif url.startswith("postgresql://"):
                url = "postgresql+psycopg2://" + url[len("postgresql://"):]
            engine = create_engine(url, pool_pre_ping=True,
                                   connect_args={"check_same_thread": False} if url.startswith("sqlite") else {})
        else:
            import db  # existing website database; public tables are separate
            engine = db.engine
        _init_db(engine)  # only cache after init succeeds, so a transient DB
        _ENGINE = engine  # failure retries on the next request instead of sticking
        return _ENGINE


def _init_db(engine) -> None:
    stmts = [
        """CREATE TABLE IF NOT EXISTS public_tool_users (
            email TEXT PRIMARY KEY, canonical_email TEXT UNIQUE NOT NULL, google_sub TEXT UNIQUE NOT NULL,
            name TEXT DEFAULT '', picture TEXT DEFAULT '', device_hash TEXT DEFAULT '', cookie_hash TEXT DEFAULT '',
            ip_address TEXT DEFAULT '', user_agent TEXT DEFAULT '', locked INTEGER DEFAULT 0,
            lock_reason TEXT DEFAULT '', mismatch_count INTEGER DEFAULT 0,
            hardware_json TEXT DEFAULT '{}', created_at TEXT NOT NULL, last_login_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS public_tool_usage (
            email TEXT NOT NULL, day TEXT NOT NULL, reserved INTEGER DEFAULT 0, downloaded INTEGER DEFAULT 0,
            PRIMARY KEY(email, day))""",
        """CREATE TABLE IF NOT EXISTS public_tool_jobs (
            trace_id TEXT PRIMARY KEY, email TEXT NOT NULL, tool TEXT NOT NULL, input_text TEXT DEFAULT '',
            status TEXT DEFAULT 'queued', day TEXT NOT NULL, credit_before INTEGER DEFAULT 0,
            credit_after INTEGER DEFAULT 0, refunded INTEGER DEFAULT 0, created_at TEXT NOT NULL,
            downloaded_at TEXT DEFAULT '')""",
        """CREATE TABLE IF NOT EXISTS public_tool_events (
            id TEXT PRIMARY KEY, ts TEXT NOT NULL, email TEXT DEFAULT '', event TEXT NOT NULL,
            tool TEXT DEFAULT '', ip_address TEXT DEFAULT '', device_hash TEXT DEFAULT '',
            credit_before INTEGER, credit_after INTEGER, ad_status TEXT DEFAULT 'not_applicable',
            result TEXT DEFAULT '', trace_id TEXT DEFAULT '', hardware_json TEXT DEFAULT '{}', prev_hash TEXT DEFAULT '', line_hash TEXT DEFAULT '')""",
        """CREATE TABLE IF NOT EXISTS public_tool_messages (
            id TEXT PRIMARY KEY, ts TEXT NOT NULL, name TEXT DEFAULT '', email TEXT DEFAULT '',
            subject TEXT DEFAULT '', message TEXT NOT NULL, ip_address TEXT DEFAULT '', status TEXT DEFAULT 'new')""",
        """CREATE TABLE IF NOT EXISTS public_tool_bans (
            ban_key TEXT PRIMARY KEY, kind TEXT NOT NULL, value TEXT NOT NULL,
            email TEXT DEFAULT '', bound_email TEXT DEFAULT '', reason TEXT DEFAULT '',
            hardware_json TEXT DEFAULT '{}', active INTEGER DEFAULT 1, created_at TEXT NOT NULL, unbanned_at TEXT DEFAULT '',
            unbanned_by TEXT DEFAULT '')""",
        """CREATE TABLE IF NOT EXISTS public_tool_settings (
            key TEXT PRIMARY KEY, value TEXT DEFAULT '', updated_at TEXT DEFAULT '')""",
        """CREATE TABLE IF NOT EXISTS public_tool_workers (
            worker TEXT PRIMARY KEY, slots INTEGER DEFAULT 0, busy INTEGER DEFAULT 0,
            note TEXT DEFAULT '', seen_at TEXT NOT NULL)""",
    ]
    with engine.begin() as c:
        for stmt in stmts:
            c.execute(text(stmt))
    # Additive migrations for databases created by earlier versions. Each ALTER
    # gets its own transaction: on Postgres a duplicate-column error aborts the
    # whole transaction, so sharing one would silently skip every later column
    # (options_json/worker/…) and break job queueing on upgraded databases.
    for table, column, ddl in (
        ("public_tool_users", "drive_link", "TEXT DEFAULT ''"),
        ("public_tool_jobs", "options_json", "TEXT DEFAULT '{}'"),
        ("public_tool_jobs", "drive_link", "TEXT DEFAULT ''"),
        ("public_tool_jobs", "worker", "TEXT DEFAULT ''"),
        ("public_tool_users", "hardware_json", "TEXT DEFAULT '{}'"),
        ("public_tool_events", "hardware_json", "TEXT DEFAULT '{}'"),
        ("public_tool_bans", "hardware_json", "TEXT DEFAULT '{}'"),
        ("public_tool_jobs", "progress", "INTEGER DEFAULT 0"),
        ("public_tool_jobs", "progress_message", "TEXT DEFAULT ''"),
    ):
        try:
            with engine.begin() as c:
                c.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
        except Exception:
            pass  # column already exists


def _rows(sql: str, params: dict | None = None) -> list[dict]:
    with _engine().connect() as c:
        return [dict(r) for r in c.execute(text(sql), params or {}).mappings().all()]


def _one(sql: str, params: dict | None = None) -> dict | None:
    rows = _rows(sql, params)
    return rows[0] if rows else None


def _exec(sql: str, params: dict | None = None) -> int:
    with _engine().begin() as c:
        return c.execute(text(sql), params or {}).rowcount or 0


_DIR_CACHE: dict[tuple[str, str], Path] = {}


def _safe_dir(env_name: str, default_rel: str, name: str) -> Path:
    """First writable directory wins; queueing must never die on a bad path.

    The configured/default path can be unwritable in production (read-only
    deploy dir, wrong CWD, a file where a folder should be). Fall back to a
    data dir beside this module, then to the system temp dir. Relative paths
    resolve beside the module, not the process CWD, so the web process and
    workers always agree on the location.
    """
    configured = _env(env_name)
    key = (name, configured)
    cached = _DIR_CACHE.get(key)
    if cached is not None:
        return cached
    base = Path(__file__).resolve().parent
    candidates = []
    if configured:
        p = Path(configured)
        candidates.append(p if p.is_absolute() else base / p)
    candidates.append(base / default_rel)
    candidates.append(Path(tempfile.gettempdir()) / "devinity-public-tools" / name)
    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / f".write-test-{os.getpid()}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            _DIR_CACHE[key] = cand
            return cand
        except Exception:
            continue
    # Last resort: return the temp path anyway; callers that write files treat
    # failures as non-fatal (the DB row is the authoritative queue).
    fallback = candidates[-1]
    _DIR_CACHE[key] = fallback
    return fallback


def _log_dir() -> Path:
    return _safe_dir("PUBLIC_TOOLS_LOG_DIR", "data/public-tools-logs", "logs")


def _queue_dir() -> Path:
    return _safe_dir("PUBLIC_TOOLS_QUEUE_DIR", "data/public-tools-queue", "queue")


def _output_dir() -> Path:
    return _safe_dir("PUBLIC_TOOLS_OUTPUT_DIR", "data/public-tools-output", "output")


def _clean(value: object, limit: int = 300) -> str:
    return re.sub(r"[\r\n\t|]+", " ", str(value or "")).strip()[:limit]


_HARDWARE_KEYS = ("device_type", "model", "platform", "platform_version", "architecture",
                  "bitness", "browser", "ram_gb", "cpu_cores", "gpu_vendor", "gpu_renderer",
                  "screen", "pixel_ratio", "color_depth", "touch_points",
                  "storage_quota_gb", "storage_usage_gb", "language", "timezone")


def clean_hardware_info(raw) -> dict:
    """Whitelist browser-provided hardware signals; never invent exact parts.

    Browsers cannot read the exact SSD model or motherboard, so those are
    explicitly labelled unavailable instead of guessed.
    """
    data = {}
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw[:6000])
        except Exception:
            data = {}
    elif isinstance(raw, dict):
        data = raw
    if not isinstance(data, dict):
        data = {}
    out = {}
    for key in _HARDWARE_KEYS:
        value = data.get(key)
        if value is None or value == "":
            continue
        if key in {"ram_gb", "storage_quota_gb", "storage_usage_gb", "pixel_ratio"}:
            try:
                out[key] = round(float(value), 2)
            except (TypeError, ValueError):
                pass
        elif key in {"cpu_cores", "color_depth", "touch_points"}:
            try:
                out[key] = int(value)
            except (TypeError, ValueError):
                pass
        else:
            out[key] = _clean(value, 180)
    if out.get("device_type") not in {"Phone", "Tablet", "PC"}:
        out["device_type"] = out.get("device_type") or "Unknown"
    out.setdefault("model", "unavailable (browser did not provide exact model)")
    out["ssd"] = "unavailable (browser cannot access exact SSD model)"
    out["motherboard"] = "unavailable (browser cannot access exact motherboard)"
    return out


def hardware_summary(raw) -> str:
    hw = clean_hardware_info(raw)
    parts = [hw.get("device_type", "Unknown"), f"model {hw.get('model', 'unavailable')}"]
    if hw.get("platform"):
        parts.append("platform " + str(hw["platform"]) +
                     (f" {hw['platform_version']}" if hw.get("platform_version") else ""))
    if hw.get("ram_gb") is not None:
        parts.append(f"RAM {hw['ram_gb']} GB (browser deviceMemory)")
    if hw.get("cpu_cores"):
        parts.append(f"CPU {hw['cpu_cores']} cores")
    gpu = " ".join(str(hw.get(k, "")) for k in ("gpu_vendor", "gpu_renderer")).strip()
    if gpu:
        parts.append("GPU " + gpu)
    if hw.get("screen"):
        parts.append("screen " + str(hw["screen"]) +
                     (f" @{hw['pixel_ratio']}x" if hw.get("pixel_ratio") else ""))
    if hw.get("storage_quota_gb") is not None:
        parts.append(f"storage quota {hw['storage_quota_gb']} GB" +
                     (f", used {hw['storage_usage_gb']} GB" if hw.get("storage_usage_gb") is not None else ""))
    parts.append("SSD " + hw["ssd"])
    parts.append("motherboard " + hw["motherboard"])
    return "; ".join(parts)


def log_event(email: str, event: str, tool: str = "", ip: str = "", device_hash: str = "",
              credit_before=None, credit_after=None, result: str = "", trace_id: str = "",
              hardware=None) -> str:
    """Owner-only DB + txt logger with a hash chain. Ad status is never a gate.

    Logging must never break the action it records: a full/read-only disk or a
    missing events table previously turned a successfully queued job into a
    "could not queue" error after the credit was already reserved.
    """
    trace_id = trace_id or secrets.token_hex(8)
    ts = _iso()
    try:
        with _LOCK:
            hw = clean_hardware_info(hardware) if hardware else {}
            prev = ""
            path = None
            try:
                path = _log_dir() / f"{_today()}.txt"
                if path.exists() and path.stat().st_size:
                    with path.open("rb") as f:
                        f.seek(max(0, path.stat().st_size - 8192))
                        tail = f.read().decode("utf-8", "ignore").strip().splitlines()
                        if tail:
                            prev = tail[-1].rsplit("|", 1)[-1].strip()
            except Exception:
                path = None
            fields = [ts, _clean(email, 160), _clean(event, 40), _clean(tool, 40), _clean(ip, 64),
                      (device_hash or "")[:16], "" if credit_before is None else str(credit_before),
                      "" if credit_after is None else str(credit_after), "not_applicable",
                      _clean(result, 240), _clean(hardware_summary(hw) if hw else "", 700), trace_id, prev]
            line_hash = hashlib.sha256("|".join(fields).encode()).hexdigest()
            if path is not None:
                try:
                    with path.open("a", encoding="utf-8") as f:
                        f.write("|".join(fields + [line_hash]) + "\n")
                except Exception:
                    pass
            try:
                _exec("""INSERT INTO public_tool_events
                    (id,ts,email,event,tool,ip_address,device_hash,credit_before,credit_after,ad_status,result,trace_id,hardware_json,prev_hash,line_hash)
                    VALUES (:id,:ts,:email,:event,:tool,:ip,:dev,:cb,:ca,'not_applicable',:result,:trace,:hw,:prev,:hash)""",
                    {"id": secrets.token_hex(12), "ts": ts, "email": _clean(email, 160), "event": _clean(event, 40),
                     "tool": _clean(tool, 40), "ip": _clean(ip, 64), "dev": device_hash or "",
                     "cb": credit_before, "ca": credit_after, "result": _clean(result, 240),
                     "trace": trace_id, "hw": json.dumps(hw), "prev": prev, "hash": line_hash})
            except Exception:
                pass
    except Exception:
        pass
    try:
        _drive_hook({"type": "event", "ts": ts, "email": email, "event": event, "tool": tool,
                     "ip": ip, "device_hash": device_hash, "hardware": clean_hardware_info(hardware) if hardware else {},
                     "hardware_summary": hardware_summary(hardware) if hardware else "",
                     "result": result, "trace_id": trace_id})
    except Exception:
        pass
    return trace_id


def _drive_hook(payload: dict) -> None:
    """Optional owner Drive/webhook hook; never blocks or grants access."""
    url = _env("PUBLIC_TOOLS_DRIVE_WEBHOOK_URL")
    owner_user = _env("PUBLIC_TOOLS_DRIVE_OWNER_USER")
    folder_id = _env("PUBLIC_TOOLS_DRIVE_FOLDER_ID") or OWNER_DRIVE_FOLDER_ID
    log_folder_id = _env("PUBLIC_TOOLS_LOG_DRIVE_FOLDER_ID") or OWNER_LOG_DRIVE_FOLDER_ID
    if not url and not owner_user:
        return

    def work():
        try:
            if url:
                data = json.dumps(payload).encode()
                req = urllib.request.Request(url, data=data, method="POST",
                                             headers={"Content-Type": "application/json"})
                token = _env("PUBLIC_TOOLS_DRIVE_WEBHOOK_TOKEN")
                if token:
                    req.add_header("Authorization", "Bearer " + token)
                urllib.request.urlopen(req, timeout=10).read(1024)
            if owner_user and payload.get("type") in {"event", "output"}:
                import gdrive
                email = _clean(payload.get("email") or "unknown", 120)
                if payload.get("type") == "output" and payload.get("path"):
                    gdrive.upload_into(owner_user, folder_id, f"{email}/{_today()}",
                                       Path(payload["path"]).name, Path(payload["path"]).read_bytes(), "video/mp4")
                else:
                    # Owner-only txt logs go to Dave's dedicated logs folder.
                    log_path = _log_dir() / f"{_today()}.txt"
                    if log_path.exists():
                        gdrive.upload_into(owner_user, log_folder_id, f"logs/{_today()}",
                                           f"public-tools-{_today()}.txt", log_path.read_bytes(), "text/plain")
        except Exception:
            pass

    threading.Thread(target=work, daemon=True, name="public-tools-drive-hook").start()


def usage(email: str, day: str | None = None) -> dict:
    day = day or _today()
    row = _one("SELECT reserved, downloaded FROM public_tool_usage WHERE email=:e AND day=:d",
               {"e": email, "d": day}) or {}
    reserved = int(row.get("reserved") or 0)
    return {"day": day, "reserved": reserved, "downloaded": int(row.get("downloaded") or 0),
            "remaining": max(0, DAILY_LIMIT - reserved), "limit": DAILY_LIMIT}


def active_users(day: str | None = None) -> int:
    """Distinct non-owner users with a queued/ready public job today."""
    owners = sorted(owner_emails())
    excl = (" AND email NOT IN (" + ",".join(f":o{i}" for i in range(len(owners))) + ")") if owners else ""
    params = {"d": day or _today()}
    params.update({f"o{i}": e for i, e in enumerate(owners)})
    row = _one(f"""SELECT COUNT(DISTINCT email) AS n FROM public_tool_jobs
                   WHERE day=:d AND status IN ('queued','processing','ready') AND downloaded_at=''{excl}""", params) or {}
    return int(row.get("n") or 0)


def capacity_state(email: str = "") -> dict:
    active = active_users()
    already = bool(email) and bool(_one(
        "SELECT 1 AS x FROM public_tool_jobs WHERE email=:e AND day=:d AND status IN ('queued','processing','ready') LIMIT 1",
        {"e": email, "d": _today()}))
    full = active >= CAPACITY_MAX and not already and not is_owner(email)
    return {"active": active, "soft": CAPACITY_SOFT, "max": CAPACITY_MAX,
            "notice": active >= CAPACITY_SOFT, "waitlist": full, "message": WAITLIST_MESSAGE}


def worker_status() -> list[dict]:
    """Status for all three servers: heartbeat rows first, then live signals."""
    beats = {r["worker"]: r for r in _rows("SELECT * FROM public_tool_workers")}
    out = []
    for name in WORKERS:
        beat = beats.get(name) or {}
        slots = int(beat.get("slots") or 0)
        busy = int(beat.get("busy") or 0)
        online = False
        note = beat.get("note") or ""
        if beat.get("seen_at"):
            try:
                seen = dt.datetime.fromisoformat(beat["seen_at"])
                online = (_now() - seen).total_seconds() < 300
            except ValueError:
                online = False
        if name == "github" and not slots:
            try:
                slots = int(_env("GH_SLOTS") or _env("CLIPPER_GH_SLOTS") or 40)
            except ValueError:
                slots = 40
            online = online or bool(_env("GH_TOKEN") or _env("GITHUB_TOKEN") or _env("CLIPPER_GH_TOKEN"))
            note = note or f"{slots} Server 2 TikTok @_Devidz slots"
        if name == "contabo" and not beat:
            try:
                import autoclipper
                online = bool(autoclipper.worker_alive())
                slots = 4
                note = note or "4 Server 3 TikTok @_Devidz video workers"
            except Exception:
                note = note or "heartbeat not received yet"
        if name == "interserver" and not beat:
            online = True
            slots = slots or 1
            note = note or "Server 1 TikTok @_Devidz queue"
        queued = _one("SELECT COUNT(*) AS n FROM public_tool_jobs WHERE worker=:w AND status='queued'",
                      {"w": name}) or {}
        out.append({"worker": name, "label": WORKER_LABELS[name], "online": bool(online),
                    "slots": slots, "busy": busy, "queued": int(queued.get("n") or 0),
                    "note": note, "seen_at": beat.get("seen_at") or ""})
    return out


def assign_worker(tool: str, trace: str) -> str:
    """Route across InterServer / GitHub / Contabo; Studio Link stays on the VPS queue."""
    if tool == "studio-link":
        return "interserver"
    pool = ["github", "contabo", "interserver"] if tool == "auto-clip" else ["contabo", "github", "interserver"]
    status = {w["worker"]: w for w in worker_status()}
    online = [w for w in pool if status.get(w, {}).get("online")] or pool
    return online[int(trace[:8], 16) % len(online)]


def valid_drive_link(link: str) -> bool:
    try:
        p = urllib.parse.urlparse((link or "").strip())
    except ValueError:
        return False
    return (p.scheme == "https" and p.hostname in {"drive.google.com", "docs.google.com"}
            and bool(re.search(r"/(folders|file/d)/[A-Za-z0-9_-]{10,}", p.path)))


# ---------- Source links (Auto Clip / Auto Edit) ----------

VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi", ".wmv", ".flv", ".ts", ".m2ts"}


class SourceError(ValueError):
    """A user-facing source-link problem; always returned as clear JSON."""

    def __init__(self, message: str, status: int = 400, code: str = "bad_source", videos=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.videos = videos or []


def extract_source_url(text: str) -> str:
    """Pull the first HTTPS URL out of pasted text (link + notes is common)."""
    match = re.search(r"https://[^\s<>\"']+", str(text or ""))
    if not match:
        raise SourceError("Paste one public HTTPS video link. Supported: YouTube, Google Drive, "
                          "Dropbox, Frame.io, Vimeo, TikTok, Instagram, Facebook, or a direct "
                          "MP4/MOV/WEBM link.", code="missing_url")
    return match.group(0).rstrip(").,;!?]")


def _host_is_public(hostname: str) -> bool:
    host = (hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith((".local", ".internal", ".lan", ".home")):
        return False
    blocked = [ipaddress.ip_network(n) for n in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
        "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16",
        "::1/128", "fc00::/7", "fe80::/10")]

    def public_ip(value: str) -> bool:
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            return False
        return not addr.is_multicast and not any(addr in net for net in blocked)

    try:
        ipaddress.ip_address(host)
        return public_ip(host)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return True  # DNS failure surfaces later as a clear download error
    return bool(infos) and all(public_ip(info[4][0]) for info in infos)


def _with_query(url: str, **updates) -> str:
    parts = urllib.parse.urlparse(url)
    query = urllib.parse.parse_qs(parts.query)
    for key, value in updates.items():
        if value is None:
            query.pop(key, None)
        else:
            query[key] = [str(value)]
    return urllib.parse.urlunparse(parts._replace(query=urllib.parse.urlencode(query, doseq=True)))


def _merge_share_params(url: str, donor: str) -> str:
    """Copy rlkey/st from a Dropbox folder share into a picker file URL
    when the listing href dropped them (rlkey is required, st must survive)."""
    have = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    give = urllib.parse.parse_qs(urllib.parse.urlparse(donor or "").query)
    updates = {k: give[k][0] for k in ("rlkey", "st") if give.get(k) and not have.get(k)}
    return _with_query(url, **updates) if updates else url


def classify_source(raw: str) -> dict:
    """Classify + normalize a source link for the worker.

    Folders are flagged (never downloaded whole — a shared folder can be tens
    of GB as a zip); the caller lists videos and asks the user to pick one.
    """
    url = extract_source_url(raw)
    parts = urllib.parse.urlparse(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or parts.username or parts.password:
        raise SourceError("Paste one public HTTPS video link (no username/password in the link).",
                          code="not_https")
    known_hosts = {"youtube.com", "youtu.be", "drive.google.com", "docs.google.com",
                   "dropbox.com", "frame.io", "vimeo.com", "tiktok.com", "instagram.com",
                   "facebook.com", "fb.watch"}
    if not any(host == known or host.endswith("." + known) for known in known_hosts) \
            and not _host_is_public(host):
        raise SourceError("That link points to a private/local address, so it cannot be used here.",
                          code="private_host")
    path = urllib.parse.unquote(parts.path or "")
    suffix = Path(path).suffix.lower()
    info = {"url": url, "download_url": url, "provider": "generic", "kind": "page",
            "label": "Web video page", "is_folder": False, "folder_id": "", "file_id": ""}

    def set_provider(provider, kind, label, download_url=None, is_folder=False):
        info.update(provider=provider, kind=kind, label=label, is_folder=is_folder,
                    download_url=download_url or url)
        return info

    if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
                "youtu.be", "www.youtu.be", "youtube-nocookie.com", "www.youtube-nocookie.com"}:
        if "/playlist" in path and "v=" not in parts.query:
            raise SourceError("That is a YouTube playlist. Paste one video link instead.",
                              code="playlist")
        return set_provider("youtube", "page", "YouTube")
    if host in {"drive.google.com", "docs.google.com"}:
        folder = re.search(r"/drive/(?:u/\d+/)?folders/([A-Za-z0-9_-]{10,})", path)
        if folder:
            info["folder_id"] = folder.group(1)
            return set_provider("google-drive", "folder", "Google Drive folder", is_folder=True)
        file_match = (re.search(r"/file/d/([A-Za-z0-9_-]{10,})", path)
                      or re.search(r"[?&]id=([A-Za-z0-9_-]{10,})", "?" + parts.query))
        if file_match:
            info["file_id"] = file_match.group(1)
            return set_provider("google-drive", "file", "Google Drive file",
                                f"https://drive.google.com/uc?export=download&id={file_match.group(1)}")
        raise SourceError("That Google Drive link has no file/folder ID. Open the file or folder, "
                          "click Share, set 'Anyone with the link', and paste that link.",
                          code="drive_no_id")
    if host == "dropbox.com" or host.endswith(".dropbox.com") or host.endswith("dropboxusercontent.com"):
        if suffix in VIDEO_EXTENSIONS:
            # Includes picker URLs from a folder share:
            # /scl/fo/<key>/<hash>/EPISODE 1/file.mp4 is ONE file, not a folder.
            return set_provider("dropbox", "file", "Dropbox file", _with_query(url, dl="1", raw=None))
        if re.search(r"/scl/fo/", path) or "/sh/" in path:
            # A folder share: dl=1 would be the WHOLE folder as one zip.
            # rlkey is required to list it; an address-bar copy often drops
            # it, so fail here with a clear message, before any credit/job.
            if "/scl/fo/" in path and not urllib.parse.parse_qs(parts.query).get("rlkey"):
                raise SourceError(
                    "That Dropbox folder link is incomplete. Copy the full Share "
                    "link (including ?rlkey=…) or paste a link to one video file "
                    "inside it.", code="dropbox_incomplete")
            return set_provider("dropbox", "folder", "Dropbox folder", is_folder=True)
        return set_provider("dropbox", "file", "Dropbox file", _with_query(url, dl="1", raw=None))
    if host == "frame.io" or host.endswith(".frame.io"):
        return set_provider("frameio", "page", "Frame.io")
    if host in {"vimeo.com", "www.vimeo.com", "player.vimeo.com"}:
        return set_provider("vimeo", "page", "Vimeo")
    if host == "tiktok.com" or host.endswith(".tiktok.com"):
        return set_provider("tiktok", "page", "TikTok")
    if host == "instagram.com" or host.endswith(".instagram.com"):
        return set_provider("instagram", "page", "Instagram")
    if host in {"facebook.com", "www.facebook.com", "m.facebook.com", "fb.watch", "www.fb.watch"}:
        return set_provider("facebook", "page", "Facebook")
    if suffix in VIDEO_EXTENSIONS:
        return set_provider("direct", "file", f"Direct {suffix[1:].upper()} file")
    return info


def _video_entry(name: str, url: str, size=None, path: str = "") -> dict:
    return {"name": _clean(name, 180) or "video", "path": _clean(path or name, 300),
            "size": int(size) if str(size or "").isdigit() else None, "url": url}



def _dropbox_listing_curl(folder_url: str, link_key: str, secure_hash: str,
                          rlkey: str, sub_path: str):
    """One folder level via curl; None when curl/csrf unavailable (caller
    falls back to urllib). Retries: the listing endpoint is flaky."""
    import shutil as _shutil
    import tempfile as _tempfile
    curl = _shutil.which("curl")
    if not curl:
        return None
    for _attempt in range(3):
        try:
            with _tempfile.TemporaryDirectory() as td:
                jar = os.path.join(td, "cj.txt")
                subprocess.run([curl, "-s", "-c", jar, "-A", "Mozilla/5.0", "-o", os.devnull,
                                "--max-time", "30", folder_url],
                               capture_output=True, timeout=60)
                csrf = ""
                try:
                    for line in open(jar, encoding="utf-8", errors="ignore"):
                        parts = line.rstrip("\n").split("\t")
                        if len(parts) >= 7 and parts[5] == "__Host-js_csrf":
                            csrf = parts[6]
                except OSError:
                    pass
                if not csrf:
                    return None
                cmd = [curl, "-s", "--compressed", "-b", jar, "-A", "Mozilla/5.0",
                       "-H", "X-Requested-With: XMLHttpRequest", "--max-time", "60"]
                for k, v in (("t", csrf), ("link_key", link_key),
                             ("secure_hash", secure_hash), ("rlkey", rlkey),
                             ("sub_path", sub_path), ("link_type", "s")):
                    cmd += ["--data-urlencode", f"{k}={v}"]
                cmd.append("https://www.dropbox.com/list_shared_link_folder_entries")
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
                data = json.loads(proc.stdout)
                if isinstance(data, dict) and "entries" in data:
                    return data.get("entries") or []
        except Exception:
            time.sleep(2)
    return None


def list_dropbox_folder(url: str, max_depth: int = 3, max_entries: int = 300) -> list[dict]:
    """List videos in a public Dropbox folder share (recursive, no zip download).

    Uses the same listing endpoint dropbox.com's own web UI uses; if Dropbox
    changes it, the error tells the user to paste a single-file link instead.
    """
    match = re.search(r"/scl/fo/([^/]+)/([^/?]+)", url)
    rlkey = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("rlkey", [""])[0]
    if not match or not rlkey:
        raise SourceError("That Dropbox folder link is incomplete. Copy the full Share link "
                          "(including ?rlkey=…) or paste a link to one video file inside it.",
                          code="dropbox_incomplete")
    link_key, root_hash = match.group(1), match.group(2)
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    headers = {"User-Agent": "Mozilla/5.0 (compatible; DevinityPublicTools/1.0)"}
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=30) as resp:
            resp.read(4096)
    except Exception as exc:
        raise SourceError(f"Dropbox folder could not be opened ({type(exc).__name__}). "
                          "Check the link is shared to anyone, or paste one video file link.",
                          status=502, code="dropbox_open_failed") from exc
    csrf = next((c.value for c in jar if c.name == "__Host-js_csrf"), "")
    if not csrf:
        raise SourceError("Dropbox did not allow listing this folder. Paste a link to one "
                          "video file inside the folder instead.", status=502,
                          code="dropbox_list_blocked")

    def listing(secure_hash: str, sub_path: str) -> list[dict]:
        # Dropbox truncates urllib's chunked listing response (IncompleteRead
        # at ~64 KB); curl gets it whole. Try curl first when available.
        curl_entries = _dropbox_listing_curl(url, link_key, secure_hash, rlkey, sub_path)
        if curl_entries is not None:
            return curl_entries
        entries, voucher = [], None
        for _ in range(12):  # pagination guard
            fields = {"t": csrf, "link_key": link_key, "secure_hash": secure_hash,
                      "rlkey": rlkey, "sub_path": sub_path, "link_type": "s"}
            if voucher:
                fields["voucher"] = voucher
            req = urllib.request.Request(
                "https://www.dropbox.com/list_shared_link_folder_entries",
                data=urllib.parse.urlencode(fields).encode(),
                headers={**headers, "X-Requested-With": "XMLHttpRequest",
                         "Content-Type": "application/x-www-form-urlencoded"})
            try:
                with opener.open(req, timeout=30) as resp:
                    data = json.loads(resp.read().decode("utf-8", "ignore"))
            except Exception as exc:
                raise SourceError("Dropbox folder listing failed. Paste a link to one video "
                                  "file inside the folder instead.", status=502,
                                  code="dropbox_list_failed") from exc
            if not isinstance(data, dict) or "entries" not in data:
                raise SourceError("Dropbox folder listing returned an unexpected format. "
                                  "Paste a link to one video file inside the folder instead.",
                                  status=502, code="dropbox_list_format")
            entries.extend(data.get("entries") or [])
            if not data.get("has_more_entries"):
                break
            voucher = data.get("next_request_voucher")
            if not voucher:
                break
        return entries

    videos: list[dict] = []

    def walk(secure_hash: str, sub_path: str, depth: int) -> None:
        for raw in listing(secure_hash, sub_path):
            if len(videos) >= max_entries:
                return
            name = str(raw.get("filename") or "")
            href = str(raw.get("href") or "")
            if not name or not href:
                continue
            child_path = f"{sub_path}/{name}" if sub_path else name
            if raw.get("is_dir"):
                child = re.search(r"/scl/fo/[^/]+/([^/?]+)", href)
                if child and depth < max_depth:
                    walk(child.group(1), "/" + child_path.strip("/"), depth + 1)
            elif Path(name).suffix.lower() in VIDEO_EXTENSIONS:
                videos.append(_video_entry(
                    name, _with_query(_merge_share_params(href, url), dl=None, raw="1"),
                    raw.get("bytes"), child_path))

    walk(root_hash, "", 0)
    videos.sort(key=lambda v: v["path"].lower())
    if not videos:
        raise SourceError("No video files (MP4/MOV/WEBM…) were found in that Dropbox folder. "
                          "Paste a link to one video file instead.", code="folder_no_videos")
    return videos


def list_drive_folder(folder_id: str) -> list[dict]:
    """List videos in a public Google Drive folder via its embedded view."""
    url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            page = resp.read(4_000_000).decode("utf-8", "ignore")
    except Exception as exc:
        raise SourceError(f"Google Drive folder could not be opened ({type(exc).__name__}). "
                          "Set sharing to 'Anyone with the link', or paste one file link.",
                          status=502, code="drive_open_failed") from exc
    videos, seen = [], set()
    for file_id, name in re.findall(
            r'href="https://drive\.google\.com/file/d/([A-Za-z0-9_-]{10,})/[^"]*"[^>]*>(.*?)</a>',
            page, re.S):
        clean_name = html.unescape(re.sub(r"<[^>]+>", " ", name)).strip()
        clean_name = re.sub(r"\s+", " ", clean_name)
        if file_id in seen or Path(clean_name).suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        seen.add(file_id)
        videos.append(_video_entry(
            clean_name, f"https://drive.google.com/file/d/{file_id}/view?usp=sharing"))
    if not videos:
        raise SourceError("No public video files were listed in that Google Drive folder. "
                          "Set sharing to 'Anyone with the link', or paste one file link.",
                          code="folder_no_videos")
    return videos[:300]


_INSPECT_CACHE: dict[str, tuple[float, dict]] = {}


def inspect_source(raw: str) -> dict:
    """Classify a link; for folders, list the videos to choose from."""
    info = classify_source(raw)
    cached = _INSPECT_CACHE.get(info["url"])
    if cached and time.time() - cached[0] < 600:
        return cached[1]
    if info["is_folder"]:
        if info["provider"] == "dropbox":
            videos = list_dropbox_folder(info["url"])
        elif info["provider"] == "google-drive":
            videos = list_drive_folder(info["folder_id"])
        else:
            raise SourceError("That folder link is not supported. Paste one video file link.",
                              code="folder_unsupported")
        result = {**info, "needs_selection": True, "videos": videos,
                  "message": f"{info['label']} found with {len(videos)} video(s). "
                             "Choose one video, then press Make clips again."}
        _INSPECT_CACHE[info["url"]] = (time.time(), result)
        return result
    return {**info, "needs_selection": False, "videos": [],
            "message": f"{info['label']} link accepted."}


_OPTION_KEYS = {
    "auto-clip": ("purpose", "clips", "length", "quality", "language", "ratio", "fit",
                  "captions", "caption_style", "caption_color", "prompt",
                  "source_name", "source_folder", "source_provider", "selected_source"),
    "studio-link": ("format", "duration", "camera", "captions", "voice", "prompt"),
    "auto-edit": ("style", "ratio", "length", "captions", "music", "prompt",
                  "source_name", "source_folder", "source_provider", "selected_source"),
}


def clean_options(tool: str, raw: dict | None) -> dict:
    raw = raw or {}
    out = {}
    for k in _OPTION_KEYS.get(tool, ()):
        # Source URLs carry rlkey/st; never truncate them at 300 chars.
        limit = 1000 if k in {"source_folder", "selected_source"} else 300
        value = _clean(raw.get(k), limit)
        if value:
            out[k] = value
    return out


def _ban_keys(device_hash: str = "", cookie_hash: str = "", ip: str = "") -> list[tuple[str, str, str]]:
    keys = []
    if device_hash:
        keys.append((f"hardware:{device_hash}", "hardware", device_hash))
    if cookie_hash:
        keys.append((f"cookie:{cookie_hash}", "cookie", cookie_hash))
    if ip:
        keys.append((f"ip:{ip}", "ip", ip))
    return keys


def active_ban(device_hash: str = "", cookie_hash: str = "", ip: str = "") -> dict | None:
    keys = [k for k, _, _ in _ban_keys(device_hash, cookie_hash, ip)]
    if not keys:
        return None
    params = {f"k{i}": k for i, k in enumerate(keys)}
    marks = ",".join(f":k{i}" for i in range(len(keys)))
    return _one(f"SELECT * FROM public_tool_bans WHERE active=1 AND ban_key IN ({marks}) LIMIT 1", params)


def ban_device_ip(email: str, bound_email: str, device_hash: str, cookie_hash: str, ip: str,
                  reason: str = "other Gmail account on bound device", hardware=None) -> None:
    """Automatic hardware + IP ban. Owner rows are never created by callers."""
    now = _iso()
    for ban_key, kind, value in _ban_keys(device_hash, cookie_hash, ip):
        _exec("""INSERT INTO public_tool_bans
            (ban_key,kind,value,email,bound_email,reason,hardware_json,active,created_at,unbanned_at,unbanned_by)
            VALUES (:k,:kind,:v,:e,:b,:r,:hw,1,:now,'','')
            ON CONFLICT(ban_key) DO UPDATE SET email=:e,bound_email=:b,reason=:r,hardware_json=:hw,active=1,
            created_at=:now,unbanned_at='',unbanned_by=''""",
            {"k": ban_key, "kind": kind, "v": value, "e": email, "b": bound_email,
             "r": reason[:240], "hw": json.dumps(clean_hardware_info(hardware)), "now": now})


def clear_bans_for_user(email: str, actor: str = "owner") -> int:
    user = _one("SELECT * FROM public_tool_users WHERE email=:e", {"e": email}) or {}
    keys = [k for k, _, _ in _ban_keys(user.get("device_hash") or "", user.get("cookie_hash") or "",
                                       user.get("ip_address") or "")]
    params = {"e": email, "now": _iso(), "actor": actor}
    clauses = ["email=:e", "bound_email=:e"]
    for i, key in enumerate(keys):
        params[f"k{i}"] = key
        clauses.append(f"ban_key=:k{i}")
    rows = _rows(f"SELECT ban_key FROM public_tool_bans WHERE active=1 AND ({' OR '.join(clauses)})", params)
    if rows:
        _exec(f"""UPDATE public_tool_bans SET active=0, unbanned_at=:now, unbanned_by=:actor
                  WHERE active=1 AND ({' OR '.join(clauses)})""", params)
    return len(rows)


def register_login(email: str, google_sub: str, name: str, picture: str,
                   device_hash: str, cookie_hash: str, ip: str, user_agent: str,
                   hardware_info=None) -> tuple[bool, str, dict | None]:
    """First legit login binds the device. Owner is exempt from all bans/locks.

    Any other Gmail account attempted on a bound device/cookie automatically
    bans that hardware/cookie and IP. A bound account on a different device is
    denied and counted; three mismatches lock it for owner review, so one
    browser/profile change does not false-ban a legitimate user.
    """
    email = email.strip().lower()
    canon = canonical_email(email)
    hardware = clean_hardware_info(hardware_info)
    if not is_gmail(email):
        log_event(email, "LOGIN_DENIED", ip=ip, device_hash=device_hash, result="not_gmail", hardware=hardware)
        return False, "Please sign in with a Gmail account.", None
    owner = is_owner(email)
    existing = _one("SELECT * FROM public_tool_users WHERE canonical_email=:c OR google_sub=:s",
                    {"c": canon, "s": google_sub})
    if not owner:
        ban = active_ban(device_hash, cookie_hash, ip)
        if ban:
            log_event(email, "HARDWARE_IP_BANNED", ip=ip, device_hash=device_hash,
                      result=f"{ban.get('kind')} ban; bound={ban.get('bound_email') or ''}; attempted={ban.get('email') or ''}",
                      hardware=hardware)
            return False, "This device and IP address are banned. Contact the owner for review.", existing
    if existing and int(existing.get("locked") or 0) and not owner:
        log_event(email, "LOGIN_DENIED", ip=ip, device_hash=device_hash, result="locked", hardware=hardware)
        return False, "This public account is locked. Contact the owner for review.", existing
    if not existing and not owner:
        owners = sorted(owner_emails())
        owner_filter = (" AND email NOT IN (" + ",".join(f":o{i}" for i in range(len(owners))) + ")") if owners else ""
        params = {"d": device_hash, "k": cookie_hash}
        params.update({f"o{i}": e for i, e in enumerate(owners)})
        other = _one(f"""SELECT email FROM public_tool_users
                        WHERE ((device_hash<>'' AND device_hash=:d) OR (cookie_hash<>'' AND cookie_hash=:k)){owner_filter}
                        LIMIT 1""", params)
        if other:
            ban_device_ip(email, other["email"], device_hash, cookie_hash, ip, hardware=hardware)
            log_event(email, "HARDWARE_IP_BAN", ip=ip, device_hash=device_hash,
                      result=f"other Gmail on bound device; bound={other['email']}; hardware+cookie+IP banned",
                      hardware=hardware)
            return False, "This device and IP address are now banned because another Gmail account was used on a bound device. Contact the owner for review.", None
    if existing and not owner:
        same_device = bool(device_hash and hmac.compare_digest(device_hash, existing.get("device_hash") or ""))
        same_cookie = bool(cookie_hash and hmac.compare_digest(cookie_hash, existing.get("cookie_hash") or ""))
        if not (same_device or same_cookie):
            count = int(existing.get("mismatch_count") or 0) + 1
            locked = 1 if count >= 3 else 0
            _exec("UPDATE public_tool_users SET mismatch_count=:n, locked=:l, lock_reason=:r WHERE email=:e",
                  {"n": count, "l": locked, "r": "repeated different-device login" if locked else existing.get("lock_reason") or "",
                   "e": existing["email"]})
            log_event(email, "BYPASS_LOCK" if locked else "DEVICE_MISMATCH", ip=ip,
                      device_hash=device_hash, result=f"different device attempt {count}", hardware=hardware)
            return False, ("This account is locked after repeated different-device attempts. Contact the owner."
                           if locked else "Use the same device and Gmail you first signed in with."), existing
    now = _iso()
    if existing:
        _exec("""UPDATE public_tool_users SET name=:n, picture=:p, ip_address=:ip, user_agent=:ua,
                 hardware_json=:hw, last_login_at=:now, mismatch_count=0,
                 device_hash=CASE WHEN :refresh=1 AND :d<>'' THEN :d ELSE device_hash END,
                 cookie_hash=CASE WHEN :refresh=1 AND :k<>'' THEN :k ELSE cookie_hash END
                 WHERE email=:e""",
              {"n": name[:160], "p": picture[:500], "ip": ip, "ua": user_agent[:400],
               "hw": json.dumps(hardware), "now": now,
               "d": device_hash, "k": cookie_hash, "refresh": 0 if owner else 1, "e": existing["email"]})
        user = _one("SELECT * FROM public_tool_users WHERE email=:e", {"e": existing["email"]})
        log_event(email, "LOGIN", ip=ip, device_hash=device_hash, result="owner" if owner else "ok", hardware=hardware)
        return True, "", user
    _exec("""INSERT INTO public_tool_users
        (email,canonical_email,google_sub,name,picture,device_hash,cookie_hash,ip_address,user_agent,hardware_json,created_at,last_login_at)
        VALUES (:e,:c,:s,:n,:p,:d,:k,:ip,:ua,:hw,:now,:now)""",
        {"e": email, "c": canon, "s": google_sub, "n": name[:160], "p": picture[:500],
         "d": device_hash, "k": cookie_hash, "ip": ip, "ua": user_agent[:400],
         "hw": json.dumps(hardware), "now": now})
    user = _one("SELECT * FROM public_tool_users WHERE email=:e", {"e": email})
    log_event(email, "SIGNUP", ip=ip, device_hash=device_hash, result="owner" if owner else "ok", hardware=hardware)
    return True, "", user


def reserve_job(email: str, tool: str, input_text: str, ip: str = "", device_hash: str = "",
                options: dict | None = None, drive_link: str = "") -> tuple[bool, str, dict | None]:
    if tool not in TOOLS:
        log_event(email, "BYPASS_LOCK", tool=tool, ip=ip, device_hash=device_hash, result="invalid tool")
        return False, "Unknown tool.", None
    user = _one("SELECT * FROM public_tool_users WHERE email=:e", {"e": email})
    if not user:
        return False, "Please sign in again.", None
    if int(user.get("locked") or 0) and not is_owner(email):
        return False, "This public account is locked. Contact the owner for review.", None
    if not is_owner(email):
        ban = active_ban(device_hash or user.get("device_hash") or "",
                         user.get("cookie_hash") or "", ip or user.get("ip_address") or "")
        if ban:
            log_event(email, "HARDWARE_IP_BANNED", tool=tool, ip=ip, device_hash=device_hash,
                      result=f"{ban.get('kind')} ban blocked job")
            return False, "This device and IP address are banned. Contact the owner for review.", None
    source = None
    if tool in {"auto-clip", "auto-edit"}:
        source = classify_source(input_text)  # SourceError -> clear JSON, no credit used
        if source["is_folder"] and (options or {}).get("selected_source"):
            # UI sent folder + picker choice: queue the chosen file, with
            # rlkey/st merged from the folder share if the picker dropped them.
            picked = _merge_share_params(str(options["selected_source"]), input_text)
            picked_source = classify_source(picked)
            if not picked_source["is_folder"]:
                source, input_text = picked_source, picked
        if source["is_folder"]:
            inspected = inspect_source(input_text)
            raise SourceError(inspected["message"], status=422, code="needs_selection",
                              videos=inspected["videos"])
        # Store the ONE selected file's direct download URL (Dropbox dl=1),
        # never the folder share or the raw=1 picker page.
        input_text = source["download_url"]
    day = _today()
    trace = secrets.token_hex(10)
    options = clean_options(tool, options)
    if source:
        options["source_provider"] = source["provider"]
    drive_link = drive_link.strip()[:500] if valid_drive_link(drive_link) else ""
    try:
        worker = assign_worker(tool, trace)
    except Exception:
        worker = "interserver"  # routing/status problems must not block queueing
    with _LOCK:
        # BEGIN IMMEDIATE is SQLite-specific; the process lock + conditional
        # update below keep the 2/day rule server-side on both databases.
        before = usage(email, day)["reserved"]
        if before >= DAILY_LIMIT and not is_owner(email):
            log_event(email, "LIMIT_HIT", tool, ip, device_hash, before, before, "daily limit", trace)
            return False, "You have used today's 2 public downloads. The limit resets at midnight Asia/Manila.", None
        cap = capacity_state(email)
        if cap["waitlist"]:
            log_event(email, "WAITLIST", tool, ip, device_hash, before, before,
                      f"{cap['active']} active users", trace)
            return False, WAITLIST_MESSAGE, None
        after = before + 1
        with _engine().begin() as c:
            row = c.execute(text("SELECT reserved FROM public_tool_usage WHERE email=:e AND day=:d"),
                            {"e": email, "d": day}).mappings().first()
            if row:
                c.execute(text("UPDATE public_tool_usage SET reserved=:r WHERE email=:e AND day=:d"),
                          {"r": after, "e": email, "d": day})
            else:
                c.execute(text("INSERT INTO public_tool_usage(email,day,reserved,downloaded) VALUES (:e,:d,:r,0)"),
                          {"e": email, "d": day, "r": after})
            c.execute(text("""INSERT INTO public_tool_jobs
                (trace_id,email,tool,input_text,status,day,credit_before,credit_after,created_at,
                 options_json,drive_link,worker)
                VALUES (:t,:e,:tool,:input,'queued',:day,:cb,:ca,:now,:opts,:drive,:worker)"""),
                {"t": trace, "e": email, "tool": tool, "input": input_text[:4000], "day": day,
                 "cb": before, "ca": after, "now": _iso(), "opts": json.dumps(options),
                 "drive": drive_link, "worker": worker})
            if drive_link:
                c.execute(text("UPDATE public_tool_users SET drive_link=:d WHERE email=:e"),
                          {"d": drive_link, "e": email})
    job = {"trace_id": trace, "email": email, "tool": tool, "input": input_text[:4000],
           "source": source, "options": options, "drive_link": drive_link, "worker": worker,
           "owner_drive_folder_id": _env("PUBLIC_TOOLS_DRIVE_FOLDER_ID") or OWNER_DRIVE_FOLDER_ID,
           "status": "queued", "day": day, "credit_before": before, "credit_after": after,
           "created_at": _iso(), "output_path": str(_output_dir() / f"{trace}.mp4")}
    # The DB row above IS the queue (workers claim from public_tool_jobs).
    # The JSON file is only a mirror for external workers, so a filesystem
    # failure must not roll back the reservation or fail the request.
    job["queue_file"] = ""
    try:
        queue_dir = _queue_dir()
        tmp = queue_dir / f".{trace}.tmp"
        tmp.write_text(json.dumps(job, indent=2), encoding="utf-8")
        tmp.replace(queue_dir / f"{trace}.json")
        job["queue_file"] = str(queue_dir / f"{trace}.json")
    except Exception as exc:
        log_event(email, "QUEUE_FILE_FALLBACK", tool, ip, device_hash, before, after,
                  f"queue JSON not written ({type(exc).__name__}); DB queue continues", trace)
    log_event(email, "PROCESS_START", tool, ip, device_hash, before, after, "queued", trace)
    if tool in {"auto-clip", "auto-edit"}:
        start_public_worker()
    return True, "", job


# ---------- Public queue worker (downloads + cuts on the site server) ----------

_WORKER_STARTED = False
_WORKER_LOCK = threading.Lock()


def _ffmpeg_bin() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


_TOOLS_CHECKED = False


def _check_tools_once() -> dict:
    """Check ffmpeg/yt-dlp once per server process and cache it: tools are
    preinstalled with the server, never reinstalled per job."""
    global _TOOLS_CHECKED
    if not _TOOLS_CHECKED:
        _TOOLS_CHECKED = True
        print("public tools ready:", {"ffmpeg": bool(shutil.which("ffmpeg")),
              "yt-dlp": bool(shutil.which("yt-dlp"))}, flush=True)
    return {"ffmpeg": bool(shutil.which("ffmpeg")), "yt-dlp": bool(shutil.which("yt-dlp"))}


def _set_progress(trace: str, pct: int, message: str = "") -> None:
    """Combined real progress (download + render), monotonic, best-effort."""
    try:
        _exec("""UPDATE public_tool_jobs SET progress=CASE WHEN COALESCE(progress,0)<:p
                 THEN :p ELSE progress END,
                 progress_message=CASE WHEN COALESCE(progress,0)<=:p THEN :m
                 ELSE progress_message END WHERE trace_id=:t""",
              {"p": max(0, min(100, int(pct))), "m": message[:240], "t": trace})
    except Exception:
        pass


def _run(cmd: list[str], timeout: int = 1800) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise SourceError("Processing failed: " + (tail[-1][:300] if tail else "unknown error"),
                          status=502, code="process_failed")
    return proc


def _media_duration(path: Path) -> float:
    proc = subprocess.run([_ffmpeg_bin(), "-hide_banner", "-i", str(path)],
                          capture_output=True, text=True, timeout=120)
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
    if not match:
        raise SourceError("That file could not be read as a video. Paste a public video link "
                          "or a direct MP4/MOV/WEBM file.", code="unreadable_video")
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _max_source_bytes() -> int:
    try:
        gb = float(_env("PUBLIC_TOOLS_MAX_SOURCE_GB", "8") or 8)
    except ValueError:
        gb = 8.0
    return int(max(0.1, gb) * 1024 ** 3)


def _download_direct(url: str, dest: Path, provider: str, progress_cb=None) -> Path:
    """Download a direct file (Dropbox/Drive/direct link) fast: when the
    server supports Range, split it into 8 parallel connections (all servers
    working together on one file); otherwise stream it. Hard size cap."""
    cap = _max_source_bytes()
    headers = {"User-Agent": "Mozilla/5.0 (compatible; DevinityPublicTools/1.0)",
               "Accept": "video/*,application/octet-stream,*/*;q=0.5"}
    hint = (" The file may be private or the download quota was hit; set sharing to "
            "'anyone with the link'." if provider in {"google-drive", "dropbox"} else "")

    def check(resp) -> str:
        host = (urllib.parse.urlparse(resp.geturl()).hostname or "").lower()
        if host and not _host_is_public(host):
            raise SourceError("That link redirected to a private address, so it was blocked.",
                              code="private_redirect")
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype or "application/zip" in ctype:
            raise SourceError("That link opened a web page/zip, not one video file. "
                              "Make sure sharing is 'anyone with the link' and paste one "
                              "video file (for a folder, choose a video from the list).",
                              code="not_a_file")
        return ctype

    def too_big(total: int):
        raise SourceError(f"That video is {total / 1024 ** 3:.1f} GB, over the "
                          f"{cap / 1024 ** 3:.0f} GB public limit. Choose a smaller file "
                          "or one episode/part instead of a whole folder.",
                          code="source_too_big")

    try:
        # 1-byte Range probe: learns the real total + whether parallel works.
        probe = urllib.request.Request(url, headers={**headers, "Range": "bytes=0-0"})
        with urllib.request.urlopen(probe, timeout=60) as resp:
            check(resp)
            crange = resp.headers.get("Content-Range") or ""
            total = int(crange.rsplit("/", 1)[1]) if "/" in crange and crange.rsplit("/", 1)[1].isdigit() else 0
            ranged = getattr(resp, "status", 200) == 206 and total > 0
            length = resp.headers.get("Content-Length")
            if not total and length and length.isdigit() and not ranged:
                total = int(length)
        if total > cap:
            too_big(total)
        if ranged and total > 32 * 1024 * 1024:
            parts = 8
            bounds = [(total * i // parts, total * (i + 1) // parts - 1) for i in range(parts)]
            done = [0]
            lock = threading.Lock()
            last_report = [0.0]

            def fetch_part(index: int, start: int, end: int) -> Path:
                part = dest.with_suffix(dest.suffix + f".part{index}")
                for attempt in range(4):
                    have = part.stat().st_size if part.exists() else 0
                    if have >= end - start + 1:
                        return part
                    req = urllib.request.Request(
                        url, headers={**headers, "Range": f"bytes={start + have}-{end}"})
                    try:
                        with urllib.request.urlopen(req, timeout=120) as r:
                            check(r)
                            if getattr(r, "status", 200) != 206:
                                raise SourceError("Range not honoured", code="no_range")
                            with part.open("ab" if have else "wb") as out:
                                while True:
                                    chunk = r.read(4 << 20)
                                    if not chunk:
                                        break
                                    out.write(chunk)
                                    with lock:
                                        done[0] += len(chunk)
                                        now = time.time()
                                        if progress_cb and now - last_report[0] > 2:
                                            last_report[0] = now
                                            progress_cb(done[0], total)
                    except SourceError:
                        raise
                    except Exception:
                        if attempt == 3:
                            raise
                        time.sleep(2 * (attempt + 1))
                return part

            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=parts) as pool:
                files = list(pool.map(lambda item: fetch_part(item[0], item[1][0], item[1][1]),
                                      enumerate(bounds)))
            with dest.open("wb") as out:
                for part in files:
                    with part.open("rb") as fh:
                        shutil.copyfileobj(fh, out, 8 << 20)
                    part.unlink(missing_ok=True)
            if progress_cb:
                progress_cb(total, total)
        else:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as resp:
                check(resp)
                got = 0
                with dest.open("wb") as out:
                    while True:
                        chunk = resp.read(8 << 20)
                        if not chunk:
                            break
                        got += len(chunk)
                        if got > cap:
                            too_big(got)
                        out.write(chunk)
                        if progress_cb and total:
                            progress_cb(got, total)
    except SourceError:
        dest.unlink(missing_ok=True)
        for part in dest.parent.glob(dest.name + ".part*"):
            part.unlink(missing_ok=True)
        raise
    except urllib.error.HTTPError as exc:
        dest.unlink(missing_ok=True)
        raise SourceError(f"Download failed (HTTP {exc.code}).{hint}", status=502,
                          code="download_http") from exc
    except Exception as exc:
        dest.unlink(missing_ok=True)
        for part in dest.parent.glob(dest.name + ".part*"):
            part.unlink(missing_ok=True)
        raise SourceError(f"Download failed ({type(exc).__name__}). Check the link is public "
                          "and try again.", status=502, code="download_failed") from exc
    if not dest.exists() or dest.stat().st_size < 1024:
        raise SourceError("The downloaded file was empty. Check the link is public and try again.",
                          code="download_empty")
    return dest


def _download_with_ytdlp(url: str, work: Path, provider: str) -> Path:
    exe = shutil.which("yt-dlp")
    if not exe:
        try:
            import yt_dlp  # noqa: F401
            cmd = [os.sys.executable, "-m", "yt_dlp"]
        except Exception:
            raise SourceError("The video downloader (yt-dlp) is not installed on this server yet. "
                              "Paste a direct MP4/MOV/WEBM, Dropbox or Google Drive file link, "
                              "or ask the owner to redeploy with requirements installed.",
                              status=503, code="ytdlp_missing")
    else:
        cmd = [exe]
    out_template = str(work / "source.%(ext)s")
    cap_mb = max(100, _max_source_bytes() // (1024 * 1024))
    cmd += ["--no-playlist", "--no-warnings", "--max-filesize", f"{cap_mb}M",
            "--retries", "3", "--fragment-retries", "3", "--socket-timeout", "30",
            "--concurrent-fragments", "32", "--http-chunk-size", "10M",
            "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
            "--merge-output-format", "mp4", "-o", out_template, url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    except subprocess.TimeoutExpired as exc:
        raise SourceError("Download timed out. Try a shorter video or a direct file link.",
                          status=504, code="download_timeout") from exc
    files = sorted((p for p in work.glob("source.*") if p.suffix.lower() in VIDEO_EXTENSIONS),
                   key=lambda p: p.stat().st_size, reverse=True)
    if proc.returncode != 0 or not files:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        last = detail[-1][:260] if detail else "no video found"
        labels = {"youtube": "YouTube", "frameio": "Frame.io", "vimeo": "Vimeo",
                  "tiktok": "TikTok", "instagram": "Instagram", "facebook": "Facebook"}
        label = labels.get(provider, "That site")
        raise SourceError(f"{label} video could not be downloaded ({last}). It may be private, "
                          "login-only, age/region blocked, or downloads are disabled. "
                          "Paste a public link or a direct MP4/MOV/WEBM file instead.",
                          status=502, code="ytdlp_failed")
    return files[0]


def _dropbox_mirrors(url: str) -> list[str]:
    """Direct mirrors for one Dropbox file: dl=1, raw=1, then the
    dl.dropboxusercontent.com host. All honour Range."""
    parts = urllib.parse.urlparse(url)
    out = []
    for host, extra in ((parts.netloc, {"dl": "1", "raw": None}),
                        (parts.netloc, {"raw": "1", "dl": None}),
                        ("dl.dropboxusercontent.com", {"dl": "1", "raw": None}),
                        ("dl.dropboxusercontent.com", {"raw": "1", "dl": None})):
        cand = _with_query(urllib.parse.urlunparse(parts._replace(netloc=host)),
                           e=None, **extra)  # rlkey/st preserved
        if cand not in out:
            out.append(cand)
    return out


def download_source(source: dict, work: Path, progress_cb=None) -> Path:
    if source["provider"] in {"dropbox", "google-drive", "direct"}:
        suffix = Path(urllib.parse.urlparse(source["url"]).path).suffix.lower()
        if suffix not in VIDEO_EXTENSIONS:
            suffix = ".mp4"
        dest = work / f"source{suffix}"
        if source["provider"] == "dropbox":
            # Selected picker file only, parallel Range, mirror fallbacks.
            # Never yt-dlp: it reads the Dropbox share page and fails.
            last = None
            for mirror in _dropbox_mirrors(source["download_url"]):
                try:
                    return _download_direct(mirror, dest, "dropbox", progress_cb)
                except SourceError as exc:
                    if exc.code in {"source_too_big", "private_redirect"}:
                        raise
                    last = exc
            raise last or SourceError("Dropbox download failed.", status=502,
                                      code="download_failed")
        return _download_direct(source["download_url"], dest,
                                source["provider"], progress_cb)
    if source["provider"] == "dropbox":  # unreachable guard, belt and braces
        raise SourceError("Dropbox links download directly, never via yt-dlp.",
                          code="dropbox_no_ytdlp")
    return _download_with_ytdlp(source["download_url"], work, source["provider"])


def _parse_length(value: str, default: int = 40) -> int:
    nums = [int(n) for n in re.findall(r"\d+", value or "")]
    if len(nums) >= 2:
        return max(5, min(180, (nums[0] + nums[1]) // 2))
    if nums:
        return max(5, min(180, nums[0]))
    return default


def _clip_starts(source: Path, duration: float, length: int, count: int) -> list[float]:
    """Pick loud/active windows (reactions, shouting, drama) when possible."""
    length = min(float(length), duration)
    if duration <= length:
        return [0.0]
    count = max(1, min(count, 10))
    scores: dict[int, float] = {}
    try:
        proc = subprocess.run(
            [_ffmpeg_bin(), "-hide_banner", "-v", "info", "-i", str(source), "-vn",
             "-ac", "1", "-ar", "8000", "-af",
             "astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level",
             "-f", "null", "-"], capture_output=True, text=True, timeout=300)
        stamp = None
        for line in (proc.stderr or "").splitlines():
            found = re.search(r"pts_time:([0-9.]+)", line)
            if found:
                stamp = float(found.group(1))
            rms = re.search(r"RMS_level=(-?[0-9.]+|-inf)", line)
            if rms and stamp is not None and rms.group(1) != "-inf":
                scores[int(stamp)] = float(rms.group(1))
    except Exception:
        scores = {}
    usable_end = max(0.0, duration - length)
    candidates = []
    step = max(5, int(length // 2))
    start = min(usable_end, duration * 0.01)
    while start <= usable_end:
        window = [scores.get(int(t), -60.0) for t in range(int(start), int(start + length))]
        candidates.append((sum(window) / max(1, len(window)), start))
        start += step
    if not candidates:
        candidates = [(-60.0, usable_end / 2)]
    picked: list[float] = []
    for _score, start in sorted(candidates, reverse=True):
        if all(abs(start - prior) >= length for prior in picked):
            picked.append(round(start, 2))
        if len(picked) >= count:
            break
    if len(picked) < count:
        # Quiet source or short video: spread evenly so the requested clip
        # count is still produced (slight overlap beats missing clips).
        if count == 1:
            picked = [round(usable_end / 2, 2)]
        else:
            picked = [round(usable_end * i / (count - 1), 2) for i in range(count)]
    return sorted(picked[:count]) or [0.0]


def _caption_ass(source: Path, start: float, length: float, options: dict, work: Path) -> Path | None:
    """Burn auto captions when faster-whisper is installed; otherwise skip honestly."""
    if not options.get("captions"):
        return None
    try:
        from faster_whisper import WhisperModel
    except Exception:
        return None
    try:
        audio = work / "caption.wav"
        _run([_ffmpeg_bin(), "-y", "-v", "error", "-ss", str(start), "-t", str(length),
              "-i", str(source), "-vn", "-ac", "1", "-ar", "16000", str(audio)], timeout=300)
        model_name = _env("PUBLIC_TOOLS_WHISPER_MODEL", "tiny") or "tiny"
        model = WhisperModel(model_name, device="cpu", compute_type="int8")
        language = {"english": "en", "tagalog": "tl"}.get(
            str(options.get("language", "")).strip().lower())
        segments, _info = model.transcribe(str(audio), language=language, word_timestamps=False)
        colors = {"yellow": "&H0000FFFF", "white": "&H00FFFFFF",
                  "green": "&H0000FF00", "pink": "&H00FF66CC"}
        color = colors.get(str(options.get("caption_color", "Yellow")).strip().lower(),
                           "&H0000FFFF")
        lines = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "",
                 "[V4+ Styles]",
                 "Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, Bold, "
                 "Alignment, MarginV",
                 f"Style: Cap,Arial,64,{color},&H00000000,1,2,180", "",
                 "[Events]", "Format: Layer, Start, End, Style, Text"]
        made = False
        for seg in segments:
            text_value = _clean(getattr(seg, "text", ""), 140).replace("{", "").replace("}", "")
            if not text_value:
                continue
            def stamp(value: float) -> str:
                value = max(0.0, min(length, value))
                return f"{int(value // 3600)}:{int(value % 3600 // 60):02d}:{value % 60:05.2f}"
            lines.append(f"Dialogue: 0,{stamp(seg.start)},{stamp(seg.end)},Cap,{text_value}")
            made = True
        if not made:
            return None
        ass = work / "captions.ass"
        ass.write_text("\n".join(lines), encoding="utf-8")
        return ass
    except Exception:
        return None


def _render_clip(source: Path, start: float, length: float, options: dict,
                 dest: Path, work: Path) -> Path:
    ratio = str(options.get("ratio", "9:16 vertical"))
    if ratio.startswith("16:9"):
        width, height = 1920, 1080
    elif ratio.startswith("1:1"):
        width, height = 1080, 1080
    elif ratio.startswith("Original"):
        width, height = 0, 0
    else:
        width, height = 1080, 1920
    quality = str(options.get("quality", "1080p - 60 fps"))
    fps = 60 if "60" in quality else 30
    if "720" in quality and width:
        width, height = int(width * 2 / 3) // 2 * 2, int(height * 2 / 3) // 2 * 2
    filters = []
    if width:
        if "blur" in str(options.get("fit", "")).lower():
            filters.append(
                f"split[a][b];[a]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},gblur=sigma=24[bg];"
                f"[b]scale={width}:{height}:force_original_aspect_ratio=decrease[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2")
        else:
            filters.append(f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                           f"crop={width}:{height}")
    ass = _caption_ass(source, start, length, options, work)
    if ass:
        filters.append(f"ass={ass}")
    filters.append(f"fps={fps},format=yuv420p")
    cmd = [_ffmpeg_bin(), "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(source),
           "-t", f"{length:.2f}", "-vf", ",".join(filters),
           "-c:v", "libx264", "-preset", _env("PUBLIC_TOOLS_ENCODE_PRESET", "faster") or "faster",
           "-crf", "20", "-threads", "0",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(dest)]
    try:
        _run(cmd, timeout=1800)
    except SourceError:
        if not ass:
            raise
        filters = [f for f in filters if not f.startswith("ass=")]
        cmd[cmd.index("-vf") + 1] = ",".join(filters)
        _run(cmd, timeout=1800)
    if not dest.exists() or dest.stat().st_size < 1024:
        raise SourceError("Clip export produced an empty file. Try another video or length.",
                          code="export_empty")
    return dest


def process_public_job(job: dict) -> Path:
    """Download the chosen source and write <trace>.mp4 (1 clip) or .zip (many)."""
    trace = job["trace_id"]
    options = job.get("options") or {}
    if isinstance(options, str):
        try:
            options = json.loads(options)
        except Exception:
            options = {}
    source = classify_source(job.get("input_text") or "")
    if source["is_folder"]:
        raise SourceError("Choose one video from the folder list first, then press Make clips.",
                          code="needs_selection")
    _check_tools_once()  # cached per server; no install step per job
    _set_progress(trace, 5, "Getting your video (all servers working together)…")

    def dl_progress(got: int, total: int) -> None:
        if total:
            _set_progress(trace, 5 + int(40 * got / total),
                          f"Getting your video… {got / 1048576:,.0f} of {total / 1048576:,.0f} MB")

    with tempfile.TemporaryDirectory(prefix=f"public-{trace}-") as tmp:
        work = Path(tmp)
        downloaded = download_source(source, work, dl_progress)
        _set_progress(trace, 48, "Video ready. Picking the best moments…")
        duration = _media_duration(downloaded)
        if job["tool"] == "auto-edit":
            length = min(float(_parse_length(str(options.get("length", "30-60 s")), 45)), duration)
            rendered = _render_clip(downloaded, 0.0, length, options, work / "edited.mp4", work)
            final = _output_dir() / f"{trace}.mp4"
            shutil.copyfile(rendered, final)
            return final
        count_match = re.search(r"\d+", str(options.get("clips", "5")))
        count = max(1, min(10, int(count_match.group()) if count_match else 5))
        length = _parse_length(str(options.get("length", "20-60 s")), 40)
        starts = _clip_starts(downloaded, duration, length, count)
        jobs = [(index, start, min(float(length), duration - start))
                for index, start in enumerate(starts, 1)
                if min(float(length), duration - start) >= 3]
        from concurrent.futures import ThreadPoolExecutor, as_completed
        parallel = 1 if options.get("captions") else max(1, min(4, len(jobs)))
        _set_progress(trace, 55, f"Editing {len(jobs)} clips in parallel…")
        clips = [None] * len(jobs)
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            futures = {pool.submit(_render_clip, downloaded, item[1], item[2], options,
                                   work / f"clip-{item[0]:02d}.mp4", work): pos
                       for pos, item in enumerate(jobs)}
            finished = 0
            for future in as_completed(futures):
                clips[futures[future]] = future.result()
                finished += 1
                _set_progress(trace, 55 + int(40 * finished / len(jobs)),
                              f"Edited {finished} of {len(jobs)} clips…")
        if not clips:
            raise SourceError("No clip could be cut from that video. Try a longer source.",
                              code="no_clips")
        if len(clips) == 1:
            final = _output_dir() / f"{trace}.mp4"
            shutil.copyfile(clips[0], final)
            return final
        final = _output_dir() / f"{trace}.zip"
        with zipfile.ZipFile(final, "w", compression=zipfile.ZIP_STORED) as archive:
            for clip in clips:
                archive.write(clip, clip.name)
        return final


def _refund_job_once(job: dict) -> bool:
    """Refund the reserved download exactly once, whoever notices first."""
    try:
        changed = _exec("""UPDATE public_tool_jobs SET refunded=1
                           WHERE trace_id=:t AND COALESCE(refunded,0)=0""",
                        {"t": job["trace_id"]})
        if changed:
            _exec("""UPDATE public_tool_usage
                     SET reserved=CASE WHEN reserved>0 THEN reserved-1 ELSE 0 END
                     WHERE email=:e AND day=:d""",
                  {"e": job["email"], "d": job.get("day") or _today()})
            return True
    except Exception:
        pass
    return False


def _finish_job_failed(job: dict, message: str) -> None:
    trace = job["trace_id"]
    try:
        (_output_dir() / f"{trace}.failed.txt").write_text(message[:500], encoding="utf-8")
    except Exception:
        pass  # DB status below is authoritative; file is only the message mirror
    try:
        _exec("UPDATE public_tool_jobs SET status='failed' WHERE trace_id=:t", {"t": trace})
    except Exception:
        pass
    _refund_job_once(job)
    log_event(job["email"], "PROCESS_FAILED", job["tool"], result=message[:240], trace_id=trace)


def _claim_next_job() -> dict | None:
    """Atomically claim one queued job (safe across threads and processes)."""
    for _ in range(5):
        job = _one("""SELECT * FROM public_tool_jobs
                      WHERE status='queued' AND tool IN ('auto-clip','auto-edit')
                      ORDER BY created_at LIMIT 1""")
        if not job:
            return None
        changed = _exec("""UPDATE public_tool_jobs SET status='processing'
                           WHERE trace_id=:t AND status='queued'""",
                        {"t": job["trace_id"]})
        if changed:
            return job
    return None


def _worker_loop() -> None:
    while True:
        try:
            job = _claim_next_job()
            if not job:
                time.sleep(2)
                continue
            try:
                options = job.get("options_json") or "{}"
                process_public_job({**job, "options": options})
                _exec("UPDATE public_tool_jobs SET status='ready', progress=100, "
                      "progress_message='Ready' WHERE trace_id=:t", {"t": job["trace_id"]})
                log_event(job["email"], "PROCESS_DONE", job["tool"], result="ready",
                          trace_id=job["trace_id"])
            except SourceError as exc:
                _finish_job_failed(job, exc.message)
            except Exception as exc:  # never leave a job stuck in processing
                traceback.print_exc()
                _finish_job_failed(job, f"Processing failed ({type(exc).__name__}). "
                                        "Your credit was refunded; try again or paste another link.")
        except Exception:
            traceback.print_exc()
            time.sleep(10)


def start_public_worker() -> bool:
    global _WORKER_STARTED
    if _env("PUBLIC_TOOLS_LOCAL_WORKER", "1") == "0":
        return False
    with _WORKER_LOCK:
        if _WORKER_STARTED:
            return True
        _WORKER_STARTED = True
        try:
            # Recover jobs orphaned in 'processing' by a restart/crash. Only
            # very old ones, so a live long download is never double-claimed.
            cutoff = (_now() - dt.timedelta(hours=3)).isoformat(timespec="seconds")
            _exec("""UPDATE public_tool_jobs SET status='queued'
                     WHERE status='processing' AND created_at<:cutoff""",
                  {"cutoff": cutoff})
        except Exception:
            pass
        try:
            threads = int(_env("PUBLIC_TOOLS_LOCAL_WORKERS", "4") or 4)
        except ValueError:
            threads = 4
        for index in range(max(1, min(8, threads))):
            threading.Thread(target=_worker_loop, daemon=True,
                             name=f"public-tools-worker-{index + 1}").start()
        return True


# ---------- AdSense (display only; never a gate) ----------

DEFAULT_ADSENSE_PUBLISHER_ID = "ca-pub-8910402269066271"


def _adsense_publisher() -> str:
    # Public publisher ID fallback so site verification/ads.txt work before env
    # vars are set; a valid env value still overrides it.
    pub = _env("ADSENSE_PUBLISHER_ID") or _env("GOOGLE_ADSENSE_PUBLISHER_ID")
    return pub if re.fullmatch(r"ca-pub-\d{10,25}", pub) else DEFAULT_ADSENSE_PUBLISHER_ID


def _adsense_slot(name: str) -> str:
    slot = _env(name)
    return slot if re.fullmatch(r"\d{6,25}", slot) else ""


def _is_bot(request) -> bool:
    ua = request.headers.get("user-agent", "").lower()
    return any(x in ua for x in ("bot", "crawler", "spider", "headless", "preview"))


def ad_block(request, slot_env: str, label: str = "Advertisement") -> str:
    """A clearly separated, labelled slot. Empty until Dave configures AdSense."""
    pub, slot = _adsense_publisher(), _adsense_slot(slot_env)
    if not pub or not slot or _is_bot(request):
        return ""
    return f"""<aside class="ad-slot" aria-label="{html.escape(label)}">
<div class="ad-label">{html.escape(label)}</div>
<ins class="adsbygoogle" style="display:block" data-ad-client="{pub}" data-ad-slot="{slot}"
 data-ad-format="auto" data-full-width-responsive="true"></ins>
<script>(adsbygoogle=window.adsbygoogle||[]).push({{}});</script></aside>"""


def _adsense_script(request, allow_ads: bool) -> str:
    pub = _adsense_publisher()
    # Verification snippet must be visible to the AdSense crawler too, so do
    # not suppress it for bot user-agents (ad units stay bot-suppressed).
    if not allow_ads or not pub:
        return ""
    return (f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={pub}" '
            'crossorigin="anonymous"></script>')


# ---------- HTML ----------


_CSS = """
:root{color-scheme:dark;--bg:#070812;--card:rgba(14,16,34,.88);--line:rgba(150,140,255,.28);--text:#f4f2ff;--muted:#b9b4d9;--accent:#8b7cff;--accent2:#22d3ee;--good:#39d98a;--bad:#ff7b7b}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;color:var(--text);font:16px/1.65 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);overflow-x:hidden}
body:before{content:"";position:fixed;inset:-4%;z-index:-2;pointer-events:none;background:linear-gradient(180deg,rgba(5,6,20,.14),rgba(5,6,20,.28) 55%,rgba(5,6,20,.52)),url('data:image/webp;base64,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') 30% 32%/cover no-repeat;animation:bgDrift 36s ease-in-out infinite alternate}
body:after{content:"";position:fixed;inset:-12% -20%;z-index:-1;pointer-events:none;background:radial-gradient(38% 22% at 22% 18%,rgba(255,255,255,.20),transparent 70%),radial-gradient(44% 26% at 78% 12%,rgba(255,255,255,.16),transparent 70%),radial-gradient(50% 30% at 60% 88%,rgba(10,10,26,.28),transparent 72%);animation:cloudDrift 64s ease-in-out infinite alternate}
@keyframes bgDrift{from{transform:scale(1.03) translate(0,0)}to{transform:scale(1.14) translate(-1.8%,-2.2%)}}@keyframes cloudDrift{from{transform:translateX(-3.5%)}to{transform:translateX(3.5%)}}
@keyframes spinSlow{to{transform:rotate(360deg)}}@keyframes floaty{0%,100%{transform:translateY(0)}50%{transform:translateY(-9px)}}
@keyframes rise{from{opacity:0;transform:translateY(22px)}to{opacity:1;transform:none}}@keyframes shine{to{background-position:200% center}}
@keyframes pulseDot{0%,100%{box-shadow:0 0 0 0 rgba(57,217,138,.55)}50%{box-shadow:0 0 0 8px rgba(57,217,138,0)}}
a{color:#c4b5fd}.wrap{position:relative;max-width:1080px;margin:0 auto;padding:24px 20px 56px}
header{display:flex;gap:18px;align-items:center;justify-content:space-between;flex-wrap:wrap;padding:10px 0 24px;animation:rise .6s ease both}
.brand{font-weight:950;font-size:23px;color:var(--text);text-decoration:none;letter-spacing:-.02em}.brand span{background:linear-gradient(90deg,var(--accent),var(--accent2),#f472b6,var(--accent));background-size:200% auto;-webkit-background-clip:text;background-clip:text;color:transparent;animation:shine 5s linear infinite}
nav{display:flex;gap:16px;flex-wrap:wrap;align-items:center}nav a{color:var(--muted);text-decoration:none;font-weight:700;transition:.25s}nav a:hover{color:#fff;transform:translateY(-1px)}
.hero{padding:44px 0 24px;animation:rise .75s .05s ease both}.hero h1{text-shadow:0 3px 26px rgba(0,0,0,.75),0 1px 6px rgba(0,0,0,.8);font-size:clamp(40px,6.5vw,68px);line-height:1.02;margin:16px 0;letter-spacing:-.035em}
.hero h1 em{font-style:normal;background:linear-gradient(90deg,#a78bfa,#22d3ee,#f472b6,#a78bfa);background-size:200% auto;-webkit-background-clip:text;background-clip:text;color:transparent;animation:shine 6s linear infinite}
.hero p{text-shadow:0 2px 14px rgba(0,0,0,.85);max-width:780px;color:#e6e2ff;font-size:19px}.badges{display:flex;gap:10px;flex-wrap:wrap}.live-dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:var(--good);margin-right:7px;animation:pulseDot 1.8s infinite}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(270px,1fr));gap:18px;margin:28px 0}
.card{position:relative;background:linear-gradient(160deg,rgba(255,255,255,.075),rgba(255,255,255,.025)),var(--card);border:1px solid var(--line);border-radius:22px;padding:26px;backdrop-filter:blur(14px);box-shadow:0 18px 50px rgba(0,0,0,.32);animation:rise .75s ease both;transition:transform .35s cubic-bezier(.2,.9,.3,1.4),border-color .3s,box-shadow .3s;overflow:hidden}
.card:before{content:"";position:absolute;inset:0;background:linear-gradient(115deg,transparent 30%,rgba(255,255,255,.09) 48%,transparent 62%);transform:translateX(-120%);transition:transform .8s}.card:hover:before{transform:translateX(120%)}
.card:hover{transform:translateY(-7px) scale(1.012);border-color:rgba(167,139,250,.75);box-shadow:0 26px 65px rgba(99,70,255,.30)}
.grid .card:nth-child(2){animation-delay:.12s}.grid .card:nth-child(3){animation-delay:.24s}.card h2,.card h3{margin-top:0;letter-spacing:-.02em}
.tool-icon{width:58px;height:58px;border-radius:17px;display:grid;place-items:center;font-size:29px;background:linear-gradient(145deg,rgba(139,124,255,.42),rgba(34,211,238,.24));border:1px solid var(--line);animation:floaty 3.6s ease-in-out infinite;margin-bottom:16px}
.muted{color:var(--muted)}.btn{display:inline-block;background:linear-gradient(90deg,#7c6cff,#06b6d4,#7c6cff);background-size:200% auto;color:#fff!important;border:0;border-radius:13px;padding:12px 19px;font-weight:850;text-decoration:none;cursor:pointer;box-shadow:0 10px 28px rgba(99,70,255,.35);transition:.3s}.btn:hover{background-position:right center;transform:translateY(-2px);box-shadow:0 15px 36px rgba(6,182,212,.35)}
.btn.secondary{background:rgba(255,255,255,.09);box-shadow:none}.btn.danger{background:#8f2f3a}.pill{display:inline-flex;align-items:center;border:1px solid var(--line);border-radius:999px;padding:5px 12px;color:#d9d4ff;font-size:13px;font-weight:700;background:rgba(255,255,255,.05);backdrop-filter:blur(8px)}
.lock-strip{display:flex;gap:14px;align-items:flex-start;border:1px solid rgba(57,217,138,.42);background:linear-gradient(120deg,rgba(57,217,138,.13),rgba(34,211,238,.08));border-radius:18px;padding:18px 20px;margin:22px 0;animation:rise .75s .18s ease both}.lock-strip strong{color:#a7f3c9}
article{max-width:820px;animation:rise .7s ease both}article h1{font-size:clamp(34px,5vw,52px);line-height:1.1;letter-spacing:-.03em}article h2{margin-top:34px}article p,article li{color:#ddd9f5}
label{display:block;font-weight:750;margin:18px 0 7px}input,textarea,select{width:100%;background:rgba(8,10,24,.88);color:var(--text);border:1px solid var(--line);border-radius:13px;padding:13px;font:inherit;transition:.25s}input:focus,textarea:focus,select:focus{outline:none;border-color:var(--accent2);box-shadow:0 0 0 4px rgba(34,211,238,.16)}
textarea{min-height:130px}.check{display:flex;gap:10px;align-items:flex-start;font-weight:550}.check input{width:auto;margin-top:6px}
.notice{border:1px solid var(--line);background:rgba(16,18,40,.78);border-radius:15px;padding:16px;margin:18px 0}.error{border-color:#7a3440;color:#ffd7dc}.ok{border-color:#27634a;color:#d8ffe9}
.ad-slot{margin:48px auto;max-width:820px;min-height:120px;border:1px solid var(--line);border-radius:16px;padding:12px;background:rgba(10,12,28,.72);text-align:center}
.ad-label{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);margin-bottom:8px}
footer{border-top:1px solid var(--line);margin-top:54px;padding-top:24px;color:var(--muted);display:flex;gap:18px;flex-wrap:wrap}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{border-bottom:1px solid var(--line);padding:10px;text-align:left;vertical-align:top;overflow-wrap:anywhere}
.small{font-size:13px}.actions{display:flex;gap:8px;flex-wrap:wrap}.actions form{margin:0}.actions button{padding:8px 11px}
@media(max-width:620px){.wrap{padding:18px 15px 44px}header{align-items:flex-start}nav{gap:11px}.hero{padding-top:28px}}
.capacity{border:1px solid rgba(250,204,21,.5);background:linear-gradient(120deg,rgba(250,204,21,.14),rgba(236,72,153,.10));border-radius:18px;padding:16px 20px;margin:20px 0;animation:rise .7s ease both}
.workers{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0}.worker{border:1px solid var(--line);border-radius:14px;padding:10px 14px;background:rgba(10,12,28,.80);font-size:14px}
.worker b{color:#fff}.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#64748b;margin-right:7px}.dot.on{background:var(--good);animation:pulseDot 1.8s infinite}
.chips{display:flex;gap:9px;flex-wrap:wrap;margin:8px 0 4px}.chips label{margin:0}.chips input{position:absolute;opacity:0;pointer-events:none}
.chips span{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:8px 15px;cursor:pointer;font-weight:750;color:var(--muted);transition:.25s}
.chips input:checked+span{background:linear-gradient(90deg,#ec4899,#8b7cff);color:#fff;border-color:transparent;box-shadow:0 8px 24px rgba(236,72,153,.35)}
.form-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:0 16px}
.step{border:1px solid var(--line);border-radius:18px;padding:18px 20px;margin:16px 0;background:rgba(10,12,28,.80)}
.step h3{margin:0 0 8px}.popup-back{position:fixed;inset:0;background:rgba(3,4,12,.78);backdrop-filter:blur(6px);display:grid;place-items:center;z-index:50;padding:20px}
.popup{max-width:480px;width:100%;text-align:center;background:linear-gradient(160deg,rgba(255,255,255,.10),rgba(255,255,255,.03)),var(--card);border:1px solid rgba(250,204,21,.55);border-radius:24px;padding:34px 28px;animation:rise .5s cubic-bezier(.2,.9,.3,1.4) both;box-shadow:0 30px 80px rgba(0,0,0,.55)}
.popup h2{font-size:30px;margin:10px 0;letter-spacing:-.02em}.popup .big{font-size:46px;animation:floaty 3s ease-in-out infinite}
@keyframes gearSpin{to{transform:rotate(360deg)}}@keyframes blinkDot{0%,100%{opacity:1}50%{opacity:.25}}
@keyframes shakeX{0%,100%{transform:translateX(0)}20%{transform:translateX(-5px)}40%{transform:translateX(5px)}60%{transform:translateX(-3px)}80%{transform:translateX(3px)}}
@keyframes loadBar{0%{width:8%}55%{width:72%}100%{width:8%}}
.state-hero{min-height:62vh;display:grid;place-items:center;text-align:center;padding:40px 0}
.state-card{max-width:620px;width:100%;background:linear-gradient(160deg,rgba(255,255,255,.10),rgba(255,255,255,.03)),var(--card);border:1px solid var(--line);border-radius:28px;padding:44px 34px;animation:rise .6s cubic-bezier(.2,.9,.3,1.3) both;box-shadow:0 30px 80px rgba(0,0,0,.55)}
.state-icon{font-size:72px;line-height:1;display:inline-block}
.state-icon.gear{animation:gearSpin 5s linear infinite}.state-icon.off{animation:shakeX 1.6s ease-in-out infinite}
.state-title{font-size:clamp(38px,7vw,64px);letter-spacing:.04em;margin:14px 0 6px;background:linear-gradient(90deg,#fff,#facc15,#fff);background-size:200% auto;-webkit-background-clip:text;background-clip:text;color:transparent;animation:shine 3s linear infinite}
.state-title.off{background:linear-gradient(90deg,#fff,#ff7b7b,#fff);background-size:200% auto;-webkit-background-clip:text;background-clip:text}
.state-bar{height:8px;border-radius:99px;background:rgba(255,255,255,.10);overflow:hidden;margin:24px auto 6px;max-width:420px}
.state-bar i{display:block;height:100%;border-radius:99px;background:linear-gradient(90deg,#7c6cff,#22d3ee,#facc15);animation:loadBar 2.4s ease-in-out infinite}
.state-dots i{display:inline-block;width:9px;height:9px;border-radius:50%;background:#facc15;margin:0 3px;animation:blinkDot 1.2s infinite}
.state-dots i:nth-child(2){animation-delay:.2s}.state-dots i:nth-child(3){animation-delay:.4s}
.btn.warn{background:linear-gradient(90deg,#f59e0b,#ec4899,#f59e0b);background-size:200% auto}
.btn.danger{background:linear-gradient(90deg,#ef4444,#7c3aed,#ef4444);background-size:200% auto}
.btn.live{background:linear-gradient(90deg,#16a34a,#06b6d4,#16a34a);background-size:200% auto}
.btn.anim{animation:shine 2.6s linear infinite}.btn.anim:hover{transform:translateY(-3px) scale(1.03)}
.btn:active{transform:scale(.97)}
.status-pill{display:inline-flex;align-items:center;gap:7px;border-radius:999px;padding:6px 14px;font-weight:800;font-size:13px;border:1px solid var(--line)}
.status-pill .dot{width:9px;height:9px;border-radius:50%}
.status-pill.live{color:#8ff5bd}.status-pill.live .dot{background:#39d98a;animation:pulseDot 1.8s infinite}
.status-pill.maintenance{color:#fde68a}.status-pill.maintenance .dot{background:#facc15;animation:blinkDot 1s infinite}
.status-pill.disabled{color:#fecaca}.status-pill.disabled .dot{background:#ef4444;animation:blinkDot .7s infinite}
.state-actions{display:flex;gap:12px;flex-wrap:wrap;margin-top:16px}.state-actions form{display:inline}
@media(prefers-reduced-motion:reduce){*,*:before,*:after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
"""


_FINGERPRINT_JS = """
<script>
async function devinityFingerprint(){
 const parts=[navigator.userAgent,navigator.language,(navigator.languages||[]).join(','),screen.width+'x'+screen.height+'x'+screen.colorDepth,
 Intl.DateTimeFormat().resolvedOptions().timeZone,navigator.hardwareConcurrency||'',navigator.platform||''];
 try{const c=document.createElement('canvas');const x=c.getContext('2d');x.textBaseline='top';x.font='16px Arial';x.fillStyle='#8b7cff';x.fillText('Devinity public tools',2,2);parts.push(c.toDataURL());}catch(e){}
 const data=new TextEncoder().encode(parts.join('|'));const digest=await crypto.subtle.digest('SHA-256',data);
 return [...new Uint8Array(digest)].map(b=>b.toString(16).padStart(2,'0')).join('');
}
async function devinityHardware(){
 const ua=navigator.userAgent||'';let model='',platform=navigator.platform||'',platformVersion='',architecture='',bitness='',browser='';
 try{if(navigator.userAgentData){const h=await navigator.userAgentData.getHighEntropyValues(['model','platform','platformVersion','architecture','bitness','uaFullVersion']);
  model=h.model||'';platform=h.platform||platform;platformVersion=h.platformVersion||'';architecture=h.architecture||'';bitness=h.bitness||'';browser=h.uaFullVersion||'';}}catch(e){}
 let gpuVendor='',gpuRenderer='';
 try{const c=document.createElement('canvas');const gl=c.getContext('webgl')||c.getContext('experimental-webgl');
  if(gl){const ext=gl.getExtension('WEBGL_debug_renderer_info');
   gpuVendor=ext?gl.getParameter(ext.UNMASKED_VENDOR_WEBGL):gl.getParameter(gl.VENDOR);
   gpuRenderer=ext?gl.getParameter(ext.UNMASKED_RENDERER_WEBGL):gl.getParameter(gl.RENDERER);}}catch(e){}
 let storageQuota='',storageUsage='';
 try{if(navigator.storage&&navigator.storage.estimate){const est=await navigator.storage.estimate();
  storageQuota=est.quota?Math.round(est.quota/1073741824*100)/100:'';
  storageUsage=est.usage?Math.round(est.usage/1073741824*100)/100:'';}}catch(e){}
 const mobile=(navigator.userAgentData&&navigator.userAgentData.mobile)||/Android|iPhone|iPod/i.test(ua);
 const tablet=/iPad|Tablet/i.test(ua)||(mobile&&Math.min(screen.width,screen.height)>=600);
 return {device_type:tablet?'Tablet':(mobile?'Phone':'PC'),model:model,platform:platform,
  platform_version:platformVersion,architecture:architecture,bitness:bitness,browser:browser,
  ram_gb:navigator.deviceMemory||'',cpu_cores:navigator.hardwareConcurrency||'',
  gpu_vendor:String(gpuVendor||''),gpu_renderer:String(gpuRenderer||''),
  screen:screen.width+'x'+screen.height,pixel_ratio:window.devicePixelRatio||1,
  color_depth:screen.colorDepth||'',touch_points:navigator.maxTouchPoints||0,
  storage_quota_gb:storageQuota,storage_usage_gb:storageUsage,
  language:navigator.language||'',timezone:Intl.DateTimeFormat().resolvedOptions().timeZone||''};
}
document.addEventListener('DOMContentLoaded',async()=>{const fp=await devinityFingerprint();
 document.querySelectorAll('input[name=fingerprint]').forEach(i=>i.value=fp);
 try{localStorage.setItem('devinity_public_fp',fp)}catch(e){}
 try{const hw=JSON.stringify(await devinityHardware());
  document.querySelectorAll('input[name=hardware_info]').forEach(i=>i.value=hw);}catch(e){}});
</script>"""


def _csrf(request) -> str:
    if "public_csrf" not in request.session:
        request.session["public_csrf"] = secrets.token_urlsafe(24)
    return request.session["public_csrf"]


def _valid_csrf(request, form) -> bool:
    expected = request.session.get("public_csrf", "")
    supplied = str(form.get("csrf", ""))
    return bool(expected and supplied and hmac.compare_digest(expected, supplied))


def _client_ip(request) -> str:
    import ipaddress
    def valid(v):
        try:
            return str(ipaddress.ip_address((v or "").strip().strip('"').strip("[]")))
        except ValueError:
            return ""
    xff = [x for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
    if xff and valid(xff[-1]):
        return valid(xff[-1])
    return valid(request.headers.get("x-real-ip", "")) or valid(request.client.host if request.client else "")


def _rate_limited(key: str, limit: int, window: int = 300) -> bool:
    now = time.time()
    hits = [t for t in _RATES.get(key, []) if now - t < window]
    hits.append(now)
    _RATES[key] = hits[-100:]
    return len(hits) > limit


SITE_STATES = ("live", "maintenance", "disabled")


def _site_setting() -> str:
    try:
        row = _one("SELECT value FROM public_tool_settings WHERE key='site_state'")
        if row and row.get("value") in SITE_STATES:
            return row["value"]
    except Exception:
        pass
    try:
        import db
        if db.get_setting("public_tools_maintenance", "0") == "1":
            return "maintenance"
    except Exception:
        pass
    return "live"


def site_state() -> str:
    """live | maintenance | disabled. Env kill-switches win over the admin setting."""
    if _env("PUBLIC_TOOLS_DISABLED") == "1":
        return "disabled"
    if _env("PUBLIC_TOOLS_MAINTENANCE") == "1":
        return "maintenance"
    return _site_setting()


def set_site_state(state: str, actor: str = "owner") -> str:
    if state not in SITE_STATES:
        raise ValueError(state)
    _exec("""INSERT INTO public_tool_settings(key,value,updated_at) VALUES ('site_state',:v,:now)
             ON CONFLICT(key) DO UPDATE SET value=:v, updated_at=:now""",
          {"v": state, "now": _iso()})
    try:
        import db
        db.set_setting("public_tools_maintenance", "1" if state == "maintenance" else "0")
    except Exception:
        pass
    log_event(actor, "OWNER_SITE_STATE", result=state)
    return state


def _maintenance() -> bool:
    return site_state() == "maintenance"


def _owner_request(request) -> bool:
    return request.session.get("auth") is True or is_owner(request.session.get("public_email", ""))


def _state_page(request, state: str):
    """Animated public page for maintenance / disabled. Owner never sees this."""
    if state == "disabled":
        body = """<section class="state-hero"><div class="state-card">
<span class="state-icon off" aria-hidden="true">🚫</span>
<h1 class="state-title off">SITE CAN'T BE REACHED</h1>
<p class="muted">This site is currently disabled by the owner.<br>
Auto Clip, Studio Link and Auto Edit are unavailable right now.</p>
<div class="state-dots" aria-hidden="true"><i></i><i></i><i></i></div>
<p class="muted">Please check back later. TikTok: <strong>@_Devidz</strong></p>
</div></section>"""
        return _page(request, "Site can't be reached", body, status=503)
    body = """<section class="state-hero"><div class="state-card">
<span class="state-icon gear" aria-hidden="true">⚙️</span>
<h1 class="state-title">MAINTENANCE</h1>
<p class="muted">Devinity Public Tools is under maintenance.<br>
Auto Clip, Studio Link and Auto Edit will be back shortly.</p>
<div class="state-bar" aria-hidden="true"><i></i></div>
<div class="state-dots" aria-hidden="true"><i></i><i></i><i></i></div>
<p class="muted">BE RIGHT BACK at your service · TikTok: <strong>@_Devidz</strong></p>
<p><a class="btn anim" href="/guides">Read the guides while waiting</a></p>
</div></section>"""
    return _page(request, "Maintenance", body, status=503)


def _blocked(request):
    """Return the animated state page when public tools are not live (owner exempt)."""
    state = site_state()
    if state == "live" or _owner_request(request):
        return None
    return _state_page(request, state)


def _blocked_json(request):
    state = site_state()
    if state == "live" or _owner_request(request):
        return None
    message = ("Site can't be reached. This site is currently disabled."
               if state == "disabled" else
               "MAINTENANCE — public tools are paused. Please check back shortly.")
    return JSONResponse({"ok": False, "message": message, "site_state": state}, status_code=503)


def _page(request, title: str, body: str, description: str = "", allow_ads: bool = False,
          status: int = 200) -> HTMLResponse:
    email = request.session.get("public_email", "")
    account = (f'<span class="pill">{html.escape(email)}</span> '
               f'<form method="post" action="/tools/logout" style="display:inline">'
               f'<input type="hidden" name="csrf" value="{_csrf(request)}">'
               '<button class="btn secondary" type="submit">Log out</button></form>') if email else \
              '<a class="btn" href="/tools/login">Sign in with Gmail</a>'
    doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)} · Devinity Public Tools</title>
<meta name="description" content="{html.escape(description or title)}">
<link rel="icon" href="/static/app-icon.png">{_adsense_script(request, allow_ads)}
<style>{_CSS}</style></head><body><div class="wrap">
<header><a class="brand" href="/tools">Devinity <span>Public Tools</span></a>
<nav aria-label="Public tools"><a href="/tools">Tools</a><a href="/guides">Guides</a>
<a href="/about">About</a><a href="/contact">Contact</a>{account}</nav></header>
<main>{body}</main>
<footer><span>© Devinity</span><a href="/about">About</a><a href="/contact">Contact</a>
<a href="/guides">Guides</a><a href="/privacy">Privacy Policy</a><a href="/terms">Terms of Service</a></footer>
</div>{_FINGERPRINT_JS}</body></html>"""
    return HTMLResponse(doc, status_code=status, headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "strict-origin-when-cross-origin", "X-Frame-Options": "DENY"})


def _capacity_html(email: str = "") -> str:
    cap = capacity_state(email)
    if cap["waitlist"]:
        return f"""<div class="popup-back" role="dialog" aria-modal="true" aria-label="Waitlist">
<div class="popup"><div class="big" aria-hidden="true">⏳</div>
<h2>{html.escape(WAITLIST_MESSAGE)}</h2>
<p class="muted">The public servers are full right now ({cap['active']} active users).
Please wait for a slot to open, then try again. Your daily limit is not used while you wait.</p>
<p><a class="btn" href="/guides">Read the guides while waiting</a></p></div></div>"""
    if cap["notice"]:
        return f"""<div class="capacity" role="status">⚠️ <strong>Heads up:</strong>
<span class="muted">only {CAPACITY_SOFT}–{CAPACITY_MAX} members can use the public tools at the same time
because the server is still small. {cap['active']} active now — jobs may queue.</span></div>"""
    return (f'<div class="capacity" role="status">ℹ️ <span class="muted">Public capacity is '
            f'{CAPACITY_SOFT}–{CAPACITY_MAX} members at a time while the server is still small. '
            f'{cap["active"]} active now.</span></div>')


def _workers_html() -> str:
    items = []
    for w in worker_status():
        items.append(f'<span class="worker"><span class="dot {"on" if w["online"] else ""}"></span>'
                     f'<b>{html.escape(w["label"])}</b> · {"online" if w["online"] else "waiting"}'
                     f' · {w["slots"]} slots · {w["queued"]} queued</span>')
    return '<div class="workers" aria-label="Worker servers">' + "".join(items) + "</div>"


def _tool_cards() -> str:
    icons = {"auto-clip": "✂️", "studio-link": "🎬", "auto-edit": "✨"}
    cards = []
    for slug, tool in TOOLS.items():
        cards.append(f"""<section class="card"><div class="tool-icon" aria-hidden="true">{icons.get(slug, "◆")}</div><h2>{tool['name']}</h2><p class="muted">{tool['tagline']}</p>
<p><a class="btn" href="/tools/{slug}">Open {tool['name']}</a>
<a href="/guides/{slug}">Read the guide</a></p></section>""")
    return '<div class="grid">' + "".join(cards) + "</div>"


async def tools_home(request):
    blocked = _blocked(request)
    if blocked:
        return blocked
    body = f"""<section class="hero"><div class="badges"><span class="pill"><span class="live-dot"></span>Public creator tools</span><span class="pill">2 downloads per day</span><span class="pill">🔒 1 account per device</span></div>
<h1>Three focused tools<br>for <em>creators.</em></h1>
<p>Devinity Public Tools is a separate public area for Auto Clip, Studio Link and Auto Edit.
Read the guides without an account. Sign in with Gmail only when you are ready to use a tool.</p></section>
{_capacity_html(request.session.get("public_email", ""))}
{_workers_html()}
{_tool_cards()}
<div class="lock-strip"><span aria-hidden="true" style="font-size:26px">🔒</span><div><strong>1 account per device.</strong>
<span class="muted">Your first Gmail sign-in locks that account to this device. Using another Gmail account on this device automatically bans the device/hardware and IP address.</span></div></div>
{ad_block(request, "ADSENSE_SLOT_TOOLS_HOME")}
<section class="card"><h2>How the public limit works</h2>
<p>Each Gmail account can reserve up to <strong>2 downloads per day</strong>. The limit is checked on the server
and resets at midnight Asia/Manila. One account is bound to the first device used, which helps stop dummy
accounts and limit bypassing. If you change devices, contact the owner for review instead of creating another account.</p>
<p>Only submit material you own or have permission to edit. Private, paywalled and DRM-protected material is not accepted.</p></section>"""
    return _page(request, "Auto Clip, Studio Link and Auto Edit", body,
                 "Public Devinity tools: Auto Clip, Studio Link and Auto Edit, with practical creator guides.",
                 allow_ads=True)


async def about_page(request):
    body = f"""<article><h1>About Devinity Public Tools</h1>
<p>Devinity Public Tools is the public creator-tools area of Devinity. It exists for people who want a simple,
focused way to plan short clips, prepare a studio scene, or assemble a clean edit without joining the private
member community.</p>
<h2>What is public here?</h2><p>Only three tools are public: <strong>Auto Clip</strong>, <strong>Studio Link</strong>
and <strong>Auto Edit</strong>. The guides, About, Contact, Privacy and Terms pages can be read without signing in.
Tool use requires Gmail sign-in so the daily limit and abuse protections can work fairly.</p>
<h2>Why there is a daily limit</h2><p>Video processing uses real server time. Limiting each account to two
downloads per day keeps the public tools available to more people and discourages automated abuse. The limit is
not a paid upgrade prompt and cannot be changed from the browser.</p>
<h2>Our content rule</h2><p>Creators should only submit work they own or have permission to edit. We do not
accept private, paywalled or DRM-protected material, and users are responsible for music, images, fonts, voices
and clips included in their projects.</p>
<h2>Private community</h2><p>The private Devinity member area is separate. A public Gmail session does not grant
member access, and public users cannot see private member tools or data.</p></article>
{ad_block(request, "ADSENSE_SLOT_CONTENT")}"""
    return _page(request, "About", body, "About Devinity Public Tools and its three public creator tools.", True)


async def guides_home(request):
    links = "".join(f'<section class="card"><h2>{t["name"]} guide</h2><p class="muted">{t["tagline"]}</p>'
                    f'<p><a href="/guides/{slug}">Read the {t["name"]} guide</a></p></section>'
                    for slug, t in TOOLS.items())
    body = f"""<section class="hero"><h1>Creator guides</h1><p>Practical, original guidance for planning clips,
studio scenes and clean edits. These guides are free to read and do not require an account.</p></section>
<div class="grid">{links}</div>{ad_block(request, "ADSENSE_SLOT_CONTENT")}"""
    return _page(request, "Guides", body, "Original guides for Auto Clip, Studio Link and Auto Edit.", True)


async def guide_page(request):
    slug = request.path_params["slug"]
    tool = TOOLS.get(slug)
    if not tool:
        return _page(request, "Guide not found", "<article><h1>Guide not found</h1><p><a href='/guides'>Browse all guides</a></p></article>", status=404)
    sections = "".join(f"<h2>{html.escape(h)}</h2><p>{html.escape(p)}</p>" for h, p in tool["guide"])
    body = f"""<article><span class="pill">Guide</span><h1>{tool['name']}: a practical workflow</h1>
<p>{tool['tagline']} This guide explains how to prepare a good input, avoid common quality problems, and review
the result before publishing.</p>{sections}
<h2>Before you submit</h2><ul><li>Confirm you own the material or have permission to edit it.</li>
<li>Remove private information from the source and captions.</li><li>Check spelling, names and numbers.</li>
<li>Remember the public limit is two downloads per Gmail account per day.</li></ul>
<p><a class="btn" href="/tools/{slug}">Open {tool['name']}</a></p></article>
{ad_block(request, "ADSENSE_SLOT_CONTENT")}"""
    return _page(request, f"{tool['name']} guide", body, f"A practical guide to using {tool['name']} well.", True)


async def contact_page(request):
    sent = request.query_params.get("sent") == "1"
    contact_email = _env("PUBLIC_CONTACT_EMAIL") or _env("CONTACT_EMAIL")
    email_line = (f'<p>Email: <a href="mailto:{html.escape(contact_email)}">{html.escape(contact_email)}</a></p>'
                  if contact_email else "<p>Use the form below and include the Gmail address used for the public tools.</p>")
    body = f"""<article><h1>Contact Devinity</h1>
<p>Contact us about a public-tool problem, a device-change review, privacy, copyright, or a question about the
daily limit. Do not send passwords, one-time codes, API keys or payment details.</p>{email_line}
{'<div class="notice ok">Your message was received.</div>' if sent else ''}
<form method="post" action="/contact">
<input type="hidden" name="csrf" value="{_csrf(request)}">
<label for="name">Name</label><input id="name" name="name" maxlength="120" autocomplete="name">
<label for="email">Email</label><input id="email" name="email" type="email" maxlength="160" required autocomplete="email">
<label for="subject">Subject</label><input id="subject" name="subject" maxlength="160" required>
<label for="message">Message</label><textarea id="message" name="message" maxlength="4000" required></textarea>
<label style="display:none">Website<input name="website" tabindex="-1" autocomplete="off"></label>
<p><button class="btn" type="submit">Send message</button></p></form></article>"""
    return _page(request, "Contact", body, "Contact Devinity Public Tools.", True)


async def contact_submit(request):
    form = await request.form()
    if not _valid_csrf(request, form) or str(form.get("website", "")).strip():
        return _page(request, "Contact", "<article><h1>Message not sent</h1><p>Please reload the contact page and try again.</p></article>", status=400)
    ip = _client_ip(request)
    if _rate_limited("contact:" + ip, 5, 3600):
        return _page(request, "Contact", "<article><h1>Too many messages</h1><p>Please try again later.</p></article>", status=429)
    name, email = _clean(form.get("name"), 120), _clean(form.get("email"), 160).lower()
    subject, message = _clean(form.get("subject"), 160), str(form.get("message", "")).strip()[:4000]
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or not subject or len(message) < 5:
        return _page(request, "Contact", "<article><h1>Check your message</h1><p>Enter a valid email, subject and message.</p></article>", status=400)
    _exec("INSERT INTO public_tool_messages(id,ts,name,email,subject,message,ip_address) VALUES (:id,:ts,:n,:e,:s,:m,:ip)",
          {"id": secrets.token_hex(12), "ts": _iso(), "n": name, "e": email, "s": subject, "m": message, "ip": ip})
    log_event(email, "CONTACT", ip=ip, result=subject)
    return RedirectResponse("/contact?sent=1", status_code=303)


async def privacy_page(request):
    contact_email = _env("PUBLIC_CONTACT_EMAIL") or _env("CONTACT_EMAIL")
    contact = f'<a href="mailto:{html.escape(contact_email)}">{html.escape(contact_email)}</a>' if contact_email else '<a href="/contact">the contact page</a>'
    body = f"""<article><h1>Privacy Policy</h1><p><i>Devinity Public Tools · last updated December 28, 2026</i></p>
<p>This policy covers the public Auto Clip, Studio Link and Auto Edit area. The private Devinity member area is separate.</p>
<h2>Information we collect</h2><ul>
<li>Google sign-in information: Gmail address, Google account identifier, display name and profile picture.</li>
<li>Security information: IP address, device type (phone/tablet/PC), model/platform when the browser provides it, RAM estimate (deviceMemory), CPU cores, GPU renderer, screen, storage estimate, browser/device signals and a device fingerprint hash used to bind one Gmail account to one device, stop dummy accounts and investigate abuse. Browsers cannot provide the exact SSD model or motherboard, so those are recorded as unavailable.</li>
<li>Tool activity: tool used, submitted URL or brief, tool options, your Google Drive folder link,
job status, daily download count, timestamps and owner-only activity logs.</li>
<li>Contact messages you send us.</li></ul>
<h2>How we use it</h2><p>We use this information to operate the tools, enforce the two-download daily limit,
prevent account sharing and bypassing, secure the service, respond to contact messages and investigate abuse.
We do not sell personal information.</p>
<h2>Google Drive</h2><p>If the owner enables the Drive hook, public-tool activity logs and finished outputs may be
saved to an owner-only Google Drive folder so the owner can trace abuse and recover job records. Other public users
cannot see that folder. Google data is not used for advertising or AI training.</p>
<h2>Cookies and advertising</h2><p>We use essential cookies/session storage for sign-in, security, device binding
and the daily limit. If Google AdSense is enabled, Google and its partners may use cookies or similar technologies
to serve and measure ads, subject to Google's policies and your ad settings. Ads are display-only on this site;
using a tool or downloading a file never requires interacting with an ad.</p>
<h2>Retention</h2><p>Account, security and activity records are kept while needed to operate the public tools,
enforce limits, resolve abuse and meet legal obligations. Job inputs and outputs may be deleted after processing
or when storage is cleaned. Contact the owner to request access, correction or deletion, subject to security and
legal retention needs.</p>
<h2>Your choices</h2><p>You may stop using the tools, log out, and remove Google account access from your Google
account permissions. Clearing cookies does not reset the daily limit or device binding.</p>
<h2>Children</h2><p>The public tools are not directed to children under 13, or the minimum age required in your country.</p>
<h2>Contact</h2><p>Privacy questions: {contact}.</p></article>"""
    return _page(request, "Privacy Policy", body, "Privacy Policy for Devinity Public Tools.", True)


async def terms_page(request):
    body = """<article><h1>Terms of Service</h1><p><i>Devinity Public Tools · last updated December 28, 2026</i></p>
<h2>Public tools</h2><p>Devinity provides public access to Auto Clip, Studio Link and Auto Edit. Guides may be read
without an account. Tool use requires Gmail sign-in and is limited to two reserved downloads per account per day,
resetting at midnight Asia/Manila.</p>
<h2>One account, one device</h2><p>Use one Gmail account on the first device you sign in with. Do not create dummy
accounts, share accounts, automate sign-ups, tamper with credits, or try to bypass device, limit or security checks.
Using another Gmail account on a bound device automatically bans that device/hardware and IP address. The owner may review and unban a genuine mistake.</p>
<h2>Your content and rights</h2><p>Only submit material you own or have permission to edit and publish. Do not submit
private, paywalled, login-only or DRM-protected material. You are responsible for licences covering video, music,
images, fonts, voices, characters and other assets in your project.</p>
<h2>Prohibited use</h2><ul><li>Illegal, infringing, deceptive or harmful content.</li>
<li>Spam, scraping, denial-of-service, credential attacks or security probing.</li>
<li>Fake engagement, invalid advertising traffic, or encouraging anyone to interact with ads.</li>
<li>Uploading malware or content containing another person's private information.</li></ul>
<h2>Advertising</h2><p>Display advertising may appear on content pages and in clearly labelled sections
before the paste form and before the download area. Ads are separated from tool controls. Tool access and
downloads are not conditioned on viewing or interacting with an ad.</p>
<h2>Capacity and waitlist</h2><p>While the public server is small, only about 15–20 members can use the
public tools at the same time. At 20 active users, new jobs may be waitlisted until a slot opens. Waiting
does not use your daily limit.</p>
<h2>Availability</h2><p>The public tools are provided as-is. Processing may queue, fail, or be paused for maintenance.
A failed job may be reviewed for a credit refund, but a completed or reserved download counts toward the daily limit.</p>
<h2>Enforcement and contact</h2><p>We may limit, lock or remove public access for abuse or policy violations.
Questions and appeals can be sent through the <a href="/contact">contact page</a>.</p></article>"""
    return _page(request, "Terms of Service", body, "Terms for Devinity Public Tools.", True)


async def ads_txt(request):
    override = _env("ADS_TXT_CONTENT")
    if override:
        return PlainTextResponse(override.replace("\\n", "\n") + "\n")
    pub = _adsense_publisher()
    if not pub:
        return PlainTextResponse("# AdSense publisher ID is not configured yet.\n", status_code=404)
    return PlainTextResponse(f"google.com, {pub.replace('ca-', '')}, DIRECT, f08c47fec0942fa0\n")


async def discord_well_known(request):
    return PlainTextResponse((_env("DISCORD_VERIFICATION") or _env("DISCORD_WELL_KNOWN") or "dh=6113edfef5d1feab5b3a75cab33d2474ca66420d") + "\n")


async def robots_txt(request):
    base = (_env("PUBLIC_URL") or "https://davedevid.duckdns.org").rstrip("/")
    return PlainTextResponse(f"User-agent: *\nAllow: /tools\nAllow: /guides\nAllow: /about\nAllow: /contact\nAllow: /privacy\nAllow: /terms\nDisallow: /tools/admin\nDisallow: /tools/api/\nDisallow: /tools/download/\nSitemap: {base}/sitemap.xml\n")


async def sitemap_xml(request):
    base = (_env("PUBLIC_URL") or "https://davedevid.duckdns.org").rstrip("/")
    paths = ["/tools", "/about", "/contact", "/guides", "/privacy", "/terms"] + \
            [f"/tools/{s}" for s in TOOLS] + [f"/guides/{s}" for s in TOOLS]
    urls = "".join(f"<url><loc>{html.escape(base + p)}</loc></url>" for p in paths)
    return PlainTextResponse(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                             media_type="application/xml")


# ---------- Gmail OAuth ----------

def _google_client() -> tuple[str, str]:
    return (_env("PUBLIC_GOOGLE_CLIENT_ID") or _env("GOOGLE_CLIENT_ID"),
            _env("PUBLIC_GOOGLE_CLIENT_SECRET") or _env("GOOGLE_CLIENT_SECRET"))


def _redirect_uri(request) -> str:
    configured = _env("PUBLIC_GOOGLE_REDIRECT_URI")
    if configured:
        return configured
    base = (_env("PUBLIC_URL") or str(request.base_url)).rstrip("/")
    return base + "/tools/auth/google/callback"


def _device_cookie(request, response=None) -> tuple[str, bool]:
    token = request.cookies.get("devinity_public_device", "")
    if re.fullmatch(r"[A-Za-z0-9_-]{32,100}", token or ""):
        return token, False
    token = secrets.token_urlsafe(36)
    return token, True


def _set_device_cookie(request, response, token: str) -> None:
    https = (request.headers.get("x-forwarded-proto") or request.url.scheme) == "https"
    response.set_cookie("devinity_public_device", token, max_age=400 * 86400, httponly=True,
                        secure=https, samesite="lax", path="/tools")


async def login_page(request):
    if request.session.get("public_email"):
        return RedirectResponse("/tools", status_code=303)
    client_id, _ = _google_client()
    error = request.query_params.get("error", "")
    notice = f'<div class="notice error">{html.escape(error)}</div>' if error else ""
    if not client_id:
        notice += '<div class="notice error">Gmail sign-in is not configured yet. The owner must set the Google OAuth environment variables.</div>'
    body = f"""<article><h1>Sign in with Gmail</h1>
<div class="lock-strip"><span aria-hidden="true" style="font-size:26px">🔒</span><div><strong>1 account per device.</strong>
<span class="muted">Sign in with the same Gmail on this device every time.</span></div></div>
<p>Public tool use is Gmail-only. Your first sign-in binds this Gmail account to this device so the
two-download daily limit cannot be bypassed. Another Gmail on this device automatically bans the device/hardware and IP address.</p>
{notice}
<form method="post" action="/tools/auth/start">
<input type="hidden" name="csrf" value="{_csrf(request)}">
<input type="hidden" name="fingerprint" value="">
<input type="hidden" name="selected_source" value="">
<input type="hidden" name="selected_name" value="">
<div id="source-picker"></div>
<input type="hidden" name="hardware_info" value="">
<p><button class="btn" type="submit" {'disabled' if not client_id else ''}>Continue with Gmail</button></p></form>
<p class="muted">We request only your basic Google profile and email address for public-tool sign-in.
Read the <a href="/privacy">Privacy Policy</a> and <a href="/terms">Terms</a>.</p></article>"""
    response = _page(request, "Sign in with Gmail", body)
    token, is_new = _device_cookie(request)
    if is_new:
        _set_device_cookie(request, response, token)
    return response


async def auth_start(request):
    form = await request.form()
    if not _valid_csrf(request, form):
        return RedirectResponse("/tools/login?error=Please+reload+and+try+again.", status_code=303)
    client_id, _ = _google_client()
    if not client_id:
        return RedirectResponse("/tools/login?error=Gmail+sign-in+is+not+configured+yet.", status_code=303)
    if _rate_limited("auth:" + _client_ip(request), 20, 600):
        return RedirectResponse("/tools/login?error=Too+many+sign-in+attempts.+Try+again+later.", status_code=303)
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = __import__("base64").urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    request.session.update(public_oauth_state=state, public_oauth_nonce=nonce,
                           public_oauth_verifier=verifier,
                           public_fingerprint=str(form.get("fingerprint", ""))[:200],
                           public_hardware=str(form.get("hardware_info", ""))[:6000])
    query = urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": _redirect_uri(request), "response_type": "code",
        "scope": "openid email profile", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256",
        "prompt": "select_account", "access_type": "online"})
    response = RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + query, status_code=303)
    token, is_new = _device_cookie(request)
    if is_new:
        _set_device_cookie(request, response, token)
    return response


def _post_json(url: str, data: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=20) as r:
        return json.loads(r.read().decode())


async def auth_callback(request):
    code = request.query_params.get("code", "")
    state = request.query_params.get("state", "")
    if not code or not state or not hmac.compare_digest(state, request.session.get("public_oauth_state", "")):
        return RedirectResponse("/tools/login?error=Sign-in+expired.+Please+try+again.", status_code=303)
    client_id, client_secret = _google_client()
    if not client_id or not client_secret:
        return RedirectResponse("/tools/login?error=Gmail+sign-in+is+not+configured+yet.", status_code=303)
    try:
        token = await asyncio.to_thread(_post_json, "https://oauth2.googleapis.com/token", {
            "code": code, "client_id": client_id, "client_secret": client_secret,
            "redirect_uri": _redirect_uri(request), "grant_type": "authorization_code",
            "code_verifier": request.session.get("public_oauth_verifier", "")})
        id_token = token.get("id_token", "")
        claims = await asyncio.to_thread(
            _get_json, "https://oauth2.googleapis.com/tokeninfo?id_token=" + urllib.parse.quote(id_token))
    except Exception:
        return RedirectResponse("/tools/login?error=Google+sign-in+failed.+Please+try+again.", status_code=303)
    if (claims.get("aud") != client_id or claims.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}
            or str(claims.get("email_verified")).lower() != "true"
            or claims.get("nonce") != request.session.get("public_oauth_nonce")):
        return RedirectResponse("/tools/login?error=Google+sign-in+could+not+be+verified.", status_code=303)
    email = str(claims.get("email", "")).lower()
    fingerprint = request.session.get("public_fingerprint", "")
    device_hash = _hash(fingerprint or request.headers.get("user-agent", ""), "public-device")
    cookie_token, _ = _device_cookie(request)
    cookie_hash = _hash(cookie_token, "public-cookie")
    ok, message, _user = await asyncio.to_thread(
        register_login, email, str(claims.get("sub", "")), str(claims.get("name", "")),
        str(claims.get("picture", "")), device_hash, cookie_hash, _client_ip(request),
        request.headers.get("user-agent", ""), request.session.get("public_hardware", ""))
    for key in ("public_oauth_state", "public_oauth_nonce", "public_oauth_verifier", "public_fingerprint", "public_hardware"):
        request.session.pop(key, None)
    if not ok:
        return RedirectResponse("/tools/login?error=" + urllib.parse.quote(message), status_code=303)
    request.session["public_email"] = email
    request.session["public_device_hash"] = device_hash
    response = RedirectResponse("/tools", status_code=303)
    _set_device_cookie(request, response, cookie_token)
    return response


async def logout(request):
    form = await request.form()
    email = request.session.get("public_email", "")
    if _valid_csrf(request, form):
        if email:
            await asyncio.to_thread(log_event, email, "LOGOUT", "", _client_ip(request),
                                    request.session.get("public_device_hash", ""), None, None, "ok")
        request.session.pop("public_email", None)
        request.session.pop("public_device_hash", None)
    return RedirectResponse("/tools", status_code=303)


# ---------- Tool use / jobs / download ----------

def _download_token(trace: str, email: str) -> str:
    exp = int(time.time()) + 600
    sig = hmac.new(_secret(), f"download:{trace}:{email}:{exp}".encode(), hashlib.sha256).hexdigest()
    return f"{trace}.{exp}.{sig}"


def _verify_download_token(token: str, email: str) -> str:
    parts = token.split(".")
    if len(parts) != 3:
        return ""
    trace, exp, sig = parts
    if not re.fullmatch(r"[a-f0-9]{20}", trace) or not exp.isdigit() or int(exp) < time.time():
        return ""
    expected = hmac.new(_secret(), f"download:{trace}:{email}:{exp}".encode(), hashlib.sha256).hexdigest()
    return trace if hmac.compare_digest(sig, expected) else ""


def job_status(trace: str, email: str) -> dict | None:
    job = _one("SELECT * FROM public_tool_jobs WHERE trace_id=:t AND email=:e", {"t": trace, "e": email})
    if not job:
        return None
    outputs = [_output_dir() / f"{trace}.mp4", _output_dir() / f"{trace}.zip"]
    output = next((path for path in outputs if path.exists() and path.stat().st_size), outputs[0])
    failed = _output_dir() / f"{trace}.failed.txt"
    if output.exists() and output.stat().st_size:
        if job["status"] != "ready":
            _exec("UPDATE public_tool_jobs SET status='ready', progress=100, "
                  "progress_message='Ready' WHERE trace_id=:t", {"t": trace})
            log_event(email, "PROCESS_DONE", job["tool"], result="ready", trace_id=trace)
            _drive_hook({"type": "output", "email": email, "tool": job["tool"],
                         "trace_id": trace, "path": str(output)})
        job["status"] = "ready"
        # The user's own Drive folder link is required before download so the
        # owner can trace abuse without filling the website database. Owner exempt.
        job["needs_drive_link"] = not (job.get("drive_link") or is_owner(email))
        job["output_kind"] = output.suffix.lstrip(".")
        if not job["needs_drive_link"]:
            job["download_url"] = "/tools/download/" + _download_token(trace, email)
    elif failed.exists() or job["status"] == "failed":
        message = ""
        if failed.exists():
            try:
                message = failed.read_text(encoding="utf-8", errors="ignore").strip()
            except Exception:
                message = ""
        if _refund_job_once(job):
            _exec("UPDATE public_tool_jobs SET status='failed' WHERE trace_id=:t", {"t": trace})
            log_event(email, "PROCESS_FAILED", job["tool"], result="credit refunded", trace_id=trace)
        job["status"] = "failed"
        job["message"] = (message or "Processing failed.") + " Your credit was refunded."
    job.pop("input_text", None)
    return job


def _select(name: str, label: str, options: list[str], selected: str = "") -> str:
    opts = "".join(f'<option value="{html.escape(o)}"{" selected" if o == selected else ""}>{html.escape(o)}</option>'
                   for o in options)
    return f'<div><label for="{name}">{html.escape(label)}</label><select id="{name}" name="{name}">{opts}</select></div>'


def _tool_fields(slug: str) -> str:
    if slug == "auto-clip":
        return f"""<div class="step"><h3>1. Where should the clips go?</h3>
<label for="drive_link">Your Google Drive folder link</label>
<input id="drive_link" name="drive_link" type="url" maxlength="500"
 placeholder="https://drive.google.com/drive/folders/…">
<p class="small muted">Required before download, so finished clips can be traced to your folder
instead of filling the website database. Make one folder for each video inside it.</p></div>
<div class="step"><h3>2. What are the clips for?</h3>
<div class="chips">
<label><input type="radio" name="purpose" value="Whop clipping"><span>💸 Whop clipping</span></label>
<label><input type="radio" name="purpose" value="Vyro"><span>🎯 Vyro</span></label>
<label><input type="radio" name="purpose" value="My own clips" checked><span>✨ My own clips</span></label>
</div></div>
<div class="step"><h3>3. Your raw video</h3>
<label for="input">Paste link (YouTube, Google Drive, Dropbox, Frame.io, Vimeo, TikTok, Instagram, Facebook, or direct MP4/MOV/WEBM)</label>
<textarea id="input" name="input" maxlength="4000" required
 placeholder="https://…"></textarea>
<div class="form-grid">
{_select("clips", "Clips", ["1", "2", "3", "5"], "5")}
{_select("length", "Length", ["15-30 s", "20-60 s", "30-90 s"], "20-60 s")}
{_select("quality", "Quality", ["720p - 30 fps", "1080p - 60 fps"], "1080p - 60 fps")}
{_select("language", "Language", ["Auto", "English", "Tagalog"])}
{_select("ratio", "Ratio", ["9:16 vertical", "Original - same as my video", "1:1 square", "16:9 wide"], "9:16 vertical")}
{_select("fit", "How it fits", ["Fit - nothing cut (blur fill)", "Fill - crop to ratio"])}
{_select("caption_style", "Caption style", ["Word highlight", "Bold line", "Minimal"])}
{_select("caption_color", "Caption color", ["Yellow", "White", "Green", "Pink"])}
</div>
<label class="check"><input type="checkbox" name="captions" value="Auto captions" checked>
<span>Auto captions</span></label>
<label for="prompt">Optional: tell the AI what to look for</label>
<input id="prompt" name="prompt" maxlength="300" placeholder="e.g. funny parts only, money tips, skip the intro">
</div>"""
    if slug == "studio-link":
        return f"""<div class="step"><h3>1. Your scene brief</h3>
<label for="input">Characters, setting, action, camera and duration</label>
<textarea id="input" name="input" maxlength="4000" required
 placeholder="Example: 9:16, 12 seconds, a small robot walks through a rainy market, slow push-in…"></textarea>
<div class="form-grid">
{_select("format", "Format", ["9:16 vertical", "16:9 wide", "1:1 square"])}
{_select("duration", "Duration", ["8 seconds", "12 seconds", "18 seconds", "30 seconds"], "12 seconds")}
{_select("camera", "Camera", ["Slow push-in", "Static", "Orbit", "Follow character", "Pan"])}
</div>
<label class="check"><input type="checkbox" name="captions" value="English captions" checked><span>English captions</span></label>
<label class="check"><input type="checkbox" name="voice" value="English voice" checked><span>English voice</span></label>
<label for="prompt">Optional style notes</label>
<input id="prompt" name="prompt" maxlength="300" placeholder="e.g. warm sunset light, full body in frame">
</div>
<div class="step"><h3>2. Delivery</h3>
<label for="drive_link">Your Google Drive folder link</label>
<input id="drive_link" name="drive_link" type="url" maxlength="500"
 placeholder="https://drive.google.com/drive/folders/…">
<p class="small muted">Required before download.</p></div>"""
    return f"""<div class="step"><h3>1. Your source video</h3>
<label for="input">Paste link (YouTube, Google Drive, Dropbox, Frame.io, Vimeo, TikTok, Instagram, Facebook, or direct MP4/MOV/WEBM)</label>
<textarea id="input" name="input" maxlength="4000" required placeholder="https://…"></textarea>
<div class="form-grid">
{_select("style", "Edit style", ["Clean cuts", "Fast paced", "Story", "Ranking", "Effects"])}
{_select("ratio", "Ratio", ["9:16 vertical", "16:9 wide", "1:1 square", "Original"])}
{_select("length", "Length", ["15-30 s", "30-60 s", "1-3 min"], "30-60 s")}
</div>
<label class="check"><input type="checkbox" name="captions" value="Auto captions" checked><span>Auto captions</span></label>
<label class="check"><input type="checkbox" name="music" value="Background music"><span>Background music (only if licensed)</span></label>
<label for="prompt">Optional edit notes</label>
<input id="prompt" name="prompt" maxlength="300" placeholder="e.g. hook first, remove silence, zoom on reactions">
</div>
<div class="step"><h3>2. Delivery</h3>
<label for="drive_link">Your Google Drive folder link</label>
<input id="drive_link" name="drive_link" type="url" maxlength="500"
 placeholder="https://drive.google.com/drive/folders/…">
<p class="small muted">Required before download.</p></div>"""


async def tool_page(request):
    slug = request.path_params["slug"]
    tool = TOOLS.get(slug)
    if not tool:
        return _page(request, "Tool not found", "<article><h1>Tool not found</h1><p><a href='/tools'>Browse public tools</a></p></article>", status=404)
    blocked = _blocked(request)
    if blocked:
        return blocked
    email = request.session.get("public_email", "")
    use = usage(email) if email else None
    if not email:
        action = '<p><a class="btn" href="/tools/login">Sign in with Gmail to use this tool</a></p>'
    else:
        action = f"""<div class="notice">Downloads remaining today: <strong>{use['remaining']} of {use['limit']}</strong>.
        Submitting reserves one download. The limit resets at midnight Asia/Manila.</div>
{ad_block(request, "ADSENSE_SLOT_BEFORE_PASTE") or ad_block(request, "ADSENSE_SLOT_TOOL")}
<form id="tool-form" method="post" action="/tools/api/use">
<input type="hidden" name="csrf" value="{_csrf(request)}">
<input type="hidden" name="tool" value="{slug}">
<input type="hidden" name="fingerprint" value="">
<input type="hidden" name="selected_source" value="">
<input type="hidden" name="selected_name" value="">
<div id="source-picker"></div>
{_tool_fields(slug)}
<label class="check"><input type="checkbox" name="rights" value="1" required>
<span>I own this material or have permission to edit it, and it is not private, paywalled or DRM-protected.</span></label>
<p><button class="btn" type="submit">{'Make clips' if slug == 'auto-clip' else 'Submit ' + tool['name'] + ' job'}</button></p></form>
{ad_block(request, "ADSENSE_SLOT_BEFORE_DOWNLOAD") or ad_block(request, "ADSENSE_SLOT_TOOL")}
<div id="job-result" aria-live="polite"></div>
<script>
const _form=document.getElementById('tool-form');_form.input.addEventListener('input',()=>{{_form.selected_source.value='';_form.selected_name.value='';document.getElementById('source-picker').innerHTML='';}});
_form.addEventListener('submit',async e=>{{e.preventDefault();
 const box=document.getElementById('job-result');box.innerHTML='<div class="notice">Submitting…</div>';
 const r=await fetch('/tools/api/use',{{method:'POST',body:new FormData(e.target),credentials:'same-origin'}});
 const raw=await r.text();let d=null;try{{d=JSON.parse(raw)}}catch(_e){{}}
 if(!d){{box.innerHTML='<div class="notice error"></div>';
  box.firstChild.textContent='Server error (HTTP '+r.status+'). Your download was not used. Try again in a few minutes.';return;}}
 if(!d.ok&&d.needs_selection&&d.videos&&d.videos.length){{
  const picker=document.getElementById('source-picker');
  picker.innerHTML='<div class="notice"><label>Choose one video from the folder<select id="source-select"></select></label><p class="small muted"></p></div>';
  const sel=picker.querySelector('select');const note=picker.querySelector('p');
  d.videos.forEach((v,i)=>{{const o=document.createElement('option');o.value=v.url;
   o.textContent=v.path+(v.size?' ('+(v.size/1073741824).toFixed(2)+' GB)':'');o.dataset.name=v.path;sel.appendChild(o);}});
  const apply=()=>{{e.target.selected_source.value=sel.value;
   e.target.selected_name.value=sel.options[sel.selectedIndex].dataset.name||'';
   note.textContent=d.message+' Selected: '+e.target.selected_name.value;}};
  sel.addEventListener('change',apply);apply();
  box.innerHTML='<div class="notice ok"></div>';box.firstChild.textContent=d.message;
  picker.scrollIntoView({{behavior:'smooth',block:'center'}});return;}}
 if(!d.ok){{box.innerHTML='<div class="notice error"></div>';box.firstChild.textContent=d.message||'Could not submit.';return;}}
 box.innerHTML='<div class="notice ok">Job queued on <b></b>. Trace ID: <code></code><br>Status: <span>queued</span></div>';
 box.querySelector('b').textContent=d.job.worker_label||d.job.worker||'worker';
 box.querySelector('code').textContent=d.job.trace_id;const status=box.querySelector('span');
 const timer=setInterval(async()=>{{const rr=await fetch('/tools/api/job/'+d.job.trace_id,{{credentials:'same-origin'}});
  const dd=await rr.json().catch(()=>null);if(!dd||!dd.ok)return;status.textContent=dd.job.status+((dd.job.progress||dd.job.progress_message)?' — '+(dd.job.progress||0)+'% '+(dd.job.progress_message||''):'');
  if(dd.job.status==='ready'){{clearInterval(timer);
   if(dd.job.needs_drive_link){{const p=document.createElement('p');
    p.innerHTML='<label>Your Google Drive folder link (required before download)<input type="url" placeholder="https://drive.google.com/drive/folders/…"></label>';
    const b=document.createElement('button');b.className='btn';b.textContent='Save Drive link';
    b.onclick=async()=>{{const fd=new FormData();fd.append('csrf','{_csrf(request)}');
     fd.append('drive_link',p.querySelector('input').value);
     const sr=await fetch('/tools/api/job/'+d.job.trace_id+'/drive',{{method:'POST',body:fd,credentials:'same-origin'}});
     const sd=await sr.json().catch(()=>null);
     if(sd&&sd.ok&&sd.job.download_url){{const a=document.createElement('a');a.className='btn';
      a.href=sd.job.download_url;a.textContent=sd.job.output_kind==='zip'?'Download clips (.zip)':'Download finished video';p.replaceChildren(a);}}
     else alert((sd&&sd.message)||'Paste a valid Google Drive folder link.');}};
    p.appendChild(b);box.appendChild(p);}}
   else{{const a=document.createElement('a');a.className='btn';
    a.href=dd.job.download_url;a.textContent=dd.job.output_kind==='zip'?'Download clips (.zip)':'Download finished video';
    box.appendChild(document.createElement('p')).appendChild(a);}}}}
  if(dd.job.status==='failed'){{clearInterval(timer);status.textContent=dd.job.message||'failed — credit refunded';}}}},5000);}});
</script>"""
    guide = "".join(f"<h2>{html.escape(h)}</h2><p>{html.escape(p)}</p>" for h, p in tool["guide"][:3])
    headline = ("LONG VIDEO IN, VIRAL CLIPS OUT" if slug == "auto-clip" else tool["name"].upper())
    sub = ("Upload a video or paste a YouTube / TikTok link. AI listens to it, picks the best moments, "
           "cuts them to the shape you choose and adds captions if you want."
           if slug == "auto-clip" else tool["tagline"])
    body = f"""<article><span class="pill">{tool['name']}</span><h1>{headline}</h1><p>{sub}</p>
{_capacity_html(email)}
{_workers_html()}
{action}</article>
<article><h2>How to get a better result</h2>{guide}
<p><a href="/guides/{slug}">Read the full {tool['name']} guide</a></p></article>"""
    return _page(request, tool["name"], body, tool["tagline"], allow_ads=True)


def _json_error(message: str, status: int = 400, code: str = "error", **extra) -> JSONResponse:
    return JSONResponse({"ok": False, "message": message, "code": code, **extra},
                        status_code=status)


async def api_source_inspect(request):
    """Check a pasted link fast; folders return the video list to choose from."""
    email = request.session.get("public_email", "")
    if not email:
        return _json_error("Sign in with Gmail first.", 401, "login_required")
    blocked = _blocked_json(request)
    if blocked:
        return blocked
    try:
        form = await request.form()
        if not _valid_csrf(request, form):
            return _json_error("Reload the page and try again.", 403, "csrf")
        if _rate_limited("inspect:" + email, 30, 600):
            return _json_error("Too many link checks. Please wait and try again.", 429, "rate_limit")
        result = await asyncio.to_thread(inspect_source, str(form.get("input", "")))
        return JSONResponse({"ok": True, "source": {
            "provider": result["provider"], "kind": result["kind"], "label": result["label"],
            "is_folder": result["is_folder"], "needs_selection": result["needs_selection"],
            "message": result["message"], "videos": result["videos"]}})
    except SourceError as exc:
        return _json_error(exc.message, exc.status, exc.code, videos=exc.videos)
    except Exception:
        traceback.print_exc()
        return _json_error("That link could not be checked right now. Try again, or paste a "
                           "direct MP4/MOV/WEBM file link.", 500, "inspect_failed")


async def api_use(request):
    """Queue a job and return immediately; downloading/cutting runs in workers."""
    email = request.session.get("public_email", "")
    if not email:
        return _json_error("Sign in with Gmail first.", 401, "login_required")
    form = {}
    try:
        form = await request.form()
        if not _valid_csrf(request, form):
            return _json_error("Reload the page and try again.", 403, "csrf")
        tool = str(form.get("tool", ""))
        selected = str(form.get("selected_source", "")).strip()
        input_text = selected or str(form.get("input", "")).strip()
        ip = _client_ip(request)
        blocked = _blocked_json(request)
        if blocked:
            return blocked
        if _rate_limited("use:" + email, 10, 600) or _rate_limited("use-ip:" + ip, 30, 600):
            await asyncio.to_thread(log_event, email, "RATE_LIMIT", tool, ip,
                                    request.session.get("public_device_hash", ""),
                                    None, None, "too many submissions")
            return _json_error("Too many submissions. Please wait and try again.", 429, "rate_limit")
        # Tamper checks: credits are never accepted from the browser.
        if any(k in form for k in ("credits", "credit", "remaining", "downloads",
                                   "ad_complete", "adsense")):
            await asyncio.to_thread(_lock_user, email, "tampered credit/ad fields")
            return _json_error("This account was locked for tampering. Contact the owner.",
                               403, "tamper")
        if form.get("rights") != "1" or not input_text or len(input_text) > 4000:
            return _json_error("Add your link and confirm you have the right to edit it.",
                               400, "missing_input")
        fingerprint = str(form.get("fingerprint", ""))[:200]
        device_hash = (_hash(fingerprint, "public-device") if fingerprint
                       else request.session.get("public_device_hash", ""))
        user = await asyncio.to_thread(
            lambda: _one("SELECT * FROM public_tool_users WHERE email=:e", {"e": email}))
        if user and not is_owner(email) and device_hash and user.get("device_hash") and \
                not hmac.compare_digest(device_hash, user["device_hash"]):
            await asyncio.to_thread(log_event, email, "DEVICE_MISMATCH", tool, ip, device_hash,
                                    None, None, "tool use from different fingerprint")
            return _json_error("Use the same device you first signed in with.", 403, "device")
        options = {k: str(form.get(k, "")) for k in _OPTION_KEYS.get(tool, ())}
        if selected:
            options["source_folder"] = str(form.get("input", "")).strip()[:1000]
            options["selected_source"] = selected[:1000]
            options["source_name"] = str(form.get("selected_name", "")).strip()[:300]
        drive_link = str(form.get("drive_link", "")).strip()
        if drive_link and not valid_drive_link(drive_link):
            return _json_error("Paste a valid Google Drive folder link.", 400, "drive_link")
        ok, message, job = await asyncio.to_thread(
            reserve_job, email, tool, input_text, ip, device_hash, options, drive_link)
        if not ok:
            code = 429 if message == WAITLIST_MESSAGE else 403
            return _json_error(message, code, "waitlist" if code == 429 else "blocked",
                               waitlist=code == 429, capacity=capacity_state(email))
        source = job.get("source") or {}

        def _extra(fn, fallback):
            # The job is already queued; status extras must never turn that
            # success into a "could not queue" error.
            try:
                return fn()
            except Exception:
                return fallback

        return JSONResponse({
            "ok": True,
            "message": "Queued. Downloading and cutting run in the background workers.",
            "job": {"trace_id": job["trace_id"], "tool": tool, "status": "queued",
                    "worker": job["worker"],
                    "worker_label": WORKER_LABELS.get(job["worker"], job["worker"]),
                    "source_provider": source.get("provider", ""),
                    "source_label": source.get("label", "")},
            "usage": _extra(lambda: usage(email), {}),
            "capacity": _extra(lambda: capacity_state(email), {}),
            "workers": _extra(worker_status, [])})
    except SourceError as exc:
        return _json_error(exc.message, exc.status, exc.code,
                           needs_selection=exc.code == "needs_selection", videos=exc.videos)
    except Exception as exc:
        traceback.print_exc()
        log_event(email, "QUEUE_FAILED", str(form.get("tool", "")),
                  result=f"{type(exc).__name__}: {str(exc)[:180]}")
        return _json_error("The server could not queue that job. Your download was not used; "
                           f"try again in a few minutes. ({type(exc).__name__})",
                           500, "queue_failed")


def _lock_user(email: str, reason: str) -> None:
    if is_owner(email):
        log_event(email, "OWNER_TAMPER_IGNORED", result=reason)
        return
    _exec("UPDATE public_tool_users SET locked=1, lock_reason=:r WHERE email=:e", {"r": reason[:240], "e": email})
    log_event(email, "BYPASS_LOCK", result=reason)


async def api_job(request):
    blocked = _blocked_json(request)
    if blocked:
        return blocked
    email = request.session.get("public_email", "")
    if not email:
        return JSONResponse({"ok": False, "message": "Sign in first."}, status_code=401)
    job = await asyncio.to_thread(job_status, request.path_params["trace"], email)
    if not job:
        return JSONResponse({"ok": False, "message": "Job not found."}, status_code=404)
    return JSONResponse({"ok": True, "job": job, "usage": usage(email)})


async def api_job_drive(request):
    blocked = _blocked_json(request)
    if blocked:
        return blocked
    email = request.session.get("public_email", "")
    if not email:
        return JSONResponse({"ok": False, "message": "Sign in first."}, status_code=401)
    form = await request.form()
    if not _valid_csrf(request, form):
        return JSONResponse({"ok": False, "message": "Reload the page and try again."}, status_code=403)
    link = str(form.get("drive_link", "")).strip()[:500]
    if not valid_drive_link(link):
        return JSONResponse({"ok": False, "message": "Paste a valid Google Drive folder link."}, status_code=400)
    trace = request.path_params["trace"]
    job = await asyncio.to_thread(job_status, trace, email)
    if not job:
        return JSONResponse({"ok": False, "message": "Job not found."}, status_code=404)
    _exec("UPDATE public_tool_jobs SET drive_link=:d WHERE trace_id=:t AND email=:e",
          {"d": link, "t": trace, "e": email})
    _exec("UPDATE public_tool_users SET drive_link=:d WHERE email=:e", {"d": link, "e": email})
    await asyncio.to_thread(log_event, email, "DRIVE_LINK", job["tool"], _client_ip(request),
                            request.session.get("public_device_hash", ""), None, None, link, trace)
    job = await asyncio.to_thread(job_status, trace, email)
    return JSONResponse({"ok": True, "job": job})


async def api_workers(request):
    return JSONResponse({"ok": True, "workers": worker_status(),
                         "capacity": capacity_state(request.session.get("public_email", ""))})


async def api_worker_heartbeat(request):
    token = _env("PUBLIC_TOOLS_WORKER_TOKEN")
    supplied = request.headers.get("x-worker-token", "")
    if not token or not hmac.compare_digest(supplied, token):
        return JSONResponse({"ok": False, "message": "Worker token required."}, status_code=403)
    try:
        data = await request.json()
    except Exception:
        data = {}
    worker = str(data.get("worker", "")).lower()
    if worker not in WORKERS:
        return JSONResponse({"ok": False, "message": "Unknown worker."}, status_code=400)
    _exec("""INSERT INTO public_tool_workers(worker,slots,busy,note,seen_at) VALUES (:w,:s,:b,:n,:now)
             ON CONFLICT(worker) DO UPDATE SET slots=:s, busy=:b, note=:n, seen_at=:now""",
          {"w": worker, "s": int(data.get("slots") or 0), "b": int(data.get("busy") or 0),
           "n": _clean(data.get("note"), 160), "now": _iso()})
    return JSONResponse({"ok": True, "workers": worker_status()})


async def download(request):
    blocked = _blocked(request)
    if blocked:
        return blocked
    email = request.session.get("public_email", "")
    trace = _verify_download_token(request.path_params["token"], email) if email else ""
    if not trace:
        return _page(request, "Download expired", "<article><h1>Download link expired</h1><p>Return to the tool page and check the job again.</p></article>", status=403)
    job = await asyncio.to_thread(job_status, trace, email)
    candidates = [_output_dir() / f"{trace}.mp4", _output_dir() / f"{trace}.zip"]
    path = next((item for item in candidates if item.exists()), candidates[0])
    if job and job.get("needs_drive_link"):
        return _page(request, "Drive link needed", "<article><h1>Add your Google Drive folder link first</h1><p>Return to the tool page, paste your Drive folder link, then download.</p></article>", status=403)
    if not job or job["status"] != "ready" or not path.exists():
        return _page(request, "Not ready", "<article><h1>Video is not ready yet</h1><p>Check the job status again shortly.</p></article>", status=404)
    if not job.get("downloaded_at"):
        _exec("UPDATE public_tool_jobs SET downloaded_at=:now WHERE trace_id=:t", {"now": _iso(), "t": trace})
        _exec("UPDATE public_tool_usage SET downloaded=downloaded+1 WHERE email=:e AND day=:d",
              {"e": email, "d": job["day"]})
    await asyncio.to_thread(log_event, email, "DOWNLOAD", job["tool"], _client_ip(request),
                            request.session.get("public_device_hash", ""), job["credit_before"],
                            job["credit_after"], "signed download", trace)
    is_zip = path.suffix == ".zip"
    return FileResponse(path, filename=f"devinity-{job['tool']}-{trace}{path.suffix}",
                        media_type="application/zip" if is_zip else "video/mp4",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


# ---------- Owner-only admin / logger ----------

def _is_admin(request) -> bool:
    return request.session.get("auth") is True or is_owner(request.session.get("public_email", ""))


async def admin_page(request):
    if not _is_admin(request):
        return _page(request, "Owner only", "<article><h1>Owner only</h1><p>Sign in as the owner to view public-tool users and logs.</p></article>", status=403)
    q = request.query_params.get("q", "").strip().lower()
    users = _rows("""SELECT u.*, COALESCE(us.reserved,0) reserved, COALESCE(us.downloaded,0) downloaded
                     FROM public_tool_users u LEFT JOIN public_tool_usage us
                     ON us.email=u.email AND us.day=:day
                     WHERE (:q='' OR lower(u.email) LIKE :like) ORDER BY u.last_login_at DESC LIMIT 200""",
                  {"day": _today(), "q": q, "like": f"%{q}%"})
    events = _rows("SELECT * FROM public_tool_events ORDER BY ts DESC LIMIT 100")
    bans = _rows("SELECT * FROM public_tool_bans WHERE active=1 ORDER BY created_at DESC LIMIT 200")
    messages = _rows("SELECT * FROM public_tool_messages ORDER BY ts DESC LIMIT 50")
    rows = []
    for u in users:
        locked = int(u.get("locked") or 0)
        rows.append(f"""<tr><td>{html.escape(u['email'])}<br><span class="small muted">{html.escape(u.get('name') or '')}</span></td>
<td>{u['reserved']} reserved<br>{u['downloaded']} downloaded</td>
<td>{html.escape(u.get('ip_address') or '')}<br><span class="small muted">device {(u.get('device_hash') or '')[:12]}<br>{html.escape(hardware_summary(u.get('hardware_json') or '{}'))}</span></td>
<td>{'Locked: ' + html.escape(u.get('lock_reason') or '') if locked else 'Active'}<br><span class="small muted">{html.escape(u.get('last_login_at') or '')}</span></td>
<td><div class="actions">
<form method="post" action="/tools/admin/action"><input type="hidden" name="csrf" value="{_csrf(request)}">
<input type="hidden" name="email" value="{html.escape(u['email'])}">
<button class="btn secondary" name="action" value="{'unlock' if locked else 'lock'}">{'Unlock' if locked else 'Lock'}</button></form>
<form method="post" action="/tools/admin/action"><input type="hidden" name="csrf" value="{_csrf(request)}">
<input type="hidden" name="email" value="{html.escape(u['email'])}">
<button class="btn secondary" name="action" value="reset">Reset today</button></form>
<form method="post" action="/tools/admin/action"><input type="hidden" name="csrf" value="{_csrf(request)}">
<input type="hidden" name="email" value="{html.escape(u['email'])}">
<button class="btn secondary" name="action" value="reset-device">Reset device</button></form>
</div></td></tr>""")
    event_rows = "".join(
        f"<tr><td>{html.escape(e['ts'])}</td><td>{html.escape(e['email'])}</td><td>{html.escape(e['event'])}</td>"
        f"<td>{html.escape(e['tool'])}</td><td>{html.escape(e['result'])}<br><span class='small muted'>IP {html.escape(e.get('ip_address') or '')} · {html.escape(hardware_summary(e.get('hardware_json') or '{}')) if e.get('hardware_json') not in ('', '{}', None) else ''}</span></td><td>{html.escape(e['trace_id'])}</td></tr>"
        for e in events)
    ban_rows = "".join(
        f"<tr><td>{html.escape(b['kind'])}</td><td>{html.escape((b['value'] or '')[:64])}</td>"
        f"<td>{html.escape(b.get('email') or '')}<br><span class='small muted'>bound: {html.escape(b.get('bound_email') or '')}</span></td>"
        f"<td>{html.escape(b.get('reason') or '')}<br><span class='small muted'>{html.escape(b.get('created_at') or '')}<br>{html.escape(hardware_summary(b.get('hardware_json') or '{}'))}</span></td>"
        f"<td><form method='post' action='/tools/admin/action'><input type='hidden' name='csrf' value='{_csrf(request)}'>"
        f"<input type='hidden' name='ban_key' value='{html.escape(b['ban_key'])}'>"
        f"<button class='btn secondary' name='action' value='unban'>Unban</button></form></td></tr>"
        for b in bans)
    message_rows = "".join(
        f"<tr><td>{html.escape(m['ts'])}</td><td>{html.escape(m['email'])}</td><td>{html.escape(m['subject'])}</td>"
        f"<td>{html.escape(m['message'][:500])}</td></tr>" for m in messages)
    config = {
        "Google OAuth": bool(_google_client()[0] and _google_client()[1]),
        "Owner emails": bool(owner_emails()),
        "AdSense publisher": bool(_adsense_publisher()),
        "Drive webhook/folder": bool(_env("PUBLIC_TOOLS_DRIVE_WEBHOOK_URL") or _env("PUBLIC_TOOLS_DRIVE_OWNER_USER")),
        "Drive logs folder": bool(_env("PUBLIC_TOOLS_LOG_DRIVE_FOLDER_ID") or OWNER_LOG_DRIVE_FOLDER_ID),
        "Worker heartbeat token": bool(_env("PUBLIC_TOOLS_WORKER_TOKEN")),
        "Site state": site_state(),
    }
    config_rows = "".join(f"<li>{html.escape(k)}: <strong>{'configured' if v else 'not configured'}</strong></li>"
                          for k, v in config.items())
    body = f"""<h1>Public Tools Admin</h1><p class="muted">Owner-only. Public users cannot see this page, the txt logger, device data or other users.</p>
{_workers_html()}
<p class="muted">Capacity: {capacity_state()['active']} active / {CAPACITY_MAX} max
(notice from {CAPACITY_SOFT}). Owner Drive folder:
<a href="https://drive.google.com/drive/folders/{html.escape(_env('PUBLIC_TOOLS_DRIVE_FOLDER_ID') or OWNER_DRIVE_FOLDER_ID)}">open outputs folder</a> ·
Owner logs folder: <a href="https://drive.google.com/drive/folders/{html.escape(_env('PUBLIC_TOOLS_LOG_DRIVE_FOLDER_ID') or OWNER_LOG_DRIVE_FOLDER_ID)}">open logs folder</a></p>
<section class="card"><h2>Website maintenance</h2>
<p class="muted">Temporarily block public tool pages (Auto Clip, Studio Link, Auto Edit)
while keeping this admin dashboard available. Maintenance shows the animated MAINTENANCE page;
Disable site shows SITE CAN'T BE REACHED. Owner always keeps access.</p>
<p><span class="status-pill {site_state()}"><span class="dot"></span>{'Website live' if site_state() == 'live' else ('Maintenance ON' if site_state() == 'maintenance' else 'Site disabled')}</span></p>
<div class="state-actions">
<form method="post" action="/tools/admin/action"><input type="hidden" name="csrf" value="{_csrf(request)}">
<button class="btn warn anim" name="action" value="maintenance-on">⚙️ Enable maintenance</button></form>
<form method="post" action="/tools/admin/action"><input type="hidden" name="csrf" value="{_csrf(request)}">
<button class="btn danger anim" name="action" value="disable-site">🚫 Disable site</button></form>
<form method="post" action="/tools/admin/action"><input type="hidden" name="csrf" value="{_csrf(request)}">
<button class="btn live anim" name="action" value="site-live">✅ Bring site live</button></form>
</div></section>
<section class="card"><h2>Configuration status</h2><ul>{config_rows}</ul>
<p><a class="btn secondary" href="/tools/admin/log.txt">Download today's txt log</a></p></section>
<form method="get" action="/tools/admin"><label>Search Gmail</label>
<input name="q" value="{html.escape(q)}" placeholder="name@gmail.com"><p><button class="btn" type="submit">Search</button></p></form>
<h2>Users today ({_today()})</h2><div style="overflow:auto"><table><thead><tr><th>Gmail</th><th>Credits</th><th>IP/device</th><th>Status</th><th>Actions</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan="5">No public users yet.</td></tr>'}</tbody></table></div>
<h2>Active hardware / IP bans</h2><div style="overflow:auto"><table><thead><tr><th>Kind</th><th>Value</th><th>Attempted / bound Gmail</th><th>Reason</th><th>Action</th></tr></thead>
<tbody>{ban_rows or '<tr><td colspan="5">No active bans.</td></tr>'}</tbody></table></div>
<h2>Recent events</h2><div style="overflow:auto"><table><thead><tr><th>Time</th><th>Gmail</th><th>Event</th><th>Tool</th><th>Result</th><th>Trace</th></tr></thead>
<tbody>{event_rows or '<tr><td colspan="6">No events yet.</td></tr>'}</tbody></table></div>
<h2>Contact messages</h2><div style="overflow:auto"><table><thead><tr><th>Time</th><th>Email</th><th>Subject</th><th>Message</th></tr></thead>
<tbody>{message_rows or '<tr><td colspan="4">No messages yet.</td></tr>'}</tbody></table></div>"""
    return _page(request, "Public Tools Admin", body)


async def admin_action(request):
    if not _is_admin(request):
        return PlainTextResponse("Owner only", status_code=403)
    form = await request.form()
    if not _valid_csrf(request, form):
        return PlainTextResponse("Bad CSRF token", status_code=403)
    action, email = str(form.get("action", "")), str(form.get("email", "")).lower()
    ban_key = str(form.get("ban_key", ""))
    actor = request.session.get("public_email", "admin")
    if action in ("maintenance", "maintenance-on", "maintenance-off", "disable-site", "site-live"):
        target = {"maintenance-on": "maintenance", "disable-site": "disabled",
                  "maintenance-off": "live", "site-live": "live"}.get(action)
        if target is None:  # legacy toggle
            target = "live" if site_state() == "maintenance" else "maintenance"
        try:
            set_site_state(target, actor)
        except Exception:
            return PlainTextResponse("Site state setting needs the website database.", status_code=503)
    elif action == "unban" and ban_key:
        # Unbanning one key clears the whole hardware+cookie+IP set for that attempt.
        ban = _one("SELECT * FROM public_tool_bans WHERE ban_key=:k", {"k": ban_key}) or {}
        cleared = clear_bans_for_user(ban.get("bound_email") or ban.get("email") or "", actor)
        if not cleared:
            _exec("UPDATE public_tool_bans SET active=0, unbanned_at=:now, unbanned_by=:actor WHERE ban_key=:k",
                  {"now": _iso(), "actor": actor, "k": ban_key})
        if ban.get("bound_email"):
            _exec("UPDATE public_tool_users SET locked=0, lock_reason='', mismatch_count=0 WHERE email=:e",
                  {"e": ban["bound_email"]})
        log_event(ban.get("email") or actor, "OWNER_UNBAN", result=f"by {actor}; key={ban_key[:80]}")
    elif email:
        if action == "lock":
            _exec("UPDATE public_tool_users SET locked=1, lock_reason='owner lock' WHERE email=:e", {"e": email})
            log_event(email, "OWNER_LOCK", result=f"by {actor}")
        elif action == "unlock":
            _exec("UPDATE public_tool_users SET locked=0, lock_reason='', mismatch_count=0 WHERE email=:e", {"e": email})
            clear_bans_for_user(email, actor)
            log_event(email, "OWNER_UNLOCK", result=f"by {actor}; hardware/IP bans cleared")
        elif action == "reset":
            _exec("DELETE FROM public_tool_usage WHERE email=:e AND day=:d", {"e": email, "d": _today()})
            log_event(email, "OWNER_RESET_CREDITS", result=f"by {actor}")
        elif action == "reset-device":
            clear_bans_for_user(email, actor)
            _exec("""UPDATE public_tool_users SET device_hash='', cookie_hash='', mismatch_count=0,
                     locked=0, lock_reason='' WHERE email=:e""", {"e": email})
            log_event(email, "OWNER_RESET_DEVICE", result=f"by {actor}; hardware/IP bans cleared")
    return RedirectResponse("/tools/admin", status_code=303)


async def admin_log(request):
    if not _is_admin(request):
        return PlainTextResponse("Owner only", status_code=403)
    date = request.query_params.get("date", _today())
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        return PlainTextResponse("Bad date", status_code=400)
    path = _log_dir() / f"{date}.txt"
    if not path.exists():
        return PlainTextResponse("No log for that date yet.\n", status_code=404)
    return FileResponse(path, filename=f"public-tools-{date}.txt", media_type="text/plain",
                        headers={"Cache-Control": "no-store"})


def routes() -> list[Route]:
    return [
        Route("/tools", tools_home),
        Route("/tools/login", login_page),
        Route("/tools/auth/start", auth_start, methods=["POST"]),
        Route("/tools/auth/google/callback", auth_callback),
        Route("/tools/logout", logout, methods=["POST"]),
        Route("/tools/admin", admin_page),
        Route("/tools/admin/action", admin_action, methods=["POST"]),
        Route("/tools/admin/log.txt", admin_log),
        Route("/tools/api/use", api_use, methods=["POST"]),
        Route("/tools/api/source/inspect", api_source_inspect, methods=["POST"]),
        Route("/tools/api/workers", api_workers),
        Route("/tools/api/worker/heartbeat", api_worker_heartbeat, methods=["POST"]),
        Route("/tools/api/job/{trace}", api_job),
        Route("/tools/api/job/{trace}/drive", api_job_drive, methods=["POST"]),
        Route("/tools/download/{token}", download),
        Route("/tools/{slug}", tool_page),
        Route("/about", about_page),
        Route("/contact", contact_page),
        Route("/contact", contact_submit, methods=["POST"]),
        Route("/guides", guides_home),
        Route("/guides/{slug}", guide_page),
        Route("/privacy", privacy_page),
        Route("/terms", terms_page),
        Route("/ads.txt", ads_txt),
        Route("/robots.txt", robots_txt),
        Route("/.well-known/discord", discord_well_known),
        Route("/sitemap.xml", sitemap_xml),
    ]
