import re, test_full
core = test_full.core

def test_csrf_and_api(monkeypatch):
    c = test_full.client("secu", "10.3.0.1")
    assert c.get("/api/me").get_json()["items"][0]["username"] == "secu"
    assert c.get("/api/admin/users").status_code == 403
    monkeypatch.delenv("CSRF_OFF")
    assert c.post("/notifications/clear").status_code == 403
    token = re.search(r'name="csrf" content="([^"]+)"', c.get("/").get_data(as_text=True))[1]
    assert c.post("/notifications/clear", headers={"X-CSRF": token}).status_code == 302
