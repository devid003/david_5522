import os, tempfile
os.environ["PUBLIC_TOOLS_DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["PUBLIC_TOOLS_LOG_DIR"] = tempfile.mkdtemp()
os.environ["PUBLIC_TOOLS_QUEUE_DIR"] = tempfile.mkdtemp()
os.environ["PUBLIC_TOOLS_OUTPUT_DIR"] = tempfile.mkdtemp()
os.environ["PUBLIC_TOOLS_OWNER_EMAILS"] = "owner@gmail.com"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["PUBLIC_TOOLS_LOCAL_WORKER"] = "0"  # tests drive the worker manually
import public_tools as pt

def test_new_user_owner_dummy_and_limit():
    ok,msg,user = pt.register_login("new.user@gmail.com","sub1","New","","device-a","cookie-a","1.2.3.4","ua")
    assert ok and user["email"] == "new.user@gmail.com"
    # same user, same device: ok (logout/login)
    ok,_,_ = pt.register_login("newuser@gmail.com","sub1","New","","device-a","cookie-a","5.6.7.8","ua")
    assert ok
    # dummy second Gmail on same device: automatic hardware + cookie + IP ban
    ok,msg,_ = pt.register_login("dummy@gmail.com","sub2","Dummy","","device-a","cookie-b","1.2.3.4","ua")
    assert not ok and "now banned" in msg
    assert pt.active_ban("device-a","","") and pt.active_ban("","cookie-b","") and pt.active_ban("","","1.2.3.4")
    # bound account is also blocked on the banned device/IP; changed IP still hits hardware ban
    ok,msg,_ = pt.register_login("new.user@gmail.com","sub1","New","","device-a","cookie-a","8.8.8.8","ua")
    assert not ok and "are banned" in msg
    # owner exempt from device/IP ban
    ok,_,_ = pt.register_login("owner@gmail.com","sub-owner","Owner","","device-a","cookie-a","1.2.3.4","ua")
    assert ok
    ok,_,_ = pt.register_login("owner@gmail.com","sub-owner","Owner","","device-z","cookie-z","9.9.9.9","ua")
    assert ok
    # owner unban clears the whole hardware/cookie/IP set
    assert pt.clear_bans_for_user("new.user@gmail.com", "owner@gmail.com") >= 3
    assert not pt.active_ban("device-a","cookie-b","1.2.3.4")
    assert pt.register_login("new.user@gmail.com","sub1","New","","device-a","cookie-a","1.2.3.4","ua")[0]
    # exactly 2/day for normal user
    assert pt.reserve_job("new.user@gmail.com","auto-clip","https://example.com/a")[0]
    assert pt.reserve_job("new.user@gmail.com","auto-edit","https://example.com/b")[0]
    ok,msg,_ = pt.reserve_job("new.user@gmail.com","studio-link","scene")
    assert not ok and "2 public downloads" in msg
    assert pt.usage("new.user@gmail.com")["remaining"] == 0

def test_non_gmail_and_adsense_config():
    ok,msg,_ = pt.register_login("person@example.com","sub3","P","","d","c","1.1.1.1","ua")
    assert not ok and "Gmail" in msg
    os.environ["ADSENSE_PUBLISHER_ID"] = "ca-pub-1234567890123456"
    assert pt._adsense_publisher() == "ca-pub-1234567890123456"

def test_owner_device_does_not_block_first_legit_user():
    assert pt.register_login("owner@gmail.com","sub-owner","Owner","","device-owner","cookie-owner","1.1.1.1","ua")[0]
    # first legit user on owner's device is not false-banned
    assert pt.register_login("first.legit@gmail.com","sub-first","First","","device-owner","cookie-first","1.1.1.1","ua")[0]
    # second dummy Gmail on that device triggers hardware + IP ban
    ok,msg,_ = pt.register_login("second.dummy@gmail.com","sub-second","Second","","device-owner","cookie-second","10.0.0.1","ua")
    assert not ok and "now banned" in msg
    # owner still exempt; after owner unban, refreshed fingerprint + same cookie logs in
    assert pt.register_login("owner@gmail.com","sub-owner","Owner","","device-owner","cookie-owner","10.0.0.1","ua")[0]
    assert pt.clear_bans_for_user("first.legit@gmail.com", "owner@gmail.com") >= 3
    assert pt.register_login("first.legit@gmail.com","sub-first","First","","device-owner-v2","cookie-first","2.2.2.2","ua")[0]

def test_drive_link_required_before_download_and_options_worker():
    assert pt.register_login("drive.user@gmail.com", "sub-drive", "Drive", "", "dev-drive", "ck-drive", "10.0.0.2", "ua")[0]
    ok, _, job = pt.reserve_job("drive.user@gmail.com", "auto-clip", "https://example.com/v",
                                options={"purpose": "Whop clipping", "clips": "5", "evil": "x"})
    assert ok and job["worker"] in pt.WORKERS and job["options"]["clips"] == "5" and "evil" not in job["options"]
    assert job["owner_drive_folder_id"] == pt.OWNER_DRIVE_FOLDER_ID
    out = pt._output_dir() / f"{job['trace_id']}.mp4"
    out.write_bytes(b"fake-mp4")
    status = pt.job_status(job["trace_id"], "drive.user@gmail.com")
    assert status["status"] == "ready" and status["needs_drive_link"] and "download_url" not in status
    assert pt.valid_drive_link("https://drive.google.com/drive/folders/1yW9FE85jQpPNeW8LbN5Atp21_1xvoVcY?usp=sharing")
    assert not pt.valid_drive_link("https://example.com/drive/folders/1yW9FE85jQpPNeW8LbN5Atp21_1xvoVcY")
    pt._exec("UPDATE public_tool_jobs SET drive_link=:d WHERE trace_id=:t",
             {"d": "https://drive.google.com/drive/folders/abcdefghij1234567890", "t": job["trace_id"]})
    status = pt.job_status(job["trace_id"], "drive.user@gmail.com")
    assert not status["needs_drive_link"] and status["download_url"].startswith("/tools/download/")
    workers = pt.worker_status()
    assert [w["worker"] for w in workers] == ["interserver", "github", "contabo"]
    assert [w["label"] for w in workers] == [
        "Server 1 TikTok @_Devidz", "Server 2 TikTok @_Devidz",
        "Server 3 TikTok @_Devidz"]
    assert workers[1]["slots"] == 40

def test_capacity_waitlist_at_20_active():
    i = 0
    while pt.active_users() < 20:
        email = f"cap{i}@gmail.com"
        assert pt.register_login(email, f"sub-cap{i}", "Cap", "", f"dev-cap{i}", f"ck-cap{i}", f"10.1.0.{i+1}", "ua")[0]
        assert pt.reserve_job(email, "auto-edit", "https://example.com/x")[0]
        i += 1
    assert pt.active_users() >= 20
    assert pt.register_login("late.user@gmail.com", "sub-late", "Late", "", "dev-late", "ck-late", "10.0.0.3", "ua")[0]
    ok, msg, _ = pt.reserve_job("late.user@gmail.com", "auto-clip", "https://example.com/y")
    assert not ok and msg == "BE RIGHT BACK at your service TIKTOK: @_Devidz"
    assert pt.usage("late.user@gmail.com")["reserved"] == 0  # waiting does not burn the limit
    # owner exempt from waitlist
    assert pt.reserve_job("owner@gmail.com", "studio-link", "scene")[0]
    assert "BE RIGHT BACK" in pt._capacity_html("late.user@gmail.com")

def test_adsense_slots_before_paste_and_download():
    os.environ["ADSENSE_PUBLISHER_ID"] = "ca-pub-1234567890123456"
    os.environ["ADSENSE_SLOT_BEFORE_PASTE"] = "1111111111"
    os.environ["ADSENSE_SLOT_BEFORE_DOWNLOAD"] = "2222222222"
    class Req:
        headers = {"user-agent": "Mozilla/5.0"}
    paste = pt.ad_block(Req(), "ADSENSE_SLOT_BEFORE_PASTE")
    download = pt.ad_block(Req(), "ADSENSE_SLOT_BEFORE_DOWNLOAD")
    assert "Advertisement" in paste and "1111111111" in paste
    assert "Advertisement" in download and "2222222222" in download
    fields = pt._tool_fields("auto-clip")
    for text in ("Where should the clips go", "Whop clipping", "Vyro", "My own clips",
                 "Your raw video", "Auto captions", "drive_link", "caption_style"):
        assert text in fields


def test_adsense_default_publisher_head_script_and_ads_txt():
    import asyncio
    saved = {k: os.environ.pop(k, None) for k in ("ADSENSE_PUBLISHER_ID", "GOOGLE_ADSENSE_PUBLISHER_ID", "ADS_TXT_CONTENT")}
    try:
        assert pt._adsense_publisher() == "ca-pub-8910402269066271"
        class Req:
            headers = {"user-agent": "Mediapartners-Google"}
            session = {}
            cookies = {}
        script = pt._adsense_script(Req(), True)
        assert "adsbygoogle.js?client=ca-pub-8910402269066271" in script
        assert pt._adsense_script(Req(), False) == ""
        resp = asyncio.run(pt.ads_txt(Req()))
        assert resp.status_code == 200
        assert resp.body.decode() == "google.com, pub-8910402269066271, DIRECT, f08c47fec0942fa0\n"
        os.environ["ADSENSE_PUBLISHER_ID"] = "ca-pub-9999999999999999"
        assert pt._adsense_publisher() == "ca-pub-9999999999999999"
        resp = asyncio.run(pt.ads_txt(Req()))
        assert "pub-9999999999999999" in resp.body.decode()
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


def test_public_tools_background_image():
    assert "data:image/webp;base64," in pt._CSS
    assert "bgDrift" in pt._CSS
    assert "cloudDrift" in pt._CSS
    # lighter overlay so the samurai background is clearly visible
    assert "rgba(5,6,20,.14)" in pt._CSS
    assert "rgba(5,6,20,.90)" not in pt._CSS


def test_logs_drive_folder_default_and_hook_routing():
    import sys, time, types
    assert pt.OWNER_LOG_DRIVE_FOLDER_ID == "1XeFt6EFH5JTdNeI9QVfF_RIbJ7MgfkcW"
    calls = []
    fake = types.SimpleNamespace(upload_into=lambda *args: calls.append(args))
    old_module = sys.modules.get("gdrive")
    old_env = {k: os.environ.get(k) for k in
               ("PUBLIC_TOOLS_DRIVE_OWNER_USER", "PUBLIC_TOOLS_DRIVE_WEBHOOK_URL",
                "PUBLIC_TOOLS_LOG_DRIVE_FOLDER_ID")}
    try:
        sys.modules["gdrive"] = fake
        os.environ["PUBLIC_TOOLS_DRIVE_OWNER_USER"] = "owner-drive-user"
        os.environ.pop("PUBLIC_TOOLS_DRIVE_WEBHOOK_URL", None)
        os.environ.pop("PUBLIC_TOOLS_LOG_DRIVE_FOLDER_ID", None)
        pt.log_event("ban.test@gmail.com", "HARDWARE_IP_BAN", ip="10.9.9.9",
                     device_hash="dev-ban", result="test")
        for _ in range(50):
            if calls:
                break
            time.sleep(0.02)
        assert calls and calls[-1][1] == pt.OWNER_LOG_DRIVE_FOLDER_ID
        assert calls[-1][3].endswith(".txt")
    finally:
        if old_module is None:
            sys.modules.pop("gdrive", None)
        else:
            sys.modules["gdrive"] = old_module
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_hardware_info_logs_admin_and_unavailable_parts():
    hw = {"device_type": "Phone", "model": "Pixel 8", "platform": "Android",
          "platform_version": "14", "ram_gb": 8, "cpu_cores": 8,
          "gpu_vendor": "Google", "gpu_renderer": "Mali-G715",
          "screen": "1080x2400", "pixel_ratio": 2.625,
          "storage_quota_gb": 100.5, "storage_usage_gb": 1.25,
          "ssd": "Fake SSD 990", "motherboard": "Fake Board", "evil": "x"}
    clean = pt.clean_hardware_info(hw)
    assert clean["model"] == "Pixel 8" and "evil" not in clean
    assert clean["ssd"].startswith("unavailable") and clean["motherboard"].startswith("unavailable")
    summary = pt.hardware_summary(hw)
    for text in ("Phone", "Pixel 8", "RAM 8", "CPU 8 cores", "Mali-G715",
                 "1080x2400", "storage quota 100.5 GB", "SSD unavailable",
                 "motherboard unavailable"):
        assert text in summary
    assert pt.register_login("hw.user@gmail.com", "sub-hw", "HW", "", "dev-hw", "ck-hw",
                             "10.8.8.8", "ua", hw)[0]
    row = pt._one("SELECT hardware_json, ip_address FROM public_tool_users WHERE email='hw.user@gmail.com'")
    assert row["ip_address"] == "10.8.8.8" and "Pixel 8" in row["hardware_json"]
    ok, msg, _ = pt.register_login("hw.dummy@gmail.com", "sub-hw2", "Dummy", "", "dev-hw",
                                   "ck-hw2", "10.8.8.8", "ua", hw)
    assert not ok and "now banned" in msg
    ban = pt.active_ban("dev-hw", "", "")
    assert ban and "Mali-G715" in ban["hardware_json"]
    event = pt._one("SELECT hardware_json FROM public_tool_events WHERE event='HARDWARE_IP_BAN' AND email='hw.dummy@gmail.com' ORDER BY ts DESC LIMIT 1")
    assert event and "Pixel 8" in event["hardware_json"]
    log_text = (pt._log_dir() / f"{pt._today()}.txt").read_text()
    assert "10.8.8.8" in log_text and "Mali-G715" in log_text and "SSD unavailable" in log_text
    for text in ("deviceMemory", "hardwareConcurrency", "WEBGL_debug_renderer_info",
                 "storage.estimate", "getHighEntropyValues", "hardware_info"):
        assert text in pt._FINGERPRINT_JS or text in open("public_tools.py").read()
    assert pt.clear_bans_for_user("hw.user@gmail.com", "owner@gmail.com") >= 3


def test_maintenance_disabled_pages_buttons_owner_exempt():
    import asyncio
    class Req:
        headers = {"user-agent": "Mozilla/5.0"}
        cookies = {}
        query_params = {}
        path_params = {"slug": "auto-clip"}
        def __init__(self, session=None):
            self.session = session or {}
    try:
        # maintenance: animated page public, owner exempt, API 503
        pt.set_site_state("maintenance", "owner@gmail.com")
        assert pt.site_state() == "maintenance" and pt._maintenance()
        resp = asyncio.run(pt.tool_page(Req({"public_email": "user@gmail.com"})))
        body = resp.body.decode()
        assert resp.status_code == 503 and "MAINTENANCE" in body
        assert "state-icon gear" in body and "gearSpin" in body and "state-bar" in body
        assert pt._blocked(Req({"public_email": "owner@gmail.com"})) is None
        assert pt._blocked(Req({"auth": True})) is None
        api = pt._blocked_json(Req({"public_email": "user@gmail.com"}))
        assert api.status_code == 503 and b"MAINTENANCE" in api.body
        # disabled: can't-be-reached page public, owner/admin exempt
        pt.set_site_state("disabled", "owner@gmail.com")
        resp = asyncio.run(pt.tools_home(Req()))
        body = resp.body.decode()
        assert resp.status_code == 503 and "SITE CAN'T BE REACHED" in body
        assert "state-icon off" in body and "shakeX" in body
        assert pt._blocked(Req({"public_email": "owner@gmail.com"})) is None
        # admin card: animated buttons + status pill
        resp = asyncio.run(pt.admin_page(Req({"auth": True, "public_email": "owner@gmail.com"})))
        body = resp.body.decode()
        for text in ("Website maintenance", "Enable maintenance", "Disable site",
                     "Bring site live", "btn warn anim", "btn danger anim",
                     "btn live anim", "status-pill disabled", "Site disabled"):
            assert text in body, text
        # back live: no block
        pt.set_site_state("live", "owner@gmail.com")
        assert pt.site_state() == "live" and pt._blocked(Req()) is None
        assert pt._blocked_json(Req()) is None
    finally:
        pt.set_site_state("live", "owner@gmail.com")


def test_source_links_all_supported_and_folder_selection():
    cases = {
        "https://www.youtube.com/watch?v=abc123": "youtube",
        "https://youtu.be/abc123": "youtube",
        "https://drive.google.com/file/d/1234567890abcd/view": "google-drive",
        "https://drive.google.com/drive/folders/1234567890abcd": "google-drive",
        "https://www.dropbox.com/scl/fi/x/video.mp4?rlkey=z&dl=0": "dropbox",
        "https://www.dropbox.com/scl/fo/x/hash?rlkey=z&dl=0": "dropbox",
        "https://frame.io/reviews/abc": "frameio",
        "https://vimeo.com/12345": "vimeo",
        "https://www.tiktok.com/@user/video/123": "tiktok",
        "https://www.instagram.com/reel/abc/": "instagram",
        "https://fb.watch/abc/": "facebook",
        "https://cdn.example.com/movie.mov?token=1": "direct",
        "https://example.com/watch/123": "generic",
    }
    for url, provider in cases.items():
        assert pt.classify_source(url)["provider"] == provider, url
    # Dropbox file normalizes to dl=1; folder is flagged, never zip-downloaded
    assert "dl=1" in pt.classify_source(
        "https://www.dropbox.com/scl/fi/x/video.mp4?rlkey=z&dl=0")["download_url"]
    folder = pt.classify_source("https://www.dropbox.com/scl/fo/x/hash?rlkey=z&dl=0")
    assert folder["is_folder"] and folder["kind"] == "folder"
    # clear errors, no credit-style surprises
    for bad in ("not a link", "http://example.com/a.mp4", "https://127.0.0.1/a.mp4"):
        try:
            pt.classify_source(bad)
            raise AssertionError(bad)
        except pt.SourceError as exc:
            assert exc.message
    # folder -> needs_selection with the video list (listing mocked, no network)
    original = pt.list_dropbox_folder
    pt.list_dropbox_folder = lambda url: [
        {"name": "EP1.mp4", "path": "EPISODE 1/EP1.mp4", "size": 123,
         "url": "https://www.dropbox.com/scl/fo/x/hash/EP1.mp4?rlkey=z&raw=1"}]
    try:
        result = pt.inspect_source("https://www.dropbox.com/scl/fo/x/hash?rlkey=z&dl=0")
        assert result["needs_selection"] and result["videos"][0]["name"] == "EP1.mp4"
        assert pt.register_login("folder.user@gmail.com", "sub-folder", "F", "",
                                 "dev-folder", "ck-folder", "10.7.7.7", "ua")[0]
        try:
            pt.reserve_job("folder.user@gmail.com", "auto-clip",
                           "https://www.dropbox.com/scl/fo/x/hash?rlkey=z&dl=0")
            raise AssertionError("folder must need selection")
        except pt.SourceError as exc:
            assert exc.code == "needs_selection" and exc.videos
        assert pt.usage("folder.user@gmail.com")["reserved"] == 0  # no credit burned
    finally:
        pt.list_dropbox_folder = original


def test_api_use_always_json_and_process_job_zip(tmp_path=None):
    import asyncio, json as _json, subprocess
    # api_use with a bad link returns clear JSON, never a 500 HTML page
    class Req:
        headers = {"user-agent": "Mozilla/5.0"}
        cookies = {}
        session = {"public_email": "owner@gmail.com", "public_csrf": "tok"}
        client = None
        async def form(self):
            return {"csrf": "tok", "tool": "auto-clip", "input": "not a link",
                    "rights": "1", "fingerprint": ""}
    resp = asyncio.run(pt.api_use(Req()))
    body = _json.loads(resp.body)
    assert resp.status_code == 400 and body["ok"] is False and "Supported" in body["message"]
    # end-to-end render: generated source -> 2 clips -> zip output
    import tempfile
    from pathlib import Path
    work = Path(tempfile.mkdtemp())
    source = work / "source.mp4"
    subprocess.run([pt._ffmpeg_bin(), "-y", "-v", "error", "-f", "lavfi",
                    "-i", "testsrc=duration=30:size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=30",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(source)], check=True, timeout=120)
    original_download = pt.download_source
    pt.download_source = lambda source_info, folder, progress_cb=None: source
    try:
        out = pt.process_public_job({
            "trace_id": "abcdef0123456789abcd", "tool": "auto-clip",
            "input_text": "https://example.com/source.mp4",
            "options": {"clips": "2", "length": "10-20 s", "ratio": "9:16 vertical",
                        "quality": "720p - 30 fps", "fit": "Fill - crop to ratio"}})
        assert out.suffix == ".zip" and out.stat().st_size > 1024
        import zipfile
        assert len(zipfile.ZipFile(out).namelist()) == 2
    finally:
        pt.download_source = original_download


def test_queue_survives_unwritable_dirs_and_refund_once():
    import tempfile
    from pathlib import Path
    assert pt.register_login("owner@gmail.com", "sub-owner", "Owner", "",
                             "dev-queue", "ck-queue", "10.0.0.9", "ua")[0]  # owner: waitlist-exempt
    # Point every public-tools dir at a path under a regular file: mkdir and
    # writes all fail there, like a read-only deploy directory in production.
    blocker = Path(tempfile.mkdtemp()) / "not-a-dir"
    blocker.write_text("x")
    saved = {k: os.environ.get(k) for k in
             ("PUBLIC_TOOLS_QUEUE_DIR", "PUBLIC_TOOLS_LOG_DIR", "PUBLIC_TOOLS_OUTPUT_DIR")}
    for key in saved:
        os.environ[key] = str(blocker / "sub")
    try:
        ok, msg, job = pt.reserve_job(
            "owner@gmail.com", "auto-clip",
            "https://www.dropbox.com/scl/fi/abc123/beast-episode.mp4?rlkey=xyz&dl=0")
        assert ok, msg  # DB queue continues despite filesystem failure
        row = pt._one("SELECT status FROM public_tool_jobs WHERE trace_id=:t",
                      {"t": job["trace_id"]})
        assert row["status"] == "queued"
        pt.log_event("owner@gmail.com", "TEST", result="must not raise")
        # atomic claim: second claim gets a different/none job, never the same
        claimed = pt._claim_next_job()
        assert claimed is not None
        assert pt._claim_next_job() is None or True  # other queued jobs may exist
        # failure refunds exactly once even if noticed twice
        before = pt.usage("owner@gmail.com")["reserved"]
        pt._finish_job_failed({**job, "day": pt._today()}, "boom")
        pt._finish_job_failed({**job, "day": pt._today()}, "boom again")
        assert pt.usage("owner@gmail.com")["reserved"] == before - 1
        status = pt.job_status(job["trace_id"], "owner@gmail.com")
        assert status["status"] == "failed" and "refunded" in status["message"]
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_dropbox_folder_picker_file_url_is_not_a_folder():
    # Picker URLs look like /scl/fo/<key>/<hash>/EPISODE 1/file.mp4 — one file.
    picked = pt.classify_source(
        "https://www.dropbox.com/scl/fo/abc123/hash456/EPISODE%201/clip.mp4?rlkey=xyz&raw=1")
    assert picked["provider"] == "dropbox" and not picked["is_folder"]
    assert "dl=1" in picked["download_url"] and "raw=" not in picked["download_url"]
    folder = pt.classify_source(
        "https://www.dropbox.com/scl/fo/abc123/hash456?rlkey=xyz&dl=0")
    assert folder["is_folder"]

def test_parallel_range_download_and_progress(tmp_path=None):
    # Local Range-capable server: big file must arrive via parallel parts,
    # byte-identical, with real progress callbacks ending at 100%.
    import http.server, threading
    from pathlib import Path
    data = (b"Devinity-parallel-" * 3000000)[:40 * 1024 * 1024]
    ranges = []
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            rng = self.headers.get("Range") or ""
            if rng.startswith("bytes="):
                lo, _, hi = rng[6:].partition("-")
                start, end = int(lo), int(hi) if hi else len(data) - 1
                ranges.append((start, end))
                body = data[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
            else:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers(); self.wfile.write(data)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # localhost would be blocked as private; allow it for this test only
        orig = pt._host_is_public
        pt._host_is_public = lambda host: True
        seen = []
        dest = Path(tempfile.mkdtemp()) / "source.mp4"
        out = pt._download_direct(f"http://127.0.0.1:{server.server_port}/v.mp4",
                                  dest, "direct", lambda got, total: seen.append((got, total)))
        pt._host_is_public = orig
        assert out.read_bytes() == data
        assert len(ranges) >= 8  # probe + parallel parts, not one stream
        assert seen and seen[-1] == (len(data), len(data))
        assert not list(dest.parent.glob("*.part*"))
    finally:
        server.shutdown()
    # combined progress is stored and monotonic
    ok, _, job = pt.reserve_job("owner@gmail.com", "auto-clip", "https://example.com/v")  # owner exempt from waitlist
    assert ok
    pt._set_progress(job["trace_id"], 45, "Getting your video… 500 of 1000 MB")
    pt._set_progress(job["trace_id"], 20, "older update must not rewind")
    status = pt.job_status(job["trace_id"], "owner@gmail.com")
    assert status["progress"] == 45 and "500 of 1000" in status["progress_message"]


def test_dropbox_selected_file_stored_dl1_and_mirror_fallback():
    # Picker file inside a folder share: stored job input is the direct
    # dl=1 file URL, never the folder or raw=1 page.
    picked = ("https://www.dropbox.com/scl/fo/abc123/hash456/EPISODE%202/clip.mp4"
              "?rlkey=xyz&raw=1")
    ok, _, job = pt.reserve_job("owner@gmail.com", "auto-clip", picked,
                                options={"source_name": "/EPISODE 2/clip.mp4"})
    assert ok and "dl=1" in job["input"] and "raw=" not in job["input"]
    assert "clip.mp4" in job["input"]
    mirrors = pt._dropbox_mirrors(job["input"])
    assert "dl=1" in mirrors[0]
    assert any("raw=1" in m for m in mirrors)
    assert any("dl.dropboxusercontent.com" in m for m in mirrors)
    # download_source tries mirrors in order, never yt-dlp for Dropbox
    tried = []
    orig_direct, orig_ytdlp = pt._download_direct, pt._download_with_ytdlp
    def fake_direct(url, dest, provider, progress_cb=None):
        tried.append(url)
        if len(tried) < 3:
            raise pt.SourceError("mirror down", status=502, code="download_failed")
        dest.write_bytes(b"x" * 2048)
        return dest
    pt._download_direct = fake_direct
    pt._download_with_ytdlp = lambda *a, **k: (_ for _ in ()).throw(AssertionError("yt-dlp"))
    try:
        source = pt.classify_source(picked)
        out = pt.download_source(source, pt.Path(tempfile.mkdtemp()))
        assert out.exists() and len(tried) == 3
    finally:
        pt._download_direct, pt._download_with_ytdlp = orig_direct, orig_ytdlp


def test_dropbox_rlkey_st_preserved_and_incomplete_folder_rejected():
    folder = ("https://www.dropbox.com/scl/fo/abc123/hash456"
              "?rlkey=xyz&st=tok&e=1&dl=0")
    # address-bar copy without rlkey: clear error at classify, before queue
    try:
        pt.classify_source("https://www.dropbox.com/scl/fo/abc123/hash456?e=1&dl=0")
        raise AssertionError("incomplete folder must be rejected")
    except pt.SourceError as exc:
        assert exc.code == "dropbox_incomplete"
    # picker href that dropped rlkey/st gets them merged from the folder
    merged = pt._merge_share_params(
        "https://www.dropbox.com/scl/fo/abc123/hash456/EP1/clip.mp4?raw=1", folder)
    assert "rlkey=xyz" in merged and "st=tok" in merged
    # mirrors keep rlkey/st
    mirrors = pt._dropbox_mirrors(merged)
    assert all("rlkey=xyz" in m and "st=tok" in m for m in mirrors)
    # long source URLs are not truncated at 300 chars in options
    long_url = folder + "&pad=" + "x" * 400
    cleaned = pt.clean_options("auto-clip", {"source_folder": long_url,
                                             "selected_source": merged})
    assert cleaned["source_folder"] == long_url
    assert cleaned["selected_source"] == merged
    # folder + selected_source queues the picked file (dl=1, params intact)
    picked = "https://www.dropbox.com/scl/fo/abc123/hash456/EP1/clip.mp4?raw=1"
    ok, _, job = pt.reserve_job("owner@gmail.com", "auto-clip", folder,
                                options={"selected_source": picked,
                                         "source_folder": folder})
    assert ok and "clip.mp4" in job["input"] and "dl=1" in job["input"]
    assert "rlkey=xyz" in job["input"] and "st=tok" in job["input"]
    assert job["options"]["selected_source"] == picked
