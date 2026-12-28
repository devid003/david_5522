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
            _ENGINE = create_engine(url, pool_pre_ping=True,
                                    connect_args={"check_same_thread": False} if url.startswith("sqlite") else {})
        else:
            import db  # existing website database; public tables are separate
            _ENGINE = db.engine
        _init_db(_ENGINE)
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
        """CREATE TABLE IF NOT EXISTS public_tool_workers (
            worker TEXT PRIMARY KEY, slots INTEGER DEFAULT 0, busy INTEGER DEFAULT 0,
            note TEXT DEFAULT '', seen_at TEXT NOT NULL)""",
    ]
    with engine.begin() as c:
        for stmt in stmts:
            c.execute(text(stmt))
        # Additive migrations for databases created by earlier versions.
        for table, column, ddl in (
            ("public_tool_users", "drive_link", "TEXT DEFAULT ''"),
            ("public_tool_jobs", "options_json", "TEXT DEFAULT '{}'"),
            ("public_tool_jobs", "drive_link", "TEXT DEFAULT ''"),
            ("public_tool_jobs", "worker", "TEXT DEFAULT ''"),
            ("public_tool_users", "hardware_json", "TEXT DEFAULT '{}'"),
            ("public_tool_events", "hardware_json", "TEXT DEFAULT '{}'"),
            ("public_tool_bans", "hardware_json", "TEXT DEFAULT '{}'"),
        ):
            try:
                c.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
            except Exception:
                pass  # column already exists


def _rows(sql: str, params: dict | None = None) -> list[dict]:
    with _engine().connect() as c:
        return [dict(r) for r in c.execute(text(sql), params or {}).mappings().all()]


def _one(sql: str, params: dict | None = None) -> dict | None:
    rows = _rows(sql, params)
    return rows[0] if rows else None


def _exec(sql: str, params: dict | None = None) -> None:
    with _engine().begin() as c:
        c.execute(text(sql), params or {})


def _log_dir() -> Path:
    p = Path(_env("PUBLIC_TOOLS_LOG_DIR", "data/public-tools-logs"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _queue_dir() -> Path:
    p = Path(_env("PUBLIC_TOOLS_QUEUE_DIR", "data/public-tools-queue"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _output_dir() -> Path:
    p = Path(_env("PUBLIC_TOOLS_OUTPUT_DIR", "data/public-tools-output"))
    p.mkdir(parents=True, exist_ok=True)
    return p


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
    """Owner-only DB + txt logger with a hash chain. Ad status is never a gate."""
    trace_id = trace_id or secrets.token_hex(8)
    ts = _iso()
    with _LOCK:
        path = _log_dir() / f"{_today()}.txt"
        prev = ""
        if path.exists() and path.stat().st_size:
            with path.open("rb") as f:
                f.seek(max(0, path.stat().st_size - 8192))
                tail = f.read().decode("utf-8", "ignore").strip().splitlines()
                if tail:
                    prev = tail[-1].rsplit("|", 1)[-1].strip()
        hw = clean_hardware_info(hardware) if hardware else {}
        fields = [ts, _clean(email, 160), _clean(event, 40), _clean(tool, 40), _clean(ip, 64),
                  (device_hash or "")[:16], "" if credit_before is None else str(credit_before),
                  "" if credit_after is None else str(credit_after), "not_applicable",
                  _clean(result, 240), _clean(hardware_summary(hw) if hw else "", 700), trace_id, prev]
        line_hash = hashlib.sha256("|".join(fields).encode()).hexdigest()
        line = "|".join(fields + [line_hash]) + "\n"
        with path.open("a", encoding="utf-8") as f:
            f.write(line)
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
    _drive_hook({"type": "event", "ts": ts, "email": email, "event": event, "tool": tool,
                 "ip": ip, "device_hash": device_hash, "hardware": clean_hardware_info(hardware) if hardware else {},
                 "hardware_summary": hardware_summary(hardware) if hardware else "",
                 "result": result, "trace_id": trace_id})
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
                   WHERE day=:d AND status IN ('queued','ready') AND downloaded_at=''{excl}""", params) or {}
    return int(row.get("n") or 0)


def capacity_state(email: str = "") -> dict:
    active = active_users()
    already = bool(email) and bool(_one(
        "SELECT 1 AS x FROM public_tool_jobs WHERE email=:e AND day=:d AND status IN ('queued','ready') LIMIT 1",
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


_OPTION_KEYS = {
    "auto-clip": ("purpose", "clips", "length", "quality", "language", "ratio", "fit",
                  "captions", "caption_style", "caption_color", "prompt"),
    "studio-link": ("format", "duration", "camera", "captions", "voice", "prompt"),
    "auto-edit": ("style", "ratio", "length", "captions", "music", "prompt"),
}


def clean_options(tool: str, raw: dict | None) -> dict:
    raw = raw or {}
    return {k: _clean(raw.get(k), 300) for k in _OPTION_KEYS.get(tool, ()) if _clean(raw.get(k), 300)}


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
    day = _today()
    trace = secrets.token_hex(10)
    options = clean_options(tool, options)
    drive_link = drive_link.strip()[:500] if valid_drive_link(drive_link) else ""
    worker = assign_worker(tool, trace)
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
           "options": options, "drive_link": drive_link, "worker": worker,
           "owner_drive_folder_id": _env("PUBLIC_TOOLS_DRIVE_FOLDER_ID") or OWNER_DRIVE_FOLDER_ID,
           "status": "queued", "day": day, "credit_before": before, "credit_after": after,
           "created_at": _iso(), "output_path": str(_output_dir() / f"{trace}.mp4")}
    tmp = _queue_dir() / f".{trace}.tmp"
    tmp.write_text(json.dumps(job, indent=2), encoding="utf-8")
    tmp.replace(_queue_dir() / f"{trace}.json")
    log_event(email, "PROCESS_START", tool, ip, device_hash, before, after, "queued", trace)
    return True, "", job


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
:root{color-scheme:dark;--bg:#070812;--card:rgba(20,22,44,.72);--line:rgba(150,140,255,.28);--text:#f4f2ff;--muted:#b9b4d9;--accent:#8b7cff;--accent2:#22d3ee;--good:#39d98a;--bad:#ff7b7b}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;color:var(--text);font:16px/1.65 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);overflow-x:hidden}
body:before{content:"";position:fixed;inset:-4%;z-index:-2;pointer-events:none;background:linear-gradient(180deg,rgba(5,6,20,.62),rgba(5,6,20,.78) 55%,rgba(5,6,20,.90)),url('data:image/webp;base64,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') center/cover no-repeat;animation:bgDrift 28s ease-in-out infinite alternate}
body:after{content:"";position:fixed;inset:-40%;z-index:-1;pointer-events:none;background:conic-gradient(from 0deg at 50% 50%,transparent,rgba(139,124,255,.08),transparent,rgba(34,211,238,.07),transparent);animation:spinSlow 36s linear infinite}
@keyframes bgDrift{from{transform:scale(1.02) translateY(0)}to{transform:scale(1.10) translateY(-1.5%)}}
@keyframes spinSlow{to{transform:rotate(360deg)}}@keyframes floaty{0%,100%{transform:translateY(0)}50%{transform:translateY(-9px)}}
@keyframes rise{from{opacity:0;transform:translateY(22px)}to{opacity:1;transform:none}}@keyframes shine{to{background-position:200% center}}
@keyframes pulseDot{0%,100%{box-shadow:0 0 0 0 rgba(57,217,138,.55)}50%{box-shadow:0 0 0 8px rgba(57,217,138,0)}}
a{color:#c4b5fd}.wrap{position:relative;max-width:1080px;margin:0 auto;padding:24px 20px 56px}
header{display:flex;gap:18px;align-items:center;justify-content:space-between;flex-wrap:wrap;padding:10px 0 24px;animation:rise .6s ease both}
.brand{font-weight:950;font-size:23px;color:var(--text);text-decoration:none;letter-spacing:-.02em}.brand span{background:linear-gradient(90deg,var(--accent),var(--accent2),#f472b6,var(--accent));background-size:200% auto;-webkit-background-clip:text;background-clip:text;color:transparent;animation:shine 5s linear infinite}
nav{display:flex;gap:16px;flex-wrap:wrap;align-items:center}nav a{color:var(--muted);text-decoration:none;font-weight:700;transition:.25s}nav a:hover{color:#fff;transform:translateY(-1px)}
.hero{padding:44px 0 24px;animation:rise .75s .05s ease both}.hero h1{font-size:clamp(40px,6.5vw,68px);line-height:1.02;margin:16px 0;letter-spacing:-.035em}
.hero h1 em{font-style:normal;background:linear-gradient(90deg,#a78bfa,#22d3ee,#f472b6,#a78bfa);background-size:200% auto;-webkit-background-clip:text;background-clip:text;color:transparent;animation:shine 6s linear infinite}
.hero p{max-width:780px;color:var(--muted);font-size:19px}.badges{display:flex;gap:10px;flex-wrap:wrap}.live-dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:var(--good);margin-right:7px;animation:pulseDot 1.8s infinite}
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
label{display:block;font-weight:750;margin:18px 0 7px}input,textarea,select{width:100%;background:rgba(8,10,24,.72);color:var(--text);border:1px solid var(--line);border-radius:13px;padding:13px;font:inherit;transition:.25s}input:focus,textarea:focus,select:focus{outline:none;border-color:var(--accent2);box-shadow:0 0 0 4px rgba(34,211,238,.16)}
textarea{min-height:130px}.check{display:flex;gap:10px;align-items:flex-start;font-weight:550}.check input{width:auto;margin-top:6px}
.notice{border:1px solid var(--line);background:rgba(16,18,40,.78);border-radius:15px;padding:16px;margin:18px 0}.error{border-color:#7a3440;color:#ffd7dc}.ok{border-color:#27634a;color:#d8ffe9}
.ad-slot{margin:48px auto;max-width:820px;min-height:120px;border:1px solid var(--line);border-radius:16px;padding:12px;background:rgba(10,12,28,.72);text-align:center}
.ad-label{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);margin-bottom:8px}
footer{border-top:1px solid var(--line);margin-top:54px;padding-top:24px;color:var(--muted);display:flex;gap:18px;flex-wrap:wrap}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{border-bottom:1px solid var(--line);padding:10px;text-align:left;vertical-align:top;overflow-wrap:anywhere}
.small{font-size:13px}.actions{display:flex;gap:8px;flex-wrap:wrap}.actions form{margin:0}.actions button{padding:8px 11px}
@media(max-width:620px){.wrap{padding:18px 15px 44px}header{align-items:flex-start}nav{gap:11px}.hero{padding-top:28px}}
.capacity{border:1px solid rgba(250,204,21,.5);background:linear-gradient(120deg,rgba(250,204,21,.14),rgba(236,72,153,.10));border-radius:18px;padding:16px 20px;margin:20px 0;animation:rise .7s ease both}
.workers{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0}.worker{border:1px solid var(--line);border-radius:14px;padding:10px 14px;background:rgba(10,12,28,.66);font-size:14px}
.worker b{color:#fff}.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#64748b;margin-right:7px}.dot.on{background:var(--good);animation:pulseDot 1.8s infinite}
.chips{display:flex;gap:9px;flex-wrap:wrap;margin:8px 0 4px}.chips label{margin:0}.chips input{position:absolute;opacity:0;pointer-events:none}
.chips span{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:8px 15px;cursor:pointer;font-weight:750;color:var(--muted);transition:.25s}
.chips input:checked+span{background:linear-gradient(90deg,#ec4899,#8b7cff);color:#fff;border-color:transparent;box-shadow:0 8px 24px rgba(236,72,153,.35)}
.form-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:0 16px}
.step{border:1px solid var(--line);border-radius:18px;padding:18px 20px;margin:16px 0;background:rgba(10,12,28,.55)}
.step h3{margin:0 0 8px}.popup-back{position:fixed;inset:0;background:rgba(3,4,12,.78);backdrop-filter:blur(6px);display:grid;place-items:center;z-index:50;padding:20px}
.popup{max-width:480px;width:100%;text-align:center;background:linear-gradient(160deg,rgba(255,255,255,.10),rgba(255,255,255,.03)),var(--card);border:1px solid rgba(250,204,21,.55);border-radius:24px;padding:34px 28px;animation:rise .5s cubic-bezier(.2,.9,.3,1.4) both;box-shadow:0 30px 80px rgba(0,0,0,.55)}
.popup h2{font-size:30px;margin:10px 0;letter-spacing:-.02em}.popup .big{font-size:46px;animation:floaty 3s ease-in-out infinite}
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


def _maintenance() -> bool:
    if _env("PUBLIC_TOOLS_MAINTENANCE") == "1":
        return True
    try:
        import db
        return db.get_setting("public_tools_maintenance", "0") == "1"
    except Exception:
        return False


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
    output = _output_dir() / f"{trace}.mp4"
    failed = _output_dir() / f"{trace}.failed.txt"
    if output.exists() and output.stat().st_size:
        if job["status"] != "ready":
            _exec("UPDATE public_tool_jobs SET status='ready' WHERE trace_id=:t", {"t": trace})
            log_event(email, "PROCESS_DONE", job["tool"], result="ready", trace_id=trace)
            _drive_hook({"type": "output", "email": email, "tool": job["tool"],
                         "trace_id": trace, "path": str(output)})
        job["status"] = "ready"
        # The user's own Drive folder link is required before download so the
        # owner can trace abuse without filling the website database. Owner exempt.
        job["needs_drive_link"] = not (job.get("drive_link") or is_owner(email))
        if not job["needs_drive_link"]:
            job["download_url"] = "/tools/download/" + _download_token(trace, email)
    elif failed.exists() and not int(job.get("refunded") or 0):
        with _LOCK:
            _exec("UPDATE public_tool_jobs SET status='failed', refunded=1 WHERE trace_id=:t", {"t": trace})
            _exec("""UPDATE public_tool_usage SET reserved=CASE WHEN reserved>0 THEN reserved-1 ELSE 0 END
                     WHERE email=:e AND day=:d""", {"e": email, "d": job["day"]})
        job["status"] = "failed"
        log_event(email, "PROCESS_FAILED", job["tool"], result="credit refunded", trace_id=trace)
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
<label for="input">Paste link (YouTube / TikTok / public HTTPS video you own)</label>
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
<label for="input">Paste a public HTTPS source URL you own or have permission to edit</label>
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
    email = request.session.get("public_email", "")
    use = usage(email) if email else None
    maint = _maintenance() and not (request.session.get("auth") is True or is_owner(email))
    if not email:
        action = '<p><a class="btn" href="/tools/login">Sign in with Gmail to use this tool</a></p>'
    elif maint:
        action = '<div class="notice">Public tool processing is paused for maintenance. Guides remain available.</div>'
    else:
        action = f"""<div class="notice">Downloads remaining today: <strong>{use['remaining']} of {use['limit']}</strong>.
        Submitting reserves one download. The limit resets at midnight Asia/Manila.</div>
{ad_block(request, "ADSENSE_SLOT_BEFORE_PASTE") or ad_block(request, "ADSENSE_SLOT_TOOL")}
<form id="tool-form" method="post" action="/tools/api/use">
<input type="hidden" name="csrf" value="{_csrf(request)}">
<input type="hidden" name="tool" value="{slug}">
<input type="hidden" name="fingerprint" value="">
{_tool_fields(slug)}
<label class="check"><input type="checkbox" name="rights" value="1" required>
<span>I own this material or have permission to edit it, and it is not private, paywalled or DRM-protected.</span></label>
<p><button class="btn" type="submit">{'Make clips' if slug == 'auto-clip' else 'Submit ' + tool['name'] + ' job'}</button></p></form>
{ad_block(request, "ADSENSE_SLOT_BEFORE_DOWNLOAD") or ad_block(request, "ADSENSE_SLOT_TOOL")}
<div id="job-result" aria-live="polite"></div>
<script>
document.getElementById('tool-form').addEventListener('submit',async e=>{{e.preventDefault();
 const box=document.getElementById('job-result');box.innerHTML='<div class="notice">Submitting…</div>';
 const r=await fetch('/tools/api/use',{{method:'POST',body:new FormData(e.target),credentials:'same-origin'}});
 const d=await r.json().catch(()=>({{ok:false,message:'Unexpected response.'}}));
 if(!d.ok){{box.innerHTML='<div class="notice error"></div>';box.firstChild.textContent=d.message||'Could not submit.';return;}}
 box.innerHTML='<div class="notice ok">Job queued on <b></b>. Trace ID: <code></code><br>Status: <span>queued</span></div>';
 box.querySelector('b').textContent=d.job.worker_label||d.job.worker||'worker';
 box.querySelector('code').textContent=d.job.trace_id;const status=box.querySelector('span');
 const timer=setInterval(async()=>{{const rr=await fetch('/tools/api/job/'+d.job.trace_id,{{credentials:'same-origin'}});
  const dd=await rr.json().catch(()=>null);if(!dd||!dd.ok)return;status.textContent=dd.job.status;
  if(dd.job.status==='ready'){{clearInterval(timer);
   if(dd.job.needs_drive_link){{const p=document.createElement('p');
    p.innerHTML='<label>Your Google Drive folder link (required before download)<input type="url" placeholder="https://drive.google.com/drive/folders/…"></label>';
    const b=document.createElement('button');b.className='btn';b.textContent='Save Drive link';
    b.onclick=async()=>{{const fd=new FormData();fd.append('csrf','{_csrf(request)}');
     fd.append('drive_link',p.querySelector('input').value);
     const sr=await fetch('/tools/api/job/'+d.job.trace_id+'/drive',{{method:'POST',body:fd,credentials:'same-origin'}});
     const sd=await sr.json().catch(()=>null);
     if(sd&&sd.ok&&sd.job.download_url){{const a=document.createElement('a');a.className='btn';
      a.href=sd.job.download_url;a.textContent='Download finished video';p.replaceChildren(a);}}
     else alert((sd&&sd.message)||'Paste a valid Google Drive folder link.');}};
    p.appendChild(b);box.appendChild(p);}}
   else{{const a=document.createElement('a');a.className='btn';
    a.href=dd.job.download_url;a.textContent='Download finished video';
    box.appendChild(document.createElement('p')).appendChild(a);}}}}
  if(dd.job.status==='failed'){{clearInterval(timer);status.textContent='failed — credit refunded';}}}},5000);}});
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


async def api_use(request):
    email = request.session.get("public_email", "")
    if not email:
        return JSONResponse({"ok": False, "message": "Sign in with Gmail first."}, status_code=401)
    form = await request.form()
    if not _valid_csrf(request, form):
        return JSONResponse({"ok": False, "message": "Reload the page and try again."}, status_code=403)
    tool = str(form.get("tool", ""))
    input_text = str(form.get("input", "")).strip()
    ip = _client_ip(request)
    if _maintenance() and not (request.session.get("auth") is True or is_owner(email)):
        return JSONResponse({"ok": False, "message": "Public tool processing is paused for maintenance."}, status_code=503)
    if _rate_limited("use:" + email, 10, 600) or _rate_limited("use-ip:" + ip, 30, 600):
        await asyncio.to_thread(log_event, email, "RATE_LIMIT", tool, ip,
                                request.session.get("public_device_hash", ""), None, None, "too many submissions")
        return JSONResponse({"ok": False, "message": "Too many submissions. Please wait and try again."}, status_code=429)
    # Tamper checks: credits are never accepted from the browser.
    if any(k in form for k in ("credits", "credit", "remaining", "downloads", "ad_complete", "adsense")):
        await asyncio.to_thread(_lock_user, email, "tampered credit/ad fields")
        return JSONResponse({"ok": False, "message": "This account was locked for tampering. Contact the owner."}, status_code=403)
    if form.get("rights") != "1" or not input_text or len(input_text) > 4000:
        return JSONResponse({"ok": False, "message": "Add your input and confirm you have the right to edit it."}, status_code=400)
    if tool in {"auto-clip", "auto-edit"}:
        parsed = urllib.parse.urlparse(input_text)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            return JSONResponse({"ok": False, "message": "Paste one public HTTPS source URL."}, status_code=400)
    fingerprint = str(form.get("fingerprint", ""))[:200]
    device_hash = _hash(fingerprint, "public-device") if fingerprint else request.session.get("public_device_hash", "")
    user = await asyncio.to_thread(lambda: _one("SELECT * FROM public_tool_users WHERE email=:e", {"e": email}))
    if user and not is_owner(email) and device_hash and user.get("device_hash") and \
            not hmac.compare_digest(device_hash, user["device_hash"]):
        await asyncio.to_thread(log_event, email, "DEVICE_MISMATCH", tool, ip, device_hash,
                                None, None, "tool use from different fingerprint")
        return JSONResponse({"ok": False, "message": "Use the same device you first signed in with."}, status_code=403)
    options = {k: str(form.get(k, "")) for k in _OPTION_KEYS.get(tool, ())}
    drive_link = str(form.get("drive_link", "")).strip()
    if drive_link and not valid_drive_link(drive_link):
        return JSONResponse({"ok": False, "message": "Paste a valid Google Drive folder link."}, status_code=400)
    ok, message, job = await asyncio.to_thread(reserve_job, email, tool, input_text, ip, device_hash,
                                               options, drive_link)
    if not ok:
        code = 429 if message == WAITLIST_MESSAGE else 403
        return JSONResponse({"ok": False, "message": message, "waitlist": code == 429,
                             "capacity": capacity_state(email)}, status_code=code)
    return JSONResponse({"ok": True, "job": {"trace_id": job["trace_id"], "tool": tool, "status": "queued",
                                             "worker": job["worker"],
                                             "worker_label": WORKER_LABELS.get(job["worker"], job["worker"])},
                         "usage": usage(email), "capacity": capacity_state(email),
                         "workers": worker_status()})


def _lock_user(email: str, reason: str) -> None:
    if is_owner(email):
        log_event(email, "OWNER_TAMPER_IGNORED", result=reason)
        return
    _exec("UPDATE public_tool_users SET locked=1, lock_reason=:r WHERE email=:e", {"r": reason[:240], "e": email})
    log_event(email, "BYPASS_LOCK", result=reason)


async def api_job(request):
    email = request.session.get("public_email", "")
    if not email:
        return JSONResponse({"ok": False, "message": "Sign in first."}, status_code=401)
    job = await asyncio.to_thread(job_status, request.path_params["trace"], email)
    if not job:
        return JSONResponse({"ok": False, "message": "Job not found."}, status_code=404)
    return JSONResponse({"ok": True, "job": job, "usage": usage(email)})


async def api_job_drive(request):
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
    email = request.session.get("public_email", "")
    trace = _verify_download_token(request.path_params["token"], email) if email else ""
    if not trace:
        return _page(request, "Download expired", "<article><h1>Download link expired</h1><p>Return to the tool page and check the job again.</p></article>", status=403)
    job = await asyncio.to_thread(job_status, trace, email)
    path = _output_dir() / f"{trace}.mp4"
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
    return FileResponse(path, filename=f"devinity-{job['tool']}-{trace}.mp4", media_type="video/mp4",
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
        "Maintenance": _maintenance(),
    }
    config_rows = "".join(f"<li>{html.escape(k)}: <strong>{'configured' if v else 'not configured'}</strong></li>"
                          for k, v in config.items())
    body = f"""<h1>Public Tools Admin</h1><p class="muted">Owner-only. Public users cannot see this page, the txt logger, device data or other users.</p>
{_workers_html()}
<p class="muted">Capacity: {capacity_state()['active']} active / {CAPACITY_MAX} max
(notice from {CAPACITY_SOFT}). Owner Drive folder:
<a href="https://drive.google.com/drive/folders/{html.escape(_env('PUBLIC_TOOLS_DRIVE_FOLDER_ID') or OWNER_DRIVE_FOLDER_ID)}">open outputs folder</a> ·
Owner logs folder: <a href="https://drive.google.com/drive/folders/{html.escape(_env('PUBLIC_TOOLS_LOG_DRIVE_FOLDER_ID') or OWNER_LOG_DRIVE_FOLDER_ID)}">open logs folder</a></p>
<section class="card"><h2>Configuration status</h2><ul>{config_rows}</ul>
<p><a class="btn secondary" href="/tools/admin/log.txt">Download today's txt log</a></p>
<form method="post" action="/tools/admin/action"><input type="hidden" name="csrf" value="{_csrf(request)}">
<button class="btn secondary" name="action" value="maintenance">Toggle public-tool maintenance</button></form></section>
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
    if action == "maintenance":
        try:
            import db
            current = db.get_setting("public_tools_maintenance", "0") == "1"
            db.set_setting("public_tools_maintenance", "0" if current else "1")
            log_event(actor, "OWNER_MAINTENANCE", result="off" if current else "on")
        except Exception:
            return PlainTextResponse("Maintenance setting needs the website database.", status_code=503)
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
        Route("/sitemap.xml", sitemap_xml),
    ]
