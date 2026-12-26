import test_full
core = test_full.core

def test_forgot_codes_settings(monkeypatch):
    c = test_full.client("uiuser", "10.6.0.1")
    c.post("/logout")
    assert 'name="contact"' in c.get("/forgot").get_data(as_text=True)
    c.post("/login", data={"username": "uiuser", "password": "password1"})
    monkeypatch.setenv("BOT_USERNAME", "x_bot")
    links = {c.post("/telegram").headers["Location"] for _ in range(3)}
    assert len(links) == 1
    assert c.get("/admin/settings").status_code == 403
    assert c.post("/account/time", data={"offset": "+03:30", "cal": "g"}).status_code == 302
    assert c.get("/api/live").get_json()["ok"]
    monkeypatch.delenv("CAPTCHA_OFF")
    c.post("/logout")
    assert c.post("/login", data={"username": "uiuser", "password": "password1"}).status_code == 400
