"""Studio Link Asset Library: free CC-BY Blender assets, installed into the member's own Blender.

Only official, legally free assets with a direct download are one-click installable.
Anything without a verified direct file stays a link to its official page, plus a
custom URL / local-file fallback (Blender-owned domains only for URLs).
The download, cache and linking happen on the member's computer (dv.install_asset);
the website only queues the job and remembers the status.
"""
import json
import re
import time
from urllib.parse import urlparse

import db
import studio

CATALOG = [
    {"id": "spring", "name": "Spring rig", "kind": "Character rig · Blender Studio open movie",
     "desc": "The shepherd girl from Spring (2019). Production rig, made for Cycles; hair may need Cycles to show.",
     "size": "406.5 MB", "license": "CC-BY", "credit": "Spring Rig (CC-BY) Blender Foundation | studio.blender.org",
     "page": "https://studio.blender.org/characters/spring/v1/",
     "url": "https://studio.blender.org/download-source/files/1b/1bffff08b464375d842e7da43b4f5293/1bffff08b464375d842e7da43b4f5293.zip",
     "collection": "CH-spring", "note": "Blender 2.8–3.6 rig; BlenRig add-on gives the best controls."},
    {"id": "rain", "name": "Rain rig", "kind": "Character rig · Blender Studio",
     "desc": "Stylized production character rig for learning and practice animation.",
     "size": "190.1 MB", "license": "CC-BY", "credit": "Rain Rig © Blender Foundation | cloud.blender.org",
     "page": "https://studio.blender.org/characters/rain/v2/",
     "url": "https://studio.blender.org/download-source/files/10/1033fad76f67bba3e362065d68c85791/1033fad76f67bba3e362065d68c85791.zip",
     "collection": "CH-rain", "note": "Blender 3.0 rig; fully works up to 3.6, newer Blender may miss some UI layers."},
    {"id": "snow", "name": "Snow rig", "kind": "Character rig · Blender Studio",
     "desc": "Stylized production character rig, companion to Rain.",
     "size": "official page", "license": "CC-BY", "credit": "Snow Rig © Blender Foundation | studio.blender.org",
     "page": "https://studio.blender.org/characters/snow/v5/",
     "url": "", "collection": "CH-snow",
     "note": "No direct file link is exposed yet: open the official page, download it, then use Install from file below."},
]
BY_ID = {a["id"]: a for a in CATALOG}
_OK_HOSTS = ("studio.blender.org", "blender.org", "download.blender.org")


def public(user: str) -> list:
    st = status(user)
    return [dict(a, installable=bool(a["url"]), state=st.get(a["id"], {})) for a in CATALOG]


def status(user: str) -> dict:
    try:
        d = json.loads(db.get_setting(f"stassets:{user}", "") or "{}")
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


def _mark(user: str, aid: str, stage: str, text: str = "") -> None:
    d = status(user)
    d[aid] = {"stage": stage, "at": int(time.time()), "text": text[:300]}
    db.set_setting(f"stassets:{user}", json.dumps(d))
    studio.touch(user)


def mark_result(user: str, code: str, ok: bool, text: str) -> None:
    """Called when a Blender job ends: remember how an asset install went."""
    m = re.search(r"dv\.install_asset\(\{[^}]*'id': '([\w-]+)'", code or "")
    if m:
        _mark(user, m.group(1), "installed" if ok and "✅" in (text or "") else "error", (text or "").strip().splitlines()[-1] if text else "")


_CMD = re.compile(r"^\s*(?:please\s+)?(?:install|add|get|download|ilagay|i-?install)\b[^\n]{0,60}?\b(spring|rain|snow|all)\b", re.I)


def command(text: str):
    """A short chat order like "Install Spring rig" / "install all assets" → asset ids, or None."""
    t = (text or "").strip()
    if len(t) > 300:
        return None
    m = _CMD.match(t)
    if not m:
        return None
    if m.group(1).lower() == "all":
        return [a["id"] for a in CATALOG if a["url"]]
    return [m.group(1).lower()]


def _spec(a: dict) -> dict:
    return {k: a[k] for k in ("id", "name", "url", "collection", "credit", "license")}


def install(user: str, aid: str) -> dict:
    a = BY_ID.get(aid or "")
    if not a:
        return {"ok": False, "message": "That asset is not in the library."}
    if not a["url"]:
        return {"ok": False, "message": f"{a['name']} has no direct download yet. Open its official page, download it, then use Install from file. Credit: {a['credit']}"}
    if not studio.status(user)["blender"]["online"]:
        return {"ok": False, "message": "Connect Blender first. The asset is installed on your own computer."}
    import studio_video as V
    V._queue(user, f"🎒 Install {a['name']}", f"import dv\ndv.install_asset({_spec(a)!r})",
             f"Installing {a['name']} ({a['size']}, {a['license']}) into your Blender. It downloads once and is cached on your computer. Credit: {a['credit']}")
    _mark(user, aid, "installing")
    return {"ok": True, "message": f"Installing {a['name']} in your Blender ({a['size']}). Watch the chat for the result."}


def install_custom(user: str, source: str, collection: str = "") -> dict:
    """Fallback: a direct official .zip/.blend URL (Blender domains only) or a file already on the member's computer."""
    src = (source or "").strip()[:500]
    col = re.sub(r"[^\w .-]", "", collection or "")[:60]
    if not studio.status(user)["blender"]["online"]:
        return {"ok": False, "message": "Connect Blender first. The asset is installed on your own computer."}
    if src.lower().startswith("https://"):
        host = (urlparse(src).hostname or "").lower()
        if not any(host == h or host.endswith("." + h) for h in _OK_HOSTS):
            return {"ok": False, "message": "Only official Blender links (blender.org) can be installed from a URL. For other files, download them yourself and use the file path."}
        if not re.search(r"\.(zip|blend)(\?|$)", src, re.I):
            return {"ok": False, "message": "That link is not a .zip or .blend file."}
        spec = {"id": "custom", "name": "Custom asset", "url": src, "collection": col, "credit": "", "license": ""}
    elif re.search(r"\.(zip|blend)$", src, re.I) and len(src) > 4:
        spec = {"id": "custom", "name": "Custom asset", "url": "", "path": src, "collection": col, "credit": "", "license": ""}
    else:
        return {"ok": False, "message": "Paste a direct https .zip/.blend link from blender.org, or the full path of a .zip/.blend file on your computer."}
    import studio_video as V
    V._queue(user, "🎒 Install asset from file/URL", f"import dv\ndv.install_asset({spec!r})",
             "Installing your asset into Blender. Only install files you trust: a .blend can contain scripts.")
    _mark(user, "custom", "installing")
    return {"ok": True, "message": "Installing your asset in Blender. Watch the chat for the result."}
