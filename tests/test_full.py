import os, re, test_app
core = test_app.core

def client(name, ip):
    c = core.app.test_client()
    c.environ_base["REMOTE_ADDR"] = ip
    c.post("/register", data=dict(username=name, full_name=name, contact=f"{name}@b.co", password="password1", password2="password1"))
    return c

def test_parcels_api(monkeypatch):
    monkeypatch.setattr(core, "start_tracking", lambda *a, **k: True)
    a, b = client("parc1", "10.1.0.1"), client("parc2", "10.1.0.2")
    r = a.post("/api/parcels", json={"tracking_number": "2" * 20})
    pid = r.get_json()["parcel_id"]
    assert a.post("/api/parcels", json={"tracking_number": "2" * 20}).status_code == 409
    assert a.post("/api/parcels", json={"tracking_number": "abc"}).status_code == 400
    for url in (f"/parcel/{pid}", f"/api/parcels/{pid}", f"/api/parcels/{pid}/card"):
        assert a.get(url).status_code == 200, url
    assert b.get(f"/api/parcels/{pid}").status_code == 404
    assert b.get("/admin").status_code == 403
    assert a.delete(f"/api/parcels/{pid}").status_code == 200

def test_bot_flow(monkeypatch):
    monkeypatch.setattr(core, "start_tracking", lambda *a, **k: True)
    monkeypatch.setenv("BOT_SECRET", "s" * 20)
    c = client("botu", "10.1.0.3")
    monkeypatch.setenv("BOT_USERNAME", "x_bot")
    assert c.post("/telegram").status_code == 302
    code = core.Q("SELECT code FROM tg_codes WHERE code IS NOT NULL", one=True)[0]
    call = lambda act, arg="": c.post(f"/api/bot/{act}", json={"tg_id": 77, "arg": arg}, headers={"X-Bot-Secret": "s" * 20}).get_json()
    assert call("link", code)["ok"]
    assert not call("link", code)["ok"]
    n = "3" * 20
    call("add", n)
    assert n in call("list")["text"]
    call("show", n)
    call("remove", n)
    assert n not in call("list")["text"]
    call("password", "newpassword1")
    call("unlink")
    assert not call("list")["ok"]

def test_confirm_and_reset(capsys):
    c = client("mailu", "10.1.0.4")
    tok = re.search(r"/confirm/([\w-]+)", capsys.readouterr().out).group(1)
    assert c.get(f"/confirm/{tok}").status_code == 200
    assert c.get(f"/confirm/{tok}").status_code == 400
    c.post("/logout")
    c.post("/forgot", data={"username": "mailu", "contact": "mailu@b.co"})
    tok = re.search(r"/reset/([\w-]+)", capsys.readouterr().out).group(1)
    c.post(f"/reset/{tok}", data={"password": "another123", "password2": "another123"})
    assert c.post("/login", data={"username": "mailu", "password": "another123"}).status_code == 302
