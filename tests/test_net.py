import pathlib
from modules import net, vault

def test_proxy_and_vault(monkeypatch, tmp_path):
    monkeypatch.setenv("PROXY_URL", "socks5://127.0.0.1:1080")
    assert net.proxies()["https"] == "socks5h://127.0.0.1:1080"
    monkeypatch.delenv("TOKEN_KEY", raising=False)
    class core: DB_PATH = tmp_path / "t.db"
    vault.setup(core)
    assert vault.unseal(vault.seal("abc")) == "abc" and "abc" not in vault.seal("abc")
