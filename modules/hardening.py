"""CSRF tokens, session reset on password change, ownership checks, guest limits."""
import os, re, secrets
from flask import abort, g, render_template, request, session

def register(core):
    app, Q = core.app, core.Q

    def version(uid):
        r = Q("SELECT password_hash FROM users WHERE id=?", uid, one=True)
        return r and core.sha(r[0])[:16]

    @app.before_request
    def check():
        uid = session.get("uid")
        if uid and session.get("pv") not in (None, version(uid)):
            session.clear()
            g.pop("_user", None)
        bearer = request.headers.get("Authorization", "").lower().startswith("bearer ")
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not os.environ.get("CSRF_OFF") \
                and request.endpoint not in ("bot_api", "botctl", "logout") and not bearer:
            sent = request.headers.get("X-CSRF") or request.form.get("_csrf", "")
            if not session.get("csrf") or not secrets.compare_digest(sent.encode(), session["csrf"].encode()):
                abort(403)
        if "\\" in request.args.get("next", ""):
            abort(400)
        u = core.api_user()
        if not u:
            return
        m = re.match(r"captcha_(\d+)_", (request.view_args or {}).get("name", ""))
        if request.endpoint == "captcha_file" and m and u["role"] not in ("owner", "admin") \
                and not Q("SELECT 1 FROM parcels WHERE id=? AND user_id=?", m[1], u["id"], one=True):
            abort(404)
        if request.endpoint == "api_add" and u["role"] == "guest" \
                and Q("SELECT COUNT(*) FROM parcels WHERE user_id=?", u["id"], one=True)[0] >= 10:
            abort(429)

    @app.after_request
    def finish(resp):
        uid = session.get("uid")
        if uid and (session.get("pv") is None or request.endpoint in ("account", "login", "register", "guest")):
            session["pv"] = version(uid)
        if resp.mimetype == "text/html" and not resp.direct_passthrough:
            html = resp.get_data(as_text=True)
            if "</head>" in html:
                session.setdefault("csrf", secrets.token_urlsafe(24))
                resp.set_data(html.replace("<head>", "<head>" + render_template("part_csrf", token=session["csrf"]), 1))
                resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self' https://t.me"
        return resp
