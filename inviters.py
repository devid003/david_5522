"""Who invited whom: new members type their inviter (Discord username or ID) on the verification
page, the owner sees it in the system, the bot announces approved invites, and a Top inviters
leaderboard is posted in the chosen channel.

Settings (per server, set on the Security page):
  inviter_on:{gid}          "1" = the verification page asks who invited them (required)
  inviter_channel:{gid}     channel for "X invited Y" announcements and the leaderboard
  inviter_board_hours:{gid} how often to repost the leaderboard (0 = never; default 24)
"""
import asyncio
import datetime as dt
import logging
import re

from sqlalchemy import BigInteger, DateTime, Integer, String, func, select
from sqlalchemy.orm import Mapped, mapped_column

import db

log = logging.getLogger("inviters")


class Invite(db.Base):
    __tablename__ = "invites"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    join_id: Mapped[int] = mapped_column(Integer, default=0, index=True)
    member_id: Mapped[int] = mapped_column(BigInteger, index=True)          # the new member
    member_name: Mapped[str] = mapped_column(String(100), default="")
    inviter_id: Mapped[int] = mapped_column(BigInteger, default=0, index=True)
    inviter_name: Mapped[str] = mapped_column(String(100), default="")
    typed: Mapped[str] = mapped_column(String(100), default="")            # exactly what they typed
    status: Mapped[str] = mapped_column(String(20), default="pending")     # pending | approved | left
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow, index=True)
    approved_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, default=None)


def enabled(gid: int) -> bool:
    return db.get_setting(f"inviter_on:{gid}", "1") == "1"


def resolve(guild, typed: str):
    """Find the inviter in the server from a username, display name, @mention or user ID.
    Returns (member, '') or (None, reason)."""
    raw = (typed or "").strip()
    if len(raw) < 2:
        return None, "Type the Discord username or ID of the person who invited you."
    m = re.fullmatch(r"<@!?(\d{15,22})>|(\d{15,22})", raw)
    if m:
        uid = int(m.group(1) or m.group(2))
        mem = guild.get_member(uid)
        if mem is not None and mem.bot:
            return None, "A bot can't be your inviter. Type the person who invited you."
        return (mem, "") if mem else (None, "That person isn't in the server, so they can't be your inviter. "
                                            "Only someone who is in the server can invite you.")
    name = raw.lstrip("@").split("#")[0].strip().lower()
    exact = [x for x in guild.members if not x.bot and name in {(x.name or "").lower(), (x.global_name or "").lower(),
                                                                   (x.display_name or "").lower()}]
    if len(exact) == 1:
        return exact[0], ""
    if len(exact) > 1:
        return None, "More than one member has that name. Type their Discord ID instead."
    return None, ("That person isn't in the server, so they can't be your inviter. Check the username "
                  "(not the nickname) or use their Discord ID. Only someone who is in the server can invite you.")


def record(guild_id: int, join_id: int, member_id: int, member_name: str, inviter, typed: str) -> None:
    with db.Session.begin() as s:
        row = s.scalar(select(Invite).where(Invite.guild_id == guild_id, Invite.member_id == member_id,
                                            Invite.status == "pending"))
        if row is None:
            row = Invite(guild_id=guild_id, member_id=member_id)
            s.add(row)
        row.join_id, row.member_name = join_id or 0, (member_name or "")[:100]
        row.inviter_id, row.inviter_name, row.typed = inviter.id, str(inviter)[:100], typed[:100]


def for_join(join_id: int):
    with db.Session() as s:
        row = s.scalar(select(Invite).where(Invite.join_id == join_id).order_by(Invite.id.desc()).limit(1))
        if row is not None:
            s.expunge(row)
        return row


def by_join_ids(ids: list) -> dict:
    if not ids:
        return {}
    with db.Session() as s:
        return {r.join_id: r for r in s.scalars(select(Invite).where(Invite.join_id.in_(ids)))}


def mark_approved(join_id: int):
    with db.Session.begin() as s:
        row = s.scalar(select(Invite).where(Invite.join_id == join_id, Invite.status == "pending"))
        if row is None:
            return None
        row.status, row.approved_at = "approved", db.utcnow()
        s.flush()
        s.expunge(row)
        return row


def count_for(guild_id: int, inviter_id: int) -> int:
    with db.Session() as s:
        return int(s.scalar(select(func.count()).select_from(Invite).where(
            Invite.guild_id == guild_id, Invite.inviter_id == inviter_id, Invite.status == "approved")) or 0)


def top(guild_id: int, days: int = 0, limit: int = 10) -> list:
    """[(inviter_id, inviter_name, approved_invites)] best first."""
    with db.Session() as s:
        q = select(Invite.inviter_id, func.max(Invite.inviter_name), func.count()).where(
            Invite.guild_id == guild_id, Invite.status == "approved", Invite.inviter_id > 0)
        if days:
            q = q.where(Invite.approved_at >= db.utcnow() - dt.timedelta(days=days))
        q = q.group_by(Invite.inviter_id).order_by(func.count().desc()).limit(limit)
        return [(int(a), b or "", int(c)) for a, b, c in s.execute(q)]


def recent(guild_id: int = 0, limit: int = 200) -> list:
    with db.Session() as s:
        q = select(Invite)
        if guild_id:
            q = q.where(Invite.guild_id == guild_id)
        rows = list(s.scalars(q.order_by(Invite.created_at.desc()).limit(limit)))
        for r in rows:
            s.expunge(r)
        return rows


# ---------------- Discord posts ----------------

async def _channel(bot, gid: int):
    import discord
    cid = int(db.get_setting(f"inviter_channel:{gid}", "") or 0)
    if not cid:
        return None
    ch = bot.get_channel(cid)
    if ch is None:
        try:
            ch = await bot.fetch_channel(cid)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None
    if getattr(getattr(ch, "guild", None), "id", gid) != gid:
        return None   # never post one server's invites into another server
    return ch


def _who(guild, uid: int, fallback: str) -> tuple:
    """(username, display name) from the server, falling back to what we stored."""
    m = guild.get_member(uid) if guild and uid else None
    if m is None:
        return fallback or str(uid), fallback or str(uid)
    return m.name, str(m.display_name)


def _member_block(guild, uid: int, name: str) -> str:
    user, disp = _who(guild, uid, name)
    return f"Username: {user}\nDiscord Name: {disp}\nDiscord ID: {uid}"


async def log_event(bot, guild, kind: str, member_id: int, member_name: str, typed: str = "",
                    inviter=None, reason: str = "") -> None:
    """Logcat in the channel the owner picked: every submitted, rejected and approved invite."""
    import discord
    cid = int(db.get_setting(f"inviter_log_channel:{guild.id}", "") or 0)
    ch = bot.get_channel(cid) if cid else None
    if cid and ch is None:
        try:
            ch = await bot.fetch_channel(cid)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            ch = None
    if ch is not None and getattr(getattr(ch, "guild", None), "id", guild.id) != guild.id:
        ch = None   # never post one server's invites into another server
    color = {"SUBMITTED": 0x3B82F6, "REJECTED": 0xD9483B, "APPROVED": 0x1F9D4D, "BLOCKED": 0xD9483B}.get(kind, 0x64748B)
    e = discord.Embed(title=f"INVITE \u2014 {kind}", color=color, timestamp=discord.utils.utcnow())
    e.add_field(name="Member Information", value=_member_block(guild, member_id, member_name), inline=False)
    if inviter is not None:
        total = await asyncio.to_thread(count_for, guild.id, inviter.id)
        e.add_field(name="Inviter Information", value=(f"Username: {inviter.name}\nDiscord Name: {inviter.display_name}\n"
                                                       f"Discord ID: {inviter.id}\nTotal Invites: `{total}`"), inline=False)
    if typed:
        e.add_field(name="They Typed", value=f"`{typed[:90]}`", inline=False)
    e.add_field(name="Result", value=reason or {"SUBMITTED": "Inviter confirmed, waiting for approval",
                                                "APPROVED": "Approved, invite counted"}.get(kind, kind), inline=False)
    e.set_footer(text="$yndicate Security Logs")
    if ch is not None:
        try:
            await ch.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            log.warning("Inviter logcat: can't post in %s", cid)
    # The owner always gets a DM too (turn off with inviter_dm_owner:<gid> = 0).
    if db.get_setting(f"inviter_dm_owner:{guild.id}", "1") == "1":
        try:
            import security
            e.set_footer(text=f"$yndicate Security Logs \u2022 {guild.name}")
            await security.dm_owners(e)
        except Exception:
            log.exception("Inviter: owner DM failed")


async def announce(bot, guild, inv) -> None:
    """Public post after the new member is approved, in the same style as the security logs."""
    import discord
    ch = await _channel(bot, guild.id)
    if ch is None:
        return
    total = await asyncio.to_thread(count_for, guild.id, inv.inviter_id)
    e = discord.Embed(title="NEW MEMBER \u2014 INVITED", color=0x1F9D4D, timestamp=discord.utils.utcnow())
    e.add_field(name="Member Information", value=_member_block(guild, inv.member_id, inv.member_name), inline=False)
    iu, idisp = _who(guild, inv.inviter_id, inv.inviter_name)
    e.add_field(name="Invited By", value=(f"Username: {iu}\nDiscord Name: {idisp}\nDiscord ID: {inv.inviter_id}\n"
                                          f"Total Invites: `{total}`"), inline=False)
    e.add_field(name="Result", value=f"Joined {guild.name} through <@{inv.inviter_id}>", inline=False)
    e.set_footer(text="$yndicate Security Logs \u2022 Owner: David")
    try:
        await ch.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.HTTPException):
        log.warning("Inviter announcement: can't post in %s", ch)


def board_embed(guild, rows_all: list, rows_week: list):
    import discord

    def lines(rows):
        out = []
        for i, (uid, name, n) in enumerate(rows):
            user, _disp = _who(guild, uid, name)
            out.append(f"{i + 1}. {user} \u2014 `{n}` invite{'s' if n != 1 else ''}")
        return "\n".join(out) or "No approved invites yet."
    e = discord.Embed(title=f"TOP INVITERS \u2014 {guild.name.upper()}", color=0xC9A227, timestamp=discord.utils.utcnow())
    e.add_field(name="Last 7 Days", value=lines(rows_week)[:1024], inline=False)
    e.add_field(name="All Time", value=lines(rows_all)[:1024], inline=False)
    e.add_field(name="Result", value="Only approved members count", inline=False)
    e.set_footer(text="$yndicate Security Logs \u2022 Owner: David")
    return e


async def post_board(bot, guild) -> str:
    import discord
    ch = await _channel(bot, guild.id)
    if ch is None:
        return "No inviter channel set."
    e = board_embed(guild, await asyncio.to_thread(top, guild.id, 0, 10), await asyncio.to_thread(top, guild.id, 7, 10))
    try:
        old = int(db.get_setting(f"inviter_board_msg:{guild.id}", "") or 0)
        if old:   # keep one leaderboard message: edit it instead of stacking new ones
            try:
                msg = await ch.fetch_message(old)
                await msg.edit(embed=e)
                return "Leaderboard updated."
            except (discord.NotFound, discord.HTTPException):
                pass
        msg = await ch.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
        db.set_setting(f"inviter_board_msg:{guild.id}", str(msg.id))
        return "Leaderboard posted."
    except discord.Forbidden:
        return "The bot can't post in that channel."
    except discord.HTTPException as ex:
        return f"Discord error {ex.status}."


async def board_loop(bot) -> None:
    """Refreshes each server's leaderboard on its schedule."""
    await asyncio.sleep(120)
    while True:
        try:
            if bot.is_ready():
                for gid in await asyncio.to_thread(db.allowed_guild_ids):
                    g = bot.get_guild(int(gid))
                    if g is None:
                        continue
                    hours = int(db.get_setting(f"inviter_board_hours:{g.id}", "24") or 0)
                    last = float(db.get_setting(f"inviter_board_at:{g.id}", "0") or 0)
                    if hours and (dt.datetime.now().timestamp() - last) >= hours * 3600:
                        res = await post_board(bot, g)
                        if res.startswith("Leaderboard"):
                            db.set_setting(f"inviter_board_at:{g.id}", str(dt.datetime.now().timestamp()))
        except Exception:
            log.exception("Inviter leaderboard loop failed")
        await asyncio.sleep(900)


def has_invite(join_id: int) -> bool:
    with db.Session() as s:
        return s.scalar(select(Invite.id).where(Invite.join_id == join_id).limit(1)) is not None
