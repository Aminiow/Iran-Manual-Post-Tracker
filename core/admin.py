def fmt_bytes(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} B" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def fmt_dur(s):
    d, r = divmod(int(max(0, s)), 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    return f"{d}d {h}h {m}m" if d else f"{h}h {m}m" if h else f"{m}m {s}s" if m else f"{s}s"


@app.get("/admin")
@guard(admin=True)
def admin_home():
    users = [dict(u) for u in Q("""SELECT u.id,u.username,u.full_name,u.role,u.active,u.last_login,
        (SELECT COUNT(*) FROM parcels WHERE user_id=u.id) parcel_count,
        (SELECT COUNT(*) FROM parcels WHERE user_id=u.id AND paused=0) active_count,
        (SELECT COUNT(*) FROM parcels WHERE user_id=u.id AND delivered=1) delivered_count
        FROM users u ORDER BY (u.role='owner') DESC,(u.role='admin') DESC,u.id""")]
    cnt = lambda t, w="": Q(f"SELECT COUNT(*) FROM {t} {w}", one=True)[0]
    stats = dict(users=len(users),
                 admins=sum(u["role"] in ADMINS for u in users),
                 parcels=cnt("parcels"), events=cnt("events"),
                 errors=cnt("logs", "WHERE step IN ('error','captcha_wrong','timeout','expired')"),
                 db=fmt_bytes(DB_PATH.stat().st_size if DB_PATH.exists() else 0),
                 uptime=fmt_dur((datetime.now(TZ) - STARTED).total_seconds()))
    return render_template("admin_home", users=users, stats=stats)


@app.get("/admin/users")
@guard(admin=True)
def admin_users():
    q = (request.args.get("q") or "").strip()[:100]
    rows = Q("SELECT * FROM users WHERE username LIKE ?1 OR full_name LIKE ?1 OR contact LIKE ?1 "
             "ORDER BY (role='owner') DESC,(role='admin') DESC,id", f"%{q}%")
    return render_template("admin_users", users=[dict(r) for r in rows], q=q)


def user_page(uid, **kw):
    r = Q("SELECT * FROM users WHERE id=?", uid, one=True) or abort(404)
    if r["role"] == "owner" and g.u["role"] != "owner":
        abort(403)
    return render_template("admin_user", target=dict(r), **{"saved": None, "new_api_key": None, **kw})


@app.route("/admin/users/<int:uid>", methods=["GET", "POST"])
@guard(admin=True)
def admin_user(uid):
    saved = False
    if request.method == "POST":
        user_page(uid)
        f, role = request.form, request.form.get("role")
        owner = g.u["role"] == "owner" and role in ("user", "admin", "owner")
        X("UPDATE users SET full_name=?,contact=?,active=?" + (",role=?" if owner else "") + " WHERE id=?",
          f.get("full_name", "").strip(), f.get("contact", "").strip(),
          int(f.get("active") == "1"), *([role] if owner else []), uid)
        saved = True
    return user_page(uid, saved=saved)


@app.post("/admin/users/<int:uid>/api-key")
@guard(admin=True)
def admin_user_key(uid):
    user_page(uid)
    return user_page(uid, new_api_key=rotate_key(uid))


@app.post("/admin/users/<int:uid>/delete")
@guard(admin=True)
def admin_user_delete(uid):
    if g.u["role"] != "owner" or uid == g.u["id"]:
        abort(403)
    X("DELETE FROM users WHERE id=?", uid)
    return redirect(url_for("admin_users"))


@app.get("/admin/logs")
@guard(admin=True)
def admin_logs():
    a = request.args
    step, q, uf = a.get("step", "").strip()[:50], a.get("q", "").strip()[:100], a.get("user_id", "").strip()
    limit = max(20, min(int(a["limit"]) if a.get("limit", "").isdigit() else 500, 2000))
    w, p = [], []
    if step:
        w.append("l.step=?"); p.append(step)
    if uf.isdigit():
        w.append("l.user_id=?"); p.append(int(uf))
    if q:
        w.append("(l.message LIKE ? OR p.tracking_number LIKE ?)"); p.extend([f"%{q}%"] * 2)
    rows = Q("SELECT l.*,u.username,p.tracking_number FROM logs l "
             "LEFT JOIN users u ON u.id=l.user_id LEFT JOIN parcels p ON p.id=l.parcel_id"
             + (" WHERE " + " AND ".join(w) if w else "") + " ORDER BY l.id DESC LIMIT ?", *p, limit)
    return render_template("admin_logs", logs=[dict(r) for r in rows], q=q, step=step, uf=uf, limit=limit,
                           step_counts=[tuple(r) for r in Q("SELECT step,COUNT(*) n FROM logs GROUP BY step ORDER BY n DESC")],
                           users=[dict(r) for r in Q("SELECT id,username,full_name FROM users ORDER BY full_name")])


@app.get("/admin/debug")
@guard(admin=True)
def admin_debug():
    files = [{"name": f.name, "size": fmt_bytes(f.stat().st_size),
              "mtime": datetime.fromtimestamp(f.stat().st_mtime, TZ).strftime("%Y-%m-%d %H:%M")}
             for f in sorted(DEBUG_DIR.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
             if f.is_file() and f.suffix in (".html", ".bin", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".txt")]
    return render_template("admin_debug", files=files, keep=DEBUG_KEEP)


@app.get("/captchas/<path:name>")
def captcha_file(name):
    if not current_user():
        abort(401)
    ext = Path(name).suffix.lower()
    mimetype = {".svg": "image/svg+xml", ".png": "image/png",
                ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".gif": "image/gif"}.get(ext, "application/octet-stream")
    resp = send_from_directory(str(CAPTCHA_DIR), name, max_age=0, mimetype=mimetype)
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@app.get("/couriers/<path:name>")
def courier_file(name):
    if not current_user():
        abort(401)
    return send_from_directory(str(COURIER_DIR), name, max_age=86400)


@app.get("/debug/<name>")
@guard(admin=True)
def debug_file(name):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.(html|bin|png|jpg|jpeg|gif|svg|txt)", name) or ".." in name:
        abort(404)
    return send_from_directory(str(DEBUG_DIR), name, max_age=0,
                               as_attachment=name.endswith((".bin", ".svg")))


