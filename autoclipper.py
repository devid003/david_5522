"""Free auto clipper (like Opus Clip), split over three services:

  Render website  - members upload a file or paste a link, see progress, download clips
  Neon Postgres   - the shared clip_jobs table (website and worker both read/write it)
  GitHub Actions  - the worker (ffmpeg + Whisper + Gemini) that makes the clips, for free
  Vercel bot      - DMs the member on Discord when the clips are ready (through bridge.py)
"""
import datetime as dt
import hashlib
import io
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

from sqlalchemy import Column, Integer, String, Text, create_engine, select
from sqlalchemy.orm import declarative_base, sessionmaker

import apikeys
import db

log = logging.getLogger("clipper")
Base = declarative_base()
# Uploaded sources (videos, voice-overs) wait here until the worker takes them. On the VPS this is on the
# saved disk, so a website restart or update in the middle of a job never loses them.
SRC_DIR = os.getenv("CLIP_SRC_DIR") or ("/data/clips/_src" if os.path.isdir("/data/clips") else "/tmp/clipsrc")
CACHE_DIR = "/tmp/clipcache"
# VPS mode: the clip worker runs next to the website (docker compose), not on GitHub.
LOCAL = os.getenv("CLIPPER_RUNNER", "").strip().lower() in ("local", "vps")
LOCAL_CLIPS = os.getenv("LOCAL_CLIPS_DIR", "/data/clips" if LOCAL else "/tmp/workerclips")
DAILY = 3
MAX_CLIPS = 5                                  # clips from one video at a time: fast. For more, clip it again: other moments come out
RATIOS = ("9:16", "4:5", "1:1", "16:9", "3:4", "2:3", "4:3", "5:4", "21:9", "original")
MAX_UPLOAD = 10 * 1024 * 1024 * 1024          # 10 GB (sent in pieces)
WORKFLOW = "autoclip.yml"


class ClipJob(Base):
    __tablename__ = "clip_jobs"
    id = Column(String(32), primary_key=True)
    username = Column(String(64), index=True)
    discord_id = Column(String(24), default="")
    source_type = Column(String(10))          # upload | link
    source_url = Column(Text, default="")
    filename = Column(String(200), default="")
    options = Column(Text, default="{}")
    status = Column(String(20), default="queued", index=True)
    progress = Column(Integer, default=0)
    message = Column(Text, default="")
    clips = Column(Text, default="[]")
    log = Column(Text, default="")
    run_id = Column(String(30), default="")
    source_seconds = Column(Integer, default=0)
    language = Column(String(10), default="")
    created_at = Column(String(20))
    updated_at = Column(String(20))


# ---------- settings ----------
def neon_url() -> str:
    """The clip database new jobs go to (first one on the Databases page that isn't full)."""
    import databases
    return databases.active_clip_url()


def gh_token() -> str:
    return os.getenv("CLIPPER_GITHUB_TOKEN") or db.get_setting("clip_gh_token", "")


def gh_repo() -> str:
    return db.get_setting("clip_gh_repo", "") or "devid003/david_5522"


def secret() -> str:
    env = os.getenv("CLIPPER_SECRET", "").strip()
    if env:                      # Render env wins: survives a database change, matches GitHub's secret
        return env
    s = db.get_setting("clip_secret", "")
    if len(s) < 32:
        s = secrets.token_urlsafe(32)
        db.set_setting("clip_secret", s)
    return s


def ready() -> tuple[bool, str]:
    if not neon_url():
        return False, "No clip database (add one on the Databases page)"
    if not LOCAL and not gh_token():
        return False, "GitHub token not set"
    if not apikeys.get("gemini"):
        return False, "Gemini key not set"
    return True, ""


# ---------- clip databases (one or many) ----------
_MADE: dict = {}
_WHERE: dict = {}          # job id -> database url


def _session(url: str | None = None):
    import databases
    url = url or neon_url()
    if not url:
        raise RuntimeError("No clip database")
    if url not in _MADE:
        eng = databases.engine(url)
        Base.metadata.create_all(eng)
        from sqlalchemy import text as _txt
        for sql in ("ALTER TABLE clip_jobs ADD COLUMN IF NOT EXISTS log TEXT DEFAULT ''",
                    "ALTER TABLE clip_jobs ADD COLUMN log TEXT DEFAULT ''"):
            try:
                with eng.begin() as c:
                    c.execute(_txt(sql))
                break
            except Exception:  # noqa: BLE001  (already there, or the other database's syntax)
                continue
        _MADE[url] = sessionmaker(eng, expire_on_commit=False)
    return _MADE[url]


def _urls() -> list:
    import databases
    return databases.clip_urls()


def _now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _retry(fn):
    """Free databases sleep when idle; the first query after that can fail. Try again before giving up."""
    import databases
    for i in range(3):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            if i == 2:
                raise
            log.warning("clip database query failed (%s), retrying", type(e).__name__)
            for eng in databases._ENGINES.values():
                eng.dispose()
            time.sleep(1.5 * (i + 1))


def _each(fn) -> list:
    """Run fn(session) on every clip database and join the results (a database that's down is skipped)."""
    from concurrent.futures import ThreadPoolExecutor
    out, errors = [], 0
    urls = _urls()

    def one(u):
        def q():
            with _session(u)() as s:
                return fn(s, u)
        return _retry(q)
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(urls)))) as ex:    # ask every database at the same time
        futs = [ex.submit(one, u) for u in urls]
        for f in futs:
            try:
                out.extend(f.result())
            except Exception as e:  # noqa: BLE001
                errors += 1
                log.warning("clip database skipped: %s", e)
    if urls and errors == len(urls):
        raise RuntimeError("no clip database answered")
    return out


def test_neon() -> tuple[bool, str]:
    import databases
    es = [e for e in databases.entries() if e.get("use", "clips") == "clips"]
    if not es:
        return False, "No clip database"
    bad = [e["name"] for e in es if not databases.test(e["url"])[0]]
    for e in es:
        if e["name"] not in bad:
            _session(e["url"])
    return (not bad), (f"{len(es) - len(bad)}/{len(es)} database(s) connected" + (f" · down: {', '.join(bad)}" if bad else ""))


def create_job(user, discord_id, kind, url, filename, opts) -> str:
    jid = uuid.uuid4().hex[:16]
    dburl = neon_url()
    with _session(dburl).begin() as s:
        s.add(ClipJob(id=jid, username=user, discord_id=str(discord_id or ""), source_type=kind, source_url=url or "",
                      filename=(filename or "")[:200], options=json.dumps(opts), status="queued", progress=1,
                      message="Waiting for the clip server…", created_at=_now(), updated_at=_now()))
    _WHERE[jid] = dburl
    return jid


def url_of(jid) -> str:
    """Which database holds this job."""
    if jid in _WHERE:
        return _WHERE[jid]
    for u in _urls():
        try:
            def q(u=u):
                with _session(u)() as s:
                    return s.get(ClipJob, jid)
            if _retry(q):
                _WHERE[jid] = u
                return u
        except Exception:  # noqa: BLE001
            continue
    return ""


def get(jid):
    u = url_of(jid)
    if not u:
        return None
    def q():
        with _session(u)() as s:
            return s.get(ClipJob, jid)
    return _retry(q)


_IPRE = __import__("re").compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[0-9a-f]{1,4}(?::[0-9a-f]{0,4}){3,7}\b", __import__("re").I)


def log_line(jid, text, level="INFO") -> None:
    """One line in the job's build log (what members see under the button). IPs are never kept."""
    text = _IPRE.sub("[hidden]", " ".join(str(text or "").split()))[:300]
    if not text:
        return
    key = f"aclog:{jid}"
    try:
        lines = json.loads(db.get_setting(key, "[]") or "[]")
    except ValueError:
        lines = []
    if lines and lines[-1][2] == text and lines[-1][1] == level:
        return
    lines.append([int(time.time()), level, text])
    db.set_setting(key, json.dumps(lines[-250:]))


def read_log(jid, j=None) -> list:
    """Website lines + clip-server lines, oldest first."""
    try:
        lines = json.loads(db.get_setting(f"aclog:{jid}", "[]") or "[]")
    except ValueError:
        lines = []
    for ln in (getattr(j, "log", "") or "").splitlines():
        p = ln.split("|", 2)
        if len(p) == 3 and p[0].isdigit():
            lines.append([int(p[0]), p[1], _IPRE.sub("[hidden]", p[2])])
    lines.sort(key=lambda x: (x[2].startswith("==> RESULT"), x[0]))   # the RESULT line is always last
    if any(x[2].startswith("==> RESULT") for x in lines):              # the RESULT already says it
        lines = [x for x in lines if x[2].startswith("==> RESULT") or x[1] not in ("DONE",)]
    out = []
    for x in lines:
        if not out or out[-1][1:] != x[1:]:
            out.append(x)
    return out[-300:]


def set_status(jid, **f):
    if f.get("message") or f.get("status") in ("done", "failed"):
        st = f.get("status", "")
        pct = f" [{f['progress']}%]" if isinstance(f.get("progress"), int) and st not in ("done", "failed") else ""
        try:
            log_line(jid, (f.get("message") or st) + pct, "ERROR" if st == "failed" else ("DONE" if st == "done" else "INFO"))
        except Exception:  # noqa: BLE001
            pass
    f["updated_at"] = _now()
    u = url_of(jid)
    if not u:
        return
    with _session(u).begin() as s:
        j = s.get(ClipJob, jid)
        if j:
            for k, v in f.items():
                setattr(j, k, v)


# ---------- clipping the same video again: never the same moments ----------
def link_key(url: str) -> str:
    """The same video behind differently written links."""
    u = urllib.parse.urlsplit((url or "").strip())
    host, q = (u.hostname or "").lower(), urllib.parse.parse_qs(u.query)
    for w in ("www.", "m.", "music."):
        host = host.removeprefix(w)
    path = u.path.rstrip("/")
    if host in ("youtube.com", "youtube-nocookie.com", "youtu.be"):
        m = re.match(r"/(?:shorts|live|embed|v)/([\w-]{6,})", path)
        vid = path.strip("/").split("/")[0] if host == "youtu.be" else m.group(1) if m else (q.get("v") or [""])[0]
        if vid:
            return "yt:" + vid
    if host == "drive.google.com":
        m = re.search(r"/d/([\w-]{10,})", path)
        vid = m.group(1) if m else (q.get("id") or [""])[0]
        if vid:
            return "gd:" + vid
    if host.endswith(("dropbox.com", "tiktok.com", "instagram.com")):       # the part after ? is only about sharing
        return host + path
    keep = sorted((k, v) for k, v in urllib.parse.parse_qsl(u.query) if not k.lower().startswith("utm_") and k.lower() not in ("si", "fbclid", "gclid", "igsh", "t"))
    return host + path + ("?" + urllib.parse.urlencode(keep) if keep else "")


def file_key(path: str) -> str:
    """An uploaded video is known by its content, whatever its name is."""
    size, h = os.path.getsize(path), hashlib.sha1()
    with open(path, "rb") as f:
        for at in (0, size // 2, max(0, size - (1 << 20))):
            f.seek(at)
            h.update(f.read(1 << 20))
    return f"file:{size}:{h.hexdigest()}"


def _mem(user, key) -> str:
    return "acmade:" + hashlib.sha1(f"{user}|{key}".encode()).hexdigest()


def made_before(user, key) -> list:
    """Moments this member already has from this video: [[start, end, title], …]."""
    try:
        return json.loads(db.get_setting(_mem(user, key), "[]") or "[]") if key else []
    except ValueError:
        return []


def remember(j) -> None:
    """Keep which moments were used. This stays when the clips themselves are deleted after a few days."""
    try:
        o = json.loads(j.options or "{}")
        clips = json.loads(j.clips or "[]")
    except ValueError:
        return
    if j.status != "done" or o.get("style", "normal") in ("skillvideo", "megaeditzz", "explainer"):
        return
    key = o.get("srckey") or (link_key(j.source_url) if j.source_type == "link" else "")
    old = made_before(j.username, key)
    new = [[round(float(c["start"]), 1), round(float(c["end"]), 1), str(c.get("title") or "")[:90]] for c in clips
           if isinstance(c, dict) and "start" in c and "end" in c]
    new = [c for c in new if not any(c[:2] == x[:2] for x in old)]
    if key and new:
        db.set_setting(_mem(j.username, key), json.dumps((old + new)[-400:], ensure_ascii=False))


def avoid_for(user, key) -> list:
    """Everything already made from this video, also clips from before this memory existed."""
    for j in jobs_of(user, 200):
        if j.status == "done":
            remember(j)
    return made_before(user, key)


KEEP_DAYS = 3
_LAST_CLEAN = [0.0]


def clean_old() -> int:
    """Clips last 3 days: finished/failed jobs older than that are removed from the clip databases."""
    import time as _t
    if _t.time() - _LAST_CLEAN[0] < 3600:
        return 0
    _LAST_CLEAN[0] = _t.time()
    cut = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    from sqlalchemy import delete as _del

    def go(s, u):
        for j in s.scalars(select(ClipJob).where(ClipJob.created_at < cut, ClipJob.status == "done")):
            remember(j)
        r = s.execute(_del(ClipJob).where(ClipJob.created_at < cut, ClipJob.status.in_(("done", "failed"))))
        s.commit()
        return [r.rowcount or 0]
    try:
        return sum(_each(go))
    except Exception as e:  # noqa: BLE001
        log.warning("clip cleanup skipped: %s", e)
        return 0


def jobs_of(user, limit=20):
    clean_old()
    rows = _each(lambda s, u: list(s.scalars(select(ClipJob).where(ClipJob.username == user)
                                             .order_by(ClipJob.created_at.desc()).limit(limit))))
    return sorted(rows, key=lambda j: j.created_at or "", reverse=True)[:limit]


def used_today(user) -> int:
    day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    return len([j for j in jobs_of(user, 200) if (j.created_at or "").startswith(day) and j.status != "failed"])


ACTIVE = ("queued", "starting", "downloading", "picking", "cutting", "uploading", "rendering")


def active_count(user=None) -> int:
    """Videos still being made (for everyone, or one member). Old stuck ones (2 h+) don't count."""
    cut = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    rows = jobs_of(user, 50) if user else recent(80)
    return len([j for j in rows if j.status not in ("done", "failed") and (j.created_at or "") >= cut])


def recent(limit=40):
    rows = _each(lambda s, u: list(s.scalars(select(ClipJob).order_by(ClipJob.created_at.desc()).limit(limit))))
    return sorted(rows, key=lambda j: j.created_at or "", reverse=True)[:limit]


def _label(j) -> str:
    """Skill videos are named by their topic ('Video: ...'), not the voice file."""
    try:
        o = json.loads(j.options or "{}")
    except ValueError:
        o = {}
    if o.get("style") == "megaeditzz":
        t = " ".join(str(o.get("brief") or "").split())
        return "Long Form: " + (t[:55] + ("…" if len(t) > 55 else "")) if t else "Long Form"
    if o.get("style") == "explainer":
        t = " ".join(str(o.get("topic") or o.get("script_text") or "").split())
        return "Explainer: " + (t[:60] + ("…" if len(t) > 60 else "")) if t else "Explainer video"
    if o.get("style") == "skillvideo":
        t = " ".join(str(o.get("topic") or o.get("script_text") or o.get("script") or "").split())
        return "Video: " + (t[:60] + ("…" if len(t) > 60 else "")) if t else "Skill video"
    return j.filename or j.source_url


def as_dict(j) -> dict:
    stuck = j.status not in ("done", "failed") and j.updated_at and \
        (dt.datetime.now(dt.timezone.utc) - dt.datetime.strptime(j.updated_at, "%Y-%m-%d %H:%M:%S")
         .replace(tzinfo=dt.timezone.utc)).total_seconds() > (300 if j.status == "queued" else 2700)
    try:
        clips = json.loads(j.clips or "[]")
    except ValueError:
        clips = []
    return {"id": j.id, "status": "failed" if stuck else j.status, "progress": j.progress or 0,
            "message": ("The clip server never started or couldn't log in to the website. Owner: check that CLIPPER_SECRET in "
                        "GitHub matches the one on Auto clipper settings." if j.status == "queued" else
                        "The clip server didn't answer. Try again.") if stuck else
                       ("Your video is ready." if j.status == "done" and ('"skillvideo"' in (j.options or "") or '"megaeditzz"' in (j.options or "") or '"style": "explainer"' in (j.options or ""))
                        else (j.message or "")),
            "clips": clips, "source": _label(j), "created": j.created_at,
            "seconds": j.source_seconds or 0}


# ---------- GitHub ----------
def _gh(method, path, body=None, raw=False, timeout=30):
    """GitHub API with fast retry on transient 429/5xx (secondary rate limit / blip).
    POST dispatch retries only on an explicit HTTP reply, never on a timeout, so a
    run that actually started is not started twice."""
    payload = json.dumps(body).encode() if body is not None else None
    for attempt in range(4):
        req = urllib.request.Request("https://api.github.com" + path, method=method, data=payload,
                                     headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                                              "User-Agent": "dabid-clipper"})
        req.add_unredirected_header("Authorization", "Bearer " + gh_token())   # not sent on to the file host
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
            return data if raw else (json.loads(data) if data else {})
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise
            try:
                wait = float(e.headers.get("Retry-After") or 0)
            except (TypeError, ValueError):   # HTTP-date form: fall back to backoff
                wait = 0
            wait = min(20, wait or (1.5 * 2 ** attempt)) + (attempt * 0.37) % 1  # jitter: helpers don't retry in lockstep
            log.warning("GitHub %s %s -> %s, retry in %.0fs", method, path.split("?")[0], e.code, wait)
            time.sleep(wait)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if method != "GET" or attempt == 3:      # unknown outcome on POST: do not duplicate a run
                raise
            time.sleep(1.5 * 2 ** attempt)


def _q(key) -> list:
    try:
        return json.loads(db.get_setting(key, "[]") or "[]")
    except ValueError:
        return []


_GHQ = {"at": 0.0, "n": 0, "oldest": 0.0}


def gh_queued() -> tuple:
    """How many GitHub runs are waiting for a free GitHub server, and how long the oldest has waited (s)."""
    if time.time() - _GHQ["at"] > 30:
        _GHQ["at"] = time.time()
        try:
            runs = _gh("GET", f"/repos/{gh_repo()}/actions/workflows/{WORKFLOW}/runs?status=queued&per_page=100").get("workflow_runs", [])
            ts = [dt.datetime.strptime(r["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp() for r in runs]
            _GHQ.update(n=len(runs), oldest=(time.time() - min(ts)) if ts else 0.0)
        except Exception:  # noqa: BLE001
            pass
    return _GHQ["n"], _GHQ["oldest"]


def worker_alive(secs: int = 60) -> bool:
    """A VPS / Hugging Face worker asked for jobs in the last minute."""
    try:
        return time.time() - float(db.get_setting("worker_seen", "0") or 0) < secs
    except ValueError:
        return False


def _race_vps_missed(jid):
    """The VPS didn't pick up its copy in time: GitHub alone makes it."""
    q = _q("vps_queue")
    if jid in q:
        db.set_setting("vps_queue", json.dumps([x for x in q if x != jid]))
        if not race_drop(jid, "vps"):
            _dispatch(jid)


def _fallback_to_github(jid):
    """Nobody took the job from the queue in time: make it on GitHub instead."""
    q = _q("vps_queue")
    if jid not in q:
        return                                  # a worker took it
    db.set_setting("vps_queue", json.dumps([x for x in q if x != jid]))
    log.info("worker didn't take %s, using GitHub", jid)
    _dispatch(jid)


def vps_next() -> str:
    """The VPS worker asks for the next job (first in, first out)."""
    db.set_setting("worker_seen", str(time.time()))
    q = _q("vps_queue")
    if not q:
        db.set_setting("vps_busy", "")        # it asks only when it's free
        return ""
    jid = q.pop(0)
    db.set_setting("vps_queue", json.dumps(q))
    db.set_setting("vps_busy", json.dumps({"jid": jid, "at": time.time()}))
    return jid


def vps_push(item) -> None:
    """Put a helper part at the front of the VPS line (it's short work for a video already running)."""
    q = [x for x in _q("vps_queue") if x != item]
    db.set_setting("vps_queue", json.dumps([item] + q))


def vps_push_many(items) -> None:
    """Put several helper parts at the front of the VPS line, in order."""
    items = list(items)
    q = [x for x in _q("vps_queue") if x not in items]
    db.set_setting("vps_queue", json.dumps(items + q))


def vps_free_slots(reserve: int = 0) -> int:
    """Free video slots on the strong helper(s) (Contabo): every slot works, not just one.
    `reserve` is the main server's own slot when the main server IS the helper, so a
    helper part never queues behind the main job that is waiting for it."""
    alive, jobs, slots = helper_status()
    if not alive:
        return 0
    return max(0, slots - max(jobs, reserve) - len(_q("vps_queue")))


def plan_helper_parts(n: int, vps_free: int, lite_free: bool) -> list:
    """Who makes each helper part 1..n of a video (the main server makes part 0):
    every free Contabo slot first, then the small website VPS (lite), then GitHub.
    Returns [(who, k, of), …] with who in vps|lite|gh."""
    of, out, k = n + 1, [], 1
    for _ in range(max(0, min(n, vps_free))):
        out.append(("vps", k, of)); k += 1
    if lite_free and k <= n:
        out.append(("lite", k, of)); k += 1
    while k <= n:
        out.append(("gh", k, of)); k += 1
    return out


# ---- Light helper (the website's own small VPS, e.g. InterServer) ------------------------------------
# It never takes whole videos: only one small share of the clip editing of an Auto clip / Auto edit /
# Long Form video at a time, so the website stays fast. Anything it doesn't send back in 10 minutes
# is made by the main server instead.
def lite_next() -> str:
    db.set_setting("lite_seen", str(time.time()))
    q = _q("lite_queue")
    if not q:
        db.set_setting("lite_busy", "")
        return ""
    item = q.pop(0)
    db.set_setting("lite_queue", json.dumps(q))
    db.set_setting("lite_busy", str(time.time()))
    return item


def lite_free_for(jid) -> bool:
    try:
        if time.time() - float(db.get_setting("lite_seen", "0") or 0) > 60:
            return False
        b = db.get_setting("lite_busy", "")
        if (b and time.time() - float(b) < 1500) or _q("lite_queue"):
            return False
        j = get(jid)
        return json.loads((j.options if j else "") or "{}").get("style", "normal") not in ("skillvideo", "megaeditzz", "explainer")
    except Exception:  # noqa: BLE001
        return False


def lite_push(item) -> None:
    db.set_setting("lite_queue", json.dumps([item]))


def vps_cancelled(jid) -> bool:
    return jid in _q("vps_cancel")


def _wake_hf():
    url = os.getenv("HF_WORKER_URL", "").strip() or db.get_setting("hf_worker_url", "")
    if url:
        try:
            urllib.request.urlopen(url.rstrip("/") + "/", timeout=15).read(100)
        except Exception:  # noqa: BLE001  (waking up takes a while; that's fine)
            pass


def _heavy(jid) -> bool:
    """Animated Skill videos and Long Form need a strong machine: a small helper VPS leaves them to GitHub."""
    try:
        j = get(jid)
        o = json.loads((j.options if j else "") or "{}")
    except Exception:  # noqa: BLE001
        return False
    return o.get("style") == "megaeditzz" or (o.get("style") == "skillvideo" and o.get("anim", "ai") != "ai")


def _set_opt(jid, key, val) -> None:
    u = url_of(jid)
    if not u:
        return
    with _session(u).begin() as s:
        j = s.get(ClipJob, jid)
        if j:
            o = json.loads(j.options or "{}")
            o[key] = val
            j.options = json.dumps(o)


def race_list(jid) -> list:
    return _q(f"race:{jid}")


def race_drop(jid, who) -> list:
    """A racer stopped (failed / restarted). Returns who is still making the video."""
    left = [x for x in race_list(jid) if x != who]
    db.set_setting(f"race:{jid}", json.dumps(left))
    return left


VPS_STYLES_SKIP = ()   # a strong helper (Contabo) makes every kind of video, Long Form included


def _vps_helps(jid) -> bool:
    try:
        j = get(jid)
        return json.loads(j.options or "{}").get("style", "") not in VPS_STYLES_SKIP
    except Exception:  # noqa: BLE001
        return True


VPS_MEM_LIMIT_MB = int(os.getenv("VPS_MEM_LIMIT_MB", "1024"))


def _vps_busy() -> bool:
    try:
        b = json.loads(db.get_setting("vps_busy", "") or "{}")
        return bool(b.get("jid")) and time.time() - float(b.get("at", 0)) < 1800
    except (ValueError, TypeError):
        return False


def _vps_mem_mb() -> int:
    """RAM the VPS is using now (from its heartbeat)."""
    try:
        for n in json.loads(db.get_setting("srv_list", "[]") or "[]"):
            if str(n).startswith("VPS"):
                st = json.loads(db.get_setting("srv:" + n, "") or "{}")
                if time.time() - float(st.get("at", 0)) < 180:
                    return int(st.get("ram", 0) * st.get("ram_mb", 0) / 100)
    except Exception:  # noqa: BLE001
        pass
    return 0


def helper_status() -> tuple:
    """Strong video helper servers (Contabo …) from their heartbeats: (alive, videos being made, video slots)."""
    alive, jobs, slots = False, 0, 0
    try:
        for n in json.loads(db.get_setting("srv_list", "[]") or "[]"):
            st = json.loads(db.get_setting("srv:" + n, "") or "{}")
            if st.get("helper") and time.time() - float(st.get("at", 0)) < 180:
                alive = True
                jobs += int(st.get("jobs", 0))
                slots += max(1, int(st.get("slots", 1)))
    except Exception:  # noqa: BLE001
        pass
    return alive, jobs, slots


def _queued_videos() -> int:
    return len([x for x in _q("vps_queue") if "#" not in x])      # whole videos waiting (not helper parts)


def vps_free_for(jid) -> tuple:
    alive, jobs, slots = helper_status()
    if alive:                                    # a strong helper makes everything while it has a free slot
        if jobs + _queued_videos() >= slots:
            return False, f"video helper full ({jobs} of {slots}) → GitHub"
        return True, ""
    """Share the work: the VPS takes a light video only when it's free and its RAM is under the limit;
    heavy videos, busy times and a full VPS go to GitHub. When the VPS cools down it helps again."""
    if not _vps_helps(jid):
        return False, "not a VPS video tab"
    if _vps_busy():
        return False, "VPS busy with another member's video → GitHub"
    mb = _vps_mem_mb()
    lim = VPS_MEM_LIMIT_MB - (200 if _heavy(jid) else 0)   # heavy videos: the VPS helps too, but only with more room free
    if mb >= lim:
        return False, f"VPS RAM {mb} MB ≥ {lim} MB → GitHub"
    return True, ""


def start_worker(jid) -> tuple[bool, str]:
    ok_vps, why_not = (True, "") if LOCAL else vps_free_for(jid)
    if not LOCAL and not ok_vps:
        log.info("job %s: %s", jid, why_not)
        _set_opt(jid, "race", False)
        return _dispatch(jid)           # not one of the video tabs: GitHub only, the VPS stays free
    hf = bool(os.getenv("HF_WORKER_URL", "").strip() or db.get_setting("hf_worker_url", ""))
    db.set_setting(f"cb_end:{jid}", "")                       # a retry is a fresh start
    if jid in _q("vps_cancel"):
        db.set_setting("vps_cancel", json.dumps([x for x in _q("vps_cancel") if x != jid]))
    if not LOCAL and not hf and worker_alive() and not helper_status()[0]:
        # Teamwork: the VPS and GitHub both make this video at the same time; the first one done wins,
        # the other stops. If one fails, the other still finishes it.
        _set_opt(jid, "race", True)
        db.set_setting(f"race:{jid}", json.dumps(["vps", "gh"]))
        q = [x for x in _q("vps_queue") if x != jid] + [jid]
        db.set_setting("vps_queue", json.dumps(q[-200:]))
        import threading
        t = threading.Timer(150, _race_vps_missed, args=(jid,))
        t.daemon = True
        t.start()
        ok, why = _dispatch(jid)
        if not ok:
            race_drop(jid, "gh")
        return True, ""
    _set_opt(jid, "race", False)
    if LOCAL or worker_alive() or hf:
        q = [x for x in _q("vps_queue") if x != jid] + [jid]
        db.set_setting("vps_queue", json.dumps(q[-200:]))
        if not LOCAL:                    # helper worker (Hugging Face): GitHub takes over if it doesn't pick it up
            import threading
            threading.Thread(target=_wake_hf, daemon=True).start()
            t = threading.Timer(150 if worker_alive() else 120, _fallback_to_github, args=(jid,))
            t.daemon = True
            t.start()
        return True, ""
    return _dispatch(jid)


def _files_site() -> str:
    """The website that keeps the uploaded files (the main site / VPS), so GitHub always asks the right server."""
    site = (db.get_setting("primary_site", "") or os.getenv("PUBLIC_URL", "") or os.getenv("RENDER_EXTERNAL_URL", "")).strip()
    return site.rstrip("/") if site.startswith("https://") else ""


def _dispatch(jid, part: str = "") -> tuple[bool, str]:
    try:
        inputs = {"job_id": jid, "site": _files_site()}
        if part:
            inputs["part"] = part               # a helper that renders some of the shots of the same video
        _gh("POST", f"/repos/{gh_repo()}/actions/workflows/{WORKFLOW}/dispatches", {"ref": "main", "inputs": inputs})
        return True, ""
    except urllib.error.HTTPError as e:
        detail = e.read(300).decode("utf-8", "replace")
        log.warning("dispatch failed %s %s", e.code, detail)
        return False, {401: "GitHub token is wrong or expired.", 403: "GitHub token can't run Actions (needs Actions: write).",
                       404: "Workflow not found (is .github/workflows/autoclip.yml on main?)",
                       422: "GitHub refused the job: " + detail[:120]}.get(e.code, f"GitHub error {e.code}")
    except Exception as e:  # noqa: BLE001
        return False, f"Couldn't reach GitHub ({type(e).__name__})"


def cancel_worker(jid) -> bool:
    """Stop the job wherever it runs: the queue / VPS / Hugging Face worker, and the GitHub run."""
    db.set_setting("vps_queue", json.dumps([x for x in _q("vps_queue") if x != jid]))
    db.set_setting("vps_cancel", json.dumps((_q("vps_cancel") + [jid])[-100:]))
    if LOCAL:
        return True
    hit = False
    for st in ("in_progress", "queued", "waiting", "pending"):
        try:
            runs = _gh("GET", f"/repos/{gh_repo()}/actions/workflows/{WORKFLOW}/runs?status={st}&per_page=50").get("workflow_runs", [])
        except Exception:  # noqa: BLE001
            continue
        for r in runs:
            if jid in (r.get("display_title") or r.get("name") or ""):
                try:
                    _gh("POST", f"/repos/{gh_repo()}/actions/runs/{r['id']}/cancel")
                    hit = True
                except Exception as e:  # noqa: BLE001
                    log.warning("cancel %s failed: %s", jid, e)
    return hit


def delete_job(jid) -> None:
    u = url_of(jid)
    if not u:
        return
    with _session(u).begin() as s:
        j = s.get(ClipJob, jid)
        if j:
            remember(j)
            s.delete(j)
    try:
        drop_src(jid)
        db.set_setting(f"aclog:{jid}", "[]")
    except Exception:  # noqa: BLE001
        pass


def test_github() -> tuple[bool, str]:
    try:
        w = _gh("GET", f"/repos/{gh_repo()}/actions/workflows/{WORKFLOW}")
        return True, f"Workflow found ({w.get('state', '?')})"
    except urllib.error.HTTPError as e:
        return False, {401: "Token is wrong or expired", 404: "Workflow not on main yet, or the token can't see the repo"}.get(e.code, f"GitHub error {e.code}")
    except Exception as e:  # noqa: BLE001
        return False, type(e).__name__


def clip_file(jid, name) -> bytes | None:
    """One clip from the job's GitHub artifact (the zip is cached on disk for a while)."""
    p = os.path.join(LOCAL_CLIPS, os.path.basename(jid), os.path.basename(name))
    if os.path.exists(p):                     # made by a VPS / Hugging Face worker
        with open(p, "rb") as f:
            return f.read()
    if LOCAL:
        return None
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, jid + ".zip")
    if not os.path.exists(path):
        arts = _gh("GET", f"/repos/{gh_repo()}/actions/artifacts?name=clips-{jid}&per_page=5").get("artifacts", [])
        arts = [a for a in arts if not a.get("expired")]
        if not arts:
            return None
        data = _gh("GET", f"/repos/{gh_repo()}/actions/artifacts/{arts[0]['id']}/zip", raw=True, timeout=600)
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        os.replace(path + ".tmp", path)
        _trim_cache()
    with zipfile.ZipFile(path) as z:
        if name not in z.namelist():
            return None
        return z.read(name)


def _trim_cache(max_bytes=1500 * 1024 * 1024):
    files = sorted((os.path.join(CACHE_DIR, f) for f in os.listdir(CACHE_DIR)), key=os.path.getmtime)
    total = sum(os.path.getsize(f) for f in files)
    while files and total > max_bytes:
        f = files.pop(0)
        total -= os.path.getsize(f)
        os.remove(f)


def src_path(jid) -> str:
    os.makedirs(SRC_DIR, exist_ok=True)
    return os.path.join(SRC_DIR, jid + ".video")


def drop_src(jid):
    try:
        os.remove(src_path(jid))
    except OSError:
        pass
