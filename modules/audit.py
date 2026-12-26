"""Fixes from the security review: admin limits, identity clashes, photo access, lasting counters."""
import json
from flask import abort, request

class Store:
    def __init__(self, core, prefix):
        self.core, self.prefix = core, prefix
        core.X("CREATE TABLE IF NOT EXISTS counters(k TEXT PRIMARY KEY, v TEXT)")
    def get(self, key, default=None):
        r = self.core.Q("SELECT v FROM counters WHERE k=?", f"{self.prefix}:{key}", one=True)
        return json.loads(r[0]) if r else default
    def __setitem__(self, key, value):
        self.core.X("INSERT OR REPLACE INTO counters VALUES(?,?)", f"{self.prefix}:{key}", json.dumps(value))
    def pop(self, key, default=None):
        self.core.X("DELETE FROM counters WHERE k=?", f"{self.prefix}:{key}")

def register(core):
    app, Q = core.app, core.Q
    import features
    features.FAILS = Store(core, "login")
    signups = Store(core, "signup")

    @app.before_request
    def review():
        ep, u = request.endpoint, core.api_user()
        if ep in ("admin_user", "admin_user_key") and u and u["role"] == "admin":
            t = Q("SELECT id,role FROM users WHERE id=?", request.view_args["uid"], one=True)
            if t and t["id"] != u["id"] and t["role"] not in ("user", "guest"):
                abort(403)
        if ep == "courier_file" and u and u["role"] not in ("owner", "admin") and not Q(
                "SELECT 1 FROM parcels WHERE user_id=? AND courier_img=?", u["id"], request.view_args["name"], one=True):
            abort(404)
        if ep == "register" and request.method == "POST":
            for field in ("username", "contact"):
                v = request.form.get(field, "").strip().lower()
                if v and Q("SELECT 1 FROM users WHERE ?1 IN (username,email,phone)", v, one=True):
                    abort(409)
            ip = request.remote_addr
            import time
            hits = [t for t in signups.get(ip, []) if time.time() - t < 86400]
            if len(hits) >= 10:
                abort(429)
            signups[ip] = hits + [time.time()]
