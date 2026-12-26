import pathlib, jinja2, test_full
core = test_full.core
ROOT = pathlib.Path(__file__).resolve().parent.parent

def test_templates_parse():
    for p in (ROOT / "templates").glob("*.html"):
        jinja2.Environment().parse(p.read_text(encoding="utf-8"))

def test_pages_open():
    c = test_full.client("final", "10.4.0.1")
    for url in ("/", "/account", "/notifications", "/docs", "/docs/more", "/telegram", "/mybot", "/guest"):
        assert c.get(url).status_code == 200, url

def test_own_bot_access(monkeypatch):
    monkeypatch.setenv("BOT_SECRET", "s" * 20)
    c = test_full.client("owner2", "10.4.0.2")
    uid = core.Q("SELECT id FROM users WHERE username='owner2'", one=True)[0]
    core.X("INSERT INTO own_bots VALUES(?,?,?)", uid, "token", "@someone")
    call = lambda act, tg, arg="": c.post(f"/api/bot/{act}", json={"tg_id": tg, "arg": arg, "uid": uid}, headers={"X-Bot-Secret": "s" * 20})
    assert call("claim", 555, "someone").status_code == 200
    assert call("list", 555).get_json()["ok"]
    assert not call("list", 556).get_json()["ok"]
    assert call("unlink", 555).status_code == 404

def test_guest_limit(monkeypatch):
    monkeypatch.setattr(core, "start_tracking", lambda *a, **k: True)
    c = core.app.test_client()
    c.environ_base["REMOTE_ADDR"] = "10.4.0.3"
    c.post("/guest", data={"new": "1"})
    codes = [c.post("/api/parcels", json={"tracking_number": str(i).zfill(20)}).status_code for i in range(11)]
    assert codes[-1] == 429 and codes[0] == 200
