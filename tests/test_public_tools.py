import os, tempfile
os.environ["PUBLIC_TOOLS_DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["PUBLIC_TOOLS_LOG_DIR"] = tempfile.mkdtemp()
os.environ["PUBLIC_TOOLS_QUEUE_DIR"] = tempfile.mkdtemp()
os.environ["PUBLIC_TOOLS_OUTPUT_DIR"] = tempfile.mkdtemp()
os.environ["PUBLIC_TOOLS_OWNER_EMAILS"] = "owner@gmail.com"
os.environ["SECRET_KEY"] = "test-secret"
import public_tools as pt

def test_new_user_owner_dummy_and_limit():
    ok,msg,user = pt.register_login("new.user@gmail.com","sub1","New","","device-a","cookie-a","1.2.3.4","ua")
    assert ok and user["email"] == "new.user@gmail.com"
    # same user, same device: ok (logout/login)
    ok,_,_ = pt.register_login("newuser@gmail.com","sub1","New","","device-a","cookie-a","5.6.7.8","ua")
    assert ok
    # dummy second Gmail on same device: blocked, first account not locked
    ok,msg,_ = pt.register_login("dummy@gmail.com","sub2","Dummy","","device-a","cookie-b","1.2.3.4","ua")
    assert not ok and "already has" in msg
    assert not pt._one("SELECT locked FROM public_tool_users WHERE email='new.user@gmail.com'")["locked"]
    # owner exempt from device lock
    ok,_,_ = pt.register_login("owner@gmail.com","sub-owner","Owner","","device-a","cookie-a","1.2.3.4","ua")
    assert ok
    ok,_,_ = pt.register_login("owner@gmail.com","sub-owner","Owner","","device-z","cookie-z","9.9.9.9","ua")
    assert ok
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
    # but a second dummy Gmail on that device is blocked (1 account per device)
    ok,msg,_ = pt.register_login("second.dummy@gmail.com","sub-second","Second","","device-owner","cookie-second","1.1.1.1","ua")
    assert not ok and "already has" in msg
    # same legit user with refreshed fingerprint but same device cookie still logs in
    assert pt.register_login("first.legit@gmail.com","sub-first","First","","device-owner-v2","cookie-first","2.2.2.2","ua")[0]

def test_drive_link_required_before_download_and_options_worker():
    assert pt.register_login("drive.user@gmail.com", "sub-drive", "Drive", "", "dev-drive", "ck-drive", "1.1.1.1", "ua")[0]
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
        assert pt.register_login(email, f"sub-cap{i}", "Cap", "", f"dev-cap{i}", f"ck-cap{i}", "1.1.1.1", "ua")[0]
        assert pt.reserve_job(email, "auto-edit", "https://example.com/x")[0]
        i += 1
    assert pt.active_users() >= 20
    assert pt.register_login("late.user@gmail.com", "sub-late", "Late", "", "dev-late", "ck-late", "1.1.1.1", "ua")[0]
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
