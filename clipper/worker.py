"""Auto clipper worker. Runs on GitHub Actions (free), started by the website for one job.

  python clipper/worker.py run    JOB_ID   -> download, transcribe, AI-pick highlights, cut clips into ./out
  python clipper/worker.py finish JOB_ID   -> mark done in Neon and tell the website (after the artifact upload)
  python clipper/worker.py fail   JOB_ID   -> mark failed

Needs two GitHub secrets: CLIPPER_SECRET and SITE_URL. Everything else (Neon URL, Gemini key)
is fetched from the website with that secret, so keys live in one place.
"""
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SITE = (os.environ.get("SITE_URL") or "https://david-05522.onrender.com").rstrip("/")
SECRET = os.environ.get("CLIPPER_SECRET", "")
OUT = "out"
RACER = os.environ.get("GITHUB_RUN_ID") or os.environ.get("RACER", "vps")   # who is making the video (race mode)
# Can this server hand pieces of a video to helper servers? GitHub runs can, and so can a remote helper (Contabo):
# both reach the website, which passes the pieces around.
SHARE = bool(os.environ.get("GITHUB_RUN_ID") or os.environ.get("UPLOAD_RESULTS") == "1")
RACE = {"on": False}
MODELS = ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-flash-latest"]


_BUSY = (429, 500, 502, 503, 504, 520, 521, 522, 523, 524)


def site_open(req, timeout=60, wait=300):
    """Open a request to the website, riding out short outages (the site restarting after an update shows 502/503
    for a minute or two). Tries again for up to `wait` seconds before giving up."""
    end, d = time.time() + wait, 3
    while True:
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code not in _BUSY or time.time() + d > end:
                raise
            print(f"website busy ({e.code}), trying again in {d}s")
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            if time.time() + d > end:
                raise
            print(f"website unreachable ({str(e)[:80]}), trying again in {d}s")
        time.sleep(d)
        d = min(30, d * 2)


def site(path, data=None, timeout=60):
    req = urllib.request.Request(SITE + path, data=json.dumps(data).encode() if data is not None else None,
                                 method="POST" if data is not None else "GET",
                                 headers={"Authorization": "Bearer " + SECRET, "Content-Type": "application/json",
                                          "User-Agent": "autoclip-worker"})
    with site_open(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


CFG = {}


JOB = {"id": ""}


def fetch(path, out):
    req = urllib.request.Request(SITE + path, headers={"User-Agent": "autoclip-worker"})
    req.add_unredirected_header("Authorization", "Bearer " + SECRET)   # not sent on to the file host
    with site_open(req, timeout=120) as r, open(out, "wb") as f:
        while True:                       # stream: big files never sit whole in RAM
            b = r.read(8 << 20)
            if not b:
                break
            f.write(b)


def config():
    if not CFG:
        CFG.update(site("/bridge/clipper/config?job=" + JOB["id"]))
        for v in (CFG.get("neon_url"), CFG.get("gemini_key"), CFG.get("cf_token"), CFG.get("pollinations_key"), CFG.get("groq_key"), CFG.get("monid_key")):
            if v:
                print(f"::add-mask::{v}")
    return CFG


_DB = __import__("threading").local()


def db():
    """One kept-alive connection per thread (progress updates used to open a fresh
    TLS+auth connection to Postgres every time). `with db() as c` commits, never closes."""
    import psycopg2
    c = getattr(_DB, "c", None)
    if c is None or c.closed:
        c = psycopg2.connect(config()["neon_url"], connect_timeout=10,
                             keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3)
        c.autocommit = False
        _DB.c = c
    return c


_LOGCOL = [False]
_LEADCOL = [False]
_LAST = [""]


def _redact(text) -> str:
    """Never let secrets reach member logs / stdout: DB URLs, tokens, share keys."""
    t = str(text or "")
    t = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "[hidden]", t)
    t = re.sub(r"(?i)\b(postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^\s'\"]+", r"\1://[hidden]", t)
    t = re.sub(r"(?i)\b(Bearer|token|secret|password|api[_-]?key|rlkey|st|dlkey)=?\s*[:=]?\s*[^\s&'\"]+", r"\1=[hidden]", t)
    t = re.sub(r"\bAQ\.[A-Za-z0-9_\-\.]{8,}", "[hidden]", t)
    t = re.sub(r"::add-mask::\S+", "::add-mask::[hidden]", t)
    return t


def _logline(f) -> str:
    """The line members see in the job's build log (no IPs, no secrets)."""
    import re
    msg = f.get("message") or ""
    st = f.get("status", "")
    if not msg and st not in ("done", "failed"):
        return ""
    lvl = "ERROR" if st == "failed" else ("DONE" if st == "done" else "INFO")
    pct = f" [{f['progress']}%]" if isinstance(f.get("progress"), int) and st not in ("done", "failed") else ""
    msg = _redact(" ".join(str(msg or st).split()))[:300]
    line = f"{int(time.time())}|{lvl}|{msg}{pct}"
    if line.split("|", 1)[1] == _LAST[0]:
        return ""
    _LAST[0] = line.split("|", 1)[1]
    return line + "\n"


QUIET = {"on": False}     # helper servers never touch the job's progress


def _db_retry(fn, job, **f):
    """Run a DB write; a dropped kept-alive connection reconnects and retries once."""
    try:
        return fn(job, **f)
    except Exception as e:  # noqa: BLE001
        if type(e).__name__ not in ("OperationalError", "InterfaceError"):
            raise
        try:
            _DB.c.close()
        except Exception:  # noqa: BLE001
            pass
        _DB.c = None
        return fn(job, **f)


def update(job, **f):
    return _db_retry(_update_once, job, **f)


def _update_once(job, **f):
    if QUIET["on"]:
        print("helper:", f.get("message", ""))
        return
    f["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    line = _logline(f)
    cols = ", ".join(f"{k} = %s" for k in f)
    with db() as c, c.cursor() as cur:
        if not _LOGCOL[0]:
            try:
                cur.execute("ALTER TABLE clip_jobs ADD COLUMN IF NOT EXISTS log TEXT DEFAULT ''")
            except Exception as e:  # noqa: BLE001
                print("log column:", e)
            _LOGCOL[0] = True
        if line:
            cols += ", log = RIGHT(COALESCE(log, '') || %s, 30000)"
        where, extra = "id = %s", []
        if RACE["on"]:
            where += " AND status NOT IN ('done', 'failed', 'uploading')"
            if isinstance(f.get("progress"), int):
                # the server that is ahead owns the progress line; at the same % only the last writer may talk,
                # so two servers never mix their messages ("scene 1 of 5" / "scene 1 of 4")
                cols += ", lead = %s"
                where += " AND (COALESCE(progress, 0) < %s OR (COALESCE(progress, 0) = %s AND COALESCE(lead, '') IN ('', %s)))"
                extra = [f["progress"], f["progress"], RACER]
                f = dict(f)
                f["__lead"] = RACER
        lead = [f.pop("__lead")] if "__lead" in f else []
        if lead and not _LEADCOL[0]:
            try:
                cur.execute("ALTER TABLE clip_jobs ADD COLUMN IF NOT EXISTS lead TEXT DEFAULT ''")
            except Exception as e:  # noqa: BLE001
                print("lead column:", e)
            _LEADCOL[0] = True
        if lead:     # 'lead = %s' sits after the f columns and before the log column in cols
            cols = cols.replace(", lead = %s", "")
            cols = ", ".join(f"{k} = %s" for k in f) + ", lead = %s" + (", log = RIGHT(COALESCE(log, '') || %s, 30000)" if line else "")
        cur.execute(f"UPDATE clip_jobs SET {cols} WHERE {where}",
                    [json.dumps(v) if isinstance(v, (list, dict)) else v for v in f.values()] + lead + ([line] if line else []) + [job] + extra)
    print("status:", {k: v for k, v in f.items() if k in ("status", "progress", "message")})


def save_result(job, **f):
    (claim if RACE["on"] else update)(job, **f)


class LostRace(Exception):
    """The other server finished this video first."""


def claim(job, **f):
    return _db_retry(_claim_once, job, **f)


def _claim_once(job, **f):
    """Race mode: save the finished video's details only if nobody else did first (and mark it as ours)."""
    f["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    f["run_id"] = RACER
    cols = ", ".join(f"{k} = %s" for k in f)
    with db() as c, c.cursor() as cur:
        cur.execute(f"UPDATE clip_jobs SET {cols} WHERE id = %s AND status NOT IN ('uploading', 'done', 'failed')",
                    [json.dumps(v) if isinstance(v, (list, dict)) else v for v in f.values()] + [job])
        won = cur.rowcount == 1
    if not won:
        raise LostRace()
    print("won the race:", RACER)


def load(job):
    with db() as c, c.cursor() as cur:
        cur.execute("SELECT source_type, source_url, options FROM clip_jobs WHERE id = %s", [job])
        row = cur.fetchone()
    if not row:
        raise SystemExit("job not found")
    opts = row[2] if isinstance(row[2], dict) else json.loads(row[2] or "{}")
    return row[0], row[1], opts


def sh(*cmd, **kw):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{cmd[0]} took too long and was stopped")
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout)[-600:])
    return r.stdout


def duration(path):
    return float(sh("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path).strip() or 0)


def size_of(path):
    out = sh("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
             "-of", "csv=p=0:s=x", path).strip().split("\n")[0]
    w, h = out.split("x")
    return int(w), int(h)


ADULT = ("pornhub", "xvideos", "xnxx", "xhamster", "redtube", "youporn", "spankbang", "onlyfans", "fansly", "chaturbate",
         "brazzers", "eporner", "tnaflix", "porntrex", "hqporner", "motherless", "rule34", "hentai", "stripchat", "bongacams",
         "camsoda", "myfreecams", "livejasmin", "nhentai", "4tube", "porn", "xxx", "javhd")


def is_adult(url):
    host = urllib.parse.urlparse(url).netloc.lower()
    return any(w in host for w in ADULT)



VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".m4v")


def _is_dropbox(url):
    return "dropbox.com" in urllib.parse.urlparse(url or "").netloc.lower() or \
        "dropboxusercontent.com" in urllib.parse.urlparse(url or "").netloc.lower()


def _is_dropbox_folder(url):
    """Folder share = /scl/fo/ or /sh/ with no video file named in the path.
    A picker file inside a folder share (.../EPISODE 1/clip.mp4) is a FILE."""
    if not _is_dropbox(url):
        return False
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path or "").lower()
    if path.endswith(VIDEO_EXTS):
        return False
    return "/scl/fo/" in path or "/sh/" in path


def _dropbox_mirrors(url):
    """Direct-download mirrors for one Dropbox file, best first. dl=1 serves
    application/binary; raw=1 and the dl.dropboxusercontent.com host serve
    video/mp4. All honour Range. Never a folder zip."""
    u = urllib.parse.urlparse(url)
    q = urllib.parse.parse_qs(u.query)
    out = []
    for host, extra in ((u.netloc, {"dl": "1"}), (u.netloc, {"raw": "1"}),
                        ("dl.dropboxusercontent.com", {"dl": "1"}),
                        ("dl.dropboxusercontent.com", {"raw": "1"})):
        qq = {k: v for k, v in q.items() if k not in ("dl", "raw", "e")}  # rlkey/st preserved
        qq.update({k: [v] for k, v in extra.items()})
        cand = urllib.parse.urlunparse(u._replace(netloc=host, query=urllib.parse.urlencode(qq, doseq=True)))
        if cand not in out:
            out.append(cand)
    return out


def _dropbox_listing_curl(folder_url, link_key, secure_hash, rlkey, sub_path):
    """List one folder level via curl. Dropbox truncates urllib's chunked
    gzip listing response (IncompleteRead); curl/requests get it whole."""
    import shutil as _sh
    import tempfile
    curl = _sh.which("curl")
    if not curl:
        return None
    with tempfile.TemporaryDirectory() as td:
        jar = os.path.join(td, "cj.txt")
        subprocess.run([curl, "-s", "-c", jar, "-A", "Mozilla/5.0", "-o", os.devnull,
                        "--max-time", "30", folder_url], capture_output=True, timeout=60)
        csrf = ""
        try:
            for line in open(jar):
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 7 and parts[5] == "__Host-js_csrf":
                    csrf = parts[6]
        except OSError:
            pass
        if not csrf:
            return None
        cmd = [curl, "-s", "--compressed", "-b", jar, "-A", "Mozilla/5.0",
               "-H", "X-Requested-With: XMLHttpRequest", "--max-time", "60"]
        for k, v in (("t", csrf), ("link_key", link_key), ("secure_hash", secure_hash),
                     ("rlkey", rlkey), ("sub_path", sub_path), ("link_type", "s")):
            cmd += ["--data-urlencode", f"{k}={v}"]
        cmd.append("https://www.dropbox.com/list_shared_link_folder_entries")
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        data = json.loads(r.stdout)
        return data.get("entries") or []


def _merge_share_params(url, donor):
    """Copy rlkey/st from a folder share into a picker file URL if dropped."""
    u = urllib.parse.urlparse(url)
    have = urllib.parse.parse_qs(u.query)
    give = urllib.parse.parse_qs(urllib.parse.urlparse(donor or "").query)
    q = dict(have)
    for k in ("rlkey", "st"):
        if give.get(k) and not have.get(k):
            q[k] = give[k]
    return urllib.parse.urlunparse(u._replace(query=urllib.parse.urlencode(q, doseq=True)))


def list_dropbox_videos(folder_url, max_depth=3):
    """Videos inside a public Dropbox folder share (recursive, no zip)."""
    m = re.search(r"/scl/fo/([^/]+)/([^/?]+)", folder_url)
    rlkey = urllib.parse.parse_qs(urllib.parse.urlparse(folder_url).query).get("rlkey", [""])[0]
    if not m or not rlkey:
        raise RuntimeError("That Dropbox folder link is incomplete. Copy the full Share "
                           "link (including ?rlkey=...) or paste one video file link.")
    link_key, root_hash = m.group(1), m.group(2)
    videos = []

    def walk(secure_hash, sub_path, depth):
        entries = None
        last = None
        for _ in range(3):  # listing is flaky; retry before giving up
            try:
                entries = _dropbox_listing_curl(folder_url, link_key, secure_hash, rlkey, sub_path)
                if entries is not None:
                    break
            except Exception as e:  # noqa: BLE001
                last = e
            time.sleep(2)
        if entries is None:
            raise RuntimeError("Dropbox folder could not be listed. Paste a link to one "
                               "video file inside the folder instead.") from last
        for raw in entries:
            name, href = str(raw.get("filename") or ""), str(raw.get("href") or "")
            if not name or not href:
                continue
            child_path = f"{sub_path}/{name}" if sub_path else name
            if raw.get("is_dir"):
                child = re.search(r"/scl/fo/[^/]+/([^/?]+)", href)
                if child and depth < max_depth:
                    walk(child.group(1), "/" + child_path.strip("/"), depth + 1)
            elif name.lower().endswith(VIDEO_EXTS):
                videos.append({"name": name, "path": child_path,
                               "size": raw.get("bytes"),
                               "url": _merge_share_params(href, folder_url)})

    walk(root_hash, "", 0)
    videos.sort(key=lambda v: v["path"].lower())
    if not videos:
        raise RuntimeError("No video files were found in that Dropbox folder.")
    return videos


def resolve_dropbox(url, opts=None):
    """Folder share -> the selected picker file (opts source_name/source_path/
    selected_source) or the first video by path. File -> itself. The returned
    URL is always ONE file; a folder is never handed to yt-dlp or dl=1-zipped."""
    opts = opts or {}
    selected = str(opts.get("selected_source") or opts.get("source_url") or "").strip()
    folder = str(opts.get("source_folder") or "").strip()
    if selected and _is_dropbox(selected) and not _is_dropbox_folder(selected):
        return _merge_share_params(selected, folder or url)
    if not _is_dropbox_folder(url):
        return _merge_share_params(url, folder)
    url = _merge_share_params(url, folder)  # recover rlkey/st if UI dropped them
    videos = list_dropbox_videos(url)
    want = str(opts.get("source_name") or opts.get("source_path") or "").strip().lower()
    chosen = None
    if want:
        chosen = next((v for v in videos if v["path"].lower().lstrip("/") == want.lstrip("/")
                       or v["name"].lower() == want), None)
    chosen = chosen or videos[0]
    print(f"Dropbox folder: {len(videos)} videos, using {chosen['path']}")
    return _merge_share_params(chosen["url"], url)

def _fix_link(url):
    """Share links that hide the real file behind a page: point them at the file itself."""
    u = urllib.parse.urlparse(url)
    h = u.netloc.lower()
    if "dropbox.com" in h:
        if _is_dropbox_folder(url):
            return url  # resolve_dropbox picks one file first; dl=1 here = whole-folder zip
        return _dropbox_mirrors(url)[0]
    if h.endswith("1drv.ms") or "onedrive.live.com" in h:
        return url + ("&" if "?" in url else "?") + "download=1"
    return url


def _is_video_ct(ct):
    ct = (ct or "").lower()
    return (ct.startswith("video/") or ct.startswith("binary/")
            or ct in ("application/octet-stream", "application/binary",
                      "application/x-binary", "application/mp4"))


def _direct(url, out, headers=None):
    """A plain file link (…/video.mp4, or a link that answers with a video): just download it."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        ct = (r.headers.get("Content-Type") or "").lower()
        if not _is_video_ct(ct):
            return False
        with open(out + ".part", "wb") as f:
            got = 0
            while True:
                b = r.read(8 << 20)
                if not b:
                    break
                got += len(b)
                if got > 10 * 1024 ** 3:
                    raise RuntimeError("That video is over 10 GB.")
                f.write(b)
    sh("ffmpeg", "-v", "error", "-y", "-i", out + ".part", "-c", "copy", "-movflags", "+faststart", out)
    os.remove(out + ".part")
    return True

def _looks_direct(url):
    u = urllib.parse.urlparse(url)
    h, path = u.netloc.lower(), u.path.lower()
    return ("dropbox.com" in h or "drive.google.com" in h or "googleusercontent.com" in h
            or path.endswith((".mp4", ".mov", ".webm", ".mkv", ".m4v")))


DL_TOTAL = [0]      # real source size when known, for honest download %


def _direct_parallel(url, out, parts=8):
    """Split one direct file (Dropbox/Drive/MP4 link) across parallel Range
    connections instead of one slow stream. Returns False when the server
    does not honour Range (caller falls back to yt-dlp / single stream)."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    hdr = {"User-Agent": "Mozilla/5.0"}
    try:
        req = urllib.request.Request(url, headers={**hdr, "Range": "bytes=0-0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            ct = (r.headers.get("Content-Type") or "").lower()
            cr = r.headers.get("Content-Range") or ""
            if getattr(r, "status", 200) != 206 or "/" not in cr:
                return False
            if not _is_video_ct(ct):
                return False
            total = int(cr.rsplit("/", 1)[1])
    except Exception as e:  # noqa: BLE001
        print("parallel probe failed:", _redact(str(e))[:160])
        return False
    if total < 8 * 1024 * 1024:
        return False
    if total > 10 * 1024 ** 3:
        raise RuntimeError("That video is over 10 GB.")
    DL_TOTAL[0] = total
    bounds = [(total * i // parts, total * (i + 1) // parts - 1) for i in range(parts)]

    def fetch(item):
        index, (start, end) = item
        part = f"{out}.part{index}"
        for attempt in range(4):
            have = os.path.getsize(part) if os.path.exists(part) else 0
            if have >= end - start + 1:
                return part
            req = urllib.request.Request(url, headers={**hdr, "Range": f"bytes={start + have}-{end}"})
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    if getattr(r, "status", 200) != 206:
                        raise RuntimeError("range not honoured")
                    with open(part, "ab" if have else "wb") as f:
                        while True:
                            b = r.read(4 << 20)
                            if not b:
                                break
                            f.write(b)
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(2 * (attempt + 1))
        return part

    with ThreadPoolExecutor(max_workers=parts) as pool:
        files = list(pool.map(fetch, enumerate(bounds)))
    with open(out + ".part", "wb") as f:
        for part in files:
            with open(part, "rb") as fh:
                while True:
                    b = fh.read(8 << 20)
                    if not b:
                        break
                    f.write(b)
            os.remove(part)
    sh("ffmpeg", "-v", "error", "-y", "-i", out + ".part", "-c", "copy",
       "-movflags", "+faststart", out)
    os.remove(out + ".part")
    return True



def _try_parallel(url, out):
    try:
        return _direct_parallel(url, out)
    except RuntimeError as e:
        if "over 10 GB" in str(e):
            raise
        print("parallel download failed, falling back:", _redact(str(e))[:200])
        for f in os.listdir("."):
            if f.startswith("src.mp4.part"):
                os.remove(f)
        return False


def _sniff(url, out):
    """Last try: open the page in a real browser, press play and save the video it loads (Frame.io, review links…)."""
    import animskills
    animskills.setup()
    res = subprocess.run(["node", os.path.join(os.path.dirname(os.path.abspath(__file__)), "sniff.mjs"), url],
                         capture_output=True, text=True, timeout=180)
    try:
        data = json.loads((res.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        print("sniff failed:", (res.stderr or "")[-400:])
        return False
    vids = sorted(data.get("videos") or [], key=lambda v: (v["type"] == "hls", v.get("size") or 0), reverse=True)
    for v in vids:
        if is_adult(v["url"]):
            continue
        hdr = "".join(f"{k}: {val}\r\n" for k, val in (v.get("headers") or {}).items() if val)
        try:
            sh("ffmpeg", "-v", "error", "-y", "-headers", hdr, "-i", v["url"], "-c", "copy", "-bsf:a", "aac_adtstoasc",
               "-movflags", "+faststart", out)
            if duration(out) and duration(out) > 3:
                print("got the video from the page:", v["type"], (v.get("size") or 0) // 1048576, "MB")
                return True
        except RuntimeError as e:
            print("sniffed file failed:", str(e)[-200:])
    return False


# Encode quality. "fast" at CRF 16 is near-lossless and finishes much sooner; sagad usage, no quality giveaway.
# A server can set ENC_PRESET=fast (quicker) or slow (best) in its settings.
PRESET = os.environ.get("ENC_PRESET", "fast")
# Light clean-up on every finished clip: soft noise removal, gentle sharpening, a touch more colour.
ENHANCE = "hqdn3d=0.6:0.6:2:2,unsharp=5:5:0.4:3:3:0,eq=saturation=1.05:contrast=1.02"
# CRF 16 is near-lossless. Measured: a better source and CRF 16 help; a bitrate limit or x264's other knobs only made it slower.
def _threads():
    """Fair CPU share: a lone video gets every core, 4 at once get one core each (no thread thrash)."""
    try:
        from animskills import _cpus
        return max(1, _cpus())
    except Exception:  # noqa: BLE001
        return max(1, os.cpu_count() or 1)


def hq():
    return ["-c:v", "libx264", "-preset", PRESET, "-crf", "16", "-r", "60", "-pix_fmt", "yuv420p",
            "-profile:v", "high", "-threads", str(_threads())]


HQ = hq()

QUAL = {"h": 1080, "zoom": False}          # the member's chosen output: 1080 (Full HD), 1440 (2K) or 2160 (4K), always 60 fps


def qset(opts):
    try:
        q = int(opts.get("quality") or 1080)
    except (TypeError, ValueError):
        q = 1080
    QUAL["h"] = q if q in (1080, 1440, 2160) else 1080
    # a clip cut out of the middle of a wide video uses only a third of its width: a 1080p source would be stretched and soft
    style, shape = opts.get("style", "normal"), opts.get("aspect") or ("9:16" if opts.get("crop", True) else "original")
    QUAL["zoom"] = style in ("whop", "meme") or (style == "normal" and shape not in ("16:9", "21:9", "original")
                                                 and (bool(opts.get("reframe")) or not opts.get("fit")))
    return QUAL["h"]


def qdim(n):
    """Scale a 1080p size to the chosen quality (even number, as video needs)."""
    v = int(round(n * QUAL["h"] / 1080))
    return v - (v % 2)


def upscale(path, q=None):
    """Make a finished 1080p video 2K or 4K (sharp Lanczos scaling), in place."""
    q = q or QUAL["h"]
    if q <= 1080 or not os.path.exists(path):
        return
    k = q / 1080
    tmp = path + ".q.mp4"
    sh("ffmpeg", "-y", "-v", "error", "-i", path, "-vf", f"scale=trunc(iw*{k}/2)*2:trunc(ih*{k}/2)*2:flags=lanczos,unsharp=5:5:0.5:3:3:0",
       "-c:v", "libx264", "-preset", PRESET, "-crf", "17", "-pix_fmt", "yuv420p", "-threads", str(_threads()), "-c:a", "copy", "-movflags", "+faststart", tmp)
    os.replace(tmp, path)


def _dl_watch(job, stop):
    """While the video downloads, tell the member how much arrived (MB + speed) every 12 s,
    so a big download never looks stuck at 5%."""
    t0, last_mb, last_t = time.time(), 0.0, time.time()
    while not stop.wait(5):
        try:
            got = sum(os.path.getsize(f) for f in os.listdir(".")
                      if f.startswith("src") and os.path.isfile(f))
        except OSError:
            continue
        mb, now = got / 1048576, time.time()
        if mb < 1:
            continue
        speed = max(0.0, (mb - last_mb) / max(1.0, now - last_t))
        last_mb, last_t = mb, now
        try:
            total_mb = DL_TOTAL[0] / 1048576
            pct = min(18, 5 + int(13 * mb / total_mb)) if total_mb else min(18, 5 + int(mb // 60))
            of = f" of {total_mb:,.0f} MB" if total_mb else ""
            update(job, status="downloading", progress=pct,
                   message=f"Getting your video… {mb:,.0f} MB{of}" + (f" ({speed:,.0f} MB/s)" if speed >= 1 else ""))
        except Exception:  # noqa: BLE001 - progress is decoration, never kill the download
            pass


def download(job, kind, url, opts=None):
    import threading
    stop = threading.Event()
    threading.Thread(target=_dl_watch, args=(job, stop), daemon=True).start()
    try:
        return _download(job, kind, url, opts)
    finally:
        stop.set()


def _download(job, kind, url, opts=None):
    src = "src.mp4"
    if kind != "upload" and is_adult(url):
        raise RuntimeError("Adult sites are not allowed.")
    if kind != "upload" and _is_dropbox(url):
        url = resolve_dropbox(url, opts)  # selected picker file, never the folder
    if kind != "upload":
        url = _fix_link(url)
    if kind == "upload":
        # Resume with Range instead of restarting from zero when the site hiccups mid-download.
        total = None
        for attempt in range(6):
            have = os.path.getsize(src) if os.path.exists(src) else 0
            if total and have >= total:
                break
            headers = {"Authorization": "Bearer " + SECRET, "User-Agent": "autoclip-worker"}
            if have:
                headers["Range"] = f"bytes={have}-"
            req = urllib.request.Request(f"{SITE}/bridge/clipper/src/{job}", headers=headers)
            try:
                with site_open(req, timeout=300) as r:
                    cr = r.headers.get("Content-Range") or ""
                    if "/" in cr and cr.rsplit("/", 1)[1].isdigit():
                        total = int(cr.rsplit("/", 1)[1])
                    elif r.headers.get("Content-Length"):
                        total = have + int(r.headers["Content-Length"]) if getattr(r, "status", 200) == 206 else int(r.headers["Content-Length"])
                    mode = "ab" if have and getattr(r, "status", 200) == 206 else "wb"
                    with open(src, mode) as f:
                        while True:
                            b = r.read(8 << 20)
                            if not b:
                                break
                            f.write(b)
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
                if attempt == 5:
                    raise
                print("upload download cut off, resuming:", str(e)[:120])
                time.sleep(5)
                continue
            have = os.path.getsize(src) if os.path.exists(src) else 0
            if not total or have >= total:
                break
            print(f"upload download short ({have}/{total}), resuming")
            time.sleep(3)
    elif _is_dropbox(url):
        # Dropbox file: parallel Range on dl=1, then raw=1 / mirror hosts.
        # NEVER yt-dlp (it reads the share page and fails) and never the folder.
        got = False
        for mirror in _dropbox_mirrors(url):
            try:
                if _try_parallel(mirror, src) or _direct(mirror, src):
                    got = True
                    break
            except Exception as e:  # noqa: BLE001
                print("dropbox mirror failed:", _redact(str(e))[:160])
                for f in os.listdir("."):
                    if f.startswith("src.mp4.part"):
                        os.remove(f)
        if not got:
            raise RuntimeError("Couldn't get that Dropbox video. Make sure sharing is "
                               "'anyone with the link', or download it and upload the file instead.")
    elif _looks_direct(url) and _try_parallel(url, src):
        pass  # Drive/MP4: 8 parallel Range connections, no yt-dlp wait
    else:
        qh = max(1080, QUAL["h"])                       # 2K / 4K clips: get the sharper source when there is one
        want = f"bv*[height<={qh}]+ba/b[height<={qh}]/b"
        if QUAL["zoom"] and qh == 1080:
            # Zoomed crop: 1440p source is sharp enough and far smaller than 2160p (which made
            # "Getting your video" crawl for minutes). 2K/4K output still fetches its full size above.
            want = f"bv*[height<=1440][height>1080][filesize_approx<800M]+ba/" + want
        # 16 fragment connections at once: YouTube throttles a single connection hard.
        base = ["yt-dlp", "--no-playlist", "-f", want, "--merge-output-format", "mp4",
                "--max-filesize", "2G", "--retries", "5", "--fragment-retries", "5",
                "--concurrent-fragments", "32", "--http-chunk-size", "10M", "--socket-timeout", "20"]
        if os.environ.get("YT_COOKIES", "").strip():
            with open("cookies.txt", "w") as f:
                f.write(os.environ["YT_COOKIES"])
            base += ["--cookies", "cookies.txt"]
        tries = [[], ["--extractor-args", "youtube:player_client=tv,web_safari"],
                 ["--extractor-args", "youtube:player_client=mweb,android_vr"], ["--extractor-args", "youtube:player_client=ios"]]
        last = ""
        for extra in tries if "youtu" in url else [[]]:
            try:
                sh(*base, *extra, "-o", src, url, timeout=1200)
                last = ""
                break
            except RuntimeError as e:
                last = str(e)
                print("yt-dlp try failed:", _redact(last.strip().split("\n")[-1])[:200])
                if "took too long" in last:
                    break            # a 20-minute download won't get faster on another client
                for f in os.listdir("."):
                    if f.startswith("src.") and f != "src.mp4":
                        os.remove(f)
        if last and "youtu" not in url:                    # not a site yt-dlp knows: try the file itself, then a real browser
            try:
                if _direct(url, src) or _sniff(url, src):
                    last = ""
            except Exception as e:  # noqa: BLE001
                print("other ways failed:", _redact(str(e))[:200])
        if last:
            if "youtu" in url and ("Sign in" in last or "bot" in last.lower() or "player response" in last):
                raise RuntimeError("YouTube blocked the clip server. Download the video and upload the file instead"
                                   + ("" if os.environ.get("YT_COOKIES") else " (or the owner can add YouTube cookies)") + ".")
            raise RuntimeError("Couldn't get the video from that link. If it needs a login or the owner turned off "
                               "downloads, download it yourself and upload the file instead.")
    return src

def _groq_transcribe(src, lang):
    """Groq's hosted Whisper (large-v3-turbo): an hour of speech in well under a minute, instead of many minutes
    on the server's CPU. The audio goes in 20-minute pieces (Groq takes files up to 25 MB)."""
    import uuid
    key = config().get("groq_key")
    if not key:
        return None
    total = duration(src) or 0
    piece = 1200.0
    starts = [i * piece for i in range(int(max(total, 1) // piece) + 1)]

    def one(t):
        mp3 = f"_groq_{int(t)}.mp3"
        sh("ffmpeg", "-v", "error", "-y", "-ss", str(t), "-t", str(piece), "-i", src, "-vn", "-ac", "1", "-ar", "16000",
           "-b:a", "48k", mp3)
        if not os.path.exists(mp3) or os.path.getsize(mp3) < 2000:
            return t, "", []
        b = "----dv" + uuid.uuid4().hex
        fields = [("model", "whisper-large-v3-turbo"), ("response_format", "verbose_json"),
                  ("timestamp_granularities[]", "word"), ("timestamp_granularities[]", "segment")]
        if lang not in ("", "auto"):
            fields.append(("language", lang))
        body = b"".join(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode() for k, v in fields)
        body += (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.mp3\"\r\n"
                 f"Content-Type: audio/mpeg\r\n\r\n").encode() + open(mp3, "rb").read() + f"\r\n--{b}--\r\n".encode()
        last = None
        for attempt in range(4):                       # Groq says "slow down" sometimes: wait and try again
            try:
                req = urllib.request.Request("https://api.groq.com/openai/v1/audio/transcriptions", data=body, method="POST",
                                             headers={"Authorization": "Bearer " + key, "User-Agent": "devinity-worker",
                                                      "Content-Type": "multipart/form-data; boundary=" + b})
                with urllib.request.urlopen(req, timeout=300) as r:
                    d = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                last = e
                if e.code != 429:
                    raise
                time.sleep(8 * (attempt + 1))
        else:
            raise last
        os.remove(mp3)
        words = d.get("words") or []
        segs_ = []
        for sg in d.get("segments") or []:
            a, e = float(sg["start"]), float(sg["end"])
            ws = [(round(w["start"] + t, 2), round(w["end"] + t, 2), str(w["word"]).strip())
                  for w in words if a - 0.05 <= float(w["start"]) < e + 0.05]
            if str(sg.get("text", "")).strip():
                segs_.append({"s": round(a + t, 2), "e": round(e + t, 2), "t": str(sg["text"]).strip(), "w": ws})
        return t, d.get("language", ""), segs_
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(min(4, len(starts))) as ex:     # all the 20-minute pieces at the same time
        got = sorted(ex.map(one, starts), key=lambda x: x[0])
    out = [sg for _t, _l, ss in got for sg in ss]
    language = next((l for _t, l, _s in got if l), "")
    if not out:
        return None
    names = {"english": "en", "tagalog": "tl", "filipino": "tl", "spanish": "es"}
    return out, names.get(str(language).lower(), str(language)[:5] or "en")


TR_PARTS = {"n": 1}        # helper servers already started for the speech-to-text (they stay to edit clips too)
EARLY = {"n": 0, "at": 0.0, "t": None}   # helpers woken before the download, so ALL servers work from the start


def _main_kind():
    return "gh" if os.environ.get("GITHUB_RUN_ID") else "vps" if os.environ.get("UPLOAD_RESULTS") == "1" else "local"


def _ask_helpers(job, n):
    return int(site("/bridge/clipper/helpers", {"job": job, "n": n, "main": _main_kind()}).get("started") or 0)


def _wake_helpers_early(job, n):
    """Wake the helper servers NOW (before the download): they install tools while this
    server downloads/listens, then take their share of the listening and the clips.
    No server sits idle waiting for the main one to reach the editing stage."""
    if not SHARE or n < 1 or EARLY["t"] is not None:
        return
    EARLY["at"] = time.time()

    def ask():
        try:
            EARLY["n"] = _ask_helpers(job, n)
            print(f"early helpers: {EARLY['n']} other servers joining this video")
        except Exception as e:  # noqa: BLE001
            print("early helpers off:", str(e)[:150])
    import threading
    EARLY["t"] = threading.Thread(target=ask, daemon=True)
    EARLY["t"].start()


def _early_started():
    if EARLY["t"] is not None:
        EARLY["t"].join(90)
    return EARLY["n"]


_WMODEL = {}


def _whisper(src_or_audio, lang, offset=0.0):
    import numpy as np
    if isinstance(src_or_audio, str):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", src_or_audio, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                             capture_output=True, check=True).stdout
        audio = np.frombuffer(raw, dtype=np.float32).copy()
    else:
        audio = src_or_audio
    from faster_whisper import WhisperModel
    if "m" not in _WMODEL:                            # load the model once, not for every piece
        _WMODEL["m"] = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=_threads())
    segs, info = _WMODEL["m"].transcribe(audio, language=None if lang in ("", "auto") else lang, word_timestamps=True, vad_filter=True)
    out = [{"s": round(s.start + offset, 2), "e": round(s.end + offset, 2), "t": s.text.strip(),
            "w": [(round(w.start + offset, 2), round(w.end + offset, 2), w.word.strip()) for w in (s.words or [])]} for s in segs]
    return out, info.language


def _split_transcribe(job, src, lang, total):
    """No Groq: the server's own Whisper is slow on a long video, so other GitHub servers each listen to one piece."""
    want = max(1, min(59, int(total // 120)))     # the site trims this to what GitHub allows
    if want < 2:
        return None
    # The early helpers (woken before the download) are already starting: reuse them,
    # never ask twice (a second ask would hand out colliding part numbers).
    started = _early_started()
    if not started:
        started = _ask_helpers(job, want)
    if started < 1:
        return None
    TR_PARTS["n"], t_ask = started + 1, time.time()
    pieces = want + 1                             # fewer servers than pieces: they share the pieces k, k+of, …
    L = total / pieces
    from concurrent.futures import ThreadPoolExecutor

    def piece(k):
        mp3 = f"_tr_{k:02d}.mp3"
        sh("ffmpeg", "-v", "error", "-y", "-ss", str(k * L), "-t", str(L + 1), "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", mp3)
        part_put(job, f"aud_{k:02d}.mp3", open(mp3, "rb").read())
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(piece, range(1, pieces)))
    part_put(job, "tr_plan.json", json.dumps({"of": started + 1, "pieces": pieces, "piece": L, "lang": lang}).encode())
    update(job, status="transcribing", progress=22, message=f"Listening to the video on {started + 1} servers at once…")
    sh("ffmpeg", "-v", "error", "-y", "-t", str(L + 1), "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", "_tr_00.mp3")
    out, language = _whisper("_tr_00.mp3", lang)
    res = {0: out}
    t0 = time.time()
    while len(res) < pieces and time.time() - t0 < 1200:
        here = parts_here(job)
        for k in range(1, pieces):
            if k in res or (here is not None and f"tr_{k:02d}.json" not in here):
                continue
            d = part_get(job, f"tr_{k:02d}.json")
            if d is not None:
                res[k] = json.loads(d)["segs"]
        left = [k for k in range(1, pieces) if k not in res]
        # don't sit idle while the helpers start, and share the work when there are fewer servers than pieces
        if left and (time.time() - t_ask < 60 or len(left) > started):
            res[left[-1]], _l = _whisper(f"_tr_{left[-1]:02d}.mp3", lang, offset=left[-1] * L)
        update(job, status="transcribing", progress=22 + int(30 * len(res) / pieces),
               message=f"Listening on {started + 1} servers… {len(res)} of {pieces} parts done")
        if len(res) < pieces:
            time.sleep(3)
    for k in range(1, pieces):                      # a helper didn't answer: do that piece here
        if k not in res:
            res[k], _l = _whisper(f"_tr_{k:02d}.mp3", lang, offset=k * L)
    segs = []
    for k in range(pieces):                          # pieces overlap by 1 s: drop the doubles
        for sg in res[k]:
            if not segs or sg["s"] >= segs[-1]["e"] - 0.2:
                segs.append(sg)
    return segs, language


def help_transcribe(job, part, plan):
    k, of = (int(x) for x in part.split("/"))
    pieces = int(plan.get("pieces", of))
    L = float(plan["piece"])
    for p in range(k, pieces, of):
        here = parts_here(job)
        if here is not None and f"tr_{p:02d}.json" in here:      # somebody already did this one
            continue
        data = part_get(job, f"aud_{p:02d}.mp3")
        if data is None:
            continue
        open("_tr_in.mp3", "wb").write(data)
        segs, _l = _whisper("_tr_in.mp3", plan.get("lang", "auto"), offset=p * L)
        part_put(job, f"tr_{p:02d}.json", json.dumps({"segs": segs}).encode())
        print(f"helper {part}: listened to piece {p}")
    if wait_part(job, ("plan.json",), 1200):          # stay to help edit the clips too
        help_clips(job, part, json.loads(part_get(job, "plan.json")))


def transcribe(src, lang, job=None):
    try:
        got = _groq_transcribe(src, lang)
        if got:
            print("transcribed with Groq Whisper")
            return got
    except Exception as e:  # noqa: BLE001
        print("Groq transcription failed, using the server's Whisper:", str(e)[:200])
    total = duration(src) or 0
    if job and SHARE and total > (240 if EARLY["t"] is not None else 600):
        try:
            got = _split_transcribe(job, src, lang, total)
            if got:
                return got
        except Exception as e:  # noqa: BLE001
            print("split listening off:", str(e)[:200])
    # Decode the audio with ffmpeg ourselves (16 kHz mono float) and hand Whisper the samples,
    # so it never needs PyAV to open the file (newer PyAV broke faster-whisper's open()).
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    audio = np.frombuffer(raw, dtype=np.float32).copy()
    from faster_whisper import WhisperModel
    model = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=_threads())
    segs, info = model.transcribe(audio, language=None if lang in ("", "auto") else lang,
                                  word_timestamps=True, vad_filter=True)
    out = []
    for s in segs:
        out.append({"s": round(s.start, 2), "e": round(s.end, 2), "t": s.text.strip(),
                    "w": [(round(w.start, 2), round(w.end, 2), w.word.strip()) for w in (s.words or [])]})
    return out, info.language


def align_to_script(segs, script):
    """Captions use the real script words (Whisper mishears Tagalog: 'rau sa' -> 'raw sa'), keeping Whisper's timing."""
    import difflib
    words = [w for w in re.findall(r"\S+", script or "")]
    if len(words) < 3:
        return segs
    norm = lambda x: re.sub(r"[^\w]", "", x.lower())  # noqa: E731
    heard = [(si, wi, w[2]) for si, sg in enumerate(segs) for wi, w in enumerate(sg["w"])]
    a = [norm(w[2]) for w in heard]
    b = [norm(w) for w in words]
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    new = {}
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal" or (tag == "replace" and (i2 - i1) == (j2 - j1)):
            for k in range(i2 - i1):
                new[i1 + k] = [words[j1 + k]]
        elif tag == "replace" and i2 > i1:
            per = (j2 - j1) / (i2 - i1)
            for k in range(i2 - i1):
                new[i1 + k] = words[j1 + int(k * per): j1 + int((k + 1) * per)] or [words[min(j2 - 1, j1 + int(k * per))]]
        elif tag == "insert" and i1 > 0:
            new.setdefault(i1 - 1, [heard[i1 - 1][2]])
            new[i1 - 1] = new[i1 - 1] + words[j1:j2]
    out = []
    for si, sg in enumerate(segs):
        ws = []
        for wi, (st, en, w) in enumerate(sg["w"]):
            idx = next(k for k, h in enumerate(heard) if h[0] == si and h[1] == wi)
            rep = new.get(idx)
            if rep is None:
                continue                       # Whisper heard something the script doesn't have
            step = (en - st) / len(rep)
            ws += [(round(st + k * step, 2), round(st + (k + 1) * step, 2), x) for k, x in enumerate(rep)]
        out.append(dict(sg, w=ws, t=" ".join(x[2] for x in ws) or sg["t"]))
    return out


def ask_gemini(prompt):
    return _gemini(prompt, True)


def ask_json_media(prompt, media=None):
    """JSON answer; media = [(mime, base64)] the AI should watch/listen to"""
    return _gemini(prompt, True, media)


def ask_text(prompt, images=None):
    """plain text answer (code), long output allowed; images = jpg paths Gemini should look at"""
    return _gemini(prompt, False, images)


def _groq(prompt, as_json):
    key = config().get("groq_key")
    if not key:
        raise RuntimeError("no groq key")
    last = None
    for model in ("openai/gpt-oss-120b", "llama-3.3-70b-versatile"):
        body = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.4,
                "max_tokens": 8000 if as_json else 30000}
        if as_json:
            body["response_format"] = {"type": "json_object"}
        try:
            req = urllib.request.Request("https://api.groq.com/openai/v1/chat/completions", data=json.dumps(body).encode(),
                                         method="POST", headers={"Authorization": "Bearer " + key,
                                                                 "Content-Type": "application/json", "User-Agent": "autoclip-worker"})
            with urllib.request.urlopen(req, timeout=120) as r:
                text = json.loads(r.read())["choices"][0]["message"]["content"]
            if not as_json:
                if len(text) < 200:
                    raise RuntimeError("empty answer")
                return text
            return json.loads(text[text.find("{"): text.rfind("}") + 1])
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"Groq failed: {last}")


_TH_MODEL = []


def _deepseek(prompt, as_json):
    """DeepSeek through TokenHarbor (OpenAI-compatible). The model is the one set on the API keys page, or the
    first DeepSeek model TokenHarbor lists."""
    key = config().get("th_key")
    if not key:
        raise RuntimeError("no TokenHarbor key")
    hdr = {"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "autoclip-worker"}
    model = (config().get("th_model") or "").strip() or (_TH_MODEL[0] if _TH_MODEL else "")
    if not model:
        try:
            with urllib.request.urlopen(urllib.request.Request("https://tokenharbor.ai/v1/models", headers=hdr), timeout=30) as r:
                ids = [m.get("id", "") for m in json.loads(r.read()).get("data", [])]
            ds = [i for i in ids if "deepseek" in i.lower()]
            model = next((i for i in ds if "flash" in i or "chat" in i), ds[0] if ds else "deepseek-v4-flash")
        except Exception:  # noqa: BLE001
            model = "deepseek-v4-flash"
        _TH_MODEL[:] = [model]
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.4,
            "max_tokens": 8000 if as_json else 30000}
    if as_json:
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request("https://tokenharbor.ai/v1/chat/completions", data=json.dumps(body).encode(), method="POST", headers=hdr)
    with urllib.request.urlopen(req, timeout=180) as r:
        text = json.loads(r.read())["choices"][0]["message"]["content"]
    if as_json:
        return json.loads(text[text.find("{"): text.rfind("}") + 1])
    if len(text) < 200:
        raise RuntimeError("empty answer")
    return text


def _sandbase(prompt, as_json):
    """Free DeepSeek V4.1 Flash on SandBase (OpenAI-compatible; 20 a minute, 200 a day)."""
    key = config().get("sb_key")
    if not key:
        raise RuntimeError("no SandBase key")
    body = {"model": "deepseek/deepseek-v4.1-flash:free", "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.4, "max_tokens": 8000 if as_json else 30000}
    if as_json:
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request("https://api.sandbase.ai/v1/chat/completions", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "autoclip-worker"})
    with urllib.request.urlopen(req, timeout=180) as r:
        text = json.loads(r.read())["choices"][0]["message"]["content"]
    if as_json:
        return json.loads(text[text.find("{"): text.rfind("}") + 1])
    if len(text) < 200:
        raise RuntimeError("empty answer")
    return text


AI_PICK = {"v": "auto"}      # the member's choice for this video: auto | gemini | groq | deepseek


def _gemini(prompt, as_json, images=None):
    """The member's chosen AI writes the script, prompts and picks the moments (others are the backup).
    Auto: Gemini, Groq and DeepSeek work at the same time on short questions and the first good answer wins.
    Long ones (the animation code) and ones with pictures stay on Gemini."""
    fns = {"gemini": lambda: _gemini_only(prompt, as_json), "groq": lambda: _groq(prompt, as_json),
           "deepseek": lambda: _deepseek(prompt, as_json), "sandbase": lambda: _sandbase(prompt, as_json)}
    have = {"gemini": bool(config().get("gemini_key")), "groq": bool(config().get("groq_key")),
            "deepseek": bool(config().get("th_key")), "sandbase": bool(config().get("sb_key"))}
    pick = AI_PICK["v"]
    if images:
        return _gemini_only(prompt, as_json, images)
    use = [n for n in ("gemini", "groq", "deepseek", "sandbase") if have[n] and (n != "groq" or len(prompt) <= 60000)]
    if not use:
        return _gemini_only(prompt, as_json, images)
    if len(use) == 1:
        res = fns[use[0]]()
        print(f"AI answer from {use[0]} (the only AI with a key)")
        return res
    # Every AI with a key works at the same time, so one slow or busy AI never holds the video up.
    # The member's chosen AI still wins if it answers within 30 s of the first answer.
    import queue
    import threading
    q = queue.Queue()

    def go(name, fn):
        try:
            q.put((name, fn(), None))
        except Exception as e:  # noqa: BLE001
            q.put((name, None, e))
    for n in use:
        threading.Thread(target=go, args=(n, fns[n]), daemon=True).start()
    errs, first, left, chosen = [], None, len(use), pick if pick in use else None
    deadline = None
    while left:
        try:
            name, res, err = q.get(timeout=None if deadline is None else max(0.1, deadline - time.time()))
        except queue.Empty:
            break                                        # the chosen AI is too slow: use the first good answer
        left -= 1
        if err is not None:
            errs.append(f"{name}: {str(err)[:150]}")
            if name == chosen and first is not None:
                break
            continue
        if chosen is None or name == chosen:
            print(f"AI answer from {name}" + (" (member's choice)" if name == chosen else " (fastest)"))
            return res
        if first is None:
            first, deadline = (name, res), time.time() + 30
    if first is not None:
        print(f"AI answer from {first[0]} (fastest; {chosen} was slower)")
        return first[1]
    raise RuntimeError("; ".join(errs))


_NO_THINK = set()


def _gemini_only(prompt, as_json, images=None):
    key = config().get("gemini_key")
    if not key:
        raise RuntimeError("no gemini key")
    gen = {"temperature": 0.4, "responseMimeType": "application/json"} if as_json else {"temperature": 0.5, "maxOutputTokens": 60000}
    parts = [{"text": prompt}]
    for im in images or []:
        import base64
        if isinstance(im, tuple):                      # (mime, base64 data), e.g. a small reference video
            parts.append({"inline_data": {"mime_type": im[0], "data": im[1]}})
            continue
        with open(im, "rb") as f:
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(f.read()).decode()}})
    models = [config().get("model")] + MODELS
    last = None
    end = time.time() + (240 if as_json else 600)     # never sit on one answer for ages: give up and use the fallback
    for m in [x for i, x in enumerate(models) if x and x not in models[:i]]:
        if time.time() > end:
            break
        for attempt in range(3):
            if time.time() > end:
                break
            # Speed: ask the model to think briefly (much faster answers). A model that doesn't know the setting
            # answers 400 once; after that it's asked without it.
            g = dict(gen)
            if m not in _NO_THINK:
                g["thinkingConfig"] = {"thinkingLevel": "low"}
            body = json.dumps({"contents": [{"role": "user", "parts": parts}], "generationConfig": g}).encode()
            try:
                req = urllib.request.Request(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent", data=body,
                    method="POST", headers={"x-goog-api-key": key, "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=max(20, min(180 if as_json else 420, end - time.time()))) as r:
                    data = json.loads(r.read())
                text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"] if not p.get("thought"))
                if not as_json:
                    if len(text) < 200:
                        raise RuntimeError("empty answer")
                    return text
                return json.loads(text[text.find("{"): text.rfind("}") + 1])
            except urllib.error.HTTPError as e:
                last = e
                if e.code == 400 and m not in _NO_THINK:
                    _NO_THINK.add(m)                   # this model doesn't take the setting: ask again without it
                    continue
                if e.code in (500, 502, 503, 504, 429):
                    time.sleep(5 + attempt * 10)
                    continue
                break
            except Exception as e:  # noqa: BLE001
                last = e
                break
    raise RuntimeError(f"Gemini failed: {last}")


def used_moments(opts):
    """Moments of this video the member already has: [(start, end, title)]."""
    out = []
    for x in opts.get("avoid") or []:
        try:
            out.append((float(x[0]), float(x[1]), str(x[2])))
        except (TypeError, ValueError, IndexError):
            continue
    return sorted(out)


def pick(segs, total, opts):
    n = max(1, min(30, int(opts.get("count") or 5)))
    used = used_moments(opts)
    if used:                                    # the AI never even sees what is already a clip
        segs = [s for s in segs if not any(s["s"] < e - 0.3 and s["e"] > a + 0.3 for a, e, _t in used)]
        if not segs:
            raise RuntimeError("You already have clips of every part of this video. Use another video.")
    again = ("ALREADY MADE from this same video. These times are taken (they are missing from the transcript) and must not be used. "
             "Also do not tell the same joke, fact or story again. A clip must not run across a taken time:\n"
             + "\n".join(f"- {a:.0f}-{e:.0f} s: {t}" for a, e, t in used[-120:])) if used else ""
    lo, hi = int(opts.get("min_len") or 20), int(opts.get("max_len") or 60)
    lines = "\n".join(f"[{s['s']:.1f}-{s['e']:.1f}] {s['t']}" for s in segs)[:180000]
    prompt = f"""You are a viral short-form video editor (like Opus Clip). Below is a timestamped transcript of a
{total:.0f}-second video. Choose the {n + 3 if used else n} best moments to post as separate TikTok / YouTube Shorts / Reels.
Each clip must be {lo}-{hi} seconds, start at the beginning of a sentence with a strong hook, end on a complete
thought, and make sense on its own. Clips must not overlap. Rank by how likely they are to go viral.
{('Extra instructions from the member (follow them): ' + opts['notes']) if opts.get('notes') else ''}
{again}
{{STYLE_RULES}}
Return ONLY JSON: {{"clips": [{{"start": seconds, "end": seconds, "title": "short catchy title",
"hook": "the first line that grabs attention", "score": 0-100, "reason": "why it works",
"description": "a ready-to-post caption, 1-3 short sentences, with a call to action",
"hashtags": ["5-8 relevant hashtags without spaces, each starting with #"]{{EXTRA_KEYS}}}}]}}
Titles must be short, curiosity-driven and clickable (like the best Opus Clip titles), no clickbait lies.
Write titles and descriptions in the same language as the transcript.

TRANSCRIPT:
{lines}"""
    style = opts.get("style", "normal")
    rules = {"whop": "This is for Whop / Content Rewards clipping: strong hook in the first 2 seconds, one clear moment per clip, "
                     "keep the speaker's words intact.",
             "meme": "This is a YouTube-automation MEME edit: pick the funniest, most chaotic or awkward moments and mark the "
                     "exact punchline seconds for sound effects and zooms."}.get(style, "")
    extra = (',\n"hook_text": "3-7 word hook shown on screen, ALL CAPS",'
             '\n"beats": [{"t": absolute seconds of a punchline or reaction, "emoji": "one emoji like 😂 💀 😳 🔥", '
             '"sfx": "boom|laugh|bruh|whoosh|ding|airhorn|wrong|wow"}] (2-5 beats)') if style != "normal" else ""
    prompt = prompt.replace("{STYLE_RULES}", rules).replace("{EXTRA_KEYS}", extra)
    try:
        clips = ask_gemini(prompt).get("clips", [])
    except Exception as e:  # noqa: BLE001
        print("AI pick failed, trying a shorter transcript:", str(e)[:200])
        clips = []
    if not clips:          # long video or Gemini busy: a shorter transcript (10 s blocks) that every AI can take
        short, blk, cur = [], None, []
        for sg in segs:
            if blk is None:
                blk = sg["s"]
            cur.append(sg["t"])
            if sg["e"] - blk >= 10:
                short.append(f"[{blk:.0f}-{sg['e']:.0f}] {' '.join(cur)}")
                blk, cur = None, []
        if cur:
            short.append(f"[{blk:.0f}-{segs[-1]['e']:.0f}] {' '.join(cur)}")
        txt = "\n".join(short)
        if len(txt) > 50000:                      # keep every part of the video, a bit less of each
            step = len(txt) / 50000
            keep = [ln for i, ln in enumerate(short) if int(i / step) != int((i - 1) / step) or step < 1]
            txt = "\n".join(keep)[:50000]
        p2 = prompt.split("TRANSCRIPT:")[0] + "TRANSCRIPT:\n" + txt
        for fn in (lambda q: _groq(q, True), ask_gemini):
            try:
                clips = fn(p2).get("clips", [])
                if clips:
                    break
            except Exception as e:  # noqa: BLE001
                print("AI pick (short) failed:", str(e)[:200])
    good = []
    for c in clips:
        try:
            a, b = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError):
            continue
        a, b = max(0.0, a), min(total, b)
        for ua, ub, _t in used:                  # it only touches a clip that exists: take off that edge
            if ua <= a < ub <= a + 3:
                a = ub
            if ua >= b - 3 and ua < b <= ub:
                b = ua
        if any(a < ub - 0.05 and b > ua + 0.05 for ua, ub, _t in used):
            continue
        if b - a < (max(5, lo * 0.6) if used else 5) or any(not (b <= g["start"] or a >= g["end"]) for g in good):
            continue
        if b - a > hi + 15:
            b = a + hi
        good.append({"start": a, "end": b, "title": str(c.get("title") or "Clip")[:90],
                     "hook": str(c.get("hook") or "")[:200], "score": int(c.get("score") or 0),
                     "reason": str(c.get("reason") or "")[:300],
                     "description": str(c.get("description") or "")[:600],
                     "hashtags": [("#" + str(h).lstrip("#").replace(" ", ""))[:40] for h in (c.get("hashtags") or [])][:10],
                     "hook_text": str(c.get("hook_text") or "")[:80],
                     "beats": [bt for bt in (c.get("beats") or []) if isinstance(bt, dict) and str(bt.get("t", "")).replace(".", "", 1).isdigit()][:6]})
    if not good:          # no AI (or only taken moments): the most talkative windows
        win = (lo + hi) / 2
        cands = []
        t = 0.0
        while t + win <= total or (t == 0 and total > 5):
            words = sum(len(s["w"]) for s in segs if s["s"] >= t and s["e"] <= t + win)
            cands.append((words, t))
            t += win / 2
        for words, t in sorted(cands, reverse=True):
            if len(good) >= n:
                break
            a, b = t, min(total, t + win)
            if words and all(b <= g["start"] or a >= g["end"] for g in good) and not any(a < ub and b > ua for ua, ub, _t in used):
                # start and end on whole sentences, and name the clip after what is said in it
                inside = [sg for sg in segs if sg["e"] > a and sg["s"] < b]
                if inside:
                    a, b = max(0.0, inside[0]["s"]), min(total, inside[-1]["e"])
                words = " ".join(sg["t"] for sg in inside).split()
                good.append({"start": a, "end": b, "title": (" ".join(words[:8]) + "…") if words else f"Clip {len(good) + 1}",
                             "hook": " ".join(words[:14]), "score": 0, "reason": "",
                             "description": " ".join(words[:30]) + ("…" if len(words) > 30 else ""), "hashtags": ["#shorts", "#viral", "#fyp"]})
    good.sort(key=lambda c: -c["score"])
    return good[:n]


def ass_time(t):
    t = max(0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def make_ass(segs, a, b, w, h, style):
    color = {"yellow": "&H0000FFFF", "white": "&H00FFFFFF", "green": "&H0000FF66"}.get(style, "&H0000FFFF")
    size = int(h * 0.048)
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}", "", "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
             "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
             f"Style: Cap,DejaVu Sans,{size},{color},&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,{max(3, size // 12)},2,2,40,40,{int(h * 0.22)},1",
             "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    words = [x for s in segs for x in s["w"] if x[0] >= a - 0.05 and x[1] <= b + 0.05]
    for i in range(0, len(words), 3):
        grp = words[i:i + 3]
        txt = " ".join(x[2] for x in grp).upper().replace("{", "").replace("}", "")
        lines.append(f"Dialogue: 0,{ass_time(grp[0][0] - a)},{ass_time(grp[-1][1] - a)},Cap,,0,0,0,,{txt}")
    return "\n".join(lines) + "\n"


def _captions(segs, a, b, w, h, opts):
    """Opus-style captions: 'highlight' = word-by-word with the spoken word coloured, 'bold' = big pop words,
    'clean' = white with shadow (story reels), 'simple' = the old 3-word lines."""
    import random as _r
    import re as _re
    import styles
    preset = opts.get("caption_preset", "highlight")
    words = [x for s in segs for x in s["w"]]
    color = {"yellow": "&H0000FFFF", "green": "&H0000FF66", "white": "&H00FFFFFF"}.get(opts.get("caption_style", "yellow"), "&H0000FFFF")
    if preset == "clean":
        return styles.reel_ass(words, a, b, w, h)
    if preset in ("highlight", "bold"):          # (made for 1080x1920: size and height follow the shape of this video)
        rng = _r.Random(int(a * 1000))
        txt = styles.caption_ass(words, a, b, rng)
        txt = txt.replace(f"PlayResX: {styles.W}", f"PlayResX: {w}").replace(f"PlayResY: {styles.H}", f"PlayResY: {h}")
        if (w, h) != (styles.W, styles.H):
            k = min(1.0, max(0.62, h / 1500))

            def shape(m):
                f = m.group(0).split(",")
                f[2], f[-2] = str(int(int(f[2]) * k)), str(int(int(f[-2]) * h / styles.H * (0.55 if w >= h else 0.85)))
                return ",".join(f)
            txt = _re.sub(r"^Style: Cap,.*$", shape, txt, flags=_re.M)
        if preset == "bold":
            txt = txt.replace(",Cap,,0,0,0,,", ",Cap,,0,0,0,,{\\fscx125\\fscy125}")
        return _re.sub(r"\\c&H[0-9A-F]{8}&", lambda _m: "\\c" + color + "&", txt)
    return make_ass(segs, a, b, w, h, opts.get("caption_style", "yellow"))


RATIOS = {"9:16": (1080, 1920), "2:3": (1080, 1620), "3:4": (1080, 1440), "4:5": (1080, 1350), "1:1": (1080, 1080),
          "5:4": (1350, 1080), "4:3": (1440, 1080), "16:9": (1920, 1080), "21:9": (1920, 822)}


def canvas(opts, sw, sh_):
    """Layout size (at 1080p) for the chosen ratio. original = the shape of the member's own video."""
    r = opts.get("aspect") or ("9:16" if opts.get("crop", True) else "original")
    if r in RATIOS:
        return RATIOS[r]
    k = min(1080 / min(sw, sh_), 1920 / max(sw, sh_))
    return max(2, round(sw * k / 2) * 2), max(2, round(sh_ * k / 2) * 2)


def cut(src, clip, i, segs, opts, sw, sh_):
    a, b = clip["start"], clip["end"]
    # w, h: the caption layout size (1080p); W, H: the real output size (1080p, 2K or 4K). libass scales the captions up.
    w, h = canvas(opts, sw, sh_)
    W, H = qdim(w), qdim(h)
    have, want = sw / sh_, w / h
    wide, other = have > want * 1.02, abs(have / want - 1) > 0.02
    face = wide and bool(opts.get("reframe"))
    if other and opts.get("fit") and not face:
        # Fit: the whole picture stays (nothing cut off), on a soft blurred copy of itself that fills the rest.
        # The blur is made at quarter size, so it stays quick even at 4K.
        qw, qh = max(2, W // 4 // 2 * 2), max(2, H // 4 // 2 * 2)
        vf = (f"split[a][b];[a]scale={qw}:{qh}:force_original_aspect_ratio=increase,crop={qw}:{qh},boxblur=12:2,"
              f"scale={W}:{H}:flags=bilinear,eq=brightness=-0.08[bg];"
              f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")
    elif wide and other:
        vf = f"crop=ih*{w}/{h}:ih,scale={W}:{H}:flags=lanczos,setsar=1"
    elif other:                                  # taller than the chosen shape: cut the top and the bottom
        vf = f"crop=iw:iw*{h}/{w},scale={W}:{H}:flags=lanczos,setsar=1"
    else:
        vf = f"scale={W}:{H}:flags=lanczos,setsar=1"
    vf += "," + ENHANCE + ",fps=60"                              # every clip is locked to 60 fps
    track_face = face

    def enc(filters, out):
        if track_face:                       # AI reframe: the window follows the speaker's face
            try:
                import reframe
                tag = f"scale={W}:{H}:flags=lanczos"
                extra = filters.split(tag, 1)[1].lstrip(",") if tag in filters else ""
                reframe.render(src, a, b, W, H, extra, os.path.join(OUT, out), fps_out=60)
                return
            except Exception as e:  # noqa: BLE001
                print("reframe failed, using center crop:", str(e)[-300:])
        sh("ffmpeg", "-y", "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", src, "-vf", filters, *hq(), "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", os.path.join(OUT, out))
    name, raw = f"clip_{i:02d}.mp4", ""
    if opts.get("captions", True):
        with open(f"c{i}.ass", "w", encoding="utf-8") as f:
            f.write(_captions(segs, a, b, w, h, opts))
        raw = f"clip_{i:02d}_raw.mp4"          # same clip without captions, for members who add their own
        if track_face:
            enc(vf + f",subtitles=c{i}.ass", name)
            enc(vf, raw)
        else:                                  # both versions in one go: read, resize and clean the picture only once
            v = [*hq(), "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart"]
            sh("ffmpeg", "-y", "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", src,
               "-filter_complex", f"[0:v:0]{vf},split=2[vcap][vraw];[vcap]subtitles=c{i}.ass[vout]",
               "-map", "[vout]", "-map", "0:a:0?", *v, os.path.join(OUT, name),
               "-map", "[vraw]", "-map", "0:a:0?", *v, os.path.join(OUT, raw))
    else:
        enc(vf, name)
    return name, raw


def edit_clip(job, src, c, i, segs, opts, sw, sh_):
    """One clip: plain cut, or the chosen style in 1-5 versions."""
    style = opts.get("style", "normal")
    versions = max(1, min(5, int(opts.get("versions") or 1)))
    c = dict(c)
    if style == "normal":
        c["file"], c["raw"] = cut(src, c, i, segs, opts, sw, sh_)
    else:
        import styles
        c["versions"] = []
        for v in range(1, versions + 1):
            name = f"clip_{i:02d}_v{v}.mp4"
            try:
                styles.render(src, c, segs, opts, sw, sh_, os.path.join(OUT, name), v, seed=hash((job, i, v)) & 0xFFFFFFF)
                upscale(os.path.join(OUT, name))          # 2K / 4K when chosen
                c["versions"].append(name)
            except Exception as e:  # noqa: BLE001
                print(f"version {v} of clip {i} failed:", str(e)[-400:])
        if not c["versions"]:
            c["file"], c["raw"] = cut(src, c, i, segs, opts, sw, sh_)   # styled edit failed: plain clip instead
        else:
            c["file"], c["raw"] = c["versions"][0], ""
    c["dur"] = round(c["end"] - c["start"], 1)
    return c


def styles_reel_ass():
    import styles
    return styles.reel_ass


RENDERERS = {"ai": "AI pictures drawn in the skill's own art style (any look: anime, realistic, painted, comic, etc.)",
             "stick-figure": "2D stick figures / simple cartoon people in a drawn world",
             "zach-d-films": "3D cartoon 'what if' scenes", "kurzgesagt": "flat vector space / science style",
             "minimalistic-graphics": "minimal black-and-white line art", "dan-koe": "line-art tree / self-improvement",
             "graph": "charts and numbers", "map-route": "3D maps and routes", "breakdown": "3D exploded product with labels",
             "vox": "paper map / news explainer", "low-poly": "low-poly PS1 3D", "minecraft": "Minecraft blocks",
             "roblox": "Roblox", "sims": "The Sims", "ps2": "PS2 game look", "mix": "a mix of styles per scene"}


def pick_renderer(skill):
    """Dedicated mode: choose the renderer that makes the skill's look. Unknown look -> AI pictures in that style."""
    if len((skill or "").strip()) < 20:
        return "mix"
    try:
        ans = ask_gemini("A member's video skill (their style rules) is below. Which ONE renderer makes videos that look the "
                         "way this skill describes? The owner wants the most beautiful result: choose \"ai\" (AI pictures drawn "
                         "by Gemini in the skill's own art style) for any illustrated, cartoon, 2D, 3D, anime, painted or "
                         "story look. Choose a code renderer ONLY when the skill clearly asks for it by name (stick figures, "
                         "charts/graphs, maps, Minecraft, Roblox, low-poly...).\nRenderers:\n" + "\n".join(f"- {k}: {v}" for k, v in RENDERERS.items())
                         + '\nAnswer JSON: {"renderer": "<key>", "why": "short"}\n\nSKILL:\n' + skill[:8000])
        r = str(ans.get("renderer", "")).strip()
        return r if r in RENDERERS else "ai"
    except Exception as e:  # noqa: BLE001
        print("renderer pick failed:", e)
        return "ai"


def run(job):
    try:
        AI_PICK["v"] = str((load(job)[2] or {}).get("ai", "auto"))
    except Exception:  # noqa: BLE001
        AI_PICK["v"] = "auto"
    os.makedirs(OUT, exist_ok=True)
    kind, url, opts = load(job)
    qset(opts)
    RACE["on"] = bool(opts.get("race"))
    if opts.get("style") == "skillvideo":
        import skillvideo
        import animskills
        anim = opts.get("anim", "ai")
        if opts.get("voice") == "kokoro":
            update(job, status="downloading", progress=5, message="Making the free AI voice…")
            animskills.setup(kokoro=True)
            src = animskills.kokoro_voice(opts.get("script", ""), os.path.abspath("vo.wav"), opts.get("kvoice", "am_michael"))
        else:
            update(job, status="downloading", progress=5, message="Getting your voice-over…")
            src = download(job, kind, url, opts)
        total = duration(src)
        cap = max(15, min(skillvideo.MAX_SECONDS, int(opts.get("max_seconds") or skillvideo.MAX_SECONDS)))
        if total > cap + 0.5:      # trim to the chosen length with a short fade out
            cut_to = os.path.abspath("vo_cut.wav")
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-t", str(cap), "-af", f"afade=t=out:st={cap - 1.2}:d=1.2",
                            cut_to], check=True)
            src, total = cut_to, float(cap)
            update(job, status="transcribing", progress=12, message=f"Voice-over trimmed to {cap // 60}:{cap % 60:02d}…")
        update(job, status="transcribing", progress=15, message="Listening to your voice-over…")
        segs, lang = transcribe(src, opts.get("lang", "auto"))
        known = opts.get("script_text") or (opts.get("script") if opts.get("voice") == "kokoro" else "")
        if known:
            try:
                segs = align_to_script(segs, known)
            except Exception as e:  # noqa: BLE001
                print("caption alignment skipped:", e)
        update(job, status="picking", progress=30, message="Planning the scenes from your skill…")
        os.makedirs(OUT, exist_ok=True)
        if opts.get("pic_provider") == "monid" and anim != "blocky":  # the member pays for pictures with their own Monid key
            anim = opts["anim"] = "ai"
            update(job, status="picking", progress=31, message="Drawing the pictures with your Monid key…")
        elif opts.get("pic_provider") == "pollinations" and anim != "blocky":
            anim = opts["anim"] = "ai"
            update(job, status="picking", progress=31, message="Drawing the pictures with Pollinations (no watermark)…")
        if anim == "skill":                     # Dedicated: the skill decides the look
            anim = pick_renderer(opts.get("skill", ""))
            opts["anim"] = anim
            update(job, status="picking", progress=31, message=f"Your skill's look → {RENDERERS.get(anim, anim)}…")
        done = None
        if anim != "ai":
            try:
                done = animskills.build(job, os.path.abspath(src), opts, segs, total, ask_gemini, ask_text, update,
                                        os.path.abspath(OUT), styles_reel_ass())
            except Exception as e:  # noqa: BLE001
                print("code animation failed, using AI pictures:", str(e)[-800:])
                update(job, status="picking", progress=35, message="Animation failed, drawing AI pictures instead…")
        if done is None and anim == "ai":
            try:
                pcfg = dict(config(), pic_first=opts.get("pic_provider", ""))
                done = skillvideo.build(job, src, opts, segs, total, ask_gemini, pcfg, update, OUT)
            except skillvideo.PicturesDown:
                print("AI pictures unavailable, animating in code instead")
                note = (" (" + skillvideo.MONID_NOTE[0][:140] + ")") if skillvideo.MONID_NOTE else ""
                update(job, status="picking", progress=35, message="AI pictures are busy" + note + ", animating your video instead…")
                opts["anim"] = "stick-figure"
                try:
                    done = animskills.build(job, os.path.abspath(src), opts, segs, total, ask_gemini, ask_text, update,
                                            os.path.abspath(OUT), styles_reel_ass())
                except Exception as e:  # noqa: BLE001
                    print("code animation failed too:", str(e)[-800:])
        if done is None and opts.get("anim") != "stick-figure":
            update(job, status="picking", progress=36, message="Trying a simpler animation…")
            opts["anim"] = "stick-figure"
            try:
                done = animskills.build(job, os.path.abspath(src), opts, segs, total, ask_gemini, ask_text, update,
                                        os.path.abspath(OUT), styles_reel_ass())
            except Exception as e:  # noqa: BLE001
                print("stick-figure failed:", str(e)[-800:])
        if done is None:   # never plain colour cards with words: fail cleanly so the member gets credits back
            raise RuntimeError("The pictures and the animation could not be made right now. Your credits are back; try again in a few minutes.")
        save_result(job, status="uploading", progress=97, message="Saving your video…", clips=done, source_seconds=int(total), language=lang)
        return
    if opts.get("style") == "explainer":
        import explainer
        update(job, status="downloading", progress=5, message="Getting your voice-over…")
        src = download(job, kind, url, opts)
        total = duration(src)
        if total < 3:
            raise RuntimeError("That voice-over is too short.")
        if total > 180.5:
            cut_to = os.path.abspath("vo_cut.wav")
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-t", "180", "-af", "afade=t=out:st=178.8:d=1.2", cut_to], check=True)
            src, total = cut_to, 180.0
        update(job, status="transcribing", progress=12, message="Listening to the voice…")
        segs, lang = transcribe(src, opts.get("lang", "auto"))
        if opts.get("script_text"):
            try:
                segs = align_to_script(segs, opts["script_text"])
            except Exception as e:  # noqa: BLE001
                print("caption alignment skipped:", e)
        if not segs:
            raise RuntimeError("No speech was found in that voice-over.")
        done = explainer.build(job, os.path.abspath(src), opts, segs, total, ask_gemini, update, os.path.abspath(OUT))
        save_result(job, status="uploading", progress=97, message="Saving your video…", clips=done, source_seconds=int(total), language=lang)
        return
    if opts.get("style") == "megaeditzz":
        import megaeditzz
        update(job, status="downloading", progress=5, message="Getting your clip…")
        src = download(job, kind, url, opts)
        ref = None
        if opts.get("has_ref"):
            update(job, status="downloading", progress=10, message="Getting your reference video…")
            try:
                req = urllib.request.Request(f"{SITE}/bridge/clipper/src/{job}_ref",
                                             headers={"Authorization": "Bearer " + SECRET, "User-Agent": "autoclip-worker"})
                with urllib.request.urlopen(req, timeout=900) as r, open("ref.mp4", "wb") as f:
                    while True:
                        b = r.read(8 << 20)
                        if not b:
                            break
                        f.write(b)
                ref = os.path.abspath("ref.mp4")
            except Exception as e:  # noqa: BLE001
                print("reference download failed:", e)
                update(job, status="downloading", progress=12, message="Couldn't get the reference video, using your notes only…")
        done = megaeditzz.build(job, os.path.abspath(src), ref, opts, ask_json_media, update, os.path.abspath(OUT))
        save_result(job, status="uploading", progress=97, message="Saving your video…", clips=done,
               source_seconds=int(duration(src)), language="")
        return
    n_ask = max(1, min(30, int(opts.get("count") or 5)))
    _wake_helpers_early(job, min(59, n_ask - 1))   # all servers at once: helpers start while we download
    update(job, status="downloading", progress=5,
           message="Getting your video… (other servers are joining to help)" if SHARE and n_ask >= 2 else "Getting your video…")
    src = download(job, kind, url, opts)
    total = duration(src)
    if total < 10:
        raise RuntimeError("That video is too short.")
    if total > 3 * 3600:
        raise RuntimeError("That video is longer than 3 hours.")
    sw, sh_ = size_of(src)
    update(job, status="transcribing", progress=20, message="Listening to the video (speech to text)…")
    segs, lang = transcribe(src, opts.get("lang", "auto"), job)
    update(job, status="picking", progress=55, message="AI is choosing the best moments…")
    clips = pick(segs, total, opts)
    if not clips:
        raise RuntimeError("No good moments were found in that video.")
    done = []
    style = opts.get("style", "normal")
    versions = max(1, min(5, int(opts.get("versions") or 1)))
    if style != "normal":
        import styles
        styles.library(site, fetch)
    nd = [0]

    def edit(i, c):
        c = edit_clip(job, src, c, i, segs, opts, sw, sh_)
        nd[0] += 1
        update(job, status="cutting", progress=60 + int(35 * nd[0] / len(clips)),
               message=f"Edited {nd[0]} of {len(clips)} clips" + (f" ({versions} versions each)" if style != "normal" else "") + "…")
        return i, c
    items = list(enumerate(clips, 1))
    parts, ready_at = 1, 0.0
    if SHARE and len(clips) >= 2:     # even 2 clips split: every server makes one at the same time
        try:
            part_put(job, "plan.json", json.dumps({"clips": clips, "segs": segs, "sw": sw, "sh": sh_, "pieces": True}).encode())
            if TR_PARTS["n"] > 1:                           # the listening helpers are already waiting
                parts = TR_PARTS["n"]
            elif _early_started():                          # woken before the download: ready by now
                parts, ready_at = 1 + EARLY["n"], EARLY["at"] + 75
            else:
                ready_at = time.time() + 75
                parts = 1 + _ask_helpers(job, min(59, len(clips) - 1))
        except Exception as e:  # noqa: BLE001
            print("clip split off:", str(e)[:200])
    update(job, status="cutting", progress=60, message=f"Editing {len(clips)} clips" +
           (f" on {parts} servers at once…" if parts > 1 else " at the same time…"))
    from concurrent.futures import ThreadPoolExecutor
    cores = os.cpu_count() or 1
    try:
        from animskills import _cpus as _share         # alone: every CPU; with other videos: an even share
        mine = _share()
    except Exception:  # noqa: BLE001
        mine = cores
    par = max(1, min(3, cores // 2 + 1)) if os.environ.get("GITHUB_RUN_ID") else max(1, mine)
    own = [x for x in items if (x[0] - 1) % parts == 0]
    theirs = [x for x in items if (x[0] - 1) % parts]
    if parts > 1:
        # While the helpers are still starting (about 75 s) this server doesn't wait: its free CPUs make some of their clips.
        spare = max(0, par - len(own))
        if spare and ready_at - time.time() > 20:
            grab = theirs[-spare:]
            theirs = theirs[:-spare] if spare < len(theirs) else []
            for i, _c in grab:
                part_put(job, f"skip_{i:02d}.json", b"{}")
            own += grab

        def send_piece(ic):                          # each helper gets only the seconds it needs, not the whole video
            i, c = ic
            pc = f"send_{i:02d}.mkv"
            try:
                cut_piece(src, c["start"], c["end"], pc)
                if not 1000 < os.path.getsize(pc) < 380 << 20:
                    raise RuntimeError("piece size")
                part_put_file(job, f"src_{i:02d}.mkv", pc)
            except Exception as e:  # noqa: BLE001
                print(f"piece {i} not sent:", str(e)[-150:])
                try:
                    part_put(job, f"nosrc_{i:02d}.json", b"{}")
                except Exception:  # noqa: BLE001
                    pass
            finally:
                if os.path.exists(pc):
                    os.remove(pc)
        sender = ThreadPoolExecutor(6)   # pieces fly to helpers 6 at a time
        for x in theirs:
            sender.submit(send_piece, x)
        sender.shutdown(wait=False)
    with ThreadPoolExecutor(par) as ex:
        res = dict(ex.map(lambda ic: edit(*ic), own))
    t0 = time.time()
    want = [x for x in items if x[0] not in res]
    while want and time.time() - t0 < 600:          # the helpers' clips
        here = parts_here(job)
        for i, c in list(want):
            if here is not None and f"res_{i:02d}.json" not in here:
                continue
            got = part_get(job, f"res_{i:02d}.json")
            if got is None:
                continue
            c2 = json.loads(got)
            try:
                for fn in _clip_files(c2):
                    if not part_get_file(job, fn, os.path.join(OUT, fn)):
                        raise RuntimeError("missing " + fn)
                res[i] = c2
                nd[0] += 1
                want.remove((i, c))
                update(job, status="cutting", progress=60 + int(35 * nd[0] / len(clips)),
                       message=f"Edited {nd[0]} of {len(clips)} clips on {parts} servers…")
            except Exception as e:  # noqa: BLE001
                print("helper clip fetch:", e)
        if want:
            time.sleep(2)
    if want:                                          # anything the helpers didn't send: do it here
        with ThreadPoolExecutor(par) as ex:
            res.update(dict(ex.map(lambda ic: edit(*ic), want)))
    done = [res[i] for i, _ in items]
    save_result(job, status="uploading", progress=97, message="Saving your clips…", clips=done,
           source_seconds=int(total), language=lang)


def _race_on(job):
    try:
        return bool(load(job)[2].get("race"))
    except BaseException:  # noqa: BLE001
        return False


def _owner(job):
    with db() as c, c.cursor() as cur:
        cur.execute("SELECT run_id, status FROM clip_jobs WHERE id = %s", [job])
        return cur.fetchone() or ("", "")


TAIL_FILE = "worker_tail.txt"


class _Tee:
    """Keeps the last lines this server printed, so the website can show members what went wrong."""
    def __init__(self, s):
        self.s = s
    def write(self, x):
        self.s.write(x)
        try:
            with open(TAIL_FILE, "a", encoding="utf-8") as f:
                f.write(x)
        except OSError:
            pass
        return len(x)
    def flush(self):
        self.s.flush()
    def __getattr__(self, k):
        return getattr(self.s, k)


def tail_lines(n=12):
    """Last useful lines (no progress spam), safe to show: no IPs, keys or links."""
    import re
    try:
        lines = open(TAIL_FILE, encoding="utf-8", errors="replace").read().splitlines()[-400:]
    except OSError:
        return []
    out = []
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith(("status:", "[W:onnx", "Traceback")) or "onnxruntime" in ln:
            continue
        ln = re.sub(r"https?://\S+", "[link]", ln)
        ln = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "[hidden]", ln)
        ln = re.sub(r"[A-Za-z0-9_\-]{28,}", "[hidden]", ln)
        out.append(ln[:220])
    return out[-n:]


def part_put(job, name, data: bytes):
    req = urllib.request.Request(f"{SITE}/bridge/clipper/part/{job}/{name}", data=data, method="POST",
                                 headers={"Authorization": "Bearer " + SECRET, "User-Agent": "autoclip-worker"})
    with site_open(req, timeout=600) as r:
        r.read()


def part_put_file(job, name, path):
    """Upload a file streaming from disk (no whole-file RAM copy)."""
    with open(path, "rb") as f:
        req = urllib.request.Request(f"{SITE}/bridge/clipper/part/{job}/{name}", data=f, method="POST",
                                     headers={"Authorization": "Bearer " + SECRET, "User-Agent": "autoclip-worker",
                                              "Content-Length": str(os.path.getsize(path))})
        with site_open(req, timeout=600) as r:
            r.read()


def part_get_file(job, name, out):
    """Download a part straight to disk; False when it isn't there (yet)."""
    req = urllib.request.Request(f"{SITE}/bridge/clipper/part/{job}/{name}", headers={"User-Agent": "autoclip-worker"})
    req.add_unredirected_header("Authorization", "Bearer " + SECRET)
    try:
        with site_open(req, timeout=600) as r, open(out, "wb") as f:
            while True:
                b = r.read(8 << 20)
                if not b:
                    break
                f.write(b)
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


def part_get(job, name):
    """A file another server left for this job, or None if it isn't there (yet)."""
    req = urllib.request.Request(f"{SITE}/bridge/clipper/part/{job}/{name}", headers={"User-Agent": "autoclip-worker"})
    req.add_unredirected_header("Authorization", "Bearer " + SECRET)
    try:
        with site_open(req, timeout=600) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def parts_here(job):
    """Names of the files waiting for this video, or None when the website can't tell (older version)."""
    try:
        r = site(f"/bridge/clipper/parts/{job}", timeout=30)
        if r.get("over"):
            OVER["on"] = True
        return set(r.get("parts") or [])
    except Exception:  # noqa: BLE001
        return None


OVER = {"on": False}


def wait_part(job, names, seconds=900):
    """Wait until one of these files is here (asks every 3 s). Stops early when the video is already over."""
    end = time.time() + seconds
    while time.time() < end:
        here = parts_here(job)
        if here is None:
            here = {n for n in names if part_get(job, n) is not None}
        for n in names:
            if n in here:
                return n
        if OVER["on"]:
            return None
        time.sleep(3)
    return None


def cut_piece(src, a, b, out):
    """The few seconds around one clip, copied as they are (fast, no quality loss) for a helper server.
    Timestamps are kept, so the helper cuts at exactly the same frame."""
    sh("ffmpeg", "-v", "error", "-y", "-ss", f"{max(0, a - 3):.2f}", "-to", f"{b + 3:.2f}", "-copyts", "-i", src,
       "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", out)


def _start_of(path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time", "-of", "csv=p=0", path],
                       capture_output=True, text=True, check=True).stdout.strip()
    return float(r)


def _shifted(c, segs, d):
    """The same clip and words, on the clock of a small piece that starts at second d of the video."""
    c = dict(c, start=c["start"] - d, end=c["end"] - d)
    near = [dict(s, s=s["s"] - d, e=s["e"] - d, w=[[w[0] - d, w[1] - d, *w[2:]] for w in s["w"]])
            for s in segs if s["e"] - d > c["start"] - 5 and s["s"] - d < c["end"] + 5]
    return c, near


def _clip_files(c):
    return [x for x in [c.get("file"), c.get("raw")] + list(c.get("versions") or []) if x]


def help_clips(job, part, plan):
    """A helper GitHub server for Auto clip / Long Form / Auto edit: edit its share of the clips, send them back."""
    k, of = (int(x) for x in part.split("/"))
    QUIET["on"] = True
    kind, url, opts = load(job)
    qset(opts)
    os.makedirs(OUT, exist_ok=True)
    full = []                                       # the whole video, only when a small piece can't be used
    clips, segs, sw, sh_ = plan["clips"], plan["segs"], plan["sw"], plan["sh"]
    style = opts.get("style", "normal")
    if style != "normal":
        import styles
        styles.library(site, fetch)
    res = {}
    for i, c in enumerate(clips, 1):
        if (i - 1) % of != k:
            continue
        try:
            here = parts_here(job)
            if OVER["on"]:
                break
            if here is not None and f"skip_{i:02d}.json" in here:      # the main server already made this one
                continue
            ok = None
            if plan.get("pieces"):
                got = wait_part(job, (f"src_{i:02d}.mkv", f"nosrc_{i:02d}.json"), 240)
                if got and got.endswith(".mkv"):
                    try:
                        pc = f"piece_{i:02d}.mkv"
                        if not part_get_file(job, got, pc):
                            raise RuntimeError("piece gone")
                        d = _start_of(pc)
                        c1, near = _shifted(c, segs, d)
                        ok = edit_clip(job, pc, c1, i, near, opts, sw, sh_)
                        ok["start"], ok["end"], ok["dur"] = c["start"], c["end"], round(c["end"] - c["start"], 1)
                    except Exception as e:  # noqa: BLE001
                        print(f"piece of clip {i} not usable, getting the whole video:", str(e)[-200:])
                        ok = None
            if ok is None:
                if not full:
                    full.append(download(job, kind, url, opts))
                ok = edit_clip(job, full[0], c, i, segs, opts, sw, sh_)
            c = ok
            for fn in _clip_files(c):
                part_put_file(job, fn, os.path.join(OUT, fn))
            res[str(i)] = c
            part_put(job, f"res_{i:02d}.json", json.dumps(c).encode())
        except Exception as e:  # noqa: BLE001
            print(f"helper clip {i} failed:", str(e)[-300:])
    print(f"helper {part}: {len(res)} clips sent")


def _beat_loop(part=""):
    """Tell the website how this GitHub server is doing (RAM, CPU, disk) every 20 s, for the Overview."""
    import shutil as _shu
    while True:
        try:
            mem = {}
            for ln in open("/proc/meminfo"):
                k, v = ln.split(":", 1)
                mem[k] = int(v.split()[0])
            tot = mem.get("MemTotal", 0)
            du = _shu.disk_usage("/")
            site("/bridge/clipper/beat", {"run": os.environ.get("GITHUB_RUN_ID", ""), "part": part,
                                          "ram": round(100 * (tot - mem.get("MemAvailable", tot)) / tot) if tot else 0,
                                          "cpu": min(100, round(100 * os.getloadavg()[0] / (os.cpu_count() or 1))),
                                          "disk": round(100 * du.used / du.total), "ram_mb": tot // 1024}, timeout=15)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(20)


def _beat_end():
    try:
        site("/bridge/clipper/beat", {"run": os.environ.get("GITHUB_RUN_ID", ""), "end": 1}, timeout=15)
    except Exception:  # noqa: BLE001
        pass


def main():
    action, job = sys.argv[1], sys.argv[2]
    if os.environ.get("GITHUB_RUN_ID") and action in ("run", "part"):
        import atexit
        import threading
        threading.Thread(target=_beat_loop, args=(sys.argv[3] if action == "part" else "",), daemon=True).start()
        atexit.register(_beat_end)
    if action == "run":
        try:
            open(TAIL_FILE, "w").close()
        except OSError:
            pass
        sys.stdout, sys.stderr = _Tee(sys.stdout), _Tee(sys.stderr)
    JOB["id"] = job
    if action == "part":                   # a helper GitHub server: clips or animation shots of the same video
        import animskills
        animskills.SPLIT.update(site=SITE, secret=SECRET)
        try:                               # animation: get the tools ready before the work arrives
            if (load(job)[2] or {}).get("style") == "skillvideo":
                animskills.setup()
        except Exception as e:  # noqa: BLE001
            print("early setup:", str(e)[:200])
        got = wait_part(job, ("plan.json", "tr_plan.json", "blocky_story.json", "bundle.tgz"), 1200)
        if got == "plan.json":
            help_clips(job, sys.argv[3], json.loads(part_get(job, got)))
        elif got == "tr_plan.json":
            help_transcribe(job, sys.argv[3], json.loads(part_get(job, got)))
        elif got == "blocky_story.json":
            animskills.help_blocky(job, sys.argv[3])
        elif got == "bundle.tgz":
            animskills.help_part(job, sys.argv[3])
        else:
            print("nothing to help with")
        return
    if SHARE:    # the main server (GitHub or Contabo) may split a long animation over helper servers
        import animskills
        animskills.SPLIT.update(site=SITE, secret=SECRET, on=True)
    if action == "run":
        try:
            run(job)
        except LostRace:
            print("the other server finished first; nothing to do")
            sys.exit(0)
        except Exception as e:  # noqa: BLE001
            msg = str(e)[:400]
            print("FAILED:", msg)
            try:
                if RACE["on"]:                 # the other server may still finish it
                    site("/bridge/clipper/callback", {"job": job, "status": "racer_failed", "racer": RACER, "why": msg,
                                                      "detail": tail_lines()})
                else:
                    update(job, status="failed", message=msg)
                    site("/bridge/clipper/callback", {"job": job, "status": "failed", "detail": tail_lines()})
            except Exception as e2:  # noqa: BLE001
                print("couldn't report failure:", e2)
            sys.exit(1)
    elif action == "finish":
        if _race_on(job):
            run_id, st = _owner(job)
            if run_id != RACER or st != "uploading":
                print("not ours (the other server won), skipping finish")
                return
            with db() as c, c.cursor() as cur:
                cur.execute("UPDATE clip_jobs SET status = 'done', progress = 100, message = %s, updated_at = %s "
                            "WHERE id = %s AND run_id = %s AND status = 'uploading'",
                            ["Your clips are ready.", time.strftime("%Y-%m-%d %H:%M:%S"), job, RACER])
            site("/bridge/clipper/callback", {"job": job, "status": "done", "run_id": RACER})
            return
        update(job, status="done", progress=100, message="Your clips are ready.",
               run_id=os.environ.get("GITHUB_RUN_ID", ""))
        site("/bridge/clipper/callback", {"job": job, "status": "done", "run_id": os.environ.get("GITHUB_RUN_ID", "")})
    elif action == "fail":
        try:
            if _race_on(job):
                run_id, st = _owner(job)
                if st in ("done", "failed") or (st == "uploading" and run_id != RACER):
                    return
                site("/bridge/clipper/callback", {"job": job, "status": "racer_failed", "racer": RACER,
                                                  "why": os.environ.get("FAIL_WHY") or "the server stopped unexpectedly",
                                                  "detail": tail_lines()})
                return
            with db() as c, c.cursor() as cur:
                cur.execute("SELECT status FROM clip_jobs WHERE id = %s", [job])
                st = (cur.fetchone() or [""])[0]
            if st != "failed":
                update(job, status="failed", message="The clip server stopped unexpectedly. Try again.")
            site("/bridge/clipper/callback", {"job": job, "status": "failed"})
        except Exception as e:  # noqa: BLE001
            print("couldn't report failure:", e)


if __name__ == "__main__":
    main()
