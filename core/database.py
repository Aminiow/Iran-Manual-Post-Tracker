@contextmanager
def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        dbcrypt.unlock(c)
        c.row_factory = sqlite3.Row
        for p in ("busy_timeout=30000", "foreign_keys=ON", "synchronous=NORMAL", "temp_store=MEMORY"):
            c.execute("PRAGMA " + p)
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def Q(sql, *a, one=False):
    with db() as c:
        cur = c.execute(sql, a)
        return cur.fetchone() if one else cur.fetchall()


def X(sql, *a):
    with db() as c:
        return c.execute(sql, a).lastrowid


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT,username TEXT UNIQUE NOT NULL,full_name TEXT NOT NULL,
          contact TEXT NOT NULL,password_hash TEXT NOT NULL,api_key_hash TEXT UNIQUE,role TEXT NOT NULL DEFAULT 'user',
          active INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL,last_login TEXT,api_key_created_at TEXT);
        CREATE TABLE IF NOT EXISTS parcels(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,tracking_number TEXT NOT NULL,
          label TEXT,created_at TEXT NOT NULL,last_checked TEXT,last_success TEXT,last_error TEXT,paused INTEGER NOT NULL DEFAULT 0,
          paused_reason TEXT,delivered INTEGER NOT NULL DEFAULT 0,delivered_at TEXT,courier_name TEXT,courier_img TEXT,
          UNIQUE(user_id,tracking_number),FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,parcel_id INTEGER NOT NULL,date_str TEXT,time_str TEXT,
          seq TEXT,description TEXT,location TEXT,first_seen TEXT NOT NULL,UNIQUE(parcel_id,date_str,time_str,description),
          FOREIGN KEY(parcel_id) REFERENCES parcels(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY AUTOINCREMENT,parcel_id INTEGER NOT NULL,started_at TEXT NOT NULL,
          finished_at TEXT,success INTEGER NOT NULL DEFAULT 0,error TEXT,new_events INTEGER NOT NULL DEFAULT 0,
          FOREIGN KEY(parcel_id) REFERENCES parcels(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,parcel_id INTEGER,timestamp TEXT NOT NULL,
          step TEXT NOT NULL,message TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE SET NULL);
        CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,parcel_id INTEGER NOT NULL,
          event_ids TEXT NOT NULL,created_at TEXT NOT NULL,delivered INTEGER NOT NULL DEFAULT 0,delivered_at TEXT,
          FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE INDEX IF NOT EXISTS i_ev ON events(parcel_id);
        CREATE INDEX IF NOT EXISTS i_run ON runs(parcel_id,id DESC);
        CREATE INDEX IF NOT EXISTS i_lu ON logs(user_id,id DESC);
        CREATE INDEX IF NOT EXISTS i_lp ON logs(parcel_id,id DESC);
        CREATE INDEX IF NOT EXISTS i_par ON parcels(user_id,id DESC);
        CREATE INDEX IF NOT EXISTS i_notif_pending ON notifications(user_id,delivered,id);
        CREATE TABLE IF NOT EXISTS reset_tokens(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,
          token_hash TEXT NOT NULL,expires_at TEXT NOT NULL,used INTEGER NOT NULL DEFAULT 0,
          FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);""")
        for t in ("parcels", "logs"):
            if "user_id" not in {r[1] for r in c.execute(f"PRAGMA table_info({t})")}:
                c.execute(f"ALTER TABLE {t} ADD COLUMN user_id INTEGER")


