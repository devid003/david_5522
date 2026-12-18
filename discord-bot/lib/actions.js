// The things the website can ask the bot to do in Discord.
import { discord, sendDM, post } from "./discord.js";
import { panelMessage } from "./panel.js";

export async function runAction(job) {
  const a = job.action;
  if (a === "ping") {
    const t = Date.now();
    await discord("GET", "/gateway");
    return { pong: true, discord_ms: Date.now() - t };
  }
  if (a === "update_panels") {
    let done = 0;
    const dead = [];
    for (const p of job.panels || []) {
      try {
        await discord("PATCH", `/channels/${p.channel_id}/messages/${p.message_id}`, panelMessage(p.kind || "full", job.status));
        done++;
      } catch (e) { if (e.status === 404) dead.push(p.message_id); }
    }
    return { updated: done, dead };
  }
  if (a === "reset_all_nicks") {
    // Removes every nickname in the server (paced so Discord never rate-limits us). Returns how many are left.
    const members = [];
    let after = "0";
    for (let page = 0; page < 20; page++) {
      const batch = await discord("GET", `/guilds/${job.guild_id}/members?limit=1000&after=${after}`);
      members.push(...batch);
      if (batch.length < 1000) break;
      after = batch[batch.length - 1].user.id;
    }
    const todo = members.filter((m) => m.nick && !m.user.bot);
    let done = 0, skipped = 0;
    const started = Date.now();
    for (const m of todo) {
      if (Date.now() - started > 40000) break;          // stay inside the function time limit
      try {
        await discord("PATCH", `/guilds/${job.guild_id}/members/${m.user.id}`, { nick: null }, { reason: "Reset all names" });
        done++;
      } catch (e) {
        if (e.status === 429) break;
        skipped++;                                       // owner / higher role: can't be renamed
      }
      await new Promise((r) => setTimeout(r, 1100));
    }
    return { done, skipped, left: Math.max(0, todo.length - done - skipped) };
  }
  if (a === "set_nick") {
    await discord("PATCH", `/guilds/${job.guild_id}/members/${job.user_id}`, { nick: job.nick || null },
                  { reason: job.nick ? "Member name from the website" : "Back to the default name" });
    return job.nick ? `nickname: ${job.nick}` : "nickname removed";
  }
  if (a === "join_guild") {
    // Adds the member to the server with their OAuth token (scope guilds.join), with the member role.
    const body = { access_token: job.access_token };
    if (job.role_id) body.roles = [job.role_id];
    if (job.nick) body.nick = job.nick;
    const res = await discord("PUT", `/guilds/${job.guild_id}/members/${job.user_id}`, body);
    if (!res && job.role_id) {          // already in the server: just give the role (and the name)
      await discord("PUT", `/guilds/${job.guild_id}/members/${job.user_id}/roles/${job.role_id}`, undefined,
                    { reason: "Joined from the website" });
    }
    if (!res && job.nick) {
      await discord("PATCH", `/guilds/${job.guild_id}/members/${job.user_id}`, { nick: job.nick }).catch(() => {});
    }
    return res ? "joined" : "already in the server";
  }
  if (a === "ban_check") {
    try { await discord("GET", `/guilds/${job.guild_id}/bans/${job.user_id}`); return { banned: true }; }
    catch (e) { if (e.status === 404) return { banned: false }; throw e; }
  }
  if (a === "roles") {
    const all = await discord("GET", `/guilds/${job.guild_id}/roles`);
    return all.filter((r) => r.name !== "@everyone" && !r.managed).sort((x, y) => y.position - x.position)
      .map((r) => ({ id: r.id, name: r.name, position: r.position }));
  }
  if (a === "channels") {
    const all = await discord("GET", `/guilds/${job.guild_id}/channels`);
    const cats = Object.fromEntries(all.filter((c) => c.type === 4).map((c) => [c.id, c.name]));
    return all.filter((c) => c.type === 0 || c.type === 5)
      .sort((x, y) => (cats[x.parent_id] || "").localeCompare(cats[y.parent_id] || "") || x.position - y.position)
      .map((c) => ({ id: c.id, name: c.name, category: cats[c.parent_id] || "", announcement: c.type === 5 }));
  }
  if (a === "post_panel") {
    const msg = await post(job.channel_id, panelMessage(job.kind || "full", job.status));
    if (job.pin) await discord("PUT", `/channels/${job.channel_id}/pins/${msg.id}`).catch(() => {});
    return { channel_id: job.channel_id, message_id: msg.id, kind: job.kind || "full" };
  }
  if (a === "register") {
    const { registerCommands } = await import("../api/register.js");
    return "commands: " + (await registerCommands()).join(", ");
  }
  if (a === "dm") { await sendDM(job.user_id, { embeds: [job.embed || { description: job.text || "" }] }); return "DM sent"; }
  if (a === "post") {
    await post(job.channel_id, job.embed ? { embeds: [job.embed], allowed_mentions: { parse: [] } }
                                         : { content: String(job.text || "").slice(0, 1900), allowed_mentions: { parse: [] } });
    return "posted";
  }
  if (a === "add_role") {
    await discord("PUT", `/guilds/${job.guild_id}/members/${job.user_id}/roles/${job.role_id}`, undefined, { reason: "Approved on the website" });
    return "role given";
  }
  if (a === "remove_role") {
    try {
      await discord("DELETE", `/guilds/${job.guild_id}/members/${job.user_id}/roles/${job.role_id}`, undefined, { reason: "Not approved on the website" });
    } catch (e) { if (e.status !== 404) throw e; }
    return "role removed";
  }
  if (a === "ban") {
    await discord("PUT", `/guilds/${job.guild_id}/bans/${job.user_id}`, { delete_message_seconds: 0 }, { reason: job.reason || "Banned on the website" });
    return "banned";
  }
  if (a === "kick") {
    try { await discord("DELETE", `/guilds/${job.guild_id}/members/${job.user_id}`, undefined, { reason: job.reason || "Kicked from the website" }); }
    catch (e) { if (e.status !== 404) throw e; }
    return "kicked";
  }
  if (a === "unban") {
    try { await discord("DELETE", `/guilds/${job.guild_id}/bans/${job.user_id}`); } catch (e) { if (e.status !== 404) throw e; }
    return "unbanned";
  }
  throw new Error(`unknown action ${a}`);
}
