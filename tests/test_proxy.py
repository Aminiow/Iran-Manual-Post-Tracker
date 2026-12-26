import os, test_full, test_bot
core = test_full.core

def test_proxy_manager_and_report():
    assert test_bot.bot.proxy_args("socks5://u:p@h:1")["proxy"] == ("socks5", "h", 1, True, "u", "p")
    c = core.app.test_client()
    with c.session_transaction() as s:
        s["uid"] = core.Q("SELECT id FROM users WHERE role='owner'", one=True)[0]
    assert c.post("/admin/proxies", data={"do": "add", "url": "socks5://1.2.3.4:1080"}).status_code == 302
    assert c.post("/admin/proxies", data={"do": "add", "url": "bad"}).status_code == 200
    head = {"X-Bot-Secret": os.environ["BOT_SECRET"]}
    pid = c.post("/api/botctl/config", json={}, headers=head).get_json()["proxies"][0]["id"]
    c.post("/api/botctl/report", json={"pings": {pid: 120}, "active": pid, "username": "my_bot"}, headers=head)
    assert "120 ms" in c.get("/admin/proxies").get_data(as_text=True)
    assert core.Q("SELECT v FROM settings WHERE k='BOT_USERNAME'", one=True)[0] == "my_bot"
    assert c.post("/api/botctl/config", json={}).status_code == 403
