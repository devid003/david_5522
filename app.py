"""Admin dashboard + Discord bot in ONE process (so one Render service runs both)."""
import asyncio
import contextlib
import csv
import datetime as dt
import hashlib
import hmac
import io
import logging
import os
import re
import html as _html_mod
import json
import urllib.error
import urllib.parse
import urllib.request
from html import escape as html_escape
import secrets
import shutil
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.templating import Jinja2Templates
from starlette.staticfiles import StaticFiles

load_dotenv()
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("panel")

import db  # noqa: E402
import gateway  # noqa: E402  (website gateway: account + Discord link + owner approval)
import webtimes  # noqa: E402  (upload times + USD/PHP for the member website)
import activity  # noqa: E402  (owner's secret-link member activity page)
import bridge  # noqa: E402  (talks to the Discord bot on Vercel)
import videoskill  # noqa: E402  (raw video -> Claude skill)
import dbimport  # copy an old database into the current one
import databases  # the owner's databases (Neon, Supabase, ...) with how full each one is
import shield
import autoclipper  # free auto clipper: Render + Neon + GitHub Actions worker + Discord DM
import namehist  # Discord name history per member (catches name-changers)
import promptmeta  # noqa: E402  (prompt origin: original / leaked from someone)
import filehub  # noqa: E402  (file uploads: dashboard upload, Discord post, member downloads)
import sfx  # noqa: E402  (SFX library: searchable sound effects and background music)
import clipfinder  # noqa: E402  (auto clip finder: YouTube search topics saved to the database)
import ytchannels  # noqa: E402  (top YouTube channels by niche)
import mailer  # noqa: E402  (sends feedback email via Resend HTTP API, SMTP fallback)
import prompts as promptlib  # noqa: E402
import autoedit  # noqa: E402  (Auto edit: whole videos from a niche, for members the owner picks)
import aivideo  # noqa: E402 (free AI text-to-video via Hugging Face free credits)
import voice_over  # noqa: E402  (free keyless voice-over studio)
import video_ai  # noqa: E402  (AI video studio, Agnes AI)
import image_ai  # noqa: E402  (AI image studio, Cloudflare Workers AI)
import prompt_creator  # noqa: E402  (video -> prompts, Google Gemini)
import slotkeys  # noqa: E402  (first-come slot keys for the Discord server)
import chatbox  # noqa: E402  (members' AI chat)
import studio  # noqa: E402  (Studio Link: Blender / Roblox Studio driven from the website)
import studio_auto  # noqa: E402
import studio_video  # noqa: E402
import studio_assets  # noqa: E402
import memskills
import gdrive
import topup
import credits  # noqa: E402  (Skill video credits)
import toolkeys  # noqa: E402  (DAVID_5522-xxxxxxxx access keys for member tools)
import apikeys  # noqa: E402
import public_tools  # noqa: E402  (public Auto Clip / Studio Link / Auto Edit, separate from members)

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

# Slow outside calls (AI chat, image/video/prompt AI) get their own threads, so many people using AI
# at once never block the quick page/database work everyone else is waiting on.
import concurrent.futures as _cf
import functools as _ft
_SLOW = _cf.ThreadPoolExecutor(max_workers=24, thread_name_prefix="slow")


async def run_slow(fn, *a, **k):
    return await asyncio.get_running_loop().run_in_executor(_SLOW, _ft.partial(fn, *a, **k))


_DB_DOWN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Be right back</title></head><body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0d14;color:#eef0fb;font:15px/1.6 system-ui,sans-serif">
<div style="max-width:440px;padding:28px;text-align:center"><div style="font-size:44px">🛠️</div><h1 style="font-size:22px;margin:8px 0">Be right back</h1>
<p style="color:#9aa6bc">The website can't reach its database right now. Please try again in a few minutes.</p></div></body></html>"""


async def health_db(request):
    """/health/db: says whether the main database answers (for the owner and UptimeRobot)."""
    try:
        await run(db.get_setting, "site_maintenance", "0")
        return PlainTextResponse("db ok (FAILOVER backup)" if getattr(db, "FAILOVER_ACTIVE", False) else "db ok")
    except Exception as e:  # noqa: BLE001
        return PlainTextResponse(f"db error: {type(e).__name__}: {str(e).splitlines()[0][:200]}", status_code=503)


# ---------- one-tap switches: close account creation, and maintenance per member feature ----------
# key, name, pages (GET is blocked on these), start-tool (the shared video "start" checks this)
FEATURES = [
    ("skill-video", "🎬 Skill video", ("/watch/skill-video",)),
    ("animation", "🧸 Animation", ("/watch/animation",)),
    ("explainer", "✏️ Explainer video", ("/watch/explainer",)),
    ("studio", "🧩 Studio Link", ("/watch/studio", "/bridge/studio")),
    ("long-form", "🎞 Long Form", ("/watch/long-form",)),
    ("autoclip", "✂️ Auto clip", ("/watch/autoclip",)),
    ("autoedit", "🔥 Auto edit", ("/watch/autoedit-pro",)),
    ("chat", "💬 AI Chat", ("/watch/chat",)),
    ("prompts", "🧠 Prompts", ("/watch/prompts",)),
    ("voiceover", "🎙 Voice-over", ("/voiceover", "/watch/voiceover")),
    ("prompt-creator", "✍️ Prompt creator", ("/prompt-creator",)),
    ("image", "🖼 Image AI", ("/image-studio", "/watch/image")),
    ("video-ai", "🎥 Video AI", ("/video-studio",)),
    ("clips", "🎞 Clips", ("/watch/clips",)),
    ("sfx", "🔊 SFX", ("/watch/sfx",)),
    ("files", "📁 Files", ("/watch/files",)),
]
FEATURE_NAME = {k: n for k, n, _ in FEATURES}
_AC_SHARED = ("/watch/autoclip/",)            # start / upload / load are shared by several video pages: checked per tool instead
_FSW = {"at": 0.0, "off": set(), "signup_closed": False}


def feature_switches(fresh: bool = False) -> dict:
    """Which features are in maintenance, and whether new accounts are closed (cached a few seconds)."""
    if fresh or time.time() - _FSW["at"] > 5:
        vals = db.get_settings(["feature_maint", "signup_closed"])
        try:
            off = set(json.loads(vals["feature_maint"] or "[]"))
        except ValueError:
            off = set()
        _FSW.update(at=time.time(), off={k for k in off if k in FEATURE_NAME},
                    signup_closed=vals["signup_closed"] == "1")
    return _FSW


def feature_down(key: str) -> bool:
    return key in feature_switches()["off"]


def feature_of_path(path: str):
    if path.startswith(_AC_SHARED):
        return None
    for k, _n, pages in FEATURES:
        for p in pages:
            if path == p or path.startswith(p + "/"):
                return k
    return None


def _maint_page(key: str) -> str:
    name = html_escape(FEATURE_NAME.get(key, "This feature"))
    return _maintenance_page(f"{name} is under maintenance",
        ["<p class='c'>We're improving this feature right now. Please check back soon — your other tools still work.</p>",
         "<p style='text-align:right;font-style:italic;color:#ffc46b'>At your service, <b>david_5522</b></p>"],
        back="/watch")



def _maintenance_page(title: str, lines: list, back: str = "") -> str:
    """Animated maintenance notice (pure CSS, no external assets): spinning gears,
    floating orbs, a working progress bar and an auto-retry countdown that reloads
    the page by itself once maintenance may be over."""
    body = "".join(f"<p>{x}</p>" for x in lines)
    back_html = (f"<a class='btn' href='{back}'>Back</a>" if back else "")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>{title}</title><style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;overflow:hidden;
background:radial-gradient(900px 500px at 20% 0%,#2a1a5e55,transparent),radial-gradient(800px 500px at 90% 100%,#ff2d9526,transparent),#07060d;
color:#f3efff;font:16px/1.65 Inter,system-ui,sans-serif;padding:24px}}
.orb{{position:fixed;border-radius:50%;filter:blur(2px);opacity:.5;animation:float 9s ease-in-out infinite}}
.o1{{width:120px;height:120px;left:6%;top:12%;background:radial-gradient(circle at 35% 35%,#7c5cff,#2a1a5e)}}
.o2{{width:70px;height:70px;right:10%;top:20%;background:radial-gradient(circle at 35% 35%,#ff2d95,#5e1038);animation-delay:-3s}}
.o3{{width:46px;height:46px;right:18%;bottom:14%;background:radial-gradient(circle at 35% 35%,#ffb347,#6b3d00);animation-delay:-6s}}
@keyframes float{{0%,100%{{transform:translateY(0)}}50%{{transform:translateY(-26px)}}}}
main{{position:relative;width:min(680px,100%);background:#141021e8;border:1px solid #ffb34766;border-radius:22px;
padding:clamp(24px,5vw,44px);text-align:center;box-shadow:0 24px 80px #000a,0 0 60px #ffb34714;
animation:pop .5s cubic-bezier(.16,1,.3,1) both}}
@keyframes pop{{from{{opacity:0;transform:translateY(24px) scale(.96)}}}}
.gears{{font-size:54px;line-height:1;display:flex;justify-content:center;gap:2px}}
.gears span{{display:inline-block;animation:spin 5s linear infinite}}
.gears span:last-child{{font-size:38px;margin-top:22px;animation:spinr 4s linear infinite}}
@keyframes spin{{to{{transform:rotate(360deg)}}}}@keyframes spinr{{to{{transform:rotate(-360deg)}}}}
h1{{margin:14px 0 8px;font-size:clamp(22px,4vw,30px);color:#ffc46b;letter-spacing:.03em}}
p{{margin:0 0 12px;color:#d9d2ee;text-align:left}}p.c{{text-align:center}}
.bar{{height:10px;border-radius:99px;background:#ffffff14;overflow:hidden;margin:20px 0 8px}}
.bar i{{display:block;height:100%;width:40%;border-radius:99px;background:linear-gradient(90deg,#ff2d95,#7c5cff,#ffb347);
animation:work 1.6s ease-in-out infinite alternate}}
@keyframes work{{from{{transform:translateX(-60%)}}to{{transform:translateX(220%)}}}}
.dots::after{{content:"";animation:dots 1.4s steps(4) infinite}}
@keyframes dots{{0%{{content:""}}25%{{content:"."}}50%{{content:".."}}75%{{content:"..."}}}}
.btn{{display:block;margin-top:16px;padding:12px;border-radius:12px;background:linear-gradient(90deg,#ff2d95,#7c5cff);
color:#fff;font-weight:800;text-decoration:none}}
small{{color:#9a8fc0}}
@media (prefers-reduced-motion:reduce){{*{{animation:none!important}}}}
</style></head><body><div class="orb o1"></div><div class="orb o2"></div><div class="orb o3"></div>
<main><div class="gears"><span>⚙️</span><span>⚙️</span></div><h1>{title}</h1>{body}
<div class="bar"><i></i></div>
<p class="c"><small>Working on it<span class="dots"></span> this page retries by itself in <b id="cd">30</b>s</small></p>
{back_html}</main>
<script>var n=30;setInterval(function(){{n--;var e=document.getElementById('cd');if(e)e.textContent=Math.max(n,0);
if(n<=0)location.reload();}},1000);</script></body></html>"""


def _wants_html(request) -> bool:
    """True for a browser page visit (show the animated page), False for fetch/API
    calls (they get the short JSON reason instead of raw JSON in the browser)."""
    if request.method != "GET":
        return False
    if request.headers.get("sec-fetch-mode") == "navigate":
        return True
    return "text/html" in request.headers.get("accept", "")


class FeatureMaintGate(BaseHTTPMiddleware):
    """A feature the owner switched to maintenance: its pages show a notice, its requests get a short JSON reason."""

    async def dispatch(self, request, call_next):
        # The owner/admin is never locked out by maintenance: he must be able
        # to open the dashboard (and test the feature) to switch it back off.
        if request.session.get("auth") is True:
            return await call_next(request)
        key = feature_of_path(request.url.path)
        if key and await run(feature_down, key):
            if _wants_html(request):
                return HTMLResponse(_maint_page(key), status_code=503, headers={"Cache-Control": "no-store"})
            return JSONResponse({"ok": False, "error": "maintenance",
                                 "message": f"{FEATURE_NAME[key]} is under maintenance. Please try again later."}, status_code=503)
        return await call_next(request)


_REMEMBER = 30 * 86400          # "Remember me": stay logged in 30 days (renewed while they keep using the site)
_NO_REMEMBER = 12 * 3600        # not ticked: logged out after 12 hours
_ADMIN_MAX = 14 * 86400         # admin logins keep their old 14-day limit


class SessionLimits(BaseHTTPMiddleware):
    """Members who tick "Remember me" stay logged in (sliding 30 days); others are logged out after 12 hours."""

    async def dispatch(self, request, call_next):
        s = request.scope.get("session")
        if s is not None:
            now = time.time()
            if s.get("member"):
                exp = s.get("mexp")
                if exp is None:                                   # logged in before this existed: treat as remembered
                    s["mexp"], s["mrem"] = now + _REMEMBER, True
                elif now > float(exp):
                    for k in ("member", "mexp", "mrem"):
                        s.pop(k, None)
                elif s.get("mrem") and float(exp) < now + _REMEMBER - 86400:
                    s["mexp"] = now + _REMEMBER                    # renew at most once a day
            if s.get("authed"):
                since = s.setdefault("a_since", now)
                if now - float(since) > _ADMIN_MAX:
                    s.pop("authed", None)
                    s.pop("a_since", None)
        return await call_next(request)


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
        if path.startswith("/health"):
            return await call_next(request)
        # Authenticated admin: fully exempt from site maintenance. The old
        # exact-match allowlist kept locking the owner out of dashboard
        # subpages that were not listed (and /prompts), so he could not
        # reliably reach the switch to turn maintenance off.
        if request.session.get("auth") is True:
            return await call_next(request)
        path = path.rstrip("/") or "/"
        try:
            maintenance_on = await run(db.get_setting, "site_maintenance", "0") == "1"
        except Exception as e:  # noqa: BLE001  (main database unreachable / full / expired)
            log.error("main database error: %s", e)
            return HTMLResponse(_DB_DOWN_PAGE, status_code=503)
        # Keep only the admin control panel available to authenticated admins.
        admin_paths = {
            "/", "/dashboard", "/activity/new-link", "/gateway-admin", "/gateway-admin/settings", "/gateway-admin/decide", "/gateway-admin/unlinked", "/gateway-admin/linked-role", "/gateway-admin/ban", "/gateway-admin/unban", "/gateway-admin/unban-device", "/gateway-admin/switch", "/gateway-admin/nick", "/gateway-admin/bot", "/bot-token/save", "/commands/resync", "/commands/toggle", "/admin-home", "/login", "/logout", "/bot-config", "/bot-config/save","/usage", "/usage.csv", "/servers/add", "/servers/remove",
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
                     "/videos/one-device", "/videos/member-delete", "/member-accounts", "/member-accounts/reset-key", "/member-accounts/toggle", "/api-keys", "/vyro-test", "/api-keys/video", "/api-keys/images", "/api-keys/genlog", "/api-keys/env", "/api-keys/prompt-creator", "/members/lock", "/member-accounts/report", "/member-accounts/prompt-cooldown", "/member-accounts/signup-cooldown", "/member-accounts/credits", "/videos/imagine",
                     "/videos/chat"
        }
        # Not logged in as admin here (admins returned above). Admin/dashboard
        # paths stay reachable so the owner can log in during maintenance;
        # those handlers auth-check themselves. Prefix-aware, so dashboard
        # subpages (e.g. /gateway-admin/anything, /dashboard/...) are not
        # blocked just for missing from the exact-match list.
        def _admin_path(p: str) -> bool:
            return any(p == a or (a != "/" and p.startswith(a + "/")) for a in admin_paths)

        public_info = path in {"/about", "/contact", "/guides", "/privacy", "/terms", "/ads.txt", "/robots.txt", "/sitemap.xml", "/.well-known/discord"} or path.startswith("/guides/") or (request.method == "GET" and (path == "/tools" or path.startswith("/tools/")))
        if maintenance_on and not public_info and not _admin_path(path) and not path.startswith(("/static/", "/a/")):
            if not _wants_html(request):
                return JSONResponse({"ok": False, "message": "The website is under maintenance. Please try again later."}, status_code=503)
            page = _maintenance_page("OFFICIAL MAINTENANCE NOTICE", [
                "<p><strong>Subject: Temporary Server Maintenance and Service Interruption</strong></p>",
                "<p>Dear Users,</p>",
                "<p>We would like to formally inform everyone that our server is currently undergoing scheduled maintenance to implement system improvements, perform technical updates, and ensure the overall stability, security, and reliability of our platform.</p>",
                "<p>During this maintenance period, certain website features and services may be temporarily unavailable or experience interruptions.</p>",
                "<p>Our technical team is working to complete the necessary procedures as efficiently as possible. Full access will be restored once all maintenance activities and system verification have been completed.</p>",
                "<p>We sincerely apologize for any inconvenience this temporary interruption may cause. We appreciate your patience, cooperation, and continued support.</p>",
                "<p>A separate announcement will be provided once the maintenance has been completed and the server is fully operational.</p>",
                "<p>Thank you for your understanding.</p>",
                "<p><strong>Respectfully,</strong><br><strong>David_5522</strong></p>"])
            return HTMLResponse(page, status_code=503, headers={"Cache-Control": "no-store"})
        return await call_next(request)


_REMOTE_CACHE = {"at": 0.0, "data": None}








BOT_STATUS = {"ms": None, "online": False, "at": 0.0}   # filled by the ping loop (website -> Vercel bot -> Discord)


def shell_context(request) -> dict:
    """Bot status shown on every page."""
    return {
        "nav_path": request.url.path,
        "nav_bot_ping": BOT_STATUS["ms"] if BOT_STATUS["online"] else None,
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
OWNER_IDS = gateway.OWNER_IDS


# ---------- helpers ----------
def authed(request) -> bool:
    return request.session.get("auth") is True


# ---- owner devices: the owner's own phone / PC stay logged in (admin + member side) ----
_OWN_COOKIE = "own_dev"
_OWN_CACHE: dict = {"at": 0.0, "list": []}


def _own_list(fresh: bool = False) -> list:
    if fresh or time.time() - _OWN_CACHE["at"] > 30:
        try:
            _OWN_CACHE["list"] = json.loads(db.get_setting("owner_devs", "[]") or "[]")
        except ValueError:
            _OWN_CACHE["list"] = []
        _OWN_CACHE["at"] = time.time()
    return _OWN_CACHE["list"]


def _own_save(lst: list) -> None:
    db.set_setting("owner_devs", json.dumps(lst[-10:]))
    _OWN_CACHE.update(at=time.time(), list=lst[-10:])


def _own_hash(tok: str) -> str:
    import hashlib
    return hashlib.sha256(("own:" + tok).encode()).hexdigest()


def _own_known(tok: str) -> bool:
    if not (30 <= len(tok or "") <= 100):
        return False
    h = _own_hash(tok)
    return any(hmac.compare_digest(h, d.get("h", "")) for d in _own_list())


def _own_add(label: str) -> str:
    tok = secrets.token_urlsafe(40)
    lst = [d for d in _own_list(True)]
    lst.append({"h": _own_hash(tok), "label": label[:80], "at": int(time.time())})
    _own_save(lst)
    return tok


def _own_forget(h: str = "") -> None:
    _own_save([d for d in _own_list(True) if h and d.get("h") != h])


_OWNM: dict = {"at": 0.0, "v": ""}


def _owner_member() -> str:
    if time.time() - _OWNM["at"] < 60:
        return _OWNM["v"]
    _OWNM.update(at=time.time(), v=_owner_member_find())
    return _OWNM["v"]


def _owner_member_find() -> str:
    """The owner's own website (member) account: set by hand, or the one linked to an owner Discord ID."""
    name = db.get_setting("owner_member", "")
    if name:
        return name
    try:
        for r in gateway.list_requests(None, 100000):
            if r.discord_user_id and int(r.discord_user_id) in OWNER_IDS:
                return r.username
        for u in db.list_web_users(100000):
            if u.discord_user_id and int(u.discord_user_id) in OWNER_IDS:
                return u.username
        # None yet: make the owner's own member account (no sign-up, no gateway, no password to remember).
        if OWNER_IDS:
            for name in ("owner", "devinity-owner", "owner-" + secrets.token_hex(2)):
                if db.create_web_user(name, _hash_pw(secrets.token_urlsafe(24)), int(sorted(OWNER_IDS)[0]), "Owner"):
                    db.set_setting("owner_member", name)
                    log.info("made the owner's member account: %s", name)
                    return name
    except Exception as e:  # noqa: BLE001
        log.warning("owner member account: %s", e)
    return ""


class OwnerDevice(BaseHTTPMiddleware):
    """A remembered owner device is logged in automatically on the owner panel and on the member pages."""
    async def dispatch(self, request, call_next):
        tok = request.cookies.get(_OWN_COOKIE, "")
        if tok and (not request.session.get("auth") or not request.session.get("member")) \
                and await run(_own_known, tok):
            request.session["auth"] = True
            if not request.session.get("member"):
                m = await run(_owner_member)
                if m:
                    request.session["member"] = m
        return await call_next(request)


_PRIM: dict = {"at": 0.0, "v": ""}


def _primary_site() -> str:
    """The main website for members (the VPS). Render keeps only the owner panel."""
    if not os.getenv("RENDER"):
        return ""
    if time.time() - _PRIM["at"] > 60:
        _PRIM.update(at=time.time(), v=(db.get_setting("primary_site", "") or "").rstrip("/"))
    return _PRIM["v"]


class PrimarySiteRedirect(BaseHTTPMiddleware):
    """On Render, members are sent to the main site, so uploads, videos and logins all live on one server."""
    async def dispatch(self, request, call_next):
        path = request.url.path
        if request.method in ("GET", "HEAD") and not request.scope.get("via_admin_path") \
                and (path == "/" or _is_member_path(path)) and not path.startswith("/watch/owner-enter"):
            prim = await run(_primary_site)
            if prim and urllib.parse.urlsplit(prim).netloc != request.headers.get("host", ""):
                q = request.url.query
                return RedirectResponse(prim + path + ("?" + q if q else ""), status_code=302)
        return await call_next(request)


def _set_own_cookie(request, resp, tok: str) -> None:
    https = (request.headers.get("x-forwarded-proto") or request.url.scheme) == "https"
    resp.set_cookie(_OWN_COOKIE, tok, max_age=60 * 60 * 24 * 400, httponly=True, secure=https,
                    samesite="lax", path="/")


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
    """Real client address for IP bans / one-account checks.

    Behind Render or Caddy the LAST X-Forwarded-For entry is the one our own
    proxy appended, so it cannot be spoofed by the visitor sending a fake
    header (the first entry can). Only a valid IP is accepted."""
    import ipaddress
    def _valid(v: str) -> str:
        v = (v or "").strip().strip('"').strip("[]")
        try:
            return str(ipaddress.ip_address(v))
        except ValueError:
            return ""
    xff = [x for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
    if xff and (ip := _valid(xff[-1])):
        return ip[:64]
    if ip := _valid(request.headers.get("x-real-ip", "")):
        return ip[:64]
    forwarded = request.headers.get("forwarded", "")
    for part in forwarded.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key.lower() == "for" and (ip := _valid(value)):
            return ip[:64]
    return _valid(request.client.host if request.client else "")[:64]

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
            resp = redirect("/dashboard")
            if form.get("remember") and not await run(_own_known, request.cookies.get(_OWN_COOKIE, "")):
                _set_own_cookie(request, resp, await run(_own_add, _device_label(request)))
            return resp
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
    tok = request.cookies.get(_OWN_COOKIE, "")
    if tok:
        await run(_own_forget_tok, tok)
    request.session.clear()
    r = redirect("/login")
    r.delete_cookie(_OWN_COOKIE, path="/")
    return r


def _own_forget_tok(tok: str) -> None:
    h = _own_hash(tok)
    _own_save([d for d in _own_list(True) if d.get("h") != h])


async def owner_site(request):
    """Owner panel -> the owner's own member side (built-in account, no sign-up, no gateway)."""
    if not authed(request):
        return redirect("/login")
    m = await run(_owner_member)
    if not m:
        flash(request, "Add your Discord ID to OWNER_IDS first, then try again.")
        return redirect("/dashboard")
    prim = await run(_primary_site)
    if prim:                                   # hand over to the main site with a one-time pass (60 s)
        t = secrets.token_urlsafe(32)
        await run(db.set_setting, "own_hand:" + _own_hash(t), json.dumps({"m": m, "exp": time.time() + 60}))
        return RedirectResponse(prim + "/watch/owner-enter?t=" + t, status_code=302)
    request.session["member"] = m
    return redirect("/watch")


async def owner_enter(request):
    """One-time pass from the owner panel: log in the owner's own account here and remember this device."""
    t = request.query_params.get("t", "")[:100]
    key = "own_hand:" + _own_hash(t)
    try:
        d = json.loads(await run(db.get_setting, key, "") or "{}")
    except ValueError:
        d = {}
    if t:
        await run(db.set_setting, key, "")
    if not d or float(d.get("exp", 0)) < time.time() or d.get("m") != await run(_owner_member):
        return redirect("/members/login")
    request.session["member"] = d["m"]
    resp = redirect("/watch")
    if not await run(_own_known, request.cookies.get(_OWN_COOKIE, "")):
        _set_own_cookie(request, resp, await run(_own_add, "Owner · " + _device_label(request)))
    return resp


async def owner_devices_forget(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    h = str(form.get("h", ""))
    if h == "all":
        await run(_own_save, [])
    else:
        await run(_own_forget_tok_hash, h)
    flash(request, "Device forgotten. It must log in again.")
    return redirect("/dashboard#owndev")


def _own_forget_tok_hash(h: str) -> None:
    _own_save([d for d in _own_list(True) if d.get("h") != h])


# ---------- pages ----------










# ---------------- File uploads ----------------

def _site_url(request) -> str:
    if gateway.PUBLIC_URL:
        return gateway.PUBLIC_URL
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
                                           size=up.size, storage_key=up.key, in_bucket=up.storage_kind))
    flash(request, f"Uploaded {f.title} ({filehub.human_size(f.size)}). Members can download it on the website.")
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




async def files_delete(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    f = await run(filehub.remove_file, int(form.get("id") or 0))
    if f is not None:
        await run(filehub.delete_stored, f)
        flash(request, f"Deleted {f.title}.")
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
    if f.in_bucket == 1:
        url = await run(filehub.download_url, f)
        resp = RedirectResponse(url, status_code=302)
    elif f.in_bucket == 2:
        from starlette.responses import StreamingResponse
        resp = StreamingResponse(filehub.iter_stored(f), media_type="application/octet-stream",
                                 headers={"Content-Disposition": f'attachment; filename="{f.filename}"',
                                          "Content-Length": str(f.size or 0)})
    else:
        p = filehub.local_path(f)
        if p is None:
            flash(request, "That file is no longer stored on the server. Ask the admin to upload it again.")
            return redirect("/watch/files")
        from starlette.responses import FileResponse
        resp = FileResponse(p, filename=f.filename, media_type="application/octet-stream")
    _set_dev_cookie(resp, new)
    return resp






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
                              storage_key=up.key, in_bucket=up.storage_kind, source=source))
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
    if s.in_bucket == 1:
        resp = RedirectResponse(await run(sfx.url, s, download), status_code=302)
    elif s.in_bucket == 2:
        from starlette.responses import StreamingResponse
        resp = StreamingResponse(filehub.iter_stored(s), media_type=sfx.media_type(s.filename),
                                 headers={"Content-Disposition": f'{"attachment" if download else "inline"}; filename="{s.filename}"',
                                          "Content-Length": str(s.size or 0)})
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
        "chat_daily": await run(chatbox.daily_limit),
        "credits_cfg": await run(credits.cfg), "credits_cfg_lf": await run(credits.cfg, "lf"), "credits_cfg_ac": await run(credits.cfg, "ac"), "credits_cfg_ex": await run(credits.cfg, "ex"),
        "crmap_ac": await run(lambda: {u.username: credits.status(u.username, "ac") for u in db.list_web_users()}),
        "crmap": await run(lambda: {u.username: credits.status(u.username) for u in db.list_web_users()}),
        "crmap_lf": await run(lambda: {u.username: credits.status(u.username, "lf") for u in db.list_web_users()}),
        "gdmap": await run(lambda: {u.username: gdrive.status(u.username) for u in db.list_web_users()}),
        "tp_cfg": await run(topup.cfg), "tp_pending": await run(topup.pending), "tp_recent": await run(topup.recent),
        "tp_methods": topup.METHODS,
        "signup_cd": await run(gateway.active_cooldowns),
        "devices": await run(db.device_map),
        "one_device": (await run(db.get_setting, "member_one_device", "1")) != "0",
        "members": await run(db.list_web_users), "pcd": await run(db.prompt_cooldowns),
        "days": await run(lambda: {u.username: gateway.status_for(u.username, int(u.discord_user_id or 0))
                                    for u in db.list_web_users()}),
        "report_channel": await run(db.get_setting, "member_report_channel", ""),
        "pcd_default": await run(db.get_setting, "prompt_cooldown_secs", "0"),
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None)})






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
            res = ""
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
    res = "website access"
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
        # Members must never land on the owner panel.
        if request.scope.get("via_admin_path"):
            return redirect("/login")
        return redirect("/gateway" if member_authed(request) else "/members/login")
    data = await run(db.overview)
    gw = await run(gateway.counts)
    ctx = {
        "csrf": csrf_token(request),
        "flash": request.session.pop("flash", None),
        "gw": gw, "linked": await run(gateway.linked_count),
        "gw_pending": (await run(gateway.list_requests, "pending", 8)),
        "oauth_ready": await run(gateway.oauth_ready),
        "invite_set": bool(await run(gateway.invite_url)),
        "web_users": len(await run(db.list_web_users, 100000)),
        "gen24": data["gen24"],
        "tz": TZ_LABEL,
        "regs_total": data.get("regs_total", 0),
        "prompts_total": await run(db.prompt_use_total),
        "maintenance": await run(db.get_setting, "site_maintenance", "0") == "1",
        "activity_url": _site_url(request) + "/a/" + await run(activity.token),
    }
    ctx["charts"] = await run(_overview_charts, gw)
    ctx["all_members"] = await run(_overview_members)
    ctx["health"] = await run(_overview_health)
    ctx["guard"] = await run(_guard_card)
    import datetime as _dt
    ctx["own_devs"] = [{"h": d.get("h", ""), "label": d.get("label", "Device"),
                        "at": _dt.datetime.fromtimestamp(d.get("at", 0)).strftime("%Y-%m-%d %H:%M"),
                        "me": d.get("h") == _own_hash(request.cookies.get(_OWN_COOKIE, "") or "x")}
                       for d in await run(_own_list, True)]
    ctx["owner_member"] = await run(_owner_member)
    return templates.TemplateResponse(request=request, name="index.html", context=ctx)


def _overview_members() -> list:
    """Every website account with Discord, status, member ID, IP / location and device (owner only)."""
    reqs = {r.username: r for r in gateway.list_requests(None, 100000)}
    sign = gateway.signup_info()
    devs = db.device_map()
    acts = {}
    try:
        for m in activity.build().get("members", []):
            acts[m.get("username")] = m.get("last_seen_text") or m.get("last") or ""
    except Exception:  # noqa: BLE001
        pass
    out = []
    dban = {b.username for b in gateway.list_device_bans() if getattr(b, "username", "")}
    fixed = False
    for u in db.list_web_users(100000):
        r = reqs.get(u.username)
        uid0 = int((r.discord_user_id if r else 0) or u.discord_user_id or 0)
        bad = (r is not None and r.status == "rejected") or u.username in dban or gateway.is_banned(uid0, u.username)
        if bad and db.get_setting(f"gw_num:{u.username}", ""):
            db.set_setting(f"gw_num:{u.username}", "")    # rejected/banned keep no member ID
            fixed = True
        sd = sign.get(u.username)
        dv = devs.get(u.username) or {}
        out.append({"username": u.username, "discord": (r.discord_name if r else "") or (u.discord_name or ""),
                    "discord_id": str((r.discord_user_id if r else 0) or u.discord_user_id or "") if ((r and r.discord_user_id) or u.discord_user_id) else "",
                    "status": ("banned" if bad and not (r is not None and r.status == "rejected") else (r.status if r else "no Discord")),
                    "bad": bad, "num": "" if bad else db.get_setting(f"gw_num:{u.username}", ""),
                    "ip": (r.ip_address if r and r.ip_address else (sd.ip_address if sd else "")),
                    "location": (r.location if r else "") or "", "isp": (r.isp if r else "") or "",
                    "device": (sd.device if sd else "") or dv.get("label", "") or "",
                    "created": u.created_at.strftime("%Y-%m-%d") if getattr(u, "created_at", None) else "",
                    "active": bool(getattr(u, "active", True))})
    gateway.compact_numbers()                          # no gaps: IDs stay 1, 2, 3 ... in order
    for x in out:
        if not x["bad"]:
            x["num"] = db.get_setting(f"gw_num:{x['username']}", "")
    out.sort(key=lambda x: x["created"], reverse=True)
    return out


# ---- server heartbeat: each server (Render, VPS) writes its own health into the shared DB ----
SERVER_LABEL = "Render (admin)" if os.getenv("RENDER") else ("VPS · " + (os.getenv("DOMAIN") or "server"))


def _server_stats() -> dict:
    import shutil as _sh
    mem = {}
    try:
        for ln in open("/proc/meminfo"):
            k, v = ln.split(":", 1)
            mem[k] = int(v.split()[0])
    except Exception:  # noqa: BLE001
        pass
    tot = mem.get("MemTotal", 0)
    ram = round(100 * (tot - mem.get("MemAvailable", tot)) / tot) if tot else 0
    try:
        cpu = min(100, round(100 * os.getloadavg()[1] / (os.cpu_count() or 1)))   # 5-min average, never over 100 %
    except OSError:
        cpu = 0
    try:
        du = _sh.disk_usage("/")
        disk = round(100 * du.used / du.total)
    except OSError:
        disk = 0
    return {"at": time.time(), "ram": ram, "cpu": cpu, "disk": disk, "ram_mb": tot // 1024,
            "shield": shield.STATS["blocked"], "attack": time.time() < shield.STATS["attack_until"], "force": shield.STATS["force"],
            **({} if os.getenv("RENDER") else {"guard": _guard_report()})}


# ---- anti-DDoS guards: every one is really checked, and the result travels with the heartbeat to the Overview ----
_GUARD = {"test": {}, "slow": None, "slow_at": time.time() - 3600 + 90, "last": (0.0, 0, 0), "rpm": 0, "saved": 0, "day": {}}
GUARD_FILE = "/guard/status.json"          # written every minute by the VPS itself (/usr/local/bin/devinity-guard)


def _hangs_up(port: int):
    """Open a connection to our own web server and never finish the request: the guard has to hang up. None = can't tell."""
    import socket
    import ssl
    try:
        with socket.create_connection(("caddy", port), timeout=5) as c:
            if port == 443:
                x = ssl.create_default_context()           # our own server on the inside network: only the timing is tested
                x.check_hostname, x.verify_mode = False, ssl.CERT_NONE
                c = x.wrap_socket(c, server_hostname=os.getenv("DOMAIN") or "localhost")
            c.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n")
            c.settimeout(25)
            while c.recv(1024):
                pass
            return True
    except socket.timeout:
        return False
    except ConnectionResetError:
        return True
    except OSError:
        return None


def _slow_guard_works():
    r = [_hangs_up(80), _hangs_up(443)]
    return False if False in r else None if None in r else True


async def _guard_tick():
    """Every minute: requests per minute and blocked today. Every hour: attack a copy of each guard to see that it works."""
    now, g = time.time(), _GUARD
    if now - (g["test"].get("at") or 0) > 3600:
        g["test"] = await shield.self_test()
    if now - g["slow_at"] > 3600:
        g["slow_at"] = now
        g["slow"] = await run_slow(_slow_guard_works)
        if g["slow"] is not True:                    # an update may be going on: look again in 5 minutes, not in an hour
            g["slow_at"] = now - 3300
    t0, seen0, _b = g["last"]
    seen, blocked = shield.STATS["seen"], shield.STATS["blocked"]
    if t0 and now - t0 >= 5:
        g["rpm"] = round((seen - seen0) * 60 / (now - t0))
    g["last"] = (now, seen, blocked)
    if blocked != g["saved"] or not g["day"]:             # a restart must not lose the count
        def save():
            try:
                d = json.loads(db.get_setting("shield_days", "{}") or "{}")
            except ValueError:
                d = {}
            k = dt.datetime.now(TZ).strftime("%Y-%m-%d")
            d[k] = int(d.get(k, 0)) + blocked - g["saved"]
            d = {x: d[x] for x in sorted(d)[-14:]}
            db.set_setting("shield_days", json.dumps(d))
            return d
        g["day"] = await run(save)
        g["saved"] = blocked


def _guard_report() -> dict:
    host = {}
    try:
        with open(GUARD_FILE, encoding="utf-8") as f:
            host = json.load(f)
    except (OSError, ValueError):
        pass
    if not isinstance(host, dict) or time.time() - float(host.get("at") or 0) > 300:
        host = {}
    return {"host": host, "test": _GUARD["test"], "slow": _GUARD["slow"], "rpm": _GUARD["rpm"], "now": shield.blocked_now(),
            "today": _GUARD["day"].get(dt.datetime.now(TZ).strftime("%Y-%m-%d"), 0), "week": sum(v for k, v in _GUARD["day"].items() if k > (dt.datetime.now(TZ) - dt.timedelta(days=7)).strftime("%Y-%m-%d"))}


def _guard_card() -> dict:
    """For the Overview: each guard with on / off / unknown and what it is doing now."""
    try:
        keys = [n for n in json.loads(db.get_setting("srv_list", "[]") or "[]") if not n.startswith("Render")]
    except ValueError:
        keys = []
    best = {}
    for n in keys:
        try:
            d = json.loads(db.get_setting("srv:" + n, "{}") or "{}")
        except ValueError:
            continue
        if d.get("guard") and d.get("at", 0) > best.get("at", 0):
            best = d
    try:
        log_ = json.loads(db.get_setting("shield_log", "[]") or "[]")
    except ValueError:
        log_ = []
    fresh = bool(best) and time.time() - best["at"] < 300
    g = best.get("guard") or {}
    h, t = (g.get("host") or {}), (g.get("test") or {})

    def st(v):
        return "unknown" if not fresh or v is None else "on" if v else "off"

    def num(k):
        return f"{int(h.get(k) or 0):,}"
    need = "No report from the server yet. Run install.sh once on InterServer."
    rows = [
        ("Request limit", st(t.get("limit") if t else None), "Stops one person or bot that sends too many requests.",
         f"{int(g.get('now') or 0)} blocked right now"),
        ("Browser check", st(t.get("check") if t else None), "Turns on by itself when many strangers come at once. Simple bots do not pass it.",
         "ON for every new visitor now" if best.get("attack") or best.get("force") else "Ready, waiting"),
        ("Slow connection guard", st(g.get("slow")), "Hangs up on visitors who hold a connection open and never finish.", "Tested every hour"),
        ("Server firewall", st(h.get("firewall") if h else None), "Drops floods from one address before they reach the website.",
         f"{num('dropped')} packets dropped" if h else need),
        ("Kernel flood guard", st(h.get("syncookies") if h else None), "Keeps the server answering during a fake-connection (SYN) flood.",
         ("Active" if h.get("syncookies") else "Not active") if h else need),
        ("SSH guard", st(h.get("ssh") if h else None), "Blocks people who guess the server password.",
         f"{num('ssh_now')} blocked now, {num('ssh_total')} in total" if h else need)]
    on = sum(1 for r in rows if r[1] == "on")
    state = "none" if not fresh else "attack" if best.get("attack") else \
        "weak" if any(r[1] == "off" for r in rows) else "max" if best.get("force") else "partial" if on < len(rows) else "ok"
    last = log_[-1] if log_ else {}
    return {"state": state, "on": on, "total": len(rows), "rows": rows, "rpm": int(g.get("rpm") or 0) if fresh else 0,
            "today": int(g.get("today") or 0), "week": int(g.get("week") or 0), "attacks": len(log_),
            "last": (dt.datetime.fromtimestamp(last["at"], TZ).strftime("%b %d, %I:%M %p") + f" · {int(last.get('blocked') or 0):,} blocked") if last else "None recorded",
            "tested": dt.datetime.fromtimestamp(t["at"], TZ).strftime("%I:%M %p") if t.get("at") else "",
            "seen": f"{int(time.time() - best['at'])} s ago" if fresh else ""}


_VYRO_URL = "https://vyro.com/campaigns"


def _vyro_campaigns() -> list:
    """The public Vyro campaign list: [(id, title, link)]."""
    req = urllib.request.Request(_VYRO_URL, headers={"User-Agent": "Mozilla/5.0 (Devinity campaign alert; checks every 20 min)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        page = r.read().decode("utf-8", "replace")
    out, seen = [], set()
    for m in re.finditer(r'<a[^>]+href="(/campaigns/[a-z0-9-]+-([A-Za-z0-9_-]{6,12}))"[^>]*>(.*?)</a>', page, re.S):
        href, cid, inner = m.group(1), m.group(2), m.group(3)
        if cid in seen:
            continue
        seen.add(cid)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", inner)).strip()
        text = re.sub(r"\b\d+\s*(?:s|m|h|d|w|mo|y)\s+ago\b", "", text)          # "2d ago"
        text = re.sub(r"\bPer View\b", "", text)
        text = re.sub(r"(.{8,}?)\s+\1", r"\1", text)                               # the title is printed twice
        text = re.sub(r"\s{2,}", " ", text).strip()
        out.append((cid, _html_mod.unescape(text)[:160] or href.split("/")[-1], "https://vyro.com" + href))
    return out


async def _vyro_loop():
    """New Vyro campaign → a pop-up on the website for every member, and a Discord DM for members
    who are not on the website right now. Runs on the main site (VPS) only."""
    if os.getenv("RENDER"):
        return
    await asyncio.sleep(60)
    while True:
        try:
            if (await run(db.get_setting, "vyro_watch", "1")) != "0":
                camps = await run(_vyro_campaigns)
                old = set(json.loads(await run(db.get_setting, "vyro_seen", "") or "[]") or [])
                first = not old
                new = [c for c in camps if c[0] not in old]
                if camps:
                    await run(db.set_setting, "vyro_seen", json.dumps(sorted(old | {c[0] for c in camps})[-500:]))
                if new and not first:            # the very first check only remembers what is there
                    await _vyro_announce(new)
        except Exception as e:  # noqa: BLE001
            log.warning("vyro check: %s", e)
        await asyncio.sleep(1200)


async def vyro_test(request):
    """Owner check: can the server read Vyro, and does the alert reach the owner's own account (pop-up + DM)?"""
    if not authed(request):
        return redirect("/login")
    try:
        camps = await run(_vyro_campaigns)
    except Exception as e:  # noqa: BLE001
        return HTMLResponse(f"<p style='font:16px sans-serif;padding:30px'>❌ Could not read vyro.com from this server: {html_escape(str(e)[:200])}</p>")
    owner = await run(_owner_member)
    sent = ""
    if camps and owner:
        cid, title, link = camps[0]
        await run(notice_add, owner, "🎬 New Vyro campaign (test)", title, "", "vyrotest", link)
        acct = await run(db.get_web_user, owner)
        uid = int(getattr(acct, "discord_user_id", 0) or 0) or int(sorted(OWNER_IDS)[0] if OWNER_IDS else 0)
        if uid:
            ok, msg = await run(bridge.dm, uid, "🎬 New Vyro campaign (test)", f"• {title}\n{link}")
            sent = "DM sent ✅" if ok else f"DM failed: {html_escape(str(msg)[:120])}"
    seen = len(json.loads(await run(db.get_setting, "vyro_seen", "") or "[]") or [])
    rows = "".join(f"<li>{html_escape(t)}</li>" for _, t, _ in camps[:15])
    where = "this server (Render: the VPS does the checking)" if os.getenv("RENDER") else "the VPS"
    return HTMLResponse(f"<div style='font:15px/1.6 sans-serif;padding:30px;max-width:760px'><h2>Vyro check from {where}</h2>"
                        f"<p>✅ Read {len(camps)} campaigns. Remembered so far: {seen}. Test pop-up put on your member account"
                        f"{' · ' + sent if sent else ''}. Open the member site to see it.</p><ol>{rows}</ol></div>")


async def _vyro_announce(new: list) -> None:
    users = [u for u in await run(db.list_web_users, 1000) if u.active]
    for cid, title, link in new[:5]:
        for u in users:
            await run(notice_add, u.username, "🎬 New Vyro campaign", title, "", "vyro:" + cid, link)
        await run(bridge.log_line, "Vyro", f"New campaign: {title}\n{link}")
    names = "\n".join(f"• {t}" for _, t, _ in new[:5])
    for u in users:
        if not u.discord_user_id or time.time() - _SEEN.get(u.username, 0) < 900:
            continue                            # on the website now: the pop-up is enough
        try:
            await run(bridge.dm, int(u.discord_user_id), "🎬 New Vyro campaign",
                      f"{names}\n\nOpen the website to see it: {(await run(_primary_site)) or ''}/watch")
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(1.5)


_SHIELD_MSG = {"on": False, "at": 0.0, "blocked": 0}


async def _shield_tick():
    """Follow the owner's switch, and tell the owner on Discord when a flood starts and when it's over (never any address)."""
    if os.getenv("RENDER"):
        return
    shield.STATS["force"] = (await run(db.get_setting, "shield_force", "0")) == "1"
    now, m = time.time(), _SHIELD_MSG
    attack = now < shield.STATS["attack_until"]
    if attack == m["on"]:
        return
    m["on"] = attack

    def note():                                       # the Overview's attack history: when, and how much was blocked
        try:
            lst = json.loads(db.get_setting("shield_log", "[]") or "[]")
        except ValueError:
            lst = []
        if attack:
            lst.append({"at": now, "blocked": 0})
        elif lst:
            lst[-1].update(end=now, blocked=shield.STATS["blocked"] - m["blocked"])
        db.set_setting("shield_log", json.dumps(lst[-50:]))
    await run(note)
    if attack:
        m["blocked"] = shield.STATS["blocked"]
        if now - m["at"] < 1800:                    # on and off again: one message per half hour is enough
            m["told"] = False
            return
        m["at"], m["told"] = now, True
        title, text = "🛡 The website is under attack", ("Too many visitors at once. The Shield turned on by itself and is blocking them. "
                                                        "Members who are logged in can keep using the website.")
    else:
        if not m.get("told"):
            return
        title, text = "✅ The attack is over", f"The Shield blocked {shield.STATS['blocked'] - m['blocked']:,} requests. The website is back to normal."
    for uid in sorted(OWNER_IDS):
        try:
            await run(bridge.dm, int(uid), title, text)
        except Exception as e:  # noqa: BLE001
            log.warning("shield alert: %s", str(e)[:150])


async def _server_beat_loop():
    while True:
        try:
            await _shield_tick()
        except Exception as e:  # noqa: BLE001
            log.warning("shield: %s", str(e)[:150])
        if not os.getenv("RENDER"):
            try:
                await _guard_tick()
            except Exception as e:  # noqa: BLE001
                log.warning("guards: %s", str(e)[:150])
        try:
            await run(db.set_setting, "srv:" + SERVER_LABEL, json.dumps(_server_stats()))
            if not os.getenv("RENDER") and gateway.PUBLIC_URL.startswith("https://"):
                await run(db.set_setting, "primary_site", gateway.PUBLIC_URL)
            try:
                lst = json.loads(await run(db.get_setting, "srv_list", "[]") or "[]")
            except ValueError:
                lst = []
            if SERVER_LABEL not in lst:
                await run(db.set_setting, "srv_list", json.dumps((lst + [SERVER_LABEL])[-6:]))
        except Exception as e:  # noqa: BLE001
            log.warning("server heartbeat failed: %s", e)
        await asyncio.sleep(15 if time.time() < shield.STATS["attack_until"] else 60)      # during an attack: fresher numbers


def _servers_health() -> list:
    """OKAY / FINE / WARNING / DOWN for every server that sent a heartbeat."""
    out = []
    try:
        names = json.loads(db.get_setting("srv_list", "[]") or "[]")
    except ValueError:
        names = []
    for key in ["srv:" + n for n in sorted(set(names) | {SERVER_LABEL})]:
        try:
            d = json.loads(db.get_setting(key, "{}") or "{}")
        except ValueError:
            d = {}
        name = "Server · " + key[4:]
        age = time.time() - float(d.get("at") or 0)
        if not d or age > 300:
            out.append((name, "down", "No heartbeat for " + (f"{int(age // 60)} min" if d else "ever") + ". The server may be off."))
            continue
        if key[4:].startswith("Render"):
            # Render runs on a big shared machine: its RAM / CPU / disk are the whole machine's, not the admin app's,
            # so they can't make the admin look busy. Alive = OKAY.
            out.append((name, "ok", "Running · admin pages only, no videos. (Render shares one big machine, "
                                    "so its RAM / CPU numbers aren't yours.)"))
            continue
        cpu = min(100, d.get("cpu", 0))
        peak = max(d.get("ram", 0), d.get("disk", 0))
        # a busy CPU is not a dead server: CPU alone can only make it WARNING
        st = "down" if peak >= 98 else "warn" if (peak >= 85 or cpu >= 95) else "fine" if max(peak, cpu) >= 60 else "ok"
        d["cpu"] = cpu
        if d.get("helper"):
            jobs, slots, made = d.get("jobs", 0), d.get("slots", 0), d.get("done_today", 0)
            work = (f"{jobs} of {slots} videos working" + ("" if jobs else ". Idle, it starts when a member makes a video") +
                    f" · {made} made in the last 24 h" + (f", about {d.get('avg_min', 0)} min each" if made else ""))
            out.append(("Server · " + key[4:], st, f"{work} · {d.get('cores', 0)} CPU · RAM {d.get('ram', 0)}% of "
                        f"{round(d.get('ram_mb', 0) / 1024, 1)} GB · CPU {d.get('cpu', 0)}% · Disk {d.get('disk', 0)}%"))
            continue
        extra = ""
        if "shield" in d:
            extra = " · 🛡 Shield: " + ("UNDER ATTACK, blocking" if d.get("attack") else "MAX (your switch)" if d.get("force") else "on") + f" · {d['shield']} blocked"
        if key[4:].startswith("VPS ·"):            # the website's own VPS (InterServer), wherever this page runs
            try:
                if time.time() - float(db.get_setting("lite_seen", "0") or 0) < 90:
                    b = db.get_setting("lite_busy", "")
                    extra += (" · Video help: ON, " + ("editing part of a video now" if b and time.time() - float(b) < 1500
                                                      else "waiting for a video to help with"))
            except ValueError:
                pass
        out.append((name, st, f"RAM {d.get('ram', 0)}% of {round(d.get('ram_mb', 0) / 1024, 1)} GB · CPU {d.get('cpu', 0)}% · Disk {d.get('disk', 0)}%" + extra))
    out.extend(_github_health())
    return out


def _gh_slots() -> int:
    """How many GitHub servers can run at once: 20 on GitHub Free, 40 on Pro.

    Override by hand with env GH_SLOTS (survives a database change) or setting gh_slots.
    Otherwise follow the GitHub plan of the clipper token. Dave is on Pro, so when the
    plan cannot be read (fine-grained token: /user has no plan field) keep 40 instead
    of silently dropping to the Free 20, and retry soon instead of caching the miss.
    """
    for v in (os.getenv("GH_SLOTS", ""), os.getenv("CLIPPER_GH_SLOTS", ""), db.get_setting("gh_slots", "") or ""):
        if str(v).strip().isdigit():                  # set by hand
            return max(1, min(60, int(str(v).strip())))
    if time.time() - _GHPLAN["at"] > 3600:            # otherwise follow the GitHub plan (Pro = 40)
        try:
            plan = str((autoclipper._gh("GET", "/user").get("plan") or {}).get("name", "")).strip().lower()
            if not plan:
                raise ValueError("no plan in /user reply")
            _GHPLAN["n"] = 60 if plan in ("team", "enterprise") else 40 if plan == "pro" else 20
            _GHPLAN["at"] = time.time()
            log.info("GitHub plan %s -> %s servers at once", plan, _GHPLAN["n"])
        except Exception as e:  # noqa: BLE001
            _GHPLAN["at"] = time.time() - 3300        # retry in 5 min, keep the last known count
            log.warning("GitHub plan check failed (%s); keeping %s servers. Set GH_SLOTS=40 to pin it.",
                        type(e).__name__, _GHPLAN["n"])
    return _GHPLAN["n"]


_GHPLAN = {"at": 0.0, "n": 40}


def _gh_beats() -> dict:
    try:
        b = json.loads(db.get_setting("gh_beats", "{}") or "{}")
    except ValueError:
        b = {}
    return {k: v for k, v in b.items() if time.time() - float(v.get("at", 0)) < 120}


def _github_health() -> list:
    """One card per GitHub server that is working right now (Pro plan: up to 40 at once)."""
    beats = sorted(_gh_beats().values(), key=lambda v: v.get("start", 0))
    try:
        qn, qage = autoclipper.gh_queued()
    except Exception:  # noqa: BLE001
        qn, qage = 0, 0
    wait = f" · {qn} waiting for GitHub to start (longest {int(qage // 60)} min)" if qn else ""
    st0 = "warn" if (len(beats) >= _gh_slots() - 2 or qage > 300) else "ok"
    out = [("Server · GitHub", st0, f"{len(beats)} of {_gh_slots()} servers working" + wait +
            ("" if beats or qn else ". Idle, they start when a member makes a video."))]
    for i, v in enumerate(beats, 1):
        peak = max(v.get("ram", 0), v.get("disk", 0))
        cpu = min(100, v.get("cpu", 0))
        st = "down" if peak >= 98 else "warn" if (peak >= 85 or cpu >= 95) else "fine" if max(peak, cpu) >= 60 else "ok"
        role = f"helper {v['part']}" if v.get("part") else "making a video"
        mins = int((time.time() - v.get("start", time.time())) // 60)
        out.append((f"Server · GitHub #{i}", st, f"RAM {v.get('ram', 0)}% of {round(v.get('ram_mb', 0) / 1024, 1)} GB · "
                    f"CPU {cpu}% · Disk {v.get('disk', 0)}% · {role} · {mins} min"))
    return out


async def clipper_beat(request):
    """A GitHub server says how it is doing (RAM, CPU, disk) every 20 s while it works."""
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    d = await request.json()
    rid = str(d.get("run", ""))[:40]
    if not rid:
        return JSONResponse({"ok": False})

    def save():
        b = _gh_beats()
        if d.get("end"):
            b.pop(rid, None)
        else:
            old = b.get(rid, {})
            b[rid] = {"at": time.time(), "start": old.get("start", time.time()), "part": str(d.get("part", ""))[:8],
                      **{k: int(d.get(k, 0) or 0) for k in ("ram", "cpu", "disk", "ram_mb")}}
        db.set_setting("gh_beats", json.dumps(b))
    await run(save)
    return JSONResponse({"ok": True})


def _overview_health() -> list:
    """Status of each member feature: ok / warn / down, with a short reason."""
    out = _servers_health()
    niches = db.list_niches(True)
    empty = [n.label for n in niches if not db.list_prompts(n.key, True)]
    if not niches or len(empty) == len(niches):
        out.append(("Prompts", "down", "No active prompts — members get nothing"))
    elif empty:
        out.append(("Prompts", "warn", f"{len(empty)} niche(s) with no prompts: " + ", ".join(empty[:4])))
    else:
        out.append(("Prompts", "ok", f"{len(niches)} niches ready"))
    vids = db.list_videos(True)
    out.append(("Lessons", "ok" if vids else "down", f"{len(vids)} lessons live" if vids else "No active lessons"))
    gh = {}
    try:
        gh = json.loads(db.get_setting("gemini_health", "{}") or "{}")
    except ValueError:
        pass
    if not prompt_creator.ready():
        g = ("down", "Gemini API key missing")
    elif gh and not gh.get("ok"):
        g = ("down", "Last try failed: " + str(gh.get("msg", "")))
    elif gh.get("msg"):
        g = ("warn", "Busy / limit reached: " + str(gh.get("msg")))
    else:
        g = ("ok", "Working" if gh else "Key set (not used yet)")
    out.append(("Prompt Creator", *g))
    out.append(("Video → Claude skill", *g))
    if not BOT_STATUS.get("at"):
        out.append(("Discord bot", "warn", "No ping yet"))
    elif BOT_STATUS.get("online"):
        ms = BOT_STATUS.get("ms") or 0
        out.append(("Discord bot", "warn" if ms > 1500 else "ok", f"Online · {ms} ms"))
    else:
        out.append(("Discord bot", "down", "Offline · " + (BOT_STATUS.get("error") or "no answer")[:220]))
    try:
        seen = time.time() - float(db.get_setting("worker_seen", "0") or 0)
    except ValueError:
        seen = 1e9
    if seen < 1e8:
        out.append(("Video helper (VPS)", "ok" if seen < 90 else "fine" if seen < 3600 else "warn",
                    ("Busy making a video. New videos go to GitHub." if autoclipper._vps_busy() else "Free and ready for the next video") if seen < 90 else
                    "Busy making a video. New videos go to GitHub." if seen < 3600 else
                    f"Not seen for {int(seen // 3600)} h. GitHub makes all videos."))
    crdy, cwhy = autoclipper.ready()
    if not crdy:
        out.append(("Auto clipper", "down", cwhy))
    else:
        try:
            last = autoclipper.recent(5)
            bad = [j for j in last if autoclipper.as_dict(j)["status"] == "failed"]
            out.append(("Auto clipper", "warn" if last and len(bad) == len(last) else "ok",
                        f"Last jobs failing: {len(bad)}/{len(last)}" if bad else "Ready (Neon + GitHub)"))
        except Exception as e:  # noqa: BLE001
            out.append(("Auto clipper", "down", f"Neon not reachable ({type(e).__name__})"))
    try:
        dbl = [databases.main_db()] + databases.entries()
        for e in dbl:
            st = databases.status(e)
            out.append((f"DB · {e['name']}", st["state"] if st["state"] != "full" else "down",
                        f"{st['used_mb']} / {st['limit_mb']} MB ({st['pct']}%) · {st['why']}" if st["state"] != "down" else st["why"]))
    except Exception as e:  # noqa: BLE001
        log.warning("db health failed: %s", e)
    out.append(("Gateway login (Discord)", "ok" if gateway.oauth_ready() else "down",
                "Discord link works" if gateway.oauth_ready() else "Client ID/Secret missing"))
    maint = db.get_setting("site_maintenance", "0") == "1"
    out.append(("Website", "warn" if maint else "ok", "Maintenance mode is ON" if maint else "Online"))
    return out


def _overview_charts(gw: dict) -> list:
    """Data for the two circle charts on the Overview page."""
    from sqlalchemy import func as _f, select as _sel
    names = json.loads(db.get_setting("bot_member_names", "[]") or "[]")
    linked = {str(r.discord_user_id) for r in gateway.list_requests(None, 100000) if r.discord_user_id}
    no_acct = sum(1 for x in names if str(x[0]) not in linked)
    banned = len(gateway.list_bans()) + len(gateway.list_device_bans())
    msgs = int(db.get_setting("bot_msg_total", "0") or 0)
    members = [("Approved", gw.get("approved", 0), "#3ccf7a"), ("Waiting", gw.get("pending", 0), "#f5b54a"),
               ("Rejected", gw.get("rejected", 0), "#8b93a7"), ("Banned", banned, "#ef4b5f"),
               ("In Discord, no account", no_acct, "#5865f2")]
    prompts = 0
    for n in db.list_niches(False):
        prompts += len(db.list_prompts(n.key, False))
    with db.Session() as s_:
        skills = s_.scalar(_sel(_f.count()).select_from(videoskill.SkillHistory)) or 0
    data = [("Website accounts", len(db.list_web_users(100000)), "#7a85ff"), ("Prompts saved", prompts, "#49c6d8"),
            ("Prompts sent", db.prompt_use_total() or 0, "#f47742"), ("Niches", len(db.list_niches(False)), "#c06cf0"),
            ("Video skills made", skills, "#3ccf7a")]

    def pack(title, rows):
        total = sum(v for _, v, _ in rows)
        segs, at = [], 0.0
        for label, v, color in rows:
            pct = (v / total * 100) if total else 0
            segs.append({"label": label, "v": v, "color": color, "from": at, "to": at + pct})
            at += pct
        grad = ", ".join(f"{x['color']} {x['from']:.2f}% {x['to']:.2f}%" for x in segs if x["v"]) or "#ffffff14 0 100%"
        return {"title": title, "total": total, "rows": segs, "grad": grad}
    m = pack("Members", members)
    known = len(json.loads(db.get_setting("bot_known_members", "[]") or "[]"))
    total_dc = len(names) or known
    exact = db.get_setting("bot_msg_exact", "")
    m["extra"] = [("Total members in Discord", total_dc),
                  ("Total messages overall", int(exact) if exact.isdigit() else msgs)]
    m["total"] = total_dc or m["total"]
    return [m, pack("Database", data)]




_BOT_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{20,}")






async def admin_home(request):
    """Website 3 home: maintenance switch for the members website + shortcuts."""
    if not authed(request):
        return redirect("/login")
    ctx = {"csrf": csrf_token(request), "flash": request.session.pop("flash", None), "nav_path": "/admin-home",
           "maintenance": await run(db.get_setting, "site_maintenance", "0") == "1"}
    return templates.TemplateResponse(request=request, name="admin_home.html", context=ctx)
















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
    ttl = gateway.ACCESS_CODE_TTL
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
        "tk_tools": [{"tool": t, "label": l, "keys": await run(toolkeys.all_keys, t),
                      "required": await run(toolkeys.required, t)} for t, l in toolkeys.TOOLS.items()],
        "tk_summary": await run(toolkeys.summary), "tk_new": request.session.pop("tk_new", None),
        "tk_new_tool": request.session.pop("tk_new_tool", ""),
        "tk_history": await run(toolkeys.history), "tk_label": toolkeys.TOOLS,
        "tk_tab": request.query_params.get("t", "pg"),
        "tk_members": [(r.username, str(r.discord_user_id), r.discord_name) for r in await run(gateway.list_requests, "approved", 2000) if r.discord_user_id],
    })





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
    norm = gateway.normalize_access_code(code)
    binding = await run(db.access_code_binding, gateway.hash_code(norm))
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
    wu = await run(db.get_web_user_by_discord, uid)
    display_name = (getattr(wu, "discord_name", "") or str(uid))[:80]
    ok, message, number = await run(gateway.redeem_access_code_sync, code, uid, display_name, gid, ip)
    if ok:
        _bg(bridge.log_line, "codes", f"✅ Access code redeemed by **{display_name}** (<@{uid}>) · ID{number:04d}")
        request.session.pop("redeem_link", None)
        request.session["redeem_done"] = {"u": uid}
        # Explicit second committed write/readback: catches ORM/schema/route regressions
        # and avoids silently showing success while the audit field remains blank.
        code_hash = gateway.hash_code(norm)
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
        wu = await run(db.get_web_user_by_discord, for_uid)
        label = (getattr(wu, "discord_name", "") or str(for_uid))[:80]
    code = await run(gateway.new_access_code_sync, label, gid, for_uid)
    request.session["new_code"] = code
    _wu2 = await run(db.get_web_user_by_discord, for_uid)
    if _wu2 is not None:
        await run(notice_add, _wu2.username, "🔑 Your access code",
                  f"Redeem it within {gateway.ACCESS_CODE_TTL // 60} minutes. It only works for your Discord account.", code)
    if await run(bridge.ready):
        ok, msg = await run(bridge.dm, for_uid, "Your access code 🔑",
                            f"Here is your access code:\n**`{code}`**\n\nRedeem it on the website within "
                            f"{gateway.ACCESS_CODE_TTL // 60} minutes. It only works for your Discord account.")
        _bg(bridge.log_line, "codes", f"🔑 Access code made for <@{for_uid}> · DM {'sent' if ok else 'failed: ' + msg}")
        flash(request, "New access code created and sent to them by DM." if ok else
              f"New access code created, but the DM failed ({msg}). Copy it and send it yourself.")
    else:
        flash(request, "New access code created. Copy it and send it to the member yourself "
                       "(connect the Discord bot on the Gateway page to DM codes automatically).")
    return redirect(f"/codes?guild_id={gid}" if gid else "/codes")


async def _revoke_member_access(gid: int, uid: int, reason: str) -> None:
    """Remove a member's prompt + member-area access and free their device."""
    await run(db.delete_registration, gid, uid)
    wu = await run(db.get_web_user_by_discord, uid)
    if wu is not None:
        await run(db.device_reset, wu.username)   # free the one-device lock
        await run(gateway.delete, wu.username)
        await run(db.delete_web_user, wu.id)       # remove the website account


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








# ---------- verification bot (David_5522 Verifier) ----------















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









async def maintenance_toggle(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    enabled = str(form.get("enabled", "")) == "1"
    await run(db.set_setting, "site_maintenance", "1" if enabled else "0")
    flash(request, "🛠️ Maintenance mode is ON. Member pages are blocked." if enabled
          else "🟢 Maintenance mode is OFF. Member access is restored.")
    return redirect("/dashboard")




# ---------- upload-time reports ----------
UPLOAD_KINDS = [("default", "Default channel"), ("yt", "YTA reports"), ("fb", "FBA reports"),
                ("schedule", "Daily schedule"), ("fx", "USD ⇄ PHP rate")]














# ---------- anti-nuke ----------






# ---------- invite leaderboard ----------






# ---------- deleted / unsent message log ----------








# ---------- bot status / health ----------








_STATUS_SAMPLES = {"at": 0.0, "data": []}




# ---------- security (join gate) ----------
















# ---------- security v2: codes + live ----------






async def _guild_names() -> dict:
    data = await run(db.overview)
    return {s.guild_id: s.name or "Unnamed server" for s in data["servers"]}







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
        if why not in _GW_REASONS:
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
    excluded = set(OWNER_IDS)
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
        "report": None})








REPORT_PAGES = {"deny": "/denied", "ban": "/banned", "join": "/joins", "prompt": "/prompt-log", "link": "/links"}
REPORT_LABELS = {"deny": "Post each deny in", "ban": "Post each ban in", "join": "Post each new member in",
                 "prompt": "Notify each prompt in", "link": "Report blocked links in"}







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
    logs = await run(db.list_device_logs, 1500)
    server_label = (await run(db.get_setting, "site_title", "") or SITE_NAME) + " server"

    def _links():
        """Who is who: website username / IP -> (username, Discord ID, Discord name), from accounts,
        signups and Discord links, so every IP row can show the member behind it."""
        by_name, by_ip = {}, {}
        for u in db.list_web_users(100000):
            by_name[(u.username or "").lower()] = (u.username, int(u.discord_user_id or 0), u.discord_name or "")
        for r in gateway.list_requests(None, 100000):
            if r.ip_address:
                by_ip.setdefault(r.ip_address, by_name.get(r.username.lower(), (r.username, int(r.discord_user_id or 0), r.discord_name)))
        for name, d in gateway.signup_info().items():
            if d.ip_address and name.lower() in by_name:
                by_ip.setdefault(d.ip_address, by_name[name.lower()])
        return by_name, by_ip

    by_name, by_ip = await run(_links)
    member_events = {
        "login_success": "Member login", "login_failed": "Failed member login",
        "prompt_page_access": "Lessons opened", "prompt_generate": "Prompt / image generation",
        "prompt_chat": "Prompt workspace AI chat", "web_signup": "Account created",
        "web_signup_bad_inviter": "Signup: unknown inviter", "web_signup_blocked": "Second account blocked",
        "gateway_discord_linked": "Discord linked", "gateway_name_mismatch": "Wrong Discord username",
        "device_banned": "Device banned", "rawclip_take_skill": "Raw clip (Claude skill)",
        "ticket_open": "Ticket opened",
    }

    def row(ip, who, source, device, created, count=1):
        name, uid, dname = who if who else ("", 0, "")
        return {"ip": ip, "member": (name + (f" ({dname.split(' (@')[0]})" if dname and dname.split(' (@')[0] != name else "")) if name else "Unknown visitor",
                "user_id": str(uid) if uid else "", "source": source + (f" ×{count}" if count > 1 else ""),
                "device": device or "Unknown device", "guild_id": "",
                "server_name": server_label if uid else ("Not linked to Discord" if name else "—"),
                "created_at": created}

    records = []
    for item in checks:
        ip = (item.ip_address or "").strip()
        if ip:
            records.append(row(ip, (item.username or "", int(item.user_id or 0), item.username or ""), "Verification",
                               "Discord verification", item.created_at))
    for r in await run(gateway.list_requests, None, 100000):
        if r.ip_address:
            records.append(row(r.ip_address, by_name.get(r.username.lower(), (r.username, int(r.discord_user_id or 0), r.discord_name)),
                               "Discord link (gateway)", r.location or "", r.linked_at))
    grouped = {}
    for item in logs:
        ip = (item.ip_address or "").strip()
        if not ip:
            continue
        device = " · ".join(x for x in (item.platform, item.browser, item.device) if x)
        if item.event_type in member_events:
            msg = item.message or ""
            name = msg.removeprefix("Member: ").split(" | ", 1)[0].strip() if msg.startswith("Member: ") else ""
            if not name and item.event_type == "web_signup":
                name = msg.removeprefix("Website account created: ").split(" (", 1)[0].strip()
            if not name and item.event_type == "gateway_discord_linked":
                name = msg.removeprefix("Member ").split(" linked", 1)[0].strip()
            who = by_name.get(name.lower()) if name else None
            who = who or by_ip.get(ip) or ((name, 0, "") if name else None)
            if who and who[0]:
                by_ip.setdefault(ip, who)          # diagnostics from this IP belong to this member
            records.append(row(ip, who, member_events[item.event_type], device, item.created_at))
        else:
            # Browser diagnostics: one row per IP + device (newest), with a count, and the member behind that IP.
            key = (ip, device)
            g = grouped.get(key)
            if g is None:
                grouped[key] = g = {"ip": ip, "device": device, "created_at": item.created_at, "n": 0}
            g["n"] += 1
    for g in grouped.values():
        records.append(row(g["ip"], by_ip.get(g["ip"]), "Browser diagnostics", g["device"], g["created_at"], g["n"]))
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










# ---------- hide the admin panel behind a secret path ----------
ADMIN_PATH = os.getenv("ADMIN_PATH", "").strip().strip("/")
ADMIN_HOSTS = {h.strip().lower() for h in os.getenv("ADMIN_HOSTS", "").split(",") if h.strip()}
SITE_NAME = os.getenv("SITE_NAME", "Devinity")
_PUBLIC = ("/privacy", "/terms", "/tools", "/about", "/contact", "/guides", "/ads.txt", "/robots.txt", "/sitemap.xml", "/.well-known/discord", "/gateway/", "/a/", "/api/rawclips/", "/bridge/", "/bot/status.png", "/status", "/health", "/api/public/", "/api/android-logcat", "/static/", "/manifest", "/join", "/members/", "/watch", "/voiceover", "/video-studio", "/image-studio", "/prompt-creator", "/ip-locator")
_PLAIN_CSS = ("body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0f131a;color:#e6e9ef;"
              "font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}"
              ".c{text-align:center;padding:24px;max-width:420px}h1{font-size:28px;margin:0 0 8px}p{color:#9aa3b2;margin:0}")


def _plain_page(title: str, text: str) -> bytes:
    t = html_escape(title)
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
            f"content='width=device-width, initial-scale=1'><meta name='robots' content='noindex'>"
            f"<title>{t}</title><style>{_PLAIN_CSS}</style></head><body><div class='c'><h1>{t}</h1>"
            f"<p>{html_escape(text)}</p></div></body></html>").encode()


_MEMBER_EXACT = {"/gateway", "/members/login", "/members/logout", "/members/reset-password", "/join", "/manifest.webmanifest", "/voiceover", "/video-studio", "/image-studio", "/prompt-creator"}
_MEMBER_PREFIX = ("/watch", "/gateway/")


def _is_member_path(p: str) -> bool:
    return p in _MEMBER_EXACT or p == "/watch" or p.startswith(_MEMBER_PREFIX)



_MNAV = [("/watch", "📚 Lessons"), ("/watch/chat", "💬 AI Chat"), ("/watch/prompts", "🧠 Prompts"),
         ("/watch/skill-video", "🎬 Skill video"), ("/watch/animation", "🧸 Animation"), ("/watch/explainer", "✏️ Explainer video"), ("/watch/studio", "🧩 Studio Link"), ("/watch/long-form", "🎞 Long Form"), ("/watch/autoclip", "✂️ Auto clip"), ("/watch/autoedit-pro", "🔥 Auto edit"),
         ("/voiceover", "🎙 Voice-over"), ("/prompt-creator", "✍️ Prompt creator"), ("/image-studio", "🖼 Image AI"),
         ("/video-studio", "🎥 Video AI"), ("/watch/clips", "🎞 Clips"), ("/watch/sfx", "🔊 SFX"), ("/watch/files", "📁 Files")]
_MNAV_SKIP = ("/watch/chat", "/watch/go/", "/watch/api/")


def _mnav_html(path: str) -> str:
    best = max((p for p, _ in _MNAV if path == p or path.startswith(p + "/")), key=len, default="")
    try:
        down = feature_switches()["off"]
    except Exception:  # noqa: BLE001
        down = set()
    _FSW_v = _FSW.get("vgen")
    if _FSW_v is None or time.time() - _FSW.get("vgen_at", 0) > 5:
        try:
            _FSW_v = db.get_setting("vgen_on", "1") == "1"
        except Exception:  # noqa: BLE001
            _FSW_v = True
        _FSW["vgen"], _FSW["vgen_at"] = _FSW_v, time.time()
    _FSW_i = _FSW.get("igen")
    if _FSW_i is None or time.time() - _FSW.get("igen_at", 0) > 5:
        try:
            _FSW_i = db.get_setting("istudio_on", "1") == "1"
        except Exception:  # noqa: BLE001
            _FSW_i = True
        _FSW["igen"], _FSW["igen_at"] = _FSW_i, time.time()
    tabs = "".join(f'<a class="mt{" on" if p == best else ""}" href="{p}">{html_escape(t)}'
                   + (' <small style="color:#ffc46b">🛠</small>' if feature_of_path(p) in down else '') + '</a>'
                   for p, t in _MNAV if not (p == "/video-studio" and not _FSW_v)       # Video AI disabled: not in the menu
                   and not (p == "/image-studio" and not _FSW_i))
    return (f'<button id="mnavbtn" type="button" aria-label="Menu" title="Menu" onclick="document.body.classList.toggle(\'mnav-open\')">☰</button>'
            f'<div id="mnavshade" onclick="document.body.classList.remove(\'mnav-open\')"></div>'
            f'<nav id="mnav" aria-label="Features"><a class="mlogo" href="/watch" title="Devinity">D</a>{tabs}'
            f'<span class="msp"></span><a class="mout" href="/members/logout">Log out</a></nav>')


try:
    _NEON_CSS = (Path(__file__).parent / "static" / "neon.css").read_text(encoding="utf-8").replace("@import", "/* @import")\
        .replace('display=swap");', 'display=swap"); */', 1)
except OSError:
    _NEON_CSS = ""
# Inline, so the theme can never fail to load (no extra request, no cache)
_NEON_TAG = ('<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800;900&display=swap">'
             '<style id="neon-theme">' + _NEON_CSS + '</style>')


class CachedStatic(StaticFiles):
    """Pictures, fonts and versioned files (?v=) stay in the browser for a week, so pages open faster."""

    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        if r.status_code in (200, 304) and (b"v=" in scope.get("query_string", b"")
                                            or path.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif", ".woff2", ".ico"))):
            r.headers["cache-control"] = "public, max-age=604800"
        return r


class NeonTheme:
    """Gives every HTML page the Neon theme, and member pages the top feature menu."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path", "").startswith("/static"):
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        start, chunks = {}, []

        async def wrapped(msg):
            if msg["type"] == "http.response.start":
                hdr = dict((k.lower(), v) for k, v in msg.get("headers", []))
                if b"text/html" not in hdr.get(b"content-type", b"") or hdr.get(b"content-encoding"):
                    start["pass"] = True
                    return await send(msg)
                start["msg"] = msg
                return
            if start.get("pass") or "msg" not in start or msg["type"] != "http.response.body":
                return await send(msg)
            chunks.append(msg.get("body", b""))
            if msg.get("more_body"):
                return
            body = b"".join(chunks)
            try:
                text = body.decode("utf-8")
                if "</head>" in text and 'id="neon-theme"' not in text:
                    text = text.replace("</head>", _NEON_TAG + "</head>", 1)
                    sess = scope.get("session") or {}
                    if sess.get("member") and _is_member_path(path) and "studio-skin" not in text \
                            and path not in ("/members/login", "/members/reset-password", "/gateway", "/join"):
                        text = text.replace("</head>", '<link rel="stylesheet" href="/static/studio-skin.css?v=4"></head>', 1)
                    if sess.get("member") and _is_member_path(path) and not path.startswith(_MNAV_SKIP) \
                            and path not in ("/members/login", "/members/reset-password", "/gateway", "/join") \
                            and not path.startswith("/gateway/") and "<body" in text:
                        i = text.index(">", text.index("<body")) + 1
                        text = text[:i] + _mnav_html(path) + text[i:]
                        text = text.replace("<body", '<body data-mnav="1"', 1)
                        text = text.replace("</head>", "<script>document.addEventListener('DOMContentLoaded',function(){document.body.classList.add('has-mnav')})</script></head>", 1)
                body = text.encode("utf-8")
            except Exception:  # noqa: BLE001
                pass
            m = start["msg"]
            m["headers"] = [(k, v) for k, v in m.get("headers", []) if k.lower() != b"content-length"] + \
                [(b"content-length", str(len(body)).encode())]
            await send(m)
            await send({"type": "http.response.body", "body": body, "more_body": False})

        await self.app(scope, receive, wrapped)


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
            await send({"type": "http.response.start", "status": 302, "headers": [(b"location", b"/members/login"), (b"cache-control", b"no-store"), (b"content-length", b"0")]})
            await send({"type": "http.response.body", "body": b""})
            return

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




# ---------- device verification page (public link from the DM) ----------





# ---------- members directory + history ----------
def _one_guild_id():
    ids = sorted(db.allowed_guild_ids())
    return ids[0] if ids else 0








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
           "origins": await run(promptmeta.origins, [p.id for p in rows]),
           "prompt_meta": {p.id: {"created": (p.created_at.replace(tzinfo=dt.timezone.utc) if p.created_at and p.created_at.tzinfo is None else p.created_at).astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "best": _us_posting_recommendation(p.created_at.replace(tzinfo=dt.timezone.utc) if p.created_at and p.created_at.tzinfo is None else p.created_at)} for p in rows}}
    ctx.update(stats)
    _nk = await run(promptmeta.niche_kinds, keys)
    ctx["niches_own"] = [x for x in stats["niches"] if _nk[x["key"]]["original"] or not _nk[x["key"]]["leaked"]]
    ctx["niches_leaked"] = [x for x in stats["niches"] if _nk[x["key"]]["leaked"]]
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
    pid = await run(db.add_prompt, niche, text)
    kind, source = str(form.get("origin", "original")), str(form.get("source", "")).strip()
    if kind == "leaked" and not source:
        source = "Unknown"
    await run(promptmeta.set_origin, pid, kind, source)
    flash(request, f"Prompt added ({'Leaked · from ' + source if kind == 'leaked' else 'Original'}): {len(text):,} characters, nothing cut.")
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
        if form.get("origin"):
            kind, source = str(form.get("origin")), str(form.get("source", "")).strip()
            await run(promptmeta.set_origin, pid, kind, source or ("Unknown" if kind == "leaked" else ""))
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
        flash(request, "Registration approved." if action == "approve" else "Registration declined.")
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




_OVERVIEW_COUNTS = {"at": 0.0, "data": None, "prompts": 0}




async def overview_live(request):
    if not authed(request):
        return JSONResponse({"error": "login"}, status_code=401)
    if time.time() - _OVERVIEW_COUNTS["at"] > 30 or _OVERVIEW_COUNTS["data"] is None:
        _OVERVIEW_COUNTS.update(at=time.time(), data=await run(db.overview),
                                prompts=await run(db.prompt_use_total))
    data = _OVERVIEW_COUNTS["data"]
    gw = await run(gateway.counts)
    return JSONResponse({
        "gw_pending": gw["pending"], "gw_approved": gw["approved"], "gw_rejected": gw["rejected"],
        "servers": len(data["servers"]),
        "regs_total": data.get("regs_total", 0),
        "regs_pending": data.get("regs_pending", 0),
        "prompts_total": _OVERVIEW_COUNTS["prompts"],
        "health": await _health_cached(), "guard": await run(_guard_card),
    }, headers={"Cache-Control": "no-store"})


_HEALTH = {"at": 0.0, "v": []}


async def _health_cached():
    if time.time() - _HEALTH["at"] > 8:
        _HEALTH.update(at=time.time(), v=await run(_overview_health))
    return _HEALTH["v"]


SITE_KEYS = ["site_title", "site_desc", "link_discord", "link_tiktok", "link_youtube", "link_facebook"]

async def _site_ctx() -> dict:
    # One batched query for every landing key. Reading them one by one was
    # ~14 network round trips to the database server (seconds on Render).
    g = await run(db.get_settings, SITE_KEYS + ["gw_web_only"] + CONTACT_KEYS)
    stats = await run(db.public_stats)
    return {
        "title": g["site_title"] or SITE_NAME,
        "desc": g["site_desc"] or "A free creator community. Join us and start creating.",
        "links": [("Discord", "/join" if (g["gw_web_only"] or "1") == "1" else g["link_discord"], "#5865F2"),
                  ("TikTok", g["link_tiktok"], "#000000"),
                  ("YouTube", g["link_youtube"], "#FF0000"), ("Facebook", g["link_facebook"], "#1877F2")],
        "stats": stats,
        "contact": contact_info(g),
    }


# ---------- landing page: Contact us (filled in on the Site page) ----------
import re as _re_c

CONTACT_KEYS = ["contact_note", "contact_messenger", "contact_email", "contact_telegram",
                "contact_discord", "contact_other_label", "contact_other_url"]
_EMAIL_RX = _re_c.compile(r"^[^@\s<>\"']{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$")


def contact_info(vals: dict | None = None) -> dict:
    """The Contact us rows for the public page, and why a filled-in field is hidden (for the Site page)."""
    from urllib.parse import urlsplit
    v = {k: (vals or {}).get(k, "") for k in CONTACT_KEYS} if vals is not None else db.get_settings(CONTACT_KEYS)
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


_LANDING = {"at": 0.0, "html": ""}


async def _render_landing() -> str:
    """Public landing page, identical for every visitor: cache the rendered
    HTML 30 s so repeat visits skip the database entirely. Title/links/stats
    changes show within half a minute."""
    if _LANDING["html"] and time.time() - _LANDING["at"] < 30:
        return _LANDING["html"]
    ctx = await _site_ctx()
    ctx["adsense_publisher"] = public_tools._adsense_publisher()
    html = templates.env.get_template("landing.html").render(**ctx)
    _LANDING.update(at=time.time(), html=html)
    return html




async def public_stats_api(request):
    return JSONResponse(await run(db.public_stats), headers={"Cache-Control": "no-store"})


async def site_page(request):
    if not authed(request):
        return redirect("/login")
    g = await run(db.get_settings, SITE_KEYS)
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
        if username and request.method == "GET":
            try:
                await run(activity.touch, str(username), request.url.path)
            except Exception:  # noqa: BLE001
                log.warning("Could not record member activity", exc_info=True)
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



async def _signup_device(request) -> tuple:
    """(device_hash, new_cookie_or_None, ip, label) for one-account-per-device-and-network checks."""
    tok, new = request.cookies.get(_DEV_COOKIE, ""), None
    if not (20 <= len(tok) <= 100):
        tok = new = secrets.token_urlsafe(32)
    platform, browser, device, _ua = _login_device_details(request)
    return (hashlib.sha256(tok.encode()).hexdigest(), new, _client_ip(request),
            f"{device} · {platform} · {browser}")


def _hwid(request) -> str:
    v = request.cookies.get("shw", "")
    return v if re.fullmatch(r"[0-9a-f]{40}", v or "") else ""


def _hours(sec: int) -> str:
    h, m = sec // 3600, (sec % 3600) // 60
    return f"{h} hr {m} min" if h else f"{m} min"


def _bg(fn, *args, **kw) -> None:
    """Run a slow helper (like posting to Discord through the bot) without making the page wait."""
    def job():
        try:
            fn(*args, **kw)
        except Exception:  # noqa: BLE001
            log.warning("Background job %s failed", getattr(fn, "__name__", fn), exc_info=True)
    try:
        asyncio.get_running_loop().run_in_executor(None, job)
    except RuntimeError:
        job()


def _valid_username(u: str) -> bool:
    return 3 <= len(u) <= 40 and all(c.isalnum() or c in "_-." for c in u)


async def join_page(request):
    if member_authed(request):
        return redirect("/gateway")
    dev_hash, new, ip, _label = await _signup_device(request)
    blocked = ""
    if (await run(feature_switches, True))["signup_closed"]:
        blocked = "Account creation is not available right now. Please contact the owner, David_5522."
    elif await run(gateway.device_accounts, dev_hash):
        # Same browser already made an account: point them at login. An IP or
        # hardware-model match alone must not block (shared WiFi / carrier NAT /
        # same phone model), and must never ban: that was false-banning new
        # members re-registering after the database reset.
        blocked = ("This device already has an account. Only one account is allowed per device. "
                   "Log in to that account instead.")
    left = await run(gateway.cooldown_left, dev_hash, ip)
    resp = templates.TemplateResponse(request=request, name="join.html", context={
        "poster_open": await run(_poster_open), "editors": not os.getenv("RENDER"),
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
        "blocked": blocked, "cooldown": _hours(left) if left else "", "cooldown_s": int(left or 0),
        "closed": blocked.startswith("Account creation is not available"),
        "prefill_user": (request.session.get("join_prefill") or ["", ""])[0],
        "prefill_inviter": (request.session.get("join_prefill") or ["", ""])[1],
    })
    _set_dev_cookie(resp, new)
    return resp


async def join_poster(request):
    """Separate poster entry Dave can share: /join/poster goes to the posters' own
    login (their dashboard/account is separate from a member account), and
    /join/poster/apply to their own register/apply page."""
    if os.getenv("RENDER"):          # /editors lives on the VPS only
        return redirect("/join")
    return redirect("/editors/apply" if request.url.path.endswith("/apply") else "/editors/login")


async def join_submit(request):
    """Step 1 of the gateway: make a website account (one per device and network), naming the member who
    invited you. Linking Discord comes next, on /gateway."""
    form, resp = await public_post(request)
    if resp:
        return resp
    if _too_many("join:" + _client_ip(request)):
        flash(request, "Too many tries. Wait a few minutes and try again.")
        return redirect("/join")
    dev_hash, new, ip, label = await _signup_device(request)

    def back(msg):
        flash(request, msg)
        r = redirect("/join")
        _set_dev_cookie(r, new)
        return r
    if (await run(feature_switches, True))["signup_closed"]:
        return back("Account creation is not available right now. Please contact the owner, David_5522.")
    existing = await run(gateway.device_accounts, dev_hash)
    if existing:
        # Same browser already made an account: block the second sign-up and
        # send them to login. Never a hardware ban for a sign-up attempt:
        # IP / hardware-model matches are shared by households, carrier NAT
        # and same-model phones, so banning on them false-banned new members
        # re-registering after the database reset (and kicked them from
        # Discord). One account is still enforced where it is provable: this
        # device cookie, and one Discord ID = one account at link time, plus
        # owner approval before anything opens.
        return back(f"This device already has an account ({existing[0]}). "
                    "Log in to that account instead. One person, one account.")
    left = await run(gateway.cooldown_left, dev_hash, ip)
    _inv_raw = str(form.get("inviter", "")).strip().strip("<@!>")
    if left and not (_inv_raw.isdigit() and int(_inv_raw) in await run(gateway.owner_ids)):
        return back(f"Wait {_hours(left)} before trying again.")
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    invited_by = str(form.get("inviter", "")).strip()[:80]
    if not _valid_username(username):
        return back("Username must be 3-40 characters: letters, numbers, _ - . only.")
    if len(password) < 6:
        return back("Password must be at least 6 characters.")
    first_member = (await run(gateway.counts))["approved"] == 0     # the very first account needs no inviter
    if not invited_by and not first_member:
        return back("Enter the Discord username or ID of the member who invited you.")
    inviter = await run(gateway.find_inviter, invited_by) if invited_by else None
    if inviter is None and not first_member:
        platform, browser, device, ua = _login_device_details(request)
        await run(gateway.start_cooldown, dev_hash, ip, f"{device} · {platform} · {browser}", username, invited_by)
        await run(db.add_device_log, platform, browser, device, "web_signup_bad_inviter",
                  f"Unknown inviter '{invited_by}' for '{username}': 24-hour cooldown", "/join", ua, ip)
        return back("We couldn't find that member. The person who invited you must already be an approved member. "
                    "You can try again in 24 hours.")
    if await run(db.get_web_user, username) is not None:
        return back("That username is taken. Try another one.")
    ok = await run(db.create_web_user, username, _hash_pw(password), 0, "")
    if not ok:
        return back("That username is taken. Try another one.")
    await run(gateway.record_signup, username, dev_hash, ip, label)
    await run(gateway.hw_record, _hwid(request), username, ip)
    if inviter is not None:
        await run(gateway.save_inviter, username, inviter)
    platform, browser, device, ua = _login_device_details(request)
    await run(db.add_device_log, platform, browser, device, "web_signup",
              f"Website account created: {username} (invited by {(inviter.discord_name or inviter.username) if inviter else 'nobody: first member'})",
              "/join", ua, ip)
    if inviter is not None:
        _bg(bridge.log_line, "invites", f"🆕 **{username}** made an account · says they were invited by "
                                        f"**{inviter.discord_name or inviter.username}** · {label}\n"
                                        "🔒 Step 1 of 2: Discord not linked yet, so nothing on the website opens for them.")
    request.session["member"] = username
    r = redirect("/gateway")
    _set_dev_cookie(r, new)
    return r


async def member_login_page(request):
    if member_authed(request):
        return redirect("/gateway")
    return templates.TemplateResponse(request=request, name="member_login.html", context={
        "poster_open": await run(_poster_open), "editors": not os.getenv("RENDER"),      # /editors lives on the VPS only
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
        match = re.search(r'Android[^;)]*;\s*([^;)]+)', ua, re.I)
        device = (match.group(1).strip() if match else 'Android device')[:120]
    elif re.search(r'Windows', ua, re.I): platform, device = 'Windows', 'Windows device'
    elif re.search(r'Macintosh|Mac OS', ua, re.I): platform, device = 'macOS', 'Mac device'
    elif re.search(r'Linux', ua, re.I): platform, device = 'Linux', 'Linux device'
    else: platform, device = 'Other', 'Unknown device'
    _model = request.headers.get('sec-ch-ua-model', '').strip().strip('"')[:80]  # real phone model (Client Hints)
    if _model and platform in ('Android', 'iOS'):
        device = _model
    _plat = request.headers.get('sec-ch-ua-platform', '').strip().strip('"')
    if _plat and platform == 'Other':
        platform = _plat[:40]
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
    username = str(form.get("username", "")).strip().strip("<@!>")
    if username.isdigit() and 15 <= len(username) <= 20:
        # Login with a Discord user ID works too (the owner's included):
        # resolve it to the website account linked to that ID.
        _by_id = await run(db.get_web_user_by_discord, int(username))
        if _by_id is not None:
            username = _by_id.username
    password = str(form.get("password", ""))
    u = await run(db.get_web_user, username)
    if u is not None and _hwid(request):
        _bg(gateway.hw_record, _hwid(request), u.username, _client_ip(request))
    if u is not None and u.active and _check_pw(u.password_hash, password):
        await _record_member_login(request, username, "login_success")
        request.session["member"] = username
        remember = form.get("remember") == "1"
        request.session["mrem"] = remember
        request.session["mexp"] = time.time() + (_REMEMBER if remember else _NO_REMEMBER)
        return redirect("/watch")
    if u is not None and not u.active and _check_pw(u.password_hash, password):
        await _record_member_login(request, username, "login_failed")
        flash(request, "Your account is disabled. Contact the owner.")
        return redirect("/members/login")
    pas = await run(_poster_pass, username, password)
    if pas:                                        # one login box for everybody: posters go on to their own pages
        return redirect("/editors/enter?t=" + pas)
    if u is not None:
        await _record_member_login(request, username, "login_failed")
    flash(request, "Wrong username or password.")
    return redirect("/members/login")


# ---------- the posters' website (/editors, editor_app.py) ----------
# It is a separate program with its own accounts and pages. The main website only asks it these four things,
# and a fault in there must never stop a page, a login or the bot here.
def _poster_ask(what: str, *args, other=None):
    try:
        import editor_app
        return getattr(editor_app, what)(*args)
    except Exception as e:  # noqa: BLE001
        log.warning("posters' website (%s): %s: %s", what, type(e).__name__, str(e)[:150])
        return other


def _poster_pass(username: str, password: str) -> str:
    """A short-lived pass when this is a poster's (/editors) name and password, else ''. The posters' pages are only on the VPS."""
    return "" if os.getenv("RENDER") else _poster_ask("ticket_for", username, password, other="")


def _poster_open() -> bool:
    return bool((_poster_ask("cfg", other={}) or {}).get("open"))


_POSTERS_LAST: list | None = None


def _posters():
    """Accepted posters' Discord accounts: [{"id", "joined"}]. The last known list when it can't be read; None when there is none
    (then nobody may be removed from the server, because we can't tell who is a poster)."""
    global _POSTERS_LAST
    got = _poster_ask("linked_posters")
    if got is not None:
        _POSTERS_LAST = got
    return _POSTERS_LAST


async def member_logout(request):
    if request.method == "GET":       # the "Log out" link: a tiny page that posts the logout (keeps CSRF protection)
        t = csrf_token(request)
        return HTMLResponse('<!doctype html><meta name="viewport" content="width=device-width"><body style="background:#0b0a12;color:#fff;font-family:sans-serif">'
                            '<form id="f" method="post" action="/members/logout"><input type="hidden" name="csrf" value="' + t + '">'
                            '<button>Log out</button></form><script>document.getElementById("f").submit()</script></body>')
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




async def watch_page(request):
    if not member_authed(request):
        return redirect("/members/login")
    username = request.session.get("member", "")
    await _record_member_activity(request, username, "prompt_page_access", "/watch",
                                  "Tutorials and prompt workspace opened")
    vids = sorted(await run(db.list_videos, True), key=lambda v: 0 if getattr(v, "official", True) else 1)
    _acct = await run(db.get_web_user, username)
    _jid = await run(gateway.joined, username)
    return templates.TemplateResponse(request=request, name="watch.html", context={
        "linked_discord": {"id": str(_jid or getattr(_acct, "discord_user_id", 0) or ""),
                           "name": getattr(_acct, "discord_name", "") or ""} if (_jid or getattr(_acct, "discord_user_id", 0)) else None,
        "csrf": csrf_token(request), "videos": vids, "vids": vids, "username": request.session.get("member"),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
        "watermark": await run(db.get_setting, "video_watermark", "") or "David_5522",
        "aivideo_models": aivideo.t2v_models(),
        "resources": [{"id": r.id, "name": r.name, "url": r.url, "description": r.description,
                       "host": (r.url.split("//", 1)[-1].split("/", 1)[0].replace("www.", ""))}
                      for r in await run(db.list_resources, True)],
        "gw_joined": bool(await run(gateway.joined, username)),
        "can_join": bool(await run(bridge.ready)) and bool(await run(bridge.setting, bridge.ROLE_KEY)),
        "flash": request.session.pop("flash", None),
    })


# ---------- admin: videos management ----------
def _yt_id(url: str) -> str:
    """YouTube video id from any YouTube link (watch, youtu.be, shorts, embed, live)."""
    import re as _re
    m = _re.search(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})", (url or "").strip())
    return m.group(1) if m else ""


def _video_src(url: str) -> str:
    """What we store in drive_id: a Drive file id, or yt:<id> for YouTube."""
    y = _yt_id(url)
    return ("yt:" + y) if y else _drive_id(url)


def _drive_id(url: str) -> str:
    """Extract the Google Drive file id from a share link or raw id."""
    u = (url or "").strip()
    if u.startswith("yt:") and len(u) == 14:
        return u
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
    did = _video_src(str(form.get("link", "")))
    title = str(form.get("title", "")).strip()
    if not did:
        flash(request, "Could not read that link. Use a Google Drive Share link or a YouTube link.")
        return redirect("/videos")
    if not title:
        flash(request, "Please add a title.")
        return redirect("/videos")
    thumb = _thumb_url(str(form.get("thumb", ""))) or (f"https://i.ytimg.com/vi/{did[3:]}/hqdefault.jpg" if did.startswith("yt:") else "")
    official = form.get("official", "official") == "official"
    await run(db.add_video, title, str(form.get("description", "")).strip(), did, thumb,
              official, str(form.get("credit", "")).strip())
    flash(request, "Video added.")
    return redirect("/videos")


async def video_edit(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    vid = parse_int(form.get("id"))
    did = _video_src(str(form.get("link", "")))
    if vid and did:
        await run(db.update_video, vid, str(form.get("title", "")).strip(),
                  str(form.get("description", "")).strip(), did,
                  _thumb_url(str(form.get("thumb", ""))) or (f"https://i.ytimg.com/vi/{did[3:]}/hqdefault.jpg" if did.startswith("yt:") else ""),
                  (form.get("official", "official") == "official") if form.get("official") else None,
                  str(form.get("credit", "")).strip() if "credit" in form else None)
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
    return []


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
    raise ValueError("posting to Discord was removed (there is no bot anymore)")


def _watch_url() -> str:
    return f"{gateway.PUBLIC_URL}/watch" if gateway.PUBLIC_URL else ""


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
            "Watch it on the tutorials page. No account yet? Sign up on the website."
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
    _p, _b, _d, _u = _login_device_details(request)
    return f"{_d} · {_p} · {_b}"[:80]


def _device_label_ua(request) -> str:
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
    if username and username == await run(_owner_member):
        return "off", None                     # the owner uses many devices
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
    "pending": "The owner hasn't approved your account yet. Log in to check your gateway status.",
    "rejected": "The owner didn't approve this account. Log in to see your gateway status.",
    "nolink": "Link your Discord account first. Log in and follow the steps on the gateway page.",
}


async def _member_access_check(username: str) -> str:
    u = await run(db.get_web_user, username)
    if u is None:
        return "gone"
    if not u.active:
        return "off"
    uid = int(u.discord_user_id or 0)
    if uid and uid in await run(gateway.owner_ids):
        return ""
    if username and username == await run(db.get_setting, "owner_member", ""):
        return ""   # the owner's own member account, even if OWNER_IDS env is missing here
    if await run(gateway.is_banned, uid, u.username):
        return "rejected"
    if not uid:
        return "nolink"   # firm rule: no Discord link = no website, no exceptions
    st = await run(gateway.status_for, u.username, uid)
    if st != "approved" and await run(db.get_setting, f"web_unlinked_ok:{u.username}", "") != "1":
        return {"nolink": "nolink", "rejected": "rejected"}.get(st, "pending")
    # Strict, no exceptions (not even web_unlinked_ok): approved is not enough.
    # They must actually be in the owner's Discord server, entered through this
    # website. An invite from someone else never opens the member area.
    if not await run(gateway.in_server, u.username, uid):
        return "left"
    return ""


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
    """Run the normal login/signup, then lock the account to this device (or refuse another one).
    Members who haven't passed the gateway yet stay logged in and go to /gateway."""
    resp = await handler(request)
    user = request.session.get("member")
    if not user or not resp.headers.get("location", "").endswith(("/watch", "/gateway")):
        return resp
    why = await _member_access(user)
    if why in _GW_REASONS:
        return redirect("/gateway")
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
        if why not in _GW_REASONS:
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
        if why not in _GW_REASONS:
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
    if not gid and uid not in OWNER_IDS and await run(gateway.status_for, username, uid) != "approved":
        return HTMLResponse("Prompt access is required for this page.", status_code=403)
    if not gid:
        gid = sorted(gids)[0] if gids else 0
    niches = await run(db.list_niches, True)
    import prompt_guard
    plock = None if uid in OWNER_IDS else await run(prompt_guard.get_lock, username)
    need_key = uid not in OWNER_IDS and not await run(toolkeys.has_access, "pg", username)
    return templates.TemplateResponse(request=request, name="member_prompts.html", context={
        "need_key": need_key,
        "pcd_left": 0 if uid in OWNER_IDS else await run(db.prompt_cooldown_left, uid, username),
        "plock": plock, "plock_left": prompt_guard.fmt_left(plock["left"]) if plock else "",
        "pflash": request.session.pop("flash", None),
        "username": username, "niches": niches, "csrf": csrf_token(request),
        **(lambda nk: {"niches_own": [n for n in niches if nk[n.key]["original"]],
                        "niches_leaked": [n for n in niches if nk[n.key]["leaked"]]})(
            await run(promptmeta.niche_kinds, [n.key for n in niches])),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
    })


_TK_TRIES: dict = {}


_TOOL_PAGE = {"pg": "/watch/prompts", "ac": "/watch/autoclip", "me": "/watch/long-form", "sv": "/watch/skill-video",
              "an": "/watch/animation", "st": "/watch/studio", "ex": "/watch/explainer"}
_TOOL_NAME = {"pg": "Prompts", "ac": "Auto clip", "me": "Long Form", "sv": "Skill video", "an": "Animation", "st": "Studio Link", "ex": "Explainer video"}


async def member_toolkey_redeem(request):
    if not member_authed(request):
        return redirect("/members/login")
    if await _member_access(request.session.get("member", "")):
        return redirect("/gateway")
    form = await request.form()
    tool = str(form.get("tool")) if form.get("tool") in toolkeys.TOOLS else "pg"
    back = _TOOL_PAGE[tool]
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
    err = await run(toolkeys.redeem, tool, user, str(form.get("key", "")))
    flash(request, err or f"Key accepted. {toolkeys.TOOLS[tool]} is unlocked.")
    return redirect(back)


async def toolkeys_admin(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    action = form.get("action", "")
    tool = str(form.get("tool")) if form.get("tool") in toolkeys.TOOLS else "pg"
    label = toolkeys.TOOLS[tool]
    if action in ("send", "testdm"):
        site = gateway.PUBLIC_URL or _site_url(request)
        if action == "testdm":
            target = next(iter(sorted(OWNER_IDS)), 0)
            if not target:
                flash(request, "Set OWNER_IDS in Render first (your Discord ID).")
            elif not await run(bridge.ready):
                flash(request, "❌ Bot not connected: BOT_URL / BRIDGE_SECRET missing in Render.")
            else:
                ok, msg = await run(bridge.dm, target, "✅ Test DM", "The bot can DM. Access codes will be sent like this.")
                flash(request, "✅ Test DM sent to you. The bot can DM." if ok else f"❌ Test DM failed: {msg}")
            return redirect(f"/codes?t={tool}#website-codes")
        key = str(form.get("key", ""))
        rec = next((k for k in toolkeys.all_keys(tool) if k["key"] == key), None)
        raw = str(form.get("to", "")).strip().lstrip("@")
        fid = (rec or {}).get("used_id") or (rec or {}).get("for_id") or ""
        if raw:
            fid = re.sub(r"\D", "", raw) if raw.replace("<", "").replace(">", "").replace("@", "").isdigit() else ""
            if not fid:
                wu = await run(db.get_web_user, raw)
                fid = str(int(getattr(wu, "discord_user_id", 0) or 0) or "")
        if rec is None or not fid:
            flash(request, "Type the member's Discord ID or website username to send this code.")
            return redirect(f"/codes?t={tool}#website-codes")
        page = _TOOL_PAGE[tool]
        wu = await run(db.get_web_user_by_discord, int(fid))
        if wu is not None:
            await run(notice_add, wu.username, f"🔑 Your {label} access code",
                      "The owner sent you an access code. Enter it on the " + _TOOL_NAME.get(tool, toolkeys.TOOLS.get(tool, tool)) + " page.", key)
        if not await run(bridge.ready):
            status = "bot offline"
            ok = False
        else:
            ok, msg = await run(bridge.dm, int(fid), f"🔑 Your {label} access code",
                                f"Here is your access code:\n```{key}```\nEnter it on the website: {site}{page}\n"
                                "It works only for your Discord account.")
            status = "sent ✅" if ok else ("not in your server (Discord blocks the DM)" if "mutual guild" in msg else "failed: " + msg[:80])
        await run(toolkeys.set_dm, tool, key, status, fid)
        _bg(bridge.log_line, "codes", f"🔑 {label} code sent to <@{fid}> · DM {status}")
        flash(request, f"DM {status}." + (" It also pops up on the website for them." if wu is not None else
                                           ("" if ok else " They have no website account yet, so give it to them yourself.")))
        return redirect(f"/codes?t={tool}#website-codes")
    if action == "make":
        n = str(form.get("count", "1")).strip()
        raw_for = str(form.get("for_id", "")).strip().lstrip("@")
        fid = re.sub(r"\D", "", raw_for)[:20] if re.fullmatch(r"[<@!\d> ]+", raw_for or "x") else ""
        if raw_for and not fid:                  # a website username or Discord name: find their Discord ID
            wu = await run(db.get_web_user, raw_for)
            if wu is None:
                for u in await run(db.list_web_users):
                    if (u.discord_name or "").lower() == raw_for.lower():
                        wu = u
                        break
            fid = str(int(getattr(wu, "discord_user_id", 0) or 0) or "")
            if not fid:
                flash(request, f"Couldn't find a linked Discord account for '{raw_for}'. Enter their Discord ID (17-20 digits).")
                return redirect(request.headers.get("referer") or "/codes")
        if fid:
            n = "1"     # a code made for one Discord ID is a single code
        keys = await run(toolkeys.make, tool, int(n) if n.isdigit() else 1, str(form.get("note", "")), fid)
        request.session["tk_new"] = keys
        request.session["tk_new_tool"] = tool
        sent = ""
        if fid and keys:
            _wu = await run(db.get_web_user_by_discord, int(fid))
            if _wu is not None:
                await run(notice_add, _wu.username, f"🔑 Your {toolkeys.TOOLS[tool]} access code",
                          "The owner made an access code for you. Copy it and enter it on the "
                          + _TOOL_NAME.get(tool, toolkeys.TOOLS.get(tool, tool)) + " page. It only works for your account.", keys[0])
        if fid and keys and await run(bridge.ready):
            page = _TOOL_PAGE[tool]
            ok, msg = await run(bridge.dm, int(fid), f"🔑 Your {toolkeys.TOOLS[tool]} access code",
                                f"Here is your access code:\n```{keys[0]}```\nEnter it on the website: "
                                f"{(gateway.PUBLIC_URL or _site_url(request))}{page}\n"
                                "It works only for your Discord account. If you share it, it won't work for anyone else.")
            if not ok and "mutual guild" in msg:
                msg = "they're not in your Discord server, so Discord blocks the DM"
            _on_site = " It also pops up on the website when they log in." if _wu is not None else ""
            sent = (" Sent to them by Discord DM ✅." + _on_site) if ok else f" Couldn't DM them ({msg}).{_on_site or ' Give it to them yourself.'}"
            _bg(bridge.log_line, "codes", f"🔑 {toolkeys.TOOLS[tool]} code made for <@{fid}> · DM {'sent ✅' if ok else 'failed: ' + msg}")
            await run(toolkeys.set_dm, tool, keys[0], "sent ✅" if ok else msg[:120])
        elif not fid:
            sent = " No Discord ID was entered, so no DM was sent (type their Discord ID or website username to DM it)."
        elif keys:
            sent = " The Discord bot is offline, so no DM was sent." + (" It pops up on the website when they log in ✅." if _wu is not None else " Check Overview.")
        flash(request, f"Made {len(keys)} access key{'s' if len(keys) != 1 else ''}. Copy them below.{sent}")
    elif action == "delete":
        k = str(form.get("key", ""))
        flash(request, f"Key {k} deleted. Whoever used it lost access." if await run(toolkeys.delete, tool, k)
              else "That key was already gone.")
    elif action == "required":
        on = form.get("on") == "1"
        await run(toolkeys.set_required, tool, on)
        flash(request, f"{label} now needs an access key." if on else
              f"Access key turned off: every approved member can use {label}.")
    return redirect(f"/codes?t={tool}#website-codes")


async def member_prompt_generate(request):
    if not member_authed(request):
        return JSONResponse({"ok": False, "message": "Please sign in first."}, status_code=401)
    username = request.session.get("member", "")
    why = await _member_access(username)
    if why:
        if why not in _GW_REASONS:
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
    if not gid and uid not in OWNER_IDS and await run(gateway.status_for, username, uid) != "approved":
        return JSONResponse({"ok": False, "message": "Approved prompt access is required."}, status_code=403)
    if not gid:
        gid = sorted(gids)[0] if gids else 0
    niche = await run(db.get_niche, key)
    if not niche or not niche.active:
        return JSONResponse({"ok": False, "message": "This niche is unavailable."}, status_code=404)
    if uid not in OWNER_IDS and not await run(toolkeys.has_access, "pg", username):
        return JSONResponse({"ok": False, "locked": True,
                             "message": "Enter your access key (DAVID_5522-…) to use prompt generation."}, status_code=403)
    if uid not in OWNER_IDS:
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
    if uid not in OWNER_IDS:
        wait = await run(db.prompt_cooldown_left, uid, username)
        if wait:
            return JSONResponse({"ok": False, "wait": int(wait), "message": f"Prompt cooldown: you can get your next prompt in {db.fmt_wait(wait)}."},
                                status_code=429)
    want = str(data.get("origin", "")).strip()
    prompt = await run(promptmeta.random_prompt, key, want if want in ("original", "leaked") else "")
    if not prompt:
        return JSONResponse({"ok": False, "message": ("No " + want + " prompts in this niche yet." if want in ("original", "leaked")
                                                       else "No active prompts in this niche yet.")}, status_code=404)
    origin = (await run(promptmeta.origins, [prompt.id]))[prompt.id]
    rows = await run(db.list_prompts, key, True)
    index = next((i + 1 for i, row in enumerate(rows) if row.id == prompt.id), 1)
    await run(db.log_prompt, gid, uid, username, key, niche.label, prompt.id, prompt.text)
    _bg(bridge.log_line, "prompts", f"🧾 **{username}** got a **{niche.label}** prompt\n>>> {prompt.text[:700]}")
    # Record the server-observed client IP with the authenticated member and prompt event.
    # Do not store prompt contents in the device log; retain only the prompt identifier and niche.
    platform, browser, device, ua = _login_device_details(request)
    audit_detail = f"Discord ID: {uid or 'unlinked'} | Prompt ID: {prompt.id} | Niche: {niche.label}"
    await run(db.add_device_log, platform, browser, device, "prompt_generate",
              "Member: " + str(username)[:120] + " | " + audit_detail,
              "/watch/prompts/generate", ua, _client_ip(request))
    from prompts import render_txt
    import base64
    file_data = await run(render_txt, key, prompt.text, index, len(rows), niche.label)
    watermarked_preview = file_data.decode("utf-8")
    return JSONResponse({"ok": True, "niche": niche.label, "prompt": prompt.text,
                         "origin": origin["kind"], "source": origin["source"],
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
    """There is no bot to DM members anymore. Always False, so the admin shares the message themselves."""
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






def web_code_info(join_id: int):
    """For the Security page: did this member send their code from the website?"""
    t, _, note = db.get_setting(f"wcode:{join_id}", "").partition("|")
    if not t.isdigit():
        return None
    return {"ago": _ago(dt.datetime.fromtimestamp(int(t), dt.timezone.utc).replace(tzinfo=None)), "note": note}


templates.env.globals["web_code_info"] = web_code_info




# ---------- tap to verify: /register (device check) and /weblogin (one-tap login) ----------
def _same_site_json(request) -> bool:
    return (request.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"
            and request.headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none"))








async def magic_login_page(request):
    # One-tap auto-login is disabled: everyone must register with a signup code on /join.
    flash(request, "One-tap login is off. Create an account here, then link Discord on the gateway page.")
    return redirect("/join")


async def magic_login_submit(request):
    """Disabled: one-tap auto-login is off. Everyone must register with a signup code on /join."""
    if not _same_site_json(request):
        return JSONResponse({"ok": False, "msg": "Bad request."}, status_code=400)
    return JSONResponse({"ok": False, "msg": "One-tap login is off. Create an account on the /join page, "
                                             "then link Discord on the gateway page."}, headers={"Cache-Control": "no-store"})


# ---------- verification panel (Security page) ----------
def panel_info() -> dict:
    return {"servers": [], "current": []}


templates.env.globals["panel_info"] = panel_info








_RESET_TAG_RE = re.compile(r"\s*(?:\bID\s*[:#\-]?\s*0*\d+\b|#0*\d{2,}\b)\s*", re.IGNORECASE)
RESET_NICK_RESULT: dict = {}












async def member_prompt_appeal(request):
    if not member_authed(request):
        return redirect("/members/login")
    if await _member_access(request.session.get("member", "")):
        return redirect("/gateway")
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
    """Saves the event in the dashboard log."""
    acct = await run(db.get_web_user, user) if user else None
    duid = int(getattr(acct, "discord_user_id", 0) or 0)
    dname = str(getattr(acct, "discord_name", "") or "")
    entry = {"t": dt.datetime.now(dt.timezone.utc).isoformat(), "tool": tool, "user": user, "model": model,
             "discord": dname, "discord_id": str(duid) if duid else "",
             "prompt": (prompt or "")[:500], "ok": bool(ok), "detail": (detail or "")[:200], "link": link}
    await run(_genlog_sync, entry)


async def api_env_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    name = str(form.get("name", ""))
    if form.get("action") == "share":                 # keys that only Render has -> also for the website on the VPS
        done = await run(apikeys.share_env)
        ok, why = await run_slow(filehub.test_bucket)
        flash(request, (f"Shared {len(done)} key(s) with the website: {', '.join(done)}." if done else "Every key is already shared with the website.")
              + (" ✅ File storage works: " + why + "." if ok else " ❌ File storage: " + why + "."))
        return redirect("/api-keys#other")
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
                if name == "OPENAI_API_KEY" else " Works within a minute." if name.startswith("FILES_S3_") else " Works right away."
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
    is_owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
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
    size = int(getattr(up, "size", 0) or 0)
    if not size:
        up.file.seek(0, 2)
        size = up.file.tell()
    user = request.session.get("member", "")
    acct = await run(db.get_web_user, user)
    is_owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
    # The upload stays in a temporary file on disk; it is read in pieces, never all at once.
    res = await run_slow(prompt_creator.create, user, up.file, up.content_type or "", up.filename or "",
                    str(form.get("output", "both")), is_owner, size)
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
    is_owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
    prompt = str(body.get("prompt", ""))[:4000]
    if body.get("enhance") is True and len(prompt.strip()) >= 3:
        prompt = image_ai.enhance(prompt)
    res = await run_slow(image_ai.generate, user, prompt, str(body.get("model", ""))[:120],
                    str(body.get("ratio", ""))[:8], is_owner)
    if res.get("ok"):
        res["url"] = f"/watch/image/{res['id']}"
        res["prompt"] = " ".join(prompt.split())
        got = await run(image_ai.get_image, user, res["id"], True)
        _bg_task(_gen_log("image", user, image_ai.label(str(body.get("model", ""))), res["prompt"], True,
                                     image=got[1] if got else None, mime=got[0] if got else ""))
        if got and (await run(gdrive.status, user))["linked"]:      # straight to the member's Google Drive too
            def _to_drive():
                ext = "png" if got[0].endswith("png") else "jpg"
                name = f"{dt.datetime.now(TZ):%Y-%m-%d %H%M} - {re.sub(r'[^\w ,.-]', '', res['prompt'])[:60].strip() or 'image'}.{ext}"
                return gdrive.upload(user, name, got[1], got[0], folder_name="Images")
            try:
                f = await run_slow(_to_drive)
                res["drive"], res["drive_folder"] = f.get("link", ""), f.get("folder", "")
            except Exception as e:  # noqa: BLE001
                log.warning("image to drive %s: %s", user, str(e)[:200])
                res["drive_error"] = "Couldn't save it to your Google Drive this time (it is still under Your images)."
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
        "ready": bool(await run(apikeys.get, "agnes")) and cfg["on"], "disabled": not cfg["on"],
        "left": max(0, cfg["limit"] - await run(video_ai.used_today, user)),
        "history": await run(video_ai.history, user), "sizes": video_ai.SIZES, "drive": await run(gdrive.status, user),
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
    is_owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
    if not await run(gdrive.verified, user):
        return JSONResponse({"ok": False, "need_drive": True, "message": DRIVE_FIRST}, status_code=400)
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
    res = await run_slow(video_ai.create_sync, user, prompt, model, size, secs, ratio)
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
        if res.get("status") == "completed" and res.get("url"):
            _bg(_save_ai_video, user, vid)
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










templates.env.globals["now_ts"] = time.time

def auth_bg() -> str:
    """The owner's background picture for the login / sign-up pages (static/auth-bg.*), if there is one."""
    for ext in ("webp", "jpg", "jpeg", "png", "gif"):
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", f"auth-bg.{ext}")
        if os.path.exists(p):
            return f"/static/auth-bg.{ext}?v={int(os.path.getmtime(p))}"
    return ""


templates.env.globals["auth_bg"] = auth_bg


def tool_on(which: str) -> bool:
    """Video AI / Image AI switched on by the owner (Gateway → Switches)."""
    try:
        return db.get_setting({"video": "vgen_on", "image": "istudio_on"}[which], "1") == "1"
    except Exception:  # noqa: BLE001
        return True


templates.env.globals["tool_on"] = tool_on

# ---------- member notices: messages shown on the website when a Discord DM can't reach them ----------
def notice_add(username: str, title: str, body: str, code: str = "", about: str = "", link: str = "", label: str = "") -> None:
    if not username:
        return
    key = f"notice:{username}"
    try:
        items = json.loads(db.get_setting(key, "[]") or "[]")
    except ValueError:
        items = []
    # One pop-up per job (a retry or a second report replaces it), and never the same message twice.
    items = [x for x in items if not (about and x.get("about") == about) and not (x.get("t") == title[:120] and x.get("b") == body[:600])]
    items.append({"id": secrets.token_hex(4), "t": title[:120], "b": body[:600], "c": code[:60], "at": int(time.time()),
                  "about": about[:40], "l": link[:300], "lt": label[:40]})
    db.set_setting(key, json.dumps(items[-10:]))


_SEEN: dict = {}       # member -> last time a page was opened (to know who is on the website now)


def member_notices(request) -> list:
    try:
        user = request.session.get("member")
        if user:
            _SEEN[user] = time.time()
    except Exception:  # noqa: BLE001  (page rendered without a request)
        return []
    if not user:
        return []
    try:
        return json.loads(db.get_setting(f"notice:{user}", "[]") or "[]")
    except ValueError:
        return []


templates.env.globals["member_notices"] = member_notices


async def member_notice_dismiss(request):
    user = request.session.get("member")
    if not user or request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        data = {}
    ids = {str(x) for x in (data.get("ids") or [])[:20]} | {str(data.get("id", ""))}
    about = str(data.get("about", ""))[:40]
    items = [x for x in member_notices(request) if x.get("id") not in ids and not (about and x.get("about") == about)]
    await run(db.set_setting, f"notice:{user}", json.dumps(items))
    return JSONResponse({"ok": True})

templates.env.globals["reset_nick_result"] = lambda gid: RESET_NICK_RESULT.get(int(gid or 0))




# ---------- prompt panel (Prompts page): niche buttons in a channel the owner picks ----------
def prompt_panel_info() -> dict:
    return {"servers": [], "current": []}


templates.env.globals["prompt_panel_info"] = prompt_panel_info








async def refresh_prompt_panel() -> None:
    """Discord prompt panels are retired; ensure no old panel remains."""
    for gid in await run(db.allowed_guild_ids):
        await _remove_prompt_panel(gid)


async def _remove_prompt_panel(gid: int) -> None:
    await run(db.set_setting, f"ppanel_msg:{gid}", "")
    await run(db.set_setting, f"ppanel_ch:{gid}", "")


# ---------- daily word (motivation + verse at 6 AM, 3 PM, 10 PM) ----------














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


templates.env.globals["feedback_counts"] = db.feedback_counts


# ---------- device resets (Discord request panel -> dashboard -> code redeem) ----------




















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










_WHOP_MONITOR_STATUS = {"running": False, "last_poll": None, "last_success": None, "active_count": 0, "feed_count": 0, "channel_id": "", "channel_ready": False, "snapshot_sent": False, "last_error": "Monitor has not started.", "last_attempt": None, "last_attempt_error": ""}






async def health(request):
    return PlainTextResponse("ok")


def _env_server_ids() -> set[int]:
    raw = os.getenv("ALLOWED_GUILD_IDS", "") + "," + os.getenv("APPROVED_SERVER_IDS", "")
    return {int(x) for x in (p.strip() for p in raw.split(",")) if x.isdigit() and 15 <= len(x) <= 20}









# ---------- website gateway (replaces the Discord bot) ----------
_GW_REASONS = ("nolink", "pending", "rejected", "left")   # left = approved but not in the Discord server


async def gateway_page(request):
    """Member's gateway: account -> link Discord -> owner approval -> invite link."""
    username = request.session.get("member")
    if not username:
        return redirect("/members/login")
    u = await run(db.get_web_user, username)
    if u is None or not u.active:
        request.session.pop("member", None)
        flash(request, _ACCESS_MSG["gone" if u is None else "off"])
        return redirect("/members/login")
    uid = int(u.discord_user_id or 0)
    row = await run(gateway.get, username)
    status = await run(gateway.status_for, username, uid)
    if uid and row is None and status == "pending":
        # Account linked by the old bot but never approved: put it in the owner's waiting list.
        ip = _client_ip(request)
        geo = await run(gateway.geolocate, ip)
        await run(gateway.save_link, username, uid, u.discord_name or str(uid), "", ip,
                  gateway.location_text(geo), str(geo.get("isp") or ""))
        row = await run(gateway.get, username)
    if uid and await run(db.get_setting, f"web_unlinked_ok:{username}", "") == "1":
        status = "approved"
    linked = bool(uid)
    return templates.TemplateResponse(request=request, name="gateway.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
        "username": username, "linked": linked, "status": status,
        "discord_name": (row.discord_name if row else "") or u.discord_name or "",
        "discord_id": uid, "avatar": row.discord_avatar if row else "",
        "note": row.note if row and status == "rejected" else "",
        "invite": "",   # strict: no shareable invite link; entry is Authorize & join only
        "in_server": await run(gateway.in_server, username, uid) if status == "approved" else False,
        "can_join": bool(await run(bridge.ready)) and bool(await run(bridge.setting, bridge.ROLE_KEY)),
        "member_no": f"ID{int(await run(db.get_setting, f'gw_num:{username}', '0') or 0):03d}" if linked else "",
        "oauth_ready": await run(gateway.oauth_ready),
    }, headers={"Cache-Control": "no-store"})


async def gateway_discord_start(request):
    if not request.session.get("member"):
        return redirect("/members/login")
    if not await run(gateway.oauth_ready):
        flash(request, "Discord linking isn't set up yet. Please contact the owner.")
        return redirect("/gateway")
    state = secrets.token_urlsafe(24)
    request.session["gw_state"] = state
    join = request.query_params.get("join") == "1"
    request.session["gw_join"] = "1" if join else ""
    return RedirectResponse(gateway.authorize_url(_site_url(request), state, join), status_code=302)


async def gateway_discord_callback(request):
    if str(request.query_params.get("state", "")).startswith("ed."):
        # A poster linking Discord: their pages live under /editors, but Discord only knows this one address.
        return RedirectResponse("/editors/discord/back?" + urllib.parse.urlencode(
            {k: request.query_params[k] for k in ("code", "state", "error") if k in request.query_params}), status_code=303)
    username = request.session.get("member")
    if not username:
        return redirect("/members/login")
    q = request.query_params
    expected = request.session.pop("gw_state", None)
    if q.get("error"):
        flash(request, "Discord linking was cancelled.")
        return redirect("/gateway")
    if not expected or not hmac.compare_digest(str(q.get("state", "")), expected) or not q.get("code"):
        flash(request, "That Discord link expired. Press Link Discord account again.")
        return redirect("/gateway")
    if _too_many("gwlink:" + username, limit=10, window=600):
        flash(request, "Too many tries. Wait a few minutes and try again.")
        return redirect("/gateway")
    try:
        me = await run(gateway.exchange_code, str(q.get("code")), _site_url(request))
    except Exception as ex:  # noqa: BLE001
        log.warning("Gateway: Discord OAuth failed for %s: %s", username, ex)
        flash(request, f"Couldn't link Discord: {str(ex)[:160]}")
        return redirect("/gateway")
    uid = me["id"]
    dname = str(me.get("username") or "")
    await run(namehist.record_tags, [[str(uid), dname, "", me.get("tag", ""), me.get("tag_guild", "")]], "link")
    tb = _tag_ban_cfg(await run(db.get_setting, "gw_tag_ban", "{}"))
    if tb["on"] and uid not in OWNER_IDS and me.get("tag"):
        own = str(await run(bridge.setting, bridge.GUILD_KEY) or "")
        tg, tgid = me["tag"], me.get("tag_guild", "")
        listed = {t.lower() for t in tb["tags"]}
        if tgid != own and (tb["any_other"] or tg.lower() in listed or tgid in listed):
            if await run(bridge.ready):
                _bg(bridge.ban, uid, f"Tag ban: wears server tag {tg}")
            await run(gateway.add_ban, uid, username, me.get("name", dname), f"Tag ban: {tg}")
            return await _ban_bypass(request, username, uid, f"Tag ban: wears server tag {tg}", tag=tg)
    if uid not in OWNER_IDS and dname and dname.lower() != username.lower():
        # The website username must be the Discord username. A typo at sign-up
        # used to delete the account and bounce the member back to an empty
        # /join form, so they retyped the same typo and looped forever (the
        # flash sat above the fold). OAuth just proved who they are: rename
        # the still-unlinked account to the exact Discord username and carry
        # on linking below. Only if that name is already taken do we fall
        # back to removing the typo account, with /join prefilled correctly.
        u = await run(db.get_web_user, username)
        row = await run(gateway.get, username)
        if u is not None and not int(u.discord_user_id or 0) and (row is None or row.status == "pending") \
                and _valid_username(dname) and await run(gateway.rename_signup, username, dname):
            platform, browser, device, ua = _login_device_details(request)
            await run(db.add_device_log, platform, browser, device, "gateway_name_fixed",
                      f"Account '{username}' renamed to Discord username '{dname}' ({uid}) at link time",
                      "/gateway", ua, _client_ip(request))
            username = dname
            request.session["member"] = username
            request.session["gw_renamed"] = dname   # shown with the linked message below
        elif u is not None and not int(u.discord_user_id or 0) and (row is None or row.status == "pending"):
            _inv = await run(gateway.inviter_of, username)
            request.session["join_prefill"] = [dname, (_inv.inviter_username or _inv.inviter_name) if _inv else ""]
            await run(gateway.forget_signup, username)
            await run(gateway.delete, username)
            await run(db.delete_web_user, u.id)
            request.session.pop("member", None)
            platform, browser, device, ua = _login_device_details(request)
            await run(db.add_device_log, platform, browser, device, "gateway_name_mismatch",
                      f"Account '{username}' removed: Discord username is '{dname}' ({uid})", "/gateway", ua,
                      _client_ip(request))
            flash(request, f"Your website username must be your Discord username. Your Discord username is "
                           f"'{dname}', but this account was '{username}', so it was removed. "
                           f"Create a new account with the username '{dname}'.")
            return redirect("/join")
        elif dname.lower() != username.lower():
            flash(request, f"This Discord account (@{dname}) doesn't match this website account ({username}). "
                           f"Link the Discord account named '{username}'.")
            return redirect("/gateway")
    other = await run(db.get_web_user_by_discord, uid)
    if other is not None and other.username != username:
        if uid in await run(gateway.owner_ids):
            # The owner's own Discord, proved by this OAuth login. The
            # auto-created placeholder "owner" account holds his ID, so
            # linking it to his real account is not a second-account bypass:
            # move the link here, make this his owner member account, and
            # carry on with the normal link flow below. Never ban the owner.
            moved = await run(db.transfer_web_user_discord, username, uid, me["name"])
            if moved != "linked":
                flash(request, "Owner Discord link couldn't be moved. Try again in a minute.")
                return redirect("/gateway")
            await run(db.set_setting, "owner_member", username)
            _OWNM.update(at=0.0, v="")
            log.info("Owner Discord %s link moved from '%s' to '%s'", uid, other.username, username)
        else:
            # One Discord = one website account. Trying a second one is a bypass: ban this device and network.
            return await _ban_bypass(request, username, uid, f"Tried to link Discord {uid} that already belongs to "
                                                              f"'{other.username}' (second account)")
    locked = await run(gateway.joined, username)
    cur = await run(gateway.get, username)
    _wu = await run(db.get_web_user, username)
    _was = int(getattr(_wu, "discord_user_id", 0) or 0)
    if (locked and locked != uid) or (cur is not None and cur.discord_user_id and int(cur.discord_user_id) != uid) \
            or (_was and _was != uid):
        flash(request, "This account is already linked to a Discord account. It can't be unlinked or changed.")
        return redirect("/gateway" if not request.session.get("gw_join") else "/watch")
    banned = await run(db.discord_user_is_banned, uid) or await run(gateway.is_banned, uid)
    if not banned and uid not in OWNER_IDS and await run(bridge.ready):
        # The database is new, but Discord still remembers its bans: ask the server too.
        okb, resb = await run(bridge.call, "ban_check", 8, guild_id=await run(bridge.setting, bridge.GUILD_KEY), user_id=str(uid))
        banned = bool(okb and isinstance(resb, dict) and resb.get("banned"))
    if banned and uid not in OWNER_IDS:
        # A banned Discord account on a new account / device / WiFi is a bypass: hardware + IP ban this device too.
        return await _ban_bypass(request, username, uid, f"Banned Discord account {uid} tried to come back with website account '{username}'")
    ip = _client_ip(request)
    geo = await run(gateway.geolocate, ip)
    linked = await run(db.link_web_user_discord, username, uid, me["name"])
    if linked != "linked":
        flash(request, "That Discord account is already linked to another website account.")
        return redirect("/gateway")
    status = await run(gateway.save_link, username, uid, me["name"], me["avatar"], ip,
                       gateway.location_text(geo), str(geo.get("isp") or ""))
    await run(gateway.save_tokens, username, uid, me.get("token") or {})
    nick = await run(gateway.nick_for, username, me["name"])           # member number is given here
    if await run(bridge.ready):
        _bg(bridge.set_nick, uid, nick)        # works if they're already in the server; otherwise the sync does it
    await run(gateway.push_role, username, status == "approved")
    if status == "approved":
        await run(gateway.grant_member_access, uid, me["name"])
    platform, browser, device, ua = _login_device_details(request)
    await run(db.add_device_log, platform, browser, device, "gateway_discord_linked",
              f"Member {username} linked Discord {uid} ({me['name']}) · {gateway.location_text(geo) or 'location unknown'}",
              "/gateway", ua, ip)
    _ACCESS_CACHE.pop(username, None)
    if request.session.pop("gw_join", "") == "1":
        if status != "approved":
            flash(request, "You can join the server once the owner approves you.")
            return redirect("/gateway")
        tok = (me.get("token") or {}).get("access_token", "")
        ok, msg = await run(bridge.call, "join_guild", guild_id=await run(bridge.setting, bridge.GUILD_KEY),
                            user_id=str(uid), access_token=tok, role_id=await run(bridge.setting, bridge.ROLE_KEY),
                            nick=await run(gateway.nick_for, username, me["name"]))
        if ok:
            await run(gateway.set_joined, username, uid)
            _bg(bridge.log_line, "hopin", f"🚪 <@{uid}> **{me['name']}** joined the server from the website", 0x3CCF7A)
            flash(request, "✅ You're in the server now with your member role. Open Discord.")
        else:
            flash(request, f"Couldn't add you to the server ({msg}). Try again in a minute or open a ticket.")
        return redirect("/watch")
    _renamed = request.session.pop("gw_renamed", "")
    flash(request, (f"Username fixed to your exact Discord username: {_renamed} (same password). " if _renamed else "")
          + ("Discord linked. You're approved!" if status == "approved" else
             "Discord linked. Now wait for the owner to approve you."))
    return redirect("/gateway")


def _gw_when(d) -> str:
    if not d:
        return "—"
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(TZ).strftime("%b %d, %Y %I:%M %p")


async def gateway_admin_page(request):
    if not authed(request):
        return redirect("/login")
    tab = request.query_params.get("s", "pending")
    if tab not in ("pending", "approved", "rejected", "banned", "bot", "server", "tags", "kicks", "unlinked"):
        tab = "pending"
    cid = await run(gateway.client_id)
    rows = await run(gateway.list_requests, tab, 500) if tab in ("pending", "approved", "rejected") else []
    devices = await run(gateway.signup_info)
    invites = await run(gateway.invites_map)
    counts = await run(gateway.counts)
    # banned posters have their own page (/editors/owner/banned): this list is for members
    bans = [b for b in await run(gateway.list_bans) if not b.username.startswith("poster:")]
    device_bans = [b for b in await run(gateway.list_device_bans) if not b.username.startswith("poster:")]
    counts["banned"] = len(bans) + len(device_bans)
    unlinked = await run(gateway.unlinked)
    counts["unlinked"] = len(unlinked)
    counts["linked"] = await run(gateway.linked_count)
    extra = {}
    _tags = await run(namehist.tags_by_member)
    _own_guild = str(await run(bridge.setting, bridge.GUILD_KEY) or "")
    _logins = await run(db.member_recent_logins, [r.username for r in rows])
    _mdev = await run(db.device_map)
    for r in rows:
        d = devices.get(r.username)
        inv = invites.get(r.username)
        _md = _mdev.get(r.username) or {}
        extra[r.username] = {
            "logins": _logins.get(r.username, []),
            "locked_device": _md.get("label", "") if _md.get("linked") else "",
            "nets": await run(gateway.known_networks, r.username, int(r.discord_user_id or 0)),
            "sync": await run(gateway.sync_state, r.username),
            "device": d.device if d else "",
            "inviter": (inv.inviter_name or inv.inviter_username) if inv else "",
            "dups": await run(gateway.duplicates_of, r.username),
            "nick": await run(gateway.nick_for, r.username, r.discord_name) if r.status == "approved" else "",
            "tags": [(t.tag, t.tag_guild, t.first_seen.strftime("%Y-%m-%d %H:%M") if t.first_seen else "", t.source)
                     for t in _tags.get(str(r.discord_user_id or ""), [])],
        }
    bot = {"url": await run(bridge.bot_url), "has_secret": len(await run(bridge.secret)) >= 16,
           "secret": await run(bridge.secret) if tab == "bot" else "",
           "guild": await run(bridge.setting, bridge.GUILD_KEY), "role": await run(bridge.setting, bridge.ROLE_KEY),
           "ch": {k: await run(bridge.setting, v) for k, v in bridge.CH_KEYS.items()},
           "last_sync": await run(db.get_setting, "bot_last_sync", ""),
           "nick_format": await run(db.get_setting, gateway.NICK_FORMAT_KEY, "") or gateway.DEFAULT_NICK_FORMAT,
           "jobs": await run(bridge.recent_jobs, 15) if tab == "bot" else []}
    server = []
    _names = json.loads(await run(db.get_setting, "bot_member_names", "[]") or "[]")
    _linked = {}
    for r in await run(gateway.list_requests, None, 100000):
        if r.discord_user_id:
            _linked[str(r.discord_user_id)] = r
    _hist = await run(namehist.all_history)
    for row_ in _names:
        uid, uname, nick = row_[0], row_[1], row_[2]
        wtag = row_[3] if len(row_) > 3 else ""
        r = _linked.get(uid)
        h = _hist.get(uid, [])
        num = await run(db.get_setting, f"gw_num:{r.username}", "") if r else ""
        server.append({"id": uid, "name": uname, "nick": nick, "tag": wtag, "account": r.username if r else "",
                       "status": r.status if r else "", "num": num,
                       "hist": [(x.username, x.display, x.first_seen.strftime("%Y-%m-%d %H:%M") if x.first_seen else "") for x in h],
                       "changes": max(0, len(h) - 1)})
    server.sort(key=lambda x: (bool(x["account"]), x["name"].lower()))
    counts["server"] = len(server)
    counts["server_with"] = sum(1 for x in server if x["account"])
    counts["server_without"] = len(server) - counts["server_with"]
    if tab == "bot" and bot["url"] and bot["has_secret"]:
        bot["channels"], bot["channels_error"] = await run(bridge.channels, request.query_params.get("refresh") == "1")
    else:
        bot["channels"], bot["channels_error"] = [], ""
    _sw = await run(feature_switches, True)
    return templates.TemplateResponse(request=request, name="gateway_admin.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
        "signup_closed": _sw["signup_closed"], "poster_open": await run(_poster_open), "features": [(k, n, k in _sw["off"]) for k, n, _ in FEATURES],
        "videoai_on": (await run(db.get_setting, "vgen_on", "1")) == "1",
        "shield_max": (await run(db.get_setting, "shield_force", "0")) == "1",
        "imageai_on": (await run(db.get_setting, "istudio_on", "1")) == "1",
        "tab": tab, "rows": rows, "unlinked": unlinked, "counts": counts, "server": server, "own_guild": _own_guild,
        "kick_log": await run(namehist.kick_history) if tab == "kicks" else [],
        "ban_nets": {b.id: await run(gateway.known_networks, b.username, int(b.discord_user_id or 0)) for b in bans} if tab == "banned" else {},
        "tag_log": [(t.discord_id, t.username, t.tag, t.tag_guild, t.first_seen.strftime("%Y-%m-%d %H:%M") if t.first_seen else "", t.source)
                    for t in await run(namehist.tag_history, "", 2000)] if tab == "tags" else [],
        "auto_kick": int(await run(db.get_setting, "gw_auto_kick_hours", "0") or 0),
        "auto_mode": await run(db.get_setting, "gw_auto_mode", "kick") or "kick",
        "tag_ban": _tag_ban_cfg(await run(db.get_setting, "gw_tag_ban", "{}")),
        "web_only": (await run(db.get_setting, "gw_web_only", "1")) == "1",
        "noacct_kick": (await run(db.get_setting, "gw_noacct_kick", "0")) == "1",
        "protect_role": await run(db.get_setting, "gw_protect_role", ""),
        "require_role": (await run(db.get_setting, "gw_require_role", "0")) == "1",
        "purge": dict(_PURGE),
        "signup_cd": await run(gateway.active_cooldowns),
        "signup_list": await run(gateway.list_cooldowns),
        "guild_roles": await run(_guild_roles),
        "slot_keys": await run(slotkeys.all_keys),
        "role_keep": (await run(db.get_setting, "gw_role_keep_before", "")) not in ("", "off"),
        "del_invites": (await run(db.get_setting, "gw_del_invites", "0")) == "1",
        "banned_ids": {str(b.discord_user_id) for b in bans if b.discord_user_id}, "bans": bans, "device_bans": device_bans, "extra": extra, "bot": bot,
        "invite": await run(gateway.invite_url), "client_id": cid,
        "has_secret": bool(await run(gateway.client_secret)), "oauth_ready": bool(cid) and bool(await run(gateway.client_secret)),
        "redirect_uri": gateway.redirect_uri(_site_url(request)), "when": _gw_when,
        "verify_url": _site_url(request) + "/gateway", "site_url": gateway.PUBLIC_URL or _site_url(request),
        "metadata_ready": await run(gateway.metadata_ready)})


async def gateway_admin_settings(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    invite = str(form.get("invite", "")).strip()
    if invite and not invite.startswith(("https://discord.gg/", "https://discord.com/invite/", "https://www.discord.gg/")):
        flash(request, "The invite link should look like https://discord.gg/yourcode")
        return redirect("/gateway-admin")
    await run(db.set_setting, gateway.INVITE_KEY, invite)
    cid = str(form.get("client_id", "")).strip()
    if cid and not cid.isdigit():
        flash(request, "The Client ID is a number. Copy it from the OAuth2 page.")
        return redirect("/gateway-admin")
    await run(db.set_setting, gateway.CLIENT_ID_KEY, cid)
    secret = str(form.get("client_secret", "")).strip()
    if secret:
        await run(db.set_setting, gateway.CLIENT_SECRET_KEY, secret)
    flash(request, "Gateway settings saved.")
    return redirect("/gateway-admin")


async def gateway_admin_decide(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    username = str(form.get("username", "")).strip()
    action = str(form.get("action", ""))
    status = {"approve": "approved", "reject": "rejected", "pending": "pending"}.get(action)
    if not username or not status:
        return redirect("/gateway-admin")
    if status == "approved":
        _pre = await run(gateway.get, username)
        _wu = await run(db.get_web_user, username)
        if _pre is None or not int(_pre.discord_user_id or 0) or _wu is None or int(_wu.discord_user_id or 0) != int(_pre.discord_user_id):
            flash(request, f"{username} has no linked Discord ID yet. They must link Discord before approval.")
            return redirect("/gateway-admin?s=unlinked")
    row = await run(gateway.decide, username, status, str(form.get("note", "")).strip())
    _ACCESS_CACHE.pop(username, None)
    if row is None:
        flash(request, "That request was not found.")
        return redirect("/gateway-admin")
    sync = await run(gateway.push_role, username, status == "approved")
    notes = [sync]
    uid = int(row.discord_user_id or 0)
    if uid and await run(bridge.ready):
        ok, msg = await run(bridge.set_member_role, uid, status == "approved")
        not_in = "Unknown Member" in str(msg)
        if status == "approved" and not_in:
            notes.append("Not in the Discord server yet: they get the role and the name when they tap Authorize & join on the website")
        else:
            notes.append("Bot role: " + ("done" if ok else msg))
        if status == "approved" and not not_in:
            nick = await run(gateway.nick_for, username, row.discord_name)
            okn, msgn = await run(bridge.set_nick, uid, nick)
            notes.append(f"Name: {nick}" if okn else f"Name not changed ({msgn})")
            await run(bridge.dm, uid, "You're approved! ✅",
                      "The owner approved your account.\nJoin the server from the website (tap **Authorize & join**): "
                      + (gateway.PUBLIC_URL or _site_url(request)) + "/watch")
            await run(bridge.log_line, "hopin", f"✅ **{row.discord_name or username}** (<@{uid}>) was approved", 0x3CCF7A)
        elif status == "rejected":
            await run(bridge.log_line, "hopin", f"⛔ **{row.discord_name or username}** (<@{uid}>) was rejected", 0xFF8080)
    flash(request, {"approved": f"Approved {row.discord_name or username}.",
                    "rejected": f"Rejected {row.discord_name or username}.",
                    "pending": f"Moved {row.discord_name or username} back to waiting."}[status] + " " + " · ".join(notes))
    return redirect("/gateway-admin?s=" + {"approved": "approved", "rejected": "rejected"}.get(status, "pending"))


async def gateway_admin_unlinked(request):
    """Remove an account that never linked Discord. A linked account is never touched here."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    username = str(form.get("username", "")).strip()
    u = await run(db.get_web_user, username)
    row = await run(gateway.get, username)
    if u is None:
        flash(request, "That account is already gone.")
    elif int(u.discord_user_id or 0) or (row is not None and int(row.discord_user_id or 0)):
        flash(request, f"{username} just linked Discord, so it was not removed. Look in Waiting.")
    else:
        await run(gateway.forget_signup, username)
        await run(gateway.delete, username)
        await run(db.delete_web_user, u.id)
        _ACCESS_CACHE.pop(username, None)
        flash(request, f"Removed {username}. That person can sign up again.")
    return redirect("/gateway-admin?s=unlinked")


async def gateway_slot_redeem(request):
    """Member enters a slot key on the gateway page: first N get approved right away."""
    form, resp = await public_post(request)
    if resp:
        return resp
    username = request.session.get("member")
    if not username:
        return redirect("/members/login")
    row = await run(gateway.get, username)
    uid = int(getattr(row, "discord_user_id", 0) or 0)
    wu = await run(db.get_web_user, username)
    if row is None or not uid or wu is None or not wu.active or int(wu.discord_user_id or 0) != uid:
        flash(request, "Link your Discord first, then enter the slot key.")
        return redirect("/gateway")
    if row.status == "approved":
        flash(request, "You're already approved.")
        return redirect("/gateway")
    if await run(gateway.is_banned, uid, username):
        flash(request, "This account is banned. A slot key can't be used.")
        return redirect("/gateway")
    ok, msg = await run(slotkeys.redeem, str(form.get("key", "")), username, uid, row.discord_name or "")
    if not ok:
        flash(request, msg)
        return redirect("/gateway")
    row = await run(gateway.decide, username, "approved", "Slot key")
    _ACCESS_CACHE.pop(username, None)
    await run(gateway.push_role, username, True)
    if await run(bridge.ready):
        await run(bridge.set_member_role, uid, True)
        nick = await run(gateway.nick_for, username, row.discord_name)
        await run(bridge.set_nick, uid, nick)
        await run(bridge.log_line, "hopin", f"🎟️ **{row.discord_name or username}** (<@{uid}>) got in with a slot key ({msg})", 0x3CCF7A)
        _bg(bridge.log_line, "codes", f"🎟️ Slot key used by **{row.discord_name or username}** (<@{uid}>) · {msg}")
    flash(request, "🎟️ " + msg + " You're approved. Tap Authorize & join below.")
    return redirect("/gateway")


async def gateway_admin_slots(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    act = str(form.get("act", ""))
    if act == "new":
        code = await run(slotkeys.create, parse_int(form.get("slots")) or 10, str(form.get("label", "")).strip())
        _bg(bridge.log_line, "codes", f"🎟️ New slot key made · {parse_int(form.get('slots')) or 10} slots")
        flash(request, f"🎟️ New slot key: {code} · {parse_int(form.get('slots')) or 10} slots. Share it: the first ones to enter it on the website get in.")
    elif act in ("on", "off"):
        await run(slotkeys.set_active, parse_int(form.get("id")), act == "on")
    elif act == "del":
        await run(slotkeys.remove, parse_int(form.get("id")))
    return redirect("/gateway-admin?s=slots")


_PURGE = {"running": False, "kicked": 0, "left": None, "msg": ""}


async def _purge_loop(site_url: str):
    """Keeps asking the bot to kick in batches until nobody is left (or it stops making progress)."""
    _PURGE.update(running=True, kicked=0, left=None, msg="Starting…")
    try:
        guild = await run(bridge.setting, bridge.GUILD_KEY)
        posters = await run(_posters)
        if posters is None:
            _PURGE["msg"] = "Stopped: the list of posters can't be read right now, so they could be kicked by mistake. Try again in a minute."
            return
        cfg = dict(guild_id=guild, protect_role=await run(db.get_setting, "gw_protect_role", ""),
                   require_role=(await run(db.get_setting, "gw_require_role", "0")) == "1",
                   no_account=(await run(db.get_setting, "gw_noacct_kick", "0")) == "1",
                   approved=[str(r.discord_user_id) for r in await run(gateway.list_requests, "approved", 100000) if r.discord_user_id]
                   + [p["id"] for p in posters],                    # only means "keep" here
                   accounts=await run(_account_discord_ids), owners=[str(x) for x in OWNER_IDS], site_url=site_url)
        if not cfg["require_role"] and not cfg["no_account"]:
            cfg["require_role"] = bool(cfg["protect_role"])
        stuck = 0
        for _ in range(200):
            ok, res = await run(bridge.call, "purge", 58, **cfg)
            if not ok or not isinstance(res, dict):
                _PURGE["msg"] = f"Bot error: {str(res)[:150]}"
                stuck += 1
                if stuck >= 3:
                    break
                await asyncio.sleep(20)
                continue
            got = res.get("kicked") or []
            _PURGE["kicked"] += len(got)
            _PURGE["left"] = res.get("left", 0)
            for uid, name in got[:60]:
                await run(namehist.log_kick, uid, name, "kick_all", "Kick all: no Hustler role / not verified")
            _PURGE["msg"] = f"Kicked {_PURGE['kicked']}, {res.get('left', 0)} left"
            if not res.get("left"):
                break
            stuck = stuck + 1 if not got else 0
            if stuck >= 3:
                _PURGE["msg"] += " (Discord is slowing us down, stopped; press again later)"
                break
            await asyncio.sleep(3 if got else 30)
        _bg(bridge.log_line, "hopin", f"👢 **Kick all** finished: {_PURGE['kicked']} removed (no Hustler role / not verified). Each got a DM with the website link.", 0xF5B54A)
    except Exception as e:  # noqa: BLE001
        _PURGE["msg"] = f"Stopped: {type(e).__name__}"
    finally:
        _PURGE["running"] = False


async def gateway_admin_purge(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    if not await run(bridge.ready):
        flash(request, "The Discord bot isn't connected. Check Overview (it must be Online).")
    elif not await run(db.get_setting, "gw_protect_role", ""):
        flash(request, "Pick the Hustler role in Staff line first and press Save.")
    elif _PURGE["running"]:
        flash(request, "Kick all is already running: " + _PURGE["msg"])
    else:
        asyncio.get_running_loop().create_task(_purge_loop(gateway.PUBLIC_URL or _site_url(request)))
        flash(request, "👢 Kick all started. Everyone below Hustler without the role (or not verified) is being removed now, "
                       "about 50 a minute, each with a DM. Refresh to see the count.")
    return redirect("/gateway-admin")


async def gateway_admin_protect(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    rid = str(form.get("role_id", "")).strip()
    await run(db.set_setting, "gw_protect_role", rid if rid.isdigit() else "")
    await run(db.set_setting, "gw_require_role", "1" if form.get("require") == "1" and rid.isdigit() else "0")
    if form.get("require") == "1" and rid.isdigit():
        _bg(_quick_sync)
    flash(request, "Saved. Roles ABOVE the chosen role are staff and never auto-kicked. The chosen role and everything below it can be kicked."
          if rid else "Saved: only owners and bots are protected.")
    return redirect(request.headers.get("referer") or "/gateway-admin")


async def member_drive_unlink_admin(request):
    """Owner only: unlink a member's Google Drive (they must link again before making videos)."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    user = str(form.get("username", ""))[:40]
    if await run(gdrive.unlink, user):
        await run(notice_add, user, "Google Drive unlinked",
                  "The owner unlinked your Google Drive. Link it again on Skill video before you make a video.")
        flash(request, f"{user}: Google Drive unlinked.")
    else:
        flash(request, f"{user} has no Google Drive linked.")
    return redirect("/member-accounts")


async def member_credits_admin(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    if form.get("action") == "cfg":
        pool = form.get("pool") if form.get("pool") in credits.POOLS else "sv"
        await run(credits.save_cfg, parse_int(form.get("daily")) or 0, parse_int(form.get("cost")) or 30, str(form.get("contact", "")), pool)
        if form.get("chat_daily") is not None and str(form.get("chat_daily")).strip().isdigit():
            await run(db.set_setting, "chat_daily", str(min(10000, int(form.get("chat_daily")))))
        flash(request, f"{credits.POOLS[pool]} credits settings saved.")
        return redirect("/member-accounts#credits")
    who = str(form.get("user", "")).strip().lstrip("@")
    wu = await run(db.get_web_user, who)
    if wu is None and who.isdigit():
        wu = await run(db.get_web_user_by_discord, int(who))
    if wu is None:
        flash(request, f"No website account '{who}'. Use the website username or Discord ID.")
        return redirect("/member-accounts#credits")
    d = str(form.get("daily", "")).strip()
    pool = form.get("pool") if form.get("pool") in credits.POOLS else "sv"
    pn = credits.POOLS[pool]
    st = await run(credits.set_member, wu.username, "default" if d.lower() == "default" else (int(d) if d.isdigit() else None),
                   parse_int(form.get("bonus")) or 0, form.get("reset") == "1", pool)
    if (parse_int(form.get("bonus")) or 0) > 0 and getattr(wu, "discord_user_id", 0):
        await run(notice_add, wu.username, f"⚡ {pn} credits added", f"The owner added {parse_int(form.get('bonus'))} {pn} credits. You now have {st['left']}.")
        _bg(bridge.dm, int(wu.discord_user_id), f"⚡ {pn} credits added", f"You got {parse_int(form.get('bonus'))} {pn} credits. You now have {st['left']}.")
    flash(request, f"{wu.username}: {st['left']} {pn} credits now (daily {st['daily']}{' (own)' if st['own_daily'] else ''}, bonus {st['bonus']}).")
    return redirect("/member-accounts#credits")


async def member_signup_cooldown_reset(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    back = "/gateway-admin" if form.get("back") == "/gateway-admin" else "/member-accounts"
    who = re.sub(r"\D", "", str(form.get("discord_id", "")))[:20]
    if who:
        uid = int(who)
        wu = await run(db.get_web_user_by_discord, uid)
        row = await run(gateway.get_by_discord, uid)
        username = (wu.username if wu else "") or (row.username if row else "")
        if not username:
            flash(request, f"No website account is linked to Discord ID {uid}.")
            return redirect(back)
        await run(db.set_setting, f"pcd_reset:{username}", db.utcnow().isoformat())   # prompt cooldown
        n = await run(gateway.clear_cooldowns_for, username, uid)                    # sign-up cooldown on their devices
        _ACCESS_CACHE.pop(username, None)
        await run(notice_add, username, "✅ Your cooldown was reset",
                  "The owner reset your cooldown. You can use the website again right now (prompts and sign-up).")
        dm = ""
        if await run(bridge.ready):
            ok, msg = await run(bridge.dm, uid, "✅ Your cooldown was reset",
                                "The owner reset your cooldown. You can use the website again now: "
                                + (gateway.PUBLIC_URL or _site_url(request)) + "/watch")
            dm = " DM sent ✅." if ok else " DM failed (they'll see it on the website)."
        else:
            dm = " They'll see it on the website."
        _bg(bridge.log_line, "codes", f"⏳ Cooldown reset for **{username}** (<@{uid}>)")
        flash(request, f"⏳ Cooldown reset for {username} (prompts + {n} sign-up lock{'s' if n != 1 else ''}).{dm} Bans were not touched.")
        return redirect(back)
    n = await run(gateway.clear_cooldowns)
    flash(request, f"⏳ Sign-up cooldown reset. They can make an account again. Bans were not touched.")
    return redirect("/gateway-admin" if form.get("back") == "/gateway-admin" else "/member-accounts")


async def gateway_cooldown_one(request):
    """Lift one sign-up lock; with a Discord ID the bot DMs them that they can sign up now."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    info = await run(gateway.clear_cooldown, parse_int(form.get("id")))
    if info is None:
        flash(request, "That cooldown is already gone.")
        return redirect("/gateway-admin")
    who = re.sub(r"\D", "", str(form.get("discord_id", "")))[:20]
    note = ""
    if who:
        link = (gateway.PUBLIC_URL or _site_url(request)) + "/join"
        if await run(bridge.ready):
            ok, msg = await run(bridge.dm, int(who), "✅ You can make your account now",
                                f"The owner reset your sign-up cooldown. Make your website account here: {link}\n"
                                "Type the Discord username of the member who invited you (they must be approved).")
            note = " DM sent ✅." if ok else (" DM failed: they're not in your Discord server, so Discord blocks it."
                                              if "mutual guild" in msg else f" DM failed ({msg[:80]}).")
        else:
            note = " The bot is offline, so no DM was sent."
        _bg(bridge.log_line, "codes", f"⏳ Sign-up cooldown reset for **{info['user'] or 'someone'}** (<@{who}>)")
    flash(request, f"⏳ Sign-up cooldown reset for {info['user'] or 'that device'} ({info['device'] or 'device'}).{note} Bans were not touched.")
    return redirect("/gateway-admin")


async def member_times_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    now = webtimes.datetime.now(webtimes.ET)
    ph_now = now.astimezone(webtimes.PH)
    live = [n["name"] for _k, _p, _key, n, _s, _e in webtimes.live_now(now)]
    resp = templates.TemplateResponse(request=request, name="member_times.html", context={
        "username": request.session.get("member", ""),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
        "fx": await webtimes.usd_php_cached(),
        "ph_now": webtimes.fmt(ph_now, webtimes.PH, True),
        "us_now": f"{webtimes.fmt(now, webtimes.ET, True)} ET",
        "live": live,
        "timeline": [("YouTube automation", webtimes.timeline_rows(webtimes.YOUTUBE, now)),
                     ("Facebook automation", webtimes.timeline_rows(webtimes.FACEBOOK, now))],
    })
    _set_dev_cookie(resp, new)
    return resp



async def activity_page(request):
    """Owner's member-activity page, opened with a secret link (no login)."""
    tok = str(request.path_params.get("token", ""))
    if not hmac.compare_digest(tok, await run(activity.token)):
        return PlainTextResponse("Not found", status_code=404)
    d = await run(activity.build, set(OWNER_IDS))
    return templates.TemplateResponse(request=request, name="activity.html", context={
        "d": d, "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME,
        "updated": dt.datetime.now(TZ).strftime("%b %d, %I:%M %p"),
    }, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


async def activity_new_link(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    await run(activity.new_token)
    flash(request, "New activity link made. The old link no longer works.")
    return redirect("/dashboard")


# ---------- Raw clips API for the Claude skill ----------
def _skill_hash(key: str) -> str:
    return hashlib.sha256(("rawclips-skill:" + key).encode()).hexdigest()


async def member_clip_skill_key(request):
    """A member makes (or replaces) their personal Raw clips key for the Claude skill."""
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
        flash(request, "Unlock Raw clips first.")
        return redirect("/watch/clips")
    old = await run(db.get_setting, f"skillkey_of:{username}", "")
    if old:
        await run(db.set_setting, f"skillkey:{old}", "")
    key = "RCS-" + secrets.token_urlsafe(24)
    h = _skill_hash(key)
    await run(db.set_setting, f"skillkey:{h}", username)
    await run(db.set_setting, f"skillkey_of:{username}", h)
    flash(request, f"Your Claude skill key (copy it now, it's shown once): {key}")
    return redirect("/watch/clips#skill")


async def _skill_user(request):
    """(username, error_response). The key comes as ?key=... or an Authorization: Bearer header."""
    key = request.query_params.get("key", "") or request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if _too_many("rcapi:" + _client_ip(request), limit=120, window=300):
        return None, JSONResponse({"ok": False, "error": "Too many requests. Wait a few minutes."}, status_code=429)
    if not key.startswith("RCS-"):
        return None, JSONResponse({"ok": False, "error": "Missing or wrong key. Make one on the Raw clips page."}, status_code=401)
    username = await run(db.get_setting, f"skillkey:{_skill_hash(key)}", "")
    if not username:
        return None, JSONResponse({"ok": False, "error": "That key doesn't work anymore. Make a new one on the Raw clips page."}, status_code=401)
    if await _member_access(username):
        return None, JSONResponse({"ok": False, "error": "Your member access isn't active."}, status_code=403)
    acct = await run(db.get_web_user, username)
    if not await run(clipfinder.has_access, int(getattr(acct, "discord_user_id", 0) or 0)):
        return None, JSONResponse({"ok": False, "error": "Raw clips access was removed."}, status_code=403)
    return username, None


def _clip_json(c) -> dict:
    return {"id": c.id, "title": c.title, "channel": c.channel, "url": f"https://www.youtube.com/watch?v={c.video_id}"
            if c.platform == "youtube" else (c.source_url or ""), "seconds": c.seconds,
            "length": clipfinder.fmt_len(c.seconds), "views": c.views, "topic": c.tag,
            "platform": c.platform, "thumb": c.thumb,
            "taken_at": c.claimed_at.isoformat() + "Z" if c.claimed_at else None}


async def api_rawclips_search(request):
    username, err = await _skill_user(request)
    if err:
        return err
    qp = request.query_params
    rows = await run(clipfinder.clips, qp.get("topic", "")[:60], qp.get("q", "")[:80], qp.get("sort", "new"),
                     False, qp.get("length", ""), min(int(qp.get("limit", "20") or 20), 50), "free", "", "youtube")
    limit = int(await run(db.get_setting, "clipfinder_daily", "10") or 10)
    return JSONResponse({"ok": True, "clips": [_clip_json(c) for c in rows],
                         "topics": [t for t, _n in await run(clipfinder.tags)],
                         "can_take_today": max(0, limit - await run(clipfinder.taken_today, username))})


async def api_rawclips_mine(request):
    username, err = await _skill_user(request)
    if err:
        return err
    rows = await run(clipfinder.clips, "", "", "claimed", False, "", 100, "", username)
    return JSONResponse({"ok": True, "clips": [_clip_json(c) for c in rows]})


async def api_rawclips_take(request):
    username, err = await _skill_user(request)
    if err:
        return err
    limit = int(await run(db.get_setting, "clipfinder_daily", "10") or 10)
    if await run(clipfinder.taken_today, username) >= limit:
        return JSONResponse({"ok": False, "error": f"You already took {limit} clips in the last 24 hours."}, status_code=429)
    acct = await run(db.get_web_user, username)
    clip, why = await run(clipfinder.claim, parse_int(request.query_params.get("id")) or 0, username,
                          int(getattr(acct, "discord_user_id", 0) or 0))
    if clip is None:
        return JSONResponse({"ok": False, "error": why}, status_code=409)
    await _record_member_activity(request, username, "rawclip_take_skill", "/api/rawclips/take", clip.title[:120])
    return JSONResponse({"ok": True, "clip": _clip_json(clip)})


async def gateway_admin_linked_role(request):
    """One time: register the 'Approved by the owner' linked-role requirement with Discord."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    token = str(form.get("bot_token", "")).strip()
    if str(form.get("done_elsewhere", "")) == "1":
        await run(db.set_setting, "gw_metadata_ok", "1")
        flash(request, "Marked as registered. Now finish steps 2-5 below.")
        return redirect("/gateway-admin")
    if not await run(gateway.oauth_ready):
        flash(request, "Save the Client ID and Client Secret first.")
        return redirect("/gateway-admin")
    if not token:
        flash(request, "Paste the bot token from the Developer Portal → Bot page.")
        return redirect("/gateway-admin")
    try:
        await run(gateway.register_metadata, token)
    except Exception as ex:  # noqa: BLE001
        flash(request, f"Couldn't set up the linked role: {str(ex)[:160]}")
        return redirect("/gateway-admin")
    flash(request, "Linked role requirement saved in Discord. The token was not stored. Now finish steps 3-5 below.")
    return redirect("/gateway-admin")


_BLACK = HTMLResponse('<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">'
                      '<meta name="robots" content="noindex"><title></title></head>'
                      '<body style="margin:0;background:#000;min-height:100vh"></body></html>', status_code=403)


class GatewayBlackScreen(BaseHTTPMiddleware):
    """Anyone who reaches a member page without passing the gateway (no Discord link, not approved,
    or rejected) only gets a black screen. The gateway page itself and logging in stay open."""
    OPEN = {"/gateway", "/members/login", "/members/logout", "/members/reset-password", "/join", "/manifest.webmanifest"}

    async def dispatch(self, request, call_next):
        path = request.url.path
        if _is_member_path(path) and path not in self.OPEN and not path.startswith("/gateway/"):
            user = request.session.get("member")
            if user and not authed(request):
                why = await _member_access(str(user))
                if why in _GW_REASONS:
                    if path.startswith("/watch/api") or path.startswith("/api/") or request.headers.get("accept", "").startswith("application/json"):
                        return JSONResponse({"ok": False, "error": "link your Discord on the website first"}, status_code=403)
                    if why in ("nolink", "pending", "left"):
                        # Not linked / not approved / not in the Discord server: nothing works
                        # until they pass the gateway and join the server through the website.
                        request.session["flash"] = (
                            "Link your Discord account first. Without it, the website can't be used."
                            if why == "nolink" else
                            "Join the Discord server from this page first. An invite from someone else doesn't count."
                            if why == "left" else "Your account is waiting for approval.")
                        return RedirectResponse("/gateway", status_code=303)
                    return HTMLResponse(_BLACK.body, status_code=403)
        return await call_next(request)


# ---------- gateway: bans ----------
def _device_names(username: str, uid: int) -> list:
    """Device names (never IPs) known for this person, for DMs and Discord reports."""
    names = []
    for n in gateway.known_networks(username, int(uid or 0)):
        d = (n.get("device") or "").strip()
        if d and d not in names:
            names.append(d)
    return names[:5]


def _notify_removed(uid: int, kind: str, reason: str, devices: list, hardware: bool) -> None:
    """DM the person BEFORE the ban / kick (after it the bot can't reach them)."""
    if not uid or not bridge.ready():
        return
    dev = ("\n📱 **Device:** " + ", ".join(devices)) if devices else ""
    if kind == "ban":
        bridge.dm(uid, "🚫 You are banned · HARDWARE BANNED",
                  "You were banned from the server and the website.\n"
                  + ("🚫 **HARDWARE BANNED**: this device and network can't use the website with any account." if hardware
                     else "🚫 **HARDWARE BANNED** on the website.")
                  + dev + f"\n**Reason:** {reason}\nOnly the owner can lift this ban.")
    else:
        bridge.dm(uid, "👢 You were kicked from the server",
                  f"You were removed from the Discord server.{dev}\n**Reason:** {reason}\n"
                  "You can only come back through the website (create account → link Discord → approved → Authorize & join).")


async def gateway_admin_kick(request):
    """Kick one Discord member from the server (they can join again)."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    uid = str(form.get("uid", "")).strip()
    name = str(form.get("name", "")).strip()[:40]
    target = str(form.get("target", "")).strip()
    if not uid and target:                      # typed in the "Kick or ban someone now" box
        if target.isdigit():
            uid = target
        else:
            t = target.lstrip("@").lower()
            for row_ in json.loads(await run(db.get_setting, "bot_member_names", "[]") or "[]"):
                if t in (str(row_[1]).lower(), str(row_[2]).lower()):
                    uid, name = str(row_[0]), str(row_[1])
                    break
            if not uid:
                row = await run(gateway.search_linked, target)
                if row is None:
                    row = await run(gateway.get, target)
                if row is not None and row.discord_user_id:
                    uid, name = str(row.discord_user_id), row.discord_name or row.username
        if not uid:
            flash(request, f"No member matches '{target}'. Use their Discord ID (17-20 digits).")
            return redirect(request.headers.get("referer") or "/gateway-admin")
    name = name or uid
    if not (uid.isdigit() and 15 <= len(uid) <= 22):
        flash(request, "That isn't a Discord ID.")
        return redirect(request.headers.get("referer") or "/gateway-admin")
    if int(uid) in OWNER_IDS:
        flash(request, "You can't kick the owner.")
        return redirect("/gateway-admin?s=server")
    wu = await run(db.get_web_user_by_discord, int(uid))
    devs = await run(_device_names, wu.username if wu else "", int(uid))
    await run(_notify_removed, int(uid), "kick", "Kicked by the owner", devs, False)
    ok, msg = await run(bridge.kick, int(uid), "Kicked by the owner")
    if ok:
        await run(namehist.log_kick, uid, name, "manual", "Kicked by the owner" + (f" · device: {', '.join(devs)}" if devs else ""))
        _bg(bridge.log_line, "hopin", f"👢 **KICKED** · **{name}** (<@{uid}>)" + (f"\n📱 Device: {', '.join(devs)}" if devs else ""), 0xF5B54A)
    flash(request, f"Kicked {name}." if ok else f"Couldn't kick {name}: {msg}")
    return redirect("/gateway-admin?s=server")


def _role_keep_before() -> str:
    """Set once on a fresh database: members already in the server keep their role (no mass role removal)."""
    v = db.get_setting("gw_role_keep_before", "")
    if v == "off":
        return ""
    if not v:
        v = dt.datetime.now(dt.timezone.utc).isoformat()
        db.set_setting("gw_role_keep_before", v)
    return v


async def gateway_admin_rolekeep(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    await run(db.set_setting, "gw_role_keep_before", "off" if form.get("off") == "1" else "")
    flash(request, "Old members are no longer protected: anyone not approved loses the member role." if form.get("off") == "1"
          else "Old members keep their member role until they re-register.")
    return redirect("/gateway-admin?s=bot")


def _web_only_since() -> str:
    v = db.get_setting("gw_web_only_since", "")
    if not v:
        v = dt.datetime.now(dt.timezone.utc).isoformat()
        db.set_setting("gw_web_only_since", v)
    return v


async def gateway_admin_webonly(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    on = form.get("on") == "1"
    was = (await run(db.get_setting, "gw_web_only", "1")) == "1"
    await run(db.set_setting, "gw_web_only", "1" if on else "0")
    if on and not was:
        await run(db.set_setting, "gw_web_only_since", dt.datetime.now(dt.timezone.utc).isoformat())
    await run(db.set_setting, "gw_del_invites", "1" if form.get("del_inv") == "1" else "0")
    flash(request, "🌐 Website-only join is ON: anyone who joins Discord without being approved on the website is removed."
          if on else "🌐 Website-only join is OFF.")
    return redirect(request.headers.get("referer") or "/gateway-admin")


_ROLES_CACHE = {"at": 0.0, "list": []}


def _guild_roles() -> list:
    """Server roles, highest first (cached 5 minutes)."""
    if time.time() - _ROLES_CACHE["at"] < 300 and _ROLES_CACHE["list"]:
        return _ROLES_CACHE["list"]
    guild = bridge.setting(bridge.GUILD_KEY)
    if not guild or not bridge.ready():
        return []
    ok, res = bridge.call("roles", guild_id=guild)
    if ok and isinstance(res, list):
        _ROLES_CACHE.update(at=time.time(), list=res)
        return res
    return _ROLES_CACHE["list"]


def _account_discord_ids() -> list:
    """Discord IDs that belong to a website account (linked on the account, or joined through the website)."""
    ids = {str(u.discord_user_id) for u in db.list_web_users() if getattr(u, "discord_user_id", 0)}
    for r in gateway.list_requests(None, 100000):
        if r.discord_user_id:
            ids.add(str(r.discord_user_id))
    ids |= {p["id"] for p in _posters() or []}
    with db.Session() as s:
        from sqlalchemy import select
        for (k, v) in s.execute(select(db.Setting.key, db.Setting.value).where(db.Setting.key.like("gw_joined:%"))):
            if str(v).isdigit():
                ids.add(str(v))
    return sorted(ids)


async def gateway_admin_noacct(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    on = form.get("on") == "1"
    await run(db.set_setting, "gw_noacct_kick", "1" if on else "0")
    if on:
        _bg(_quick_sync)
    flash(request, "👢 No website account = kick is ON. Everyone in the server without a website account is removed "
          "(about 16 a minute) and gets a DM with the website link. Bans are not touched." if on else
          "👢 No website account = kick is OFF.")
    return redirect(request.headers.get("referer") or "/gateway-admin")


_tag_ban_cfg = gateway.tag_ban_cfg          # shared with the posters' pages (/editors)


async def gateway_admin_tagban(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    tags = [t.strip().lstrip("#")[:22] for t in re.split(r"[,\n]", str(form.get("tags", ""))) if t.strip()][:100]
    cfg = {"on": form.get("on") == "1", "tags": tags, "any_other": form.get("any_other") == "1",
           "action": "kick" if form.get("action") == "kick" else "ban", "skip_approved": form.get("skip_approved") == "1"}
    await run(db.set_setting, "gw_tag_ban", json.dumps(cfg))
    flash(request, ("🏷️ Tag ban is ON." if cfg["on"] else "🏷️ Tag ban is OFF.") + " The bot checks on every sync (about every 5 min).")
    return redirect(request.headers.get("referer") or "/gateway-admin")


async def gateway_admin_lookup(request):
    """Everything known about one Discord ID: account, names, tags, kicks, bans, IPs and devices, codes."""
    if not authed(request):
        return redirect("/login")
    q = re.sub(r"\D", "", request.query_params.get("id", ""))[:22]
    info = None
    if q:
        uid = int(q)
        wu = await run(db.get_web_user_by_discord, uid)
        reqs = [r for r in await run(gateway.list_requests, None, 100000) if int(r.discord_user_id or 0) == uid]
        uname = wu.username if wu else (reqs[0].username if reqs else "")
        names_now = {str(x[0]): x for x in json.loads(await run(db.get_setting, "bot_member_names", "[]") or "[]")}
        cur = names_now.get(q)
        bans = [b for b in await run(gateway.list_bans) if int(b.discord_user_id or 0) == uid]
        dbans = [b for b in await run(gateway.list_device_bans) if int(b.discord_user_id or 0) == uid]
        hist = (await run(namehist.all_history)).get(q, [])
        tags = (await run(namehist.tags_by_member)).get(q, [])
        kicks = [k for k in await run(namehist.kick_history, 5000) if k.discord_id == q]
        codes = []
        for t, label in toolkeys.TOOLS.items():
            for k in await run(toolkeys.all_keys, t):
                if k.get("used_id") == q or k.get("for_id") == q or (uname and k.get("used_by") == uname):
                    codes.append((label, k))
        own = str(await run(bridge.setting, bridge.GUILD_KEY) or "")
        info = {"id": q, "account": wu, "username": uname, "reqs": reqs, "in_server": cur is not None,
                "now_name": cur[1] if cur else "", "now_nick": cur[2] if cur else "", "now_tag": (cur[3] if cur and len(cur) > 3 else ""),
                "num": await run(db.get_setting, f"gw_num:{uname}", "") if uname else "",
                "nets": await run(gateway.known_networks, uname, uid), "bans": bans, "dbans": dbans,
                "hist": hist, "tags": tags, "kicks": kicks, "codes": codes, "own_guild": own,
                "banned": bool(bans) or await run(gateway.is_banned, uid)}
    return templates.TemplateResponse(request=request, name="gateway_lookup.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None), "q": q, "info": info, "when": _gw_when})


async def gateway_admin_hwban(request):
    """Turn a person ban into a hardware ban: ban every device and IP we know for them."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    try:
        bid = int(form.get("id", "0"))
    except ValueError:
        bid = 0
    b = next((x for x in await run(gateway.list_bans) if x.id == bid), None)
    if b is None:
        flash(request, "That ban is gone.")
        return redirect("/gateway-admin?s=banned")
    nets = await run(gateway.known_networks, b.username, int(b.discord_user_id or 0))
    if not nets:
        flash(request, "No device or IP is known for this person yet.")
        return redirect("/gateway-admin?s=banned")
    for n in nets:
        await run(gateway.ban_device, n["device_hash"], n["ip"], b.username, int(b.discord_user_id or 0),
                  n["device"] or "Known network", "Hardware ban: " + (b.reason or "banned by the owner"))
    if b.discord_user_id and int(b.discord_user_id) not in OWNER_IDS and await run(bridge.ready):
        _bg(bridge.kick, int(b.discord_user_id), "Hardware ban")
        await run(namehist.log_kick, b.discord_user_id, b.discord_name or b.username, "hardware", b.reason or "Hardware ban")
    flash(request, f"🚫 Hardware ban: {len(nets)} device(s) / network(s) of {b.discord_name or b.username} banned.")
    return redirect("/gateway-admin?s=banned")


async def gateway_admin_autokick(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    h = str(form.get("hours", "0")).strip()
    h = int(h) if h.isdigit() else 0
    mode = "ban" if form.get("mode") == "ban" else "kick"
    await run(db.set_setting, "gw_auto_kick_hours", str(max(0, min(h, 720))))
    await run(db.set_setting, "gw_auto_mode", mode)
    flash(request, f"Auto-{mode} is ON: people without a website account are {'banned' if mode == 'ban' else 'kicked'} {h} hour(s) after joining." if h else "Auto-kick / auto-ban is OFF.")
    return redirect(request.headers.get("referer") or "/gateway-admin")


async def gateway_admin_ban(request):
    """Ban by request (username) or by a Discord ID / @username typed in the Banned tab."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    reason = str(form.get("reason", "")).strip()[:400] or "Banned by the owner"
    username = str(form.get("username", "")).strip()
    target = str(form.get("target", "")).strip()
    uid, name = 0, ""
    if username:
        row = await run(gateway.get, username)
        wu = await run(db.get_web_user, username)
        uid = int((row.discord_user_id if row else 0) or getattr(wu, "discord_user_id", 0) or 0)
        name = (row.discord_name if row else "") or getattr(wu, "discord_name", "") or username
    elif target:
        if target.isdigit() and 15 <= len(target) <= 22:
            uid = int(target)
            wu = await run(db.get_web_user_by_discord, uid)
            username = wu.username if wu else ""
            name = getattr(wu, "discord_name", "") or target
        else:
            row = await run(gateway.find_inviter, target)   # approved members by @username / name
            if row is None:
                row = await run(gateway.search_linked, target)
            if row is None:
                flash(request, f"No linked member matches '{target}'. Use their Discord ID (17-20 digits).")
                return redirect("/gateway-admin?s=banned")
            uid, username, name = int(row.discord_user_id or 0), row.username, row.discord_name
    if not uid and not username:
        flash(request, "Enter a Discord ID or @username to ban.")
        return redirect("/gateway-admin?s=banned")
    bid = await run(gateway.add_ban, uid, username, name, reason)
    if username:
        await run(gateway.decide, username, "rejected", "Banned: " + reason)
        await run(db.set_web_user_active, username, False)
        _ACCESS_CACHE.pop(username, None)
        await run(gateway.push_role, username, False)
    result = "website only (no Discord ID)"
    nets_pre = await run(gateway.known_networks, username, uid)
    devs = await run(_device_names, username, uid)
    if uid and int(uid) not in OWNER_IDS:
        await run(_notify_removed, uid, "ban", reason, devs, bool(nets_pre))
    if uid:
        if await run(bridge.ready):
            ok, msg = await run(bridge.ban, uid, reason)
            result = "banned in Discord" if ok else ("Discord: " + msg)
        else:
            result = "website only: connect the bot to also ban in Discord"
    nets = await run(gateway.known_networks, username, uid)
    for n in nets:                         # every ban is also a hardware ban: their devices and IPs
        await run(gateway.ban_device, n["device_hash"], n["ip"], username, uid, n["device"] or "Known network",
                  "Hardware ban: " + reason)
    if nets:
        result += f" · hardware ban: {len(nets)} device(s)/IP(s)"
    if uid and await run(bridge.ready):
        _bg(bridge.log_line, "hopin",
            f"🔨 **BANNED** · **{name or username}** (<@{uid}>)\n"
            + (f"🚫 **HARDWARE BANNED** · {len(nets)} device(s) / network(s) blocked on the website\n" if nets else
               "🚫 Hardware ban: no device known yet (never used the website)\n")
            + (f"📱 Device: {', '.join(devs)}\n" if devs else "")
            + f"Reason: {reason}", 0xFF4D4D)
    if uid:
        await run(namehist.log_kick, uid, name or username, "manual", reason, "ban")
    await run(gateway.set_ban_result, bid, result)
    flash(request, f"Banned {name or username}: {result}.")
    return redirect("/gateway-admin?s=banned")


async def gateway_admin_unban(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    b = await run(gateway.remove_ban, parse_int(form.get("id")) or 0)
    if b is None:
        flash(request, "That ban was not found.")
        return redirect("/gateway-admin?s=banned")
    if b.username:
        await run(db.set_web_user_active, b.username, True)
        await run(gateway.decide, b.username, "pending", "Unbanned")
        _ACCESS_CACHE.pop(b.username, None)
    note = ""
    hw = await run(gateway.remove_device_bans_of, b.username, int(b.discord_user_id or 0))
    if hw:
        note += f" Hardware ban lifted ({hw} device(s)/IP(s))."
    if b.discord_user_id and await run(bridge.ready):
        ok, msg = await run(bridge.unban, b.discord_user_id)
        note += " Unbanned in Discord." if ok else f" Discord: {msg}"
        _bg(bridge.log_line, "hopin", f"✅ **{b.discord_name or b.username}** (<@{b.discord_user_id}>) was UNBANNED"
            + (f" · hardware ban lifted ({hw} device(s)/network(s))" if hw else ""), 0x3CCF7A)
    flash(request, f"Unbanned {b.discord_name or b.username}. They're back in the waiting list.{note}")
    return redirect(request.headers.get("referer") or "/gateway-admin?s=banned")


# ---------- gateway: Discord bot (Vercel) settings ----------
async def gateway_admin_bot(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    if str(form.get("action", "")) == "new_secret":
        await run(db.set_setting, bridge.SECRET_KEY, secrets.token_urlsafe(32))
        flash(request, "New bridge secret made. Put the same secret in Vercel (BRIDGE_SECRET) and redeploy the bot.")
        return redirect("/gateway-admin?s=bot")
    if str(form.get("action", "")) == "nick_format":
        fmt = str(form.get("nick_format", "")).strip()[:40] or gateway.DEFAULT_NICK_FORMAT
        if "{name}" not in fmt and "{username}" not in fmt:
            flash(request, "The name format needs {name} or {username}, for example: {name} ID{num}")
            return redirect("/gateway-admin?s=bot#names")
        await run(db.set_setting, gateway.NICK_FORMAT_KEY, fmt)
        flash(request, f"Name format saved: {fmt}")
        return redirect("/gateway-admin?s=bot#names")
    if str(form.get("action", "")) == "nick_reset_server":
        guild = await run(bridge.setting, bridge.GUILD_KEY)
        ok, res = await run(bridge.call, "reset_all_nicks", 70, guild_id=guild)
        if ok and isinstance(res, dict):
            left = int(res.get("left") or 0)
            await run(db.set_setting, "bot_nick_reset", "1" if left else "")
            flash(request, f"Removed {res.get('done', 0)} nicknames." +
                  (f" {res.get('skipped')} couldn't be changed (server owner or a role above the bot)." if res.get("skipped") else "") +
                  (f" {left} more will be done by the bot over the next few minutes." if left else " Everyone has their default name now."))
        else:
            await run(db.set_setting, "bot_nick_reset", "1")
            flash(request, "The bot is resetting everyone's name. It finishes over the next few minutes.")
        return redirect("/gateway-admin?s=bot#names")
    if str(form.get("action", "")) in ("nick_all", "nick_default_all"):
        reset = str(form.get("action")) == "nick_default_all"
        rows = [r for r in await run(gateway.list_requests, "approved", 100000) if r.discord_user_id]
        done = 0
        for r in rows[:200]:
            nick = None if reset else await run(gateway.nick_for, r.username, r.discord_name)
            ok, _m = await run(bridge.set_nick, int(r.discord_user_id), nick)
            done += 1 if ok else 0
        flash(request, (f"Changed {done} members back to their default name." if reset else
                        f"Gave {done} approved members their ID name.") + " (Done in the background by the bot if it was busy.)")
        return redirect("/gateway-admin?s=bot#names")
    if str(form.get("action", "")) == "post_panel":
        ch = str(form.get("channel_id", "")).strip()
        kind = "login" if str(form.get("kind", "")) == "login" else "full"
        if not ch.isdigit():
            flash(request, "Pick a channel first.")
            return redirect("/gateway-admin?s=bot#post")
        ok, msg = await run(bridge.call, "post_panel", channel_id=ch, kind=kind, pin=str(form.get("pin", "")) == "1",
                            status=await _status_payload(gateway.PUBLIC_URL or _site_url(request)))
        if ok and isinstance(msg, dict) and msg.get("message_id"):
            panels = json.loads(await run(db.get_setting, "bot_panels", "[]") or "[]")
            panels = [p for p in panels if p.get("channel_id") != ch][-9:] + [msg]
            await run(db.set_setting, "bot_panels", json.dumps(panels))
        flash(request, ("✅ Posted the " + ("login guide" if kind == "login" else "welcome panel") + " in the channel you picked.")
              if ok else f"Couldn't post: {msg}. Check that the bot can see and send messages in that channel.")
        return redirect("/gateway-admin?s=bot#post")
    if str(form.get("action", "")) == "register":
        ok, msg = await run(bridge.send, "register")
        flash(request, f"✅ Slash commands added ({msg})." if ok else f"Couldn't add the commands: {msg}")
        return redirect("/gateway-admin?s=bot")
    if str(form.get("action", "")) == "sync":
        url = await run(bridge.bot_url)
        try:
            req = urllib.request.Request(url + "/api/sync", headers={"Authorization": "Bearer " + await run(bridge.secret),
                                                                    "User-Agent": "DabidWebsite/1.0"})
            res = await run(lambda: json.loads(urllib.request.urlopen(req, timeout=60).read(20000) or b"{}"))
            flash(request, f"Sync done: {res.get('jobs', 0)} jobs, {res.get('joins', 0)} joins"
                           + (f" · {'; '.join(res.get('notes') or [])[:300]}" if res.get("notes") else "")
                  if res.get("ok") else f"Sync failed: {res.get('error') or res.get('tip')}")
        except Exception as ex:  # noqa: BLE001
            flash(request, f"Sync failed: {str(ex)[:200]}")
        return redirect("/gateway-admin?s=bot")
    if str(form.get("action", "")) == "test":
        ok, msg = await run(bridge.send, "ping")
        flash(request, "✅ The bot answered." if ok else f"The bot didn't answer: {msg}")
        return redirect("/gateway-admin?s=bot")
    url = str(form.get("bot_url", "")).strip().rstrip("/")
    if url and not url.startswith("https://"):
        flash(request, "The bot URL must start with https:// (for example https://your-bot.vercel.app).")
        return redirect("/gateway-admin?s=bot")
    await run(db.set_setting, bridge.URL_KEY, url)
    for key, field in ((bridge.GUILD_KEY, "guild"), (bridge.ROLE_KEY, "role"), *[(v, "ch_" + k) for k, v in bridge.CH_KEYS.items()]):
        val = str(form.get(field, "")).strip()
        if val and not val.isdigit():
            flash(request, f"'{val}' isn't an ID. Turn on Developer Mode in Discord, then right-click → Copy ID.")
            return redirect("/gateway-admin?s=bot")
        await run(db.set_setting, key, val)
    await run(db.set_setting, "site_public_url", gateway.PUBLIC_URL or _site_url(request))
    note = await _auto_post_status(request) if await run(bridge.ready) else ""
    flash(request, "Bot settings saved." + note)
    return redirect("/gateway-admin?s=bot")


# ---------- bridge API (called by the Vercel bot) ----------
def _bridge_ok(request) -> bool:
    return bridge.check_secret(request.headers.get("authorization", "").removeprefix("Bearer ").strip())


async def bridge_config(request):
    """Everything the bot needs for its sync: server, role, channels, who should have the role, banned IDs, jobs."""
    if not _bridge_ok(request):
        return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
    if request.query_params.get("lite"):
        return JSONResponse({"ok": True, "guild_id": await run(bridge.setting, bridge.GUILD_KEY),
                             "role_id": await run(bridge.setting, bridge.ROLE_KEY),
                             "channels": {k: await run(bridge.setting, v) for k, v in bridge.CH_KEYS.items()}},
                            headers={"Cache-Control": "no-store"})
    approved = [str(r.discord_user_id) for r in await run(gateway.list_requests, "approved", 100000) if r.discord_user_id]
    approved += [str(x) for x in OWNER_IDS]
    banned = [str(b.discord_user_id) for b in await run(gateway.list_bans) if b.discord_user_id]
    known = await run(_posters)
    posters = [p["id"] for p in known or []]
    safe = {} if known is not None else {"auto_kick_hours": 0, "web_only": False, "no_account_kick": False, "require_role": False}    # can't tell who is a poster: kick nobody
    return JSONResponse({
        "posters": posters, "poster_role": await run(_poster_ask, "poster_role") or "",
        "ok": True, "guild_id": await run(bridge.setting, bridge.GUILD_KEY),
        "role_id": await run(bridge.setting, bridge.ROLE_KEY),
        "channels": {k: await run(bridge.setting, v) for k, v in bridge.CH_KEYS.items()},
        "approved": sorted(set(approved)), "banned": banned,
        "linked": [str(r.discord_user_id) for r in await run(gateway.list_requests, None, 100000) if r.discord_user_id] + posters,
        "auto_kick_hours": int(await run(db.get_setting, "gw_auto_kick_hours", "0") or 0),
        "auto_mode": await run(db.get_setting, "gw_auto_mode", "kick") or "kick",
        "role_keep_before": await run(_role_keep_before),
        "web_only": (await run(db.get_setting, "gw_web_only", "1")) == "1",
        "web_only_since": await run(_web_only_since),
        "no_account_kick": (await run(db.get_setting, "gw_noacct_kick", "0")) == "1",
        "web_inviters": await run(gateway.web_inviters),
        "protect_role": await run(db.get_setting, "gw_protect_role", ""),
        "require_role": (await run(db.get_setting, "gw_require_role", "0")) == "1",
        "accounts": await run(_account_discord_ids),
        "delete_invites": (await run(db.get_setting, "gw_del_invites", "1")) == "1",   # strict: member-made invites die
        "tag_ban": _tag_ban_cfg(await run(db.get_setting, "gw_tag_ban", "{}")),
        "owners": [str(x) for x in OWNER_IDS],
        "site_url": gateway.PUBLIC_URL or _site_url(request),
        "invite_snapshot": json.loads(await run(db.get_setting, "bot_invite_snapshot", "{}") or "{}"),
        "known_members": json.loads(await run(db.get_setting, "bot_known_members", "[]") or "[]"),
        "msg_cursor": json.loads(await run(db.get_setting, "bot_msg_cursor", "{}") or "{}"),
        "jobs": await run(bridge.pending),
        "panels": json.loads(await run(db.get_setting, "bot_panels", "[]") or "[]"),
        "panel_note": await run(db.get_setting, "bot_panel_note", ""),
        "nick_reset": await run(db.get_setting, "bot_nick_reset", "") == "1",
        "nicks": {} if await run(db.get_setting, "bot_nick_reset", "") == "1" else await run(gateway.nicks_map),
        "uptime": _uptime(await run(bridge.ping_history)), **safe,
    }, headers={"Cache-Control": "no-store"})


async def bridge_report(request):
    """The bot reports back after a sync: finished jobs, new joins (with the invite used), snapshots."""
    if not _bridge_ok(request):
        return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    for j in (data.get("jobs") or [])[:100]:
        await run(bridge.finish, int(j.get("id") or 0), bool(j.get("ok")), str(j.get("msg") or ""), not j.get("ok"))
    for m in (data.get("joins") or [])[:200]:
        uid = int(m.get("user_id") or 0)
        if not uid:
            continue
        await run(bridge.record_join, uid, str(m.get("name") or ""), str(m.get("code") or ""),
                  int(m.get("inviter_id") or 0), str(m.get("inviter_name") or ""), str(m.get("joined_at") or ""))
    if isinstance(data.get("invite_snapshot"), dict):
        await run(db.set_setting, "bot_invite_snapshot", json.dumps(data["invite_snapshot"])[:200000])
    if isinstance(data.get("known_members"), list):
        await run(db.set_setting, "bot_known_members", json.dumps([str(x) for x in data["known_members"]][:50000]))
        await run(db.set_setting, "bot_known_at", dt.datetime.now(dt.timezone.utc).isoformat())
    if str(data.get("msg_total_exact", "")).isdigit():
        await run(db.set_setting, "bot_msg_exact", str(int(data["msg_total_exact"])))
    if isinstance(data.get("msg_counts"), dict):
        cur = json.loads(await run(db.get_setting, "bot_msg_cursor", "{}") or "{}")
        tot = int(await run(db.get_setting, "bot_msg_total", "0") or 0)
        for ch, v in list(data["msg_counts"].items())[:50]:
            if isinstance(v, dict) and str(v.get("last", "0")).isdigit():
                if int(v["last"]) > int(cur.get(str(ch), "0") or 0):
                    tot += max(0, min(100, int(v.get("add") or 0)))
                    cur[str(ch)] = str(v["last"])
        await run(db.set_setting, "bot_msg_cursor", json.dumps(cur))
        await run(db.set_setting, "bot_msg_total", str(tot))
    if isinstance(data.get("member_names"), list):
        await run(db.set_setting, "bot_member_names", json.dumps([[str(x[0]), str(x[1])[:40], str(x[2])[:40],
                                                                   str(x[3] if len(x) > 3 else "")[:12], str(x[4] if len(x) > 4 else "")[:22]]
                                                                  for x in data["member_names"] if isinstance(x, list) and len(x) >= 3][:20000]))
        await run(namehist.record, data["member_names"])
        await run(namehist.record_tags, data["member_names"])
    for k in (data.get("tag_hits") or [])[:20]:
        if isinstance(k, list) and len(k) >= 4:
            act = "banned" if k[3] == "ban" else "kicked"
            await run(namehist.log_kick, k[0], k[1], "tag", f"Wears server tag {str(k[2])[:12]}", k[3])
            _bg(bridge.log_line, "hopin", f"🏷️ **{str(k[1])[:40]}** (<@{str(k[0])[:22]}>) was {act}: wears server tag **{str(k[2])[:12]}**", 0xEF4B5F)
            if k[3] == "ban":
                _bg(gateway.add_ban, int(k[0]) if str(k[0]).isdigit() else 0, "", str(k[1])[:40], f"Tag ban: {str(k[2])[:12]}")
    for k in (data.get("noacct_kicked") or [])[:20]:
        if isinstance(k, list) and len(k) >= 2:
            _bg(bridge.log_line, "hopin", f"👢 **{str(k[1])[:40]}** (<@{str(k[0])[:22]}>) has no website account: removed and sent the website link", 0xF5B54A)
            await run(namehist.log_kick, k[0], k[1], "no_account", "No website account (DM sent with the website link)")
    for k in (data.get("web_only_kicked") or [])[:20]:
        if isinstance(k, list) and len(k) >= 2:
            _bg(bridge.log_line, "hopin", f"🌐 **{str(k[1])[:40]}** (<@{str(k[0])[:22]}>) joined with a Discord link, not the website: removed", 0xF5B54A)
            await run(namehist.log_kick, k[0], k[1], "web_only", "Joined with an invite link, not the website")
    for k in (data.get("kicked") or [])[:20]:
        if isinstance(k, list) and len(k) >= 2:
            await run(namehist.log_kick, k[0], k[1], "auto", "No website account in time", "ban" if (len(k) > 2 and k[2] == "ban") else "kick")
            _bg(bridge.log_line, "hopin", f"{'🔨' if (len(k) > 2 and k[2] == 'ban') else '👢'} **{str(k[1])[:40]}** (<@{str(k[0])[:22]}>) was auto-{'banned' if (len(k) > 2 and k[2] == 'ban') else 'kicked'}: no website account in time", 0xF5B54A)
    await run(db.set_setting, "bot_last_sync", dt.datetime.now(dt.timezone.utc).isoformat())
    if data.get("nick_reset_left") is not None and int(data["nick_reset_left"]) == 0:
        await run(db.set_setting, "bot_nick_reset", "")
    if data.get("ping_ms") is not None:
        BOT_STATUS.update(online=True, ms=int(data["ping_ms"]), at=time.time())
        await run(bridge.add_ping, int(data["ping_ms"]))
    dead = {str(x) for x in (data.get("dead_panels") or [])}
    if dead:     # someone deleted a status post: forget it and post a fresh one
        panels = json.loads(await run(db.get_setting, "bot_panels", "[]") or "[]")
        await run(db.set_setting, "bot_panels", json.dumps([p for p in panels if str(p.get("message_id")) not in dead]))
        _bg_task(_auto_post_status(request))
    return JSONResponse({"ok": True})


async def bridge_member(request):
    """For /verify, tickets and feedback in Discord: is this Discord user an approved member?"""
    if not _bridge_ok(request):
        return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
    uid = parse_int(request.query_params.get("user_id")) or 0
    wu = await run(db.get_web_user_by_discord, uid) if uid else None
    status = "nolink"
    if uid in OWNER_IDS:
        status = "approved"
    elif wu is not None:
        status = await run(gateway.status_for, wu.username, uid)
    if uid and await run(gateway.is_banned, uid):
        status = "banned"
    nick = await run(gateway.nick_for, wu.username, wu.discord_name) if wu is not None and status == "approved" else ""
    return JSONResponse({"ok": True, "status": status, "username": wu.username if wu else "", "nick": nick,
                         "gateway_url": (gateway.PUBLIC_URL or _site_url(request)) + "/join"})


async def bridge_event(request):
    """Tickets and feedback made in Discord, saved on the website too."""
    if not _bridge_ok(request):
        return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
    try:
        d = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    kind = str(d.get("kind", ""))
    uid, name, text = str(d.get("user_id", "")), str(d.get("name", ""))[:100], str(d.get("text", ""))[:3000]
    if kind == "feedback" and text:
        await run(db.add_feedback, "discord", name, text, uid)
    elif kind == "ticket":
        await run(db.add_device_log, "Discord", "Bot", "Discord", "ticket_open",
                  f"Ticket opened by {name} ({uid}): {text[:200]}", "discord", "", "")
    return JSONResponse({"ok": True})



async def activity_data(request):
    tok = str(request.path_params.get("token", ""))
    if not hmac.compare_digest(tok, await run(activity.token)):
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(await run(activity.build, set(OWNER_IDS)), headers={"Cache-Control": "no-store"})


async def member_skill_page(request):
    """Lessons page card: how to use Raw clips inside Claude (download the .skill + get your key)."""
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    username = request.session.get("member", "")
    acct = await run(db.get_web_user, username)
    has = await run(clipfinder.has_access, int(getattr(acct, "discord_user_id", 0) or 0))
    resp = templates.TemplateResponse(request=request, name="member_skill.html", context={
        "username": username, "has_access": has, "csrf": csrf_token(request),
        "has_key": bool(await run(db.get_setting, f"skillkey_of:{username}", "")),
        "history": await run(videoskill.history, username),
        "ready": await run(prompt_creator.ready), "left": max(0, videoskill.DAILY - await run(videoskill.used_today, username)),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})
    _set_dev_cookie(resp, new)
    return resp


async def member_skill_download(request):
    """The Raw clips skill as a .skill file (a zip with SKILL.md) to add to Claude."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    import io as _io
    import zipfile as _zip
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills", "raw-clips", "SKILL.md")
    buf = _io.BytesIO()
    with _zip.ZipFile(buf, "w", _zip.ZIP_DEFLATED) as z:
        z.write(path, "raw-clips/SKILL.md")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="raw-clips.skill"', "Cache-Control": "no-store"})


async def member_skill_history_download(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    try:
        hid = int(request.path_params["hid"])
    except ValueError:
        return Response("Not found", status_code=404)
    h = await run(videoskill.get_history, request.session.get("member", ""), hid)
    if not h:
        return Response("Not found", status_code=404)
    return Response(videoskill.make_zip(h.name, h.md), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{h.name}.skill"', "Cache-Control": "no-store"})


async def member_skill_create(request):
    """Upload a video (up to 1 GB) -> a Claude skill made from its style."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please log in again."}, status_code=401)
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        return JSONResponse({"ok": False, "message": "Refresh the page and try again."}, status_code=403)
    try:
        form = await request.form(max_files=1, max_fields=4)
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "That upload didn't come through. Try again."})
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "The page expired. Refresh and try again."})
    import tempfile as _tf
    import threading as _th
    import uuid as _uuid
    notes = str(form.get("notes", ""))[:4000]
    up = form.get("video")
    has_video = up is not None and hasattr(up, "file") and getattr(up, "filename", "")
    if not has_video and len(notes.strip()) < 10:
        return JSONResponse({"ok": False, "message": "Choose a video, or type what skill you want in the chat box."})
    user = request.session.get("member", "")
    acct = await run(db.get_web_user, user)
    is_owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
    size, tmp = 0, None
    if has_video:
        size = int(getattr(up, "size", 0) or 0)
        if not size:
            up.file.seek(0, 2)
            size = up.file.tell()
        # Copy the upload to disk and work in the background, so a slow Gemini answer can't time out the request.
        tmp = _tf.NamedTemporaryFile(delete=False, suffix=".video")
        up.file.seek(0)
        while True:
            chunk = await run(up.file.read, 8 * 1024 * 1024)
            if not chunk:
                break
            tmp.write(chunk)
        tmp.close()
    jid = _uuid.uuid4().hex
    _SKILL_JOBS[jid] = {"user": user, "state": "working", "at": time.time(), "res": None}
    fname, ctype = (up.filename or "", up.content_type or "") if has_video else ("chat", "")
    loop = asyncio.get_running_loop()

    def work():
        try:
            if tmp:
                with open(tmp.name, "rb") as fh:
                    res = videoskill.create(user, fh, size, ctype, fname, is_owner, notes)
            else:
                res = videoskill.create_from_text(user, notes, is_owner)
        except Exception as e:  # noqa: BLE001
            res = {"ok": False, "message": f"Something went wrong ({type(e).__name__}). Try again."}
        finally:
            if tmp:
                try:
                    os.unlink(tmp.name)
                except OSError:
                    pass
        _SKILL_JOBS[jid].update(state="done", res=res)
        try:
            asyncio.run_coroutine_threadsafe(_gen_log("video-skill", user, "gemini", fname, res.get("ok", False),
                                                      res.get("title", "") if res.get("ok") else res.get("message", "")), loop)
        except RuntimeError:
            pass
    _th.Thread(target=work, daemon=True).start()
    for k in [k for k, v in _SKILL_JOBS.items() if time.time() - v["at"] > 3600]:
        _SKILL_JOBS.pop(k, None)
    return JSONResponse({"ok": True, "job": jid}, headers={"Cache-Control": "no-store"})


# ---------- Auto clipper (Render website + Neon + GitHub Actions worker + Discord bot) ----------
def _clip_ok(request) -> bool:
    return hmac.compare_digest(request.headers.get("authorization", ""), "Bearer " + autoclipper.secret())


def _monid_get(user: str) -> str:
    return apikeys._dec(db.get_setting(f"monid:{user}", "") or "") if user else ""


def _job_monid_key(jid: str) -> str:
    """The member's own Monid key, only when that job asked to draw its pictures with it."""
    try:
        j = autoclipper.get(jid) if jid else None
        if j and '"pic_provider": "monid"' in (j.options or ""):
            return _monid_get(j.username)
    except Exception:  # noqa: BLE001
        pass
    return ""


async def member_monid_key(request):
    """Member saves / removes their own Monid key (stored encrypted, never shown again)."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False}, status_code=401)
    user = request.session.get("member", "")
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Refresh the page and try again."}, status_code=403)
    key = str(form.get("key", "")).strip()
    if form.get("check"):                             # the linked key: does it still work, and how much is left
        saved = await run(_monid_get, user)
        r = await autoedit.monid_check(saved) if saved else {"ok": False, "msg": "No Monid key linked."}
        return JSONResponse({"ok": bool(r.get("ok")), "balance": r.get("balance", ""), "message": r.get("msg", "")})
    if form.get("remove"):
        await run(db.set_setting, f"monid:{user}", "")
        return JSONResponse({"ok": True, "has": False})
    if not key.startswith("monid_") or len(key) < 20 or len(key) > 300:
        return JSONResponse({"ok": False, "message": "That doesn't look like a Monid key (it starts with monid_)."})
    r = await autoedit.monid_check(key)                # a wrong key is refused here, not halfway through a video
    if not r.get("ok"):
        return JSONResponse({"ok": False, "message": r.get("msg") or "Monid didn't accept that key."})
    await run(db.set_setting, f"monid:{user}", apikeys._enc(key))
    return JSONResponse({"ok": True, "has": True, "tail": key[-4:], "balance": r.get("balance", "")})


async def clipper_config(request):
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    jid = request.query_params.get("job", "")[:32]
    url = (await run(autoclipper.url_of, jid) if jid else "") or await run(autoclipper.neon_url)
    return JSONResponse({"neon_url": url, "gemini_key": await run(apikeys.get, "gemini"),
                         "cf_account": await run(apikeys.get, "cf_account"), "cf_token": await run(apikeys.get, "cf_token"),
                         "pollinations_key": await run(apikeys.get, "pollinations"),
                         "groq_key": await run(apikeys.env, "GROQ_API_KEY"),
                         "th_key": await run(apikeys.get, "tokenharbor"), "th_model": await run(apikeys.get, "tokenharbor_model"),
                         "sb_key": await run(apikeys.get, "sandbase"),
                         "monid_key": await run(_job_monid_key, jid),
                         "model": await run(db.get_setting, "pc_model", "")}, headers={"Cache-Control": "no-store"})


async def clipper_vps_next(request):
    """VPS worker: next job to make (empty when none)."""
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if request.query_params.get("lite") == "1":          # the website's own small VPS: small shares only
        return JSONResponse({"job": await run(autoclipper.lite_next)}, headers={"Cache-Control": "no-store"})
    return JSONResponse({"job": await run(autoclipper.vps_next)}, headers={"Cache-Control": "no-store"})


async def clipper_server_beat(request):
    """A video helper server (e.g. Contabo) says it's alive, with its CPU / RAM / disk and how many videos it's making."""
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        d = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "bad"}, status_code=400)
    label = re.sub(r"[^\w ·().-]", "", str(d.get("label", "Video helper")))[:40] or "Video helper"
    if label.upper().startswith("VPS"):
        label = "Helper · " + label                # "VPS…" names mean the website's own server
    st = {"at": time.time(), "helper": True}
    for k in ("ram", "cpu", "disk", "ram_mb", "cores", "jobs", "slots", "done_today", "done_total"):
        try:
            st[k] = int(d.get(k, 0) or 0)
        except (TypeError, ValueError):
            st[k] = 0
    try:
        st["avg_min"] = round(float(d.get("avg_min", 0) or 0), 1)
    except (TypeError, ValueError):
        st["avg_min"] = 0

    def save():
        db.set_setting("srv:" + label, json.dumps(st))
        try:
            lst = json.loads(db.get_setting("srv_list", "[]") or "[]")
        except ValueError:
            lst = []
        if label not in lst:
            db.set_setting("srv_list", json.dumps((lst + [label])[-8:]))
    await run(save)
    return JSONResponse({"ok": True})


async def clipper_upload(request):
    """A Hugging Face / remote worker sends a finished video here (kept until it's saved to the member's Drive)."""
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    jid = os.path.basename(request.path_params["jid"])[:32]
    name = os.path.basename(request.path_params["name"])[:80]
    if not name.endswith(".mp4") or not jid:
        return JSONResponse({"error": "bad name"}, status_code=400)
    d = os.path.join(autoclipper.LOCAL_CLIPS, jid)
    os.makedirs(d, exist_ok=True)
    total = 0
    with open(os.path.join(d, name + ".part"), "wb") as f:
        async for chunk in request.stream():
            total += len(chunk)
            if total > 1100 * 1024 * 1024:
                return JSONResponse({"error": "too big"}, status_code=413)
            f.write(chunk)
    os.replace(os.path.join(d, name + ".part"), os.path.join(d, name))
    return JSONResponse({"ok": True, "bytes": total})


async def clipper_vps_requeue(request):
    """The VPS helper stopped (update / restart) in the middle of a job: GitHub makes it instead."""
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    jid = request.query_params.get("job", "")[:32]
    j = await run(autoclipper.get, jid)
    if j is None or j.status in ("done", "failed") or await run(autoclipper.vps_cancelled, jid):
        return JSONResponse({"ok": False})
    if '"race": true' in (j.options or ""):
        left = await run(autoclipper.race_drop, jid, "vps")
        await run(autoclipper.log_line, jid, "VPS stopped its copy · GitHub keeps going", "INFO")
        if not left:
            await run(autoclipper.set_status, jid, status="failed", message="Both servers stopped. Try again.")
            await run(_refund_credits, j)
        return JSONResponse({"ok": True})
    slow = request.query_params.get("why") == "slow"
    await run(autoclipper.set_status, jid, status="queued", progress=3,
              message=("The VPS was too slow for this one, GitHub is making it now…" if slow
                       else "The video helper restarted, continuing on GitHub…"))
    await run(autoclipper.log_line, jid, "==> " + ("VPS took too long: GitHub is making it now (starts again)" if slow
                                                  else "Video helper restarted: continuing on GitHub"), "WARN")
    ok, why = await run(autoclipper._dispatch, jid)
    if not ok:
        await run(autoclipper.set_status, jid, status="failed", message=why)
        await run(_refund_credits, j)
    return JSONResponse({"ok": ok})


async def clipper_vps_cancelled(request):
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    jid = request.query_params.get("job", "")[:32]
    j = await run(autoclipper.get, jid)
    return JSONResponse({"stop": await run(autoclipper.vps_cancelled, jid),
                         "progress": int(getattr(j, "progress", 0) or 0) if j else 0})


async def clipper_sfx_list(request):
    """The SFX library for the clip worker: [{id, category, title}] (meme sounds and background music)."""
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    rows = await run(sfx.search, "", "", "new", 400)
    return JSONResponse({"sounds": [{"id": r.id, "category": r.category, "title": r.title, "tags": r.tags} for r in rows]})


async def clipper_sfx_file(request):
    if not await run(_clip_ok, request):
        return Response("unauthorized", status_code=401)
    s = await run(sfx.get, int(request.path_params.get("sid") or 0))
    if s is None:
        return Response("gone", status_code=404)
    if s.in_bucket == 1:
        return RedirectResponse(await run(sfx.url, s, False), status_code=302)
    if s.in_bucket == 2:
        from starlette.responses import StreamingResponse as _SR
        return _SR(filehub.iter_stored(s), media_type=sfx.media_type(s.filename))
    from starlette.responses import FileResponse as _FR
    p = filehub.LOCAL_DIR / s.storage_key
    return _FR(p, media_type=sfx.media_type(s.filename)) if p.is_file() else Response("missing", status_code=404)


_PART_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}\.(tgz|mp4|json|mp3|mkv)$")
_PART_STOP = {}          # job -> (checked at, is it over?) so waiting helpers don't ask the database every time


async def clipper_part(request):
    """Split rendering: the main GitHub server leaves the scene bundle here, helper servers send back their shots."""
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    jid = os.path.basename(request.path_params["jid"])[:32]
    name = os.path.basename(request.path_params["name"])
    if not jid or not _PART_RE.match(name):
        return JSONResponse({"error": "bad name"}, status_code=400)
    d = os.path.join(autoclipper.LOCAL_CLIPS, jid, "_parts")
    path = os.path.join(d, name)
    if request.method == "GET":
        if not os.path.exists(path):
            return Response("not yet", status_code=404)
        from starlette.responses import FileResponse as _FR
        return _FR(path, media_type="application/octet-stream")
    os.makedirs(d, exist_ok=True)
    total = 0
    with open(path + ".part", "wb") as f:
        async for chunk in request.stream():
            total += len(chunk)
            if total > 400 * 1024 * 1024:
                return JSONResponse({"error": "too big"}, status_code=413)
            f.write(chunk)
    os.replace(path + ".part", path)
    return JSONResponse({"ok": True, "bytes": total})


async def clipper_parts(request):
    """One small answer for a waiting server: which files are here for this video, and is the video already over?"""
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    jid = os.path.basename(request.path_params["jid"])[:32]

    def look():
        now, hit = time.time(), _PART_STOP.get(jid)
        if not hit or now - hit[0] > 12:
            j = autoclipper.get(jid)
            hit = (now, j is None or j.status in ("done", "failed"))
            if len(_PART_STOP) > 300:
                _PART_STOP.clear()
            _PART_STOP[jid] = hit
        try:
            names = [x for x in os.listdir(os.path.join(autoclipper.LOCAL_CLIPS, jid, "_parts")) if not x.endswith(".part")]
        except OSError:
            names = []
        return {"parts": names, "over": hit[1]}
    return JSONResponse(await run(look), headers={"Cache-Control": "no-store"})


async def _dispatch_many(jid, parts) -> list:
    """Start several GitHub helpers together (16 calls at a time: 40 helpers wake in ~3 waves, not 8).
    Returns True/False for each part."""
    sem = asyncio.Semaphore(16)

    async def one(p):
        async with sem:
            return (await run(autoclipper._dispatch, jid, p))[0]
    return list(await asyncio.gather(*(one(p) for p in parts)))


async def clipper_helpers(request):
    """The main GitHub server asks for N extra GitHub servers to render part of the same video."""
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    data = await request.json()
    jid = str(data.get("job", ""))[:32]
    n = max(1, min(60, int(data.get("n", 0) or 0)))
    j = await run(autoclipper.get, jid)
    if j is None or j.status in ("done", "failed"):
        return JSONResponse({"ok": False, "started": 0})
    # GitHub runs 20 servers at once for free (40 on Pro). Many members at once: fewer (or no) helpers per video,
    # so every member's video gets its own server first.
    busy = await run(autoclipper.active_count)
    # one member alone: pour the servers into their video; more members: share them
    # share the GitHub servers evenly: alone = up to 15 on one video, 2 members = half each, and so on
    slots = await run(_gh_slots)
    per = slots // max(1, busy)          # full power: alone = every server on one video (20 of 20, 40 of 40)
    if data.get("all"):
        # The main server is a VPS (e.g. Contabo): GitHub films EVERY part (0 … n-1) and the VPS only joins them,
        # so a busy VPS never slows the whole video down. Parts that couldn't start are listed so the VPS does them.
        n = min(n, max(1, per))
        oks = await _dispatch_many(jid, [f"{k}/{n}" for k in range(n)])
        missing = [k for k, ok in enumerate(oks) if not ok]
        started = n - len(missing)
        return JSONResponse({"ok": started > 0, "started": started, "parts": n, "missing": missing})
    n = min(n, max(0, per - 1))
    if n <= 0:
        return JSONResponse({"ok": False, "started": 0})
    # ALL servers at once (Dave: lahat sabay): every free Contabo slot takes a part,
    # then the small website VPS (lite) one part, GitHub takes the rest. When the main
    # server is Contabo itself, its own slot is reserved (main + its other slots help).
    reserve = 1 if str(data.get("main", "")) == "vps" else 0
    vps_free = await run(autoclipper.vps_free_slots, reserve) if await run(autoclipper.worker_alive) else 0
    lite_free = await run(autoclipper.lite_free_for, jid)
    plan = autoclipper.plan_helper_parts(n, vps_free, lite_free)
    vps_parts = [f"{jid}#{k}/{of}" for who, k, of in plan if who == "vps"]
    if vps_parts:
        await run(autoclipper.vps_push_many, vps_parts)
    started = len(vps_parts)
    for who, k, of in plan:
        if who == "lite":
            await run(autoclipper.lite_push, f"{jid}#{k}/{of}")
            started += 1
    started += sum(await _dispatch_many(jid, [f"{k}/{of}" for who, k, of in plan if who == "gh"]))
    return JSONResponse({"ok": started > 0, "started": started,
                         "who": [who for who, _k, _of in plan]})


async def clipper_src(request):
    if not await run(_clip_ok, request):
        return Response("unauthorized", status_code=401)
    path = autoclipper.src_path(request.path_params["jid"])
    if not os.path.exists(path):
        return Response("gone", status_code=404)
    from starlette.responses import FileResponse as _FR
    return _FR(path, media_type="application/octet-stream")


def _refund_credits(j) -> None:
    """A failed Skill video gives its credits back (once)."""
    try:
        o = json.loads(j.options or "{}")
    except ValueError:
        return
    if o.get("credits") and db.get_setting(f"cr_ref:{j.id}", "") != "1":
        db.set_setting(f"cr_ref:{j.id}", "1")
        credits.refund(j.username, o.get("credits_pool", "sv"))


async def clipper_callback(request):
    if not await run(_clip_ok, request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    data = await request.json()
    jid = str(data.get("job", ""))[:32]
    j = await run(autoclipper.get, jid)
    if not j:
        return JSONResponse({"ok": False})
    if data.get("status") == "racer_failed":
        who = "vps" if str(data.get("racer", "")) == "vps" else "gh"
        if who not in await run(autoclipper.race_list, jid):
            return JSONResponse({"ok": True})                    # already reported once
        left = await run(autoclipper.race_drop, jid, who)
        name = "VPS" if who == "vps" else "GitHub"
        if left:
            why = str(data.get("why", "")).split(" Your credits")[0].strip().rstrip(".")[:120]
            await run(autoclipper.log_line, jid, f"{name} stopped ({why}). {'GitHub' if who == 'vps' else 'VPS'} is still making the video.", "WARN")
            for ln in (data.get("detail") or [])[-10:]:
                await run(autoclipper.log_line, jid, f"{name} › {str(ln)[:220]}", "WARN")
            return JSONResponse({"ok": True})
        if j.status in ("done", "failed"):
            return JSONResponse({"ok": True})
        await run(autoclipper.set_status, jid, status="failed", message=str(data.get("why", "Something went wrong."))[:300])
        j = await run(autoclipper.get, jid)
        data = {"job": jid, "status": "failed"}
    if data.get("status") == "failed" and data.get("detail"):
        for ln in (data.get("detail") or [])[-10:]:
            await run(autoclipper.log_line, jid, "› " + str(ln)[:220], "WARN")
    if data.get("status") in ("done", "failed"):
        if await run(db.get_setting, f"cb_end:{jid}", "") == "1":
            return JSONResponse({"ok": True})          # the other racer already finished it
        await run(db.set_setting, f"cb_end:{jid}", "1")
        if '"race": true' in (j.options or ""):
            _bg(autoclipper.cancel_worker, jid)                  # stop the slower server
            winner = "VPS" if str(data.get("run_id", "")) == "vps" else "GitHub"
            if data.get("status") == "done":
                await run(autoclipper.log_line, jid, f"==> Finished first by {winner} (the other server stopped)", "INFO")
    if data.get("status") == "starting":
        if j.status == "queued":
            await run(autoclipper.set_status, jid, status="starting", progress=3,
                      message="Clip server started. All servers checking tools in parallel (cached, no reinstall)…")
        return JSONResponse({"ok": True})
    await run(autoclipper.drop_src, jid)
    await run(autoclipper.drop_src, jid + "_ref")
    if data.get("status") != "done":
        await run(_refund_credits, j)
    try:
        stl = json.loads(j.options or "{}").get("style")
    except ValueError:
        stl = ""
    sv = stl in ("skillvideo", "megaeditzz", "explainer")
    what = {"megaeditzz": "Long Form video", "explainer": "Explainer video"}.get(stl, "Skill video")
    base = _site_url(request)
    page = f"{base}/watch/explainer" if stl == "explainer" else f"{base}/watch/long-form" if stl == "megaeditzz" else (f"{base}/watch/skill-video" if sv else f"{base}/watch/autoclip")
    done = data.get("status") == "done"
    if done and not sv:
        try:
            await run(autoclipper.remember, j)                   # these moments are not picked again
        except Exception as e:  # noqa: BLE001
            log.warning("clip memory: %s", str(e)[:200])
    if sv:
        title = f"🎬 Your {what} is ready" if done else f"⚠️ {what} failed"
        body = ("Your video is done. Watch and download it here:" if done else
                f"{(j.message or 'Something went wrong.')[:300]}\nYour credits were given back.") + f"\n{page}"
    else:
        n = len(autoclipper.as_dict(j)["clips"]) if done else 0
        title = "🎬 Your clips are ready" if done else "⚠️ Auto clip failed"
        body = (f"{n} clip(s) from **{(j.filename or j.source_url)[:80]}** are ready.\nDownload them here: " if done else
                f"{(j.message or 'Something went wrong.')[:300]}\n") + page
    def _result():
        L = autoclipper.log_line
        if done:
            cl = autoclipper.as_dict(j)["clips"]
            secs = sum(int(c.get("dur") or 0) for c in cl)
            L(jid, f"==> RESULT: ✅ {len(cl)} video{'s' if len(cl) != 1 else ''} ready" + (f" · {secs} s" if secs else "")
              + " · watch and download it above", "DONE")
        else:
            L(jid, "==> RESULT: ❌ failed · " + (j.message or "something went wrong")
              + (" · credits given back" if sv else ""), "ERROR")
    await run(_result)
    if done and _paywalled(j):
        if all(apikeys.env(k) for k in ("R2_BUCKET", "R2_ENDPOINT", "R2_KEY_ID", "R2_SECRET", "R2_PUBLIC_URL")):
            _bg(_save_to_r2, jid)                     # kept 3 days; only the clips they unlock go to their Drive
    elif done:                                        # Google Drive only: finished videos never go anywhere else
        _bg(_save_to_drive, jid)
    try:                                                        # video log channel in the Discord server
        acct = await run(db.get_web_user, j.username)
        uid = int(getattr(acct, "discord_user_id", 0) or 0)
        who = f"**{j.username}**" + (f" (<@{uid}>)" if uid else "")
        kind = "Explainer video" if stl == "explainer" else "Long Form" if stl == "megaeditzz" else ("Skill video" if sv else ("Auto edit" if stl not in ("", "normal", None) else "Auto clip"))
        took = ""
        try:
            t0 = dt.datetime.strptime(str(j.created_at)[:19], "%Y-%m-%d %H:%M:%S")
            took = f" · took {max(1, int((dt.datetime.utcnow() - t0).total_seconds() // 60))} min"
        except Exception:  # noqa: BLE001
            pass
        topic = (j.filename or j.source_url or "")[:70]
        if done:
            n = len(autoclipper.as_dict(j)["clips"])
            _bg(bridge.log_line, "videos", f"✅ {who} · {kind} done · {n} video{'s' if n != 1 else ''}{took}\n🎬 {topic}", 0x3CCF7A)
        else:
            _bg(bridge.log_line, "videos", f"❌ {who} · {kind} failed{took}\n🎬 {topic}\n⚠️ {(j.message or 'error')[:300]}"
                + ("\n💳 credits given back" if sv else ""), 0xEF4B5F)
    except Exception as e:  # noqa: BLE001
        log.warning("video log post failed: %s", e)
    await run(notice_add, j.username, title, body, "", "job:" + jid)   # pop-up on the website too
    if j.discord_id and j.discord_id.isdigit():
        _bg(bridge.dm, int(j.discord_id), title, body)
    return JSONResponse({"ok": True})



async def member_drive_start(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    if not gdrive.ready():
        await run(notice_add, request.session.get("member", ""), "Google Drive isn't ready", "The owner hasn't set up Google Drive on the website yet. Please tell the owner.")
        return redirect("/watch/skill-video")
    st = secrets.token_urlsafe(24)
    request.session["gd_state"] = st
    request.session.pop("gd_pick", None)
    nxt = request.query_params.get("next", "/watch/skill-video")
    request.session["gd_next"] = nxt if nxt.startswith("/watch") or nxt == "/video-studio" else "/watch/skill-video"
    return RedirectResponse(gdrive.auth_url(_site_url(request) + "/watch/drive/callback", st), status_code=303)


CLIP_SPOT = "/watch/autoclip#gdfolder"


def _spot_says(request, ok: bool, text: str, link: str = ""):
    """Back to the folder box of Auto clip, with a line in it that says what happened."""
    request.session["gdf"] = {"ok": ok, "t": text[:300], "v": link[:300]}
    return redirect(CLIP_SPOT)


async def member_drive_folder(request):
    """Auto clip: the member chooses the Google Drive folder for the clips. Google lets the website save only in folders
    the member allowed, so a new folder is allowed once on Google's own page (the callback below finishes it)."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    user = request.session.get("member", "")
    form = await request.form()
    if not valid_csrf(request, form):
        return _spot_says(request, False, "The page expired. Try again.")
    what = str(form.get("do", ""))
    if what == "default":
        await run(gdrive.use_default, user)
        return _spot_says(request, True, "Your clips go to the Devinity folder again.")
    if what == "each":
        flat = form.get("each") != "1"
        await run(gdrive.set_flat, user, flat)
        return _spot_says(request, True, "All clips go straight into the folder." if flat else "Each video gets its own folder inside it.")
    if not gdrive.ready() or not await run(gdrive.verified, user):
        flash(request, DRIVE_FIRST)
        return redirect("/watch/autoclip")
    link = "" if what == "list" else str(form.get("link", "")).strip()[:300]
    fid = gdrive.folder_id(link)
    if not fid and what != "list":
        return _spot_says(request, False, "Paste your folder's link first." if not link else
                          "That link opens a file. Open the folder it is in and copy the folder's link." if "/file/d/" in link or "docs.google.com" in link else
                          "That is not a folder link. Open the folder in Google Drive, copy its link and paste it here.", link)
    if fid:
        state, msg = await run_slow(gdrive.use_folder, user, fid)
        if state == "ok":                                        # the website may already save there (it was allowed before)
            return _spot_says(request, True, f"Your clips now go to “{msg}”.")
        if state == "no":
            return _spot_says(request, False, msg, link)
    st = secrets.token_urlsafe(24)
    request.session["gd_state"] = st
    request.session["gd_pick"] = {"id": fid, "v": link}
    email = (await run(gdrive.status, user))["email"]
    return redirect(gdrive.pick_url(_site_url(request) + "/watch/drive/callback", st, fid, email))


async def member_drive_callback(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    user = request.session.get("member", "")
    pick = request.session.pop("gd_pick", None)
    nxt = request.session.pop("gd_next", "/watch/skill-video")
    st = request.session.pop("gd_state", "")
    if pick is not None:                                         # they come back from choosing a folder
        if not st or request.query_params.get("state") != st:
            return _spot_says(request, False, "That Google page expired. Try again.", pick.get("v", ""))
        email, bad, got = (await run(gdrive.status, user))["email"], request.query_params.get("error", ""), request.query_params.get("picked_file_ids", "")
        if bad == "access_denied" or not (bad or request.query_params.get("code")):
            good, msg = False, ("No folder was selected, so nothing changed. Folder not on Google's list? Use the Google account that "
                                + (f"is linked here ({email})" if email else "you linked here") + ", or press “Choose from my Drive”.")
        elif bad:
            good, msg = False, f"Google couldn't open your folders ({bad[:40]}). Your clips still go where they went before."
        else:
            good, msg = await run_slow(gdrive.finish_pick, user, request.query_params.get("code", ""), _site_url(request) + "/watch/drive/callback",
                                       got, pick.get("id", ""))
        if good:
            return _spot_says(request, True, f"Your clips now go to “{msg}”.")
        if not got and bad != "access_denied":                   # Google never showed its folder list
            log.warning("drive folder page: no folder came back (%s)", bad or "no error")
            acct = await run(db.get_web_user, user)
            if int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS:
                msg += " Owner: turn on “Google Picker API” in your Google Cloud project."
        return _spot_says(request, False, msg, pick.get("v", ""))
    if not st or request.query_params.get("state") != st:
        flash(request, "That Google link expired. Try again.")
        return redirect(nxt)
    if request.query_params.get("error"):
        flash(request, "Google Drive was not linked (you pressed Cancel).")
        return redirect(nxt)
    good, msg = await run_slow(gdrive.finish, user, request.query_params.get("code", ""),
                               _site_url(request) + "/watch/drive/callback")
    if good:
        mine = (await run(gdrive.status, user)).get("home")
        await run(notice_add, user, "✅ Google Drive verified", f"Linked to {msg or 'your Google account'}. Every finished video is saved to the Devinity folder in your Drive"
                  + (f", and your Auto clips to “{mine}”." if mine else "."))
        _bg(_drive_catch_up, user)                    # videos that finished while Drive was not linked
    else:
        await run(notice_add, user, "⚠️ Google Drive not linked", msg)
    return redirect(nxt)


def _save_to_r2(jid: str) -> None:
    """Auto clips that are still locked wait here (3 days) until the member unlocks them; unlocked clips go to their Drive.
    The link has a random part, so nobody can guess another member's video."""
    j = autoclipper.get(jid)
    if j is None:
        return
    try:
        clips = json.loads(j.clips or "[]")
        base = apikeys.env("R2_PUBLIC_URL").rstrip("/")
        if "://" not in base:
            base = "https://" + base
        bucket = apikeys.env("R2_BUCKET").strip("/")
        ep = apikeys.env("R2_ENDPOINT").rstrip("/")
        if "://" not in ep:
            ep = "https://" + ep
        ep = re.sub(r"(https?://[^/]+)/.*$", r"\1", ep)          # drop a /bucket at the end
        tok = secrets.token_urlsafe(12)
        import boto3
        from botocore.config import Config
        c3 = boto3.client("s3", endpoint_url=ep, aws_access_key_id=apikeys.env("R2_KEY_ID"),
                          aws_secret_access_key=apikeys.env("R2_SECRET"), region_name="auto",
                          config=Config(signature_version="s3v4", retries={"max_attempts": 3}))
        done = 0
        for c in clips:
            c["r2"] = {}
            for name in dict.fromkeys(x for x in [c.get("file")] + list(c.get("versions") or []) + [c.get("raw")] if x):
                data = autoclipper.clip_file(jid, name)
                if not data:
                    continue
                key = f"videos/{jid}-{tok}/{name}"
                c3.put_object(Bucket=bucket, Key=key, Body=data, ContentType="video/mp4")
                c["r2"][name] = f"{base}/{key}"
                done += 1
        if done:
            try:                                    # keep what changed meanwhile (a clip unlocked during the upload)
                cur = json.loads(autoclipper.get(jid).clips or "[]")
                for i, c in enumerate(clips):
                    if i < len(cur):
                        cur[i]["r2"] = c.get("r2", {})
                clips = cur
            except Exception:  # noqa: BLE001
                pass
            autoclipper.set_status(jid, clips=json.dumps(clips))
            shutil.rmtree(os.path.join(autoclipper.LOCAL_CLIPS, os.path.basename(jid)), ignore_errors=True)
            try:
                os.remove(os.path.join(autoclipper.CACHE_DIR, jid + ".zip"))
            except OSError:
                pass
    except Exception as e:  # noqa: BLE001
        log.warning("r2 save %s failed: %s", jid, str(e)[:200])


DRIVE_FIRST = "Link your Google Drive first. It is required: your finished videos are saved there."
_GD_BUSY: set = set()


def _drive_upload(*a, **kw) -> dict:
    """gdrive.upload, tried 3 times (Google sometimes drops a big upload). Not linked = no use trying again."""
    for n in range(3):
        try:
            return gdrive.upload(*a, **kw)
        except Exception:  # noqa: BLE001
            if n == 2 or not gdrive.status(a[0])["linked"]:
                raise
            time.sleep(4 * (n + 1))
    raise RuntimeError("Google Drive upload failed")


def _drive_catch_up(user: str) -> None:
    """The member linked Google Drive (again): save every finished video that couldn't be saved before."""
    for j in autoclipper.jobs_of(user, 50):
        if j.status != "done":
            continue
        try:
            clips = json.loads(j.clips or "[]")
        except ValueError:
            continue
        if _paywalled(j):
            for i, c in enumerate(clips):
                if c.get("paid") and not c.get("drive"):
                    _save_clip_to_drive(j.id, i)
        elif any(len(c.get("drive") or []) < len(_clip_names(c)) for c in clips):        # nothing saved yet, or it stopped halfway
            _save_to_drive(j.id)
    for x in video_ai.history(user):
        if x.get("status") == "completed" and x.get("url") and not x.get("drive"):
            _save_ai_video(user, x["id"])


def _drive_resume() -> None:
    """The website restarted (an update) while videos were on their way to Google Drive: go on with what is still on this server."""
    time.sleep(20)
    for j in autoclipper.recent(60):
        try:
            if j.status != "done" or not os.path.isdir(os.path.join(autoclipper.LOCAL_CLIPS, os.path.basename(j.id))) or not gdrive.status(j.username)["linked"]:
                continue
            clips = json.loads(j.clips or "[]")
            if _paywalled(j):
                for i, c in enumerate(clips):
                    if c.get("paid") and not c.get("drive"):
                        _save_clip_to_drive(j.id, i)
            elif any(len(c.get("drive") or []) < len(_clip_names(c)) for c in clips):
                autoclipper.log_line(j.id, "==> The website was updated. Going on with Google Drive…")
                _save_to_drive(j.id)
        except Exception as e:  # noqa: BLE001
            log.warning("drive resume %s: %s", j.id, str(e)[:150])


def _save_ai_video(user: str, vid: str) -> None:
    """A finished AI Video → the member's Google Drive (Devinity / AI Video)."""
    x = next((v for v in video_ai.history(user) if v.get("id") == vid), None)
    if not x or not x.get("url") or x.get("drive") or f"v:{vid}" in _GD_BUSY:
        return
    _GD_BUSY.add(f"v:{vid}")
    try:
        req = urllib.request.Request(x["url"], headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=300) as r:
            data = r.read()
        name = re.sub(r"[^\w ,.-]", "", x.get("prompt", ""))[:60].strip() or "AI video"
        f = _drive_upload(user, f"{dt.datetime.now(TZ):%Y-%m-%d %H%M} - {name}.mp4", data, folder_name="AI Video")
        video_ai.set_drive(user, vid, f["link"])
        notice_add(user, "✅ Your AI video is ready", "It is saved in your Google Drive, in the Devinity folder.",
                   about=("vid:" + vid)[:40], link=f["link"], label="Open Google Drive")
    except Exception as e:  # noqa: BLE001
        log.warning("ai video to drive %s: %s", user, str(e)[:200])
        _drive_missed(user, "vid:" + vid, "/video-studio")
    finally:
        _GD_BUSY.discard(f"v:{vid}")


def _drive_missed(user: str, about: str, page: str) -> None:
    about = ("gd:" + about)[:40]
    if gdrive.status(user)["linked"]:
        notice_add(user, "⚠️ Couldn't save to Google Drive", "Google refused the upload. Check that your Drive has free space, then link it again to retry.",
                   about=about, link="/watch/drive/start?next=" + page, label="Try again")
    else:
        notice_add(user, "⚠️ Link your Google Drive", "Your video is finished, but your Google Drive is not linked anymore. "
                   "Link it within 3 days and the video is saved there by itself.",
                   about=about, link="/watch/drive/start?next=" + page, label="Link Google Drive")


def _save_to_drive(jid: str) -> None:
    """After a video is done: copy it to the member's Google Drive, then drop the website's copy."""
    if jid in _GD_BUSY:
        return
    _GD_BUSY.add(jid)
    try:
        _save_to_drive_now(jid)
    finally:
        _GD_BUSY.discard(jid)


def _save_to_drive_now(jid: str) -> None:
    j = autoclipper.get(jid)
    if j is None:
        return
    if not gdrive.status(j.username)["linked"]:
        autoclipper.log_line(jid, "==> ⚠️ Google Drive is not linked. Link it within 3 days and this video is saved there by itself.", "WARN")
        _drive_missed(j.username, "job:" + jid, "/watch/autoclip")
        return
    try:
        clips = json.loads(j.clips or "[]")
    except ValueError:
        return
    L = autoclipper.log_line
    title = (autoclipper.as_dict(j)["source"] or "Devinity video").replace("/", "-")[:80]
    own, todo = _own_folder(j), []
    for n, c in enumerate(clips):
        have = {d.get("name") for d in c.get("drive") or []}
        todo += [(name != c.get("file"), n, name) for name in _clip_names(c) if name not in have]
    todo.sort()                                         # the clips themselves first, the copies without captions after them
    clean = sum(1 for t in todo if t[0])
    L(jid, f"==> Saving to your Google Drive: {len(todo) - clean} video{'s' if len(todo) - clean != 1 else ''}"
      + (f" + {clean} extra version{'s' if clean != 1 else ''}" if clean else "") + ", 3 at a time…")
    saved, t0 = 0, time.time()

    def one(job):
        _x, n, name = job
        c = clips[n]
        local = os.path.join(autoclipper.LOCAL_CLIPS, os.path.basename(jid), os.path.basename(name))
        data = local if not (c.get("r2") or {}).get(name) and os.path.exists(local) else _clip_bytes(c, jid, name)
        if not data:
            return None
        tag = "" if name == c.get("file") else (" (no captions)" if name == c.get("raw") else f" ({name[:-4]})")
        fname, folder = _clip_spot(j, n, c.get("title") or title, tag)
        f = _drive_upload(j.username, fname, data, folder_name=folder, own=own)
        return n, {"name": name, "link": f["link"], "folder": f.get("folder", ""), "id": f.get("id", "")}
    try:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        bad = None
        with ThreadPoolExecutor(3) as ex:
            for fu in as_completed([ex.submit(one, x) for x in todo]):
                try:
                    r = fu.result()
                except Exception as e:  # noqa: BLE001  (the other files still go on)
                    bad = e
                    continue
                if not r:
                    continue
                n, info = r
                order = _clip_names(clips[n])
                clips[n]["drive"] = sorted((clips[n].get("drive") or []) + [info], key=lambda d: order.index(d["name"]) if d["name"] in order else 99)
                saved += 1
                autoclipper.set_status(jid, clips=json.dumps(clips))          # each one can be opened in Drive right away
                L(jid, f"Saved {saved} of {len(todo)} to Google Drive")
        if bad:
            raise bad
        took = int(time.time() - t0)
        spot, folder = gdrive.where(j.username, own), _clip_spot(j, 0, title, "")[1]
        L(jid, f"==> ✅ Saved {saved} file{'s' if saved != 1 else ''} to Google Drive in {took // 60}m {took % 60:02d}s (folder: {spot}{' / ' + folder if folder else ''})", "DONE")
        _drive_lost(j.username)
        if saved:
            first = next((d.get("folder") or d["link"] for c in clips for d in (c.get("drive") or [])), "")
            notice_add(j.username, "✅ Your video is ready",
                       f"{saved} file{'s' if saved != 1 else ''} saved to your Google Drive, in the {spot} folder.",
                       about="job:" + jid, link=first or "https://drive.google.com/drive/my-drive", label="Open Google Drive")
            shutil.rmtree(os.path.join(autoclipper.LOCAL_CLIPS, os.path.basename(jid)), ignore_errors=True)  # Drive has it now
            autoclipper.set_status(jid, log="")                                  # keep the databases small
            db.set_setting(f"aclog:{jid}", "")
        try:
            os.remove(os.path.join(autoclipper.CACHE_DIR, jid + ".zip"))
        except OSError:
            pass
    except Exception as e:  # noqa: BLE001
        log.warning("drive save %s failed: %s", jid, e)
        L(jid, f"==> Google Drive save failed: {str(e)[:120]}. Link Google Drive again within 3 days to retry.", "ERROR")
        _drive_missed(j.username, "job:" + jid, "/watch/autoclip")


_PRIV = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Privacy Policy - Devinity</title><style>body{max-width:760px;margin:40px auto;padding:0 20px;font:16px/1.65 system-ui,sans-serif}
h1{margin-bottom:4px}h2{margin-top:28px}</style></head><body>
<h1>Privacy Policy</h1><p><i>Devinity · last updated December 25, 2026</i></p>
<p>Devinity is a members-only community website made by David_5522. This page explains what we keep and why.</p>
<h2>What we keep</h2><ul>
<li>Your website account: username and a hashed password.</li>
<li>Your linked Discord account (ID and name) to check that you are a member.</li>
<li>Security data used only to stop abuse and ban evaders: device and network information. It is never shown to other members.</li>
<li>What you make on the website (prompts, chat messages, video jobs, your saved skills).</li></ul>
<h2>Google Drive</h2>
<p>If you link Google Drive, Devinity asks only for the <b>drive.file</b> permission and your email address. With it, Devinity can only create and see
the files it makes for you: your finished videos, saved in a "Devinity" folder in your own Drive. If you choose another folder for your clips, you allow that
one folder on Google's own page: Devinity can then add clips to it, but not see the files that were already in it. Devinity cannot see, read or change any
other file in your Drive. Your Google access key is stored encrypted and used only to save your videos. We never sell, share or use Google data for ads, and we do not use it to
train AI. Devinity's use of information received from Google APIs follows the
<a href="https://developers.google.com/terms/api-services-user-data-policy">Google API Services User Data Policy</a>, including the Limited Use requirements.</p>
<p>You can remove Devinity's access at any time at <a href="https://myaccount.google.com/permissions">myaccount.google.com/permissions</a>.</p>
<h2>How long</h2><p>Video jobs are removed after 3 days. Ask the owner to delete your account and its data.</p>
<h2>Contact</h2><p>Message the owner, David_5522, on the Devinity Discord server.</p>
</body></html>"""

_TERMS = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Terms - Devinity</title><style>body{max-width:760px;margin:40px auto;padding:0 20px;font:16px/1.65 system-ui,sans-serif}</style></head><body>
<h1>Terms of Service</h1><p><i>Devinity · last updated December 20, 2026</i></p>
<p>Devinity is a members-only community website. Use it only for your own legal content. Do not share your account, try to get around bans or limits,
or upload content you do not have the right to use. The owner may remove accounts that break these rules. The website is provided as is, without warranty.</p>
<p>See also the <a href="/privacy">Privacy Policy</a>.</p></body></html>"""


async def privacy_page(request):
    return HTMLResponse(_PRIV)


async def terms_page(request):
    return HTMLResponse(_TERMS)


def _up_path(user: str, uid: str) -> str:
    if not re.match(r"^[a-f0-9]{16,40}$", uid or "") or not user:
        return ""
    d = os.path.join(os.path.dirname(autoclipper.src_path("x")), "_pieces")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{re.sub(r'[^A-Za-z0-9_.-]', '_', user)}_{uid}.part")


async def member_autoclip_chunk(request):
    """A big video arrives in 32 MB pieces (works behind Cloudflare too, and a dropped piece is just sent again)."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please log in again."}, status_code=401)
    if request.headers.get("x-csrf") != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Refresh the page."}, status_code=403)
    user = request.session.get("member", "")
    path = _up_path(user, request.headers.get("x-up-id", ""))
    if not path:
        return JSONResponse({"ok": False, "message": "Bad upload."}, status_code=400)
    off = parse_int(request.headers.get("x-up-off")) or 0
    total = parse_int(request.headers.get("x-up-total")) or 0
    if total > autoclipper.MAX_UPLOAD:
        return JSONResponse({"ok": False, "message": "That video is too big. Use a video under 10 GB."}, status_code=413)
    have = os.path.getsize(path) if os.path.exists(path) else 0
    if off == 0 and have == 0:
        free = shutil.disk_usage(os.path.dirname(path)).free
        if free < total + 3 * 1024 ** 3:
            return JSONResponse({"ok": False, "message": f"The server doesn't have room for this video right now "
                                 f"({free // 1024 ** 3} GB free). Try a shorter video or try again later."}, status_code=507)
        now = time.time()                                       # clear pieces nobody finished (older than a day)
        for fn in os.listdir(os.path.dirname(path)):
            fp = os.path.join(os.path.dirname(path), fn)
            try:
                if now - os.path.getmtime(fp) > 86400:
                    os.remove(fp)
            except OSError:
                pass
    if off != have:                                             # out of step: tell the browser where to continue
        return JSONResponse({"ok": True, "have": have})
    size = have
    with open(path, "ab") as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > autoclipper.MAX_UPLOAD or size - have > 64 * 1024 * 1024:
                break
            f.write(chunk)
    if size > autoclipper.MAX_UPLOAD:
        os.remove(path)
        return JSONResponse({"ok": False, "message": "That video is too big. Use a video under 10 GB."}, status_code=413)
    return JSONResponse({"ok": True, "have": os.path.getsize(path)})


REQS_PROMPT = """A member is making short clips for a {platform} clipping campaign. Read the campaign requirements they pasted
and turn them into settings. Reply ONLY with JSON:
{{"min_len": seconds, "max_len": seconds, "count": 1-5, "ratio": "9:16"|"4:5"|"1:1"|"16:9"|"3:4"|"2:3"|"4:3"|"5:4"|"21:9"|"original", "captions": true|false,
"language": "auto"|"tl"|"en", "summary": ["up to 6 short lines: the most important rules, in simple English"],
"warnings": ["things the member must do themselves, e.g. add a tag or a link in the caption, or 'no watermark'"]}}
Use sensible defaults when a rule isn't given (vertical 9:16, captions on, 20-60 s, 5 clips).
Requirements:
"""


async def member_autoclip_reqs(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please log in again."}, status_code=401)
    if request.headers.get("x-csrf") != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Refresh the page."}, status_code=403)
    data = await request.json()
    text = str(data.get("text", "")).strip()[:6000]
    if len(text) < 15:
        return JSONResponse({"ok": False, "message": "Paste the campaign's requirements first."})
    plat = "Whop" if data.get("platform") == "whop" else "Vyro"

    def ask():
        ans, _m = chatbox.call(str(data.get("model", "sandbase")), [{"role": "user", "text": text}],
                               REQS_PROMPT.format(platform=plat) + "(see the member's message)")
        return json.loads(ans[ans.find("{"): ans.rfind("}") + 1])
    try:
        res = await run_slow(ask)
    except Exception as e:  # noqa: BLE001
        log.warning("reqs read failed: %s", e)
        return JSONResponse({"ok": False, "message": "The AI couldn't read that right now. Try again."})
    out = {"min_len": max(5, min(170, int(res.get("min_len") or 20))), "max_len": max(10, min(180, int(res.get("max_len") or 60))),
           "count": max(1, min(autoclipper.MAX_CLIPS, int(res.get("count") or 5))), "ratio": res.get("ratio") if res.get("ratio") in autoclipper.RATIOS else "9:16",
           "captions": bool(res.get("captions", True)), "language": res.get("language") if res.get("language") in ("auto", "tl", "en") else "auto",
           "summary": [str(x)[:160] for x in (res.get("summary") or [])][:6], "warnings": [str(x)[:160] for x in (res.get("warnings") or [])][:5]}
    if out["max_len"] < out["min_len"]:
        out["max_len"] = out["min_len"] + 10
    return JSONResponse(dict(out, ok=True))


async def member_studio_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    user = request.session.get("member", "")
    acct = await run(db.get_web_user, user)
    owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
    resp = templates.TemplateResponse(request=request, name="studio.html", context={
        "need_key": not owner and not await run(toolkeys.has_access, "st", user),
        "pflash": request.session.pop("flash", None),
        "username": user, "csrf": csrf_token(request), "models": await run(chatbox.available), "voices": studio_video.VOICES, "assets": await run(studio_assets.public, user),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})
    _set_dev_cookie(resp, new)
    return resp


_ST_SAVING: set = set()


def _studio_save(user: str, target: str) -> dict:
    """Studio Link history → Google Drive, folder Devinity / Studio Link."""
    x = studio.export(user, target, TZ)
    if not x:
        return {"ok": False, "message": "There is nothing to save yet."}
    name = f"{dt.datetime.now(TZ):%Y-%m-%d %H%M} - {x['app']}"
    if x["zip"]:
        _drive_upload(user, name + " scripts.zip", x["zip"], "application/zip", "Studio Link")
    f = _drive_upload(user, name + " chat.txt", x["text"].encode("utf-8"), "text/plain", "Studio Link")
    return {"ok": True, "link": f["folder"], "last": x["last"], "messages": x["messages"], "scripts": x["scripts"]}


async def member_studio_media(request):
    """A still, a preview or a voice-over of this member (nobody else's)."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return Response("Log in first.", status_code=401)
    p = await run(studio_video.path_of, request.session.get("member", ""), request.path_params["name"])
    if not p:
        return Response("This file is gone. Test files are kept for a few days.", status_code=404)
    return FileResponse(p, headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})


async def member_studio_api(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please log in again."}, status_code=401)
    user = request.session.get("member", "")
    acct = await run(db.get_web_user, user)
    if int(getattr(acct, "discord_user_id", 0) or 0) not in OWNER_IDS and not await run(toolkeys.has_access, "st", user):
        return JSONResponse({"ok": False, "message": "Enter your Studio Link access code first."}, status_code=403)
    what = request.path_params["what"]
    target = request.query_params.get("target", "blender")
    if what == "state":
        return JSONResponse({"ok": True, "status": await run(studio.status, user), "guide": await run(studio.guide, user, target),
                             "video": {"est": await run(studio_video.estimate, user), "now": studio_video.for_page(p) if (p := studio_video.progress(user)) else None,
                                       "auto": await run(studio_auto.view, user)} if target == "blender" else None,
                             "history": await run(studio.history, user, target)}, headers={"Cache-Control": "no-store"})
    if what == "wait":                                   # answers when something changed, so the page never has to keep asking
        return JSONResponse({"ok": True, "v": await studio.wait_page(user, request.query_params.get("v", ""))}, headers={"Cache-Control": "no-store"})
    if what == "gpu":                                    # live graphics use: the numbers flow in as they come
        from starlette.responses import StreamingResponse
        return StreamingResponse(studio_video.gpu_stream(user), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})
    if what in ("blender", "roblox"):                    # the add-on / plugin file, with this member's link key inside
        key = await run(studio.link_key, user)
        if what == "blender":
            return Response(studio.blender_addon(_site_url(request), key), media_type="text/x-python",
                            headers={"Content-Disposition": 'attachment; filename="devinity_studio_link.py"'})
        return Response(studio.roblox_plugin(_site_url(request), key), media_type="text/plain",
                        headers={"Content-Disposition": 'attachment; filename="DevinityStudioLink.lua"'})
    if request.method != "POST" or request.headers.get("x-csrf") != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Refresh the page."}, status_code=403)
    if what == "voice":                                  # the voice-over: a free AI voice, or their own recording
        if (parse_int(request.headers.get("content-length")) or 0) > 27 * 1024 * 1024:
            return JSONResponse({"ok": False, "message": "That recording is too big (max 25 MB). Save it as MP3."})
        form = await request.form()
        up = form.get("file")
        if user in _ST_SAVING:
            return JSONResponse({"ok": False, "message": "Still working on the last one. Wait a moment."})
        _ST_SAVING.add(user)
        try:
            res = await studio_video.make_voice(user, run_slow, str(form.get("script", "")), str(form.get("voice", "")), up if hasattr(up, "read") else None)
        finally:
            _ST_SAVING.discard(user)
        if res["ok"]:
            _bg_task(_studio_go_on(user, "The voice-over is ready. Go on with the next step.", str(form.get("model", ""))[:20], "The AI is reading your voice-over…"))
        return JSONResponse(res)
    if what == "guide":                                  # a prompt, README or ZIP the AI has to follow
        if (parse_int(request.headers.get("content-length")) or 0) > 26 * 1024 * 1024:
            return JSONResponse({"ok": False, "message": "That file is too big (max 25 MB). Leave out videos and pictures."})
        form = await request.form()
        target = str(form.get("target", "blender"))
        res = {"ok": False, "message": "Choose a file first."}
        text = str(form.get("prompt", "") or "").strip()
        if text:
            res = await run(studio.guide_add, user, target, "PROMPT.md", text.encode())
        for up in form.getlist("files")[:20]:
            if hasattr(up, "read"):
                raw = await up.read(25 * 1024 * 1024 + 1)
                if len(raw) > 25 * 1024 * 1024:
                    return JSONResponse({"ok": False, "message": "That file is too big (max 25 MB). Leave out videos and pictures."})
                res = await run(studio.guide_add, user, target, up.filename or "file", raw)
                if not res["ok"]:
                    return JSONResponse(res)
        return JSONResponse(res)
    data = await request.json()
    target = str(data.get("target", "blender"))
    if what == "asset":                                  # Asset Library: install a free CC-BY asset into their Blender
        if data.get("custom"):
            return JSONResponse(await run(studio_assets.install_custom, user, str(data.get("source", "")), str(data.get("collection", ""))))
        return JSONResponse(await run(studio_assets.install, user, str(data.get("id", ""))))
    if what == "press":                                  # test stills, preview, HD, stop …
        do = str(data.get("do", ""))
        if do == "caps":
            await run(studio_auto.captions, user, bool(data.get("on")))
            return JSONResponse({"ok": True})
        if do == "facts":
            if not await _studio_eyes(user):
                return JSONResponse({"ok": False, "message": "You used this 20 times today. Come back tomorrow."})
            _bg_task(_studio_orders(user, {"facts": str(data.get("text", ""))[:400]}, str(data.get("model", ""))[:20], True))
            return JSONResponse({"ok": True})
        return JSONResponse(await run(studio_video.press, user, do))
    if what == "unguide":
        return JSONResponse(await run(studio.guide_remove, user, target, str(data.get("name", ""))[:120]))
    if what == "send":
        raw = str(data.get("text", "")).strip()
        if data.get("script") or (data.get("mode") != "ask" and studio.looks_like_code(raw, target)):    # a ready script: run it as is, no AI
            if len(raw) > 200000:
                return JSONResponse({"ok": False, "message": "That script is too big (max 200 KB)."})
            res = await run(studio.add_script, user, target, raw, bool(data.get("auto")), str(data.get("name", ""))[:80])
            return JSONResponse(dict(res, ok=True))
        text = raw
        if not text:
            return JSONResponse({"ok": False, "message": "Type what you want."})
        if target == "blender" and data.get("mode") != "ask" and (aids := studio_assets.command(text)):
            msgs = []
            for aid in aids:
                r = await run(studio_assets.install, user, aid)
                msgs.append(r["message"])
                if not r["ok"]:
                    return JSONResponse(r)
            return JSONResponse({"ok": True, "reply": "🎒 " + " ".join(msgs), "code": "", "status": "queued", "model": "Studio Link"})
        if target == "blender" and data.get("mode") != "ask" and studio_auto.preview_command(text):
            # "Render Preview" in the chat queues the preview render in their Blender right away;
            # it must not go to the AI, which would write a new scene script instead.
            res = await run(studio_video.press, user, "preview")
            if not res.get("ok"):
                return JSONResponse(res)
            return JSONResponse({"ok": True, "reply": "▶️ Making the preview (fast proxy, 15 fps; HD keeps full quality) in your Blender. Watch the progress above; the video appears here when it is ready.",
                                 "code": "", "status": "queued", "model": "Studio Link"})
        if len(text) > studio.GUIDE_MAX:
            return JSONResponse({"ok": False, "message": f"That is too long ({len(text):,} characters, the limit is {studio.GUIDE_MAX:,}). Shorten it, or split it into files."})
        acct = await run(db.get_web_user, user)
        owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
        if not owner and await run(chatbox.used_today, user) >= await run(chatbox.daily_limit):
            return JSONResponse({"ok": False, "message": "You used all your AI messages for today. Come back tomorrow."})
        try:
            res = await run_slow(studio.ask_ai, user, target, text, str(data.get("model", ""))[:20], bool(data.get("auto")),
                                 str(data.get("mode")) if data.get("mode") in ("ask", "talk", "write") else "build")
            if todo := res.pop("todo", None):            # the AI asked the website to do something: nothing to press for the member
                _bg_task(_studio_orders(user, todo, str(data.get("model", ""))[:20]))
        except Exception as e:  # noqa: BLE001
            log.warning("studio ai failed: %s", e)
            if "cut off" in str(e):
                return JSONResponse({"ok": False, "message": "That is too much for one script. Ask for one part at a time, for example \"Make shot 1 and 2 from my files\", then \"Now add shot 3\"."})
            return JSONResponse({"ok": False, "message": "The AI is busy right now. Try again or pick another model."})
        return JSONResponse(dict(res, ok=True))
    if what == "console":
        return JSONResponse(await run(studio.console_cmd, user, target, str(data.get("line", ""))))
    if what == "run":
        return JSONResponse(await run(studio.run_cmd, user, parse_int(data.get("id")) or 0, data.get("code")))
    if what == "clear":
        await run(studio.clear, user, target)
        if target == "blender":
            await run(studio_video.forget, user)
            await run(studio_auto.clear, user)
        return JSONResponse({"ok": True})
    if what == "save":                                   # the chat and every script -> the member's Google Drive
        if not await run(gdrive.verified, user):
            return JSONResponse({"ok": False, "need_drive": True, "message": "Link your Google Drive first. Your history is saved there."})
        if user in _ST_SAVING:
            return JSONResponse({"ok": False, "message": "Already saving. Wait a moment."})
        _ST_SAVING.add(user)
        try:
            res = await run_slow(_studio_save, user, target)
            if res["ok"] and data.get("clear"):          # only after the copy is safely in Drive
                await run(studio.clear, user, target, res["last"])
                if target == "blender":
                    await run(studio_auto.clear, user)
        except Exception as e:  # noqa: BLE001
            log.warning("studio history to drive: %s", str(e)[:200])
            return JSONResponse({"ok": False, "message": "Google Drive didn't accept it, so nothing was cleared. Check your Drive space, then try again."})
        finally:
            _ST_SAVING.discard(user)
        return JSONResponse(res)
    if what == "newkey":
        await run(studio.link_key, user, True)
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False}, status_code=404)


async def _studio_eyes(user: str) -> bool:
    """The free look at the web or at the stills: 20 times a day for each member, no limit for the owner."""
    acct = await run(db.get_web_user, user)
    return int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS or not _too_many("stvis:" + user, limit=20, window=86400)


async def _studio_go_on(user: str, text: str, model: str, wait: str = "The AI is writing…") -> None:
    """The website finished something for the AI: let it go on with the next step, without a message from the member."""
    await run(studio_auto.busy, user, wait)
    try:
        res = await run_slow(studio.ask_ai, user, "blender", "(auto) " + text, model, False, "talk")
    except Exception as e:  # noqa: BLE001
        log.warning("studio go on: %s", str(e)[:200])
        await run(studio_video.note, user, "The AI is busy right now. Say \"continue\" to go on.")
        return
    finally:
        await run(studio_auto.busy, user)
    if todo := res.get("todo"):
        await _studio_orders(user, todo, model)


_ST_FACTS: dict = {}                 # user -> when the web was searched, so an AI that keeps asking can't go round in circles


async def _studio_orders(user: str, todo: dict, model: str, pressed: bool = False) -> None:
    """What the AI asked the website to do (studio_auto.take_orders)."""
    if todo.get("voice"):
        await run(studio_auto.busy, user, "Making the voice-over…")
        try:
            res = await studio_video.make_voice(user, run_slow, todo["script"], todo["voice"])
        except Exception as e:  # noqa: BLE001
            log.warning("studio voice: %s", str(e)[:200])
            res = {"ok": False, "message": "The voice-over could not be made."}
        await run(studio_auto.busy, user)
        if not res["ok"]:
            await run(studio_video.note, user, "⚠️ " + res["message"], None, ["voice"])
    if todo.get("facts"):
        now = time.time()
        _ST_FACTS[user] = [t for t in _ST_FACTS.get(user, []) if now - t < 600] + [now]
        if len(_ST_FACTS[user]) > 3 and not pressed:
            await run(studio_video.note, user, "I looked things up a few times already. Tell me which facts to use, or say \"continue\".")
            return
        await run(studio_auto.busy, user, "Searching the web for facts…")
        res = {"ok": False}
        if pressed or await _studio_eyes(user):
            res = await run_slow(studio_video.facts, user, todo["facts"])
        await run(studio_auto.busy, user)
        await _studio_go_on(user, "The facts are in the chat. Go on with the next step and use only those." if res["ok"] else
                            "The web check is not available right now. Do not write FACTS again. Ask me for the facts, or go on with only what is common knowledge and tell me which numbers I have to check myself.",
                            model, "The AI is reading the facts…")
    if todo.get("do"):
        res = await run(studio_auto.order, user, todo["do"])
        if not res["ok"]:
            await run(studio_video.note, user, "ℹ️ " + res.get("message", "That is not possible right now."))


async def _studio_media(request):
    """A test still or the preview video from the member's own Blender (saved piece by piece, never whole in memory)."""
    user = await run(studio.user_for_key, request.headers.get("x-studio-key", "")[:80])
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    try:
        info = json.loads(request.headers.get("x-studio-info", "{}"))
    except ValueError:
        info = {}
    video = info.get("kind") == "preview"
    limit, size, head = (95 if video else 4) * 1024 * 1024, 0, b""
    name = await run(studio_video.new_name, user, ".mp4" if video else ".jpg")
    path = os.path.join(studio_video.folder(user), name)
    ok = False
    try:
        with open(path, "wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    return JSONResponse({"ok": False, "message": "too big"}, status_code=413)
                head = head or bytes(chunk[:12])
                await run(f.write, chunk)
        ok = size > 200 and (head[4:8] == b"ftyp" if video else head[:3] == b"\xff\xd8\xff")       # really a video / a JPEG
    finally:
        if not ok:
            with contextlib.suppress(OSError):
                os.remove(path)
    if ok:
        studio_video.got_media(user, info, name)
    return JSONResponse({"ok": ok}, status_code=200 if ok else 400)


async def studio_bridge(request):
    """Called by the Blender add-on / Roblox plugin (no login: they use the member's link key)."""
    if request.path_params["what"] == "media":
        return await _studio_media(request)
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False}, status_code=400)
    key = str(data.get("key", ""))[:80]
    if request.path_params["what"] in ("pc", "gpu", "voice", "progress", "finished", "drive"):       # the video maker (blender_kit/dv.py)
        what, user = request.path_params["what"], await run(studio.user_for_key, key)
        if not user:
            return JSONResponse({"ok": False, "message": "wrong link key"}, status_code=401)
        if what == "pc":
            await run(studio_video.save_pc, user, data.get("pc") if isinstance(data.get("pc"), dict) else {})
        elif what == "gpu":
            return JSONResponse(studio_video.gpu_news(user, data))
        elif what == "progress":
            studio_video.set_progress(user, data)
        elif what == "finished":
            if await run(studio_video.finished, user, data):       # test stills: an AI looks at them, then the preview starts by itself
                _bg_task(run_slow(studio_auto.look, user, await _studio_eyes(user)))
        elif what == "voice":
            p = await run(studio_video.path_of, user, str(data.get("name", "")))
            return FileResponse(p) if p else JSONResponse({"ok": False}, status_code=404)
        elif what == "drive":
            size, name = parse_int(data.get("size")) or 0, re.sub(r"[^\w .-]", "", str(data.get("name", "")))[:60] or "video.mp4"
            if not 1000 < size < 6 * 1024 ** 3:
                return JSONResponse({"ok": False, "message": "wrong file size"})
            try:
                if not await run(gdrive.verified, user):
                    return JSONResponse({"ok": False, "message": "Google Drive is not linked."})
                url = await run_slow(gdrive.upload_address, user, f"{dt.datetime.now(TZ):%Y-%m-%d %H%M} - {name}", size, "video/mp4", "Studio Link")
                return JSONResponse({"ok": bool(url), "url": url})
            except Exception as e:  # noqa: BLE001
                log.warning("studio drive address: %s", str(e)[:200])
                return JSONResponse({"ok": False, "message": str(e)[:150]})
        return JSONResponse({"ok": True})
    if request.path_params["what"] == "bye":
        return JSONResponse({"ok": await run(studio.bye, key, str(data.get("target", "")))})
    if request.path_params["what"] == "scene":
        return JSONResponse({"ok": await run(studio.save_scene, key, str(data.get("target", "")), str(data.get("scene", ""))[:6000])})
    if request.path_params["what"] == "poll" and data.get("wait"):
        return JSONResponse(await studio.wait_cmd(key, str(data.get("target", "")), min(25, parse_int(data.get("wait")) or 20),
                                                  run, parse_int(data.get("got")) or 0))
    if request.path_params["what"] == "poll":
        res = await run(studio.poll, key, str(data.get("target", "")), str(data.get("scene", ""))[:6000])
        if res.get("ok"):                                # version 1 add-on (asks again and again): the page offers the new one
            studio._live(res["user"], str(data.get("target", "")))["old"] = True
        return JSONResponse(res)
    good = await run(studio.result, key, parse_int(data.get("id")) or 0, bool(data.get("ok")),
                     str(data.get("text", ""))[:6000], str(data.get("scene", ""))[:6000])
    return JSONResponse({"ok": good})


async def member_chat_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    user = request.session.get("member", "")
    acct = await run(db.get_web_user, user)
    owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
    lim = await run(chatbox.daily_limit)
    resp = templates.TemplateResponse(request=request, name="chat.html", context={
        "username": user, "csrf": csrf_token(request), "owner": owner,
        "left": "∞" if owner else max(0, lim - await run(chatbox.used_today, user)),
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})
    _set_dev_cookie(resp, new)
    return resp


async def member_chat_api(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please log in again."}, status_code=401)
    user = request.session.get("member", "")
    what = request.path_params["what"]
    if what == "threads":
        return JSONResponse({"ok": True, "threads": await run(chatbox.threads, user)})
    if what == "thread":
        return JSONResponse({"ok": True, "messages": await run(chatbox.messages, user, parse_int(request.query_params.get("id")) or 0)})
    if request.method != "POST" or request.headers.get("x-csrf") != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Refresh the page."}, status_code=403)
    data = await request.json()
    if what == "delete":
        await run(chatbox.delete_thread, user, parse_int(data.get("id")) or 0)
        return JSONResponse({"ok": True})
    if what == "send":
        text = str(data.get("text", "")).strip()
        if not text:
            return JSONResponse({"ok": False, "message": "Type a message."})
        acct = await run(db.get_web_user, user)
        owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
        if not owner and await run(chatbox.used_today, user) >= await run(chatbox.daily_limit):
            return JSONResponse({"ok": False, "message": "You used all your messages for today. Come back tomorrow."})
        res = await run_slow(chatbox.ask, user, parse_int(data.get("thread")) or 0, text)
        return JSONResponse(dict(res, ok=True))
    return JSONResponse({"ok": False}, status_code=404)


def _topup_cfg() -> dict:
    c = topup.cfg()
    return {"note": c["note"], "any": c["any"], "methods": [
        {"key": k, "label": topup.METHODS[k], "number": m.get("number", ""), "qr": m.get("qr", "")}
        for k, m in c["methods"].items() if m.get("qr") or m.get("number")]}


async def member_topup_request(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please log in again."}, status_code=401)
    try:
        form = await request.form(max_files=1, max_fields=10, max_part_size=3 * 1024 * 1024)
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "That screenshot is too big. Try again."})
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Refresh the page and try again."}, status_code=403)
    user = request.session.get("member", "")
    proof = str(form.get("proof", ""))
    if not proof.startswith("data:image/") or len(proof) > 2_500_000:
        return JSONResponse({"ok": False, "message": "Add a screenshot of your payment."})
    method = str(form.get("method", ""))
    if method not in topup.METHODS:
        return JSONResponse({"ok": False, "message": "Pick how you paid."})
    rid = await run(topup.add, user, method, str(form.get("amount", "")), str(form.get("ref", "")), str(form.get("note", "")), proof)
    if rid < 0:
        return JSONResponse({"ok": False, "message": "You already have 3 top-ups waiting. Wait for the owner to check them."})
    _bg(bridge.log_line, "codes", f"💳 Top-up request #{rid} from **{user}** · {topup.METHODS[method]} · {str(form.get('amount', ''))[:40]} · check Member accounts")
    await run(notice_add, user, "💳 Top-up sent", "The owner will check your payment and add your credits. You'll get a pop-up when it's done.")
    return JSONResponse({"ok": True, "message": "Sent! The owner will check it and add your credits.", "mine": await run(topup.mine, user)})


async def member_topup_mine(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"mine": []}, status_code=401)
    return JSONResponse({"mine": await run(topup.mine, request.session.get("member", ""))}, headers={"Cache-Control": "no-store"})


async def topup_admin(request):
    """Owner: payment methods (QR codes) and approve / reject members' top-ups."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    act = form.get("action", "")
    if act == "cfg":
        qr = None
        up = form.get("qr")
        if up is not None and hasattr(up, "file") and getattr(up, "filename", ""):
            raw = await run(up.file.read, 1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                flash(request, "That QR image is too big (max 1 MB).")
                return redirect("/member-accounts#topup")
            mime = (getattr(up, "content_type", "") or "image/png")
            if not mime.startswith("image/"):
                flash(request, "The QR must be an image.")
                return redirect("/member-accounts#topup")
            import base64 as _b64
            qr = f"data:{mime};base64," + _b64.b64encode(raw).decode()
        await run(topup.save_cfg, str(form.get("note", "")), str(form.get("method", "")), "",      # no account name shown
                  str(form.get("number", "")), qr, form.get("clear_qr") == "1")
        flash(request, "Top-up settings saved.")
    elif act in ("approve", "reject"):
        add = parse_int(form.get("credits")) or 0
        if act == "approve" and add <= 0:
            flash(request, "Type how many credits to add.")
            return redirect("/member-accounts#topup")
        r = await run(topup.decide, parse_int(form.get("id")) or 0, act == "approve", add)
        if r is None:
            flash(request, "That top-up was already handled.")
        elif act == "approve":
            pool = form.get("pool") if form.get("pool") in credits.POOLS else "sv"
            st = await run(credits.set_member, r.username, None, add, False, pool)
            await run(notice_add, r.username, "✅ Top-up approved", f"+{add} {credits.POOLS[pool]} credits were added to your top-up credits (they never expire). Top-up credits: {st['bonus']}. Your daily credits did not change.")
            wu = await run(db.get_web_user, r.username)
            if wu and getattr(wu, "discord_user_id", 0):
                _bg(bridge.dm, int(wu.discord_user_id), "✅ Top-up approved", f"+{add} {credits.POOLS[pool]} credits were added to your Devinity top-up credits (they never expire). Top-up credits: {st['bonus']}. Your daily credits did not change.")
            flash(request, f"{r.username}: +{add} top-up credits (now {st['bonus']}). Daily credits unchanged.")
        else:
            reason = str(form.get("reason", ""))[:200] or "The payment couldn't be confirmed."
            await run(notice_add, r.username, "❌ Top-up not approved", reason + " Message the owner if you think this is wrong.")
            flash(request, f"{r.username}: top-up rejected.")
    return redirect("/member-accounts#topup")


async def member_mega_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    user = request.session.get("member", "")
    rdy, why = await run(autoclipper.ready)
    acct = await run(db.get_web_user, user)
    owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
    need_key = not owner and not await run(toolkeys.has_access, "me", user)
    resp = templates.TemplateResponse(request=request, name="mega.html", context={
        "username": user, "csrf": csrf_token(request), "ready": rdy, "need_key": need_key,
        "cr": await run(credits.status, user, "lf"), "drive": await run(gdrive.status, user),
        "topup": await run(_topup_cfg),
        "pflash": request.session.pop("flash", None), "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})
    _set_dev_cookie(resp, new)
    return resp


async def member_explainer_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    user = request.session.get("member", "")
    rdy, _why = await run(autoclipper.ready)
    acct = await run(db.get_web_user, user)
    owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
    resp = templates.TemplateResponse(request=request, name="explainer.html", context={
        "username": user, "csrf": csrf_token(request), "ready": rdy, "need_key": not owner and not await run(toolkeys.has_access, "ex", user),
        "cr": await run(credits.status, user, "ex"), "drive": await run(gdrive.status, user), "topup": await run(_topup_cfg),
        "pflash": request.session.pop("flash", None), "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})
    _set_dev_cookie(resp, new)
    return resp


_EXS: dict = {}


async def member_explainer_script(request):
    """Topic -> a short script the member can edit before the video is made."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please log in again."}, status_code=401)
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Refresh the page and try again."}, status_code=403)
    user, topic = request.session.get("member", ""), " ".join(str(form.get("topic", "")).split())[:500]
    acct = await run(db.get_web_user, user)
    if int(getattr(acct, "discord_user_id", 0) or 0) not in OWNER_IDS and not await run(toolkeys.has_access, "ex", user):
        return JSONResponse({"ok": False, "message": "Explainer video needs its own access code from the owner."})
    if len(topic) < 4:
        return JSONResponse({"ok": False, "message": "Type your topic first."})
    now = time.time()
    _EXS[user] = [t for t in _EXS.get(user, []) if now - t < 3600]
    if len(_EXS[user]) >= 20:
        return JSONResponse({"ok": False, "message": "That's a lot of scripts in one hour. Try again later."})
    _EXS[user].append(now)
    secs = max(20, min(170, parse_int(form.get("secs")) or 40))
    text = await run_slow(chatbox.explainer_script, topic, "Filipino (natural Tagalog, simple Taglish is fine)" if form.get("lang") == "fil" else "English", secs)
    return JSONResponse({"ok": bool(text), "script": text, "message": "" if text else "The AI is busy right now. Try again in a minute, or write your own script."})


async def member_mega_chat(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please log in again."}, status_code=401)
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Refresh the page and try again."}, status_code=403)
    try:
        hist = json.loads(str(form.get("hist", "[]")))[-24:]
    except ValueError:
        hist = []
    hist = [{"role": "ai" if h.get("role") == "ai" else "user", "text": str(h.get("text", ""))[:4000]} for h in hist if isinstance(h, dict)]
    reply, brief = await run_slow(chatbox.mega_chat, hist)
    return JSONResponse({"ok": True, "reply": reply, "brief": brief})


async def member_autoclip_page(request):
    ok, new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    user = request.session.get("member", "")
    rdy, why = await run(autoclipper.ready)
    left = 0
    if rdy:
        try:
            left = max(0, autoclipper.DAILY - await run(autoclipper.used_today, user))
        except Exception as e:  # noqa: BLE001
            rdy, why = False, f"database: {type(e).__name__}"
    acct = await run(db.get_web_user, user)
    owner = int(getattr(acct, "discord_user_id", 0) or 0) in OWNER_IDS
    p = request.url.path
    tool = "an" if p.startswith("/watch/animation") else "sv" if p.startswith("/watch/skill-video") else "ac"
    need_key = not owner and not await run(toolkeys.has_access, tool, user)
    resp = templates.TemplateResponse(request=request, name="member_autoclip.html", context={
        "tool": tool,
        "anim_page": request.url.path.startswith("/watch/animation"),
        "mode": "skill" if request.url.path.startswith(("/watch/skill-video", "/watch/animation")) else ("edit" if request.url.path.startswith("/watch/autoedit") else "clip"),
        "username": user, "csrf": csrf_token(request), "ready": rdy, "why": why, "left": "∞" if owner else left,
        "can": rdy and not need_key and (owner or left > 0), "need_key": need_key,
        "cr": (await run(credits.status, user)) if request.url.path.startswith(("/watch/skill-video", "/watch/animation"))
        else (await run(credits.status, user, "ac")) if request.url.path.rstrip("/") == "/watch/autoclip" else None,
        "cr_free": owner,
        "drive": await run(gdrive.status, user), "topup": await run(_topup_cfg),
        "monid_tail": ((await run(_monid_get, user))[-4:] if await run(_monid_get, user) else ""),
        "poll_ready": bool(await run(apikeys.get, "pollinations")),
        "chat_models": await run(chatbox.available),
        "ai_have": [k for k, v in (("gemini", await run(apikeys.get, "gemini")), ("groq", await run(apikeys.env, "GROQ_API_KEY")),
                                   ("deepseek", await run(apikeys.get, "tokenharbor")),
                                   ("sandbase", await run(apikeys.get, "sandbase"))) if v],
        "pflash": request.session.pop("flash", None), "gdf": request.session.pop("gdf", None) if tool == "ac" else None,
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})
    _set_dev_cookie(resp, new)
    return resp


def _server_load() -> dict:
    """How busy the video servers are, for the 'expected delay' pop-up (no server names or addresses)."""
    try:
        active = autoclipper.active_count()
    except Exception:  # noqa: BLE001
        active = 0
    slots = _gh_slots()
    working = len(_gh_beats())
    try:
        qn, qage = autoclipper.gh_queued()
    except Exception:  # noqa: BLE001
        qn, qage = 0, 0
    over = active >= max(4, slots // 2) or working >= slots - 1 or (qn and qage > 120)
    busy = over or active >= max(3, slots // 4) or working >= slots * 0.6 or qn
    extra = 0
    if busy:
        extra = max((qage / 60 + 3) if qn else 0, (active - slots // 4) * 1.5, 3)
    return {"level": "overload" if over else "busy" if busy else "ok", "making": active,
            "extra_min": int(min(90, round(extra)))}


async def member_autoclip_load(request):
    if not request.session.get("member") or await _member_access(request.session.get("member", "")):
        return JSONResponse({"level": "ok"})
    return JSONResponse(await run(_server_load))


async def member_autoclip_start(request):
    try:
        return await _member_autoclip_start(request)
    except Exception as e:  # noqa: BLE001
        import traceback as _tb
        log.error("autoclip start failed: %s", _tb.format_exc()[-2000:])
        return JSONResponse({"ok": False, "message": f"Couldn't start it ({type(e).__name__}: {str(e)[:120]}). Try again, or send this to the owner."})


async def _member_autoclip_start(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please log in again."}, status_code=401)
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        return JSONResponse({"ok": False, "message": "Refresh the page and try again."}, status_code=403)
    try:
        form = await request.form(max_files=2, max_fields=30, max_part_size=1024 * 1024)
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "That upload didn't come through. Try again."})
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "The page expired. Refresh and try again."})
    if not await run(gdrive.verified, request.session.get("member", "")):
        return JSONResponse({"ok": False, "need_drive": True, "message": DRIVE_FIRST})
    rdy, why = await run(autoclipper.ready)
    if not rdy:
        return JSONResponse({"ok": False, "message": "The auto clipper isn't set up yet. Tell the owner."})
    user = request.session.get("member", "")
    if form.get("style") == "skillvideo" and form.get("anim") != "blocky" and form.get("pic_provider") == "monid":
        mk = await run(_monid_get, user)               # their own key: never swap to other pictures without telling them
        if not mk:
            return JSONResponse({"ok": False, "message": "Link your Monid key first, or pick the free pictures."})
        try:
            mr = await asyncio.wait_for(autoedit.monid_check(mk), 25)
        except Exception:  # noqa: BLE001  (Monid is slow: let the video start)
            mr = {"ok": True}
        if not mr.get("ok") and "doesn't work" in mr.get("msg", ""):
            return JSONResponse({"ok": False, "message": "Your Monid key doesn't work anymore. Link a new one, or pick the free pictures."})
        if re.fullmatch(r"\$0\.0[0-3]", mr.get("balance") or ""):
            return JSONResponse({"ok": False, "message": f"Your Monid balance is {mr['balance']}. Top up at monid.ai, or pick the free pictures."})
    acct = await run(db.get_web_user, user)
    uid = int(getattr(acct, "discord_user_id", 0) or 0)
    is_mega = form.get("style") == "megaeditzz"
    is_ex = form.get("style") == "explainer"
    tool = "ex" if is_ex else "me" if is_mega else ("an" if form.get("anim") == "blocky" else "sv") if form.get("style") == "skillvideo" else "ac"
    fkey = {"ex": "explainer", "me": "long-form", "an": "animation", "sv": "skill-video"}.get(tool) or (
        "autoedit" if form.get("style") in ("whop", "meme") else "autoclip")
    if await run(feature_down, fkey):
        return JSONResponse({"ok": False, "message": f"{FEATURE_NAME[fkey]} is under maintenance. Please try again later."})
    if uid not in OWNER_IDS and not await run(toolkeys.has_access, tool, user):
        return JSONResponse({"ok": False, "message": toolkeys.TOOLS[tool] + " needs its own access code from the owner."})
    if uid not in OWNER_IDS and await run(autoclipper.used_today, user) >= autoclipper.DAILY:
        return JSONResponse({"ok": False, "message": f"You made {autoclipper.DAILY} clip jobs today. Come back tomorrow."})
    def num(k, d, lo, hi):
        try:
            return max(lo, min(hi, int(form.get(k) or d)))
        except ValueError:
            return d
    opts = {"count": num("count", 5, 1, autoclipper.MAX_CLIPS), "min_len": num("min_len", 20, 5, 170), "max_len": num("max_len", 60, 10, 180),
            "captions": form.get("captions") == "1", "crop": form.get("crop") == "1",
            "caption_style": str(form.get("caption_style", "yellow"))[:10], "lang": str(form.get("lang", "auto"))[:5],
            "reframe": form.get("reframe", "0") == "1" or form.get("fit") == "face",
            "fit": form.get("fit", "fit") == "fit",
            "quality": int(form.get("quality")) if str(form.get("quality", "")) in ("1080", "1440", "2160") else 1080,
            "ai": form.get("ai", "auto") if form.get("ai", "auto") in ("auto", "gemini", "groq", "deepseek", "sandbase") else "auto",
            "caption_preset": str(form.get("caption_preset", "highlight")) if form.get("caption_preset") in ("highlight", "bold", "clean", "simple") else "highlight",
            "notes": (str(form.get("notes", ""))[:800] + (
                f"\nThese clips are for a {('Whop clipping' if form.get('platform') == 'whop' else 'Vyro')} campaign. "
                "Follow every requirement below exactly (length, format, captions, hook, what to show or avoid, hashtags, mentions):\n"
                + str(form.get("reqs", ""))[:3000] if form.get("platform") in ("whop", "vyro") and str(form.get("reqs", "")).strip() else "")).strip(),
            "platform": form.get("platform") if form.get("platform") in ("whop", "vyro") else "own",
            "style": str(form.get("style", "normal")) if form.get("style") in ("normal", "whop", "meme") else "normal",
            "versions": num("versions", 1, 1, 5)}
    if form.get("ratio") in autoclipper.RATIOS:
        opts["aspect"] = str(form.get("ratio"))
        opts["crop"] = opts["aspect"] == "9:16"
    if opts["max_len"] < opts["min_len"] + 5:
        opts["max_len"] = opts["min_len"] + 5
    if form.get("style") == "skillvideo":
        opts["style"] = "skillvideo"
        opts["fps"] = "60" if form.get("fps") == "60" else "30"
        opts["aspect"] = str(form.get("aspect", "9:16")) if form.get("aspect") in ("9:16", "16:9", "1:1") else "9:16"
        opts["topic"] = str(form.get("topic", ""))[:3000]
        skill_txt = str(form.get("skill_text", ""))[:20000]
        sk = form.get("skill")
        if sk is not None and hasattr(sk, "file") and getattr(sk, "filename", ""):
            raw = await run(sk.file.read, 2 * 1024 * 1024)
            try:
                import io as _io
                import zipfile as _zf
                with _zf.ZipFile(_io.BytesIO(raw)) as z:
                    names = [n for n in z.namelist() if n.lower().endswith("skill.md")] or \
                            [n for n in z.namelist() if n.lower().endswith((".md", ".txt"))]
                    skill_txt = "\n\n".join(z.read(n).decode("utf-8", "replace") for n in names[:5])[:20000] or skill_txt
            except Exception:  # noqa: BLE001  (a plain .md / .txt file)
                skill_txt = raw.decode("utf-8", "replace")[:20000] or skill_txt
        opts["max_seconds"] = min(90, max(15, parse_int(form.get("max_seconds")) or 90))
        if form.get("script_text"):
            opts["script_text"] = str(form.get("script_text"))[:3000]
        anim = str(form.get("anim", "ai"))
        opts["anim"] = anim if anim in ("skill", "ai", "mix", "stick-figure", "zach-d-films", "graph", "map-route", "kurzgesagt",
                                        "minimalistic-graphics", "dan-koe", "breakdown", "low-poly", "minecraft", "roblox",
                                        "sims", "ps2", "vox", "anthropic", "blocky") else "ai"
        pp = str(form.get("pic_provider", ""))
        opts["pic_provider"] = ("monid" if pp == "monid" and await run(_monid_get, user) else
                                "pollinations" if pp == "pollinations" and await run(apikeys.get, "pollinations") else "website")
        opts["voice"] = "kokoro" if form.get("voice") == "kokoro" else "upload"
        if opts["voice"] == "kokoro":
            opts["script"] = str(form.get("script", ""))[:2500]
            kv = str(form.get("kvoice", "am_michael"))
            opts["kvoice"] = kv if kv in ("am_michael", "af_heart", "am_adam", "af_bella", "bf_emma", "bm_george") else "am_michael"
            if len(opts["script"].split()) < 5:
                return JSONResponse({"ok": False, "message": "Write the script for the free AI voice (English)."})
        sk_name = getattr(sk, "filename", "") if sk is not None else ""
        sid = parse_int(form.get("skill_id")) or 0
        if sid:                                            # picked from "My skills": no upload needed
            row = await run(memskills.get, user, sid)
            if row is None:
                return JSONResponse({"ok": False, "message": "That saved skill is gone. Pick another one."})
            skill_txt, opts["skill_name"] = row.text, row.name
        elif len(skill_txt.strip()) >= 20:                 # new upload / paste: keep it in their library
            nid = await run(memskills.save, user, skill_txt, sk_name or "")
            row = await run(memskills.get, user, nid) if nid else None
            opts["skill_name"] = row.name if row else ""
        if len(skill_txt.strip()) < 20 and opts["anim"] in ("ai", "skill"):
            return JSONResponse({"ok": False, "message": "Pick or add your skill first."})
        opts["skill"] = skill_txt
    if is_ex:
        opts = {"style": "explainer", "anim": "stickman" if form.get("look") == "stickman" else "doodle",
                "aspect": str(form.get("aspect")) if form.get("aspect") in ("9:16", "16:9", "1:1") else "9:16",
                "quality": opts["quality"], "captions": form.get("captions") == "1", "music": form.get("music") == "1",
                "topic": str(form.get("topic", ""))[:2000], "script_text": str(form.get("script_text", ""))[:6000], "lang": opts["lang"], "ai": opts["ai"], "voice": "upload"}
    if is_mega:
        opts = {"style": "megaeditzz", "brief": str(form.get("brief", ""))[:3000],
                "variations": max(0, min(30, parse_int(form.get("variations")) or 0))}
    ref = form.get("ref")
    has_ref = is_mega and ref is not None and hasattr(ref, "file") and getattr(ref, "filename", "")
    opts["has_ref"] = bool(has_ref)
    link = str(form.get("link", "")).strip()
    up = form.get("video")
    has_file = up is not None and hasattr(up, "file") and getattr(up, "filename", "")
    piece_path = _up_path(user, str(form.get("upload_id", "")))      # a big file sent in pieces first
    if piece_path and os.path.exists(piece_path):
        has_file = True
    else:
        piece_path = ""
    fname = (str(form.get("upload_name", ""))[:200] or "video.mp4") if piece_path else (up.filename if has_file else "")
    if link and not has_file:
        _host = urllib.parse.urlparse(link if "://" in link else "https://" + link).netloc.lower()
        if any(w in _host for w in ("pornhub", "xvideos", "xnxx", "xhamster", "redtube", "youporn", "spankbang", "onlyfans",
                                    "fansly", "chaturbate", "brazzers", "eporner", "tnaflix", "porntrex", "hqporner",
                                    "motherless", "rule34", "hentai", "stripchat", "bongacams", "camsoda", "myfreecams",
                                    "livejasmin", "porn", "xxx", "javhd")):
            return JSONResponse({"ok": False, "message": "Adult sites are not allowed."})
    if is_ex and not has_file:
        return JSONResponse({"ok": False, "message": "The voice didn't come through. Try again."})
    if opts.get("style") == "skillvideo" and not has_file and opts.get("voice") != "kokoro":
        return JSONResponse({"ok": False, "message": "Upload your voice-over (max 1:30)."})
    if opts.get("voice") == "kokoro":
        has_file, link = False, "script:"
    if not has_file and link != "script:":
        _m = re.search(r"https?://[^\s<>\"']+", link)  # link + notes pasted together
        if _m:
            link = _m.group(0).rstrip(").,;!?]")  # query (rlkey/st) preserved whole
    if not has_file and not re.match(r"^(https?://\S+|script:)$", link):
        return JSONResponse({"ok": False, "message": "Upload a video or paste a YouTube / TikTok link."})
    if not has_file and "dropbox.com" in link.lower() and "/scl/fo/" in link.lower():
        _q = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
        _path = urllib.parse.urlparse(link).path.lower()
        if not _q.get("rlkey") and not _path.endswith((".mp4", ".mov", ".webm", ".mkv", ".m4v")):
            # Address-bar copies drop rlkey; fail now, before credits/job.
            return JSONResponse({"ok": False, "message": "That Dropbox folder link is incomplete. "
                                 "Copy the full Share link (including ?rlkey=...) or paste one video file link."})
    if user != await run(_owner_member):
        lim = int(await run(db.get_setting, "video_per_member", "1") or 1)
        if await run(autoclipper.active_count, user) >= lim:
            return JSONResponse({"ok": False, "message": f"You already have {lim} video{'s' if lim > 1 else ''} being made. "
                                 "Wait for it to finish, then make the next one."})
    cpool = {"megaeditzz": "lf", "explainer": "ex"}.get(opts.get("style"), "sv")
    if opts.get("style") in ("skillvideo", "megaeditzz", "explainer"):
        okc, st = await run(credits.spend, user, cpool)
        if not okc:
            h = st["reset_in"] // 3600
            m = (st["reset_in"] % 3600) // 60
            return JSONResponse({"ok": False, "message": f"Not enough credits: you have {st['left']}, a video needs {st['cost']}."
                                 + (f" Your daily credits come back in {h}h {m}m." if st["reset_in"] else "")
                                 + " Message the owner to buy more credits."})
        opts["credits"] = st["cost"]
        opts["credits_pool"] = cpool
    try:
        jid = await run(autoclipper.create_job, user, uid, "upload" if has_file else ("script" if link == "script:" else "link"),
                        "" if has_file else link[:1000], fname, opts)
    except Exception as e:  # noqa: BLE001
        if opts.get("credits"):
            await run(credits.refund, user, opts.get("credits_pool", "sv"))
        return JSONResponse({"ok": False, "message": f"The clip database isn't reachable ({type(e).__name__}). Try again later."})
    if piece_path:
        os.replace(piece_path, autoclipper.src_path(jid))
    elif has_file:
        written = 0
        with open(autoclipper.src_path(jid), "wb") as f:
            up.file.seek(0)
            while True:
                chunk = await run(up.file.read, 8 * 1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > autoclipper.MAX_UPLOAD:
                    break
                f.write(chunk)
        if written > autoclipper.MAX_UPLOAD:
            await run(autoclipper.drop_src, jid)
            await run(autoclipper.set_status, jid, status="failed", message="That video is over 10 GB.")
            if opts.get("credits"):
                await run(credits.refund, user, opts.get("credits_pool", "sv"))
            return JSONResponse({"ok": False, "message": "That video is too big. Use a video under 10 GB."})
    if has_ref:
        written = 0
        with open(autoclipper.src_path(jid + "_ref"), "wb") as f:
            ref.file.seek(0)
            while written <= 300 * 1024 * 1024:
                chunk = await run(ref.file.read, 8 * 1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                f.write(chunk)
    known = 0
    if opts.get("style") not in ("skillvideo", "megaeditzz", "explainer"):      # clipped before? then other moments this time
        try:
            key = await run_slow(autoclipper.file_key, autoclipper.src_path(jid)) if has_file else autoclipper.link_key(link)
            avoid = await run(autoclipper.avoid_for, user, key)
            await run(autoclipper._set_opt, jid, "srckey", key)
            if avoid:
                await run(autoclipper._set_opt, jid, "avoid", avoid)
            known = len(avoid)
        except Exception as e:  # noqa: BLE001
            log.warning("clip memory: %s", str(e)[:200])
    started, why = await run(autoclipper.start_worker, jid)
    if not started:
        await run(autoclipper.set_status, jid, status="failed", message="The clip server didn't start: " + why)
        if opts.get("credits"):
            await run(credits.refund, user, opts.get("credits_pool", "sv"))
        return JSONResponse({"ok": False, "message": "The clip server didn't start. Tell the owner (" + why + ")."})
    await _gen_log("auto-clip", user, "github", fname if has_file else link[:80], True, "started")
    def _startlog():
        L = autoclipper.log_line
        L(jid, "==> Job created: " + {"skillvideo": "Skill video", "megaeditzz": "Long Form", "explainer": "Explainer video"}.get(opts.get("style"), "Auto clip"))
        if opts.get("style") == "megaeditzz":
            L(jid, "==> Effects from: " + ("your reference video + notes" if opts.get("has_ref") else "your notes")
              + f" · variations: {opts.get('variations') or 'auto'} · max 3 min")
        if is_ex:
            L(jid, f"==> Style: {opts['anim'].title()} · {opts['aspect']} · max 3 min")
        elif opts.get("anim"):
            L(jid, f"==> Style: {opts.get('anim')} · voice: {opts.get('voice', 'upload')} · length: auto (follows the voice, max 1:30)")
        if known:
            L(jid, f"==> You already have {known} clip{'s' * (known != 1)} from this video. The AI picks other moments.")
        if opts.get("credits"):
            L(jid, f"==> Credits: -{opts['credits']} · {credits.status(user, opts.get('credits_pool', 'sv'))['left']} left")
        L(jid, "==> Waking up the clip server…")
    await run(_startlog)
    left = (await run(credits.status, user, opts.get("credits_pool", "sv")))["left"] if opts.get("credits") else None
    return JSONResponse({"ok": True, "job": jid, "credits_left": left, "credits_cost": opts.get("credits"), "known": known})


async def member_autoclip_job_action(request):
    """Stop / retry / delete one of the member's own clip jobs."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Please log in again."}, status_code=401)
    form = await request.form()
    if str(form.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Refresh the page and try again."}, status_code=403)
    user = request.session.get("member", "")
    jid, what = request.path_params["jid"][:32], request.path_params["what"]
    j = await run(autoclipper.get, jid)
    if j is None or j.username != user:
        return JSONResponse({"ok": False, "message": "That video isn't yours or is gone."}, status_code=404)
    running = j.status not in ("done", "failed")
    if what == "stop":
        if not running:
            return JSONResponse({"ok": False, "message": "This video already finished."})
        await run_slow(autoclipper.cancel_worker, jid)
        msg = "Stopped by you." + (" Your credits were given back." if '"credits"' in (j.options or "") else "")
        await run(autoclipper.set_status, jid, status="failed", message=msg)
        j.status = "failed"
        await run(_refund_credits, j)
        return JSONResponse({"ok": True, "message": msg})
    if what == "retry":
        if running:
            return JSONResponse({"ok": False, "message": "Stop it first, then retry."})
        try:
            o = json.loads(j.options or "{}")
        except ValueError:
            o = {}
        if o.get("credits"):
            okc, st = await run(credits.spend, user, o.get("credits_pool", "sv"))
            if not okc:
                return JSONResponse({"ok": False, "message": f"Not enough credits: you have {st['left']}, a video needs {st['cost']}."})
            await run(db.set_setting, f"cr_ref:{jid}", "")          # a failed retry gives credits back again
        if j.status == "done" and o.get("style", "normal") not in ("skillvideo", "megaeditzz", "explainer"):       # it has clips already: other moments now
            key = o.get("srckey") or (autoclipper.link_key(j.source_url) if j.source_type == "link" else "")
            await run(autoclipper._set_opt, jid, "avoid", await run(autoclipper.avoid_for, user, key))
        await run(autoclipper.log_line, jid, "==> Retry: starting again from the beginning" + (f" (credits -{o.get('credits')})" if o.get("credits") else ""))
        await run(autoclipper.set_status, jid, status="queued", progress=0, message="Starting again from the beginning…", clips="[]")
        started, why = await run_slow(autoclipper.start_worker, jid)
        if not started:
            await run(autoclipper.set_status, jid, status="failed", message="The clip server didn't start: " + why)
            j.status = "failed"
            await run(_refund_credits, j)
            return JSONResponse({"ok": False, "message": "The clip server didn't start: " + why})
        return JSONResponse({"ok": True, "message": "Started again." + (" ⚡ -" + str(o.get("credits")) + " credits." if o.get("credits") else "")})
    if what == "delete":
        if running:
            await run_slow(autoclipper.cancel_worker, jid)
            j.status = "failed"
            await run(_refund_credits, j)
        await run(autoclipper.delete_job, jid)
        return JSONResponse({"ok": True, "message": "Deleted."})
    return JSONResponse({"ok": False, "message": "Unknown action."}, status_code=400)


async def member_skills_api(request):
    """Member's saved skills: list / delete / rename (their own only)."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "skills": []}, status_code=401)
    user = request.session.get("member", "")
    what = request.path_params.get("what", "list")
    if request.method == "POST":
        form = await request.form()
        if str(form.get("csrf", "")) != request.session.get("csrf"):
            return JSONResponse({"ok": False, "message": "Refresh the page and try again."}, status_code=403)
        sid = parse_int(form.get("id")) or 0
        if what == "delete":
            await run(memskills.delete, user, sid)
        elif what == "rename":
            await run(memskills.rename, user, sid, str(form.get("name", "")))
        elif what == "save":
            txt, fname = str(form.get("text", "")), str(form.get("name", ""))
            up = form.get("file")
            if up is not None and hasattr(up, "file") and getattr(up, "filename", ""):
                txt, fname = _skill_text_from(await run(up.file.read, 2 * 1024 * 1024)) or txt, up.filename
            elif str(form.get("url", "")).strip():
                ok2, got = await run_slow(_fetch_skill_url, str(form.get("url")).strip())
                if not ok2:
                    return JSONResponse({"ok": False, "message": got})
                txt, fname = got, str(form.get("url")).strip().rstrip("/").rsplit("/", 1)[-1]
            if len(txt.strip()) < 20:
                return JSONResponse({"ok": False, "message": "That skill is empty. Upload a .skill / .md file or paste more text."})
            try:
                review = await asyncio.wait_for(run_slow(chatbox.skill_review, txt), 45)
            except Exception:  # noqa: BLE001
                review = {}
            if review and not review.get("is_skill", True):
                return JSONResponse({"ok": False, "not_skill": True, "review": review,
                                     "message": "This file isn't a video skill. " + (review.get("summary") or "Upload a real skill (.skill / SKILL.md).")})
            nid = await run(memskills.save, user, txt, fname)
            return JSONResponse({"ok": True, "id": nid, "review": review, "skills": await run(memskills.listing, user)})
        elif what == "chat":
            row = await run(memskills.get, user, sid)
            if row is None:
                return JSONResponse({"ok": False, "message": "Pick a skill first."})
            try:
                hist = json.loads(str(form.get("hist", "[]")))[-24:]
            except ValueError:
                hist = []
            hist = [{"role": "ai" if h.get("role") == "ai" else "user", "text": str(h.get("text", ""))[:4000]} for h in hist if isinstance(h, dict)]
            try:
                reply, brief = await run_slow(chatbox.skill_chat, row.text, hist, str(form.get("readme", ""))[:20000],
                                              str(form.get("model", ""))[:20])
            except Exception as e:  # noqa: BLE001
                log.warning("skill chat failed: %s", e)
                return JSONResponse({"ok": False, "message": "The AI is busy right now. Wait a few seconds and send again."})
            return JSONResponse({"ok": True, "reply": reply, "brief": brief})
    return JSONResponse({"ok": True, "skills": await run(memskills.listing, user)}, headers={"Cache-Control": "no-store"})


def _fetch_skill_url(url: str) -> tuple:
    """Download a skill from a public https link (GitHub page/raw, gist, any .md/.skill). Private networks are refused."""
    import ipaddress
    import socket
    import urllib.parse as up
    u = up.urlparse(url)
    if u.scheme != "https" or not u.hostname:
        return False, "Use an https link."
    import re as _re
    hostn = u.hostname.lower()
    if hostn in ("claude.ai", "www.claude.ai", "claude.site") or hostn.endswith(".claude.site") or hostn.endswith(".claude.ai"):
        return False, ("Claude links need your Claude login, so the website can't open them. In Claude, download the "
                       ".skill file (or copy its text) and use 📁 File or ✍️ Paste - or put it on GitHub / Google Drive.")
    if hostn == "github.com" and "/blob/" in u.path:                  # file page -> raw file
        url = "https://raw.githubusercontent.com" + u.path.replace("/blob/", "/", 1)
    elif hostn == "github.com" and "/tree/" in u.path:                 # a folder -> its SKILL.md
        url = "https://raw.githubusercontent.com" + u.path.replace("/tree/", "/", 1).rstrip("/") + "/SKILL.md"
    elif hostn == "github.com" and u.path.strip("/").count("/") == 1:  # a repo -> its SKILL.md
        url = f"https://raw.githubusercontent.com{u.path.rstrip('/')}/HEAD/SKILL.md"
    elif hostn == "gist.github.com":
        url = url.split("#")[0].rstrip("/") + "/raw"
    elif hostn in ("drive.google.com", "docs.google.com"):
        m = _re.search(r"/d/([A-Za-z0-9_-]{10,})", u.path) or _re.search(r"[?&]id=([A-Za-z0-9_-]{10,})", url)
        if not m:
            return False, "Use the Google Drive link of the FILE (not a folder), shared as 'Anyone with the link'."
        fid = m.group(1)
        if hostn == "docs.google.com" and "/document/" in u.path:      # Google Doc -> plain text
            url = f"https://docs.google.com/document/d/{fid}/export?format=txt"
        else:
            url = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
    host = up.urlparse(url).hostname
    try:
        for fam, *_r, addr in socket.getaddrinfo(host, 443):
            ip = ipaddress.ip_address(addr[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False, "That link can't be used."
    except OSError:
        return False, "That link doesn't open."
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "devinity-skills"})
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read(2 * 1024 * 1024 + 1)
    except Exception as e:  # noqa: BLE001
        return False, f"Couldn't download it ({type(e).__name__}). Use a public link."
    if len(raw) > 2 * 1024 * 1024:
        return False, "That file is too big (max 2 MB)."
    txt = _skill_text_from(raw)
    low = txt[:3000].lower()
    if "<html" in low or "<!doctype" in low:
        if "accounts.google.com" in low or "servicelogin" in low or "google drive" in low:
            return False, "That Google Drive file is private. Share it as 'Anyone with the link', then try again."
        import html as _h                                          # a normal web page: keep its readable text
        body = _re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", txt)
        body = _h.unescape(_re.sub(r"(?s)<[^>]+>", "\n", body))
        body = "\n".join(x.strip() for x in body.splitlines() if x.strip())
        if len(body) < 200:
            return False, "That page has no readable skill text. Use the raw / download link of the file."
        txt = body[:20000]
    return True, txt


def _skill_text_from(raw: bytes) -> str:
    """Text of a .skill / .zip (its SKILL.md and other .md/.txt files) or a plain .md / .txt file."""
    try:
        import io as _io
        import zipfile as _zf
        with _zf.ZipFile(_io.BytesIO(raw)) as z:
            names = [n for n in z.namelist() if n.lower().endswith("skill.md")] or \
                    [n for n in z.namelist() if n.lower().endswith((".md", ".txt"))]
            return "\n\n".join(z.read(n).decode("utf-8", "replace") for n in names[:5])[:20000]
    except Exception:  # noqa: BLE001
        return raw.decode("utf-8", "replace")[:20000]


async def member_autoclip_log(request):
    """The build log of one of the member's own jobs (no IPs)."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"lines": []}, status_code=401)
    jid = request.path_params["jid"][:32]
    j = await run(autoclipper.get, jid)
    if j is None or j.username != request.session.get("member", ""):
        return JSONResponse({"lines": []}, status_code=404)
    d = autoclipper.as_dict(j)
    lines = await run(autoclipper.read_log, jid, j)
    # Older clip servers don't write a log: record what the job says now, so the log still fills up.
    now_txt = (d["message"] or d["status"]) + (f" [{d['progress']}%]" if d["status"] not in ("done", "failed") else "")
    finished = any(x[2].startswith("==> RESULT") for x in lines)
    if d["message"] and not finished and (not lines or lines[-1][2] != now_txt) and not any(x[2] == now_txt for x in lines[-5:]):
        lvl = "ERROR" if d["status"] == "failed" else ("DONE" if d["status"] == "done" else "INFO")
        await run(autoclipper.log_line, jid, now_txt, lvl)
        lines = await run(autoclipper.read_log, jid, j)
    return JSONResponse({"lines": [[dt.datetime.fromtimestamp(t, TZ).strftime("%I:%M:%S %p"), lv, tx] for t, lv, tx in lines],
                         "status": d["status"], "progress": d["progress"], "source": d["source"]},
                        headers={"Cache-Control": "no-store"})


_SPEED_BLOB = os.urandom(2 * 1024 * 1024)


async def member_speedtest(request):
    """Tiny speed test for the member's own internet: GET downloads 2 MB, POST uploads up to 2 MB."""
    if not member_authed(request) or await _member_access(request.session.get("member", "")):
        return JSONResponse({"ok": False}, status_code=401)
    if request.method == "POST":
        n = 0
        async for chunk in request.stream():
            n += len(chunk)
            if n > 3 * 1024 * 1024:
                break
        return JSONResponse({"ok": True, "bytes": n}, headers={"Cache-Control": "no-store"})
    return Response(_SPEED_BLOB, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "Content-Encoding": "identity"})


# ---------- Auto clip: members pay per clip they keep ----------
def _own_folder(j) -> bool:
    """Auto clip jobs are saved in the folder the member chose on that page; every other tool keeps the Devinity folder."""
    try:
        st = json.loads(j.options or "{}").get("style", "normal")
    except ValueError:
        st = "normal"
    return st in ("", "normal", None)


def _paywalled(j) -> bool:
    """Auto clip jobs (not Skill video / Long Form / Auto edit) charge per clip; the owner never pays."""
    return _own_folder(j) and str(j.discord_id or "") not in {str(x) for x in OWNER_IDS}


def _clip_names(c: dict) -> list:
    return list(dict.fromkeys(x for x in [c.get("file")] + list(c.get("versions") or []) + [c.get("raw")] if x))


def _clip_bytes(c: dict, jid: str, name: str):
    """A clip's bytes: from the R2 bucket when it lives there, else from the website / GitHub copy."""
    url = (c.get("r2") or {}).get(name)
    if url:
        try:
            with urllib.request.urlopen(url, timeout=300) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            log.warning("r2 read %s: %s", name, e)
    return autoclipper.clip_file(jid, name)


def _public_clips(j, clips: list) -> list:
    """What the member's page may see: locked clips lose their direct links (R2 / Drive)."""
    if not _paywalled(j):
        return clips
    out = []
    for c in clips:
        c = dict(c)
        c["locked"] = not c.get("paid")
        if c["locked"]:
            c.pop("r2", None)
            c.pop("drive", None)
        out.append(c)
    return out


def _drive_title(j) -> str:
    """A readable folder name for one video: the file's name, not a long link."""
    t = (j.filename or "").strip() or (autoclipper.as_dict(j)["source"] or "").strip()
    if t.startswith(("http://", "https://")):
        u = urllib.parse.urlparse(t)
        last = urllib.parse.unquote(u.path.rstrip("/").rsplit("/", 1)[-1])
        if "youtube." in u.netloc or "youtu.be" in u.netloc:
            t = "YouTube " + (urllib.parse.parse_qs(u.query).get("v", [last])[0] or last)
        else:
            t = last or u.netloc
    t = re.sub(r"\.(mp4|mov|webm|mkv|m4v|avi)$", "", t, flags=re.I)
    t = re.sub(r"[\\/:*?\"<>|#]+", " ", t).strip()[:60] or "Devinity video"
    return f"{t} · {str(j.created_at)[:10]} · {j.id[:6]}"


def _clip_spot(j, n: int, title: str, tag: str = "") -> tuple:
    """(file name, folder for this video) of one clip in Google Drive. Clips that go straight into the member's folder ("" = no
    folder for this video) carry the video's name in front, so the clips of one video stay together."""
    name, video = f"{n + 1:02d} - {title[:60]}{tag}.mp4", _drive_title(j)
    if _own_folder(j):
        d = gdrive.status(j.username)
        if d.get("home") and d.get("flat"):
            return f"{video.rsplit(' · ', 2)[0][:40].strip()} - {name}".replace("/", "-"), ""
    return name.replace("/", "-"), video


def _drive_lost(user: str) -> None:
    """The folder the member chose for the clips stopped working: the clips are safe in the Devinity folder. Say so, once."""
    was = gdrive.lost_now(user)
    if was:
        notice_add(user, "⚠️ Choose your clips folder again", f"Your clips could not be saved in “{was}” (the folder was deleted, or the website can't "
                   "add files to it anymore). They are in the Devinity folder in your Drive. Open Auto clip to choose a folder again.",
                   about="gdlost", link=CLIP_SPOT, label="Choose a folder")


def _save_clip_to_drive(jid: str, idx: int) -> None:
    """One unlocked Auto clip → the member's Drive, in this video's own folder."""
    if f"{jid}:{idx}" in _GD_BUSY:                       # it is on its way already: never a second copy
        return
    _GD_BUSY.add(f"{jid}:{idx}")
    try:
        _save_clip_to_drive_now(jid, idx)
    finally:
        _GD_BUSY.discard(f"{jid}:{idx}")


def _save_clip_to_drive_now(jid: str, idx: int) -> None:
    j = autoclipper.get(jid)
    if j is None:
        return
    try:
        clips = json.loads(j.clips or "[]")
        c = clips[idx]
    except (ValueError, IndexError):
        return
    if c.get("drive"):                                   # saved a moment ago
        return
    saved = []
    try:
        for name in _clip_names(c):
            data = _clip_bytes(c, jid, name)
            if not data:
                continue
            tag = "" if name == c.get("file") else (" (no captions)" if name == c.get("raw") else f" ({name[:-4]})")
            fname, folder = _clip_spot(j, idx, c.get("title") or "clip", tag)
            f = _drive_upload(j.username, fname, data, folder_name=folder, own=_own_folder(j))
            saved.append({"name": name, "link": f["link"], "folder": f.get("folder", ""), "id": f.get("id", "")})
        j = autoclipper.get(jid)                     # re-read: another unlock may have changed the list
        clips = json.loads(j.clips or "[]")
        clips[idx]["drive"] = saved
        autoclipper.set_status(jid, clips=json.dumps(clips))
        if saved:
            autoclipper.log_line(jid, f"==> ✅ Clip {idx + 1} saved to Google Drive (folder: {gdrive.where(j.username, _own_folder(j))}{' / ' + folder if folder else ''})", "DONE")
            _drive_lost(j.username)
    except Exception as e:  # noqa: BLE001
        log.warning("drive clip save %s/%s failed: %s", jid, idx, e)
        autoclipper.log_line(jid, f"==> Google Drive save failed: {str(e)[:120]}. Link Google Drive again within 3 days to retry.", "ERROR")
        _drive_missed(j.username, f"job:{jid}:{idx}", "/watch/autoclip")


async def member_autoclip_unlock(request):
    """Member keeps one Auto clip: costs Auto clip credits once, then it downloads (and goes to Drive) freely."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"ok": False, "message": "Your session ended. Log in again."}, status_code=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if str(body.get("csrf", "")) != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "The page expired. Refresh and try again."}, status_code=403)
    user = request.session.get("member", "")
    jid = str(body.get("job", ""))[:32]
    try:
        idx = int(body.get("i"))
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "message": "Pick a clip."})
    j = await run(autoclipper.get, jid)
    if not j or j.username != user or j.status != "done":
        return JSONResponse({"ok": False, "message": "That video isn't ready."}, status_code=404)
    if not await run(gdrive.verified, user):          # before any credits are taken
        return JSONResponse({"ok": False, "need_drive": True, "message": DRIVE_FIRST + " No credits were used."})
    async with _unlock_lock(user):
        j = await run(autoclipper.get, jid)
        try:
            clips = json.loads(j.clips or "[]")
            c = clips[idx]
        except (ValueError, IndexError):
            return JSONResponse({"ok": False, "message": "That clip wasn't found."}, status_code=404)
        if _paywalled(j) and not c.get("paid"):
            okc, st = await run(credits.spend, user, "ac")
            if not okc:
                h, m = st["reset_in"] // 3600, (st["reset_in"] % 3600) // 60
                return JSONResponse({"ok": False, "left": st["left"], "message":
                                     f"Not enough Auto clip credits: you have {st['left']}, one clip costs {st['cost']}."
                                     + (f" They come back in {h}h {m}m." if st["reset_in"] else "") + " You can top up for more."})
            clips[idx]["paid"] = True
            await run(autoclipper.set_status, jid, clips=json.dumps(clips))
            await run(autoclipper.log_line, jid, f"==> 🔓 Clip {idx + 1} unlocked · -{st['cost']} credits · {st['left']} left")
    drive = (await run(gdrive.status, user))["linked"]
    if drive and not clips[idx].get("drive"):
        _bg(_save_clip_to_drive, jid, idx)
    st = await run(credits.status, user, "ac")
    return JSONResponse({"ok": True, "left": st["left"], "drive": drive,
                         "files": [f"/watch/autoclip/clip/{jid}/{n}?dl=1" for n in _clip_names(clips[idx])]})


_UNLOCKS: dict = {}


def _unlock_lock(user: str) -> asyncio.Lock:
    """One unlock at a time per member, so a double tap can't charge twice."""
    return _UNLOCKS.setdefault(user, asyncio.Lock())


async def member_autoclip_preview(request):
    """A short, small preview of a locked Auto clip (8 s, 360p), so members can choose before they pay."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return Response(status_code=401)
    jid = request.path_params["jid"]
    try:
        idx = int(request.path_params["i"])
    except ValueError:
        return Response(status_code=404)
    j = await run(autoclipper.get, jid)
    if not j or j.username != request.session.get("member", "") or j.status != "done":
        return Response(status_code=404)
    os.makedirs(os.path.join(autoclipper.CACHE_DIR, "prev"), exist_ok=True)
    out = os.path.join(autoclipper.CACHE_DIR, "prev", f"{os.path.basename(jid)}_{idx}.mp4")
    if not os.path.exists(out):
        def make():
            clips = json.loads(j.clips or "[]")
            c = clips[idx]
            data = _clip_bytes(c, jid, c.get("file"))
            if not data:
                return False
            src = out + ".src.mp4"
            with open(src, "wb") as f:
                f.write(data)
            try:
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-t", "8", "-vf", "scale=-2:360,fps=30",
                                "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-c:a", "aac", "-b:a", "64k",
                                "-movflags", "+faststart", out + ".tmp.mp4"], check=True, timeout=120)
                os.replace(out + ".tmp.mp4", out)
            finally:
                for x in (src, out + ".tmp.mp4"):
                    try:
                        os.remove(x)
                    except OSError:
                        pass
            return True
        try:
            if not await run_slow(make):
                return HTMLResponse("This clip expired (clips are kept for 3 days).", status_code=404)
        except Exception as e:  # noqa: BLE001
            log.warning("preview %s/%s: %s", jid, idx, e)
            return HTMLResponse("Preview isn't available right now.", status_code=503)
    with open(out, "rb") as f:
        data = f.read()
    return Response(data, media_type="video/mp4", headers={"Cache-Control": "private, max-age=3600"})


async def member_autoclip_jobs(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"jobs": []}, status_code=401)
    try:
        rows = await run(autoclipper.jobs_of, request.session.get("member", ""), 100)
    except Exception as e:  # noqa: BLE001
        log.warning("autoclip jobs failed: %s", e)
        return JSONResponse({"jobs": [], "error": "database"}, status_code=503)
    kind = request.query_params.get("kind", "clip")
    if kind != "all":
        rows = [j for j in rows if _job_kind(j) == kind]
    out = []
    for j in rows:
        d = autoclipper.as_dict(j)
        if d["status"] == "failed" and j.status != "failed":     # the clip server went quiet: close it for good
            msg = "The clip server stopped answering, so this video was stopped." + \
                (" Your credits were given back." if '"credits"' in (j.options or "") else "")
            await run(autoclipper.set_status, j.id, status="failed", message=msg)
            j.status, j.message = "failed", msg
            await run(_refund_credits, j)
            await run(notice_add, j.username, "⚠️ Video stopped", msg)
            d["message"] = msg
        d["clips"] = _public_clips(j, d["clips"])
        d["paywall"] = _paywalled(j)
        out.append(d)
    return JSONResponse({"jobs": out}, headers={"Cache-Control": "no-store"})


def _clip_from_drive(j, name: str):
    """A finished video lives in the member's Google Drive: fetch it (kept on disk for a while so watching is quick)."""
    try:
        fid = ""
        for c in json.loads(j.clips or "[]"):
            for d in c.get("drive") or []:
                if d.get("name") == name:
                    m = re.search(r"/d/([\w-]{10,})", d.get("link", "")) or re.search(r"[?&]id=([\w-]{10,})", d.get("link", ""))
                    fid = d.get("id") or (m.group(1) if m else "")
        if not fid:
            return None
        cdir = os.path.join(autoclipper.CACHE_DIR, "drive")
        os.makedirs(cdir, exist_ok=True)
        path = os.path.join(cdir, f"{os.path.basename(j.id)}_{os.path.basename(name)}")
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < 3 * 3600:
            with open(path, "rb") as f:
                return f.read()
        for old in os.listdir(cdir):               # keep this cache small
            op = os.path.join(cdir, old)
            if time.time() - os.path.getmtime(op) > 3 * 3600:
                os.remove(op)
        data = gdrive.download(j.username, fid)
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        os.replace(path + ".tmp", path)
        return data
    except Exception as e:  # noqa: BLE001
        log.warning("drive read-back %s/%s: %s", getattr(j, "id", "?"), name, str(e)[:200])
        return None


async def member_autoclip_clip(request):
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return redirect("/members/login")
    jid, name = request.path_params["jid"], request.path_params["name"]
    if not re.match(r"^(clip_\d{2}(_raw|_v\d)?|skill_video)\.mp4$", name):
        return Response("Not found", status_code=404)
    j = await run(autoclipper.get, jid)
    if not j or j.username != request.session.get("member", "") or j.status != "done":
        return Response("Not found", status_code=404)
    if _paywalled(j):
        try:
            cl = json.loads(j.clips or "[]")
        except ValueError:
            cl = []
        mine = next((c for c in cl if name in _clip_names(c)), None)
        if mine is None or not mine.get("paid"):
            return HTMLResponse("Unlock this clip first (it uses Auto clip credits), then download it.", status_code=402)
    if request.query_params.get("dl") and not (await run(gdrive.status, j.username))["linked"]:
        return redirect("/watch/drive/start?next=/watch/autoclip")       # Google Drive is required to take a video
    try:                                           # kept in the R2 bucket: send the member there
        r2 = next((c.get("r2", {}).get(name) for c in json.loads(j.clips or "[]") if (c.get("r2") or {}).get(name)), "")
    except ValueError:
        r2 = ""
    if r2:
        return RedirectResponse(r2, status_code=302)
    try:
        data = await run(autoclipper.clip_file, jid, name)
    except Exception as e:  # noqa: BLE001
        log.warning("clip download failed: %s", e)
        data = None
    if not data:                                   # the website's copy was dropped after it went to Drive: read it back
        data = await run_slow(_clip_from_drive, j, name)
    if not data:
        return HTMLResponse("This clip expired (clips are kept for 3 days) or isn't ready. Make it again.", status_code=404)
    dl = "attachment" if request.query_params.get("dl") else "inline"
    return Response(data, media_type="video/mp4", headers={"Content-Disposition": f'{dl}; filename="{jid}-{name}"',
                                                            "Cache-Control": "private, max-age=3600"})


def _mask_url(u: str) -> str:
    """postgresql://user:secret@host/db -> postgresql://user:••••@host/db (safe to show)."""
    return re.sub(r"(://[^:/@]+:)[^@]*@", r"\1••••@", u or "")[:120]


def _job_kind(j) -> str:
    try:
        st = json.loads(j.options or "{}").get("style", "normal")
    except ValueError:
        st = "normal"
    return {"skillvideo": "skill", "megaeditzz": "mega", "explainer": "explainer"}.get(st) or ("edit" if st != "normal" else "clip")


async def member_autoclip_feed(request):
    """Live log of everyone's clip jobs (all members), newest first. Owner jobs are hidden like the other logs."""
    ok, _new = await _watch_device_ok(request)
    if not ok:
        return JSONResponse({"items": []}, status_code=401)
    try:
        rows = await run(autoclipper.recent, 60)
    except Exception:  # noqa: BLE001
        return JSONResponse({"items": [], "error": "database"}, status_code=503)
    owners = {str(x) for x in OWNER_IDS}
    me = request.session.get("member", "")
    items = []
    kind = request.query_params.get("kind", "clip")
    for j in rows:
        if _job_kind(j) != kind:
            continue
        if j.discord_id in owners and j.username != me:
            continue
        d = autoclipper.as_dict(j)
        items.append({"user": j.username, "me": j.username == me, "when": d["created"], "status": d["status"],
                      "progress": d["progress"], "message": d["message"], "source": (d["source"] or "")[:90],
                      "clips": [{"title": c.get("title", ""), "score": c.get("score", 0)} for c in d["clips"]][:30]})
    return JSONResponse({"items": items}, headers={"Cache-Control": "no-store"})


async def clipper_admin_page(request):
    if not authed(request):
        return redirect("/login")
    rows = []
    try:
        rows = [autoclipper.as_dict(j) | {"user": j.username} for j in await run(autoclipper.recent)]
    except Exception:  # noqa: BLE001
        pass
    rdy, why = await run(autoclipper.ready)
    return templates.TemplateResponse(request=request, name="clipper_admin.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None), "ready": rdy, "why": why,
        "has_neon": bool(await run(autoclipper.neon_url)),
        "neon_hint": _mask_url(await run(autoclipper.neon_url)),
        "token_hint": (lambda t: (t[:11] + "…" + t[-4:]) if t else "")(await run(autoclipper.gh_token)), "neon_env": bool(os.getenv("NEON_DATABASE_URL")),
        "has_token": bool(await run(autoclipper.gh_token)), "repo": await run(autoclipper.gh_repo),
        "secret": await run(autoclipper.secret), "site_url": gateway.PUBLIC_URL or _site_url(request), "rows": rows,
        "test": request.session.pop("clip_test", None),
        "tk_keys": await run(toolkeys.all_keys, "ac"), "tk_required": await run(toolkeys.required, "ac"),
        "tk_new": request.session.pop("tk_new", None), "tk_summary": await run(toolkeys.summary)})


async def clipper_admin_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    if form.get("action") == "test":
        n = await run(autoclipper.test_neon) if await run(autoclipper.neon_url) else (False, "not set")
        g = await run(autoclipper.test_github) if await run(autoclipper.gh_token) else (False, "not set")
        request.session["clip_test"] = {"neon": n, "github": g}
        return redirect("/clipper-admin")
    if form.get("action") == "new_secret":
        await run(db.set_setting, "clip_secret", "")
        await run(autoclipper.secret)
        flash(request, "New worker secret made. Put it in GitHub (CLIPPER_SECRET) again.")
        return redirect("/clipper-admin")
    neon = str(form.get("neon_url", "")).strip()
    if neon:
        if not neon.startswith(("postgres://", "postgresql://")):
            flash(request, "The Neon URL should start with postgresql://")
            return redirect("/clipper-admin")
        err = await run(databases.add, "Neon (Auto clipper)", "neon", neon, "", "clips")
        if err and "already" not in err:
            flash(request, err)
            return redirect("/clipper-admin")
    tok = str(form.get("gh_token", "")).strip()
    if tok:
        await run(db.set_setting, "clip_gh_token", tok)
    repo = str(form.get("repo", "")).strip()
    if re.match(r"^[\w.-]+/[\w.-]+$", repo):
        await run(db.set_setting, "clip_gh_repo", repo)
    n = await run(autoclipper.test_neon) if await run(autoclipper.neon_url) else (False, "not set")
    g = await run(autoclipper.test_github) if await run(autoclipper.gh_token) else (False, "not set")
    request.session["clip_test"] = {"neon": n, "github": g}
    flash(request, "✅ Saved. Connection test results are below.")
    return redirect("/clipper-admin")


# ---------- Databases page ----------
async def databases_page(request):
    if not authed(request):
        return redirect("/login")
    fresh = request.query_params.get("refresh") == "1"
    rows = []
    main = await run(databases.main_db)
    rows.append({**main, "s": await run(databases.status, main, fresh), "main": True})
    for e in await run(databases.entries):
        rows.append({**e, "s": await run(databases.status, e, fresh), "main": False})
    for r in rows:
        r["safe_url"] = _mask_url(r["url"]) if r["url"].startswith("postgres") else r["url"][:60]
    active = await run(databases.active_clip_url)
    return templates.TemplateResponse(request=request, name="databases.html", context={
        "csrf": csrf_token(request), "flash": request.session.pop("flash", None), "rows": rows, "active": active,
        "providers": databases.PROVIDERS, "recommended": databases.RECOMMENDED, "uses": databases.USES,
        "use_info": databases.USE_INFO})


async def databases_import(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    err = await run(dbimport.start, str(form.get("old_url", "")))
    flash(request, err or "Import started. Watch the progress below.")
    return redirect("/databases#import")


async def databases_import_status(request):
    if not authed(request):
        return JSONResponse({}, status_code=401)
    st = dict(dbimport.STATE)
    return JSONResponse({"running": st["running"], "done": st["done"], "error": st["error"],
                         "copied": st["copied"], "log": st["log"][-60:]}, headers={"Cache-Control": "no-store"})


async def databases_save(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    act = form.get("action", "")
    if act == "add":
        err = await run(databases.add, str(form.get("name", "")), str(form.get("provider", "other")),
                        str(form.get("url", "")), str(form.get("limit_mb", "")), str(form.get("use", "clips")))
        if not err and str(form.get("use", "")) in ("logs", "analytics", "backup"):
            databases.sync_archives_async()
            flash(request, "✅ Database added - copying the " + str(form.get("use")) + " tables into it now (then every 10 minutes).")
        elif not err and str(form.get("use", "")) == "files":
            flash(request, "✅ File storage database added. New Files/SFX uploads will be stored in it when no R2/S3 bucket is set, so they survive redeploys.")
        elif not err and str(form.get("use", "")) == "website":
            databases.sync_website_async()
            flash(request, "✅ Website backup added - copying the website data into it now. Also set DATABASE_URL_FALLBACK to this same link on Render + VPS so the site auto-switches if the main database goes down.")
        else:
            flash(request, err or "✅ Database added and connected.")
    elif act == "remove":
        await run(databases.remove, str(form.get("id", "")))
        flash(request, "Database removed from the list (nothing inside it was deleted).")
    elif act == "edit":
        did = str(form.get("id", ""))
        lim = str(form.get("limit_mb", "")).strip()
        if did == "main":
            if lim.isdigit():
                await run(db.set_setting, "main_db_limit_mb", lim)
        else:
            await run(databases.update, did, limit_mb=int(lim) if lim.isdigit() else None,
                      use=str(form.get("use")) if form.get("use") in databases.USES else None,
                      name=str(form.get("name", "")).strip()[:60] or None)
        if str(form.get("use", "")) in ("logs", "analytics", "backup"):
            databases.sync_archives_async()
            flash(request, "Saved. Copying the " + str(form.get("use")) + " tables into it now (then every 10 minutes).")
        elif str(form.get("use", "")) == "files":
            flash(request, "Saved. New Files/SFX uploads will be stored in this database when no R2/S3 bucket is set.")
        elif str(form.get("use", "")) == "website":
            databases.sync_website_async()
            flash(request, "Saved. Website backup syncing now - set DATABASE_URL_FALLBACK to this link on Render + VPS for auto-switch.")
        else:
            flash(request, "Saved.")
    return redirect("/databases?refresh=1")


_SKILL_JOBS: dict = {}


async def member_skill_job(request):
    j = _SKILL_JOBS.get(request.path_params.get("jid", ""))
    if not j or j["user"] != request.session.get("member", ""):
        return JSONResponse({"state": "done", "res": {"ok": False, "message": "That job was lost (the server restarted). Try again."}})
    if j["state"] == "working" and time.time() - j["at"] > 900:
        return JSONResponse({"state": "done", "res": {"ok": False, "message": "Gemini took too long. Try a shorter video."}})
    return JSONResponse({"state": j["state"], "res": j["res"]}, headers={"Cache-Control": "no-store"})


def _device_hash(request) -> str:
    tok = request.cookies.get(_DEV_COOKIE, "")
    return hashlib.sha256(tok.encode()).hexdigest() if 20 <= len(tok) <= 100 else ""


_BANNED_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Banned</title></head>
<body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#000;color:#f2f5fc;font:15px/1.6 system-ui,-apple-system,Segoe UI,Roboto,sans-serif">
<div style="max-width:440px;padding:28px;text-align:center">
<div style="font-size:46px">🚫</div>
<h1 style="font-size:22px;margin:10px 0">This device is banned</h1>
<p style="color:#97a3ba">Your phone / network was banned for trying to get around the one-account rule.
You can't use this website with any account from here.</p>
<p style="color:#5d6880;font-size:13px">Only the owner can lift this ban.</p>
</div></body></html>"""


def _banned_page(reason: str = "") -> str:
    """The black 'device banned' page; a tag ban says which tag."""
    import html as _h
    tag = reason[len("Tag ban: wears server tag "):] if reason.startswith("Tag ban: wears server tag ") else \
        (reason[len("Tag ban: "):] if reason.startswith("Tag ban: ") else "")
    t = _h.escape(tag[:12])
    if tag:
        why = f'You are banned because of your server tag <b style="background:#ff2d4d22;color:#ff8a99;padding:2px 9px;border-radius:7px">{t}</b>'
        more = "That tag isn't allowed here. This device and network can't use this website with any account."
    elif "Banned Discord account" in reason:
        why = "You are banned because this Discord account is <b style=\"color:#ff8a99\">banned</b>"
        more = "Coming back with a new account, device or WiFi doesn't work. This device and network are now banned too."
    elif "already belongs" in reason or "second account" in reason or "one-account" in reason or "Bypass" in reason or "bypass" in reason:
        why = "You are banned for <b style=\"color:#ff8a99\">using more than one account</b>"
        more = "One person, one account. This device and network can't use this website with any account."
    else:
        why = "This device is <b style=\"color:#ff8a99\">banned</b>"
        more = "This device and network can't use this website with any account."
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Banned</title>
<style>@keyframes p{{0%,100%{{transform:scale(1)}}50%{{transform:scale(1.08)}}}}@keyframes g{{0%,100%{{box-shadow:0 0 0 0 #ff2d4d00}}50%{{box-shadow:0 0 40px 4px #ff2d4d55}}}}</style></head>
<body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#000;color:#f2f5fc;font:15px/1.6 system-ui,-apple-system,Segoe UI,Roboto,sans-serif">
<div style="max-width:460px;padding:30px;text-align:center;border:1px solid #ff2d4d55;border-radius:18px;background:#0b0607;animation:g 2s ease-in-out infinite">
<div style="font-size:52px;animation:p 1.6s ease-in-out infinite">🚫</div>
<h1 style="font-size:23px;margin:10px 0 6px;color:#ff4d66">HARDWARE DEVICE IS BANNED</h1>
<p style="margin:0 0 14px;font-size:16px">{why}</p>
<p style="color:#97a3ba;margin:0">{more}</p>
<p style="color:#5d6880;font-size:13px;margin-top:14px">Only the owner can lift this ban.</p>
</div></body></html>"""


async def _ban_bypass(request, username: str, uid: int, reason: str, tag: str = ""):
    """Ban this device and network, tell the owner and the people involved, show the banned page."""
    if uid and uid in await run(gateway.owner_ids):
        # The owner can never hardware-ban himself by testing sign-up / linking.
        flash(request, "Owner account: no ban applied.")
        return redirect("/gateway")
    dev, ip = _device_hash(request), _client_ip(request)
    platform, browser, device, ua = _login_device_details(request)
    label = f"{device} · {platform} · {browser}"
    await run(gateway.ban_device, dev, ip, username, uid, label, reason)
    await run(gateway.hw_record, _hwid(request), username, ip, True, reason)
    await run(db.add_device_log, platform, browser, device, "device_banned", f"Device/network banned: {reason}"[:300],
              request.url.path, ua, ip)
    request.session.pop("member", None)
    targets = set(await run(gateway.discord_ids_on, dev, ip))
    if uid:
        targets.add(uid)
    if await run(bridge.ready):
        for t in targets:
            if t not in OWNER_IDS:
                _bg(bridge.kick, t, "Hardware ban: " + reason[:300])      # out of the Discord server too
                await run(namehist.log_kick, t, username if t == uid else "", "hardware", reason[:200])
        for t in targets:
            _bg(bridge.dm, t, "🚫 You are banned from the website",
                ("🚫 **HARDWARE BANNED**\n" + (f"You are banned because of your server tag **{tag}**." if tag else
                 "This Discord account is banned. Coming back with a new account doesn't work." if "Banned Discord account" in reason else
                 "You tried to make or use a second account."))
                + (f"\n📱 **Device:** {label}" if label else "")
                + "\nThis device and network can't use the website. Only the owner can lift this ban.")
        _bg(bridge.log_line, "hopin", f"🚫 **HARDWARE BANNED** · **{username}**\n📱 Device: {label}\n{reason}", 0xFF4D4D)
    return HTMLResponse(_banned_page(reason), status_code=403)


class DeviceBanGate(BaseHTTPMiddleware):
    """A banned device or network sees only the banned page on the whole website (any account)."""
    OPEN = ("/static/", "/health", "/bridge/", "/a/", "/login", "/gateway-admin", "/dashboard")

    async def dispatch(self, request, call_next):
        path = request.url.path
        if path.startswith(self.OPEN) or path == "/" and authed(request) or authed(request):
            return await call_next(request)
        _why = await run(gateway.device_ban_reason, _device_hash(request), _client_ip(request))
        if not _why and _hwid(request):            # same hardware as a banned device (incognito, other browser…)
            _why = await run(gateway.hw_ban_reason, _hwid(request), _client_ip(request))
        if _why:
            if path.startswith(("/watch/api", "/api/")):
                return JSONResponse({"ok": False, "error": "banned"}, status_code=403)
            return HTMLResponse(_banned_page(_why), status_code=403)
        return await call_next(request)


async def gateway_admin_switch(request):
    """One tap: open/close account creation, or put one member feature in/out of maintenance."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    what = str(form.get("what", ""))
    if what == "signup":
        closed = db.get_setting("signup_closed", "0") != "1"
        await run(db.set_setting, "signup_closed", "1" if closed else "0")
        flash(request, "Account creation is now CLOSED. New people see: contact the admin." if closed else "Account creation is open again.")
    elif what == "posters":
        on = not await run(_poster_open)
        await run(lambda: _poster_ask("switch_open", on))
        flash(request, "🎬 Poster applications are ENABLED." if on else "🎬 Poster applications are DISABLED. New people see that they are closed.")
    elif what == "videoai":
        on = db.get_setting("vgen_on", "1") != "1"
        await run(db.set_setting, "vgen_on", "1" if on else "0")
        _FSW["vgen_at"] = 0
        flash(request, "🎥 Video AI is now ENABLED for members." if on else "🎥 Video AI is now DISABLED (hidden from the menu).")
    elif what == "shield":
        on = db.get_setting("shield_force", "0") != "1"
        await run(db.set_setting, "shield_force", "1" if on else "0")
        flash(request, "🛡 Shield is at MAX: every new visitor gets a 1-second browser check. It takes up to a minute to start." if on
              else "🛡 Shield is back to automatic: it goes to MAX by itself during an attack.")
    elif what == "imageai":
        on = db.get_setting("istudio_on", "1") != "1"
        await run(db.set_setting, "istudio_on", "1" if on else "0")
        _FSW["igen_at"] = 0
        flash(request, "🖼 Image AI is now ENABLED for members." if on else "🖼 Image AI is now DISABLED (hidden from the menu).")
    elif what.startswith("feature:") and what[8:] in FEATURE_NAME:
        key = what[8:]
        off = set(feature_switches(True)["off"])
        on_now = key not in off
        (off.add if on_now else off.discard)(key)
        await run(db.set_setting, "feature_maint", json.dumps(sorted(off)))
        flash(request, f"{FEATURE_NAME[key]}: " + ("under maintenance." if on_now else "back online."))
    feature_switches(True)
    return redirect("/gateway-admin#switches")


async def gateway_admin_unban_device(request):
    form, resp = await guarded_post(request)
    if resp:
        return resp
    part = str(form.get("part", ""))
    if part in ("hw", "ip"):
        r = await run(gateway.unban_part, parse_int(form.get("id")) or 0, part)
        if r is None:
            flash(request, "That ban was not found.")
        else:
            dev, ip_left, hw_left, duid = r
            flash(request, ("Hardware unbanned" if part == "hw" else "IP address unbanned") + f" ({dev or 'device'})."
                  + (" The IP is still banned." if part == "hw" and ip_left else "")
                  + (" The hardware is still banned." if part == "ip" and hw_left else "")
                  + (" Nothing is banned on it anymore." if not ip_left and not hw_left else ""))
            if not ip_left and not hw_left and duid and await run(bridge.ready):
                _bg(bridge.dm, duid, "✅ Your ban was lifted", "The owner lifted the ban on your device/network.")
        return redirect("/gateway-admin?s=banned")
    b = await run(gateway.remove_device_ban, parse_int(form.get("id")) or 0)
    if b is None:
        flash(request, "That device ban was not found.")
    else:
        flash(request, f"Unbanned the device/network ({b.device or b.ip_address}).")
        if b.discord_user_id and await run(bridge.ready):
            _bg(bridge.dm, b.discord_user_id, "✅ Your ban was lifted", "The owner lifted the ban on your device/network.")
    return redirect("/gateway-admin?s=banned")


async def _bot_ping_loop():
    """Every 30 s: ask the Vercel bot to ping Discord (for BOT PING and the live status page).
    Every 60 s: refresh the status posts in Discord (faster would get the bot rate-limited).
    When something fails, wait longer each time (up to 10 minutes) so we never hammer Discord."""
    last_edit = 0.0
    fails = 0
    while True:
        try:
            if await run(bridge.ready):
                t = time.monotonic()
                ok, res = await run(bridge.call, "ping")
                fails = 0 if ok else fails + 1
                total = int((time.monotonic() - t) * 1000)
                ms = res.get("discord_ms") if ok and isinstance(res, dict) else None
                BOT_STATUS.update(online=bool(ok), ms=(ms if ms is not None else total) if ok else None, at=time.time(),
                                  error="" if ok else str(res)[:250])
                if not ok:
                    log.warning("bot ping failed: %s", str(res)[:200])
                await run(bridge.add_ping, BOT_STATUS["ms"])
                if ok and time.time() - last_edit >= 60:
                    last_edit = time.time()
                    panels = json.loads(await run(db.get_setting, "bot_panels", "[]") or "[]")
                    if panels:
                        site = gateway.PUBLIC_URL or await run(db.get_setting, "site_public_url", "")
                        okp, res = await run(bridge.call, "update_panels", panels=panels, status=await _status_payload(site))
                        dead = {str(x) for x in (res.get("dead") or [])} if okp and isinstance(res, dict) else set()
                        if dead:       # a status post was deleted: forget it and post a fresh one
                            await run(db.set_setting, "bot_panels", json.dumps(
                                [p for p in panels if str(p.get("message_id")) not in dead]))
                            await _auto_post_status(None, site)
                if ok and await run(_quick_sync_wanted):
                    _bg(_quick_sync)      # every 30 s: new joins, website-only removals, tag / auto bans
            else:
                BOT_STATUS.update(online=False, ms=None, at=time.time())
        except Exception:  # noqa: BLE001
            fails += 1
            BOT_STATUS.update(online=False, ms=None, at=time.time())
        await asyncio.sleep(min(600, 30 * (2 ** min(fails, 5))) if fails else 30)


_QS = {"busy": False}


def _quick_sync_wanted() -> bool:
    return (db.get_setting("gw_web_only", "1") == "1" or db.get_setting("gw_noacct_kick", "0") == "1"
            or db.get_setting("gw_require_role", "0") == "1" or _tag_ban_cfg(db.get_setting("gw_tag_ban", "{}"))["on"]
            or int(db.get_setting("gw_auto_kick_hours", "0") or 0) > 0)


def _quick_sync() -> None:
    """Ask the bot for a quick sync (joins, kicks, bans; no names, panels or message counting)."""
    if _QS["busy"]:
        return
    _QS["busy"] = True
    try:
        req = urllib.request.Request(bridge.bot_url() + "/api/sync?quick=1",
                                     headers={"Authorization": "Bearer " + bridge.secret(), "User-Agent": "dabid-site"})
        with urllib.request.urlopen(req, timeout=55) as r:
            r.read(2000)
    except urllib.error.HTTPError as e:  # bot answered, e.g. 502 when it can't reach this website
        try:
            detail = e.read(300).decode("utf-8", "replace").strip()
        except Exception:  # noqa: BLE001
            detail = ""
        log.info("quick sync failed: bot answered %s %s", e.code, detail[:250])
    except Exception as e:  # noqa: BLE001
        log.info("quick sync failed: %s", e)
    finally:
        _QS["busy"] = False


def _uptime(hist: list):
    return round(100 * sum(1 for _, ms in hist if ms is not None) / len(hist)) if hist else None


async def bot_status_png(request):
    """The 24-hour ping graph shown in the Discord status post."""
    png = await run(bridge.status_png)
    return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=120"})


async def _status_payload(site: str) -> dict:
    return {"online": BOT_STATUS["online"], "ms": BOT_STATUS["ms"], "uptime": _uptime(await run(bridge.ping_history)),
            "graph": f"{site}/bot/status.png?v={int(time.time())}" if site else None,
            "title": await run(db.get_setting, "site_title", "") or SITE_NAME,
            "verify_elsewhere": bool(await run(bridge.setting, bridge.CH_KEYS["verify"]))}


async def _auto_post_status(request, site: str = "") -> str:
    """Post the status panel (status channel) and the one-click Verify panel (verify channel), once each.
    Later the bot keeps them updated; a deleted one is posted again."""
    site = site or gateway.PUBLIC_URL or (_site_url(request) if request is not None else "")
    panels = json.loads(await run(db.get_setting, "bot_panels", "[]") or "[]")
    notes = []
    for key, kind, label in (("status", "full", "status channel"), ("verify", "verify", "verify channel")):
        ch = await run(bridge.setting, bridge.CH_KEYS[key])
        if not ch or any(p.get("channel_id") == ch and p.get("kind", "full") == kind for p in panels):
            continue
        ok, msg = await run(bridge.call, "post_panel", channel_id=ch, kind=kind, pin=True, status=await _status_payload(site))
        if ok and isinstance(msg, dict) and msg.get("message_id"):
            panels = panels[-9:] + [msg]
            await run(db.set_setting, "bot_panels", json.dumps(panels))
            notes.append(f"Posted in your {label}.")
        else:
            notes.append(f"Couldn't post in the {label}: {msg}")
    return (" " + " ".join(notes)) if notes else ""


async def status_page(request):
    """Public live status: bot online/ping, refreshed every second."""
    return templates.TemplateResponse(request=request, name="status.html", context={
        "public_name": await run(db.get_setting, "site_title", "") or SITE_NAME})


async def status_json(request):
    hist = await run(bridge.ping_history)
    return JSONResponse({"online": BOT_STATUS["online"], "ms": BOT_STATUS["ms"], "checked": BOT_STATUS["at"],
                         "uptime": _uptime(hist), "now": time.time(),
                         "hist": [[t, ms] for t, ms in hist[-1500:]]}, headers={"Cache-Control": "no-store"})


async def gateway_admin_nick(request):
    """One member: give their ID name, or change back to their default Discord name."""
    form, resp = await guarded_post(request)
    if resp:
        return resp
    username = str(form.get("username", "")).strip()
    row = await run(gateway.get, username)
    if row is None or not row.discord_user_id:
        flash(request, "That member has no linked Discord account.")
        return redirect("/gateway-admin?s=approved")
    default = str(form.get("action", "")) == "default"
    nick = None if default else await run(gateway.nick_for, username, row.discord_name)
    ok, msg = await run(bridge.set_nick, int(row.discord_user_id), nick)
    flash(request, (f"{row.discord_name or username} is back to their default name." if default else
                    f"{row.discord_name or username} is now '{nick}'.") if ok else f"Couldn't change the name: {msg}")
    return redirect("/gateway-admin?s=approved")

@asynccontextmanager
async def lifespan(app):
    from concurrent.futures import ThreadPoolExecutor
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=40, thread_name_prefix="work"))
    log.info("Startup: initializing database schema...")
    _db_ok = False
    for _attempt in range(3):
        try:
            await asyncio.wait_for(run(db.init), timeout=30)
            await asyncio.wait_for(run(clipfinder.ensure_columns), timeout=30)
            _db_ok = True
            break
        except Exception as e:  # noqa: BLE001 - deploy must not die on DB: /health stays up, /health/db reports it
            log.error("Startup: database init failed (attempt %s/3): %s: %s", _attempt + 1, type(e).__name__, str(e).splitlines()[0][:200] if str(e) else "")
            await asyncio.sleep(3)
    if _db_ok:
        log.info("Startup: database schema initialized.")
        try:
            _lifted = await run(gateway.clear_false_signup_bans)
            if _lifted:
                log.info("Startup: lifted %s false signup-attempt ban(s) from before the fix.", _lifted)
        except Exception as e:  # noqa: BLE001 - cleanup retries next start, never blocks boot
            log.warning("Startup: false signup-ban cleanup skipped: %s", e)
        try:
            _shared = await run(apikeys.share_env)
            if _shared:
                log.info("Startup: shared %s env key(s) with the other hosts: %s", len(_shared), ", ".join(_shared))
        except Exception as e:  # noqa: BLE001 - sharing retries next start / Share button, never blocks boot
            log.warning("Startup: env key sharing skipped: %s", e)
        try:
            await run(db.seed_niches, promptlib.PROMPT_NICHES)
            for gid in _env_server_ids():
                await run(db.add_server, gid, "", False)
        except Exception as e:  # noqa: BLE001
            log.error("Startup: seeding failed: %s", e)
    else:
        log.error("Startup: DEGRADED - database unreachable. Check DATABASE_URL on Render (host/port/password/sslmode). Site starts so /health/db can show the error.")
    # Website only: no Discord bot connects, so Discord can never block a bot login (429).
    clipfinder_task = asyncio.create_task(clipfinder.monitor())
    ytch_task = asyncio.create_task(ytchannels.weekly_refresh())
    ping_task = asyncio.create_task(_bot_ping_loop())
    beat_task = asyncio.create_task(_server_beat_loop())
    vyro_task = asyncio.create_task(_vyro_loop())
    async def _website_backup_loop():
        await asyncio.sleep(60)
        while True:
            try:
                await run(databases.sync_website_backups)
                await run(databases.sync_archives)
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(600)
    backup_task = asyncio.create_task(_website_backup_loop())
    log.info("Startup: website ready (no Discord bot).")
    _bg_task(run_slow(_drive_resume))
    yield
    for t in (clipfinder_task, ytch_task, ping_task, beat_task, vyro_task, backup_task):
        t.cancel()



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
        Route("/login", login, methods=["GET", "POST"]),
        Route("/logout", logout, methods=["POST"]),
        Route("/usage", usage),
        Route("/usage.csv", usage_csv),
        Route("/codes", codes_page),
        Route("/redeem", web_access_redeem, methods=["GET", "POST"]),
        Route("/codes/new", codes_new, methods=["POST"]),
        Route("/codes/delete", codes_delete, methods=["POST"]),
        Route("/feedback", feedback_page),
        Route("/feedback/delete", general_feedback_delete, methods=["POST"]),
        Route("/maintenance/toggle", maintenance_toggle, methods=["POST"]),
        Route("/admin-home", admin_home),
        Route("/helpers", helpers_page),
        Route("/helpers/save", helpers_save, methods=["POST"]),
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
        Route("/files/delete", files_delete, methods=["POST"]),
        Route("/files/history/clear", files_history_clear, methods=["POST"]),
        Route("/watch/files", member_files_page),
        Route("/watch/files/{fid:int}/download", member_file_download),
        Route("/ip-locator", ip_locator_page, methods=["GET"]),
        Route("/ip-locator", public_ip_verify_submit, methods=["POST"]),
        Route("/ip-locator/lookup", ip_lookup),
        Route("/api/ip-locator/live", ip_locator_live),
        Route("/device-logs", device_logs_page),
        Route("/api/device-logs", device_logs_ingest, methods=["POST"]),
        Route("/api/android-logcat", android_logcat_ingest, methods=["POST"]),
        Route("/android-logcat", android_logcat_page),
        Route("/website-accounts", website_accounts_page),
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
        Route("/member-accounts/prompt-cooldown", member_prompt_cooldown, methods=["POST"]),
        Route("/member-accounts/signup-cooldown", member_signup_cooldown_reset, methods=["POST"]),
        Route("/member-accounts/credits", member_credits_admin, methods=["POST"]),
        Route("/member-accounts/drive-unlink", member_drive_unlink_admin, methods=["POST"]),
        Route("/prompts/edit", prompt_edit, methods=["POST"]),
        Route("/prompts/toggle", prompt_toggle, methods=["POST"]),
        Route("/prompts/delete", prompt_delete, methods=["POST"]),
        Route("/prompts/register", reg_decide, methods=["POST"]),
        Route("/prompts/niche/add", niche_add, methods=["POST"]),
        Route("/prompts/niche/edit", niche_edit, methods=["POST"]),
        Route("/prompts/niche/toggle", niche_toggle, methods=["POST"]),
        Route("/prompts/niche/delete", niche_delete, methods=["POST"]),
        Route("/api/prompts/live", prompts_live),
        Route("/api/overview/live", overview_live),
        Route("/health", health),
        Route("/health/db", health_db),
        Route("/gateway", gateway_page),
        Route("/gateway/discord/start", gateway_discord_start),
        Route("/gateway/discord/callback", gateway_discord_callback),
        Route("/gateway-admin", gateway_admin_page),
        Route("/gateway-admin/settings", gateway_admin_settings, methods=["POST"]),
        Route("/gateway-admin/unlinked", gateway_admin_unlinked, methods=["POST"]),
        Route("/gateway-admin/decide", gateway_admin_decide, methods=["POST"]),
        Route("/gateway-admin/linked-role", gateway_admin_linked_role, methods=["POST"]),
        Route("/gateway-admin/ban", gateway_admin_ban, methods=["POST"]),
        Route("/gateway-admin/kick", gateway_admin_kick, methods=["POST"]),
        Route("/gateway-admin/autokick", gateway_admin_autokick, methods=["POST"]),
        Route("/gateway-admin/tagban", gateway_admin_tagban, methods=["POST"]),
        Route("/gateway-admin/webonly", gateway_admin_webonly, methods=["POST"]),
        Route("/gateway-admin/noacct", gateway_admin_noacct, methods=["POST"]),
        Route("/gateway-admin/slots", gateway_admin_slots, methods=["POST"]),
        Route("/gateway-admin/protect", gateway_admin_protect, methods=["POST"]),
        Route("/gateway-admin/purge", gateway_admin_purge, methods=["POST"]),
        Route("/gateway-admin/cooldown-one", gateway_cooldown_one, methods=["POST"]),
        Route("/gateway/slot", gateway_slot_redeem, methods=["POST"]),
        Route("/watch/notice/dismiss", member_notice_dismiss, methods=["POST"]),
        Route("/gateway-admin/hwban", gateway_admin_hwban, methods=["POST"]),
        Route("/gateway-admin/rolekeep", gateway_admin_rolekeep, methods=["POST"]),
        Route("/gateway-admin/lookup", gateway_admin_lookup),
        Route("/gateway-admin/unban", gateway_admin_unban, methods=["POST"]),
        Route("/gateway-admin/unban-device", gateway_admin_unban_device, methods=["POST"]),
        Route("/gateway-admin/switch", gateway_admin_switch, methods=["POST"]),
        Route("/gateway-admin/nick", gateway_admin_nick, methods=["POST"]),
        Route("/gateway-admin/bot", gateway_admin_bot, methods=["POST"]),
        Route("/bridge/config", bridge_config),
        Route("/bridge/report", bridge_report, methods=["POST"]),
        Route("/bridge/member", bridge_member),
        Route("/bridge/event", bridge_event, methods=["POST"]),
        Route("/watch/upload-times", member_times_page),
        Route("/watch/raw-clips-skill", member_skill_page),
        Route("/watch/raw-clips-skill/download", member_skill_download),
        Route("/watch/raw-clips-skill/create", member_skill_create, methods=["POST"]),
        Route("/watch/raw-clips-skill/history/{hid}", member_skill_history_download),
        Route("/watch/raw-clips-skill/job/{jid}", member_skill_job),
        Route("/watch/autoclip", member_autoclip_page),
        Route("/watch/explainer", member_explainer_page),
        Route("/watch/explainer/script", member_explainer_script, methods=["POST"]),
        Route("/watch/long-form", member_mega_page),
        Route("/watch/mega-editzz", lambda r: RedirectResponse("/watch/long-form", status_code=301)),
        Route("/watch/long-form/chat", member_mega_chat, methods=["POST"]),
        Route("/watch/topup", member_topup_request, methods=["POST"]),
        Route("/watch/topup/mine", member_topup_mine),
        Route("/member-accounts/topup", topup_admin, methods=["POST"]),
        Route("/watch/chat", member_chat_page),
        Route("/watch/studio", member_studio_page),
        Route("/watch/autoclip/chunk", member_autoclip_chunk, methods=["POST"]),
        Route("/watch/autoclip/reqs", member_autoclip_reqs, methods=["POST"]),
        Route("/watch/autoclip/load", member_autoclip_load),
        Route("/watch/studio/media/{name}", member_studio_media),
        Route("/watch/studio/api/{what}", member_studio_api, methods=["GET", "POST"]),
        Route("/bridge/studio/{what}", studio_bridge, methods=["POST"]),
        Route("/watch/chat/{what}", member_chat_api, methods=["GET", "POST"]),
        Route("/watch/autoedit-pro", member_autoclip_page),
        Route("/watch/skill-video", member_autoclip_page),
        Route("/watch/animation", member_autoclip_page),
        Route("/watch/autoclip/start", member_autoclip_start, methods=["POST"]),
        Route("/watch/autoclip/jobs", member_autoclip_jobs),
        Route("/watch/autoclip/job/{jid}/{what}", member_autoclip_job_action, methods=["POST"]),
        Route("/watch/autoclip/log/{jid}", member_autoclip_log),
        Route("/watch/speedtest", member_speedtest, methods=["GET", "POST"]),
        Route("/watch/monid-key", member_monid_key, methods=["POST"]),
        Route("/watch/drive/start", member_drive_start),
        Route("/watch/drive/folder", member_drive_folder, methods=["POST"]),
        Route("/watch/drive/callback", member_drive_callback),
        Route("/watch/skills/{what}", member_skills_api, methods=["GET", "POST"]),
        Route("/watch/autoclip/feed", member_autoclip_feed),
        Route("/watch/autoclip/clip/{jid}/{name}", member_autoclip_clip),
        Route("/watch/autoclip/unlock", member_autoclip_unlock, methods=["POST"]),
        Route("/watch/autoclip/preview/{jid}/{i}", member_autoclip_preview),
        Route("/bridge/clipper/config", clipper_config),
        Route("/bridge/clipper/vps-next", clipper_vps_next),
        Route("/bridge/clipper/vps-requeue", clipper_vps_requeue),
        Route("/bridge/clipper/vps-cancelled", clipper_vps_cancelled),
        Route("/bridge/clipper/upload/{jid}/{name}", clipper_upload, methods=["POST"]),
        Route("/bridge/clipper/server-beat", clipper_server_beat, methods=["POST"]),
        Route("/bridge/clipper/src/{jid}", clipper_src),
        Route("/bridge/clipper/part/{jid}/{name}", clipper_part, methods=["GET", "POST"]),
        Route("/bridge/clipper/parts/{jid}", clipper_parts),
        Route("/bridge/clipper/helpers", clipper_helpers, methods=["POST"]),
        Route("/bridge/clipper/beat", clipper_beat, methods=["POST"]),
        Route("/bridge/clipper/sfx", clipper_sfx_list),
        Route("/bridge/clipper/sfx/{sid}", clipper_sfx_file),
        Route("/bridge/clipper/callback", clipper_callback, methods=["POST"]),
        Route("/databases", databases_page),
        Route("/databases", databases_save, methods=["POST"]),
        Route("/databases/import", databases_import, methods=["POST"]),
        Route("/databases/import/status", databases_import_status),
        Route("/clipper-admin", clipper_admin_page),
        Route("/clipper-admin", clipper_admin_save, methods=["POST"]),
        Route("/a/{token}", activity_page),
        Route("/bot/status.png", bot_status_png),
        Route("/status", status_page),
        Route("/status.json", status_json),
        Route("/a/{token}/data", activity_data),
        Route("/watch/clips/skill-key", member_clip_skill_key, methods=["POST"]),
        Route("/api/rawclips/search", api_rawclips_search),
        Route("/api/rawclips/mine", api_rawclips_mine),
        Route("/api/rawclips/take", api_rawclips_take, methods=["GET", "POST"]),
        Route("/activity/new-link", activity_new_link, methods=["POST"]),
        Route("/manifest-admin.webmanifest", manifest_admin),
        Route("/manifest.webmanifest", manifest_site),
        Mount("/static", app=CachedStatic(directory=str(Path(__file__).parent / "static")), name="static"),
        Route("/api/public/stats", public_stats_api),
        Route("/site", site_page),
        Route("/site/contact", site_contact_save, methods=["POST"]),
        Route("/site/save", site_save, methods=["POST"]),
        Route("/join", join_page),
        Route("/join", join_submit_1dev, methods=["POST"]),
        Route("/join/poster", join_poster),
        Route("/join/poster/apply", join_poster),
        Route("/members/login", member_login_page),
        Route("/members/login", member_login_submit_1dev, methods=["POST"]),
        Route("/members/logout", member_logout, methods=["GET", "POST"]),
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
        *public_tools.routes(),
        *autoedit.routes(),
        Route("/watch/aivideo/create", aivideo_create_1dev, methods=["POST"]),
        Route("/watch/aivideo/file/{filename}", aivideo_file_1dev),
        Route("/watch/aivideo/status/{job_id}", aivideo_status_1dev),
        Route("/watch/aivideo/delete/{filename}", aivideo_delete_1dev, methods=["POST"]),
        Route("/videos/imagine", imagine_settings_save, methods=["POST"]),
        Route("/videos/chat", chat_settings_save, methods=["POST"]),
        Route("/watch/ping", watch_ping_1dev, methods=["POST"]),
        Route("/viewers", viewers_page),
        Route("/prompt-log", prompt_log_page),
        Route("/logcat", global_logcat_page),
        Route("/api/logcat", global_logcat_api),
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
        Route("/owner-devices/forget", owner_devices_forget, methods=["POST"]),
        Route("/vyro-test", vyro_test),
        Route("/owner/site", owner_site),
        Route("/watch/owner-enter", owner_enter),
    ],
    # Session first (outermost) so the gates below can see who is logged in.
    middleware=[Middleware(shield.Shield, secret=SECRET_KEY),       # floods stop here, before any session / database work
                Middleware(SessionMiddleware, secret_key=SECRET_KEY, max_age=_REMEMBER),
                Middleware(SessionLimits),            # Remember me (30 days) / 12 hours otherwise
                Middleware(OwnerDevice),              # the owner's remembered phone / PC log in by themselves
                Middleware(PrimarySiteRedirect),      # Render: members go to the main site (VPS)
                Middleware(MaintenanceGate),          # maintenance mode: members see the notice
                Middleware(FeatureMaintGate),         # one feature in maintenance (owner's one-tap switch)
                Middleware(DiscordBanWebsiteGate),
                Middleware(GatewayBlackScreen),
                Middleware(DeviceBanGate),
                Middleware(NeonTheme)],          # banned device/network -> banned page, any account     # not through the gateway -> black screen   # banned Discord members lose website access
    lifespan=lifespan,
)

# Apply the production secret-path router; without this wrapper the declared
# AdminPath class is inert and every non-root public/admin URL returns 404.
# GZip outermost so the AdminPath landing page is compressed too (Render
# has no Caddy in front; on the VPS, Caddy passes encoded bodies through).
app = GZipMiddleware(AdminPath(app), minimum_size=500)
