"""Warnings, account bans and IP bans. Owner acts on anyone else; admins only on users and guests."""
import time
from datetime import datetime, timedelta
from flask import abort, g, redirect, render_template, request
from markupsafe import escape
from modules import security


def register(core):
    app, Q, X = core.app, core.Q, core.X
    X("CREATE TABLE IF NOT EXISTS owner_alerts(id INTEGER PRIMARY KEY, text TEXT)")
    X("CREATE TABLE IF NOT EXISTS warnings(id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, by_id INTEGER, reason TEXT, created TEXT)")
    X("CREATE TABLE IF NOT EXISTS user_bans(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, reason TEXT, until TEXT)")

    def banned(uid):
        return Q("SELECT reason,until FROM user_bans WHERE user_id=? AND until>?", uid, core.ts(), one=True)

    def ban(uid, reason, days):
        until = (datetime.now(core.TZ) + timedelta(days=days)).isoformat(timespec="seconds")
        X("INSERT OR REPLACE INTO user_bans VALUES(?,?,?)", uid, reason, until)
        X("INSERT INTO owner_alerts(text) VALUES(?)", f"حساب {uid} مسدود شد: {reason}")

    @app.before_request
    def enforce():
        if request.endpoint in ("logout", "static", "login"):
            return
        if request.endpoint == "bot_api":
            d = request.get_json(silent=True) or {}
            r = Q("SELECT user_id FROM tg_links WHERE tg_id=?", d.get("tg_id"), one=True)
            uid = d.get("uid") or (r and r[0])
            if uid and banned(uid):
                return {"ok": False, "text": "حساب شما مسدود است."}
            return
        for u in (core.current_user(), core.api_user()):
            b = u and banned(u["id"])
            if b:
                return render_template("banned", until=b["until"][:16], reason=b["reason"]), 403

    @app.after_request
    def banner(resp):
        if request.endpoint not in ("index", "admin_home") or resp.status_code != 200:
            return resp
        u = core.current_user()
        warns = Q("SELECT reason FROM warnings WHERE user_id=? ORDER BY id DESC LIMIT 3", u["id"])
        add = render_template("part_warnings", warns=warns, admin=request.endpoint == "admin_home")
        resp.set_data(resp.get_data(as_text=True).replace("</main>", add + "</main>"))
        return resp

    def moderation():
        me = g.u
        allowed = ("admin", "user", "guest") if me["role"] == "owner" else ("user", "guest")
        if request.method == "POST":
            f = request.form
            do, reason = f.get("do"), f.get("reason", "").strip()[:200] or "نقض قوانین"
            if do in ("ipban", "ipunban"):
                ip = f.get("ip", "").strip()
                if do == "ipunban":
                    security.BANS.pop(ip, None)
                elif ip and ip != request.remote_addr:
                    security.BANS[ip] = time.time() + 86400
            else:
                t = Q("SELECT id,role FROM users WHERE id=?", f.get("uid"), one=True)
                if not t or t["role"] not in allowed or t["id"] == me["id"]:
                    abort(403)
                days = max(1, min(f.get("days", 7, type=int), 3650))
                if do == "ban":
                    ban(t["id"], reason, days)
                elif do == "unban":
                    X("DELETE FROM user_bans WHERE user_id=?", t["id"])
                elif do == "warn":
                    X("INSERT INTO warnings(user_id,by_id,reason,created) VALUES(?,?,?,?)", t["id"], me["id"], reason, core.ts())
                    if Q("SELECT COUNT(*) FROM warnings WHERE user_id=?", t["id"], one=True)[0] % 3 == 0:
                        ban(t["id"], "سه اخطار", 7)
            return {"ok": True} if request.path.startswith("/api/") else redirect("/admin/moderation")
        marks = ",".join("?" * len(allowed))
        users = Q(f"SELECT u.id,u.username,u.role,(SELECT COUNT(*) FROM warnings w WHERE w.user_id=u.id) warns,b.until "
                  f"FROM users u LEFT JOIN user_bans b ON b.user_id=u.id AND b.until>? WHERE u.role IN ({marks})", core.ts(), *allowed)
        return render_template("moderation", users=users, ips=[i for i, t in security.BANS.items() if t > time.time()])

    app.add_url_rule("/admin/moderation", "moderation", core.guard(admin=True)(moderation), methods=["GET", "POST"])
    app.add_url_rule("/api/admin/moderate", "api_moderate", core.guard(admin=True, api=True)(moderation), methods=["POST"])
