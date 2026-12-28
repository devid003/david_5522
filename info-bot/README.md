# Info bot (private)

`/info` shows a user's account creation date, age, username, display name and Discord ID. Only `OWNER_ID` can use it, and only the owner sees the answer.
It is installed on the owner's account, not in a server, so it goes wherever the owner goes.

1. discord.com/developers/applications: New Application. In **Installation** tick only **User Install** and set Install Link to **None**. In **Bot** turn **Public Bot** off.
2. Vercel: import this repo again as a new project, Root Directory `info-bot`. Environment variables: `DISCORD_APP_ID`, `DISCORD_PUBLIC_KEY`, `DISCORD_TOKEN`, `OWNER_ID`.
3. Discord, **General Information**: Interactions Endpoint URL = `https://YOUR-PROJECT.vercel.app/api/interactions`.
4. Open `https://YOUR-PROJECT.vercel.app/api/register`, then open the `install` link it shows.
