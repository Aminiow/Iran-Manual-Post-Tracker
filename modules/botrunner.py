"""Starts bot/bot.py when the bot settings are filled, and serves the proxy manager."""
import atexit, hmac, os, secrets, subprocess, sys, threading, time
from pathlib import Path
from urllib.parse import urlparse
from flask import abort, g, jsonify, redirect, render_template, request

BOT = Path(__file__).resolve().parent.parent / "bot" / "bot.py"
NEEDS = ("BOT_TOKEN", "API_ID", "API_HASH")

def register(core):
    app, Q, X = core.app, core.Q, core.X
    X("CREATE TABLE IF NOT EXISTS proxies(id INTEGER PRIMARY KEY, url TEXT UNIQUE, ping INTEGER, checked TEXT, want INTEGER DEFAULT 1, active INTEGER DEFAULT 0)")
    X("CREATE TABLE IF NOT EXISTS botstate(k TEXT PRIMARY KEY, v TEXT)")
    if len(os.environ.get("BOT_SECRET", "")) < 16:
        os.environ["BOT_SECRET"] = secrets.token_urlsafe(32)

    def state(k, v):
        X("INSERT OR REPLACE INTO botstate VALUES(?,?)", k, v)

    @app.post("/api/botctl/<action>")
    def botctl(action):
        if not hmac.compare_digest(request.headers.get("X-Bot-Secret", "").encode(), os.environ["BOT_SECRET"].encode()):
            abort(403)
        d = request.get_json(silent=True) or {}
        if action == "config":
            rows = [dict(r) for r in Q("SELECT id,url,want FROM proxies ORDER BY id")]
            return jsonify(ok=True, proxies=rows, sig=core.sha(str(rows)))
        for pid, ms in (d.get("pings") or {}).items():
            X("UPDATE proxies SET ping=?,checked=?,want=0 WHERE id=?", int(ms), core.ts(), int(pid))
        if "active" in d:
            X("UPDATE proxies SET active=(id IS ?)", d["active"])
        if d.get("status"):
            state("status", str(d["status"])[:200])
        if d.get("username"):
            X("INSERT OR REPLACE INTO settings VALUES('BOT_USERNAME',?)", str(d["username"])[:64])
        return jsonify(ok=True)

    def valid(url):
        u = urlparse(url)
        if u.scheme in ("tg", "https") and "proxy" in u.netloc + u.path:
            return "server=" in u.query and "secret=" in u.query
        try:
            return u.scheme in ("socks5", "socks4", "http", "mtproto") and bool(u.hostname and u.port) \
                and (u.scheme != "mtproto" or "secret=" in u.query)
        except ValueError:
            return False

    @app.route("/admin/proxies", methods=["GET", "POST"])
    @core.guard(admin=True)
    def proxies():
        if g.u["role"] != "owner":
            abort(403)
        error = None
        if request.method == "POST":
            do, pid, url = request.form.get("do"), request.form.get("id"), request.form.get("url", "").strip()
            if do in ("add", "edit"):
                if not valid(url):
                    error = "آدرس پروکسی درست نیست."
                elif Q("SELECT 1 FROM proxies WHERE url=? AND id IS NOT ?", url, pid, one=True):
                    error = "این پروکسی قبلاً ثبت شده است."
                elif do == "add":
                    X("INSERT INTO proxies(url) VALUES(?)", url)
                else:
                    X("UPDATE proxies SET url=?,ping=NULL,want=1 WHERE id=?", url, pid)
            elif do == "remove":
                X("DELETE FROM proxies WHERE id=?", pid)
            elif do == "ping":
                X("UPDATE proxies SET want=want+1 WHERE id=?", pid)
            elif do == "pingall":
                X("UPDATE proxies SET want=want+1")
            if not error:
                return redirect("/admin/proxies")
        r = Q("SELECT v FROM botstate WHERE k='status'", one=True)
        missing = [k for k in NEEDS if not os.environ.get(k)]
        return render_template("proxies", rows=Q("SELECT * FROM proxies ORDER BY id"), status=r[0] if r else "—", missing=missing, error=error)

    if os.environ.get("BOT_AUTORUN", "1") == "0":
        return
    child = {"p": None}

    def stop():
        if child["p"] and child["p"].poll() is None:
            child["p"].terminate()
    atexit.register(stop)

    def supervise():
        last, started = None, 0
        while True:
            time.sleep(5)
            try:
                for r in Q("SELECT k,v FROM settings"):
                    os.environ[r["k"]] = r["v"]
                config = tuple(os.environ.get(k) for k in NEEDS)
                dead = child["p"] is None or child["p"].poll() is not None
                if all(config) and (config != last or (dead and time.time() - started > 30)):
                    stop()
                    host = "127.0.0.1" if core.HOST == "0.0.0.0" else core.HOST
                    child["p"] = subprocess.Popen([sys.executable, str(BOT)], cwd=str(core.DB_PATH.parent),
                                                  env={**os.environ, "SITE_URL": f"http://{host}:{core.PORT}"})
                    last, started = config, time.time()
            except Exception:
                app.logger.exception("bot supervisor")
    threading.Thread(target=supervise, daemon=True).start()
