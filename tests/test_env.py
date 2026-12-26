import os
from modules import envfile

def test_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KEEP_ME", "shell")
    monkeypatch.delenv("NEW_ONE", raising=False)
    f = tmp_path / ".env"
    f.write_text('# c\nKEEP_ME=file\nexport NEW_ONE="a=b#c"\n')
    envfile.load(f)
    assert os.environ["KEEP_ME"] == "shell" and os.environ.pop("NEW_ONE") == "a=b#c"
