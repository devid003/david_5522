// The verification panel the bot posts (also used by /panel and edited every minute with the bot status).
const btn = (custom_id, label, style = 2, emoji) => ({ type: 2, style, custom_id, label, ...(emoji ? { emoji: { name: emoji } } : {}) });
const link = (url, label, emoji) => ({ type: 2, style: 5, url, label, ...(emoji ? { emoji: { name: emoji } } : {}) });
const row = (...components) => ({ type: 1, components });

export function panelMessage(kind = "full", st = null) {
  const site = (process.env.WEBSITE_URL || "").replace(/\/$/, "");
  const name = (st && st.title) || process.env.SERVER_NAME || "Syndicate";
  const when = Math.floor(Date.now() / 1000);
  const online = st ? st.online : null;
  const verifyHere = false;   // Verify lives only in its own channel (kind "verify")
  const statusLine = st
    ? `${online ? "🟢 **Bot online**" : "🔴 **Bot offline**"}  ·  ping **${st.ms ?? "—"} ms**` +
      (st.uptime != null ? `  ·  uptime **${st.uptime}%**` : "") + `  ·  <t:${when}:R>`
    : "";

  const steps =
    "**1 · Create account** — use your exact Discord **username** (not your display name) and who invited you\n" +
    "**2 · Link Discord** — on the website, press **Link Discord account**\n" +
    "**3 · Wait** — the owner approves you (you get a DM)\n" +
    "**4 · Verify** — press **Verify** to get your role and unlock the server";

  const embed = {
    color: online === false ? 0xff5c5c : 0x5865f2,
    author: { name: `${name} · Verification` },
    title: "🔐 Get access to the server",
    description: (statusLine ? statusLine + "\n\n" : "") + steps +
      (verifyHere ? "\n\n-# Already approved but you see no channels? Press **Verify**. Need help? **Open ticket**."
                  : "\n\n-# Approved? Go to the **verify** channel and press **Verify**. Need help? **Open ticket**."),
    footer: { text: "One account per person · one device · bypass = ban" },
  };
  if (st && st.graph) embed.image = { url: st.graph };

  const rows = [];
  if (kind === "verify") {
    return {
      embeds: [{
        color: 0x3ccf7a, author: { name: `${name} · Verification` }, title: "✅ One-click verify",
        description: "Already **approved on the website**? Press **Verify** — you get your member role and name, " +
          "and the server unlocks.\n\nNot approved yet? Make your account first" + (site ? ` at **${site}/join**` : "") + ".",
        footer: { text: "Your website account must be linked to this Discord account" },
      }],
      components: [row(btn("verify", "Verify", 3, "✅"), ...(site ? [link(`${site}/gateway`, "My status", "⏳")] : []))],
      allowed_mentions: { parse: [] },
    };
  }
  if (kind === "login") {
    if (site) rows.push(row(link(`${site}/join`, "Create account", "📝"), link(`${site}/members/login`, "Log in", "🔐"),
                            link(`${site}/gateway`, "My status", "⏳")));
    embed.title = "🔐 Where to log in";
    embed.description = (statusLine ? statusLine + "\n\n" : "") +
      `**Website:** ${site}\n\n**New?** Press **Create account**.\n**Member?** Press **Log in** for lessons, prompts, raw clips and tools.`;
    return { embeds: [embed], components: rows, allowed_mentions: { parse: [] } };
  }
  rows.push(row(...(verifyHere ? [btn("verify", "Verify", 3, "✅")] : []),
                ...(site ? [link(`${site}/join`, "Create account", "📝"), link(`${site}/members/login`, "Log in", "🔐")] : [])));
  rows.push(row(btn("ticket_open", "Open ticket", 1, "🎫"), btn("feedback_open", "Feedback", 2, "💬"),
                ...(site ? [link(`${site}/gateway`, "My status", "⏳"), link(`${site}/status`, "Live status", "📈")] : [])));
  return { embeds: [embed], components: rows, allowed_mentions: { parse: [] } };
}
