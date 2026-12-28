// Open once after deploying: tells Discord which commands this bot has. Always sends the same list, so opening it again changes nothing.
import { COMMANDS, json } from "../lib/info.js";

export async function GET() {
  const id = (process.env.DISCORD_APP_ID || "").trim(), token = (process.env.DISCORD_TOKEN || "").trim();
  if (!id || !token || !process.env.OWNER_ID || !process.env.DISCORD_PUBLIC_KEY) return json({ ok: false, error: "Add DISCORD_APP_ID, DISCORD_PUBLIC_KEY, DISCORD_TOKEN and OWNER_ID in Vercel, then redeploy." }, 500);
  const r = await fetch(`https://discord.com/api/v10/applications/${id}/commands`, { method: "PUT", headers: { Authorization: `Bot ${token}`, "Content-Type": "application/json" }, body: JSON.stringify(COMMANDS) });
  return r.ok ? json({ ok: true, install: `https://discord.com/oauth2/authorize?client_id=${id}&integration_type=1&scope=applications.commands` }) : json({ ok: false, error: `Discord said ${r.status}` }, 502);
}
