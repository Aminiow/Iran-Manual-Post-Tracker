import test_app
core = test_app.core

def test_admin_limits_and_ban():
    add = lambda n, r: core.X("INSERT INTO users(username,full_name,contact,password_hash,role,active,created_at) VALUES(?,?,?,?,?,1,?)", n, n, "c", "!", r, core.ts())
    admin, other, user = add("adm1", "admin"), add("adm2", "admin"), add("usr1", "user")
    c = core.app.test_client()
    with c.session_transaction() as s:
        s["uid"] = admin
    post = lambda uid, do: c.post("/admin/moderation", data={"uid": uid, "do": do}).status_code
    assert post(other, "ban") == 403
    for _ in range(3):
        assert post(user, "warn") == 302
    with c.session_transaction() as s:
        s["uid"] = user
    assert c.get("/").status_code == 403
