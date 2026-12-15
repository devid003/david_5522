---
name: raw-clips
description: Search, take and list Raw clips from the Syndicate member website (david-05522.onrender.com). Use when the user asks for raw clips, free clips, original footage for a topic, to take/claim a clip, or to see their clips.
---

# Raw clips (Syndicate member website)

Raw clips are original, unedited YouTube clips that the website finds every day. Each clip can be taken by
**one member only**: once taken it disappears for everyone else. Members can take a limited number per 24 hours.

## Login (the member's personal key)

Every call needs the member's **Claude key** (it starts with `RCS-`).
- If the user hasn't given it in this conversation, ask for it: "Paste your Raw clips Claude key. Make it on the
  website: Raw clips → Use Raw clips in Claude → Make my Claude key."
- Never write the key into files, memory or messages to anyone else. Don't repeat it back in full.
- If the API answers 401, the key is wrong or was replaced: ask the user to make a new one on the Raw clips page.
- If it answers 403, the member's access isn't active: tell them to check the gateway page or ask the owner.

## API

Base URL: `https://david-05522.onrender.com`

The key can be sent as `?key=RCS-...` or as the header `Authorization: Bearer RCS-...`. Prefer the header when
the tool allows headers (curl, a script); use `?key=` with a plain URL fetch.

| What | Request | Answer |
|---|---|---|
| Find free clips | `GET /api/rawclips/search?q=WORDS&topic=TOPIC&length=short\|long&sort=new\|views&limit=20` | `{"ok", "clips": [...], "topics": [...], "can_take_today"}` |
| Take a clip | `POST /api/rawclips/take?id=CLIP_ID` (GET also works) | `{"ok", "clip"}` or `{"ok": false, "error"}` |
| My clips | `GET /api/rawclips/mine` | `{"ok", "clips": [...]}` |

Each clip: `id, title, channel, url, seconds, length, views, topic, platform, thumb, taken_at`.
`q` matches words in the title and channel. `topic` must be one of the names in `topics`. `limit` is at most 50.

Example with curl:
```bash
curl -s -H "Authorization: Bearer $KEY" "https://david-05522.onrender.com/api/rawclips/search?q=cat&length=short"
curl -s -X POST -H "Authorization: Bearer $KEY" "https://david-05522.onrender.com/api/rawclips/take?id=123"
```

## How to help

1. **Searching**: call search with the user's words. Show a short list: number, title, length, views, topic and the
   link. Mention how many they can still take today (`can_take_today`). If nothing comes back, try fewer words or
   no `q` with a `topic`, and show the available topics.
2. **Taking**: taking is permanent and uses one of today's takes, so only take a clip the user picked (by number,
   title or id). Never take clips on your own or in bulk without them asking for that exact number.
   If the answer says someone already took it (409), say so and offer the next free one.
   If it says the daily limit is reached (429), tell them when to come back (24 hours after their oldest take today).
3. **My clips**: list their taken clips with links, newest first.
4. The website may be asleep on the free plan: if the first call times out, wait a few seconds and try once more.
