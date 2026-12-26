"""Email via SMTP. Without SMTP_HOST, messages are printed to the console."""
import logging, os, secrets, smtplib, threading, time
from datetime import datetime, timedelta
from email.message import EmailMessage
from flask import render_template, request
from werkzeug.security import generate_password_hash
from modules import history, net

E = os.environ.get

def send(to, subject, body, done=None):
    if not to or "@" not in to:
        return
    if not E("SMTP_HOST"):
        print(f"[mail to {to}] {subject}\n{body}")
        done and done(False)
        return
    def work():
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = E("SMTP_FROM", E("SMTP_USER")), to, subject
        m.set_content(body)
        try:
            with net.SMTP(E("SMTP_HOST"), int(E("SMTP_PORT", "587")), timeout=20) as s:
                s.starttls()
                s.login(E("SMTP_USER"), E("SMTP_PASS"))
                s.send_message(m)
            done and done(True)
        except Exception as e:
            logging.getLogger("tracker").error("mail failed: %s", e)
            done and done(False)
    threading.Thread(target=work, daemon=True).start()

def register(core):
    app, Q, X = core.app, core.Q, core.X
    base = E("PUBLIC_URL", f"http://{core.HOST}:{core.PORT}")

    def forgot():
        info = None
        if request.method == "POST":
            core.rate_limit(f"forgot:{request.remote_addr}", 3, 900)
            u = Q("SELECT id,email FROM users WHERE username=? AND email=? AND active=1",
                  request.form.get("username", "").strip().lower(),
                  request.form.get("contact", "").strip().lower(), one=True)
            if u:
                tok = secrets.token_urlsafe(24)
                X("INSERT INTO reset_tokens(user_id,token_hash,expires_at) VALUES(?,?,?)", u["id"], core.sha(tok),
                  (datetime.now(core.TZ) + timedelta(minutes=15)).isoformat(timespec="seconds"))
                send(u["email"], "بازیابی رمز", f"{base}/reset/{tok}")
            info = "اگر اطلاعات درست باشد، لینک بازیابی ارسال شد."
        return render_template("forgot", info=info)
    app.view_functions["forgot_password"] = forgot

    def reset_password(token):
        r = Q("SELECT id,user_id FROM reset_tokens WHERE token_hash=? AND used=0 AND expires_at>?", core.sha(token), core.ts(), one=True)
        error, done = None if r else "لینک نامعتبر یا منقضی است.", False
        if r and request.method == "POST":
            pw = request.form.get("password", "")
            if len(pw) < 8 or pw != request.form.get("password2"):
                error = "رمز باید حداقل ۸ کاراکتر و با تکرار آن یکسان باشد."
            else:
                X("UPDATE users SET password_hash=? WHERE id=?", generate_password_hash(pw, method="pbkdf2:sha256:600000"), r["user_id"])
                X("UPDATE reset_tokens SET used=1 WHERE id=?", r["id"])
                done = True
        return render_template("reset", error=error, done=done, valid=bool(r))
    app.view_functions["reset_password"] = reset_password

    @app.after_request
    def welcome(resp):
        if request.endpoint == "register" and request.method == "POST" and resp.status_code == 302:
            send(request.form.get("contact", "").strip(), "حساب شما ساخته شد", f"خوش آمدید.\n{base}")
        return resp

    def events():
        last = Q("SELECT COALESCE(MAX(id),0) FROM notifications", one=True)[0]
        while True:
            time.sleep(60)
            for n in Q("SELECT n.id,n.user_id,u.email,p.tracking_number t FROM notifications n JOIN users u ON u.id=n.user_id "
                       "JOIN parcels p ON p.id=n.parcel_id WHERE n.id>? ORDER BY n.id", last):
                last = n["id"]
                send(n["email"], "رویداد جدید مرسوله", f"مرسوله {n['t']} به‌روز شد.\n{base}",
                     lambda ok, uid=n["user_id"], t=n["t"]: history.log(core, uid, "ایمیل رویداد", t, "رویداد جدید (ایمیل)", ok, "ارسال ایمیل ناموفق بود. تنظیمات ایمیل سایت بررسی شود."))
    if E("SMTP_HOST"):
        threading.Thread(target=events, daemon=True).start()
