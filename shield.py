"""Flood shield for the website, in front of everything else (no database, no session work for blocked requests).

1. Every address has a budget: BURST requests at once, then RATE a second. Way above what a person (or a whole house
   on one connection) uses. Past it: 429. Keeps hammering: ignored for BLOCK seconds, then 2x, 4x … up to BLOCK_MAX.
2. "Under attack": when too many requests come from visitors with no valid cookie at once, new visitors get a tiny page
   that sets a cookie and reloads by itself (about a second). Simple flood bots don't pass it; members already logged in
   don't see it. It switches itself off when the flood stops.
This can't stop a flood bigger than the server's own internet line: only a network in front of it can (e.g. Cloudflare).
"""
import hashlib
import hmac
import ipaddress
import json
import time
from http.cookies import SimpleCookie

import itsdangerous

RATE, BURST = 30.0, 300.0
BLOCK_AFTER, BLOCK, BLOCK_MAX = 150, 120, 1800                # each new block of the same address is twice as long
ATTACK_RPS, ATTACK_WINDOW, ATTACK_HOLD = 60, 10, 300
MAX_ADDR = 20000
CHEAP = ("/static/", "/bridge/", "/bot/")                       # small files and the site's own servers
OPEN = CHEAP + ("/health", "/api/", "/oauth", "/auth/", "/ads.txt", "/robots.txt", "/sitemap.xml", "/.well-known/", "/tools", "/guides", "/about", "/contact", "/privacy", "/terms")         # never asked for the cookie page
MAIN = None                                                   # the shield in front of the real website (not a self-test)
STATS = {"blocked": 0, "seen": 0, "attack_until": 0.0, "last_attack": 0.0, "force": False}         # force: the owner's switch


def _addr(scope) -> str:
    """Same address rule as app._client_ip; a whole IPv6 /64 counts as one visitor."""
    ip = ""
    for k, v in scope.get("headers") or []:
        if k == b"x-forwarded-for":
            # LAST entry = appended by our own proxy (Render/Caddy); the first can be
            # faked by the visitor to dodge the rate limit with a new "address" each time.
            parts = [x.strip().strip('"').strip("[]") for x in v.decode("latin-1").split(",") if x.strip()]
            if parts:
                try:
                    ip = str(ipaddress.ip_address(parts[-1]))
                except ValueError:
                    ip = ""
            break
    ip = ip or (scope.get("client") or ("",))[0] or "?"
    if ":" in ip:
        try:
            return str(ipaddress.ip_network(ip + "/64", strict=False))
        except ValueError:
            pass
    return ip[:64]


class Shield:
    def __init__(self, app, secret: str, clock=time.time, stats=None):
        global MAIN
        self.app, self.clock = app, clock
        self.stats = STATS if stats is None else stats
        if stats is None:
            MAIN = self
        self.key = secret.encode()
        self.signer = itsdangerous.TimestampSigner(str(secret))
        self.addr = {}                       # address -> [budget, last time, refused, blocked until, blocks so far]
        self.win, self.strangers = 0, 0

    def _token(self, ip: str, day: int) -> str:
        return hmac.new(self.key, f"shield|{ip}|{day}".encode(), hashlib.sha256).hexdigest()[:32]

    def _known(self, scope, ip, now) -> bool:
        raw = b"; ".join(v for k, v in scope.get("headers") or [] if k == b"cookie").decode("latin-1")
        if not raw:
            return False
        try:
            c = SimpleCookie(raw)
        except Exception:  # noqa: BLE001
            return False
        if "dvs" in c:
            day = int(now // 86400)
            if any(hmac.compare_digest(c["dvs"].value.encode(), self._token(ip, d).encode()) for d in (day, day - 1)):
                return True
        if "session" in c:
            try:
                self.signer.unsign(c["session"].value.encode())
                return True
            except Exception:  # noqa: BLE001
                return False
        return False

    def _allowed(self, ip, path, now, method="GET") -> bool:
        a = self.addr.get(ip)
        if a is None:
            if len(self.addr) >= MAX_ADDR:                       # forget the quiet ones, keep the blocked ones
                self.addr = {k: v for k, v in self.addr.items() if v[3] > now or now - v[1] < 15 or (v[4] and now - v[3] < 3600)}
                if len(self.addr) >= MAX_ADDR:
                    self.addr = {k: v for k, v in self.addr.items() if v[3] > now}
                if len(self.addr) >= MAX_ADDR:
                    self.addr = {}
            a = self.addr[ip] = [BURST, now, 0, 0.0, 0]
        if a[3] > now:
            return False
        a[0] = min(BURST, a[0] + max(0.0, now - a[1]) * RATE)
        a[1] = now
        if a[0] >= BURST:
            a[2] = 0
            if a[4] and now - a[3] > 3600:                      # behaved for an hour: clean slate
                a[4] = 0
        cost = 0.2 if path.startswith(CHEAP) else (2.0 if method not in ("GET", "HEAD") else 1.0)  # writes cost double
        if a[0] >= cost:
            a[0] -= cost
            return True
        a[2] += 1
        if a[2] >= BLOCK_AFTER:
            a[2], a[3] = 0, now + min(BLOCK_MAX, BLOCK * 2 ** min(a[4], 8))
            a[4] += 1
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/health":
            return await self.app(scope, receive, send)
        now, path, ip = self.clock(), scope["path"], _addr(scope)
        st = self.stats
        st["seen"] = st.get("seen", 0) + 1
        if not self._allowed(ip, path, now, scope.get("method", "GET")):
            st["blocked"] += 1
            return await self._say(send, 429, "Too many requests. Wait a minute and try again.", retry=60)
        if path == "/" or path.startswith(OPEN) or self._known(scope, ip, now):
            return await self.app(scope, receive, send)
        w = int(now // ATTACK_WINDOW)
        if w != self.win:
            self.win, self.strangers = w, 0
        self.strangers += 1
        if self.strangers >= ATTACK_RPS * ATTACK_WINDOW:
            st["attack_until"], st["last_attack"] = now + ATTACK_HOLD, now
        if now >= st["attack_until"] and not st["force"]:
            return await self.app(scope, receive, send)
        st["blocked"] += 1
        if scope["method"] not in ("GET", "HEAD"):
            return await self._say(send, 503, "The website is busy. Open the page again and retry.", retry=5)
        await self._say(send, 503, self._page(ip, now), retry=5, html=True)

    def _page(self, ip, now) -> str:
        secure = "location.protocol==='https:'?';Secure':''"
        return ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                '<title>One moment</title><body style="background:#07060d;color:#f4f1ff;font:16px system-ui;display:grid;'
                'place-items:center;height:100vh;margin:0;text-align:center"><div><h2>Checking your browser…</h2>'
                '<p id="m">This takes about a second.</p><noscript>Please turn on JavaScript to continue.</noscript></div>'
                f'<script>document.cookie="dvs={self._token(ip, int(now // 86400))};path=/;max-age=86400;SameSite=Lax"+({secure});'
                'if(document.cookie.indexOf("dvs=")>=0)setTimeout(function(){location.reload()},900);'
                'else document.getElementById("m").textContent="Please allow cookies for this website, then reload.";'
                '</script></body></html>')

    @staticmethod
    async def _say(send, status, text, retry=5, html=False):
        body = text.encode() if html else json.dumps({"ok": False, "message": text, "msg": text, "error": text}).encode()
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"text/html; charset=utf-8" if html else b"application/json"),
            (b"content-length", str(len(body)).encode()), (b"retry-after", str(retry).encode()),
            (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})


def blocked_now() -> int:
    """How many addresses are being ignored at this moment (a number only, never the addresses)."""
    now = time.time()
    return sum(1 for a in list(MAIN.addr.values()) if a[3] > now) if MAIN else 0


async def self_test() -> dict:
    """Attack a private copy of the shield (nothing reaches the real website) and see if both guards really stop it."""
    passed, clock = [0], [1_000_000.0]

    async def site(scope, receive, send):
        passed[0] += 1

    async def drop(_msg):
        return None

    def ask(ip):
        return {"type": "http", "path": "/", "method": "GET", "headers": [(b"x-forwarded-for", ip.encode())], "client": ("0", 0)}
    out = {"limit": False, "check": False, "at": time.time()}
    sh = Shield(site, "self-test", clock=lambda: clock[0], stats={"blocked": 0, "attack_until": 0.0, "last_attack": 0.0, "force": False})
    for _ in range(int(BURST) + BLOCK_AFTER + 50):              # one address, far too many requests
        await sh(ask("192.0.2.1"), None, drop)
    before = passed[0]
    await sh(ask("192.0.2.2"), None, drop)                      # somebody else must still get in
    out["limit"] = 0 < before <= BURST + 5 and passed[0] == before + 1
    sh = Shield(site, "self-test", clock=lambda: clock[0], stats={"blocked": 0, "attack_until": 0.0, "last_attack": 0.0, "force": False})
    passed[0] = 0
    n = ATTACK_RPS * ATTACK_WINDOW
    for i in range(n + 200):                                    # many addresses at once, one request each
        await sh(ask(f"198.51.{i // 250}.{i % 250}"), None, drop)
    out["check"] = passed[0] < n + 5 and sh.stats["blocked"] >= 190
    return out
