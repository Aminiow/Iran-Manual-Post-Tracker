import os, sys, tempfile
os.environ.update(DB_PATH=tempfile.mktemp(), HOURLY_DISABLED="1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as core

def test_account_and_notifications():
    c = core.app.test_client()
    c.post("/register", data=dict(username="ali", full_name="Ali", contact="a@b.co", password="password1", password2="password1"))
    for url in ("/", "/account", "/notifications", "/admin", "/admin/users", "/docs"):
        assert c.get(url).status_code == 200, url
    assert c.post("/api/notifications/log", json={"title": "t", "ok": False, "why": "browser"}).status_code == 200
    assert "ارسال نشد" in c.get("/notifications").get_data(as_text=True)
    c.post("/logout")
    assert c.post("/login", data=dict(username="a@b.co", password="password1")).status_code == 302

def test_login_ban():
    c = core.app.test_client()
    codes = [c.post("/login", data=dict(username="x", password="y")).status_code for _ in range(6)]
    assert codes[-1] == 429
