"""Code-giver website: a separate, small site where helpers log in and hand out access codes.

Runs as its own Render service (free plan works) from this same repo:
    Start command:  uvicorn staff_app:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*"
    Environment:    DATABASE_URL and SECRET_KEY, exactly the same values as the main service
                    (the codes are stored hashed with SECRET_KEY, so it must match or codes won't redeem).

It never starts the Discord bot. Helpers are added on the main admin dashboard (Code helpers page).
"""
import datetime as dt
import hashlib
import hmac
import logging
import os
import secrets
import time
from zoneinfo import ZoneInfo

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route
from starlette.templating import Jinja2Templates
import asyncio

import db

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("staff")

SECRET_KEY = os.getenv("SECRET_KEY", "")
SITE_NAME = os.getenv("STAFF_SITE_NAME", "$yndicate Access Codes")
TZ = ZoneInfo(os.getenv("DISPLAY_TZ", "Asia/Manila"))
CODE_TTL_MIN = 3   # matches security.ACCESS_CODE_TTL (180 s): a code must be redeemed within 3 minutes

# --- same code format and hashing as security.py (kept here so this site never imports the bot) ---
_CODE_KEY = (SECRET_KEY or "dabid-bots-code-key").encode()
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _new_code() -> str:
    return "SYND-" + "-".join("".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(3))


def _hash_code(code: str) -> str:
    norm = "".join(ch for ch in code.upper() if ch.isalnum())
    return hmac.new(_CODE_KEY, norm.encode(), hashlib.sha256).hexdigest()


def hash_pw(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120000)
    return f"pbkdf2${salt}${dk.hex()}"


def check_pw(stored: str, password: str) -> bool:
    try:
        algo, salt, want = stored.split("$", 2)
        if algo != "pbkdf2":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120000)
        return hmac.compare_digest(dk.hex(), want)
    except Exception:
        return False


async def run(fn, *a, **kw):
    return await asyncio.to_thread(fn, *a, **kw)


templates = Jinja2Templates(directory="templates/staff")


def _local(value):
    if not value:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(TZ).strftime("%b %d, %Y %I:%M %p")


templates.env.filters["local"] = _local
templates.env.globals["site_name"] = SITE_NAME


def _ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else ""))[:64]


def _csrf(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(24)
        request.session["csrf"] = tok
    return tok


async def _form(request: Request):
    form = await request.form()
    if not hmac.compare_digest(str(form.get("csrf", "")), request.session.get("csrf", "") or "x"):
        return None
    return form


async def _staff(request: Request):
    """The logged-in helper, or None. A helper who was disabled or deleted is logged out at once."""
    name = request.session.get("staff")
    if not name:
        return None
    u = await run(db.staff_get, name)
    if u is None or not u.active:
        request.session.clear()
        return None
    return u


def _flash(request: Request, msg: str) -> None:
    request.session["flash"] = msg


# ---------------- login ----------------
_FAILS: dict = {}   # ip -> [timestamps]


async def login(request: Request):
    if request.method == "GET":
        if await _staff(request):
            return RedirectResponse("/", 303)
        return templates.TemplateResponse(request, "login.html", {"csrf": _csrf(request),
                                                                  "flash": request.session.pop("flash", None)})
    form = await _form(request)
    if form is None:
        _flash(request, "The page expired. Try again.")
        return RedirectResponse("/login", 303)
    ip = _ip(request)
    recent = [t for t in _FAILS.get(ip, []) if time.time() - t < 600]
    if len(recent) >= 5:
        _flash(request, "Too many wrong attempts. Wait 10 minutes and try again.")
        return RedirectResponse("/login", 303)
    username = str(form.get("username", "")).strip()
    u = await run(db.staff_get, username)
    if u is None or not u.active or not check_pw(u.password_hash, str(form.get("password", ""))):
        recent.append(time.time())
        _FAILS[ip] = recent
        _flash(request, "Wrong username or password.")
        return RedirectResponse("/login", 303)
    _FAILS.pop(ip, None)
    request.session.clear()
    request.session["staff"] = u.username
    await run(db.staff_update, u.username, last_login_at=db.utcnow())
    await run(db.staff_log, u.username, "login", "", 0, ip)
    return RedirectResponse("/", 303)


async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


# ---------------- main page ----------------
async def home(request: Request):
    u = await _staff(request)
    if u is None:
        return RedirectResponse("/login", 303)
    names = await run(db.server_names)
    allowed = sorted(await run(db.allowed_guild_ids))
    servers = [(g, names.get(g) or f"Server {g}") for g in allowed]
    ids = await run(db.staff_code_ids, u.username)
    codes = await run(db.access_codes_by_ids, ids)
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    rows = []
    for c in codes:
        if c.used_at:
            status = "used"
        elif (now - c.created_at).total_seconds() > CODE_TTL_MIN * 60:
            status = "expired"
        else:
            status = "waiting"
        rows.append({"c": c, "status": status, "server": names.get(int(c.guild_id or 0)) or "—"})
    today = await run(db.staff_codes_today, u.username)
    new = request.session.pop("new_code", None)
    return templates.TemplateResponse(request, "home.html", {
        "csrf": _csrf(request), "flash": request.session.pop("flash", None), "me": u, "servers": servers,
        "rows": rows, "today": today, "new": new, "ttl": CODE_TTL_MIN,
        "lookup": request.session.pop("lookup", None)})


async def create_code(request: Request):
    u = await _staff(request)
    if u is None:
        return RedirectResponse("/login", 303)
    form = await _form(request)
    if form is None:
        _flash(request, "The page expired. Try again.")
        return RedirectResponse("/", 303)
    if u.daily_limit and await run(db.staff_codes_today, u.username) >= u.daily_limit:
        _flash(request, f"You reached your limit of {u.daily_limit} codes in 24 hours. Ask the admin to raise it.")
        return RedirectResponse("/", 303)
    try:
        gid = int(str(form.get("guild_id", "0")).strip() or 0)
    except ValueError:
        gid = 0
    if gid not in await run(db.allowed_guild_ids):
        _flash(request, "Choose a server.")
        return RedirectResponse("/", 303)
    raw_uid = str(form.get("discord_id", "")).strip()
    uid = int(raw_uid) if raw_uid.isdigit() and 15 <= len(raw_uid) <= 22 else 0
    if raw_uid and not uid:
        _flash(request, "That Discord ID doesn't look right. It's a 17 to 20 digit number (or leave it empty).")
        return RedirectResponse("/", 303)
    if uid and await run(db.is_registered_approved, gid, uid):
        _flash(request, f"Discord ID {uid} already has access on that server. No code needed.")
        return RedirectResponse("/", 303)
    if uid and await run(db.unused_code_exists_for, gid, uid):
        _flash(request, f"Discord ID {uid} already has an unused code. Delete it first if they need a new one.")
        return RedirectResponse("/", 303)
    note = str(form.get("note", "")).strip()[:50]
    code = _new_code()
    label = f"helper {u.username}" + (f": {note}" if note else "")
    code_id = await run(db.add_access_code, _hash_code(code), label[:80], gid, uid)
    await run(db.staff_log, u.username, "code_created",
              f"server {gid}" + (f", for Discord ID {uid}" if uid else "") + (f", note: {note}" if note else ""),
              code_id, _ip(request))
    request.session["new_code"] = {"code": code, "uid": str(uid) if uid else "", "at": time.time()}
    return RedirectResponse("/", 303)


async def delete_code(request: Request):
    u = await _staff(request)
    if u is None:
        return RedirectResponse("/login", 303)
    form = await _form(request)
    if form is None:
        return RedirectResponse("/", 303)
    try:
        cid = int(form.get("id") or 0)
    except ValueError:
        cid = 0
    if cid not in await run(db.staff_code_ids, u.username):
        _flash(request, "You can only delete codes you made.")
        return RedirectResponse("/", 303)
    c = await run(db.get_access_code, cid)
    if c is None:
        return RedirectResponse("/", 303)
    if c.used_at:
        _flash(request, "That code was already redeemed, so it can't be deleted here. Ask the admin.")
        return RedirectResponse("/", 303)
    await run(db.delete_access_code, cid)
    await run(db.staff_log, u.username, "code_deleted", f"code #{cid}", cid, _ip(request))
    _flash(request, "Deleted the unused code.")
    return RedirectResponse("/", 303)


async def lookup(request: Request):
    u = await _staff(request)
    if u is None:
        return RedirectResponse("/login", 303)
    form = await _form(request)
    if form is None:
        return RedirectResponse("/", 303)
    raw = str(form.get("discord_id", "")).strip()
    if not (raw.isdigit() and 15 <= len(raw) <= 22):
        _flash(request, "Enter a Discord ID (a 17 to 20 digit number).")
        return RedirectResponse("/", 303)
    uid = int(raw)

    def _find():
        names = db.server_names()
        out = []
        for g in sorted(db.allowed_guild_ids()):
            reg = db.get_registration(g, uid)
            out.append({"server": names.get(g) or f"Server {g}",
                        "access": db.is_registered_approved(g, uid),
                        "status": (reg.status if reg else "none"),
                        "number": f"ID{reg.number:04d}" if (reg and reg.number) else "",
                        "unused_code": db.unused_code_exists_for(g, uid)})
        web = db.get_web_user_by_discord(uid)
        dev = {"linked": False, "label": "", "blocked": 0}
        if web is not None:
            with db.Session() as s:
                d = s.scalars(db.select(db.MemberDevice).where(db.MemberDevice.username == web.username)).first()
                if d is not None:
                    dev = {"linked": bool(d.token_hash), "label": d.label or "", "blocked": int(d.blocked or 0)}
        return {"uid": str(uid), "servers": out, "website": (web.username if web else ""), "device": dev}
    res = await run(_find)
    await run(db.staff_log, u.username, "lookup", f"Discord ID {uid}", 0, _ip(request))
    request.session["lookup"] = res
    return RedirectResponse("/#lookup", 303)


async def reset_device(request: Request):
    """Helper resets a member's website device lock, so the next device they log in on becomes theirs."""
    u = await _staff(request)
    if u is None:
        return RedirectResponse("/login", 303)
    form = await _form(request)
    if form is None:
        return RedirectResponse("/", 303)
    raw = str(form.get("discord_id", "")).strip()
    if not (raw.isdigit() and 15 <= len(raw) <= 22):
        _flash(request, "Enter a Discord ID (a 17 to 20 digit number).")
        return RedirectResponse("/#reset", 303)
    web = await run(db.get_web_user_by_discord, int(raw))
    if web is None:
        _flash(request, "That Discord ID has no website account, so there's no device to reset.")
        return RedirectResponse("/#reset", 303)
    await run(db.device_reset, web.username)
    await run(db.staff_log, u.username, "device_reset", f"{web.username} (Discord ID {raw})", 0, _ip(request))
    lk = request.session.get("lookup")
    if lk and lk.get("uid") == raw:
        lk["device"] = {"linked": False, "label": "", "blocked": 0}
        request.session["lookup"] = lk
    _flash(request, f"Device reset for {web.username}. The next device they log in on becomes their device.")
    return RedirectResponse("/#reset", 303)


async def health(request: Request):
    return PlainTextResponse("ok")


async def code_status(request: Request):
    """Lets the page update a waiting code to 'used' without reloading."""
    u = await _staff(request)
    if u is None:
        return JSONResponse({}, status_code=401)
    ids = await run(db.staff_code_ids, u.username)
    codes = await run(db.access_codes_by_ids, ids[:50])
    return JSONResponse({str(c.id): bool(c.used_at) for c in codes})


import contextlib


@contextlib.asynccontextmanager
async def _lifespan(app):
    await run(db.init)
    if not SECRET_KEY:
        log.error("SECRET_KEY is not set: codes made here won't redeem. Use the same SECRET_KEY as the main site.")
    yield


app = Starlette(
    routes=[Route("/", home), Route("/login", login, methods=["GET", "POST"]), Route("/logout", logout),
            Route("/codes/new", create_code, methods=["POST"]), Route("/codes/delete", delete_code, methods=["POST"]),
            Route("/lookup", lookup, methods=["POST"]), Route("/device/reset", reset_device, methods=["POST"]), Route("/codes/status", code_status),
            Route("/health", health)],
    middleware=[Middleware(SessionMiddleware, secret_key=(SECRET_KEY or secrets.token_hex(32)) + ":staff",
                           session_cookie="staff_session", https_only=os.getenv("RENDER") is not None,
                           same_site="lax", max_age=12 * 3600)],
    lifespan=_lifespan,
)
