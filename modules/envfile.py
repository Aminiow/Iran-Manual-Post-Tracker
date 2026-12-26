"""STORE_DATA_INSIDE=TRUE keeps data in the project folder, FALSE in Termux private folders."""
import os
import secrets
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# used when STORE_DATA_INSIDE=FALSE
OLD_ENV = Path.home() / ".config" / "manual34" / ".env"
OLD_DATA = Path.home() / ".local" / "share" / "manual34"


def _read(path):
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        if not sep or not key or key.startswith("#"):
            continue
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _plain(db):
    with db.open("rb") as f:
        return f.read(15) == b"SQLite format 3"


def _copy_data(source, target):
    """Copies database, key and courier photos. Originals are left in place."""
    db, old = target / "tracker.db", source / "tracker.db"
    if not old.is_file():
        return
    target.mkdir(parents=True, exist_ok=True)
    if db.exists():
        kept = db.with_name("tracker.db.plain-backup" if _plain(db) else "tracker.db.before-move")
        db.replace(kept)
        print("Kept the previous database at", kept)
    for suffix in ("", "-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
        if Path(str(old) + suffix).is_file():
            shutil.copyfile(str(old) + suffix, str(db) + suffix)
    if (source / "secret.key").is_file():
        shutil.copyfile(source / "secret.key", target / "secret.key")
    if (source / "couriers").is_dir():
        shutil.copytree(source / "couriers", target / "couriers", dirs_exist_ok=True)
    print("Copied your data from", source, "to", target)


def _save(path, values):
    text = "".join(f"{k}={v}\n" for k, v in values.items())
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def resolve(root, private_env, private_data):
    """Returns (settings, data folder), copying data first if the choice changed."""
    project = _read(root / ".env")
    flag = project.pop("STORE_DATA_INSIDE", "TRUE")
    inside = flag.strip().lower() not in ("false", "0", "no")
    marker, db = root / ".data_location", root / "tracker.db"
    if marker.is_file():
        was_inside = marker.read_text().strip() == "inside"
    elif db.is_file() and not _plain(db):
        was_inside = True
    elif (private_data / "tracker.db").is_file():
        was_inside = False
    else:
        was_inside = inside
    if was_inside:
        values = project
    else:  # the old database password must win over one in the project file
        values = {**project, **_read(private_env)}
        values.update({k: v for k, v in project.items() if k != "DB_PASSWORD"})
    values.pop("DB_PATH", None)  # always follows STORE_DATA_INSIDE
    values.setdefault("DB_PASSWORD", secrets.token_urlsafe(48))
    values.setdefault("SECRET_KEY", secrets.token_urlsafe(48))  # keeps you signed in after restarts
    data = root if inside else private_data
    if was_inside != inside:
        _copy_data(root if was_inside else private_data, data)
    if inside:
        _save(root / ".env", {"STORE_DATA_INSIDE": "TRUE", **values})
    else:
        _save(private_env, values)
        os.chmod(private_env, 0o600)
        _save(root / ".env", {"STORE_DATA_INSIDE": "FALSE"})
    marker.write_text("inside" if inside else "outside")
    return values, data


def load(path=None):
    if path is not None:  # read one file only
        for key, value in _read(path).items():
            os.environ.setdefault(key, value)
        return path
    values, data = resolve(ROOT, OLD_ENV, OLD_DATA)
    data.mkdir(parents=True, exist_ok=True)
    values["DB_PATH"] = str(data / "tracker.db")
    for key, name in (("CAPTCHA_DIR", "captchas"), ("COURIER_DIR", "couriers"), ("DEBUG_DIR", "debug")):
        values[key] = str(data / name)
    for key, value in values.items():
        os.environ.setdefault(key, value)
    return data
