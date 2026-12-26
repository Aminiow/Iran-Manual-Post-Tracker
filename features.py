"""Account, notification history, login ban and origin check."""
import re, sqlite3, time
from urllib.parse import urlparse
from flask import abort, g, jsonify, render_template, request
from werkzeug.security import check_password_hash, generate_password_hash

FAILS = {}
WHY = {"permission": "اجازه اعلان در مرورگر داده نشده است.",
       "browser": "مرورگر نتوانست اعلان را نمایش دهد. تنظیمات اعلان گوشی را بررسی کنید.",
       "error": "هنگام ارسال خطایی رخ داد. صفحه را دوباره باز کنید."}

def migrate(core):
    core.init_db()
    with core.db() as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
        for col in ("email", "phone"):
            if col not in cols:
                c.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT")
        c.execute("UPDATE users SET email=lower(contact) WHERE email IS NULL AND phone IS NULL AND contact LIKE '%@%'")
        c.execute("UPDATE users SET phone=contact WHERE email IS NULL AND phone IS NULL")
        c.execute("""CREATE TABLE IF NOT EXISTS notif_log(id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at TEXT, title TEXT,
          body TEXT, reason TEXT, ok INTEGER, failure TEXT)""")

def register(core):
    app, Q, X = core.app, core.Q, core.X
    migrate(core)

    @app.before_request
    def protect():
        origin = request.headers.get("Origin")
        if request.method in ("POST", "DELETE") and origin and not request.headers.get("Authorization"):
            if urlparse(origin).netloc != request.host:
                abort(403)
        if request.endpoint == "login" and request.method == "POST":
            hits = FAILS[request.remote_addr] = [t for t in FAILS.get(request.remote_addr, []) if time.time() - t < 900]
            if len(hits) >= 5:
                abort(429)

    @app.after_request
    def count(resp):
        if request.endpoint == "login" and request.method == "POST":
            if resp.status_code == 302:
                FAILS.pop(request.remote_addr, None)
            elif resp.status_code == 200:
                FAILS[request.remote_addr] = FAILS.get(request.remote_addr, []) + [time.time()]
        return resp

    def save(a, f):
        un, name = f.get("username", "").strip().lower(), f.get("full_name", "").strip()
        email, phone = f.get("email", "").strip().lower() or None, f.get("phone", "").strip() or None
        new = f.get("new_password", "")
        if not re.fullmatch(r"[a-z0-9_]{3,32}", un) or not name or not (email or phone):
            return "نام کاربری معتبر، نام و ایمیل یا تلفن لازم است."
        if (email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)) or (phone and not re.fullmatch(r"\+?\d{8,15}", phone)):
            return "قالب ایمیل یا تلفن درست نیست."
        if new and (len(new) < 8 or new != f.get("new_password2")):
            return "رمز جدید باید حداقل ۸ کاراکتر و با تکرار آن یکسان باشد."
        if (new or (un, email, phone) != (a["username"], a["email"], a["phone"])) and \
                not check_password_hash(a["password_hash"], f.get("current_password", "")):
            return "رمز فعلی اشتباه است."
        for v in filter(None, (un, email, phone)):
            if Q("SELECT 1 FROM users WHERE id<>?1 AND ?2 IN (username,email,phone)", a["id"], v, one=True):
                return "این نام کاربری، ایمیل یا تلفن قبلاً استفاده شده است."
        X("UPDATE users SET username=?,full_name=?,email=?,phone=?,contact=?,password_hash=? WHERE id=?",
          un, name, email, phone, email or phone,
          generate_password_hash(new, method="pbkdf2:sha256:600000") if new else a["password_hash"], a["id"])

    def view(saved=None, error=None, new_api_key=None):
        a = Q("SELECT * FROM users WHERE id=?", g.u["id"], one=True)
        n = Q("SELECT COUNT(*) FROM parcels WHERE user_id=?", a["id"], one=True)[0]
        return render_template("account", a=a, count=n, saved=saved, error=error, new_api_key=new_api_key)

    @core.guard()
    def account():
        if request.method != "POST":
            return view()
        migrate(core)  # fills email/phone for accounts registered since start
        err = save(Q("SELECT * FROM users WHERE id=?", g.u["id"], one=True), request.form)
        g.pop("_user", None)
        return view(saved=not err, error=err)

    @core.guard()
    def account_key():
        return view(new_api_key=core.rotate_key(g.u["id"]))

    app.view_functions.update(account=account, account_key=account_key)

    @app.after_request
    def fill_new_user(resp):
        if request.endpoint == "register" and resp.status_code == 302:
            migrate(core)
        return resp

    @app.get("/notifications")
    @core.guard()
    def notifications_page():
        return render_template("notifications", rows=Q("SELECT * FROM notif_log WHERE user_id=?1 AND (?2 IS NULL OR ok=?2) ORDER BY id DESC LIMIT 200", g.u["id"], request.args.get("f", type=int)))

    @app.post("/api/notifications/log")
    @core.guard(api=True)
    def notification_log():
        core.rate_limit(f"nlog:{g.u['id']}", 60)
        d = request.get_json(silent=True) or {}
        title, ok = str(d.get("title", ""))[:200], d.get("ok") is True
        reason = "آزمایش اعلان" if "آزمایشی" in title else "رویداد جدید مرسوله"
        X("INSERT INTO notif_log(user_id,created_at,title,body,reason,ok,failure) VALUES(?,?,?,?,?,?,?)",
          g.u["id"], core.ts(), title, str(d.get("body", ""))[:500], reason, int(ok),
          None if ok else WHY.get(d.get("why"), WHY["error"]))
        return jsonify(ok=True)

    from modules import security, guests, mailer, botapi
    from modules import moderation, confirm, ownbot, profile, hardening, api_more, audit, ui, botrunner
    for m in (security, guests, mailer, botapi, moderation, confirm, ownbot, profile, hardening, api_more, audit, ui, botrunner):
        m.register(core)
