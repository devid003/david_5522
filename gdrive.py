"""Members link their own Google Drive (official Google sign-in, 'drive.file' permission only).
Finished videos are saved to THEIR Drive in a "Devinity" folder, so the website keeps no video files.

The 'drive.file' permission only lets the website see files it made itself, never the member's other files.
The member's Drive key (refresh token) is stored encrypted.
"""
import base64
import hashlib
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import db

log = logging.getLogger("gdrive")
SCOPES = "openid email https://www.googleapis.com/auth/drive.file"
FOLDER = "Devinity"


def client() -> tuple:
    return (os.getenv("GOOGLE_CLIENT_ID", "").strip(), os.getenv("GOOGLE_CLIENT_SECRET", "").strip())


def ready() -> bool:
    cid, sec = client()
    return bool(cid and sec)


def _fernet():
    from cryptography.fernet import Fernet
    key = hashlib.sha256(("gdrive:" + (os.getenv("SECRET_KEY") or "devinity")).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _get(user: str) -> dict:
    try:
        return json.loads(db.get_setting(f"gd:{user}", "{}") or "{}")
    except ValueError:
        return {}


def _put(user: str, d: dict) -> None:
    db.set_setting(f"gd:{user}", json.dumps(d))


def status(user: str) -> dict:
    d = _get(user)
    return {"linked": bool(d.get("rt")), "email": d.get("email", ""), "folder": d.get("folder", ""),
            "ready": ready(), "at": d.get("at", 0)}


def auth_url(redirect: str, state: str) -> str:
    cid, _ = client()
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
        "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": state})


def _post_form(url: str, data: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def finish(user: str, code: str, redirect: str) -> tuple:
    """Swap Google's code for the member's Drive key. Returns (ok, message)."""
    cid, sec = client()
    try:
        tok = _post_form("https://oauth2.googleapis.com/token", {
            "code": code, "client_id": cid, "client_secret": sec, "redirect_uri": redirect, "grant_type": "authorization_code"})
    except urllib.error.HTTPError as e:
        return False, f"Google said no ({e.code}). Try again."
    except Exception as e:  # noqa: BLE001
        return False, f"Couldn't reach Google ({type(e).__name__})."
    if "drive.file" not in (tok.get("scope") or ""):
        return False, ("Google Drive was not allowed. Tap Link Google Drive again and on Google's page tick \"Select all\" (or the box \"See, edit, create, and delete only the specific Google Drive files you use with this app\"), then Continue.")
    rt = tok.get("refresh_token")
    if not rt:
        return False, "Google didn't give a Drive key. Try again."
    email = ""
    try:
        idt = tok.get("id_token", "").split(".")[1]
        email = json.loads(base64.urlsafe_b64decode(idt + "=" * (-len(idt) % 4))).get("email", "")
    except Exception:  # noqa: BLE001
        pass
    d = _get(user)
    d.update({"rt": _fernet().encrypt(rt.encode()).decode(), "email": email, "at": int(time.time()), "folder": ""})
    _put(user, d)
    return True, email


_TOKENS: dict = {}               # user -> (which link, good until, token): several files of one video need only one sign-in
_FOLDERS: dict = {}              # (user, which link, folder name) -> (checked at, id)
_MAKING: dict = {}               # one at a time for each member, so two uploads never make the same folder twice


def _access(user: str, fresh: bool = False) -> str:
    d = _get(user)
    if not d.get("rt"):
        _TOKENS.pop(user, None)
        raise RuntimeError("Google Drive is not linked")
    have = _TOKENS.get(user)
    if have and not fresh and have[0] == d["rt"] and time.time() < have[1]:
        return have[2]
    cid, sec = client()
    rt = _fernet().decrypt(d["rt"].encode()).decode()
    try:
        tok = _post_form("https://oauth2.googleapis.com/token", {
            "refresh_token": rt, "client_id": cid, "client_secret": sec, "grant_type": "refresh_token"})
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read(2000)).get("error", "")
        except Exception:  # noqa: BLE001
            why = ""
        if why == "invalid_grant":                   # they removed access in their Google account (or it expired)
            d["rt"] = ""                             # any other error is ours (a wrong client key): never unlink for that
            _put(user, d)
            raise RuntimeError("Google Drive access was removed. Link Google Drive again.") from e
        raise RuntimeError(f"Google Drive sign-in {e.code} {why}".strip()) from e
    _TOKENS[user] = (d["rt"], time.time() + min(2400, int(tok.get("expires_in") or 3600) - 600), tok["access_token"])
    return tok["access_token"]


_checked: dict = {}


def verified(user: str) -> bool:
    """Linked AND Google still accepts the key (asked at most every 10 minutes). A Google hiccup is not the member's fault."""
    if not status(user)["linked"]:
        _checked.pop(user, None)
        return False
    if time.time() - _checked.get(user, 0) < 600:
        return True
    try:
        _access(user, True)
        _checked[user] = time.time()
    except Exception:  # noqa: BLE001
        return status(user)["linked"]                # _access cleared it when the member removed our access
    return True


def _api(method: str, url: str, token: str, body=None, headers=None, timeout=60):
    h = {"Authorization": "Bearer " + token}
    h.update(headers or {})
    data = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)) or hasattr(body, "read"):       # (an open file is sent bit by bit, never whole in memory)
            data = body
        else:
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.headers, r.read()
    except urllib.error.HTTPError as e:                # say WHY Google refused (e.g. Drive API not enabled)
        body = e.read(2000).decode("utf-8", "replace")
        try:
            why = json.loads(body)["error"]["message"]
        except Exception:  # noqa: BLE001
            why = body[:300]
        raise RuntimeError(f"Google Drive {e.code}: {why}") from None


def _folder(user: str, token: str) -> str:
    d = _get(user)
    if d.get("folder"):
        try:
            _h, raw = _api("GET", f"https://www.googleapis.com/drive/v3/files/{d['folder']}?fields=id,trashed", token)
            if not json.loads(raw).get("trashed"):
                return d["folder"]
        except Exception:  # noqa: BLE001
            pass
    _h, raw = _api("POST", "https://www.googleapis.com/drive/v3/files?fields=id", token,
                   {"name": FOLDER, "mimeType": "application/vnd.google-apps.folder"})
    fid = json.loads(raw)["id"]
    d["folder"] = fid
    _put(user, d)
    return fid


def _subfolder(user: str, token: str, parent: str, title: str) -> str:
    """A folder for one video inside the Devinity folder (made once, then reused)."""
    d = _get(user)
    subs = d.get("subs") or {}
    fid = subs.get(title)
    if fid:
        try:
            _h, raw = _api("GET", f"https://www.googleapis.com/drive/v3/files/{fid}?fields=id,trashed", token)
            if not json.loads(raw).get("trashed"):
                return fid
        except Exception:  # noqa: BLE001
            pass
    _h, raw = _api("POST", "https://www.googleapis.com/drive/v3/files?fields=id", token,
                   {"name": title[:120], "mimeType": "application/vnd.google-apps.folder", "parents": [parent]})
    fid = json.loads(raw)["id"]
    d = _get(user)
    subs = d.get("subs") or {}
    subs[title] = fid
    d["subs"] = dict(list(subs.items())[-60:])       # remember the newest 60 video folders
    _put(user, d)
    return fid


def _place(user: str, token: str, folder_name: str) -> str:
    """The folder for this file. Google is asked about it at most every 10 minutes."""
    key = (user, _get(user).get("rt", ""), folder_name)
    with _MAKING.setdefault(user, threading.Lock()):
        hit = _FOLDERS.get(key)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        fid = _folder(user, token)
        if folder_name:
            fid = _subfolder(user, token, fid, folder_name)
        if len(_FOLDERS) > 3000:
            _FOLDERS.clear()
        _FOLDERS[key] = (time.time(), fid)
        return fid


def _forget(user: str) -> None:
    """Something went wrong: ask Google everything again next time."""
    _TOKENS.pop(user, None)
    for k in [k for k in list(_FOLDERS) if k[0] == user]:
        _FOLDERS.pop(k, None)


def upload(user: str, name: str, data: bytes, mime: str = "video/mp4", folder_name: str = "") -> dict:
    """Put one file in the member's Devinity folder (or in a folder for this video inside it). data = the bytes, or the path of a file.
    Returns {id, link, folder}."""
    try:
        token = _access(user)
        folder = _place(user, token, folder_name)
        size = os.path.getsize(data) if isinstance(data, str) else len(data)
        hdrs, _r = _api("POST", "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&fields=id,webViewLink",
                        token, {"name": name, "parents": [folder]}, {"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)})
        put = {"Content-Type": mime, "Content-Length": str(size)}
        if isinstance(data, str):
            with open(data, "rb") as f:
                _h, raw = _api("PUT", hdrs.get("Location"), token, f, put, timeout=900)
        else:
            _h, raw = _api("PUT", hdrs.get("Location"), token, data, put, timeout=900)
    except Exception:
        _forget(user)
        raise
    f = json.loads(raw)
    return {"id": f["id"], "link": f.get("webViewLink") or f"https://drive.google.com/file/d/{f['id']}/view",
            "folder": f"https://drive.google.com/drive/folders/{folder}"}


def upload_address(user: str, name: str, size: int, mime: str = "video/mp4", folder_name: str = "") -> str:
    """A one-time Google address for ONE file of this size: the member's own computer sends the file there, not through our server."""
    token = _access(user)
    folder = _folder(user, token)
    if folder_name:
        folder = _subfolder(user, token, folder, folder_name)
    hdrs, _r = _api("POST", "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&fields=id,webViewLink", token,
                    {"name": name, "parents": [folder]}, {"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)})
    return hdrs.get("Location") or ""


def download(user: str, file_id: str) -> bytes:
    """Read back a file the website saved in the member's Drive (the website can only see its own files)."""
    token = _access(user)
    _h, raw = _api("GET", f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(file_id)}?alt=media", token,
                   timeout=600)
    return raw


def folder_link(user: str) -> str:
    d = _get(user)
    return f"https://drive.google.com/drive/folders/{d['folder']}" if d.get("folder") else "https://drive.google.com/drive/my-drive"


def unlink(user: str) -> bool:
    """Owner action: remove the member's Drive link (and tell Google to cancel the key)."""
    d = _get(user)
    if not d.get("rt"):
        return False
    try:
        rt = _fernet().decrypt(d["rt"].encode()).decode()
        _post_form("https://oauth2.googleapis.com/revoke", {"token": rt})
    except Exception as e:  # noqa: BLE001  (already removed on Google's side is fine)
        log.info("drive revoke for %s: %s", user, e)
    _put(user, {"folder": "", "email": "", "rt": "", "at": 0})
    return True
