"""Makes an encrypted copy of a plain database: DB_PASSWORD=... python encrypt_db.py tracker.db tracker.enc.db"""
import os, sys
from sqlcipher3 import dbapi2
from modules.dbcrypt import quote
from modules import envfile
envfile.load()

src, dst = sys.argv[1], sys.argv[2]
password = os.environ.get("DB_PASSWORD")
if not password or not os.path.isfile(src) or os.path.exists(dst):
    sys.exit("Need DB_PASSWORD, an existing source file and a new target name.")
c = dbapi2.connect(src)
c.execute(f"ATTACH DATABASE {quote(dst)} AS enc KEY {quote(password)}")
c.execute("SELECT sqlcipher_export('enc')")
c.execute("DETACH DATABASE enc")
print("Created", dst, "- check it works, then delete the plain file.")
