"""Encrypts bot tokens. Key: TOKEN_KEY, or secret.key created next to the database."""
import os
from cryptography.fernet import Fernet

_box = None

def setup(core):
    global _box
    key = os.environ.get("TOKEN_KEY")
    if not key:
        path = core.DB_PATH.parent / "secret.key"
        if not path.exists():
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as f:
                f.write(Fernet.generate_key())
        key = path.read_bytes()
    _box = Fernet(key)

def seal(text):
    return "enc:" + _box.encrypt(text.encode()).decode()

def unseal(text):
    return _box.decrypt(text[4:].encode()).decode() if text.startswith("enc:") else text
