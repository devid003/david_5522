// The welcome / login panel the bot posts (also used by /panel).
const btn = (custom_id, label, style = 2, emoji) => ({ type: 2, style, custom_id, label, ...(emoji ? { emoji: { name: emoji } } : {}) });
const link = (url, label, emoji) => ({ type: 2, style: 5, url, label, ...(emoji ? { emoji: { name: emoji } } : {}) });
const row = (...components) => ({ type: 1, components });

function statusField(st) {
  if (!st) return [];
  const when = Math.floor(Date.now() / 1000);
  return [{ name: "Bot status", value: `${st.online ? "🟢 Online" : "🔴 Offline"} · ping **${st.ms ?? "?"} ms** · checked <t:${when}:R>` +
           (st.note ? `\n${st.note}` : ""), inline: false }];
}

export function panelMessage(kind = "full", status = null) {
  const site = (process.env.WEBSITE_URL || "").replace(/\/$/, "");
  const loginRow = site ? [row(link(`${site}/join`, "Create account", "📝"), link(`${site}/members/login`, "Log in", "🔐"),
                               link(`${site}/gateway`, "My status", "⏳"))] : [];
  if (kind === "login") {
    return {
      embeds: [{
        title: "🔐 Members: log in here", color: 0x5865f2,
        description:
          "**Website:** " + (site || "(set WEBSITE_URL)") + "\n\n" +
          "**New here?** Press **Create account**.\n" +
          "• Username = your exact **Discord username** (not your display name)\n" +
          "• Type the Discord username of the member who **invited** you\n" +
          "• Then press **Link Discord account** and wait for approval\n\n" +
          "**Already a member?** Press **Log in** to open the lessons, prompts, raw clips and tools.\n" +
          "**Waiting?** Press **My status** to see if you're approved.",
        fields: statusField(status),
      }],
      components: loginRow,
      allowed_mentions: { parse: [] },
    };
  }
  return {
    embeds: [{
      title: "Welcome! 👋 How to get in", color: 0x5865f2,
      description:
        "1. Press **Create account**. Use your exact Discord **username** (not your display name) and say who invited you.\n" +
        "2. On the website press **Link Discord account**.\n" +
        "3. Wait for the owner to approve you.\n" +
        "4. Come back here and press **Verify** — you get the member role and the server opens up.\n\n" +
        "Already approved but can't see the channels? Press **Verify**.\n" +
        "Need help? **Open ticket**. Ideas? **Feedback**.",
      fields: statusField(status),
    }],
    components: [...loginRow, row(btn("verify", "Verify", 3, "✅"), btn("ticket_open", "Open ticket", 1, "🎫"), btn("feedback_open", "Feedback", 2, "💬"))],
    allowed_mentions: { parse: [] },
  };
}
