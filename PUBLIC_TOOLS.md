# Devinity Public Tools

Public area on the same domain, separate from the private member area.

## Routes
- `/tools` — only Auto Clip, Studio Link, Auto Edit
- `/tools/auto-clip`, `/tools/studio-link`, `/tools/auto-edit`
- `/tools/login`, `/tools/auth/google/callback` — Gmail OAuth only
- `/about`, `/contact`, `/guides`, `/guides/<tool>`, `/privacy`, `/terms`
- `/ads.txt`, `/robots.txt`, `/sitemap.xml`
- `/tools/admin`, `/tools/admin/log.txt` — owner/admin session only

## Rules implemented
- Gmail-only sign-in; first login binds Gmail + device fingerprint + device cookie.
- Same Gmail + same device can log out/in. Dummy Gmail on same device is blocked.
- Different-device attempts are denied; three lock the public account for owner review.
- Owner Gmail(s) in `PUBLIC_TOOLS_OWNER_EMAILS` are exempt from device/dummy/limit locks.
- Server-side limit: 2 reserved downloads/day/account, reset midnight Asia/Manila.
- Signed download links expire in 10 minutes. Tampered credit/ad fields lock non-owner accounts.
- Owner-only DB events + hash-chained txt logs under `PUBLIC_TOOLS_LOG_DIR`.
- Jobs are queued as JSON in `PUBLIC_TOOLS_QUEUE_DIR`; a worker writes
  `<trace>.mp4` to `PUBLIC_TOOLS_OUTPUT_DIR`, or `<trace>.failed.txt` to refund the credit.
- Optional Drive save via webhook, or existing linked owner Drive user + folder ID.

## AdSense safety
Display ads only, labelled and separated from buttons/forms. No ad gate, no
click/download wording, no ads on login/admin/download/contact/error screens.
Set `ADSENSE_PUBLISHER_ID=ca-pub-...` and slot IDs, then verify `/ads.txt`.
AdSense approval is Google's decision; content pages and guides are provided,
but approval is not guaranteed.

## Required setup
1. Google Cloud OAuth web client: add redirect URI
   `https://davedevid.duckdns.org/tools/auth/google/callback`.
2. Set env vars from `.env.example` on Render/VPS (never commit real secrets).
3. Set `PUBLIC_TOOLS_OWNER_EMAILS`, `PUBLIC_CONTACT_EMAIL`, AdSense publisher/slots.
4. Optional: Drive webhook or owner Drive user + folder ID.
5. Redeploy Render and restart/update VPS; verify `/tools`, `/ads.txt`, owner login,
   new Gmail login, second download, third blocked, dummy blocked.
