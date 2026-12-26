import test_full
core = test_full.core

def test_admin_cannot_take_admin_key():
    a, b = test_full.client("admin_a", "10.5.0.1"), test_full.client("admin_b", "10.5.0.2")
    core.X("UPDATE users SET role='admin' WHERE username IN ('admin_a','admin_b')")
    uid = core.Q("SELECT id FROM users WHERE username='admin_b'", one=True)[0]
    assert a.post(f"/admin/users/{uid}/api-key").status_code == 403

def test_cannot_register_someone_elses_login():
    test_full.client("victim", "10.5.0.3")
    r = core.app.test_client().post("/register", data={"username": "thief", "contact": "victim@b.co"}, environ_base={"REMOTE_ADDR": "10.5.0.4"})
    assert r.status_code == 409
