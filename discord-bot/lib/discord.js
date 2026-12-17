// Small Discord REST helper (no bot ever "logs in": every call is a plain HTTPS request).
const API = "https://discord.com/api/v10";
const UA = "DiscordBot (https://github.com/devid003/david_5522, 1.0)";

export async function discord(method, path, body, { reason } = {}) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const headers = { Authorization: `Bot ${process.env.DISCORD_TOKEN}`, "User-Agent": UA };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (reason) headers["X-Audit-Log-Reason"] = encodeURIComponent(reason).slice(0, 500);
    const res = await fetch(API + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    if (res.status === 429 && attempt === 0) {
      const data = await res.json().catch(() => ({}));
      const wait = Math.min(Number(data.retry_after || 1), 5);
      await new Promise((r) => setTimeout(r, wait * 1000 + 100));
      continue;
    }
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = text; }
    if (!res.ok) {
      const msg = (data && data.message) || text || res.statusText;
      const err = new Error(`Discord ${res.status}: ${String(msg).slice(0, 200)}`);
      err.status = res.status;
      throw err;
    }
    return data;
  }
  throw new Error("Discord is busy (429). Try again later.");
}

export async function sendDM(userId, message) {
  const ch = await discord("POST", "/users/@me/channels", { recipient_id: String(userId) });
  return discord("POST", `/channels/${ch.id}/messages`, message);
}

export const post = (channelId, message) => discord("POST", `/channels/${channelId}/messages`, message);
