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
- Same Gmail + same device can log out/in. Any other Gmail attempted on a bound device/cookie automatically bans that hardware, device cookie and IP address; the bound account is then blocked on that device/IP too.
- Owner admin (`/tools/admin`) lists active hardware/IP bans with Unban; Unlock and Reset device also clear the ban set. Owner Gmail is exempt and is never banned.
- Different-device attempts are denied; three lock the public account for owner review.
- Owner Gmail(s) in `PUBLIC_TOOLS_OWNER_EMAILS` are exempt from device/dummy/limit locks.
- Server-side limit: 2 reserved downloads/day/account, reset midnight Asia/Manila.
- Signed download links expire in 10 minutes. Tampered credit/ad fields lock non-owner accounts.
- Owner-only DB events + hash-chained txt logs under `PUBLIC_TOOLS_LOG_DIR`, including IP address and browser hardware info: phone/tablet/PC, model/platform when the browser provides it, RAM estimate (`deviceMemory`), CPU cores (`hardwareConcurrency`), GPU vendor/renderer, screen/pixel ratio, and storage quota/usage estimate. Exact SSD model and motherboard are not browser-accessible and are labelled unavailable, never faked. Admin shows the same hardware summary for users, bans and events.
- Jobs are queued in the database (`public_tool_jobs` is authoritative; a JSON
  mirror is written to `PUBLIC_TOOLS_QUEUE_DIR` for external workers) and the
  API returns immediately (no download in the request). If a configured
  queue/log/output directory is unwritable, the server falls back to a data
  dir beside the app, then the system temp dir — queueing never fails on a
  filesystem path. Parallel background worker threads
  (`PUBLIC_TOOLS_LOCAL_WORKERS`, default 4) download + cut, writing
  `<trace>.mp4` (one clip) or `<trace>.zip` (multiple clips) to
  `PUBLIC_TOOLS_OUTPUT_DIR`, or `<trace>.failed.txt` to refund the credit.
- Supported Auto Clip/Auto Edit links: YouTube, Google Drive file/folder,
  Dropbox file/folder, Frame.io, Vimeo, TikTok, Instagram, Facebook, direct
  MP4/MOV/WEBM/MKV, and generic public HTTPS video pages via yt-dlp.
  Folder links are listed (recursive for Dropbox) and the user chooses one
  video — the whole folder is never downloaded as a zip. Bad/private/
  login-only links return clear JSON errors and do not burn a download.
  `POST /tools/api/source/inspect` checks a link and lists folder videos.
- Auto Clip uses the member-style layout: Drive folder step, Whop/Vyro/My own
  clips, paste link, clips/length/quality/language/ratio/fit/caption options.
  Studio Link takes a scene brief + format/duration/camera; Auto Edit takes a
  source URL + style/ratio/length/captions/music. Options are saved with the job.
- The user's own Google Drive folder link is required before download (owner
  exempt) and is logged owner-only, so abuse can be traced without filling the
  website database.
- Jobs are routed across all three servers, displayed as Server 1 TikTok
  @_Devidz, Server 2 TikTok @_Devidz (`GH_SLOTS=40`) and Server 3 TikTok
  @_Devidz (4 workers) — and each server can report live
  status via `POST /tools/api/worker/heartbeat` with `PUBLIC_TOOLS_WORKER_TOKEN`.
  Status shows on `/tools`, every tool page, `/tools/api/workers` and admin.
- Capacity: a notice says only 15–20 members can use the public tools at once
  while the server is small. At 20 active users, new jobs get the waitlist popup
  “BE RIGHT BACK at your service TIKTOK: @_Devidz” and do not burn the daily limit.
- Optional Drive save via webhook, or existing linked owner Drive user + folder
  ID (outputs default to Dave's folder `1yW9FE85jQpPNeW8LbN5Atp21_1xvoVcY`; owner-only txt logs default to Dave's logs folder `1XeFt6EFH5JTdNeI9QVfF_RIbJ7MgfkcW` (`PUBLIC_TOOLS_LOG_DRIVE_FOLDER_ID` overrides). Actual Drive upload still needs `PUBLIC_TOOLS_DRIVE_OWNER_USER` linked account or the webhook; without it, txt logs remain owner-only on the server/admin page).

## AdSense safety
Display ads only, labelled “Advertisement” and separated from buttons/forms, in
sections before the paste form and before the download area on Auto Clip, Studio
Link and Auto Edit, plus the tools home and content pages. No forced watch/click
gate, no click/download wording, no ads on login/admin/download/contact/error
screens. Publisher ID defaults to `ca-pub-8910402269066271` (env `ADSENSE_PUBLISHER_ID` overrides). Set slot IDs
(`ADSENSE_SLOT_TOOLS_HOME`, `ADSENSE_SLOT_BEFORE_PASTE`,
`ADSENSE_SLOT_BEFORE_DOWNLOAD`, `ADSENSE_SLOT_CONTENT`), then verify `/ads.txt`.
AdSense approval is Google's decision; content pages and guides are provided,
but approval is not guaranteed. Note: `davedevid.duckdns.org` is a free
subdomain and AdSense may require a custom domain Dave owns.

## AdSense setup (Dave, one step at a time)
1. Go to https://adsense.google.com and sign in with your main Gmail.
2. Get started → enter the website → country Philippines → accept terms.
3. Complete account info with real name/address/phone matching your ID.
4. Copy the `ca-pub-...` publisher ID from the code AdSense shows.
5. Redeploy (publisher ID `ca-pub-8910402269066271` is the built-in default; env overrides), then
   open `https://davedevid.duckdns.org/ads.txt` and check your pub ID shows.
6. Back in AdSense: Sites → add/verify the site → Request review. Wait for
   Google's decision (days to weeks). Never click your own ads.
7. After approval: Ads → By ad unit → create Display ad units, copy each slot
   ID into `ADSENSE_SLOT_TOOLS_HOME`, `ADSENSE_SLOT_BEFORE_PASTE`,
   `ADSENSE_SLOT_BEFORE_DOWNLOAD`, `ADSENSE_SLOT_CONTENT`, redeploy.
8. Payments → add payment method, verify identity/address/PIN when asked.
   Payout threshold is usually $100. One AdSense account per person.

## Required setup
1. Google Cloud OAuth web client: add redirect URI
   `https://davedevid.duckdns.org/tools/auth/google/callback`.
2. Set env vars from `.env.example` on Render/VPS (never commit real secrets).
3. Set `PUBLIC_TOOLS_OWNER_EMAILS`, `PUBLIC_CONTACT_EMAIL`, AdSense publisher/slots.
4. Optional: Drive webhook or owner Drive user + folder ID.
5. Redeploy Render and restart/update VPS; verify `/tools`, `/ads.txt`, owner login,
   new Gmail login, second download, third blocked, dummy triggers hardware/IP ban, owner unban clears it.

## Maintenance / disable site (owner admin)

Owner admin (`/tools/admin`) has animated **Enable maintenance**, **Disable site** and
**Bring site live** buttons with a live status pill.

- **Maintenance ON:** `/tools`, `/tools/auto-clip`, `/tools/studio-link`, `/tools/auto-edit`,
  job APIs and downloads show the animated **MAINTENANCE** page (503) to the public.
- **Disable site:** the same public routes show the animated **SITE CAN'T BE REACHED** page (503).
- Owner (private admin session or owner Gmail) always keeps access, including
  `/tools/admin`, so the site can be brought back live. Login stays reachable for the owner.
- State is stored in `public_tool_settings.site_state`; emergency env overrides:
  `PUBLIC_TOOLS_MAINTENANCE=1` or `PUBLIC_TOOLS_DISABLED=1`.

## Speed: all servers together

- Tools are cached/preinstalled once per server (GitHub workflow tool cache with
  a stable key + restore-keys; ffmpeg/debs and the Python venv are checked and
  installed in parallel and skipped when present). No per-job reinstall, and
  yt-dlp is no longer reinstalled on every job.
- Direct files (Dropbox / Google Drive / MP4 links) download through 8 parallel
  Range connections with per-part resume; yt-dlp uses 32 concurrent fragments.
  Dropbox/Drive/MP4 links skip yt-dlp entirely on the clip worker.
- Clips render in parallel and job progress is real and combined: download
  MB/total drives 5–45%, clip rendering drives 55–95%, ready is 100%. The tool
  page poll shows `status — NN% message`.
