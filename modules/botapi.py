"""Linking page and the private API used by bot/bot.py."""
import hmac, os, secrets, time
from flask import abort, g, jsonify, redirect, render_template, request
from werkzeug.security import generate_password_hash
from modules import history, vault
from modules.mailer import send


def register(core):
    app, Q, X = core.app, core.Q, core.X
    X("CREATE TABLE IF NOT EXISTS tg_links(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, tg_id INTEGER UNIQUE, last INTEGER)")
    X("CREATE TABLE IF NOT EXISTS tg_codes(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, code TEXT, expires REAL DEFAULT 0, n INTEGER DEFAULT 0, blocked REAL DEFAULT 0)")
    X("CREATE TABLE IF NOT EXISTS owner_alerts(id INTEGER PRIMARY KEY, text TEXT)")

    @app.after_request
    def alert_owner(resp):
        if request.endpoint == "register" and request.method == "POST" and resp.status_code == 302:
            X("INSERT INTO owner_alerts(text) VALUES(?)", "ثبت‌نام جدید: " + request.form.get("username", "")[:32])
        return resp

    @app.route("/telegram", methods=["GET", "POST"])
    @core.guard()
    def telegram():
        msg, uid, now = None, g.u["id"], time.time()
        bot = os.environ.get("BOT_USERNAME", "").lstrip("@")
        X("INSERT OR IGNORE INTO tg_codes(user_id) VALUES(?)", uid)
        r = Q("SELECT * FROM tg_codes WHERE user_id=?", uid, one=True)
        if request.method == "POST":
            code = r["code"] if r["expires"] > now else None
            if not bot:
                msg = "ربات هنوز تنظیم نشده است. مدیر باید BOT_USERNAME را در تنظیمات وارد کند."
            elif r["blocked"] > now:
                msg = f"درخواست‌ها تا {int((r['blocked'] - now) // 60) + 1} دقیقه دیگر مسدود است."
            else:
                if not code:
                    code, n = secrets.token_urlsafe(9), r["n"] + 1
                    X("UPDATE tg_codes SET code=?,expires=?,n=?,blocked=? WHERE user_id=?",
                      code, now + 300, n % 5, now + 3600 if n >= 5 else 0, uid)
                link = f"https://t.me/{bot}?start={code}"
                if not request.form.get("mail"):
                    return redirect(link)
                core.rate_limit(f"tgmail:{uid}", 3, 900)
                send(Q("SELECT email FROM users WHERE id=?", uid, one=True)[0], "تأیید تلگرام", link)
                msg = "لینک به ایمیل شما ارسال شد."
        left = max(0, int(Q("SELECT expires FROM tg_codes WHERE user_id=?", uid, one=True)[0] - time.time()))
        return render_template("telegram", msg=msg, left=left, ready=bool(bot))

    @app.post("/api/bot/<action>")
    def bot_api(action):
        secret = os.environ.get("BOT_SECRET", "")
        if len(secret) < 16 or not hmac.compare_digest(request.headers.get("X-Bot-Secret", "").encode(), secret.encode()):
            abort(403)
        d = request.get_json()
        tg, arg = int(d["tg_id"]), str(d.get("arg", ""))
        if action == "link":
            row = Q("SELECT user_id FROM tg_codes WHERE code=? AND expires>?", arg, time.time(), one=True)
            uid = row and row[0]
            if not uid:
                return jsonify(ok=False, text="کد نادرست یا منقضی است.")
            X("UPDATE tg_codes SET code=NULL,expires=0,n=0 WHERE user_id=?", uid)
            X("DELETE FROM tg_links WHERE tg_id=? OR user_id=?", tg, uid)
            X("INSERT INTO tg_links VALUES(?,?,(SELECT COALESCE(MAX(id),0) FROM notifications))", uid, tg)
            name = Q("SELECT username FROM users WHERE id=?", uid, one=True)[0]
            return jsonify(ok=True, username=name, text=f"حساب {name} تأیید و متصل شد.")
        if action == "bots":
            return jsonify(ok=True, items=[dict(r, token=vault.unseal(r["token"])) for r in Q("SELECT b.user_id uid,b.token,b.chat FROM own_bots b JOIN users u ON u.id=b.user_id AND u.active=1")])
        if action == "claim":  # arg is the sender's @username on the user's own bot
            X("UPDATE own_bots SET chat=? WHERE user_id=? AND lower(chat)=?", str(tg), d.get("uid"), "@" + arg.lower())
            return jsonify(ok=True, text="")
        if action == "events":  # arg unused; tg_id=0 means all linked users
            out = []
            for r in Q("SELECT n.id,l.tg_id,p.tracking_number t FROM tg_links l JOIN notifications n ON n.user_id=l.user_id "
                       "AND n.id>l.last JOIN parcels p ON p.id=n.parcel_id JOIN users u ON u.id=l.user_id AND u.active=1 ORDER BY n.id"):
                out.append({"tg_id": r["tg_id"], "text": f"رویداد جدید برای مرسوله {r['t']}"})
                X("UPDATE tg_links SET last=? WHERE tg_id=?", r["id"], r["tg_id"])
            for a in Q("SELECT a.id,a.text,l.tg_id FROM owner_alerts a, tg_links l JOIN users u ON u.id=l.user_id AND u.role='owner'"):
                out.append({"tg_id": a["tg_id"], "text": a["text"], "alert": True})
                X("DELETE FROM owner_alerts WHERE id=?", a["id"])
            owner = os.environ.get("OWNER_ID", "")
            if owner.isdigit():
                for a in Q("SELECT id,text FROM owner_alerts"):
                    out.append({"tg_id": int(owner), "text": a["text"], "alert": True})
                    X("DELETE FROM owner_alerts WHERE id=?", a["id"])
            return jsonify(ok=True, items=out)
        if d.get("uid"):  # message came through the user's own bot
            u = Q("SELECT u.id,u.username FROM own_bots b JOIN users u ON u.id=b.user_id WHERE b.user_id=? AND b.chat=? AND u.active=1", d["uid"], str(tg), one=True)
            if action == "unlink":
                abort(404)
        else:
            u = Q("SELECT u.id,u.username FROM tg_links l JOIN users u ON u.id=l.user_id WHERE l.tg_id=? AND u.active=1", tg, one=True)
        if not u:
            return jsonify(ok=False, text="حسابی متصل نیست. از صفحه /telegram سایت کد بگیرید.")
        uid, text = u["id"], "انجام شد."
        if action == "report":
            history.log(core, uid, "ربات سایت", "", "رویداد جدید (تلگرام)", arg == "1", "ربات نتوانست پیام بدهد. شاید ربات را مسدود کرده‌اید.")
            return jsonify(ok=True, text="")
        find = lambda: Q("SELECT * FROM parcels WHERE user_id=? AND tracking_number=?", uid, arg, one=True)
        if action == "list":
            text = "\n".join(r[0] for r in Q("SELECT tracking_number FROM parcels WHERE user_id=?", uid)) or "فهرست خالی است."
        elif action == "add":
            if not (arg.isdigit() and 13 <= len(arg) <= 24) or find():
                text = "کد نادرست یا تکراری است."
            else:
                pid = X("INSERT INTO parcels(user_id,tracking_number,created_at) VALUES(?,?,?)", uid, arg, core.ts())
                core.start_tracking(pid, arg, uid, headless=True)
                text = "اضافه شد و رهگیری آغاز شد."
        elif action in ("show", "remove"):
            p = find()
            if not p:
                text = "این کد پیدا نشد."
            elif action == "remove":
                text = "حذف شد." if core.delete_parcel(p["id"]) else "در حال رهگیری است."
            else:
                ev = Q("SELECT date_str,time_str,description FROM events WHERE parcel_id=? ORDER BY CAST(seq AS INTEGER) DESC LIMIT 15", p["id"])
                text = "\n".join(" ".join(filter(None, e)) for e in ev) or "هنوز رویدادی نیست."
        elif action == "password":
            if len(arg) < 8:
                text = "رمز باید حداقل ۸ کاراکتر باشد."
            else:
                X("UPDATE users SET password_hash=? WHERE id=?", generate_password_hash(arg, method="pbkdf2:sha256:600000"), uid)
        elif action == "unlink":
            X("DELETE FROM tg_links WHERE user_id=?", uid)
        else:
            abort(404)
        codes_list = [r[0] for r in Q("SELECT tracking_number FROM parcels WHERE user_id=?", uid)] if action == "list" else []
        return jsonify(ok=True, text=text, codes=codes_list)
