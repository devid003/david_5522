// Calls to the website (Render), which keeps all the data.
const site = () => (process.env.WEBSITE_URL || "").replace(/\/$/, "");
const auth = () => ({ Authorization: `Bearer ${process.env.BRIDGE_SECRET}`, "Content-Type": "application/json" });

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
  const s = process.env.BRIDGE_SECRET || "";
  if (s.length < 16 || typeof given !== "string" || given.length !== s.length) return false;
  let diff = 0;
  for (let i = 0; i < s.length; i++) diff |= s.charCodeAt(i) ^ given.charCodeAt(i);
  return diff === 0;
}

export const json = (data, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
