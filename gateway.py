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

OWNER_IDS = {int(x) for x in os.getenv("OWNER_IDS", "").split(",") if x.strip().isdigit()}
PUBLIC_URL = (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
DISCORD_API = "https://discord.com/api/v10"
INVITE_KEY = "gw_invite_url"
CLIENT_ID_KEY = "gw_client_id"
CLIENT_SECRET_KEY = "gw_client_secret"
PLATFORM_NAME = os.getenv("GATEWAY_PLATFORM_NAME", "Syndicate website")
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
    status = "approved" if uid in OWNER_IDS else "pending"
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
    if uid and uid in OWNER_IDS:
        return "approved"
    row = get(username)
    if row is not None and row.discord_user_id:
        return row.status
    if not uid:
        return "nolink"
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
    return (db.get_setting(CLIENT_ID_KEY, "") or os.getenv("DISCORD_CLIENT_ID", "")).strip()


def client_secret() -> str:
    return (db.get_setting(CLIENT_SECRET_KEY, "") or os.getenv("DISCORD_CLIENT_SECRET", "")).strip()


def oauth_ready() -> bool:
    return bool(client_id() and client_secret())


def redirect_uri(site_url: str) -> str:
    return (PUBLIC_URL or site_url).rstrip("/") + "/gateway/discord/callback"


# ------------------------- Discord OAuth2 -------------------------
def authorize_url(site_url: str, state: str) -> str:
    q = urllib.parse.urlencode({
        "client_id": client_id(), "response_type": "code", "scope": "identify role_connections.write",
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
    return {"id": uid, "name": name[:200], "avatar": avatar, "token": tok}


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
