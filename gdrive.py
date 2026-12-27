"""Members link their own Google Drive (official Google sign-in, 'drive.file' permission only).
Finished videos are saved to THEIR Drive in a "Devinity" folder, so the website keeps no video files.
Auto clip can save in another folder: the member pastes its link and allows that one folder on Google's own page.

The 'drive.file' permission only lets the website see files it made itself and a folder the member picked
(the folder, not the files that were already in it), never the member's other files.
The member's Drive key (refresh token) is stored encrypted.
"""
import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import db

log = logging.getLogger("gdrive")
FILES = "https://www.googleapis.com/auth/drive.file"
SCOPES = "openid email " + FILES
FOLDER = "Devinity"
FOLDER_MIME = "application/vnd.google-apps.folder"
API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&supportsAllDrives=true&fields=id,webViewLink"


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
    h = d.get("home") or {}
    return {"linked": bool(d.get("rt")), "email": d.get("email", ""), "folder": d.get("folder", ""),
            "ready": ready(), "at": d.get("at", 0),
            "home": h.get("name", ""), "home_link": f"https://drive.google.com/drive/folders/{h['id']}" if h.get("id") else "",
            "flat": bool(h.get("flat")), "lost": d.get("lost", "")}


def auth_url(redirect: str, state: str) -> str:
    cid, _ = client()
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
        "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": state})


def pick_url(redirect: str, state: str, folder: str = "", email: str = "") -> str:
    """Google's own page where the member allows ONE folder. Google opens its folder list only when 'drive.file' is asked alone."""
    cid, _ = client()
    q = {"client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": FILES, "access_type": "offline",
         "prompt": "consent", "trigger_onepick": "true", "allow_folder_selection": "true", "state": state}
    q.update({"file_ids": folder} if folder else {"mimetypes": FOLDER_MIME})      # only the pasted folder, or every folder they have
    if email:
        q["login_hint"] = email
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(q)


def folder_id(link: str) -> str:
    """The folder's ID in a pasted Google Drive link ('' = this is not a folder link)."""
    t = (link or "").strip()
    m = re.search(r"/folders/([\w-]{10,120})", t, re.A)
    if m:
        return m.group(1)
    if re.search(r"drive\.google\.com/(?:\S*/)?(?:open|\w*folderview)\?", t):
        t = (urllib.parse.parse_qs(urllib.parse.urlsplit(t).query).get("id") or [""])[0]
    return t if re.fullmatch(r"[\w-]{19,120}", t, re.A) else ""


def _post_form(url: str, data: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def _swap(code: str, redirect: str) -> tuple:
    """Google's one-time code -> the keys. Returns (keys, what went wrong)."""
    cid, sec = client()
    try:
        return _post_form("https://oauth2.googleapis.com/token", {
            "code": code, "client_id": cid, "client_secret": sec, "redirect_uri": redirect, "grant_type": "authorization_code"}), ""
    except urllib.error.HTTPError as e:
        return {}, f"Google said no ({e.code}). Try again."
    except Exception as e:  # noqa: BLE001
        return {}, f"Couldn't reach Google ({type(e).__name__})."


def finish(user: str, code: str, redirect: str) -> tuple:
    """Swap Google's code for the member's Drive key. Returns (ok, message)."""
    tok, bad = _swap(code, redirect)
    if bad:
        return False, bad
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
    with _lock(user):
        d = _get(user)
        if (d.get("email") or "").lower() != email.lower():      # another Google account: the chosen folder was in the old one
            d.pop("home", None)
            d.pop("lost", None)
        d.update({"rt": _fernet().encrypt(rt.encode()).decode(), "email": email, "at": int(time.time()), "folder": ""})
        _put(user, d)
    _forget(user)
    return True, email


def finish_pick(user: str, code: str, redirect: str, picked: str, want: str = "") -> tuple:
    """Back from Google's folder page: from now on the member's Auto clips go to the folder they allowed. Returns (ok, folder name or message)."""
    tok, bad = _swap(code, redirect)
    if bad:
        return False, bad
    key = tok.get("access_token") or ""
    if not key or "drive.file" not in (tok.get("scope") or ""):
        return False, "Google Drive was not allowed. Try again and press Continue on Google's page."
    who = ""
    try:
        _h, raw = _api("GET", "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)", key)
        who = (json.loads(raw).get("user") or {}).get("emailAddress", "")
    except Exception as e:  # noqa: BLE001
        log.info("drive about for %s: %s", user, str(e)[:120])
    st = status(user)
    have = st["email"] if st["linked"] else ""
    if who and have and who.lower() != have.lower():
        return False, f"You picked the folder with {who}, but the Google account linked here is {have}. Try again and choose {have} on Google's page."
    ids = [x for x in (picked or "").split(",") if re.fullmatch(r"[\w-]{10,120}", x.strip(), re.A)] or ([want] if want else [])
    if not ids:
        return False, "No folder was selected. Try again: tap the folder on Google's page, then press Select."
    state, msg = use_folder(user, ids[0].strip(), key)
    if state == "ask":
        return False, "Google didn't open that folder to the website. Try again: tap the folder on Google's page, then press Select."
    if state != "ok":
        return False, msg
    if tok.get("refresh_token"):                                 # the newest key surely opens this folder
        with _lock(user):
            d = _get(user)
            d.update({"rt": _fernet().encrypt(tok["refresh_token"].encode()).decode(), "email": who or have, "at": int(time.time())})
            _put(user, d)
        _forget(user)
    return True, msg


_TOKENS: dict = {}               # user -> (which link, good until, token): several files of one video need only one sign-in
_FOLDERS: dict = {}              # (user, which link, chosen folder, folder name) -> (checked at, id)
_MAKING: dict = {}               # one at a time for each member, so two uploads never make the same folder twice


def _lock(user: str) -> threading.Lock:
    return _MAKING.setdefault(user, threading.Lock())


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
            _h, raw = _api("GET", f"{API}/{d['folder']}?fields=id,trashed", token)
            if not json.loads(raw).get("trashed"):
                return d["folder"]
        except Exception:  # noqa: BLE001
            pass
    _h, raw = _api("POST", API + "?fields=id", token, {"name": FOLDER, "mimeType": FOLDER_MIME})
    fid = json.loads(raw)["id"]
    d["folder"] = fid
    _put(user, d)
    return fid


def _look(token: str, fid: str) -> dict:
    """What Google says about one folder. One the member never allowed answers "not found"."""
    _h, raw = _api("GET", f"{API}/{urllib.parse.quote(fid)}?supportsAllDrives=true&fields=id,name,mimeType,trashed,capabilities(canAddChildren)", token)
    return json.loads(raw)


def _closed(e: Exception) -> bool:
    """Google has no such folder for us (gone, or not allowed). Anything else is a hiccup and worth another try."""
    t = str(e)
    return t.startswith("Google Drive 404") or (t.startswith("Google Drive 403") and not re.search(r"limit|quota", t, re.I))


def _unusable(f: dict) -> str:
    """'' = clips can be saved in it, else what to tell the member."""
    if f.get("mimeType") != FOLDER_MIME:
        return "That is a file, not a folder. Open the folder in Google Drive and copy its link."
    if f.get("trashed"):
        return "That folder is in the trash. Restore it in Google Drive, or choose another folder."
    if not (f.get("capabilities") or {}).get("canAddChildren", True):
        return "You can only view that folder. Ask its owner to make you an Editor, or choose another folder."
    return ""


def use_folder(user: str, fid: str, token: str = "") -> tuple:
    """Save the member's Auto clips in this folder from now on. Returns ("ok", its name), ("no", why not),
    or ("ask", "") when the member must allow it on Google's page first."""
    try:
        f = _look(token or _access(user), fid)
    except Exception as e:  # noqa: BLE001
        if _closed(e):
            return "ask", ""
        return "no", f"Google didn't answer ({str(e)[:80]}). Try again in a minute."
    bad = _unusable(f)
    if bad:
        return "no", bad
    name = (f.get("name") or "My folder")[:120]
    with _lock(user):
        d = _get(user)
        d["home"] = {"id": f["id"], "name": name, "flat": bool((d.get("home") or {}).get("flat"))}
        d.pop("lost", None)
        d.pop("lost_new", None)
        _put(user, d)
    _forget_folders(user)
    return "ok", name


def use_default(user: str) -> None:
    """Auto clips go to the Devinity folder again."""
    with _lock(user):
        d = _get(user)
        d.pop("home", None)
        d.pop("lost", None)
        d.pop("lost_new", None)
        _put(user, d)
    _forget_folders(user)


def set_flat(user: str, flat: bool) -> None:
    """The chosen folder: all clips straight in it, or one folder for each video inside it."""
    with _lock(user):
        d = _get(user)
        if d.get("home"):
            d["home"]["flat"] = bool(flat)
            _put(user, d)


def where(user: str, own: bool = False) -> str:
    """The name of the folder that files go to (own = Auto clip, which has its own choice)."""
    return (status(user)["home"] if own else "") or FOLDER


def lost_now(user: str) -> str:
    """The name of a chosen folder that just stopped working ('' = nothing to say). Said once."""
    with _lock(user):
        d = _get(user)
        if not d.pop("lost_new", None):
            return ""
        _put(user, d)
        return d.get("lost", "")


def _home(user: str, token: str) -> str:
    """The folder the member chose for Auto clips, if clips can still be saved in it ('' = use the Devinity folder)."""
    h = _get(user).get("home") or {}
    if not h.get("id"):
        return ""
    f = {}
    try:
        f = _look(token, h["id"])
        bad = _unusable(f)
    except Exception as e:  # noqa: BLE001
        if not _closed(e):
            raise                                    # Google is busy: try again, never spread the clips over two folders
        bad = "gone"
    d = _get(user)
    if bad:
        d.pop("home", None)
        d.update({"lost": h.get("name") or "your folder", "lost_new": 1})
        _put(user, d)
        return ""
    if f.get("name") and f["name"][:120] != h.get("name"):                 # renamed in Google Drive
        d["home"] = {**h, "name": f["name"][:120]}
        _put(user, d)
    return h["id"]


def _subfolder(user: str, token: str, parent: str, title: str) -> str:
    """A folder for one video inside the Devinity folder or the chosen folder (made once, then reused)."""
    d = _get(user)
    key = title if parent == d.get("folder") else f"{parent}/{title}"
    fid = (d.get("subs") or {}).get(key)
    if fid:
        try:
            _h, raw = _api("GET", f"{API}/{fid}?supportsAllDrives=true&fields=id,trashed", token)
            if not json.loads(raw).get("trashed"):
                return fid
        except Exception:  # noqa: BLE001
            pass
    _h, raw = _api("POST", API + "?supportsAllDrives=true&fields=id", token, {"name": title[:120], "mimeType": FOLDER_MIME, "parents": [parent]})
    fid = json.loads(raw)["id"]
    d = _get(user)
    subs = d.get("subs") or {}
    subs[key] = fid
    d["subs"] = dict(list(subs.items())[-60:])       # remember the newest 60 video folders
    _put(user, d)
    return fid


def _place(user: str, token: str, folder_name: str, own: bool = False) -> str:
    """The folder for this file. Google is asked about it at most every 10 minutes."""
    with _lock(user):
        d = _get(user)
        key = (user, d.get("rt", ""), (d.get("home") or {}).get("id", "") if own else "", folder_name)
        hit = _FOLDERS.get(key)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        home = _home(user, token) if own else ""
        fid = home or _folder(user, token)
        if own and not home:                         # (the chosen folder just turned out to be gone: this is the Devinity folder)
            key = (user, key[1], "", folder_name)
        if folder_name:
            fid = _subfolder(user, token, fid, folder_name)
        if len(_FOLDERS) > 3000:
            _FOLDERS.clear()
        _FOLDERS[key] = (time.time(), fid)
        return fid


def _forget(user: str) -> None:
    """Something went wrong: ask Google everything again next time."""
    _TOKENS.pop(user, None)
    _forget_folders(user)


def _forget_folders(user: str) -> None:
    for k in [k for k in list(_FOLDERS) if k[0] == user]:
        _FOLDERS.pop(k, None)


def upload(user: str, name: str, data: bytes, mime: str = "video/mp4", folder_name: str = "", own: bool = False) -> dict:
    """Put one file in the member's Devinity folder (own = in the folder they chose for Auto clips), or in a folder for this video
    inside it. data = the bytes, or the path of a file. Returns {id, link, folder}."""
    try:
        token = _access(user)
        folder = _place(user, token, folder_name, own)
        size = os.path.getsize(data) if isinstance(data, str) else len(data)
        hdrs, _r = _api("POST", UPLOAD, token, {"name": name, "parents": [folder]}, {"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)})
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


def upload_into(user: str, folder_id: str, sub_name: str, name: str, data: bytes, mime: str) -> dict:
    """Put one file in a folder the owner allowed on Google's page (drive.file), in a subfolder named sub_name."""
    try:
        token = _access(user)
        folder = _subfolder(user, token, folder_id, sub_name) if sub_name else folder_id
        hdrs, _r = _api("POST", UPLOAD, token, {"name": name, "parents": [folder]}, {"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(len(data))})
        _h, raw = _api("PUT", hdrs.get("Location"), token, data, {"Content-Type": mime, "Content-Length": str(len(data))}, timeout=300)
    except Exception:
        _forget(user)
        raise
    f = json.loads(raw)
    return {"id": f["id"], "link": f.get("webViewLink") or f"https://drive.google.com/file/d/{f['id']}/view",
            "folder": f"https://drive.google.com/drive/folders/{folder}"}


def delete_file(user: str, file_id: str) -> None:
    """Delete a file the website itself made in the linked Drive (drive.file)."""
    _api("DELETE", f"{API}/{urllib.parse.quote(file_id)}?supportsAllDrives=true", _access(user))


def upload_address(user: str, name: str, size: int, mime: str = "video/mp4", folder_name: str = "") -> str:
    """A one-time Google address for ONE file of this size: the member's own computer sends the file there, not through our server."""
    token = _access(user)
    folder = _folder(user, token)
    if folder_name:
        folder = _subfolder(user, token, folder, folder_name)
    hdrs, _r = _api("POST", UPLOAD, token, {"name": name, "parents": [folder]}, {"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)})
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
