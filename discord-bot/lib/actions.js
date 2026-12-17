// The things the website can ask the bot to do in Discord.
import { discord, sendDM, post } from "./discord.js";

export async function runAction(job) {
  const a = job.action;
  if (a === "ping") return "pong";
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
  if (a === "unban") {
    try { await discord("DELETE", `/guilds/${job.guild_id}/bans/${job.user_id}`); } catch (e) { if (e.status !== 404) throw e; }
    return "unbanned";
  }
  throw new Error(`unknown action ${a}`);
}
