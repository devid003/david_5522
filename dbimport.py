"""Copy everything from an old database into the website's current database in one go.

Used after a database change (e.g. the old free database hit its limit): paste the old link, press Import.
Rows that already exist (same primary key) are kept as they are; missing ones are added. Tables and
columns that only one side has are skipped, so an older database works too.
"""
import logging
import threading
import time

from sqlalchemy import MetaData, select

import databases
import db

log = logging.getLogger("dbimport")
STATE = {"running": False, "log": [], "done": False, "error": "", "started": 0, "copied": 0}


def _say(msg):
    STATE["log"].append(time.strftime("%H:%M:%S ") + msg)
    STATE["log"] = STATE["log"][-200:]
    log.info(msg)


def _import(old_url: str):
    try:
        src = databases.engine(databases._norm(old_url))
        dst = db.engine
        db.Base.metadata.create_all(dst)
        old = MetaData()
        old.reflect(bind=src)
        new = MetaData()
        new.reflect(bind=dst)
        tables = [t for t in new.sorted_tables if t.name in old.tables]
        _say(f"Connected. {len(tables)} tables to copy.")
        for t in tables:
            o = old.tables[t.name]
            cols = [c.name for c in t.columns if c.name in o.columns]
            pk = [c.name for c in t.primary_key.columns]
            if not pk or not all(p in cols for p in pk):
                _say(f"skip {t.name} (no matching key)")
                continue
            with dst.connect() as dc:
                have = {tuple(r) for r in dc.execute(select(*[t.c[p] for p in pk]))}
            added, batch = 0, []
            with src.connect() as sc:
                for r in sc.execute(select(*[o.c[c] for c in cols])).mappings():
                    if tuple(r[p] for p in pk) in have:
                        continue
                    batch.append(dict(r))
                    if len(batch) >= 500:
                        with dst.begin() as dc:
                            dc.execute(t.insert(), batch)
                        added += len(batch)
                        batch = []
            if batch:
                with dst.begin() as dc:
                    dc.execute(t.insert(), batch)
                added += len(batch)
            STATE["copied"] += added
            if added:
                _say(f"{t.name}: +{added}")
        # Postgres: move id counters past the copied rows so new rows don't clash
        if dst.dialect.name == "postgresql":
            with dst.begin() as dc:
                for t in tables:
                    for c in t.primary_key.columns:
                        if c.autoincrement is True or (c.autoincrement == "auto" and str(c.type).startswith(("INTEGER", "BIGINT"))):
                            try:
                                dc.exec_driver_sql(
                                    f"SELECT setval(pg_get_serial_sequence('{t.name}', '{c.name}'), "
                                    f"COALESCE((SELECT MAX({c.name}) FROM {t.name}), 0) + 1, false)")
                            except Exception:  # noqa: BLE001
                                pass
        _say(f"Done. {STATE['copied']} rows copied.")
        STATE["done"] = True
    except Exception as e:  # noqa: BLE001
        msg = f"{type(e).__name__}: {str(e).splitlines()[0][:300]}"
        if "quota" in msg.lower():
            msg = "The old database is still locked (its free limit). Try again after it resets."
        STATE["error"] = msg
        _say("Stopped: " + msg)
    finally:
        STATE["running"] = False


def start(old_url: str) -> str:
    if STATE["running"]:
        return "An import is already running."
    url = databases._norm(old_url)
    if not url.startswith(("postgresql://", "postgresql+psycopg2://", "sqlite:")):
        return "The old database link should start with postgresql:// (or postgres://)."
    STATE.update(running=True, log=[], done=False, error="", started=time.time(), copied=0)
    threading.Thread(target=_import, args=(url,), daemon=True).start()
    return ""
