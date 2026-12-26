"""Email confirmation links."""
import os, secrets
from datetime import datetime, timedelta
from flask import g, render_template, request
from modules.mailer import send

def register(core):
    app, Q, X = core.app, core.Q, core.X
    X("CREATE TABLE IF NOT EXISTS confirms(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, email TEXT, hash TEXT, expires TEXT, done INTEGER DEFAULT 0)")
    base = os.environ.get("PUBLIC_URL", f"http://{core.HOST}:{core.PORT}")

    def start(uid, email):
        tok = secrets.token_urlsafe(24)
        exp = (datetime.now(core.TZ) + timedelta(days=1)).isoformat(timespec="seconds")
        X("INSERT OR REPLACE INTO confirms VALUES(?,?,?,?,0)", uid, email, core.sha(tok), exp)
        send(email, "تأیید ایمیل", f"{base}/confirm/{tok}")

    @app.after_request
    def hooks(resp):
        if request.endpoint == "register" and request.method == "POST" and resp.status_code == 302:
            u, email = core.current_user(), request.form.get("contact", "").strip().lower()
            g.pop("_user", None)
            u = core.current_user()
            if u and "@" in email:
                start(u["id"], email)
        return resp

    @app.post("/confirm/send")
    @core.guard()
    def confirm_send():
        core.rate_limit(f"confirm:{g.u['id']}", 3, 900)
        start(g.u["id"], Q("SELECT email FROM users WHERE id=?", g.u["id"], one=True)[0])
        return render_template("message", text="لینک ارسال شد.")

    @app.get("/confirm/<token>")
    def confirm_email(token):
        r = Q("SELECT user_id FROM confirms WHERE hash=? AND expires>? AND done=0", core.sha(token), core.ts(), one=True)
        if r:
            X("UPDATE confirms SET done=1 WHERE user_id=?", r[0])
        return render_template("message", text="ایمیل تأیید شد." if r else "لینک نامعتبر یا منقضی است."), 200 if r else 400
