// Discord sends /info and the right-click "Info" here. Only OWNER_ID gets an answer, and only the owner sees it.
import { signed, json, card } from "../lib/info.js";

const say = (data) => json({ type: 4, data: { flags: 64, allowed_mentions: { parse: [] }, ...data } });

export async function POST(request) {
  const body = await request.text();
  if (!signed((process.env.DISCORD_PUBLIC_KEY || "").trim(), request.headers.get("x-signature-ed25519") || "", request.headers.get("x-signature-timestamp") || "", body)) {
    return new Response("bad signature", { status: 401 });
  }
  const i = JSON.parse(body);
  if (i.type === 1) return json({ type: 1 });
  const me = (i.member?.user || i.user || {}).id, owner = (process.env.OWNER_ID || "").trim();
  if (!owner || me !== owner) return say({ content: "This bot is private." });

  const o = Object.fromEntries((i.data.options || []).map((x) => [x.name, x.value]));
  const typed = String(o.id || "").replace(/[<@!>\s]/g, "");
  if (typed && !/^\d{17,20}$/.test(typed)) return say({ content: "That isn't a Discord ID. It has 17 to 20 digits." });
  const id = i.data.target_id || o.user || typed || me;
  let u = i.data.resolved?.users?.[id] || (id === me ? i.member?.user || i.user : null);
  if (!u) {
    const r = await fetch(`https://discord.com/api/v10/users/${id}`, { headers: { Authorization: `Bot ${(process.env.DISCORD_TOKEN || "").trim()}` }, signal: AbortSignal.timeout(2200) }).catch(() => null);
    if (!r?.ok) return say({ content: r?.status === 404 ? "No Discord user has this ID." : r?.status === 401 ? "DISCORD_TOKEN is wrong or missing in Vercel." : "Discord didn't answer. Try again." });
    u = await r.json();
  }
  return say({ embeds: [card(u, i.data.resolved?.members?.[id])] });
}
