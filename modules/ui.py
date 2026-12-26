"""Settings, log files, per-user time, image code and live status."""
import logging, os, re, secrets, time
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from flask import abort, g, jsonify, redirect, render_template, request, session

KEYS = ["BOT_TOKEN", "API_ID", "API_HASH", "OWNER_ID", "LOG_LEVEL", "BOT_USERNAME", "BOT_SECRET", "PUBLIC_URL", "PROXY_URL", "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASS", "SMTP_FROM"]
SECRET = {"BOT_TOKEN", "API_HASH", "BOT_SECRET", "SMTP_PASS", "PROXY_URL"}
ISO = re.compile(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d(?::\d\d)?)(?:\+00:00)?(?![+\d:])")

def register(core):
    app, Q, X = core.app, core.Q, core.X
    X("CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT)")
    X("CREATE TABLE IF NOT EXISTS prefs(user_id INTEGER PRIMARY KEY, offset TEXT, cal TEXT)")
    logs = core.DB_PATH.parent / "logs"
    logs.mkdir(exist_ok=True)
    log = logging.getLogger("tracker")
    handler = RotatingFileHandler(logs / "site.log", maxBytes=1_000_000, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.Formatter.converter = time.gmtime
    log.addHandler(handler)
    app.logger.addHandler(handler)

    def apply():
        for r in Q("SELECT k,v FROM settings"):
            os.environ[r["k"]] = r["v"]
        level = os.environ.get("LOG_LEVEL", "INFO").upper()
        log.setLevel(100 if level == "NONE" else level if level in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL") else "INFO")
    apply()

    # one-time move of old +03:30 timestamps to UTC
    if not Q("SELECT 1 FROM prefs WHERE user_id=0", one=True):
        with core.db() as c:
            for (table,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                for col in [r[1] for r in c.execute(f"PRAGMA table_info({table})")]:
                    c.execute(f"UPDATE OR IGNORE {table} SET {col}=strftime('%Y-%m-%dT%H:%M:%S+00:00',{col}) WHERE {col} LIKE '____-__-__T%+03:30'")
            c.execute("INSERT INTO prefs(user_id) VALUES(0)")

    def pref():
        u = core.current_user()
        r = u and Q("SELECT offset,cal FROM prefs WHERE user_id=?", u["id"], one=True)
        return (r["offset"], r["cal"]) if r else ("+00:00", "g")

    def local(m, offset, cal):
        sign, h, mi = offset[0], int(offset[1:3]), int(offset[4:])
        clock = m[2] if len(m[2]) > 5 else m[2] + ":00"
        d = datetime.fromisoformat(f"{m[1]}T{clock}") + (1 if sign == "+" else -1) * timedelta(hours=h, minutes=mi)
        if cal == "j":
            try:
                import jdatetime
                return jdatetime.datetime.fromgregorian(datetime=d).strftime("%d %B %Y %H:%M")
            except ImportError:
                pass
        return d.strftime("%Y-%m-%d %H:%M")

    app.context_processor(lambda: {"tz": pref(), "counts": counts()})

    def counts():
        u = core.current_user()
        if not u or request.endpoint != "notifications_page":
            return {}
        n = lambda w: Q("SELECT COUNT(*) FROM notif_log WHERE user_id=?" + w, u["id"], one=True)[0]
        return {"": n(""), "1": n(" AND ok=1"), "0": n(" AND ok=0")}

    @app.before_request
    def image_code():
        apply()
        g.start = time.time()
        if request.method == "POST" and request.endpoint in ("login", "register") and not os.environ.get("CAPTCHA_OFF"):
            want = session.pop("code", None)
            if not want or request.form.get("captcha", "").strip().upper() != want:
                return render_template("message", text="کد تصویر نادرست است. صفحه قبل را تازه کنید."), 400

    @app.after_request
    def finish(resp):
        level = logging.ERROR if resp.status_code >= 500 else logging.WARNING if resp.status_code >= 400 else logging.DEBUG if request.path in ("/api/live", "/api/active_status") else logging.INFO
        path = re.sub(r"(/(?:reset|confirm)/)[^/]+", r"\1***", request.path)
        log.log(level, "%s %s %s %s user=%s %.0fms", request.remote_addr, request.method, path, resp.status_code, session.get("uid"), (time.time() - g.get("start", time.time())) * 1000)
        if resp.mimetype == "text/html" and not resp.direct_passthrough and request.endpoint not in ("docs", "settings"):
            offset, cal = pref()
            resp.set_data(ISO.sub(lambda m: local(m, offset, cal), resp.get_data(as_text=True)))
        return resp

    @app.get("/captcha.svg")
    def captcha_svg():
        abc = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
        code = "".join(secrets.choice(abc) for _ in range(5 + secrets.randbelow(4)))
        session["code"] = code
        r = secrets.randbelow
        body = "".join(f'<text x="{12 + i * 23}" y="{38 + r(10)}" font-size="28" transform="rotate({r(41) - 20} {20 + i * 23} 35)">{c}</text>' for i, c in enumerate(code))
        body += "".join(f'<path d="M0 {r(60)}L200 {r(60)}" stroke="#888"/>' for _ in range(5))
        return app.response_class(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 60" fill="#123"><rect width="200" height="60" fill="#eee"/>{body}</svg>', mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})

    @app.post("/account/time")
    @core.guard()
    def account_time():
        offset = request.form.get("offset", "").strip().replace("−", "-")
        if not re.fullmatch(r"[+-](0\d|1[0-4]):[0-5]\d", offset):
            abort(400)
        X("INSERT OR REPLACE INTO prefs VALUES(?,?,?)", g.u["id"], offset, "j" if request.form.get("cal") == "j" else "g")
        return redirect("/account")

    @app.route("/admin/settings", methods=["GET", "POST"])
    @core.guard(admin=True)
    def settings():
        if g.u["role"] != "owner":
            abort(403)
        name = "bot" if request.args.get("log") == "bot" else "site"
        if request.method == "POST":
            f = request.form
            if f.get("clear") in ("site", "bot"):
                (logs / f"{f['clear']}.log").write_text("")
            for k in KEYS:
                if k in f and f[k] != "****":
                    if f[k].strip():
                        X("INSERT OR REPLACE INTO settings VALUES(?,?)", k, f[k].strip())
                    elif Q("SELECT 1 FROM settings WHERE k=?", k, one=True):
                        X("DELETE FROM settings WHERE k=?", k)
                        os.environ.pop(k, None)
            log.warning("settings changed by user=%s", g.u["id"])
            return redirect(request.full_path)
        path = logs / f"{name}.log"
        text = "\n".join(path.read_text(errors="replace").splitlines()[-300:]) if path.exists() else ""
        values = [(k, "****" if k in SECRET and os.environ.get(k) else os.environ.get(k, "")) for k in KEYS]
        return render_template("settings", values=values, text=text, name=name)

    def state():
        uid = session.get("uid")
        try:
            r = Q("SELECT (SELECT COUNT(*)||'.'||IFNULL(MAX(id),0) FROM notif_log), (SELECT IFNULL(MAX(id),0) FROM logs), (SELECT COUNT(*) FROM users), IFNULL((SELECT MAX(last_checked) FROM parcels WHERE user_id=?),'')", uid, one=True)
            return {"ok": True, "v": core.sha(str(tuple(r)))[:12]}
        except Exception:
            log.critical("database check failed", exc_info=True)
            return {"ok": False, "v": ""}

    app.add_url_rule("/api/live", "api_live", lambda: jsonify(state()))
    try:
        from flask_sock import Sock
    except ImportError:
        log.warning("flask-sock is not installed; pages poll instead")
        return

    @Sock(app).route("/ws")
    def ws(sock):
        while True:
            sock.send(app.json.dumps(state()))
            time.sleep(3)
