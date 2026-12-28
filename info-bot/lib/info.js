import { createPublicKey, verify } from "node:crypto";

const DAY = 86400e3;
export const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

// Discord signs every request; anything else is refused.
export function signed(key, sig, time, body) {
  try {
    const pub = createPublicKey({ key: Buffer.concat([Buffer.from("302a300506032b6570032100", "hex"), Buffer.from(key, "hex")]), format: "der", type: "spki" });
    return verify(null, Buffer.from(time + body), pub, Buffer.from(sig, "hex"));
  } catch { return false; }
}

export const createdAt = (id) => Number((BigInt(id) >> 22n) + 1420070400000n);   // the creation time is inside every Discord ID

export function ageText(ms) {
  const d = Math.floor(ms / DAY), y = Math.floor(d / 365), m = Math.floor((d % 365) / 30);
  const n = (v, w) => `${v} ${w}${v === 1 ? "" : "s"}`;
  return y ? n(y, "year") + (m ? `, ${n(m, "month")}` : "") : m ? n(m, "month") : n(d, "day");
}

const plain = (s) => String(s).replace(/([\\*_~`|>\[\]()#-])/g, "\\$1");

export function card(u, member, now = Date.now()) {
  const at = createdAt(u.id), age = now - at, s = Math.floor(at / 1000);
  const kind = age >= 365 * DAY ? "✅ Old account" : age < 30 * DAY ? "⚠️ New account" : "🟡 Less than a year old";
  const fields = [
    { name: "Username", value: plain(u.username), inline: true },
    { name: "Display name", value: plain(u.global_name || "None"), inline: true },
    { name: "Discord ID", value: `\`${u.id}\`` },
    { name: "Account created", value: `<t:${s}:F>` },
    { name: "Account age", value: `${ageText(age)}\n${kind}` },
  ];
  if (member?.joined_at) fields.push({ name: "Joined this server", value: `<t:${Math.floor(Date.parse(member.joined_at) / 1000)}:F>` });
  if (u.bot) fields.push({ name: "Type", value: "Bot" });
  const e = { title: "Account info", color: 0x5865f2, fields };
  if (u.avatar) e.thumbnail = { url: `https://cdn.discordapp.com/avatars/${u.id}/${u.avatar}.png?size=256` };
  return e;
}

export const COMMANDS = [
  { name: "info", type: 1, description: "Account info of a Discord user", integration_types: [1], contexts: [0, 1, 2],
    options: [{ name: "user", description: "Pick a user", type: 6 }, { name: "id", description: "Or paste a Discord ID", type: 3, max_length: 25 }] },
  { name: "Info", type: 2, integration_types: [1], contexts: [0, 1, 2] },
];
