"""7-day guest accounts that log in with a random key."""
import secrets
from datetime import datetime, timedelta
from flask import g, redirect, render_template, request, session


def register(core):
    app, Q, X = core.app, core.Q, core.X
    X("CREATE TABLE IF NOT EXISTS guests(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, key_hash TEXT UNIQUE, expires TEXT)")
    made = {}

    def gid():
        u = session.get("uid")
        return u if u and Q("SELECT 1 FROM guests WHERE user_id=?", u, one=True) else None

    @app.before_request
    def expire():
        X("DELETE FROM users WHERE id IN (SELECT user_id FROM guests WHERE expires<?)", core.ts())
        g.guest = gid() if request.endpoint == "register" else None

    @app.after_request
    def upgrade(resp):
        old, new = g.get("guest"), session.get("uid")
        if request.method == "POST" and resp.status_code == 302 and old and new != old:
            for t in ("parcels", "logs", "notifications", "notif_log", "warnings"):
                X(f"UPDATE {t} SET user_id=? WHERE user_id=?", new, old)
            X("DELETE FROM users WHERE id=?", old)
        if request.endpoint in ("login", "register") and resp.status_code == 200:
            resp.set_data(resp.get_data(as_text=True).replace("</main>", render_template("part_guest_link") + "</main>"))
        return resp

    @app.route("/guest", methods=["GET", "POST"])
    def guest():
        key = error = left = None
        if request.method == "POST" and not core.current_user():
            if request.form.get("new"):
                ip = request.remote_addr
                if not Q("SELECT 1 FROM users LIMIT 1", one=True):
                    error = "ابتدا حساب مالک را بسازید."
                elif made.get(ip, 0) > datetime.now().timestamp() - 3600:
                    error = "کمی بعد دوباره امتحان کنید."
                else:
                    made[ip] = datetime.now().timestamp()
                    key = secrets.token_urlsafe(24)
                    uid = X("INSERT INTO users(username,full_name,contact,password_hash,role,active,created_at) VALUES(?,?,?,?,?,1,?)",
                            "guest_" + secrets.token_hex(5), "مهمان", "guest", "!", "guest", core.ts())
                    X("INSERT INTO guests VALUES(?,?,?)", uid, core.sha(key),
                      (datetime.now(core.TZ) + timedelta(days=7)).isoformat(timespec="seconds"))
                    session["uid"] = uid
            else:
                r = Q("SELECT user_id FROM guests WHERE key_hash=?", core.sha(request.form.get("key", "").strip()), one=True)
                if not r:
                    return render_template("guest", error="کلید نادرست یا منقضی است."), 401
                session["uid"] = r[0]
                return redirect("/guest")
            g.pop("_user", None)
        if gid():
            r = Q("SELECT expires FROM guests WHERE user_id=?", gid(), one=True)
            d = datetime.fromisoformat(r[0]) - datetime.now(core.TZ)
            left = f"{d.days} روز و {d.seconds // 3600} ساعت"
        return render_template("guest", key=key, error=error, left=left)
