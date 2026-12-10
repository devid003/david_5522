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
        return (mem, "") if mem else (None, "Nobody with that Discord ID is in the server. Check the ID.")
    name = raw.lstrip("@").split("#")[0].strip().lower()
    exact = [x for x in guild.members if not x.bot and name in {(x.name or "").lower(), (x.global_name or "").lower(),
                                                                   (x.display_name or "").lower()}]
    if len(exact) == 1:
        return exact[0], ""
    if len(exact) > 1:
        return None, "More than one member has that name. Type their Discord ID instead."
    return None, "We couldn't find that member in the server. Check the username (not the nickname) or use their ID."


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
    return ch


async def announce(bot, guild, inv) -> None:
    """'@new joined thanks to @inviter' after the new member is approved."""
    import discord
    ch = await _channel(bot, guild.id)
    if ch is None:
        return
    total = await asyncio.to_thread(count_for, guild.id, inv.inviter_id)
    e = discord.Embed(color=0x2FA37C, description=(
        f"\U0001f389 <@{inv.member_id}> joined **{guild.name}**, invited by <@{inv.inviter_id}>.\n"
        f"<@{inv.inviter_id}> has invited **{total}** member{'s' if total != 1 else ''} so far."))
    e.set_footer(text="Inviter announcement • Owner: David")
    try:
        await ch.send(embed=e, allowed_mentions=discord.AllowedMentions(users=[discord.Object(inv.inviter_id)]))
    except (discord.Forbidden, discord.HTTPException):
        log.warning("Inviter announcement: can't post in %s", ch)


def board_embed(guild, rows_all: list, rows_week: list):
    import discord
    medals = ["\U0001f947", "\U0001f948", "\U0001f949"]

    def lines(rows):
        return "\n".join(f"{medals[i] if i < 3 else f'`{i + 1}.`'} <@{uid}> — **{n}** invite{'s' if n != 1 else ''}"
                         for i, (uid, _name, n) in enumerate(rows)) or "No approved invites yet."
    e = discord.Embed(title=f"\U0001f3c6 Top inviters • {guild.name}", color=0xF0B44C)
    e.add_field(name="Last 7 days", value=lines(rows_week)[:1024], inline=False)
    e.add_field(name="All time", value=lines(rows_all)[:1024], inline=False)
    e.set_footer(text="Counts members who were approved • Owner: David")
    e.timestamp = dt.datetime.now(dt.timezone.utc)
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
