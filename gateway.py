"""Website gateway (replaces the Discord bot).

Flow for a new member:
  1. Make a website account on /join (username + password).
  2. Link their Discord account with "Login with Discord" (OAuth2, scope: identify).
     Their IP address and its location are saved with the request.
  3. The owner approves or rejects them on the dashboard Gateway page.
  4. Approved members see the Discord invite link on their Gateway page and can use
     the member area. Nobody else ever sees the invite link.

No bot connects to Discord, so Discord can never answer 429 for a bot login.
The website only talks to Discord when a member presses "Login with Discord".

Environment:
  DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET   from the Discord Developer Portal (OAuth2 page)
  PUBLIC_URL                                 e.g. https://your-app.onrender.com (used for the OAuth redirect)
  OWNER_IDS                                  your Discord user ID(s): always approved
"""
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import urllib.error
import urllib.parse
import time
import urllib.request

from sqlalchemy import BigInteger, DateTime, Integer, String, func, select
from sqlalchemy.orm import Mapped, mapped_column

import db

log = logging.getLogger("gateway")

import re as _re

def _parse_owner_ids(raw: str) -> set:
    # Forgiving: "123, 456", quotes, semicolons, <@123> mentions all work.
    # The old strict split silently dropped the owner if the env value had
    # any of those, and then the owner's own ID "didn't work" anywhere.
    return {int(x) for x in _re.findall(r"\d{15,20}", raw or "")}

# Built-in owner fallback: Dave's own Discord ID always counts as owner /
# inviter, even on a host where OWNER_IDS was never set in the environment
# (that missing env is why his own ID got "couldn't find that member").
# A Discord user ID is a public identifier, not a credential: owner access
# still needs the account that actually linked that ID via Discord OAuth.
DEFAULT_OWNER_IDS = {1407898146633420820}
OWNER_IDS = DEFAULT_OWNER_IDS | _parse_owner_ids(os.getenv("OWNER_IDS", ""))
_OWNER_REFRESH = {"at": 0.0}

def owner_ids() -> set:
    """Owner Discord IDs: OWNER_IDS env, plus any saved in the database
    (owner_ids setting, or the Discord ID linked to the owner's own member
    account). Mutates OWNER_IDS in place so every module that imported the
    set sees the same owners, even on a host where the env var is missing."""
    if time.time() - _OWNER_REFRESH["at"] > 60:
        _OWNER_REFRESH["at"] = time.time()
        try:
            OWNER_IDS.update(_parse_owner_ids(db.get_setting("owner_ids", "")))
            name = db.get_setting("owner_member", "")
            u = db.get_web_user(name) if name else None
            if u is not None and int(u.discord_user_id or 0):
                OWNER_IDS.add(int(u.discord_user_id))
        except Exception:  # noqa: BLE001 - DB down at import/startup: env only
            pass
    return OWNER_IDS
PUBLIC_URL = (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
DISCORD_API = "https://discord.com/api/v10"
INVITE_KEY = "gw_invite_url"
CLIENT_ID_KEY = "gw_client_id"
CLIENT_SECRET_KEY = "gw_client_secret"
PLATFORM_NAME = os.getenv("GATEWAY_PLATFORM_NAME", "Devinity website")
ROLE_KEY = "approved"            # the linked-role requirement Discord checks


# ------------------------- database -------------------------
class GatewayRequest(db.Base):
    """One row per website account that linked a Discord account."""
    __tablename__ = "gateway_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    discord_user_id: Mapped[int] = mapped_column(BigInteger, index=True, default=0)
    discord_name: Mapped[str] = mapped_column(String(200), default="")
    discord_avatar: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending / approved / rejected
    ip_address: Mapped[str] = mapped_column(String(64), default="")
    location: Mapped[str] = mapped_column(String(300), default="")
    isp: Mapped[str] = mapped_column(String(200), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)
    linked_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)
    decided_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)


class GatewayToken(db.Base):
    """The member's Discord login, kept (encrypted) so the website can update their linked role
    when the owner approves or rejects them later."""
    __tablename__ = "gateway_tokens"
    username: Mapped[str] = mapped_column(String(40), primary_key=True)
    discord_user_id: Mapped[int] = mapped_column(BigInteger, default=0)
    access: Mapped[str] = mapped_column(String(600), default="")
    refresh: Mapped[str] = mapped_column(String(600), default="")
    expires_at: Mapped[int] = mapped_column(BigInteger, default=0)
    synced: Mapped[str] = mapped_column(String(200), default="")   # last result of updating Discord


_SEAL_KEY = hashlib.sha256(b"gw-token:" + (os.getenv("SECRET_KEY") or "dabid").encode()).digest()


def _stream(nonce: bytes, n: int) -> bytes:
    out = b""
    i = 0
    while len(out) < n:
        out += hmac.new(_SEAL_KEY, nonce + i.to_bytes(4, "big"), hashlib.sha256).digest()
        i += 1
    return out[:n]


def _seal(text: str) -> str:
    if not text:
        return ""
    import base64
    nonce = secrets.token_bytes(12)
    raw = text.encode()
    ct = bytes(a ^ b for a, b in zip(raw, _stream(nonce, len(raw))))
    tag = hmac.new(_SEAL_KEY, nonce + ct, hashlib.sha256).digest()[:12]
    return base64.urlsafe_b64encode(nonce + tag + ct).decode()


def _open(blob: str) -> str:
    if not blob:
        return ""
    import base64
    try:
        d = base64.urlsafe_b64decode(blob.encode())
        nonce, tag, ct = d[:12], d[12:24], d[24:]
        if not hmac.compare_digest(tag, hmac.new(_SEAL_KEY, nonce + ct, hashlib.sha256).digest()[:12]):
            return ""
        return bytes(a ^ b for a, b in zip(ct, _stream(nonce, len(ct)))).decode()
    except Exception:  # noqa: BLE001
        return ""


def save_tokens(username: str, uid: int, tok: dict) -> None:
    with db.Session.begin() as s:
        row = s.get(GatewayToken, username) or GatewayToken(username=username)
        row.discord_user_id = uid
        row.access = _seal(tok.get("access_token", ""))
        if tok.get("refresh_token"):
            row.refresh = _seal(tok["refresh_token"])
        row.expires_at = int(time.time()) + int(tok.get("expires_in") or 600) - 60
        s.merge(row)


def _set_synced(username: str, text: str) -> None:
    with db.Session.begin() as s:
        row = s.get(GatewayToken, username)
        if row is not None:
            row.synced = text[:200]


def sync_state(username: str) -> str:
    with db.Session() as s:
        row = s.get(GatewayToken, username)
        return row.synced if row else ""


def _access_token(username: str) -> str:
    with db.Session() as s:
        row = s.get(GatewayToken, username)
        if row is None:
            return ""
        access, refresh, exp, uid = _open(row.access), _open(row.refresh), row.expires_at, row.discord_user_id
    if access and exp > time.time():
        return access
    if not refresh:
        return ""
    tok = _http_json(DISCORD_API + "/oauth2/token", data={
        "client_id": client_id(), "client_secret": client_secret(),
        "grant_type": "refresh_token", "refresh_token": refresh})
    save_tokens(username, uid, tok)
    return tok.get("access_token", "")


def push_role(username: str, approved: bool) -> str:
    """Tell Discord whether this member is approved. Their linked role follows it:
    approved -> they can get the role and see the server; otherwise the role is taken away."""
    try:
        access = _access_token(username)
        if not access:
            msg = "Not synced: the member must press Link Discord again."
            _set_synced(username, msg)
            return msg
        body = json.dumps({"platform_name": PLATFORM_NAME[:50],
                           "platform_username": username[:100],
                           "metadata": {ROLE_KEY: 1 if approved else 0}}).encode()
        req = urllib.request.Request(f"{DISCORD_API}/users/@me/applications/{client_id()}/role-connection",
                                     data=body, method="PUT", headers={
                                         "Authorization": "Bearer " + access, "Content-Type": "application/json",
                                         "User-Agent": "DiscordBot (https://github.com/devid003/david_5522, 1.1)"})
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read(2000)
        msg = "Synced to Discord: " + ("approved" if approved else "not approved")
    except urllib.error.HTTPError as e:
        msg = f"Discord sync failed ({e.code})."
        if e.code == 401:
            msg += " The member must press Link Discord again."
    except Exception as e:  # noqa: BLE001
        msg = f"Discord sync failed: {str(e)[:120]}"
    log.info("Gateway sync %s: %s", username, msg)
    _set_synced(username, msg)
    return msg


def _token_app_id(bot_token: str) -> str:
    """A bot token starts with the application ID in base64."""
    import base64
    first = bot_token.split(".")[0]
    try:
        return base64.b64decode(first + "=" * (-len(first) % 4)).decode()
    except Exception:  # noqa: BLE001
        return ""


def register_metadata(bot_token: str) -> str:
    """One time: tell Discord about the 'Approved by the owner' requirement for linked roles.
    Discord only accepts this with the application's bot token (a single web request; no bot goes online)."""
    bot_token = bot_token.strip().strip('"').strip("'")
    if bot_token.lower().startswith("bot "):
        bot_token = bot_token[4:].strip()
    if bot_token.count(".") != 2:
        raise RuntimeError("That doesn't look like a bot token. Copy it from Developer Portal → Bot → Reset Token.")
    app_id = _token_app_id(bot_token)
    if app_id and app_id.isdigit() and client_id() and app_id != client_id():
        raise RuntimeError(f"That bot token belongs to a different app ({app_id}) than the Client ID saved here "
                           f"({client_id()}). Use the token and Client ID of the same app.")
    body = json.dumps([{"type": 7, "key": ROLE_KEY, "name": "Approved by the owner",
                        "description": "Approved on the website gateway"}]).encode()
    req = urllib.request.Request(f"{DISCORD_API}/applications/{client_id()}/role-connections/metadata",
                                 data=body, method="PUT", headers={
                                     "Authorization": "Bot " + bot_token, "Content-Type": "application/json",
                                     "User-Agent": "DiscordBot (https://github.com/devid003/david_5522, 1.1)"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read(2000)
    except urllib.error.HTTPError as e:
        try:
            detail = e.read(400).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            detail = ""
        log.warning("Linked role metadata failed %s: %s", e.code, detail[:300])
        if e.code == 401:
            raise RuntimeError("Discord didn't accept that bot token (401). Reset it on the Bot page and paste the new one.")
        if e.code == 429:
            raise RuntimeError("Discord is still blocking this server for a while (429). Try again in 30-60 minutes.")
        if e.code in (403, 429) and ("1015" in detail or "cloudflare" in detail.lower()):
            raise RuntimeError("Discord's firewall blocked this server's IP for now. Try again in 30-60 minutes.")
        raise RuntimeError(f"Discord answered {e.code}: {detail[:160]}")
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Couldn't reach Discord ({type(e).__name__}). Try again.")
    db.set_setting("gw_metadata_ok", "1")
    return "ok"


def metadata_ready() -> bool:
    return db.get_setting("gw_metadata_ok", "") == "1"


def get(username: str):
    with db.Session() as s:
        return s.scalars(select(GatewayRequest).where(GatewayRequest.username == username)).first()


def get_by_discord(uid: int):
    with db.Session() as s:
        return s.scalars(select(GatewayRequest).where(GatewayRequest.discord_user_id == uid)).first()


def list_requests(status: str | None = None, limit: int = 500) -> list:
    with db.Session() as s:
        q = select(GatewayRequest).order_by(GatewayRequest.linked_at.desc()).limit(limit)
        if status:
            q = q.where(GatewayRequest.status == status)
        return list(s.scalars(q))


def counts() -> dict:
    with db.Session() as s:
        rows = s.execute(select(GatewayRequest.status, func.count()).group_by(GatewayRequest.status)).all()
    out = {"pending": 0, "approved": 0, "rejected": 0}
    out.update({k: v for k, v in rows})
    return out


def save_link(username: str, uid: int, name: str, avatar: str, ip: str, location: str, isp: str) -> str:
    """Store a Discord link. Returns the status the request ends up in.
    Re-linking keeps an approval only if it is the same Discord account."""
    status = "approved" if uid in owner_ids() else "pending"
    with db.Session.begin() as s:
        row = s.scalars(select(GatewayRequest).where(GatewayRequest.username == username)).first()
        if row is None:
            row = GatewayRequest(username=username)
            s.add(row)
        elif row.discord_user_id == uid and row.status in ("approved", "rejected"):
            status = row.status
        row.discord_user_id = uid
        row.discord_name = (name or "")[:200]
        row.discord_avatar = (avatar or "")[:300]
        row.ip_address = (ip or "")[:64]
        row.location = (location or "")[:300]
        row.isp = (isp or "")[:200]
        row.linked_at = db.utcnow()
        if row.status != status:
            row.status = status
            row.decided_at = db.utcnow() if status != "pending" else None
    return status


def decide(username: str, status: str, note: str = "") -> object:
    with db.Session.begin() as s:
        row = s.scalars(select(GatewayRequest).where(GatewayRequest.username == username)).first()
        if row is None:
            return None
        row.status = status
        if status == "rejected":
            db.set_setting(f"gw_num:{username}", "")      # rejected people keep no member ID
            compact_numbers()
        row.note = (note or "")[:300]
        row.decided_at = db.utcnow() if status != "pending" else None
        s.flush()
        s.expunge(row)
    if status == "approved" and row.discord_user_id:
        grant_member_access(row.discord_user_id, row.discord_name)
    return row


def delete(username: str) -> None:
    with db.Session.begin() as s:
        row = s.scalars(select(GatewayRequest).where(GatewayRequest.username == username)).first()
        if row is not None:
            s.delete(row)


def grant_member_access(uid: int, name: str) -> None:
    """Approved members also get the prompt registration the member tools check, on every saved server
    (or on server 0 when no server is saved)."""
    gids = sorted(db.allowed_guild_ids()) or [0]
    for gid in gids:
        reg, _ = db.register_user(gid, uid, name or str(uid))
        if reg.status != "approved":
            db.set_registration_status(reg.id, "approved")


def status_for(username: str, uid: int) -> str:
    """'approved' / 'pending' / 'rejected' / 'nolink' for a website account.
    Accounts approved under the old bot system (Discord-linked and registered) count as approved."""
    if uid and uid in owner_ids():
        return "approved"
    if not uid:
        return "nolink"   # strict: no Discord ID linked = cannot enter, no exceptions
    row = get(username)
    if row is not None and row.discord_user_id:
        if int(row.discord_user_id) != int(uid):
            return "nolink"   # approved row belongs to a different Discord ID
        return row.status
    # Older account linked through the bot: keep it working if it was approved back then.
    if any(db.is_registered_approved(g, uid) for g in (db.allowed_guild_ids() or {0})):
        return "approved"
    return "pending"


def gateway_guild() -> int:
    gids = sorted(db.allowed_guild_ids())
    return gids[0] if gids else 0


# ------------------------- settings -------------------------
def invite_url() -> str:
    return (db.get_setting(INVITE_KEY, "") or "").strip()


def client_id() -> str:
    return (os.getenv("DISCORD_CLIENT_ID", "").strip() or db.get_setting(CLIENT_ID_KEY, "") or "").strip()


def client_secret() -> str:
    return (os.getenv("DISCORD_CLIENT_SECRET", "").strip() or db.get_setting(CLIENT_SECRET_KEY, "") or "").strip()


def oauth_ready() -> bool:
    return bool(client_id() and client_secret())


def redirect_uri(site_url: str) -> str:
    return (PUBLIC_URL or site_url).rstrip("/") + "/gateway/discord/callback"


# ------------------------- Discord OAuth2 -------------------------
def authorize_url(site_url: str, state: str, join: bool = False) -> str:
    q = urllib.parse.urlencode({
        "client_id": client_id(), "response_type": "code",
        "scope": "identify role_connections.write" + (" guilds.join" if join else ""),
        "redirect_uri": redirect_uri(site_url), "state": state, "prompt": "consent",
    })
    return "https://discord.com/oauth2/authorize?" + q


def _http_json(url: str, data: dict | None = None, headers: dict | None = None) -> dict:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    h = {"User-Agent": "DiscordBot (https://github.com/devid003/david_5522, 1.1)", "Accept": "application/json"}
    h.update(headers or {})
    if body is not None:
        h["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read(65536).decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise RuntimeError("Discord is busy right now (429). Try again in a few minutes.")
        raise RuntimeError(f"Discord answered {e.code}.")


def exchange_code(code: str, site_url: str) -> dict:
    """Trade the OAuth code for the Discord user. Returns {id, name, avatar, token}."""
    try:
        tok = _http_json(DISCORD_API + "/oauth2/token", data={
            "client_id": client_id(), "client_secret": client_secret(), "grant_type": "authorization_code",
            "code": code, "redirect_uri": redirect_uri(site_url)})
    except RuntimeError as e:
        if "401" in str(e):
            log.warning("Gateway: Discord rejected the Client ID / Client Secret (401)")
            raise RuntimeError("the website's Discord settings are wrong (Client ID or Client Secret). "
                               "Please tell the owner.")
        raise
    access = tok.get("access_token")
    if not access:
        raise RuntimeError("Discord did not return a login token.")
    me = _http_json(DISCORD_API + "/users/@me", headers={"Authorization": "Bearer " + access})
    uid = int(me.get("id") or 0)
    if not uid:
        raise RuntimeError("Discord did not return your account.")
    name = me.get("global_name") or me.get("username") or str(uid)
    if me.get("username") and me.get("global_name") and me["username"] != me["global_name"]:
        name = f"{me['global_name']} (@{me['username']})"
    avatar = (f"https://cdn.discordapp.com/avatars/{uid}/{me['avatar']}.png?size=128"
              if me.get("avatar") else "")
    pg = me.get("primary_guild") or me.get("clan") or {}
    tag = str(pg.get("tag") or "") if pg.get("identity_enabled", True) is not False else ""
    return {"id": uid, "name": name[:200], "avatar": avatar, "token": tok, "username": (me.get("username") or "")[:40],
            "tag": tag[:12], "tag_guild": str(pg.get("identity_guild_id") or "")}


# ------------------------- IP location -------------------------
def geolocate(ip: str) -> dict:
    """City / region / country / ISP for a public IP. Empty dict if it can't be found."""
    try:
        if not ipaddress.ip_address(ip).is_global:
            return {}
    except ValueError:
        return {}

    def fetch(url):
        req = urllib.request.Request(url, headers={"User-Agent": "DabidBots-IP-Locator/1.1",
                                                   "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read(16000).decode("utf-8"))
    try:
        d = fetch("https://ipwho.is/" + ip)
        if d.get("success"):
            conn = d.get("connection") or {}
            return {"city": d.get("city"), "region": d.get("region"), "country": d.get("country"),
                    "isp": conn.get("isp") or conn.get("org") or ""}
    except Exception as exc:  # noqa: BLE001
        log.warning("ipwho.is failed: %s", exc)
    try:
        d = fetch("https://ipapi.co/" + ip + "/json/")
        if not d.get("error"):
            return {"city": d.get("city"), "region": d.get("region"),
                    "country": d.get("country_name") or d.get("country"), "isp": d.get("org") or ""}
    except Exception as exc:  # noqa: BLE001
        log.warning("ipapi.co failed: %s", exc)
    return {}


def location_text(geo: dict) -> str:
    return ", ".join(str(x) for x in (geo.get("city"), geo.get("region"), geo.get("country")) if x)


# ------------------------- access codes (moved from the old bot's security module) -------------------------
_CODE_KEY = (os.getenv("SECRET_KEY") or "dabid-bots-code-key").encode()
ACCESS_CODE_TTL = 180


def hash_code(code: str) -> str:
    return hmac.new(_CODE_KEY, code.encode(), hashlib.sha256).hexdigest()


def normalize_access_code(code: str) -> str:
    norm = "".join(ch for ch in (code or "").upper() if ch.isalnum())
    if norm.startswith("DAVD5522"):
        norm = "DAVID5522" + norm[len("DAVD5522"):]
    return norm


def new_access_code_sync(label: str, guild_id: int, for_uid: int = 0) -> str:
    code = "DAVID_5522-" + f"{secrets.randbelow(10**8):08d}"
    db.add_access_code(hash_code(normalize_access_code(code)), label, guild_id, for_uid)
    return code


def redeem_access_code_sync(code: str, uid: int, name: str, guild_id: int, ip_address: str = ""):
    norm = normalize_access_code(code)
    if len(norm) < 8:
        return (False, "Enter the full code the admin gave you (for example DAVID_5522-48271935).", 0)
    if uid not in OWNER_IDS and db.is_registered_approved(guild_id, uid):
        return (False, "You already have access - you don't need to redeem another code.", 0)
    ch = hash_code(norm)
    status = db.redeem_access_code(ch, uid, name, max_age_seconds=ACCESS_CODE_TTL, ip_address=ip_address)
    if status == "wrong_user":
        return (False, "This code isn't for your Discord account. Ask the admin for your own code.", 0)
    if status == "expired":
        return (False, "That code expired - codes work for 3 minutes after the admin makes them. "
                       "Ask the admin for a fresh code.", 0)
    if status != "ok":
        return (False, "That code is invalid or was already used. Contact the admin to get your own code.", 0)
    reg, _ = db.register_user(guild_id, uid, name)
    db.set_registration_status(reg.id, "approved")
    db.set_access_code_number(ch, reg.number)
    suffix = norm[-4:] if len(norm) >= 4 else "****"
    masked = f"DAVID_5522-****{suffix}" if norm.startswith("DAVID5522") else f"SYND-****-****-{suffix}"
    try:
        db.add_redeem_log(guild_id, uid, name, masked, reg.number, ip_address)
    except Exception:
        log.exception("Could not save redeem log for user %s", uid)
    return (True, f"Unlocked! You're {name} ID{reg.number:04d}.", reg.number)


# ------------------------- inviter, bans, one account per device + network -------------------------
class GatewayInvite(db.Base):
    """Who invited this website account (checked against approved members on /join)."""
    __tablename__ = "gateway_invites"
    username: Mapped[str] = mapped_column(String(40), primary_key=True)
    inviter_uid: Mapped[int] = mapped_column(BigInteger, default=0, index=True)
    inviter_name: Mapped[str] = mapped_column(String(200), default="")
    inviter_username: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class GatewayBan(db.Base):
    __tablename__ = "gateway_bans"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    discord_user_id: Mapped[int] = mapped_column(BigInteger, default=0, index=True)
    username: Mapped[str] = mapped_column(String(40), default="", index=True)
    discord_name: Mapped[str] = mapped_column(String(200), default="")
    reason: Mapped[str] = mapped_column(String(400), default="")
    discord_result: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class SignupDevice(db.Base):
    """The device and network each website account was created on."""
    __tablename__ = "signup_devices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(40), index=True)
    device_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    ip_address: Mapped[str] = mapped_column(String(64), default="", index=True)
    device: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


def _norm(s: str) -> str:
    return "".join(ch for ch in (s or "").lower().lstrip("@") if ch.isalnum() or ch in "._")


def _owner_inviter(uid: int):
    """The owner as an inviter, even with no approved gateway row (the owner
    never goes through approval, so he has no row to find)."""
    from types import SimpleNamespace
    try:
        u = db.get_web_user_by_discord(uid)
    except Exception:  # noqa: BLE001 - owner inviter must work even if lookup fails
        u = None
    return SimpleNamespace(username=(u.username if u else "owner"),
                           discord_user_id=uid,
                           discord_name=(getattr(u, "discord_name", "") or "Owner"))


def find_inviter(text: str):
    """An approved member matching a Discord ID, @username or display name. None if not found.
    The owner always counts: his own ID / username works as inviter."""
    t = (text or "").strip().strip("<@!>")
    if not t:
        return None
    owners = owner_ids()
    if t.isdigit():
        if int(t) in owners:
            return _owner_inviter(int(t))
        rows = list_requests("approved", 100000)
        return next((r for r in rows if str(r.discord_user_id) == t), None)
    n = _norm(t)
    if len(n) < 2:
        return None
    for uid in owners:                      # owner's username / display name
        u = db.get_web_user_by_discord(uid)
        names = {_norm(getattr(u, "username", "")), _norm(getattr(u, "discord_name", "")),
                 _norm(db.get_setting("owner_member", ""))}
        if n in names - {""}:
            return _owner_inviter(uid)
    rows = list_requests("approved", 100000)
    for r in rows:
        name = r.discord_name or ""
        handle = name.split("(@")[-1].rstrip(")") if "(@" in name else name
        if n in (_norm(handle), _norm(name.split(" (@")[0]), _norm(r.username)):
            return r
    return None


INVITE_COOLDOWN = 24 * 3600


class SignupCooldown(db.Base):
    """One wrong-inviter sign-up lock: this device and network wait 24 hours."""
    __tablename__ = "signup_cooldowns"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    ip_address: Mapped[str] = mapped_column(String(64), default="", index=True)
    device: Mapped[str] = mapped_column(String(120), default="")
    tried_username: Mapped[str] = mapped_column(String(60), default="")
    tried_inviter: Mapped[str] = mapped_column(String(100), default="")
    until: Mapped[float] = mapped_column(db.Float if hasattr(db, "Float") else BigInteger, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


def _old_left(device_hash: str, ip: str) -> int:
    """Locks saved the old way (in settings, device ones under hashed keys). A 'reset all' lifts them too."""
    now, left = time.time(), 0
    try:
        reset_at = float(db.get_setting("invcd_reset_at", "0") or 0)
    except ValueError:
        reset_at = 0
    for key in (f"invcd:d:{device_hash}" if device_hash else "", f"invcd:i:{ip}" if ip else ""):
        if not key:
            continue
        try:
            until = float(db.get_setting(key, "0") or 0)
        except ValueError:
            continue
        if until - INVITE_COOLDOWN <= reset_at:      # started before the last "reset all"
            continue
        left = max(left, int(until - now))
    return max(0, left)


def cooldown_left(device_hash: str, ip: str) -> int:
    now = time.time()
    with db.Session() as s:
        conds = []
        if device_hash:
            conds.append(SignupCooldown.device_hash == device_hash)
        if ip:
            conds.append(SignupCooldown.ip_address == ip)
        best = 0
        if conds:
            from sqlalchemy import or_
            for r in s.scalars(select(SignupCooldown).where(or_(*conds), SignupCooldown.until > now)):
                best = max(best, int(r.until - now))
    return max(best, _old_left(device_hash, ip))


def start_cooldown(device_hash: str, ip: str, device: str = "", username: str = "", inviter: str = "") -> None:
    with db.Session.begin() as s:
        s.add(SignupCooldown(device_hash=device_hash or "", ip_address=ip or "", device=(device or "")[:120],
                             tried_username=(username or "")[:60], tried_inviter=(inviter or "")[:100],
                             until=int(time.time() + INVITE_COOLDOWN)))


def list_cooldowns() -> list:
    now = time.time()
    with db.Session() as s:
        rows = list(s.scalars(select(SignupCooldown).where(SignupCooldown.until > now).order_by(SignupCooldown.id.desc())))
        for r in rows:
            s.expunge(r)
    return [{"id": r.id, "device": r.device, "ip": r.ip_address, "user": r.tried_username, "inviter": r.tried_inviter,
             "left": int(r.until - now), "at": r.created_at} for r in rows]


def active_cooldowns() -> int:
    return len(list_cooldowns())


def _clear_old(device_hash: str, ip: str) -> None:
    for key in ([f"invcd:d:{device_hash}"] if device_hash else []) + ([f"invcd:i:{ip}"] if ip else []):
        if db.get_setting(key, ""):
            db.set_setting(key, "0")


def clear_cooldown(cid: int) -> dict | None:
    """Lift one lock (and the same device / network's other locks)."""
    with db.Session.begin() as s:
        r = s.get(SignupCooldown, cid)
        if r is None:
            return None
        info = {"user": r.tried_username, "device": r.device}
        dev, ip = r.device_hash, r.ip_address
        for x in s.scalars(select(SignupCooldown).where((SignupCooldown.device_hash == dev) | (SignupCooldown.ip_address == ip))):
            x.until = 0
    _clear_old(dev, ip)
    return info


def clear_cooldowns() -> int:
    """Lifts every sign-up cooldown (does NOT touch bans)."""
    from sqlalchemy import delete as _del, update as _upd
    with db.Session.begin() as s:
        n = s.execute(_upd(SignupCooldown).where(SignupCooldown.until > time.time()).values(until=0)).rowcount or 0
        s.execute(_del(db.Setting).where(db.Setting.key.like("invcd:%")))
    db.set_setting("invcd_reset_at", str(time.time()))    # also lifts old locks stored under hashed keys
    return n


def clear_cooldowns_for(username: str, uid: int = 0) -> int:
    """Lifts the sign-up cooldown on every device / network this person used (bans untouched)."""
    n = 0
    nets = known_networks(username, uid)
    with db.Session.begin() as s:
        for net in nets:
            for x in s.scalars(select(SignupCooldown).where(SignupCooldown.until > time.time())):
                if (net.get("ip") and x.ip_address == net["ip"]) or (net.get("device_hash") and x.device_hash == net["device_hash"]):
                    x.until = 0
                    n += 1
    for net in nets:
        _clear_old(net.get("device_hash", ""), net.get("ip", ""))
    return n


def save_inviter(username: str, row) -> None:
    with db.Session.begin() as s:
        s.merge(GatewayInvite(username=username, inviter_uid=int(row.discord_user_id or 0),
                              inviter_name=(row.discord_name or "")[:200], inviter_username=row.username[:40]))


def inviter_of(username: str):
    with db.Session() as s:
        return s.get(GatewayInvite, username)


def web_inviters() -> dict:
    """Discord ID -> [inviter name, inviter Discord ID] for everyone who signed up on the website."""
    out = {}
    with db.Session() as s:
        invs = {i.username: i for i in s.scalars(select(GatewayInvite))}
        for r in s.scalars(select(GatewayRequest).where(GatewayRequest.discord_user_id != 0)):
            i = invs.get(r.username)
            if i is not None:
                out[str(r.discord_user_id)] = [i.inviter_name or i.inviter_username or "", str(i.inviter_uid or "")]
            else:
                out[str(r.discord_user_id)] = ["", ""]
    return out


def invites_map() -> dict:
    with db.Session() as s:
        return {r.username: r for r in s.scalars(select(GatewayInvite))}


def record_signup(username: str, device_hash: str, ip: str, device: str) -> None:
    with db.Session.begin() as s:
        s.add(SignupDevice(username=username, device_hash=device_hash, ip_address=(ip or "")[:64],
                           device=(device or "")[:200]))


def accounts_on(device_hash: str, ip: str) -> list[str]:
    """Website accounts already made on this device or this network (not counting banned/removed ones)."""
    names = set()
    with db.Session() as s:
        if device_hash:
            names |= set(s.scalars(select(SignupDevice.username).where(SignupDevice.device_hash == device_hash)))
        if ip:
            names |= set(s.scalars(select(SignupDevice.username).where(SignupDevice.ip_address == ip)))
            names |= set(s.scalars(select(GatewayRequest.username).where(GatewayRequest.ip_address == ip)))
    return sorted(n for n in names if db.get_web_user(n) is not None)


def device_accounts(device_hash: str) -> list[str]:
    """Accounts made in this exact browser (device cookie). This is the only
    signup duplicate signal strong enough to block on: an IP address alone is
    shared by whole households and mobile-carrier NAT pools, and a hardware
    fingerprint alone matches every phone of the same model nearby, so after
    the database reset those two were hardware-banning brand-new members who
    had done nothing but re-register on shared WiFi / carrier data."""
    if not device_hash:
        return []
    with db.Session() as s:
        names = set(s.scalars(select(SignupDevice.username).where(SignupDevice.device_hash == device_hash)))
    return sorted(n for n in names if db.get_web_user(n) is not None)


def known_networks(username: str, uid: int = 0) -> list:
    """Every IP / device we know for a website account or Discord ID: [{ip, location, isp, device, device_hash, seen}]."""
    out, seen = [], set()
    names = {username} if username else set()
    with db.Session() as s:
        if uid:
            names |= {r.username for r in s.scalars(select(GatewayRequest).where(GatewayRequest.discord_user_id == int(uid)))}
        for n in names:
            r = s.scalar(select(GatewayRequest).where(GatewayRequest.username == n))
            if r is not None and r.ip_address and r.ip_address not in seen:
                seen.add(r.ip_address)
                out.append({"ip": r.ip_address, "location": r.location or "", "isp": r.isp or "", "device": "",
                            "device_hash": "", "seen": "Discord link"})
            for d in s.scalars(select(SignupDevice).where(SignupDevice.username == n)):
                key = d.ip_address + "|" + d.device_hash
                if key in seen:
                    continue
                seen.add(key)
                out.append({"ip": d.ip_address, "location": "", "isp": "", "device": d.device, "device_hash": d.device_hash,
                            "seen": "account made"})
    return out


def signup_info() -> dict:
    with db.Session() as s:
        rows = list(s.scalars(select(SignupDevice).order_by(SignupDevice.id)))
    out = {}
    for r in rows:
        out.setdefault(r.username, r)
    return out


def duplicates_of(username: str) -> list[str]:
    """Other accounts that share a device or network with this one."""
    info = signup_info().get(username)
    req = get(username)
    found = set()
    if info is not None:
        found |= set(accounts_on(info.device_hash, info.ip_address))
    if req is not None and req.ip_address:
        found |= set(accounts_on("", req.ip_address))
    found.discard(username)
    return sorted(found)


def tag_ban_cfg(raw: str) -> dict:
    try:
        c = json.loads(raw or "{}")
    except ValueError:
        c = {}
    return {"on": bool(c.get("on")), "tags": [str(t)[:22] for t in (c.get("tags") or [])][:100],
            "any_other": bool(c.get("any_other")), "action": "kick" if c.get("action") == "kick" else "ban",
            "skip_approved": c.get("skip_approved", True) is not False}


def blocked_tag(me: dict, own_guild: str) -> str:
    """The server tag this Discord account wears when the owner's tag ban blocks it, else ''."""
    cfg, tag, gid = tag_ban_cfg(db.get_setting("gw_tag_ban", "{}")), str(me.get("tag") or ""), str(me.get("tag_guild") or "")
    if not cfg["on"] or not tag or gid == str(own_guild or ""):
        return ""
    listed = {t.lower() for t in cfg["tags"]}
    return tag if cfg["any_other"] or tag.lower() in listed or gid in listed else ""


def is_banned(uid: int = 0, username: str = "") -> bool:
    with db.Session() as s:
        q = select(func.count()).select_from(GatewayBan)
        if uid and username:
            q = q.where((GatewayBan.discord_user_id == uid) | (GatewayBan.username == username))
        elif uid:
            q = q.where(GatewayBan.discord_user_id == uid)
        elif username:
            q = q.where(GatewayBan.username == username)
        else:
            return False
        return (s.scalar(q) or 0) > 0


def add_ban(uid: int, username: str, name: str, reason: str) -> int:
    with db.Session.begin() as s:
        b = GatewayBan(discord_user_id=uid, username=(username or "")[:40], discord_name=(name or "")[:200],
                       reason=(reason or "")[:400])
        s.add(b)
        s.flush()
        bid = b.id
    if username:
        db.set_setting(f"gw_num:{username}", "")          # banned people keep no member ID
        compact_numbers()
    return bid


def set_ban_result(bid: int, text: str) -> None:
    with db.Session.begin() as s:
        b = s.get(GatewayBan, bid)
        if b:
            b.discord_result = (text or "")[:300]


def remove_ban(bid: int):
    with db.Session.begin() as s:
        b = s.get(GatewayBan, bid)
        if b is None:
            return None
        s.delete(b)
        s.flush()
        s.expunge(b)
        return b


def list_bans() -> list:
    with db.Session() as s:
        return list(s.scalars(select(GatewayBan).order_by(GatewayBan.created_at.desc())))


def search_linked(text: str):
    """Any linked request whose Discord name contains this text (any status)."""
    t = (text or "").lower().lstrip("@").strip()
    if len(t) < 2:
        return None
    with db.Session() as s:
        return s.scalars(select(GatewayRequest).where(func.lower(GatewayRequest.discord_name).contains(t))).first()


def unlinked() -> list:
    """Website accounts that were made but never linked to Discord (they can't open anything yet), newest first."""
    hide = db.get_setting("owner_member", "")
    with db.Session() as s:
        have = set(s.scalars(select(GatewayRequest.username).where(GatewayRequest.discord_user_id != 0)))
        users = [u for u in s.scalars(select(db.WebUser).where(func.coalesce(db.WebUser.discord_user_id, 0) == 0)
                                      .order_by(db.WebUser.created_at.desc())) if u.username not in have and u.username != hide]
        dev = {}
        for d in s.scalars(select(SignupDevice).order_by(SignupDevice.id)):
            dev[d.username] = d
        out = []
        for u in users:
            inv, d = s.get(GatewayInvite, u.username), dev.get(u.username)
            out.append({"username": u.username, "at": u.created_at, "active": u.active, "device": d.device if d else "",
                        "ip": d.ip_address if d else "", "inviter": (inv.inviter_name or inv.inviter_username) if inv else ""})
        return out


def rename_signup(old: str, new: str) -> bool:
    """Rename a brand-new, still-unlinked website account to the exact Discord
    username its owner just proved by OAuth (a typo at sign-up, e.g. an extra
    letter). Password, inviter and device records move with it, so linking
    continues in the same flow instead of deleting the account and sending
    the member back to /join to start over (the loop in Dave's video).
    False when the correct name is already taken by another account."""
    old, new = (old or "").strip(), (new or "").strip()[:40]
    if not old or not new or old.lower() == new.lower():
        return False
    with db.Session.begin() as s:
        u = s.scalars(select(db.WebUser).where(db.WebUser.username == old)).first()
        if u is None or int(u.discord_user_id or 0):
            return False
        taken = s.scalars(select(db.WebUser).where(
            db.func.lower(db.WebUser.username) == new.lower(), db.WebUser.id != u.id)).first()
        if taken is not None:
            return False
        u.username = new
        for model in (GatewayRequest, SignupDevice, HwSeen):
            for r in s.scalars(select(model).where(model.username == old)):
                r.username = new
        inv = s.get(GatewayInvite, old)
        if inv is not None and s.get(GatewayInvite, new) is None:
            s.add(GatewayInvite(username=new, inviter_uid=inv.inviter_uid,
                                inviter_name=inv.inviter_name, inviter_username=inv.inviter_username,
                                created_at=inv.created_at))
            s.delete(inv)
        tok = s.get(GatewayToken, old)
        if tok is not None and s.get(GatewayToken, new) is None:
            s.add(GatewayToken(username=new, discord_user_id=tok.discord_user_id, access=tok.access,
                               refresh=tok.refresh, expires_at=tok.expires_at, synced=tok.synced))
            s.delete(tok)
        return True


def forget_signup(username: str) -> None:
    """Remove the device/network record of an account that was deleted, so that person can sign up again."""
    from sqlalchemy import delete as _del
    with db.Session.begin() as s:
        for r in s.scalars(select(SignupDevice).where(SignupDevice.username == username)):
            s.delete(r)
        s.execute(_del(HwSeen).where(HwSeen.username == username, HwSeen.banned == 0))
        inv = s.get(GatewayInvite, username)
        if inv is not None:
            s.delete(inv)


# ------------------------- device / network bans (bypass attempts) -------------------------
class DeviceBan(db.Base):
    """A banned phone/browser (device cookie) and/or network (IP). Every account is blocked from it."""
    __tablename__ = "device_bans"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    ip_address: Mapped[str] = mapped_column(String(64), default="", index=True)
    username: Mapped[str] = mapped_column(String(40), default="")
    discord_user_id: Mapped[int] = mapped_column(BigInteger, default=0)
    device: Mapped[str] = mapped_column(String(200), default="")
    reason: Mapped[str] = mapped_column(String(400), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class HwSeen(db.Base):
    """A hardware ID (graphics chip, screen, cores… from hw.js) seen with an account, or banned.
    It only counts together with the same network area, so two people with the same phone model elsewhere don't clash."""
    __tablename__ = "hw_seen"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    hwid: Mapped[str] = mapped_column(String(64), index=True)
    username: Mapped[str] = mapped_column(String(40), default="", index=True)
    net: Mapped[str] = mapped_column(String(64), default="", index=True)
    banned: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(String(400), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


db.safe_create_all(tables=[HwSeen.__table__])


def net_of(ip: str) -> str:
    """The network area: first 3 parts of an IPv4 address, first 3 groups of an IPv6 one."""
    ip = (ip or "").strip()
    return ":".join(ip.split(":")[:3]) if ":" in ip else ".".join(ip.split(".")[:3])


def hw_record(hwid: str, username: str, ip: str, banned: bool = False, reason: str = "") -> None:
    if not hwid or not (username or banned):
        return
    n = net_of(ip)
    with db.Session.begin() as s:
        if not banned and s.scalar(select(HwSeen.id).where(HwSeen.hwid == hwid, HwSeen.username == username, HwSeen.net == n)):
            return
        s.add(HwSeen(hwid=hwid, username=(username or "")[:40], net=n[:64], banned=1 if banned else 0, reason=(reason or "")[:400]))


def hw_accounts(hwid: str, ip: str) -> list:
    """Accounts already made on the same hardware in the same network area."""
    if not hwid:
        return []
    with db.Session() as s:
        names = set(s.scalars(select(HwSeen.username).where(HwSeen.hwid == hwid, HwSeen.net == net_of(ip), HwSeen.banned == 0)))
    return sorted(n for n in names if n and db.get_web_user(n) is not None)


def hw_ban_reason(hwid: str, ip: str) -> str:
    if not hwid:
        return ""
    with db.Session() as s:
        return s.scalar(select(HwSeen.reason).where(HwSeen.hwid == hwid, HwSeen.net == net_of(ip), HwSeen.banned == 1)
                        .order_by(HwSeen.id.desc()).limit(1)) or ""


def hw_unban(username: str) -> None:
    from sqlalchemy import delete
    if username:
        with db.Session.begin() as s:
            s.execute(delete(HwSeen).where(HwSeen.username == username, HwSeen.banned == 1))


_DEVBAN_CACHE = {"at": 0.0, "dev": set(), "ip": set()}


def _devban_sets() -> tuple[set, set]:
    if time.time() - _DEVBAN_CACHE["at"] > 15:
        with db.Session() as s:
            rows = s.execute(select(DeviceBan.device_hash, DeviceBan.ip_address)).all()
        _DEVBAN_CACHE.update(at=time.time(), dev={d for d, _ in rows if d}, ip={i for _, i in rows if i})
    return _DEVBAN_CACHE["dev"], _DEVBAN_CACHE["ip"]


def device_ban_reason(device_hash: str, ip: str) -> str:
    """Why this device / network is banned ('' when it isn't)."""
    if not is_device_banned(device_hash, ip):
        return ""
    with db.Session() as s:
        q = select(DeviceBan.reason).order_by(DeviceBan.id.desc())
        conds = []
        if device_hash:
            conds.append(DeviceBan.device_hash == device_hash)
        if ip:
            conds.append(DeviceBan.ip_address == ip)
        from sqlalchemy import or_
        r = s.scalar(q.where(or_(*conds)).limit(1)) if conds else None
    return r or "banned"


def is_device_banned(device_hash: str, ip: str) -> bool:
    dev, ips = _devban_sets()
    return bool((device_hash and device_hash in dev) or (ip and ip in ips))


def ban_device(device_hash: str, ip: str, username: str, uid: int, device: str, reason: str) -> int:
    with db.Session.begin() as s:
        b = DeviceBan(device_hash=device_hash or "", ip_address=(ip or "")[:64], username=(username or "")[:40],
                      discord_user_id=int(uid or 0), device=(device or "")[:200], reason=(reason or "")[:400])
        s.add(b)
        s.flush()
        bid = b.id
    _DEVBAN_CACHE["at"] = 0
    return bid


def list_device_bans() -> list:
    with db.Session() as s:
        return list(s.scalars(select(DeviceBan).order_by(DeviceBan.created_at.desc())))


def remove_device_bans_of(username: str, uid: int) -> int:
    """Lift every hardware ban made for this account / Discord ID."""
    from sqlalchemy import delete, or_
    conds = []
    if username:
        conds.append(DeviceBan.username == username)
    if uid:
        conds.append(DeviceBan.discord_user_id == int(uid))
    if not conds:
        return 0
    with db.Session.begin() as s:
        n = s.execute(delete(DeviceBan).where(or_(*conds))).rowcount or 0
    hw_unban(username)
    _DEVBAN_CACHE["at"] = 0
    return n


def unban_part(bid: int, part: str):
    """Lift only the hardware (device) part or only the IP part of a ban. Nothing left: the ban is gone."""
    with db.Session.begin() as s:
        b = s.get(DeviceBan, bid)
        if b is None:
            return None
        if part == "hw":
            b.device_hash = ""
            hw_unban(b.username)
        elif part == "ip":
            b.ip_address = ""
        out = (b.device, b.ip_address, b.device_hash, int(b.discord_user_id or 0))
        if not b.device_hash and not b.ip_address:
            hw_unban(b.username)
            s.delete(b)
    _DEVBAN_CACHE["at"] = 0
    return out


def remove_device_ban(bid: int):
    with db.Session.begin() as s:
        b = s.get(DeviceBan, bid)
        if b is None:
            return None
        s.delete(b)
        s.flush()
        s.expunge(b)
    hw_unban(b.username)
    _DEVBAN_CACHE["at"] = 0
    return b


def clear_false_signup_bans() -> int:
    """One-time cleanup after the database reset: a duplicate SIGN-UP ATTEMPT
    used to create a permanent hardware + IP ban (and a Discord kick) on
    IP-address or hardware-model matches alone, so new members re-registering
    on shared WiFi / carrier NAT were banned before they ever got in. Those
    bans are lifted here; real bans (banned Discord returning, tag ban, owner
    pressing Hardware ban, a member linking a Discord that belongs to another
    account) are untouched.

    v2 also lifts the owner's own "second account" link ban: the auto-created
    placeholder "owner" account held his Discord ID, so linking that Discord
    to his real account hardware-banned his own device, and v1 missed the
    HwSeen row (its reason starts "Tried to link Discord <owner id>", not
    "Tried to make a second account"). Owner bans of every kind are lifted:
    the owner can never be banned. Runs once per version, flagged in
    settings; if the DB is down it simply retries on the next start."""
    if db.get_setting("false_signup_ban_cleanup_v2", "") == "1":
        return 0
    from sqlalchemy import delete, or_
    owners = owner_ids()
    with db.Session.begin() as s:
        conds = [DeviceBan.reason.like("Tried to make a second account%")]
        hw_conds = [HwSeen.reason.like("Tried to make a second account%")]
        for oid in owners:
            conds.append(DeviceBan.discord_user_id == oid)
            conds.append(DeviceBan.reason.like(f"Tried to link Discord {oid}%"))
            hw_conds.append(HwSeen.reason.like(f"Tried to link Discord {oid}%"))
        n = s.execute(delete(DeviceBan).where(or_(*conds))).rowcount or 0
        m = s.execute(delete(HwSeen).where(HwSeen.banned == 1, or_(*hw_conds))).rowcount or 0
        g = 0
        if owners:
            g = s.execute(delete(GatewayBan).where(
                GatewayBan.discord_user_id.in_(owners))).rowcount or 0
    db.set_setting("false_signup_ban_cleanup_v2", "1")
    _DEVBAN_CACHE["at"] = 0
    if n or m or g:
        log.info("False signup-ban cleanup v2: lifted %s device ban(s), %s hardware ban(s), %s gateway ban(s)",
                 n, m, g)
    return int(n) + int(m) + int(g)

def discord_ids_on(device_hash: str, ip: str) -> list[int]:
    """Discord IDs of the accounts already made on this device / network (to DM them about a ban)."""
    out = []
    for name in accounts_on(device_hash, ip):
        u = db.get_web_user(name)
        if u is not None and int(u.discord_user_id or 0):
            out.append(int(u.discord_user_id))
    return out


def joined(username: str) -> int:
    """The Discord ID this account joined the server with through the website (0 = not yet). Can't be changed."""
    v = db.get_setting(f"gw_joined:{username}", "")
    return int(v) if v.isdigit() else 0


def set_joined(username: str, uid: int) -> None:
    db.set_setting(f"gw_joined:{username}", str(uid))
    db.set_setting(f"gw_joined_at:{username}", dt.datetime.now(dt.timezone.utc).isoformat())


# ------------------------- member ID numbers + server nicknames ("David ID001") -------------------------
NICK_FORMAT_KEY = "gw_nick_format"
DEFAULT_NICK_FORMAT = "{name} ID{num}"


def member_number(username: str) -> int:
    """A permanent member number (1, 2, 3, ...) given the first time someone is approved."""
    v = db.get_setting(f"gw_num:{username}", "")
    if v.isdigit():
        return int(v)
    row = get(username)
    if is_banned(0, username) or row is None or not row.discord_user_id or status_for(username, int(row.discord_user_id)) != "approved":
        return 0                                          # never give an ID to rejected/banned people
    nxt = int(db.get_setting("gw_num_next", "1") or 1)
    db.set_setting("gw_num_next", str(nxt + 1))
    db.set_setting(f"gw_num:{username}", str(nxt))
    return nxt


def compact_numbers() -> None:
    """Close the gaps left by rejected/banned people: ID007 becomes ID006 when ID006 was taken away.
    Order stays the same; the lowest number in use stays where it is."""
    rows = []
    for u in db.list_web_users(100000):
        v = db.get_setting(f"gw_num:{u.username}", "")
        if v.isdigit():
            rows.append((int(v), u.username))
    rows.sort()
    if not rows:
        db.set_setting("gw_num_next", "1")
        return
    n = rows[0][0]
    for old, name in rows:
        if old != n:
            db.set_setting(f"gw_num:{name}", str(n))
        n += 1
    db.set_setting("gw_num_next", str(n))


def nick_for(username: str, discord_name: str) -> str:
    fmt = db.get_setting(NICK_FORMAT_KEY, "") or DEFAULT_NICK_FORMAT
    base = (discord_name or username).split(" (@")[0].strip() or username
    num = f"{member_number(username):03d}"
    nick = fmt.replace("{num}", num).replace("{username}", username)
    room = 32 - len(nick.replace("{name}", ""))
    return nick.replace("{name}", base[:max(1, room)])[:32]


def server_presence(uid: int):
    """True/False when the bot's member list is fresh enough to trust, else None (can't verify).
    The bot stamps bot_known_at every time it reports who is in the server."""
    try:
        known = set(json.loads(db.get_setting("bot_known_members", "[]") or "[]"))
    except ValueError:
        return None
    at = db.get_setting("bot_known_at", "")
    if not known or not at:
        return None
    try:
        when = dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    if (dt.datetime.now(dt.timezone.utc) - when).total_seconds() > 900:
        return None          # bot quiet too long: its list may be stale, don't lock people out on it
    return str(uid) in known


def in_server(username: str, uid: int) -> bool:
    """Strict: in the owner's Discord server, entered through this website.

    Joining with someone else's invite link does NOT count (the bot removes those
    joins, and being seen in the server by the bot's sync grants nothing here).
    The only way in is approval + "Authorize & join" on the gateway page, which
    is what sets gw_joined. Leaving / being kicked closes access again as soon
    as the bot's fresh member list no longer shows them."""
    if not uid:
        return False
    if uid in OWNER_IDS:
        return True
    if joined(username) != uid:
        return False
    if server_presence(uid) is False:
        # Not in the server any more. Grace right after joining through the
        # website, while the bot's next sync catches up.
        at = db.get_setting(f"gw_joined_at:{username}", "")
        try:
            when = dt.datetime.fromisoformat(at.replace("Z", "+00:00")) if at else None
        except ValueError:
            when = None
        if when is not None:
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.timezone.utc)
            if (dt.datetime.now(dt.timezone.utc) - when).total_seconds() < 900:
                return True
        return False
    return True


def linked_count() -> int:
    with db.Session() as s:
        return s.scalar(select(func.count()).select_from(GatewayRequest).where(GatewayRequest.discord_user_id != 0)) or 0


def nicks_map() -> dict:
    """Discord ID -> server name, for every linked member (the bot applies them on its sync)."""
    out = {}
    for r in list_requests(None, 100000):
        if r.discord_user_id and r.status == "approved":
            out[str(r.discord_user_id)] = nick_for(r.username, r.discord_name)
    return out
