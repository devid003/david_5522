"""
Anti-spam: stops message spammers and raids.

Per server (dashboard -> Anti-nuke page, "Anti-spam" box):
- Message flood: more than N messages within S seconds from one person.
- Copy-paste spam: the same message sent R times within 60 seconds (any channels).
- Mass mentions: one message that pings M or more people/roles, or tries @everyone / @here.
- Webhook spam: a webhook posting more than 10 messages within 5 seconds gets deleted.
- Raid alert: J or more people joining within 20 seconds.

What happens to a spammer: their recent spam messages are deleted, they get a timeout
for the minutes you choose (Discord's built-in mute), and you get an alert in the
anti-nuke alert channel. Owner, whitelisted people (anti-nuke whitelist), bots and
anyone with Manage Messages / Administrator are never touched.

The bot needs "Moderate Members" (for timeouts), "Manage Messages" (to delete spam)
and "Manage Webhooks" (to remove spamming webhooks).
"""
import asyncio
import datetime as dt
import logging
import time
from collections import defaultdict, deque

import discord

import antinuke
import db
from discord_bot import bot

log = logging.getLogger("antispam")
run = asyncio.to_thread

_msgs: dict = defaultdict(deque)       # (gid, uid) -> deque[(time, channel_id, message_id, text)]
_hooks: dict = defaultdict(deque)      # webhook_id -> deque[time]
_joins: dict = defaultdict(deque)      # gid -> deque[time]
_acted: dict = {}                      # (gid, uid) -> time we last punished
_raid_alerted: dict = {}               # gid -> time of last raid alert
_cache: dict = {}


def cfg_sync(gid: int) -> dict:
    def n(key, d, lo, hi):
        v = db.get_setting(f"{key}:{gid}", str(d))
        return max(lo, min(hi, int(v))) if str(v).isdigit() else d
    return {"on": db.get_setting(f"as_on:{gid}", "0") == "1",
            "msgs": n("as_msgs", 6, 3, 50), "secs": n("as_secs", 5, 2, 60),
            "dupes": n("as_dupes", 4, 2, 20), "mentions": n("as_mentions", 5, 2, 50),
            "timeout": n("as_timeout", 10, 0, 40320), "raid": n("as_raid", 10, 0, 200),
            "everyone": db.get_setting(f"as_everyone:{gid}", "1") == "1"}


async def _cfg(gid: int) -> dict:
    ts, c = _cache.get(gid, (0.0, None))
    if c is None or time.monotonic() - ts > 5:
        c = await run(cfg_sync, gid)
        c["nuke"] = await run(antinuke.cfg_sync, gid)
        _cache[gid] = (time.monotonic(), c)
    return c


def forget_cache(gid: int) -> None:
    _cache.pop(gid, None)


def _exempt(message: discord.Message, cfg: dict) -> bool:
    a = message.author
    g = message.guild
    if a.bot or a.id == g.owner_id or a.id in cfg["nuke"]["whitelist"]:
        return True
    perms = getattr(a, "guild_permissions", None)
    return bool(perms and (perms.administrator or perms.manage_messages or perms.manage_guild))


def _norm(text: str) -> str:
    return " ".join((text or "").lower().split())[:300]


async def _punish(message: discord.Message, cfg: dict, why: str, ids: list) -> None:
    g, a = message.guild, message.author
    key = (g.id, a.id)
    now = time.monotonic()
    if now - _acted.get(key, -1e9) < 30:
        # Already punished just now: only clean up the new message.
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        return
    _acted[key] = now
    deleted = 0
    by_channel: dict = defaultdict(list)
    for cid, mid in ids:
        by_channel[cid].append(mid)
    for cid, mids in by_channel.items():
        ch = g.get_channel(cid) or g.get_thread(cid)
        if ch is None:
            continue
        try:
            if len(mids) > 1 and hasattr(ch, "delete_messages"):
                await ch.delete_messages([discord.Object(id=m) for m in mids[:100]], reason=f"Anti-spam: {why}")
            elif mids[0] == message.id:
                await message.delete()
            else:
                await ch.get_partial_message(mids[0]).delete()
            deleted += len(mids)
        except discord.HTTPException:
            pass
    _msgs.pop(key, None)
    done = f"Deleted {deleted} message(s)."
    if cfg["timeout"] and isinstance(a, discord.Member):
        try:
            await a.timeout(dt.timedelta(minutes=cfg["timeout"]), reason=f"Anti-spam: {why}")
            done += f" Timed out for {cfg['timeout']} minute(s)."
        except discord.Forbidden:
            done += " Couldn't time them out (give the bot Moderate Members and move its role above theirs)."
        except discord.HTTPException:
            done += " Couldn't time them out."
    await _alert(g, "🚫 Spammer stopped", f"**{a}** (`{a.id}`) in {message.channel.mention}: **{why}**.\n{done}",
                 cfg, thumb=getattr(a.display_avatar, "url", None))
    log.warning("Anti-spam in %s: %s %s -> %s", g.id, a, why, done)


async def _alert(guild, title: str, text: str, cfg: dict, thumb=None) -> None:
    cid = cfg["nuke"]["log"]
    ch = guild.get_channel(cid) if cid else None
    if ch is None:
        return
    e = discord.Embed(title=title, description=text, color=0xE67E22, timestamp=discord.utils.utcnow())
    if thumb:
        e.set_thumbnail(url=thumb)
    try:
        await ch.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


async def _on_message(message: discord.Message) -> None:
    g = message.guild
    if g is None:
        return
    cfg = await _cfg(g.id)
    if not cfg["on"]:
        return
    now = time.monotonic()

    # Webhook flood: delete the webhook itself.
    if message.webhook_id:
        q = _hooks[message.webhook_id]
        q.append(now)
        while q and now - q[0] > 5:
            q.popleft()
        if len(q) > 10:
            _hooks.pop(message.webhook_id, None)
            try:
                for w in await message.channel.webhooks():
                    if w.id == message.webhook_id:
                        await w.delete(reason="Anti-spam: webhook flood")
                        await _alert(g, "🚫 Spam webhook removed",
                                     f"Webhook **{w.name}** posted more than 10 messages in 5 seconds in "
                                     f"{message.channel.mention}, so I deleted it.", cfg)
            except discord.HTTPException:
                pass
        return

    if _exempt(message, cfg):
        return
    key = (g.id, message.author.id)
    q = _msgs[key]
    text = _norm(message.content) or (f"[attachment:{message.attachments[0].filename}]" if message.attachments else "")
    q.append((now, message.channel.id, message.id, text))
    while q and now - q[0][0] > 60:
        q.popleft()

    # Mass mentions or @everyone / @here attempts.
    pings = len({u.id for u in message.mentions if not u.bot}) + len(message.role_mentions)
    tried_everyone = cfg["everyone"] and ("@everyone" in message.content or "@here" in message.content)
    if pings >= cfg["mentions"] or tried_everyone:
        why = f"mass mentions ({pings} people/roles in one message)" if pings >= cfg["mentions"] else "tried to ping @everyone/@here"
        await _punish(message, cfg, why, [(message.channel.id, message.id)])
        return

    # Message flood.
    recent = [x for x in q if now - x[0] <= cfg["secs"]]
    if len(recent) >= cfg["msgs"]:
        await _punish(message, cfg, f"{len(recent)} messages in {cfg['secs']} seconds",
                      [(c, m) for _, c, m, _ in recent])
        return

    # Copy-paste spam (same text, any channel, within 60 s).
    if text:
        same = [x for x in q if x[3] == text]
        if len(same) >= cfg["dupes"]:
            await _punish(message, cfg, f"sent the same message {len(same)} times",
                          [(c, m) for _, c, m, _ in same])


async def _on_join(member: discord.Member) -> None:
    g = member.guild
    cfg = await _cfg(g.id)
    if not cfg["on"] or not cfg["raid"]:
        return
    now = time.monotonic()
    q = _joins[g.id]
    q.append(now)
    while q and now - q[0] > 20:
        q.popleft()
    if len(q) >= cfg["raid"] and now - _raid_alerted.get(g.id, -1e9) > 300:
        _raid_alerted[g.id] = now
        await _alert(g, "⚠️ Possible raid", f"**{len(q)} people joined within 20 seconds.** If they're bots, turn on "
                     "the join gate (Security page) or raise the server's verification level, and check new members.",
                     cfg)


def _install(name: str, handler) -> None:
    existing = getattr(bot, name, None)

    async def chained(*args, **kw):
        if existing is not None:
            try:
                await existing(*args, **kw)
            except Exception:                 # noqa: BLE001
                log.exception("%s (earlier handler) failed", name)
        try:
            await handler(*args, **kw)
        except Exception:                     # noqa: BLE001
            log.exception("%s (anti-spam) failed", name)

    chained.__name__ = name
    setattr(bot, name, chained)


_install("on_message", _on_message)
_install("on_member_join", _on_join)
