"""API for the newer features, with its documentation page."""
from flask import g, jsonify, render_template

DOCS = [("GET", "/api/me", "اطلاعات حساب شما"), ("GET", "/api/me/notifications", "تاریخچه اعلان‌ها"),
        ("GET", "/api/me/warnings", "اخطارهای شما"), ("DELETE", "/api/key", "باطل کردن کلید API"),
        ("GET", "/api/admin/users", "فهرست کاربران (مدیر)"),
        ("POST", "/api/admin/moderate", "فرم: uid, do=warn|ban|unban|ipban|ipunban, reason, days, ip")]

def register(core):
    app, Q = core.app, core.Q
    rows = lambda sql, *a: jsonify(ok=True, items=[dict(r) for r in Q(sql, *a)])

    def route(path, name, fn, **kw):
        app.add_url_rule(path, name, core.guard(api=True, **kw)(fn))

    def me():
        return rows("SELECT id,username,full_name,email,phone,role,created_at,last_login FROM users WHERE id=?", g.u["id"])
    def history():
        return rows("SELECT * FROM notif_log WHERE user_id=? ORDER BY id DESC LIMIT 200", g.u["id"])
    def warnings():
        return rows("SELECT reason,created FROM warnings WHERE user_id=? ORDER BY id DESC", g.u["id"])
    def users():
        return rows("SELECT id,username,role,active,created_at FROM users ORDER BY id")

    route("/api/me", "api_me", me)
    route("/api/me/notifications", "api_history", history)
    route("/api/me/warnings", "api_warnings", warnings)
    route("/api/admin/users", "api_users", users, admin=True)

    @app.get("/docs/more")
    @core.guard()
    def docs_more():
        return render_template("docs_more", docs=DOCS)

    @app.after_request
    def link(resp):
        from flask import request
        if request.endpoint == "docs" and resp.status_code == 200:
            resp.set_data(resp.get_data(as_text=True).replace("</main>", render_template("part_docs_link") + "</main>"))
        return resp
