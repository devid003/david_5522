"""The owner's databases: add any free Postgres (Neon, Supabase, Prisma, Aiven, ...), see how full each one is,
and let the Auto clipper spread its jobs over them so one free database filling up doesn't stop anything.

status: ok (<80%), warn (80-99%), full (>=100%), down (can't connect).
"""
import json
import re
import os
import secrets
import time

from sqlalchemy import create_engine, text

import db

KEY = "dbs_list"
PROVIDERS = {   # free storage per database (MB) - editable per entry, these are only the defaults
    "neon": ("Neon", 1024), "supabase": ("Supabase", 500), "prisma": ("Prisma Postgres", 1034),
    "aiven": ("Aiven", 1024), "cockroach": ("CockroachDB", 10240), "render": ("Render Postgres", 1024),
    "other": ("Other Postgres", 500)}
RECOMMENDED = [
    ("Neon", "https://neon.com", "1 GB per project, up to 100 free projects. Sleeps after 5 min idle (wakes by itself). Best pick: make a new project when one fills up."),
    ("Supabase", "https://supabase.com", "500 MB, 2 free projects. A project that isn't used for a week gets paused."),
    ("Prisma Postgres", "https://www.prisma.io/postgres", "About 1 GB free, no card needed."),
    ("Aiven", "https://aiven.io/free-postgresql-database", "Free plan with no end date. Few connections (about 20)."),
]
USES = {"clips": "Auto clip storage", "website": "Website backup (failover)",
        "files": "File storage (uploads)", "logs": "Logs archive",
        "analytics": "Analytics archive", "backup": "Full backup copy",
        "monitor": "Watch only"}
USE_INFO = {
    "clips": "Auto clip jobs are spread over these databases.",
    "website": "Whole website database copied here every 10 minutes; the site can start on it if the main database is down (DATABASE_URL_FALLBACK).",
    "files": "Uploaded Files and SFX sounds are stored inside this database when no R2/S3 bucket is set, so they survive redeploys. A big VPS database (like Contabo) is perfect for this.",
    "logs": "History/log tables (usage, staff actions, device logs, downloads, trace events) are copied here every 10 minutes, so the main database stays small and history is never lost.",
    "analytics": "Stats tables (video views, invite stats, prompt uses, editor views/days, image generations) are copied here every 10 minutes for long-term reporting.",
    "backup": "A second full copy of every website table, synced every 10 minutes. Extra safety next to the Website backup (failover).",
    "monitor": "Only watched for size/health; nothing is written to it.",
}
ARCHIVE_TABLES = {
    "logs": ("usage_logs", "staff_actions", "redeem_logs", "device_logs", "member_trace_events",
             "verification_audit", "deleted_msgs", "ping_samples", "android_logcat_entries",
             "file_downloads", "discord_kick_log", "ed_logins", "name_records"),
    "analytics": ("video_views", "invite_stats", "prompt_uses", "prompt_log", "member_seen",
                  "ed_views", "ed_days", "image_gens", "jobs", "discord_name_history",
                  "discord_tag_history"),
    "backup": None,   # every table
}


def _norm(url: str) -> str:
    """Accepts the link as providers show it, e.g. psql 'postgres://...' or "postgresql://..." with quotes."""
    url = (url or "").strip()
    m = re.search(r"postgres(?:ql)?(?:\+psycopg2)?://[^\s'\"]+", url)
    if m:
        url = m.group(0)
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def _engine_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url


def entries() -> list:
    try:
        v = json.loads(db.get_setting(KEY, "[]") or "[]")
    except ValueError:
        v = []
    v = [e for e in v if isinstance(e, dict) and e.get("url")]
    old = _norm(os.getenv("NEON_DATABASE_URL") or db.get_setting("clip_neon_url", ""))
    if old and not any(e["url"] == old for e in v):           # the first Neon database from the Auto clipper setup
        v.insert(0, {"id": "neon1", "name": "Neon (Auto clipper)", "provider": "neon", "url": old,
                     "limit_mb": PROVIDERS["neon"][1], "use": "clips", "added": int(time.time())})
        db.set_setting(KEY, json.dumps(v))
    return v


def add(name, provider, url, limit_mb, use) -> str:
    url = _norm(url)
    if not url.startswith(("postgresql://", "postgresql+psycopg2://")):
        return "The database link should start with postgresql:// (or postgres://)."
    v = entries()
    use = use if use in USES else "clips"
    if any(e["url"] == url and e.get("use", "clips") == use for e in v):
        return "That database is already added with that use. Add it again with a different use if one big database should do several jobs."
    # The same big database may be added once per use (e.g. Contabo = File storage +
    # Logs archive + Full backup at the same time); each entry is one job.
    provider = provider if provider in PROVIDERS else "other"
    try:
        limit = int(limit_mb) if str(limit_mb).strip() else PROVIDERS[provider][1]
    except ValueError:
        limit = PROVIDERS[provider][1]
    ok, err = test(url)
    if not ok:
        return "Couldn't connect: " + err
    v.append({"id": secrets.token_hex(4), "name": (name or PROVIDERS[provider][0]).strip()[:60], "provider": provider,
              "url": url, "limit_mb": max(10, limit), "use": use, "added": int(time.time())})
    db.set_setting(KEY, json.dumps(v))
    _CACHE.clear()
    return ""


def update(did, **f):
    v = entries()
    for e in v:
        if e["id"] == did:
            e.update({k: val for k, val in f.items() if val is not None})
    db.set_setting(KEY, json.dumps(v))
    _CACHE.clear()


def remove(did) -> None:
    v = [e for e in entries() if e["id"] != did]
    db.set_setting(KEY, json.dumps(v))
    if not any(e["url"] == db.get_setting("clip_neon_url", "") for e in v):
        db.set_setting("clip_neon_url", "")
    _CACHE.clear()


_ENGINES: dict = {}
_CACHE: dict = {}


_SSL_HOSTS = ("neon.tech", "supabase.co", "supabase.com", "render.com", "aivencloud.com",
              "cockroachlabs.cloud", "prisma.io", "railway.app", "rlwy.net")


def engine(url: str):
    e = _ENGINES.get(url)
    if e is None:
        args = {}
        if url.startswith("postgresql"):
            args["connect_timeout"] = 10
            # Managed Postgres needs SSL; a self-hosted VPS Postgres usually has none,
            # so forcing sslmode=require there makes every connection fail.
            if "sslmode" not in url and any(h in url for h in _SSL_HOSTS):
                args["sslmode"] = "require"
        e = create_engine(_engine_url(url), pool_pre_ping=True, pool_size=2, max_overflow=2,
                          pool_recycle=240, connect_args=args)
        _ENGINES[url] = e
    return e


def test(url: str) -> tuple:
    try:
        with engine(_norm(url)).connect() as c:
            c.execute(text("SELECT 1"))
        return True, ""
    except Exception as ex:  # noqa: BLE001
        return False, f"{type(ex).__name__}: {str(ex).splitlines()[0][:180]}"


def used_bytes(url: str) -> int:
    if url.startswith("sqlite:///"):
        p = url[len("sqlite:///"):]
        return os.path.getsize(p) if os.path.exists(p) else 0
    with engine(url).connect() as c:
        try:
            return int(c.execute(text("SELECT pg_database_size(current_database())")).scalar() or 0)
        except Exception:  # noqa: BLE001  (CockroachDB and others: add up the tables instead)
            c.rollback()
            return int(c.execute(text("SELECT COALESCE(SUM(pg_total_relation_size(c.oid)),0) FROM pg_class c "
                                      "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public'")).scalar() or 0)


def status(e: dict, fresh: bool = False) -> dict:
    """{used_mb, limit_mb, pct, state, why} for one database (cached 2 minutes)."""
    key = e["url"]
    hit = _CACHE.get(key)
    if hit and not fresh and time.time() - hit["at"] < 120:
        return hit["s"]
    limit = int(e.get("limit_mb") or 500)
    try:
        used = used_bytes(e["url"]) / 1048576
        pct = used / limit * 100 if limit else 0
        state = "full" if pct >= 100 else "warn" if pct >= 80 else "ok"
        why = {"full": "Full - new data goes to another database", "warn": "Almost full - add another database soon",
               "ok": "Healthy"}[state]
        s = {"used_mb": round(used, 1), "limit_mb": limit, "pct": round(min(pct, 999), 1), "state": state, "why": why}
    except Exception as ex:  # noqa: BLE001
        s = {"used_mb": 0, "limit_mb": limit, "pct": 0, "state": "down",
             "why": f"Can't connect ({type(ex).__name__})"}
    _CACHE[key] = {"at": time.time(), "s": s}
    return s


def main_db() -> dict:
    """The website's own database (DATABASE_URL on Render)."""
    url = os.getenv("DATABASE_URL", "sqlite:///data.db")
    url = _norm(url)
    prov = "neon" if "neon.tech" in url else "supabase" if "supabase" in url else "render" if "render.com" in url or "dpg-" in url else \
        ("sqlite" if url.startswith("sqlite") else "other")
    limit = int(db.get_setting("main_db_limit_mb", "") or (PROVIDERS.get(prov, ("", 1024))[1] if prov != "sqlite" else 1024))
    return {"id": "main", "name": "Main website database", "provider": prov, "url": url, "limit_mb": limit, "use": "main"}


def clip_urls() -> list:
    return [e["url"] for e in entries() if e.get("use", "clips") == "clips"]


_RR = {"n": 0}


def active_clip_url() -> str:
    """Where the next clip job goes. All healthy clip databases are used at the same time:
    jobs take turns between them (round robin), the least-full ones first, so they fill up evenly.
    Full or down databases are skipped."""
    es = [e for e in entries() if e.get("use", "clips") == "clips"]
    if not es:
        return ""
    ok = [(status(e)["pct"], e) for e in es if status(e)["state"] in ("ok", "warn")]
    if not ok:
        return es[0]["url"]
    ok.sort(key=lambda x: x[0])
    low = [e for p, e in ok if p <= ok[0][0] + 10] or [ok[0][1]]   # databases within 10% of the emptiest one
    _RR["n"] += 1
    return low[_RR["n"] % len(low)]["url"]


def entries_by_use(use: str) -> list:
    return [e for e in entries() if e.get("use") == use]


def website_entries() -> list:
    return entries_by_use("website")


def file_url() -> str:
    """The healthiest 'File storage' database (least full), or '' if none is added."""
    es = entries_by_use("files")
    if not es:
        return ""
    ok = [(status(e)["pct"], e) for e in es if status(e)["state"] in ("ok", "warn")]
    if ok:
        ok.sort(key=lambda x: x[0])
        return ok[0][1]["url"]
    return es[0]["url"]


# ---------- file blobs inside a 'File storage' database ----------
_BLOB_DDL = ("CREATE TABLE IF NOT EXISTS devinity_file_blobs ("
             "storage_key TEXT NOT NULL, seq INTEGER NOT NULL, data {blob} NOT NULL, "
             "PRIMARY KEY (storage_key, seq))")


def _blob_table(eng):
    blob = "BYTEA" if eng.dialect.name == "postgresql" else "BLOB"
    with eng.begin() as c:
        c.execute(text(_BLOB_DDL.format(blob=blob)))


def put_blob_chunk(url: str, key: str, seq: int, data: bytes) -> None:
    eng = engine(url)
    _blob_table(eng)
    with eng.begin() as c:
        c.execute(text("INSERT INTO devinity_file_blobs (storage_key, seq, data) VALUES (:k, :s, :d) "
                       "ON CONFLICT (storage_key, seq) DO UPDATE SET data = EXCLUDED.data")
                  if eng.dialect.name == "postgresql" else
                  text("INSERT OR REPLACE INTO devinity_file_blobs (storage_key, seq, data) VALUES (:k, :s, :d)"),
                  {"k": key, "s": seq, "d": data})


def iter_blob(key: str):
    """Yield a stored file's chunks from whichever File storage database holds it."""
    for e in entries_by_use("files"):
        try:
            eng = engine(e["url"])
            _blob_table(eng)
            with eng.connect() as c:
                rows = c.execute(text("SELECT data FROM devinity_file_blobs WHERE storage_key = :k ORDER BY seq"),
                                 {"k": key}).fetchall()
            if rows:
                for (data,) in rows:
                    yield bytes(data)
                return
        except Exception:  # noqa: BLE001 - try the next file database
            continue


def delete_blob(key: str) -> None:
    for e in entries_by_use("files"):
        try:
            eng = engine(e["url"])
            _blob_table(eng)
            with eng.begin() as c:
                c.execute(text("DELETE FROM devinity_file_blobs WHERE storage_key = :k"), {"k": key})
        except Exception:  # noqa: BLE001
            continue


_SYNCING = {"on": False, "at": 0, "err": ""}


def _copy_to(targets: list, table_names=None) -> int:
    """Upsert-copy tables from the website database into each target. Returns rows copied."""
    from sqlalchemy import MetaData, select
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as lite_insert
    src_meta = MetaData()
    src_meta.reflect(bind=db.engine)
    copied = 0
    for e in targets:
        dst = engine(e["url"])
        for t in src_meta.sorted_tables:
            if table_names is not None and t.name not in table_names:
                continue
            t.create(dst, checkfirst=True)
            dst_meta = MetaData()
            dst_meta.reflect(bind=dst, only=[t.name])
            d = dst_meta.tables[t.name]
            cols = [c.name for c in t.columns if c.name in d.columns]
            pk = [c.name for c in d.primary_key.columns]
            if not pk or not all(p in cols for p in pk):
                continue
            with db.engine.connect() as sc:
                rows = [dict(r) for r in sc.execute(select(*[t.c[c] for c in cols])).mappings()]
            if not rows:
                continue
            ins = pg_insert if dst.dialect.name == "postgresql" else lite_insert
            for i in range(0, len(rows), 500):
                batch = rows[i:i + 500]
                stmt = ins(d).values(batch)
                upd = {c: stmt.excluded[c] for c in cols if c not in pk}
                stmt = stmt.on_conflict_do_update(index_elements=pk, set_=upd) if upd else stmt.on_conflict_do_nothing(index_elements=pk)
                with dst.begin() as dc:
                    dc.execute(stmt)
                copied += len(batch)
    return copied


def sync_website_backups() -> dict:
    """Copy the whole website database into every 'Website backup (failover)' database.

    Upsert by primary key, so the backup is always a usable copy of accounts, settings,
    bans, gateway, credits etc. If the main database goes down, the site starts on the
    backup instead (DATABASE_URL_FALLBACK in the environment - see db.py) instead of
    showing 'Be right back'. Runs every 10 minutes from the app lifespan and right after
    a website backup is added/edited. Never raises."""
    if _SYNCING["on"]:
        return {"skipped": True}
    targets = website_entries()
    if not targets or getattr(db, "FAILOVER_ACTIVE", False):
        # While running ON the backup, never overwrite it from itself / a dead main.
        return {"targets": 0}
    _SYNCING["on"] = True
    copied = 0
    try:
        copied = _copy_to(targets)
        _SYNCING.update(at=int(time.time()), err="")
        print(f"website backup sync ok: {copied} rows -> {len(targets)} database(s)", flush=True)
    except Exception as ex:  # noqa: BLE001
        _SYNCING["err"] = f"{type(ex).__name__}: {str(ex).splitlines()[0][:180]}"
        print(f"website backup sync failed: {_SYNCING['err']}", flush=True)
    finally:
        _SYNCING["on"] = False
    return {"targets": len(targets), "rows": copied, "err": _SYNCING["err"]}


def sync_archives() -> dict:
    """Copy log / analytics / full-backup tables into databases with those uses.

    Same 10-minute loop as the website backup. Never raises; one bad target does not
    stop the others."""
    out = {}
    if getattr(db, "FAILOVER_ACTIVE", False):
        return out
    for use, tables in ARCHIVE_TABLES.items():
        targets = entries_by_use(use)
        if not targets:
            continue
        try:
            rows = _copy_to(targets, tables)
            out[use] = {"targets": len(targets), "rows": rows}
            print(f"{use} archive sync ok: {rows} rows -> {len(targets)} database(s)", flush=True)
        except Exception as ex:  # noqa: BLE001
            out[use] = {"targets": len(targets), "err": f"{type(ex).__name__}: {str(ex).splitlines()[0][:180]}"}
            print(f"{use} archive sync failed: {out[use]['err']}", flush=True)
    return out


def sync_website_async() -> None:
    import threading
    threading.Thread(target=sync_website_backups, daemon=True).start()


def sync_archives_async() -> None:
    import threading
    threading.Thread(target=sync_archives, daemon=True).start()
