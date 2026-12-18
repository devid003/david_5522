// POST /api/do  — the website asks the bot to do one thing in Discord (DM, role, ban, post).
import { runAction } from "../lib/actions.js";
import { secretOk, whyUnauthorized, json } from "../lib/site.js";

export async function POST(request) {
  const token = (request.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
  if (!secretOk(token)) return json(whyUnauthorized(token), 401);
  let job;
  try { job = await request.json(); } catch { return json({ ok: false, error: "bad json" }, 400); }
  try {
    return json({ ok: true, result: await runAction(job) });
  } catch (e) {
    return json({ ok: false, error: String(e.message || e).slice(0, 300) });
  }
}

export function GET() {
  return json({ ok: true, bot: "Dabid gateway bot", hint: "POST only" });
}
