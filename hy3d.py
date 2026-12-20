"""Tencent HY 3D (Hunyuan 3D Global): the owner makes 3D models (GLB) from a text prompt.

The models are kept in a small library on the server's saved disk, so the 3D video styles can use them
(e.g. a Devinity mascot or a jeepney). Each model uses Tencent HY credits, so only the owner makes them.
API: hunyuan.intl.tencentcloudapi.com, SubmitHunyuanTo3DProJob / QueryHunyuanTo3DProJob, signed with TC3.
"""
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import time
import urllib.request

import apikeys
import db

HOST = "hunyuan.intl.tencentcloudapi.com"
SERVICE, VERSION, REGION = "hunyuan", "2023-09-01", "ap-singapore"
DIR = os.getenv("HY3D_DIR") or ("/data/clips/_3d" if os.path.isdir("/data/clips") else "/tmp/hy3d")


def ready() -> bool:
    return bool(apikeys.get("hy_id") and apikeys.get("hy_key"))


def _call(action: str, payload: dict) -> dict:
    sid, skey = apikeys.get("hy_id"), apikeys.get("hy_key")
    if not (sid and skey):
        raise RuntimeError("Add your Tencent Cloud SecretId and SecretKey on the API keys page first.")
    body = json.dumps(payload)
    ts = int(time.time())
    date = dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")
    ct = "application/json; charset=utf-8"
    canonical = "\n".join(["POST", "/", "", f"content-type:{ct}\nhost:{HOST}\nx-tc-action:{action.lower()}\n",
                           "content-type;host;x-tc-action", hashlib.sha256(body.encode()).hexdigest()])
    scope = f"{date}/{SERVICE}/tc3_request"
    to_sign = "\n".join(["TC3-HMAC-SHA256", str(ts), scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = hmac.new(("TC3" + skey).encode(), date.encode(), hashlib.sha256).digest()
    k = hmac.new(k, SERVICE.encode(), hashlib.sha256).digest()
    k = hmac.new(k, b"tc3_request", hashlib.sha256).digest()
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    auth = f"TC3-HMAC-SHA256 Credential={sid}/{scope}, SignedHeaders=content-type;host;x-tc-action, Signature={sig}"
    req = urllib.request.Request(f"https://{HOST}", data=body.encode(), method="POST", headers={
        "Authorization": auth, "Content-Type": ct, "Host": HOST, "X-TC-Action": action, "X-TC-Timestamp": str(ts),
        "X-TC-Version": VERSION, "X-TC-Region": REGION})
    with urllib.request.urlopen(req, timeout=60) as r:
        res = json.loads(r.read()).get("Response", {})
    if res.get("Error"):
        raise RuntimeError(f"Tencent HY: {res['Error'].get('Code')}: {res['Error'].get('Message')}"[:300])
    return res


def _lib() -> list:
    try:
        return json.loads(db.get_setting("hy3d_lib", "[]") or "[]")
    except ValueError:
        return []


def _save(lib: list) -> None:
    db.set_setting("hy3d_lib", json.dumps(lib[-60:]))


def library() -> list:
    return list(reversed(_lib()))


def submit(name: str, prompt: str, low_poly: bool = True) -> dict:
    name = re.sub(r"[^a-z0-9_]", "", name.lower().replace(" ", "_"))[:30] or f"model{int(time.time())}"
    if any(m["name"] == name for m in _lib()):
        raise RuntimeError("A model with that name already exists. Pick another name.")
    p = {"Prompt": prompt[:1000], "Model": "3.0", "FaceCount": 40000}
    if low_poly:
        p["GenerateType"] = "LowPoly"
    job = _call("SubmitHunyuanTo3DProJob", p).get("JobId", "")
    item = {"name": name, "prompt": prompt[:300], "job": job, "status": "RUN", "at": int(time.time()), "file": "", "preview": ""}
    lib = _lib()
    lib.append(item)
    _save(lib)
    return item


def refresh() -> None:
    """Check unfinished models; download finished ones to the saved disk."""
    lib, changed = _lib(), False
    for m in lib:
        if m.get("status") not in ("RUN", "WAIT"):
            continue
        if time.time() - m.get("at", 0) > 86400:
            m["status"], m["error"], changed = "FAIL", "Timed out", True
            continue
        try:
            r = _call("QueryHunyuanTo3DProJob", {"JobId": m["job"]})
        except Exception as e:  # noqa: BLE001
            m["error"] = str(e)[:200]
            continue
        st = r.get("Status", "")
        if st == "FAIL":
            m["status"], m["error"], changed = "FAIL", (r.get("ErrorMessage") or r.get("ErrorCode") or "failed")[:200], True
        elif st == "DONE":
            files = r.get("ResultFile3Ds") or []
            glb = next((f for f in files if str(f.get("Type", "")).upper() == "GLB"), files[0] if files else None)
            if glb and glb.get("Url"):
                os.makedirs(DIR, exist_ok=True)
                out = os.path.join(DIR, m["name"] + ".glb")
                with urllib.request.urlopen(glb["Url"], timeout=300) as rr, open(out, "wb") as f:
                    f.write(rr.read())
                m["file"], m["size"] = out, os.path.getsize(out)
                prev = glb.get("PreviewImageUrl") or ""
                if prev:
                    try:
                        with urllib.request.urlopen(prev, timeout=60) as rr, open(os.path.join(DIR, m["name"] + ".png"), "wb") as f:
                            f.write(rr.read())
                        m["preview"] = m["name"] + ".png"
                    except Exception:  # noqa: BLE001
                        pass
                m["status"] = "DONE"
            else:
                m["status"], m["error"] = "FAIL", "No 3D file in the answer"
            changed = True
    if changed:
        _save(lib)


def delete(name: str) -> None:
    lib = [m for m in _lib() if m["name"] != name]
    for ext in (".glb", ".png"):
        try:
            os.remove(os.path.join(DIR, name + ext))
        except OSError:
            pass
    _save(lib)


def path(name: str, ext: str = ".glb") -> str:
    p = os.path.join(DIR, os.path.basename(name) + ext)
    return p if os.path.exists(p) else ""


def ready_models() -> list:
    """Finished models on this server, for the 3D video styles."""
    return [m for m in _lib() if m.get("status") == "DONE" and path(m["name"])]
