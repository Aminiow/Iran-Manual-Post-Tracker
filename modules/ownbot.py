"""A user's own bot token: the site sends new-event messages through it."""
import re, threading, time
import requests
from modules import history, net, vault
from flask import g, render_template, request


def tg_send(token, chat, text):
    try:
        return requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json={"chat_id": chat, "text": text}, timeout=15, proxies=net.proxies()).ok
    except requests.RequestException:
        return False

def tg_ok(token):
    try:
        return requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=15, proxies=net.proxies()).ok
    except requests.RequestException:
        return False

def register(core):
    vault.setup(core)
    app, Q, X = core.app, core.Q, core.X
    X("CREATE TABLE IF NOT EXISTS own_bots(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, token TEXT, chat TEXT)")

    @app.route("/mybot", methods=["GET", "POST"])
    @core.guard()
    def mybot():
        msg = None
        if request.method == "POST":
            core.rate_limit(f"mybot:{g.u['id']}", 5, 600)
            token, chat = request.form.get("token", "").strip(), request.form.get("chat", "").strip()
            if request.form.get("remove"):
                X("DELETE FROM own_bots WHERE user_id=?", g.u["id"])
                msg = "حذف شد."
            elif not re.fullmatch(r"\d{5,15}:[\w-]{30,60}", token) or not re.fullmatch(r"-?\d{4,20}|@\w{4,32}", chat):
                msg = "توکن یا شناسه درست نیست."
            elif chat.startswith("@") and tg_ok(token):
                X("INSERT OR REPLACE INTO own_bots VALUES(?,?,?)", g.u["id"], vault.seal(token), chat)
                msg = "ذخیره شد. حالا در ربات خود Start بزنید تا شناسه شما ثبت شود (ربات سایت باید روشن باشد)."
            elif tg_send(token, chat, "ربات شما به سایت متصل شد ✅"):
                X("INSERT OR REPLACE INTO own_bots VALUES(?,?,?)", g.u["id"], vault.seal(token), chat)
                msg = "متصل شد."
            else:
                msg = "ارسال ناموفق بود. Start ربات، توکن و اینترنت سرور را بررسی کنید."
        return render_template("mybot", msg=msg)

    def loop():
        last = Q("SELECT COALESCE(MAX(id),0) FROM notifications", one=True)[0]
        while True:
            time.sleep(60)
            try:
                for n in Q("SELECT n.id,n.user_id,b.token,b.chat,p.tracking_number t FROM notifications n JOIN own_bots b ON b.user_id=n.user_id "
                           "JOIN parcels p ON p.id=n.parcel_id WHERE n.id>? AND n.user_id NOT IN (SELECT user_id FROM user_bans WHERE until>?) ORDER BY n.id", last, core.ts()):
                    last = n["id"]
                    ok = tg_send(vault.unseal(n["token"]), n["chat"], f"رویداد جدید برای مرسوله {n['t']}")
                    history.log(core, n["user_id"], "ربات شخصی", n["t"], "رویداد جدید (تلگرام)", ok, "تلگرام پیام را نپذیرفت. در ربات Start بزنید و توکن را بررسی کنید.")
            except Exception:
                app.logger.exception("own bot loop")
    threading.Thread(target=loop, daemon=True).start()
