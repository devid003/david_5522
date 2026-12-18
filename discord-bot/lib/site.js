// Calls to the website (Render), which keeps all the data.
const site = () => (process.env.WEBSITE_URL || "").replace(/\/$/, "");
const auth = () => ({ Authorization: `Bearer ${(process.env.BRIDGE_SECRET || "").trim().replace(/^["']|["']$/g, "")}`, "Content-Type": "application/json" });

export async function siteGet(path, params = {}) {
  const q = new URLSearchParams(params).toString();
  const res = await fetch(`${site()}${path}${q ? "?" + q : ""}`, { headers: auth(), cache: "no-store" });
  if (!res.ok) throw new Error(`website answered ${res.status}`);
  return res.json();
}

export async function sitePost(path, body) {
  const res = await fetch(`${site()}${path}`, { method: "POST", headers: auth(), body: JSON.stringify(body) });
  if (!res.ok) throw new Error(`website answered ${res.status}`);
  return res.json();
}

export function secretOk(given) {
  const s = (process.env.BRIDGE_SECRET || "").trim().replace(/^["']|["']$/g, "");
  given = typeof given === "string" ? given.trim() : given;
  if (s.length < 16 || typeof given !== "string" || given.length !== s.length) return false;
  let diff = 0;
  for (let i = 0; i < s.length; i++) diff |= s.charCodeAt(i) ^ given.charCodeAt(i);
  return diff === 0;
}

export const json = (data, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });

// Explains a failed key check without showing the secret.
export function whyUnauthorized(given) {
  const s = process.env.BRIDGE_SECRET || "";
  const g = typeof given === "string" ? given : "";
  return {
    ok: false, error: "unauthorized",
    vercel_has_secret: s.length > 0,
    vercel_secret_length: s.length,
    your_key_length: g.length,
    same_start: s.length > 3 && g.slice(0, 4) === s.slice(0, 4),
    tip: !s ? "BRIDGE_SECRET is not set in Vercel (Production), or you didn't redeploy after adding it."
      : s.length < 16 ? "BRIDGE_SECRET in Vercel is too short. Copy the whole secret from the dashboard."
      : !g ? "Add ?key=YOUR_SECRET to the link."
      : g.trim() !== g || s.trim() !== s ? "There is a space at the start or end. Remove it."
      : "The key in the link is different from BRIDGE_SECRET in Vercel. Copy the secret from the dashboard again into both.",
  };
}
