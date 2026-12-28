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
