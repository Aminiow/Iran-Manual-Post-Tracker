import os, test_app
core = test_app.core

def test_guest_upgrade_and_bot_secret():
    c = core.app.test_client()
    env = {"REMOTE_ADDR": "10.0.0.9"}
    assert c.post("/guest", data={"new": "1"}, environ_base=env).status_code == 200
    with c.session_transaction() as s:
        gid = s["uid"]  # this test's own guest, not one left by another test
    core.X("INSERT INTO parcels(user_id,tracking_number,created_at) VALUES(?,?,?)", gid, "1" * 20, core.ts())
    c.post("/register", data=dict(username="sara", full_name="S", contact="s@b.co", password="password1", password2="password1"), environ_base=env)
    uid = core.Q("SELECT id FROM users WHERE username='sara'", one=True)[0]
    assert core.Q("SELECT user_id FROM parcels WHERE tracking_number=?", "1" * 20, one=True)[0] == uid
    assert not core.Q("SELECT 1 FROM guests WHERE user_id=?", gid, one=True)
    os.environ["BOT_SECRET"] = "x" * 20
    assert c.post("/api/bot/list", json={"tg_id": 1}, environ_base=env).status_code == 403
