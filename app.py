"""Admin dashboard + Discord bot in ONE process (so one Render service runs both)."""
import asyncio
import csv
import datetime as dt
import hashlib
import hmac
import io
import logging
import os
import re
import json
import discord
from html import escape as html_escape
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.templating import Jinja2Templates
from starlette.staticfiles import StaticFiles

load_dotenv()
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("panel")

import db  # noqa: E402
import clipping_monitor  # noqa: E402 (public CLIPPING.NET campaign watcher)
import vyro_relay  # noqa: E402 (re-posts followed Vyro campaign announcements)
import discord_bot  # noqa: E402
import upload_reports  # noqa: E402  (adds upload-time reports + commands to the bot)
import security  # noqa: E402  (join gate: new members need approval)
import music  # noqa: E402,F401  (voice music: /music, /skip, /queue, ...)
import botstatus  # noqa: E402,F401  (bot status / health monitor)
import unsent  # noqa: E402,F401  (logs and reposts deleted/unsent messages)
import linkguard  # noqa: E402  (link filter, invite lock, link commands)
import name_history  # noqa: E402,F401  (records every name a member uses, by Discord ID)
import antinuke  # noqa: E402  (stops someone from wrecking the server fast)
import antispam  # noqa: E402,F401  (message spam, webhook spam, raid alerts)
import acctlock  # noqa: E402,F401  (owner can lock/unlock a whole account)
import prompt_commands  # noqa: E402,F401  (adds /ghibli, /cooking, ... commands)
import tickets  # noqa: E402,F401  (support tickets: panel, AI first reply, mod notify)
import verify  # noqa: E402,F401  (David_5522 Verifier: verify -> DM code -> redeem -> role)
import ai_voice  # noqa: E402,F401  (AI voice assistant: /ai, /aileave, /voicecheck)
import filehub  # noqa: E402  (file uploads: dashboard upload, Discord post, member downloads)
import sfx  # noqa: E402  (SFX library: searchable sound effects and background music)
import inviters  # noqa: E402  (who invited whom + Top inviters leaderboard)
import clipfinder  # noqa: E402  (auto clip finder: YouTube search topics saved to the database)
import ytchannels  # noqa: E402  (top YouTube channels by niche)
import feedback  # noqa: E402
import partnership  # noqa: E402 (partnership request panel),F401  ($yndicate feedback: panel -> modal -> save + email owner)
import mailer  # noqa: E402  (sends feedback email via Resend HTTP API, SMTP fallback)
import devreset  # noqa: E402,F401  (device-reset: request panel -> dashboard -> code redeem)
import prompts as promptlib  # noqa: E402
import daily_word  # noqa: E402  (motivation + Bible verse at 6 AM, 3 PM, 10 PM)
import autoedit  # noqa: E402  (Auto edit: whole videos from a niche, for members the owner picks)
import aivideo  # noqa: E402 (free AI text-to-video via Hugging Face free credits)
import voice_over  # noqa: E402  (free keyless voice-over studio)
import video_ai  # noqa: E402  (AI video studio, Agnes AI)
import image_ai  # noqa: E402  (AI image studio, Cloudflare Workers AI)
import prompt_creator  # noqa: E402  (video -> prompts, Google Gemini)
import toolkeys  # noqa: E402  (DAVID_5522-xxxxxxxx access keys for member tools)
import apikeys  # noqa: E402

# Accept either POLLINATIONS_KEY or POLLINATIONS_TOKEN (render.yaml set TOKEN; the code reads KEY).
if not os.getenv("POLLINATIONS_KEY", "").strip() and os.getenv("POLLINATIONS_TOKEN", "").strip():
    os.environ["POLLINATIONS_KEY"] = os.environ["POLLINATIONS_TOKEN"].strip()

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
if not ADMIN_PASSWORD:
    raise SystemExit("Set ADMIN_PASSWORD in your .env file (this is the dashboard login password).")
SECRET_KEY = os.getenv("SECRET_KEY") or secrets.token_hex(32)
if not os.getenv("SECRET_KEY"):
    log.warning("SECRET_KEY not set: dashboard logins will reset every restart.")
if os.getenv("RENDER") and db.IS_SQLITE:
    log.warning("DATABASE_URL is not set: data will be LOST on every restart/deploy on Render!")

try:
    TZ = ZoneInfo(os.getenv("DISPLAY_TZ", "Asia/Manila"))
except Exception:
    TZ = dt.timezone.utc

run = asyncio.to_thread


class MaintenanceGate(BaseHTTPMiddleware):
    """Block member-facing tools during maintenance; authenticated admins retain access."""
    async def dispatch(self, request, call_next):
        path = request.url.path
        # ADMIN_PATH exposes the dashboard under /<secret-prefix>/... . Normalize
        # that external prefix before applying maintenance allowlists so an
        # authenticated admin keeps access to the dashboard while maintenance is ON.
        admin_prefix = "/" + os.getenv("ADMIN_PATH", "").strip("/")
        if admin_prefix != "/" and (path == admin_prefix or path.startswith(admin_prefix + "/")):
            path = path[len(admin_prefix):] or "/"
        maintenance_on = await run(db.get_setting, "site_maintenance", "0") == "1"
        # Keep only the admin control panel available to authenticated admins.
        admin_paths = {
            "/", "/dashboard", "/bot-token/save", "/commands/resync", "/commands/toggle", "/admin-home", "/login", "/logout", "/bot-config", "/bot-config/save","/usage", "/usage.csv", "/servers/add", "/servers/remove",
                     "/tickets", "/tickets/save", "/tickets/ai/save", "/tickets/panel", "/security/devices/reset-all", "/security/pending/clear", "/security/strip-ids", "/security/restore-ids", "/security/rejoin-limit", "/security/dupe-block", "/security/lock-device", "/security/unlock-device", "/security/rejoin-reset", "/security/inviters", "/helpers", "/helpers/save", "/ai-voice", "/ai-voice/save", "/top-channels", "/top-channels/action", "/clip-finder", "/clip-finder/topic", "/clip-finder/clip", "/clip-finder/rank", "/sfx", "/sfx/upload", "/sfx/edit", "/sfx/categories", "/files", "/files/upload", "/files/categories", "/files/repost", "/files/delete", "/files/history/clear", "/security/verifier/approve", "/security/notify", "/members/set",
                     "/codes", "/codes/new", "/codes/delete", "/codes/panel", "/codes/panel/remove",
                     "/codes/log/save", "/codes/whop-access/save", "/redeem-logcat",
                     "/verify", "/verify/save", "/verify/panel", "/verify/panel/remove", "/verify/generate",
                     "/verify/approve", "/verify/reject",
                     "/feedback", "/feedback/save", "/feedback/panel", "/feedback/panel/remove", "/feedback/delete", "/feedback/test",
                     "/device-resets", "/device-resets/save", "/device-resets/panel", "/device-resets/panel/remove",
                     "/device-resets/link-account",
                     "/device-resets/reset", "/device-resets/send-code", "/device-resets/delete",
                     "/image/toggle", "/maintenance/toggle", "/whop-alerts/save", "/clipping-campaigns", "/clipping-alerts/save", "/clipping-campaigns/import", "/vyro-relay/save", "/vyro-relay/test", "/redeem-kick/run", "/redeem-kick/cancel", "/uploads", "/antinuke",
                     "/antinuke/save", "/antinuke/spam", "/links", "/links/save", "/links/invites",
                     "/unsent", "/unsent/save", "/unsent/channel", "/status",
                     "/status/save", "/status/channel", "/status.json", "/ip-locator",
                     "/ip-locator/lookup", "/device-logs", "/api/device-logs",
                     "/api/android-logcat", "/android-logcat", "/security",
                     "/security/gate", "/security/log", "/security/approve-web",
                     "/security/panel", "/security/panel/remove", "/security/reset", "/security/decide", "/security/tag-ban/save",
                     "/website-accounts", "/members", "/member", "/member-trace", "/member/warn", "/member/unwarn",
                     "/member/export", "/name-history", "/daily", "/daily/save",
                     "/daily/send", "/api/overview/live", "/api/bot/live", "/api/security/live", "/logcat", "/api/logcat",
                     "/api/uploads/live", "/uploads/channels", "/uploads/settings",
                     "/uploads/send", "/health", "/manifest-admin.webmanifest",
                     "/site", "/site/contact", "/site/save", "/viewers",
                     "/denied", "/banned", "/joins", "/prompt-log", "/reports/channel",
                     "/api/viewers/live", "/videos", "/videos/add", "/videos/edit",
                     "/videos/toggle", "/videos/delete", "/videos/watermark",
                     "/videos/strict", "/videos/resource/add", "/videos/resource/edit",
                     "/videos/resource/toggle", "/videos/resource/delete",
                     "/videos/member-device-reset", "/videos/member-device-reset-all", "/videos/member-set-password",
                     "/videos/one-device", "/videos/member-delete", "/member-accounts", "/member-accounts/reset-key", "/member-accounts/toggle", "/api-keys", "/api-keys/video", "/api-keys/images", "/api-keys/genlog", "/api-keys/env", "/api-keys/prompt-creator", "/members/lock", "/member-accounts/report", "/member-accounts/prompt-cooldown", "/videos/imagine",
                     "/videos/chat"
        }
        is_admin = request.session.get("auth") is True
        prompt_paths = path == "/prompts" or path.startswith("/prompts/") or path == "/api/prompts/live"
        if maintenance_on and (prompt_paths or (not is_admin and path not in admin_paths and path not in {"/login", "/health"} and not path.startswith("/static/"))):
            page = """<!doctype html><html lang="en"><meta charset="utf-8">
            <meta name="viewport" content="width=device-width,initial-scale=1">
            <title>OFFICIAL MAINTENANCE NOTICE</title><body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#0b1020;color:#eef3ff;font:16px/1.65 system-ui;padding:24px;box-sizing:border-box">
            <main style="width:min(760px,100%);padding:clamp(24px,5vw,48px);box-sizing:border-box;background:#151d32;border:1px solid #34415f;border-radius:20px;box-shadow:0 24px 80px #0008">
            <h1 style="margin:0 0 22px;text-align:center;letter-spacing:.04em">OFFICIAL MAINTENANCE NOTICE</h1>
            <p><strong>Subject: Temporary Server Maintenance and Service Interruption</strong></p>
            <p>Dear Users,</p>
            <p>We would like to formally inform everyone that our server is currently undergoing scheduled maintenance to implement system improvements, perform technical updates, and ensure the overall stability, security, and reliability of our platform.</p>
            <p>During this maintenance period, certain website features and services may be temporarily unavailable or experience interruptions.</p>
            <p>Our technical team is working to complete the necessary procedures as efficiently as possible. Full access will be restored once all maintenance activities and system verification have been completed.</p>
            <p>We sincerely apologize for any inconvenience this temporary interruption may cause. We appreciate your patience, cooperation, and continued support.</p>
            <p>A separate announcement will be provided once the maintenance has been completed and the server is fully operational.</p>
            <p>Thank you for your understanding.</p>
            <p><strong>Respectfully,</strong><br><strong>David_5522</strong></p></main></body></html>"""
            if path.startswith("/watch/") and path != "/watch":
                return JSONResponse({"ok": False, "message": "The website is under maintenance. Please try again later."}, status_code=503)
            return HTMLResponse(page, status_code=503, headers={"Cache-Control": "no-store"})
        if maintenance_on and is_admin and path not in admin_paths and not path.startswith("/static/"):
            page = "<!doctype html><html><meta charset='utf-8'><title>Maintenance</title><body style='background:#0b1020;color:white;font:16px system-ui;text-align:center;padding:48px'><h1>OFFICIAL MAINTENANCE NOTICE</h1><p>This feature is temporarily unavailable during maintenance.</p></body></html>"
            return HTMLResponse(page, status_code=503, headers={"Cache-Control": "no-store"})
        return await call_next(request)


_REMOTE_CACHE = {"at": 0.0, "data": None}


def _remote_bot():
    """The bot's heartbeat from the shared database, when the bot runs in ANOTHER process
    (e.g. the bot on Render or the bot worker while this website runs elsewhere).
    Returns the heartbeat dict if it is fresh (< 15 s), else None. Cached for 2 s."""
    now = time.time()
    if now - _REMOTE_CACHE["at"] > 2:
        try:
            raw = db.get_setting(discord_bot.HEARTBEAT_KEY, "") or ""
            hb = json.loads(raw) if raw else None
        except Exception:
            hb = None
        _REMOTE_CACHE.update(at=now, data=hb if isinstance(hb, dict) else None)
    hb = _REMOTE_CACHE["data"]
    return hb if hb and now - float(hb.get("t") or 0) < 15 else None


def _bot_online() -> bool:
    """True when the bot is connected, in this process or (via its heartbeat) in another one."""
    b = discord_bot.bot
    return (b.is_ready() and not b.is_closed()) or _remote_bot() is not None


def _bot_snapshot() -> dict:
    """Name / server count / ping for the dashboard, wherever the bot is running."""
    b = discord_bot.bot
    if b.is_ready() and not b.is_closed():
        return {"online": True, "name": str(b.user), "guilds": len(b.guilds),
                "ping": round(b.latency * 1000) if b.latency == b.latency else None, "remote": False}
    hb = _remote_bot()
    if hb:
        return {"online": True, "name": hb.get("name") or "bot", "guilds": int(hb.get("guilds") or 0),
                "ping": hb.get("ping"), "remote": True}
    return {"online": False, "name": str(b.user) if b.user else "Not connected", "guilds": 0,
            "ping": None, "remote": False}


def shell_context(request) -> dict:
    """Bot status shown in the sidebar of every page."""
    snap = _bot_snapshot()
    return {
        "nav_bot_online": snap["online"],
        "nav_bot_name": snap["name"],
        "nav_bot_ping": snap["ping"],
        "nav_path": request.url.path,
    }


templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"),
                            context_processors=[shell_context])


def local(v):
    if v is None:
        return ""
    return v.replace(tzinfo=dt.timezone.utc).astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S")


def secs(ms):
    return "" if ms is None else f"{float(ms) / 1000:.1f}s"


templates.env.filters["local"] = local
templates.env.filters["secs"] = secs
TZ_LABEL = os.getenv("DISPLAY_TZ", "Asia/Manila")


# ---------- helpers ----------
def authed(request) -> bool:
    return request.session.get("auth") is True


def csrf_token(request) -> str:
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(16)
    return request.session["csrf"]

def valid_csrf(request, form) -> bool:
    """Reject missing tokens as well as mismatched tokens."""
    expected = request.session.get("csrf")
    supplied = str(form.get("csrf", ""))
    return bool(expected and supplied and hmac.compare_digest(supplied, expected))


def redirect(url: str):
    return RedirectResponse(url, status_code=303)


def flash(request, msg: str):
    request.session["flash"] = msg


async def guarded_post(request):
    """Returns (form, None) if allowed, else (None, response)."""
    if not authed(request):
        return None, redirect("/login")
    form = await request.form()
    if not valid_csrf(request, form):
        return None, PlainTextResponse("Bad CSRF token. Go back and reload the page.", status_code=400)
    return form, None


async def public_post(request):
    """For member-facing forms: CSRF check only (no admin login needed)."""
    form = await request.form()
    if not valid_csrf(request, form):
        return None, PlainTextResponse("Bad CSRF token. Go back and reload the page.", status_code=400)
    return form, None


_MEMBER_TRIES: dict[str, list] = {}


def _too_many(key: str, limit: int = 10, window: int = 300) -> bool:
    """True when this key (IP) made too many attempts in the last few minutes."""
    now = dt.datetime.now(dt.timezone.utc).timestamp()
    hits = [t for t in _MEMBER_TRIES.get(key, []) if now - t < window]
    hits.append(now)
    _MEMBER_TRIES[key] = hits
    return len(hits) > limit


def _client_ip(request) -> str:
    """Resolve the client address from Render's proxy headers, then socket peer."""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        # Render forwards the original client as the first address in the chain.
        candidate = xff.split(",", 1)[0].strip()
        if candidate:
            return candidate[:64]
    x_real = request.headers.get("x-real-ip", "").strip()
    if x_real:
        return x_real[:64]
    forwarded = request.headers.get("forwarded", "")
    for part in forwarded.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key.lower() == "for":
            value = value.strip().strip('"').strip("[]")
            if value:
                return value[:64]
    return (request.client.host if request.client else "")[:64]


def parse_int(value) -> int | None:
    try:
        v = int(str(value))
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def parse_id(value) -> int | None:
    s = str(value or "").strip()
    return int(s) if s.isdigit() and 15 <= len(s) <= 20 else None


PERIODS = [("24h", "Last 24h"), ("7d", "7 days"), ("30d", "30 days"), ("all", "All time")]
PERIOD_DELTA = {"24h": dt.timedelta(hours=24), "7d": dt.timedelta(days=7), "30d": dt.timedelta(days=30), "all": None}


def since_for(period: str):
    delta = PERIOD_DELTA.get(period, PERIOD_DELTA["7d"])
    return db.utcnow() - delta if delta else None


def csv_safe(v) -> str:
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


# ---------- auth ----------
FAILS: list[float] = []


async def login(request):
    error = None
    status = 200
    if request.method == "POST":
        form = await request.form()
        if not valid_csrf(request, form):
            error, status = "Your session expired. Reload the page and try again.", 400
            return templates.TemplateResponse(request=request, name="login.html",
                                              context={"error": error, "csrf": csrf_token(request)},
                                              status_code=status)
        now = time.time()
        FAILS[:] = [t for t in FAILS if now - t < 300]
        if len(FAILS) >= 10:
            error, status = "Too many attempts. Wait 5 minutes.", 429
        elif hmac.compare_digest(str(form.get("password", "")).encode(), ADMIN_PASSWORD.encode()):
            request.session.clear()
            request.session["auth"] = True
            csrf_token(request)
            return redirect("/dashboard")
        else:
            FAILS.append(now)
            error, status = "Wrong password.", 401
    return templates.TemplateResponse(request=request, name="login.html",
                                      context={"error": error, "csrf": csrf_token(request)},
                                      status_code=status)


async def logout(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    request.session.clear()
    return redirect("/login")


# ---------- pages ----------
async def bot_config_page(request):
    if not authed(request):
        return redirect("/login")
    return templates.TemplateResponse(request=request, name="bot_config.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "guild_id": await run(db.get_setting, "bot_config_guild_id", ""),
        "report_channel_id": await run(db.get_setting, "bot_config_report_channel_id", ""),
        "log_channel_id": await run(db.get_setting, "bot_config_log_channel_id", ""),
        "alert_channel_id": await run(db.get_setting, "bot_config_alert_channel_id", ""),
        "bot_online": discord_bot.bot.is_ready(),
    })


async def bot_config_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id"))
    ids = {key: str(form.get(key, "")).strip() for key in ("report_channel_id", "log_channel_id", "alert_channel_id")}
    if not gid:
        flash(request, "Enter a valid Discord Server ID (15–20 digits).")
        return redirect("/bot-config")
    if any(value and not parse_id(value) for value in ids.values()):
        flash(request, "Each channel ID must be a valid Discord ID (15–20 digits), or left blank.")
        return redirect("/bot-config")
    bot = discord_bot.bot
    guild = bot.get_guild(gid) if bot.is_ready() else None
    if guild is None:
        flash(request, "Bot is not connected to that server. Confirm Server ID and bot membership.")
        return redirect("/bot-config")
    for label, cid in ids.items():
        if cid:
            channel = guild.get_channel(int(cid))
            if channel is None:
                flash(request, f"{label.replace('_', ' ').title()} must be a channel in the selected server.")
                return redirect("/bot-config")
            perms = channel.permissions_for(guild.me)
            if not perms.view_channel or not perms.send_messages:
                flash(request, f"Bot needs View Channel and Send Messages permissions in {channel.name}.")
                return redirect("/bot-config")
    await run(db.set_setting, "bot_config_guild_id", str(gid))
    for key, value in ids.items():
        await run(db.set_setting, "bot_config_" + key, value)
    flash(request, "Bot channel configuration saved.")
    return redirect("/bot-config")



async def security_devices_reset_all(request):
    """Security page: one button to reset every device link (verification + website lock)."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    res = await run(db.reset_all_device_links)
    flash(request, f"Done. Cleared {res['checks']} verification device record(s) and {res['locks']} website "
                   "device lock(s). Members can verify and log in on their current device again. No DMs were sent.")
    back = "/device-logs" if "/device-logs" in (request.headers.get("referer") or "") else "/security"
    return redirect(back)

async def security_notify_save(request):
    """One place for all verification notifications of a server."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id"))
    if not gid or gid not in await run(db.allowed_guild_ids):
        flash(request, "Pick an approved server.")
        return redirect("/security")
    g = discord_bot.bot.get_guild(gid) if discord_bot.bot.is_ready() else None
    valid = {str(c.id) for c in g.text_channels} if g else set()

    def pick(name):
        v = str(form.get(name, "")).strip()
        return v if v.isdigit() and (not valid or v in valid) else ""

    gate, vrf, redeem = pick("gate"), pick("vrf"), pick("redeem")
    await run(db.set_setting, f"gate_log:{gid}", gate)
    await run(db.set_setting, f"vrf_log_channel:{gid}", vrf)
    await run(db.set_setting, f"redeem_log_ch:{gid}", redeem)
    await run(db.set_setting, f"redeem_log_on:{gid}", "1" if redeem else "0")

    def name(cid):
        ch = g.get_channel(int(cid)) if (g and cid) else None
        return f"#{ch.name}" if ch else ("off" if not cid else cid)

    flash(request, f"Notifications saved. Join gate: {name(gate)} · Verifier: {name(vrf)} · Redeem keys: {name(redeem)}.")
    return redirect("/security#notifications")

async def security_verifier_approve(request):
    """Approve a member who tapped Verify (Verifier code) straight from the Security page."""
    import verify as _vrf
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, uid = parse_id(form.get("gid")), parse_id(form.get("uid"))
    if not gid or not uid:
        flash(request, "That member isn't in the list anymore.")
        return redirect("/security")
    if not discord_bot.bot.is_ready():
        flash(request, "The bot isn't connected to Discord right now. Try again once it's Online.")
        return redirect("/security")
    ok, detail = await _vrf.grant_and_clear(gid, uid)
    if ok:
        await run(db.set_setting, _vrf._pend_key(gid, uid), "")
    flash(request, (f"Approved: {detail}." if ok else f"Could not approve: {detail}."))
    return redirect("/security")

async def security_pending_clear(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    reason = str(form.get("reason", "")).strip()[:300] or "Cleared from the waiting list"

    def _clear():
        cleared = db.clear_pending_joins()
        for r in cleared:
            try:
                db.record_verification_audit(int(r["guild_id"] or 0), int(r["user_id"] or 0), r["username"],
                                             r["username"], "", "cleared", "", reason)
            except Exception:
                log.exception("Clear list: could not log %s", r.get("user_id"))
        codes = 0
        for key, raw in db.settings_with_prefix("vrf_pend:").items():   # the 'Tapped Verify' list too
            if raw:
                db.set_setting(key, "")
                codes += 1
        return len(cleared), codes

    n, codes = await run(_clear)
    flash(request, f"Cleared {n} request(s) and {codes} Verifier code(s). Reason: {reason}. "
                   "Nobody was kicked and no roles changed. Each one is listed in the Verification activity log.")
    return redirect("/security")


# ---------------- File uploads ----------------

def _site_url(request) -> str:
    if security.PUBLIC_URL:
        return security.PUBLIC_URL.rstrip("/")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    return f"{proto}://{host}" if host else ""


async def files_admin_page(request):
    if not authed(request):
        return redirect("/login")
    files = await run(filehub.list_files)
    cats = await run(filehub.categories)
    history = await run(filehub.download_history, 300)
    info = await run(panel_info)
    names = {}
    for srv in info.get("servers", []):
        for _cat, chans in srv["groups"]:
            for cid, cname in chans:
                names[int(cid)] = f"#{cname} ({srv['name']})"
    return templates.TemplateResponse(request=request, name="files.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "files": files, "cats": cats, "history": history, "chan_names": names, "servers": info.get("servers", []),
        "total_downloads": await run(filehub.download_total), "bucket": filehub.bucket_ready(),
        "size": filehub.human_size, "max_mb": filehub.MAX_BYTES // (1024 * 1024), "tz": TZ_LABEL,
        "post_errors": filehub.POST_ERRORS})


async def files_upload(request):
    """Raw upload: the browser sends the file as the request body (so 1 GB never sits in memory),
    with title/category/description in headers."""
    if not authed(request):
        return JSONResponse({"ok": False, "message": "Log in again."}, status_code=401)
    if request.headers.get("x-csrf", "") != request.session.get("csrf", "") or not request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Reload the page and try again."}, status_code=400)
    from urllib.parse import unquote
    hd = lambda k: unquote(request.headers.get(k, ""))[:3500]
    filename = hd("x-filename")
    title = hd("x-title").strip()[:200] or filename
    category = hd("x-category").strip()[:80]
    desc = hd("x-description").strip()
    declared = int(request.headers.get("content-length") or 0)
    if not filename:
        return JSONResponse({"ok": False, "message": "Choose a file."}, status_code=400)
    if declared > filehub.MAX_BYTES:
        return JSONResponse({"ok": False, "message": "That file is over 1 GB."}, status_code=413)
    try:
        up = await run(filehub.Upload, filename)
    except Exception as ex:
        log.exception("File upload: storage not reachable")
        detail = str(ex).replace(filehub.S3_SECRET, "***") if filehub.S3_SECRET else str(ex)
        return JSONResponse({"ok": False, "message": f"Storage error: {type(ex).__name__}: {detail[:300]}. "
                             f"Endpoint used: {filehub.S3_ENDPOINT or '(empty)'}, bucket: {filehub.S3_BUCKET or '(empty)'}, "
                             f"region: {filehub.S3_REGION}."}, status_code=500)
    try:
        pending = bytearray()
        async for chunk in request.stream():
            pending += chunk
            if len(pending) >= 4 * 1024 * 1024:
                await run(up.write, bytes(pending))
                pending = bytearray()
        if pending:
            await run(up.write, bytes(pending))
        if up.size == 0:
            raise ValueError("empty")
        await run(up.finish)
    except ValueError as ex:
        await run(up.abort)
        msg = "That file is over 1 GB." if str(ex) == "too_big" else "The file was empty."
        return JSONResponse({"ok": False, "message": msg}, status_code=400)
    except Exception as ex:
        await run(up.abort)
        log.exception("File upload failed")
        return JSONResponse({"ok": False, "message": f"Upload failed: {type(ex).__name__}"}, status_code=500)
    f = await run(lambda: filehub.add_file(title=title, description=desc, category=category, filename=up.filename,
                                           size=up.size, storage_key=up.key, in_bucket=1 if up.in_bucket else 0))
    cats = await run(filehub.categories)
    note = ""
    if category and cats.get(category):
        err = await filehub.post_to_discord(f, cats[category], _site_url(request))
        note = f" Not posted to Discord: {err}" if err else " Posted to Discord."
    elif category:
        note = " No channel is set for this category, so it wasn't posted to Discord."
        filehub.POST_ERRORS[f.id] = "Its category has no channel. Pick one and press Post."
    else:
        note = " No category was chosen, so it wasn't posted to Discord. Pick a channel and press Post."
        filehub.POST_ERRORS[f.id] = "No category chosen. Pick a channel and press Post."
    flash(request, f"Uploaded {f.title} ({filehub.human_size(f.size)}).{note}")
    return JSONResponse({"ok": True})


async def files_categories_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    cats = await run(filehub.categories)
    action = form.get("action", "add")
    name = str(form.get("name", "")).strip()[:80]
    if action == "remove":
        cats.pop(name, None)
        flash(request, f"Removed the category {name}.")
    elif name:
        cid = parse_id(form.get("channel")) or 0
        cats[name] = cid
        flash(request, f"Saved the category {name}" + ("." if cid else " (no channel yet, so its files aren't posted)."))
    await run(filehub.save_categories, cats)
    return redirect("/files")


async def files_repost(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    f = await run(filehub.get_file, int(form.get("id") or 0))
    if f is None:
        return redirect("/files")
    cats = await run(filehub.categories)
    cid = parse_id(form.get("channel")) or cats.get(f.category, 0)
    await filehub.delete_post(f)
    err = await filehub.post_to_discord(f, cid, _site_url(request))
    if not cid:
        err = "Choose a channel (this file's category has none)."
    flash(request, f"Couldn't post {f.title}: {err}" if err else f"Posted {f.title} to Discord.")
    return redirect("/files")


async def files_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    f = await run(filehub.remove_file, int(form.get("id") or 0))
    if f is not None:
        await filehub.delete_post(f)
        await run(filehub.delete_stored, f)
        flash(request, f"Deleted {f.title} and its Discord post.")
    return redirect("/files")


async def files_history_clear(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    n = await run(filehub.clear_history)
    flash(request, f"Cleared {n} download record(s).")
    return redirect("/files")


async def member_files_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    files = await run(filehub.list_files)
    resp = templates.TemplateResponse(request=request, name="member_files.html", context={
        "files": files, "size": filehub.human_size, "username": request.session.get("member"),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME, "flash": request.session.pop("flash", None)})
    _set_dev_cookie(resp, new)
    return resp


async def member_file_download(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    f = await run(filehub.get_file, int(request.path_params.get("fid") or 0))
    if f is None:
        flash(request, "That file was removed.")
        return redirect("/watch/files")
    username = request.session.get("member", "")
    user = await run(db.get_web_user, username)
    platform, browser, device, _ua = _login_device_details(request)
    if request.query_params.get("nc") != "1":   # nc=1: the progress-bar fallback, already counted
        await run(filehub.record_download, f, username, int(getattr(user, "discord_user_id", 0) or 0),
                  _client_ip(request), " · ".join(x for x in (platform, browser, device) if x))
    if f.in_bucket:
        url = await run(filehub.download_url, f)
        resp = RedirectResponse(url, status_code=302)
    else:
        p = filehub.local_path(f)
        if p is None:
            flash(request, "That file is no longer stored on the server. Ask the admin to upload it again.")
            return redirect("/watch/files")
        from starlette.responses import FileResponse
        resp = FileResponse(p, filename=f.filename, media_type="application/octet-stream")
    _set_dev_cookie(resp, new)
    return resp


async def ai_voice_page(request):
    if not authed(request):
        return redirect("/login")
    import ai_voice
    b = discord_bot.bot
    servers = []
    for gid in sorted(await run(db.allowed_guild_ids)):
        g = b.get_guild(gid) if b.is_ready() else None
        c = await run(ai_voice.cfg, gid)
        servers.append({"id": gid, "name": g.name if g else str(gid), "joined": g is not None, **c,
                        "voice_channels": [(v.id, v.name) for v in g.voice_channels] if g else []})
    ctx = {"csrf": csrf_token(request), "flash": request.session.pop("flash", None), "nav_path": "/ai-voice",
           "servers": servers, "voices": ai_voice.VOICES, "ai_error": ai_voice.LAST_ERROR.get("msg", ""),
           "last_spoke": ai_voice.LAST_SPOKE, "voice_state": ai_voice.VOICE_STATE}
    return templates.TemplateResponse(request=request, name="ai_voice.html", context=ctx)


async def ai_voice_save(request):
    import ai_voice
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id"))
    if not gid or gid not in await run(db.allowed_guild_ids):
        flash(request, "Pick an approved server.")
        return redirect("/ai-voice")
    ch = str(form.get("channel", "")).strip()
    voice = str(form.get("voice", "")).strip()
    on = form.get("enabled") == "1"
    auto = form.get("auto") == "1"
    if on and auto and not ch.isdigit():
        flash(request, "Pick the voice channel to join automatically, or turn off 'Join automatically'.")
        return redirect("/ai-voice")
    await run(db.set_setting, f"aiv_on:{gid}", "1" if on else "0")
    await run(db.set_setting, f"aiv_auto:{gid}", "1" if auto else "0")
    await run(db.set_setting, f"aiv_channel:{gid}", ch if ch.isdigit() else "")
    await run(db.set_setting, f"aiv_voice:{gid}", voice if voice in ai_voice.VOICES else ai_voice.DEFAULT_VOICE)
    await run(db.set_setting, f"aiv_about:{gid}", str(form.get("about", ""))[:4000])
    flash(request, "AI voice assistant saved. " + (
        ("It joins by itself when someone enters that voice channel; /ai works too." if auto else
         "Members call it with /ai in any voice channel and send it away with /aileave.") if on else "It's off."))
    return redirect("/ai-voice")


# ---------------- Code helpers (separate code-giver website) ----------------

async def helpers_page(request):
    if not authed(request):
        return redirect("/login")
    helpers = await run(db.staff_list)
    actions = await run(db.staff_actions, None, 300)
    today = {h.username: await run(db.staff_codes_today, h.username) for h in helpers}
    return templates.TemplateResponse(request=request, name="helpers.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None), "helpers": helpers,
        "actions": actions, "today": today, "tz": TZ_LABEL,
        "staff_url": os.getenv("STAFF_SITE_URL", "").rstrip("/")})


async def helpers_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    action = form.get("action", "")
    name = str(form.get("username", "")).strip()
    if action == "add":
        pw = str(form.get("password", ""))
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,40}", name):
            flash(request, "Username: 3 to 40 letters, numbers, dot, dash or underscore.")
        elif len(pw) < 8:
            flash(request, "Password: at least 8 characters.")
        elif await run(db.staff_get, name):
            flash(request, f"{name} already exists.")
        else:
            limit = int(form.get("daily_limit") or 0) if str(form.get("daily_limit") or "0").isdigit() else 0
            await run(db.staff_add, name, _hash_pw(pw), limit)
            flash(request, f"Added helper {name}. Send them the code-giver website link with their username and password.")
    elif action == "password":
        pw = str(form.get("password", ""))
        if len(pw) < 8:
            flash(request, "Password: at least 8 characters.")
        else:
            await run(db.staff_update, name, password_hash=_hash_pw(pw))
            flash(request, f"Changed {name}'s password.")
    elif action == "limit":
        raw = str(form.get("daily_limit") or "0")
        await run(db.staff_update, name, daily_limit=int(raw) if raw.isdigit() else 0)
        flash(request, f"Saved {name}'s daily limit.")
    elif action in ("disable", "enable"):
        await run(db.staff_update, name, active=1 if action == "enable" else 0)
        flash(request, f"{'Enabled' if action == 'enable' else 'Disabled'} {name}." + ("" if action == "enable" else " They are logged out right away."))
    elif action == "delete":
        await run(db.staff_delete, name)
        flash(request, f"Deleted helper {name}. Their codes and history stay.")
    return redirect("/helpers")


# ---------------- SFX library ----------------

async def sfx_admin_page(request):
    if not authed(request):
        return redirect("/login")
    q = request.query_params.get("q", "")
    cat = request.query_params.get("cat", "")
    sounds = await run(sfx.search, q, cat, "new", 500)
    return templates.TemplateResponse(request=request, name="sfx_admin.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None), "sounds": sounds,
        "cats": await run(sfx.categories), "counts": await run(sfx.counts_by_category), "total": await run(sfx.total),
        "q": q, "cat": cat, "bucket": filehub.bucket_ready(), "size": filehub.human_size,
        "max_mb": sfx.MAX_BYTES // (1024 * 1024), "exts": ", ".join(sfx.AUDIO_EXT)})


async def sfx_upload(request):
    """One sound per request (the page sends a whole folder one file after another)."""
    if not authed(request):
        return JSONResponse({"ok": False, "message": "Log in again."}, status_code=401)
    if not request.session.get("csrf") or request.headers.get("x-csrf", "") != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Reload the page and try again."}, status_code=400)
    from urllib.parse import unquote
    hd = lambda k: unquote(request.headers.get(k, ""))[:300]
    filename = hd("x-filename")
    if not filename.lower().endswith(sfx.AUDIO_EXT):
        return JSONResponse({"ok": False, "message": f"{filename}: not an audio file"}, status_code=400)
    if int(request.headers.get("content-length") or 0) > sfx.MAX_BYTES:
        return JSONResponse({"ok": False, "message": f"{filename}: over {sfx.MAX_BYTES // (1024 * 1024)} MB"}, status_code=413)
    category = hd("x-category").strip()[:80]
    title = hd("x-title").strip()[:160] or re.sub(r"[_-]+", " ", filename.rsplit(".", 1)[0]).strip()[:160]
    tags = hd("x-tags").strip()[:300]
    source = hd("x-source").strip()[:200]
    try:
        up = await run(filehub.Upload, filename)
    except Exception as ex:
        return JSONResponse({"ok": False, "message": f"Storage error: {type(ex).__name__}: {str(ex)[:200]}"}, status_code=500)
    try:
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > sfx.MAX_BYTES:
                raise ValueError("too_big")
        if not data:
            raise ValueError("empty")
        await run(up.write, bytes(data))
        await run(up.finish)
    except ValueError as ex:
        await run(up.abort)
        return JSONResponse({"ok": False, "message": f"{filename}: {'too big' if str(ex) == 'too_big' else 'empty file'}"}, status_code=400)
    except Exception as ex:
        await run(up.abort)
        log.exception("SFX upload failed")
        return JSONResponse({"ok": False, "message": f"{filename}: upload failed ({type(ex).__name__})"}, status_code=500)
    await run(lambda: sfx.add(title=title, category=category, tags=tags, filename=up.filename, size=up.size,
                              storage_key=up.key, in_bucket=1 if up.in_bucket else 0, source=source))
    return JSONResponse({"ok": True})


async def sfx_edit(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    sid = int(form.get("id") or 0)
    if form.get("action") == "delete":
        row = await run(sfx.remove, sid)
        if row is not None:
            await run(filehub.delete_stored, row)
            flash(request, f"Deleted {row.title}.")
    else:
        await run(sfx.update, sid, title=str(form.get("title", "")).strip()[:160] or "Untitled",
                  category=str(form.get("category", "")).strip()[:80], tags=str(form.get("tags", "")).strip()[:300])
        flash(request, "Saved.")
    back = "/sfx"
    if form.get("back_q") or form.get("back_cat"):
        from urllib.parse import urlencode
        back += "?" + urlencode({k: v for k, v in (("q", form.get("back_q", "")), ("cat", form.get("back_cat", ""))) if v})
    return redirect(back)


async def sfx_categories_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    cats = await run(sfx.categories)
    name = str(form.get("name", "")).strip()[:80]
    if form.get("action") == "remove":
        cats = [c for c in cats if c[0] != name]
        flash(request, f"Removed the category {name}. Its sounds keep their files; give them a new category.")
    elif form.get("action") == "reset":
        cats = list(sfx.DEFAULT_CATEGORIES)
        flash(request, "Restored the suggested categories.")
    elif name and name not in [c[0] for c in cats]:
        cats.append((name, str(form.get("group", "")).strip()[:60] or "More"))
        flash(request, f"Added the category {name}.")
    await run(sfx.save_categories, cats)
    return redirect("/sfx")


async def member_sfx_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    q = request.query_params.get("q", "")[:80]
    cat = request.query_params.get("cat", "")[:80]
    sort = request.query_params.get("sort", "new")
    sounds = await run(sfx.search, q, cat, sort, 400)
    resp = templates.TemplateResponse(request=request, name="member_sfx.html", context={
        "sounds": sounds, "cats": await run(sfx.categories), "counts": await run(sfx.counts_by_category),
        "q": q, "cat": cat, "sort": sort, "size": filehub.human_size, "username": request.session.get("member"),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})
    _set_dev_cookie(resp, new)
    return resp


async def member_sfx_file(request):
    admin = authed(request)          # the admin previews sounds on the dashboard too
    ok, new = (True, None) if admin else await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"error": "login"}, status_code=401)
    s = await run(sfx.get, int(request.path_params.get("sid") or 0))
    if s is None:
        return JSONResponse({"error": "gone"}, status_code=404)
    download = request.path_params.get("kind") == "download"
    if not admin and request.query_params.get("nc") != "1":
        await run(sfx.bump, s.id, "downloads" if download else "plays")
    if s.in_bucket:
        resp = RedirectResponse(await run(sfx.url, s, download), status_code=302)
    else:
        from starlette.responses import FileResponse
        p = filehub.LOCAL_DIR / s.storage_key
        if not p.is_file():
            return JSONResponse({"error": "missing"}, status_code=404)
        resp = FileResponse(p, media_type=sfx.media_type(s.filename),
                            filename=s.filename if download else None,
                            content_disposition_type="attachment" if download else "inline")
    _set_dev_cookie(resp, new)
    return resp


# ---------------- Member accounts page + password reset keys ----------------

def _reset_key_hash(key: str) -> str:
    norm = "".join(ch for ch in (key or "").upper() if ch.isalnum())
    return hmac.new((SECRET_KEY or "reset").encode(), ("pwreset:" + norm).encode(), hashlib.sha256).hexdigest()


async def member_accounts_page(request):
    if not authed(request):
        return redirect("/login")
    return templates.TemplateResponse(request=request, name="member_accounts.html", context={
        "devices": await run(db.device_map),
        "one_device": (await run(db.get_setting, "member_one_device", "1")) != "0",
        "members": await run(db.list_web_users), "pcd": await run(db.prompt_cooldowns),
        "days": _member_days(await run(db.list_web_users)),
        "report_channel": await run(db.get_setting, "member_report_channel", ""),
        "pcd_default": await run(db.get_setting, "prompt_cooldown_secs", "0"),
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None)})


def _member_days(members) -> dict:
    """{username: (days_in_server, joined_date) or None if not in any of the bot's servers}."""
    out = {}
    b = discord_bot.bot
    guilds = [g for g in b.guilds if g.id in discord_bot.ALLOWED_GUILDS_CACHE] if b.is_ready() else []
    now = dt.datetime.now(dt.timezone.utc)
    for m in members:
        uid = int(m.discord_user_id or 0)
        best = None
        for g in guilds:
            mem = g.get_member(uid) if uid else None
            if mem is not None and mem.joined_at and (best is None or mem.joined_at < best):
                best = mem.joined_at
        out[m.username] = ((now - best).days, best.astimezone(TZ).strftime("%Y-%m-%d")) if best else None
    return out


async def member_days_report(request):
    """Posts how many days each member account has been in the server to a channel the owner picks."""
    import discord
    form, resp = await guarded_post(request)
    if resp:
        return resp
    ch_id = str(form.get("channel_id", "")).strip()
    if not ch_id.isdigit():
        flash(request, "Paste a channel ID (right-click the channel → Copy Channel ID).")
        return redirect("/member-accounts#report")
    await run(db.set_setting, "member_report_channel", ch_id)
    b = discord_bot.bot
    if not b.is_ready():
        flash(request, "The bot is offline. Try again when it's online.")
        return redirect("/member-accounts#report")
    channel = b.get_channel(int(ch_id))
    if channel is None:
        try:
            channel = await b.fetch_channel(int(ch_id))
        except Exception:
            channel = None
    if channel is None or not hasattr(channel, "send"):
        flash(request, "The bot can't see that channel. Check the ID and that the bot is in that server.")
        return redirect("/member-accounts#report")
    members = await run(db.list_web_users)
    days = _member_days(members)
    inside = sorted(((m, days[m.username]) for m in members if days.get(m.username)), key=lambda x: -x[1][0])
    outside = [m for m in members if not days.get(m.username)]
    lines = [f"**{i}.** {discord.utils.escape_markdown(m.username)}"
             f"{' (' + discord.utils.escape_markdown(m.discord_name) + ')' if m.discord_name else ''}: "
             f"**{d[0]} day{'s' if d[0] != 1 else ''}** · joined {d[1]}"
             for i, (m, d) in enumerate(inside, 1)]
    if outside:
        lines.append("")
        lines.append("**Not in the server:** " + ", ".join(discord.utils.escape_markdown(m.username) for m in outside))
    chunks, cur = [], ""
    for ln in lines or ["No member accounts yet."]:
        if len(cur) + len(ln) + 1 > 3900:
            chunks.append(cur)
            cur = ""
        cur += ln + "\n"
    chunks.append(cur)
    avg = round(sum(d[0] for _, d in inside) / len(inside)) if inside else 0
    try:
        for n, body in enumerate(chunks):
            e = discord.Embed(title="📅 Member days in server" + (f" ({n + 1}/{len(chunks)})" if len(chunks) > 1 else ""),
                              description=body, color=0x5865F2)
            if n == 0:
                e.add_field(name="Accounts", value=str(len(members)))
                e.add_field(name="In the server", value=str(len(inside)))
                e.add_field(name="Average", value=f"{avg} days")
            e.set_footer(text="Sent from the admin dashboard")
            e.timestamp = dt.datetime.now(dt.timezone.utc)
            await channel.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
    except discord.Forbidden:
        flash(request, "The bot isn't allowed to post in that channel. Give it Send Messages and Embed Links there.")
        return redirect("/member-accounts#report")
    except Exception as ex:
        flash(request, f"Couldn't send the report: {str(ex)[:120]}")
        return redirect("/member-accounts#report")
    flash(request, f"Report sent to #{getattr(channel, 'name', ch_id)}: {len(inside)} members in the server, {len(outside)} not.")
    return redirect("/member-accounts#report")


async def member_reset_key(request):
    """Admin makes a one-time password reset key (24 h) for a member; the bot DMs it to them."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    name = str(form.get("username", "")).strip()[:40]
    member = await run(db.get_web_user, name) if name else None
    if member is None:
        flash(request, "That account wasn't found.")
        return redirect("/member-accounts")
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    key = "RST-" + "".join(secrets.choice(alphabet) for _ in range(4)) + "-" + "".join(secrets.choice(alphabet) for _ in range(4))
    await run(db.set_setting, f"pwreset:{member.username.lower()}",
              json.dumps({"h": _reset_key_hash(key), "exp": time.time() + 86400}))
    dm_ok = await _notify_member_action(
        int(member.discord_user_id or 0), "Password reset key",
        f"Here is your password reset key for the lesson website.\n\nUsername: {member.username}\nReset key: {key}\n\n"
        "Open the member login page, tap 'Reset it with a key from the admin', and choose a new password. "
        "The key works once, for 24 hours.")
    sent = "It was sent to them by Discord DM." if dm_ok else "The Discord DM couldn't be sent, so give it to them yourself."
    flash(request, f"Reset key for {member.username}: {key}  (works once, for 24 hours. {sent})")
    return redirect("/member-accounts")


_RESET_FAILS: dict = {}


async def member_reset_password(request):
    """Member chooses a new password with a reset key from the admin. The device link is kept."""
    ctx = {"csrf": csrf_token(request), "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
           "msg": "", "ok": False, "username": ""}
    if request.method == "GET":
        return templates.TemplateResponse(request=request, name="member_reset_password.html", context=ctx)
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        ctx["msg"] = "The page expired. Try again."
        return templates.TemplateResponse(request=request, name="member_reset_password.html", context=ctx)
    ip = _client_ip(request)
    recent = [t for t in _RESET_FAILS.get(ip, []) if time.time() - t < 900]
    name = str(form.get("username", "")).strip()[:40]
    ctx["username"] = name
    if len(recent) >= 5:
        ctx["msg"] = "Too many wrong tries. Wait 15 minutes and try again."
        return templates.TemplateResponse(request=request, name="member_reset_password.html", context=ctx)
    pw, pw2 = str(form.get("password", "")), str(form.get("password2", ""))
    member = await run(db.get_web_user, name) if name else None
    raw = await run(db.get_setting, f"pwreset:{member.username.lower()}", "") if member else ""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    good = bool(member and data and time.time() < float(data.get("exp", 0))
                and hmac.compare_digest(data.get("h", ""), _reset_key_hash(str(form.get("key", "")))))
    if not good:
        recent.append(time.time())
        _RESET_FAILS[ip] = recent
        ctx["msg"] = "That username and reset key don't match, or the key expired. Ask the admin for a new key."
    elif len(pw) < 8:
        ctx["msg"] = "Choose a password with at least 8 characters."
    elif pw != pw2:
        ctx["msg"] = "The two passwords don't match."
    else:
        await run(db.set_web_password, member.username, _hash_pw(pw))
        await run(db.set_setting, f"pwreset:{member.username.lower()}", "")
        _RESET_FAILS.pop(ip, None)
        ctx.update(ok=True, msg="Your password was changed. Log in with your new password on your usual device.")
        log.info("Member %s reset their password with a reset key", member.username)
    return templates.TemplateResponse(request=request, name="member_reset_password.html", context=ctx)


# ---------------- Auto clip finder ----------------

async def clipfinder_page(request):
    if not authed(request):
        return redirect("/login")
    qp = request.query_params
    tag, q, sort = qp.get("tag", "")[:60], qp.get("q", "")[:80], qp.get("sort", "new")
    starred, length, state = qp.get("starred") == "1", qp.get("len", ""), qp.get("state", "")
    info = await run(panel_info)
    role_opts = []
    if discord_bot.bot.is_ready():
        for gid in await run(db.allowed_guild_ids):
            g = discord_bot.bot.get_guild(int(gid))
            if g is None:
                continue
            top = g.me.top_role if g.me else None
            role_opts.append((g.name, [(f"{g.id}:{r.id}", r.name) for r in reversed(g.roles)
                                       if not r.is_default() and not r.managed and (top is None or r < top)]))
    chosen_role = f"{await run(db.get_setting, 'clipfinder_role_guild', '')}:{await run(db.get_setting, 'clipfinder_role', '')}"
    return templates.TemplateResponse(request=request, name="clipfinder.html", context={
        "access": await run(clipfinder.access_list), "role_opts": role_opts, "chosen_role": chosen_role,
        "servers": info.get("servers", []), "log_channel": await run(db.get_setting, "clipfinder_log_channel", ""),
        "daily": await run(db.get_setting, "clipfinder_daily", "10") or "10",
        "searches": await run(db.get_setting, "clipfinder_member_searches", "3") or "3",
        "auto_approve": await run(db.get_setting, "clipfinder_auto_approve", "0") == "1",
        "claimed": await run(clipfinder.claimed_count),
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "topics": await run(clipfinder.topics),
        "clips": await run(clipfinder.clips, tag, q, sort, starred, length, 300, state, "", qp.get("platform", "")),
        "tags": await run(clipfinder.tags), "total": await run(clipfinder.total),
        "units": await run(clipfinder.units_used), "unit_limit": clipfinder.DAILY_UNIT_LIMIT,
        "has_key": bool(clipfinder.api_key()), "status": clipfinder.STATUS,
        "review": await run(clipfinder.clips, "", "", "new", False, "", 100, "review"),
        "rank": await run(clipfinder.last_ranking, "owner"), "fmt_len": clipfinder.fmt_len,
        "f": {"tag": tag, "q": q, "sort": sort, "starred": starred, "len": length, "state": state,
              "platform": qp.get("platform", "")}})


async def clipfinder_topic(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    action = form.get("action", "add")
    tid = int(form.get("id") or 0)
    if action == "add":
        query = str(form.get("query", "")).strip()[:200]
        if not query:
            flash(request, "Type what to look for, for example: funny cat moments.")
            return redirect("/clip-finder")
        num = lambda k, d, lo, hi: max(lo, min(hi, int(form.get(k)))) if str(form.get(k) or "").isdigit() else d
        await run(lambda: clipfinder.add_topic(
            query=query, tag=str(form.get("tag", "")).strip()[:60] or query[:60],
            length=form.get("length") if form.get("length") in ("any", "short", "medium", "long") else "any",
            order=form.get("order") if form.get("order") in ("viewCount", "date", "relevance") else "viewCount",
            days=num("days", 30, 0, 3650), cc_only=1 if form.get("cc_only") else 0,
            raw_only=1 if form.get("raw_only") else 0,
            every_hours=num("every_hours", 12, 1, 168)))
        topic = (await run(clipfinder.topics))[0]
        if clipfinder.api_key():
            try:
                new = await run(clipfinder.run_topic, topic)
                flash(request, f"Added \"{query}\" and searched it now: {new} video(s) saved. It searches again every {topic.every_hours} hours.")
            except Exception as ex:
                flash(request, f"Added \"{query}\", but the first search failed: {ex}")
        else:
            flash(request, f"Added \"{query}\". Add YOUTUBE_API_KEY on Render so it can start searching.")
    elif action == "run":
        t = next((x for x in await run(clipfinder.topics) if x.id == tid), None)
        if t:
            try:
                new = await run(clipfinder.run_topic, t)
                flash(request, f"Searched \"{t.query}\": {new} new video(s) saved.")
            except Exception as ex:
                flash(request, f"Search failed: {ex}")
    elif action in ("pause", "resume"):
        await run(clipfinder.update_topic, tid, active=0 if action == "pause" else 1)
    elif action == "delete":
        await run(clipfinder.delete_topic, tid)
        flash(request, "Topic removed. The videos it found stay saved.")
    elif action == "grant":
        raw = str(form.get("discord_id", "")).strip()
        if not (raw.isdigit() and 15 <= len(raw) <= 22):
            flash(request, "Enter the member's Discord user ID (a 17 to 20 digit number).")
            return redirect("/clip-finder")
        uid = int(raw)
        if await run(clipfinder.has_access, uid):
            flash(request, f"{uid} already has Clip finder access.")
            return redirect("/clip-finder")
        key = await run(clipfinder.grant, uid, str(form.get("note", "")).strip())
        dm_ok = await _notify_member_action(
            uid, "Clip finder access",
            f"The owner gave you access to the Raw clips finder.\n\nYour key: {key}\n\n"
            "Log in to the member website, open Raw clips, and enter this key. It only works for your account.")
        flash(request, f"Access key for {uid}: {key}  ({'Sent to them by Discord DM.' if dm_ok else 'The DM could not be sent, so give it to them yourself.'})")
    elif action == "revoke":
        row = await run(clipfinder.revoke, tid)
        if row is not None:
            res = await clipfinder.set_role(int(row.discord_user_id), False) if row.redeemed_at else ""
            flash(request, f"Removed Clip finder access for {row.username or row.discord_user_id}" + (f" ({res})." if res else "."))
    elif action == "role":
        gid, _, rid = str(form.get("role", "")).partition(":")
        await run(db.set_setting, "clipfinder_role_guild", gid if gid.isdigit() else "")
        await run(db.set_setting, "clipfinder_role", rid if rid.isdigit() else "")
        flash(request, "Saved the role members get when they redeem Clip finder access." if rid else "No role will be given.")
    elif action == "settings":
        await run(db.set_setting, "clipfinder_log_channel", str(parse_id(form.get("channel")) or ""))
        raw = str(form.get("daily") or "10")
        await run(db.set_setting, "clipfinder_daily", str(max(1, min(200, int(raw)))) if raw.isdigit() else "10")
        await run(db.set_setting, "clipfinder_auto_approve", "1" if form.get("auto_approve") else "0")
        raw2 = str(form.get("searches") or "3")
        await run(db.set_setting, "clipfinder_member_searches", str(max(0, min(50, int(raw2)))) if raw2.isdigit() else "3")
        flash(request, "Saved the clip log channel and the daily limit.")
    return redirect("/clip-finder")


async def clipfinder_clip(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    cid = int(form.get("id") or 0)
    action = form.get("action", "")
    if action == "star":
        await run(clipfinder.set_clip, cid, starred=1)
    elif action == "unstar":
        await run(clipfinder.set_clip, cid, starred=0)
    elif action == "hide":
        await run(clipfinder.set_clip, cid, hidden=1)
    elif action == "release":
        await run(clipfinder.set_clip, cid, claimed_by="", claimed_uid=0, claimed_at=None)
    elif action == "approve":
        await run(clipfinder.set_clip, cid, approved=1)
    elif action == "reject":
        await run(clipfinder.set_clip, cid, hidden=1)
    elif action == "submit":
        clip, why = await run(clipfinder.submit_link, str(form.get("link", "")), str(form.get("tag", "")).strip(), "owner", True)
        flash(request, why if clip is None else f"Added {clip.platform_label} clip: {clip.title[:80]}")
    back = str(form.get("back", "/clip-finder"))
    return redirect(back if back.startswith("/clip-finder") else "/clip-finder")


async def member_clips_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    username = request.session.get("member", "")
    user = await run(db.get_web_user, username)
    uid = int(getattr(user, "discord_user_id", 0) or 0)
    if not await run(clipfinder.has_access, uid):
        resp = templates.TemplateResponse(request=request, name="member_clips.html", context={
            "locked": True, "username": username, "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
            "clips": [], "tags": [], "mine": False, "left": 0, "f": {}, "fmt_len": clipfinder.fmt_len,
            "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})
        _set_dev_cookie(resp, new)
        return resp
    qp = request.query_params
    tag, length, sort = qp.get("tag", "")[:60], qp.get("len", ""), qp.get("sort", "new")
    mine = qp.get("view") == "mine"
    platform = qp.get("platform", "") if qp.get("platform") in ("youtube", "tiktok", "instagram") else ""
    rows = await run(clipfinder.clips, "" if mine else tag, "", "claimed" if mine else sort, False,
                     "" if mine else length, 200, "" if mine else "free", username if mine else "",
                     "" if mine else platform)
    my_topics = await run(clipfinder.member_topics, username)
    search_limit = int(await run(db.get_setting, "clipfinder_member_searches", "3") or 3)
    searches_left = max(0, search_limit - await run(clipfinder.member_searches_today, username)
                        - await run(clipfinder.member_ranks_today, username))
    resp = templates.TemplateResponse(request=request, name="member_clips.html", context={
        "clips": rows, "tags": await run(clipfinder.tags), "mine": mine, "username": username,
        "my_topics": my_topics, "searches_left": searches_left, "search_limit": search_limit,
        "has_key": bool(clipfinder.api_key()), "rank": await run(clipfinder.last_ranking, f"m:{username}"),
        "ranks_left": max(0, search_limit - await run(clipfinder.member_searches_today, username)
                          - await run(clipfinder.member_ranks_today, username)),
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "left": max(0, int(await run(db.get_setting, "clipfinder_daily", "10") or 10) - await run(clipfinder.taken_today, username)),
        "f": {"tag": tag, "len": length, "sort": sort, "platform": platform}, "fmt_len": clipfinder.fmt_len,
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})
    _set_dev_cookie(resp, new)
    return resp


async def member_clip_take(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        flash(request, "The page expired. Try again.")
        return redirect("/watch/clips")
    username = request.session.get("member", "")
    acct = await run(db.get_web_user, username)
    if not await run(clipfinder.has_access, int(getattr(acct, "discord_user_id", 0) or 0)):
        flash(request, "Redeem your Clip finder key first.")
        return redirect("/watch/clips")
    limit = int(await run(db.get_setting, "clipfinder_daily", "10") or 10)
    if await run(clipfinder.taken_today, username) >= limit:
        flash(request, f"You already took {limit} clips in the last 24 hours. Come back later.")
        return redirect("/watch/clips")
    user = await run(db.get_web_user, username)
    uid = int(getattr(user, "discord_user_id", 0) or 0)
    clip, why = await run(clipfinder.claim, int(form.get("id") or 0), username, uid)
    if clip is None:
        flash(request, why)
        return redirect("/watch/clips")
    total = await run(clipfinder.claimed_count)
    mine = await run(clipfinder.member_clip_count, username)
    asyncio.create_task(clipfinder.post_claim_log(clip, username, uid, total, mine))
    flash(request, f"It's yours: \"{clip.title[:80]}\". Nobody else can take it now. Find it under My clips.")
    return redirect("/watch/clips?view=mine")


_CLIP_REDEEM_FAILS: dict = {}


async def member_clip_redeem(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        flash(request, "The page expired. Try again.")
        return redirect("/watch/clips")
    username = request.session.get("member", "")
    recent = [t for t in _CLIP_REDEEM_FAILS.get(username, []) if time.time() - t < 900]
    if len(recent) >= 5:
        flash(request, "Too many wrong keys. Wait 15 minutes and try again.")
        return redirect("/watch/clips")
    user = await run(db.get_web_user, username)
    uid = int(getattr(user, "discord_user_id", 0) or 0)
    row, why = await run(clipfinder.redeem, uid, str(form.get("key", "")), username)
    if row is None:
        recent.append(time.time())
        _CLIP_REDEEM_FAILS[username] = recent
        flash(request, why)
        return redirect("/watch/clips")
    res = await clipfinder.set_role(uid, True)
    await run(clipfinder.set_role_note, row.id, res)
    log.info("Clip finder access redeemed by %s (%s): %s", username, uid, res)
    flash(request, "Access unlocked. Welcome to Raw clips!" + (" Your Discord role was added." if res == "role given" else ""))
    return redirect("/watch/clips")


async def member_clip_search(request):
    """A member types what clips they want; it searches now and keeps searching daily for them."""
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        flash(request, "The page expired. Try again.")
        return redirect("/watch/clips")
    username = request.session.get("member", "")
    acct = await run(db.get_web_user, username)
    if not await run(clipfinder.has_access, int(getattr(acct, "discord_user_id", 0) or 0)):
        flash(request, "Redeem your Clip finder key first.")
        return redirect("/watch/clips")
    if form.get("action") == "remove":
        await run(clipfinder.delete_member_topic, int(form.get("id") or 0), username)
        flash(request, "Stopped that search. Clips it already found stay.")
        return redirect("/watch/clips")
    query = re.sub(r"\s+", " ", str(form.get("query", ""))).strip()[:120]
    if len(query) < 3:
        flash(request, "Type what clips you want, for example: funny cat moments.")
        return redirect("/watch/clips")
    if not clipfinder.api_key():
        flash(request, "The clip finder isn't switched on yet. Ask the owner.")
        return redirect("/watch/clips")
    limit = int(await run(db.get_setting, "clipfinder_member_searches", "3") or 3)
    if await run(clipfinder.member_searches_today, username) >= limit:
        flash(request, f"You used your {limit} searches for today. Your searches keep finding new clips every day on their own.")
        return redirect("/watch/clips")
    topic = await run(clipfinder.add_member_topic, username, query, str(form.get("length", "short")))
    try:
        found = await run(clipfinder.run_topic, topic)
        flash(request, f"Searched \"{query}\": {found} new clean clip(s) found. It keeps looking every day for you.")
    except Exception as ex:
        msg = str(ex)
        flash(request, "The finder hit today's YouTube limit. Try again tomorrow." if "quota" in msg.lower()
              else "The search didn't work right now. Try again in a few minutes.")
        log.warning("Member clip search by %s failed: %s", username, msg)
    from urllib.parse import quote
    return redirect("/watch/clips?tag=" + quote(query[:60]))


async def clipfinder_rank(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    query = str(form.get("query", "")).strip()
    if len(query) < 2:
        flash(request, "Type a niche, for example: dog fails.")
        return redirect("/clip-finder")
    try:
        n = await run(clipfinder.ranking, query, int(form.get("days") or 14), "owner", form.get("raw", "1") == "1")
        flash(request, f"Ranking ready: Top {n} for \"{query}\"." if n else f"No raw clips made the list for \"{query}\". Try a broader niche.")
    except Exception as ex:
        flash(request, f"Ranking failed: {str(ex)[:160]}")
    return redirect("/clip-finder#ranking")


async def member_clip_rank(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        flash(request, "The page expired. Try again.")
        return redirect("/watch/clips")
    username = request.session.get("member", "")
    acct = await run(db.get_web_user, username)
    if not await run(clipfinder.has_access, int(getattr(acct, "discord_user_id", 0) or 0)):
        flash(request, "Redeem your Clip finder key first.")
        return redirect("/watch/clips")
    query = re.sub(r"\s+", " ", str(form.get("query", ""))).strip()[:120]
    if len(query) < 2:
        flash(request, "Type a niche, for example: dog fails.")
        return redirect("/watch/clips")
    limit = int(await run(db.get_setting, "clipfinder_member_searches", "3") or 3)
    used = await run(clipfinder.member_searches_today, username) + await run(clipfinder.member_ranks_today, username)
    if used >= limit:
        flash(request, f"You used your {limit} searches for today. Try again tomorrow.")
        return redirect("/watch/clips")
    if not clipfinder.api_key():
        flash(request, "The clip finder isn't switched on yet. Ask the owner.")
        return redirect("/watch/clips")
    try:
        n = await run(clipfinder.ranking, query, int(form.get("days") or 14), f"m:{username}")
        await run(clipfinder.count_member_rank, username)
        flash(request, f"Your Top {n} for \"{query}\" is ready below. Take the clips you'll use." if n
              else f"No raw clips made the list for \"{query}\". Try a broader niche.")
    except Exception as ex:
        flash(request, "The finder hit today's YouTube limit. Try again tomorrow." if "quota" in str(ex).lower()
              else "The ranking didn't work right now. Try again in a few minutes.")
        log.warning("Member ranking by %s failed: %s", username, ex)
    return redirect("/watch/clips#ranking")


async def member_clip_submit(request):
    """A member adds a TikTok, Instagram or YouTube link; the owner approves it before others see it."""
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        flash(request, "The page expired. Try again.")
        return redirect("/watch/clips")
    username = request.session.get("member", "")
    acct = await run(db.get_web_user, username)
    if not await run(clipfinder.has_access, int(getattr(acct, "discord_user_id", 0) or 0)):
        flash(request, "Redeem your Clip finder key first.")
        return redirect("/watch/clips")
    auto = await run(db.get_setting, "clipfinder_auto_approve", "0") == "1"
    clip, why = await run(clipfinder.submit_link, str(form.get("link", "")), str(form.get("tag", "")).strip(), username, auto)
    if clip is None:
        flash(request, why)
    else:
        flash(request, f"Thanks! Your {clip.platform_label} clip was added." if auto
              else f"Thanks! Your {clip.platform_label} clip was sent to the owner. It shows up after approval.")
    return redirect("/watch/clips")


# ---------------- Top YouTube channels by niche ----------------

async def ytchannels_page(request):
    if not authed(request):
        return redirect("/login")
    qp = request.query_params
    niche, sort, q = qp.get("niche", "")[:60], qp.get("sort", "subs"), qp.get("q", "")[:60]
    ns = await run(ytchannels.niches)
    return templates.TemplateResponse(request=request, name="ytchannels.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None), "admin": True,
        "rows": await run(ytchannels.ranking, niche, sort, q, 300), "niches": ns, "counts": await run(ytchannels.counts),
        "runs": {n: ytchannels.last_run(n) for n in ns}, "has_key": bool(clipfinder.api_key()),
        "units": await run(clipfinder.units_used), "unit_limit": clipfinder.DAILY_UNIT_LIMIT,
        "f": {"niche": niche, "sort": sort, "q": q}})


async def ytchannels_action(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    action = form.get("action", "")
    niche = str(form.get("niche", "")).strip()[:60]
    ns = await run(ytchannels.niches)
    if action == "find":
        try:
            new = await run(ytchannels.find, niche)
            flash(request, f"Searched {niche}: {new} new channel(s) added. Numbers of known channels were refreshed.")
        except Exception as ex:
            flash(request, f"Search failed: {ex}")
    elif action == "add_niche":
        queries = [q.strip()[:120] for q in str(form.get("queries", "")).split(",") if q.strip()][:6]
        if niche and queries:
            ns[niche] = queries
            await run(ytchannels.save_niches, ns)
            flash(request, f"Added the niche {niche}. Press Find to search it.")
        else:
            flash(request, "Give the niche a name and at least one search, separated by commas.")
    elif action == "remove_niche":
        ns.pop(niche, None)
        await run(ytchannels.save_niches, ns)
        flash(request, f"Removed the niche {niche}. Its channels stay listed.")
    elif action == "reset_niches":
        await run(ytchannels.save_niches, dict(ytchannels.DEFAULT_NICHES))
        flash(request, "Restored the suggested niches.")
    elif action == "hide":
        await run(ytchannels.hide, int(form.get("id") or 0))
    elif action == "set_niche":
        await run(ytchannels.set_niche, int(form.get("id") or 0), niche)
    back = str(form.get("back", "/top-channels"))
    return redirect(back if back.startswith("/top-channels") else "/top-channels")


async def member_ytchannels_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    username = request.session.get("member", "")
    acct = await run(db.get_web_user, username)
    if not await run(clipfinder.has_access, int(getattr(acct, "discord_user_id", 0) or 0)):
        flash(request, "Unlock Raw clips with your key to see Top channels.")
        return redirect("/watch/clips")
    qp = request.query_params
    niche, sort, q = qp.get("niche", "")[:60], qp.get("sort", "subs"), qp.get("q", "")[:60]
    ns = await run(ytchannels.niches)
    resp = templates.TemplateResponse(request=request, name="member_ytchannels.html", context={
        "admin": False, "rows": await run(ytchannels.ranking, niche, sort, q, 200), "niches": ns,
        "counts": await run(ytchannels.counts), "f": {"niche": niche, "sort": sort, "q": q},
        "username": username, "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})
    _set_dev_cookie(resp, new)
    return resp


async def index(request):
    if not authed(request):
        # Members must never land on the owner panel. Send them to the tutorials,
        # or the member login if they aren't signed in. The admin panel stays at /login.
        if request.scope.get("via_admin_path"):
            return redirect("/login")          # the secret admin address leads to the admin login only
        return redirect("/watch" if member_authed(request) else "/members/login")
    data = await run(db.overview)
    snap = _bot_snapshot()
    ready = snap["online"]
    bot_info = {
        "online": ready,
        "name": snap["name"],
        "guilds": snap["guilds"],
        "ping": snap["ping"],
        "remote": snap["remote"],
        "reason": "" if ready else await run(discord_bot.connection_reason),
        "discord_wait": 0 if ready else await run(discord_bot.discord_wait_active),
    }
    members = data["members"]
    ticket_servers = data["servers"]
    ticket_gid = ticket_servers[0].guild_id if ticket_servers else 0
    ticket_config = {
        "guild_id": ticket_gid,
        "panel_ch": await run(db.get_setting, f"tkt_panel_ch:{ticket_gid}", "") if ticket_gid else "",
        "yta_cat": await run(db.get_setting, f"tkt_cat_yta:{ticket_gid}", "") if ticket_gid else "",
        "fba_cat": await run(db.get_setting, f"tkt_cat_fba:{ticket_gid}", "") if ticket_gid else "",
        "mod_role": await run(db.get_setting, f"tkt_mod_role:{ticket_gid}", "") if ticket_gid else "",
        "staff_ch": await run(db.get_setting, f"tkt_staff_ch:{ticket_gid}", "") if ticket_gid else "",
    }
    ticket_counts = await run(db.ticket_stats)
    tok, tok_source = await run(discord_bot.current_token)
    token_info = {"source": tok_source, "tail": tok[-4:] if len(tok) >= 12 else "",
                  "rejected": bool(discord_bot.TOKEN_STATE.get("rejected")) and not ready}
    ctx = {
        "csrf": csrf_token(request),
        "flash": request.session.pop("flash", None),
        "bot": bot_info,
        "token_info": token_info,
        "servers": data["servers"],
        "members": members,
        "pending": [m for m in members if m.status == "pending"],
        "approved_count": sum(1 for m in members if m.status == "approved"),
        "gen24": data["gen24"],
        "jobs": data["jobs"],
        "tz": TZ_LABEL,
        "regs_total": data.get("regs_total", 0),
        "regs_pending": data.get("regs_pending", 0),
        "prompts_total": await run(db.prompt_use_total),
        "ticket_config": ticket_config,
        "ticket_counts": ticket_counts,
        "maintenance": await run(db.get_setting, "site_maintenance", "0") == "1",
        "whop_alert_channel": (await run(db.get_setting, "whop_alert_channel_id", "")) or os.getenv("WHOP_ALERT_CHANNEL_ID", ""),
        "whop_campaign_history": json.loads(await run(db.get_setting, "whop_campaign_history", "[]") or "[]"),
    }
    return templates.TemplateResponse(request=request, name="index.html", context=ctx)


async def whop_campaigns_page(request):
    if not authed(request):
        return redirect("/login")
    raw = await run(db.get_setting, "whop_campaign_history", "[]") or "[]"
    try:
        history = json.loads(raw)
        if not isinstance(history, list): history = []
    except Exception:
        history = []
    channel = (await run(db.get_setting, "whop_alert_channel_id", "")) or os.getenv("WHOP_ALERT_CHANNEL_ID", "1503533198729154604")
    # Who the "kick everyone without a redeemed ID" button would remove, per approved server.
    kick_servers = []
    try:
        if _bot_online():
            now = time.time()
            for g in discord_bot.bot.guilds:
                if g.id not in discord_bot.ALLOWED_GUILDS_CACHE:
                    continue
                stats: dict = {}
                targets = await discord_bot.unredeemed_members(g, stats)
                job = discord_bot.MANUAL_KICK_JOBS.get(g.id)
                job_view = None
                if job:
                    job_view = {k: job.get(k) for k in ("state", "reason", "delay", "kicked", "failed", "total", "note")}
                    job_view["remaining"] = max(0, int(job.get("run_at", now) - now))
                kick_servers.append({
                    "id": str(g.id), "name": g.name, "count": len(targets), "stats": stats,
                    "preview": [m.display_name for m in targets[:15]],
                    "can_kick": bool(g.me and g.me.guild_permissions.kick_members),
                    "job": job_view,
                })
    except Exception:
        log.exception("Could not build the no-ID kick list")
    return templates.TemplateResponse(request=request, name="whop.html", context={
        "kick_servers": kick_servers,
        "vyro_dest": await run(db.get_setting, vyro_relay.DEST_KEY, ""),
        "vyro_history": [dict(h, when=dt.datetime.fromtimestamp(float(h.get("relayed_at") or 0), tz=TZ).strftime("%b %d · %I:%M %p"))
                         for h in vyro_relay._load(vyro_relay.HISTORY_KEY, [])[:10]],
        "vyro_error": vyro_relay.STATUS.get("last_error", ""),
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "whop_alert_channel": channel, "whop_campaign_report_channel_id": (await run(db.get_setting, "whop_campaign_report_channel_id", "")) or os.getenv("WHOP_CAMPAIGN_REPORT_CHANNEL_ID", "1503533198729154604"), "whop_redeemed_report_channel_id": (await run(db.get_setting, "whop_redeemed_report_channel_id", "")) or "", "share_link_log_channel": (await run(db.get_setting, "share_link_log_channel_id", "")) or os.getenv("SHARE_LINK_LOG_CHANNEL_ID", "1578263649154502736"), "whop_active_report_interval_hours": max(1, int((await run(db.get_setting, "whop_active_report_interval_seconds", "21600")) or "21600") // 3600),
        "redeem_auto_kick_enabled": (await run(db.get_setting, "redeem_auto_kick_enabled", "0")) == "1",
        "redeem_grace_hours": await run(db.get_setting, "redeem_auto_kick_grace_hours", "24"), "whop_campaign_history": history,
        "rules_auto_channel": await run(db.get_setting, "whop_rules_auto_channel", ""), "rules_auto_interval_hours": max(1, min(24, int(await run(db.get_setting, "whop_rules_auto_interval_hours", "24") or "24"))), "rules_auto_enabled": (await run(db.get_setting, "whop_rules_auto_enabled", "0")) == "1", "rules_auto_message": await run(db.get_setting, "whop_rules_auto_message", "**SERVER RULES — NOTICE**\n**Member Information**\nApplies To: All Members\n**Rules**\n• No leaking private content\n• No sharing restricted links or keys\n• No exposing private member information\n**Enforcement**\nWarning / Timeout / Kick / Ban\n**Security Notice**\nLeak private information and risk having your own information exposed in return."),
        "whop_monitor_status": {**_WHOP_MONITOR_STATUS, "last_attempt_display": (dt.datetime.fromtimestamp(_WHOP_MONITOR_STATUS["last_attempt"], TZ).strftime("%Y-%m-%d %H:%M:%S %Z") if _WHOP_MONITOR_STATUS.get("last_attempt") else "Never"), "last_poll_display": (dt.datetime.fromtimestamp(_WHOP_MONITOR_STATUS["last_poll"], TZ).strftime("%Y-%m-%d %H:%M:%S %Z") if _WHOP_MONITOR_STATUS.get("last_poll") else "Never"), "last_success_display": (dt.datetime.fromtimestamp(_WHOP_MONITOR_STATUS["last_success"], TZ).strftime("%Y-%m-%d %H:%M:%S %Z") if _WHOP_MONITOR_STATUS.get("last_success") else "Never")}, "whop_monitor_poll_seconds": max(180, int(os.getenv("WHOP_ALERT_POLL_SECONDS", "300"))),
        "nav_path": "/whop-campaigns",
    })


_BOT_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{20,}")


async def bot_token_save(request):
    """Save (or remove) the Discord bot token from the Overview page, then reconnect with it."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    if str(form.get("action", "")) == "retry":
        if await discord_bot.request_token_reconnect():
            flash(request, "Trying to connect to Discord now.")
        else:
            flash(request, "Discord asked this server to wait before logging in again, so the bot won't knock early "
                           f"(that only extends the block). {await run(discord_bot.connection_reason)}; it reconnects by itself then.")
        return redirect("/dashboard#bot-token")
    if str(form.get("action", "")) == "remove":
        await run(db.set_setting, discord_bot.TOKEN_SETTING, "")
        flash(request, "Saved token removed. The bot now uses DISCORD_TOKEN from Render." if discord_bot.TOKEN
              else "Saved token removed. There's no DISCORD_TOKEN on Render either, so the bot will stay offline.")
    else:
        token = str(form.get("token", "")).strip().strip('"').strip("'")
        if token.lower().startswith("bot "):
            token = token[4:].strip()
        if not _BOT_TOKEN_RE.fullmatch(token):
            flash(request, "That doesn't look like a Discord bot token. In the Discord Developer Portal open your "
                           "application, go to Bot, press Reset Token, and copy the whole token.")
            return redirect("/dashboard#bot-token")
        await run(db.set_setting, discord_bot.TOKEN_SETTING, token)
        if await discord_bot.request_token_reconnect():
            flash(request, "Token saved. The bot is reconnecting with it now.")
        else:
            flash(request, "Token saved. Discord asked this server to wait before logging in again, so the bot will use "
                           f"the new token at its next allowed try ({await run(discord_bot.connection_reason)}).")
        return redirect("/dashboard#bot-token")
    await discord_bot.request_token_reconnect()
    return redirect("/dashboard#bot-token")


async def vyro_relay_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    channel = str(form.get("channel_id", "")).strip()
    if not (channel.isdigit() and 15 <= len(channel) <= 20):
        flash(request, "Enter a valid Discord channel ID for Vyro campaign alerts.")
        return redirect("/whop-campaigns#vyro-relay")
    await run(db.set_setting, vyro_relay.DEST_KEY, channel)
    flash(request, "Vyro campaign alert channel saved.")
    return redirect("/whop-campaigns#vyro-relay")


async def admin_home(request):
    """Website 3 home: maintenance switch for the members website + shortcuts."""
    if not authed(request):
        return redirect("/login")
    ctx = {"csrf": csrf_token(request), "flash": request.session.pop("flash", None), "nav_path": "/admin-home",
           "maintenance": await run(db.get_setting, "site_maintenance", "0") == "1"}
    return templates.TemplateResponse(request=request, name="admin_home.html", context=ctx)


async def tickets_panel_post(request):
    """Website version of /ticketpanel: post the Open-a-ticket panel in the saved panel channel."""
    import discord
    import tickets
    form, resp = await guarded_post(request)
    if resp:
        return resp
    back = "/tickets" if "/tickets" in (request.headers.get("referer") or "") else "/dashboard"
    b = discord_bot.bot
    if not b.is_ready():
        flash(request, "The bot isn't connected to Discord right now. Try again once it's Online.")
        return redirect(back)
    gid = _one_guild_id()
    cid = await run(tickets.panel_ch, gid) if gid else 0
    ch = b.get_channel(cid) if cid else None
    if ch is None:
        flash(request, "Save a ticket panel channel ID first (Ticket channel configuration), then post the panel.")
        return redirect(back)
    e, v = tickets.panel_message()
    try:
        await ch.send(embed=e, view=v)
    except discord.Forbidden:
        flash(request, f"The bot can't post in #{ch.name}. Give it View Channel, Send Messages and Embed Links there.")
        return redirect(back)
    except discord.HTTPException as ex:
        flash(request, f"Discord refused the post ({ex.status}). If it says 429, Discord is limiting the bot; try later.")
        return redirect(back)
    flash(request, f"Ticket panel posted in #{ch.name}.")
    return redirect(back)


async def commands_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    name = str(form.get("name", "")).strip()
    enabled = str(form.get("enabled", "")) == "1"
    known = {c["name"] for c in await run(discord_bot.list_commands)}
    if name not in known:
        flash(request, "That command doesn't exist.")
        return redirect("/commands")
    await run(discord_bot.set_command_enabled, name, enabled)
    msg = f"/{name} turned {'on' if enabled else 'off'}."
    if discord_bot.bot.is_ready():
        try:
            await discord_bot.resync_commands()
            msg += " Discord is updated (it can take up to a minute to show)."
        except Exception:
            log.exception("Resync after toggling a command failed")
            msg += " Saved, but syncing to Discord failed; use Resync slash commands."
    else:
        msg += " It takes effect in Discord the next time the bot connects."
    flash(request, msg)
    return redirect("/commands")


async def commands_resync(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    try:
        message = await discord_bot.resync_commands()
    except Exception as ex:
        log.exception("Command resync failed")
        message = f"Couldn't sync the commands: {type(ex).__name__}. Check the bot's logs."
    flash(request, message)
    return redirect("/commands" if "/commands" in (request.headers.get("referer") or "") else "/dashboard#bot-token")


async def vyro_relay_test(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    if not discord_bot.bot.is_ready():
        flash(request, "The bot is offline right now, so it can't post the test. Try again once it shows Online.")
    elif await vyro_relay.send(discord_bot.bot, vyro_relay.parse(vyro_relay.SAMPLE), test=True):
        flash(request, "Test post sent to your announce channel. Check it in Discord.")
    else:
        flash(request, vyro_relay.STATUS.get("last_error") or "Couldn't send the test post.")
    return redirect("/whop-campaigns#vyro-relay")


async def redeem_kick_run(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    reason = " ".join(str(form.get("reason", "")).split())[:400]
    try:
        delay = int(str(form.get("delay", "")).strip())
    except ValueError:
        delay = 0
    if not gid or gid not in discord_bot.ALLOWED_GUILDS_CACHE or discord_bot.bot.get_guild(gid) is None:
        flash(request, "That server isn't available to the bot right now.")
    elif not reason:
        flash(request, "Enter a reason. Each member gets it by DM before they're kicked.")
    elif not 30 <= delay <= 120:
        flash(request, "Pick a countdown between 30 seconds and 2 minutes.")
    else:
        _ok, message = discord_bot.schedule_manual_kick(gid, reason, delay)
        flash(request, message)
    return redirect("/whop-campaigns#redeem-kick")


async def redeem_kick_cancel(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if discord_bot.cancel_manual_kick(gid):
        flash(request, "Kick cancelled. Anyone already removed stays removed.")
    else:
        flash(request, "There was no kick to cancel.")
    return redirect("/whop-campaigns#redeem-kick")


async def tickets_page(request):
    if not authed(request):
        return redirect("/login")
    data = await run(db.overview)
    servers = data["servers"]
    gid = parse_id(request.query_params.get("guild_id")) or (servers[0].guild_id if servers else 0)
    ticket_config = {
        "guild_id": gid,
        "panel_ch": await run(db.get_setting, f"tkt_panel_ch:{gid}", "") if gid else "",
        "yta_cat": await run(db.get_setting, f"tkt_cat_yta:{gid}", "") if gid else "",
        "fba_cat": await run(db.get_setting, f"tkt_cat_fba:{gid}", "") if gid else "",
        "mod_role": await run(db.get_setting, f"tkt_mod_role:{gid}", "") if gid else "",
        "mod_role2": await run(db.get_setting, f"tkt_mod_role2:{gid}", "") if gid else "",
        "staff_ch": await run(db.get_setting, f"tkt_staff_ch:{gid}", "") if gid else "",
        "ai_on": (await run(db.get_setting, f"tkt_ai_on:{gid}", "1") != "0") if gid else False,
        "ai_model": await run(db.get_setting, f"tkt_ai_model:{gid}", "") if gid else "",
        "ai_system": await run(db.get_setting, f"tkt_sys:{gid}", "") if gid else "",
        "ai_key_set": bool(await run(db.get_setting, f"tkt_ai_key:{gid}", "")) if gid else False,
        "ai_model_set": bool((await run(db.get_setting, f"tkt_ai_model:{gid}", "")).strip()) if gid else False,
    }
    return templates.TemplateResponse(request=request, name="tickets.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "servers": servers, "ticket_config": ticket_config,
        "ticket_counts": await run(db.ticket_stats), "nav_path": "/tickets",
    })


# ---------- access codes (owner-issued unlock codes) ----------
async def codes_page(request):
    if not authed(request):
        return redirect("/login")
    data = await run(db.overview)
    servers = data["servers"]
    gid = parse_id(request.query_params.get("guild_id")) or (servers[0].guild_id if servers else 0)
    codes = await run(db.list_access_codes, gid or None, 300)
    counts = await run(db.access_code_counts, gid or None)
    rpanel_ch = await run(db.get_setting, f"rpanel_ch:{gid}", "") if gid else ""
    redeem_log_ch = await run(db.get_setting, f"redeem_log_ch:{gid}", "") if gid else ""
    redeem_log_on = (await run(db.get_setting, f"redeem_log_on:{gid}", "0") == "1") if gid else False
    whop_access_role = await run(db.get_setting, f"whop_access_role:{gid}", "") if gid else ""
    whop_access_channel = await run(db.get_setting, f"whop_access_channel:{gid}", "") if gid else ""
    now = db.utcnow()
    ttl = security.ACCESS_CODE_TTL
    expired_ids = {c.id for c in codes if c.used_at is None and c.created_at is not None
                   and (now - c.created_at).total_seconds() > ttl}
    return templates.TemplateResponse(request=request, name="codes.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "servers": servers, "gid": gid, "codes": codes, "counts": counts,
        "rpanel_ch": rpanel_ch, "new_code": request.session.pop("new_code", None),
        "redeem_log_ch": redeem_log_ch, "redeem_log_on": redeem_log_on,
        "whop_access_role": whop_access_role, "whop_access_channel": whop_access_channel,
        "expired_ids": expired_ids, "ttl_mins": max(1, ttl // 60),
        "nav_path": "/codes", "tz": TZ_LABEL,
    })


async def codes_log_save(request):
    """Save the owner-selected Discord channel for successful redeem notifications."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    channel_id = str(form.get("channel", "")).strip()
    enabled = str(form.get("enabled", "")) == "1"
    if not gid or gid not in await run(db.allowed_guild_ids):
        flash(request, "Choose an approved server first.")
        return redirect("/codes")
    if enabled:
        if not channel_id.isdigit():
            flash(request, "Enter a valid Discord channel ID or turn off Discord notifications.")
            return redirect(f"/codes?guild_id={gid}")
        import discord
        channel = discord_bot.bot.get_channel(int(channel_id)) if discord_bot.bot.is_ready() else None
        if channel is None and discord_bot.bot.is_ready():
            try:
                channel = await discord_bot.bot.fetch_channel(int(channel_id))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if channel is None or getattr(getattr(channel, "guild", None), "id", None) != gid or not hasattr(channel, "send"):
            flash(request, "That channel is unavailable or does not belong to the selected server.")
            return redirect(f"/codes?guild_id={gid}")
    await run(db.set_setting, f"redeem_log_ch:{gid}", channel_id if enabled else "")
    await run(db.set_setting, f"redeem_log_on:{gid}", "1" if enabled else "0")
    flash(request, "Redeem Logcat settings saved.")
    return redirect(f"/codes?guild_id={gid}")


async def whop_access_save(request):
    """Configure the role/channel gate granted after a successful access-code redemption."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    role_id = str(form.get("role_id", "")).strip()
    channel_id = str(form.get("channel_id", "")).strip()
    if not gid or gid not in await run(db.allowed_guild_ids):
        flash(request, "Choose an approved server first.")
        return redirect("/codes")
    if not role_id.isdigit() or not channel_id.isdigit():
        flash(request, "Enter both a valid Role ID and Channel ID.")
        return redirect(f"/codes?guild_id={gid}")
    guild = discord_bot.bot.get_guild(gid) if discord_bot.bot.is_ready() else None
    if guild is None:
        flash(request, "Bot is offline or the selected server is unavailable.")
        return redirect(f"/codes?guild_id={gid}")
    role = guild.get_role(int(role_id))
    channel = guild.get_channel(int(channel_id))
    if role is None or channel is None:
        flash(request, "Role ID or Channel ID was not found in the selected server.")
        return redirect(f"/codes?guild_id={gid}")
    if role.is_default() or role.managed:
        flash(request, "Choose a normal assignable server role, not @everyone or a managed integration role.")
        return redirect(f"/codes?guild_id={gid}")
    await run(db.set_setting, f"whop_access_role:{gid}", role_id)
    await run(db.set_setting, f"whop_access_channel:{gid}", channel_id)
    flash(request, "Whop redeem access settings saved. Members will receive this role after successful redemption.")
    return redirect(f"/codes?guild_id={gid}")

async def web_access_redeem(request):
    """Website redemption alternative for owner-issued, Discord-ID-bound access codes.
    Only this route records the browser/server-observed IP; Discord redemptions have no IP API."""
    if request.method == "GET":
        csrf = csrf_token(request)
        flash_msg = request.session.pop("flash", None)
        q = request.query_params
        try:
            lu, lg, lts = int(q.get("u") or 0), int(q.get("g") or 0), int(q.get("ts") or 0)
        except ValueError:
            lu = lg = lts = 0
        if lu and prompt_commands.check_redeem_link(lg, lu, lts, q.get("t", "")):
            request.session["redeem_link"] = {"u": lu, "g": lg}   # opened from the Discord button
        link = request.session.get("redeem_link") or {}
        done = request.session.get("redeem_done")
        if not done and link.get("u") and link.get("g"):
            if await run(db.is_registered_approved, int(link["g"]), int(link["u"])):
                done = {"u": int(link["u"]), "already": True}
        if done:
            title = "You already redeemed" if done.get("already") else "Redeem complete"
            note = ("This Discord account already redeemed its key, so there's nothing left to do here."
                    if done.get("already") else "Your key is redeemed and your access is now active.")
            extra = ("<p style='padding:12px;background:#25314b;border-radius:10px'>" + html_escape(str(flash_msg)) + "</p>"
                     if flash_msg and not str(flash_msg).startswith("Redeemed successfully") else "")
            page = ("""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>""" + title + """</title><body style="margin:0;background:#0b1020;color:#edf2ff;font:16px system-ui;display:grid;place-items:center;min-height:100vh;padding:20px;box-sizing:border-box">
<main style="width:min(520px,100%);background:#151d32;border:1px solid #2f7d55;border-radius:18px;padding:28px;box-sizing:border-box">
<div style="font-size:44px;line-height:1">✅</div><h1 style="margin:10px 0 8px">""" + title + """</h1>
<p style="margin:0 0 14px">""" + note + """ You don't need to redeem again.</p>""" + extra + """
<p style="padding:12px;background:#183a2a;border-radius:10px;margin:0 0 18px"><b>Next:</b> create your website account or log in to the member area to start.</p>
<a href="/members/login" style="display:block;text-align:center;padding:13px;border-radius:10px;background:#2f9e63;color:white;font-weight:700;text-decoration:none">Go to member login</a>
<p class="small" style="margin:16px 0 0;color:#aab4ff;font-size:14px">Redeeming for a different Discord account? <a style="color:#aab4ff" href="/redeem?new=1">Use another key</a></p>
</main></body></html>""")
            if request.query_params.get("new") == "1":
                request.session.pop("redeem_done", None)
                request.session.pop("redeem_link", None)
                return redirect("/redeem")
            return HTMLResponse(page, headers={"Cache-Control": "no-store"})
        if link.get("u"):
            uid_field = ("<p style='padding:12px;background:#25314b;border-radius:10px'>Redeeming for Discord ID <b>"
                         + str(int(link["u"])) + "</b></p><input type='hidden' name='discord_id' value='"
                         + str(int(link["u"])) + "'>")
        else:
            uid_field = ("<label>Discord User ID<br><input name=\"discord_id\" inputmode=\"numeric\" pattern=\"[0-9]{15,22}\" "
                         "required style=\"width:100%;padding:12px;margin:8px 0 16px;box-sizing:border-box\"></label>")
        page = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Redeem access key</title><body style="margin:0;background:#0b1020;color:#edf2ff;font:16px system-ui;display:grid;place-items:center;min-height:100vh;padding:20px;box-sizing:border-box">
<main style="width:min(520px,100%);background:#151d32;border:1px solid #34415f;border-radius:18px;padding:28px;box-sizing:border-box">
<h1>Redeem access key</h1><p>Enter the one-time key issued to your Discord account. Your key must be assigned to the Discord ID you enter.</p>"""
        if flash_msg:
            page += "<p style='padding:12px;background:#25314b;border-radius:10px'>" + html_escape(str(flash_msg)) + "</p>"
        page += """<form method="post" action="/redeem"><input type="hidden" name="csrf" value=""" + json.dumps(csrf) + """>""" + uid_field + """
<label>One-time access key<br><input name="code" maxlength="40" autocomplete="one-time-code" required style="width:100%;padding:12px;margin:8px 0 18px;box-sizing:border-box"></label>
<button style="width:100%;padding:13px;border:0;border-radius:10px;background:#5268e8;color:white;font-weight:700">Redeem key</button></form>
<p><a style="color:#aab4ff" href="/members/login">Member login</a></p></main></body></html>"""
        return HTMLResponse(page, headers={"Cache-Control":"no-store"})
    form, resp = await public_post(request)
    if resp:
        return resp
    ip = _client_ip(request)
    if _too_many("access-redeem:" + ip, limit=6, window=300):
        flash(request, "Too many attempts. Wait five minutes and try again.")
        return redirect("/redeem")
    raw_uid = str(form.get("discord_id", "")).strip()
    if not raw_uid.isdigit() or not 15 <= len(raw_uid) <= 22:
        flash(request, "Enter a valid Discord User ID.")
        return redirect("/redeem")
    uid = int(raw_uid)
    code = str(form.get("code", "")).strip()
    norm = security.normalize_access_code(code)
    binding = await run(db.access_code_binding, security._hash_code(norm))
    if binding is None:
        for g in await run(db.allowed_guild_ids):
            if await run(db.is_registered_approved, g, uid):
                request.session["redeem_done"] = {"u": uid, "already": True}
                return redirect("/redeem")
        flash(request, "That key is invalid, expired, or already redeemed.")
        return redirect("/redeem")
    bound_uid, gid = binding
    if not bound_uid or bound_uid != uid:
        flash(request, "This key is not assigned to the Discord ID entered. Use the account it was issued to.")
        return redirect("/redeem")
    if not gid:
        flash(request, "This key has no server assignment. Ask the owner to issue a server-specific key.")
        return redirect("/redeem")
    try:
        target = discord_bot.bot.get_user(uid) or await discord_bot.bot.fetch_user(uid)
        display_name = str(target)
    except Exception:
        display_name = str(uid)
    ok, message, number = await run(security.redeem_access_code_sync, code, uid, display_name, gid, ip)
    if ok:
        request.session.pop("redeem_link", None)
        request.session["redeem_done"] = {"u": uid}
        if discord_bot.bot.is_ready():
            try:
                extra = await prompt_commands.after_web_redeem(gid, uid, code, number or 0, ip)
            except Exception:
                log.exception("Follow-up after website redeem failed")
                extra = ""
            if extra:
                message = (message or "") + extra
        # Explicit second committed write/readback: catches ORM/schema/route regressions
        # and avoids silently showing success while the audit field remains blank.
        code_hash = security._hash_code(norm)
        wrote = await run(db.set_access_code_ip, code_hash, ip)
        stored_ip = await run(db.get_access_code_ip, code_hash)
        # The IP is kept for the admin's Codes & redeem history; members don't see it.
        flash(request, "Redeemed successfully. Your access is now active. Log in to the member area to start.")
        if not (wrote and stored_ip):
            log.error("IP capture/persistence failed uid=%s hash_prefix=%s ip_value=%r headers_xff=%r client=%r",
                      uid, code_hash[:10], ip, request.headers.get("x-forwarded-for"),
                      request.client.host if request.client else None)
    else:
        flash(request, message)
    return redirect("/redeem")


async def redeem_logcat_page(request):
    """Admin-only web view of successful access-code redemptions."""
    if not authed(request):
        return redirect("/login")
    data = await run(db.overview)
    servers = data["servers"]
    gid = parse_id(request.query_params.get("guild_id")) or (servers[0].guild_id if servers else 0)
    rows = await run(db.list_redeem_logs, gid or None, 500)
    return templates.TemplateResponse(request=request, name="redeem_logcat.html", context={
        "rows": rows, "servers": servers, "gid": gid, "tz": TZ_LABEL,
        "nav_path": "/redeem-logcat",
    })


async def _dm_access_code(gid: int, uid: int, code: str) -> str:
    """Have the $yndicate bot DM the access code straight to the member. Returns a status note for the flash."""
    import discord
    b = discord_bot.bot
    if not b.is_ready():
        return "The bot is offline, so I couldn't DM it - copy the code above and send it yourself."
    guild = b.get_guild(gid) if gid else None
    target = guild.get_member(uid) if guild is not None else None
    if target is None:
        try:
            target = await (guild.fetch_member(uid) if guild is not None else b.fetch_user(uid))
        except (discord.NotFound, discord.HTTPException):
            return "That member isn't reachable, so I couldn't DM them - copy the code above and send it yourself."
    e = discord.Embed(
        title="Your access code",
        description=(f"**{code}**\n\nGo to the server, tap **Redeem code**, and paste this in. It works once, "
                     "only for your account, and expires in 3 minutes. Don't share it."),
        color=0x2747C7)
    e.set_author(name="$yndicate")
    try:
        await target.send(embed=e)
        return "The $yndicate bot DMed the code to the member."
    except discord.Forbidden:
        return "I couldn't DM them (their DMs are closed). Copy the code above and send it yourself."
    except discord.HTTPException:
        return "Couldn't DM the code right now. Copy the code above and send it yourself."


async def _discord_name_for(uid: int) -> str:
    """The member's Discord name for a user ID (via the bot), or '' if it can't be fetched."""
    b = discord_bot.bot
    if not uid or not b.is_ready():
        return ""
    try:
        u = b.get_user(uid) or await b.fetch_user(uid)
        return (str(u) if u else "")[:80]
    except Exception:  # noqa: BLE001
        return ""


async def codes_new(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    label = str(form.get("label", "")).strip()[:80]
    raw_uid = str(form.get("user_id", "")).strip()
    for_uid = int(raw_uid) if raw_uid.isdigit() and 15 <= len(raw_uid) <= 22 else 0
    if not for_uid:
        flash(request, "Enter the member's Discord User ID (a 17-20 digit number) so the code only works for them.")
        return redirect(f"/codes?guild_id={gid}" if gid else "/codes")
    if gid and await run(db.is_registered_approved, gid, for_uid):
        flash(request, "That member already has access. Reset them first if you want to re-issue a code.")
        return redirect(f"/codes?guild_id={gid}")
    if await run(db.unused_code_exists_for, gid or None, for_uid):
        flash(request, "That member already has an unused code. Delete it first if you want a new one.")
        return redirect(f"/codes?guild_id={gid}" if gid else "/codes")
    if not label:                               # no note typed: use their Discord name automatically
        label = (await _discord_name_for(for_uid)) or str(for_uid)
    code = await run(security.new_access_code_sync, label, gid, for_uid)
    request.session["new_code"] = code
    dm_note = await _dm_access_code(gid, for_uid, code)
    flash(request, "New access code created. " + dm_note)
    return redirect(f"/codes?guild_id={gid}" if gid else "/codes")


async def _revoke_member_access(gid: int, uid: int, reason: str) -> None:
    """Remove a member's prompt + tutorials access, free their device, strip the ID tag, and DM them."""
    await run(db.delete_registration, gid, uid)
    wu = await run(db.get_web_user_by_discord, uid)
    if wu is not None:
        await run(db.device_reset, wu.username)   # free the one-device lock
        await run(db.delete_web_user, wu.id)       # remove the tutorials account
    if discord_bot.bot.is_ready():
        asyncio.create_task(_reset_aftermath(gid, [uid], reason))


async def codes_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    raw = str(form.get("code_id", "")).strip()
    code_id = int(raw) if raw.isdigit() else 0
    if code_id:
        row = await run(db.get_access_code, code_id)
        await run(db.delete_access_code, code_id)
        revoked = ""
        if row is not None and row.used_by_uid and gid:
            await _revoke_member_access(gid, int(row.used_by_uid),
                                        "Your access code was removed by the admin.")
            revoked = " The member who redeemed it lost access and their device was freed."
        flash(request, "Code deleted." + revoked)
    return redirect(f"/codes?guild_id={gid}" if gid else "/codes")


async def _remove_redeem_panel(gid: int) -> None:
    ref = await run(db.get_setting, f"rpanel_msg:{gid}", "")
    if "|" in ref:
        ch_id, _, msg_id = ref.partition("|")
        try:
            ch = discord_bot.bot.get_channel(int(ch_id))
            if ch is not None:
                msg = await ch.fetch_message(int(msg_id))
                await msg.delete()
        except Exception:
            pass
    await run(db.set_setting, f"rpanel_msg:{gid}", "")
    await run(db.set_setting, f"rpanel_ch:{gid}", "")


async def codes_panel_post(request):
    """Post (or move) the '$yndicate redeem' panel to a channel."""
    import discord
    import prompt_commands
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    b = discord_bot.bot
    if not b.is_ready():
        flash(request, "The bot is not connected to Discord yet. Try again in a moment.")
        return redirect(f"/codes?guild_id={gid}" if gid else "/codes")
    cid = str(form.get("channel", "")).strip()
    ch = b.get_channel(int(cid)) if cid.isdigit() else None
    if ch is None or getattr(ch, "guild", None) is None or ch.guild.id not in await run(db.allowed_guild_ids):
        flash(request, "Enter a valid channel ID from a server the bot is in.")
        return redirect(f"/codes?guild_id={gid}" if gid else "/codes")
    g = ch.guild
    await _remove_redeem_panel(g.id)
    e, v = prompt_commands.redeem_panel_message()
    try:
        msg = await ch.send(embed=e, view=v)
    except (discord.Forbidden, discord.HTTPException):
        flash(request, f"The bot can't post in #{ch.name}. Give it Send Messages and Embed Links there.")
        return redirect(f"/codes?guild_id={g.id}")
    await run(db.set_setting, f"rpanel_msg:{g.id}", f"{ch.id}|{msg.id}")
    await run(db.set_setting, f"rpanel_ch:{g.id}", str(ch.id))
    flash(request, f"Redeem panel posted in #{ch.name}.")
    return redirect(f"/codes?guild_id={g.id}")


async def codes_panel_remove(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if gid:
        await _remove_redeem_panel(gid)
        flash(request, "Redeem panel removed.")
    return redirect(f"/codes?guild_id={gid}" if gid else "/codes")


# ---------- verification bot (David_5522 Verifier) ----------
async def verifier_page(request):
    if not authed(request):
        return redirect("/login")
    data = await run(db.overview)
    servers = data["servers"]
    gid = parse_id(request.query_params.get("guild_id")) or (servers[0].guild_id if servers else 0)
    return templates.TemplateResponse(request=request, name="verify.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "servers": servers, "gid": gid,
        "channel": await run(db.get_setting, f"vrf_channel:{gid}", "") if gid else "",
        "role": await run(db.get_setting, f"vrf_role:{gid}", "") if gid else "",
        "log_channel": await run(db.get_setting, f"vrf_log_channel:{gid}", "") if gid else "",
        "gateway": await run(db.get_setting, f"vrf_gateway:{gid}", "") if gid else "",
        "invite": await run(db.get_setting, f"vrf_invite:{gid}", "") if gid else "",
        "panel_posted": bool(await run(db.get_setting, f"vrf_panel_msg:{gid}", "")) if gid else False,
        "audit_rows": await run(db.list_verification_audit, gid, 100) if gid else [],
        "nav_path": "/verify",
    })


async def verify_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if gid:
        ch, role = str(form.get("channel", "")).strip(), str(form.get("role", "")).strip()
        log_channel = str(form.get("log_channel", "")).strip()
        gateway = str(form.get("gateway", "")).strip()
        invite = str(form.get("invite", "")).strip()[:300]
        await run(db.set_setting, f"vrf_channel:{gid}", ch if ch.isdigit() else "")
        await run(db.set_setting, f"vrf_role:{gid}", role if role.isdigit() else "")
        await run(db.set_setting, f"vrf_log_channel:{gid}", log_channel if log_channel.isdigit() else "")
        await run(db.set_setting, f"vrf_invite:{gid}", invite)
        old_gateway = await run(db.get_setting, f"vrf_gateway:{gid}", "")
        await run(db.set_setting, f"vrf_gateway:{gid}", gateway if gateway.isdigit() else "")
        if old_gateway.isdigit() and old_gateway != gateway:
            await run(db.set_setting, f"vrf_gatecom:{old_gateway}", "")
        if gateway.isdigit():
            await run(db.set_setting, f"vrf_gatecom:{gateway}", str(gid))
        flash(request, "Gateway verification settings saved.")
    return redirect(f"/verify?guild_id={gid}" if gid else "/verify")

async def verify_approve(request):
    import verify as vmod
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    pid = parse_int(form.get("id"))
    back = f"/verify?guild_id={gid}" if gid else "/verify"
    p = await run(db.get_pending_verification, pid) if pid else None
    if p is None:
        flash(request, "That pending member is no longer in the list.")
        return redirect(back)
    if not discord_bot.bot.is_ready():
        flash(request, "The bot isn't connected to Discord yet. Try again in a moment.")
        return redirect(back)
    ok, detail = await vmod.grant_and_clear(p.guild_id, p.discord_id)
    if ok:
        await run(db.delete_pending_verification, pid)
        try:
            await vmod.send_dashboard_approval_log(p.guild_id, p.discord_id, "APPROVED",
                                                   f"Admin dashboard approved pending verification #{pid}; {detail}")
        except Exception:
            log.exception("Could not send dashboard verification approval log")
        flash(request, f"Approved {p.discord_name}: {detail}.")
    else:
        flash(request, f"Could not fully approve {p.discord_name}: {detail}. Fix it and try again.")
    return redirect(back)


async def verify_reject(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    pid = parse_int(form.get("id"))
    if pid:
        await run(db.delete_pending_verification, pid)
        flash(request, "Removed from the pending list.")
    return redirect(f"/verify?guild_id={gid}" if gid else "/verify")


async def _remove_verify_panel(gid: int) -> None:
    ref = await run(db.get_setting, f"vrf_panel_msg:{gid}", "")
    if "|" in ref:
        ch_id, _, msg_id = ref.partition("|")
        try:
            ch = discord_bot.bot.get_channel(int(ch_id))
            if ch is not None:
                msg = await ch.fetch_message(int(msg_id))
                await msg.delete()
        except Exception:
            pass
    await run(db.set_setting, f"vrf_panel_msg:{gid}", "")


async def verify_panel_post(request):
    import discord
    import verify as verifymod
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    b = discord_bot.bot
    if not b.is_ready():
        flash(request, "The bot is not connected to Discord yet. Try again in a moment.")
        return redirect(f"/verify?guild_id={gid}" if gid else "/verify")
    cid = (await run(db.get_setting, f"vrf_channel:{gid}", "")) if gid else ""
    ch = b.get_channel(int(cid)) if cid.isdigit() else None
    if ch is None or getattr(ch, "guild", None) is None:
        flash(request, "Set a valid panel channel ID and Save first.")
        return redirect(f"/verify?guild_id={gid}" if gid else "/verify")
    await _remove_verify_panel(gid)
    e, v = verifymod.panel_message()
    try:
        msg = await ch.send(embed=e, view=v)
    except (discord.Forbidden, discord.HTTPException):
        flash(request, f"The bot can't post in #{ch.name}. Give it Send Messages and Embed Links there.")
        return redirect(f"/verify?guild_id={gid}")
    await run(db.set_setting, f"vrf_panel_msg:{gid}", f"{ch.id}|{msg.id}")
    note = ""
    # With the join gate on, new members wear "Pending approval", which hides every channel -
    # including this one. Let that role see (not type in) the panel channel, like the Security panel.
    if await run(security.gate_on_sync, ch.guild.id):
        role = await security.find_role(ch.guild)
        if role is not None:
            try:
                await ch.set_permissions(role, view_channel=True, read_message_history=True, send_messages=False,
                                         reason="Verifier panel: members waiting for approval can see it")
                note = " Members waiting for approval can see that channel."
            except (discord.Forbidden, discord.HTTPException):
                note = (" New members can't see it yet: give the bot Manage Channels in that channel, "
                        "or let the Pending approval role view it.")
    flash(request, f"Verification panel posted in #{ch.name}.{note}")
    return redirect(f"/verify?guild_id={gid}")


async def verify_generate_code(request):
    import discord
    import verify as verifymod
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    uid = parse_id(form.get("user_id")) or 0
    if not gid or not uid:
        flash(request, "Enter a valid Discord User ID and select a server.")
        return redirect(f"/verify?guild_id={gid}" if gid else "/verify")
    b = discord_bot.bot
    if not b.is_ready():
        flash(request, "The bot is not connected to Discord yet.")
        return redirect(f"/verify?guild_id={gid}")
    guild = b.get_guild(gid)
    if guild is None:
        flash(request, "The bot is not in the selected server.")
        return redirect(f"/verify?guild_id={gid}")
    rid = parse_id(await run(db.get_setting, f"vrf_role:{gid}", "")) or 0
    role = guild.get_role(rid) if rid else None
    if role is None:
        flash(request, "Save the @Hustler role in Settings first.")
        return redirect(f"/verify?guild_id={gid}")
    try:
        member = guild.get_member(uid) or await guild.fetch_member(uid)
        code = await run(verifymod.create_admin_code, gid, uid)
        embed = discord.Embed(title="Your verification code",
            description=f"**{code}**\n\nThis code is assigned to your Discord account. Return to the server verification panel and tap **Redeem**. It expires in 10 minutes and can only be used by your account.",
            color=0x2747C7)
        embed.set_author(name="David_5522 Verifier")
        await member.send(embed=embed)
    except discord.NotFound:
        flash(request, "That Discord User ID is not a member of the selected server.")
        return redirect(f"/verify?guild_id={gid}")
    except discord.Forbidden:
        flash(request, "Could not DM that member. Ask them to allow server DMs, then try again.")
        return redirect(f"/verify?guild_id={gid}")
    except discord.HTTPException:
        flash(request, "Discord could not deliver the DM. Please try again.")
        return redirect(f"/verify?guild_id={gid}")
    flash(request, f"Verification code sent by DM to Discord User ID {uid}. Expires in 10 minutes.")
    return redirect(f"/verify?guild_id={gid}")


async def verify_panel_remove(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if gid:
        await _remove_verify_panel(gid)
        flash(request, "Verification panel removed.")
    return redirect(f"/verify?guild_id={gid}" if gid else "/verify")


async def usage(request):
    if not authed(request):
        return redirect("/login")
    period = request.query_params.get("period", "7d")
    if period not in PERIOD_DELTA:
        period = "7d"
    user = parse_id(request.query_params.get("user"))
    since = since_for(period)
    summary = await run(db.usage_summary, since)
    logs = await run(db.recent_logs, since, user, 200)
    ctx = {
        "csrf": csrf_token(request), "periods": PERIODS, "period": period, "user": user,
        "summary": summary, "logs": logs, "tz": TZ_LABEL,
    }
    return templates.TemplateResponse(request=request, name="usage.html", context=ctx)


async def usage_csv(request):
    if not authed(request):
        return redirect("/login")
    period = request.query_params.get("period", "7d")
    user = parse_id(request.query_params.get("user"))
    logs = await run(db.recent_logs, since_for(period), user, 5000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["time", "user_id", "username", "server", "command", "status", "duration_s", "prompt", "error"])
    for r in logs:
        w.writerow([
            local(r.ts), r.user_id, csv_safe(r.username), csv_safe(r.guild_name), r.command, r.status,
            f"{r.duration_ms / 1000:.1f}", csv_safe(r.prompt), csv_safe(r.error),
        ])
    return Response(
        buf.getvalue(), media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="usage-log.csv"'},
    )


# ---------- actions ----------
async def servers_add(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id"))
    if gid is None:
        flash(request, "That doesn't look like a server ID (it's a long number, 17 to 20 digits).")
    else:
        await run(db.add_server, gid, str(form.get("name", "")).strip()[:200])
        flash(request, f"Server {gid} approved. Invite the bot to it (or, if it's already there, wait ~30 seconds).")
    return redirect("/dashboard")


async def servers_remove(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id"))
    if gid:
        await run(db.remove_server, gid)
        flash(request, f"Server {gid} removed. The bot will leave it within ~30 seconds.")
    return redirect("/dashboard")


async def tickets_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id"))
    fields = {
        "tkt_panel_ch": "panel_channel",
        "tkt_cat_yta": "yta_category",
        "tkt_cat_fba": "fba_category",
        "tkt_mod_role": "mod_role",
        "tkt_staff_ch": "staff_channel",
    }
    if gid is None:
        flash(request, "Enter a valid Discord Server ID first.")
        return redirect("/tickets")
    values = {}
    for key, field in fields.items():
        raw = str(form.get(field, "")).strip()
        if not raw.isdigit() or not (15 <= len(raw) <= 20):
            flash(request, f"Invalid Discord ID for {field.replace('_', ' ')}.")
            return redirect("/tickets")
        values[key] = raw
    # Optional second staff role: blank clears it, a value must be a valid role ID.
    raw2 = str(form.get("mod_role2", "")).strip()
    if raw2 and not (raw2.isdigit() and 15 <= len(raw2) <= 20):
        flash(request, "Invalid Discord ID for the second staff role.")
        return redirect("/tickets")
    values["tkt_mod_role2"] = raw2
    ai_model = str(form.get("ai_model", "")).strip()[:100]
    ai_system = str(form.get("ai_system", "")).strip()[:490]
    ai_on = "1" if form.get("ai_on") else "0"
    try:
        for key, value in values.items():
            await run(db.set_setting, f"{key}:{gid}", value)
        await run(db.set_setting, f"tkt_ai_on:{gid}", ai_on)
        await run(db.set_setting, f"tkt_ai_model:{gid}", ai_model)
        await run(db.set_setting, f"tkt_sys:{gid}", ai_system)
    except Exception:
        log.exception("ticket dashboard settings save failed for guild %s", gid)
        flash(request, "Couldn't save ticket settings. Check the server logs.")
        return redirect("/tickets")
    flash(request, f"Ticket settings saved for server {gid}. Run /ticketpanel in Discord to publish the panel.")
    return redirect("/tickets")


async def tickets_ai_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id"))
    if gid is None:
        flash(request, "Enter a valid Discord Server ID first.")
        return redirect("/tickets")
    model = str(form.get("ai_model", "")).strip()[:100]
    system = str(form.get("ai_system", "")).strip()[:490]
    enabled = "1" if form.get("ai_on") else "0"
    api_key = str(form.get("ai_key", "")).strip()
    if api_key and not autoedit.good_key(api_key):
        flash(request, "That doesn't look like a valid Monid API key. Check it and try again.")
        return redirect("/tickets")
    try:
        await run(db.set_setting, f"tkt_ai_on:{gid}", enabled)
        await run(db.set_setting, f"tkt_ai_model:{gid}", model)
        await run(db.set_setting, f"tkt_sys:{gid}", system)
        if api_key:
            await run(db.set_setting, f"tkt_ai_key:{gid}", api_key)
    except Exception:
        log.exception("ticket AI settings save failed for guild %s", gid)
        flash(request, "Couldn't save ticket AI settings. Check the server logs.")
        return redirect("/tickets")
    flash(request, f"Ticket AI settings saved for server {gid}." + (" Monid API key updated." if api_key else ""))
    return redirect("/tickets")


async def members_set(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    uid = parse_id(form.get("user_id"))
    status = str(form.get("status", ""))
    if uid is None or status not in ("approved", "denied", "pending", "remove"):
        flash(request, "That doesn't look like a valid user ID.")
    else:
        await run(db.set_member, uid, status, str(form.get("username", "")).strip()[:200] or None)
        flash(request, f"User {uid}: {status}.")
    return redirect("/dashboard")

async def maintenance_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    enabled = str(form.get("enabled", "")) == "1"
    await run(db.set_setting, "site_maintenance", "1" if enabled else "0")
    # Immediately refresh the configured Discord status post after the setting is saved.
    try:
        await botstatus.tick()
    except Exception:
        log.exception("Could not immediately refresh Discord status after maintenance toggle")
    flash(request, "🛠️ Maintenance mode is ON. Member pages are blocked." if enabled
          else "🟢 Maintenance mode is OFF. Member access is restored.")
    return redirect("/dashboard")


async def image_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    enabled = str(form.get("enabled", "")) == "1"
    discord_bot.IMAGE_STATE["enabled"] = enabled
    await run(db.set_setting, "image_enabled", "1" if enabled else "0")
    flash(request, "🟢 Image generation turned ON." if enabled else "🔴 Image generation turned OFF.")
    return redirect("/dashboard")


# ---------- upload-time reports ----------
UPLOAD_KINDS = [("default", "Default channel"), ("yt", "YTA reports"), ("fb", "FBA reports"),
                ("schedule", "Daily schedule"), ("fx", "USD ⇄ PHP rate")]


def _utc_local(v):
    return local(v.astimezone(dt.timezone.utc).replace(tzinfo=None)) if v else "—"


async def uploads(request):
    if not authed(request):
        return redirect("/login")
    b = discord_bot.bot
    data = await run(db.overview)
    servers = []
    for s in data["servers"]:
        guild = b.get_guild(s.guild_id) if b.is_ready() else None
        chans = await run(db.get_upload_channels, s.guild_id)
        options = []
        if guild:
            me = guild.me
            options = [(c.id, c.name) for c in guild.text_channels
                       if me is None or c.permissions_for(me).send_messages]
        servers.append({"id": s.guild_id, "name": (guild.name if guild else s.name) or "—",
                        "joined": guild is not None, "chans": chans, "options": options})
    now = upload_reports.datetime.now(upload_reports.ET)
    us_posting = _us_posting_recommendation(now)
    ph_now = now.astimezone(upload_reports.PH)
    st = upload_reports.STATE
    ctx = {
        "csrf": csrf_token(request),
        "flash": request.session.pop("flash", None),
        "online": _bot_online(),
        "state": st,
        "fx_rate": f"₱{st['last_fx_rate']:,.4f}" if st["last_fx_rate"] else "—",
        "fx_at": _utc_local(st["last_fx_at"]),
        "report_at": _utc_local(st["last_report_at"]),
        "servers": servers,
        "kinds": UPLOAD_KINDS,
        "ph_now": upload_reports.fmt(ph_now, upload_reports.PH, True),
        "us_now": f"{upload_reports.fmt(now, upload_reports.ET, True)} ET",
        "us_posting": us_posting,
        "today": ph_now.strftime("%A, %B ") + str(ph_now.day),
        "timeline": [("YouTube automation", "yt", upload_reports.timeline_rows(upload_reports.YOUTUBE, now)),
                     ("Facebook automation", "fb", upload_reports.timeline_rows(upload_reports.FACEBOOK, now))],
        "now_pct": round((ph_now.hour * 60 + ph_now.minute) / 1440 * 100, 2),
        "now_label": upload_reports.fmt(ph_now, upload_reports.PH),
        "tz": TZ_LABEL,
    }
    return templates.TemplateResponse(request=request, name="uploads.html", context=ctx)


async def uploads_channels(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id"))
    if gid is None or gid not in await run(db.allowed_guild_ids):
        flash(request, "That server is not approved.")
        return redirect("/uploads")
    chans = {}
    for k, _ in UPLOAD_KINDS:
        v = str(form.get(k, "")).strip()
        chans[k] = int(v) if v.isdigit() else None
    await run(db.set_upload_channels, gid, chans)
    flash(request, "💾 Channels saved.")
    return redirect("/uploads")


async def uploads_settings(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    st = upload_reports.STATE
    action = str(form.get("action", "save"))
    try:
        interval = int(form.get("interval", st["interval"]))
        fx_interval = int(form.get("fx_interval", st["fx_interval"]))
    except ValueError:
        flash(request, "Please enter whole numbers for the intervals.")
        return redirect("/uploads")
    paused = {"pause": True, "resume": False}.get(action, st["paused"])
    await upload_reports.save_settings(interval, fx_interval, paused)
    flash(request, {"pause": "⏸️ Reports paused.", "resume": "▶️ Reports resumed."}.get(action, "💾 Settings saved."))
    return redirect("/uploads")


async def uploads_send(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    if not discord_bot.bot.is_ready():
        flash(request, "The bot is not connected to Discord yet, so nothing can be sent.")
        return redirect("/uploads")
    what = str(form.get("what", ""))
    if what == "fx":
        asyncio.create_task(upload_reports.send_fx_reports())
        flash(request, "📤 Sending the exchange rate now…")
    else:
        live_n = len(upload_reports.live_now())
        asyncio.create_task(upload_reports.send_upload_reports(include_schedule=(what == "all")))
        if not live_n and what != "all":
            flash(request, "No niche is in its best time right now, so nothing was sent.")
            return redirect("/uploads")
        flash(request, "📤 Sending upload-time reports now…")
    return redirect("/uploads")


async def uploads_live(request):
    """Fresh timeline + status for the Upload times page (polled every 30 s)."""
    if not authed(request):
        return JSONResponse({"error": "login"}, status_code=401)
    now = upload_reports.datetime.now(upload_reports.ET)
    ph_now = now.astimezone(upload_reports.PH)
    st = upload_reports.STATE
    html = templates.env.get_template("_timeline.html").render(
        timeline=[("YouTube automation", "yt", upload_reports.timeline_rows(upload_reports.YOUTUBE, now)),
                  ("Facebook automation", "fb", upload_reports.timeline_rows(upload_reports.FACEBOOK, now))],
        now_pct=round((ph_now.hour * 60 + ph_now.minute) / 1440 * 100, 2),
        now_label=upload_reports.fmt(ph_now, upload_reports.PH),
    )
    return JSONResponse({
        "timeline_html": html,
        "today": ph_now.strftime("%A, %B ") + str(ph_now.day),
        "online": _bot_online(),
        "paused": st["paused"],
        "report_at": _utc_local(st["last_report_at"]),
        "fx_rate": f"\u20b1{st['last_fx_rate']:,.4f}" if st["last_fx_rate"] else "",
        "fx_source": st["last_fx_source"],
        "fx_at": _utc_local(st["last_fx_at"]),
        "fx_interval": st["fx_interval"],
    }, headers={"Cache-Control": "no-store"})


# ---------- anti-nuke ----------
async def antinuke_page(request):
    if not authed(request):
        return redirect("/login")
    b = discord_bot.bot
    data = await run(db.overview)
    servers = []
    for s in data["servers"]:
        guild = b.get_guild(s.guild_id) if b.is_ready() else None
        cfg = await run(antinuke.cfg_sync, s.guild_id)
        st = antinuke.status_sync(guild) if guild else {"audit": False, "can_act": False, "high": False, "blind_seen": False}
        servers.append({
            "id": s.guild_id,
            "name": (guild.name if guild else s.name) or "Unnamed server",
            "joined": guild is not None,
            "on": cfg["on"],
            "limit": cfg["limit"],
            "window": cfg["window"],
            "punish": cfg["punish"],
            "whitelist": " ".join(str(i) for i in sorted(cfg["whitelist"])),
            "log": cfg["log"],
            "status": st, "bots": cfg.get("bots", True),
            "spam": await run(antispam.cfg_sync, s.guild_id),
            "spam_perm": bool(guild and guild.me and guild.me.guild_permissions.moderate_members
                              and guild.me.guild_permissions.manage_messages),
            "options": [(c.id, c.name) for c in guild.text_channels] if guild else [],
        })
    ctx = {
        "csrf": csrf_token(request),
        "flash": request.session.pop("flash", None),
        "servers": servers,
        "punishes": antinuke.PUNISH,
        "online": _bot_online(),
    }
    return templates.TemplateResponse(request=request, name="antinuke.html", context=ctx)


async def antinuke_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, _ = await _approved_guild(form)
    if gid is None:
        flash(request, "That server is not approved.")
        return redirect("/antinuke")
    limit = parse_int(form.get("limit")) or 3
    window = parse_int(form.get("window")) or 15
    punish = str(form.get("punish", "strip"))
    raw_wl = str(form.get("whitelist", "")).replace("\n", ",").replace(" ", ",")
    wl = [x for x in (p.strip() for p in raw_wl.split(",")) if x.isdigit() and len(x) >= 5][:100]
    ch = str(form.get("log", "")).strip()
    await run(db.set_setting, f"an_on:{gid}", "1" if form.get("on") else "0")
    await run(db.set_setting, f"an_limit:{gid}", str(max(2, min(50, limit))))
    await run(db.set_setting, f"an_window:{gid}", str(max(3, min(600, window))))
    await run(db.set_setting, f"an_punish:{gid}", punish if punish in antinuke.PUNISH_LABEL else "strip")
    await run(db.set_setting, f"an_wl:{gid}", ",".join(wl))
    await run(db.set_setting, f"an_log:{gid}", ch if ch.isdigit() else "")
    await run(db.set_setting, f"an_bots:{gid}", "1" if form.get("bots") else "0")
    antinuke.forget_cache(gid)
    antispam.forget_cache(gid)
    flash(request, "Anti-nuke settings saved." if form.get("on") else "Anti-nuke is OFF for this server.")
    return redirect("/antinuke")


async def antispam_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, _ = await _approved_guild(form)
    if gid is None:
        flash(request, "That server is not approved.")
        return redirect("/antinuke")
    def n(k, d, lo, hi):
        v = str(form.get(k, "")).strip()
        return str(max(lo, min(hi, int(v)))) if v.isdigit() else str(d)
    await run(db.set_setting, f"as_on:{gid}", "1" if form.get("on") else "0")
    await run(db.set_setting, f"as_msgs:{gid}", n("msgs", 6, 3, 50))
    await run(db.set_setting, f"as_secs:{gid}", n("secs", 5, 2, 60))
    await run(db.set_setting, f"as_dupes:{gid}", n("dupes", 4, 2, 20))
    await run(db.set_setting, f"as_mentions:{gid}", n("mentions", 5, 2, 50))
    await run(db.set_setting, f"as_timeout:{gid}", n("timeout", 10, 0, 40320))
    await run(db.set_setting, f"as_raid:{gid}", n("raid", 10, 0, 200))
    await run(db.set_setting, f"as_everyone:{gid}", "1" if form.get("everyone") else "0")
    antispam.forget_cache(gid)
    flash(request, "Anti-spam saved." if form.get("on") else "Anti-spam is OFF for this server.")
    return redirect("/antinuke")


# ---------- invite leaderboard ----------
async def links_page(request):
    if not authed(request):
        return redirect("/login")
    b = discord_bot.bot
    data = await run(db.overview)
    servers = []
    for s in data["servers"]:
        guild = b.get_guild(s.guild_id) if b.is_ready() else None
        wl = await run(linkguard.whitelist_sync, s.guild_id)
        st = linkguard.status_sync(guild) if guild else {"content": False, "can_delete": False, "can_roles": False, "invites_open": True}
        servers.append({
            "id": s.guild_id,
            "name": (guild.name if guild else s.name) or "Unnamed server",
            "joined": guild is not None,
            "on": await run(linkguard.on_sync, s.guild_id),
            "whitelist": " ".join(str(i) for i in sorted(wl)),
            "status": st,
        })
    ctx = {
        "csrf": csrf_token(request),
        "flash": request.session.pop("flash", None),
        "servers": servers,
        "report": await run(_report_info, "link"),
        "online": _bot_online(),
    }
    return templates.TemplateResponse(request=request, name="links.html", context=ctx)


async def links_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, _ = await _approved_guild(form)
    if gid is None:
        flash(request, "That server is not approved.")
        return redirect("/links")
    raw_wl = str(form.get("whitelist", "")).replace("\n", ",").replace(" ", ",")
    wl = [x for x in (p.strip() for p in raw_wl.split(",")) if x.isdigit() and len(x) >= 5][:200]
    await run(db.set_setting, f"link_on:{gid}", "1" if form.get("on") else "0")
    await run(db.set_setting, f"link_wl:{gid}", ",".join(wl))
    flash(request, "Link filter saved." if form.get("on") else "Link filter is OFF for this server.")
    return redirect("/links")


async def links_invites(request):
    import discord
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, guild = await _approved_guild(form)
    if gid is None or guild is None:
        flash(request, "The bot must be online and inside the server for this.")
        return redirect("/links")
    block = str(form.get("block", "")) == "1"
    try:
        await linkguard.set_invite_lock(guild, block)
        flash(request, "Members can't create invite links anymore." if block
              else "Members can create invite links again.")
    except discord.Forbidden:
        flash(request, "The bot needs Manage Roles, placed above the members' roles, to change this.")
    except Exception as e:  # noqa: BLE001
        flash(request, f"Could not change it: {type(e).__name__}.")
    return redirect("/links")


# ---------- deleted / unsent message log ----------
def _unsent_report_info() -> dict:
    """Channel picker for the deleted-message report: channels the bot can post in, and where it posts now.
    Self-contained so this page doesn't depend on the shared report dicts (which the Links update rewrites)."""
    b = discord_bot.bot
    cur = []
    for gid in sorted(db.allowed_guild_ids()):
        raw = db.get_setting(security.report_key("unsent", gid), "")
        ch = b.get_channel(int(raw)) if raw.isdigit() and b.is_ready() else None
        if ch is not None:
            cur.append({"id": str(ch.id), "name": ch.name, "server": ch.guild.name})
    return {"label": "Report deleted messages in", "servers": panel_info()["servers"],
            "current": cur, "ids": [c["id"] for c in cur]}


async def unsent_page(request):
    if not authed(request):
        return redirect("/login")
    b = discord_bot.bot
    data = await run(db.overview)
    servers = []
    for s in data["servers"]:
        guild = b.get_guild(s.guild_id) if b.is_ready() else None
        st = unsent.status_sync(guild) if guild else {"content": False}
        servers.append({
            "id": s.guild_id,
            "name": (guild.name if guild else s.name) or "Unnamed server",
            "joined": guild is not None,
            "on": await run(unsent.on_sync, s.guild_id),
            "status": st,
        })
    ctx = {
        "csrf": csrf_token(request),
        "flash": request.session.pop("flash", None),
        "servers": servers,
        "report": await run(_unsent_report_info),
        "online": _bot_online(),
        "rows": await run(db.deleted_msgs, 200),
        "total": await run(db.deleted_msg_total),
        "names": {s["id"]: s["name"] for s in servers},
        "multi": len(servers) > 1,
        "tz": TZ_LABEL,
    }
    return templates.TemplateResponse(request=request, name="unsent.html", context=ctx)


async def unsent_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, _ = await _approved_guild(form)
    if gid is None:
        flash(request, "That server is not approved.")
        return redirect("/unsent")
    await run(db.set_setting, f"unsent_on:{gid}", "1" if form.get("on") else "0")
    flash(request, "Saved. Deleted messages will be logged."
          if form.get("on") else "Deleted-message log is OFF for this server.")
    return redirect("/unsent")


async def unsent_channel_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    allowed = await run(db.allowed_guild_ids)
    cid = str(form.get("channel", "")).strip()
    b = discord_bot.bot
    if not cid:
        for gid in allowed:
            await run(db.set_setting, security.report_key("unsent", gid), "")
        flash(request, "Saved. The bot won't post deleted messages in Discord anymore.")
        return redirect("/unsent")
    ch = b.get_channel(int(cid)) if cid.isdigit() and b.is_ready() else None
    if ch is None or getattr(ch, "guild", None) is None or ch.guild.id not in allowed:
        flash(request, "Pick a channel first.")
        return redirect("/unsent")
    await run(db.set_setting, security.report_key("unsent", ch.guild.id), str(ch.id))
    flash(request, f"Saved. The bot will repost every deleted message, with who wrote it, in #{ch.name}.")
    return redirect("/unsent")


# ---------- bot status / health ----------
def _status_report_info() -> dict:
    """Channel picker for the status post: channels the bot can post in, and where it posts now."""
    b = discord_bot.bot
    cur = []
    for gid in sorted(db.allowed_guild_ids()):
        raw = db.get_setting(f"health_ch:{gid}", "")
        ch = b.get_channel(int(raw)) if raw.isdigit() and b.is_ready() else None
        if ch is not None:
            cur.append({"id": str(ch.id), "name": ch.name, "server": ch.guild.name})
    return {"label": "Post the status in", "servers": panel_info()["servers"],
            "current": cur, "ids": [c["id"] for c in cur]}


async def status_page(request):
    if not authed(request):
        return redirect("/login")
    b = discord_bot.bot
    data = await run(db.overview)
    servers = []
    for s in data["servers"]:
        guild = b.get_guild(s.guild_id) if b.is_ready() else None
        servers.append({
            "id": s.guild_id,
            "name": (guild.name if guild else s.name) or "Unnamed server",
            "joined": guild is not None,
            "on": await run(botstatus.on_sync, s.guild_id),
        })
    st = botstatus.state()
    ctx = {
        "csrf": csrf_token(request),
        "flash": request.session.pop("flash", None),
        "servers": servers,
        "report": await run(_status_report_info),
        "online": _bot_online(),
        "state": st,
        "uptime": botstatus.uptime_text(st["uptime"]),
        "tz": TZ_LABEL,
    }
    return templates.TemplateResponse(request=request, name="status.html", context=ctx)


async def status_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, _ = await _approved_guild(form)
    if gid is None:
        flash(request, "That server is not approved.")
        return redirect("/status")
    await run(db.set_setting, f"health_on:{gid}", "1" if form.get("on") else "0")
    flash(request, "Status monitor saved." if form.get("on") else "Status monitor is OFF for this server.")
    return redirect("/status")


async def status_channel_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    allowed = await run(db.allowed_guild_ids)
    # A pasted category/channel ID wins over the dropdown.
    cid = str(form.get("channel_id", "")).strip() or str(form.get("channel", "")).strip()
    b = discord_bot.bot
    if not cid:
        for gid in allowed:
            await run(db.set_setting, f"health_ch:{gid}", "")
        flash(request, "Saved. The bot won't post a status in Discord anymore.")
        return redirect("/status")
    if not cid.isdigit():
        flash(request, "That ID should be numbers only. In Discord, right-click the category or channel and choose Copy ID.")
        return redirect("/status")
    ch = b.get_channel(int(cid)) if b.is_ready() else None
    if ch is None and not b.is_ready():
        # Bot runs elsewhere or is offline: save the ID anyway when there's one approved server.
        if len(allowed) == 1:
            gid = next(iter(allowed))
            await run(db.set_setting, f"health_ch:{gid}", cid)
            await run(db.set_setting, f"health_msg:{gid}", "")
            flash(request, "Saved. The bot will use this category/channel as soon as it's connected.")
        else:
            flash(request, "The bot isn't connected here, so I can't tell which server that ID belongs to.")
        return redirect("/status")
    if ch is None or getattr(ch, "guild", None) is None or ch.guild.id not in allowed:
        flash(request, "I can't find that category or channel in your approved server. Check the ID and that the bot can see it.")
        return redirect("/status")
    await run(db.set_setting, f"health_ch:{ch.guild.id}", str(ch.id))
    await run(db.set_setting, f"health_msg:{ch.guild.id}", "")   # fresh post in the new channel
    if isinstance(ch, discord.CategoryChannel):
        flash(request, f"Saved. The bot will post the status in the {ch.name} category "
                       "(in its first text channel, or a new #bot-status channel).")
    else:
        flash(request, f"Saved. The bot will keep a status message in #{ch.name}.")
    return redirect("/status")


_STATUS_SAMPLES = {"at": 0.0, "data": []}


async def status_data(request):
    """Live JSON for the Status page (polled by the browser)."""
    if not authed(request):
        return JSONResponse({"error": "login"}, status_code=401)
    st = await run(botstatus.state)
    if time.time() - _STATUS_SAMPLES["at"] > 30:  # the graph only needs a refresh every 30 s
        _STATUS_SAMPLES.update(at=time.time(), data=await run(db.ping_samples, botstatus.GRAPH_HOURS))
    samples = _STATUS_SAMPLES["data"]
    return JSONResponse({
        "color": st["color"], "label": st["label"], "ping": st["ping"],
        "maintenance": st.get("maintenance", False),
        "boot": int(botstatus._BOOT),
        "samples": [p for _, p in samples if p is not None],
    })


# ---------- security (join gate) ----------
async def security_page(request):
    if not authed(request):
        return redirect("/login")
    b = discord_bot.bot
    data = await run(db.overview)
    servers = []
    for s in data["servers"]:
        guild = b.get_guild(s.guild_id) if b.is_ready() else None
        role = await security.find_role(guild) if guild else None
        me = guild.me if guild else None
        servers.append({
            "id": s.guild_id,
            "name": (guild.name if guild else s.name) or "Unnamed server",
            "joined": guild is not None,
            "gate": await run(security.gate_on_sync, s.guild_id),
            "log": await run(security.log_channel_sync, s.guild_id),
            "role": role.name if role else None,
            "role_ok": bool(role and me and me.top_role > role),
            "phone": security.phone_required(guild) if guild else False,
            "options": [(c.id, c.name) for c in guild.text_channels] if guild else [],
            "inv_on": (await run(db.get_setting, f"inviter_on:{s.guild_id}", "1")) == "1",
            "inv_channel": await run(db.get_setting, f"inviter_channel:{s.guild_id}", ""),
            "inv_log": await run(db.get_setting, f"inviter_log_channel:{s.guild_id}", ""),
            "inv_hours": await run(db.get_setting, f"inviter_board_hours:{s.guild_id}", "24") or "24",
            "inv_top": await run(inviters.top, s.guild_id, 0, 5),
            "rejoin_on": (await run(db.get_setting, f"rejoin_limit_on:{s.guild_id}", "1")) == "1",
            "dupe_block": (await run(db.get_setting, f"vrf_dupe_block:{s.guild_id}", "0")) == "1",
            "dev_locks": list(enumerate(await run(security.device_locks_sync, s.guild_id))),
            "rejoin_hours": await run(db.get_setting, f"rejoin_limit_hours:{s.guild_id}", "24") or "24",
        })
    pending = await run(db.list_joins, None, True, 200)
    history = [j for j in await run(db.list_joins, None, False, 80) if j.status != "pending"][:50]
    ctx = {
        "csrf": csrf_token(request),
        "flash": request.session.pop("flash", None),
        "servers": servers,
        "names": {s["id"]: s["name"] for s in servers},
        "pending": pending,
        "history": history,
        "invites": await run(inviters.recent, 0, 100),
        "intent_ok": security.members_intent_ok(),
        "online": _bot_online(),
        "tz": TZ_LABEL,
    }
    return templates.TemplateResponse(request=request, name="security.html", context=ctx)


async def security_inviters(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if form.get("action") == "post":
        g = discord_bot.bot.get_guild(gid) if discord_bot.bot.is_ready() else None
        flash(request, await inviters.post_board(discord_bot.bot, g) if g else "The bot is offline.")
        return redirect("/security")
    await run(db.set_setting, f"inviter_on:{gid}", "1" if form.get("on") == "1" else "0")
    await run(db.set_setting, f"inviter_channel:{gid}", str(parse_id(form.get("channel")) or ""))
    await run(db.set_setting, f"inviter_log_channel:{gid}", str(parse_id(form.get("log_channel")) or ""))
    raw = str(form.get("hours") or "24")
    await run(db.set_setting, f"inviter_board_hours:{gid}", str(max(0, min(168, int(raw)))) if raw.isdigit() else "24")
    flash(request, "Saved the inviter settings.")
    return redirect("/security")


async def _approved_guild(form):
    gid = parse_id(form.get("guild_id"))
    if gid is None or gid not in await run(db.allowed_guild_ids):
        return None, None
    return gid, discord_bot.bot.get_guild(gid)


async def security_gate(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, guild = await _approved_guild(form)
    if gid is None:
        flash(request, "That server is not approved.")
        return redirect("/security")
    if str(form.get("on", "")) == "1":
        if guild is None:
            flash(request, "The bot must be online and inside the server to turn the gate on.")
            return redirect("/security")
        try:
            flash(request, await security.enable_gate(guild))
        except Exception as e:  # noqa: BLE001
            log.exception("enable_gate failed")
            flash(request, f"Could not turn on the gate: {type(e).__name__}. Check the bot's permissions.")
    else:
        await security.disable_gate(gid)
        flash(request, "Join gate is OFF. New members can see the server right away.")
    return redirect("/security")


async def security_log(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, _ = await _approved_guild(form)
    if gid is None:
        flash(request, "That server is not approved.")
        return redirect("/security")
    ch = str(form.get("channel", "")).strip()
    await run(db.set_setting, f"gate_log:{gid}", ch if ch.isdigit() else "")
    flash(request, "Notification channel saved.")
    return redirect("/security")


async def security_tag_ban_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, guild = await _approved_guild(form)
    if gid is None:
        flash(request, "That server is not approved.")
        return redirect("/security")
    enabled = str(form.get("on", "")) == "1"
    tags_raw = str(form.get("tags", ""))[:2000]
    tags = []
    for item in tags_raw.replace("\r", "\n").replace(",", "\n").splitlines():
        tag = item.strip().lstrip("#").strip()
        if tag and tag.casefold() not in {x.casefold() for x in tags}:
            tags.append(tag[:32])
    dm = str(form.get("dm", "")).strip()[:1000]
    action = str(form.get("action", "kick")).lower()
    if action not in ("kick", "ban"):
        action = "kick"
    if enabled and not tags:
        flash(request, "Add at least one Server Tag before enabling Auto Ban.")
        return redirect("/security")
    await run(db.set_setting, f"tag_ban_on:{gid}", "1" if enabled else "0")
    await run(db.set_setting, f"tag_ban_tags:{gid}", "\n".join(tags))
    await run(db.set_setting, f"tag_ban_action:{gid}", action)
    await run(db.set_setting, f"tag_ban_dm:{gid}", dm)
    flash(request, "Tag Ban settings saved.")
    return redirect("/security")


async def security_decide(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    raw = str(form.get("id", "")).strip()
    jid = int(raw) if raw.isdigit() else None
    action = str(form.get("action", ""))
    if jid is None or action not in ("deny", "ban"):   # approving needs the member's code
        flash(request, "Invalid request.")
        return redirect("/security")
    if not discord_bot.bot.is_ready():
        flash(request, "The bot is not connected to Discord yet. Try again in a moment.")
        return redirect("/security")
    reason = str(form.get("reason", "")).strip()          # Deny box: why, and whether to DM it to them
    dm = str(form.get("dm", "")) == "1"
    try:
        result = await security.decide(jid, action, reason=reason, dm=dm)
    except Exception:
        log.exception("Unhandled security decision error (join_id=%s action=%s)", jid, action)
        result = "The action hit an internal error. Check Render logs for the matching join_id; no success was reported."
    flash(request, result)
    return redirect("/security")


def _deny_reasons_sync(ids: list) -> dict:
    """Saved deny reasons for these join requests: {join_id: {"text": reason, "dm": told them by DM}}."""
    if not ids:
        return {}
    keys = {security.deny_reason_key(i): i for i in ids}       # the first ones were kept in settings
    with db.Session() as s:
        rows = s.scalars(db.select(db.Setting).where(db.Setting.key.in_(list(keys))))
        out = {keys[r.key]: {"text": r.value[1:], "dm": r.value[:1] == "1"} for r in rows if r.value}
    out.update(db.deny_reasons(ids))                            # full-length reasons
    return out


# ---------- security v2: codes + live ----------
def _join_stats(days: int = 14) -> dict:
    """Numbers and a day-by-day chart for the Security insights panel (local dates)."""
    now_local = dt.datetime.now(TZ)
    today = now_local.date()
    first = today - dt.timedelta(days=days - 1)
    prev_first = first - dt.timedelta(days=days)
    rows = db.list_joins(None, False, 5000)

    def day_of(t):
        return t.replace(tzinfo=dt.timezone.utc).astimezone(TZ).date() if t else None

    buckets = {first + dt.timedelta(days=i): {"approved": 0, "rejected": 0, "pending": 0, "left": 0, "open": 0}
               for i in range(days)}
    cur = {"joins": 0, "codes": 0, "approved": 0, "rejected": 0}
    prev = {"joins": 0, "codes": 0, "approved": 0, "rejected": 0}
    waits = []
    for j in rows:
        d = day_of(j.joined_at)
        if d is None or d < prev_first:
            continue
        side = cur if d >= first else prev
        side["joins"] += 1
        if j.status != "allowed":
            side["codes"] += 1
        if j.status == "approved":
            side["approved"] += 1
        if j.status in ("denied", "banned"):
            side["rejected"] += 1
        if d >= first:
            key = {"approved": "approved", "denied": "rejected", "banned": "rejected",
                   "pending": "pending", "left": "left"}.get(j.status, "open")
            buckets[d][key] += 1
            if j.status == "approved" and j.decided_at and j.joined_at:
                waits.append((j.decided_at - j.joined_at).total_seconds() / 60)

    def delta(k):
        a, b = cur[k], prev[k]
        if b == 0:
            return "new" if a else ""
        pct = round((a - b) / b * 100)
        return f"{'+' if pct >= 0 else ''}{pct}%"

    decided = cur["approved"] + cur["rejected"]
    waits.sort()
    med = waits[len(waits) // 2] if waits else None
    if med is None:
        med_txt = "\u2014"
    elif med < 60:
        med_txt = f"{max(1, round(med))}m"
    else:
        med_txt = f"{med / 60:.1f}h"

    top = max([sum(v.values()) for v in buckets.values()] + [1])
    step = 1 if top <= 5 else (2 if top <= 10 else (5 if top <= 25 else 10))
    ymax = ((top + step - 1) // step) * step
    chart, x = [], 0
    for d, v in buckets.items():
        y = 0
        segs = []
        for k in ("approved", "rejected", "pending", "left", "open"):
            if v[k]:
                segs.append({"k": k, "y": y, "h": v[k]})
                y += v[k]
        chart.append({"label": d.strftime("%b %d"), "short": d.strftime("%d"), "total": y,
                      "segs": segs, "x": x, "today": d == today, "v": v})
        x += 1
    return {
        "days": days, "cur": cur, "pending_now": sum(1 for j in rows if j.status == "pending"),
        "rate": f"{round(cur['approved'] / decided * 100)}%" if decided else "\u2014",
        "median": med_txt, "d_joins": delta("joins"), "d_codes": delta("codes"),
        "d_approved": delta("approved"), "d_rejected": delta("rejected"),
        "chart": chart, "ymax": ymax, "ticks": list(range(0, ymax + 1, step)),
        "totals": {k: sum(v[k] for v in buckets.values()) for k in ("approved", "rejected", "pending", "left", "open")},
    }


def _tag_of(b, guild_id: int, user_id: int) -> dict | None:
    """The server tag this person shows next to their name (Discord's Server Tags), from the bot's member list."""
    g = b.get_guild(guild_id) if b.is_ready() else None
    m = g.get_member(user_id) if g is not None else None
    pg = getattr(m, "primary_guild", None) if m is not None else None
    if pg is None or not getattr(pg, "tag", None) or getattr(pg, "identity_enabled", None) is False:
        return None
    try:
        badge = pg.badge.url if pg.badge else ""
    except Exception:
        badge = ""
    return {"tag": str(pg.tag), "gid": pg.id or 0, "badge": badge}


def _tag_groups(b, pending: list, our_ids: set) -> list:
    """People waiting, grouped by the server tag they wear: your server's tag first, then other tags A to Z,
    then people with no tag."""
    groups = {}
    for j in pending:
        t = _tag_of(b, j.guild_id, j.user_id)
        if t:
            ours = t["gid"] in our_ids
            key = (0 if ours else 1, t["tag"].casefold(), t["gid"])
        else:
            ours, key = False, (2, "", 0)
        if key not in groups:
            other = b.get_guild(t["gid"]) if t and t["gid"] and not ours and b.is_ready() else None
            groups[key] = {"tag": t, "ours": ours, "server": other.name if other else "", "rows": []}
        groups[key]["rows"].append(j)
    return [groups[k] for k in sorted(groups)]


async def _guild_names() -> dict:
    b = discord_bot.bot
    data = await run(db.overview)
    names = {}
    for s in data["servers"]:
        g = b.get_guild(s.guild_id) if b.is_ready() else None
        names[s.guild_id] = (g.name if g else s.name) or "Unnamed server"
    return names


async def _security_lists(request) -> dict:
    b = discord_bot.bot
    names = await _guild_names()
    pending = await run(db.list_joins, None, True, 200)
    codes = {j.id: await run(security.panel_status_sync, j.id) for j in pending}
    stats = await run(_join_stats)
    tag_groups = _tag_groups(b, pending, set(names))
    return {"csrf": csrf_token(request), "pending": pending, "codes": codes,
            "names": names, "multi": len(names) > 1, "tz": TZ_LABEL, "stats": stats,
            "tag_groups": tag_groups, "tag_count": sum(len(g["rows"]) for g in tag_groups if g["tag"])}


async def _reason_page(request, status: str):
    """Deny reasons / Ban reasons pages: everyone denied or banned, newest first, with the reason given."""
    if not authed(request):
        return redirect("/login")
    names = await _guild_names()
    rows = await run(db.decided_joins, status, 300)
    ban = status == "banned"
    return templates.TemplateResponse(request=request, name="reasons.html", context={
        "rows": rows, "reasons": await run(_deny_reasons_sync, [j.id for j in rows]),
        "names": names, "multi": len(names) > 1, "tz": TZ_LABEL,
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "report": await run(_report_info, "ban" if ban else "deny"),
        "title": "Ban reasons" if ban else "Deny reasons",
        "lead": ("Everyone you banned on the Security page, newest first, with the reason you gave." if ban
                 else "Everyone you denied on the Security page, newest first, with the reason you gave."),
        "when": "Banned" if ban else "Denied",
        "empty": ("Nobody banned yet. When you press Ban on the Security page, they show up here." if ban else
                  "Nobody denied yet. When you press Deny on the Security page, they show up here.")})



async def global_logcat_page(request):
    """Shared, persistent activity feed for admins."""
    if not authed(request):
        return redirect("/login")
    return _global_logcat_html(("/" + ADMIN_PATH + "/api/logcat") if ADMIN_PATH else "/api/logcat", "ADMIN GLOBAL LOGCAT")


async def member_global_logcat_page(request):
    """Shared, persistent activity feed for authenticated members."""
    if not member_authed(request):
        return redirect("/members/login")
    why = await _member_access(request.session.get("member", ""))
    if why:
        request.session.pop("member", None)
        flash(request, _ACCESS_MSG[why])
        return redirect("/members/login")
    return _global_logcat_html("/watch/api/logcat", "GLOBAL LIVE LOGCAT")


def _global_logcat_html(api_url: str, heading: str):
    page = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>Global Live Logcat</title><style>
:root{color-scheme:dark}*{box-sizing:border-box}body{margin:0;background:#0b0e14;color:#eef1f6;font:15px/1.5 system-ui,Segoe UI,sans-serif}
main{max-width:1100px;margin:36px auto;padding:0 18px}.top{display:flex;align-items:center;gap:14px;flex-wrap:wrap}
h1{font-size:26px;margin:0}.sub{color:#929db0;margin:5px 0 22px}.live{color:#4ade80;font-size:12px;font-weight:700}
a{color:#aab4ff}.feed{display:grid;gap:10px}.item{background:#141b29;border:1px solid #293449;border-radius:12px;padding:14px 16px}
.meta{display:flex;gap:10px;flex-wrap:wrap;color:#9aa6bb;font-size:12px}.user{font-weight:700;color:#fff}.kind{color:#aab4ff;font-weight:700}
.detail{white-space:pre-wrap;overflow-wrap:anywhere;margin-top:7px}.empty{padding:30px;text-align:center;color:#9aa6bb;border:1px dashed #354158;border-radius:12px}
</style></head><body><main><div class="top"><h1>""" + html_escape(heading) + """</h1><span class="live">● LIVE</span><span style="margin-left:auto"><a href=\"" + ("/" if heading.startswith("ADMIN") else "/watch") + "\">Back to dashboard</a></span></div>
<p class="sub">Shared member generation activity · Saved in the server database · Updates automatically</p>
<div id="feed" class="feed"><div class="empty">Loading activity…</div></div></main>
<script>
const feed=document.getElementById('feed'), api=""" + json.dumps(api_url) + """;
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
async function refresh(){try{const r=await fetch(api,{cache:'no-store',credentials:'same-origin'});if(!r.ok)throw Error('Session expired');const d=await r.json();
if(!d.items.length){feed.innerHTML='<div class="empty">No member activity recorded yet.</div>';return;}
feed.innerHTML=d.items.map(x=>'<article class="item"><div class="meta"><span class="user">'+esc(x.username)+'</span><span class="kind">'+esc(x.kind)+'</span><span>'+esc(x.when)+'</span><span>'+esc(x.status)+'</span></div><div class="detail">'+esc(x.detail||'')+'</div></article>').join('');
}catch(e){feed.innerHTML='<div class="empty">'+esc(e.message||'Unable to load activity')+'</div>';}}
refresh();setInterval(refresh,4000);
</script></body></html>"""
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


async def global_logcat_api(request):
    """Return persistent shared member-generation events; owner activity is always hidden."""
    if request.session.get("auth") is not True:
        if not member_authed(request) or await _member_access(request.session.get("member", "")):
            return JSONResponse({"error": "login"}, status_code=401)
    excluded = set(int(x) for x in getattr(discord_bot, "OWNER_IDS", set()) if str(x).isdigit())
    items = []
    usage = await run(db.recent_logs, None, None, 250)
    for row in usage:
        if int(row.user_id or 0) in excluded:
            continue
        detail = (row.prompt or "").strip() or (row.error or "").strip()
        items.append({"id": "u" + str(row.id), "ts": row.ts, "username": row.username or "Member",
                      "kind": row.command or "Generation", "status": row.status or "ok",
                      "detail": detail[:700]})
    prompts = await run(db.prompt_logs, 250)
    for row in prompts:
        if int(row.user_id or 0) in excluded:
            continue
        items.append({"id": "p" + str(row.id), "ts": row.created_at,
                      "username": row.username or "Member",
                      "kind": row.niche_label or row.niche or "Prompt generated",
                      "status": "generated", "detail": (row.prompt_text or "")[:700]})
    items.sort(key=lambda x: x["ts"] or dt.datetime.min, reverse=True)
    result = []
    for x in items[:250]:
        ts = x["ts"]
        result.append({"id": x["id"], "username": x["username"], "kind": x["kind"],
                       "status": x["status"],
                       "when": ts.replace(tzinfo=dt.timezone.utc).astimezone(TZ).strftime("%Y-%m-%d %I:%M:%S %p") if ts else "",
                       "detail": x["detail"]})
    return JSONResponse({"items": result}, headers={"Cache-Control": "no-store"})


async def prompt_log_page(request):
    """Prompt log: every prompt a member got from the panel, newest first, plus the notify-channel picker."""
    if not authed(request):
        return redirect("/login")
    names = await _guild_names()
    rows = await run(db.prompt_logs, 300)
    return templates.TemplateResponse(request=request, name="prompt_log.html", context={
        "rows": rows, "names": names, "multi": len(names) > 1, "tz": TZ_LABEL,
        "total": await run(db.prompt_log_total), "top": await run(db.prompt_user_counts, 8),
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "report": await run(_report_info, "prompt")})


async def denied_page(request):
    return await _reason_page(request, "denied")


async def banned_page(request):
    return await _reason_page(request, "banned")


async def joins_page(request):
    """Recent joins: everyone who joined and what happened (its own page, out of Security)."""
    if not authed(request):
        return redirect("/login")
    names = await _guild_names()
    history = [j for j in await run(db.list_joins, None, False, 300) if j.status != "pending"][:200]
    reasons = await run(_deny_reasons_sync, [j.id for j in history if j.status in ("denied", "banned")])
    return templates.TemplateResponse(request=request, name="joins.html", context={
        "history": history, "reasons": reasons, "names": names, "multi": len(names) > 1, "tz": TZ_LABEL,
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "report": await run(_report_info, "join")})


REPORT_PAGES = {"deny": "/denied", "ban": "/banned", "join": "/joins", "prompt": "/prompt-log", "link": "/links"}
REPORT_LABELS = {"deny": "Post each deny in", "ban": "Post each ban in", "join": "Post each new member in",
                 "prompt": "Notify each prompt in", "link": "Report blocked links in"}


def _report_info(kind: str) -> dict:
    """Channel picker for a report page: channels the bot can post in (by category), and where it posts now."""
    b = discord_bot.bot
    cur = []
    for gid in sorted(db.allowed_guild_ids()):
        raw = db.get_setting(security.report_key(kind, gid), "")
        ch = b.get_channel(int(raw)) if raw.isdigit() and b.is_ready() else None
        if ch is not None:
            cur.append({"id": str(ch.id), "name": ch.name, "server": ch.guild.name})
    return {"kind": kind, "label": REPORT_LABELS[kind], "servers": panel_info()["servers"],
            "current": cur, "ids": [c["id"] for c in cur]}


async def report_channel_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    kind = str(form.get("kind", ""))
    if kind not in REPORT_PAGES:
        flash(request, "Invalid request.")
        return redirect("/security")
    back = REPORT_PAGES[kind]
    allowed = await run(db.allowed_guild_ids)
    cid = str(form.get("channel", "")).strip()
    if not cid:
        for gid in allowed:
            await run(db.set_setting, security.report_key(kind, gid), "")
        flash(request, "Saved. The bot won't post these in Discord anymore.")
        return redirect(back)
    b = discord_bot.bot
    ch = b.get_channel(int(cid)) if cid.isdigit() and b.is_ready() else None
    if ch is None or getattr(ch, "guild", None) is None or ch.guild.id not in allowed:
        flash(request, "Pick a channel first.")
        return redirect(back)
    await run(db.set_setting, security.report_key(kind, ch.guild.id), str(ch.id))
    what = {"deny": "every deny, with the reason,", "ban": "every ban, with the reason,",
            "join": "every new member, and update it when you decide,",
            "prompt": "every prompt a member gets, with who asked and the prompt,",
            "link": "every blocked link, with who sent it,"}[kind]
    flash(request, f"Saved. The bot will post {what} in #{ch.name}.")
    return redirect(back)



async def public_ip_verify_submit(request):
    form = await request.form()

    def form_response(error=None, success=None, status_code=200):
        return templates.TemplateResponse(request=request, name="ip_locator.html",
            context={"csrf": csrf_token(request), "error": error, "success": success,
                     "is_admin": False, "records": []}, status_code=status_code)

    if not valid_csrf(request, form):
        return form_response("Your session expired. Reload and try again.", status_code=400)
    ip = request.client.host if request.client else ""
    if not ip:
        return form_response("Unable to determine the connection IP.", status_code=400)
    if _too_many("public-ip:" + ip, limit=3, window=3600):
        return form_response("Too many submissions. Please try again later.", status_code=429)
    import ipaddress
    try:
        addr = ipaddress.ip_address(ip)
        if not addr.is_global:
            raise ValueError()
    except ValueError:
        return form_response("Your public IP could not be verified by this service.", status_code=400)
    user_id = str(form.get("discord_id", "")).strip()
    if not user_id.isdigit() or not (15 <= len(user_id) <= 20):
        return form_response("Enter a valid 15–20 digit Discord User ID.", status_code=400)
    if form.get("consent") != "yes":
        return form_response("Please confirm consent before submitting.", status_code=400)
    label = str(form.get("username", "")).strip()[:100]
    payload = json.dumps({"discord_id": user_id, "username": label,
        "consent": True, "identity_note": "Self-submitted; Discord account ownership not independently verified."})
    await run(db.add_device_log, "web", "browser", "web", "Public IP verification",
               payload, "/ip-locator", request.headers.get("user-agent", ""), ip)
    return form_response(success="Your IP verification was submitted. The administrator can view its approximate IP location. Your Discord ID is a self-reported label, not proof of account ownership.")


async def _build_ip_locator_records():
    checks = await run(db.list_device_checks, 400)
    logs = await run(db.list_device_logs, 400)
    overview = await run(db.overview)
    server_names = {int(s.guild_id): (s.name or "Discord server") for s in overview.get("servers", [])}

    def _web_links():
        """Website username -> (Discord ID, Discord name, server ID) so member activity rows show
        the same Discord identity and server as the Website accounts page."""
        out = {}
        gids = sorted(db.allowed_guild_ids())
        for u in db.list_web_users(2000):
            uid = int(getattr(u, "discord_user_id", 0) or 0)
            gid = next((g for g in gids if uid and db.is_registered_approved(g, uid)), 0)
            out[(u.username or "").lower()] = (uid, getattr(u, "discord_name", "") or "", gid)
        return out

    web_links = await run(_web_links)
    records = []
    for item in checks:
        ip = (item.ip_address or "").strip()
        if not ip:
            continue
        gid = int(item.guild_id or 0)
        records.append({"ip": ip, "member": item.username or "Unknown member",
                        "user_id": str(item.user_id), "source": "Verification", "device": "Discord verification",
                        "guild_id": str(gid) if gid else "",
                        "server_name": server_names.get(gid, "Unknown server"),
                        "created_at": item.created_at})
    for item in logs:
        ip = (item.ip_address or "").strip()
        if not ip:
            continue
        if item.event_type == "Public IP verification":
            try:
                details = json.loads(item.message or "{}")
            except (TypeError, ValueError):
                details = {}
            records.append({"ip": ip, "member": details.get("username") or "Public user",
                            "user_id": str(details.get("discord_id") or ""),
                            "source": "Consent-based public verification", "device": "Browser details unavailable",
                            "guild_id": "", "server_name": "Public / outsider",
                            "created_at": item.created_at})
        elif item.event_type in ("login_success", "login_failed", "prompt_page_access",
                                  "prompt_generate", "prompt_chat"):
            member_name = (item.message or "").removeprefix("Member: ").split(" | ", 1)[0].strip() or "Member"
            source_labels = {
                "login_success": "Member login",
                "login_failed": "Failed member login",
                "prompt_page_access": "Prompt page access",
                "prompt_generate": "Prompt / image generation",
                "prompt_chat": "Prompt workspace AI chat",
            }
            uid, dname, gid = web_links.get(member_name.lower(), (0, "", 0))
            if not uid:
                server_label = "Not linked to Discord"
            elif gid:
                server_label = server_names.get(gid, "Discord server")
            else:
                server_label = "No approved server"
            records.append({"ip": ip, "member": member_name + (f" ({dname})" if dname and dname != member_name else ""),
                            "user_id": str(uid) if uid else "", "source": source_labels.get(item.event_type, "Member activity"),
                            "device": " · ".join(x for x in (item.platform, item.browser, item.device) if x) or "Unknown device",
                            "guild_id": str(gid) if gid else "", "server_name": server_label,
                            "created_at": item.created_at})
        else:
            records.append({"ip": ip, "member": "Browser diagnostics",
                            "user_id": "", "source": "Diagnostics",
                            "device": " · ".join(x for x in (item.platform, item.browser, item.device) if x) or "Unknown device",
                            "guild_id": "", "server_name": "Website diagnostics",
                            "created_at": item.created_at})
    records.sort(key=lambda x: x["created_at"] or dt.datetime.min, reverse=True)
    return records[:400]


def _ip_record_json(record):
    created = record.get("created_at")
    if created is not None:
        if created.tzinfo is None:
            created = created.replace(tzinfo=dt.timezone.utc)
        created = created.astimezone(dt.timezone.utc).isoformat()
    return {**record, "created_at": created}


async def ip_locator_page(request):
    if not authed(request):
        return templates.TemplateResponse(request=request, name="ip_locator.html",
            context={"csrf": csrf_token(request), "error": None, "success": None,
                     "is_admin": False, "records": []})
    records = await _build_ip_locator_records()
    return templates.TemplateResponse(request=request, name="ip_locator.html",
        context={"records": records, "csrf": csrf_token(request),
                 "error": None, "success": None, "is_admin": True})


async def ip_locator_live(request):
    if not authed(request):
        return JSONResponse({"ok": False, "error": "Authentication required"}, status_code=401)
    records = await _build_ip_locator_records()
    return JSONResponse({"ok": True, "records": [_ip_record_json(r) for r in records],
                         "count": len(records), "updated_at": dt.datetime.now(dt.timezone.utc).isoformat()})


async def ip_lookup(request):
    if not authed(request):
        return JSONResponse({"ok": False, "error": "Authentication required"}, status_code=401)
    import ipaddress
    import urllib.request
    import urllib.error

    raw = str(request.query_params.get("ip", "")).strip()
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Enter a valid IPv4 or IPv6 address."}, status_code=400)
    if not addr.is_global:
        return JSONResponse({"ok": False, "error": "Private, local, and reserved IP addresses do not have public geolocation."}, status_code=400)

    def fetch_json(url):
        req = urllib.request.Request(url, headers={
            "User-Agent": "DabidBots-IP-Locator/1.1",
            "Accept": "application/json",
        })
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.loads(response.read(16000).decode("utf-8"))

    def fetch_location():
        # Try the primary provider first, then use a separate HTTPS provider
        # if it is down, rate-limited, or unreachable from the hosting region.
        errors = []
        try:
            data = fetch_json("https://ipwho.is/" + raw)
            if data.get("success"):
                conn = data.get("connection") or {}
                return {
                    "city": data.get("city"), "region": data.get("region"),
                    "country": data.get("country"), "postal": data.get("postal"),
                    "latitude": data.get("latitude"), "longitude": data.get("longitude"),
                    "isp": conn.get("isp"), "org": conn.get("org"),
                    "provider": "ipwho.is",
                }
            errors.append("ipwho.is: " + str(data.get("message", "lookup unsuccessful"))[:160])
        except Exception as exc:
            log.warning("IP geolocation provider ipwho.is failed: %s", exc)
            errors.append("ipwho.is: " + type(exc).__name__)

        try:
            data = fetch_json("https://ipapi.co/" + raw + "/json/")
            if data.get("error"):
                errors.append("ipapi.co: " + str(data.get("reason", "lookup unsuccessful"))[:160])
            else:
                org = data.get("org")
                return {
                    "city": data.get("city"), "region": data.get("region"),
                    "country": data.get("country_name") or data.get("country"),
                    "postal": data.get("postal"), "latitude": data.get("latitude"),
                    "longitude": data.get("longitude"), "isp": org, "org": org,
                    "provider": "ipapi.co",
                }
        except Exception as exc:
            log.warning("IP geolocation provider ipapi.co failed: %s", exc)
            errors.append("ipapi.co: " + type(exc).__name__)

        log.error("All IP geolocation providers failed (%s)", "; ".join(errors))
        return None

    data = await run(fetch_location)
    if not data:
        return JSONResponse({
            "ok": False,
            "error": "All IP lookup providers are currently unavailable. Check the Render service logs and try again later."
        }, status_code=502)

    lat, lon = data.get("latitude"), data.get("longitude")
    map_url = ""
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        map_url = "https://www.openstreetmap.org/?mlat={}&mlon={}#map=10/{}/{}".format(lat, lon, lat, lon)
    return JSONResponse({"ok": True, "ip": raw, "city": data.get("city"),
        "region": data.get("region"), "country": data.get("country"),
        "postal": data.get("postal"), "latitude": lat, "longitude": lon,
        "isp": data.get("isp"), "org": data.get("org"),
        "provider": data.get("provider"), "map_url": map_url})




async def device_logs_page(request):
    if not authed(request): return redirect("/login")
    rows = await run(db.list_device_logs, 400)
    checks = await run(db.list_device_checks, 400)
    joins = await run(db.list_joins, None, False, 400)
    join_map = {j.id: j for j in joins}
    verification_rows = []
    verification_android = 0
    verification_ios = 0
    for check in checks:
        join = join_map.get(check.join_id)
        ua = (check.user_agent or "").lower()
        device_text = (check.device or "").lower()
        platform = "iOS" if any(x in ua for x in ("iphone", "ipad", "ipod")) else ("Android" if "android" in ua or "android" in device_text else "Other")
        if platform == "Android":
            verification_android += 1
        elif platform == "iOS":
            verification_ios += 1
        verification_rows.append({
            "username": check.username or (join.username if join else ""),
            "user_id": check.user_id,
            "status": join.status if join else "recorded",
            "ip_address": check.ip_address,
            "device": check.device,
            "platform": platform,
            "created_at": check.created_at,
            "result": check.result,
        })
    android_events = sum(1 for r in rows if (r.platform or "").lower() == "android") + verification_android
    ios_events = sum(1 for r in rows if (r.platform or "").lower() == "ios") + verification_ios
    total_events = len(rows) + len(checks)
    return templates.TemplateResponse(request=request, name="device_logs.html", context={
        "csrf": csrf_token(request), "rows": rows, "verification_rows": verification_rows,
        "total_events": total_events, "android_events": android_events, "ios_events": ios_events,
        "pending_joins": [j for j in joins if j.status == "pending"],
        "flash": request.session.pop("flash", None)})


async def device_logs_ingest(request):
    try: data = await request.json()
    except Exception: return JSONResponse({"ok": False}, status_code=400)
    if not isinstance(data, dict) or data.get("consent") is not True: return JSONResponse({"ok": False}, status_code=400)
    import re
    message = str(data.get("message", ""))[:2000]
    message = re.sub(r"(?i)(token|password|authorization|api[_-]?key)\s*[:=]\s*[^\s,;]+", r"\1=[redacted]", message)
    await run(db.add_device_log, str(data.get("platform", "unknown")), str(data.get("browser", "")), str(data.get("device", "")), str(data.get("type", "error")), message, str(data.get("page", "")), request.headers.get("user-agent", ""), _client_ip(request))
    return JSONResponse({"ok": True})



async def android_logcat_ingest(request):
    expected = apikeys.env("ANDROID_LOGCAT_API_KEY")
    supplied = request.headers.get("x-logcat-key", "")
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"ok": False}, status_code=400)
    if not isinstance(data, dict) or data.get("consent") is not True:
        return JSONResponse({"ok": False, "error": "explicit consent required"}, status_code=400)
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries or len(entries) > 100:
        return JSONResponse({"ok": False, "error": "entries must contain 1-100 items"}, status_code=400)
    clean = []
    import re
    for item in entries:
        if not isinstance(item, dict):
            continue
        message = str(item.get("message", ""))[:4000]
        message = re.sub(r"(?i)(token|password|authorization|api[_-]?key)\\s*[:=]\\s*[^\\s,;]+", r"\\1=[redacted]", message)
        clean.append({"device_id": item.get("device_id", ""), "device_name": item.get("device_name", ""),
                      "app_version": item.get("app_version", ""), "priority": item.get("priority", "I"),
                      "tag": item.get("tag", ""), "message": message})
    if not clean:
        return JSONResponse({"ok": False, "error": "no valid entries"}, status_code=400)
    await run(db.add_android_logcat_entries, clean)
    return JSONResponse({"ok": True, "accepted": len(clean)})


async def android_logcat_page(request):
    if not authed(request):
        return redirect("/login")
    rows = await run(db.list_android_logcat_entries, 300)
    return templates.TemplateResponse(request=request, name="android_logcat.html", context={"rows": rows})


async def security_page_v2(request):
    if not authed(request):
        return redirect("/login")
    b = discord_bot.bot
    data = await run(db.overview)
    servers = []
    for s in data["servers"]:
        guild = b.get_guild(s.guild_id) if b.is_ready() else None
        role = await security.find_role(guild) if guild else None
        me = guild.me if guild else None
        servers.append({
            "id": s.guild_id,
            "name": (guild.name if guild else s.name) or "Unnamed server",
            "joined": guild is not None,
            "gate": await run(security.gate_on_sync, s.guild_id),
            "log": await run(security.log_channel_sync, s.guild_id),
            "role": role.name if role else None,
            "role_ok": bool(role and me and me.top_role > role),
            "phone": security.phone_required(guild) if guild else False,
            "options": [(c.id, c.name) for c in guild.text_channels] if guild else [],
            "tag_ban_on": await run(db.get_setting, f"tag_ban_on:{s.guild_id}", "0") == "1",
            "tag_ban_tags": await run(db.get_setting, f"tag_ban_tags:{s.guild_id}", ""),
            "tag_ban_action": await run(db.get_setting, f"tag_ban_action:{s.guild_id}", "kick"),
            "tag_ban_dm": await run(db.get_setting, f"tag_ban_dm:{s.guild_id}", "You have been removed from {server} because your Discord Server Tag ({tag}) is not allowed."),
            "is_gateway": bool(await run(db.get_setting, f"vrf_gatecom:{s.guild_id}", "")),
            # These were only filled on the old Security page, so the live page showed them empty
            # and saving there wiped them.
            "rejoin_on": (await run(db.get_setting, f"rejoin_limit_on:{s.guild_id}", "1")) == "1",
            "dupe_block": (await run(db.get_setting, f"vrf_dupe_block:{s.guild_id}", "0")) == "1",
            "dev_locks": list(enumerate(await run(security.device_locks_sync, s.guild_id))),
            "rejoin_hours": await run(db.get_setting, f"rejoin_limit_hours:{s.guild_id}", "24") or "24",
            "rejoin_list": await run(db.rejoin_cooldowns, s.guild_id,
                                     int(await run(db.get_setting, f"rejoin_limit_hours:{s.guild_id}", "24") or 24)),
            "rejoin_history": await run(db.rejoin_history, s.guild_id),
            "inv_on": (await run(db.get_setting, f"inviter_on:{s.guild_id}", "1")) == "1",
            "inv_channel": await run(db.get_setting, f"inviter_channel:{s.guild_id}", ""),
            "inv_log": await run(db.get_setting, f"inviter_log_channel:{s.guild_id}", ""),
            "inv_hours": await run(db.get_setting, f"inviter_board_hours:{s.guild_id}", "24") or "24",
            "inv_top": await run(inviters.top, s.guild_id, 0, 5),
        })
    ctx = await _security_lists(request)
    import verify as _vrf
    vrf_waiting = []
    for w in await run(_vrf.waiting_codes):
        g = b.get_guild(w["gid"]) if b.is_ready() else None
        m = g.get_member(w["uid"]) if g else None
        vrf_waiting.append({**w, "name": str(m) if m else str(w["uid"]),
                            "server": g.name if g else str(w["gid"]),
                            "left_min": max(0, int((w["expires"] - time.time()) // 60))})
    ctx.update({
        "flash": request.session.pop("flash", None),
        "servers": servers,
        "intent_ok": security.members_intent_ok(),
        "online": _bot_online(),
        "vrf_waiting": vrf_waiting,
        "invites": await run(inviters.recent, 0, 100),
        "names": {s["id"]: s["name"] for s in servers},
        "tz": TZ_LABEL,
        "notify": [{"id": s["id"], "name": s["name"], "joined": s.get("joined"),
                    "options": s.get("options") or [],
                    "gate": await run(db.get_setting, f"gate_log:{s['id']}", ""),
                    "vrf": await run(db.get_setting, f"vrf_log_channel:{s['id']}", ""),
                    "redeem": (await run(db.get_setting, f"redeem_log_ch:{s['id']}", "")
                               if await run(db.get_setting, f"redeem_log_on:{s['id']}", "0") == "1" else "")}
                   for s in servers],
    })
    return templates.TemplateResponse(request=request, name="security.html", context=ctx)


async def security_live(request):
    if not authed(request):
        return JSONResponse({"error": "login"}, status_code=401)
    ctx = await _security_lists(request)
    env = templates.env
    return JSONResponse({
        "pending_html": env.get_template("_sec_pending.html").render(**ctx),
        "pending_count": len(ctx["pending"]),
        "stats_html": env.get_template("_sec_stats.html").render(**ctx),
    }, headers={"Cache-Control": "no-store"})


async def security_verify(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    if not discord_bot.bot.is_ready():
        flash(request, "The bot is not connected to Discord yet. Try again in a moment.")
        return redirect("/security")
    flash(request, await security.verify_code(str(form.get("code", ""))))
    return redirect("/security")


async def security_resend(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    raw = str(form.get("id", "")).strip()
    if not raw.isdigit():
        flash(request, "Invalid request.")
        return redirect("/security")
    if not discord_bot.bot.is_ready():
        flash(request, "The bot is not connected to Discord yet. Try again in a moment.")
        return redirect("/security")
    flash(request, await security.resend_code(int(raw)))
    return redirect("/security")


# ---------- hide the admin panel behind a secret path ----------
ADMIN_PATH = os.getenv("ADMIN_PATH", "").strip().strip("/")
ADMIN_HOSTS = {h.strip().lower() for h in os.getenv("ADMIN_HOSTS", "").split(",") if h.strip()}
SITE_NAME = os.getenv("SITE_NAME", "Syndicate")
_PUBLIC = ("/v/", "/health", "/api/public/", "/api/android-logcat", "/static/", "/manifest", "/join", "/members/", "/watch", "/voiceover", "/video-studio", "/image-studio", "/prompt-creator", "/ip-locator")
_PLAIN_CSS = ("body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0f131a;color:#e6e9ef;"
              "font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}"
              ".c{text-align:center;padding:24px;max-width:420px}h1{font-size:28px;margin:0 0 8px}p{color:#9aa3b2;margin:0}")


def _plain_page(title: str, text: str) -> bytes:
    t = html_escape(title)
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
            f"content='width=device-width, initial-scale=1'><meta name='robots' content='noindex'>"
            f"<title>{t}</title><style>{_PLAIN_CSS}</style></head><body><div class='c'><h1>{t}</h1>"
            f"<p>{html_escape(text)}</p></div></body></html>").encode()


_MEMBER_EXACT = {"/members/login", "/members/logout", "/members/reset-password", "/join", "/manifest.webmanifest", "/voiceover", "/video-studio", "/image-studio", "/prompt-creator"}
_MEMBER_PREFIX = ("/watch", "/v/")


def _is_member_path(p: str) -> bool:
    return p in _MEMBER_EXACT or p == "/watch" or p.startswith(_MEMBER_PREFIX)


class AdminPath:
    """With ADMIN_PATH set, the panel only answers at /<ADMIN_PATH>/...; the site root is a plain page."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not ADMIN_PATH:
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if path.startswith(_PUBLIC):
            return await self.app(scope, receive, send)
        pre = "/" + ADMIN_PATH
        host = dict(scope.get("headers") or []).get(b"host", b"").decode().split(":")[0].lower()
        path = path.rstrip("/") or "/"
        # Normalize URL path shape; the secret itself remains case-sensitive.
        if path == pre or path.startswith(pre + "/"):
            if ADMIN_HOSTS and host not in ADMIN_HOSTS:
                log.warning("AdminPath denied host=%r path_prefix_match=true; check ADMIN_HOSTS against Render/custom domain.", host)
                return await self._send(send, 404, _plain_page("Not found", "This page doesn't exist."))
            inner = path[len(pre):] or "/"
            # Member pages never live under the secret admin path: send them to the plain address,
            # so members never see (or share) the admin path in their links.
            if _is_member_path(inner):
                qs = scope.get("query_string", b"")
                loc = inner + ("?" + qs.decode("latin-1") if qs else "")
                await send({"type": "http.response.start", "status": 302,
                            "headers": [(b"location", loc.encode("latin-1")), (b"cache-control", b"no-store"),
                                        (b"content-length", b"0")]})
                await send({"type": "http.response.body", "body": b""})
                return
            scope = dict(scope, path=inner, raw_path=inner.encode(), via_admin_path=True)
            return await self.app(scope, receive, self._rewriter(send, pre.encode()))
        if path == "/":
            html = await _render_landing()
            return await self._send(send, 200, html.encode())

        # Keep ordinary declared website endpoints reachable on the canonical
        # domain too. Previously AdminPath returned a blanket 404 for every
        # non-prefixed path, including valid pages and APIs, making the whole
        # site appear broken after ADMIN_PATH was enabled.
        original_scope = scope
        for route in getattr(self.app, "routes", ()):
            try:
                match, _child_scope = route.matches(original_scope)
                if getattr(match, "name", str(match)) == "FULL":
                    return await self.app(scope, receive, send)
            except Exception:
                continue
        return await self._send(send, 404, _plain_page("Not found", "This page doesn't exist."))

    @staticmethod
    async def _send(send, status, body):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/html; charset=utf-8"),
                                (b"content-length", str(len(body)).encode()), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    def _rewriter(send, pre: bytes):
        state = {"start": None, "chunks": [], "rewrite": False}
        swaps = [(b'href="/', b'href="' + pre + b"/"), (b'action="/', b'action="' + pre + b"/"),
                 (b"fetch('/", b"fetch('" + pre + b"/"), (b"location.href = '/", b"location.href = '" + pre + b"/"),
                 (b'href=\\"/', b'href=\\"' + pre + b"/"), (b'action=\\"/', b'action=\\"' + pre + b"/")]

        def fix_headers(headers):
            out = []
            for k, v in headers:
                if k.lower() == b"location" and v.startswith(b"/") and not v.startswith(pre + b"/") and v != pre:
                    v = pre + v
                out.append((k, v))
            return out

        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = fix_headers(list(message.get("headers") or []))
                ctype = dict((k.lower(), v) for k, v in headers).get(b"content-type", b"")
                state["rewrite"] = ctype.startswith(b"text/html") or ctype.startswith(b"application/json")
                message = dict(message, headers=headers)
                if not state["rewrite"]:
                    return await send(message)
                state["start"] = message
                return
            if message["type"] == "http.response.body" and state["rewrite"]:
                state["chunks"].append(message.get("body", b""))
                if message.get("more_body"):
                    return
                body = b"".join(state["chunks"])
                # Only transform text/html response bodies; ASGI body chunks are bytes.
                content_type = next((v for k, v in state["start"]["headers"] if k.lower() == b"content-type"), b"")
                if b"text/html" in content_type.lower():
                    # swaps are byte pairs; keep the response as bytes throughout.
                    for old, new in swaps:
                        body = body.replace(old, new)
                    body = body.replace(b"\\\n", b"\n").replace(b"\\\\r\\\n", b"\n").replace(b"\\\\r", b"\n").replace(b"&#x20;", b" ")
                start = state["start"]
                headers = [(k, v) for k, v in start["headers"] if k.lower() != b"content-length"]
                headers.append((b"content-length", str(len(body)).encode()))
                await send(dict(start, headers=headers))
                return await send({"type": "http.response.body", "body": body})
            await send(message)

        return wrapped


class SecurityHeaders:
    """Browser security headers on every response: no framing, no sniffing, strict CSP."""
    CSP = ("default-src 'self'; img-src 'self' data: https: blob:; media-src 'self' blob:; "
           "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
           "script-src 'self' 'unsafe-inline'; connect-src 'self'; "
           "frame-src https://drive.google.com https://drive.usercontent.google.com https://*.googleusercontent.com https://*.google.com https://*.gstatic.com; "
           "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                extra = {
                    b"x-frame-options": b"DENY",
                    b"x-content-type-options": b"nosniff",
                    b"referrer-policy": b"no-referrer",
                    b"permissions-policy": b"camera=(), microphone=(), geolocation=()",
                    b"content-security-policy": self.CSP.encode(),
                }
                if os.getenv("RENDER"):
                    extra[b"strict-transport-security"] = b"max-age=31536000"
                have = {k.lower() for k, _ in headers}
                headers += [(k, v) for k, v in extra.items() if k not in have]
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


# ---------- device verification page (public link from the DM) ----------
async def verify_page(request):
    token = request.path_params.get("token", "")
    req = await run(security.join_for_token_sync, token)
    guild = discord_bot.bot.get_guild(req.guild_id) if req else None
    resp = templates.TemplateResponse(request=request, name="device_verify.html", context={
        "valid": req is not None, "server": guild.name if guild else "the server",
        "ask_inviter": bool(req) and await run(inviters.enabled, req.guild_id),
    })
    if not request.cookies.get("dbv"):
        resp.set_cookie("dbv", secrets.token_urlsafe(24), max_age=60 * 60 * 24 * 730,
                        httponly=True, secure=bool(os.getenv("RENDER")), samesite="lax", path="/v/")
    resp.headers["Cache-Control"] = "no-store"
    return resp

async def verify_submit(request):
    body = await request.body()
    if len(body) > 8000:
        return JSONResponse({"ok": False, "msg": "Request too large."}, status_code=413)
    try:
        fp = json.loads(body or b"{}")
        if not isinstance(fp, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    typed = str(fp.pop("inviter", "") or "").strip()[:100]
    token = request.path_params.get("token", "")
    req = await run(security.join_for_token_sync, token)
    inviter = None
    if req is not None and await run(inviters.enabled, req.guild_id):
        guild = discord_bot.bot.get_guild(req.guild_id)
        if guild is None:
            return JSONResponse({"ok": False, "retry": True, "msg": "The bot is restarting. Try again in a minute."})
        if not getattr(guild, "chunked", True):
            try:   # load the full member list so real members are always found
                await asyncio.wait_for(guild.chunk(cache=True), timeout=15)
            except Exception:
                pass
        fetched = None
        iid = inviters.parse_id(typed)
        if iid and guild.get_member(iid) is None:
            try:   # not in the member cache: ask Discord directly
                fetched = await guild.fetch_member(iid)
            except Exception:
                fetched = None
        inviter, why = inviters.resolve(guild, typed, fetched)
        if inviter is None:
            if typed:
                asyncio.create_task(inviters.log_event(discord_bot.bot, guild, "REJECTED", req.user_id, req.username, typed,
                                                       reason=why))
            return JSONResponse({"ok": False, "retry": True, "msg": why}, headers={"Cache-Control": "no-store"})
        if inviter.id == req.user_id:
            asyncio.create_task(inviters.log_event(discord_bot.bot, guild, "REJECTED", req.user_id, req.username, typed,
                                                   reason="They typed themselves"))
            return JSONResponse({"ok": False, "retry": True, "msg": "You can't put yourself. Type who invited you."})
    ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "")
    result = await security.check_device(token, request.cookies.get("dbv", ""),
                                         fp, ip, request.headers.get("user-agent", "")[:400])
    if inviter is not None and req is not None:
        await run(inviters.record, req.guild_id, req.id, req.user_id, req.username, inviter, typed)
        fresh = await run(db.get_join, req.id)
        flags = [f for f in ((fresh or req).flags or "").split(", ") if f and not f.startswith("Invited by")]
        await run(db.set_join_flags, req.id, ", ".join(flags + [f"Invited by {inviter}"]))
        asyncio.create_task(inviters.log_event(discord_bot.bot, discord_bot.bot.get_guild(req.guild_id), "SUBMITTED",
                                               req.user_id, req.username, typed, inviter))
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


async def security_phone(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid, guild = await _approved_guild(form)
    if gid is None or guild is None:
        flash(request, "The bot must be online and inside that approved server.")
        return redirect("/security")
    flash(request, await security.set_phone_required(guild, str(form.get("on", "")) == "1"))
    return redirect("/security")


# ---------- members directory + history ----------
def _one_guild_id():
    ids = sorted(db.allowed_guild_ids())
    return ids[0] if ids else 0


async def bans_page(request):
    if not authed(request):
        return redirect("/login")
    banned = await run(db.decided_joins, "banned", 500)
    guild_ids = await run(db.allowed_guild_ids)
    guilds = []
    if discord_bot.bot.is_ready():
        guilds = [{"id": g.id, "name": g.name} for g in discord_bot.bot.guilds if g.id in guild_ids]
    return templates.TemplateResponse(request=request, name="bans.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "nav_path": "/bans", "banned": banned, "guilds": guilds,
    })


async def member_trace_page(request):
    if not authed(request):
        return redirect("/login")
    gid = parse_id(request.query_params.get("g")) or _one_guild_id()
    guild = discord_bot.bot.get_guild(gid) if gid and discord_bot.bot.is_ready() else None
    events = await run(db.list_member_trace, gid, 500) if gid else []
    shared_locations = await run(db.list_consent_locations, 300)
    roster = []
    if guild:
        try:
            async for member in guild.fetch_members(limit=None):
                roster.append({
                    "id": member.id, "username": str(member), "display": member.display_name,
                    "avatar": str(member.display_avatar.url),
                    "created": member.created_at, "joined": member.joined_at,
                    "bot": member.bot,
                })
        except Exception:
            log.exception("Could not fetch complete guild member roster for dashboard trace")
            roster = [{
                "id": m.id, "username": str(m), "display": m.display_name,
                "avatar": str(m.display_avatar.url), "created": m.created_at,
                "joined": m.joined_at, "bot": m.bot,
            } for m in guild.members]
    return templates.TemplateResponse(request=request, name="member_trace.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "nav_path": "/member-trace", "gid": gid, "server": guild.name if guild else "Server",
        "roster": roster, "events": events, "locations": shared_locations, "tz": TZ_LABEL,
    })




async def website_accounts_page(request):
    if not authed(request):
        return redirect("/login")
    users = await run(db.list_web_users, 1000)
    rows = []
    for u in users:
        created = u.created_at
        if created:
            if created.tzinfo is None:
                created = created.replace(tzinfo=dt.timezone.utc)
            created = created.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S %Z")
        else:
            created = "—"
        reset_at = await run(db.device_last_reset_at, u.username)
        if reset_at:
            if reset_at.tzinfo is None:
                reset_at = reset_at.replace(tzinfo=dt.timezone.utc)
            reset_at = reset_at.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S %Z")
        else:
            reset_at = "Never / no recorded reset"
        discord = html_escape(str(u.discord_name or "Not linked"))
        discord_id = str(u.discord_user_id or "")
        rows.append(f"<tr><td>{html_escape(str(u.username))}</td><td>{discord}<br><small>{html_escape(discord_id)}</small></td><td>{html_escape(created)}</td><td>{html_escape(reset_at)}</td><td>Stored as secure hash — not viewable</td><td>{'Active' if u.active else 'Disabled'}</td></tr>")
    table = "".join(rows) or '<tr><td colspan="6">No website accounts registered yet.</td></tr>'
    html = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Website Accounts</title><style>body{{font:15px system-ui;background:#10141b;color:#e6e9ef;margin:30px auto;padding:20px;max-width:1200px}}a{{color:#9bb0ff}}table{{width:100%;border-collapse:collapse;background:#171c25}}th,td{{padding:12px;border:1px solid #303746;text-align:left;overflow-wrap:anywhere}}th{{background:#232a36}}small{{opacity:.7}}.note{{padding:14px;background:#232a36;border-radius:8px;margin:16px 0}}</style></head><body><h1>Website Accounts</h1><p>Registered website users, linked Discord identities, creation timestamps, and last reset times.</p><div class="note"><b>Password visibility:</b> Existing passwords cannot be displayed. The website stores password hashes, not recoverable plaintext passwords. Use a password-reset flow to issue a new credential rather than exposing passwords.</div><p><b>Total accounts:</b> {len(users)}</p><table><thead><tr><th>Website username</th><th>Discord identity</th><th>Registered at ({html_escape(TZ_LABEL)})</th><th>Last device reset</th><th>Password</th><th>Status</th></tr></thead><tbody>{table}</tbody></table><p><a href="/dashboard">Back to dashboard</a></p></body></html>"""
    return HTMLResponse(html)


async def members_page(request):
    if not authed(request):
        return redirect("/login")
    gid = parse_id(request.query_params.get("g")) or _one_guild_id()
    q = request.query_params.get("q", "")
    rows = await run(db.find_members, gid, q) if gid else []
    today = dt.datetime.now(dt.timezone.utc)
    people = []
    for m in rows:
        joins = await run(db.member_joins, gid, m["user_id"])
        first = min((j.joined_at for j in joins), default=m["joined_at"])
        days = (today - first.replace(tzinfo=dt.timezone.utc)).days if first else 0
        people.append({**m, "days": days, "warns": await run(db.warning_count, gid, m["user_id"])})
    locked = await run(acctlock.locked_ids_sync)
    for p in people:
        p["locked"] = int(p["user_id"]) in locked
    guild = discord_bot.bot.get_guild(gid) if discord_bot.bot.is_ready() else None
    return templates.TemplateResponse(request=request, name="members.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "people": people, "q": q, "gid": gid, "tz": TZ_LABEL,
        "server": (guild.name if guild else "") or "your server",
    })


async def member_history(request):
    if not authed(request):
        return redirect("/login")
    gid = parse_id(request.query_params.get("g")) or _one_guild_id()
    uid = parse_id(request.query_params.get("u"))
    if not uid:
        return redirect("/members")
    joins = await run(db.member_joins, gid, uid)
    warns = await run(db.list_warnings, gid, uid)
    devices = await run(db.member_devices, gid, uid)
    guild = discord_bot.bot.get_guild(gid) if discord_bot.bot.is_ready() else None
    member = guild.get_member(uid) if guild else None
    name = (joins[0].username if joins else None) or (str(member) if member else str(uid))
    first_join = min((j.joined_at for j in joins), default=None)
    today = dt.datetime.now(dt.timezone.utc)
    days = (today - first_join.replace(tzinfo=dt.timezone.utc)).days if first_join else None
    status = joins[0].status if joins else "unknown"
    in_server = member is not None
    return templates.TemplateResponse(request=request, name="member.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "uid": uid, "gid": gid, "name": name, "joins": joins, "warns": warns, "devices": devices,
        "active_warns": sum(1 for w in warns if w.active), "days": days, "status": status,
        "in_server": in_server, "server": (guild.name if guild else "") or "your server",
        "first_join": first_join, "tz": TZ_LABEL, "now": today,
    })


async def member_warn(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("gid"))
    uid = parse_id(form.get("uid"))
    reason = str(form.get("reason", "")).strip()[:500]
    if gid is None or uid is None or gid not in await run(db.allowed_guild_ids):
        flash(request, "Invalid request.")
        return redirect("/members")
    if not reason:
        flash(request, "Please type a reason for the warning.")
        return redirect(f"/member?u={uid}&g={gid}")
    name = ""
    joins = await run(db.member_joins, gid, uid)
    if joins:
        name = joins[0].username
    await run(db.add_warning, gid, uid, name, reason)
    total = await run(db.warning_count, gid, uid)
    msg = "Warning added."
    if discord_bot.bot.is_ready():
        res = await security.send_warning(gid, uid, name or str(uid), reason, total, dt.datetime.now(dt.timezone.utc))
        if res["dm"] and res["log"]:
            msg = "Warning added. The member was notified by DM and in the mod-log."
        elif res["dm"]:
            msg = "Warning added and sent to the member by DM. (Set a mod-log channel on the Security page to also post it there.)"
        elif res["log"]:
            msg = "Warning added and posted to the mod-log. Their DMs are closed, so no direct message was sent."
        else:
            msg = "Warning added, but the member could not be messaged (DMs closed) and no mod-log channel is set."
    flash(request, msg)
    return redirect(f"/member?u={uid}&g={gid}")


async def member_ban(request):
    # Catch failures from the complete request path (auth, form parsing, DB,
    # guild lookup, Discord API, and persistence) so Render logs get a traceback.
    uid = None
    gid = None
    try:
        form, resp = await guarded_post(request)
        if resp:
            return resp
        gid, uid = parse_id(form.get("gid")), parse_id(form.get("uid"))
        reason = str(form.get("reason", "")).strip()[:500]
        if not gid or not uid or gid not in await run(db.allowed_guild_ids):
            flash(request, "Invalid server or Discord user ID.")
            return redirect("/members")
        guild = discord_bot.bot.get_guild(gid)
        if guild is None:
            flash(request, "Bot is not connected to that server.")
            return redirect(f"/member?u={uid}&g={gid}")
        try:
            await guild.ban(discord.Object(id=uid), reason=("Dashboard ban: " + (reason or "No reason provided"))[:512], delete_message_seconds=0)
        except discord.Forbidden:
            flash(request, "Ban failed: Discord denied the action. Check Ban Members permission and role hierarchy.")
            return redirect(f"/member?u={uid}&g={gid}")
        except discord.HTTPException as exc:
            log.exception("Discord dashboard ban HTTP failure guild=%s user=%s status=%s", gid, uid, exc.status)
            flash(request, f"Discord ban failed (HTTP {exc.status}).")
            return redirect(f"/member?u={uid}&g={gid}")
        try:
            await run(db.set_discord_member_banned, gid, uid, True)
        except Exception:
            log.exception("Discord ban succeeded but local status persistence failed guild=%s user=%s", gid, uid)
            flash(request, f"Discord ban succeeded for {uid}, but local access-revocation record failed. Check database logs.")
            return redirect(f"/member?u={uid}&g={gid}")
        flash(request, f"Discord user {uid} banned; linked website access revoked.")
        return redirect(f"/member?u={uid}&g={gid}")
    except Exception:
        log.exception("Unhandled dashboard member ban failure guild=%s user=%s", gid, uid)
        # Do not leak exception details or secrets into the browser.
        try:
            if authed(request):
                flash(request, "Ban request failed unexpectedly. Check Render runtime logs for 'Unhandled dashboard member ban failure'.")
                return redirect(f"/member?u={uid}&g={gid}" if uid and gid else "/members")
        except Exception:
            log.exception("Could not render dashboard ban failure response")
        return PlainTextResponse("Ban request failed unexpectedly. Check server runtime logs.", status_code=500)


async def member_unwarn(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    wid = parse_id(form.get("warn_id"))
    uid = parse_id(form.get("uid"))
    gid = parse_id(form.get("gid"))
    if wid is None:
        flash(request, "Invalid request.")
        return redirect("/members")
    await run(db.remove_warning, wid)
    flash(request, "Warning removed.")
    return redirect(f"/member?u={uid}&g={gid}")


async def member_export(request):
    if not authed(request):
        return redirect("/login")
    gid = parse_id(request.query_params.get("g")) or _one_guild_id()
    uid = parse_id(request.query_params.get("u"))
    if not uid:
        return redirect("/members")
    joins = await run(db.member_joins, gid, uid)
    warns = await run(db.list_warnings, gid, uid)
    devices = await run(db.member_devices, gid, uid)
    name = (joins[0].username if joins else None) or str(uid)
    first = min((j.joined_at for j in joins), default=None)
    days = (dt.datetime.now(dt.timezone.utc) - first.replace(tzinfo=dt.timezone.utc)).days if first else "-"
    L = [f"MEMBER HISTORY  -  {name}", f"User ID: {uid}", f"Days in server: {days}",
         f"Current status: {joins[0].status if joins else 'unknown'}",
         f"Generated: {local(dt.datetime.now(dt.timezone.utc).replace(tzinfo=None))} {TZ_LABEL}", "",
         f"WARNINGS ({sum(1 for w in warns if w.active)} active / {len(warns)} total)"]
    L += [f"  [{local(w.created_at)}] {'ACTIVE ' if w.active else 'removed'} - {w.reason}" for w in warns] if warns else ["  none"]
    L += ["", "JOIN HISTORY"]
    L += [f"  [{local(j.joined_at)}] {j.status}" + (f" (decided {local(j.decided_at)})" if j.decided_at else "")
          + (f" flags: {j.flags}" if j.flags else "") for j in joins] if joins else ["  none"]
    L += ["", "DEVICES SEEN"]
    L += [f"  [{local(d.created_at)}] {d.device} | {d.tz} | {d.screen}" for d in devices] if devices else ["  none"]
    body = "\n".join(L).encode()
    safe = "".join(ch for ch in name if ch.isalnum() or ch in "-_") or "member"
    return Response(body, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="history-{safe}-{uid}.txt"'})



# General US-audience posting guidance (ET; broad cross-platform windows, not guarantees).
_US_POST_WINDOWS = ((11, 0, 13, 0, "Late morning / lunch"), (18, 0, 21, 0, "Evening"))
def _us_posting_recommendation(now=None):
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    ph = ZoneInfo("Asia/Manila")
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    now_et = now.astimezone(et)
    candidates = []
    for day_offset in range(0, 8):
        day = now_et.date() + dt.timedelta(days=day_offset)
        for sh, sm, eh, em, label in _US_POST_WINDOWS:
            start = dt.datetime.combine(day, dt.time(sh, sm), tzinfo=et)
            end = dt.datetime.combine(day, dt.time(eh, em), tzinfo=et)
            if end <= now_et:
                continue
            candidates.append((start, end, label))
    start, end, label = min(candidates, key=lambda x: x[0])
    return {
        "label": label,
        "start_et": start.strftime("%a, %b %d · %I:%M %p ET"),
        "end_et": end.strftime("%I:%M %p ET"),
        "start_ph": start.astimezone(ph).strftime("%a, %b %d · %I:%M %p PHT"),
        "end_ph": end.astimezone(ph).strftime("%I:%M %p PHT"),
        "window_et": "11 AM–1 PM and 6–9 PM ET",
    }

# ---------- prompts (niche slash commands) ----------
def _squash(name: str) -> str:
    """Compare names the way a scammer fakes them: ignore case, spaces, dots, underscores and look-alike letters."""
    import unicodedata
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = s.translate(str.maketrans({"0": "o", "1": "l", "i": "l", "3": "e", "4": "a", "5": "s", "@": "a", "$": "s"}))
    return re.sub(r"[^a-z]", "", s)


async def name_history_page(request):
    """Name history: every username, display name and nickname each member has used, by Discord ID."""
    if not authed(request):
        return redirect("/login")
    q = request.query_params.get("q", "").strip()
    q = q.strip("<@!>") if re.fullmatch(r"<@!?\d+>", q) else q
    users = await run(db.name_overview, q, 80)
    if q.isdigit() and len(q) >= 15:          # exact ID first
        users.sort(key=lambda u: str(u["user_id"]) != q)
    # Scam checks: account age, how often names changed, and names that copy staff/owner.
    b = discord_bot.bot
    staff = {}
    for g in (b.guilds if b.is_ready() else []):
        for m in g.members:
            p = m.guild_permissions
            if not m.bot and (m.id == g.owner_id or p.administrator or p.manage_guild or p.manage_messages or p.ban_members):
                for nm in (m.name, m.global_name, m.nick):
                    if nm:
                        staff.setdefault(_squash(nm), set()).add(m.id)
    month_ago = db.utcnow() - dt.timedelta(days=30)
    for u in users:
        uid = int(u["user_id"])
        try:
            made = discord.utils.snowflake_time(uid)
        except Exception:
            made = None
        u["created"] = made
        u["age_days"] = (dt.datetime.now(dt.timezone.utc) - made).days if made else None
        names = [h for h in u["history"] if h["kind"] in ("username", "display")]
        u["changes"] = max(0, len(names) - 1)
        u["changes_30d"] = sum(1 for h in names[1:] if h["first"] and h["first"] >= month_ago)
        warn = []
        if u["age_days"] is not None and u["age_days"] < 30:
            warn.append(f"New account ({u['age_days']} days old)")
        if u["changes_30d"] >= 3:
            warn.append(f"Changed name {u['changes_30d']} times in 30 days")
        for nm in {u.get("username"), u.get("display"), u.get("nick")} - {None, ""}:
            others = staff.get(_squash(nm), set()) - {uid}
            if others:
                warn.append(f"Uses the same name as staff/owner: {nm}")
        u["warn"] = warn
    return templates.TemplateResponse(request=request, name="name_history.html", context={
        "users": users, "q": q, "tz": TZ_LABEL,
        "total": await run(db.name_record_total), "people": await run(db.name_user_total),
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None)})


async def commands_page(request):
    if not authed(request):
        return redirect("/login")
    ctx = {"csrf": csrf_token(request), "flash": request.session.pop("flash", None), "nav_path": "/commands",
           "commands": await run(discord_bot.list_commands), "bot_online": _bot_online(),
           "bot_here": discord_bot.bot.is_ready()}
    return templates.TemplateResponse(request=request, name="commands.html", context=ctx)


async def prompts_page(request):
    if not authed(request):
        return redirect("/login")
    stats = await _prompt_stats()
    sel = request.query_params.get("n", "")
    keys = [x["key"] for x in stats["niches"]]
    if sel not in keys:
        sel = keys[0] if keys else ""
    sel_obj = next((x for x in stats["niches"] if x["key"] == sel), None)
    rows = await run(db.list_prompts, sel) if sel else []
    ctx = {"csrf": csrf_token(request), "flash": request.session.pop("flash", None),
           "sel": sel, "sel_label": (sel_obj["label"] if sel_obj else ""),
           "sel_emoji": (sel_obj["emoji"] if sel_obj else ""), "rows": rows,
           "us_posting": _us_posting_recommendation(),
           "prompt_meta": {p.id: {"created": (p.created_at.replace(tzinfo=dt.timezone.utc) if p.created_at and p.created_at.tzinfo is None else p.created_at).astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "best": _us_posting_recommendation(p.created_at.replace(tzinfo=dt.timezone.utc) if p.created_at and p.created_at.tzinfo is None else p.created_at)} for p in rows}}
    ctx.update(stats)
    secs = int(await run(db.get_setting, "prompt_cooldown_secs", "0") or 0)
    unit = await run(db.get_setting, "prompt_cooldown_unit", "hours") or "hours"
    div = {"minutes": 60, "hours": 3600, "days": 86400, "months": 2592000}.get(unit, 3600)
    ctx.update(pcd_amount=secs // div if secs else 0, pcd_unit=unit)
    import prompt_guard
    scfg = await run(prompt_guard.config)
    smult = prompt_guard.UNITS.get(scfg["unit"], 3600)
    ctx.update(spam=scfg, spam_amount=scfg["lock"] // smult, plocks=await run(prompt_guard.all_locks),
               fmt_left=prompt_guard.fmt_left)
    ctx.update(tk_keys=await run(toolkeys.all_keys, "pg"), tk_required=await run(toolkeys.required, "pg"),
               tk_new=request.session.pop("tk_new", None))
    return templates.TemplateResponse(request=request, name="prompts.html", context=ctx)


async def _prompt_stats() -> dict:
    counts = await run(db.prompt_counts)
    uses = await run(db.prompt_use_counts)
    db_niches = await run(db.list_niches)
    niches = [{"key": x.key, "label": x.label, "emoji": x.emoji, "active_niche": x.active,
               "total": counts.get(x.key, {}).get("total", 0),
               "active": counts.get(x.key, {}).get("active", 0),
               "uses": uses.get(x.key, 0)} for x in db_niches]
    available = sum(x["active"] for x in niches)
    unavailable = sum(x["total"] - x["active"] for x in niches)
    regs = await run(db.list_registrations, _one_guild_id())
    approved_users = sum(1 for r in regs if r.status == "approved")
    cmax = max([x["uses"] for x in niches] + [1])
    chart = [{"label": x["label"], "emoji": x["emoji"], "uses": x["uses"],
              "pct": round(x["uses"] / cmax * 100)} for x in niches]
    chart.sort(key=lambda c: -c["uses"])
    return {"niches": niches, "regs": regs, "uses_total": sum(uses.values()),
            "available": available, "unavailable": unavailable, "approved_users": approved_users,
            "chart": chart}


async def prompt_add(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    niche = str(form.get("niche", ""))
    text = str(form.get("text", "")).strip()
    if await run(db.get_niche, niche) is None:
        flash(request, "Unknown niche.")
        return redirect("/prompts")
    if not text:
        flash(request, "Please type the prompt.")
        return redirect(f"/prompts?n={niche}")
    await run(db.add_prompt, niche, text)
    flash(request, f"Prompt added: {len(text):,} characters, nothing cut.")
    return redirect(f"/prompts?n={niche}")


async def prompt_edit(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    pid = parse_int(form.get("id"))
    niche = str(form.get("niche", ""))
    text = str(form.get("text", "")).strip()
    if pid and text:
        await run(db.update_prompt, pid, text)
        flash(request, f"Prompt updated: {len(text):,} characters, nothing cut.")
    return redirect(f"/prompts?n={niche}")


async def prompt_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    pid = parse_int(form.get("id"))
    niche = str(form.get("niche", ""))
    if pid:
        await run(db.toggle_prompt, pid)
    return redirect(f"/prompts?n={niche}")


async def prompt_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    pid = parse_int(form.get("id"))
    niche = str(form.get("niche", ""))
    if pid:
        await run(db.delete_prompt, pid)
        flash(request, "Prompt deleted.")
    return redirect(f"/prompts?n={niche}")


async def reg_decide(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    rid = parse_int(form.get("id"))
    action = str(form.get("action", ""))
    if rid and action in ("approve", "deny"):
        await run(db.set_registration_status, rid, "approved" if action == "approve" else "denied")
        extra = ""
        if action == "approve" and discord_bot.bot.is_ready():
            reg = await run(db.get_registration_by_id, rid)
            if reg is not None:
                base = (reg.username or "").split("#")[0].split(" ID")[0] or str(reg.user_id)
                extra = await security.set_member_number_nick(reg.guild_id, reg.user_id, base, reg.number)
        flash(request, ("Registration approved." + extra) if action == "approve" else "Registration declined.")
    return redirect("/prompts")


async def niche_add(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    label = str(form.get("label", "")).strip()
    emoji = str(form.get("emoji", "")).strip()
    if not label:
        flash(request, "Type a niche name.")
        return redirect("/prompts")
    key = await run(db.add_niche, label, emoji)
    await refresh_prompt_panel()
    flash(request, f"Niche '{label}' added. It now shows on the prompt panel.")
    return redirect(f"/prompts?n={key}")


async def niche_edit(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    key = str(form.get("key", ""))
    label = str(form.get("label", "")).strip()
    emoji = str(form.get("emoji", "")).strip()
    if await run(db.get_niche, key) is not None and label:
        await run(db.update_niche, key, label, emoji, None)
        await refresh_prompt_panel()
        flash(request, "Niche updated.")
    return redirect(f"/prompts?n={key}")


async def niche_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    key = str(form.get("key", ""))
    n = await run(db.get_niche, key)
    if n is not None:
        await run(db.update_niche, key, None, None, not n.active)
        await refresh_prompt_panel()
    return redirect(f"/prompts?n={key}")


async def niche_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    key = str(form.get("key", ""))
    if await run(db.get_niche, key) is not None:
        await run(db.delete_niche, key)
        await refresh_prompt_panel()
        flash(request, "Niche and its prompts deleted.")
    return redirect("/prompts")


async def prompts_live(request):
    if not authed(request):
        return JSONResponse({"error": "login"}, status_code=401)
    stats = await _prompt_stats()
    stats["csrf"] = csrf_token(request)
    env = templates.env
    return JSONResponse({
        "stats_html": env.get_template("_prompts_stats.html").render(**stats),
        "regs_html": env.get_template("_prompts_regs.html").render(**stats),
    }, headers={"Cache-Control": "no-store"})


async def _watching_live() -> dict:
    w = await _watch_ctx()
    return {"watching_now": len(w["watching"]),
            "watching_html": templates.env.get_template("_watching.html").render(**w)}


_OVERVIEW_COUNTS = {"at": 0.0, "data": None, "prompts": 0}


async def bot_live(request):
    """Cheap bot status for the 3-second refresh: no database queries."""
    if not authed(request):
        return JSONResponse({"error": "login"}, status_code=401)
    snap = _bot_snapshot()
    return JSONResponse({"online": snap["online"], "ping": snap["ping"], "guilds": snap["guilds"],
                         "reason": "" if snap["online"] else discord_bot.CONN_STATE.get("last_error", "")},
                        headers={"Cache-Control": "no-store"})


async def overview_live(request):
    if not authed(request):
        return JSONResponse({"error": "login"}, status_code=401)
    # Counts change slowly; refresh them at most every 30 s so the 3-second status
    # refresh doesn't keep the database (and the bot) busy.
    if time.time() - _OVERVIEW_COUNTS["at"] > 30 or _OVERVIEW_COUNTS["data"] is None:
        _OVERVIEW_COUNTS.update(at=time.time(), data=await run(db.overview),
                                prompts=await run(db.prompt_use_total))
    data = _OVERVIEW_COUNTS["data"]
    snap = _bot_snapshot()
    return JSONResponse({
        "online": snap["online"],
        "reason": "" if snap["online"] else await run(discord_bot.connection_reason),
        "guilds": snap["guilds"],
        "ping": snap["ping"],
        "servers": len(data["servers"]),
        "regs_total": data.get("regs_total", 0),
        "regs_pending": data.get("regs_pending", 0),
        "prompts_total": _OVERVIEW_COUNTS["prompts"],
    }, headers={"Cache-Control": "no-store"})


SITE_KEYS = ["site_title", "site_desc", "link_discord", "link_tiktok", "link_youtube", "link_facebook"]

async def _site_ctx() -> dict:
    g = {k: await run(db.get_setting, k, "") for k in SITE_KEYS}
    stats = await run(db.public_stats)
    return {
        "title": g["site_title"] or SITE_NAME,
        "desc": g["site_desc"] or "A free creator community. Join us and start creating.",
        "links": [("Discord", g["link_discord"], "#5865F2"), ("TikTok", g["link_tiktok"], "#000000"),
                  ("YouTube", g["link_youtube"], "#FF0000"), ("Facebook", g["link_facebook"], "#1877F2")],
        "stats": stats,
        "contact": await run(contact_info),
    }


# ---------- landing page: Contact us (filled in on the Site page) ----------
import re as _re_c

CONTACT_KEYS = ["contact_note", "contact_messenger", "contact_email", "contact_telegram",
                "contact_discord", "contact_other_label", "contact_other_url"]
_EMAIL_RX = _re_c.compile(r"^[^@\s<>\"']{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$")


def contact_info() -> dict:
    """The Contact us rows for the public page, and why a filled-in field is hidden (for the Site page)."""
    from urllib.parse import urlsplit
    v = {k: db.get_setting(k, "") for k in CONTACT_KEYS}
    rows, problems = [], {}
    if v["contact_messenger"]:
        u = _clean_url(v["contact_messenger"])
        if u:
            rows.append({"kind": "messenger", "label": "Messenger", "value": "Send us a message", "href": u})
        else:
            problems["contact_messenger"] = "Hidden: use a full link like https://m.me/yourpage"
    if v["contact_email"]:
        e = v["contact_email"].strip()
        if _EMAIL_RX.match(e) and len(e) <= 254:
            rows.append({"kind": "email", "label": "Email", "value": e, "href": "mailto:" + e, "clip": e})
        else:
            problems["contact_email"] = "Hidden: this doesn't look like an email address"
    if v["contact_telegram"]:
        tg = _re_c.sub(r"^(https?://)?(www\.)?(t\.me|telegram\.me)/", "", v["contact_telegram"].strip(), flags=_re_c.I)
        tg = tg.strip("/").lstrip("@")
        if _re_c.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", tg):
            rows.append({"kind": "telegram", "label": "Telegram", "value": "@" + tg, "href": "https://t.me/" + tg})
        else:
            problems["contact_telegram"] = "Hidden: use your Telegram username, like @yourname"
    if v["contact_discord"]:
        dc = v["contact_discord"].strip().lstrip("@")
        if _re_c.fullmatch(r"[A-Za-z0-9_.]{2,32}", dc):
            rows.append({"kind": "discord", "label": "Discord", "value": dc, "href": "", "clip": dc})
        else:
            problems["contact_discord"] = "Hidden: use your Discord username, like yourname"
    if v["contact_other_url"]:
        u = _clean_url(v["contact_other_url"])
        if u:
            sp = urlsplit(u)
            host = (sp.hostname or "").lower()
            host = host[4:] if host.startswith("www.") else host
            rows.append({"kind": "link", "label": (v["contact_other_label"].strip() or host)[:30],
                         "value": (host + sp.path).rstrip("/")[:60], "href": u})
        else:
            problems["contact_other_url"] = "Hidden: use a full link like https://instagram.com/yourname"
    note = " ".join(v["contact_note"].split())[:200]
    return {"vals": v, "rows": rows, "problems": problems,
            "note": note or "Have a question or need help with your access? Reach the owner here."}


templates.env.globals["contact_info"] = contact_info


async def site_contact_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    for k in CONTACT_KEYS:
        await run(db.set_setting, k, " ".join(str(form.get(k, "")).split())[:300])
    info = await run(contact_info)
    n = len(info["rows"])
    if info["problems"]:
        flash(request, "Saved, but some contacts are hidden. Check the red notes under them.")
    elif n:
        flash(request, f"Contact saved. Your public page now shows {n} way{'s' if n != 1 else ''} to reach you.")
    else:
        flash(request, "Contact saved. Everything is blank, so Contact us is hidden on your public page.")
    return redirect("/site#contact")


async def _render_landing() -> str:
    ctx = await _site_ctx()
    return templates.env.get_template("landing.html").render(**ctx)


async def landing_root(request):
    # Used when ADMIN_PATH is not set (dev). In production AdminPath serves this.
    return HTMLResponse(await _render_landing())


async def public_stats_api(request):
    return JSONResponse(await run(db.public_stats), headers={"Cache-Control": "no-store"})


async def site_page(request):
    if not authed(request):
        return redirect("/login")
    g = {k: await run(db.get_setting, k, "") for k in SITE_KEYS}
    return templates.TemplateResponse(request=request, name="site.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "g": g, "default_title": SITE_NAME,
    })


async def site_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    for k in SITE_KEYS:
        await run(db.set_setting, k, str(form.get(k, "")).strip()[:500])
    flash(request, "Landing page saved.")
    return redirect("/site")


_MANIFEST_ADMIN = {
    "name": "Bot Panel", "short_name": "Panel", "start_url": ".", "scope": ".",
    "display": "standalone", "background_color": "#0f131a", "theme_color": "#161B26",
    "icons": [{"src": "/static/app-icon-admin.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
}
_MANIFEST_SITE = {
    "name": SITE_NAME, "short_name": SITE_NAME[:12], "start_url": "/", "scope": "/",
    "display": "standalone", "background_color": "#0b0e14", "theme_color": "#0b0e14",
    "icons": [{"src": "/static/app-icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
}


async def manifest_admin(request):
    return JSONResponse(_MANIFEST_ADMIN, media_type="application/manifest+json")


async def manifest_site(request):
    m = dict(_MANIFEST_SITE)
    title = await run(db.get_setting, "site_title", "")
    if title:
        m["name"] = title
        m["short_name"] = title[:12]
    return JSONResponse(m, media_type="application/manifest+json")


# ---------- member accounts (tutorials) ----------
import hashlib as _hashlib


def _hash_pw(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = _hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120000)
    return f"pbkdf2${salt}${dk.hex()}"


def _check_pw(stored: str, password: str) -> bool:
    try:
        algo, salt, want = stored.split("$", 2)
        if algo != "pbkdf2":
            return False
        dk = _hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120000)
        return hmac.compare_digest(dk.hex(), want)
    except Exception:
        return False


def member_authed(request) -> bool:
    return bool(request.session.get("member"))


class DiscordBanWebsiteGate(BaseHTTPMiddleware):
    """Block banned Discord-linked member accounts across all member website routes."""
    async def dispatch(self, request, call_next):
        username = request.session.get("member") if hasattr(request, "session") else None
        if username:
            try:
                web_user = await run(db.get_web_user, str(username))
                uid = int(getattr(web_user, "discord_user_id", 0) or 0) if web_user else 0
                if uid and await run(db.discord_user_is_banned, uid):
                    request.session.pop("member", None)
                    if request.url.path.startswith("/api/"):
                        return JSONResponse({"ok": False, "error": "website_access_revoked", "message": "Your linked Discord account is banned; website access has been revoked."}, status_code=403)
                    return HTMLResponse("""<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Access revoked</title></head><body style="background:#101522;color:#eef;padding:40px;font:16px system-ui"><main style="max-width:620px;margin:auto"><h1>Website access revoked</h1><p>Your linked Discord account has been banned from the server. Access to member features across this website has been blocked.</p><p>If you believe this is an error, contact the server administrator.</p></main></body></html>""", status_code=403)
            except Exception:
                log.exception("Discord ban website gate lookup failed; fail closed for member session")
                request.session.pop("member", None)
                return PlainTextResponse("Could not verify your Discord access status. Please sign in again later.", status_code=503)
        return await call_next(request)



def _valid_username(u: str) -> bool:
    return 3 <= len(u) <= 40 and all(c.isalnum() or c in "_-." for c in u)


async def join_page(request):
    return templates.TemplateResponse(request=request, name="join.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
    })


async def join_submit(request):
    form, resp = await public_post(request)
    if resp:
        return resp
    if _too_many("join:" + _client_ip(request)):
        flash(request, "Too many tries. Wait a few minutes and try again.")
        return redirect("/join")
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    code = str(form.get("code", "")).strip()
    if not _valid_username(username):
        flash(request, "Username must be 3-40 characters: letters, numbers, _ - . only.")
        return redirect("/join")
    if len(password) < 6:
        flash(request, "Password must be at least 6 characters.")
        return redirect("/join")
    if await run(db.get_web_user, username) is not None:
        flash(request, "That username is taken. Try another one.")
        return redirect("/join")
    info = await run(security.consume_web_signup_code_sync, code)
    if info is None:
        flash(request, "Invalid or used signup code. Tap Open tutorials in Discord to get a new one.")
        return redirect("/join")
    uid, dname = info
    existing = await run(db.get_web_user_by_discord, uid)
    if existing is not None and existing.active:
        flash(request, "You already have a lesson account, locked to one device. Log in with it, or ask the "
                       "admin to reset your device or give you a new code.")
        return redirect("/join")
    ok = await run(db.create_web_user, username, _hash_pw(password), uid, dname)
    if not ok:
        flash(request, "That username is taken. Tap Open tutorials again for a new code and try another name.")
        return redirect("/join")
    # Audit successful one-time website signup-code redemption with server-observed IP.
    # The consumed signup code itself is never stored in this log.
    platform, browser, device, ua = _login_device_details(request)
    await run(db.add_device_log, platform, browser, device, "web_signup_code_redeemed",
              f"Website signup code redeemed; Discord user {uid} ({dname}) linked to member {username}",
              "/join", ua, _client_ip(request))
    request.session["member"] = username
    return redirect("/watch")


async def member_login_page(request):
    if member_authed(request):
        return redirect("/watch")
    return templates.TemplateResponse(request=request, name="member_login.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
    })


def _login_device_details(request):
    import re
    ua = request.headers.get('user-agent', '')[:500]
    if re.search(r'iPhone|iPad|iPod', ua, re.I):
        platform, device = 'iOS', 'iPhone/iPad (exact model unavailable)'
    elif re.search(r'Android', ua, re.I):
        platform = 'Android'
        match = re.search(r'Android[^;)]*;\\s*([^;)]+)', ua, re.I)
        device = (match.group(1).strip() if match else 'Android device')[:120]
    elif re.search(r'Windows', ua, re.I): platform, device = 'Windows', 'Windows device'
    elif re.search(r'Macintosh|Mac OS', ua, re.I): platform, device = 'macOS', 'Mac device'
    elif re.search(r'Linux', ua, re.I): platform, device = 'Linux', 'Linux device'
    else: platform, device = 'Other', 'Unknown device'
    if re.search(r'Edg/', ua): browser = 'Edge'
    elif re.search(r'OPR/', ua): browser = 'Opera'
    elif re.search(r'Firefox/', ua): browser = 'Firefox'
    elif re.search(r'CriOS', ua): browser = 'Chrome iOS'
    elif re.search(r'Chrome/', ua): browser = 'Chrome'
    elif re.search(r'Safari/', ua): browser = 'Safari'
    else: browser = 'Unknown browser'
    return platform, browser, device, ua

async def _record_member_login(request, username, result='login_success'):
    platform, browser, device, ua = _login_device_details(request)
    # Record the public IP seen by the server for account-security auditing.
    await run(db.add_device_log, platform, browser, device, result,
              'Member: ' + str(username)[:200], '/members/login', ua, _client_ip(request))

async def member_login_submit(request):
    form, resp = await public_post(request)
    if resp:
        return resp
    if _too_many("login:" + _client_ip(request)):
        flash(request, "Too many tries. Wait a few minutes and try again.")
        return redirect("/members/login")
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    u = await run(db.get_web_user, username)
    if u is not None and u.active and _check_pw(u.password_hash, password):
        await _record_member_login(request, username, "login_success")
        request.session["member"] = username
        return redirect("/watch")
    if u is not None and not u.active and _check_pw(u.password_hash, password):
        await _record_member_login(request, username, "login_failed")
        flash(request, "Your account is disabled. Contact the owner.")
        return redirect("/members/login")
    if u is not None:
        await _record_member_login(request, username, "login_failed")
    flash(request, "Wrong username or password.")
    return redirect("/members/login")


async def member_logout(request):
    form, resp = await public_post(request)
    if resp:
        return resp
    request.session.pop("member", None)
    return redirect("/members/login")


async def _record_member_activity(request, username, event_type, page, detail=""):
    """Record disclosed member activity for account security and admin audit."""
    platform, browser, device, ua = _login_device_details(request)
    message = "Member: " + str(username)[:160]
    if detail:
        message += " | " + str(detail)[:300]
    await run(db.add_device_log, platform, browser, device, event_type,
              message, page, ua, _client_ip(request))


async def autoclip_shortlink(request):
    """Friendly direct link; member authentication is enforced by /watch."""
    return redirect("/watch#clip")


async def watch_page(request):
    if not member_authed(request):
        return redirect("/members/login")
    username = request.session.get("member", "")
    await _record_member_activity(request, username, "prompt_page_access", "/watch",
                                  "Tutorials and prompt workspace opened")
    vids = await run(db.list_videos, True)
    return templates.TemplateResponse(request=request, name="watch.html", context={
        "csrf": csrf_token(request), "videos": vids, "vids": vids, "username": request.session.get("member"),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
        "watermark": await run(db.get_setting, "video_watermark", "") or "David_5522",
        "aivideo_models": aivideo.t2v_models(),
        "resources": [{"id": r.id, "name": r.name, "url": r.url, "description": r.description,
                       "host": (r.url.split("//", 1)[-1].split("/", 1)[0].replace("www.", ""))}
                      for r in await run(db.list_resources, True)],
    })


# ---------- admin: videos management ----------
def _drive_id(url: str) -> str:
    """Extract the Google Drive file id from a share link or raw id."""
    u = (url or "").strip()
    import re as _re
    m = _re.search(r"/d/([a-zA-Z0-9_-]{20,})", u) or _re.search(r"[?&]id=([a-zA-Z0-9_-]{20,})", u)
    if m:
        return m.group(1)
    if _re.fullmatch(r"[a-zA-Z0-9_-]{20,}", u):
        return u
    return ""


def _thumb_url(raw: str) -> str:
    """A usable thumbnail image URL from a pasted Google Drive link/ID (-> image CDN) or a direct http(s) URL."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    did = _drive_id(raw)
    if did:
        return f"https://lh3.googleusercontent.com/d/{did}=w640"
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw[:500]
    return ""


async def videos_page(request):
    if not authed(request):
        return redirect("/login")
    return templates.TemplateResponse(request=request, name="videos.html", context={
        "devices": await run(db.device_map),
        "one_device": (await run(db.get_setting, "member_one_device", "1")) != "0",
        "strict": (await run(db.get_setting, "video_strict", "1")) != "0",
        "announce": await _announce_options(),
        "announce_video": await run(db.get_setting, "announce_video", ""),
        "announce_resource": await run(db.get_setting, "announce_resource", ""),
        "resources": await run(db.list_resources),
        "vstats": await run(db.view_stats),
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "videos": await run(db.list_videos), "members": await run(db.list_web_users),
        "watermark": await run(db.get_setting, "video_watermark", "") or "David_5522",
    })


async def video_add(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    did = _drive_id(str(form.get("link", "")))
    title = str(form.get("title", "")).strip()
    if not did:
        flash(request, "Could not read that Google Drive link. Use the file's Share link.")
        return redirect("/videos")
    if not title:
        flash(request, "Please add a title.")
        return redirect("/videos")
    await run(db.add_video, title, str(form.get("description", "")).strip(), did,
              _thumb_url(str(form.get("thumb", ""))))
    flash(request, "Video added.")
    return redirect("/videos")


async def video_edit(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    vid = parse_int(form.get("id"))
    did = _drive_id(str(form.get("link", "")))
    if vid and did:
        await run(db.update_video, vid, str(form.get("title", "")).strip(),
                  str(form.get("description", "")).strip(), did,
                  _thumb_url(str(form.get("thumb", ""))))
        flash(request, "Video updated.")
    return redirect("/videos")


async def video_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    vid = parse_int(form.get("id"))
    if vid:
        await run(db.toggle_video, vid)
    return redirect("/videos")


async def video_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    vid = parse_int(form.get("id"))
    if vid:
        await run(db.delete_video, vid)
        flash(request, "Video deleted.")
    return redirect("/videos")


async def video_wm_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    await run(db.set_setting, "video_watermark", str(form.get("watermark", "")).strip()[:60])
    flash(request, "Watermark saved.")
    return redirect("/videos")


async def video_strict_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    on = (await run(db.get_setting, "video_strict", "1")) != "0"
    await run(db.set_setting, "video_strict", "0" if on else "1")
    flash(request, "Strict mode is now " + ("OFF." if on else "ON."))
    return redirect("/videos")


def _ago(t) -> str:
    """'just now', '3m ago', '2h ago', '4d ago' for a naive-UTC datetime."""
    if t is None:
        return ""
    s = int((dt.datetime.now(dt.timezone.utc) - t.replace(tzinfo=dt.timezone.utc)).total_seconds())
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def _dur(seconds: int) -> str:
    s = int(seconds or 0)
    if s < 60:
        return "<1m"
    m = s // 60
    return f"{m // 60}h {m % 60}m" if m >= 60 else f"{m}m"


async def _watch_ctx() -> dict:
    """Live viewers + recent views for the Overview panel."""
    now_rows = await run(db.watching_now)
    recent = await run(db.recent_views, 12)
    per = (await run(db.view_stats))["per_video"]
    live = {}
    for r in now_rows:
        live[r.video_id] = live.get(r.video_id, 0) + 1
    vids = list(reversed(await run(db.list_videos, True)))  # oldest first, same order as the tutorials page
    top = max([per.get(v.id, {}).get("views", 0) for v in vids] + [1])
    lessons = [{"n": i + 1, "id": v.id, "title": v.title, "now": live.get(v.id, 0),
                "views": per.get(v.id, {}).get("views", 0), "members": per.get(v.id, {}).get("viewers", 0),
                "pct": round(100 * per.get(v.id, {}).get("views", 0) / top)} for i, v in enumerate(vids)]
    return {
        "lessons": lessons,
        "watching": [{"user": r.username, "discord": r.discord_name, "title": r.title,
                      "for": _dur(r.seconds), "seen": _ago(r.last_seen)} for r in now_rows],
        "recent_views": [{"user": r.username, "discord": r.discord_name, "title": r.title,                          "dur": _dur(r.seconds), "when": _ago(r.last_seen)} for r in recent],
    }


async def watch_ping(request):
    """Heartbeat from the tutorials page: marks the member as watching a video."""
    if not member_authed(request):
        return JSONResponse({"ok": False}, status_code=401)
    form, resp = await public_post(request)
    if resp:
        return JSONResponse({"ok": False}, status_code=400)
    vid = parse_int(form.get("vid"))
    if not vid:
        return JSONResponse({"ok": False}, status_code=400)
    v = next((x for x in await run(db.list_videos, True) if x.id == vid), None)
    if v is None:
        return JSONResponse({"ok": False}, status_code=404)
    username = request.session.get("member")
    u = await run(db.get_web_user, username)
    if u is None or not u.active:
        request.session.pop("member", None)
        return JSONResponse({"ok": False}, status_code=401)
    await run(db.record_view_ping, username, u.discord_name, v.id, v.title)
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


def _clean_url(u: str) -> str:
    """Only plain web links (https://site.com/...). Anything else returns ''."""
    from urllib.parse import urlsplit
    u = (u or "").strip()
    if u and "://" not in u:
        u = "https://" + u
    try:
        p = urlsplit(u)
    except ValueError:
        return ""
    host = p.hostname or ""
    if p.scheme not in ("http", "https") or "." not in host or len(u) > 500:
        return ""
    if any(c in u for c in ' "\'<>'):
        return ""
    return u


async def resource_add(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    name = str(form.get("name", "")).strip()
    url = _clean_url(str(form.get("url", "")))
    if not name or not url:
        flash(request, "Add a name and a valid link (https://...).")
        return redirect("/videos")
    await run(db.add_resource, name, url, str(form.get("description", "")).strip())
    flash(request, f"Resource '{name}' added. Members see it under Resources.")
    return redirect("/videos")


async def resource_edit(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    rid = parse_int(form.get("id"))
    name = str(form.get("name", "")).strip()
    url = _clean_url(str(form.get("url", "")))
    if rid and name and url:
        await run(db.update_resource, rid, name, url, str(form.get("description", "")).strip())
        flash(request, "Resource updated.")
    else:
        flash(request, "Add a name and a valid link (https://...).")
    return redirect("/videos")


async def resource_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    rid = parse_int(form.get("id"))
    if rid:
        await run(db.toggle_resource, rid)
    return redirect("/videos")


async def resource_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    rid = parse_int(form.get("id"))
    if rid:
        await run(db.delete_resource, rid)
        flash(request, "Resource deleted.")
    return redirect("/videos")


async def _viewers_ctx() -> dict:
    ctx = await _watch_ctx()
    ctx["totals"] = await run(db.view_stats)
    return ctx


async def viewers_page(request):
    """Admin page: who is watching the tutorials, per lesson."""
    if not authed(request):
        return redirect("/login")
    ctx = await _viewers_ctx()
    ctx["csrf"] = csrf_token(request)
    return templates.TemplateResponse(request=request, name="viewers.html", context=ctx)


async def viewers_live(request):
    if not authed(request):
        return JSONResponse({"error": "login"}, status_code=401)
    ctx = await _viewers_ctx()
    return JSONResponse({"watching_now": len(ctx["watching"]),
                         "html": templates.env.get_template("_watching.html").render(**ctx)},
                        headers={"Cache-Control": "no-store"})
# ---------- Discord posts for new videos / resources ----------
async def _announce_options() -> list:
    """Text channels the bot can post in, grouped by category, for the 'Post to Discord' dropdowns."""
    import discord
    b = discord_bot.bot
    if not b.is_ready():
        return []
    out = []
    for gid in sorted(await run(db.allowed_guild_ids)):
        g = b.get_guild(gid)
        if g is None:
            continue
        groups = []
        for cat, chans in g.by_category():
            ok = []
            for c in chans:
                if getattr(c, "type", None) not in (discord.ChannelType.text, discord.ChannelType.news):
                    continue
                perms = c.permissions_for(g.me)
                if perms.view_channel and perms.send_messages and perms.embed_links:
                    ok.append((str(c.id), c.name))
            if ok:
                groups.append((cat.name if cat else "No category", ok))
        if groups:
            out.append({"server": g.name, "groups": groups})
    return out


_IMG_SIGS = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF87a", "gif"), (b"GIF89a", "gif"))
_IMG_MAX = 8 * 1024 * 1024


async def _read_image(form) -> tuple:
    """The picture chosen for the Discord post: ((bytes, filename) or None, problem text)."""
    f = form.get("image")
    if f is None or isinstance(f, str) or not getattr(f, "filename", ""):
        return None, ""
    data = await f.read(_IMG_MAX + 1)
    if not data:
        return None, ""
    if len(data) > _IMG_MAX:
        return None, "the picture is bigger than 8 MB"
    ext = next((e for sig, e in _IMG_SIGS if data.startswith(sig)), None)
    if ext is None and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        ext = "webp"
    if ext is None:
        return None, "it must be a PNG, JPG, GIF or WEBP picture"
    return (data, f"cover.{ext}"), ""


async def _announce(channel_id: str, title: str, body: str, buttons: list, image=None) -> str:
    """Post an embed with link buttons (and an optional big picture).
    Returns the channel name, or raises ValueError with a short reason."""
    import discord
    import io
    b = discord_bot.bot
    if not b.is_ready():
        raise ValueError("the bot is offline")
    ch = b.get_channel(int(channel_id)) if channel_id.isdigit() else None
    if ch is None or getattr(ch, "guild", None) is None or ch.guild.id not in await run(db.allowed_guild_ids):
        raise ValueError("that channel was not found")
    name = await run(db.get_setting, "site_title", "") or SITE_NAME
    e = discord.Embed(title=title[:250], description=body[:3800], color=0x5865F2)
    e.set_footer(text=f"{name} tutorials")
    view = discord.ui.View(timeout=None)
    for label, url in buttons:
        if url and url.startswith(("https://", "http://")):
            view.add_item(discord.ui.Button(label=label[:80], url=url))
    extra = {}
    if image:
        e.set_image(url=f"attachment://{image[1]}")
        extra["file"] = discord.File(io.BytesIO(image[0]), filename=image[1])
    try:
        await ch.send(embed=e, view=view if view.children else None, **extra)
    except discord.Forbidden:
        raise ValueError(f"the bot can't post in #{ch.name}")
    except discord.HTTPException as ex:
        if ex.status == 413:
            raise ValueError("the picture is too big for Discord")
        raise ValueError(f"Discord said no ({ex.status})")
    return ch.name


def _watch_url() -> str:
    return f"{security.PUBLIC_URL.rstrip('/')}/watch" if security.PUBLIC_URL else ""


async def _post_result(request, kind: str, channel_id: str, title: str, body: str, buttons: list,
                       image=None, problem: str = "") -> None:
    """Remember the channel choice, post, and add the outcome to the flash message."""
    await run(db.set_setting, f"announce_{kind}", channel_id)
    if not channel_id:
        return
    try:
        ch = await _announce(channel_id, title, body, buttons, image)
        note = f" Posted in #{ch}" + (" with your picture." if image else ".")
        if problem:
            note += f" Picture left out: {problem}."
    except ValueError as ex:
        note = f" Not posted to Discord: {ex}."
    request.session["flash"] = (request.session.get("flash") or "") + note


async def video_add_and_announce(request):
    """Add the video as usual, then post it to the chosen Discord channel."""
    form = await request.form()
    image, problem = await _read_image(form)
    before = {v.id for v in await run(db.list_videos, False)}
    resp = await video_add(request)
    new = [v for v in await run(db.list_videos, False) if v.id not in before]
    if new:
        v = new[0]
        body = (v.description + "\n\n" if v.description else "") + \
            "Watch it on the tutorials page. No account yet? Tap **Open tutorials** in the server."
        await _post_result(request, "video", str(form.get("announce", "")).strip(), f"New tutorial: {v.title}",
                           body, [("Watch now", _watch_url())], image, problem)
    return resp


async def resource_add_and_announce(request):
    """Add the resource as usual, then post it to the chosen Discord channel."""
    form = await request.form()
    image, problem = await _read_image(form)
    before = {r.id for r in await run(db.list_resources)}
    resp = await resource_add(request)
    new = [r for r in await run(db.list_resources) if r.id not in before]
    if new:
        r = new[0]
        body = (r.description + "\n\n" if r.description else "") + \
            "You can also find it under Resources on the tutorials page."
        await _post_result(request, "resource", str(form.get("announce", "")).strip(), f"New resource: {r.name}",
                           body, [(f"Open {r.name}", r.url), ("Tutorials page", _watch_url())], image, problem)
    return resp


# ---------- one device per member account ----------
_DEV_COOKIE = "sdev"
_LOCKED_MSG = ("This account is already used on another device. "
               "Ask the owner to reset your device, then log in again.")


def _device_label(request) -> str:
    ua = request.headers.get("user-agent", "")
    os_ = ("iPhone" if "iPhone" in ua else "iPad" if "iPad" in ua else "Android" if "Android" in ua else
           "Windows" if "Windows" in ua else "Mac" if "Macintosh" in ua else "Linux" if "Linux" in ua else "Unknown")
    br = ("App" if "; wv)" in ua else "Edge" if "Edg/" in ua else "Opera" if "OPR/" in ua else
          "Samsung Internet" if "SamsungBrowser" in ua else "Chrome" if ("Chrome/" in ua or "CriOS" in ua) else
          "Firefox" if ("Firefox/" in ua or "FxiOS" in ua) else "Safari" if "Safari/" in ua else "Browser")
    return f"{os_} - {br}"


async def _device_gate(request, username: str, mode: str) -> tuple:
    """Check this browser against the account's locked device. Returns (status, new_cookie_or_None)."""
    import hashlib
    if (await run(db.get_setting, "member_one_device", "1")) == "0":
        return "off", None
    u = await run(db.get_web_user, username)
    if u is None:
        return "ok", None
    tok, new = request.cookies.get(_DEV_COOKIE, ""), None
    if not (20 <= len(tok) <= 100):
        tok = new = secrets.token_urlsafe(32)
    st = await run(db.device_check, username, u.id, hashlib.sha256(tok.encode()).hexdigest(),
                   _device_label(request), mode, u.created_at)
    return st, new


def _set_dev_cookie(resp, tok) -> None:
    if tok:
        resp.set_cookie(_DEV_COOKIE, tok, max_age=60 * 60 * 24 * 400, httponly=True,
                        secure=bool(os.getenv("RENDER")), samesite="lax", path="/")


# ---------- tutorials: only current, verified members ----------
_ACCESS_CACHE: dict = {}
_ACCESS_MSG = {
    "gone": "Your website account was removed. Contact the server owner.",
    "off": "Your website account is turned off. Contact the server owner.",
    "noreg": "You don't have prompt access right now, so the tutorials are closed for you. "
             "Contact the server owner.",
    "left": "You're no longer in the Discord server, so the tutorials are closed for you. "
            "Rejoin and get approved to watch again.",
    "pending": "You need to finish the verification in the Discord server first, then log in again.",
    "nolink": "This account isn't linked to a Discord member who redeemed a key, so it can't open the "
              "member area. Redeem your key in the Discord server and sign up again from there.",
}


async def _member_access_check(username: str) -> str:
    import discord
    u = await run(db.get_web_user, username)
    if u is None:
        return "gone"
    if not u.active:
        return "off"
    uid = int(u.discord_user_id or 0)
    if uid and uid in discord_bot.OWNER_IDS:
        return ""
    if not uid:
        # Accounts with no Discord link never went through a redeem key or verification:
        # only allowed if the owner switched that on for this one account on the Members page.
        if await run(db.get_setting, f"web_unlinked_ok:{u.username}", "") == "1":
            return ""
        return "nolink"
    gids = await run(lambda: [g for g in db.allowed_guild_ids() if db.is_registered_approved(g, uid)])
    if not gids:
        return "noreg"
    b = discord_bot.bot
    if not b.is_ready():
        return ""            # can't ask Discord right now: don't lock everyone out during a restart
    unsure = pending = False
    for gid in gids:
        g = b.get_guild(gid)
        if g is None:
            unsure = True
            continue
        m = g.get_member(uid)
        if m is None:
            try:
                m = await g.fetch_member(uid)
            except discord.NotFound:
                continue     # not in this server anymore
            except Exception:
                unsure = True
                continue
        if await run(security.gate_on_sync, gid):
            role = await security.find_role(g)
            if role is not None and role in m.roles:
                pending = True
                continue
        return ""
    if unsure:
        return ""
    return "pending" if pending else "left"


async def _member_access(username: str) -> str:
    """'' if this website member may still watch; otherwise why not (a key of _ACCESS_MSG).
    Checked again every minute: left the server, got kicked or banned, prompt access removed,
    or account deleted on the dashboard all close the tutorials."""
    now = time.monotonic()
    hit = _ACCESS_CACHE.get(username)
    if hit and hit[0] > now:
        return hit[1]
    why = await _member_access_check(username)
    if len(_ACCESS_CACHE) > 5000:
        _ACCESS_CACHE.clear()
    _ACCESS_CACHE[username] = (now + (60 if not why else 15), why)
    return why


async def _login_with_device(request, handler):
    """Run the normal login/signup, then lock the account to this device (or refuse another one)."""
    resp = await handler(request)
    user = request.session.get("member")
    if not user or not resp.headers.get("location", "").endswith("/watch"):
        return resp
    why = await _member_access(user)
    if why:
        request.session.pop("member", None)
        flash(request, _ACCESS_MSG[why])
        return redirect("/members/login")
    st, new = await _device_gate(request, user, "login")
    if st == "other":
        request.session.pop("member", None)
        flash(request, _LOCKED_MSG)
        resp = redirect("/members/login")
    _set_dev_cookie(resp, new)
    return resp


async def member_login_submit_1dev(request):
    return await _login_with_device(request, member_login_submit)


async def join_submit_1dev(request):
    return await _login_with_device(request, join_submit)


async def _watch_device_ok(request) -> tuple:
    # Never allow anonymous visitors through the shared /watch feature gate.
    # A valid website member session is required before checking registration,
    # account status, Discord approval, and the one-device restriction.
    user = request.session.get("member")
    if not user:
        return False, None
    why = await _member_access(user)
    if why:
        request.session.pop("member", None)
        flash(request, _ACCESS_MSG[why])
        return False, None
    st, new = await _device_gate(request, user, "watch")
    if st in ("other", "reset"):
        request.session.pop("member", None)
        flash(request, _LOCKED_MSG if st == "other" else
              "Your device was reset. Log in again on the device you want to use.")
        return False, None
    return True, new


async def member_prompt_library(request):
    """Website prompt library for approved website members; replaces the Discord niche button panel."""
    if not member_authed(request):
        return redirect("/members/login")
    username = request.session.get("member", "")
    why = await _member_access(username)
    if why:
        request.session.pop("member", None)
        return redirect("/members/login")
    user = await run(db.get_web_user, username)
    uid = int(user.discord_user_id or 0) if user else 0
    gids = await run(db.allowed_guild_ids)
    gid = 0
    for candidate in gids:
        if uid and await run(db.is_registered_approved, candidate, uid):
            gid = candidate
            break
    if not gid and uid not in discord_bot.OWNER_IDS:
        return HTMLResponse("Prompt access is required for this page.", status_code=403)
    if not gid:
        gid = sorted(gids)[0] if gids else 0
    niches = await run(db.list_niches, True)
    import prompt_guard
    plock = None if uid in discord_bot.OWNER_IDS else await run(prompt_guard.get_lock, username)
    need_key = uid not in discord_bot.OWNER_IDS and not await run(toolkeys.has_access, "pg", username)
    return templates.TemplateResponse(request=request, name="member_prompts.html", context={
        "need_key": need_key,
        "plock": plock, "plock_left": prompt_guard.fmt_left(plock["left"]) if plock else "",
        "pflash": request.session.pop("flash", None),
        "username": username, "niches": niches, "csrf": csrf_token(request),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
    })


_TK_TRIES: dict = {}


async def member_toolkey_redeem(request):
    if not member_authed(request):
        return redirect("/members/login")
    form = await request.form()
    back = "/watch/prompts"
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        flash(request, "The page expired. Try again.")
        return redirect(back)
    user = request.session.get("member", "")
    now = time.time()
    tries = [x for x in _TK_TRIES.get(user, []) if now - x < 600]
    if len(tries) >= 8:
        flash(request, "Too many tries. Wait 10 minutes.")
        return redirect(back)
    _TK_TRIES[user] = tries + [now]
    err = await run(toolkeys.redeem, "pg", user, str(form.get("key", "")))
    flash(request, err or "Key accepted. Prompt generation is unlocked.")
    return redirect(back)


async def toolkeys_admin(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    action = form.get("action", "")
    if action == "make":
        n = str(form.get("count", "1")).strip()
        keys = await run(toolkeys.make, "pg", int(n) if n.isdigit() else 1, str(form.get("note", "")))
        request.session["tk_new"] = keys
        flash(request, f"Made {len(keys)} access key{'s' if len(keys) != 1 else ''}. Copy them below.")
    elif action == "delete":
        k = str(form.get("key", ""))
        flash(request, f"Key {k} deleted. Whoever used it lost access." if await run(toolkeys.delete, "pg", k)
              else "That key was already gone.")
    elif action == "required":
        on = form.get("on") == "1"
        await run(toolkeys.set_required, "pg", on)
        flash(request, "Prompt generation now needs an access key." if on else
              "Access key turned off: every approved member can use prompt generation.")
    return redirect("/prompts#access-keys")


async def member_prompt_generate(request):
    if not member_authed(request):
        return JSONResponse({"ok": False, "message": "Please sign in first."}, status_code=401)
    username = request.session.get("member", "")
    why = await _member_access(username)
    if why:
        request.session.pop("member", None)
        return JSONResponse({"ok": False, "message": "Your member access is no longer active."}, status_code=403)
    try:
        data = await request.json()
    except Exception:
        data = {}
    key = str(data.get("niche", "")).strip()[:40]
    user = await run(db.get_web_user, username)
    uid = int(user.discord_user_id or 0) if user else 0
    gids = await run(db.allowed_guild_ids)
    gid = 0
    for candidate in gids:
        if uid and await run(db.is_registered_approved, candidate, uid):
            gid = candidate
            break
    if not gid and uid not in discord_bot.OWNER_IDS:
        return JSONResponse({"ok": False, "message": "Approved prompt access is required."}, status_code=403)
    if not gid:
        gid = sorted(gids)[0] if gids else 0
    niche = await run(db.get_niche, key)
    if not niche or not niche.active:
        return JSONResponse({"ok": False, "message": "This niche is unavailable."}, status_code=404)
    if uid not in discord_bot.OWNER_IDS and not await run(toolkeys.has_access, "pg", username):
        return JSONResponse({"ok": False, "locked": True,
                             "message": "Enter your access key (DAVID_5522-…) to use prompt generation."}, status_code=403)
    if uid not in discord_bot.OWNER_IDS:
        import prompt_guard
        locked = await run(prompt_guard.get_lock, username)
        if not locked:
            locked = await run(prompt_guard.note_attempt, username)
            if locked:
                await run(db.add_device_log, "", "", "", "prompt_spam_lock",
                          f"Member: {username} | {locked['reason']}", "/watch/prompts/generate", "", _client_ip(request))
        if locked:
            return JSONResponse({"ok": False, "locked": True,
                                 "message": "Too many prompt requests. Your prompt access is locked."}, status_code=423)
    if uid not in discord_bot.OWNER_IDS:
        wait = await run(db.prompt_cooldown_left, uid, username)
        if wait:
            return JSONResponse({"ok": False, "message": f"Prompt cooldown: you can get your next prompt in {db.fmt_wait(wait)}."},
                                status_code=429)
    prompt = await run(db.random_prompt, key)
    if not prompt:
        return JSONResponse({"ok": False, "message": "No active prompts in this niche yet."}, status_code=404)
    rows = await run(db.list_prompts, key, True)
    index = next((i + 1 for i, row in enumerate(rows) if row.id == prompt.id), 1)
    await run(db.log_prompt, gid, uid, username, key, niche.label, prompt.id, prompt.text)
    # Record the server-observed client IP with the authenticated member and prompt event.
    # Do not store prompt contents in the device log; retain only the prompt identifier and niche.
    platform, browser, device, ua = _login_device_details(request)
    audit_detail = f"Discord ID: {uid or 'unlinked'} | Prompt ID: {prompt.id} | Niche: {niche.label}"
    await run(db.add_device_log, platform, browser, device, "prompt_generate",
              "Member: " + str(username)[:120] + " | " + audit_detail,
              "/watch/prompts/generate", ua, _client_ip(request))
    try:
        import prompt_commands
        await prompt_commands.notify_website_prompt(gid, uid, username, niche.label, prompt.text)
    except Exception:
        log.exception("Could not send website prompt activity to Discord log channel")
    from prompts import render_txt
    import base64
    file_data = await run(render_txt, key, prompt.text, index, len(rows), niche.label)
    watermarked_preview = file_data.decode("utf-8")
    return JSONResponse({"ok": True, "niche": niche.label, "prompt": prompt.text,
                         "preview": watermarked_preview,
                         "filename": f"{key}-prompt.txt",
                         "download": base64.b64encode(file_data).decode("ascii")})


async def watch_voiceover_generate_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please sign in on your approved device."}, status_code=401)
    resp = await voice_over.generate(request)
    _set_dev_cookie(resp, new)
    return resp

async def watch_voiceover_eleven_voices_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False}, status_code=401)
    resp = await voice_over.eleven_voices(request)
    _set_dev_cookie(resp, new)
    return resp


async def watch_voiceover_voices_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False}, status_code=401)
    resp = await voice_over.fish_voices(request)
    _set_dev_cookie(resp, new)
    return resp

async def watch_voiceover_logs_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False}, status_code=401)
    resp = await voice_over.logs(request)
    _set_dev_cookie(resp, new)
    return resp


async def voiceover_page_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    resp = templates.TemplateResponse(request=request, name="voiceover.html", context={
        "csrf": csrf_token(request), "username": request.session.get("member", ""),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
    }, headers={"Cache-Control": "no-store"})
    _set_dev_cookie(resp, new)
    return resp


async def watch_page_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    resp = await watch_page(request)
    _set_dev_cookie(resp, new)
    return resp


async def aivideo_create_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please sign in on your approved device."}, status_code=401)
    resp = await aivideo.create_video(request)
    _set_dev_cookie(resp, new)
    return resp


async def aivideo_file_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False}, status_code=401)
    resp = await aivideo.get_video(request)
    _set_dev_cookie(resp, new)
    return resp


async def aivideo_status_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please sign in on your approved device."}, status_code=401)
    resp = await aivideo.job_status(request)
    _set_dev_cookie(resp, new)
    return resp


async def aivideo_delete_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False}, status_code=401)
    resp = await aivideo.delete_video(request)
    _set_dev_cookie(resp, new)
    return resp


async def watch_ping_1dev(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False}, status_code=401)
    resp = await watch_ping(request)
    _set_dev_cookie(resp, new)
    return resp


async def _notify_member_action(discord_user_id: int, title: str, message: str) -> bool:
    """DM a member about an admin action. Returns False if Discord cannot deliver it."""
    if not discord_user_id:
        return False
    bot = discord_bot.bot
    if not bot.is_ready():
        log.warning("Cannot DM member %s: Discord bot is not ready", discord_user_id)
        return False
    try:
        user = bot.get_user(discord_user_id) or await bot.fetch_user(discord_user_id)
        await user.send(f"**{title}**\n{message}")
        return True
    except Exception as exc:
        log.warning("Could not DM member %s about %s: %s", discord_user_id, title, exc)
        return False


async def member_set_password(request):
    """Admin sets a fresh password for a member who forgot theirs. Shown to the admin once and DM'd to the member."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    name = str(form.get("username", "")).strip()[:40]
    member = await run(db.get_web_user, name) if name else None
    if member is None:
        flash(request, "That account wasn't found.")
        return redirect("/member-accounts")
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"
    new_password = "".join(secrets.choice(alphabet) for _ in range(10))
    await run(db.set_web_password, name, _hash_pw(new_password))
    dm_ok = await _notify_member_action(
        int(member.discord_user_id or 0),
        "New lesson password",
        f"An admin set a new password for your lesson account.\n\nUsername: {name}\nNew password: {new_password}\n\n"
        "Use it the next time you log in."
    )
    sent = "It was also sent to them by Discord DM." if dm_ok else "The Discord DM couldn't be sent, so give it to them yourself."
    flash(request, f"New password for {name}: {new_password}  ({sent})")
    return redirect("/member-accounts")


async def member_device_reset(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    name = str(form.get("username", "")).strip()[:40]
    if name:
        member = await run(db.get_web_user, name)
        await run(db.device_reset, name)
        dm_ok = await _notify_member_action(
            int(member.discord_user_id or 0) if member else 0,
            "Device reset",
            "An admin reset the device linked to your lesson account. You can now log in on the device you want to use. Your account is still active."
        )
        note = f"Device reset for {name}. The next device they log in on becomes their device."
        if not dm_ok:
            note += " Discord DM was not sent (the bot may be offline or the member's DMs may be closed)."
        flash(request, note)
    return redirect("/member-accounts")
async def member_device_reset_all(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    reason = str(form.get("reason", "")).strip()[:500]
    if len(reason) < 3:
        flash(request, "Please enter a reason (at least 3 characters) before resetting all devices.")
        return redirect("/member-accounts")
    members = await run(db.list_web_users, 500)
    reset_count = 0
    dm_sent = 0
    dm_failed = 0
    for member in members:
        await run(db.device_reset, member.username)
        reset_count += 1
        ok = await _notify_member_action(
            int(member.discord_user_id or 0),
            "Member account device reset",
            "An administrator reset the linked device for all member accounts. "
            "Your account and password are unchanged. Please log in again and link your preferred device.\n\n"
            f"Reason: {reason}"
        )
        if ok:
            dm_sent += 1
        else:
            dm_failed += 1
    flash(request, f"Reset {reset_count} member device(s). Discord DMs sent: {dm_sent}; not sent: {dm_failed}. Reason: {reason}")
    return redirect("/member-accounts")


async def one_device_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    on = (await run(db.get_setting, "member_one_device", "1")) != "0"
    await run(db.set_setting, "member_one_device", "0" if on else "1")
    flash(request, "1 device per account is now off." if on else
          "1 device per account is on. Each account works only on the device it logs in on first.")
    return redirect("/member-accounts")


# ---------- members send their verification code from the website ----------
async def _pending_by_code(code: str):
    for j in await run(db.list_joins, None, True, 500):
        saved = await run(db.get_setting, f"code:{j.id}", "")
        if saved and security._code_matches(saved, code):
            return j
    return None


async def _tell_owners(j, note: str) -> None:
    """DM the owner(s) that a waiting member sent their code. Falls back to the security log channel."""
    import discord
    b = discord_bot.bot
    if not b.is_ready():
        return
    g = b.get_guild(j.guild_id)
    e = discord.Embed(title="Verification code received",
                      description=(f"**{j.username}** sent their code from the website.\n"
                                   "Open **Security** in your bot panel and tap **Approve**."),
                      color=0x5865F2)
    e.add_field(name="Discord ID", value=str(j.user_id))
    if note:
        e.add_field(name="Their note", value=note[:200], inline=False)
    if g:
        e.set_footer(text=g.name)
    sent = 0
    for oid in discord_bot.OWNER_IDS:
        try:
            u = b.get_user(oid) or await b.fetch_user(oid)
            await u.send(embed=e)
            sent += 1
        except Exception:
            pass
    if not sent and g:
        try:
            await security.notify(g, e)
        except Exception:
            pass


async def send_code_api(request):
    """Public: a waiting member sends their 6-character code to the owner (landing page or verify page)."""
    bad = JSONResponse({"ok": False, "msg": "Something went wrong. Refresh the page and try again."}, status_code=400)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return bad
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        return bad
    if _too_many("sendcode:" + _client_ip(request), limit=8):
        return JSONResponse({"ok": False, "msg": "Too many tries. Wait a few minutes and try again."}, status_code=429)
    body = await request.body()
    if len(body) > 2000:
        return bad
    try:
        data = json.loads(body)
    except ValueError:
        return bad
    if not isinstance(data, dict):
        return bad
    code = "".join(ch for ch in str(data.get("code", "")).upper() if ch.isalnum())
    note = " ".join(str(data.get("name", "")).split())[:60]
    if len(code) != 6:
        return JSONResponse({"ok": False, "msg": "Codes are 6 characters, like K7MQ2X."})
    j = await _pending_by_code(code)
    if j is None:
        return JSONResponse({"ok": False, "msg": "That code doesn't match anyone waiting. Check it, or open the "
                                                 "Verify link from the bot again to see your code."})
    prev, _, old_note = (await run(db.get_setting, f"wcode:{j.id}", "")).partition("|")
    await run(db.set_setting, f"wcode:{j.id}", f"{int(time.time())}|{note or old_note}"[:480])
    if not prev.isdigit() or time.time() - int(prev) > 600:      # one DM per member every 10 minutes
        await _tell_owners(j, note)
    return JSONResponse({"ok": True, "msg": "Sent! The owner will check your code. "
                                            "You'll get a message from the bot once you're approved."})


def web_code_info(join_id: int):
    """For the Security page: did this member send their code from the website?"""
    t, _, note = db.get_setting(f"wcode:{join_id}", "").partition("|")
    if not t.isdigit():
        return None
    return {"ago": _ago(dt.datetime.fromtimestamp(int(t), dt.timezone.utc).replace(tzinfo=None)), "note": note}


templates.env.globals["web_code_info"] = web_code_info


async def security_approve_web(request):
    """Approve a member who sent a valid code from the website."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    jid = parse_int(form.get("id"))
    if not jid or not await run(db.get_setting, f"wcode:{jid}", ""):
        flash(request, "That member hasn't sent their code from the website.")
        return redirect("/security")
    if not discord_bot.bot.is_ready():
        flash(request, "The bot is not connected to Discord yet. Try again in a moment.")
        return redirect("/security")
    msg = await security.decide(jid, "approve")
    await run(db.set_setting, f"wcode:{jid}", "")
    flash(request, msg)
    return redirect("/security")


# ---------- tap to verify: /register (device check) and /weblogin (one-tap login) ----------
def _same_site_json(request) -> bool:
    return (request.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"
            and request.headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none"))


async def reg_verify_page(request):
    token = request.path_params.get("token", "")
    reg = await run(security.reg_for_token_sync, token)
    guild = discord_bot.bot.get_guild(reg.guild_id) if reg else None
    resp = templates.TemplateResponse(request=request, name="register_verify.html", context={
        "valid": reg is not None, "server": guild.name if guild else "the server",
    })
    if not request.cookies.get("dbv"):
        resp.set_cookie("dbv", secrets.token_urlsafe(24), max_age=60 * 60 * 24 * 730,
                        httponly=True, secure=bool(os.getenv("RENDER")), samesite="lax", path="/v/")
    resp.headers["Cache-Control"] = "no-store"
    return resp


async def reg_verify_submit(request):
    body = await request.body()
    if len(body) > 8000:
        return JSONResponse({"ok": False, "msg": "Request too large."}, status_code=413)
    try:
        fp = json.loads(body or b"{}")
        if not isinstance(fp, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    if not discord_bot.bot.is_ready():
        return JSONResponse({"ok": False, "msg": "The bot is starting up. Wait a minute and tap Verify again."})
    result = await security.check_register_device(request.path_params.get("token", ""), request.cookies.get("dbv", ""),
                                                  fp, _client_ip(request), request.headers.get("user-agent", "")[:400])
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def _web_user_for_discord_sync(uid: int, dname: str) -> str:
    """The website username for this Discord member if they already registered with a code; never auto-creates one."""
    u = db.get_web_user_by_discord(uid)
    if u is not None:
        return u.username
    return ""


async def magic_login_page(request):
    # One-tap auto-login is disabled: everyone must register with a signup code on /join.
    flash(request, "One-tap login is off. Tap Open tutorials in Discord for a signup code, then register here.")
    return redirect("/join")


async def magic_login_submit(request):
    """Disabled: one-tap auto-login is off. Everyone must register with a signup code on /join."""
    if not _same_site_json(request):
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    return JSONResponse({"ok": False, "msg": "One-tap login is off. Tap Open tutorials in Discord to get a "
                                             "signup code, then use it on the /join page to set your username "
                                             "and password."}, headers={"Cache-Control": "no-store"})


# ---------- verification panel (Security page) ----------
def panel_info() -> dict:
    """For the Security page: channels the bot can post in, and where the panel is now."""
    import discord
    b = discord_bot.bot
    out = {"servers": [], "current": []}
    if not b.is_ready():
        return out
    for gid in sorted(db.allowed_guild_ids()):
        g = b.get_guild(gid)
        if g is None:
            continue
        groups = []
        for cat, chans in g.by_category():
            ok = [(str(c.id), c.name) for c in chans
                  if getattr(c, "type", None) in (discord.ChannelType.text, discord.ChannelType.news)
                  and c.permissions_for(g.me).send_messages and c.permissions_for(g.me).embed_links]
            if ok:
                groups.append((cat.name if cat else "No category", ok))
        if groups:
            out["servers"].append({"name": g.name, "groups": groups})
        ch = b.get_channel(int(db.get_setting(f"vpanel_ch:{gid}", "0") or 0))
        if ch is not None:
            out["current"].append({"server": g.name, "channel": ch.name, "id": str(ch.id),
                                   "btns": db.get_setting(f"vpanel_keys:{gid}", "").split(",")})
    return out


templates.env.globals["panel_info"] = panel_info


async def _remove_panel(gid: int) -> None:
    b = discord_bot.bot
    ch_id, _, msg_id = (await run(db.get_setting, f"vpanel_msg:{gid}", "")).partition("|")
    if ch_id.isdigit() and msg_id.isdigit():
        ch = b.get_channel(int(ch_id))
        if ch is not None:
            try:
                await (await ch.fetch_message(int(msg_id))).delete()
            except Exception:
                pass
    await run(db.set_setting, f"vpanel_msg:{gid}", "")
    await run(db.set_setting, f"vpanel_ch:{gid}", "")


async def security_panel_post(request):
    """Post (or move) the verification panel to the chosen channel."""
    import discord
    import prompt_commands
    form, resp = await guarded_post(request)
    if resp:
        return resp
    b = discord_bot.bot
    if not b.is_ready():
        flash(request, "The bot is not connected to Discord yet. Try again in a moment.")
        return redirect("/security")
    cid = str(form.get("channel", "")).strip()
    keys = [k for k in ("verify", "register", "weblogin") if form.get(k)]
    ch = b.get_channel(int(cid)) if cid.isdigit() else None
    if ch is None or getattr(ch, "guild", None) is None or ch.guild.id not in await run(db.allowed_guild_ids):
        flash(request, "Pick a channel first.")
        return redirect("/security")
    if not keys:
        flash(request, "Pick at least one button for the panel.")
        return redirect("/security")
    g = ch.guild
    await _remove_panel(g.id)
    e, v = prompt_commands.panel_message(g.name, keys)
    try:
        msg = await ch.send(embed=e, view=v)
    except (discord.Forbidden, discord.HTTPException):
        flash(request, f"The bot can't post in #{ch.name}. Give it Send Messages and Embed Links there.")
        return redirect("/security")
    await run(db.set_setting, f"vpanel_msg:{g.id}", f"{ch.id}|{msg.id}")
    await run(db.set_setting, f"vpanel_ch:{g.id}", str(ch.id))
    await run(db.set_setting, f"vpanel_keys:{g.id}", ",".join(keys))
    note = ""
    if "verify" in keys and await run(security.gate_on_sync, g.id):
        role = await security.find_role(g)
        if role is not None:
            try:
                await ch.set_permissions(role, view_channel=True, read_message_history=True, send_messages=False,
                                         reason="Verification panel: new members can see it")
                note = " New members waiting for approval can see that channel."
            except (discord.Forbidden, discord.HTTPException):
                note = (" Could not show the channel to new members: give the bot Manage Channels there, "
                        "or let the Pending role view it.")
    flash(request, f"Panel posted in #{ch.name}.{note}")
    return redirect("/security")


async def security_panel_remove(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    for gid in await run(db.allowed_guild_ids):
        await _remove_panel(gid)
    flash(request, "Verification panel removed.")
    return redirect("/security")


_RESET_TAG_RE = re.compile(r"\s*(?:\bID\s*[:#\-]?\s*0*\d+\b|#0*\d{2,}\b)\s*", re.IGNORECASE)
RESET_NICK_RESULT: dict = {}


async def _reset_aftermath(gid: int, uids: list, reason: str = "", everyone: bool = False) -> None:
    """After a reset: strip the ID tag ("Name ID0026") from the nickname of everyone who still has
    one in that server, and DM the members whose ID was cleared."""
    import discord
    b = discord_bot.bot
    guild = b.get_guild(gid)
    if guild is None:
        return
    if not getattr(guild, "chunked", True):
        try:
            await asyncio.wait_for(guild.chunk(cache=True), timeout=30)
        except Exception:
            pass
    desc = (f"The admin reset member access on **{guild.name}**. Your access has been cleared "
            "- the prompts, the tutorials website, and your member access.\n\n")
    if reason:
        desc += f"**Reason:** {reason}\n\n"
    desc += ("To get back in, tap **Redeem code** in the server and enter a new code from the admin. "
             "Contact the admin to get your code.")
    e = discord.Embed(title="Your access was reset", description=desc, color=0x2747C7)
    res = {"server": guild.name, "renamed": 0, "failed": 0, "at": time.time()}
    RESET_NICK_RESULT[gid] = res
    # Only the members whose access was cleared. The whole server only when the admin reset
    # everyone or pressed "Remove IDs from names" (everyone=True). Revoking one member must
    # never touch anyone else's name.
    targets = ({m.id: m for m in guild.members if m.nick and _RESET_TAG_RE.search(m.nick)}
               if everyone else {})
    for uid in uids:
        uid = int(uid)
        if uid not in targets:
            m = guild.get_member(uid)
            if m is None:
                try:
                    m = await guild.fetch_member(uid)
                except (discord.NotFound, discord.HTTPException):
                    m = None
            if m is not None and m.nick and _RESET_TAG_RE.search(m.nick):
                targets[uid] = m
    for member in targets.values():
        base = _RESET_TAG_RE.sub(" ", member.nick).strip()
        new_nick = None if (not base or base == member.name) else base[:32]
        try:
            await member.edit(nick=new_nick, reason="Access reset: removed ID tag")
            res["renamed"] += 1
        except (discord.Forbidden, discord.HTTPException):
            res["failed"] += 1
        await asyncio.sleep(0.6)
    for uid in uids:
        try:
            target = guild.get_member(int(uid)) or await b.fetch_user(int(uid))
            await target.send(embed=e)
        except (discord.Forbidden, discord.HTTPException, discord.NotFound):
            pass
        await asyncio.sleep(1.0)  # gentle throttle so Discord doesn't rate-limit DMs
    res["done"] = True
    log.info("Access reset on %s: removed ID tags from %s nicknames, %s failed", guild.name, res["renamed"], res["failed"])


async def _restore_id_names(gid: int) -> None:
    """Put 'Name ID0027' back on every approved member who has a number but lost the tag."""
    guild = discord_bot.bot.get_guild(gid)
    if guild is None:
        return
    regs = await run(db.list_registrations, gid, "approved", 5000)
    res = {"server": guild.name, "restored": 0, "failed": 0, "done": False, "kind": "restore", "at": time.time()}
    RESET_NICK_RESULT[gid] = res
    for r in regs:
        if not r.number:
            continue
        m = guild.get_member(int(r.user_id))
        if m is None or m.bot or m.id == guild.owner_id:
            continue
        if _RESET_TAG_RE.search(m.nick or ""):
            continue
        out = await security.set_member_number_nick(gid, m.id, m.display_name, r.number)
        if "Renamed" in out:
            res["restored"] += 1
        elif out:
            res["failed"] += 1
        await asyncio.sleep(0.7)
    res["done"] = True
    log.info("Restored ID names on %s: %s renamed, %s failed", guild.name, res["restored"], res["failed"])


async def security_restore_ids(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if not discord_bot.bot.is_ready():
        flash(request, "The bot is offline. Try again once the dashboard shows Online.")
        return redirect("/security")
    for g in ([gid] if gid else list(await run(db.allowed_guild_ids))):
        asyncio.create_task(_restore_id_names(int(g)))
    flash(request, "Putting the ID back on every approved member's name. Reload in a minute to see the count.")
    return redirect("/security")


async def security_rejoin_limit(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    on = form.get("on") == "1"
    raw = str(form.get("hours") or "24")
    hours = max(1, min(168, int(raw))) if raw.isdigit() else 24
    await run(db.set_setting, f"rejoin_limit_on:{gid}", "1" if on else "0")
    await run(db.set_setting, f"rejoin_limit_hours:{gid}", str(hours))
    flash(request, f"Rejoin limit {'on' if on else 'off'}: members waiting for approval who leave and rejoin within {hours} hours are told to wait and removed." if on else "Rejoin limit off.")
    return redirect("/security")


async def security_rejoin_reset(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    uid = parse_id(form.get("user_id"))
    name = str(form.get("name") or uid or "")[:80]
    await run(db.reset_rejoin_cooldown, gid, uid or None, name if uid else "")
    flash(request, f"Cooldown reset: {name} can rejoin now." if uid else "All rejoin cooldowns reset: everyone can rejoin now.")
    return redirect("/security")


async def member_prompt_appeal(request):
    if not member_authed(request):
        return redirect("/members/login")
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        flash(request, "The page expired. Try again.")
        return redirect("/watch/prompts")
    import prompt_guard
    username = request.session.get("member", "")
    err = await run(prompt_guard.appeal, username, str(form.get("text", "")))
    flash(request, err or "Appeal sent. The owner will read it and decide.")
    return redirect("/watch/prompts")


async def prompt_spam_settings(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    import prompt_guard
    def n(k, d, lo, hi):
        v = str(form.get(k, "")).strip()
        return max(lo, min(hi, int(v))) if v.isdigit() else d
    unit = str(form.get("unit") or "hours")
    mult = prompt_guard.UNITS.get(unit, 3600)
    await run(db.set_setting, "pspam_on", "1" if form.get("on") == "1" else "0")
    await run(db.set_setting, "pspam_tries", str(n("tries", 3, 2, 50)))
    await run(db.set_setting, "pspam_window", str(n("window", 20, 5, 3600)))
    await run(db.set_setting, "pspam_lock", str(n("amount", 1, 0, 999) * mult))
    await run(db.set_setting, "pspam_unit", unit)
    flash(request, "Spam lock saved.")
    return redirect("/prompts#spam")


async def prompt_lock_action(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    import prompt_guard
    username = str(form.get("username", "")).strip()[:40]
    action = str(form.get("action", ""))
    reply = str(form.get("reply", "")).strip()
    if action == "unlock":
        await run(prompt_guard.unlock, username, reply)
        flash(request, f"{username} is unlocked and can use prompts again.")
    elif action == "deny":
        await run(prompt_guard.deny, username, reply)
        flash(request, f"Appeal from {username} denied. The lock stays.")
    elif action == "time":
        unit = str(form.get("unit") or "hours")
        v = str(form.get("amount", "")).strip()
        secs = (int(v) if v.isdigit() else 0) * prompt_guard.UNITS.get(unit, 3600)
        await run(prompt_guard.set_lock_time, username, secs)
        flash(request, f"{username}'s lock now ends in {prompt_guard.fmt_left(secs)}." if secs
              else f"{username} stays locked until you unlock them.")
    elif action == "lock":
        unit = str(form.get("unit") or "hours")
        v = str(form.get("amount", "")).strip()
        secs = (int(v) if v.isdigit() else 0) * prompt_guard.UNITS.get(unit, 3600)
        if username and await run(db.get_web_user, username):
            await run(prompt_guard.lock, username, secs, "Locked by the owner")
            flash(request, f"{username}'s prompt access is locked.")
        else:
            flash(request, "No member account with that username.")
    return redirect("/prompts#spam")


async def member_prompt_cooldown(request):
    """Per-account prompt cooldown: set this member's own wait, go back to the default, or reset it now."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    username = str(form.get("username", "")).strip()[:40]
    action = form.get("action", "save")
    if not username:
        return redirect("/member-accounts")
    if action == "reset_all":
        await run(db.set_setting, "pcd_reset_all", db.utcnow().isoformat())
        flash(request, "Every member can get a prompt now. Their cooldown starts again after their next prompt.")
        return redirect("/member-accounts#cooldown-all")
    if action == "reset":
        await run(db.set_setting, f"pcd_reset:{username}", db.utcnow().isoformat())
        flash(request, f"{username} can get a prompt now. Their cooldown starts again after the next one.")
    elif action == "default":
        await run(db.set_setting, f"pcd:{username}", "")
        flash(request, f"{username} now uses the default cooldown from the Prompts page.")
    else:
        unit = str(form.get("unit") or "hours")
        mult = db._UNITS.get(unit, 3600)
        raw = str(form.get("amount", "0")).strip()
        amount = min(int(raw) if raw.isdigit() else 0, 366 * 86400 // mult)
        await run(db.set_setting, f"pcd:{username}", str(amount * mult))
        flash(request, f"{username}: {amount} {unit} between prompts." if amount else f"{username}: no prompt cooldown.")
    return redirect("/member-accounts")


async def member_account_lock(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    uid = parse_id(form.get("user_id"))
    back = f"/members?g={parse_id(form.get('g')) or ''}"
    if not uid:
        return redirect(back)
    if uid in discord_bot.OWNER_IDS:
        flash(request, "You can't lock an owner account.")
        return redirect(back)
    if not discord_bot.bot.is_ready():
        flash(request, "The bot is offline, so roles can't be changed right now. Try again when it's online.")
        return redirect(back)
    if form.get("action") == "unlock":
        err = await acctlock.unlock(uid)
        flash(request, "Unlocked: roles, bot commands and website access are back to how they were."
              if not err else "That account wasn't locked.")
    else:
        err = await acctlock.lock(uid, str(form.get("reason", "")).strip())
        flash(request, "Locked: their roles were removed in every server, bot commands are blocked and their "
                       "website account is disabled. Press Unlock to give everything back." if not err
              else "That account is already locked.")
    _ACCESS_CACHE.clear()
    return redirect(back)


# ---------- AI studio log: every image / video generation, saved and reported to Discord ----------
def _genlog_sync(entry: dict) -> None:
    try:
        items = json.loads(db.get_setting("genlog", "[]") or "[]")
    except ValueError:
        items = []
    items.insert(0, entry)
    db.set_setting("genlog", json.dumps(items[:300]))


_BG_TASKS: set = set()


def _bg_task(coro) -> None:
    """Runs a coroutine in the background and keeps a reference so it isn't garbage-collected mid-run."""
    task = asyncio.get_running_loop().create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


def genlog_list() -> list:
    try:
        return json.loads(db.get_setting("genlog", "[]") or "[]")
    except ValueError:
        return []


async def _gen_log(tool: str, user: str, model: str, prompt: str, ok: bool, detail: str = "",
                   image: bytes | None = None, mime: str = "", link: str = "", extra: list | None = None) -> None:
    """Saves the event in the dashboard log and posts it to the owner's chosen Discord channel."""
    import discord
    acct = await run(db.get_web_user, user) if user else None
    duid = int(getattr(acct, "discord_user_id", 0) or 0)
    dname = str(getattr(acct, "discord_name", "") or "")
    entry = {"t": dt.datetime.now(dt.timezone.utc).isoformat(), "tool": tool, "user": user, "model": model,
             "discord": dname, "discord_id": str(duid) if duid else "",
             "prompt": (prompt or "")[:500], "ok": bool(ok), "detail": (detail or "")[:200], "link": link}
    await run(_genlog_sync, entry)
    ch_id = await run(db.get_setting, "genlog_channel", "")
    b = discord_bot.bot
    if not ch_id.isdigit():
        await run(db.set_setting, "genlog_last", "Not sent: no Discord channel ID saved.")
        return
    if not b.is_ready():
        await run(db.set_setting, "genlog_last", "Not sent: the bot was offline at that moment.")
        return
    try:
        ch = b.get_channel(int(ch_id)) or await b.fetch_channel(int(ch_id))
        icon = {"image": "\U0001f5bc", "video": "\U0001f3ac", "prompt": "\U0001f9e0"}.get(tool, "\u2728")
        name = {"prompt": "Prompt creator"}.get(tool, f"AI {tool}")
        e = discord.Embed(title=f"{icon} {name}: {'done' if ok else 'failed'}",
                          color=0x2ECC71 if ok else 0xE74C3C, timestamp=discord.utils.utcnow(),
                          description=discord.utils.escape_markdown((prompt or "")[:1500]) or "(no prompt)")
        e.add_field(name="Website account", value=discord.utils.escape_markdown(user or "?"))
        e.add_field(name="Discord", value=(f"<@{duid}>\n{discord.utils.escape_markdown(dname)}\n`{duid}`" if duid
                                           else (discord.utils.escape_markdown(dname) or "not linked")))
        e.add_field(name="Model", value=(model or "?")[:100])
        if detail:
            e.add_field(name="Result" if ok else "Error", value=detail[:300], inline=False)
        if link:
            e.add_field(name="Video", value=link[:500], inline=False)
        for fname, fval in (extra or []):
            if fval:
                e.add_field(name=fname[:250], value=str(fval)[:1020], inline=False)
        when = dt.datetime.now(dt.timezone.utc).astimezone(TZ)
        e.add_field(name="Time", value=f"{when:%Y-%m-%d %I:%M:%S %p} ({TZ_LABEL})", inline=False)
        e.set_footer(text="AI studio log")
        f = None
        if image and len(image) < 8 * 1024 * 1024:
            import io
            name = "image." + ("png" if mime.endswith("png") else "jpg")
            f = discord.File(io.BytesIO(image), filename=name)
            e.set_image(url=f"attachment://{name}")
        await ch.send(embed=e, file=f, allowed_mentions=discord.AllowedMentions.none()) if f else \
            await ch.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
        await run(db.set_setting, "genlog_last", f"Sent OK to #{getattr(ch, 'name', ch_id)} at {when:%Y-%m-%d %I:%M %p}.")
    except Exception as ex:
        log.warning("AI studio log: couldn't post to Discord channel %s", ch_id, exc_info=True)
        why = {"Forbidden": "the bot isn't allowed to post there (give it View Channel, Send Messages, Embed Links, "
                            "Attach Files)", "NotFound": "the channel ID wasn't found (check it)"}.get(
            type(ex).__name__, f"{type(ex).__name__}: {str(ex)[:120]}")
        await run(db.set_setting, "genlog_last", f"Not sent: {why}.")


async def api_env_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    name = str(form.get("name", ""))
    if name not in {n for n, *_ in apikeys.ENV_KEYS}:
        return redirect("/api-keys#other")
    if form.get("action") == "clear":
        await run(apikeys.save_env, name, "")
        flash(request, f"{name} removed from the dashboard (Render's value, if any, is used again).")
    else:
        val = str(form.get("value", "")).strip()
        if not val:
            flash(request, f"Paste a value for {name} first.")
        else:
            await run(apikeys.save_env, name, val)
            note = " Takes effect after the next restart (Render → Manual Deploy → Restart service)." \
                if name.startswith("FILES_S3_") or name == "OPENAI_API_KEY" else " Works right away."
            flash(request, f"{name} saved.{note}")
    return redirect("/api-keys#other")


async def genlog_settings(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    ch = str(form.get("channel_id", "")).strip()
    await run(db.set_setting, "genlog_channel", ch if ch.isdigit() else "")
    if form.get("action") == "test" and ch.isdigit():
        await _gen_log("image", "owner (test)", "test", "Test message: AI studio log is connected.", True,
                       "If you can read this, image and video generations will be reported here.")
        flash(request, "Test sent. If nothing shows in Discord, check the channel ID and that the bot can post there.")
    else:
        flash(request, "AI studio log channel saved." if ch.isdigit() else "AI studio Discord log turned off.")
    return redirect("/api-keys#genlog")


_PC_TRIES: dict = {}


async def prompt_creator_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    user = request.session.get("member", "")
    acct = await run(db.get_web_user, user)
    is_owner = int(getattr(acct, "discord_user_id", 0) or 0) in discord_bot.OWNER_IDS
    cfg = await run(prompt_creator.settings)
    hist = await run(prompt_creator.history, user)
    for h in hist:
        h["when"] = prompt_creator.stamp(h.get("at", 0), TZ)
    resp = templates.TemplateResponse(request=request, name="prompt_creator.html", context={
        "csrf": csrf_token(request), "username": user, "cfg": cfg, "outputs": prompt_creator.OUTPUTS,
        "ready": cfg["on"] and await run(prompt_creator.ready),
        "access": is_owner or await run(prompt_creator.has_access, user),
        "left": max(0, cfg["limit"] - await run(prompt_creator.used_today, user)), "history": hist,
        "flash": request.session.pop("flash", None), "tz": TZ_LABEL,
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
    }, headers={"Cache-Control": "no-store"})
    _set_dev_cookie(resp, new)
    return resp


async def prompt_creator_redeem(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        flash(request, "The page expired. Try again.")
        return redirect("/prompt-creator")
    user = request.session.get("member", "")
    now = time.time()
    tries = [x for x in _PC_TRIES.get(user, []) if now - x < 600]
    if len(tries) >= 8:
        flash(request, "Too many tries. Wait 10 minutes.")
        return redirect("/prompt-creator")
    _PC_TRIES[user] = tries + [now]
    acct = await run(db.get_web_user, user)
    err = await run(prompt_creator.redeem, user, str(form.get("key", "")), int(getattr(acct, "discord_user_id", 0) or 0))
    flash(request, err or "Key accepted. The Prompt Creator is unlocked.")
    return redirect("/prompt-creator")


async def prompt_creator_create(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Your session ended. Log in again."}, status_code=401)
    try:
        form = await request.form(max_files=1, max_fields=6)
    except Exception:
        return JSONResponse({"ok": False, "message": "That upload didn't work. Try again."}, status_code=400)
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "The page expired. Refresh and try again."}, status_code=403)
    up = form.get("video")
    if up is None or not getattr(up, "filename", ""):
        return JSONResponse({"ok": False, "message": "Choose a video first."}, status_code=400)
    data = await up.read(prompt_creator.MAX_VIDEO + 1)
    user = request.session.get("member", "")
    acct = await run(db.get_web_user, user)
    is_owner = int(getattr(acct, "discord_user_id", 0) or 0) in discord_bot.OWNER_IDS
    res = await run(prompt_creator.create, user, data, up.content_type or "", up.filename or "",
                    str(form.get("output", "both")), is_owner)
    if res.get("ok"):
        res["when"] = prompt_creator.stamp(res["at"], TZ)
        _bg_task(_gen_log("prompt", user, res["model"], res.get("video_prompt") or res.get("image_prompt"), True,
                          f"{res['title']} · from {res['file']} · {res['secs']}s",
                          extra=[("Image prompt", res.get("image_prompt")), ("Negative prompt", res.get("negative_prompt"))]
                          if res.get("video_prompt") else [("Negative prompt", res.get("negative_prompt"))]))
    else:
        _bg_task(_gen_log("prompt", user, (await run(prompt_creator.settings))["model"],
                          f"(video: {(up.filename or '')[:60]})", False, res.get("message", "")))
    resp = JSONResponse(res, status_code=200 if res.get("ok") else 400)
    _set_dev_cookie(resp, new)
    return resp


async def _dm_embed(uid: int, title: str, text: str, fields: list) -> bool:
    """DM a member a tidy embed. Returns False if Discord can't deliver it."""
    import discord
    b = discord_bot.bot
    if not uid or not b.is_ready():
        return False
    try:
        user = b.get_user(uid) or await b.fetch_user(uid)
        e = discord.Embed(title=title, description=text, color=0x5B6CF0, timestamp=discord.utils.utcnow())
        for n, v in fields:
            e.add_field(name=n, value=v[:1020], inline=False)
        await user.send(embed=e)
        return True
    except Exception as exc:
        log.warning("Could not DM %s (%s): %s", uid, title, exc)
        return False


async def prompt_creator_admin(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    action = form.get("action", "")
    if action == "settings":
        lim = str(form.get("limit", "10")).strip()
        await run(db.set_setting, "pc_on", "1" if form.get("on") == "1" else "0")
        await run(db.set_setting, "pc_limit", str(min(200, int(lim))) if lim.isdigit() else "10")
        model = re.sub(r"[^a-z0-9.\-]", "", str(form.get("model", "")).lower())[:60]
        await run(db.set_setting, "pc_model", model or "gemini-2.5-flash")
        flash(request, "Prompt Creator settings saved.")
    elif action == "make":
        uid = parse_id(str(form.get("user_id", "")).strip().strip("<@!>"))
        if not uid:
            flash(request, "Paste the member's Discord user ID (right-click their name → Copy User ID).")
            return redirect("/api-keys#prompt-creator")
        key = await run(prompt_creator.make_key, uid, str(form.get("note", "")))
        link = f"{_site_url(request)}/prompt-creator"
        sent = await _dm_embed(uid, "🧠 Your Prompt Creator key",
                               "You can now turn a raw video into AI image and video prompts on the website.",
                               [("Your key", f"`{key}`"),
                                ("Expires", f"In **5 minutes** (<t:{int(time.time()) + prompt_creator.KEY_TTL}:t>). "
                                            "If it runs out, ask the owner for a new one."),
                                ("How to use", f"1. Log in to the member area\n2. Open **🧠 Prompt Creator** ({link})\n"
                                               "3. Paste the key and press **Unlock**\n"
                                               "4. Upload one short raw video (MP4, under 19 MB) and press **Create prompts**"),
                                ("Note", "The key only works on the website account linked to your Discord.")])
        await run(prompt_creator.set_dm_result, key, "sent" if sent else "failed")
        request.session["pc_new_keys"] = [key]
        flash(request, f"Key made for {uid}, expires in 5 minutes. " +
              ("The bot sent it to them by DM." if sent else
               "The bot couldn't DM them (offline or DMs closed); send the key yourself."))
    elif action == "revoke":
        k = str(form.get("key", ""))
        flash(request, f"Key {k} deleted. Whoever used it lost access." if await run(prompt_creator.revoke, k)
              else "That key was already gone.")
    return redirect("/api-keys#prompt-creator")


async def image_studio_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    user = request.session.get("member", "")
    cfg = await run(image_ai.settings)
    resp = templates.TemplateResponse(request=request, name="image_ai.html", context={
        "csrf": csrf_token(request), "username": user, "cfg": cfg, "models": image_ai.MODELS,
        "choices": await run(image_ai.choices, cfg), "presets": image_ai.PRESETS,
        "ready": cfg["on"] and await run(image_ai.ready), "ratios": list(image_ai.SIZES),
        "left": max(0, cfg["limit"] - await run(image_ai.used_today, user)),
        "history": await run(image_ai.history, user),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
    }, headers={"Cache-Control": "no-store"})
    _set_dev_cookie(resp, new)
    return resp


async def image_studio_create(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Your session ended. Log in again."}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "message": "Bad request."}, status_code=400)
    if not isinstance(body, dict) or str(body.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "The page expired. Refresh and try again."}, status_code=403)
    user = request.session.get("member", "")
    acct = await run(db.get_web_user, user)
    is_owner = int(getattr(acct, "discord_user_id", 0) or 0) in discord_bot.OWNER_IDS
    prompt = str(body.get("prompt", ""))[:4000]
    if body.get("enhance") is True and len(prompt.strip()) >= 3:
        prompt = image_ai.enhance(prompt)
    res = await run(image_ai.generate, user, prompt, str(body.get("model", ""))[:120],
                    str(body.get("ratio", ""))[:8], is_owner)
    if res.get("ok"):
        res["url"] = f"/watch/image/{res['id']}"
        res["prompt"] = " ".join(prompt.split())
        got = await run(image_ai.get_image, user, res["id"], True)
        _bg_task(_gen_log("image", user, image_ai.label(str(body.get("model", ""))), res["prompt"], True,
                                     image=got[1] if got else None, mime=got[0] if got else ""))
    else:
        _bg_task(_gen_log("image", user, image_ai.label(str(body.get("model", ""))), prompt, False,
                                     res.get("message", "")))
    resp = JSONResponse(res, status_code=200 if res.get("ok") else 400)
    _set_dev_cookie(resp, new)
    return resp


async def image_studio_file(request):
    ok, new = await _watch_device_ok(request)
    owner = authed(request)
    if not ok and not owner:
        return PlainTextResponse("Not found", status_code=404)
    try:
        iid = int(request.path_params["iid"])
    except (KeyError, ValueError):
        return PlainTextResponse("Not found", status_code=404)
    got = await run(image_ai.get_image, request.session.get("member", ""), iid, owner)
    if not got:
        return PlainTextResponse("Not found", status_code=404)
    mime, data = got
    ext = "png" if mime.endswith("png") else "jpg"
    disp = "attachment" if request.query_params.get("dl") else "inline"
    return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=86400",
                    "X-Content-Type-Options": "nosniff", "Content-Disposition": f'{disp}; filename="ai-image-{iid}.{ext}"'})


async def image_studio_settings(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    lim = str(form.get("limit", "20")).strip()
    await run(db.set_setting, "istudio_on", "1" if form.get("on") == "1" else "0")
    await run(db.set_setting, "istudio_limit", str(min(500, int(lim))) if lim.isdigit() else "20")
    chosen = [m for m in form.getlist("models") if m in image_ai.MODELS]
    await run(db.set_setting, "istudio_models", ",".join(chosen or list(image_ai.MODELS)))
    poll = ", ".join(m.strip() for m in str(form.get("poll_models", "")).replace("\n", ",").split(",") if m.strip())[:800]
    await run(db.set_setting, "istudio_poll_models", poll or image_ai.POLL_DEFAULT)
    flash(request, "Image studio settings saved.")
    return redirect("/api-keys#images")


async def video_studio_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    user = request.session.get("member", "")
    cfg = await run(video_ai.settings)
    resp = templates.TemplateResponse(request=request, name="video_ai.html", context={
        "csrf": csrf_token(request), "username": user, "cfg": cfg,
        "ready": bool(await run(apikeys.get, "agnes")) and cfg["on"],
        "left": max(0, cfg["limit"] - await run(video_ai.used_today, user)),
        "history": await run(video_ai.history, user), "sizes": video_ai.SIZES,
        "seconds": video_ai.SECONDS, "ratios": video_ai.RATIOS,
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
    }, headers={"Cache-Control": "no-store"})
    _set_dev_cookie(resp, new)
    return resp


async def video_studio_create(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Your session ended. Log in again."}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if str(body.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "The page expired. Refresh and try again."}, status_code=403)
    user = request.session.get("member", "")
    cfg = await run(video_ai.settings)
    if not cfg["on"] or not await run(apikeys.get, "agnes"):
        return JSONResponse({"ok": False, "message": "The video studio is switched off right now."}, status_code=400)
    acct = await run(db.get_web_user, user)
    is_owner = int(getattr(acct, "discord_user_id", 0) or 0) in discord_bot.OWNER_IDS
    if not is_owner and await run(video_ai.used_today, user) >= cfg["limit"]:
        return JSONResponse({"ok": False, "message": f"You used your {cfg['limit']} videos for today. Come back tomorrow."},
                            status_code=429)
    prompt = " ".join(str(body.get("prompt", "")).split())[:2000]
    if len(prompt) < 8:
        return JSONResponse({"ok": False, "message": "Describe your video in a few more words."}, status_code=400)
    model = str(body.get("model", ""))
    if model not in cfg["models"]:
        model = cfg["models"][0] if cfg["models"] else "agnes-video-3.0-preview"
    size = body.get("size") if body.get("size") in video_ai.SIZES else "1080P"
    secs = str(body.get("seconds")) if str(body.get("seconds")) in video_ai.SECONDS else "5"
    ratio = body.get("ratio") if body.get("ratio") in video_ai.RATIOS else "16:9"
    res = await run(video_ai.create_sync, user, prompt, model, size, secs, ratio)
    _bg_task(_gen_log("video", user, model, prompt, bool(res.get("ok")),
                                 ("Started, waiting for the video. " + res.get("note", "")) if res.get("ok")
                                 else res.get("message", "")))
    resp = JSONResponse(res, status_code=200 if res.get("ok") else 502)
    _set_dev_cookie(resp, new)
    return resp


async def video_studio_status(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False}, status_code=401)
    user = request.session.get("member", "")
    vid = str(request.query_params.get("id", ""))[:120]
    res = await run(video_ai.status_sync, user, vid)
    if res.get("ok") and res.get("status") in ("completed", "failed") and await run(video_ai.mark_logged, user, vid):
        _bg_task(_gen_log("video", user, res.get("model", ""), res.get("prompt", ""),
                                     res.get("status") == "completed", res.get("error", "") or
                                     (f"{res.get('size','')} · {res.get('seconds','')}s · {res.get('ratio','')}"),
                                     link=res.get("url", "")))
    return JSONResponse(res)


async def video_studio_settings(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    lim = str(form.get("limit", "2")).strip()
    await run(db.set_setting, "vgen_on", "1" if form.get("on") == "1" else "0")
    await run(db.set_setting, "vgen_limit", str(min(100, int(lim))) if lim.isdigit() else "2")
    models = ", ".join(m.strip() for m in str(form.get("models", "")).replace("\n", ",").split(",") if m.strip())[:600]
    await run(db.set_setting, "vgen_models", models or video_ai.DEFAULT_MODELS)
    flash(request, "Video studio settings saved.")
    return redirect("/api-keys#video")


async def api_keys_page(request):
    if not authed(request):
        return redirect("/login")
    if request.method == "POST":
        form, resp = await guarded_post(request)
        if resp:
            return resp
        name = str(form.get("name", ""))
        if name not in apikeys.KEYS:
            return redirect("/api-keys")
        label = apikeys.KEYS[name]["label"]
        action = form.get("action", "save")
        if action == "clear":
            await run(apikeys.save, name, "")
            flash(request, f"{label} key removed from the dashboard.")
        elif action == "test":
            flash(request, f"{label}: " + await run(apikeys.test, name))
        else:
            value = str(form.get("key", "")).strip()
            if len(value) < 10:
                flash(request, f"That doesn't look like a {label} key. Paste the whole key.")
            else:
                await run(apikeys.save, name, value)
                result = await run(apikeys.test, name)
                flash(request, f"{label} key saved (ends in …{value[-4:]}). Test: {result}")
                if name == "elevenlabs":
                    voice_over._ELEVEN_CACHE.update({"voices": [], "at": 0.0})
        return redirect("/api-keys")
    return templates.TemplateResponse(request=request, name="api_keys.html", context={
        "keys": await run(apikeys.status), "vcfg": await run(video_ai.settings), "icfg": await run(image_ai.settings),
        "imodels": image_ai.MODELS, "genlog": (await run(genlog_list))[:100],
        "genlog_channel": await run(db.get_setting, "genlog_channel", ""),
        "genlog_last": await run(db.get_setting, "genlog_last", ""),
        "envkeys": await run(apikeys.env_status), "pcfg": await run(prompt_creator.settings), "pkeys": await run(prompt_creator.list_keys),
        "pc_ts": lambda s: prompt_creator.stamp(int(s), TZ) if s else "", "tz": TZ_LABEL,
        "pc_new_keys": request.session.pop("pc_new_keys", None), "csrf": csrf_token(request),
        "flash": request.session.pop("flash", None)})


async def member_account_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    username = str(form.get("username", "")).strip()
    on = form.get("active") == "1"
    if await run(db.set_web_user_active, username, on):
        _ACCESS_CACHE.pop(username, None)   # takes effect on their next click, not in a minute
        flash(request, f"{username} is enabled again." if on else
              f"{username} is disabled: they're logged out and can't log in, watch or get prompts until you enable them.")
    return redirect("/member-accounts")


async def prompt_cooldown_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    if form.get("action") == "reset":
        username = str(form.get("username", "")).strip()[:40]
        if username:
            await run(db.set_setting, f"pcd_reset:{username}", db.utcnow().isoformat())
            flash(request, f"Prompt cooldown reset for {username}.")
        return redirect("/prompts")
    unit = {"minutes": 60, "hours": 3600, "days": 86400, "months": 2592000}.get(str(form.get("unit")), 3600)
    raw = str(form.get("amount", "0")).strip()
    amount = int(raw) if raw.isdigit() else 0
    amount = min(amount, 24 * 3600 * 366 // unit)
    await run(db.set_setting, "prompt_cooldown_secs", str(amount * unit))
    await run(db.set_setting, "prompt_cooldown_unit", str(form.get("unit") or "hours"))
    flash(request, f"Prompt cooldown: members wait {amount} {form.get('unit')} between prompts." if amount
          else "Prompt cooldown off: members can get prompts any time.")
    return redirect("/member-accounts#cooldown-all" if form.get("back") == "/member-accounts" else "/prompts")


async def security_lock_device(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    jid = parse_int(form.get("id"))
    err = await run(security.lock_device_sync, jid or 0)
    if err:
        flash(request, err)
    else:
        flash(request, "Device locked. That phone or browser can't get a code again in this server, with any "
                       "Discord account or network. Deny or Ban this member too if you want them out.")
    return redirect("/security")


async def security_unlock_device(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    ok = await run(security.unlock_device_sync, gid, parse_int(form.get("idx")) or 0)
    flash(request, "Device unlocked. It can request access again." if ok else "That lock was already removed.")
    return redirect("/security#locked-devices")


async def security_dupe_block(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    on = form.get("on") == "1"
    await run(db.set_setting, f"vrf_dupe_block:{gid}", "1" if on else "0")
    flash(request, "Auto-block on: a new member using the same browser as another account in this server won't get a code. "
                   "Same device and same network are still flags only." if on else "Auto-block off: same-browser matches are flags only.")
    return redirect("/security")


async def security_strip_ids(request):
    """Remove leftover ID tags from nicknames without resetting anyone's ID or sending DMs."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if not discord_bot.bot.is_ready():
        flash(request, "The bot is offline. Try again once the dashboard shows Online.")
        return redirect("/security")
    for g in ([gid] if gid else list(await run(db.allowed_guild_ids))):
        asyncio.create_task(_reset_aftermath(int(g), [], "", everyone=True))
    flash(request, "Removing the ID from every nickname that still has one. No DMs are sent. Reload in a minute to see the count.")
    return redirect("/security")


templates.env.globals["now_ts"] = time.time
templates.env.globals["reset_nick_result"] = lambda gid: RESET_NICK_RESULT.get(int(gid or 0))


async def security_reset(request):
    """Reset all member records (ID numbers, names, prompt access) for one server back to the start."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    reason = str(form.get("reason", "")).strip()[:300]
    uids = await run(db.reset_registrations, gid or None)
    n = len(uids)
    note = ""
    if discord_bot.bot.is_ready():
        gids = [gid] if gid else list(await run(db.allowed_guild_ids))
        for g in gids:
            asyncio.create_task(_reset_aftermath(int(g), uids, reason, everyone=True))
        note = " Removing the ID from every nickname that still has one and DMing the members. Reload this page to see how many were renamed."
    else:
        note = " The bot is offline, so nicknames still show the ID. Press reset again once the bot is Online."
    flash(request, f"Reset done. Cleared {n} member ID(s). Everyone must redeem a new code, "                   f"and the next ID starts at ID0001.{note}")
    return redirect("/security")


# ---------- prompt panel (Prompts page): niche buttons in a channel the owner picks ----------
def prompt_panel_info() -> dict:
    """For the Prompts page: channels the bot can post in, and where the prompt panel is now."""
    out = panel_info()
    out["current"] = []
    b = discord_bot.bot
    if not b.is_ready():
        return out
    for gid in sorted(db.allowed_guild_ids()):
        g = b.get_guild(gid)
        ch = b.get_channel(int(db.get_setting(f"ppanel_ch:{gid}", "0") or 0)) if g is not None else None
        if ch is not None:
            out["current"].append({"server": g.name, "channel": ch.name, "id": str(ch.id)})
    return out


templates.env.globals["prompt_panel_info"] = prompt_panel_info


async def _prompt_panel_parts() -> list:
    return prompt_commands.prompt_panel_messages(await run(db.list_niches, True))


def _panel_ids(raw: str) -> tuple:
    """'channel|msg1,msg2' -> ('channel', ['msg1', 'msg2'])"""
    ch_id, _, ids = (raw or "").partition("|")
    return ch_id, [m for m in ids.split(",") if m.isdigit()]


async def _send_prompt_panel(ch) -> list:
    """Post the panel (one message per 25 buttons). Returns the message ids."""
    ids = []
    try:
        for content, e, v in await _prompt_panel_parts():
            ids.append(str((await ch.send(content=content, embed=e, view=v)).id))
    except Exception:
        for mid in ids:                                 # don't leave half a panel behind
            try:
                await (await ch.fetch_message(int(mid))).delete()
            except Exception:
                pass
        raise
    return ids


async def refresh_prompt_panel() -> None:
    """Discord prompt panels are retired; ensure no old panel remains."""
    for gid in await run(db.allowed_guild_ids):
        await _remove_prompt_panel(gid)


async def _remove_prompt_panel(gid: int) -> None:
    b = discord_bot.bot
    ch_id, ids = _panel_ids(await run(db.get_setting, f"ppanel_msg:{gid}", ""))
    ch = b.get_channel(int(ch_id)) if ch_id.isdigit() else None
    if ch is not None:
        for mid in ids:
            try:
                await (await ch.fetch_message(int(mid))).delete()
            except Exception:
                pass
    await run(db.set_setting, f"ppanel_msg:{gid}", "")
    await run(db.set_setting, f"ppanel_ch:{gid}", "")


# ---------- daily word (motivation + verse at 6 AM, 3 PM, 10 PM) ----------
def _dw_guild() -> int:
    """The server whose daily word settings to show: the one with a channel set, else the first server."""
    for gid in sorted(db.allowed_guild_ids()):
        if daily_word.channel_id(gid):
            return gid
    return _one_guild_id()


def _dw_slot_now() -> str:
    h = dt.datetime.now(daily_word.TZ).hour
    return "morning" if 4 <= h < 12 else "afternoon" if 12 <= h < 19 else "night"


async def daily_page(request):
    if not authed(request):
        return redirect("/login")
    info = await run(panel_info)
    gid = await run(_dw_guild)
    ch_id = await run(daily_word.channel_id, gid) if gid else 0
    b = discord_bot.bot
    ch = b.get_channel(ch_id) if ch_id and b.is_ready() else None
    return templates.TemplateResponse(request=request, name="daily.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None), "tz": TZ_LABEL,
        "servers": info["servers"], "current": ch.name if ch else "", "current_id": str(ch_id) if ch else "",
        "on": bool(gid) and await run(daily_word.is_on, gid), "lang": await run(daily_word.language),
        "pic": await run(daily_word.picture_on),
        "times": [s["label"] for s in daily_word.SLOTS.values()], "log": await run(daily_word.history)})


async def daily_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    b = discord_bot.bot
    cid = str(form.get("channel", "")).strip()
    ch = b.get_channel(int(cid)) if cid.isdigit() and b.is_ready() else None
    if ch is None or getattr(ch, "guild", None) is None or ch.guild.id not in await run(db.allowed_guild_ids):
        flash(request, "Pick a channel first.")
        return redirect("/daily")
    lang = str(form.get("lang", "both"))
    on = form.get("on") == "1"
    for other in await run(db.allowed_guild_ids):          # one channel at a time
        if other != ch.guild.id:
            await run(db.set_setting, f"dw_on:{other}", "0")
    await run(db.set_setting, f"dw_ch:{ch.guild.id}", str(ch.id))
    await run(db.set_setting, f"dw_on:{ch.guild.id}", "1" if on else "0")
    await run(db.set_setting, "dw_lang", lang if lang in daily_word.TRANSLATIONS else "both")
    await run(db.set_setting, "dw_pic", "1" if form.get("pic") == "1" else "0")
    times = ", ".join(s["label"] for s in daily_word.SLOTS.values())
    flash(request, f"Saved. The daily word posts in #{ch.name} every day at {times}." if on
          else "Saved. The daily word is off.")
    return redirect("/daily")


async def daily_send(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    if not discord_bot.bot.is_ready():
        flash(request, "The bot is not connected to Discord yet. Try again in a moment.")
        return redirect("/daily")
    problem = await daily_word.post(await run(_dw_guild), _dw_slot_now(), by_hand=True)
    flash(request, problem or ("Sent. Check the channel." + (" " + daily_word.STATE["last_error"] if daily_word.STATE["last_error"] else "")))
    return redirect("/daily")


async def prompts_panel_post(request):
    """Post (or move) the prompt panel to the chosen channel."""
    import discord
    form, resp = await guarded_post(request)
    if resp:
        return resp
    b = discord_bot.bot
    if not b.is_ready():
        flash(request, "The bot is not connected to Discord yet. Try again in a moment.")
        return redirect("/prompts")
    cid = str(form.get("channel", "")).strip()
    ch = b.get_channel(int(cid)) if cid.isdigit() else None
    if ch is None or getattr(ch, "guild", None) is None or ch.guild.id not in await run(db.allowed_guild_ids):
        flash(request, "Pick a channel first.")
        return redirect("/prompts")
    g = ch.guild
    await _remove_prompt_panel(g.id)
    try:
        ids = await _send_prompt_panel(ch)
    except (discord.Forbidden, discord.HTTPException):
        flash(request, f"The bot can't post in #{ch.name}. Give it Send Messages and Embed Links there.")
        return redirect("/prompts")
    await run(db.set_setting, f"ppanel_msg:{g.id}", f"{ch.id}|{','.join(ids)}")
    await run(db.set_setting, f"ppanel_ch:{g.id}", str(ch.id))
    flash(request, f"Prompt panel posted in #{ch.name}. Members tap a niche to get a prompt.")
    return redirect("/prompts")


async def prompts_panel_remove(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    for gid in await run(db.allowed_guild_ids):
        await _remove_prompt_panel(gid)
    flash(request, "Prompt panel removed.")
    return redirect("/prompts")


# ---------- lesson feedback (tutorials page) ----------
async def watch_feedback(request):
    """GET: this member's feedback for a lesson. POST (JSON): save it."""
    if not member_authed(request):
        return JSONResponse({"ok": False}, status_code=401)
    username = request.session.get("member")
    if await _member_access(username):
        return JSONResponse({"ok": False}, status_code=401)
    if request.method == "GET":
        vid = parse_int(request.query_params.get("vid"))
        f = await run(db.get_feedback, username, vid) if vid else None
        return JSONResponse({"ok": True, "rating": f.rating if f else 0, "comment": f.comment if f else ""},
                            headers={"Cache-Control": "no-store"})
    if not _same_site_json(request):
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    if _too_many("fb:" + username, limit=30):
        return JSONResponse({"ok": False, "msg": "Slow down a little and try again."}, status_code=429)
    body = await request.body()
    if len(body) > 4000:
        return JSONResponse({"ok": False, "msg": "That's too long."}, status_code=413)
    try:
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    vid = parse_int(data.get("vid"))
    v = next((x for x in await run(db.list_videos, True) if x.id == vid), None) if vid else None
    rating = data.get("rating")
    if v is None or rating not in (1, -1):
        return JSONResponse({"ok": False, "msg": "Pick Yes or Not really first."}, status_code=400)
    comment = data.get("comment")
    comment = " ".join(str(comment).split())[:500] if comment is not None else None
    await run(db.save_feedback, username, v.id, v.title, rating, comment)
    return JSONResponse({"ok": True, "msg": "Thanks! Your feedback was sent." if comment else "Thanks for rating this lesson."})


def lesson_feedback() -> dict:
    """For the Viewers page."""
    rows = db.list_feedback(60)
    return {"rows": [{"id": f.id, "user": f.username, "title": f.title, "rating": f.rating, "comment": f.comment,
                      "when": _ago(f.updated_at)} for f in rows],
            "counts": db.feedback_counts()}


templates.env.globals["lesson_feedback"] = lesson_feedback


# ---------- general feedback / concerns (website form + Discord panel) ----------
async def watch_feedback_send(request):
    """A member sends general feedback/concern from the tutorials page: saved + emailed to the owner."""
    if not member_authed(request):
        return JSONResponse({"ok": False}, status_code=401)
    username = request.session.get("member")
    if await _member_access(username):
        return JSONResponse({"ok": False}, status_code=401)
    if not _same_site_json(request):
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    if _too_many("sendfb:" + username, limit=6, window=300):
        return JSONResponse({"ok": False, "msg": "You've sent a few already. Try again in a few minutes."},
                            status_code=429)
    body = await request.body()
    if len(body) > 6000:
        return JSONResponse({"ok": False, "msg": "That's too long."}, status_code=413)
    try:
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    msg = " ".join(str(data.get("message", "")).split())[:2000]
    if len(msg) < 3:
        return JSONResponse({"ok": False, "msg": "Type your feedback first."}, status_code=400)
    category = str(data.get("category", "")).strip()[:40]
    contact = str(data.get("contact", "")).strip()[:254]
    discord_name = " ".join(str(data.get("discord_name", "")).split())[:100]
    if not contact or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", contact):
        return JSONResponse({"ok": False, "msg": "Enter a valid Gmail address."}, status_code=400)
    if not contact.lower().endswith("@gmail.com"):
        return JSONResponse({"ok": False, "msg": "Please use a Gmail address ending in @gmail.com."}, status_code=400)
    if not discord_name:
        return JSONResponse({"ok": False, "msg": "Enter your Discord name."}, status_code=400)
    try:
        who = f"{username} | Discord: {discord_name}"
        fid = await run(db.add_feedback, "web", who, msg, "", 0, category, contact, False)
        # Route website feedback to the owner-selected Logcat channel (per server).
        try:
            overview = await run(db.overview)
            log_channel_id = ""
            log_guild_name = "Website feedback"
            for srv in overview.get("servers", []):
                candidate = await run(db.get_setting, f"fbk_log_channel:{srv.guild_id}", "")
                if str(candidate).isdigit():
                    log_channel_id = str(candidate)
                    log_guild_name = srv.name or str(srv.guild_id)
                    break
            if log_channel_id and discord_bot.bot.is_ready():
                log_channel = discord_bot.bot.get_channel(int(log_channel_id))
                if log_channel is None:
                    log_channel = await discord_bot.bot.fetch_channel(int(log_channel_id))
                log_embed = discord.Embed(title="New Website Feedback", color=0x2747C7, timestamp=dt.datetime.now(dt.timezone.utc))
                log_embed.add_field(name="Member", value=f"{username} · Discord: {discord_name}", inline=False)
                log_embed.add_field(name="Server / Routing", value=log_guild_name, inline=False)
                log_embed.add_field(name="Category", value=category or "General", inline=True)
                log_embed.add_field(name="Contact", value=contact, inline=True)
                log_embed.add_field(name="Feedback", value=msg[:4000], inline=False)
                log_embed.set_footer(text=f"Feedback record #{fid} · $yndicate Logcat")
                await log_channel.send(embed=log_embed, allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception("Could not post website feedback to configured Logcat channel")
        subject = f"[Feedback] {category or 'General'} from {discord_name}"
        text = ("New feedback from the website\n\n"
                f"Website account: {username}\nDiscord name: {discord_name}\nCategory: {category or '(none)'}\nReply-to Gmail: {contact}\n\n{msg}")
        ok, _err = await mailer.send_feedback_email(subject, text)
        if ok and fid:
            await run(db.mark_feedback_emailed, fid, True)
    except Exception:  # noqa: BLE001
        log.exception("feedback submit failed")
        return JSONResponse({"ok": False, "msg": "Sorry, something went wrong saving your feedback. Please try again."},
                            status_code=500)
    return JSONResponse({"ok": True, "msg": "Thanks! Your feedback was sent to the team."})


async def feedback_page(request):
    if not authed(request):
        return redirect("/login")
    rows = await run(db.list_general_feedback, 150)
    data = await run(db.overview)
    servers = data["servers"]
    gid = parse_id(request.query_params.get("guild_id")) or (servers[0].guild_id if servers else 0)
    items = [{"id": f.id, "source": f.source, "who": f.who, "who_id": f.who_id,
              "category": f.category, "message": f.message, "contact": f.contact,
              "emailed": f.emailed, "when": _ago(f.created_at)} for f in rows]
    return templates.TemplateResponse(request=request, name="feedback.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "servers": servers, "gid": gid,
        "channel": await run(db.get_setting, f"fbk_channel:{gid}", "") if gid else "",
        "log_channel": await run(db.get_setting, f"fbk_log_channel:{gid}", "") if gid else "",
        "panel_posted": bool(await run(db.get_setting, f"fbk_panel_msg:{gid}", "")) if gid else False,
        "items": items, "email_to": mailer.FEEDBACK_TO, "email_provider": mailer.provider(),
        "nav_path": "/feedback",
    })


async def feedback_channel_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if gid:
        ch = str(form.get("channel", "")).strip()
        log_ch = str(form.get("log_channel", "")).strip()
        await run(db.set_setting, f"fbk_channel:{gid}", ch if ch.isdigit() else "")
        await run(db.set_setting, f"fbk_log_channel:{gid}", log_ch if log_ch.isdigit() else "")
        flash(request, "Feedback panel and Logcat channel settings saved.")
    return redirect(f"/feedback?guild_id={gid}" if gid else "/feedback")


async def _remove_feedback_panel(gid: int) -> None:
    raw = (await run(db.get_setting, f"fbk_panel_msg:{gid}", "")) if gid else ""
    if "|" in raw:
        ch_id, _, msg_id = raw.partition("|")
        try:
            ch = discord_bot.bot.get_channel(int(ch_id))
            if ch is not None:
                msg = await ch.fetch_message(int(msg_id))
                await msg.delete()
        except Exception:
            pass
    await run(db.set_setting, f"fbk_panel_msg:{gid}", "")


async def feedback_panel_post(request):
    import discord
    import feedback as fbmod
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    b = discord_bot.bot
    if not b.is_ready():
        flash(request, "The bot is not connected to Discord yet. Try again in a moment.")
        return redirect(f"/feedback?guild_id={gid}" if gid else "/feedback")
    cid = (await run(db.get_setting, f"fbk_channel:{gid}", "")) if gid else ""
    ch = b.get_channel(int(cid)) if cid.isdigit() else None
    if ch is None or getattr(ch, "guild", None) is None:
        flash(request, "Set a valid panel channel ID and Save first.")
        return redirect(f"/feedback?guild_id={gid}" if gid else "/feedback")
    await _remove_feedback_panel(gid)
    e, v = fbmod.panel_message()
    try:
        msg = await ch.send(embed=e, view=v)
    except (discord.Forbidden, discord.HTTPException):
        flash(request, f"The bot can't post in #{ch.name}. Give it Send Messages and Embed Links there.")
        return redirect(f"/feedback?guild_id={gid}")
    await run(db.set_setting, f"fbk_panel_msg:{gid}", f"{ch.id}|{msg.id}")
    flash(request, f"Feedback panel posted in #{ch.name}.")
    return redirect(f"/feedback?guild_id={gid}")


async def feedback_panel_remove(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if gid:
        await _remove_feedback_panel(gid)
        flash(request, "Feedback panel removed.")
    return redirect(f"/feedback?guild_id={gid}" if gid else "/feedback")


async def general_feedback_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    fid = parse_int(form.get("id"))
    if fid:
        await run(db.delete_general_feedback, fid)
        flash(request, "Feedback deleted.")
    gid = parse_id(form.get("guild_id")) or 0
    return redirect(f"/feedback?guild_id={gid}" if gid else "/feedback")


async def feedback_test(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    back = f"/feedback?guild_id={gid}" if gid else "/feedback"
    # 1) Test the database save path (write a throwaway row, then delete it).
    try:
        tfid = await run(db.add_feedback, "web", "SELF-TEST", "Self-test row - safe to ignore.",
                         "", 0, "Test", "", False)
        await run(db.delete_general_feedback, tfid)
    except Exception as e:  # noqa: BLE001
        flash(request, f"DATABASE error - feedback can't be saved: {type(e).__name__}: {str(e)[:220]}")
        return redirect(back)
    # 2) Test email delivery.
    if not mailer.provider():
        flash(request, "Database OK. But no email provider is set - add RESEND_API_KEY on Render and redeploy.")
        return redirect(back)
    try:
        ok, err = await mailer.send_feedback_email(
            "Test email from your feedback system",
            "This is a test from your $yndicate feedback system.\n\nIf you received this, email delivery works.")
    except Exception as e:  # noqa: BLE001
        ok, err = False, f"{type(e).__name__}: {str(e)[:200]}"
    if ok:
        flash(request, f"Database OK. Test email sent to {mailer.FEEDBACK_TO}. Check your inbox AND "
                       "Spam/Promotions - if it's in Spam, open it and tap 'Not spam'.")
    else:
        flash(request, f"Database OK. But email FAILED. Exact error: {err}")
    return redirect(back)
templates.env.globals["feedback_counts"] = db.feedback_counts


# ---------- device resets (Discord request panel -> dashboard -> code redeem) ----------
async def device_resets_page(request):
    if not authed(request):
        return redirect("/login")
    data = await run(db.overview)
    servers = data["servers"]
    gid = parse_id(request.query_params.get("guild_id")) or (servers[0].guild_id if servers else 0)
    rows = await run(db.list_device_reset_requests, 150)
    # Keep completed requests in the database for audit/logcat history,
    # but show only active requests in this dashboard section.
    rows = [r for r in rows if (r.status or "").lower() != "done"]
    items = []
    for r in rows:
        username = await run(db.resolve_web_user_for_discord, r.discord_id, r.discord_name) or r.username
        locked = await run(db.device_locked, username) if username else False
        reset_at = await run(db.device_last_reset_at, username) if username else None
        items.append({"id": r.id, "discord_id": r.discord_id, "discord_name": r.discord_name,
                      "username": username, "reason": r.reason, "status": r.status, "locked": locked,
                      "when": _ago(r.created_at), "requested_at": r.created_at, "reset_at": reset_at})
    return templates.TemplateResponse(request=request, name="device_resets.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "servers": servers, "gid": gid,
        "channel": await run(db.get_setting, f"dvr_channel:{gid}", "") if gid else "",
        "panel_posted": bool(await run(db.get_setting, f"dvr_panel_msg:{gid}", "")) if gid else False,
        "items": items, "nav_path": "/device-resets",
    })


def _dvr_back(gid: int) -> str:
    return f"/device-resets?guild_id={gid}" if gid else "/device-resets"


async def device_reset_now(request):
    import discord
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    back = _dvr_back(gid)
    uid = parse_id(form.get("discord_id")) or 0
    rid = parse_int(form.get("id"))
    req = await run(db.get_device_reset_request, rid) if rid else None
    if req and req.status == "done":
        flash(request, "This request is already DONE. Reset actions are permanently disabled.")
        return redirect(back)
    if not uid and rid:
        uid = req.discord_id if req else 0
    if not uid:
        flash(request, "Enter a valid Discord User ID.")
        return redirect(back)
    if gid and uid not in discord_bot.OWNER_IDS and not await run(db.is_registered_approved, gid, uid):
        flash(request, "That member doesn't have website prompt access, so they can't be reset here.")
        return redirect(back)
    dname = (req.discord_name if req else "") or ""
    if not dname:
        b0 = discord_bot.bot
        if b0.is_ready():
            try:
                uu = b0.get_user(uid) or await b0.fetch_user(uid)
                dname = str(uu) if uu else ""
            except Exception:  # noqa: BLE001
                dname = ""
    username = await run(db.resolve_web_user_for_discord, uid, dname)
    if not username:
        flash(request, "No website account is linked to that Discord ID. Use 'Link website account to Discord' below.")
        return redirect(back)
    # Admin resets from the dashboard are unlimited: no 17-hour cooldown here.
    # (Members who redeem a reset code themselves in Discord still wait 17 hours.)
    reason = req.reason if req and req.reason else "Admin-initiated reset without a member request"
    await run(db.admin_device_reset, username)
    await run(db.mark_device_requests_done, uid)
    await run(db.add_device_log, "web", "", "", "device_reset",
              f"STATUS: DONE | CODE: NOT REQUIRED (admin reset) | Admin reset device lock for {username} "
              f"(Discord ID {uid}) | ADMIN RESET: NO COOLDOWN | MEMBER REASON: {reason}",
              "device-resets", request.headers.get("user-agent", ""), _client_ip(request))
    note = ""
    b = discord_bot.bot
    if b.is_ready():
        try:
            u = b.get_user(uid) or await b.fetch_user(uid)
            e = discord.Embed(title="Device reset", color=0x2E7D32,
                              description="Your device lock was reset by the admin. You can now log in on a new device.")
            e.set_author(name="$yndicate Device Reset")
            await u.send(embed=e)
        except (discord.Forbidden, discord.HTTPException, discord.NotFound):
            note = " (couldn't DM them)"
    flash(request, f"Reset the device for {username}." + note)
    return redirect(back)


async def device_reset_send_code(request):
    import discord
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    back = _dvr_back(gid)
    uid = parse_id(form.get("discord_id")) or 0
    rid = parse_int(form.get("id"))
    req = await run(db.get_device_reset_request, rid) if rid else None
    if not uid and rid:
        uid = req.discord_id if req else 0
    if not uid:
        flash(request, "Enter a valid Discord User ID.")
        return redirect(back)
    if gid and uid not in discord_bot.OWNER_IDS and not await run(db.is_registered_approved, gid, uid):
        flash(request, "That member doesn't have website prompt access, so no reset code was sent.")
        return redirect(back)
    username = await run(db.resolve_web_user_for_discord, uid, (req.discord_name if req else ""))
    if not username:
        flash(request, "No website account is linked to that Discord ID. Link the account first.")
        return redirect(back)
    b = discord_bot.bot
    if not b.is_ready():
        flash(request, "The bot isn't connected to Discord yet. Try again in a moment.")
        return redirect(back)
    code = await run(devreset.create_admin_reset_code_sync, gid, uid)
    try:
        u = b.get_user(uid) or await b.fetch_user(uid)
        e = discord.Embed(title="Your device-reset code", color=0x2747C7,
                          description=f"**{code}**\n\nGo to the **Device Reset** panel, tap **Redeem reset code**, "
                                      "and enter this. It expires in 15 minutes, works once, and is an owner-issued unlimited reset (bypasses the 17-hour cooldown).")
        e.set_author(name="$yndicate Device Reset")
        await u.send(embed=e)
    except discord.Forbidden:
        flash(request, "Couldn't DM that member. Ask them to allow server DMs, then try again.")
        return redirect(back)
    except (discord.HTTPException, discord.NotFound):
        flash(request, "Discord couldn't deliver the DM. Please try again.")
        return redirect(back)
    if rid:
        await run(db.set_device_reset_request_status, rid, "code_sent")
    flash(request, "Owner-issued unlimited reset code sent by DM. It expires in 15 minutes, works once, and bypasses the member cooldown.")
    return redirect(back)


async def device_reset_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    rid = parse_int(form.get("id"))
    if rid:
        req = await run(db.get_device_reset_request, rid)
        if req and req.status == "done":
            flash(request, "This request is DONE and cannot be deleted.")
            return redirect(_dvr_back(gid))
        await run(db.delete_device_reset_request, rid)
        flash(request, "Request removed.")
    return redirect(_dvr_back(gid))


async def device_reset_link_account(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    username = str(form.get("username", "")).strip()
    discord_id = parse_id(form.get("discord_id")) or 0
    if not username or not discord_id:
        flash(request, "Enter both the exact website username and Discord User ID.")
        return redirect(_dvr_back(gid))
    discord_name = ""
    b = discord_bot.bot
    if b.is_ready():
        try:
            member = b.get_user(discord_id) or await b.fetch_user(discord_id)
            discord_name = str(member)
        except Exception:
            pass
    result = await run(db.link_web_user_discord, username, discord_id, discord_name)
    messages = {
        "linked": f"Linked '{username}' to Discord ID {discord_id}. Existing open reset request updated.",
        "no_user": f"Website username '{username}' was not found. Check the spelling.",
        "discord_in_use": "That Discord ID is already linked to another website account. No changes were made.",
        "invalid": "Enter a valid website username and Discord User ID.",
    }
    flash(request, messages.get(result, "Could not link the account."))
    return redirect(_dvr_back(gid))


async def device_reset_channel_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if gid:
        ch = str(form.get("channel", "")).strip()
        await run(db.set_setting, f"dvr_channel:{gid}", ch if ch.isdigit() else "")
        flash(request, "Device-reset panel settings saved.")
    return redirect(_dvr_back(gid))


async def _remove_dvr_panel(gid: int) -> None:
    raw = (await run(db.get_setting, f"dvr_panel_msg:{gid}", "")) if gid else ""
    if "|" in raw:
        ch_id, _, msg_id = raw.partition("|")
        try:
            ch = discord_bot.bot.get_channel(int(ch_id))
            if ch is not None:
                m = await ch.fetch_message(int(msg_id))
                await m.delete()
        except Exception:  # noqa: BLE001
            pass
    await run(db.set_setting, f"dvr_panel_msg:{gid}", "")


async def device_reset_panel_post(request):
    import discord
    import devreset as dvmod
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    b = discord_bot.bot
    if not b.is_ready():
        flash(request, "The bot isn't connected to Discord yet. Try again in a moment.")
        return redirect(_dvr_back(gid))
    cid = (await run(db.get_setting, f"dvr_channel:{gid}", "")) if gid else ""
    ch = b.get_channel(int(cid)) if cid.isdigit() else None
    if ch is None or getattr(ch, "guild", None) is None:
        flash(request, "Set a valid panel channel ID and Save first.")
        return redirect(_dvr_back(gid))
    await _remove_dvr_panel(gid)
    e, v = dvmod.panel_message()
    try:
        msg = await ch.send(embed=e, view=v)
    except (discord.Forbidden, discord.HTTPException):
        flash(request, f"The bot can't post in #{ch.name}. Give it Send Messages and Embed Links there.")
        return redirect(_dvr_back(gid))
    await run(db.set_setting, f"dvr_panel_msg:{gid}", f"{ch.id}|{msg.id}")
    flash(request, f"Device-reset panel posted in #{ch.name}.")
    return redirect(_dvr_back(gid))


async def device_reset_panel_remove(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    gid = parse_id(form.get("guild_id")) or 0
    if gid:
        await _remove_dvr_panel(gid)
        flash(request, "Device-reset panel removed.")
    return redirect(_dvr_back(gid))


async def feedback_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    fid = parse_int(form.get("id"))
    if fid:
        await run(db.delete_feedback, fid)
    return redirect("/viewers")


# ---------- image generator for members (Pollinations, on the tutorials page) ----------
# Needs POLLINATIONS_KEY (a secret sk_ key from enter.pollinations.ai) in the environment.
# Images made with a key have no Pollinations logo.
IMG_MODELS = [("zimage", "Z-Image Turbo: sharp, realistic (recommended)"), ("flux", "Flux: fastest, uses the fewest credits"),
              ("klein", "FLUX.2 Klein: good detail"), ("gptimage", "GPT Image: best with text, uses more credits")]
_IMG_SIZES = {"9:16": [(1088, 1920), (768, 1344)], "16:9": [(1920, 1088), (1344, 768)]}   # what we ask for
_IMG_FINAL = {"9:16": (1080, 1920), "16:9": (1920, 1080)}                                 # what members get
_IMG_SAFE = "sexual"          # block adult content only; drama scenes (fights, crying) are fine
_IMG_BUSY: set = set()
_IMG_SEM = asyncio.Semaphore(3)


def _img_key() -> str:
    return apikeys.env("POLLINATIONS_KEY") or apikeys.env("POLLINATIONS_TOKEN")


IMG_PROVIDERS = [("monid", "Each member's own Monid key: ChatGPT pictures (they pay)"),
                 ("pollinations", "Your Pollinations key (you pay)")]
IMG_PICS = [p for p in autoedit.PICS if p[0] in autoedit.GPT]          # ChatGPT (GPT Image) models on Monid


def _img_cfg() -> dict:
    model = db.get_setting("img_model", "zimage") or "zimage"
    try:
        limit = max(1, min(500, int(db.get_setting("img_limit", "15") or 15)))
    except ValueError:
        limit = 15
    provider = db.get_setting("img_provider", "monid") or "monid"
    pic = db.get_setting("img_pic", "gpt-image-2") or "gpt-image-2"
    return {"on": db.get_setting("img_on", "1") != "0", "model": model, "limit": limit, "key": bool(_img_key()),
            "provider": provider if provider in dict(IMG_PROVIDERS) else "monid",
            "pic": pic if pic in autoedit.GPT else "gpt-image-2"}


def imagine_member(username: str) -> dict:
    """For the tutorials page: show the Create images tab? How many left today?"""
    c = _img_cfg()
    used = db.image_gens_since(username, 24) if username else 0
    monid = c["provider"] == "monid"
    return {"show": c["on"] and (monid or c["key"]), "limit": c["limit"], "left": max(0, c["limit"] - used),
            "monid": monid}


def imagine_admin() -> dict:
    """For the Videos page."""
    c = _img_cfg()
    err, _, when = db.get_setting("img_err", "").partition("|")
    try:
        err_when = _ago(dt.datetime.fromtimestamp(float(when), dt.timezone.utc).replace(tzinfo=None)) if err else ""
    except ValueError:
        err_when = ""
    rows = [{"user": g.username, "prompt": g.prompt, "ratio": g.ratio, "ok": g.ok, "when": _ago(g.created_at)}
            for g in db.recent_image_gens(15)]
    return {**c, "models": IMG_MODELS, "providers": IMG_PROVIDERS, "pics": IMG_PICS, "stats": db.image_gen_stats(),
            "rows": rows, "err": err, "err_when": err_when}


templates.env.globals["imagine_member"] = imagine_member
templates.env.globals["imagine_admin"] = imagine_admin
templates.env.globals["autoedit_member"] = autoedit.member_info


# ---------- AI chat (ChatGPT-style) ----------
_CHAT_SYS_DEFAULT = "You are a helpful, friendly assistant. Answer clearly and concisely."


def _chat_cfg() -> dict:
    return {"on": db.get_setting("chat_on", "0") == "1",
            "model": (db.get_setting("chat_model", "") or "").strip(),
            "system": (db.get_setting("chat_system", "") or "").strip() or _CHAT_SYS_DEFAULT}


def chat_admin() -> dict:
    c = _chat_cfg()
    return {"on": c["on"], "model": c["model"],
            "system": "" if c["system"] == _CHAT_SYS_DEFAULT else c["system"]}


def chat_ready() -> bool:
    c = _chat_cfg()
    return bool(c["on"] and c["model"])


templates.env.globals["chat_admin"] = chat_admin
templates.env.globals["chat_ready"] = chat_ready


class _ChatError(Exception):
    pass


def _chat_why(status: int, text: str) -> str:
    low = (text or "").lower()
    if status in (401, 403) or "api key" in low or "unauthor" in low or "invalid key" in low:
        return "Your Monid key was not accepted. Check it in Create images."
    if status == 402 or "balance" in low or "insufficient" in low or "credit" in low:
        return "Your Monid balance ran out. Top up at monid.ai, then try again."
    if status == 404 or "model" in low and ("not found" in low or "unknown" in low or "does not exist" in low):
        return "That chat model isn't available on Monid. Ask the owner to set a different model."
    if status == 429 or "rate" in low:
        return "Monid is busy right now. Wait a moment and try again."
    return f"Chat failed ({status}). Try again."


async def _monid_chat(key: str, model: str, messages: list, system: str):
    """Yield assistant text pieces from Monid's OpenAI-compatible chat completions (streamed)."""
    import aiohttp
    msgs = ([{"role": "system", "content": system}] if system else []) + messages
    body = {"model": model, "messages": msgs, "stream": True, "temperature": 0.7}
    url = autoedit._monid_base() + "/v1/chat/completions"
    timeout = aiohttp.ClientTimeout(total=200, sock_read=90)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.post(url, json=body, headers={"Authorization": f"Bearer {key}",
                                                   "Accept": "text/event-stream"}) as r:
            if r.status != 200:
                raise _ChatError(_chat_why(r.status, (await r.text())[:400]))
            while True:
                raw = await r.content.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    obj = json.loads(payload)
                    delta = obj["choices"][0]["delta"].get("content")
                except (ValueError, KeyError, IndexError, TypeError):
                    continue
                if delta:
                    yield delta


async def watch_chat(request):
    """POST JSON {key, messages:[{role,content}...]}: stream a ChatGPT-style reply using the member's Monid key."""
    if not member_authed(request):
        return JSONResponse({"ok": False}, status_code=401)
    username = request.session.get("member")
    await _record_member_activity(request, username, "prompt_chat", "/watch/chat",
                                  "Member submitted an AI chat request")
    check = globals().get("_member_access")
    if check and await check(username):
        return JSONResponse({"ok": False}, status_code=401)
    if not _same_site_json(request):
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    cfg = await run(_chat_cfg)
    if not (cfg["on"] and cfg["model"]):
        return JSONResponse({"ok": False, "msg": "Chat isn't set up yet. Ask the owner to turn it on."}, status_code=503)
    body = await request.body()
    try:
        data = json.loads(body) if len(body) < 300_000 else None
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    key = str(data.get("key", "")).strip()
    if not autoedit.good_key(key):
        return JSONResponse({"ok": False, "msg": "Put your Monid key in the box at the top of Create images first."},
                            status_code=400)
    raw_msgs = data.get("messages")
    if not isinstance(raw_msgs, list):
        return JSONResponse({"ok": False, "msg": "Say something first."}, status_code=400)
    msgs = []
    for m in raw_msgs[-24:]:
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str):
            c = m["content"].strip()[:8000]
            if c:
                msgs.append({"role": m["role"], "content": c})
    if not msgs or msgs[-1]["role"] != "user":
        return JSONResponse({"ok": False, "msg": "Say something first."}, status_code=400)
    if _too_many("chat:" + username, limit=20, window=120):
        return JSONResponse({"ok": False, "msg": "That's a lot of messages. Wait a moment and try again."},
                            status_code=429)
    from starlette.responses import StreamingResponse

    async def gen():
        try:
            async for piece in _monid_chat(key, cfg["model"], msgs, cfg["system"]):
                yield piece.encode("utf-8")
        except _ChatError as e:
            yield ("\u26a0\ufe0f " + str(e)).encode("utf-8")
        except Exception:                        # noqa: BLE001
            log.exception("chat stream failed")
            yield "\u26a0\ufe0f Something went wrong. Try again.".encode("utf-8")

    return StreamingResponse(gen(), media_type="text/plain; charset=utf-8",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


async def chat_settings_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    await run(db.set_setting, "chat_on", "1" if form.get("on") else "0")
    await run(db.set_setting, "chat_model", str(form.get("model", "")).strip()[:80])
    sysp = str(form.get("system", "")).strip()[:2000]
    await run(db.set_setting, "chat_system", sysp)
    model = str(form.get("model", "")).strip()
    flash(request, "AI chat saved." if (not form.get("on") or model) else
          "Saved, but add a chat model so members can use it.")
    return redirect("/videos")


def _img_finish(data: bytes, ratio: str) -> tuple:
    """Keep ChatGPT's own picture as-is (no cropping, like chatgpt.com) -- just check it and re-encode sharp.
    Caps the longest side so files stay reasonable. Returns (jpeg bytes, "", (w, h)) or (None, "bad"|"blank", (0, 0))."""
    try:
        from PIL import Image, ImageStat
        with Image.open(io.BytesIO(data)) as src:
            src.load()
            im = src.convert("RGB")
    except Exception:
        return None, "bad", (0, 0)
    if ImageStat.Stat(im.convert("L").resize((96, 168))).stddev[0] < 1.5:
        return None, "blank", (0, 0)   # one flat color (all black, all gray...): a blocked or failed image
    cap = 2048
    if max(im.size) > cap:
        im.thumbnail((cap, cap), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=94, subsampling=0, optimize=True)
    return buf.getvalue(), "", im.size


async def _img_problem(msg: str) -> None:
    """Remember the last problem so the owner sees it on the Videos page."""
    log.warning("Image generator: %s", msg)
    await run(db.set_setting, "img_err", f"{msg[:300]}|{time.time():.0f}")


async def _pollinations(prompt: str, w: int, h: int, model: str, seed: int) -> tuple:
    """(status, content_type, bytes or error text, extra info). status 0 = could not reach / timed out."""
    import aiohttp
    from urllib.parse import quote
    base = os.getenv("POLLINATIONS_URL", "https://gen.pollinations.ai").rstrip("/")
    params = {"model": model, "width": str(w), "height": str(h), "seed": str(seed), "safe": _IMG_SAFE}
    if model.startswith("gptimage"):
        params["quality"] = "high"
    timeout = aiohttp.ClientTimeout(total=float(os.getenv("POLLINATIONS_TIMEOUT", "150")))
    try:
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(f"{base}/image/{quote(prompt, safe='')}", params=params,
                             headers={"Authorization": f"Bearer {_img_key()}", "Accept": "image/*"}) as r:
                ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
                info = ", ".join(f"{k}: {v[:60]}" for k, v in r.headers.items()
                                 if k.lower().startswith("x-") and "cookie" not in k.lower())[:240]
                data, cap = b"", 20 * 1024 * 1024
                async for chunk in r.content.iter_chunked(256 * 1024):   # read the WHOLE picture, not just the first part
                    data += chunk
                    if len(data) > cap:
                        break
                if r.status == 200 and ctype.startswith("image/"):
                    return 200, ctype, data, info
                return r.status, ctype, data[:600].decode("utf-8", "replace"), info
    except asyncio.TimeoutError:
        return 0, "", "timeout", ""
    except aiohttp.ClientError as e:
        return 0, "", f"could not reach Pollinations ({type(e).__name__})", ""


async def watch_imagine_key(request):
    """POST JSON {key}: check a member's Monid key for Create images and show the balance. Not saved on the server."""
    if not member_authed(request):
        return JSONResponse({"ok": False}, status_code=401)
    username = request.session.get("member")
    check = globals().get("_member_access")
    if check and await check(username):
        return JSONResponse({"ok": False}, status_code=401)
    if not _same_site_json(request):
        return JSONResponse({"ok": False}, status_code=400)
    try:
        key = str(json.loads(await request.body()).get("key", "")).strip()
    except (ValueError, AttributeError):
        return JSONResponse({"ok": False}, status_code=400)
    if not autoedit.good_key(key):
        return JSONResponse({"ok": False, "msg": "That doesn't look like a Monid key. Copy it again from monid.ai."})
    if _too_many("imgkey:" + username, limit=12, window=600):
        return JSONResponse({"ok": False, "msg": "Too many tries. Wait a few minutes."}, status_code=429)
    return JSONResponse(await autoedit.monid_check(key))


async def _imagine_monid(request, key: str, prompt: str, ratio: str, model: str, ref: bytes | None) -> tuple:
    """One ChatGPT picture from the member's Monid key. (status, bytes or message): 200 = picture."""
    name = None
    try:
        refs = None
        if ref:
            name = await run(autoedit.pub_put, ref)
            refs = [f"{autoedit.public_base(request)}/watch/pub/{name}"]
        out = await autoedit.gpt_picture(key, prompt, ratio, model, refs, "making your image")
        return 200, out
    except autoedit.MemberStop as e:
        return 402, str(e).replace("press Make it again", "try again").replace("Press Make it again", "Try again")
    except autoedit.ProviderError as e:
        return 400, f"ChatGPT couldn't make this image: {e.detail[:220].rstrip('.')}."
    except autoedit.Stop as e:
        await _img_problem(f"Monid: {e}")
        return 502, str(e)
    finally:
        if name:
            await run(autoedit.pub_drop, name)


async def watch_imagine(request):
    """POST JSON {prompt, ratio[, key, image]}: make one image for a logged-in member. Returns the image itself."""
    if not member_authed(request):
        return JSONResponse({"ok": False}, status_code=401)
    username = request.session.get("member")
    await _record_member_activity(request, username, "prompt_generate", "/watch/imagine",
                                  "Member submitted an image-generation request")
    check = globals().get("_member_access")
    if check and await check(username):
        return JSONResponse({"ok": False}, status_code=401)
    if not _same_site_json(request):
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    cfg = await run(_img_cfg)
    monid = cfg["provider"] == "monid"
    if not (cfg["on"] and (monid or cfg["key"])):
        return JSONResponse({"ok": False, "msg": "The image generator is turned off right now."}, status_code=503)
    body = await request.body()
    try:
        data = json.loads(body) if len(body) < (16_000_000 if monid else 12000) else None
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({"ok": False, "msg": "That picture is too big. Use one under 10 MB." if monid else
                             "Bad request."}, status_code=400)
    key, ref = str(data.get("key", "")).strip(), None
    if monid:
        if not autoedit.good_key(key):
            return JSONResponse({"ok": False, "msg": "Put your Monid key in the box at the top first."}, status_code=400)
        if data.get("image"):
            raw = autoedit.picture_bytes(data.get("image"))
            if not raw or len(raw) > 15 * 1024 * 1024:
                return JSONResponse({"ok": False, "msg": "That picture couldn't be read. Use a JPG or PNG under 10 MB."},
                                    status_code=400)
            try:
                ref = await run(autoedit.prep_picture, raw, "keep")
            except autoedit.Stop as e:
                return JSONResponse({"ok": False, "msg": str(e)}, status_code=400)
    prompt = " ".join("".join(ch for ch in str(data.get("prompt", "")) if ch.isprintable() or ch == " ").split())[:2000]
    ratio = data.get("ratio") if data.get("ratio") in _IMG_SIZES else "9:16"
    if len(prompt) < 3:
        return JSONResponse({"ok": False, "msg": "Describe the image you want first."}, status_code=400)
    if username in _IMG_BUSY:
        return JSONResponse({"ok": False, "msg": "Your last image is still being made. Wait for it to finish."}, status_code=429)
    if _too_many("img:" + username, limit=8, window=120):
        return JSONResponse({"ok": False, "msg": "That's a lot of images at once. Wait a minute and try again."}, status_code=429)
    used = await run(db.image_gens_since, username, 24)
    if used >= cfg["limit"]:
        return JSONResponse({"ok": False, "msg": f"You've made {cfg['limit']} images today, the most allowed. "
                                                 "Come back tomorrow for more.", "left": 0}, status_code=429)
    if monid:
        _IMG_BUSY.add(username)
        try:
            async with _IMG_SEM:
                status, out = await _imagine_monid(request, key, prompt, ratio, cfg["pic"], ref)
        finally:
            _IMG_BUSY.discard(username)
        final, why, fsize = (await run(_img_finish, out, ratio)) if status == 200 else (None, "bad", (0, 0))
        await run(db.log_image_gen, username, prompt, ratio, "monid:" + cfg["pic"], final is not None)
        if final is not None:
            fw, fh = fsize
            return Response(content=final, media_type="image/jpeg", headers={
                "Cache-Control": "no-store", "X-Seed": str(secrets.randbelow(900000) + 100000), "X-Size": f"{fw}x{fh}",
                "X-Left": str(max(0, cfg["limit"] - used - 1))})
        msg = out if status != 200 else ("The image came back blank, so it wasn't counted. Try describing it differently."
                                         if why == "blank" else "ChatGPT sent something that isn't a picture. Try again.")
        return JSONResponse({"ok": False, "msg": msg}, status_code=502)
    _IMG_BUSY.add(username)
    try:
        async with _IMG_SEM:
            seed = secrets.randbelow(2_000_000_000) + 1
            sizes = _IMG_SIZES[ratio]
            for i, (w, h) in enumerate(sizes):
                status, ctype, out, info = await _pollinations(prompt, w, h, cfg["model"], seed)
                low = str(out).lower() if status != 200 else ""
                if status == 400 and i + 1 < len(sizes) and any(
                        k in low for k in ("size", "width", "height", "dimension", "resolution", "pixel")):
                    continue                      # this model can't do HD: try the standard size
                break
    finally:
        _IMG_BUSY.discard(username)
    final, why, fsize = None, "bad", (0, 0)
    if status == 200 and isinstance(out, (bytes, bytearray)) and len(out) <= 20 * 1024 * 1024:
        final, why, fsize = await run(_img_finish, bytes(out), ratio)
    ok = final is not None
    await run(db.log_image_gen, username, prompt, ratio, cfg["model"], ok)
    if ok:
        if await run(db.get_setting, "img_err", ""):
            await run(db.set_setting, "img_err", "")
        fw, fh = fsize
        return Response(content=final, media_type="image/jpeg", headers={
            "Cache-Control": "no-store", "X-Seed": str(seed), "X-Size": f"{fw}x{fh}",
            "X-Left": str(max(0, cfg["limit"] - used - 1))})
    if status == 200 and why == "blank":
        await _img_problem(f"Pollinations sent back a blank image (model {cfg['model']}, {w}x{h}). {info}".strip())
        msg = ("The image came back blank, so it wasn't counted. This can happen when the prompt asks to copy "
               "a real person's face or photo. Describe the people instead, then try again.")
    elif status == 200:
        await _img_problem(f"Pollinations sent something that isn't a picture ({ctype or 'unknown type'}).")
        msg = "The image service had a problem. Try again in a moment."
    elif status in (401, 403):
        await _img_problem(f"Pollinations refused the key (HTTP {status}). Check POLLINATIONS_KEY on Render.")
        msg = "The image generator isn't working right now. The owner has been told."
    elif status == 402:
        await _img_problem("Out of Pollinations credits (pollen). They refill on Pollinations' schedule, or top up at enter.pollinations.ai.")
        msg = "The image generator is out of credits for now. Try again later."
    elif status in (429, 503):
        msg = "The image service is busy. Try again in a minute."
    elif status == 400:
        msg = "That prompt couldn't be made into an image. Try describing it differently."
    elif status == 0 and out == "timeout":
        msg = "That took too long. Try again."
    else:
        await _img_problem(f"Pollinations error (HTTP {status}): {str(out)[:160]}")
        msg = "The image service had a problem. Try again in a moment."
    return JSONResponse({"ok": False, "msg": msg}, status_code=502)


async def imagine_settings_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    model = str(form.get("model", "zimage"))
    if model not in dict(IMG_MODELS):
        model = "zimage"
    limit = parse_int(form.get("limit")) or 15
    provider, pic = str(form.get("provider", "monid")), str(form.get("pic", "gpt-image-2"))
    await run(db.set_setting, "img_on", "1" if form.get("on") else "0")
    await run(db.set_setting, "img_model", model)
    await run(db.set_setting, "img_limit", str(max(1, min(500, limit))))
    await run(db.set_setting, "img_provider", provider if provider in dict(IMG_PROVIDERS) else "monid")
    await run(db.set_setting, "img_pic", pic if pic in autoedit.GPT else "gpt-image-2")
    flash(request, "Image generator saved." if (_img_key() or provider == "monid") else
          "Saved. Add POLLINATIONS_KEY on Render so members can use it.")
    return redirect("/videos#imagine")


async def member_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    mid = parse_int(form.get("id"))
    if mid:
        member = await run(db.get_web_user_by_id, mid)
        dm_ok = await _notify_member_action(
            int(member.discord_user_id or 0) if member else 0,
            "Lesson account removed",
            "An admin has removed your lesson account. If you believe this was a mistake, please contact the server administrators."
        )
        await run(db.delete_web_user, mid)
        _ACCESS_CACHE.clear()
        note = "Member account removed."
        if not dm_ok:
            note += " Discord DM was not sent (the bot may be offline or the member's DMs may be closed)."
        flash(request, note)
    return redirect("/member-accounts")




# Whop Content Rewards campaign monitor (public listing feed; no account credentials required).
WHOP_CAMPAIGN_FEED = os.getenv("WHOP_CAMPAIGN_FEED_URL", "https://whop-scraper.omkar.cloud/whop/campaigns/list?sort=newest&page=1").strip()



async def whop_rules_auto_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    channel = str(form.get("rules_channel_id", "")).strip()
    if not (channel.isdigit() and 15 <= len(channel) <= 20):
        flash(request, "Enter a valid Discord channel ID for the rules announcement.")
        return redirect("/whop-campaigns")
    try:
        interval = int(str(form.get("rules_interval_hours", "24")).strip())
        if not 1 <= interval <= 24:
            raise ValueError
    except ValueError:
        flash(request, "Rules announcement interval must be between 1 and 24 hours.")
        return redirect("/whop-campaigns")
    message = str(form.get("rules_message", "")).strip()
    if not message or len(message) > 4000:
        flash(request, "Rules message is required and must be 4000 characters or fewer.")
        return redirect("/whop-campaigns")
    await run(db.set_setting, "whop_rules_auto_channel", channel)
    await run(db.set_setting, "whop_rules_auto_interval_hours", str(interval))
    await run(db.set_setting, "whop_rules_auto_message", message)
    await run(db.set_setting, "whop_rules_auto_enabled", "1" if form.get("rules_auto_enabled") == "1" else "0")
    await run(db.set_setting, "whop_rules_auto_next_at", str(time.time() + interval * 3600))
    flash(request, "Rules auto-announcement settings saved.")
    return redirect("/whop-campaigns")


async def _whop_rules_auto_poster():
    while True:
        try:
            enabled = await run(db.get_setting, "whop_rules_auto_enabled", "0") == "1"
            if enabled and discord_bot.bot.is_ready():
                channel_id = str(await run(db.get_setting, "whop_rules_auto_channel", "") or "")
                interval = max(1, min(24, int(await run(db.get_setting, "whop_rules_auto_interval_hours", "24") or "24")))
                next_at = float(await run(db.get_setting, "whop_rules_auto_next_at", "0") or "0")
                now = time.time()
                if channel_id.isdigit() and now >= next_at:
                    channel = discord_bot.bot.get_channel(int(channel_id))
                    if channel is None:
                        try: channel = await discord_bot.bot.fetch_channel(int(channel_id))
                        except Exception: channel = None
                    if channel is not None and hasattr(channel, "send"):
                        body = str(await run(db.get_setting, "whop_rules_auto_message", "") or "").strip()
                        # Admin textarea may store escaped newline sequences; convert them
                        # before sending so Discord displays separate lines, not literal \n.
                        body = body.replace('\\r\\n', '\n').replace('\\n', '\n').replace('\\r', '\n').replace('\r\n', '\n').replace('\r', '\n')
                        if body:
                            embed = discord.Embed(description=body[:4096], color=discord.Color.from_rgb(88, 101, 242))
                            embed.set_footer(text="$yndicate Security Logs • Rules Notice")
                            await channel.send(embed=embed)
                            await run(db.set_setting, "whop_rules_auto_next_at", str(now + interval * 3600))
        except Exception:
            log.exception("Whop rules auto-announcement loop failed")
        await asyncio.sleep(30)

async def partnership_dashboard(request):
    if not authed(request):
        return redirect("/login")
    saved = (await run(db.get_setting, "partnership_channel_id", "") or "")
    csrf = csrf_token(request)
    return HTMLResponse(f"""<!doctype html><html><head><meta charset="utf-8"><title>Partnership Panel</title><style>body{{font:16px system-ui;background:#10131a;color:#f3f4f6;max-width:720px;margin:50px auto;padding:24px}}input,button{{padding:12px;border-radius:8px;margin:8px 0;width:100%;box-sizing:border-box}}input{{background:#202633;color:white;border:1px solid #4b5563}}button{{background:#5865f2;color:white;border:0;font-weight:700;cursor:pointer}}a{{color:#9caeff}}</style></head><body><h1>Partnership Panel</h1><p>Set the Discord channel and publish the application panel directly from this dashboard.</p><form method="post" action="/partnership/publish"><input type="hidden" name="csrf" value="{html_escape(csrf)}"><label>Partnership Channel ID</label><input name="channel_id" required pattern="[0-9]{{15,20}}" value="{html_escape(saved)}" placeholder="Discord channel ID"><button type="submit">Save Channel &amp; Publish Panel</button></form><p><a href="/dashboard">Back to Dashboard</a></p></body></html>""")

async def partnership_publish(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    channel_id = str(form.get("channel_id", "")).strip()
    if not (channel_id.isdigit() and 15 <= len(channel_id) <= 20):
        flash(request, "Enter a valid Partnership channel ID.")
        return redirect("/partnership")
    await run(db.set_setting, "partnership_channel_id", channel_id)
    if not discord_bot.bot.is_ready():
        flash(request, "Channel saved, but Discord bot is not online yet. Publish again when it is online.")
        return redirect("/partnership")
    try:
        channel = discord_bot.bot.get_channel(int(channel_id))
        if channel is None:
            channel = await discord_bot.bot.fetch_channel(int(channel_id))
        if not hasattr(channel, "send"):
            raise RuntimeError("Selected Discord destination is not a sendable text channel.")
        embed, view = partnership.panel()
        await channel.send(embed=embed, view=view)
        flash(request, f"Partnership panel published successfully to channel {channel_id}.")
    except Exception as exc:
        log.exception("Website partnership publish failed for channel=%s", channel_id)
        flash(request, f"Could not publish: {type(exc).__name__}: {str(exc)[:180]}")
    return redirect("/partnership")

async def whop_alerts_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    channel = str(form.get("channel_id", "")).strip()
    link_log_channel = str(form.get("link_log_channel_id", "")).strip()
    campaign_report_channel = str(form.get("campaign_report_channel_id", "")).strip()
    redeemed_report_channel = str(form.get("redeemed_report_channel_id", "")).strip()
    interval_hours_raw = str(form.get("active_report_interval_hours", "6")).strip()
    if channel and not (channel.isdigit() and 15 <= len(channel) <= 20):
        flash(request, "Invalid Whop alert channel ID.")
        return redirect("/whop-campaigns")
    if link_log_channel and not (link_log_channel.isdigit() and 15 <= len(link_log_channel) <= 20):
        flash(request, "Invalid link-log channel ID.")
        return redirect("/whop-campaigns")
    try:
        interval_hours = int(interval_hours_raw)
        if interval_hours not in (1, 3, 6, 12, 24):
            raise ValueError
    except ValueError:
        flash(request, "Choose a report interval from 1, 3, 6, 12, or 24 hours.")
        return redirect("/whop-campaigns")
    await run(db.set_setting, "whop_alert_channel_id", channel)
    await run(db.set_setting, "share_link_log_channel_id", link_log_channel)
    await run(db.set_setting, "whop_campaign_report_channel_id", campaign_report_channel)
    await run(db.set_setting, "whop_redeemed_report_channel_id", redeemed_report_channel)
    await run(db.set_setting, "whop_active_report_interval_seconds", str(interval_hours * 3600))
    auto_kick = "1" if form.get("redeem_auto_kick") else "0"
    try:
        grace_hours = int(str(form.get("redeem_grace_hours", "24")).strip())
        if not 1 <= grace_hours <= 168:
            raise ValueError
    except ValueError:
        flash(request, "Auto-kick grace period must be between 1 and 168 hours.")
        return redirect("/whop-campaigns")
    prior = await run(db.get_setting, "redeem_auto_kick_enabled", "0")
    await run(db.set_setting, "redeem_auto_kick_enabled", auto_kick)
    await run(db.set_setting, "redeem_auto_kick_grace_hours", str(grace_hours))
    if auto_kick == "1" and prior != "1":
        await run(db.set_setting, "redeem_auto_kick_enabled_at", str(time.time()))
    flash(request, "Whop, link audit, and redeem enforcement settings saved.")
    return redirect("/whop-campaigns")


_WHOP_MONITOR_STATUS = {"running": False, "last_poll": None, "last_success": None, "active_count": 0, "feed_count": 0, "channel_id": "", "channel_ready": False, "snapshot_sent": False, "last_error": "Monitor has not started.", "last_attempt": None, "last_attempt_error": ""}


def _whop_audience_requirements(campaign):
    """Return only audience/eligibility criteria explicitly present in feed data."""
    labels = {
        "min_followers":"Minimum followers","minimum_followers":"Minimum followers","followers_min":"Minimum followers",
        "min_views":"Minimum views","minimum_views":"Minimum views","views_min":"Minimum views",
        "countries":"Eligible countries","allowed_countries":"Eligible countries","eligible_countries":"Eligible countries",
        "country":"Country","age_requirement":"Age requirement","min_age":"Minimum age","max_age":"Maximum age",
        "maximum_age":"Maximum age","niche":"Required niche","required_niche":"Required niche",
        "creator_eligibility":"Creator eligibility","eligibility":"Eligibility","requirements":"Requirements",
        "audience_requirements":"Audience requirements","audience":"Audience",
    }
    found=[]; seen=set()
    def render(v):
        if isinstance(v,(dict,list)): return json.dumps(v,ensure_ascii=False,separators=(",",":"))[:700]
        return str(v)[:700] if v not in (None,"") else ""
    def walk(obj,depth=0):
        if depth>5 or not isinstance(obj,dict): return
        for k,v in obj.items():
            key=str(k).strip().lower().replace("-","_").replace(" ","_")
            label=labels.get(key)
            if label and v not in (None,"",[],{}):
                text_value=render(v); marker=(label,text_value)
                if marker not in seen:
                    seen.add(marker); found.append((label,text_value))
            if isinstance(v,dict): walk(v,depth+1)
    walk(campaign)
    return found


async def _whop_campaign_monitor():
    # Poll feed independently of Discord gateway; queue deliveries while reconnecting.
    _WHOP_MONITOR_STATUS.update(running=True, last_error="", last_attempt_error="", last_poll=time.time())
    log.info("Whop campaign monitor task started; Discord ready=%s", discord_bot.bot.is_ready())
    # Read dashboard configuration dynamically so saving a channel starts alerts
    # without requiring an environment variable or restarting the service.
    poll_seconds = max(180, int(os.getenv("WHOP_ALERT_POLL_SECONDS", "300")))
    import urllib.request
    # Rebuild dedupe from successfully delivered history, not the old IDs set:
    # previous versions baselined feed campaigns without notifying, suppressing them forever.
    history_raw = await run(db.get_setting, "whop_campaign_history", "[]")
    try:
        delivered_history = json.loads(history_raw or "[]")
        if not isinstance(delivered_history, list):
            delivered_history = []
    except Exception:
        delivered_history = []
    known = {str(item.get("id")) for item in delivered_history if isinstance(item, dict) and item.get("id")}
    await run(db.set_setting, "whop_campaign_ids", ",".join(known))
    initialized = True
    last_active_report = 0.0
    report_interval = max(3600, int(await run(db.get_setting, "whop_active_report_interval_seconds", "21600") or "21600"))
    log.info("Whop monitor initialized with %d previously delivered campaign IDs.", len(known))
    while True:
        try:
            channel_raw = (await run(db.get_setting, "whop_alert_channel_id", "")).strip()
            if not channel_raw:
                channel_raw = os.getenv("WHOP_ALERT_CHANNEL_ID", "1503533198729154604").strip()
            channel_id = int(channel_raw) if channel_raw.isdigit() else 0
            _WHOP_MONITOR_STATUS.update(channel_id=str(channel_id or ""), channel_ready=False, last_poll=time.time())
            if not channel_id:
                log.warning("Whop monitor has no destination channel (dashboard setting and WHOP_ALERT_CHANNEL_ID are empty).")
            def fetch_feed():
                headers = {"User-Agent": "SyndicateWhopCampaignMonitor/1.0", "Accept": "application/json"}
                api_key = apikeys.env("WHOP_SCRAPER_API_KEY")
                if api_key:
                    headers["API-Key"] = api_key
                req = urllib.request.Request(WHOP_CAMPAIGN_FEED, headers=headers)
                try:
                    with urllib.request.urlopen(req, timeout=25) as resp:
                        return json.loads(resp.read(2_000_000).decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    detail = ""
                    try:
                        detail = exc.read(1200).decode("utf-8", "replace")
                    except Exception:
                        pass
                    if exc.code == 401:
                        raise RuntimeError("Omkar Whop Scraper returned 401 Unauthorized. Set WHOP_SCRAPER_API_KEY to an Omkar-issued API key (not your Whop Developer API key), or self-host the open-source scraper and point WHOP_CAMPAIGN_FEED_URL to your own endpoint.") from exc
                    raise RuntimeError(f"Scraper provider HTTP {exc.code}: {detail[:500]}") from exc
            payload = await run(fetch_feed)
            campaigns = payload.get("results", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
            if not isinstance(campaigns, list):
                raise ValueError("Unexpected campaign feed shape")
            # Normalize status values from scraper variants; absent status means active.
            active = [x for x in campaigns if isinstance(x, dict) and x.get("id") and str(x.get("status") or "active").strip().lower() not in ("inactive","closed","ended","expired","paused","deleted")]
            _WHOP_MONITOR_STATUS.update(last_success=time.time(), feed_count=len(campaigns), active_count=len(active), last_error="", last_attempt=time.time(), last_attempt_error="")
            log.info("Whop feed poll succeeded: returned=%d active=%d channel_configured=%s", len(campaigns), len(active), bool(channel_id))
            ids = {str(x["id"]) for x in active}
            fresh = [x for x in active if str(x["id"]) not in known]
            if fresh:
                log.info("Whop monitor has %d campaigns pending Discord report.", len(fresh))
            fresh.sort(key=lambda x: str(x.get("listed_at") or x.get("created_at") or ""))
            channel = None
            channel_state = "No channel ID configured" if not channel_id else "Waiting for Discord gateway"
            if channel_id:
                # Wait briefly for the gateway on startup/reconnect instead of
                # recording a transient not-ready state for the full poll cycle.
                for _ in range(30):
                    if discord_bot.bot.is_ready():
                        break
                    await asyncio.sleep(1)
            if channel_id and discord_bot.bot.is_ready():
                try:
                    channel = discord_bot.bot.get_channel(channel_id)
                    if channel is None:
                        channel = await discord_bot.bot.fetch_channel(channel_id)
                    if channel is not None and hasattr(channel, "send"):
                        channel_state = "Resolved"
                        _WHOP_MONITOR_STATUS.update(channel_ready=True, channel_error="")
                    else:
                        channel_state = "Fetched object is not a sendable channel"
                        _WHOP_MONITOR_STATUS.update(channel_ready=False, channel_error=channel_state)
                except discord.Forbidden:
                    channel_state = "Forbidden: bot lacks access to this channel"
                    _WHOP_MONITOR_STATUS.update(channel_ready=False, channel_error=channel_state)
                    log.warning("Whop channel resolution forbidden: channel=%s", channel_id)
                except discord.NotFound:
                    channel_state = "Not found: wrong channel ID or channel unavailable to bot"
                    _WHOP_MONITOR_STATUS.update(channel_ready=False, channel_error=channel_state)
                    log.warning("Whop channel not found: channel=%s", channel_id)
                except discord.HTTPException as channel_exc:
                    channel_state = f"Discord API error ({channel_exc.status})"
                    _WHOP_MONITOR_STATUS.update(channel_ready=False, channel_error=channel_state)
                    log.warning("Whop channel resolve failed: channel=%s error=%r", channel_id, channel_exc)
                except Exception as channel_exc:
                    channel_state = f"{type(channel_exc).__name__}: {str(channel_exc)[:180]}"
                    _WHOP_MONITOR_STATUS.update(channel_ready=False, channel_error=channel_state)
                    log.exception("Whop channel resolve failed: channel=%s", channel_id)
            else:
                _WHOP_MONITOR_STATUS.update(channel_ready=False, channel_error=channel_state)
            _WHOP_MONITOR_STATUS.update(channel_state=channel_state)
            # Send a one-time current-campaign snapshot after startup, even when
            # every item is already in delivery history. This satisfies "report now".
            # Only post reports once the bot is logged in. While Discord has the host IP
            # blocked (429), every extra API call can extend the block.
            if discord_bot.bot.is_ready() and time.time() - last_active_report >= report_interval:
                # (The ACTIVE REDEEMED IDs roster report was removed at the owner's request.)
                now_report = dt.datetime.now(dt.timezone.utc)

                # Campaign snapshot is a separate report and only posts when campaigns exist.
                if active:
                    latest = sorted(active, key=lambda x: str(x.get("listed_at") or x.get("created_at") or ""), reverse=True)[:10]
                    lines = []
                    for item in latest:
                        org_name = (item.get("organization") or {}).get("name") or "Unknown brand"
                        title = str(item.get("title") or "Untitled campaign")[:180]
                        item_link = str(item.get("link") or "https://contentrewards.com/")
                        lines.append(f"• **{title}** — {org_name}\n[View campaign]({item_link})")
                    snapshot = discord.Embed(title="📣 WHOP ACTIVE CAMPAIGNS", description="\n".join(lines)[:4000], color=0x5865F2, timestamp=now_report)
                    snapshot.set_footer(text=f"Syndicate Campaign Monitor • Showing {len(latest)} of {len(active)} active listings • Refresh every {report_interval // 3600}h")
                    campaign_dest_id = str((await run(db.get_setting, "whop_campaign_report_channel_id", "")) or os.getenv("WHOP_CAMPAIGN_REPORT_CHANNEL_ID", "1503533198729154604")).strip()
                    campaign_report_channel = discord_bot.bot.get_channel(int(campaign_dest_id)) if campaign_dest_id.isdigit() else None
                    if campaign_report_channel is None and campaign_dest_id.isdigit():
                        try:
                            campaign_report_channel = await discord_bot.bot.fetch_channel(int(campaign_dest_id))
                        except Exception:
                            log.exception("Could not resolve campaign report channel %s", campaign_dest_id)
                    if campaign_report_channel is not None and hasattr(campaign_report_channel, "send"):
                        await campaign_report_channel.send(embed=snapshot)
                    else:
                        log.warning("Campaign report channel missing/unresolved; configure Campaign report channel ID.")
                last_active_report = time.time()
            if fresh and not channel_id:
                log.warning("Whop found %d unreported campaigns, but no alert channel is configured.", len(fresh))
            for campaign in (fresh[:30] if channel is not None else []):
                    reward = campaign.get("reward") or {}
                    budget = campaign.get("budget") or {}
                    org = campaign.get("organization") or {}
                    rate = reward.get("primary_rate_per_1k_views_usd")
                    rate_text = f"${rate:g} / 1K views" if isinstance(rate,(int,float)) else str(campaign.get("payout_type","Not specified")).upper()
                    remaining = budget.get("remaining_usd")
                    budget_text = f"${remaining:,.0f} remaining" if isinstance(remaining,(int,float)) else "Budget not provided"
                    platforms = ", ".join(str(p).upper() for p in campaign.get("platforms",[])[:8]) or "Not listed"
                    link = str(campaign.get("link") or "https://contentrewards.com/")
                    detected = dt.datetime.now(dt.timezone.utc).strftime("%B %-d, %Y")
                    reward_display = rate_text
                    budget_display = f"${remaining:,.0f}" if isinstance(remaining,(int,float)) else "Not provided"
                    audience_items = _whop_audience_requirements(campaign)
                    audience_text = "\n".join(f"• **{label}:** {value}" for label, value in audience_items[:10]) or "Not disclosed in the available campaign feed."
                    body = (
                        f"**🎯 Campaign:** {str(campaign.get('title','Untitled'))[:240]}\n\n"
                        f"**🏢 Brand:** {str(org.get('name') or 'Unknown')[:200]}\n\n"
                        f"**💰 Reward:** {reward_display[:200]}\n\n"
                        f"**📊 Budget Remaining:** {budget_display}\n\n"
                        f"**🌐 Platforms:** {platforms[:500]}\n\n"
                        f"**👥 Audience Requirements**\n{audience_text[:1100]}\n\n"
                        "**📍 Located by:** David_5522\n\n"
                        f"**🕒 Detected:** {detected}\n\n"
                        f"[**VIEW CAMPAIGN**]({link})"
                    )
                    embed = discord.Embed(
                        title="🚨 NEW WHOP CAMPAIGN DETECTED",
                        description=body,
                        color=0x5865F2,
                        timestamp=dt.datetime.now(dt.timezone.utc),
                    )
                    embed.set_footer(text="📡 Syndicate Campaign Monitor • Automatic campaign detection enabled.")
                    await channel.send(embed=embed)
                    log.info("Whop campaign notification sent: id=%s title=%r channel=%s", campaign.get("id"), str(campaign.get("title") or "")[:100], channel_id)
                    # Keep a dashboard-visible persistent campaign history (newest first).
                    history_raw = await run(db.get_setting, "whop_campaign_history", "[]")
                    try:
                        history = json.loads(history_raw or "[]")
                        if not isinstance(history, list): history = []
                    except Exception:
                        history = []
                    history.insert(0, {
                        "id": str(campaign.get("id")),
                        "title": str(campaign.get("title") or "Untitled")[:240],
                        "brand": str(org.get("name") or "Unknown")[:200],
                        "reward": reward_display[:200],
                        "budget": budget_display,
                        "platforms": platforms[:500],
                        "link": link,
                        "detected": dt.datetime.now(dt.timezone.utc).isoformat(),
                    })
                    await run(db.set_setting, "whop_campaign_history", json.dumps(history[:100], ensure_ascii=False))
                    known.add(str(campaign["id"]))
                # Do NOT mark every feed ID as seen here. If the channel is unset,
                # inaccessible, or send fails, leave fresh IDs pending so a later poll
                # retries delivery after the channel is configured/recovered.
            # Keep a bounded persistent dedupe set across restarts/deploys.
            known = set(list(known)[-2500:])
            await run(db.set_setting, "whop_campaign_ids", ",".join(known))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _WHOP_MONITOR_STATUS.update(last_attempt=time.time(), last_attempt_error=f"{type(exc).__name__}: {str(exc)[:350]}", last_error=f"{type(exc).__name__}: {str(exc)[:350]}")
            msg = str(exc)
            if "quota_exceeded" in msg:
                # Monthly scraper quota used up: wait until it renews instead of failing every cycle.
                m = re.search(r'"renews_at"\s*:\s*"([^"]+)"', msg)
                wait = 6 * 3600
                if m:
                    try:
                        renew = dt.datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
                        wait = max(600, int((renew - dt.datetime.now(dt.timezone.utc)).total_seconds()) + 60)
                    except ValueError:
                        pass
                wait = min(wait, 24 * 3600)   # re-check at least daily in case the plan was upgraded
                paused = ("Monthly scraper quota used up (1000 requests). Paused until it renews"
                          + (f" on {m.group(1)[:10]}" if m else "") + "; no more requests are sent until then.")
                _WHOP_MONITOR_STATUS.update(last_error=paused, last_attempt_error=paused)
                log.warning("Whop scraper quota used up; next try in %d min", wait // 60)
                await asyncio.sleep(wait)
                continue
            log.exception("Whop campaign monitor cycle failed")
        await asyncio.sleep(poll_seconds)


async def health(request):
    return PlainTextResponse("ok")


def _env_server_ids() -> set[int]:
    raw = os.getenv("ALLOWED_GUILD_IDS", "") + "," + os.getenv("APPROVED_SERVER_IDS", "")
    return {int(x) for x in (p.strip() for p in raw.split(",")) if x.isdigit() and 15 <= len(x) <= 20}


async def clipping_campaigns_page(request):
    if not authed(request):
        return redirect("/login")
    history_raw = await run(db.get_setting, "clipping_campaign_history", "[]")
    try:
        history = json.loads(history_raw or "[]")
        if not isinstance(history, list): history = []
    except Exception:
        history = []
    status = clipping_monitor.STATUS
    channel = await run(db.get_setting, "clipping_alert_channel_id", "")
    snapshot_raw = await run(db.get_setting, "clipping_campaign_snapshot", "[]")
    try:
        opportunities = json.loads(snapshot_raw or "[]")
        if not isinstance(opportunities, list): opportunities = []
    except Exception:
        opportunities = []
    opportunities = clipping_monitor.rank(opportunities)

    def _when(ts):
        if not ts:
            return "Never"
        try:
            return dt.datetime.fromtimestamp(float(ts), tz=TZ).strftime("%b %d, %Y · %I:%M %p")
        except Exception:
            return "—"

    def _activity(item):
        bits = []
        if item.get("submissions"):
            bits.append(f"{item['submissions']} submissions")
        if item.get("age"):
            bits.append(f"posted {item['age']} ago")
        return " · ".join(bits) or "—"
    csrf = csrf_token(request)
    rows = []
    for item in history[:100]:
        rows.append("<tr><td>" + html_escape(str(item.get("detected", "—"))) + "</td><td><b>" +
            html_escape(str(item.get("title", "Campaign"))) + "</b></td><td>" +
            html_escape(str(item.get("brand", "Not disclosed"))) + "</td><td>" +
            html_escape(str(item.get("reward", "Not disclosed"))) + "</td><td>" +
            html_escape(str(item.get("budget", "Not disclosed"))) + "</td><td><a class='btn sm' href='" +
            html_escape(str(item.get("link", "https://clipping.net/c/discover")), quote=True) +
            "' target='_blank' rel='noopener'>View</a></td></tr>")
    table = "".join(rows) or "<tr><td colspan='6' class='muted'>No newly detected campaigns sent yet.</td></tr>"
    opportunity_rows = []
    for rank, item in enumerate(opportunities[:100], 1):
        opportunity_rows.append("<tr><td>" + str(rank) + "</td><td><b>" + html_escape(str(item.get("title", "Campaign"))) + "</b><br><span class='muted'>" + html_escape(str(item.get("brand", "Brand not disclosed"))) + "</span></td><td>" + html_escape(str(item.get("reward", "Not disclosed"))) + "</td><td>" + html_escape(str(item.get("budget", "Not disclosed"))) + "</td><td>" + html_escape(_activity(item)) + "</td><td><a class='btn sm' href='" + html_escape(str(item.get("link", "https://clipping.net/c/discover")), quote=True) + "' target='_blank' rel='noopener'>View</a></td></tr>")
    opportunity_table = "".join(opportunity_rows) or "<tr><td colspan='6' class='muted'>No public campaigns could be read yet.</td></tr>"
    error = "<p class='err'>" + html_escape(str(status.get("last_error") or "")) + "</p>" if status.get("last_error") else ""
    notice_text = request.session.pop("flash", None)
    notice = ("<p role='status' style='background:#16301f;border:1px solid #2f6b43;color:#cdf3d8;padding:12px 14px;border-radius:10px'>"
              + html_escape(str(notice_text)) + "</p>") if notice_text else ""
    body = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>CLIPPING.NET Campaign Monitor</title><style>
    body{{font:15px/1.5 system-ui;background:#10141b;color:#e6e9ef;max-width:1100px;margin:32px auto;padding:18px}}.panel{{background:#171c25;border:1px solid #2a3241;border-radius:12px;padding:20px;margin:16px 0}}input,button{{padding:11px;border-radius:8px;border:1px solid #354052;background:#111722;color:#eee}}button{{background:#5865f2;cursor:pointer;font-weight:700}}a{{color:#9fb2ff}}table{{width:100%;border-collapse:collapse}}td,th{{padding:10px;border-bottom:1px solid #2a3241;text-align:left}}.muted{{color:#a0a9b8}}.btn{{padding:5px 10px;border:1px solid #354052;border-radius:7px;text-decoration:none}}.err{{color:#ff8b8b}}@media(max-width:700px){{body{{margin:12px;padding:10px}}.scroll{{overflow-x:auto}}table{{min-width:700px}}}}</style></head><body>
    <p><a href="/dashboard">← Dashboard</a></p><h1>CLIPPING.NET Campaign Monitor</h1>{notice}<p class="muted">Campaign hunter. Reads the public discover page once every {clipping_monitor.POLL_SECONDS // 60} minutes (one request per check) and posts new campaigns to Discord.</p>
    <section class="panel"><h2>Monitor diagnostics</h2><p>Task: <b>{'Running' if status.get('running') else 'Starting'}</b> · Public campaigns found: <b>{int(status.get('campaign_count',0))}</b> · Alerts sent this process: <b>{int(status.get('sent_count',0))}</b></p>
    <p>Last check: {html_escape(_when(status.get('last_poll')))}<br>Last successful check: {html_escape(_when(status.get('last_success')))}<br>Next check: {html_escape(_when(status.get('next_poll')))}<br>Source: <a href="{html_escape(str(status.get('source') or ''), quote=True)}" target="_blank" rel="noopener">{html_escape(str(status.get('source') or ''))}</a></p>{error}
    <form method="post" action="/clipping-alerts/save"><input type="hidden" name="csrf" value="{html_escape(csrf)}"><label>Discord alert channel ID (paste copied ID)&nbsp; <input name="channel_id" inputmode="numeric" pattern="[0-9]{{15,20}}" value="{html_escape(str(channel))}" placeholder="Paste channel ID from Discord" required></label> <button>Save channel</button></form>
    <p class="muted"><b>How to set it:</b> In Discord enable User Settings → Advanced → Developer Mode. Right-click the target text channel → Copy Channel ID, paste it above, then Save. The bot needs permission to View Channel, Send Messages and Embed Links.</p>
    <p class="muted">The initial successful scan establishes a baseline to avoid dumping every old listing into Discord. Only newly appearing public campaign URLs are alerted after that.</p></section>
    <section class="panel"><h2>Manual campaign import</h2><p class="muted">When automatic discovery is blocked (HTTP 429), paste a public campaign URL and enter the details visible to you. The opportunity is saved in this dashboard and a Discord alert is sent if the channel is available.</p><form method="post" action="/clipping-campaigns/import"><input type="hidden" name="csrf" value="{html_escape(csrf)}"><p><label>Campaign URL <input name="campaign_url" type="url" required placeholder="https://clipping.net/c/campaigns/..." style="width:min(100%,560px)"></label></p><p><label>Campaign title <input name="title" required maxlength="180"></label> <label>Brand <input name="brand" maxlength="100"></label></p><p><label>Reward <input name="reward" required maxlength="120" placeholder="$5 / 1K views"></label> <label>Budget remaining <input name="budget" maxlength="120" placeholder="$1,200 left"></label></p><button>Import campaign</button></form></section><section class="panel"><h2>Best clipping opportunities · budget high to low</h2><p class="muted">Sorted by disclosed remaining budget (descending), then disclosed reward per 1K views. This is a public-data opportunity ranking—not a guarantee that a campaign is easy to clip; platform/audience restrictions may be missing.</p><div class="scroll"><table><thead><tr><th>#</th><th>Campaign / Brand</th><th>Reward</th><th>Budget left</th><th>Activity</th><th></th></tr></thead><tbody>{opportunity_table}</tbody></table></div></section>
    <section class="panel"><h2>Detected campaign history</h2><div class="scroll"><table><thead><tr><th>Detected</th><th>Campaign</th><th>Brand</th><th>Reward</th><th>Budget remaining</th><th></th></tr></thead><tbody>{table}</tbody></table></div></section></body></html>"""
    return HTMLResponse(body)


async def clipping_campaign_import(request):
    if not authed(request):
        return redirect("/login")
    form, resp = await guarded_post(request)
    if resp:
        return resp
    url = str(form.get("campaign_url", "")).strip()
    title = str(form.get("title", "")).strip()[:180]
    brand = str(form.get("brand", "")).strip()[:100] or "Manually imported"
    reward = str(form.get("reward", "")).strip()[:120]
    budget = str(form.get("budget", "")).strip()[:120] or "Not provided"
    if not re.fullmatch(r"https?://(?:www\.)?clipping\.net/c/campaigns/[0-9a-fA-F-]{8,}/?", url):
        flash(request, "Use a public Clipping.net campaign URL (not the discover page).")
        return redirect("/clipping-campaigns")
    if not title or not reward:
        flash(request, "Campaign title and reward are required.")
        return redirect("/clipping-campaigns")
    url = url.rstrip("/")
    item = {"id": url, "link": url, "title": title, "brand": brand, "reward": reward,
            "budget": budget, "age": "", "submissions": "", "platforms": "Manually imported",
            "remaining_value": -1.0, "budget_total": -1.0, "rate_value": -1.0,
            "status": "Live", "manual": True,
            "detected": dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M")}
    snapshot_raw = await run(db.get_setting, "clipping_campaign_snapshot", "[]")
    try:
        snapshot = json.loads(snapshot_raw or "[]")
        if not isinstance(snapshot, list): snapshot = []
    except Exception:
        snapshot = []
    manual_raw = await run(db.get_setting, "clipping_manual_campaigns", "[]")
    try:
        manual = json.loads(manual_raw or "[]")
        if not isinstance(manual, list): manual = []
    except Exception:
        manual = []
    manual = [x for x in manual if str(x.get("id")) != url]
    manual.insert(0, item)
    await run(db.set_setting, "clipping_manual_campaigns", json.dumps(manual[:100], ensure_ascii=False))
    snapshot = [x for x in snapshot if str(x.get("id")) != url]
    snapshot.insert(0, item)
    await run(db.set_setting, "clipping_campaign_snapshot", json.dumps(snapshot[:100], ensure_ascii=False))
    history_raw = await run(db.get_setting, "clipping_campaign_history", "[]")
    try:
        history = json.loads(history_raw or "[]")
        if not isinstance(history, list): history = []
    except Exception:
        history = []
    if not any(str(x.get("id")) == url for x in history):
        history.insert(0, item)
        await run(db.set_setting, "clipping_campaign_history", json.dumps(history[:300], ensure_ascii=False))
    try:
        channel = await clipping_monitor._resolve_channel(db, discord_bot.bot)
        if channel is not None:
            embed = discord.Embed(title="Manually imported CLIPPING campaign",
                description=f"**Campaign:** {title}\n**Brand:** {brand}\n**Reward:** {reward}\n**Budget:** {budget}\n**Source:** {url}",
                color=0x5865F2)
            view = discord.ui.View(timeout=None)
            view.add_item(discord.ui.Button(label="VIEW CAMPAIGN", style=discord.ButtonStyle.link, url=url))
            await channel.send(embed=embed, view=view)
    except Exception as exc:
        log.warning("Manual CLIPPING campaign saved; Discord notification failed: %s", exc)
    flash(request, "Campaign imported into the opportunity list.")
    return redirect("/clipping-campaigns")


async def clipping_alerts_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    channel = str(form.get("channel_id", "")).strip()
    if not (channel.isdigit() and 15 <= len(channel) <= 20):
        flash(request, "Enter a valid CLIPPING.NET alert channel ID.")
        return redirect("/clipping-campaigns")
    await run(db.set_setting, "clipping_alert_channel_id", channel)
    flash(request, "CLIPPING.NET alert channel saved.")
    return redirect("/clipping-campaigns")


@asynccontextmanager
async def lifespan(app):
    # The default pool has only (CPUs + 4) workers - 5 on Render's 1 CPU - shared by every
    # database call from the website and the bot. Give it room so commands never wait in line.
    from concurrent.futures import ThreadPoolExecutor
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=32, thread_name_prefix="work"))
    log.info("Startup: initializing database schema...")
    await run(db.init)
    await run(clipfinder.ensure_columns)
    log.info("Startup: database schema initialized.")
    await run(db.seed_niches, promptlib.PROMPT_NICHES)
    log.info("Startup: niche defaults seeded.")
    for gid in _env_server_ids():          # servers listed in .env are always approved
        await run(db.add_server, gid, "", False)   # automatic: never re-adds a server the owner removed
    log.info("Startup: approved server configuration loaded.")
    await run(upload_reports.load_settings_sync)
    log.info("Startup: upload settings loaded.")
    saved = await run(db.get_setting, "image_enabled", "")
    if saved:
        discord_bot.IMAGE_STATE["enabled"] = saved == "1"
    # Keep the legacy single-process Render behavior by default. Set
    # RUN_DISCORD_BOT=false when the bot is hosted by the separate worker.
    run_discord_bot = os.getenv("RUN_DISCORD_BOT", "true").strip().lower() not in ("0", "false", "no", "off")
    task = None
    # The bot token can come from the dashboard Overview (saved in the database) or DISCORD_TOKEN.
    # Start the supervisor even with no token: it waits until one is saved on the dashboard.
    whop_task = asyncio.create_task(_whop_campaign_monitor()) if run_discord_bot else None
    clipping_task = asyncio.create_task(clipping_monitor.monitor(db, discord_bot.bot)) if run_discord_bot else None
    rules_task = asyncio.create_task(_whop_rules_auto_poster()) if run_discord_bot else None
    clipfinder_task = asyncio.create_task(clipfinder.monitor()) if run_discord_bot else None
    inviter_task = asyncio.create_task(inviters.board_loop(discord_bot.bot)) if run_discord_bot else None
    ytch_task = asyncio.create_task(ytchannels.weekly_refresh()) if run_discord_bot else None
    if run_discord_bot:
        task = asyncio.create_task(discord_bot.start_with_backoff())
        task.add_done_callback(lambda t: t.cancelled() or (t.exception() and log.error("Bot stopped: %r", t.exception())))
        if not (await run(discord_bot.current_token))[0]:
            log.error("No Discord bot token yet. Paste it on the dashboard Overview; the bot connects as soon as it's saved.")
    else:
        log.info("Discord bot startup is disabled in this web process; use bot_worker.py for the bot.")
    yield
    if clipfinder_task is not None:
        clipfinder_task.cancel()
    if inviter_task is not None:
        inviter_task.cancel()
    if ytch_task is not None:
        ytch_task.cancel()
    if rules_task is not None:
        rules_task.cancel()
        try: await rules_task
        except asyncio.CancelledError: pass
    if clipping_task is not None:
        clipping_task.cancel()
        try: await clipping_task
        except asyncio.CancelledError: pass
    if whop_task is not None:
        whop_task.cancel()
        try:
            await whop_task
        except asyncio.CancelledError:
            pass
    if task is not None:
        try:
            await asyncio.wait_for(botstatus.post_offline(), timeout=8)
        except Exception:  # noqa: BLE001
            pass
        await discord_bot.bot.close()



async def member_downloader(request):
    import tempfile, shutil, asyncio, socket
    from urllib.parse import urlparse
    from starlette.responses import FileResponse
    from starlette.background import BackgroundTask
    if not member_authed(request):
        return RedirectResponse("/members/login", status_code=303)
    ok, new_device = await _watch_device_ok(request)
    if not ok:
        return RedirectResponse("/members/login", status_code=303)
    page = """<!doctype html><html><head><meta name='viewport' content='width=device-width,initial-scale=1'><title>Media Downloader</title>
    <style>body{background:#0b0d12;color:#f4f5f7;font:16px system-ui;margin:0;padding:24px}.wrap{max-width:720px;margin:5vh auto;background:#151922;border:1px solid #293140;border-radius:18px;padding:28px}input,select,button{box-sizing:border-box;width:100%;padding:14px;margin:8px 0;border-radius:10px;border:1px solid #343c4b;background:#0d1118;color:white}button{background:#7c5cff;border:0;font-weight:700;cursor:pointer}.muted{color:#aab3c2;font-size:14px}#progress{display:none;margin:18px 0}#bar{height:10px;background:#252c39;border-radius:99px;overflow:hidden}#bar span{display:block;width:35%;height:100%;background:#8b72ff;border-radius:99px;animation:move 1.25s ease-in-out infinite alternate}#status{color:#c9c1ff;font-size:14px;margin-top:8px}@keyframes move{from{transform:translateX(-5%)}to{transform:translateX(190%)}}</style></head><body><main class='wrap'><h1>Video Downloader</h1><p class='muted'>TikTok · Instagram · Facebook</p><form id='dlform' method='post' action='/watch/downloader'><input type='hidden' name='csrf' value='{{CSRF}}'>
    <label>Public video URL</label><input name='url' type='url' required placeholder='https://…'>
    <label>Maximum quality</label><select name='quality'><option value='1080'>1080p</option><option value='1440'>1440p / 2K</option><option value='2160'>2160p / 4K</option></select>
    <label>FPS preference</label><select name='fps'><option value='60'>Up to 60 FPS</option><option value='30'>Up to 30 FPS</option></select>
    <button id='dlbtn' type='submit'>Download video</button></form><section id='progress' aria-live='polite'><div id='bar'><span></span></div><div id='status'>Preparing download…</div></section><p id='err' class='muted'></p><script>document.getElementById('dlform').addEventListener('submit',async function(e){e.preventDefault();const f=this,b=document.getElementById('dlbtn'),p=document.getElementById('progress'),s=document.getElementById('status'),err=document.getElementById('err');b.disabled=true;b.textContent='Working…';p.style.display='block';err.textContent='';s.textContent='Fetching media and preparing requested quality…';try{const r=await fetch(f.action,{method:'POST',body:new FormData(f),credentials:'same-origin'});if(!r.ok){err.textContent=(await r.text()).replace(/<[^>]*>/g,' ').trim().slice(0,500)||'Download failed';p.style.display='none';return;}s.textContent='Download ready — transferring file to your browser…';const blob=await r.blob();const cd=r.headers.get('Content-Disposition')||'';const m=cd.match(/filename=\"?([^\";]+)\"?/i);const name=m?m[1]:'video-download.mp4';const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),60000);s.textContent='Completed. Check your browser downloads.';}catch(x){err.textContent='Network/download error. Please retry.';p.style.display='none';}finally{b.disabled=false;b.textContent='Download video';}});</script><p class='muted'>Only publicly accessible videos you own or have permission to download. No private/login-only content or DRM circumvention. Resolution and frame rate depend on source availability and platform restrictions.</p><a style='color:#b7a8ff' href='/watch'>Back to member area</a></main></body></html>"""
    page = page.replace("{{CSRF}}", csrf_token(request))
    if request.method == "GET":
        response = HTMLResponse(page)
        _set_dev_cookie(response, new_device)
        return response
    try:
        form = await request.form()
        url = str(form.get("url","")).strip()
        quality = int(form.get("quality",1080))
        fps = int(form.get("fps",60))
    except Exception:
        return HTMLResponse("Invalid form submission.", status_code=400)
    if not valid_csrf(request, form):
        return HTMLResponse("Invalid or expired form token. Reload and try again.", status_code=403)
    if quality not in (1080,1440,2160) or fps not in (30,60) or len(url)>2048:
        return HTMLResponse("Invalid quality/FPS or URL.", status_code=400)
    parsed=urlparse(url)
    host=(parsed.hostname or "").lower().rstrip(".")
    if any(host==d or host.endswith("."+d) for d in ("youtube.com","youtu.be","youtube-nocookie.com")):
        return HTMLResponse("YouTube links aren't supported. Use a TikTok, Instagram or Facebook link.<p><a href='/watch/downloader'>Try again</a></p>", status_code=400)
    allowed=("tiktok.com","instagram.com","facebook.com","fb.watch")
    if parsed.scheme!="https" or not any(host==d or host.endswith("."+d) for d in allowed):
        return HTMLResponse("Supported HTTPS URLs: TikTok, Instagram, Facebook.", status_code=400)
    if _too_many("member-downloader:"+str(_client_ip(request)), limit=3, window=300):
        return HTMLResponse("Rate limit reached. Try again in five minutes.", status_code=429)
    tmp=tempfile.mkdtemp(prefix="member-video-")
    try:
        import yt_dlp
        opts={"outtmpl":os.path.join(tmp,"%(title).100s-%(id)s.%(ext)s"),
              "format":f"bestvideo[height<={quality}][fps<={fps}]+bestaudio/best[height<={quality}][fps<={fps}]/best[height<={quality}]/best",
              "merge_output_format":"mp4","noplaylist":True,"quiet":True,"no_warnings":True,
              "restrictfilenames":True,"socket_timeout":25,"retries":1,"fragment_retries":1,
              "max_filesize":500*1024*1024}
        def grab():
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
        await asyncio.wait_for(asyncio.to_thread(grab),timeout=240)
        files=[os.path.join(tmp,f) for f in os.listdir(tmp) if os.path.isfile(os.path.join(tmp,f))]
        if not files:
            raise RuntimeError("No downloadable media file was produced.")
        target=max(files,key=os.path.getsize)
        response=FileResponse(target,filename=os.path.basename(target),media_type="application/octet-stream",
                              background=BackgroundTask(shutil.rmtree,tmp,ignore_errors=True))
        _set_dev_cookie(response,new_device)
        return response
    except asyncio.TimeoutError:
        shutil.rmtree(tmp,ignore_errors=True)
        return HTMLResponse("Download timed out. Try a shorter or lower-quality source.",status_code=504)
    except Exception as exc:
        shutil.rmtree(tmp,ignore_errors=True)
        import html
        msg=html.escape(str(exc))[:500]
        return HTMLResponse("Could not download this URL: "+msg+"<p><a href='/watch/downloader'>Try again</a></p>",status_code=400)


app = Starlette(
    routes=[
        Route("/", index),
        Route("/dashboard", index),
        Route("/bot-token/save", bot_token_save, methods=["POST"]),
        Route("/bot-config", bot_config_page),
        Route("/bot-config/save", bot_config_save, methods=["POST"]),
        Route("/whop-campaigns", whop_campaigns_page),
        Route("/clipping-campaigns", clipping_campaigns_page),
        Route("/clipping-alerts/save", clipping_alerts_save, methods=["POST"]),
        Route("/clipping-campaigns/import", clipping_campaign_import, methods=["POST"]),
        Route("/dashboard/whop-campaigns", whop_campaigns_page),
        Route("/login", login, methods=["GET", "POST"]),
        Route("/logout", logout, methods=["POST"]),
        Route("/usage", usage),
        Route("/usage.csv", usage_csv),
        Route("/servers/add", servers_add, methods=["POST"]),
        Route("/servers/remove", servers_remove, methods=["POST"]),
        Route("/tickets", tickets_page),
        Route("/tickets/save", tickets_save, methods=["POST"]),
        Route("/tickets/ai/save", tickets_ai_save, methods=["POST"]),
        Route("/codes", codes_page),
        Route("/codes/log/save", codes_log_save, methods=["POST"]),
        Route("/codes/whop-access/save", whop_access_save, methods=["POST"]),
        Route("/redeem-logcat", redeem_logcat_page),
        Route("/redeem", web_access_redeem, methods=["GET", "POST"]),
        Route("/codes/new", codes_new, methods=["POST"]),
        Route("/codes/delete", codes_delete, methods=["POST"]),
        Route("/codes/panel", codes_panel_post, methods=["POST"]),
        Route("/codes/panel/remove", codes_panel_remove, methods=["POST"]),
        Route("/verify", verifier_page),
        Route("/verify/save", verify_save, methods=["POST"]),
        Route("/verify/panel", verify_panel_post, methods=["POST"]),
        Route("/verify/panel/remove", verify_panel_remove, methods=["POST"]),
        Route("/verify/generate", verify_generate_code, methods=["POST"]),
        Route("/verify/approve", verify_approve, methods=["POST"]),
        Route("/verify/reject", verify_reject, methods=["POST"]),
        Route("/feedback", feedback_page),
        Route("/feedback/save", feedback_channel_save, methods=["POST"]),
        Route("/feedback/panel", feedback_panel_post, methods=["POST"]),
        Route("/feedback/panel/remove", feedback_panel_remove, methods=["POST"]),
        Route("/feedback/delete", general_feedback_delete, methods=["POST"]),
        Route("/feedback/test", feedback_test, methods=["POST"]),
        Route("/device-resets", device_resets_page),
        Route("/device-resets/save", device_reset_channel_save, methods=["POST"]),
        Route("/device-resets/link-account", device_reset_link_account, methods=["POST"]),
        Route("/device-resets/panel", device_reset_panel_post, methods=["POST"]),
        Route("/device-resets/panel/remove", device_reset_panel_remove, methods=["POST"]),
        Route("/device-resets/reset", device_reset_now, methods=["POST"]),
        Route("/device-resets/send-code", device_reset_send_code, methods=["POST"]),
        Route("/device-resets/delete", device_reset_delete, methods=["POST"]),
        Route("/members/set", members_set, methods=["POST"]),
        Route("/image/toggle", image_toggle, methods=["POST"]),
        Route("/maintenance/toggle", maintenance_toggle, methods=["POST"]),
        Route("/whop-alerts/save", whop_alerts_save, methods=["POST"]),
        Route("/vyro-relay/save", vyro_relay_save, methods=["POST"]),
        Route("/vyro-relay/test", vyro_relay_test, methods=["POST"]),
        Route("/commands/resync", commands_resync, methods=["POST"]),
        Route("/commands/toggle", commands_toggle, methods=["POST"]),
        Route("/admin-home", admin_home),
        Route("/tickets/panel", tickets_panel_post, methods=["POST"]),
        Route("/security/devices/reset-all", security_devices_reset_all, methods=["POST"]),
        Route("/security/pending/clear", security_pending_clear, methods=["POST"]),
        Route("/security/strip-ids", security_strip_ids, methods=["POST"]),
        Route("/security/rejoin-limit", security_rejoin_limit, methods=["POST"]),
        Route("/security/dupe-block", security_dupe_block, methods=["POST"]),
        Route("/security/lock-device", security_lock_device, methods=["POST"]),
        Route("/security/unlock-device", security_unlock_device, methods=["POST"]),
        Route("/security/rejoin-reset", security_rejoin_reset, methods=["POST"]),
        Route("/security/inviters", security_inviters, methods=["POST"]),
        Route("/security/restore-ids", security_restore_ids, methods=["POST"]),
        Route("/helpers", helpers_page),
        Route("/helpers/save", helpers_save, methods=["POST"]),
        Route("/ai-voice", ai_voice_page),
        Route("/ai-voice/save", ai_voice_save, methods=["POST"]),
        Route("/watch/clips", member_clips_page),
        Route("/watch/clips/take", member_clip_take, methods=["POST"]),
        Route("/watch/clips/redeem", member_clip_redeem, methods=["POST"]),
        Route("/watch/clips/search", member_clip_search, methods=["POST"]),
        Route("/watch/clips/rank", member_clip_rank, methods=["POST"]),
        Route("/watch/clips/submit", member_clip_submit, methods=["POST"]),
        Route("/top-channels", ytchannels_page),
        Route("/top-channels/action", ytchannels_action, methods=["POST"]),
        Route("/watch/top-channels", member_ytchannels_page),
        Route("/clip-finder", clipfinder_page),
        Route("/clip-finder/topic", clipfinder_topic, methods=["POST"]),
        Route("/clip-finder/clip", clipfinder_clip, methods=["POST"]),
        Route("/clip-finder/rank", clipfinder_rank, methods=["POST"]),
        Route("/sfx", sfx_admin_page),
        Route("/sfx/upload", sfx_upload, methods=["POST"]),
        Route("/sfx/edit", sfx_edit, methods=["POST"]),
        Route("/sfx/categories", sfx_categories_save, methods=["POST"]),
        Route("/watch/sfx", member_sfx_page),
        Route("/watch/sfx/{sid:int}/{kind:str}", member_sfx_file),
        Route("/files", files_admin_page),
        Route("/files/upload", files_upload, methods=["POST"]),
        Route("/files/categories", files_categories_save, methods=["POST"]),
        Route("/files/repost", files_repost, methods=["POST"]),
        Route("/files/delete", files_delete, methods=["POST"]),
        Route("/files/history/clear", files_history_clear, methods=["POST"]),
        Route("/watch/files", member_files_page),
        Route("/watch/files/{fid:int}/download", member_file_download),
        Route("/security/verifier/approve", security_verifier_approve, methods=["POST"]),
        Route("/security/notify", security_notify_save, methods=["POST"]),
        Route("/redeem-kick/run", redeem_kick_run, methods=["POST"]),
        Route("/redeem-kick/cancel", redeem_kick_cancel, methods=["POST"]),
        Route("/partnership", partnership_dashboard),
        Route("/partnership/publish", partnership_publish, methods=["POST"]),
        Route("/whop-rules-auto/save", whop_rules_auto_save, methods=["POST"]),
        Route("/uploads", uploads),
        Route("/antinuke", antinuke_page),
        Route("/antinuke/save", antinuke_save, methods=["POST"]),
        Route("/antinuke/spam", antispam_save, methods=["POST"]),
        Route("/links", links_page),
        Route("/links/save", links_save, methods=["POST"]),
        Route("/links/invites", links_invites, methods=["POST"]),
        Route("/unsent", unsent_page),
        Route("/unsent/save", unsent_save, methods=["POST"]),
        Route("/unsent/channel", unsent_channel_save, methods=["POST"]),
        Route("/status", status_page),
        Route("/status/save", status_save, methods=["POST"]),
        Route("/status/channel", status_channel_save, methods=["POST"]),
        Route("/status.json", status_data),
        Route("/ip-locator", ip_locator_page, methods=["GET"]),
        Route("/ip-locator", public_ip_verify_submit, methods=["POST"]),
        Route("/ip-locator/lookup", ip_lookup),
        Route("/api/ip-locator/live", ip_locator_live),
        Route("/device-logs", device_logs_page),
        Route("/api/device-logs", device_logs_ingest, methods=["POST"]),
        Route("/api/android-logcat", android_logcat_ingest, methods=["POST"]),
        Route("/android-logcat", android_logcat_page),
        Route("/security", security_page_v2),
        Route("/security/tag-ban/save", security_tag_ban_save, methods=["POST"]),
        Route("/security/gate", security_gate, methods=["POST"]),
        Route("/security/log", security_log, methods=["POST"]),
        Route("/security/approve-web", security_approve_web, methods=["POST"]),
        Route("/security/panel", security_panel_post, methods=["POST"]),
        Route("/security/panel/remove", security_panel_remove, methods=["POST"]),
        Route("/security/reset", security_reset, methods=["POST"]),
        Route("/security/decide", security_decide, methods=["POST"]),
        Route("/security/verify", security_verify, methods=["POST"]),
        Route("/security/resend", security_resend, methods=["POST"]),
        Route("/member-trace", member_trace_page),
        Route("/website-accounts", website_accounts_page),
        Route("/members", members_page),
        Route("/member", member_history),
        Route("/member/warn", member_warn, methods=["POST"]),
        Route("/bans", bans_page),
        Route("/member/ban", member_ban, methods=["POST"]),
        Route("/member/unwarn", member_unwarn, methods=["POST"]),
        Route("/member/export", member_export),
        Route("/name-history", name_history_page),
        Route("/commands", commands_page),
        Route("/prompts", prompts_page),
        Route("/prompts/add", prompt_add, methods=["POST"]),
        Route("/prompts/cooldown", prompt_cooldown_save, methods=["POST"]),
        Route("/prompts/spam", prompt_spam_settings, methods=["POST"]),
        Route("/prompts/lock", prompt_lock_action, methods=["POST"]),
        Route("/prompts/access-keys", toolkeys_admin, methods=["POST"]),
        Route("/member-accounts/toggle", member_account_toggle, methods=["POST"]),
        Route("/api-keys", api_keys_page, methods=["GET", "POST"]),
        Route("/api-keys/video", video_studio_settings, methods=["POST"]),
        Route("/api-keys/images", image_studio_settings, methods=["POST"]),
        Route("/api-keys/genlog", genlog_settings, methods=["POST"]),
        Route("/api-keys/env", api_env_save, methods=["POST"]),
        Route("/api-keys/prompt-creator", prompt_creator_admin, methods=["POST"]),
        Route("/members/lock", member_account_lock, methods=["POST"]),
        Route("/member-accounts/report", member_days_report, methods=["POST"]),
        Route("/member-accounts/prompt-cooldown", member_prompt_cooldown, methods=["POST"]),
        Route("/prompts/edit", prompt_edit, methods=["POST"]),
        Route("/prompts/toggle", prompt_toggle, methods=["POST"]),
        Route("/prompts/delete", prompt_delete, methods=["POST"]),
        Route("/prompts/register", reg_decide, methods=["POST"]),
        Route("/prompts/niche/add", niche_add, methods=["POST"]),
        Route("/prompts/niche/edit", niche_edit, methods=["POST"]),
        Route("/prompts/niche/toggle", niche_toggle, methods=["POST"]),
        Route("/prompts/niche/delete", niche_delete, methods=["POST"]),
        Route("/daily", daily_page),
        Route("/daily/save", daily_save, methods=["POST"]),
        Route("/daily/send", daily_send, methods=["POST"]),
        Route("/api/prompts/live", prompts_live),
        Route("/api/overview/live", overview_live),
        Route("/api/bot/live", bot_live),
        Route("/api/security/live", security_live),
        Route("/api/uploads/live", uploads_live),
        Route("/uploads/channels", uploads_channels, methods=["POST"]),
        Route("/uploads/settings", uploads_settings, methods=["POST"]),
        Route("/uploads/send", uploads_send, methods=["POST"]),
        Route("/health", health),
        Route("/manifest-admin.webmanifest", manifest_admin),
        Route("/manifest.webmanifest", manifest_site),
        Mount("/static", app=StaticFiles(directory=str(Path(__file__).parent / "static")), name="static"),
        Route("/api/public/send-code", send_code_api, methods=["POST"]),
        Route("/api/public/stats", public_stats_api),
        Route("/site", site_page),
        Route("/site/contact", site_contact_save, methods=["POST"]),
        Route("/site/save", site_save, methods=["POST"]),
        Route("/join", join_page),
        Route("/join", join_submit_1dev, methods=["POST"]),
        Route("/members/login", member_login_page),
        Route("/members/login", member_login_submit_1dev, methods=["POST"]),
        Route("/members/logout", member_logout, methods=["POST"]),
        Route("/watch", watch_page_1dev),
        Route("/watch/downloader", member_downloader, methods=["GET","POST"]),
        Route("/watch/logcat", member_global_logcat_page),
        Route("/watch/api/logcat", global_logcat_api),
        Route("/voiceover", voiceover_page_1dev),
        Route("/watch/voiceover/generate", watch_voiceover_generate_1dev, methods=["POST"]),
        Route("/watch/voiceover/logs", watch_voiceover_logs_1dev),
        Route("/watch/voiceover/voices", watch_voiceover_voices_1dev),
        Route("/watch/voiceover/eleven-voices", watch_voiceover_eleven_voices_1dev),
        Route("/video-studio", video_studio_page),
        Route("/watch/video/create", video_studio_create, methods=["POST"]),
        Route("/watch/video/status", video_studio_status),
        Route("/image-studio", image_studio_page),
        Route("/watch/image/create", image_studio_create, methods=["POST"]),
        Route("/watch/image/{iid:int}", image_studio_file),
        Route("/prompt-creator", prompt_creator_page),
        Route("/watch/prompt-creator/redeem", prompt_creator_redeem, methods=["POST"]),
        Route("/watch/prompt-creator/create", prompt_creator_create, methods=["POST"]),
        Route("/watch/prompts", member_prompt_library),
        Route("/watch/prompts/generate", member_prompt_generate, methods=["POST"]),
        Route("/watch/prompts/appeal", member_prompt_appeal, methods=["POST"]),
        Route("/watch/prompts/key", member_toolkey_redeem, methods=["POST"]),
        Route("/watch/go/{token}", magic_login_page),
        Route("/watch/go/{token}", magic_login_submit, methods=["POST"]),
        Route("/watch/feedback", watch_feedback, methods=["GET", "POST"]),
        Route("/watch/sendfeedback", watch_feedback_send, methods=["POST"]),
        Route("/viewers/feedback/delete", feedback_delete, methods=["POST"]),
        Route("/watch/imagine", watch_imagine, methods=["POST"]),
        Route("/watch/chat", watch_chat, methods=["POST"]),
        Route("/watch/imagine/key", watch_imagine_key, methods=["POST"]),
        *autoedit.routes(),
        Route("/watch/aivideo/create", aivideo_create_1dev, methods=["POST"]),
        Route("/watch/aivideo/file/{filename}", aivideo_file_1dev),
        Route("/watch/aivideo/status/{job_id}", aivideo_status_1dev),
        Route("/watch/aivideo/delete/{filename}", aivideo_delete_1dev, methods=["POST"]),
        Route("/videos/imagine", imagine_settings_save, methods=["POST"]),
        Route("/videos/chat", chat_settings_save, methods=["POST"]),
        Route("/watch/ping", watch_ping_1dev, methods=["POST"]),
        Route("/viewers", viewers_page),
        Route("/denied", denied_page),
        Route("/banned", banned_page),
        Route("/joins", joins_page),
        Route("/prompt-log", prompt_log_page),
        Route("/logcat", global_logcat_page),
        Route("/api/logcat", global_logcat_api),
        Route("/reports/channel", report_channel_save, methods=["POST"]),
        Route("/api/viewers/live", viewers_live),
        Route("/videos", videos_page),
        Route("/videos/add", video_add_and_announce, methods=["POST"]),
        Route("/videos/edit", video_edit, methods=["POST"]),
        Route("/videos/toggle", video_toggle, methods=["POST"]),
        Route("/videos/delete", video_delete, methods=["POST"]),
        Route("/videos/watermark", video_wm_save, methods=["POST"]),
        Route("/videos/strict", video_strict_toggle, methods=["POST"]),
        Route("/videos/resource/add", resource_add_and_announce, methods=["POST"]),
        Route("/videos/resource/edit", resource_edit, methods=["POST"]),
        Route("/videos/resource/toggle", resource_toggle, methods=["POST"]),
        Route("/videos/resource/delete", resource_delete, methods=["POST"]),
        Route("/member-accounts", member_accounts_page),
        Route("/member-accounts/reset-key", member_reset_key, methods=["POST"]),
        Route("/members/reset-password", member_reset_password, methods=["GET", "POST"]),
        Route("/videos/member-device-reset", member_device_reset, methods=["POST"]),
        Route("/videos/member-set-password", member_set_password, methods=["POST"]),
        Route("/videos/member-device-reset-all", member_device_reset_all, methods=["POST"]),
        Route("/videos/one-device", one_device_toggle, methods=["POST"]),
        Route("/videos/member-delete", member_delete, methods=["POST"]),
        Route("/v/r/{token}", reg_verify_page),
        Route("/v/r/{token}", reg_verify_submit, methods=["POST"]),
        Route("/v/{token}", verify_page),
        Route("/v/{token}", verify_submit, methods=["POST"]),
        Route("/security/phone", security_phone, methods=["POST"]),
    ],
    # Session first (outermost) so the gates below can see who is logged in.
    middleware=[Middleware(SessionMiddleware, secret_key=SECRET_KEY),
                Middleware(MaintenanceGate),          # maintenance mode: members see the notice
                Middleware(DiscordBanWebsiteGate)],   # banned Discord members lose website access
    lifespan=lifespan,
)

# Apply the production secret-path router; without this wrapper the declared
# AdminPath class is inert and every non-root public/admin URL returns 404.
app = AdminPath(app)
