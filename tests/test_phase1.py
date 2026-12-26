import test_full

def test_account_and_history():
    c = test_full.client("phase1", "10.2.0.1")
    page = c.get("/account").get_data(as_text=True)
    assert "ربات سایت" in page and "تأیید نشده" in page
    c.post("/api/notifications/log", json={"title": "x", "ok": False, "why": "browser"})
    assert "ارسال نشد" in c.get("/notifications?f=0").get_data(as_text=True)
    assert c.post("/notifications/clear").status_code == 302
    assert "ارسال نشد" not in c.get("/notifications?f=0").get_data(as_text=True)
