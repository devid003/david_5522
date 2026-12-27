"""API keys the owner pastes on the dashboard (API keys page) instead of Render.

A key saved on the dashboard wins over the Render environment variable. Keys are stored
scrambled with the site's SECRET_KEY (not readable in the database as plain text) and are
never shown back in full: the page only shows the last 4 characters.
"""
import base64
import hashlib
import hmac
import os

import db

KEYS = {
    "elevenlabs": {"label": "ElevenLabs", "env": ["ELEVENLABS_API_KEY", "ELEVEN_LABS_API_KEY", "XI_API_KEY"],
                   "where": "elevenlabs.io → Profile → API Keys", "hint": "sk_..."},
    "fish": {"label": "Fish Audio", "env": ["FISH_API_KEY", "FISH_AUDIO_API_KEY"],
             "where": "fish.audio → API → API Keys", "hint": ""},
    "cf_account": {"label": "Cloudflare Account ID (images)", "env": ["CLOUDFLARE_ACCOUNT_ID"],
                   "where": "dash.cloudflare.com → Workers AI → Use REST API (Account ID)", "hint": "", "plain": True},
    "cf_token": {"label": "Cloudflare API Token (images)", "env": ["CLOUDFLARE_API_TOKEN"],
                 "where": "dash.cloudflare.com → Workers AI → Use REST API → Create a Workers AI API Token", "hint": ""},
    "pollinations": {"label": "Pollinations (images)", "env": ["POLLINATIONS_API_KEY"],
                     "where": "enter.pollinations.ai → Keys (use a secret key, sk_...)", "hint": "sk_..."},
    "gemini": {"label": "Google Gemini (prompt creator)", "env": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
               "where": "aistudio.google.com → Get API key (free)", "hint": "AIza..."},
    "tokenharbor": {"label": "TokenHarbor (DeepSeek for scripts)", "env": ["TOKENHARBOR_API_KEY"],
                    "where": "tokenharbor.ai → Dashboard → API keys", "hint": "thk_live_..."},
    "sandbase": {"label": "SandBase (free DeepSeek, 200 a day)", "env": ["SANDBASE_API_KEY"],
                 "where": "sandbase.ai → Console → API keys", "hint": "sk-..."},
    "onemin": {"label": "1min.AI (many models)", "env": ["ONEMIN_API_KEY"],
               "where": "app.1min.ai → API keys", "hint": "your 1min.AI API key"},
    "onemin_model": {"label": "1min.AI model ID", "env": ["ONEMIN_MODEL"], "plain": True,
                     "where": "the model's ID on 1min.AI (e.g. gpt-4o-mini)", "hint": "gpt-4o-mini"},
    "tokenharbor_model": {"label": "TokenHarbor model ID (empty = DeepSeek)", "env": ["TOKENHARBOR_MODEL"],
                          "where": "tokenharbor.ai/models (e.g. deepseek-v4-flash)", "hint": "deepseek-v4-flash", "plain": True},
    "agnes": {"label": "Agnes AI (video)", "env": ["AGNES_API_KEY"],
              "where": "platform.agnes-ai.com → Settings → API Keys", "hint": ""},
}


# Other settings that used to live only in Render. Saved on the dashboard they win over Render.
# (name, label, used for, secret?)
ENV_KEYS = [
    ("YOUTUBE_API_KEY", "YouTube Data API key", "Clip finder, Ranking mode, Top channels", True),
    ("GROQ_API_KEY", "Groq API key", "AI voice chat (/ai)", True),
    ("OPENAI_API_KEY", "OpenAI API key", "Discord image commands (OpenAI images)", True),
    ("POLLINATIONS_KEY", "Pollinations key (old tools)", "Create images tab, Auto edit, Daily word", True),
    ("WHOP_SCRAPER_API_KEY", "Whop scraper API key", "Whop campaign monitor", True),
    ("ANDROID_LOGCAT_API_KEY", "Android logcat key", "Android logcat upload", True),
    ("RESEND_API_KEY", "Resend API key", "Emails (feedback, reset)", True),
    ("SMTP_HOST", "SMTP host", "Emails (if not using Resend)", False),
    ("SMTP_USER", "SMTP user", "Emails (if not using Resend)", False),
    ("SMTP_PASS", "SMTP password", "Emails (if not using Resend)", True),
    ("FILES_S3_BUCKET", "Storage bucket name", "File uploader storage (B2 / R2 / S3)", False),
    ("FILES_S3_ENDPOINT", "Storage endpoint", "File uploader storage", False),
    ("FILES_S3_KEY_ID", "Storage key ID", "File uploader storage", True),
    ("FILES_S3_SECRET", "Storage secret key", "File uploader storage", True),
    ("FILES_S3_REGION", "Storage region", "File uploader storage", False),
    ("R2_BUCKET", "R2 videos bucket name", "Locked Auto clips, until the member unlocks them", False),
    ("R2_ENDPOINT", "R2 videos endpoint", "Finished videos (…r2.cloudflarestorage.com)", False),
    ("R2_KEY_ID", "R2 videos Access Key ID", "Finished videos", True),
    ("R2_SECRET", "R2 videos Secret Access Key", "Finished videos", True),
    ("R2_PUBLIC_URL", "R2 videos public URL (pub-....r2.dev)", "Finished videos", False),
]
_ENV_NAMES = {n for n, *_ in ENV_KEYS}


def env(name: str, default: str = "") -> str:
    """A setting from the dashboard (API keys page) if saved there, else the Render variable."""
    if name in _ENV_NAMES:
        try:
            saved = _dec(db.get_setting(f"apikey:env:{name}", "") or "")
        except Exception:          # database not ready yet (very first start)
            saved = ""
        if saved:
            return saved
    return _clean(os.getenv(name, "")) or default


def save_env(name: str, value: str) -> None:
    if name in _ENV_NAMES:
        db.set_setting(f"apikey:env:{name}", _enc(_clean(value)) if _clean(value) else "")


def share_env() -> list:
    """Save the keys that only this server (Render) has into the shared settings, so the website's VPS can use them too.
    Keys already saved on the dashboard are left alone. Returns the labels that were copied."""
    done = []
    for name, label, _used, _secret in ENV_KEYS:
        v = _clean(os.getenv(name, ""))
        if v and not _dec(db.get_setting(f"apikey:env:{name}", "") or ""):
            save_env(name, v)
            done.append(label)
    # Dashboard keys too (Gemini, TokenHarbor, ...): a key that only exists in
    # Render's environment showed as "From Render" on the API keys page while
    # Auto clip on the VPS said "Gemini key not set". Copy it to the shared
    # settings so every host sees the same key.
    for name, info in KEYS.items():
        if _dec(db.get_setting(f"apikey:{name}", "") or ""):
            continue
        v = next((_clean(os.getenv(e, "")) for e in info["env"] if _clean(os.getenv(e, ""))), "")
        if v:
            save(name, v)
            done.append(info["label"])
    return done


def env_status() -> list:
    out = []
    for name, label, used, secret in ENV_KEYS:
        try:
            saved = _dec(db.get_setting(f"apikey:env:{name}", "") or "")
        except Exception:
            saved = ""
        ev = _clean(os.getenv(name, ""))
        v = saved or ev
        shown = (("…" + v[-4:]) if secret else v) if v else ""
        out.append({"name": name, "label": label, "used": used, "secret": secret,
                    "source": "dashboard" if saved else ("render" if ev else ""), "shown": shown})
    return out


def _stream(n: int, nonce: bytes) -> bytes:
    seed = (os.getenv("SECRET_KEY", "") or "no-secret").encode()
    out, i = b"", 0
    while len(out) < n:
        out += hmac.new(seed, nonce + i.to_bytes(4, "big"), hashlib.sha256).digest()
        i += 1
    return out[:n]


def _enc(value: str) -> str:
    raw = value.encode()
    nonce = os.urandom(12)
    return "v1:" + base64.urlsafe_b64encode(nonce + bytes(a ^ b for a, b in zip(raw, _stream(len(raw), nonce)))).decode()


def _dec(stored: str) -> str:
    if not stored.startswith("v1:"):
        return ""
    try:
        blob = base64.urlsafe_b64decode(stored[3:].encode())
    except Exception:
        return ""
    nonce, data = blob[:12], blob[12:]
    try:
        out = bytes(a ^ b for a, b in zip(data, _stream(len(data), nonce))).decode()
    except UnicodeDecodeError:
        return ""
    # Wrong SECRET_KEY on this host decrypts to gibberish: treat as not set so
    # the env value (or a fresh share from the other host) can take over.
    if any(ord(c) < 32 or ord(c) == 127 for c in out):
        return ""
    return out


def _clean(v: str) -> str:
    return (v or "").strip().strip('"').strip("'").strip()


def get(name: str) -> str:
    saved = _dec(db.get_setting(f"apikey:{name}", "") or "")
    if saved:
        return saved
    for env in KEYS.get(name, {}).get("env", []):
        v = _clean(os.getenv(env, ""))
        if v:
            return v
    return ""


def save(name: str, value: str) -> None:
    db.set_setting(f"apikey:{name}", _enc(_clean(value)) if _clean(value) else "")


def status() -> list:
    out = []
    for name, info in KEYS.items():
        saved = _dec(db.get_setting(f"apikey:{name}", "") or "")
        env = next((_clean(os.getenv(e, "")) for e in info["env"] if _clean(os.getenv(e, ""))), "")
        key = saved or env
        out.append({"name": name, **info, "source": "dashboard" if saved else ("render" if env else ""),
                    "last4": key[-4:] if key else ""})
    return out


def test(name: str) -> str:
    """Checks the key with the provider. Returns a short result line."""
    import json
    import urllib.error
    import urllib.request
    key = get(name)
    if not key:
        return "No key saved."
    if name == "gemini":
        req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=50",
                                     headers={"x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                n = len(json.loads(r.read() or b"{}").get("models", []))
            return f"Works: Gemini accepted the key ({n} models available)."
        except urllib.error.HTTPError as e:
            return {400: "Rejected: the key is wrong.", 403: "Rejected: the key isn't allowed (check API restrictions)."}.get(
                e.code, f"Gemini answered with error {e.code}.")
        except Exception as e:
            return f"Couldn't reach Gemini: {type(e).__name__}."
    if name == "pollinations":
        req = urllib.request.Request("https://gen.pollinations.ai/image/models",
                                     headers={"Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read() or b"[]")
            items = data if isinstance(data, list) else data.get("data", [])
            ids = [(m.get("id") or m.get("name")) if isinstance(m, dict) else str(m) for m in items]
            return f"Reached Pollinations: {len(ids)} image models listed. Generate one image to confirm the key."
        except urllib.error.HTTPError as e:
            return f"Pollinations answered with error {e.code}."
        except Exception as e:
            return f"Couldn't reach Pollinations: {type(e).__name__}."
    if name in ("cf_account", "cf_token"):
        acct, tok = get("cf_account"), get("cf_token")
        if not acct or not tok:
            return "Saved. Add both the Cloudflare Account ID and the API Token to test."
        req = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/models/search?per_page=1",
                                     headers={"Authorization": f"Bearer {tok}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                ok = json.loads(r.read() or b"{}").get("success")
            return "Works: Cloudflare accepted the Account ID and token." if ok else "Cloudflare answered, but not with success."
        except urllib.error.HTTPError as e:
            return {401: "Rejected: the token is wrong or expired.",
                    403: "Rejected: the token doesn't have Workers AI permission, or the Account ID doesn't match.",
                    404: "Rejected: that Account ID wasn't found."}.get(e.code, f"Cloudflare answered with error {e.code}.")
        except Exception as e:
            return f"Couldn't reach Cloudflare: {type(e).__name__}."
    if name == "agnes":
        req = urllib.request.Request("https://apihub.agnes-ai.com/v1/models",
                                     headers={"Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read() or b"{}")
            ids = [m.get("id", "") for m in data.get("data", []) if "video" in str(m.get("id", "")).lower()]
            return "Works." + (f" Video models: {', '.join(ids[:6])}" if ids else "")
        except urllib.error.HTTPError as e:
            return {401: "Rejected: the key is wrong or was deleted."}.get(e.code, f"Agnes answered with error {e.code}.")
        except Exception as e:
            return f"Couldn't reach Agnes AI: {type(e).__name__}."
    if name in ("onemin", "onemin_model"):
        key = get("onemin")
        if not key:
            return "Saved. Add the 1min.AI key to test."
        model = get("onemin_model") or "gpt-4o-mini"
        try:
            q = urllib.request.Request("https://api.1min.ai/openai/v1/chat/completions", method="POST",
                                       data=json.dumps({"model": model, "messages": [{"role": "user", "content": "Say OK"}], "max_tokens": 5}).encode(),
                                       headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0 devinity"})
            with urllib.request.urlopen(q, timeout=60) as r:
                json.loads(r.read() or b"{}")
            return f"Works: 1min.AI answered with {model}."
        except Exception:
            pass
        body = json.dumps({"type": "CHAT_WITH_AI", "model": model, "promptObject": {"prompt": "Say OK", "isMixed": False}}).encode()
        req = urllib.request.Request("https://api.1min.ai/api/features", data=body, method="POST",
                                     headers={"API-KEY": key, "Content-Type": "application/json", "User-Agent": "Mozilla/5.0 devinity"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                json.loads(r.read() or b"{}")
            return f"Works: 1min.AI answered with {model}."
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read(300).decode("utf-8", "replace")
            except Exception:
                pass
            return {401: "Rejected: the key is wrong.", 403: "Rejected: the key has no permission.",
                    402: "The key works, but the account has no credits."}.get(e.code, f"1min.AI error {e.code} with model {model}: {detail[:150]}")
        except Exception as e:
            return f"Couldn't reach 1min.AI: {type(e).__name__}."
    if name == "sandbase":
        key = get("sandbase")
        body = json.dumps({"model": "deepseek/deepseek-v4.1-flash:free", "messages": [{"role": "user", "content": "Say OK"}], "max_tokens": 5}).encode()
        req = urllib.request.Request("https://api.sandbase.ai/v1/chat/completions", data=body, method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0 devinity"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                json.loads(r.read() or b"{}")
            return "Works: free DeepSeek V4.1 Flash answered (limit 20 a minute, 200 a day)."
        except urllib.error.HTTPError as e:
            return {401: "Rejected: the key is wrong or was deleted.", 429: "The key works, but today's free limit is used up.",
                    402: "The key works, but the account needs credits."}.get(e.code, f"SandBase error {e.code}.")
        except Exception as e:
            return f"Couldn't reach SandBase: {type(e).__name__}."
    if name in ("tokenharbor", "tokenharbor_model"):
        key = get("tokenharbor")
        if not key:
            return "Saved. Add the TokenHarbor key to test."
        hdr = {"Authorization": f"Bearer {key}", "User-Agent": "Mozilla/5.0 devinity"}
        ids = []
        try:
            with urllib.request.urlopen(urllib.request.Request("https://tokenharbor.ai/v1/models", headers=hdr), timeout=20) as r:
                ids = [m.get("id", "") for m in json.loads(r.read() or b"{}").get("data", [])]
        except Exception:
            pass
        ds = [i for i in ids if "deepseek" in i.lower()]
        model = get("tokenharbor_model") or next((i for i in ds if "flash" in i or "chat" in i), ds[0] if ds else "deepseek-v4-flash")
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Say OK"}], "max_tokens": 5}).encode()
        req = urllib.request.Request("https://tokenharbor.ai/v1/chat/completions", data=body, method="POST",
                                     headers=dict(hdr, **{"Content-Type": "application/json"}))
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                json.loads(r.read() or b"{}")
            return f"Works: TokenHarbor answered with {model}." + (f" DeepSeek models: {', '.join(ds[:5])}" if ds else "")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read(300).decode("utf-8", "replace")
            except Exception:
                pass
            hint = (f" Models it has: {', '.join(ids[:8])}. Put one in 'TokenHarbor model ID'." if ids and e.code in (400, 404) else "")
            return {401: "Rejected: the key is wrong or was deleted.", 402: "The key works, but the account has no credits.",
                    403: "Rejected: the key has no permission."}.get(e.code, f"TokenHarbor error {e.code} with model {model}: {detail[:150]}") + hint
        except Exception as e:
            return f"Couldn't reach TokenHarbor: {type(e).__name__}."
    if name == "elevenlabs":
        req = urllib.request.Request("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": key})
    else:
        req = urllib.request.Request("https://api.fish.audio/model?page_size=1&self=true",
                                     headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read() or b"{}")
        if name == "elevenlabs":
            return f"Works: {len(data.get('voices', []))} voices available."
        return "Works: Fish Audio accepted the key."
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read(400).decode("utf-8", "replace").lower()
        except Exception:
            pass
        if name == "elevenlabs" and ("missing_permissions" in detail or "permission" in detail):
            return ("Key is real, but it can't read your voice list. Text to speech may still work with the built-in "
                    "voices. To use all your voices: elevenlabs.io → API Keys → edit the key → turn on Voices (Read) "
                    "and Text to Speech (Access).")
        return {401: "Rejected: the key is wrong or was deleted.", 403: "Rejected: the key has no permission."}.get(
            e.code, f"The provider answered with error {e.code}.")
    except Exception as e:
        return f"Couldn't reach the provider: {type(e).__name__}."
