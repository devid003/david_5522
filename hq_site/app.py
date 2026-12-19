"""David_5522 HQ: the owner's own website. A city with the HQ office where the AI agents work.

It only shows things and passes requests to the main website (MAIN_URL) with a shared key (HQ_KEY).
Environment: HQ_PASSWORD (your login), HQ_KEY (same value as on the main website), MAIN_URL, SECRET_KEY.
"""
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.request

from starlette.applications import Starlette
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates

MAIN = os.getenv("MAIN_URL", "https://david-05522.onrender.com").rstrip("/")
KEY = os.getenv("HQ_KEY", "")
PASSWORD = os.getenv("HQ_PASSWORD", "")
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))
_FAILS: dict = {}


def _main(method, path, body=None, ctype="application/json", timeout=120):
    req = urllib.request.Request(MAIN + path, data=body, method=method,
                                 headers={"x-hq-key": KEY, "Content-Type": ctype, "User-Agent": "david5522-hq"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), r.headers.get("content-type", "")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("content-type", "")
    except Exception as e:  # noqa: BLE001
        return 502, json.dumps({"ok": False, "message": f"Main website not reachable ({type(e).__name__})"}).encode(), "application/json"


def _in(request: Request) -> bool:
    return request.session.get("hq") is True


async def home(request: Request):
    if not _in(request):
        return RedirectResponse("/login", status_code=303)
    request.session.setdefault("csrf", secrets.token_urlsafe(16))
    return templates.TemplateResponse(request, "index.html", {"csrf": request.session["csrf"], "niche": ""})


async def login(request: Request):
    err = ""
    if request.method == "POST":
        ip = request.headers.get("x-forwarded-for", "").split(",")[0] or (request.client.host if request.client else "")
        fails = [t for t in _FAILS.get(ip, []) if time.time() - t < 900]
        form = await request.form()
        if len(fails) >= 6:
            err = "Too many tries. Wait 15 minutes."
        elif PASSWORD and hmac.compare_digest(str(form.get("password", "")), PASSWORD):
            request.session.clear()
            request.session["hq"] = True
            return RedirectResponse("/", status_code=303)
        else:
            _FAILS[ip] = fails + [time.time()]
            err = "Wrong password." if PASSWORD else "Set HQ_PASSWORD on Render first."
    return HTMLResponse(f"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>HQ login</title>
<body style="margin:0;min-height:100vh;display:grid;place-items:center;background:radial-gradient(900px 500px at 50% 0,#1b2450,#0b1020);font:15px system-ui;color:#e9eefc">
<form method=post style="background:#121a2e;border:1px solid #ffffff1a;border-radius:18px;padding:28px;width:min(340px,90vw)">
<div style="font-size:22px;font-weight:800;margin-bottom:4px">🏢 David_5522 HQ</div><div style="opacity:.7;margin-bottom:16px">Owner only</div>
{f'<div style="color:#ff8a8a;margin-bottom:10px">{err}</div>' if err else ''}
<input type=password name=password autofocus placeholder="Password" style="width:100%;box-sizing:border-box;padding:12px;border-radius:10px;border:1px solid #ffffff26;background:#0b1124;color:#fff;font:inherit">
<button style="width:100%;margin-top:12px;padding:12px;border:0;border-radius:10px;background:#7c6cff;color:#fff;font-weight:800;font:inherit;cursor:pointer">Enter HQ</button></form>""")


async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


def _guard(request):
    if not _in(request):
        return JSONResponse({"ok": False}, status_code=401)
    return None


async def api_state(request: Request):
    if (r := _guard(request)):
        return r
    code, body, ct = _main("GET", "/hq/state", timeout=60)
    return Response(body, status_code=code, media_type=ct or "application/json")


async def api_post(request: Request):
    if (r := _guard(request)):
        return r
    what = request.path_params["what"]
    if what not in ("new", "approve", "chat"):
        return JSONResponse({"ok": False}, status_code=404)
    if request.headers.get("x-csrf") != request.session.get("csrf"):
        return JSONResponse({"ok": False, "message": "Reload the page."}, status_code=403)
    body = await request.body()
    code, out, ct = _main("POST", f"/hq/{what}", body, request.headers.get("content-type", "application/json"), timeout=180)
    return Response(out, status_code=code, media_type=ct or "application/json")


async def api_video(request: Request):
    if not _in(request):
        return RedirectResponse("/login", status_code=303)
    jid = request.path_params["jid"]
    if not jid.isalnum():
        return Response("Not found", status_code=404)
    dl = "?dl=1" if request.query_params.get("dl") else ""
    code, body, ct = _main("GET", f"/hq/video/{jid}{dl}", timeout=300)
    return Response(body, status_code=code, media_type=ct or "video/mp4",
                    headers={"Content-Disposition": f'{"attachment" if dl else "inline"}; filename="hq-{jid}.mp4"'})


app = Starlette(routes=[
    Route("/", home), Route("/login", login, methods=["GET", "POST"]), Route("/logout", logout, methods=["POST", "GET"]),
    Route("/api/state", api_state), Route("/api/video/{jid}", api_video), Route("/api/{what}", api_post, methods=["POST"]),
])
app.add_middleware(SessionMiddleware, secret_key=os.getenv("SECRET_KEY") or secrets.token_hex(32), https_only=True,
                   same_site="strict", max_age=14 * 24 * 3600)
