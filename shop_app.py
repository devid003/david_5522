"""David Service: a small shop website for digital subscriptions (Canva Pro, ChatGPT, Claude, Gemini ...).

Runs as its own Render service from this same repo (like the code-giver site):
    Start command:  uvicorn shop_app:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*"
    Environment:    DATABASE_URL, SECRET_KEY and ADMIN_PASSWORD, the same values as the main service.
    Optional:       SHOP_ADMIN_PATH (defaults to ADMIN_PATH, then "admin").

Flow: buyer picks a plan -> fills a short order form -> gets an order ticket page with the payment
details (GCash, Maya, GoTyme, PayPal) -> uploads the receipt and reference number -> the owner checks it
on the admin page and marks it paid / completed. Buyer and owner talk on the same ticket page.
Payment is checked by hand: this site never takes card details or passwords.
"""
import asyncio
import contextlib
import base64
import datetime as dt
import hashlib
import hmac
import html
import logging
import os
import secrets
import time
from zoneinfo import ZoneInfo

import aiohttp
from sqlalchemy import Boolean, DateTime, Integer, LargeBinary, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates

import db

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("shop")

SECRET_KEY = os.getenv("SECRET_KEY", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
ADMIN = "/" + (os.getenv("SHOP_ADMIN_PATH") or os.getenv("ADMIN_PATH") or "admin").strip("/")
SHOP_NAME = os.getenv("SHOP_NAME", "David Service")
TZ = ZoneInfo(os.getenv("DISPLAY_TZ", "Asia/Manila"))
MAX_RECEIPT = 6 * 1024 * 1024
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/heic", "image/heif"}


# ---------------- tables (created by db.init via create_all) ----------------
class ShopProduct(db.Base):
    __tablename__ = "shop_products"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    brand: Mapped[str] = mapped_column(String(60), default="")
    plan: Mapped[str] = mapped_column(String(120), default="")
    duration: Mapped[str] = mapped_column(String(60), default="1 month")
    description: Mapped[str] = mapped_column(Text, default="")
    price_php: Mapped[int] = mapped_column(Integer, default=0)
    price_usd: Mapped[str] = mapped_column(String(20), default="")
    delivery: Mapped[str] = mapped_column(String(20), default="both")  # own | invite | both
    color: Mapped[str] = mapped_column(String(9), default="#1F6F5C")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)


class ShopOrder(db.Base):
    __tablename__ = "shop_orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    token: Mapped[str] = mapped_column(String(64))
    product_id: Mapped[int] = mapped_column(Integer)
    product_name: Mapped[str] = mapped_column(String(200))
    amount: Mapped[str] = mapped_column(String(30))
    currency: Mapped[str] = mapped_column(String(5), default="PHP")
    method: Mapped[str] = mapped_column(String(20))
    delivery: Mapped[str] = mapped_column(String(20), default="own")
    buyer_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(200))
    contact: Mapped[str] = mapped_column(String(200), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    reference: Mapped[str] = mapped_column(String(120), default="")
    receipt: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    receipt_type: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(20), default="awaiting_payment")
    unread_admin: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


class ShopMessage(db.Base):
    __tablename__ = "shop_messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(Integer, index=True)
    sender: Mapped[str] = mapped_column(String(10))  # buyer | owner | system
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=db.utcnow)


STATUS = {
    "awaiting_payment": ("Waiting for payment", "Pay using the details below, then upload your receipt."),
    "pending_review": ("Checking payment", "We got your receipt. We'll confirm it shortly."),
    "paid": ("Paid, processing", "Payment confirmed. We're setting up your subscription."),
    "completed": ("Completed", "Your subscription is active. Thank you!"),
    "rejected": ("Payment not found", "We couldn't match your payment. Check the message below."),
    "cancelled": ("Cancelled", "This order was cancelled."),
}
METHODS = {
    "gcash": ("GCash", "PH"), "maya": ("Maya", "PH"), "gotyme": ("GoTyme", "PH / International"),
    "paypal": ("PayPal", "International"),
}
DELIVERY = {"own": "Upgrade my own account", "invite": "Send me a team / family invite"}

SEED = [
    ("Canva Pro", "Canva", "Pro (team invite)", "1 month", 99, "2.99", "invite", "#1B7A8C",
     "All Pro templates, Brand Kit, Background Remover and Magic Studio, added to your own Canva login."),
    ("Canva Pro", "Canva", "Pro (team invite)", "12 months", 499, "11.99", "invite", "#1B7A8C",
     "A full year of Canva Pro on your own account."),
    ("ChatGPT Go", "ChatGPT", "Go", "1 month", 299, "6.99", "own", "#2E6B57",
     "More messages, image generation and file uploads than the free plan."),
    ("ChatGPT Plus", "ChatGPT", "Plus", "1 month", 999, "20.99", "own", "#2E6B57",
     "Higher limits, the latest models, image and video tools, on your own ChatGPT account."),
    ("ChatGPT Pro", "ChatGPT", "Pro", "1 month", 9990, "199.99", "own", "#2E6B57",
     "The highest limits and the strongest reasoning models."),
    ("Claude Pro", "Claude", "Pro", "1 month", 999, "20.99", "own", "#A2543A",
     "More usage, Projects and Claude Code, on your own Claude account."),
    ("Claude Max", "Claude", "Max", "1 month", 4990, "99.99", "own", "#A2543A",
     "Five times the Pro usage for heavy daily work."),
    ("Google AI Pro", "Gemini", "AI Pro (family invite)", "1 month", 599, "12.99", "both", "#3D5AA8",
     "Gemini Advanced models, 2 TB Google storage and Gemini in Gmail and Docs."),
]


# ---------------- helpers ----------------
async def run(fn, *a, **kw):
    return await asyncio.to_thread(fn, *a, **kw)


def setting(key: str, default: str = "") -> str:
    return db.get_setting("shop:" + key, default)


def pay_details() -> dict:
    out = {}
    for m, (label, region) in METHODS.items():
        out[m] = {"label": label, "region": region,
                  "on": setting(f"{m}_on", "1" if m != "paypal" else "0") == "1",
                  "name": setting(f"{m}_name"), "number": setting(f"{m}_number"),
                  "note": setting(f"{m}_note"), "qr": setting(f"{m}_qr")}
    return out


def _local(value, fmt="%b %d, %Y %I:%M %p"):
    if not value:
        return ""
    return value.replace(tzinfo=dt.timezone.utc).astimezone(TZ).strftime(fmt)


def peso(n) -> str:
    try:
        return "₱{:,}".format(int(n))
    except (TypeError, ValueError):
        return f"₱{n}"


templates = Jinja2Templates(directory="templates/shop")
templates.env.filters["local"] = _local
templates.env.filters["peso"] = peso
templates.env.globals.update(shop_name=SHOP_NAME, STATUS=STATUS, METHODS=METHODS, DELIVERY=DELIVERY,
                             ADMIN=ADMIN, year=lambda: dt.date.today().year)


def _csrf(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(24)
        request.session["csrf"] = tok
    return tok


async def _form(request: Request):
    form = await request.form()
    if not hmac.compare_digest(str(form.get("csrf", "")), request.session.get("csrf", "") or "x"):
        return None
    return form


def _flash(request: Request, msg: str, kind: str = "ok") -> None:
    request.session["flash"] = [kind, msg]


def _page(request: Request, name: str, ctx: dict, status: int = 200):
    ctx.setdefault("csrf", _csrf(request))
    ctx.setdefault("flash", request.session.pop("flash", None))
    return templates.TemplateResponse(request, name, ctx, status_code=status)


def _is_admin(request: Request) -> bool:
    return bool(ADMIN_PASSWORD) and request.session.get("shop_admin") == _admin_mark()


def _admin_mark() -> str:
    return hmac.new((SECRET_KEY or "k").encode(), ("shop-admin:" + ADMIN_PASSWORD).encode(),
                    hashlib.sha256).hexdigest()[:32]


_hits: dict[str, list[float]] = {}


def _limited(request: Request, key: str, n: int, per: int) -> bool:
    ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
          or (request.client.host if request.client else "?"))
    k = f"{key}:{ip}"
    now = time.time()
    arr = [t for t in _hits.get(k, []) if now - t < per]
    limited = len(arr) >= n
    if not limited:
        arr.append(now)
    _hits[k] = arr
    return limited


def _new_code() -> str:
    alpha = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "DS-" + "".join(secrets.choice(alpha) for _ in range(6))


def _get_order(code: str):
    with db.Session() as s:
        return s.scalar(select(ShopOrder).where(ShopOrder.code == code.upper()))


def _buyer_ok(request: Request, order) -> bool:
    if order is None:
        return False
    t = request.query_params.get("t") or request.session.get(f"o:{order.code}", "")
    if t and hmac.compare_digest(t, order.token):
        request.session[f"o:{order.code}"] = order.token
        return True
    return _is_admin(request)


def _messages(order_id: int):
    with db.Session() as s:
        return list(s.scalars(select(ShopMessage).where(ShopMessage.order_id == order_id)
                              .order_by(ShopMessage.id)))


def _add_message(order_id: int, sender: str, body: str, unread_admin: bool | None = None) -> None:
    with db.Session.begin() as s:
        s.add(ShopMessage(order_id=order_id, sender=sender, body=body[:2000]))
        o = s.get(ShopOrder, order_id)
        if o:
            o.updated_at = db.utcnow()
            if unread_admin is not None:
                o.unread_admin = unread_admin


def _set_status(order_id: int, status: str) -> None:
    with db.Session.begin() as s:
        o = s.get(ShopOrder, order_id)
        if o:
            o.status = status
            o.updated_at = db.utcnow()


def ensure_tables() -> None:
    db.Base.metadata.create_all(db.engine, tables=[ShopProduct.__table__, ShopOrder.__table__,
                                                   ShopMessage.__table__])
    with db.Session.begin() as s:
        if s.scalar(select(ShopProduct.id).limit(1)) is None:
            for i, (name, brand, plan, dur, php, usd, dlv, color, desc) in enumerate(SEED):
                s.add(ShopProduct(name=name, brand=brand, plan=plan, duration=dur, price_php=php,
                                  price_usd=usd, delivery=dlv, color=color, description=desc, sort=i))


# ---------------- Discord notice (optional) ----------------
async def notify(text: str) -> None:
    """Posts to the owner's chosen Discord channel. Never includes receipts or contact details."""
    ch = setting("discord_channel").strip()
    token = (db.get_setting("discord_bot_token", "") or os.getenv("DISCORD_TOKEN", "")).strip()
    if not ch.isdigit() or not token:
        return
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
            await http.post(f"https://discord.com/api/v10/channels/{ch}/messages",
                            headers={"Authorization": f"Bot {token}"},
                            json={"content": text[:1900], "allowed_mentions": {"parse": []}})
    except Exception:
        log.warning("Shop: Discord notice failed", exc_info=True)


def _bg(coro) -> None:
    asyncio.get_running_loop().create_task(coro)


# ---------------- public pages ----------------
async def home(request: Request):
    def load():
        with db.Session() as s:
            return list(s.scalars(select(ShopProduct).where(ShopProduct.active.is_(True))
                                  .order_by(ShopProduct.sort, ShopProduct.id)))
    products = await run(load)
    groups: dict[str, list] = {}
    for p in products:
        groups.setdefault(p.brand or p.name, []).append(p)
    pay = await run(pay_details)
    return _page(request, "home.html", {"groups": groups, "pay": pay})


async def product(request: Request):
    pid = request.path_params["pid"]
    def load():
        with db.Session() as s:
            return s.get(ShopProduct, pid)
    p = await run(load)
    if not p or not p.active:
        return _page(request, "message.html", {"title": "Not available",
                     "text": "This plan isn't on sale right now."}, 404)
    pay = await run(pay_details)
    return _page(request, "product.html", {"p": p, "pay": pay, "form": {}})


async def place_order(request: Request):
    form = await _form(request)
    if form is None:
        return RedirectResponse("/", 303)
    pid = int(form.get("product_id") or 0)
    def load():
        with db.Session() as s:
            return s.get(ShopProduct, pid)
    p = await run(load)
    if not p or not p.active:
        return RedirectResponse("/", 303)
    pay = await run(pay_details)
    f = {k: str(form.get(k, "")).strip() for k in ("buyer_name", "email", "contact", "method", "delivery", "notes")}
    err = None
    if len(f["buyer_name"]) < 2:
        err = "Enter your name."
    elif "@" not in f["email"] or "." not in f["email"].split("@")[-1] or len(f["email"]) > 200:
        err = "Enter a valid email address. We use it for the invite or upgrade."
    elif f["method"] not in METHODS or not pay[f["method"]]["on"]:
        err = "Choose a payment method."
    elif f["method"] == "paypal" and not p.price_usd:
        err = "This plan is sold in pesos only. Choose GCash, Maya or GoTyme."
    elif str(form.get("agree", "")) != "1":
        err = "Tick the box to confirm you read how delivery works."
    if p.delivery != "both":
        f["delivery"] = p.delivery
    elif f["delivery"] not in DELIVERY:
        err = err or "Choose how you want to receive it."
    if not err and _limited(request, "order", 6, 3600):
        err = "Too many orders from your network in the last hour. Message us in an existing order instead."
    if err:
        return _page(request, "product.html", {"p": p, "pay": pay, "form": f, "error": err}, 400)

    usd = f["method"] == "paypal"
    amount = f"${p.price_usd}" if usd else peso(p.price_php)
    title = f"{p.name} · {p.duration}"
    def create():
        with db.Session.begin() as s:
            code = _new_code()
            while s.scalar(select(ShopOrder.id).where(ShopOrder.code == code)):
                code = _new_code()
            o = ShopOrder(code=code, token=secrets.token_urlsafe(24), product_id=p.id, product_name=title,
                          amount=amount, currency="USD" if usd else "PHP", method=f["method"],
                          delivery=f["delivery"], buyer_name=f["buyer_name"][:120], email=f["email"][:200],
                          contact=f["contact"][:200], notes=f["notes"][:1000])
            s.add(o)
            s.flush()
            s.add(ShopMessage(order_id=o.id, sender="system",
                              body=f"Order placed: {title}, {amount} via {METHODS[f['method']][0]}. "
                                   f"Delivery: {DELIVERY[f['delivery']]}."))
            if f["notes"]:
                s.add(ShopMessage(order_id=o.id, sender="buyer", body=f["notes"][:1000]))
            return o.code, o.token
    code, token = await run(create)
    request.session[f"o:{code}"] = token
    _bg(notify(f"🛒 New order **{code}**: {title}, {amount} via {METHODS[f['method']][0]}. Waiting for payment."))
    return RedirectResponse(f"/o/{code}?t={token}", 303)


async def order_page(request: Request):
    o = await run(_get_order, request.path_params["code"])
    if not _buyer_ok(request, o):
        return _page(request, "message.html", {"title": "Order not found",
                     "text": "Open the order link we gave you, or look it up with your order code and email."}, 404)
    msgs = await run(_messages, o.id)
    pay = await run(pay_details)
    return _page(request, "order.html", {"o": o, "msgs": msgs, "pm": pay.get(o.method), "admin": False})


async def order_messages_json(request: Request):
    o = await run(_get_order, request.path_params["code"])
    if not _buyer_ok(request, o):
        return JSONResponse({"ok": False}, 404)
    msgs = await run(_messages, o.id)
    return JSONResponse({"ok": True, "status": o.status, "count": len(msgs)})


async def order_receipt_upload(request: Request):
    o = await run(_get_order, request.path_params["code"])
    if not _buyer_ok(request, o):
        return RedirectResponse("/", 303)
    form = await _form(request)
    back = RedirectResponse(f"/o/{o.code}", 303)
    if form is None:
        return back
    if o.status not in ("awaiting_payment", "rejected", "pending_review"):
        _flash(request, "This order is already confirmed.", "warn")
        return back
    ref = str(form.get("reference", "")).strip()[:120]
    up = form.get("receipt")
    data, ctype = b"", ""
    if up is not None and getattr(up, "filename", ""):
        ctype = (up.content_type or "").lower()
        data = await up.read(MAX_RECEIPT + 1)
        if ctype not in IMAGE_TYPES:
            _flash(request, "Upload a screenshot (PNG, JPG or WEBP).", "err")
            return back
        if len(data) > MAX_RECEIPT:
            _flash(request, "That image is over 6 MB. Send a smaller screenshot.", "err")
            return back
    if len(ref) < 4 and not data:
        _flash(request, "Add the reference number and a screenshot of your payment.", "err")
        return back
    if _limited(request, "receipt", 10, 3600):
        _flash(request, "Too many uploads. Wait a bit, then try again.", "err")
        return back
    def save():
        with db.Session.begin() as s:
            row = s.get(ShopOrder, o.id)
            if ref:
                row.reference = ref
            if data:
                row.receipt, row.receipt_type = data, ctype
            row.status = "pending_review"
            row.unread_admin = True
            row.updated_at = db.utcnow()
            s.add(ShopMessage(order_id=o.id, sender="system",
                              body="Payment proof sent" + (f" (reference {ref})" if ref else "") + ". Waiting for confirmation."))
    await run(save)
    _bg(notify(f"💸 Order **{o.code}** sent payment proof ({o.amount} via {METHODS[o.method][0]}). Check it on the shop admin."))
    _flash(request, "Receipt sent. We'll confirm it here, so keep this page or its link.")
    return back


async def order_message(request: Request):
    o = await run(_get_order, request.path_params["code"])
    if not _buyer_ok(request, o):
        return RedirectResponse("/", 303)
    form = await _form(request)
    if form is not None:
        body = str(form.get("body", "")).strip()
        if body and not _limited(request, "msg", 30, 600):
            await run(_add_message, o.id, "buyer", body, True)
            _bg(notify(f"💬 New message on order **{o.code}**."))
    return RedirectResponse(f"/o/{o.code}#chat", 303)


async def receipt_image(request: Request):
    o = await run(_get_order, request.path_params["code"])
    if not _buyer_ok(request, o) or not o.receipt:
        return PlainTextResponse("Not found", 404)
    return Response(o.receipt, media_type=o.receipt_type or "image/png",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


async def pay_qr(request: Request):
    m = request.path_params["method"]
    val = setting(f"{m}_qr") if m in METHODS else ""
    if not val.startswith("data:image/") or ";base64," not in val:
        return PlainTextResponse("Not found", 404)
    head, b64 = val.split(";base64,", 1)
    return Response(base64.b64decode(b64), media_type=head[5:], headers={"Cache-Control": "no-cache"})


async def track(request: Request):
    if request.method == "GET":
        return _page(request, "track.html", {})
    form = await _form(request)
    if form is None:
        return RedirectResponse("/track", 303)
    if _limited(request, "track", 15, 900):
        return _page(request, "track.html", {"error": "Too many tries. Wait 15 minutes."}, 429)
    code = str(form.get("code", "")).strip().upper()
    email = str(form.get("email", "")).strip().lower()
    o = await run(_get_order, code) if code else None
    if not o or o.email.lower() != email:
        return _page(request, "track.html", {"error": "No order matches that code and email."}, 404)
    request.session[f"o:{o.code}"] = o.token
    return RedirectResponse(f"/o/{o.code}", 303)


async def logo(request: Request):
    return Response(LOGO_SVG, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


async def health(request: Request):
    return PlainTextResponse("ok")


# ---------------- owner pages ----------------
def _need_admin(request: Request):
    if not _is_admin(request):
        return RedirectResponse(f"{ADMIN}/login", 303)
    return None


async def admin_login(request: Request):
    if request.method == "GET":
        return _page(request, "admin_login.html", {})
    form = await _form(request)
    if form is None:
        return RedirectResponse(f"{ADMIN}/login", 303)
    if _limited(request, "login", 8, 900):
        return _page(request, "admin_login.html", {"error": "Too many tries. Wait 15 minutes."}, 429)
    if ADMIN_PASSWORD and hmac.compare_digest(str(form.get("password", "")).encode(), ADMIN_PASSWORD.encode()):
        request.session["shop_admin"] = _admin_mark()
        return RedirectResponse(ADMIN, 303)
    return _page(request, "admin_login.html", {"error": "Wrong password."}, 401)


async def admin_logout(request: Request):
    request.session.pop("shop_admin", None)
    return RedirectResponse("/", 303)


async def admin_home(request: Request):
    if (r := _need_admin(request)):
        return r
    flt = request.query_params.get("status", "open")
    def load():
        with db.Session() as s:
            q = select(ShopOrder.id, ShopOrder.code, ShopOrder.product_name, ShopOrder.amount, ShopOrder.method,
                       ShopOrder.buyer_name, ShopOrder.email, ShopOrder.status, ShopOrder.unread_admin,
                       ShopOrder.created_at, ShopOrder.updated_at)
            if flt == "open":
                q = q.where(ShopOrder.status.in_(["awaiting_payment", "pending_review", "paid"]))
            elif flt in STATUS:
                q = q.where(ShopOrder.status == flt)
            rows = s.execute(q.order_by(ShopOrder.updated_at.desc()).limit(300)).all()
            counts = {k: 0 for k in STATUS}
            for (st,) in s.execute(select(ShopOrder.status)).all():
                counts[st] = counts.get(st, 0) + 1
            return rows, counts
    rows, counts = await run(load)
    return _page(request, "admin_orders.html", {"rows": rows, "counts": counts, "flt": flt})


async def admin_order(request: Request):
    if (r := _need_admin(request)):
        return r
    o = await run(_get_order, request.path_params["code"])
    if not o:
        return RedirectResponse(ADMIN, 303)
    if o.unread_admin:
        def seen():
            with db.Session.begin() as s:
                s.get(ShopOrder, o.id).unread_admin = False
        await run(seen)
    msgs = await run(_messages, o.id)
    pay = await run(pay_details)
    return _page(request, "order.html", {"o": o, "msgs": msgs, "pm": pay.get(o.method), "admin": True})


async def admin_order_action(request: Request):
    if (r := _need_admin(request)):
        return r
    o = await run(_get_order, request.path_params["code"])
    form = await _form(request)
    if not o or form is None:
        return RedirectResponse(ADMIN, 303)
    action = str(form.get("action", ""))
    body = str(form.get("body", "")).strip()
    if action == "message":
        if body:
            await run(_add_message, o.id, "owner", body, False)
    elif action in STATUS:
        await run(_set_status, o.id, action)
        await run(_add_message, o.id, "system", f"Status changed: {STATUS[action][0]}.", False)
        if body:
            await run(_add_message, o.id, "owner", body, False)
        _flash(request, f"Order {o.code}: {STATUS[action][0]}.")
    return RedirectResponse(f"{ADMIN}/o/{o.code}#chat", 303)


async def admin_products(request: Request):
    if (r := _need_admin(request)):
        return r
    def load():
        with db.Session() as s:
            return list(s.scalars(select(ShopProduct).order_by(ShopProduct.sort, ShopProduct.id)))
    return _page(request, "admin_products.html", {"products": await run(load)})


async def admin_product_save(request: Request):
    if (r := _need_admin(request)):
        return r
    form = await _form(request)
    if form is None:
        return RedirectResponse(f"{ADMIN}/products", 303)
    pid = int(form.get("id") or 0)
    if str(form.get("action")) == "delete":
        def rm():
            with db.Session.begin() as s:
                p = s.get(ShopProduct, pid)
                if p:
                    s.delete(p)
        await run(rm)
        _flash(request, "Plan deleted.")
        return RedirectResponse(f"{ADMIN}/products", 303)
    name = str(form.get("name", "")).strip()[:120]
    if not name:
        _flash(request, "A plan needs a name.", "err")
        return RedirectResponse(f"{ADMIN}/products", 303)
    try:
        php = int(str(form.get("price_php", "0")).replace(",", "").replace("₱", "").strip() or 0)
    except ValueError:
        php = 0
    usd = str(form.get("price_usd", "")).replace("$", "").strip()[:20]
    color = str(form.get("color", "#1F6F5C"))[:9]
    def save():
        with db.Session.begin() as s:
            p = s.get(ShopProduct, pid) if pid else None
            if p is None:
                p = ShopProduct()
                s.add(p)
            p.name, p.brand = name, str(form.get("brand", "")).strip()[:60] or name
            p.plan = str(form.get("plan", "")).strip()[:120]
            p.duration = str(form.get("duration", "")).strip()[:60] or "1 month"
            p.description = str(form.get("description", "")).strip()[:1000]
            p.price_php, p.price_usd = max(php, 0), usd
            p.delivery = str(form.get("delivery", "both")) if form.get("delivery") in ("own", "invite", "both") else "both"
            p.color = color if color.startswith("#") else "#1F6F5C"
            p.active = form.get("active") == "1"
            try:
                p.sort = int(form.get("sort") or 0)
            except ValueError:
                p.sort = 0
    await run(save)
    _flash(request, f"Saved {name}.")
    return RedirectResponse(f"{ADMIN}/products", 303)


async def admin_settings(request: Request):
    if (r := _need_admin(request)):
        return r
    if request.method == "GET":
        return _page(request, "admin_settings.html", {"pay": await run(pay_details),
                                                       "channel": setting("discord_channel")})
    form = await _form(request)
    if form is None:
        return RedirectResponse(f"{ADMIN}/settings", 303)
    async def apply():
        for m in METHODS:
            db.set_setting(f"shop:{m}_on", "1" if form.get(f"{m}_on") == "1" else "0")
            for k in ("name", "number", "note"):
                db.set_setting(f"shop:{m}_{k}", str(form.get(f"{m}_{k}", "")).strip()[:300])
            if form.get(f"{m}_qr_clear") == "1":
                db.set_setting(f"shop:{m}_qr", "")
            up = form.get(f"{m}_qr")
            if up is not None and getattr(up, "filename", ""):
                data = await up.read(1_500_001)
                ctype = (up.content_type or "").lower()
                if ctype in IMAGE_TYPES and len(data) <= 1_500_000:
                    db.set_setting(f"shop:{m}_qr", f"data:{ctype};base64," + base64.b64encode(data).decode())
                else:
                    _flash(request, f"{METHODS[m][0]} QR must be an image under 1.5 MB.", "err")
        ch = str(form.get("discord_channel", "")).strip()
        db.set_setting("shop:discord_channel", ch if ch.isdigit() else "")
    await apply()
    if "flash" not in request.session:
        _flash(request, "Payment settings saved.")
    return RedirectResponse(f"{ADMIN}/settings", 303)


async def admin_test_notice(request: Request):
    if (r := _need_admin(request)):
        return r
    if await _form(request) is not None:
        await notify(f"✅ {SHOP_NAME}: order notices will appear in this channel.")
        _flash(request, "Test notice sent. If nothing shows up, check the channel ID and that the bot can post there.")
    return RedirectResponse(f"{ADMIN}/settings", 303)


LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect width="64" height="64" rx="16" fill="#0F3B34"/>
<path d="M19 15h13.5C43 15 50 22 50 32s-7 17-17.5 17H19z" fill="none" stroke="#E9B949" stroke-width="5.5" stroke-linejoin="round"/>
<path d="M26.5 32.5l5 5 9.5-11" fill="none" stroke="#F3F1EA" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>
</svg>"""


@contextlib.asynccontextmanager
async def _lifespan(app):
    try:
        await run(ensure_tables)
    except Exception:
        log.exception("Shop: could not create tables")
    yield


_A = ADMIN
app = Starlette(
    routes=[
        Route("/", home), Route("/p/{pid:int}", product), Route("/order", place_order, methods=["POST"]),
        Route("/o/{code}", order_page), Route("/o/{code}/status.json", order_messages_json),
        Route("/o/{code}/receipt", order_receipt_upload, methods=["POST"]),
        Route("/o/{code}/message", order_message, methods=["POST"]),
        Route("/o/{code}/receipt.img", receipt_image), Route("/qr/{method}", pay_qr),
        Route("/track", track, methods=["GET", "POST"]), Route("/logo.svg", logo), Route("/health", health),
        Route(f"{_A}/login", admin_login, methods=["GET", "POST"]), Route(f"{_A}/logout", admin_logout),
        Route(_A, admin_home), Route(f"{_A}/o/{{code}}", admin_order),
        Route(f"{_A}/o/{{code}}/action", admin_order_action, methods=["POST"]),
        Route(f"{_A}/products", admin_products), Route(f"{_A}/products/save", admin_product_save, methods=["POST"]),
        Route(f"{_A}/settings", admin_settings, methods=["GET", "POST"]),
        Route(f"{_A}/settings/test", admin_test_notice, methods=["POST"]),
    ],
    middleware=[Middleware(SessionMiddleware, secret_key=(SECRET_KEY or secrets.token_hex(32)) + ":shop",
                           session_cookie="ds_shop", max_age=60 * 60 * 24 * 60, same_site="lax",
                           https_only=os.getenv("SHOP_HTTP_ONLY", "") != "1")],
    lifespan=_lifespan,
)
