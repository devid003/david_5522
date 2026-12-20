"""Bridge between this website (Render) and the Discord bot on Vercel.

The website never talks to Discord with a bot token. Whenever something must happen in Discord
(give/remove the member role, DM someone, ban, post a log line in a channel) the website sends it
to the Vercel bot. If the bot can't be reached, the job waits in the outbox and the bot picks it up
on its next sync (UptimeRobot pings it every 5 minutes).

Settings (dashboard -> Gateway -> Discord bot (Vercel)), or env:
  BOT_URL        e.g. https://your-bot.vercel.app
  BRIDGE_SECRET  the same long random text on Render and on Vercel
"""
import datetime as dt
import hmac
import json
import logging
import os
import urllib.error
import urllib.request

from sqlalchemy import BigInteger, DateTime, Integer, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

import db

log = logging.getLogger("bridge")

URL_KEY = "bot_url"
SECRET_KEY = "bridge_secret"
ROLE_KEY = "bot_member_role"          # role ID given to approved members
GUILD_KEY = "bot_guild"               # server ID
CH_KEYS = {                           # log channels
    "prompts": "bot_ch_prompts",
    "hopin": "bot_ch_hopin",
    "invites": "bot_ch_invites",
    "tickets": "bot_ch_tickets",      # category ID for ticket channels
    "feedback": "bot_ch_feedback",
    "codes": "bot_ch_codes",
    "videos": "bot_ch_videos",        # every member video: done / failed, with the reason
    "status": "bot_ch_status",        # the bot posts (and keeps updating) the status + Create account panel here
    "verify": "bot_ch_verify",        # the bot posts the one-click Verify button here
}


class Outbox(db.Base):
    __tablename__ = "bot_outbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    action: Mapped[str] = mapped_column(String(30))
    payload: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)   # pending / done / failed
    tries: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow, index=True)


class GuildJoin(db.Base):
    """Members the bot saw join the Discord server, and the invite they most likely used."""
    __tablename__ = "bot_joins"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    discord_user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    discord_name: Mapped[str] = mapped_column(String(200), default="")
    invite_code: Mapped[str] = mapped_column(String(40), default="")
    inviter_id: Mapped[int] = mapped_column(BigInteger, default=0)
    inviter_name: Mapped[str] = mapped_column(String(200), default="")
    joined_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow, index=True)


def setting(key: str, env: str = "") -> str:
    return (db.get_setting(key, "") or (os.getenv(env) if env else "") or "").strip()


def _env_first(key: str, env: str) -> str:
    """Render's environment wins over a value saved on the website (an old or auto-made one caused 401s)."""
    return (os.getenv(env) or "").strip() or (db.get_setting(key, "") or "").strip()


def bot_url() -> str:
    return _env_first(URL_KEY, "BOT_URL").rstrip("/")


def secret() -> str:
    return _env_first(SECRET_KEY, "BRIDGE_SECRET")


def ready() -> bool:
    return bool(bot_url() and len(secret()) >= 16)


def check_secret(given: str) -> bool:
    s = secret()
    return bool(s) and len(s) >= 16 and hmac.compare_digest(str(given or ""), s)


def channel(kind: str) -> str:
    return setting(CH_KEYS[kind])


def _post_to_bot(action: str, payload: dict) -> tuple[bool, str]:
    body = json.dumps({"action": action, **payload}).encode()
    req = urllib.request.Request(bot_url() + "/api/do", data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + secret(),
        "User-Agent": "DabidWebsite/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            res = json.loads(r.read(20000) or b"{}")
        return bool(res.get("ok")), str(res.get("error") or res.get("result") or "")[:300]
    except urllib.error.HTTPError as e:
        try:
            detail = e.read(300).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            detail = ""
        return False, f"bot answered {e.code} {detail[:200]}"
    except Exception as e:  # noqa: BLE001
        return False, f"bot not reachable ({type(e).__name__})"


def send(action: str, **payload) -> tuple[bool, str]:
    """Do something in Discord through the Vercel bot. Saves it in the outbox first, so a job that
    can't be delivered now is retried on the bot's next sync."""
    if not ready():
        return False, "The Discord bot isn't connected yet (Gateway → Discord bot)."
    with db.Session.begin() as s:
        job = Outbox(action=action, payload=json.dumps(payload)[:60000])
        s.add(job)
        s.flush()
        jid = job.id
    ok, msg = _post_to_bot(action, payload)
    # A DM to someone who shares no server with the bot can never work: don't retry it.
    finish(jid, ok, msg, retry=not ok and "mutual guild" not in msg and "50007" not in msg)
    return ok, msg


def finish(jid: int, ok: bool, msg: str, retry: bool = False) -> None:
    with db.Session.begin() as s:
        job = s.get(Outbox, jid)
        if job is None:
            return
        job.tries += 1
        job.result = (msg or "")[:300]
        if ok:
            job.status = "done"
        elif not retry or job.tries >= 6:
            job.status = "failed"


def pending(limit: int = 25) -> list[dict]:
    """Jobs the bot should still do (it does them on its sync)."""
    cutoff = db.utcnow() - dt.timedelta(days=2)
    with db.Session() as s:
        rows = list(s.scalars(select(Outbox).where(Outbox.status == "pending", Outbox.created_at > cutoff)
                              .order_by(Outbox.id).limit(limit)))
    return [{"id": r.id, "action": r.action, **json.loads(r.payload or "{}")} for r in rows]


def recent_jobs(limit: int = 30) -> list:
    with db.Session() as s:
        return list(s.scalars(select(Outbox).order_by(Outbox.id.desc()).limit(limit)))


# ---------- helpers the website uses ----------
def log_line(kind: str, text: str, color: int = 0x5865F2) -> None:
    """Post a log line in the channel picked for this kind of event (if one is set)."""
    ch = channel(kind)
    if ch and ready():
        send("post", channel_id=ch, embed={"description": text[:3900], "color": color,
                                           "timestamp": dt.datetime.now(dt.timezone.utc).isoformat()})


def dm(uid: int, title: str, text: str) -> tuple[bool, str]:
    return send("dm", user_id=str(uid), embed={"title": title[:250], "description": text[:3900], "color": 0x5865F2})


def set_member_role(uid: int, give: bool) -> tuple[bool, str]:
    role, guild = setting(ROLE_KEY), setting(GUILD_KEY)
    if not (role and guild):
        return False, "No member role / server set for the bot."
    return send("add_role" if give else "remove_role", guild_id=guild, user_id=str(uid), role_id=role)


def ban(uid: int, reason: str) -> tuple[bool, str]:
    guild = setting(GUILD_KEY)
    if not guild:
        return False, "No server set for the bot."
    return send("ban", guild_id=guild, user_id=str(uid), reason=reason[:400])


def kick(uid: int, reason: str) -> tuple[bool, str]:
    guild = setting(GUILD_KEY)
    if not guild:
        return False, "No server set for the bot."
    return send("kick", guild_id=guild, user_id=str(uid), reason=reason[:400])


def unban(uid: int) -> tuple[bool, str]:
    guild = setting(GUILD_KEY)
    if not guild:
        return False, "No server set for the bot."
    return send("unban", guild_id=guild, user_id=str(uid))


def record_join(uid: int, name: str, code: str, inviter_id: int, inviter_name: str, joined_at: str = "") -> None:
    try:
        when = dt.datetime.fromisoformat(joined_at.replace("Z", "+00:00")).replace(tzinfo=None) if joined_at else db.utcnow()
    except ValueError:
        when = db.utcnow()
    with db.Session.begin() as s:
        s.add(GuildJoin(discord_user_id=uid, discord_name=name[:200], invite_code=code[:40],
                        inviter_id=inviter_id, inviter_name=inviter_name[:200], joined_at=when))


def recent_joins(limit: int = 100) -> list:
    with db.Session() as s:
        return list(s.scalars(select(GuildJoin).order_by(GuildJoin.joined_at.desc()).limit(limit)))


def call(action: str, _timeout: int = 15, **payload) -> tuple[bool, object]:
    """Ask the bot something and get its full answer back (not queued)."""
    if not ready():
        return False, "The Discord bot isn't connected yet."
    body = json.dumps({"action": action, **payload}).encode()
    req = urllib.request.Request(bot_url() + "/api/do", data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + secret(), "User-Agent": "DabidWebsite/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=_timeout) as r:
            res = json.loads(r.read(400000) or b"{}")
        return bool(res.get("ok")), res.get("result") if res.get("ok") else res.get("error")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            try:
                w = json.loads(e.read(2000) or b"{}")
            except Exception:  # noqa: BLE001
                w = {}
            s = secret()
            return False, (f"bot answered 401: Render secret is {len(s)} characters, Vercel's is "
                           f"{w.get('vercel_secret_length', '?')}, same first 4 letters: {w.get('same_start', '?')}. "
                           + ("Vercel has an old one: redeploy the bot on Vercel." if w.get('vercel_secret_length') else ""))
        return False, f"bot answered {e.code}"
    except Exception as e:  # noqa: BLE001
        return False, f"bot not reachable ({type(e).__name__})"


_CH_CACHE = {"at": 0.0, "guild": "", "list": []}


def channels(force: bool = False) -> tuple[list, str]:
    """Text channels of the server, grouped by category (cached 5 minutes)."""
    import time as _t
    guild = setting(GUILD_KEY)
    if not guild:
        return [], "Save the Server ID first."
    if not force and _CH_CACHE["guild"] == guild and _t.time() - _CH_CACHE["at"] < 300 and _CH_CACHE["list"]:
        return _CH_CACHE["list"], ""
    ok, res = call("channels", guild_id=guild)
    if not ok or not isinstance(res, list):
        return [], str(res)[:200]
    _CH_CACHE.update(at=_t.time(), guild=guild, list=res)
    return res, ""


HIST_KEY = "bot_ping_hist"


def add_ping(ms) -> None:
    """Keep one ping point every ~5 minutes for the last 24 hours (None = offline)."""
    import time as _t
    try:
        hist = json.loads(db.get_setting(HIST_KEY, "[]") or "[]")
    except ValueError:
        hist = []
    now = int(_t.time())
    if hist and now - hist[-1][0] < 55:
        return
    hist.append([now, ms])
    hist = [h for h in hist if now - h[0] <= 86400][-1500:]
    db.set_setting(HIST_KEY, json.dumps(hist))


def ping_history() -> list:
    try:
        return json.loads(db.get_setting(HIST_KEY, "[]") or "[]")
    except ValueError:
        return []


def status_png() -> bytes:
    """Dark line chart of the bot ping (window grows from 1 hour up to 24 hours as data comes in)."""
    import io
    import time as _t
    from PIL import Image, ImageDraw, ImageFont
    W, H, L, R, T, B = 1000, 340, 74, 28, 64, 46
    img = Image.new("RGB", (W, H), (17, 21, 33))
    d = ImageDraw.Draw(img, "RGBA")
    try:
        f_big, f_small = ImageFont.load_default(size=26), ImageFont.load_default(size=17)
    except TypeError:
        f_big = f_small = ImageFont.load_default()
    now = int(_t.time())
    pts = [(t, ms) for t, ms in ping_history() if now - t <= 86400]
    span = min(86400, max(3600, now - pts[0][0] if pts else 3600))
    ok = [ms for _, ms in pts if ms is not None]
    up = (100 * len(ok) / len(pts)) if pts else 0
    cur = pts[-1][1] if pts else None
    label = f"{span // 3600}h" if span >= 3600 else "1h"
    d.text((L, 18), f"Bot ping · last {label}", fill=(242, 245, 252), font=f_big)
    txt = (f"{cur} ms" if cur is not None else "offline") + f"   ·   uptime {up:.0f}%"
    d.text((W - R - 8 * len(txt) - 40, 24), txt, fill=(60, 207, 122) if cur is not None else (255, 128, 128), font=f_small)
    top = max([60] + ok) * 1.25
    for i in range(5):
        y = T + (H - T - B) * i / 4
        d.line([(L, y), (W - R, y)], fill=(37, 48, 73), width=1)
        d.text((10, y - 9), f"{int(top * (1 - i / 4))}ms", fill=(151, 163, 186), font=f_small)
    for k in range(5):
        x = L + (W - L - R) * k / 4
        secs = span * (1 - k / 4)
        lab = "now" if k == 4 else (f"-{secs / 3600:.0f}h" if secs >= 3600 else f"-{secs / 60:.0f}m")
        d.text((x - 16, H - B + 12), lab, fill=(151, 163, 186), font=f_small)
    xy = []
    for t, ms in pts:
        x = L + (W - L - R) * (1 - (now - t) / span)
        if ms is None:
            d.rectangle([x - 2, T, x + 2, H - B], fill=(255, 92, 92, 90))
            if len(xy) > 1:
                d.polygon(xy + [(xy[-1][0], H - B), (xy[0][0], H - B)], fill=(119, 133, 255, 40))
                d.line(xy, fill=(119, 133, 255), width=4, joint="curve")
            xy = []
            continue
        xy.append((x, T + (H - T - B) * (1 - ms / top)))
    if len(xy) > 1:
        d.polygon(xy + [(xy[-1][0], H - B), (xy[0][0], H - B)], fill=(119, 133, 255, 40))
        d.line(xy, fill=(119, 133, 255), width=4, joint="curve")
    if xy:
        x, y = xy[-1]
        d.ellipse([x - 6, y - 6, x + 6, y + 6], fill=(60, 207, 122))
    if not pts:
        d.text((W / 2 - 200, H / 2), "No data yet. The graph fills in over the next minutes.", fill=(151, 163, 186), font=f_small)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def set_nick(uid: int, nick) -> tuple[bool, str]:
    """Change a member's server nickname (None = back to their own Discord name)."""
    guild = setting(GUILD_KEY)
    if not guild:
        return False, "No server set for the bot."
    return send("set_nick", guild_id=guild, user_id=str(uid), nick=nick)
