def current_user():
    if "_user" not in g:
        r = session.get("uid") and Q("SELECT id,username,full_name,contact,role,active FROM users WHERE id=?",
                                     session["uid"], one=True)
        g._user = dict(r) if r and r["active"] else None
    return g._user


def api_user():
    a = request.headers.get("Authorization", "")
    if a.lower().startswith("bearer "):
        r = Q("SELECT id,username,full_name,contact,role,active FROM users WHERE api_key_hash=?",
              sha(a[7:].strip()), one=True)
        return dict(r) if r and r["active"] else None
    return current_user()


_RATE = {}
def rate_limit(key, n, window=60):
    """Simple per-(user|ip) token window. Raises 429 on overflow."""
    now = time.time()
    bucket = _RATE.setdefault(key, [])
    bucket[:] = [t for t in bucket if now - t < window]
    if len(bucket) >= n:
        abort(429)
    bucket.append(now)


def guard(admin=False, api=False):
    def deco(fn):
        @wraps(fn)
        def w(*a, **k):
            u = api_user() if api else current_user()
            if not u:
                return (jsonify(ok=False, error="احراز هویت لازم است."), 401) if api \
                    else redirect(url_for("login", next=request.path))
            if admin and u["role"] not in ADMINS:
                abort(403)
            g.u = u
            return fn(*a, **k)
        return w
    return deco


def own(p, u):
    return bool(p) and (u["role"] in ADMINS or p["user_id"] == u["id"])


def get_parcel(pid, api=False):
    p = Q("SELECT * FROM parcels WHERE id=?", pid, one=True)
    if not own(p, g.u):
        abort(404)
    return p


is_done = lambda p: bool(p["delivered"]) or p["paused_reason"] == DELIVERED
is_exp = lambda p: p["paused_reason"] == EXPIRED


@dataclass
class RunState:
    steps: list = field(default_factory=list)
    running: bool = True
    done: bool = False
    terminal: str = None


LOCK = threading.RLock()
RUNS: dict[int, RunState] = {}
ACTIVE: set[int] = set()
CAP_EV: dict[int, threading.Event] = {}
CAP_CODE: dict[int, str] = {}
OWNER: dict[int, int] = {}


def emit(pid, step, msg, data=None):
    with LOCK:
        RUNS.setdefault(pid, RunState()).steps.append(
            {"step": step, "msg": str(msg), "data": data, "t": datetime.now(TZ).strftime("%H:%M:%S")})
        uid = OWNER.get(pid)
    try:
        X("INSERT INTO logs(user_id,parcel_id,timestamp,step,message) VALUES(?,?,?,?,?)",
          uid, pid, ts(), step, str(msg)[:1000])
    except Exception:
        app.logger.exception("log failed")


def get_state(pid):
    with LOCK:
        s = RUNS.get(pid)
        if not s:
            return {"running": False, "done": True, "steps": [], "terminal": None}
        return {"running": s.running, "done": s.done, "steps": list(s.steps), "terminal": s.terminal}


def terminal(steps):
    k = {s["step"] for s in steps}
    return next((x for x in ("delivered", "out_for_delivery", "invalid", "expired", "error", "timeout", "captcha_wrong") if x in k), None)


def cleanup(pid, delay=60):
    def f():
        time.sleep(delay)
        with LOCK:
            if pid not in ACTIVE:
                for d in (RUNS, CAP_EV, CAP_CODE, OWNER):
                    d.pop(pid, None)
    threading.Thread(target=f, daemon=True).start()


