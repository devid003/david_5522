# Dabid Bots — Website gateway + member area (no Discord bot)

One website runs everything. **There is no Discord bot anymore**, so Discord can't block the server's IP with a 429 for bot logins.

**Gateway (how people get into your Discord server)**
1. They create a website account on `/join`.
2. They press **Link Discord account** (Discord login, OAuth2 `identify` only). Their IP address and its location (city, region, country, ISP) are saved.
3. You approve or reject them on the dashboard **Gateway** page (also shown on Overview).
4. Approved members see your **Discord invite link** on their gateway page and can open the member area. Nobody else ever sees the invite.

**Member area:** prompt library, AI image / video / voice-over studios, auto edit, raw clips, SFX, downloads, **Upload times + USD/PHP** (moved from the bot), feedback.

**Dashboard:** Overview, Gateway, Access codes, IP Locator, Device Logs, Feedback, Website Accounts, Prompts, Member accounts, API keys, and the rest of the website tools.

## Gateway setup (once)
1. Discord Developer Portal → your application → **OAuth2**. Copy the **Client ID** and **Client Secret**.
2. Dashboard → **Gateway** → Settings: paste the Client ID, Client Secret and your server's **invite link** (`https://discord.gg/...`). Tip: make the invite never expire.
3. In the Developer Portal under OAuth2 → **Redirects**, add the exact Redirect URL shown on the Gateway page (`https://YOUR-APP.onrender.com/gateway/discord/callback`).
4. Optional: set `PUBLIC_URL` on Render to your site address so the redirect always uses it.

Members who were approved under the old bot (Discord-linked and registered) keep working without doing anything. Linked members who were never approved show up in the Gateway waiting list the next time they log in.

## Files
| File | What it does |
|---|---|
| `app.py` | The website (dashboard + member area) |
| `gateway.py` | Gateway: accounts, Discord link (OAuth2), approvals, IP location, access codes |
| `webtimes.py` | Upload times + USD/PHP for the member page |
| `niches.py` | Best upload windows (Mon–Sun, ET) + hashtags — edit here |
| `db.py` | Database |
| `templates/` | Pages |

## Run on your PC
```
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env      # then fill it in
python app.py               # open http://localhost:8000
```

## Deploy on Render
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `uvicorn app:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*"`
- **Health Check Path:** `/health`
- **Environment:** `PYTHON_VERSION=3.12.7`, `ADMIN_PASSWORD`, `SECRET_KEY`, `DATABASE_URL` (Neon/Supabase Postgres), `OWNER_IDS`, `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `PUBLIC_URL`, `DISPLAY_TZ=Asia/Manila`. `DISCORD_TOKEN` is no longer used: delete it.
- Free plan sleeps after ~15 min without traffic: ping `https://YOUR-APP.onrender.com/health` every 5 min with UptimeRobot.

## Security
- Never put real values in `.env.example` or any file in the repo. Secrets go only in `.env` (ignored by git) or Render's Environment tab.
- Keep the GitHub repo **private**.
