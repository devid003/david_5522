"""Account lock: the owner switches off EVERYTHING for one Discord account, and can switch it back.

Lock:   saves and removes the member's roles in every approved server, blocks every bot command,
        disables their website account(s) (login, lessons, prompts, clips), and keeps any role
        they get later removed while locked (for example if they leave and rejoin).
Unlock: gives the saved roles back, re-enables the website accounts that were active before,
        and lets bot commands work again: back to how it was.
"""
import asyncio
import json
import logging

import discord

import db
import discord_bot
from discord_bot import bot

log = logging.getLogger("acctlock")
run = asyncio.to_thread


def _key(uid: int) -> str:
    return f"acctlock:{uid}"


def get_sync(uid: int) -> dict | None:
    try:
        v = json.loads(db.get_setting(_key(uid), "") or "null")
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def locked_ids_sync() -> set:
    return {int(k.split(":", 1)[1]) for k, v in db.settings_with_prefix("acctlock:").items()
            if v and k.split(":", 1)[1].isdigit()}


def _removable(member: discord.Member) -> list:
    me = member.guild.me
    top = me.top_role if me else None
    return [r for r in member.roles if not r.is_default() and not r.managed and (top is None or r < top)]


async def lock(uid: int, reason: str = "", by: str = "owner") -> str:
    if get_sync(uid):
        return "already"
    import datetime as dt
    rec = {"at": dt.datetime.utcnow().isoformat(), "reason": reason[:200], "by": by, "roles": {}, "web": [],
           "name": ""}
    for g in bot.guilds:
        if g.id not in discord_bot.ALLOWED_GUILDS_CACHE:
            continue
        m = g.get_member(uid)
        if m is None:
            try:
                m = await g.fetch_member(uid)
            except discord.HTTPException:
                continue
        rec["name"] = rec["name"] or str(m)
        roles = _removable(m)
        rec["roles"][str(g.id)] = [r.id for r in roles]
        if roles:
            try:
                await m.remove_roles(*roles, reason=f"Account locked by the owner. {reason}"[:500])
            except discord.HTTPException:
                log.warning("Couldn't remove roles of %s in %s", uid, g.id)
    def web():
        out = []
        with db.Session.begin() as s:
            for u in s.scalars(db.select(db.WebUser).where(db.WebUser.discord_user_id == uid)):
                if u.active:
                    out.append(u.username)
                    u.active = False
        return out
    rec["web"] = await run(web)
    await run(db.set_setting, _key(uid), json.dumps(rec))
    return ""


async def unlock(uid: int) -> str:
    rec = get_sync(uid)
    if not rec:
        return "not_locked"
    await run(db.set_setting, _key(uid), "")          # unlock first, so the role guard lets roles back
    for gid, ids in (rec.get("roles") or {}).items():
        g = bot.get_guild(int(gid))
        if g is None:
            continue
        m = g.get_member(uid)
        if m is None:
            try:
                m = await g.fetch_member(uid)
            except discord.HTTPException:
                continue
        roles = [r for r in (g.get_role(int(i)) for i in ids) if r is not None and not r.managed
                 and (g.me is None or r < g.me.top_role)]
        if roles:
            try:
                await m.add_roles(*roles, reason="Account unlocked by the owner")
            except discord.HTTPException:
                log.warning("Couldn't give roles back to %s in %s", uid, gid)
    def web():
        with db.Session.begin() as s:
            for u in s.scalars(db.select(db.WebUser).where(db.WebUser.username.in_(rec.get("web") or [""]))):
                u.active = True
    await run(web)
    return ""


async def _guard_roles(before: discord.Member, after: discord.Member) -> None:
    """While locked, any role they get (rejoin, approval, someone adding it) is taken away again."""
    if len(after.roles) <= len(before.roles) and set(after.roles) == set(before.roles):
        return
    if after.guild.id not in discord_bot.ALLOWED_GUILDS_CACHE or not await run(get_sync, after.id):
        return
    new = [r for r in after.roles if r not in before.roles and r in _removable(after)]
    if new:
        try:
            await after.remove_roles(*new, reason="Account is locked by the owner")
        except discord.HTTPException:
            pass


async def _guard_join(member: discord.Member) -> None:
    if member.guild.id in discord_bot.ALLOWED_GUILDS_CACHE and await run(get_sync, member.id):
        await asyncio.sleep(3)
        roles = _removable(member)
        if roles:
            try:
                await member.remove_roles(*roles, reason="Account is locked by the owner")
            except discord.HTTPException:
                pass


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
            log.exception("%s (account lock) failed", name)

    chained.__name__ = name
    setattr(bot, name, chained)


_install("on_member_update", _guard_roles)
_install("on_member_join", _guard_join)
