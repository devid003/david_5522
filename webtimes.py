"""Best upload times (YTA + FBA niches) and the live USD <-> PHP rate, for the member website.
Taken from the old Discord bot's upload_reports module, without any Discord parts."""
import logging
import os
import time as _time
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo

import aiohttp

from niches import YOUTUBE, FACEBOOK

log = logging.getLogger("webtimes")


ET = ZoneInfo("America/New_York")

CT = ZoneInfo("America/Chicago")

MT = ZoneInfo("America/Denver")

PT = ZoneInfo("America/Los_Angeles")

PH = ZoneInfo("Asia/Manila")

def _env_int(name: str, default: int = 0) -> int:
    v = os.getenv(name, "").strip()
    return int(v) if v.isdigit() else default

SCHEDULE_HOUR_ET = _env_int("SCHEDULE_HOUR_ET", 0)

DEFAULT_INTERVAL = _env_int("INTERVAL_MINUTES", 10) or 10

DEFAULT_FX_INTERVAL = _env_int("FX_INTERVAL_MINUTES", 60) or 60

ALL_NICHES = {**{f"yt:{k}": v for k, v in YOUTUBE.items()},
              **{f"fb:{k}": v for k, v in FACEBOOK.items()}}

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

STATE = {
    "interval": DEFAULT_INTERVAL, "fx_interval": DEFAULT_FX_INTERVAL, "paused": False,
    "last_fx_rate": None, "last_fx_source": "", "last_fx_at": None,
    "last_report_at": None, "last_schedule_date": None,
}

def fmt(t: datetime, tz: ZoneInfo, with_day: bool = False) -> str:
    d = t.astimezone(tz)
    s = d.strftime("%I:%M %p").lstrip("0")
    return f"{d.strftime('%a')} {s}" if with_day else s

def us_times(t: datetime, with_day: bool = False) -> str:
    return f"{fmt(t, ET, with_day)} ET • {fmt(t, CT)} CT • {fmt(t, MT)} MT • {fmt(t, PT)} PT"

AUDIENCES = {
    "US": {"tz": ET, "flag": "🇺🇸", "label": "US audience", "abbr": "ET"},
    "PH": {"tz": PH, "flag": "🇵🇭", "label": "Philippine audience", "abbr": "PH time"},
}

def aud(niche: dict) -> dict:
    return AUDIENCES.get(niche.get("audience", "US"), AUDIENCES["US"])

def local_times(niche: dict, t: datetime, with_day: bool = False) -> str:
    """'Sat 7:00 PM ET • 6:00 PM CT • ...' for US niches, 'Sat 7:00 PM PH time' for PH niches."""
    if aud(niche)["tz"] is ET:
        return us_times(t, with_day)
    return f"{fmt(t, aud(niche)['tz'], with_day)} {aud(niche)['abbr']}"

def windows_for(niche: dict, day) -> list:
    return sorted(niche["days"][day.weekday()])

def window_dt(day, w, tz: ZoneInfo = ET):
    sh, sm, eh, em = w
    return (datetime.combine(day, time(sh, sm), tzinfo=tz),
            datetime.combine(day, time(eh, em), tzinfo=tz))

def find_window(niche: dict, now: datetime):
    """(start, end, is_live) of the current or next upload window, in the niche's audience time."""
    tz = aud(niche)["tz"]
    now = now.astimezone(tz)
    for offset in range(8):
        day = (now + timedelta(days=offset)).date()
        for w in windows_for(niche, day):
            start, end = window_dt(day, w, tz)
            if start <= now < end:
                return start, end, True
            if start > now:
                return start, end, False
    return None, None, False

def countdown(delta: timedelta) -> str:
    mins = max(0, int(delta.total_seconds() // 60))
    h, m = divmod(mins, 60)
    return f"{h}h {m}m" if h else f"{m}m"

def _window_line(niche: dict, s: datetime, e: datetime) -> str:
    a = aud(niche)
    if a["tz"] is ET:
        return (f"**{fmt(s, ET)}–{fmt(e, ET)} ET**\n"
                f"　{fmt(s, CT)}–{fmt(e, CT)} CT • {fmt(s, MT)}–{fmt(e, MT)} MT • {fmt(s, PT)}–{fmt(e, PT)} PT")
    return f"**{fmt(s, a['tz'])}–{fmt(e, a['tz'])} {a['abbr']}**"

def schedule_rows(niches: dict, now: datetime) -> list[dict]:
    """Today's schedule as plain data (each niche in its own audience time)."""
    rows = []
    for n in niches.values():
        a = aud(n)
        local_now = now.astimezone(a["tz"])
        start, end, live = find_window(n, local_now)
        wins = [window_dt(local_now.date(), w, a["tz"]) for w in windows_for(n, local_now.date())]
        rows.append({
            "emoji": n["emoji"], "name": n["name"], "live": live, "abbr": a["abbr"], "flag": a["flag"],
            "windows": " | ".join(f"{fmt(s, a['tz'])}–{fmt(e, a['tz'])}" for s, e in wins),
            "next": (f"until {fmt(end, a['tz'])} {a['abbr']}" if live else
                     f"{fmt(start, a['tz'], True)} {a['abbr']} (in {countdown(start - local_now)})"),
        })
    return rows

def timeline_rows(niches: dict, now: datetime, display_tz: ZoneInfo = PH) -> list[dict]:
    """
    Today's windows on a 24-hour track shown in the OWNER's time (Philippine time by default).
    The windows themselves stay in each niche's audience time (US niches = US Eastern),
    they are only converted for display. A window can cross midnight, so it may be cut.
    """
    local_now = now.astimezone(display_tz)
    day_start = datetime.combine(local_now.date(), time(0, 0), tzinfo=display_tz)
    day_end = day_start + timedelta(days=1)
    day_len = (day_end - day_start).total_seconds()
    rows = []
    for n in niches.values():
        a = aud(n)
        bands = []
        first_day = day_start.astimezone(a["tz"]).date() - timedelta(days=1)
        for k in range(4):
            d = first_day + timedelta(days=k)
            for w in windows_for(n, d):
                s, e = window_dt(d, w, a["tz"])
                cs, ce = max(s, day_start), min(e, day_end)
                if cs >= ce:
                    continue
                label = f"{fmt(s, display_tz)}–{fmt(e, display_tz)} PH"
                if a["tz"] is not display_tz:
                    label += f" ({fmt(s, a['tz'])}–{fmt(e, a['tz'])} {a['abbr']})"
                bands.append({
                    "left": round((cs - day_start).total_seconds() / day_len * 100, 2),
                    "width": round((ce - cs).total_seconds() / day_len * 100, 2),
                    "label": label,
                    "state": "live" if s <= now < e else ("past" if e <= now else "next"),
                })
        bands.sort(key=lambda x: x["left"])
        start, end, live = find_window(n, now)
        if live:
            status = f"Live until {fmt(end, display_tz)} PH"
        else:
            other_day = start.astimezone(display_tz).date() != local_now.date()
            status = f"Next {fmt(start, display_tz, other_day)} PH, in {countdown(start - now)}"
        if a["tz"] is not display_tz and start:
            status += f" ({fmt(end if live else start, a['tz'])} {a['abbr']})"
        rows.append({
            "emoji": n["emoji"], "name": n["name"], "live": live, "bands": bands,
            "audience": a["label"], "local": a["tz"] is display_tz,
            "now_pct": round((local_now - day_start).total_seconds() / day_len * 100, 2),
            "status": status,
        })
    return rows

FX_SOURCES = [
    ("Coinbase", "https://api.coinbase.com/v2/exchange-rates?currency=USD",
     lambda j: float(j["data"]["rates"]["PHP"])),
    ("ExchangeRate-API", "https://open.er-api.com/v6/latest/USD",
     lambda j: float(j["rates"]["PHP"])),
]

async def fetch_usd_php() -> tuple[float, str]:
    last_err = None
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        for name, url, parse in FX_SOURCES:
            try:
                async with s.get(url) as r:
                    r.raise_for_status()
                    rate = parse(await r.json(content_type=None))
                    if rate > 0:
                        return rate, name
            except Exception as e:
                last_err = e
                log.warning("FX source %s failed: %s", name, e)
    raise RuntimeError(f"All FX sources failed: {last_err}")

def live_now(now: datetime | None = None) -> list[tuple]:
    """Niches whose best upload window is open right now: (kind, platform, key, niche, start, end)."""
    now = now or datetime.now(ET)
    out = []
    for kind, platform, niches in (("yt", "youtube", YOUTUBE), ("fb", "facebook", FACEBOOK)):
        for key, n in niches.items():
            start, end, live = find_window(n, now)
            if live:
                out.append((kind, platform, key, n, start, end))
    return out





_FX_CACHE = {"at": 0.0, "rate": 0.0, "source": "", "error": ""}


async def usd_php_cached(max_age: int = 600) -> dict:
    """Live USD -> PHP rate, fetched at most every 10 minutes."""
    if _time.time() - _FX_CACHE["at"] > max_age or not _FX_CACHE["rate"]:
        try:
            rate, source = await fetch_usd_php()
            _FX_CACHE.update(at=_time.time(), rate=rate, source=source, error="")
        except Exception as e:  # noqa: BLE001
            _FX_CACHE.update(at=_time.time(), error=str(e)[:200])
    return dict(_FX_CACHE)

