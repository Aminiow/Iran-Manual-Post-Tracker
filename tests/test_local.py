import test_full
from modules import envfile
core = test_full.core

def test_own_phone_is_not_banned():
    c = core.app.test_client()
    for _ in range(40):
        c.get("/api/parcels")
        c.get("/api/parcels", headers={"Authorization": "Bearer wrong"})
    assert c.get("/login").status_code == 200

def test_switching_storage_keeps_newest_data(tmp_path):
    root, private = tmp_path / "project", tmp_path / "private"
    root.mkdir(); private.mkdir()
    env = tmp_path / "config" / ".env"
    (root / ".env").write_text("STORE_DATA_INSIDE=TRUE\nDB_PASSWORD=real\n")
    (root / "tracker.db").write_bytes(b"one")
    def switch(value):
        text = (root / ".env").read_text().replace("TRUE", value).replace("FALSE", value)
        (root / ".env").write_text(text)
        return envfile.resolve(root, env, private)
    values, data = switch("FALSE")
    assert data == private and (private / "tracker.db").read_bytes() == b"one"
    assert values["DB_PASSWORD"] == "real" and "real" not in (root / ".env").read_text()
    (private / "tracker.db").write_bytes(b"two")
    values, data = switch("TRUE")
    assert data == root and (root / "tracker.db").read_bytes() == b"two"
    assert values["DB_PASSWORD"] == "real"
