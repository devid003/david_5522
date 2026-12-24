// GET /api/sync?key=BRIDGE_SECRET  — ping this every 5 minutes with UptimeRobot.
// 1. does jobs the website couldn't hand over directly
// 2. finds who joined the server since last time and which invite they used
// 3. gives the member role to approved members, takes it from everyone else, bans banned people
// 4. reports everything back to the website (and keeps Render awake)
import { discord, post, sendDM } from "../lib/discord.js";
import { panelMessage } from "../lib/panel.js";
import { runAction } from "../lib/actions.js";
import { siteGet, sitePost, secretOk, json, whyUnauthorized } from "../lib/site.js";

const nameOf = (u) => (u ? (u.global_name ? `${u.global_name} (@${u.username})` : u.username) : "");

async function allMembers(guild) {
  const out = [];
  let after = "0";
  for (let page = 0; page < 20; page++) {          // up to 20,000 members
    const batch = await discord("GET", `/guilds/${guild}/members?limit=1000&after=${after}`);
    out.push(...batch);
    if (batch.length < 1000) break;
    after = batch[batch.length - 1].user.id;
  }
  return out;
}

export async function GET(request) {
  const url = new URL(request.url);
  const key = url.searchParams.get("key") || (request.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
  if (!secretOk(key)) return json(whyUnauthorized(key), 401);
  const quick = url.searchParams.get("quick") === "1";   // every 30 s from the website: joins, kicks and bans only
  const report = { jobs: [], joins: [] };
  const notes = [];
  let cfg;
  try { cfg = await siteGet("/bridge/config"); } catch (e) { return json({ ok: false, error: "website: " + e.message }, 502); }

  // 1. pending jobs
  for (const job of cfg.jobs || []) {
    try { report.jobs.push({ id: job.id, ok: true, msg: await runAction(job) }); }
    catch (e) { report.jobs.push({ id: job.id, ok: false, msg: String(e.message).slice(0, 250) }); }
  }

  const guild = cfg.guild_id;
  if (guild) {
    try {
      // 2. invites + joins
      const invites = await discord("GET", `/guilds/${guild}/invites`);
      const snap = {}, inviterOf = {};
      for (const inv of invites) { snap[inv.code] = inv.uses || 0; inviterOf[inv.code] = inv.inviter; }
      const old = cfg.invite_snapshot || {};
      const used = [];
      for (const [code, uses] of Object.entries(snap)) {
        for (let n = 0; n < uses - (old[code] || 0); n++) used.push(code);
      }
      const members = await allMembers(guild);
      const known = new Set(cfg.known_members || []);
      const firstRun = known.size === 0;
      const fresh = firstRun ? [] : members.filter((m) => !m.user.bot && !known.has(m.user.id))
        .sort((a, b) => Date.parse(a.joined_at) - Date.parse(b.joined_at));
      const approved = new Set(cfg.approved || []);
      fresh.forEach((m, i) => {
        // Exact when one person joined since the last sync; otherwise the best match in join order.
        const code = used.length === fresh.length ? used[i] : (used.length === 1 && fresh.length === 1 ? used[0] : "");
        const inviter = code ? inviterOf[code] : null;
        report.joins.push({ user_id: m.user.id, name: nameOf(m.user), code, inviter_id: inviter ? inviter.id : "",
                            inviter_name: nameOf(inviter), joined_at: m.joined_at });
      });
      for (const j of report.joins) {
        const ok = j.inviter_id && approved.has(String(j.inviter_id));
        const line = `📥 <@${j.user_id}> **${j.name}** joined` +
          (j.code ? ` · invite \`${j.code}\` by **${j.inviter_name || "unknown"}**${ok ? "" : " ⚠ not an approved member"}`
            : (cfg.web_inviters || {})[j.user_id]
              ? ` · 🌐 joined through the website${cfg.web_inviters[j.user_id][0] ? ` · invited by **${cfg.web_inviters[j.user_id][0]}**${cfg.web_inviters[j.user_id][1] ? ` (<@${cfg.web_inviters[j.user_id][1]}>)` : ""}` : ""}`
              : " · invite unknown") +
          (approved.has(String(j.user_id)) ? " · ✅ approved on the website" : (cfg.posters || []).includes(String(j.user_id)) ? " · 🎬 accepted poster" : " · 🔒 not approved yet (sees nothing)");
        for (const ch of [cfg.channels.hopin, cfg.channels.invites]) {
          if (ch) await post(ch, { content: line, allowed_mentions: { parse: [] } }).catch((e) => notes.push("post: " + e.message));
        }
      }
      report.invite_snapshot = snap;
      report.known_members = members.map((m) => m.user.id);
      const tagOf = (u) => (u.primary_guild && u.primary_guild.identity_enabled !== false && u.primary_guild.tag) ? u.primary_guild : null;
      report.member_names = members.filter((m) => !m.user.bot).map((m) => {
        const t = tagOf(m.user);
        return [m.user.id, m.user.username, m.nick || m.user.global_name || "", t ? t.tag : "", t ? String(t.identity_guild_id || "") : ""];
      });

      // 3. role sync + bans (at most 25 changes per run, the rest next time)
      const role = cfg.role_id;
      const banned = new Set(cfg.banned || []);
      const posters = new Set(cfg.posters || []);      // accepted posters (/editors): their own role, never kicked for having no member account
      let changes = 0;
      for (const m of members) {
        if (changes >= 15) break;
        if (m.user.bot) continue;
        const id = m.user.id;
        if (banned.has(id)) {
          await discord("PUT", `/guilds/${guild}/bans/${id}`, { delete_message_seconds: 0 }, { reason: "Banned on the website" })
            .then(() => changes++).catch((e) => notes.push(`ban ${id}: ${e.message}`));
          continue;
        }
        if (cfg.poster_role && posters.has(id) && !m.roles.includes(cfg.poster_role)) {
          await discord("PUT", `/guilds/${guild}/members/${id}/roles/${cfg.poster_role}`, undefined, { reason: "Accepted poster" })
            .then(() => changes++).catch((e) => notes.push(`poster role ${id}: ${e.message}`));
        }
        if (!role) continue;
        const has = m.roles.includes(role), should = approved.has(id);
        // people who were already in the server before the website's new database keep their role until they re-register
        if (has && !should && cfg.role_keep_before && Date.parse(m.joined_at) < Date.parse(cfg.role_keep_before)) continue;
        if (has !== should) {
          let limited = false;
          await discord(should ? "PUT" : "DELETE", `/guilds/${guild}/members/${id}/roles/${role}`, undefined,
                        { reason: should ? "Approved on the website" : "Not approved on the website" })
            .then(() => changes++).catch((e) => { notes.push(`role ${id}: ${e.message}`); limited = e.status === 429; });
          if (limited) break;            // rate-limited: stop and continue next sync
          await new Promise((r) => setTimeout(r, 250));   // gentle pace between role changes
        }
      }
      // 3b. auto-kick: in the server for too long without a website account (only people with no roles; never bots / owners)
      const ak = Number(cfg.auto_kick_hours || 0);
      if (ak > 0) {
        const linked = new Set(cfg.linked || []), safe = new Set(cfg.approved || []);
        let kicked = 0;
        for (const m of members) {
          if (kicked >= 5 || changes >= 15) break;
          const id = m.user.id;
          if (m.user.bot || linked.has(id) || safe.has(id) || (m.roles || []).length) continue;
          if (Date.now() - Date.parse(m.joined_at) < ak * 3600e3) continue;
          const ban = cfg.auto_mode === "ban";
          await sendDM(id, { embeds: [{ title: ban ? "You were banned from the server" : "You were removed from the server", color: 0xF5B54A,
            description: `You didn't make a website account within ${ak} hour(s) of joining.` +
              (ban ? "" : `\nMake one here, then join again: ${cfg.site_url}/join`) }] }).catch(() => {});
          let limited = false;
          const req = ban ? discord("PUT", `/guilds/${guild}/bans/${id}`, { delete_message_seconds: 0 }, { reason: `Auto-ban: no website account after ${ak}h` })
                          : discord("DELETE", `/guilds/${guild}/members/${id}`, undefined, { reason: `Auto-kick: no website account after ${ak}h` });
          await req
            .then(() => { kicked++; changes++; (report.kicked ||= []).push([id, m.user.username, ban ? "ban" : "kick"]); })
            .catch((e) => { limited = e.status === 429; notes.push(`kick ${id}: ${e.message}`); });
          if (limited) break;
          await new Promise((r) => setTimeout(r, 1100));
        }
        if (kicked) notes.push(`auto-kick: ${kicked}`);
      }
      // 3b. no website account = kick (everyone, old members too). DM first with the website link. Never touches bans.
      if (cfg.no_account_kick || cfg.require_role) {
        const acc = new Set([...(cfg.accounts || []), ...(cfg.approved || []), ...(cfg.owners || [])]);
        // staff = any role ABOVE the protect role (e.g. everything above "Hustler"); that role and below can be kicked
        let staff = null;
        if (cfg.protect_role) {
          const roles = await discord("GET", `/guilds/${guild}/roles`).catch(() => null);
          const cut = roles && roles.find((r) => r.id === cfg.protect_role);
          if (cut) staff = new Set(roles.filter((r) => r.position > cut.position).map((r) => r.id));
        }
        let out = 0;
        for (const m of members) {
          if (out >= 8 || changes >= 15) break;
          if (m.user.bot || posters.has(m.user.id) || (cfg.owners || []).includes(m.user.id)) continue;
          if (staff ? (m.roles || []).some((r) => staff.has(r)) : (m.roles || []).some((r) => r !== cfg.role_id && r !== cfg.protect_role)) continue;   // staff stay
          const approved = (cfg.approved || []).includes(m.user.id);                // approved get the role from the website
          const noRole = cfg.require_role && cfg.protect_role && !(m.roles || []).includes(cfg.protect_role) && !approved;
          const noAcc = cfg.no_account_kick && !acc.has(m.user.id);
          if (!noRole && !noAcc) continue;
          await sendDM(m.user.id, { embeds: [{ title: "You need a website account", color: 0xF5B54A,
            description: (noAcc ? `You were removed from the server because your Discord isn't linked to a website account.\n\n`
              : `You were removed from the server because you don't have the member role yet.\n\n`) +
              `1. Make an account (or log in): ${cfg.site_url}/join\n2. Link your Discord and wait for approval\n` +
              `3. Tap **Authorize & join** on the website to come back.` }] }).catch(() => {});
          let limited = false;
          await discord("DELETE", `/guilds/${guild}/members/${m.user.id}`, undefined, { reason: "No website account" })
            .then(() => { out++; changes++; (report.noacct_kicked ||= []).push([m.user.id, m.user.username]); })
            .catch((e) => { limited = e.status === 429; notes.push(`no-account ${m.user.id}: ${e.message}`); });
          if (limited) break;
          await new Promise((r) => setTimeout(r, 1100));
        }
        if (out) notes.push(`no account / no role: removed ${out}`);
      }
      // 3a. website-only join: people who got in with a Discord invite link (not approved on the website) are removed.
      //     Approved members join through the website's "Authorize & join" button, so they are in cfg.approved.
      if (cfg.web_only) {
        const ok = new Set([...(cfg.approved || []), ...(cfg.owners || []), ...posters]);
        const since = Date.parse(cfg.web_only_since || 0) || 0;
        let out = 0;
        for (const m of members) {
          if (out >= 8 || changes >= 15) break;
          if (m.user.bot || ok.has(m.user.id) || (m.roles || []).length) continue;
          if (Date.parse(m.joined_at) < since) continue;             // people already here before this was turned on stay
          await sendDM(m.user.id, { embeds: [{ title: "Join through the website", color: 0xF5B54A,
            description: `This server can only be joined through the website. Make an account, link Discord and get approved, then tap **Authorize & join**:\n${cfg.site_url}/join` }] }).catch(() => {});
          let limited = false;
          await discord("DELETE", `/guilds/${guild}/members/${m.user.id}`, undefined, { reason: "Joined with an invite link, not the website" })
            .then(() => { out++; changes++; (report.web_only_kicked ||= []).push([m.user.id, m.user.username]); })
            .catch((e) => { limited = e.status === 429; notes.push(`web-only ${m.user.id}: ${e.message}`); });
          if (limited) break;
          await new Promise((r) => setTimeout(r, 1100));
        }
        if (out) notes.push(`website-only: removed ${out}`);
        if (cfg.delete_invites) {                                      // no invite links at all: only the website
          let del = 0;
          for (const inv of invites) {
            if (del >= 10) break;
            await discord("DELETE", `/invites/${inv.code}`, undefined, { reason: "Website-only join" }).then(() => del++).catch(() => {});
          }
          if (del) notes.push(`invites deleted: ${del}`);
        }
      }
      // 3b2. tag ban: members wearing a blocked Server Tag (another server's tag) get banned or kicked
      const tb = cfg.tag_ban || {};
      if (tb.on) {
        const list = new Set((tb.tags || []).map((x) => String(x).toLowerCase()));
        const ownGuild = String(guild), approvedSet = new Set(cfg.approved || []);
        let hits = 0;
        for (const m of members) {
          if (hits >= 5 || changes >= 15) break;
          const t = tagOf(m.user);
          if (m.user.bot || !t || (cfg.owners || []).includes(m.user.id)) continue;
          if (tb.skip_approved && approvedSet.has(m.user.id)) continue;
          const gid = String(t.identity_guild_id || ""), tag = String(t.tag || "").toLowerCase();
          const blocked = gid !== ownGuild && (tb.any_other || list.has(tag) || list.has(gid));
          if (!blocked) continue;
          const ban = tb.action !== "kick";
          await sendDM(m.user.id, { embeds: [{ title: ban ? "You were banned from the server" : "You were removed from the server", color: 0xEF4B5F,
            description: `Your profile shows the server tag **${t.tag}**, which isn't allowed here.` + (ban ? "" : " Remove the tag, then you can join again.") }] }).catch(() => {});
          let limited = false;
          const req = ban ? discord("PUT", `/guilds/${guild}/bans/${m.user.id}`, { delete_message_seconds: 0 }, { reason: `Tag ban: wears server tag ${t.tag}` })
                          : discord("DELETE", `/guilds/${guild}/members/${m.user.id}`, undefined, { reason: `Tag kick: wears server tag ${t.tag}` });
          await req.then(() => { hits++; changes++; (report.tag_hits ||= []).push([m.user.id, m.user.username, t.tag, ban ? "ban" : "kick"]); })
            .catch((e) => { limited = e.status === 429; notes.push(`tag ${m.user.id}: ${e.message}`); });
          if (limited) break;
          await new Promise((r) => setTimeout(r, 1100));
        }
        if (hits) notes.push(`tag ban: ${hits}`);
      }
      // 3c. server names ("David ID001") for linked members, a few per run
      const nicks = cfg.nicks || {};
      let named = 0;
      for (const m of quick ? [] : members) {
        if (named >= 10 || changes >= 15) break;
        const want = nicks[m.user.id];
        if (!want || m.nick === want || m.user.bot) continue;
        let limited = false;
        await discord("PATCH", `/guilds/${guild}/members/${m.user.id}`, { nick: want }, { reason: "Member name from the website" })
          .then(() => named++).catch((e) => { limited = e.status === 429; if (e.status !== 403) notes.push(`name ${m.user.id}: ${e.message}`); });
        if (limited) break;
        await new Promise((r) => setTimeout(r, 1100));
      }
      if (named) notes.push(`names: ${named} set`);
      if (firstRun) notes.push(`first run: saved ${members.length} members and ${invites.length} invites`);
    } catch (e) {
      notes.push("server: " + e.message);
    }
  }
  // 3b. a "reset all names" the owner started that isn't finished yet
  if (guild && cfg.nick_reset && !quick) {
    try {
      const { runAction: run } = await import("../lib/actions.js");
      const r = await run({ action: "reset_all_nicks", guild_id: guild });
      report.nick_reset_left = r.left;
      notes.push(`names reset: ${r.done} done, ${r.left} left`);
    } catch (e) { notes.push("names reset: " + e.message); }
  }

  // 4. bot status on the posted panels (full sync only)
  if (!quick) {
  const t0 = Date.now();
  let ms = null;
  try { await discord("GET", "/gateway"); ms = Date.now() - t0; } catch (e) { notes.push("ping: " + e.message); }
  report.ping_ms = ms;
  for (const p of cfg.panels || []) {
    await discord("PATCH", `/channels/${p.channel_id}/messages/${p.message_id}`,
                  { ...panelMessage(p.kind || "full", { online: ms !== null, ms, uptime: cfg.uptime, note: cfg.panel_note || "",
                                                         graph: `${cfg.site_url}/bot/status.png?v=${Date.now()}` }) })
      .catch((e) => { notes.push(`panel ${p.message_id}: ${e.message}`); if (e.status === 404) (report.dead_panels ||= []).push(p.message_id); });
  }
  }
  // 5. message counter: reads up to 100 new messages in up to 8 channels per run (oldest first),
  //    so the total catches up slowly without hitting Discord's rate limits.
  if (guild && !quick) {
    // Exact total from Discord's search (works when the bot is allowed to search; otherwise the counter below is used).
    try {
      const sr = await discord("GET", `/guilds/${guild}/messages/search?include_nsfw=true`);
      if (sr && Number.isFinite(sr.total_results)) report.msg_total_exact = sr.total_results;
    } catch (e) { notes.push("search: " + e.message); }
    try {
      const chans = (await discord("GET", `/guilds/${guild}/channels`)).filter((c) => [0, 5, 11, 12].includes(c.type));
      const cur = cfg.msg_cursor || {};
      const order = chans.sort((a, b) => (cur[a.id] ? 1 : 0) - (cur[b.id] ? 1 : 0) || Math.random() - 0.5).slice(0, 15);
      report.msg_counts = {};
      for (const c of order) {
        try {
          const batch = await discord("GET", `/channels/${c.id}/messages?limit=100&after=${cur[c.id] || "0"}`);
          if (!batch.length) { report.msg_counts[c.id] = { last: cur[c.id] || "0", add: 0 }; continue; }
          const last = batch.reduce((m, x) => (BigInt(x.id) > BigInt(m) ? x.id : m), "0");
          report.msg_counts[c.id] = { last, add: batch.length };
        } catch (e) { /* no access to this channel */ }
      }
    } catch (e) { notes.push("messages: " + e.message); }
  }
  try { await sitePost("/bridge/report", report); } catch (e) { notes.push("report: " + e.message); }
  return json({ ok: true, jobs: report.jobs.length, joins: report.joins.length, notes });
}
