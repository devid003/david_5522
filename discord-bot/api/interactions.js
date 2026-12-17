// POST /api/interactions — Discord sends slash commands, button clicks and forms here.
// Set it as "Interactions Endpoint URL" in the Developer Portal (General Information).
import { waitUntil } from "@vercel/functions";
import { verifyDiscord } from "../lib/verify.js";
import { discord, post } from "../lib/discord.js";
import { siteGet, sitePost, json } from "../lib/site.js";

const EPHEMERAL = 64;
const VIEW = 1024n, SEND = 2048n, HISTORY = 65536n, ATTACH = 32768n, MANAGE_CHANNELS = 16n;

const btn = (custom_id, label, style = 2, emoji) => ({ type: 2, style, custom_id, label, ...(emoji ? { emoji: { name: emoji } } : {}) });
const row = (...components) => ({ type: 1, components });
const linkBtn = (url, label) => ({ type: 2, style: 5, url, label });

async function editReply(i, message) {
  return discord("PATCH", `/webhooks/${i.application_id}/${i.token}/messages/@original`,
                 { allowed_mentions: { parse: [] }, ...message });
}

function later(i, work) {
  waitUntil(work().catch((e) => editReply(i, { content: `⚠ ${String(e.message || e).slice(0, 300)}` }).catch(() => {})));
  return json({ type: 5, data: { flags: EPHEMERAL } });
}

const userOf = (i) => i.member?.user || i.user || {};
const nameOf = (u) => (u.global_name ? `${u.global_name} (@${u.username})` : u.username || u.id);

async function doVerify(i) {
  const u = userOf(i);
  const m = await siteGet("/bridge/member", { user_id: u.id });
  if (m.status === "banned") return editReply(i, { content: "⛔ You are banned." });
  if (m.status !== "approved") {
    const text = m.status === "nolink"
      ? "You haven't gone through the website yet. Make an account and link this Discord account there."
      : m.status === "pending" ? "⏳ Your account is waiting for the owner's approval." : "❌ The owner didn't approve your account.";
    return editReply(i, { content: text, components: [row(linkBtn(m.gateway_url, "Open the website"))] });
  }
  const cfg = await siteGet("/bridge/config", { lite: 1 });
  if (cfg.role_id && i.guild_id) {
    await discord("PUT", `/guilds/${i.guild_id}/members/${u.id}/roles/${cfg.role_id}`, undefined, { reason: "Verified (approved on the website)" });
  }
  return editReply(i, { content: "✅ You're verified. Welcome!" });
}

async function doTicket(i, topic) {
  const u = userOf(i);
  if (!i.guild_id) return editReply(i, { content: "Use this inside the server." });
  const cfg = await siteGet("/bridge/config", { lite: 1 });
  const staff = (process.env.STAFF_ROLE_ID || "").trim();
  const overwrites = [
    { id: i.guild_id, type: 0, deny: String(VIEW) },
    { id: u.id, type: 1, allow: String(VIEW | SEND | HISTORY | ATTACH) },
    { id: i.application_id, type: 1, allow: String(VIEW | SEND | HISTORY | MANAGE_CHANNELS) },
  ];
  if (staff) overwrites.push({ id: staff, type: 0, allow: String(VIEW | SEND | HISTORY | ATTACH) });
  const ch = await discord("POST", `/guilds/${i.guild_id}/channels`, {
    name: `ticket-${(u.username || u.id).toLowerCase().replace(/[^a-z0-9_-]/g, "").slice(0, 20) || u.id}`,
    type: 0, parent_id: cfg.channels?.tickets || undefined, topic: `Ticket by ${nameOf(u)} (${u.id})${topic ? " · " + topic : ""}`.slice(0, 1000),
    permission_overwrites: overwrites,
  }, { reason: "Ticket opened" });
  await post(ch.id, {
    content: `<@${u.id}>${staff ? ` <@&${staff}>` : ""}`,
    embeds: [{ title: "🎫 Ticket", description: (topic ? `**Topic:** ${topic}\n\n` : "") + "Tell us what you need. Staff will answer here.", color: 0x5865f2 }],
    components: [row(btn("ticket_close", "Close ticket", 4, "🔒"))],
    allowed_mentions: { users: [u.id], roles: staff ? [staff] : [] },
  });
  await sitePost("/bridge/event", { kind: "ticket", user_id: u.id, name: nameOf(u), text: topic || "" }).catch(() => {});
  return editReply(i, { content: `🎫 Your ticket is open: <#${ch.id}>` });
}

async function doFeedback(i, text) {
  const u = userOf(i);
  const cfg = await siteGet("/bridge/config", { lite: 1 });
  if (cfg.channels?.feedback) {
    await post(cfg.channels.feedback, { embeds: [{ title: "💬 Feedback", description: text.slice(0, 3900), color: 0x3ccf7a,
                                                   footer: { text: `${nameOf(u)} · ${u.id}` } }], allowed_mentions: { parse: [] } });
  }
  await sitePost("/bridge/event", { kind: "feedback", user_id: u.id, name: nameOf(u), text });
  return editReply(i, { content: "Thanks! Your feedback was sent to the owner. 💬" });
}

const feedbackModal = () => json({ type: 9, data: {
  custom_id: "feedback_modal", title: "Send feedback",
  components: [row({ type: 4, custom_id: "text", label: "Your feedback", style: 2, min_length: 3, max_length: 1500, required: true })],
}});

function closeTicket(i) {
  const name = i.channel?.name || "";
  if (!name.startsWith("ticket-")) return json({ type: 4, data: { flags: EPHEMERAL, content: "This isn't a ticket channel." } });
  waitUntil(new Promise((r) => setTimeout(r, 3000)).then(() =>
    discord("DELETE", `/channels/${i.channel_id}`, undefined, { reason: `Ticket closed by ${userOf(i).id}` }).catch(() => {})));
  return json({ type: 4, data: { content: `🔒 Ticket closed by <@${userOf(i).id}>. This channel will be deleted.`, allowed_mentions: { parse: [] } } });
}

function panel() {
  const site = (process.env.WEBSITE_URL || "").replace(/\/$/, "");
  const rows = [row(btn("verify", "Verify", 3, "✅"), btn("ticket_open", "Open ticket", 1, "🎫"), btn("feedback_open", "Feedback", 2, "💬"))];
  if (site) rows.unshift(row(linkBtn(`${site}/join`, "Create account"), linkBtn(`${site}/members/login`, "Log in"),
                             linkBtn(`${site}/gateway`, "My gateway status")));
  return json({ type: 4, data: {
    embeds: [{ title: "Welcome! 👋", color: 0x5865f2, description:
      "**How to get in**\n" +
      "1. Press **Create account**. Use your exact Discord **username** (not your display name) and say who invited you.\n" +
      "2. Press **Link Discord account** on the website.\n" +
      "3. Wait for the owner to approve you.\n" +
      "4. Come back here and press **Verify** to get your role.\n\n" +
      "**Already have an account?** Press **Log in**.\nNeed help? Open a **ticket**. Ideas? Send **feedback**." }],
    components: rows,
  }});
}

export async function POST(request) {
  const raw = await request.text();
  if (!verifyDiscord(raw, request.headers.get("x-signature-ed25519"), request.headers.get("x-signature-timestamp"))) {
    return new Response("invalid request signature", { status: 401 });
  }
  const i = JSON.parse(raw);
  if (i.type === 1) return json({ type: 1 });                       // Discord checking the URL
  if (i.type === 2) {                                                // slash command
    const name = i.data.name;
    if (name === "verify") return later(i, () => doVerify(i));
    if (name === "ticket") return later(i, () => doTicket(i, i.data.options?.[0]?.value || ""));
    if (name === "close") return closeTicket(i);
    if (name === "feedback") return feedbackModal();
    if (name === "panel") return panel();
  }
  if (i.type === 3) {                                                // button
    const id = i.data.custom_id;
    if (id === "verify") return later(i, () => doVerify(i));
    if (id === "ticket_open") return later(i, () => doTicket(i, ""));
    if (id === "ticket_close") return closeTicket(i);
    if (id === "feedback_open") return feedbackModal();
  }
  if (i.type === 5 && i.data.custom_id === "feedback_modal") {       // feedback form sent
    const text = i.data.components?.[0]?.components?.[0]?.value || "";
    return later(i, () => doFeedback(i, text));
  }
  return json({ type: 4, data: { flags: EPHEMERAL, content: "Unknown action." } });
}

export function GET() {
  return json({ ok: true, hint: "Discord interactions endpoint (POST only)" });
}
