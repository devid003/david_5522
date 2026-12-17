# Dabid gateway bot (Vercel)

A Discord bot that never "logs in" — it runs as Vercel functions and only makes HTTPS requests
to Discord, so Render's IP problems (429) don't matter. The website on Render keeps all the data.

What it does
- `/verify` + **Verify** button: checks the website and gives the member role to approved members
- `/ticket` + **Open ticket** button: private ticket channel (member + staff), **Close ticket** button
- `/feedback` + **Feedback** button: form → feedback channel + the website's Feedback page
- `/panel` (admins): posts the Verify / Ticket / Feedback panel
- From the website: DM access codes, give/remove the role on approve/reject, ban/unban, post Prompt Logcat,
  Hop-in and invite logs
- Every 5 minutes (UptimeRobot → `/api/sync`): who joined and which invite they used, role sync
  (approved = role, everyone else = no role), bans, and any job the website couldn't hand over

## Setup

1. **Vercel → Add New → Project →** import `devid003/david_5522`, set **Root Directory** to `discord-bot`, Deploy.
2. **Vercel → Settings → Environment Variables**, then **Redeploy**:
   | Name | Value |
   |---|---|
   | `DISCORD_TOKEN` | Developer Portal → Bot → Reset Token |
   | `DISCORD_PUBLIC_KEY` | Developer Portal → General Information → Public Key |
   | `DISCORD_APP_ID` | Developer Portal → General Information → Application ID |
   | `WEBSITE_URL` | `https://david-05522.onrender.com` |
   | `BRIDGE_SECRET` | dashboard → Gateway → 🤖 Discord bot → Make secret (copy it) |
   | `STAFF_ROLE_ID` | optional: role that sees tickets |
3. **Developer Portal → Bot:** turn on **Server Members Intent**.
4. **Add the bot to the server** with Manage Roles, Ban Members, Manage Channels, Manage Server (for invites),
   View Channels, Send Messages:
   `https://discord.com/oauth2/authorize?client_id=APP_ID&scope=bot%20applications.commands&permissions=268504086`
   Then in **Server Settings → Roles** drag the bot's role **above** the member role.
5. **Developer Portal → General Information → Interactions Endpoint URL:** `https://YOUR-BOT.vercel.app/api/interactions` → Save
   (Discord checks it right away; it must say saved).
6. Open once in a browser: `https://YOUR-BOT.vercel.app/api/register?key=BRIDGE_SECRET` → adds the slash commands.
7. **Dashboard → Gateway → 🤖 Discord bot:** paste the bot URL, Server ID, member role ID and channel IDs → Save → **Test bot**.
8. **UptimeRobot → New monitor → HTTP(s)**, every 5 minutes:
   `https://YOUR-BOT.vercel.app/api/sync?key=BRIDGE_SECRET`
9. In Discord run `/panel` in your welcome channel.

The first sync only remembers the current members and invites; joins are reported from the second sync on.
Joins are matched to the invite whose use count went up. When several people join between two syncs,
the match follows join order and can be wrong; when one person joins, it's exact.
