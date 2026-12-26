"""IP ban, signup limit, API key expiry/limit, security headers."""
import time
from datetime import datetime, timedelta
from flask import abort, g, jsonify, request

HITS = {}
LOCAL = ("127.0.0.1", "::1")  # the phone itself is never IP-banned
class Bans:
    """IP bans kept in the database, so they survive restarts."""
    core = None
    def get(self, ip, default=0):
        r = self.core.Q("SELECT until FROM ip_bans WHERE ip=?", ip, one=True)
        return r[0] if r else default
    def __setitem__(self, ip, until):
        self.core.X("INSERT OR REPLACE INTO ip_bans VALUES(?,?)", ip, until)
    def pop(self, ip, default=None):
        self.core.X("DELETE FROM ip_bans WHERE ip=?", ip)
    def items(self):
        return [tuple(r) for r in self.core.Q("SELECT ip,until FROM ip_bans")]

BANS = Bans()

def recent(key, window):
    HITS[key] = [t for t in HITS.get(key, []) if time.time() - t < window]
    return HITS[key]

def register(core):
    app = core.app
    BANS.core = core
    core.X("CREATE TABLE IF NOT EXISTS ip_bans(ip TEXT PRIMARY KEY, until REAL)")

    @app.before_request
    def shield():
        ip = request.remote_addr
        if ip not in LOCAL and BANS.get(ip, 0) > time.time():
            abort(429)
        if request.endpoint == "register" and request.method == "POST":
            if len(recent(("reg", ip), 3600)) >= 3:
                abort(429)
            HITS[("reg", ip)].append(time.time())
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            if len(recent(("api", ip), 60)) >= 120:
                abort(429)
            HITS[("api", ip)].append(time.time())
            r = core.Q("SELECT api_key_created_at t FROM users WHERE api_key_hash=?", core.sha(auth[7:].strip()), one=True)
            if r and r["t"] and datetime.fromisoformat(r["t"]) < datetime.now(core.TZ) - timedelta(days=90):
                abort(401)

    @app.after_request
    def harden(resp):
        ip = request.remote_addr
        tried = request.headers.get("Authorization") or request.headers.get("X-Bot-Secret")
        if resp.status_code in (401, 403) and tried and ip not in LOCAL:  # only wrong keys count
            recent(("bad", ip), 600).append(time.time())
            if len(HITS[("bad", ip)]) >= 30:
                BANS[ip] = time.time() + 3600
        resp.headers.update({"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                             "Referrer-Policy": "same-origin"})
        return resp

    @app.delete("/api/key")
    @core.guard(api=True)
    def revoke_key():
        core.X("UPDATE users SET api_key_hash=NULL WHERE id=?", g.u["id"])
        return jsonify(ok=True)
