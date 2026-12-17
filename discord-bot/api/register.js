// GET /api/register?key=BRIDGE_SECRET  — run once (and after changing commands) to add the slash commands.
import { discord } from "../lib/discord.js";
import { secretOk, json, whyUnauthorized } from "../lib/site.js";

export const COMMANDS = [
  { name: "verify", description: "Check your website approval and get the member role" },
  { name: "ticket", description: "Open a private ticket with the staff",
    options: [{ type: 3, name: "topic", description: "What is it about?", required: false, max_length: 200 }] },
  { name: "close", description: "Close this ticket" },
  { name: "feedback", description: "Send feedback to the owner" },
  { name: "panel", description: "Post the Verify / Ticket / Feedback panel in this channel", default_member_permissions: "32" },
];

export async function registerCommands() {
  const res = await discord("PUT", `/applications/${process.env.DISCORD_APP_ID}/commands`, COMMANDS);
  return res.map((c) => c.name);
}

export async function GET(request) {
  const key = new URL(request.url).searchParams.get("key") || "";
  if (!secretOk(key)) return json(whyUnauthorized(key), 401);
  try {
    const res = await discord("PUT", `/applications/${process.env.DISCORD_APP_ID}/commands`, COMMANDS);
    return json({ ok: true, commands: res.map((c) => c.name) });
  } catch (e) {
    return json({ ok: false, error: e.message }, 500);
  }
}
